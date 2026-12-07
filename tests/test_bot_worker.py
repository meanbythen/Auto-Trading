"""常驻还在跑时，不能再起一套试跑。"""

from src.qt_ui.widgets.bot_worker import BotWorker


def test_run_once_refuses_when_resident_is_alive() -> None:
    worker = BotWorker()
    worker._alive = True
    assert worker.run_once({"trade": {}}) is False


def test_run_once_starts_when_idle(monkeypatch) -> None:
    worker = BotWorker()
    started: list[str] = []

    class _FakeThread:
        def __init__(self, target, name, daemon):
            self._target = target
            started.append(name)

        def start(self) -> None:
            started.append("start")

    monkeypatch.setattr("src.qt_ui.widgets.bot_worker.threading.Thread", _FakeThread)
    assert worker.run_once({"trade": {}}) is True
    assert "TradingBotOnce" in started
    assert "start" in started


def test_run_once_marks_busy_while_running_and_clears_after(monkeypatch) -> None:
    """试跑期间与常驻共用 busy 标志：运行中不能再开第二套，结束后自动释放。"""
    worker = BotWorker()
    seen: list[tuple[str, bool]] = []

    class _FakeBot:
        def __init__(self, cfg):
            pass

        def do_login(self) -> None:
            seen.append(("login", worker.running))

        def scan_once(self, force: bool = False) -> None:
            seen.append(("scan", worker.running))

    class _SyncThread:
        def __init__(self, target, name, daemon):
            self._target = target

        def start(self) -> None:
            self._target()

    monkeypatch.setattr("src.qt_ui.widgets.bot_worker.TradingBot", _FakeBot)
    monkeypatch.setattr("src.qt_ui.widgets.bot_worker.threading.Thread", _SyncThread)

    assert worker.run_once({"trade": {}}) is True
    assert seen == [("login", True), ("scan", True)]
    assert worker.running is False


def test_single_instance_acquire_is_idempotent_and_releasable() -> None:
    from src.utils.single_instance import acquire, release

    name = "AutoTrading_Test_SingleInstance"
    release()
    try:
        assert acquire(name) is True
        assert acquire(name) is True
    finally:
        release()
    assert acquire(name) is True
    release()


def test_view_only_blocks_resident_and_once(monkeypatch) -> None:
    """只读预览下既不起常驻，也不跑单次扫描。"""
    from src.utils import view_only

    monkeypatch.setenv("AUTO_TRADING_VIEW_ONLY", "1")
    assert view_only.enabled() is True
    worker = BotWorker()
    worker.start({"trade": {}})
    assert worker.running is False and worker.bot is None
    assert worker.run_once({"trade": {}}) is False


def test_legacy_ui_main_skips_lock_in_view_only(monkeypatch) -> None:
    """只读预览不占单实例锁，所以能和正在运行的新版并存。"""
    import pytest
    pytest.skip("旧版 Tkinter UI 已移除")
    from src.ui import app as legacy_app
    from src.utils import single_instance

    monkeypatch.setenv("AUTO_TRADING_VIEW_ONLY", "1")
    calls: list[int] = []
    opened: list[int] = []

    class _FakeApp:
        def mainloop(self) -> None:
            opened.append(1)

    monkeypatch.setattr(single_instance, "acquire", lambda name="": calls.append(1) is None)
    monkeypatch.setattr(legacy_app, "AutoTradingApp", _FakeApp)
    legacy_app.main()
    assert calls == []
    assert opened == [1]


def test_legacy_ui_refuses_to_open_when_lock_held(monkeypatch) -> None:
    """旧版入口拿到锁失败时不加载界面，避免和新版同时连柜台重复下单。"""
    import pytest
    pytest.skip("旧版 Tkinter UI 已移除")
    from src.ui import app as legacy_app
    from src.utils import single_instance

    opened: list[int] = []
    monkeypatch.setattr(single_instance, "acquire", lambda name="": False)
    monkeypatch.setattr(legacy_app, "AutoTradingApp", lambda: opened.append(1))
    legacy_app.main()
    assert opened == []
