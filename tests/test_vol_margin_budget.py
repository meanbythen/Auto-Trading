"""按波动分保证金：默认关闭时手数与原来一致，打开后才切开预算。"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from src.risk.margin_budget import (
    budget_shares,
    live_volatility_map,
    trailing_volatility,
)
from src.risk.sizing import PositionSizer


def _cfg(*, enabled: bool = False) -> dict:
    return {
        "trade": {"volume": 2, "symbol": "bu2612"},
        "strategy": {"symbols": ["bu2612", "fu2701"]},
        "backtest": {"slippage_ticks": 0},
        "risk": {
            "sizing_mode": "risk_pct",
            "capital": 100_000,
            "risk_per_trade_pct": 50,
            "min_volume": 1,
            "margin_usage_pct": 100,
            "vol_margin_budget": enabled,
            "vol_margin_cap": 1.0,
            "vol_margin_window": 20,
            "contracts": {
                "bu": {"multiplier": 10, "margin_rate_pct": 10, "price_tick": 1},
                "fu": {"multiplier": 10, "margin_rate_pct": 10, "price_tick": 1},
            },
        },
    }


def _open(cfg: dict, symbol: str, vols: dict[str, float] | None = None):
    return PositionSizer(cfg).calc_open(symbol, 1000, 999, volatilities=vols)


def test_switch_off_ignores_volatility() -> None:
    """关掉时，就算传来两个品种的波动，手数和原因也与不传一样。"""
    plain = _open(_cfg(enabled=False), "bu2612")
    hinted = _open(_cfg(enabled=False), "bu2612", {"bu": 0.1, "fu": 0.4})
    assert plain.volume == hinted.volume
    assert plain.reason == hinted.reason
    assert "波动预算" not in plain.reason


def test_single_symbol_keeps_lots_when_switch_is_on() -> None:
    """只有一个品种时占比是 1，打开开关也不减少手数。"""
    off = _open(_cfg(enabled=False), "bu2612")
    on = _open(_cfg(enabled=True), "bu2612", {"bu2612": 0.2})
    assert on.volume == off.volume
    assert on.volume > 1


def test_two_symbols_share_one_budget_and_favor_the_calmer_one() -> None:
    """两个品种的预算加起来不超过上限，波动小的手数更多，而且都不会比原来更多。"""
    vols = {"bu": 0.1, "fu": 0.4}
    off_bu = _open(_cfg(enabled=False), "bu2612", vols)
    off_fu = _open(_cfg(enabled=False), "fu2701", vols)
    calm = _open(_cfg(enabled=True), "bu2612", vols)
    wild = _open(_cfg(enabled=True), "fu2701", vols)
    assert calm.volume > wild.volume
    assert calm.volume <= off_bu.volume
    assert wild.volume < off_fu.volume
    lot_margin = PositionSizer(_cfg()).margin_for("bu2612", 1000)
    budget = 100_000
    assert calm.volume * lot_margin + wild.volume * lot_margin <= budget + 1e-6
    shares = budget_shares(vols, cap=1.0)
    assert abs(sum(shares.values()) - 1.0) < 1e-9


def test_order_cap_still_takes_the_smaller_lot() -> None:
    """波动预算和单笔上限同时在时，手数取更小的那个。"""
    vols = {"bu": 0.1, "fu": 0.4}
    wild = PositionSizer(_cfg(enabled=True)).calc_open(
        "fu2701", 1000, 999, max_per_order=50, volatilities=vols
    )
    calm = PositionSizer(_cfg(enabled=True)).calc_open(
        "bu2612", 1000, 999, max_per_order=50, volatilities=vols
    )
    assert wild.volume == 20
    assert calm.volume == 50


def test_bad_volatility_keeps_the_original_lots() -> None:
    """有一个品种波动不是正数时，这次预算作废，手数不增加也不改成全仓。"""
    off = _open(_cfg(enabled=False), "bu2612")
    broken = _open(_cfg(enabled=True), "bu2612", {"bu": 0.1, "fu": 0})
    assert broken.volume == off.volume
    assert broken.reason == off.reason
    assert budget_shares({"bu": 0.1, "fu": -1}) == {}


def test_trailing_volatility_needs_a_full_window() -> None:
    """窗口不够、或价格完全不动，都不给出波动，避免拿去当分母。"""
    flat = pd.DataFrame({"close": [100.0] * 30})
    assert trailing_volatility(flat, 20) is None
    short = pd.DataFrame({"close": [100.0 + i for i in range(10)]})
    assert trailing_volatility(short, 20) is None
    moving = pd.DataFrame({"close": [100.0 + (i % 5) for i in range(40)]})
    assert trailing_volatility(moving, 20) is not None
    packed = {
        "bu2612": (moving, None, None),
        "fu2701": (short, None, None),
    }
    assert live_volatility_map(packed, ["bu2612", "fu2701"], 20) is None


def test_shared_margin_pool_is_not_replaced() -> None:
    """组合回测的共享保证金池仍是原来的文件，不改成调用波动预算。"""
    text = Path("src/backtest/portfolio.py").read_text(encoding="utf-8")
    assert "inverse_vol_budget" not in text
    assert "budget_shares" not in text
    assert "def simulate_shared_capital" in text
