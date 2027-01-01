"""结构化止损标签与事后止损评估模块测试。"""

from __future__ import annotations

import copy
from datetime import datetime, timedelta

import pandas as pd
import pytest

from src.backtest.stop_eval import (
    StopEvalParams,
    collect_stop_outcomes,
    format_stop_eval_lines,
    summarize_stop_outcomes,
)
from src.backtest.stop_tags import (
    KIND_DISASTER,
    KIND_NON_STOP,
    KIND_PROFIT_PROTECTION,
    KIND_TECHNICAL,
    KIND_TREND_LOGIC,
    classify_exit,
)


class _StopStrategy:
    price_stop = "atr"


def test_classify_exit_maps_stop_taxonomy() -> None:
    """平仓原因要稳定分到初始/趋势逻辑/技术/浮盈保护/非止损。"""
    tag = classify_exit("EMA5/EMA20死叉，大方向反了，平多")
    assert (tag.kind, tag.subtype, tag.is_stop) == (
        KIND_TREND_LOGIC,
        "dir_cross",
        True,
    )

    tag = classify_exit("短期 EMA5/10/20 多头排列破坏，开仓逻辑不成立，平多")
    assert (tag.kind, tag.subtype) == (KIND_TECHNICAL, "stack_break")

    tag = classify_exit("SAR 翻绿点（收盘 99.00 到 SAR 100 下方），平多")
    assert (tag.kind, tag.subtype) == (KIND_TECHNICAL, "sar_flip")

    tag = classify_exit("收盘 101.00 站上多空分界线 EMA60=100，结构破了，平空")
    assert (tag.kind, tag.subtype) == (KIND_TECHNICAL, "boundary_break")

    tag = classify_exit(
        "碰到固定 ATR 止损 99.00，平仓", strategy=_StopStrategy()
    )
    assert (tag.kind, tag.subtype) == (KIND_DISASTER, "fixed_atr")

    tag = classify_exit("碰到移动 EMA 止损 99.00，平仓")
    assert (tag.kind, tag.subtype) == (KIND_PROFIT_PROTECTION, "trail_stop")

    tag = classify_exit(
        "通用止损（前高低点止损）：前5根最低 109.00 触及，平多",
        meta={"generic_stop": True},
        generic_kind="prior_extreme",
    )
    assert (tag.kind, tag.subtype) == (
        KIND_PROFIT_PROTECTION,
        "generic_prior_extreme",
    )

    tag = classify_exit(
        "通用止损（盈利1ATR后保本）：保本线 101.00 触及，平多",
        meta={"generic_stop": True},
        generic_kind="breakeven",
    )
    assert (tag.kind, tag.subtype) == (KIND_PROFIT_PROTECTION, "generic_breakeven")

    tag = classify_exit("收盘清仓（14:55）")
    assert (tag.kind, tag.subtype, tag.is_stop) == (
        KIND_NON_STOP,
        "close_flatten",
        False,
    )

    tag = classify_exit("开空信号反手", override="reverse")
    assert (tag.kind, tag.subtype, tag.is_stop) == (KIND_NON_STOP, "reverse", False)

    tag = classify_exit("持仓已满 10 根，按规则离场")
    assert (tag.kind, tag.subtype, tag.is_stop) == (
        KIND_NON_STOP,
        "active_exit",
        False,
    )


def _synthetic_bars() -> pd.DataFrame:
    """先下跌给出向下参照趋势，出场后先反弹再继续下跌。"""
    idx = pd.date_range("2026-01-05 09:00", periods=26, freq="5min")
    closes: list[float] = []
    for i in range(len(idx)):
        if i <= 9:
            close = 120.0 - 2.0 * i
        elif i == 10:
            close = 101.0
        elif i == 11:
            close = 104.0
        elif i == 12:
            close = 103.0
        elif i == 13:
            close = 100.0
        elif i == 14:
            close = 99.0
        elif i == 15:
            close = 98.0
        elif i <= 18:
            close = 97.0 - 0.5 * (i - 16)
        else:
            close = 96.0 - 1.0 * (i - 18)
        closes.append(close)
    bars = pd.DataFrame(
        {
            "open": closes,
            "high": [c + 0.5 for c in closes],
            "low": [c - 0.5 for c in closes],
            "close": closes,
            "volume": 100.0,
        },
        index=idx,
    )
    bars.loc[idx[11], "high"] = 104.0
    bars.loc[idx[13], "low"] = 98.0
    bars.loc[idx[14], "low"] = 98.0
    return bars


def _synthetic_trades(bars: pd.DataFrame) -> list[dict[str, object]]:
    idx = bars.index
    return [
        {
            "symbol": "bu",
            "side": "short",
            "entry_time": str(idx[8]),
            "entry_price": 100.0,
            "exit_time": str(idx[10]),
            "exit_price": 102.0,
            "pnl": -20.0,
            "risk": 20.0,
            "initial_stop": 102.0,
            "stop_kind": KIND_TECHNICAL,
            "stop_subtype": "sar_flip",
            "exit_is_stop": True,
            "reason_exit": "SAR 翻红点，平空",
        },
        {
            "symbol": "bu",
            "side": "short",
            "entry_time": str(idx[15]),
            "entry_price": 98.0,
            "exit_time": str(idx[18]),
            "exit_price": 97.0,
            "pnl": 10.0,
            "risk": 20.0,
            "initial_stop": 100.0,
            "stop_kind": KIND_TECHNICAL,
            "stop_subtype": "stack_break",
            "exit_is_stop": True,
            "reason_exit": "短期均线空头排列破坏",
        },
    ]


def _params() -> StopEvalParams:
    return StopEvalParams(
        horizon_bars=5,
        reentry_window_bars=15,
        reversal_threshold_r=1.0,
        ref_ema=5,
        ref_slope_bars=2,
        ref_flat_pct=0.0005,
    )


def test_stop_eval_tracks_reentry_loss_and_protection() -> None:
    bars = _synthetic_bars()
    trades = _synthetic_trades(bars)
    params = _params()
    outcomes = collect_stop_outcomes(trades, bars, params=params)
    assert len(outcomes) == 2
    first, second = outcomes

    # 第一笔空单：出场前参照趋势仍向下，止损后先反弹 1R（真反转），随后再入空单。
    assert first["trend_state"] == "down"
    assert first["trend_unchanged"] is True
    assert first["post_adverse_r"] == pytest.approx(1.0)
    assert first["post_favorable_r"] == pytest.approx(2.25)
    assert first["reversal"] == "true_reversal"
    assert first["reentered"] is True
    assert first["reentry_gap_r"] == pytest.approx(2.0)
    assert first["reentry_missed_r"] == pytest.approx(2.0)
    assert first["realized_r"] == pytest.approx(-1.0)
    assert first["mae_r"] == pytest.approx(2.25)

    # 第二笔：趋势未变且未再入，止损后继续下跌，记踏空而非再入。
    assert second["trend_unchanged"] is True
    assert second["reentered"] is False
    assert second["no_reentry_missed_r"] == pytest.approx(4.25)
    assert second["reversal"] == "false_reversal"

    summary = summarize_stop_outcomes(outcomes, params=params)
    overall = summary["overall"]
    assert overall["stop_exits"] == 2
    assert overall["reversal"]["true"] == 1
    assert overall["reversal"]["false"] == 1
    assert overall["reversal"]["accuracy"] == pytest.approx(0.5)
    assert overall["trend_unchanged"] == 2
    assert overall["reentry"]["count"] == 1
    assert overall["reentry"]["gap_r"]["avg"] == pytest.approx(2.0)
    assert overall["no_reentry_missed"]["count"] == 1
    assert overall["protection"]["protected_1r"] == 1
    assert overall["protection"]["rate_1r"] == pytest.approx(0.5)
    assert overall["protection"]["premature_1r"] == 2
    assert overall["protection"]["avoided_r_sum"] == pytest.approx(1.0)

    # 子类型拆分：具体止损规则要能单独统计，而不是混在一个"止损"里。
    assert "sar_flip" in summary["by_subtype"]
    assert "stack_break" in summary["by_subtype"]
    sar = summary["by_subtype"]["sar_flip"]
    assert sar["stop_exits"] == 1
    assert sar["reentry"]["count"] == 1
    assert sar["reentry"]["gap_r"]["avg"] == pytest.approx(2.0)
    assert sar["reversal"]["accuracy"] == pytest.approx(1.0)

    text = "\n".join(format_stop_eval_lines(summary))
    assert "止损事后评估" in text
    assert "仅事后回看" in text
    assert "再入点差均值 +2.00R" in text
    assert "SAR 翻向" in text


def test_stop_eval_uses_future_only_after_exit() -> None:
    """事前趋势只用到离场前K线；改未来K线只应改变事后结果，不应改变 trend_state。"""
    bars = _synthetic_bars()
    trade = _synthetic_trades(bars)[0]
    params = _params()
    before = copy.deepcopy(trade)
    first = collect_stop_outcomes([trade], bars, params=params)[0]
    assert trade == before, "评估不应改写成交"

    changed = bars.copy()
    changed.loc[changed.index[11] :, ["high", "low", "close"]] = 1000.0
    second = collect_stop_outcomes([trade], changed, params=params)[0]
    assert second["trend_state"] == first["trend_state"]
    assert second["trend_unchanged"] == first["trend_unchanged"]
    assert second["post_adverse_r"] != first["post_adverse_r"]


def _engine_case() -> tuple[pd.DataFrame, dict[str, object]]:
    closes = [90.0 if i % 2 == 0 else 110.0 for i in range(40)]
    closes += [130.0, 131.0, 120.0, 115.0, 110.0, 105.0]
    idx = [datetime(2026, 10, 16, 9, 0) + timedelta(minutes=5 * i) for i in range(len(closes))]
    bars = pd.DataFrame(
        {
            "open": closes,
            "high": [c + 1 for c in closes],
            "low": [c - 1 for c in closes],
            "close": closes,
            "volume": [100.0] * len(closes),
        },
        index=idx,
    )
    cfg: dict[str, object] = {
        "dry_run": True,
        "strategy": {
            "engine": "trend_follow",
            "timeframe": "5",
            "symbols": ["bu"],
            "flatten_times": ["14:55", "22:55"],
            "flatten_at_close": False,
            "market_filter": {"enabled": False},
            "generic_stop": {"kind": "prior_extreme", "lookback": 5},
            "trend_follow": {
                "entry_bars": 20,
                "exit_bars": 8,
                "atr_period": 14,
                "atr_mult": 10.0,
                "flatten_at_close": False,
            },
        },
        "trade": {"volume": 1, "symbol": "bu", "ctp": {"price_tick": 1}},
        "schedule": {"trading_sessions": [["09:00", "15:00"]]},
        "risk": {"capital": 14000, "contracts": {"bu": {"multiplier": 10}}},
        "backtest": {"slippage_ticks": 0},
    }
    return bars, cfg


def test_engine_writes_structured_tags_and_report_lines() -> None:
    """回测引擎要写结构化标签、初始止损和 stop_evaluation，并出现在报告里。"""
    from src.backtest.engine import run_backtest
    from src.backtest.report_text import backtest_summary_text

    bars, cfg = _engine_case()
    result = run_backtest(cfg, symbol="bu", bars_signal=bars, warmup=20, volume=1)
    assert result.trades
    stopped = [trade for trade in result.trades if trade.exit_is_stop]
    assert stopped, "至少要有一笔带止损标签的离场"
    for trade in stopped:
        assert trade.stop_kind
        assert trade.stop_subtype
        assert trade.initial_stop is not None
        assert trade.stop_price is not None
    generic = [trade for trade in stopped if "通用止损" in trade.reason_exit]
    assert generic
    assert generic[0].stop_kind == KIND_PROFIT_PROTECTION
    assert generic[0].stop_subtype == "generic_prior_extreme"

    payload = result.to_dict()
    assert isinstance(payload["stop_evaluation"], dict)
    assert payload["stop_evaluation"]["stop_exits"] >= 1
    assert "profit_protection" in payload["stop_evaluation"]["by_kind"]
    from pathlib import Path

    text = backtest_summary_text(
        result, cfg=cfg, root_dir=".", report_path=Path("report.txt")
    )
    assert "止损事后评估" in text
    assert "通用前高低点止损" in text


def test_engine_signal_decisions_do_not_depend_on_future_bars() -> None:
    """截断未来K线后，已发生的开仓/止损/标签不能改变（开平仓信号无未来函数）。"""
    from src.backtest.engine import run_backtest

    bars, cfg = _engine_case()
    full = run_backtest(cfg, symbol="bu", bars_signal=bars, warmup=20, volume=1)
    # 截到第 45 根，恰好包含完整止损出场，之后没有新的开平仓机会。
    cut_bars = bars.iloc[:45]
    cut = run_backtest(cfg, symbol="bu", bars_signal=cut_bars, warmup=20, volume=1)
    full_rows = [
        (
            t.entry_time,
            t.exit_time,
            t.entry_price,
            t.exit_price,
            t.reason_exit,
            t.stop_kind,
            t.stop_subtype,
            t.exit_is_stop,
        )
        for t in full.trades
        if pd.Timestamp(t.exit_time) <= cut_bars.index[-1]
    ]
    cut_rows = [
        (
            t.entry_time,
            t.exit_time,
            t.entry_price,
            t.exit_price,
            t.reason_exit,
            t.stop_kind,
            t.stop_subtype,
            t.exit_is_stop,
        )
        for t in cut.trades
        if t.reason_exit != "回测结束强平"
    ]
    assert cut_rows
    assert cut_rows == full_rows
