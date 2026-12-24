"""
策略代码级审查的材料准备。

功能：把一份历史回测归档里实际跑的那条策略腿，连同它对应的策略引擎源码、
      引擎直接引用的策略辅助模块、该腿参数与回测摘要，整理成一段给大模型看的材料。
原理：源码直接从仓库文件读，带行号前缀，模型才能引用到具体行；
      回测证据复用 src.backtest.ai_digest.build_digest，不重算绩效。
      材料有预算：引擎文件总是全文，辅助模块按引用顺序装到预算为止，
      没装进来的文件会写在材料末尾的「材料说明」里，避免模型误以为代码里没有。
"""

from __future__ import annotations

import ast
import inspect
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger

from src.backtest import report_archive
from src.backtest.ai_digest import build_digest
from src.backtest.param_history import strategy_display_name
from src.llm.errors import LlmError
from src.llm.service import run_skill
from src.llm.skills import strategy_code_review
from src.strategy.leg_config import leg_from_bundle
from src.strategy.params import ENGINE_SECTION_DEFAULTS

# 材料整体上限（字符）。太大厂家会直接拒绝（超出上下文窗口），太小引擎代码要截断。
# 配置 llm.code_review_max_chars 可以覆盖，范围 60000~200000。
# 16 万大约等于 5 万 token：够装下 ema_swing（2000 行）加一两个辅助模块和一整份回测摘要。
DEFAULT_MAX_MATERIAL_CHARS = 160_000
MIN_MATERIAL_CHARS = 60_000
MAX_MATERIAL_CHARS = 200_000
# 单个辅助模块最多带多少字符，超出截断并标注。
PER_FILE_CHARS = 25_000
# 材料里除代码以外的固定部分（腿配置、默认参数、回测摘要、材料说明）预留的字符数。
FIXED_RESERVE_CHARS = 24_000


def max_chars_from_cfg(cfg: dict[str, Any] | None) -> int:
    """从配置读材料上限，没写就用默认值，越界夹到允许范围。"""
    box = cfg.get("llm") if isinstance(cfg, dict) and isinstance(cfg.get("llm"), dict) else {}
    try:
        value = int(float(str((box or {}).get("code_review_max_chars") or "")))
    except (TypeError, ValueError):
        value = DEFAULT_MAX_MATERIAL_CHARS
    return max(MIN_MATERIAL_CHARS, min(MAX_MATERIAL_CHARS, value))


def _project_src(root: Path | str) -> Path:
    """程序自己的 src 目录。

    root 通常是项目根；测试或便携目录里 root 只有 data 没有 src 时，
    回落到本文件所在的仓库，避免审查材料因为找不到源码而整段空掉。
    """
    base = Path(root) / "src"
    if base.is_dir():
        return base.resolve()
    return Path(__file__).resolve().parents[2] / "src"


def engine_source_path(root: Path | str, engine: str) -> Path | None:
    """按引擎名找到它的实现文件。注册表里没这个引擎、或文件不在 src 下就返回 None。"""
    from src.strategy.factory import REGISTRY

    cls = REGISTRY.get(str(engine or "").strip())
    if cls is None:
        return None
    try:
        path = inspect.getsourcefile(cls)
    except (TypeError, OSError):
        return None
    if not path:
        return None
    file_path = Path(path).resolve()
    src_root = _project_src(root)
    if src_root not in file_path.parents:
        return None
    return file_path


def _module_file(root: Path | str, module: str) -> Path | None:
    """把 src.xxx.yyy 这样的模块名换成仓库里的文件路径。"""
    text = str(module or "").strip()
    if not text.startswith("src."):
        return None
    bases = [Path(root), _project_src(root).parent]
    for base in bases:
        target = base / text.replace(".", "/")
        for candidate in (target.with_suffix(".py"), target / "__init__.py"):
            if candidate.exists():
                return candidate.resolve()
    return None


def local_imports(path: Path, root: Path | str) -> list[Path]:
    """列出某个文件里 from src... import 和 import src... 引到的仓库内文件，按出现顺序去重。"""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError) as exc:
        logger.warning("解析源码失败 {}: {}", path, exc)
        return []
    found: list[Path] = []
    seen: set[Path] = set()
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
        elif isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        for name in names:
            target = _module_file(root, name)
            if target is None or target == path.resolve() or target in seen:
                continue
            seen.add(target)
            found.append(target)
    return found


def numbered_source(path: Path, *, limit: int = PER_FILE_CHARS) -> tuple[str, bool]:
    """读源码并给每行加「行号| 」前缀。超长按行截断，返回（正文, 是否截断）。"""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return f"（读不到这个文件：{exc}）", False
    lines = text.splitlines()
    out: list[str] = []
    used = 0
    truncated = False
    for index, line in enumerate(lines, start=1):
        piece = f"{index:>5}| {line}"
        used += len(piece) + 1
        if used > limit:
            truncated = True
            break
        out.append(piece)
    body = "\n".join(out)
    if truncated:
        body += f"\n……（本文件共 {len(lines)} 行，后面部分因预算截断，没有带上来）"
    return body, truncated


def _rel(root: Path | str, path: Path) -> str:
    """尽量写成 src/xxx 这种仓库内相对路径，给人看和给模型引用都清楚。"""
    for base in (Path(root), _project_src(root).parent):
        try:
            return path.resolve().relative_to(Path(base).resolve()).as_posix()
        except ValueError:
            continue
    return path.as_posix()


def _priority(path: Path, root: Path | str) -> int:
    """辅助模块的纳入优先级：策略/指标/因子实现优先，日期、合约、时钟等基础设施最后。

    预算有限时必须先装跟「策略怎么下单」有关的代码，否则像 periods.py 这种
    大块工具文件会把预算吃光，真正要审的 fill_accounting.py 反而进不来。
    """
    rel = _rel(root, path)
    if rel.startswith("src/strategy/") or rel.startswith("src/indicators/"):
        return 0
    if rel.startswith("src/factor/") or rel.startswith("src/kernel/"):
        return 1
    return 2


def _leg_brief(leg: dict[str, Any]) -> str:
    params = leg.get("params") or {}
    modules = leg.get("modules") or {}
    lines = [
        f"- 品种：{leg.get('symbol') or '—'}"
        f"｜策略：{strategy_display_name(str(leg.get('engine') or ''))}"
        f"（引擎名 {leg.get('engine') or '—'}）",
        f"- 信号周期：{leg.get('timeframe') or '—'}"
        f"｜止损周期：{leg.get('trail_timeframe') or '—'}"
        f"｜启用：{'是' if leg.get('enabled', True) else '否'}",
    ]
    if isinstance(params, dict) and params:
        lines.append("- 参数：\n```json\n" + json.dumps(params, ensure_ascii=False, indent=2) + "\n```")
    else:
        lines.append("- 参数：归档里没有记录")
    if isinstance(modules, dict) and modules:
        lines.append(
            "- 风险/止损/清仓/过滤模块：\n```json\n"
            + json.dumps(modules, ensure_ascii=False, indent=2)
            + "\n```"
        )
    else:
        lines.append("- 风险/止损/清仓/过滤模块：归档里没有记录")
    return "\n".join(lines)


def build_review_material(
    root: Path | str,
    experiment_id: str,
    *,
    max_chars: int | None = None,
) -> tuple[str, dict[str, Any]]:
    """整理审查材料。返回（材料正文, 元信息）。取不到策略腿时抛 LlmError。

    max_chars 是材料总上限，不传就用配置默认值（见 max_chars_from_cfg）。
    """
    exp_id = str(experiment_id or "").strip()
    if not exp_id:
        raise LlmError("没有指定回测归档。")
    bundle = report_archive.load_report_bundle(root, exp_id)
    leg, why = leg_from_bundle(bundle)
    if leg is None:
        raise LlmError(why or "这条归档里取不到策略腿，没法做代码级审查。")
    engine = str(leg.get("engine") or "").strip()
    engine_path = engine_source_path(root, engine)
    if engine_path is None:
        raise LlmError(f"找不到引擎「{engine or '空'}」的源码文件，没法做代码级审查。")

    sections: list[str] = []
    sections.append("# 一、待审策略腿（这份回测实际跑的那条）\n" + _leg_brief(leg))

    defaults = ENGINE_SECTION_DEFAULTS.get(engine)
    if isinstance(defaults, dict) and defaults:
        sections.append(
            "# 二、引擎出厂默认参数（src/strategy/params.py 里该引擎小节）\n```json\n"
            + json.dumps(defaults, ensure_ascii=False, indent=2)
            + "\n```"
        )

    try:
        digest = build_digest(root, exp_id)
    except Exception as exc:  # noqa: BLE001 - 摘要算不出来不该挡住代码审查
        logger.warning("生成回测摘要失败 {}: {}", exp_id, exc)
        digest = f"（回测摘要没能生成：{exc}）"

    # 先留出腿配置、默认参数、回测摘要、材料说明的位置，剩下的才分给代码。
    # 代码预算先给引擎（它才是被审的对象），剩下的再给辅助模块。
    budget = int(max_chars or DEFAULT_MAX_MATERIAL_CHARS)
    overhead = len(sections[0]) + len(sections[1] if len(sections) > 1 else "") + len(digest)
    code_budget = max(20_000, budget - overhead - FIXED_RESERVE_CHARS)
    engine_body, engine_truncated = numbered_source(engine_path, limit=code_budget)
    sections.append(
        f"# 三、策略引擎源码\n## {_rel(root, engine_path)}\n```text\n{engine_body}\n```"
    )

    included: list[str] = []
    skipped: list[str] = []
    truncated_files: list[str] = []
    if engine_truncated:
        truncated_files.append(_rel(root, engine_path))
    aux_left = max(0, code_budget - len(engine_body))
    aux_parts: list[str] = []
    for dep in sorted(local_imports(engine_path, root), key=lambda p: _priority(p, root)):
        name = _rel(root, dep)
        body, cut = numbered_source(dep)
        if aux_left <= 0 or len(body) > aux_left:
            skipped.append(name)
            continue
        aux_left -= len(body)
        included.append(name)
        if cut:
            truncated_files.append(name)
        aux_parts.append(f"## {name}\n```text\n{body}\n```")
    if aux_parts:
        sections.append(
            "# 四、引擎直接引用的策略辅助模块（策略/指标优先，预算内纳入）\n"
            + "\n\n".join(aux_parts)
        )
    else:
        sections.append("# 四、引擎直接引用的策略辅助模块\n这一段没有文件被纳入。")

    sections.append("# 五、这份回测的证据（程序算出来的，不含模型意见）\n" + digest)

    notes = [f"- 引擎文件：{_rel(root, engine_path)}"]
    if included:
        notes.append("- 已纳入的辅助模块：" + "、".join(included))
    if skipped:
        notes.append("- 因预算没纳入的模块（不代表这些代码不存在）：" + "、".join(skipped))
    if truncated_files:
        notes.append("- 被截断的文件（只带了前面部分）：" + "、".join(truncated_files))
    notes.append(f"- 材料上限 {budget} 字符，代码分到 {code_budget} 字符")
    sections.append("# 六、材料说明\n" + "\n".join(notes))

    material = "\n\n".join(sections)
    if len(material) > budget:
        material = material[:budget] + "\n\n……（材料过长，后面省略）……"
    meta = {
        "experiment_id": exp_id,
        "symbol": str(leg.get("symbol") or ""),
        "engine": engine,
        "engine_name": strategy_display_name(engine),
        "timeframe": str(leg.get("timeframe") or ""),
        "engine_file": _rel(root, engine_path),
        "aux_files": included,
        "skipped_files": skipped,
        "chars": len(material),
    }
    return material, meta


def review_strategy_code(
    material: str,
    *,
    cfg: dict[str, Any] | None = None,
    api_key: str | None = None,
    opener: Any = None,
) -> str:
    """把材料交给大模型做代码级审查，返回模型的文字。失败抛 LlmError。"""
    body = str(material or "").strip()
    if not body:
        raise LlmError("还没有审查材料。请先选一份回测归档。")
    return run_skill(
        strategy_code_review.SKILL_ID,
        strategy_code_review.user_prompt(body),
        cfg=cfg,
        api_key=api_key,
        opener=opener,
    )


def _safe_name(text: str) -> str:
    keep = [ch for ch in str(text or "") if ch not in '\\/:*?"<>|']
    return "".join(keep).strip() or "unknown"


def review_folder(root: Path | str) -> Path:
    """审查结果的存放目录。和回测 AI 分析一样，放在 data 下，不污染仓库。"""
    return Path(root) / "data" / "strategy_reviews"


def save_review(
    root: Path | str,
    experiment_id: str,
    engine: str,
    text: str,
    *,
    meta: dict[str, Any] | None = None,
) -> Path:
    """把审查结果写成 md，返回文件路径。"""
    folder = review_folder(root)
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{_safe_name(experiment_id)}__{_safe_name(engine)}.md"
    path = folder / name
    info = meta or {}
    head = [
        f"# 策略代码级审查：{info.get('engine_name') or engine}",
        "",
        f"- 实验编号：{experiment_id}",
        f"- 品种/周期：{info.get('symbol') or '—'} / {info.get('timeframe') or '—'}",
        f"- 引擎源码：{info.get('engine_file') or '—'}",
        f"- 生成时间：{datetime.now().isoformat(timespec='seconds')}",
        "- 说明：模型意见，不是下单指令；审查材料中的代码行号对应生成时刻的文件。",
        "",
        "---",
        "",
    ]
    path.write_text("\n".join(head) + str(text or "").strip() + "\n", encoding="utf-8")
    return path
