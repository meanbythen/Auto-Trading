"""
配置加载模块
功能：只读、只写 YAML。密码文件也在这里读，但不把密码填进交易配置。
原理：业务参数写在 config.yaml；敏感信息与主配置分离。
账号注册表、密码填入、策略整理、品种表、K 线缓存不在这里做，
那些在 config_assemble.py，只在启动、保存和连柜台前调用。
这样「读一份字典」不会把策略和行情模块拉进来。
"""

from __future__ import annotations

import copy
import shutil
from pathlib import Path
from typing import Any

import yaml
from loguru import logger

from src.utils.jsonio import replace_with_retry
from src.utils.paths import project_root, resource_root


def _project_root() -> Path:
    """返回可读写项目根目录（源码仓 / exe 旁）。"""
    return project_root()


def _drop_dead_keys(cfg: dict[str, Any]) -> None:
    """
    丢掉代码从不读取的旧键，加载和保存都清一次。

    strategy.enabled：策略启停早已由 engine 决定；
    account.note：早期给人写备注用的字段，程序不读。
    """
    strategy = cfg.get("strategy")
    if isinstance(strategy, dict):
        strategy.pop("enabled", None)
    account = cfg.get("account")
    if isinstance(account, dict):
        account.pop("note", None)


_CTP_RUNTIME_KEYS = {
    "resolved_auth_code",
    "resolved_password",
    "resolved_sim_password",
    "resolved_live_password",
    # 账号注册表每次启动会重新物化，不写回配置文件。
    "account_id",
    "connection_id",
    "environment",
    "status",
}


def _strip_ctp_runtime(ctp: dict[str, Any]) -> dict[str, Any]:
    """保存时去掉内存里的密码和认证码，ctp_profiles 同样处理。"""
    cleaned: dict[str, Any] = {}
    for key, value in ctp.items():
        if key in _CTP_RUNTIME_KEYS:
            continue
        if key in {"sim", "live", "ctp_profiles"} and isinstance(value, dict):
            if key == "ctp_profiles":
                cleaned[key] = {
                    name: (
                        {inner: inner_val for inner, inner_val in item.items() if inner not in _CTP_RUNTIME_KEYS}
                        if isinstance(item, dict)
                        else item
                    )
                    for name, item in value.items()
                }
            else:
                cleaned[key] = {inner: inner_val for inner, inner_val in value.items() if inner not in _CTP_RUNTIME_KEYS}
        else:
            cleaned[key] = value
    return cleaned


def ensure_runtime_layout() -> Path:
    """
    打包后首次运行：把内置示例配置/模板拷到 exe 旁边（可改可写）。

    返回:
        项目根目录
    """
    root = project_root()
    res = resource_root()
    # 需要落在 exe 旁的目录（reviews 给收盘复盘存 txt/json，rules 给自定义规则策略，
    # plugins 给打包版外置策略插件：PyInstaller 不保留 .py 源码）
    for name in ("config", "config/rules", "data", "data/reviews", "logs", "strategies", "plugins"):
        (root / name).mkdir(parents=True, exist_ok=True)

    # 从打包资源复制缺省文件（不覆盖用户已有配置）
    pairs = [
        ("config/config.example.yaml", "config/config.example.yaml"),
        ("config/全品种备查.txt", "config/全品种备查.txt"),
        # 保证金/乘数只认这张总表，首次运行必须落到 exe 旁的 config 目录。
        ("config/品种与合约.xlsx", "config/品种与合约.xlsx"),
        # 优化参数表：网格档位和中文名都在这里，打包后落在 exe 旁方便直接改。
        ("config/优化参数.xlsx", "config/优化参数.xlsx"),
        # 自定义规则模板：rule_dsl 引擎的出厂规则，用户复制一份改成自己的。
        ("config/rules", "config/rules"),
        ("strategies", "strategies"),
        ("README.md", "README.md"),
        ("CHANGELOG.md", "CHANGELOG.md"),
        ("VERSION", "VERSION"),
    ]
    # 主力合约表：回测按它的「主力时段」自动换月。年份换了也不必改代码，按文件名拷过去。
    for table in sorted((res / "config").glob("*主力合约表*.xlsx")):
        pairs.append((f"config/{table.name}", f"config/{table.name}"))
    for src_rel, dst_rel in pairs:
        src = res / src_rel
        dst = root / dst_rel
        if not src.exists():
            continue
        if src.is_dir():
            if not dst.exists() or not any(dst.iterdir()):
                shutil.copytree(src, dst, dirs_exist_ok=True)
            elif src_rel == "config/rules":
                # 升级时补上新增的出厂规则模板（新模板会直接出现在策略下拉里）；
                # 用户改过的同名文件一律不动。
                for item in src.glob("*.yaml"):
                    target = dst / item.name
                    if not target.exists():
                        shutil.copy2(item, target)
        elif not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    cfg_path = root / "config" / "config.yaml"
    example = root / "config" / "config.example.yaml"
    # 也尝试从资源直接拿 example
    if not example.exists():
        bundled = res / "config" / "config.example.yaml"
        if bundled.exists():
            shutil.copy2(bundled, example)
    if not cfg_path.exists() and example.exists():
        shutil.copy2(example, cfg_path)
        logger.info("首次运行：已生成 config/config.yaml（来自示例，请按需修改）")
    return root


def secrets_path() -> Path:
    """本地密钥文件路径（gitignore）。"""
    return _project_root() / "config" / "secrets.local.yaml"


def load_secrets() -> dict[str, Any]:
    """读取本地密钥；不存在则返回空字典。"""
    path = secrets_path()
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return data if isinstance(data, dict) else {}


def save_secrets(password: str = "", extra: dict[str, Any] | None = None) -> Path:
    """
    保存本地密钥。

    参数:
        password: 交易密码（可空表示不改已有密码）
        extra: 其它可存本地的敏感项
    """
    path = secrets_path()
    data = load_secrets()
    if password != "":
        data["password"] = password
    if extra:
        data.update(extra)
    text = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return path
    path.write_text(text, encoding="utf-8")
    logger.info("本地密钥已保存: {}", path)
    return path


def _mapping_paths(data: Any, prefix: str = "") -> set[str]:
    """把嵌套字典展开成「a.b.c」键路径集合；只看键，不看值。"""
    if not isinstance(data, dict):
        return set()
    paths: set[str] = set()
    for key, value in data.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        paths.add(path)
        paths |= _mapping_paths(value, path)
    return paths


# 键由用户或品种表动态决定的小节，天然和示例配置不同，不参与键名比对。
_DYNAMIC_KEY_PREFIXES = (
    "data.symbol_map",
    "risk.contracts",
    # 档案由账号注册表物化，档案名和字段都是程序生成的，不参与键名比对。
    "trade.ctp.ctp_profiles",
)

# 策略引擎专属参数节：每个引擎（ema_swing / turtle / atr_rsi / ...）有自己的子节，
# example.yaml 不枚举所有引擎参数。但 strategy 顶层键（engine / timeframe / typo）
# 必须参与 diff，拼错如 strategy.typo 要能被检出。所以用引擎名白名单精确跳过。
_STRATEGY_ENGINE_NAMES: set[str] = {
    # 主力引擎
    "daily_body", "keltner", "turtle", "multi_tf", "multi_vote",
    "dual_ma", "ema_swing", "bollinger", "liq_stop", "kelly_break",
    "sar_trend", "multi_factor", "swing_box", "dual_thrust", "atr_rsi",
    "dual_fractal", "rule_dsl", "expr_rule", "spread_rule",
    "option_long", "option_hedge",
    # 旧引擎名 / 别名
    "trend_follow", "supertrend", "swing_trend", "dual_donchian",
    "st", "ma_cross", "boll", "bollinger_break", "sar", "parabolic_sar",
    "multi", "cta", "macd_swing", "factor_expr",
}

# 启动时写入的运行时键：不在示例里，也不该算用户拼错。
_RUNTIME_KEY_PATHS = {"trade.ctp.account_id", "trade.ctp.environment"}


def _is_ignored_path(path: str) -> bool:
    """运行时字段、动态小节、策略引擎专属参数节跳过。"""
    if path.split(".", 1)[0].startswith("_"):
        return True
    if path in _RUNTIME_KEY_PATHS:
        return True
    # 策略引擎专属参数节：strategy.ema_swing / strategy.ema_swing.adx_flat / ...
    # 但不跳过 strategy.engine / strategy.timeframe / strategy.typo 等顶层键。
    if path.startswith("strategy."):
        parts = path.split(".", 2)
        if len(parts) >= 2 and parts[1] in _STRATEGY_ENGINE_NAMES:
            return True
    return any(path == prefix or path.startswith(f"{prefix}.") for prefix in _DYNAMIC_KEY_PREFIXES)


def diff_config_keys(cfg: dict[str, Any], example: dict[str, Any]) -> tuple[list[str], list[str]]:
    """
    比对用户配置与示例配置的键名，返回 (未知键, 缺失键)。

    值是用户自己的，不比较；只找多写、少写、拼错的键。
    """
    got = {path for path in _mapping_paths(cfg) if not _is_ignored_path(path)}
    want = {path for path in _mapping_paths(example) if not _is_ignored_path(path)}
    return sorted(got - want), sorted(want - got)


def find_duplicate_keys(text: str) -> list[str]:
    """
    找出 YAML 同一层重复出现的键，返回「a.b」路径。

    yaml.safe_load 遇到重复键不报错，后写的直接覆盖前面的；这里只负责点名，不改变解析结果。
    文本解析失败时返回空列表，交给后续 safe_load 报真正的语法错误。
    """
    try:
        root = yaml.compose(text)
    except yaml.YAMLError:
        return []
    found: list[str] = []

    def walk(node: yaml.Node, prefix: str) -> None:
        if isinstance(node, yaml.MappingNode):
            seen: set[str] = set()
            for key_node, value_node in node.value:
                if not isinstance(key_node, yaml.ScalarNode):
                    continue
                key = str(key_node.value)
                path = f"{prefix}.{key}" if prefix else key
                if key in seen:
                    found.append(path)
                seen.add(key)
                walk(value_node, path)
        elif isinstance(node, yaml.SequenceNode):
            for item in node.value:
                walk(item, prefix)

    if root is not None:
        walk(root, "")
    return found


def _preview_keys(paths: list[str], limit: int = 8) -> str:
    """告警里只列前几个键，剩下的写个数，避免刷屏。"""
    shown = "、".join(paths[:limit])
    if len(paths) > limit:
        return f"{shown} 等 {len(paths)} 个"
    return shown


# 启动会多次 load_config，同一份未知键只告警一次，避免日志连打两行。
_last_unknown_config_keys: tuple[str, ...] | None = None


def _warn_config_key_diff(cfg: dict[str, Any], example: Path) -> None:
    """
    和 config.example.yaml 对键名，不中断加载。

    多写的键可能拼错或已废弃，记 warning；
    少写的键一律按程序默认值处理，属于正常裁剪，只在 debug 里提示。
    """
    global _last_unknown_config_keys
    try:
        with example.open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except OSError as exc:
        logger.debug("读示例配置失败，跳过键名校验: {}", exc)
        return
    if not isinstance(data, dict):
        return
    unknown, missing = diff_config_keys(cfg, data)
    if unknown:
        stamp = tuple(unknown)
        if stamp != _last_unknown_config_keys:
            _last_unknown_config_keys = stamp
            logger.warning("配置里有示例没有的键（可能拼错或已废弃）: {}", _preview_keys(unknown))
    if missing:
        logger.debug("配置缺少示例里的键，按程序默认值处理: {}", _preview_keys(missing))


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """
    只读取配置文件，返回字典。

    不填密码，不读账号注册表，不整理策略，不打开品种表，不改 K 线缓存。
    要拿到能启动、能连柜台的那一份，用 config_assemble.load_runtime_config。
    配置被裁剪或缺键时，仍默认 dry_run=True，避免一份不完整的文件被当成实盘。
    """
    root = ensure_runtime_layout()
    path = Path(config_path) if config_path else root / "config" / "config.yaml"
    example = root / "config" / "config.example.yaml"

    if not path.exists():
        logger.warning("未找到 {}，临时使用 {}", path, example)
        path = example

    text = path.read_text(encoding="utf-8")
    # 同一层写了两次的键，yaml 后写的会静默覆盖前面的；这里先点名，方便对照。
    for dup in find_duplicate_keys(text):
        logger.warning("配置里有重复键 {}（同一层写了两次，后写的生效）: {}", dup, path)
    cfg: dict[str, Any] = yaml.safe_load(text) or {}

    # 和示例配置对键名：多写/少写只告警，不阻断加载（旧配置仍可用）。
    if path != example:
        _warn_config_key_diff(cfg, example)

    # 最后一道保险：配置被裁剪或缺键时按模拟处理，绝不默认走实盘。
    cfg.setdefault("dry_run", True)

    cfg["_project_root"] = str(root)
    cfg["_config_path"] = str(path)
    return cfg


def save_config(cfg: dict[str, Any], config_path: str | Path | None = None) -> Path:
    """
    把配置写回 YAML。只写文件，不整理策略，也不读品种表。

    启动和界面保存要先整理再写，请用 config_assemble.save_runtime_config。
    不写入 resolved_password / _project_root 等运行时字段。
    """
    root = _project_root()
    path = Path(config_path) if config_path else Path(cfg.get("_config_path") or root / "config" / "config.yaml")
    # 缺 config.yaml 时 load_config 会临时读 config.example.yaml；保存不能把示例模板改掉，
    # 这种情况一律写回正式的 config.yaml。
    if path.name == "config.example.yaml":
        path = root / "config" / "config.yaml"

    # 只改准备写盘的副本。trade 是嵌套字典，浅拷贝后若直接改 ctp，会把内存里的认证码一并清掉。
    dump = {k: v for k, v in cfg.items() if not str(k).startswith("_")}
    risk_dump = dump.get("risk")
    if isinstance(risk_dump, dict):
        dump["risk"] = dict(risk_dump)
        dump["risk"].pop("max_position", None)
        risk_dump = dump["risk"]
    _drop_dead_keys(dump)
    if "account" in dump and isinstance(dump["account"], dict):
        dump["account"] = {
            k: v
            for k, v in dump["account"].items()
            if k not in {"resolved_password", "_from_active_account"}
        }
    trade_dump = dump.get("trade")
    if isinstance(trade_dump, dict):
        trade_dump = dict(trade_dump)
        dump["trade"] = trade_dump
        if isinstance(trade_dump.get("ctp"), dict):
            trade_dump["ctp"] = _strip_ctp_runtime(trade_dump["ctp"])

    text = yaml.safe_dump(dump, allow_unicode=True, sort_keys=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return path
    # 先写临时文件再原子替换：写到一半断电/崩溃时，原配置仍是完整的一份。
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        replace_with_retry(tmp, path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    logger.info("配置已保存: {}", path)
    return path


def _deep_merge(global_box: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """递归深合并 override → global_box，override 里的叶子值覆盖全局值。"""
    for key, ov in override.items():
        if key in global_box and isinstance(global_box[key], dict) and isinstance(ov, dict):
            _deep_merge(global_box[key], ov)
        else:
            global_box[key] = copy.deepcopy(ov)
    return global_box


def merge_symbol_override(cfg: dict[str, Any], symbol: str | None) -> dict[str, Any]:
    """
    按品种合并 per_symbol 参数覆盖层，返回深拷贝后的 cfg。

    config.yaml 结构：
        strategy:
          engine: ema_swing         # 全局默认
          ema_swing:                # 全局默认参数
            use_slope_filter: False
          per_symbol:               # ← 新增
            fu0:
              ema_swing:
                use_slope_filter: True   # 覆盖 fu0 的 ema_swing
            lh0:
              ...                    # 不写则自动用全局

    返回值：深拷贝 cfg + 按 symbol 合并 per_symbol[symbol] 覆盖层。
    如果 symbol 为空、per_symbol 不存在、或 symbol 不在 per_symbol 里，
    直接返回深拷贝（不做任何改动）。
    """
    merged = copy.deepcopy(cfg)
    if not symbol:
        return merged

    st = merged.get("strategy") or {}
    if not isinstance(st, dict):
        return merged

    per_symbol = st.get("per_symbol") or {}
    if not isinstance(per_symbol, dict):
        return merged

    # symbol 可能是具体合约（fu2703）也可能是主力代号（fu0）
    # per_symbol 键允许两种：具体合约 or 主力代号。优先精确匹配，其次品种前缀匹配。
    sym_key = str(symbol).strip()

    override: dict[str, Any] | None = None
    if sym_key in per_symbol and isinstance(per_symbol[sym_key], dict):
        override = per_symbol[sym_key]
    else:
        # 品种前缀匹配：per_symbol 里写 fu0，symbol 传 fu2703 也能匹配
        letters_only = "".join(ch for ch in sym_key if ch.isalpha())
        if letters_only:
            for k, v in per_symbol.items():
                k_str = str(k).strip()
                k_letters = "".join(ch for ch in k_str if ch.isalpha())
                if letters_only.lower() == k_letters.lower() and isinstance(v, dict):
                    override = v
                    break

    if not override:
        return merged

    # 研究页「强制关闭乖离」只写了旧勾选。策略现在只认上限，这里顺手把上限写成 0。
    ema_ov = override.get("ema_swing")
    if isinstance(ema_ov, dict) and "use_bias_filter" in ema_ov and "max_entry_bias_atr" not in ema_ov:
        if ema_ov.get("use_bias_filter") is False:
            ema_ov = dict(ema_ov)
            ema_ov["max_entry_bias_atr"] = 0
            override = dict(override)
            override["ema_swing"] = ema_ov

    # 深合并：override 里的每个顶层键（ema_swing / timeframes / ...）
    # 都覆盖 strategy 下同名键
    for key, ov in override.items():
        if key in st and isinstance(st[key], dict) and isinstance(ov, dict):
            _deep_merge(st[key], ov)
        else:
            st[key] = copy.deepcopy(ov)

    return merged
