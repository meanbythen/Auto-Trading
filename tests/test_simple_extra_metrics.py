"""历史回测补充三指标：回撤持续天数、年化收益、单笔极值占比。"""

from __future__ import annotations

from types import SimpleNamespace

from src.backtest.metrics import (
    attach_span_metrics,
    calc_performance,
    format_simple_extra_lines,
)


def _trade(pnl: float) -> SimpleNamespace:
    return SimpleNamespace(
        pnl=pnl,
        commission=0.0,
        entry_time="2020-01-01 00:00:00",
        exit_time="2020-01-02 00:00:00",
    )


def test_max_win_share_and_extremes():
    # 净利 150；最大一笔赚 100 → 占净利约 66.7%
    trades = [_trade(100.0), _trade(-50.0), _trade(100.0)]
    equity = [10000.0, 10100.0, 10050.0, 10150.0]
    times = ["2020-01-01", "2020-01-10", "2020-01-20", "2020-02-01"]
    perf = calc_performance(trades, equity, min_trades=2, times=times)
    assert perf.max_win == 100.0
    assert perf.max_loss == -50.0
    assert abs(float(perf.max_win_share) - 100.0 / 150.0) < 1e-9

    attach_span_metrics(
        perf,
        capital=10000.0,
        equity=equity,
        times=times,
        start="2020-01-01",
        end="2020-02-01",
    )
    assert perf.drawdown_days >= 0
    assert perf.annual_return is not None

    text = "\n".join(format_simple_extra_lines(perf))
    assert "回撤持续" in text
    assert "年化收益" in text
    assert "单笔极值" in text


def test_format_lines_when_missing():
    lines = format_simple_extra_lines(
        {"drawdown_days": 0, "annual_return": None, "max_win": 0, "max_loss": 0, "max_win_share": None}
    )
    assert any("—" in line for line in lines)
