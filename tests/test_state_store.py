"""换日清零只做一次，并且写回文件。界面反复读取时不能把同一句日志刷出来。"""

import json
from datetime import timedelta

from loguru import logger

from src.utils.state_store import SCHEMA_VERSION, load_state, save_state, update_state
from src.utils.trading_day import futures_trading_day


def _capture_info():
    """把这段时间里的 INFO 日志收进列表，测完就拆掉。"""
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level="INFO")
    return lines, sink


def test_corrupt_state_halts_and_keeps_one_backup(tmp_path) -> None:
    """状态文件解析失败时按熔断处理，并留一份原文件备份供人工核对。"""
    path = tmp_path / "bot_state.json"
    path.write_text("{not json", encoding="utf-8")

    state = load_state(path)

    assert state["halted"] is True
    assert state["halt_kind"] == "state_corrupt"
    assert state["positions"] == {}
    backups = list(tmp_path.glob("bot_state.json.corrupt-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{not json"

    # 同一份坏文件反复读取，不重复生成备份。
    load_state(path)
    assert len(list(tmp_path.glob("bot_state.json.corrupt-*"))) == 1


def test_save_leaves_no_tmp_file(tmp_path) -> None:
    """原子写的临时文件用完必须清掉，不能留在状态目录里。"""
    path = tmp_path / "bot_state.json"
    save_state(path, {"positions": {}})
    assert not list(tmp_path.glob("*.tmp"))


def test_saved_state_carries_schema_version(tmp_path) -> None:
    """状态文件要带格式版本，读回时也补齐。"""
    path = tmp_path / "bot_state.json"

    save_state(path, {"positions": {}})

    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["schema_version"] == SCHEMA_VERSION
    assert load_state(path)["schema_version"] == SCHEMA_VERSION


def test_update_state_is_read_modify_write_under_one_lock(tmp_path) -> None:
    """两个入口先后改同一份状态时，后面的更新不能把前面的覆盖掉。"""
    path = tmp_path / "bot_state.json"
    save_state(path, {"daily_pnl": 0.0, "positions": {}})

    update_state(path, lambda state: state.__setitem__("daily_pnl", 5.0))
    final, _ = update_state(
        path, lambda state: state["positions"].__setitem__("bu2612", {"volume": 1})
    )

    assert final["daily_pnl"] == 5.0
    assert final["positions"]["bu2612"]["volume"] == 1


def test_missing_trading_day_is_stamped_without_wiping_or_repeating(tmp_path) -> None:
    path = tmp_path / "bot_state.json"
    path.write_text(
        json.dumps(
            {
                "daily_pnl": 12.5,
                "orders_today": 2,
                "positions": {"bu2612": {"side": "short", "volume": 1}},
            }
        ),
        encoding="utf-8",
    )
    lines, sink = _capture_info()
    try:
        first = load_state(path)
        second = load_state(path)
    finally:
        logger.remove(sink)

    assert first["trading_day"] == str(futures_trading_day())
    assert first["daily_pnl"] == 12.5
    assert first["orders_today"] == 2
    assert first["positions"]["bu2612"]["side"] == "short"
    assert second["daily_pnl"] == 12.5
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["trading_day"] == str(futures_trading_day())
    assert not any("新交易日" in line for line in lines)


def test_real_day_change_resets_once_and_keeps_position(tmp_path) -> None:
    path = tmp_path / "bot_state.json"
    path.write_text(
        json.dumps(
            {
                "trading_day": "2020-01-01",
                "daily_pnl": 88,
                "orders_today": 4,
                "open_orders_today": 3,
                "halted": True,
                "halt_reason": "旧熔断",
                "halt_kind": "daily_loss",
                "positions": {"bu2612": {"side": "long", "volume": 1, "entry_price": 4600}},
            }
        ),
        encoding="utf-8",
    )
    lines, sink = _capture_info()
    try:
        first = load_state(path)
        second = load_state(path)
    finally:
        logger.remove(sink)

    assert first["daily_pnl"] == 0.0
    assert first["orders_today"] == 0
    assert first["open_orders_today"] == 0
    assert first["halted"] is False
    assert first["positions"]["bu2612"]["entry_price"] == 4600
    assert second["trading_day"] == str(futures_trading_day())
    assert sum("新交易日" in line for line in lines) == 1


def test_crash_halt_survives_trading_day_change(tmp_path) -> None:
    """崩溃/遗留委托类熔断跨交易日仍保留，必须人工核对后解除。"""
    path = tmp_path / "bot_state.json"
    path.write_text(
        json.dumps(
            {
                "trading_day": "2020-01-01",
                "daily_pnl": 0,
                "halted": True,
                "halt_reason": "发现未完成的下单记录",
                "halt_kind": "pending_intent",
                "positions": {},
            }
        ),
        encoding="utf-8",
    )
    state = load_state(path)
    assert state["trading_day"] == str(futures_trading_day())
    assert state["halted"] is True
    assert state["halt_kind"] == "pending_intent"
    assert state["halt_reason"] == "发现未完成的下单记录"


def test_future_trading_day_is_not_rolled_back(tmp_path) -> None:
    """文件里的交易日比现在还新（系统时间被往回拨）时，不能反过来把计数清掉。"""
    path = tmp_path / "bot_state.json"
    future = (futures_trading_day() + timedelta(days=7)).isoformat()
    path.write_text(
        json.dumps(
            {
                "trading_day": future,
                "daily_pnl": 66,
                "orders_today": 2,
                "halted": True,
                "positions": {},
            }
        ),
        encoding="utf-8",
    )
    state = load_state(path)
    assert state["trading_day"] == future
    assert state["daily_pnl"] == 66
    assert state["orders_today"] == 2
    assert state["halted"] is True


def test_mark_position_closed_clears_the_recorded_lot() -> None:
    """按实际价格平账时，程序记下的这一笔仓要变成空仓。"""
    from src.utils.state_store import flatten_strategy_position, format_position_text, mark_position_closed

    positions = {
        "bu2612": {
            "side": "long",
            "volume": 1,
            "entry_price": 4832.0,
            "trail_stop": 4815.0,
            "extreme": 4900.0,
        }
    }
    closed = mark_position_closed(positions, "BU2612")
    assert closed is not None
    assert closed["side"] == "long"
    assert closed["entry_price"] == 4832.0
    assert format_position_text(positions) == "空仓"
    assert mark_position_closed(positions, "bu2612") is None

    class Pos:
        side = "short"
        volume = 2
        entry_price = 100.0
        initial_stop = 110.0
        trail_stop = 110.0
        trail_armed = True
        opened_at = "刚才"

    class Strategy:
        positions = {"ag2612": Pos()}
        _extreme = {"ag2612": 90.0}

    held = flatten_strategy_position(Strategy(), "ag2612")
    assert held is not None
    assert held["volume"] == 2
    assert Strategy.positions["ag2612"].side == "flat"


def test_manual_close_without_bot_aligns_daily_pnl_with_book(tmp_path) -> None:
    """常驻没跑时按成交价平账：状态文件里的空仓和当日盈亏都跟账本一致。"""
    from src.account.signal_book import load_book, record_program_trade, today_realized_pnl
    from src.utils.state_store import default_state_path, manual_close_without_bot, save_state

    root = tmp_path
    record_program_trade(
        root,
        initial_capital=10000,
        symbol="bu2612",
        offset="开仓",
        direction="多",
        price=3500,
        volume=2,
        multiplier=10,
        stop_price=3480,
        fill_key="seed-open",
    )
    save_state(
        default_state_path(root),
        {
            "trading_day": str(futures_trading_day()),
            "daily_pnl": 0,
            "positions": {
                "bu2612": {
                    "side": "long",
                    "volume": 2,
                    "entry_price": 3500.0,
                    "initial_stop": 3480.0,
                    "trail_stop": 3480.0,
                    "trail_armed": True,
                    "opened_at": "",
                }
            },
        },
    )
    closed, balance = manual_close_without_bot(
        root,
        symbol="bu2612",
        exit_price=3520,
        multiplier=10,
        initial_capital=10000,
    )
    assert closed is not None
    assert closed["volume"] == 2
    assert isinstance(balance, float)

    state = load_state(default_state_path(root))
    assert state["positions"]["bu2612"]["side"] == "flat"

    book = load_book(root)
    assert state["daily_pnl"] == today_realized_pnl(book)
    assert any(
        str(row.get("fill_key") or "").startswith("manual-")
        for row in book["trades"]
        if row.get("offset") == "平仓"
    )


def test_manual_close_without_bot_from_ledger_when_state_flat(tmp_path) -> None:
    """内存/磁盘仓已空、账本还有开仓时，仍可按账本补记平仓（其它终端已平）。"""
    from src.account.signal_book import load_book, open_position_rows, record_program_trade
    from src.utils.state_store import default_state_path, manual_close_without_bot, save_state

    root = tmp_path
    record_program_trade(
        root,
        initial_capital=10000,
        symbol="fu2703",
        offset="开仓",
        direction="空",
        price=3861,
        volume=1,
        multiplier=10,
        fill_key="seed-open-fu",
    )
    save_state(
        default_state_path(root),
        {
            "trading_day": str(futures_trading_day()),
            "daily_pnl": 0,
            "positions": {},
        },
    )
    assert open_position_rows(load_book(root))

    # 成交时间必须晚于开仓时间，账本按时间配对才会把仓平掉。
    closed, balance = manual_close_without_bot(
        root,
        symbol="fu2703",
        exit_price=3710,
        multiplier=10,
        initial_capital=10000,
        reason="手工平仓（程序有仓、柜台已空）",
        when="2099-12-08 14:55:00",
    )
    assert closed is not None
    assert closed["side"] == "short"
    assert closed["volume"] == 1
    assert isinstance(balance, float)

    book = load_book(root)
    assert open_position_rows(book) == []
    closes = [row for row in book["trades"] if row.get("offset") == "平仓"]
    assert len(closes) == 1
    assert float(closes[0].get("price") or 0) == 3710
    assert str(closes[0].get("time") or "").startswith("2099-12-08 14:55")
