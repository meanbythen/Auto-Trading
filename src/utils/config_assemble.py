"""启动装配：把刚读出的配置补成能跑的那一份。

功能：账号注册表、密码、策略默认值、品种表、策略腿、K 线缓存。
原理：读 YAML 本身不做这些事。只在启动、保存、连柜台前调用，
这样「读一份字典」不会把策略和行情模块拉进来。
做完之后，内存里的配置与以前 load_config 一次做完的结果相同。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from loguru import logger

import src.utils.config_loader as config_loader


def load_runtime_config(
    config_path: str | Path | None = None,
    *,
    apply_universe: bool = True,
) -> dict[str, Any]:
    """先只读 YAML，再做启动装配。界面启动、命令行和各工具都走这里。

    apply_universe=False 时不读品种表。交易台在登录后只想看报单上限时用，避免又打开一遍 Excel。
    """
    return assemble_runtime_config(config_loader.load_config(config_path), apply_universe=apply_universe)


def save_runtime_config(cfg: dict[str, Any], config_path: str | Path | None = None) -> Path:
    """保存前先整理策略和品种表，再写 YAML。写盘规则仍由 config_loader.save_config 负责。"""
    prepare_config_for_save(cfg)
    return config_loader.save_config(cfg, config_path)


def assemble_runtime_config(
    cfg: dict[str, Any],
    *,
    apply_universe: bool = True,
) -> dict[str, Any]:
    """把一份已经读出来的配置补全。改的是传入的那一份，并把它返回。

    顺序与拆分前的 load_config 相同：账号 → 密码 → 策略默认值 → 品种表 → 策略腿 → K 线缓存。
    任一步失败都只记日志，不拦住启动。
    """
    root = _root_of(cfg)
    secrets = config_loader.load_secrets()
    _apply_accounts(root, cfg, secrets)
    _apply_secrets(cfg, secrets)
    _sanitize_strategy(cfg)
    if apply_universe:
        _apply_universe_and_legs(cfg)
    _apply_kline_cache(cfg)
    return cfg


def prepare_config_for_save(cfg: dict[str, Any]) -> None:
    """保存前再整理一次，避免旧策略小节或界面缓存盖掉 Excel 里刚改的品种表。"""
    _sanitize_strategy(cfg)
    _apply_universe_and_legs(cfg)


def inject_ctp_secrets(cfg: dict[str, Any], secrets: dict[str, Any] | None = None) -> None:
    """把密码和认证码填进内存配置。不写磁盘、不打日志。

    启动常驻会先保存配置；保存必须把密钥从文件里拿掉。
    以前保存会把内存里那一份也清掉，停掉再开常驻就会报「缺少认证码」。
    连柜台前再调用一次，密钥仍从环境变量或 secrets.local.yaml 读。
    """
    box = secrets if secrets is not None else config_loader.load_secrets()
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


def _root_of(cfg: dict[str, Any]) -> Path:
    """优先用读配置时记下的项目根。没有时再按当前运行位置找。"""
    raw = str(cfg.get("_project_root") or "").strip()
    if raw:
        return Path(raw)
    from src.utils.paths import project_root

    return project_root()


def _apply_accounts(root: Path, cfg: dict[str, Any], secrets: dict[str, Any]) -> None:
    """把账号注册表物化进配置，并和数据库投影对一下。失败就继续用旧档案。"""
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


def _apply_secrets(cfg: dict[str, Any], secrets: dict[str, Any]) -> None:
    """填入密码。没有密码时只警告，模拟模式仍可运行。"""
    pwd_env = (cfg.get("account") or {}).get("password_env", "FUTURES_PASSWORD")
    inject_ctp_secrets(cfg, secrets)
    password = str((cfg.get("account") or {}).get("resolved_password") or "")
    if not password:
        logger.warning(
            "未检测到密码（环境变量 {} 或 config/secrets.local.yaml），"
            "自动登录无法填密码（模拟模式仍可运行）",
            pwd_env,
        )


def _sanitize_strategy(cfg: dict[str, Any]) -> None:
    """丢掉已删策略残留，并补上现有策略缺的默认小节。不改用户已写的数字。"""
    from src.utils.config_loader import _drop_dead_keys

    try:
        from src.strategy.factory import sanitize_strategy_config

        sanitize_strategy_config(cfg)
    except Exception as exc:  # noqa: BLE001
        logger.warning("清理策略配置时出错，仍继续加载: {}", exc)
    # 已删除「最大持仓手数」和不再读取的旧键：整理完再丢掉，和拆分前的顺序一致。
    risk = cfg.get("risk")
    if isinstance(risk, dict):
        risk.pop("max_position", None)
    _drop_dead_keys(cfg)


def _apply_universe_and_legs(cfg: dict[str, Any]) -> None:
    """品种表决定保证金和乘数；策略腿最后再改一次关注合约，避免被 Excel 启用列盖掉。"""
    try:
        from src.risk.universe_table import apply_universe_table_to_cfg

        apply_universe_table_to_cfg(cfg, create_if_missing=True)
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "读取品种与合约表失败，暂时沿用配置文件里的名单和保证金。"
            "配置文件里的乘数/保证金可能是旧值，请检查 config/品种与合约.xlsx: {}",
            exc,
        )
    try:
        from src.strategy.leg_config import normalize_strategy_legs

        normalize_strategy_legs(cfg)
    except Exception as exc:  # noqa: BLE001
        logger.warning("整理策略腿配置时出错，仍按当前配置加载: {}", exc)


def _apply_kline_cache(cfg: dict[str, Any]) -> None:
    """按配置改本进程的 K 线缓存上限。缺键时用模块自己的默认。"""
    try:
        from src.data.kline import apply_fetch_cache_from_cfg

        apply_fetch_cache_from_cfg(cfg)
    except Exception as exc:  # noqa: BLE001
        logger.debug("套用 K 线缓存上限跳过: {}", exc)


def _read_ctp_secret(env_name: str, secrets: dict[str, Any], *fallbacks: str) -> str:
    """密码/认证码：环境变量 > Windows 凭据库（DPAPI）> secrets.local.yaml 同名小写键。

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


def _same_kind(value: Any, kind: str) -> bool:
    """配置里的 kind 可能是 live / 真实账号 / real。"""
    text = str(value or "").strip().lower()
    if kind == "live":
        return text in {"live", "real", "prod", "实盘", "真实", "真实账号"}
    return text not in {"live", "real", "prod", "实盘", "真实", "真实账号"}
