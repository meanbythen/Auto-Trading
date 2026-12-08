"""保证金重放：买/卖 + 平今 也能正确加减占用。"""

from __future__ import annotations

from src.account.signal_book import new_book
from src.account.signal_stats import _margin_curve


def test_margin_curve_releases_on_buy_close_after_sell_open() -> None:
    """卖开 → 买平：平仓后保证金应回到接近 0（不再只加不减）。"""
    book = new_book(10000, version="test", started_at="2026-12-08 08:00:00")
    book["trades"] = [
        {
            "time": "2026-12-08 09:14:47",
            "symbol": "lh2703",
            "offset": "开仓",
            "direction": "卖",
            "price": 8995.0,
            "volume": 1,
            "multiplier": 16.0,
            "commission": 30.28,
            "fill_key": "a",
            "reason": "",
            "bar_id": "",
            "stop_price": 0.0,
        },
        {
            "time": "2026-12-08 09:35:09",
            "symbol": "lh2703",
            "offset": "平仓",
            "direction": "买",
            "price": 9055.0,
            "volume": 1,
            "multiplier": 16.0,
            "commission": 30.28,
            "fill_key": "b",
            "reason": "",
            "bar_id": "",
            "stop_price": 0.0,
        },
    ]
    points = _margin_curve(book, margin_rate=0.12, margin_rates=None)
    assert len(points) == 2
    assert points[0][1] > 0
    assert abs(points[1][1]) < 0.01


def test_margin_curve_releases_on_close_today() -> None:
    """平今也要释放保证金。"""
    book = new_book(10000, version="test", started_at="2026-12-07 20:00:00")
    book["trades"] = [
        {
            "time": "2026-12-07 21:00:11",
            "symbol": "fu2703",
            "offset": "开仓",
            "direction": "买",
            "price": 3739.0,
            "volume": 1,
            "multiplier": 10.0,
            "commission": 1.94,
            "fill_key": "c",
            "reason": "",
            "bar_id": "",
            "stop_price": 0.0,
        },
        {
            "time": "2026-12-07 21:35:03",
            "symbol": "fu2703",
            "offset": "平今",
            "direction": "卖",
            "price": 3781.0,
            "volume": 1,
            "multiplier": 10.0,
            "commission": 0.0,
            "fill_key": "d",
            "reason": "",
            "bar_id": "",
            "stop_price": 0.0,
        },
    ]
    points = _margin_curve(book, margin_rate=0.12, margin_rates=None)
    assert points[0][1] > 0
    assert abs(points[1][1]) < 0.01
