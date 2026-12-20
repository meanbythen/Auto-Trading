"""
策略优化的大模型顾问。

功能：一轮穷举或遗传跑完后，只把训练段成绩交给模型，请它建议下一轮搜哪里。
原理：模型不给参数打分，也看不到检验段、冻结半年和多品种验收。
      人确认后，程序把建议收成原来档位的子集，再交给原来的搜索算法。
      写入仍走原来的检验。模型不能改配置，也不能下单。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.llm.errors import LlmError
from src.llm.service import run_skill
from src.llm.skills import optimize_guide as guide_skill
from src.review.llm_comment import redact_for_model

# 模型回答的开头。没有这句时，程序会补上，避免被当成写入指令。
ADVICE_MARK = "这是建议，不是写入配置"
# 发给模型的试验条数。太多会又长又吵，靠前的训练成绩已经够看出方向。
_TOP_TRIALS = 24
# 训练成绩里允许出门的字段。检验、冻结、多品种都不在这里。
_TRAIN_FIELDS = ("net_pnl", "trades", "win_rate", "max_drawdown", "profit_factor")


class OptimizeGuideError(LlmError):
    """建议失败或读不懂。上一轮优化结果保持不动。"""


@dataclass
class GuidePlan:
    """模型建议收成程序能执行的下一轮范围。"""

    keep: dict[str, list[Any]] = field(default_factory=dict)
    skip_rules: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def context_path(root: Path | str) -> Path:
    """上一轮给顾问看的训练段材料。不含检验段和冻结半年。"""
    return Path(root) / "data" / "optimize_guide_context.json"


def train_only_trials(trials: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """
    从优化试验里只留下训练段成绩。

    原理：优化打分本来就只在训练段上做。这里再剥一层，避免以后有人把检验字段塞进试验记录。
    """
    kept: list[dict[str, Any]] = []
    for row in trials or []:
        if not isinstance(row, dict):
            continue
        params = row.get("params")
        if not isinstance(params, dict) or not params:
            continue
        perf = row.get("performance") if isinstance(row.get("performance"), dict) else {}
        item: dict[str, Any] = {
            "params": dict(params),
            "score": float(row.get("score") or -999),
            "performance": {key: perf.get(key) for key in _TRAIN_FIELDS if key in perf},
        }
        if row.get("error"):
            item["error"] = "这组训练回测失败"
        kept.append(item)
    kept.sort(key=lambda item: float(item.get("score") or -999), reverse=True)
    return kept


def save_guide_context(root: Path | str, payload: dict[str, Any]) -> Path:
    """保存训练段材料，方便关掉窗口后再请模型建议。不写检验成绩。"""
    path = context_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    safe = {
        "engine": str(payload.get("engine") or ""),
        "symbol": str(payload.get("symbol") or ""),
        "depth": str(payload.get("depth") or ""),
        "mode": str(payload.get("mode") or ""),
        "algorithm": str(payload.get("algorithm") or ""),
        "timeframe": str(payload.get("timeframe") or ""),
        "grid": payload.get("grid") or {},
        "best_params": payload.get("best_params") or {},
        "trials": train_only_trials(list(payload.get("trials") or [])),
    }
    path.write_text(json.dumps(safe, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_guide_context(root: Path | str) -> dict[str, Any]:
    """读回上一轮训练段材料。没有或坏了就当还没跑过。"""
    path = context_path(root)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _label_of(key: str) -> str:
    from src.backtest.optimizer import param_label

    return param_label(key)


def _show_value(key: str, value: Any) -> str:
    from src.backtest.optimizer import format_param_value

    return format_param_value(key, value)


def _same_value(left: Any, right: Any) -> bool:
    """档位比较。数字 10 和 10.0 算同一档，开关按真假比。"""
    if isinstance(left, bool) or isinstance(right, bool):
        # 开关只认真假。文字「true」和「是」在后面的字符串比较里再对。
        if isinstance(left, bool) and isinstance(right, bool):
            return left is right
    if left == right:
        return True
    try:
        return float(left) == float(right)
    except (TypeError, ValueError):
        return str(left).strip().lower() == str(right).strip().lower()


def build_train_brief(context: dict[str, Any]) -> str:
    """
    组成发给模型的训练段摘要。

    只写旋钮、档位、训练得分和训练成绩。不写检验段、最终半年、多品种和能不能写入。
    """
    grid = context.get("grid") if isinstance(context.get("grid"), dict) else {}
    trials = train_only_trials(list(context.get("trials") or []))
    if not grid or not trials:
        raise OptimizeGuideError("还没有一轮训练段成绩。请先点「开始策略优化」。")

    lines = [
        f"合约 {context.get('symbol') or ''}",
        f"策略 {context.get('engine') or ''}",
        f"信号周期 {context.get('timeframe') or ''}",
        f"搜索深度 {context.get('depth') or ''}",
        f"上一轮算法 {context.get('algorithm') or ''}",
        "下面的得分和盈亏都只来自训练段。",
        "",
        "参数和取值范围：",
    ]
    for key, values in grid.items():
        shown = "、".join(_show_value(str(key), value) for value in list(values or []))
        lines.append(f"- {_label_of(str(key))}（{key}）: {shown}")

    lines.append("")
    lines.append("每个档位在训练段上的情况：")
    for key, values in grid.items():
        lines.append(f"{_label_of(str(key))}：")
        for value in list(values or []):
            scores = [
                float(row.get("score") or -999)
                for row in trials
                if _same_value((row.get("params") or {}).get(key), value) and float(row.get("score") or -999) > -100
            ]
            if not scores:
                lines.append(f"  - {_show_value(str(key), value)}: 这一轮没有有效训练成绩")
                continue
            ordered = sorted(scores)
            mid = ordered[len(ordered) // 2]
            lines.append(
                f"  - {_show_value(str(key), value)}: 试了 {len(scores)} 次，"
                f"最好训练得分 {max(scores):.3f}，中间训练得分 {mid:.3f}"
            )

    lines.append("")
    lines.append("训练段得分靠前的几组：")
    for index, row in enumerate(trials[:_TOP_TRIALS], 1):
        perf = row.get("performance") or {}
        params = row.get("params") or {}
        shown = "；".join(f"{_label_of(str(key))}={_show_value(str(key), value)}" for key, value in params.items())
        lines.append(
            f"#{index} 训练得分 {float(row.get('score') or 0):.3f}，"
            f"训练净盈亏 {float(perf.get('net_pnl') or 0):.0f}，"
            f"训练成交 {int(perf.get('trades') or 0)} 笔，"
            f"训练回撤 {float(perf.get('max_drawdown') or 0):.0f} | {shown}"
        )
    # 摘要里若误带了账号或密钥样式，出门前隐去。价格和参数数字不在这些词后面。
    return redact_for_model("\n".join(lines))


def ask_optimize_guide(
    context: dict[str, Any],
    *,
    cfg: dict[str, Any] | None = None,
    api_key: str | None = None,
    opener: Any = None,
    store: Any = None,
) -> str:
    """
    手动请模型根据训练段摘要给出下一轮建议。

    失败抛错。调用方应保留上一轮优化结果。
    """
    brief = build_train_brief(context)
    try:
        text = run_skill(
            guide_skill.SKILL_ID,
            guide_skill.user_prompt(brief),
            cfg=cfg,
            api_key=api_key,
            opener=opener,
            store=store,
        )
    except LlmError as exc:
        raise OptimizeGuideError(str(exc)) from exc
    opinion = str(text or "").strip()
    if not opinion:
        raise OptimizeGuideError("模型没有返回建议。上一轮优化结果还在。")
    if ADVICE_MARK not in opinion:
        opinion = ADVICE_MARK + "。\n" + opinion
    return opinion


def _split_values(text: str) -> list[str]:
    """把「10, 15、20」拆成各个档位文字。"""
    parts = re.split(r"[,，、/]|和", str(text or ""))
    return [part.strip() for part in parts if part.strip()]


def _match_key(token: str, grid: dict[str, list[Any]]) -> str:
    """中文名或内部名对回网格里的旋钮。对不上就返回空。"""
    raw = str(token or "").strip()
    raw = re.sub(r"[（(].*?[）)]", "", raw).strip()
    if raw in grid:
        return raw
    for key in grid:
        if _label_of(str(key)) == raw:
            return str(key)
    return ""


def _match_choice(key: str, token: str, choices: list[Any]) -> Any | None:
    """模型写的档位必须能对上原来的取值。对不上就丢掉，不发明新数字。"""
    text = str(token or "").strip()
    text = re.sub(r"（[^）]*）", "", text).strip()
    for value in choices:
        if _same_value(value, text):
            return value
        shown = _show_value(key, value)
        shown_plain = re.sub(r"（[^）]*）", "", shown).strip()
        if text == shown or text == shown_plain:
            return value
    return None


def _section(text: str, start: str, ends: tuple[str, ...]) -> str:
    """取出两个标题之间的正文。"""
    body = str(text or "")
    pos = body.find(start)
    if pos < 0:
        return ""
    rest = body[pos + len(start) :]
    cut = len(rest)
    for end in ends:
        found = rest.find(end)
        if 0 <= found < cut:
            cut = found
    return rest[:cut]


def parse_advice(text: str, grid: dict[str, list[Any]]) -> GuidePlan:
    """
    把模型建议收成下一轮档位。

    只接受原来网格里已有的旋钮和档位。一个旋钮都对不上时，不能开始第二轮。
    """
    if not grid:
        raise OptimizeGuideError("没有上一轮的参数范围，不能按建议再搜。")
    keep_text = _section(text, "下一轮保留的旋钮", ("不要再试的组合", "说明"))
    skip_text = _section(text, "不要再试的组合", ("说明",))
    plan = GuidePlan()
    for raw_line in keep_text.splitlines():
        line = raw_line.strip().lstrip("-•* ").strip()
        if not line or line in {"无", "没有"}:
            continue
        if ":" in line or "：" in line:
            left, right = re.split(r"[:：]", line, maxsplit=1)
        elif "=" in line:
            left, right = line.split("=", 1)
        else:
            continue
        key = _match_key(left, grid)
        if not key:
            plan.notes.append(f"建议里的「{left.strip()}」不是这一轮的旋钮，已忽略。")
            continue
        picked: list[Any] = []
        for token in _split_values(right):
            value = _match_choice(key, token, list(grid.get(key) or []))
            if value is None:
                plan.notes.append(f"{_label_of(key)} 的「{token}」不在原来的档位里，已忽略。")
                continue
            if not any(_same_value(value, old) for old in picked):
                picked.append(value)
        if picked:
            plan.keep[key] = picked
        else:
            plan.notes.append(f"{_label_of(key)} 没有对上原来的档位，下一轮仍用原来的全部档位。")
            plan.keep[key] = list(grid.get(key) or [])

    if not plan.keep:
        raise OptimizeGuideError("建议里没有读出可以保留的旋钮。请再点一次，或仍按原来的范围搜索。")

    for raw_line in skip_text.splitlines():
        line = raw_line.strip().lstrip("-•* ").strip()
        if not line or line in {"无", "没有", "无。"}:
            continue
        rule: dict[str, Any] = {}
        for piece in re.split(r"且|并且|,|，", line):
            piece = piece.strip()
            if not piece or "=" not in piece and "＝" not in piece:
                continue
            left, right = re.split(r"[=＝]", piece, maxsplit=1)
            key = _match_key(left, grid)
            if not key:
                continue
            value = _match_choice(key, right, list(grid.get(key) or []))
            if value is None:
                continue
            rule[key] = value
        if rule:
            plan.skip_rules.append(rule)
    return plan


def narrow_grid(
    grid: dict[str, list[Any]],
    plan: GuidePlan,
    pinned: dict[str, Any] | None = None,
) -> dict[str, list[Any]]:
    """
    做出第二轮真正要搜的网格。

    模型点名的旋钮只留它选中的档。没点名的旋钮钉在上一轮训练得分最高的那一档，
    避免第二轮悄悄改回配置页上的旧值。
    """
    pinned = pinned or {}
    narrowed: dict[str, list[Any]] = {}
    for key, values in grid.items():
        if key in plan.keep and plan.keep[key]:
            narrowed[key] = list(plan.keep[key])
            continue
        if key in pinned:
            narrowed[key] = [pinned[key]]
            plan.notes.append(f"{_label_of(str(key))} 这轮不再搜索，固定为 {_show_value(str(key), pinned[key])}。")
            continue
        narrowed[key] = list(values or [])
    return narrowed


def describe_plan(grid: dict[str, list[Any]], plan: GuidePlan) -> str:
    """给人看的第二轮范围，确认框里用。"""
    lines = ["第二轮只在这些档位里搜索："]
    total = 1
    for key, values in grid.items():
        total *= max(len(values), 1)
        shown = "、".join(_show_value(str(key), value) for value in values)
        lines.append(f"- {_label_of(str(key))}：{shown}")
    lines.append(f"理论组合约 {total} 组。")
    if plan.skip_rules:
        lines.append(f"另外有 {len(plan.skip_rules)} 条组合不再试。")
    lines.extend(plan.notes)
    lines.append("检验段、冻结的最后半年和多品种验收仍按原来的规则。模型不会写入配置，也不会下单。")
    return "\n".join(lines)
