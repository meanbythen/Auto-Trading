"""交易通道契约：任何 TraderBase 实现都必须满足的最小行为。

新增 sim/gui/ctp 之外的通道时，先让这一组用例通过，再补通道专属测试。
契约说明见 docs/trader契约.md。
"""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from datetime import datetime

import pytest

from src.trader.base import Capabilities, OrderRequest, OrderResult, TraderBase, capabilities_for
from src.trader.ctp_trader import CtpTrader
from src.trader.factory import create_trader, list_executors
from src.trader.gui_trader import GuiTrader
from src.trader.sim_trader import SimTrader


def _cfg(root, executor: str) -> dict:
    return {"dry_run": True, "trade": {"executor": executor}, "_project_root": str(root)}


@pytest.fixture(params=list_executors())
def channel(request, tmp_path):
    """覆盖工厂里注册的每个通道；构造过程不允许连接柜台。"""
    name = request.param
    return name, create_trader(_cfg(tmp_path, name))


class _RecordingTrader(TraderBase):
    """只验证基类便捷方法，不碰任何真实通道。"""

    def __init__(self) -> None:
        self.requests: list[OrderRequest] = []

    @property
    def capabilities(self) -> Capabilities:
        return Capabilities()

    def place_order(self, req: OrderRequest) -> OrderResult:
        self.requests.append(req)
        return OrderResult(ok=True, message="recorded", order_id=str(len(self.requests)))


def test_registered_channel_is_trader_and_capability_matches(channel) -> None:
    """注册通道必须继承基类，能力对象稳定、只读，并与通道名声明一致。"""
    name, trader = channel
    assert isinstance(trader, TraderBase)

    caps = trader.capabilities
    assert isinstance(caps, Capabilities)
    assert caps == trader.capabilities
    assert caps == capabilities_for(name)
    with pytest.raises(FrozenInstanceError):
        setattr(caps, "can_query_orders", True)


def test_constructor_has_no_connection_side_effect(tmp_path) -> None:
    """构造只准备状态，不连柜台、不加载动态库；dry_run 下 connect 必须拒绝。"""
    trader = create_trader(_cfg(tmp_path, "ctp"))
    assert isinstance(trader, CtpTrader)
    assert trader.gateway.client is None

    ok, reason = trader.connect()
    assert ok is False
    assert reason


def test_dry_run_gui_does_not_pin_window(tmp_path) -> None:
    """GUI 通道构造时不能抢窗口或点击，只有真正下单才操作桌面。"""
    trader = create_trader(_cfg(tmp_path, "gui"))
    assert isinstance(trader, GuiTrader)
    assert trader.capabilities.window_driven is True
    assert trader._pinned_hwnd == 0


def test_convenience_methods_map_to_declared_sides() -> None:
    """基类三个便捷方法必须原样映射到买开/卖开/平仓，不能悄悄改方向。"""
    trader = _RecordingTrader()
    trader.buy_open("fu2701", 2, 3000.0)
    trader.sell_open("fu2701", 1)
    trader.close_position("fu2701", 3, 3010.0)

    assert [(req.side, req.volume, req.price) for req in trader.requests] == [
        ("buy_open", 2, 3000.0),
        ("sell_open", 1, None),
        ("close", 3, 3010.0),
    ]


def test_sim_place_order_result_and_record(tmp_path) -> None:
    """成功结果字段齐全，且同一 trace_id/order_id 能写进通道记录文件。"""
    trader = SimTrader(tmp_path / "data")
    req = OrderRequest("fu2701", "buy_open", 1, 3000.0)

    result = trader.place_order(req)

    assert result.ok is True
    assert result.message
    assert result.order_id
    assert datetime.fromisoformat(result.created_at)
    assert isinstance(result.raw, dict)
    assert isinstance(result.assumed_fill, bool)
    assert result.raw["trace_id"] == req.trace_id
    assert result.raw["symbol"] == req.symbol

    lines = (tmp_path / "data" / "sim_orders.jsonl").read_text(encoding="utf-8").splitlines()
    row = json.loads(lines[-1])
    assert row["order_id"] == result.order_id
    assert row["trace_id"] == req.trace_id


def test_request_and_rejection_result_defaults_are_isolated() -> None:
    """请求之间不共享可变默认值；拒单结果保持空订单号、空附加数据。"""
    first = OrderRequest("fu2701", "buy_open", 1)
    second = OrderRequest("fu2701", "buy_open", 1)

    assert first.trace_id and second.trace_id
    assert first.trace_id != second.trace_id
    assert first.meta is not second.meta
    assert first.gui_price == "opponent"

    failed = OrderResult(ok=False, message="rejected")
    assert failed.order_id == ""
    assert failed.raw == {}
    assert failed.assumed_fill is False


# ── 基类接口强制校验（60.22.24 引入 TraderBase 完整声明）────────────

def test_all_executors_have_every_base_declared_method(channel) -> None:
    """所有已注册通道必须具备 TraderBase 声明的公共方法。默认实现也算。"""
    name, trader = channel

    # 从基类提取所有非私有、非属性方法名（排除 place_order 已是 abstractmethod）
    base_methods = sorted(
        {
            m
            for m in dir(TraderBase)
            if not m.startswith("_")
            and m not in {"capabilities"}
            and callable(getattr(TraderBase, m, None))
        }
    )

    missing = [m for m in base_methods if not hasattr(trader, m) or not callable(getattr(trader, m, None))]
    assert missing == [], f"executor={name} 缺少基类声明方法: {missing}"


def test_base_default_implementations_are_noop() -> None:
    """TraderBase 默认实现对 dry-run / 空壳执行器必须安全，不能真调柜台。"""

    class _Empty(TraderBase):
        @property
        def capabilities(self) -> Capabilities:
            return Capabilities()

        def place_order(self, req: OrderRequest) -> OrderResult:
            return OrderResult(ok=False, message="stub")

    base_only = _Empty()
    assert base_only.connect() == (True, "no-op: executor 无需主动连接")
    assert base_only.has_working_order() is False
    assert base_only.blocks_new_opens() is False
    assert base_only.reconcile() == (True, "no-op: executor 无需对账")


def test_notify_fill_book_then_bus_calls_handler_even_with_subscribers() -> None:
    """CTP 语义：有 EventBus 订阅者时 fill_handler 仍必须先被调用。"""
    from src.kernel.events import EventBus

    class _Empty(TraderBase):
        @property
        def capabilities(self) -> Capabilities:
            return Capabilities()

        def place_order(self, req: OrderRequest) -> OrderResult:
            return OrderResult(ok=False, message="stub")

    bus = EventBus()
    seen: list[str] = []

    def _on_bus(event) -> None:
        seen.append(f"bus:{event.data.get('id')}")

    def _on_handler(report: dict) -> bool:
        seen.append(f"handler:{report.get('id')}")
        return True

    bus.subscribe("order_filled", _on_bus)
    trader = _Empty()
    trader.set_event_bus(bus)
    trader.set_fill_handler(_on_handler)
    assert trader.notify_fill_book_then_bus({"id": "1"}) is True
    assert seen == ["handler:1", "bus:1"]

    # 旁路语义：有总线时不调 handler（sim 防双记）
    seen.clear()
    trader._notify_fill({"id": "2"})
    assert seen == ["bus:2"]
