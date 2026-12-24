"""CTP 成交回报入账：回调加锁、去重、失败重试，以及不跟主线程死锁。"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict

import pytest

from src.account import signal_book
from src.account.signal_book import load_book
from src.scheduler.runner import TradingBot
from src.trader.ctp_gateway import CtpGateway, CtpSettings
from src.trader.ctp_logic import TrackedOrder
from src.trader.order_timeline import load_rows, now_iso


def _cfg(root) -> dict:
    """最小配置。dry_run=False 才会真的写信号账户。"""
    return {
        "dry_run": False,
        "trade": {"symbol": "bu2612", "executor": "sim", "volume": 1},
        "strategy": {
            "engine": "daily_body",
            "timeframe": "5",
            "trail_timeframe": "5",
            "symbols": ["bu2612"],
        },
        "schedule": {"scan_interval_sec": 30, "trading_sessions": [["09:00", "15:00"]]},
        "risk": {"sizing_mode": "fixed", "capital": 10000, "max_daily_loss": 1000},
        "data": {},
        "_project_root": str(root),
    }


def _report(order_ref: str = "1001") -> dict:
    return {
        "order_ref": order_ref,
        "symbol": "bu2612",
        "direction": "0",
        "offset": "0",
        "filled": 1,
        "accounted_volume": 0,
        "avg_price": 3500,
    }


def _events(root) -> str:
    path = root / "data" / "events.jsonl"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _volume(bot: TradingBot, symbol: str = "bu2612") -> int:
    return int(getattr(bot._position_for(symbol), "volume", 0) or 0)


@pytest.fixture(autouse=True)
def _no_capital_write(monkeypatch):
    """记账成功会写真实配置文件，测试里一律挡住。"""
    monkeypatch.setattr(
        "src.account.signal_book.write_capital_to_config", lambda balance, **kwargs: None
    )


def test_concurrent_same_fill_is_booked_once(tmp_path):
    """两个线程同时处理同一份回报：都要成功返回，但账本和仓位只加一次。"""
    bot = TradingBot(_cfg(tmp_path))
    bot._recent_fill_keys = OrderedDict()
    report = _report()
    results: list[bool] = []
    barrier = threading.Barrier(2)

    def worker() -> None:
        barrier.wait()
        results.append(bot._on_ctp_fill(report))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)

    assert results == [True, True]
    book = load_book(tmp_path)
    rows = [row for row in book["trades"] if str(row.get("fill_key") or "") == "ctp:1001:1"]
    assert len(rows) == 1
    assert _volume(bot) == 1


def test_ledger_failure_returns_false_then_retries(tmp_path, monkeypatch):
    """账本写失败时返回 False、仓位不动；恢复后同一份回报还能正常入账。"""
    bot = TradingBot(_cfg(tmp_path))
    bot._recent_fill_keys = OrderedDict()
    report = _report("2001")
    state = {"fail": True}
    real = signal_book.record_program_trade

    def flaky(*args, **kwargs):
        if state["fail"]:
            raise RuntimeError("账本写盘失败")
        return real(*args, **kwargs)

    monkeypatch.setattr(signal_book, "record_program_trade", flaky)

    assert bot._on_ctp_fill(report) is False
    assert _volume(bot) == 0

    state["fail"] = False
    assert bot._on_ctp_fill(report) is True
    assert _volume(bot) == 1


def test_fill_lock_timeout_returns_false(tmp_path):
    """等交易锁超时：不记账，返回 False，并留下 fill_lock_timeout 事件。"""
    bot = TradingBot(_cfg(tmp_path))

    class _NeverLock:
        def acquire(self, timeout=None):
            return False

        def release(self):
            return None

    real_lock = bot._trade_lock
    bot._trade_lock = _NeverLock()
    try:
        assert bot._on_ctp_fill(_report("3001")) is False
    finally:
        bot._trade_lock = real_lock
    assert "fill_lock_timeout" in _events(tmp_path)


def test_fill_preserves_trace_theory_and_broker_evidence(tmp_path):
    """CTP 原价信号、柜台编号和本机成交接收时刻要一直带到入账节点。"""
    bot = TradingBot(_cfg(tmp_path))
    bot._recent_fill_keys = OrderedDict()
    report = _report("6001")
    report.update(
        {
            "trace_id": "OT-CTP-6001",
            "meta": {"theory_price": 3490, "latest_price": 3492, "bar_id": "bar-1"},
            "bar_id": "bar-1",
            "order_sys_id": "     6001",
            "trade_id": "TRADE-6001",
            "trade_time": "10:00:01",
            "trade_received_at": now_iso(),
        }
    )

    assert bot._on_ctp_fill(report) is True

    rows = load_rows(tmp_path, "OT-CTP-6001")
    accounted = [row for row in rows if row.get("stage") == "accounted"]
    assert len(accounted) == 1
    row = accounted[0]
    assert row["theory_price"] == 3490
    assert row["fill_price"] == 3500
    assert row["slip_ticks"] == 10
    assert row["order_ref"] == "6001"
    assert row["order_sys_id"] == "     6001"
    assert row["trade_id"] == "TRADE-6001"
    assert row["trade_time"] == "10:00:01"
    assert row["broker_confirmed"] is True
    assert row["fill_to_account_ms"] is not None


def test_gateway_sets_waiter_before_accounting() -> None:
    """记账回调里必须已经能看见等待者被唤醒，否则主线程会持锁空等。"""
    settings = CtpSettings(
        td_front="tcp://127.0.0.1:1234",
        broker_id="0000",
        user_id="10001",
        password="secret",
        app_id="client_AutoTrading_1.0",
        auth_code="auth",
        flow_dir="data/ctp_flow",
        project_root="",
    )
    gateway = CtpGateway(settings)
    gateway.table.add(TrackedOrder("1", "bu2612", "0", "0", 1, 3500))
    waiter = threading.Event()
    gateway._waiters["1"] = waiter
    seen: dict[str, bool] = {}

    def handler(report: dict) -> None:
        seen["waiter_set"] = waiter.is_set()

    gateway.fill_handler = handler
    gateway.on_trade("1", 3500, 1, {"symbol": "bu2612", "direction": "0", "offset": "0"})

    assert seen["waiter_set"] is True


def test_on_trade_overwrites_stale_order_offset() -> None:
    """报单号撞车时，成交回报的开平必须盖掉旧 TrackedOrder，避免买平被记成买开。"""
    settings = CtpSettings(
        td_front="tcp://127.0.0.1:1234",
        broker_id="0000",
        user_id="10001",
        password="secret",
        app_id="client_AutoTrading_1.0",
        auth_code="auth",
        flow_dir="data/ctp_flow",
        project_root="",
    )
    gateway = CtpGateway(settings)
    # 旧会话残留：同一个 OrderRef「1」曾是开仓；止损触发后的买平也会报到「1」。
    gateway.table.add(TrackedOrder("1", "lh2703", "0", "0", 1, 8995.0))
    seen: dict[str, str] = {}

    def handler(report: dict) -> None:
        seen["offset"] = str(report.get("offset") or "")
        seen["direction"] = str(report.get("direction") or "")
        seen["symbol"] = str(report.get("symbol") or "")

    gateway.fill_handler = handler
    gateway.on_trade(
        "1",
        9055.0,
        1,
        {
            "symbol": "lh2703",
            "direction": "0",
            "offset": "1",
            "trade_id": "103320103",
            "trade_date": "20261208",
            "time": "09:35:09",
        },
    )

    assert seen["offset"] == "1"
    assert seen["direction"] == "0"
    assert seen["symbol"] == "lh2703"
    order = gateway.table.get("1")
    assert order is not None
    assert order.offset == "1"


def test_on_trade_same_ref_different_sys_id_keeps_two_orders() -> None:
    """同一个 OrderRef 跨会话复用（昨晚开仓、今早平仓都叫 ref 2）不能互相覆盖。

    现场：柜台按交易日把两笔成交一起推回来，direction/offset 被来回改，
    每轮查询刷 4 条「CTP 成交 direction/offset 覆盖」告警。
    """
    settings = CtpSettings(
        td_front="tcp://127.0.0.1:1234",
        broker_id="0000",
        user_id="10001",
        password="secret",
        app_id="client_AutoTrading_1.0",
        auth_code="auth",
        flow_dir="data/ctp_flow",
        project_root="",
    )
    gateway = CtpGateway(settings)
    gateway.on_trade(
        "2",
        3812.0,
        1,
        {
            "symbol": "fu2703",
            "direction": "0",
            "offset": "0",
            "trade_id": "795067",
            "order_sys_id": "4446688",
            "trade_date": "20261222",
            "time": "21:15:10",
        },
    )
    gateway.on_trade(
        "2",
        3733.0,
        1,
        {
            "symbol": "fu2703",
            "direction": "1",
            "offset": "3",
            "trade_id": "3866655",
            "order_sys_id": "44596209",
            "trade_date": "20261223",
            "time": "09:28:27",
        },
    )
    open_order = gateway.table.get("2")
    close_order = gateway.table.get("2@44596209")
    assert open_order is not None and close_order is not None
    # 两张单各留各的买卖/开平，成交量也不混在一起
    assert (open_order.direction, open_order.offset) == ("0", "0")
    assert (close_order.direction, close_order.offset) == ("1", "3")
    assert open_order.traded == 1
    assert close_order.traded == 1
    # 只有委托表的键加了柜台单号；报单号本身保持柜台原值，撤单报文照旧能发
    assert (open_order.order_ref, close_order.order_ref) == ("2", "2")


def test_on_trade_replay_of_same_ref_is_silent() -> None:
    """账户分析页每 10 秒拉一次成交，会把当日两笔 ref=2 的成交按列表顺序再推一遍。

    这就是现场「一进账户分析刷柜台持仓就报 4 条覆盖」的来源：别的页不查成交，所以不报。
    按柜台单号分单之后，来回重放不能改方向/开平，也不能再刷告警。
    """
    from loguru import logger

    settings = CtpSettings(
        td_front="tcp://127.0.0.1:1234",
        broker_id="0000",
        user_id="10001",
        password="secret",
        app_id="client_AutoTrading_1.0",
        auth_code="auth",
        flow_dir="data/ctp_flow",
        project_root="",
    )
    gateway = CtpGateway(settings)
    fills = [
        {
            "symbol": "fu2703",
            "direction": "0",
            "offset": "0",
            "trade_id": "795067",
            "order_sys_id": "4446688",
            "trade_date": "20261222",
            "time": "21:15:10",
        },
        {
            "symbol": "fu2703",
            "direction": "1",
            "offset": "3",
            "trade_id": "3866655",
            "order_sys_id": "44596209",
            "trade_date": "20261223",
            "time": "09:28:27",
        },
    ]
    prices = [3812.0, 3733.0]
    warnings: list[str] = []
    sink = logger.add(lambda m: warnings.append(m.record["message"]), level="WARNING")
    try:
        # 三轮 = 三次刷新；query_trade_history 每轮按 trades 顺序把两笔都推一遍
        for _ in range(3):
            for detail, price in zip(fills, prices):
                gateway.on_trade("2", price, 1, detail)
    finally:
        logger.remove(sink)

    assert [text for text in warnings if "覆盖" in text] == []
    open_order = gateway.table.get("2")
    close_order = gateway.table.get("2@44596209")
    assert open_order is not None and close_order is not None
    assert (open_order.direction, open_order.offset) == ("0", "0")
    assert (close_order.direction, close_order.offset) == ("1", "3")
    # 重放不能重复累加手数
    assert open_order.traded == 1
    assert close_order.traded == 1


def test_on_trade_replay_does_not_double_count_partial_fill() -> None:
    """查询回放同一笔部分成交时，traded 不能再加一次。"""
    settings = CtpSettings(
        td_front="tcp://127.0.0.1:1234",
        broker_id="0000",
        user_id="10001",
        password="secret",
        app_id="client_AutoTrading_1.0",
        auth_code="auth",
        flow_dir="data/ctp_flow",
        project_root="",
    )
    gateway = CtpGateway(settings)
    gateway.table.add(TrackedOrder("9", "fu2703", "1", "0", 2, 3700.0))
    detail = {
        "symbol": "fu2703",
        "direction": "1",
        "offset": "0",
        "trade_id": "TID-PARTIAL-1",
        "trade_date": "20261208",
        "time": "11:17:41",
        "commission": 1.94,
    }
    gateway.on_trade("9", 3709.0, 1, detail)
    order = gateway.table.get("9")
    assert order is not None
    assert order.traded == 1
    # 模拟 query_trade_history 再推同一笔
    gateway.on_trade("9", 3709.0, 1, detail)
    assert order.traded == 1


def test_on_trade_replay_does_not_repeat_timeline_event() -> None:
    """查询回放同一笔成交时，时间线 trade 事件只能写一次，否则每轮扫描都多一条。"""
    settings = CtpSettings(
        td_front="tcp://127.0.0.1:1234",
        broker_id="0000",
        user_id="10001",
        password="secret",
        app_id="client_AutoTrading_1.0",
        auth_code="auth",
        flow_dir="data/ctp_flow",
        project_root="",
    )
    gateway = CtpGateway(settings)
    gateway.table.add(TrackedOrder("     1422975", "lh2703", "0", "1", 1, 8765.0))
    stages: list[str] = []
    gateway.order_event_handler = lambda stage, payload: stages.append(stage)
    detail = {
        "symbol": "lh2703",
        "direction": "0",
        "offset": "1",
        "trade_id": "102413297",
        "trade_date": "20261222",
        "time": "09:35:11",
    }
    gateway.on_trade("     1422975", 8750.0, 1, detail)
    # 现场 09:35:20 → 09:38:35 每隔十秒被 replay 一次，时间线胀出二十多条
    for _ in range(5):
        gateway.on_trade("     1422975", 8750.0, 1, detail)

    assert stages.count("trade") == 1


def test_no_deadlock_when_main_thread_holds_trade_lock(tmp_path):
    """主线程持锁时，回调线程等到锁释放后仍能入账，不会把双方卡死。"""
    bot = TradingBot(_cfg(tmp_path))
    bot._recent_fill_keys = OrderedDict()
    report = _report("5001")
    result: dict[str, bool] = {}

    def worker() -> None:
        result["ok"] = bot._on_ctp_fill(report)

    thread = threading.Thread(target=worker)
    bot._trade_lock.acquire()
    try:
        thread.start()
        time.sleep(0.3)
    finally:
        bot._trade_lock.release()

    thread.join(5)
    assert not thread.is_alive()
    assert result.get("ok") is True
    assert _volume(bot) == 1
