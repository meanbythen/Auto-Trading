"""Trader 基类：默认 "not supported" 实现 + 事件回调异常分支。"""
from __future__ import annotations


from src.trader.base import TraderBase


class _ConcreteTrader(TraderBase):
    """只覆盖 abstract 方法，其他用 base 默认实现。"""

    def __init__(self):
        self.FILL_EVENT = "fill"

    def place_order(self, *a, **kw):
        pass

    def submit(self, *a, **kw):
        pass


def test_cancel_ref_default_not_supported():
    t = _ConcreteTrader()
    result = t.cancel_ref("R001")
    assert result.ok is False
    assert "not supported" in result.message


def test_cancel_all_working_default_not_supported():
    t = _ConcreteTrader()
    result = t.cancel_all_working()
    assert result.ok is False
    assert "not supported" in result.message


def test_cancel_latest_default_not_supported():
    t = _ConcreteTrader()
    result = t.cancel_latest()
    assert result.ok is False
    assert "not supported" in result.message


def test_fetch_account_snapshot_default_not_supported():
    t = _ConcreteTrader()
    ok, msg = t.fetch_account_snapshot()
    assert ok is False
    assert "not supported" in msg


def test_fetch_contracts_default_not_supported():
    t = _ConcreteTrader()
    ok, msg = t.fetch_contracts()
    assert ok is False
    assert "not supported" in msg


def test_fetch_contract_costs_default_returns_false_empty_dict():
    t = _ConcreteTrader()
    ok, data = t.fetch_contract_costs("m2501")
    assert ok is False
    assert data == {}


def test_notify_fill_via_bus_publish_safe_exception_guarded():
    """L198-199：EventBus.publish_safe 抛异常 → warning 不崩。"""

    class _BadBus:
        def has_handlers(self, event):
            return True

        def publish_safe(self, *a, **kw):
            raise RuntimeError("bus 炸了")

    t = _ConcreteTrader()
    t._event_bus = _BadBus()
    t._notify_fill({"price": 3280})  # 不应崩


def test_notify_fill_via_handler_exception_guarded():
    """L205-206：handler 抛异常 → warning 不崩。"""

    def _bad_handler(report):
        raise RuntimeError("handler 炸了")

    t = _ConcreteTrader()
    t._fill_handler = _bad_handler
    t._notify_fill({"price": 3280})


def test_notify_fill_book_then_bus_handler_returns_false():
    """L219：handler 返回 False → handler_ok = False。"""

    def _bad_handler(report):
        return False

    t = _ConcreteTrader()
    t._fill_handler = _bad_handler
    ok = t.notify_fill_book_then_bus({"price": 3280})
    assert ok is False


def test_notify_fill_book_then_bus_handler_exception_guarded():
    """L221-222：notify_fill_book_then_bus 里 handler 抛异常 → handler_ok=False。"""

    def _bad_handler(report):
        raise RuntimeError("handler 炸了")

    t = _ConcreteTrader()
    t._fill_handler = _bad_handler
    ok = t.notify_fill_book_then_bus({"price": 3280})
    assert ok is False


def test_notify_fill_book_then_bus_bus_publish_exception_guarded():
    """L227-228：notify_fill_book_then_bus 里 EventBus.publish_safe 抛异常 → warning。"""

    class _BadBus:
        def publish_safe(self, *a, **kw):
            raise RuntimeError("bus 炸了")

    t = _ConcreteTrader()
    t._event_bus = _BadBus()
    t.notify_fill_book_then_bus({"price": 3280})  # 不应崩
