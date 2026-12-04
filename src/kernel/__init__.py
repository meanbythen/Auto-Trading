"""
交易内核：发单前的风控链和只读快照。

功能：把「要不要做」从执行器里拆出来。常驻直接调用风控链。
原理：不超过六层。事件总线留给测试和以后真有人订阅时再用，下单热路径不空转。
开平仓规则仍在原来的策略文件里。
"""

from src.kernel.context import BarSnapshot
from src.kernel.events import (
    BACKTEST_DONE,
    BAR_CLOSED,
    CROSS_TEST_DONE,
    CROSS_TEST_FAILED,
    CROSS_TEST_PROGRESS,
    CROSS_TEST_START,
    CROSS_TEST_STOPPED,
    Event,
    EventBus,
    INTRADAY_STOP,
    ORDER_FILLED,
    ORDER_REQUEST,
    POSITION_CHANGED,
    RISK_BLOCK,
    SIGNAL,
    TICK_UPDATE,
)
from src.kernel.risk_chain import (
    GateResult,
    TradeIntent,
    run_early_gates,
    run_pretrade_gates,
    run_send_gates,
)

__all__ = [
    "BACKTEST_DONE",
    "BAR_CLOSED",
    "BarSnapshot",
    "CROSS_TEST_DONE",
    "CROSS_TEST_FAILED",
    "CROSS_TEST_PROGRESS",
    "CROSS_TEST_START",
    "CROSS_TEST_STOPPED",
    "Event",
    "EventBus",
    "GateResult",
    "INTRADAY_STOP",
    "ORDER_FILLED",
    "ORDER_REQUEST",
    "POSITION_CHANGED",
    "RISK_BLOCK",
    "SIGNAL",
    "TICK_UPDATE",
    "TradeIntent",
    "run_early_gates",
    "run_pretrade_gates",
    "run_send_gates",
]
