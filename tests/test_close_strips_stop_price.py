"""平仓即时单不得把 trail_stop 当成 CTP 条件止损价。"""

from __future__ import annotations

from src.scheduler.order_executor import OrderExecutorMixin
from src.strategy.types import StrategyAction, StrategyDecision


def test_strip_close_stop_price_for_flatten() -> None:
    """收盘清仓决策常带 trail_stop；执行前必须清成 0。"""
    decision = StrategyDecision(
        StrategyAction.CLOSE,
        "fu2703",
        "收盘清仓时间到，均线波段强制平仓",
        stop_price=3751.14,
        meta={"force": True},
    )
    old = OrderExecutorMixin._strip_close_stop_price(decision)
    assert old == 3751.14
    assert float(decision.stop_price or 0) == 0.0


def test_contingent_stop_meta_keeps_stop_price() -> None:
    """显式 contingent_stop 才保留 stop_price（保护性条件单路径）。"""
    decision = StrategyDecision(
        StrategyAction.CLOSE,
        "fu2703",
        "条件止损",
        stop_price=3751.14,
        meta={"contingent_stop": True},
    )
    assert OrderExecutorMixin._strip_close_stop_price(decision) is None
    assert float(decision.stop_price or 0) == 3751.14


def test_open_decision_not_stripped() -> None:
    """开仓单的止损价留给开仓后挂保护单，这里不动。"""
    decision = StrategyDecision(
        StrategyAction.BUY_OPEN,
        "fu2703",
        "开多",
        stop_price=3600.0,
    )
    assert OrderExecutorMixin._strip_close_stop_price(decision) is None
    assert float(decision.stop_price or 0) == 3600.0
