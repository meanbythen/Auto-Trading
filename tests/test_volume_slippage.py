"""成交量滑点只做对照：成交价、净盈亏仍按跳数。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from src.backtest.engine import run_backtest
from src.backtest.fill import FillModel
from src.backtest.report_text import backtest_summary_text
from src.backtest.volume_slippage import blend_entry, compare_price, settings


def test_compare_price_uses_participation_share() -> None:
    """参考价 100、1 手、成交量 100、冲击 0.1：参与 1%，买入对照价 100.1。"""
    bought = compare_price(100.0, is_buy=True, lots=1, bar_volume=100.0, impact=0.1, max_share=0.1)
    assert bought == 100.1
    # 50 手吃掉一半，但参与上限是 0.1，所以只让 1 个点。
    capped = compare_price(100.0, is_buy=True, lots=50, bar_volume=100.0, impact=0.1, max_share=0.1)
    assert capped == 101.0
    sold = compare_price(100.0, is_buy=False, lots=1, bar_volume=100.0, impact=0.1, max_share=0.1)
    assert sold == 99.9


def test_missing_volume_leaves_compare_empty() -> None:
    """没有成交量、手数不是正数时不算价，调用方继续用跳数。"""
    assert compare_price(100.0, is_buy=True, lots=1, bar_volume=0, impact=0.1, max_share=0.1) is None
    assert compare_price(100.0, is_buy=True, lots=0, bar_volume=100, impact=0.1, max_share=0.1) is None
    assert blend_entry(100.1, 1, None, 1) is None
    impact, share = settings({})
    assert impact == 0.1
    assert share == 0.1


def test_tick_fill_does_not_read_volume() -> None:
    """现在的跳数公式不看成交量。1 跳、最小变动 1，买入仍是参考价加 1。"""
    fill = FillModel(slippage_ticks=1.0, price_tick=1.0)
    assert fill.buy(100.0) == 101.0
    assert fill.sell(100.0) == 99.0


def _cfg(impact: float) -> dict[str, Any]:
    return {
        "dry_run": True,
        "strategy": {
            "engine": "dual_ma",
            "timeframe": "5",
            "symbols": ["bu"],
            "flatten_at_close": False,
            "market_filter": {"enabled": False},
            "dual_ma": {"short_period": 3, "long_period": 8, "reverse_on_cross": True},
        },
        "trade": {"volume": 1, "symbol": "bu", "ctp": {"price_tick": 1}},
        "schedule": {"trading_sessions": [["09:00", "15:00"]]},
        "risk": {"capital": 14000, "contracts": {"bu": {"multiplier": 10}}},
        "backtest": {
            "slippage_ticks": 1,
            "volume_slip_impact": impact,
            "volume_slip_max_share": 0.1,
            "liquidity": {"block_limit_locked": True, "max_volume_pct": 0, "entry_timeout_bars": 1},
        },
    }


def _bars(volume: float) -> pd.DataFrame:
    idx = pd.date_range("2026-10-23 09:00", periods=80, freq="5min")
    closes = [100.0] * 20 + [100.0 + i for i in range(60)]
    return pd.DataFrame(
        {
            "open": closes,
            "high": [c + 0.4 for c in closes],
            "low": [c - 0.4 for c in closes],
            "close": closes,
            "volume": [volume] * len(closes),
        },
        index=idx,
    )


def _prices(result: Any) -> list[tuple[Any, ...]]:
    return [
        (item.side, item.entry_price, item.exit_price, item.volume, item.pnl)
        for item in result.trades
    ]


def test_changing_impact_does_not_change_tick_fills() -> None:
    """冲击系数只改对照列。开仓价、平仓价、净盈亏保持按 1 跳成交。"""
    bars = _bars(100.0)
    mild = run_backtest(_cfg(0.1), symbol="bu", bars_signal=bars, warmup=10, volume=1)
    heavy = run_backtest(_cfg(0.5), symbol="bu", bars_signal=bars, warmup=10, volume=1)
    assert mild.trades
    assert _prices(mild) == _prices(heavy)
    assert mild.performance.net_pnl == heavy.performance.net_pnl
    assert mild.trades[0].volume_slip_entry != heavy.trades[0].volume_slip_entry
    text = backtest_summary_text(
        mild,
        cfg=_cfg(0.1),
        root_dir=".",
        report_path=Path("report.txt"),
    )
    assert "仍用跳数" in text
    assert "不进净盈亏" in text


def test_zero_volume_keeps_tick_price_and_blank_column() -> None:
    """整段没有成交量时对照列空着，成交价仍和有成交量时的跳数价一致。"""
    quiet = run_backtest(_cfg(0.1), symbol="bu", bars_signal=_bars(0.0), warmup=10, volume=1)
    loud = run_backtest(_cfg(0.1), symbol="bu", bars_signal=_bars(100.0), warmup=10, volume=1)
    assert _prices(quiet) == _prices(loud)
    assert quiet.trades
    assert all(item.volume_slip_entry is None and item.volume_slip_exit is None for item in quiet.trades)
    text = backtest_summary_text(
        quiet,
        cfg=_cfg(0.1),
        root_dir=".",
        report_path=Path("report.txt"),
    )
    assert "没有成交量，成交价仍按跳数" in text


def test_live_order_modules_do_not_import_volume_slippage() -> None:
    """实盘报价不读这列。调度和柜台代码里不应出现这个模块。"""
    root = Path(__file__).resolve().parents[1] / "src"
    for folder in ("scheduler", "trader"):
        for path in (root / folder).rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            assert "volume_slippage" not in text
