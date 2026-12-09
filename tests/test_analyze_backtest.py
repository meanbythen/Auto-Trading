"""回测分析基座：路径风险 + 成交层蒙特卡洛。"""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

from src.backtest.analyze import (
    AnalyzeOptions,
    analyze_backtest,
    build_monte_carlo_bundle,
    format_analysis_lines,
)
from src.backtest.metrics import Performance
from src.backtest.risk_metrics import MIN_RISK_DAYS, risk_summary


def _equity_days(n: int = 25, start: float = 100_000.0) -> tuple[list[float], list[str]]:
    base = date(2024, 1, 2)
    equity = [start]
    times = [base.isoformat()]
    cash = start
    # 制造有涨有跌的日收益，保证波动与 VaR 能算
    steps = [0.01, -0.008, 0.012, -0.015, 0.006] * ((n // 5) + 2)
    for i in range(n):
        cash *= 1.0 + steps[i]
        equity.append(cash)
        times.append((base + timedelta(days=i + 1)).isoformat())
    return equity, times


def test_risk_summary_includes_vol_and_money():
    equity, times = _equity_days(MIN_RISK_DAYS + 2)
    summary = risk_summary(equity, times, capital=100_000.0)
    assert summary["vol_daily"] is not None
    assert summary["vol_annual"] is not None
    assert summary["var"]["95"] is not None
    assert summary["var_money"]["95"] is not None
    assert summary["var_money"]["95"] == round(float(summary["var"]["95"]) * 100_000.0, 2)


def test_analyze_backtest_writes_analysis():
    equity, times = _equity_days(25)
    trades = [
        SimpleNamespace(pnl=200.0, volume=1),
        SimpleNamespace(pnl=-80.0, volume=1),
        SimpleNamespace(pnl=150.0, volume=1),
        SimpleNamespace(pnl=-60.0, volume=1),
        SimpleNamespace(pnl=90.0, volume=1),
        SimpleNamespace(pnl=-40.0, volume=1),
        SimpleNamespace(pnl=120.0, volume=1),
        SimpleNamespace(pnl=-30.0, volume=1),
        SimpleNamespace(pnl=70.0, volume=1),
    ]
    result = SimpleNamespace(
        symbol="lh2703",
        trades=trades,
        equity=equity,
        equity_times=times,
        params_snapshot={"capital": 100_000.0},
        analysis={},
        performance=Performance(trades=len(trades), net_pnl=sum(t.pnl for t in trades)),
    )
    box = analyze_backtest(
        result,
        cfg={"risk": {"capital": 100_000}},
        options=AnalyzeOptions(mc_runs=50, seed=1),
    )
    assert result.analysis is box
    assert box["path_risk"]["days"] >= MIN_RISK_DAYS
    assert box["monte_carlo"]["runs"] == 50
    assert "execution" in box["monte_carlo"]
    text = "\n".join(format_analysis_lines(box))
    assert "路径风险" in text
    assert "成交打乱" in text
    assert "回撤超过" in text or "执行噪声" in text


def test_build_monte_carlo_bundle_skips_short_sample():
    box = build_monte_carlo_bundle(
        [SimpleNamespace(pnl=1.0, volume=1)],
        capital=10_000,
        include_execution=True,
        n_runs=50,
    )
    assert box.get("skipped") is True
