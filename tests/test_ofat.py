"""控制变量对照：因素写入与选优。"""

from __future__ import annotations

from src.backtest.ofat import (
    OfatRunMetrics,
    apply_factor,
    baseline_value,
    list_factors,
    pick_best,
)


def test_list_factors_ema_swing_has_bias_and_slope() -> None:
    ids = {f.id for f in list_factors(engine="ema_swing")}
    assert "use_slope_filter" in ids
    assert "use_dir_gap_filter" in ids
    assert "max_entry_bias_atr" in ids
    assert "flatten_at_close" in ids


def test_apply_factor_opens_bias_when_distance_set() -> None:
    cfg = {"strategy": {"engine": "ema_swing", "ema_swing": {"use_bias_filter": False, "max_entry_bias_atr": 0.0}}}
    fac = next(f for f in list_factors(engine="ema_swing") if f.id == "max_entry_bias_atr")
    out = apply_factor(cfg, fac, 2.5)
    box = out["strategy"]["ema_swing"]
    assert box["max_entry_bias_atr"] == 2.5
    assert box["use_bias_filter"] is True


def test_apply_factor_timeframe_sets_trail() -> None:
    cfg = {"strategy": {"engine": "ema_swing", "timeframe": "15", "trail_timeframe": "15"}}
    fac = next(f for f in list_factors(engine="ema_swing") if f.id == "timeframe")
    out = apply_factor(cfg, fac, "30")
    assert out["strategy"]["timeframe"] == "30"
    assert out["strategy"]["trail_timeframe"] == "30"


def test_pick_best_prefers_cover_and_pf() -> None:
    rows = [
        OfatRunMetrics(
            factor_id="x",
            factor_label="x",
            value=False,
            is_baseline=True,
            trades=100,
            net_pnl=1000,
            profit_factor=1.2,
            expectancy=0.1,
            max_drawdown=2000,
            max_drawdown_pct=0.2,
            profit_cover=-1000,
            conclusion="watch",
        ),
        OfatRunMetrics(
            factor_id="x",
            factor_label="x",
            value=True,
            is_baseline=False,
            trades=90,
            net_pnl=5000,
            profit_factor=1.5,
            expectancy=0.2,
            max_drawdown=1000,
            max_drawdown_pct=0.08,
            profit_cover=4000,
            conclusion="pass",
        ),
    ]
    best = pick_best(rows)
    assert best is not None
    assert best.value is True


def test_baseline_value_reads_nested() -> None:
    cfg = {"strategy": {"ema_swing": {"use_slope_filter": True}}}
    fac = next(f for f in list_factors(engine="ema_swing") if f.id == "use_slope_filter")
    assert baseline_value(cfg, fac) is True
