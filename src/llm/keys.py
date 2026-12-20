"""
大模型密钥。

功能：按服务商读取、保存密钥。
原理：每家一把密钥，存在本机加密库。环境变量和旧密钥文件只做回退。
      调用方不要把返回值写进日志，也不要写进 config.yaml。
"""

from __future__ import annotations

from typing import Any

from loguru import logger

from src.llm.errors import LlmError
from src.llm.providers import Provider, get_provider


def _store_and_legacy(store: Any, legacy: dict[str, Any] | None) -> tuple[Any, dict[str, Any]]:
    """没传入仓库时用本机默认密钥库。旧文件读不到就当空。"""
    if store is None:
        from src.utils.secret_store import default_store

        store = default_store()
    if legacy is None:
        try:
            from src.utils.config_loader import load_secrets

            legacy = load_secrets()
        except Exception:  # noqa: BLE001 - 旧文件读不到就只看加密库和环境变量
            legacy = {}
    return store, legacy


def load_provider_key(
    provider: Provider | str,
    *,
    store: Any = None,
    legacy: dict[str, Any] | None = None,
) -> str:
    """读取这家服务商的密钥。找不到返回空串。"""
    item = provider if isinstance(provider, Provider) else get_provider(str(provider))
    box, old = _store_and_legacy(store, legacy)
    return str(box.resolve(item.secret_ref, old) or "").strip()


def has_provider_key(
    provider: Provider | str,
    *,
    store: Any = None,
    legacy: dict[str, Any] | None = None,
) -> bool:
    """这家服务商是否已经有密钥。只回答有或没有。"""
    return bool(load_provider_key(provider, store=store, legacy=legacy))


def save_provider_key(provider: Provider | str, value: str, *, store: Any = None) -> None:
    """把密钥写进本机加密库。空字符串拒绝。加密失败时不改存明文。"""
    item = provider if isinstance(provider, Provider) else get_provider(str(provider))
    key = str(value or "").strip()
    if not key:
        raise LlmError(f"请先粘贴 {item.label} 的密钥。")
    if store is None:
        from src.utils.secret_store import default_store

        store = default_store()
    store.set(item.secret_ref, key)
    logger.info("{} 密钥已写入本机密钥库", item.label)
