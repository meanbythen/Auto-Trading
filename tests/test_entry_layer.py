"""策略腿的过滤器和保本。默认不改变原有开仓。"""

from __future__ import annotations

import pandas as pd

from src.strategy.breakeven import tighten_breakeven
from src.strategy.entry_filters import (
    apply_entry_filters,
    filters_from_ema,
    sync_ema_params,
)
from src.strategy.types import StrategyAction, StrategyDecision


class _Pos:
    def __init__(self, side: str, entry: float, initial: float, trail: float) -> None:
        self.side = side
        self.entry_price = entry
        self.initial_stop = initial
        self.trail_stop = trail


def test_breakeven_only_tightens_and_defaults_off() -> None:
    """赚到 1 倍初始风险才收到成本价；止损已经更紧时不动。关着时完全不动。"""
    held = _Pos("long", 100, 90, 90)
    assert tighten_breakeven(held, high=109, low=100, enabled=True, r_mult=1) is False
    assert held.trail_stop == 90
    assert tighten_breakeven(held, high=111, low=100, enabled=False, r_mult=1) is False
    assert tighten_breakeven(held, high=111, low=100, enabled=True, r_mult=1) is True
    assert held.trail_stop == 100
    # 成本价在现有止损下方时，多单不能把止损放宽。
    tighter = _Pos("long", 100, 90, 101)
    assert tighten_breakeven(tighter, high=120, low=100, enabled=True) is False
    assert tighter.trail_stop == 101
    short = _Pos("short", 100, 110, 110)
    assert tighten_breakeven(short, high=100, low=89, enabled=True, r_mult=1) is True
    assert short.trail_stop == 100


def test_disabled_filters_do_not_block_and_record_side() -> None:
    """闸门全关时，开仓动作保持不变，只补上方向。"""
    bars = pd.DataFrame(
        {
            "open": [10, 11, 12, 13, 14, 15],
            "high": [11, 12, 13, 14, 15, 16],
            "low": [9, 10, 11, 12, 13, 14],
            "close": [10.5, 11.5, 12.5, 13.5, 14.5, 15.5],
        }
    )
    decision = StrategyDecision(StrategyAction.BUY_OPEN, "fu2703", "突破")
    out = apply_entry_filters(decision, bars, None, engine="turtle")
    assert out.action == StrategyAction.BUY_OPEN
    assert out.meta["side"] == "long"


def test_ema_swing_owned_gates_are_not_applied_twice() -> None:
    """均线波段自己已经判过 SAR。共享层再判一次会把原来能开的单停掉。"""
    bars = pd.DataFrame(
        {
            "open": [10.0] * 30,
            "high": [11.0] * 30,
            "low": [9.0] * 30,
            "close": [10.0] * 30,
        }
    )
    filters = filters_from_ema({"use_sar": True, "use_bias_filter": True})
    decision = StrategyDecision(StrategyAction.BUY_OPEN, "fu2703", "均线", stop_price=1)
    out = apply_entry_filters(decision, bars, filters, engine="ema_swing")
    assert out.action == StrategyAction.BUY_OPEN


def test_sync_keeps_direction_lengths_and_slope_sentinel() -> None:
    """写回过滤器时，不改方向均线根数；斜率没开时保留 0（表示跟止损均线）。"""
    params = {"ema_swing": {"dir_ema_fast": 60, "dir_ema_slow": 120, "slope_ema": 0, "use_slope_filter": False}}
    filters = filters_from_ema(params["ema_swing"])
    synced = sync_ema_params(params, filters)
    assert synced["ema_swing"]["dir_ema_fast"] == 60
    assert synced["ema_swing"]["slope_ema"] == 0
    assert synced["ema_swing"]["use_sar"] is True


def test_enabled_filter_does_not_pass_when_bars_are_missing() -> None:
    """勾了过滤器但 K 线不够时不能放行，否则等于这个闸门没生效。"""
    decision = StrategyDecision(StrategyAction.BUY_OPEN, "fu2703", "突破")
    filters = {"sar": {"enabled": True}}
    out = apply_entry_filters(decision, None, filters, engine="turtle")
    assert out.action == StrategyAction.HOLD
    assert "K线不够" in out.reason


def test_close_guard_blocks_other_engines_near_session_end() -> None:
    """收盘前停开不只给均线波段。其它策略勾了分钟数，临近收盘也不开。"""
    from datetime import datetime

    bars = pd.DataFrame(
        {
            "open": [10, 11, 12, 13, 14, 15],
            "high": [11, 12, 13, 14, 15, 16],
            "low": [9, 10, 11, 12, 13, 14],
            "close": [10.5, 11.5, 12.5, 13.5, 14.5, 15.5],
        }
    )
    filters = {"close_guard_min": 10}
    late = apply_entry_filters(
        StrategyDecision(StrategyAction.BUY_OPEN, "fu2703", "突破"),
        bars,
        filters,
        engine="turtle",
        when=datetime(2026, 12, 11, 14, 56),
        timeframe="15",
    )
    assert late.action == StrategyAction.HOLD
    midday = apply_entry_filters(
        StrategyDecision(StrategyAction.BUY_OPEN, "fu2703", "突破"),
        bars,
        filters,
        engine="turtle",
        when=datetime(2026, 12, 11, 10, 0),
        timeframe="15",
    )
    assert midday.action == StrategyAction.BUY_OPEN
    # 均线波段自己会在策略里判收盘前停开，共享层不再拦第二次。
    owned = apply_entry_filters(
        StrategyDecision(StrategyAction.BUY_OPEN, "fu2703", "均线"),
        bars,
        filters,
        engine="ema_swing",
        when=datetime(2026, 12, 11, 14, 56),
        timeframe="15",
    )
    assert owned.action == StrategyAction.BUY_OPEN


def test_bias_limit_is_the_only_switch() -> None:
    """勾选关着但上限是 3.5，仍算打开；上限写成 0 才是关。"""
    copied = filters_from_ema({"use_bias_filter": False, "max_entry_bias_atr": 3.5})
    assert copied["bias"]["enabled"] is True
    assert copied["bias"]["max_atr"] == 3.5
    off = filters_from_ema({"use_bias_filter": True, "max_entry_bias_atr": 0})
    assert off["bias"]["enabled"] is False
    synced = sync_ema_params(
        {"ema_swing": {}},
        {"bias": {"enabled": False, "max_atr": 3.5, "atr_period": 20}},
    )
    assert synced["ema_swing"]["use_bias_filter"] is True
    assert synced["ema_swing"]["max_entry_bias_atr"] == 3.5


def test_shared_bias_follows_the_number() -> None:
    """别的策略也只看上限。勾选关着、上限仍大于 0，照样不追。"""
    bars = pd.DataFrame(
        {
            "open": [100.0] * 30,
            "high": [101.0] * 30,
            "low": [99.0] * 30,
            "close": [100.0] * 30,
        }
    )
    blocked = apply_entry_filters(
        StrategyDecision(StrategyAction.SELL_OPEN, "cu2701", "突破", stop_price=150),
        bars,
        {"bias": {"enabled": False, "max_atr": 3.5, "atr_period": 20}},
        engine="keltner",
    )
    assert blocked.action == StrategyAction.HOLD
    assert "乖离" in blocked.reason
    opened = apply_entry_filters(
        StrategyDecision(StrategyAction.SELL_OPEN, "cu2701", "突破", stop_price=150),
        bars,
        {"bias": {"enabled": True, "max_atr": 0, "atr_period": 20}},
        engine="keltner",
    )
    assert opened.action == StrategyAction.SELL_OPEN
