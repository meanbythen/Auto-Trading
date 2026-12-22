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
def _no_real_deepseek_key_probe(monkeypatch):
    """界面测试只打开复盘页，不读取本机真实的大模型密钥。"""
    monkeypatch.setattr("src.review.llm_comment.has_saved_key", lambda *_args, **_kwargs: False)


@pytest.fixture(autouse=True)
def _isolated_audit_db(tmp_path, monkeypatch):
    """审计流水一律写用例自己的临时库，别污染正在用的实盘 trading.db。

    历史现场：test_close_retry_cooldown 的 LightHost、test_runner_guard 的 _intent_bot
    都没给 root，journal 于是 fallback 到项目根，把 bu2612/fu2701 的测试流水写进实盘库。
    """
    from src.ops import journal as journal_module

    real_root = journal_module._root
    monkeypatch.setattr(
        journal_module,
        "_root",
        lambda root: tmp_path if root is None else real_root(root),
    )


@pytest.fixture(autouse=True)
def _isolated_alert_store(tmp_path, monkeypatch):
    """每个用例的告警写自己的临时目录，别污染正在使用的实盘 alerts.jsonl。"""
    from src.ops import alerts as alerts_module

    monkeypatch.setattr(alerts_module, "_default_root", tmp_path)
    monkeypatch.setattr(alerts_module, "_last_emit", {})
    monkeypatch.setattr(alerts_module, "_run_id", "")
    yield tmp_path


@pytest.fixture
def qapp():
    """给界面测试一个已经套好主题的 Qt 应用。没有显示器时走离屏，不弹出窗口。"""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from src.qt_ui.theme.qss import apply_theme

    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    yield app


@pytest.fixture(autouse=True)
def _answer_quit_dialog(monkeypatch):
    """关主窗口会问「确认退出」。测试里没人点，整套会停住。这里自动选退出。"""
    try:
        from PySide6.QtWidgets import QMessageBox
    except Exception:
        return
    yes = QMessageBox.StandardButton.Yes
    ok = QMessageBox.StandardButton.Ok
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *args, **kwargs: yes))
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *args, **kwargs: ok))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *args, **kwargs: ok))
    monkeypatch.setattr(QMessageBox, "critical", staticmethod(lambda *args, **kwargs: ok))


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
