"""
配置加载模块
功能：读取 YAML 配置；密码优先环境变量，其次本地 secrets.local.yaml（不进 git）。
原理：业务参数写在 config.yaml；敏感信息与主配置分离，图形界面可改账号密码。
"""

from __future__ import annotations

import copy
import os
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


def _read_ctp_secret(env_name: str, secrets: dict[str, Any], *fallbacks: str) -> str:
    """
    密码/认证码：环境变量 > Windows 凭据库（DPAPI）> secrets.local.yaml 同名小写键。

    找不到时返回空串。读到了就同步进环境变量，方便其它模块直接读。
    """
    name = str(env_name or "").strip()
    if name:
        value = os.environ.get(name, "")
        if value:
            return value
        # 迁移到凭据库的密钥：只查 DPAPI 和推导出的环境变量名，
        # 旧文件里的别名（例如把 GUI 密码借给实盘）仍交给下面的旧逻辑判断。
        try:
            from src.utils.secret_store import default_store, ref_for_env

            value = default_store().resolve(ref_for_env(name))
        except Exception as exc:  # noqa: BLE001 - 密钥库坏不能拦住启动
            logger.warning("凭据库读取失败，继续用环境变量/本地密钥: {}", exc)
            value = ""
        if value:
            os.environ[name] = value
            return value
    for key in (name.lower(), *fallbacks):
        if not key:
            continue
        value = str(secrets.get(key, "") or "")
        if value:
            if name:
                os.environ[name] = value
            return value
    return ""


def inject_ctp_secrets(cfg: dict[str, Any], secrets: dict[str, Any] | None = None) -> None:
    """
    把密码和认证码填进内存配置。不写磁盘、不打日志。

    启动常驻会先保存配置；保存必须把密钥从文件里拿掉。
    以前保存会把内存里那一份也清掉，停掉再开常驻就会报「缺少认证码」。
    连柜台前再调用一次，密钥仍从环境变量或 secrets.local.yaml 读。
    """
    box = secrets if secrets is not None else load_secrets()
    pwd_env = str((cfg.get("account") or {}).get("password_env") or "FUTURES_PASSWORD")
    password = os.environ.get(pwd_env, "")
    if not password:
        password = str(box.get("password", "") or "")
        if password:
            os.environ[pwd_env] = password
    account = cfg.setdefault("account", {})
    if not isinstance(account, dict):
        return
    # 当前账号是 GUI 时，密码只认注册表里的账号；不再从旧环境变量/旧文件补，
    # 否则切换账号后会残留上一个账号的密码。
    if bool(account.get("_from_active_account")):
        password = str(account.get("resolved_password") or "")
    elif not str(account.get("resolved_password") or "").strip():
        account["resolved_password"] = password
    else:
        password = str(account.get("resolved_password") or "")

    trade = cfg.setdefault("trade", {})
    if not isinstance(trade, dict):
        return
    ctp = trade.setdefault("ctp", {})
    if not isinstance(ctp, dict):
        return
    from src.trader.ctp_profile import (
        DEFAULT_AUTH_CODE_ENV,
        DEFAULT_LIVE_PASSWORD_ENV,
        DEFAULT_SIM_PASSWORD_ENV,
    )

    auth_env = str(ctp.get("auth_code_env") or DEFAULT_AUTH_CODE_ENV)
    if not str(ctp.get("resolved_auth_code") or "").strip():
        ctp["resolved_auth_code"] = _read_ctp_secret(auth_env, box)
    ctp_password = _read_ctp_secret(DEFAULT_SIM_PASSWORD_ENV, box, "ctp_password")
    live_password = _read_ctp_secret(DEFAULT_LIVE_PASSWORD_ENV, box, "ctp_live_password")
    if not live_password:
        live_password = password
    if not str(ctp.get("resolved_sim_password") or "").strip():
        ctp["resolved_sim_password"] = ctp_password
    if not str(ctp.get("resolved_live_password") or "").strip():
        ctp["resolved_live_password"] = live_password
    if not str(ctp.get("resolved_password") or "").strip():
        ctp["resolved_password"] = ctp_password
    profiles = ctp.get("ctp_profiles")
    if not isinstance(profiles, dict):
        return
    for item in profiles.values():
        if not isinstance(item, dict):
            continue
        kind_value = item.get("kind")
        if kind_value is None:
            kind_value = ctp.get("account_kind")
        live_profile = _same_kind(kind_value, "live")
        item_env = str(
            item.get("password_env")
            or (DEFAULT_LIVE_PASSWORD_ENV if live_profile else DEFAULT_SIM_PASSWORD_ENV)
        )
        pwd = _read_ctp_secret(item_env, box)
        if not pwd and live_profile:
            pwd = live_password or password
        if not str(item.get("resolved_password") or "").strip():
            item["resolved_password"] = pwd
        code_env = item.get("auth_code_env")
        if code_env is None:
            code_env = auth_env
        code_env = str(code_env or "")
        if not str(item.get("resolved_auth_code") or "").strip():
            item["resolved_auth_code"] = _read_ctp_secret(code_env, box) if code_env else ""


def _same_kind(value: Any, kind: str) -> bool:
    """配置里的 kind 可能是 live / 真实账号 / real。"""
    text = str(value or "").strip().lower()
    if kind == "live":
        return text in {"live", "real", "prod", "实盘", "真实", "真实账号"}
    return text not in {"live", "real", "prod", "实盘", "真实", "真实账号"}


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


def load_config(
    config_path: str | Path | None = None,
    *,
    apply_universe: bool = True,
) -> dict[str, Any]:
    """
    加载配置文件。

    apply_universe=False 时不读品种表。保存前只合并同花顺坐标时用，避免又打开一遍 Excel。
    返回:
        解析后的字典；含 resolved_password（环境变量 > secrets.local.yaml）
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

    secrets = load_secrets()
    # 账号注册表（config/accounts.yaml）：首次缺失时从旧 ctp_profiles 迁移，之后物化成
    # trade.ctp.ctp_profiles。注册表坏或不存在时原样返回，旧配置照样能启动。
    try:
        from src.account.registry import apply_account_registry

        apply_account_registry(root, cfg, secrets)
        # 选过账号时，执行通道 / 柜台 / 账本都跟当前账号走（单一入口）。
        from src.account.session import apply_active_session

        apply_active_session(root, cfg, secrets)
        # 启动时先把 YAML 账号注册表同步到 SQLite 投影（幂等 upsert），
        # 避免首次空库或配置刚改过还没同步时就误报「账号表过期」。
        from src.account.sqlite_migrate import sync_projection

        projection_err = sync_projection(root)
        if projection_err:
            logger.debug("账号投影同步跳过：{}", projection_err)
        # 比对 SQLite 账号投影与 YAML 注册表：漂移只告警，不阻断启动。
        from src.account.trading_db import check_account_projection

        check_account_projection(root, cfg)
    except Exception as exc:  # noqa: BLE001 - 注册表不能拦住启动
        logger.warning("账号注册表接入失败，继续用旧 ctp_profiles: {}", exc)
    pwd_env = cfg.get("account", {}).get("password_env", "FUTURES_PASSWORD")
    inject_ctp_secrets(cfg, secrets)
    password = str((cfg.get("account") or {}).get("resolved_password") or "")

    if not password:
        logger.warning(
            "未检测到密码（环境变量 {} 或 config/secrets.local.yaml），"
            "自动登录无法填密码（模拟模式仍可运行）",
            pwd_env,
        )

    # 丢掉已删策略残留，并补上现有策略缺的默认小节（不改用户已写的数字）。
    try:
        from src.strategy.factory import sanitize_strategy_config

        sanitize_strategy_config(cfg)
    except Exception as exc:  # noqa: BLE001
        logger.warning("清理策略配置时出错，仍继续加载: {}", exc)

    # 已删除「最大持仓手数」：旧配置里若还留着这一项，加载时丢掉。
    risk = cfg.get("risk")
    if isinstance(risk, dict):
        risk.pop("max_position", None)
    _drop_dead_keys(cfg)

    cfg["_project_root"] = str(root)
    cfg["_config_path"] = str(path)

    if apply_universe:
        # 品种与合约总表：关注合约 + 保证金/乘数只认这一张 Excel。
        try:
            from src.risk.universe_table import apply_universe_table_to_cfg

            apply_universe_table_to_cfg(cfg, create_if_missing=True)
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "读取品种与合约表失败，暂时沿用配置文件里的名单和保证金。"
                "配置文件里的乘数/保证金可能是旧值，请检查 config/品种与合约.xlsx: {}",
                exc,
            )
        # 策略腿是唯一来源：总表会用 Excel 启用列反写 symbols，必须最后再按腿派生一次。
        try:
            from src.strategy.leg_config import normalize_strategy_legs

            normalize_strategy_legs(cfg)
        except Exception as exc:  # noqa: BLE001
            logger.warning("整理策略腿配置时出错，仍按当前配置加载: {}", exc)

    # K 线进程内解析缓存上限（回测/交叉测试用；缺键用模块默认 32 张 / 256MB）
    try:
        from src.data.kline import apply_fetch_cache_from_cfg

        apply_fetch_cache_from_cfg(cfg)
    except Exception as exc:  # noqa: BLE001
        logger.debug("套用 K 线缓存上限跳过: {}", exc)

    return cfg


def save_config(cfg: dict[str, Any], config_path: str | Path | None = None) -> Path:
    """
    把配置写回 YAML（供图形界面保存）。

    注意：不写入 resolved_password / _project_root 等运行时字段。
    保存前再清一次已删策略残留，避免旧小节又写回磁盘。
    保存前再读一次品种与合约总表，避免界面旧缓存盖掉你在 Excel 里刚改的数。
    """
    root = _project_root()
    path = Path(config_path) if config_path else Path(cfg.get("_config_path") or root / "config" / "config.yaml")
    # 缺 config.yaml 时 load_config 会临时读 config.example.yaml；保存不能把示例模板改掉，
    # 这种情况一律写回正式的 config.yaml。
    if path.name == "config.example.yaml":
        path = root / "config" / "config.yaml"

    try:
        from src.strategy.factory import sanitize_strategy_config

        sanitize_strategy_config(cfg)
    except Exception as exc:  # noqa: BLE001
        logger.warning("保存前清理策略配置时出错: {}", exc)

    try:
        from src.risk.universe_table import apply_universe_table_to_cfg

        apply_universe_table_to_cfg(cfg, create_if_missing=True)
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "保存前读取品种与合约表失败，仍按当前内存配置写入。"
            "请检查 config/品种与合约.xlsx: {}",
            exc,
        )
    try:
        from src.strategy.leg_config import normalize_strategy_legs

        normalize_strategy_legs(cfg)
    except Exception as exc:  # noqa: BLE001
        logger.warning("保存前整理策略腿配置时出错，仍按当前内存配置写入: {}", exc)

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

    # 深合并：override 里的每个顶层键（ema_swing / timeframes / ...）
    # 都覆盖 strategy 下同名键
    for key, ov in override.items():
        if key in st and isinstance(st[key], dict) and isinstance(ov, dict):
            _deep_merge(st[key], ov)
        else:
            st[key] = copy.deepcopy(ov)

    return merged
