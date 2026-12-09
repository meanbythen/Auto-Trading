"""63.10.1 / 64.0.0 架构审计：手数累加、止损三层、空成交绩效、VaR 解包。"""

from __future__ import annotations

from src.backtest.metrics import calc_performance
from src.domain.position import PositionState
from src.risk.portfolio_risk import (
    PortfolioRiskPolicy,
    PortfolioRiskState,
    evaluate_open as port_evaluate_open,
    historical_var_cvar,
)
from src.strategy.fill_accounting import (
    apply_open_lots,
    book_open_fill,
    resolve_stop_after_fill,
    stop_direction_violated,
)
from src.strategy.trend_base import TrendStrategyBase
from src.strategy.types import StrategyAction


def test_apply_open_lots_accumulates_same_side():
    pos = PositionState(symbol="fu2701", side="long", volume=2, entry_price=100.0)
    apply_open_lots(pos, "long", 110.0, 3)
    assert pos.volume == 5
    assert abs(pos.entry_price - (100 * 2 + 110 * 3) / 5) < 1e-9


def test_resolve_stop_after_fill_long_gap():
    # 开多：成交 100，信号止损 105 → 方向反了，应按比例压到成交价下方
    stop, corrected = resolve_stop_after_fill(
        "long", 100.0, 105.0, atr=None, atr_mult=2.0, pct_fallback=0.01
    )
    assert corrected is True
    assert stop < 100.0
    assert not stop_direction_violated("long", 100.0, stop)


def test_book_open_fill_partial_then_add():
    pos = PositionState(symbol="lh2701")
    book_open_fill(pos, side="short", price=200.0, volume=1, stop_in=210.0, atr=5.0, atr_mult=2.0)
    assert pos.side == "short" and pos.volume == 1
    first_stop = pos.initial_stop
    book_open_fill(pos, side="short", price=198.0, volume=2, stop_in=first_stop, atr=5.0, atr_mult=2.0)
    assert pos.volume == 3
    assert pos.initial_stop >= 198.0  # 空仓止损在上方


def test_trend_base_on_filled_accumulates():
    class _Dummy(TrendStrategyBase):
        section = "dummy"
        label = "测"

        def prepare(self, bars):  # noqa: ANN001
            return {}

        def entry_signal(self, bars, bar, ind):  # noqa: ANN001
            return None

        def exit_reason(self, bars, bar, pos, ind):  # noqa: ANN001
            return None

        def trail_stop(self, bars, bar, pos, ind):  # noqa: ANN001
            return float(pos.trail_stop or 0)

    s = _Dummy({"strategy": {"dummy": {}}, "trade": {"symbol": "fu2701", "volume": 1}, "risk": {}})
    s.on_filled("fu2701", StrategyAction.BUY_OPEN, 100.0, 1, initial_stop=95.0)
    s.on_filled("fu2701", StrategyAction.BUY_OPEN, 102.0, 2, initial_stop=95.0)
    pos = s.positions["fu2701"]
    assert pos.volume == 3
    assert abs(pos.entry_price - (100 + 102 * 2) / 3) < 1e-9


def test_calc_performance_equity_only_not_zero_drawdown():
    equity = [100_000.0, 110_000.0, 90_000.0, 95_000.0]
    times = ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04"]
    perf = calc_performance([], equity, times=times)
    assert perf.trades == 0
    assert perf.max_drawdown > 0
    assert perf.max_drawdown_pct > 0
    assert abs(perf.net_pnl - (95_000.0 - 100_000.0)) < 1e-9


def test_check_var_uses_var_not_cvar():
    """构造：CVaR 很大、VaR 很小——若误用 CVaR 会拦，用真 VaR 则过。"""
    # 绝大多数日子小亏/小赚，极少数暴亏 → CVaR >> VaR
    daily = [(f"d{i}", 1.0) for i in range(50)]
    daily += [("bad1", -10_000.0), ("bad2", -10_000.0), ("bad3", -10_000.0)]
    var, cvar = historical_var_cvar([p for _, p in daily])
    assert cvar >= var
    equity = 1_000_000.0
    # 限额卡在 VaR 与 CVaR 之间（都换成占权益%）
    var_pct = var / equity * 100.0
    cvar_pct = cvar / equity * 100.0
    assert cvar_pct > var_pct
    limit = (var_pct + cvar_pct) / 2.0
    policy = PortfolioRiskPolicy(max_var_95_pct=limit)
    state = PortfolioRiskState(equity=equity, daily_pnl_history=daily)
    ok, reason = port_evaluate_open(policy, state)
    # 真 VaR < limit < CVaR → 应放行；若仍误用 CVaR 会拦截
    assert ok is True, reason
