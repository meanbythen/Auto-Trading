from __future__ import annotations

import os

import pytest


class _MemoryCipher:
    """测试用：不碰真实 DPAPI，密文就是带前缀的明文。"""

    def protect(self, text: str) -> str:
        return "mem:" + text

    def unprotect(self, token: str) -> str:
        from src.utils.secret_store import SecretStoreUnavailable

        if not token.startswith("mem:"):
            raise SecretStoreUnavailable("测试密钥库解不开这条密文")
        return token[4:]


@pytest.fixture(scope="session", autouse=True)
def _no_live_tq_login():
    """测试进程不登录真实天勤账号：同一账号并发登录会顶掉实盘行情连接。"""
    old = os.environ.get("AUTO_TRADING_NO_TQ_LOGIN")
    os.environ["AUTO_TRADING_NO_TQ_LOGIN"] = "1"
    yield
    if old is None:
        os.environ.pop("AUTO_TRADING_NO_TQ_LOGIN", None)
    else:
        os.environ["AUTO_TRADING_NO_TQ_LOGIN"] = old


@pytest.fixture(autouse=True)
def _isolated_alert_store(tmp_path, monkeypatch):
    """每个用例的告警写自己的临时目录，别污染正在使用的实盘 alerts.jsonl。"""
    from src.ops import alerts as alerts_module

    monkeypatch.setattr(alerts_module, "_default_root", tmp_path)
    monkeypatch.setattr(alerts_module, "_last_emit", {})
    monkeypatch.setattr(alerts_module, "_run_id", "")
    yield tmp_path


@pytest.fixture(autouse=True)
def _isolated_secret_store(tmp_path, monkeypatch):
    """每个用例用自己的空密钥库，别把开发机上的真实密码读进断言。"""
    from src.account import registry as registry_module
    from src.account import session as session_module
    from src.utils import secret_store as ss

    store = ss.SecretStore(tmp_path / "secrets.dpapi.json", cipher=_MemoryCipher())
    monkeypatch.setattr(ss, "_DEFAULT", store)
    monkeypatch.setattr(ss, "default_store", lambda: store)
    monkeypatch.setattr(session_module, "default_store", lambda: store)
    monkeypatch.setattr(registry_module, "default_store", lambda: store)
    yield store


@pytest.fixture(scope="module")
def _real_app_module():
    """旧 CustomTkinter 整窗夹具已随 src.ui 删除；请求时直接跳过。"""
    pytest.skip("旧版 CustomTkinter UI（src.ui）已移除；请改测 src.qt_ui")


@pytest.fixture
def real_app(_real_app_module):
    """兼容旧用例名；实际会在 _real_app_module 处 skip。"""
    return _real_app_module
