"""tick 常驻采集：订阅解析、去重、flush、心跳、停止。全程不联网。"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pandas as pd
import pytest

from src.data.tick import recorder as recorder_module
from src.data.tick.recorder import TickRecorder, read_status, tick_settings
from src.data.tick.vnpy_store import reset_database, tick_overview

pytest.importorskip("vnpy")


@pytest.fixture(autouse=True)
def _clean_database() -> None:
    reset_database()
    yield
    reset_database()


def _cfg(tmp_path: Path, symbols: list[str], *, resolve_main: bool = True) -> dict:
    return {
        "_project_root": str(tmp_path),
        "data": {
            "tq": {"user": "", "password": ""},
            "tick": {
                "symbols": symbols,
                "resolve_main": resolve_main,
                "session_only": False,
                "flush_seconds": 0.1,
                "batch_size": 2,
                "database": "data/ticks/vnpy_data.db",
                "status_file": "data/ticks/recorder_status.json",
            },
        },
    }


class _FakeApi:
    def __init__(self) -> None:
        self.calls = 0
        self.frames: dict[str, pd.DataFrame] = {}
        self.closed = False
        self.owner: TickRecorder | None = None

    def get_tick_serial(self, instrument: str, data_length: int = 2) -> pd.DataFrame:
        frame = pd.DataFrame(
            {
                "datetime": ["2020-01-02 09:01:00.000000"],
                "last_price": [100.0],
                "volume": [10.0],
                "open_interest": [500.0],
                "bid_price1": [99.0],
                "ask_price1": [101.0],
                "highest": [100.0],
                "lowest": [100.0],
            }
        )
        self.frames[instrument] = frame
        return frame

    def wait_update(self, deadline: float | None = None) -> None:
        self.calls += 1
        frame = self.frames["SHFE.fu2701"]
        if self.calls == 1:
            frame.loc[0, "datetime"] = "2020-01-02 09:01:05.000000"
            frame.loc[0, "last_price"] = 100.0
            frame.loc[0, "volume"] = 10.0
        elif self.calls == 2:
            frame.loc[0, "datetime"] = "2020-01-02 09:01:06.000000"
            frame.loc[0, "last_price"] = 101.0
            frame.loc[0, "volume"] = 20.0
        else:
            assert self.owner is not None
            self.owner._stop.set()

    def is_changed(self, serial: pd.DataFrame) -> bool:
        return True

    def close(self) -> None:
        self.closed = True


def test_tick_settings_defaults(tmp_path) -> None:
    settings = tick_settings(_cfg(tmp_path, []))
    assert settings["database"] == tmp_path / "data/ticks/vnpy_data.db"
    assert settings["status_file"] == tmp_path / "data/ticks/recorder_status.json"
    assert settings["flush_seconds"] == 0.1


def test_resolve_instruments_and_main_contract(tmp_path, monkeypatch) -> None:
    recorder = TickRecorder(_cfg(tmp_path, ["fu", "fu2701"]))
    monkeypatch.setattr(recorder_module, "main_contract", lambda *_a, **_k: "fu2701")
    instruments = recorder._resolve_instruments(object())
    assert instruments == ["SHFE.fu2701"]


def test_product_without_resolve_is_rejected(tmp_path) -> None:
    recorder = TickRecorder(_cfg(tmp_path, ["fu"], resolve_main=False))
    with pytest.raises(RuntimeError, match="真实合约"):
        recorder._resolve_instruments(object())


def test_continuous_alias_is_skipped_not_resolved(tmp_path, monkeypatch) -> None:
    """「au主力连续」是回测展示名，不该拿去问主连，也不该拖垮其它合约。"""
    recorder = TickRecorder(_cfg(tmp_path, ["fu2701", "au主力连续"]))

    def _fail(*_a, **_k):
        raise AssertionError("主力连续展示名不该走 main_contract")

    monkeypatch.setattr(recorder_module, "main_contract", _fail)
    assert recorder._resolve_instruments(object()) == ["SHFE.fu2701"]


def test_one_bad_symbol_does_not_block_the_rest(tmp_path, monkeypatch) -> None:
    """单条合约解析失败只跳过这一条，其它合约照常订阅。"""
    recorder = TickRecorder(_cfg(tmp_path, ["xx", "fu2701"]))

    def _unknown(text, *_a, **_k):
        raise ValueError(f"还不知道 {text} 属于哪家交易所")

    monkeypatch.setattr(recorder_module, "main_contract", _unknown)
    assert recorder._resolve_instruments(object()) == ["SHFE.fu2701"]


def test_all_symbols_invalid_reports_reason(tmp_path) -> None:
    """全部都不可订阅时才报错，并把原因说清楚，不是一句「没有有效合约」。"""
    recorder = TickRecorder(_cfg(tmp_path, ["au主力连续"]))
    with pytest.raises(RuntimeError, match="主力连续"):
        recorder._resolve_instruments(object())


def test_append_dedupes_and_flush(tmp_path) -> None:
    recorder = TickRecorder(_cfg(tmp_path, ["fu2701"]))
    frame = _FakeApi().get_tick_serial("SHFE.fu2701")
    recorder._append_serial("SHFE.fu2701", frame)
    recorder._append_serial("SHFE.fu2701", frame)
    assert recorder.status()["buffered"] == 1

    assert recorder.flush() == 1
    assert recorder.status()["buffered"] == 0
    overview = tick_overview(database=tmp_path / "data/ticks/vnpy_data.db")
    assert overview[0]["count"] == 1


def test_thread_collects_flushes_and_stops(tmp_path) -> None:
    api = _FakeApi()
    recorder = TickRecorder(_cfg(tmp_path, ["fu2701"]), api_factory=lambda: api)
    api.owner = recorder

    recorder.start()
    assert recorder._thread is not None
    recorder._thread.join(timeout=15)
    assert not recorder._thread.is_alive()
    assert api.closed is True

    overview = tick_overview(database=tmp_path / "data/ticks/vnpy_data.db")
    # 连上时写当前这一笔，之后 wait_update 再写两笔。
    assert overview[0]["count"] == 3
    status = read_status(tmp_path / "data/ticks/recorder_status.json")
    assert status["state"] == "stopped"
    assert status["symbols"] == ["SHFE.fu2701"]


def test_backoff_steps_then_caps(tmp_path) -> None:
    """断线重连按 5、10、30 秒往上走，到上限就停住。"""
    recorder = TickRecorder(_cfg(tmp_path, ["fu2701"]))
    recorder.reconnect_seconds = 5
    recorder.max_backoff_seconds = 60
    assert recorder._backoff(0) == 5
    assert recorder._backoff(1) == 10
    assert recorder._backoff(2) == 30
    assert recorder._backoff(3) == 60
    assert recorder._backoff(9) == 60


def test_tianqin_dns_failure_logs_one_sentence(tmp_path) -> None:
    """登录地址解析失败时只写一句原因，并按间隔再连，不当成程序崩溃。"""
    from loguru import logger

    calls = {"n": 0}

    def factory() -> None:
        calls["n"] += 1
        raise ConnectionError(
            "HTTPSConnectionPool(host='auth.shinnytech.com', port=443): "
            "Failed to resolve 'auth.shinnytech.com' ([Errno 11001] getaddrinfo failed)"
        )

    recorder = TickRecorder(_cfg(tmp_path, ["fu2701"]), api_factory=factory)
    recorder.reconnect_seconds = 0.05
    recorder.max_backoff_seconds = 0.05
    notes: list[str] = []
    sink = logger.add(lambda message: notes.append(str(message)), level="WARNING")
    try:
        recorder.start()
        deadline = time.time() + 3
        while calls["n"] < 2 and time.time() < deadline:
            time.sleep(0.05)
        recorder.stop(timeout=2)
    finally:
        logger.remove(sink)

    assert calls["n"] >= 2
    assert recorder.status()["error"].startswith("连不上天勤登录服务器 auth.shinnytech.com")
    assert any("这个地址解析不了" in item for item in notes)
    assert not any("Traceback" in item or "urllib3" in item for item in notes)


def test_read_status_missing_returns_empty(tmp_path) -> None:
    assert read_status(tmp_path / "nope.json") == {}


def test_concurrent_flush_is_serial_and_keeps_new_buffer(tmp_path, monkeypatch) -> None:
    recorder = TickRecorder(_cfg(tmp_path, ["fu2701"]))
    recorder._buffer = ["old"]
    batches: list[list[str]] = []
    first_entered = threading.Event()
    second_entered = threading.Event()
    release_first = threading.Event()

    def fake_save(batch, **kwargs) -> int:
        current = list(batch)
        batches.append(current)
        if len(batches) == 1:
            first_entered.set()
            assert release_first.wait(timeout=5)
        else:
            second_entered.set()
        return len(current)

    monkeypatch.setattr(recorder_module, "save_ticks", fake_save)
    first = threading.Thread(target=recorder.flush)
    second = threading.Thread(target=recorder.flush)
    first.start()
    assert first_entered.wait(timeout=5)
    with recorder._buffer_lock:
        recorder._buffer.append("new")
    second.start()
    second_started_before_release = second_entered.wait(timeout=0.1)
    release_first.set()
    first.join(timeout=5)
    second.join(timeout=5)

    assert not first.is_alive() and not second.is_alive()
    assert second_started_before_release is False
    assert batches == [["old"], ["new"]]
    assert recorder.status()["buffered"] == 0
    assert recorder.status()["ticks_total"] == 2


def test_failed_close_synthesis_preserves_ticks_and_success_state(tmp_path, monkeypatch) -> None:
    recorder = TickRecorder(_cfg(tmp_path, ["fu2701"]))
    recorder._symbols = ["SHFE.fu2701"]
    recorder.synth_delay_seconds = 0
    cleanup_calls: list[bool] = []

    def fail_synthesis(*args, **kwargs):
        raise RuntimeError("合成库暂时不可用")

    monkeypatch.setattr("src.data.tick.synthesize.synthesize_symbol", fail_synthesis)
    monkeypatch.setattr(recorder, "_cleanup_retention", lambda: cleanup_calls.append(True))

    recorder._after_session_close()

    assert cleanup_calls == []
    assert recorder._last_synth_day == ""
    assert not recorder.synth_state_file.exists()
