"""
事件总线与标准报文。

功能：各层只发布/订阅事件，不互相拿对方的内部对象改来改去。
原理：同步队列，实盘和回测都按发生顺序处理，保证时序。发出去的 payload 先浅拷贝，
避免一个订阅者改字典、另一个订阅者跟着变。

安全版事件驱动改造：
  - publish_safe()：每个 handler 独立 try/except，异常只杀自己，不影响其他 handler 或主循环
  - 事件常量集中管理，避免字符串硬编码
  - 新增 TICK_UPDATE / BAR_CLOSED / POSITION_CHANGED / ORDER_FILLED / INTRADAY_STOP
"""

from __future__ import annotations

from collections import defaultdict
from copy import copy
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Mapping

from loguru import logger

# ── 事件常量 ──────────────────────────────────────────────────
# 现有常量（不动）
SIGNAL = "signal"
ORDER_REQUEST = "order_request"
RISK_BLOCK = "risk_block"
BACKTEST_DONE = "backtest_done"
CROSS_TEST_DONE = "cross_test_done"
CROSS_TEST_START = "cross_test_start"
CROSS_TEST_PROGRESS = "cross_test_progress"
CROSS_TEST_STOPPED = "cross_test_stopped"
CROSS_TEST_FAILED = "cross_test_failed"

# Phase 1 新增：实盘运行期事件
TICK_UPDATE = "tick_update"           # forming K 线新 tick 到达（节流推送）
BAR_CLOSED = "bar_closed"             # K 线收盘（forming 变 closed，立即触发策略）
POSITION_CHANGED = "position_changed" # 持仓变化（开/平/止损）
ORDER_FILLED = "order_filled"         # 成交回报
INTRADAY_STOP = "intraday_stop"       # 盘中止损触发


@dataclass(frozen=True)
class Event:
    """标准事件。data 只放这一件事需要的字段，不塞扫描过程的全部临时变量。"""

    name: str
    data: Mapping[str, Any]
    at: str = field(default_factory=lambda: datetime.now().strftime("%Y-%m-%d %H:%M:%S"))


Handler = Callable[[Event], None]


class EventBus:
    """同步事件总线。回测单线程顺序触发；常驻也用同步，避免乱序。"""

    def __init__(self) -> None:
        self._handlers: dict[str, list[Handler]] = defaultdict(list)

    def subscribe(self, name: str, handler: Handler) -> None:
        """订阅一种事件。同一处理函数只登记一次。"""
        bucket = self._handlers[str(name)]
        if handler not in bucket:
            bucket.append(handler)

    def unsubscribe(self, name: str, handler: Handler) -> None:
        bucket = self._handlers.get(str(name)) or []
        if handler in bucket:
            bucket.remove(handler)

    def publish(self, name: str, data: Mapping[str, Any] | None = None) -> Event:
        """发出事件。订阅者拿到的是副本，改它不会改到别人手里的那份。

        注意：原始 publish() 不隔离 handler 异常（保持向后兼容）。
        新代码应使用 publish_safe() 获得 handler 级异常隔离。
        """
        payload = dict(data or {})
        event = Event(name=str(name), data=payload)
        for handler in list(self._handlers.get(event.name) or []):
            handler(Event(name=event.name, data=copy(payload), at=event.at))
        return event

    def publish_safe(
        self,
        name: str,
        data: Mapping[str, Any] | None = None,
        *,
        suppress_log: bool = False,
    ) -> Event:
        """安全发布：每个 handler 独立 try/except，异常只杀自己。

        关键设计：
        - 同步调用（不引入独立分发线程），保证时序
        - handler 异常不传播到调用方，不影响其他 handler
        - 异常默认 warning 级记录，suppress_log=True 时静默（高频事件如 tick_update 用）
        - 返回 Event 供调用方继续链；订阅者拿到的是 payload 副本
        """
        payload = dict(data or {})
        event = Event(name=str(name), data=payload)
        for handler in list(self._handlers.get(event.name) or []):
            try:
                handler(Event(name=event.name, data=copy(payload), at=event.at))
            except Exception as exc:  # noqa: BLE001 - handler 异常不能反向影响主循环
                if not suppress_log:
                    logger.warning(
                        "事件 [{}] 的 handler 异常，已忽略: {}",
                        name,
                        exc,
                    )
        return event

    # ── 调试/自检 ────────────────────────────────────────────

    def has_handlers(self, name: str) -> bool:
        """这种事件有没有订阅者。publish_safe 前先查一次，没订阅者就跳过构造 payload。"""
        return bool(self._handlers.get(str(name)))

    def handler_count(self, name: str) -> int:
        return len(self._handlers.get(str(name)) or [])

    def clear(self) -> None:
        """清空所有订阅者。测试 teardown 用。"""
        self._handlers.clear()
