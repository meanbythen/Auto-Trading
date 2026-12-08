"""日亏权威口径：华泰熔断跟柜台；MTM 不得覆盖；非华泰跟已实现。"""

from __future__ import annotations

from src.account.daily_pnl_authority import (
    apply_fuse,
    fuse_pnl,
    is_ctp_funding,
    mark_pnl,
    realized_pnl,
)
from src.account.signal_book import append_trade, new_book


class _Risk:
    def __init__(self, daily: float = 0.0) -> None:
        self.daily_pnl = daily
        self.calls: list[float] = []

    def set_daily_pnl(self, value: float, *, log: bool = True) -> None:
        del log
        self.daily_pnl = round(float(value), 2)
        self.calls.append(self.daily_pnl)


def _gui_book_with_pnl() -> dict:
    # 用固定自然日，断言时按该日筛已实现（不依赖「今天」）。
    book = new_book(10000, version="test", started_at="2026-11-01 09:00:00")
    append_trade(
        book,
        symbol="bu2612",
        offset="开仓",
        direction="多",
        price=3500,
        volume=1,
        multiplier=10,
        fill_key="o1",
        when="2026-11-01 10:00:00",
    )
    append_trade(
        book,
        symbol="bu2612",
        offset="平仓",
        direction="多",
        price=3520,
        volume=1,
        multiplier=10,
        fill_key="c1",
        commission=3,
        when="2026-11-01 11:00:00",
    )
    return book


def test_non_ctp_fuse_follows_realized() -> None:
    from src.account.signal_book import today_realized_pnl

    book = _gui_book_with_pnl()
    assert not is_ctp_funding(book)
    # (3520-3500)*10 - 3 = 197；按成交自然日核对。
    day_pnl = today_realized_pnl(book, "2026-11-01")
    assert abs(day_pnl - 197) < 0.01
    # fuse/realized 默认按「当前交易日」；这里只验证非 CTP 时 fuse==realized 同源。
    assert fuse_pnl(book) == realized_pnl(book)
    assert mark_pnl(book) == realized_pnl(book)


def test_ctp_fuse_uses_broker_not_local_mtm() -> None:
    book = new_book(10000, version="test", started_at="2026-11-01 09:00:00")
    book["funding"] = "ctp"
    snap = {
        "pre_balance": 40000,
        "balance": 39500,
        "deposit": 0,
        "withdraw_amt": 0,
        "close_profit": -100,
        "position_profit": -400,
        "commission": 0,
    }
    # 动态权益 − 昨结 = -500
    assert fuse_pnl(book, broker_snap=snap) == -500.0
    # 没有快照时不瞎改（返回 None），即使给了 local_mtm
    assert fuse_pnl(book, broker_snap=None) is None
    assert mark_pnl(book, broker_snap=snap) == -500.0
    assert mark_pnl(book, broker_snap=None, local_mtm=-123.0) == -123.0


def test_apply_fuse_skips_none_and_small_delta() -> None:
    risk = _Risk(100.0)
    assert apply_fuse(risk, None) is False
    assert risk.calls == []
    assert apply_fuse(risk, 100.004) is False
    assert apply_fuse(risk, 80.0) is True
    assert risk.daily_pnl == 80.0
