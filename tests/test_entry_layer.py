"""策略腿的过滤器和保本。默认不改变原有开仓。"""

from __future__ import annotations

import pandas as pd

from src.strategy.breakeven import tighten_breakeven
from src.strategy.entry_filters import (
    apply_entry_filters,
    filters_for_leg,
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


def _converged_bars() -> pd.DataFrame:
    """先单边涨、后横住，EMA5/10/20 会在尾段收敛。"""
    closes = [10.0 + i for i in range(20)] + [29.0] * 12
    return pd.DataFrame(
        {
            "open": closes,
            "high": [c + 0.5 for c in closes],
            "low": [c - 0.5 for c in closes],
            "close": closes,
        }
    )


def test_divergence_filter_works_for_other_engines() -> None:
    """三线发散是共享过滤器：任何引擎勾上都能拦，默认关时不改变结果。"""
    bars = _converged_bars()
    decision = StrategyDecision(StrategyAction.BUY_OPEN, "fu2703", "突破")
    on = {"divergence": {"enabled": True, "mode": "delta", "a": 5, "b": 10, "c": 20}}
    blocked = apply_entry_filters(decision, bars, on, engine="turtle")
    assert blocked.action == StrategyAction.HOLD
    assert "三线" in blocked.reason

    off = {"divergence": {"enabled": False, "mode": "delta", "a": 5, "b": 10, "c": 20}}
    passed = apply_entry_filters(decision, bars, off, engine="turtle")
    assert passed.action == StrategyAction.BUY_OPEN


def test_ema_swing_divergence_is_not_judged_twice() -> None:
    """均线波段自己带即时价快照判发散，共享层不再判第二遍。"""
    decision = StrategyDecision(StrategyAction.BUY_OPEN, "fu2703", "均线")
    filters = {"divergence": {"enabled": True, "mode": "delta", "a": 5, "b": 10, "c": 20}}
    out = apply_entry_filters(decision, _converged_bars(), filters, engine="ema_swing")
    assert out.action == StrategyAction.BUY_OPEN


def test_divergence_slope_mode_actually_judges() -> None:
    """斜率口径在共享层真的会判：宽度线性扩张放行，收敛或达不到门槛就拦。

    回归点：早前 regression_stats 的导入路径写错，异常被 fail-open 吞掉，
    斜率两档在回测里与「不勾」结果完全一样，等于静默失效。
    """
    from src.strategy.entry_filters import _divergence_ok

    rising = pd.Series([1.0, 1.2, 1.4, 1.6, 1.8, 2.0])
    fast = pd.Series([0.3, 0.36, 0.42, 0.48, 0.54, 0.6])
    slow = pd.Series([0.7, 0.84, 0.98, 1.12, 1.26, 1.4])
    kw = {"lookback": 5, "min_slope": 0.02, "min_t": 1.5, "min_r2": 0.3}
    assert _divergence_ok(rising, fast, slow, 1.5, mode="slope", **kw)[0] is True
    assert _divergence_ok(rising, fast, slow, 1.5, mode="slope_segments", **kw)[0] is True

    falling = pd.Series([2.0, 1.8, 1.6, 1.4, 1.2, 1.0])
    ok, reason = _divergence_ok(falling, fast, slow, 1.5, mode="slope", **kw)
    assert ok is False
    assert "斜率" in reason

    # 门槛抬到 1.0×ATR/根，同样的扩张也过不了，证明不是恒放行。
    assert _divergence_ok(rising, fast, slow, 1.5, mode="slope", **dict(kw, min_slope=1.0))[0] is False


def test_divergence_seeds_from_ema_params_for_old_saved_filters() -> None:
    """老存档的 filters 里没有发散这一块时，从策略参数抄一次，界面与引擎不会打架。"""
    leg = {
        "engine": "ema_swing",
        "modules": {"filters": {"sar": {"enabled": False}}},
        "params": {
            "ema_swing": {
                "use_ema_divergence_filter": True,
                "divergence_mode": "delta",
                "sig_ema_a": 5,
                "sig_ema_b": 10,
                "sig_ema_c": 20,
                "bias_atr_period": 22,
            }
        },
    }
    out = filters_for_leg(leg)
    assert out["divergence"]["enabled"] is True
    assert out["divergence"]["mode"] == "delta"
    assert out["divergence"]["c"] == 20
    assert out["divergence"]["atr_period"] == 22

    synced = sync_ema_params(
        leg["params"],
        {"divergence": {"enabled": False, "mode": "slope", "lookback": 7}},
    )
    assert synced["ema_swing"]["use_ema_divergence_filter"] is False
    assert synced["ema_swing"]["divergence_mode"] == "slope"
    assert synced["ema_swing"]["divergence_lookback"] == 7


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
