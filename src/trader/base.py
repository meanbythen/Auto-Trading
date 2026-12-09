"""
交易执行抽象层
功能：定义「下单请求 / 回报」统一接口，方便在 模拟、GUI点击、CTP 之间切换。
原理：策略只依赖 TraderBase，不关心底层怎么成交（依赖倒置 / 策略模式）。

事件化（60.22.24）：通道的成交回报 / 持仓变化等通知优先 publish 到 EventBus，
上层 subscribe("order_filled") 即可收到。同时保留 set_fill_handler 作为 fallback——
没有 EventBus 的场景（探针工具、单测、外部直接调 trader）照常工作。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Literal, TYPE_CHECKING

from loguru import logger

from src.trader.order_timeline import new_trace_id

if TYPE_CHECKING:
    from src.kernel.events import EventBus


Side = Literal["buy_open", "sell_open", "close"]


@dataclass(frozen=True)
class Capabilities:
    """通道能力。风控、调度和界面只看这里，不看具体是哪一家。"""

    can_query_positions: bool = False
    can_query_orders: bool = False
    confirms_fill: bool = False
    supports_symbol_switch: bool = False
    supports_price_mode: bool = False
    supports_cancel: bool = False
    # 靠桌面窗口点击下单：需要打开软件、登录、标定坐标、改价格方式。
    window_driven: bool = False
    # 断线后由柜台/通道自行重连，并在恢复后先查未完成报单再允许新开。
    supports_reconnect: bool = False
    # 开仓成交后能挂柜台保护单（条件止损平仓）；调度层据此决定要不要依赖通道侧兜底。
    supports_protective_stop: bool = False
    # 同一报单可分多笔成交回报入账，且有去重键（TradeID / 报单号+累计手）。
    supports_partial_fills: bool = False
    # 能发带 StopPrice 的条件止损单（与「保护单适配器」同一能力的声明口）。
    supports_conditional_stop: bool = False

    @property
    def orders_via_broker(self) -> bool:
        """委托直接进柜台报单表，并且能查柜台委托（CTP 这一类）。"""
        return self.confirms_fill and self.can_query_orders


# 各通道的默认能力。未知通道按「只能下单、不能查询」处理。
DEFAULT_CAPABILITIES: dict[str, Capabilities] = {
    "sim": Capabilities(
        confirms_fill=True,
        supports_symbol_switch=True,
        supports_price_mode=True,
        supports_partial_fills=True,
    ),
    "gui": Capabilities(
        supports_symbol_switch=True,
        supports_price_mode=True,
        window_driven=True,
    ),
    "ctp": Capabilities(
        can_query_positions=True,
        can_query_orders=True,
        confirms_fill=True,
        supports_symbol_switch=True,
        supports_price_mode=True,
        supports_cancel=True,
        supports_reconnect=True,
        supports_protective_stop=True,
        supports_partial_fills=True,
        supports_conditional_stop=True,
    ),
}


def capabilities_for(executor: Any) -> Capabilities:
    """按通道名取默认能力。认不出来的通道按「只能下单、不能查询」处理。"""
    name = str(executor or "").strip().lower()
    return DEFAULT_CAPABILITIES.get(name, Capabilities())


@dataclass
class OrderRequest:
    """一笔下单请求。"""

    symbol: str
    side: Side
    volume: int
    price: float | None = None   # None 表示市价/跟盘（GUI 场景常不填）
    # opponent：启动常驻用的价格方式，不改价格框，沿用对手价。
    # limit：下单模拟器把 price 打进价格框，用来挂一张远离现价的委托。
    gui_price: Literal["opponent", "limit"] = "opponent"
    remark: str = ""
    # 平仓时告诉 CTP 现在是多仓还是空仓。多仓卖平，空仓买平。GUI 点击不使用这两个字段。
    position_side: str | None = None
    stop_price: float | None = None
    bar_id: str = ""
    # 本地时间线关联号和价格证据；不会作为柜台编号或柜台成交证明。
    trace_id: str = field(default_factory=new_trace_id)
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class OrderResult:
    """下单结果。"""

    ok: bool
    message: str
    order_id: str = ""
    raw: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    # True=仅表示「指令已发出」，并非交易所成交确认（GUI 点击路径典型如此）
    assumed_fill: bool = False


class TraderBase(ABC):
    """所有交易执行器的基类。"""

    # ── 事件名常量（与 src.kernel.events 对齐） ─────────────
    FILL_EVENT = "order_filled"
    ORDER_EVENT = "order_changed"
    POSITION_EVENT = "position_changed"
    ACCOUNT_EVENT = "account_changed"

    # ── 事件总线注入 ────────────────────────────────────────
    # 通道有成交/持仓变化时优先 publish 到 EventBus；没有 EventBus 时 fallback 到 set_fill_handler。

    def set_event_bus(self, bus: EventBus | None) -> None:
        """注入 EventBus。None 表示清除。"""
        self._event_bus: EventBus | None = bus

    # ── 构造时就初始化 handler / event_bus slot ────────────

    def __init__(self) -> None:
        self._fill_handler: Callable[..., Any] | None = None
        self._event_bus: EventBus | None = None

    @property
    def capabilities(self) -> Capabilities:
        """通道能力。默认只能下单：不查柜台、不确认成交、不依赖窗口。"""
        return Capabilities()

    @abstractmethod
    def place_order(self, req: OrderRequest) -> OrderResult:
        """提交报单。"""

    def buy_open(self, symbol: str, volume: int, price: float | None = None) -> OrderResult:
        """买开（做多开仓）。"""
        return self.place_order(OrderRequest(symbol, "buy_open", volume, price))

    def sell_open(self, symbol: str, volume: int, price: float | None = None) -> OrderResult:
        """卖开（做空开仓）。"""
        return self.place_order(OrderRequest(symbol, "sell_open", volume, price))

    def close_position(self, symbol: str, volume: int, price: float | None = None) -> OrderResult:
        """平仓。"""
        return self.place_order(OrderRequest(symbol, "close", volume, price))

    # ── 生命周期 ────────────────────────────────────────────
    # 默认实现都是 no-op，通道自己覆盖。dry-run / 模拟场景下 connect() 直接 True。

    def connect(self) -> tuple[bool, str]:
        """建立柜台/会话连接。失败返回 (False, 可读原因)。"""
        return True, "no-op: executor 无需主动连接"

    def shutdown(self) -> None:
        """关闭柜台/会话连接。默认 no-op。"""

    # ── 回报注册 ────────────────────────────────────────────

    def set_fill_handler(self, handler: Callable[..., Any] | None) -> None:
        """注册成交/回报回调。None 表示取消。默认实现存一个 attr。

        通道语义分两种（62.1.0 起写清，勿再写成「有总线就不调 handler」一刀切）：
        - 柜台 CTP：gateway 内先调 fill_handler 记账，再 publish order_filled 通知对账。
        - sim：账记在 order_executor；此处 _notify_fill 只作「总线或 handler」旁路通知。
        """
        self._fill_handler: Callable[..., Any] | None = handler

    def _notify_fill(self, report: dict[str, Any]) -> None:
        """旁路通知（sim 等）：有 EventBus 订阅者则只发事件，否则调 fill_handler。

        不用于 CTP 入账。CTP 必须走 notify_fill_book_then_bus / gateway._account_fill。
        """
        bus = getattr(self, "_event_bus", None)
        handler = getattr(self, "_fill_handler", None)
        if bus is not None and bus.has_handlers(self.FILL_EVENT):
            try:
                bus.publish_safe(self.FILL_EVENT, report, suppress_log=True)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "EventBus {} publish 异常: {}", self.FILL_EVENT, exc
                )
        elif handler is not None:
            try:
                handler(report)
            except Exception as exc:  # noqa: BLE001
                logger.warning("fill_handler 异常: {}", exc)

    def notify_fill_book_then_bus(self, report: dict[str, Any]) -> bool:
        """柜台语义：先 fill_handler 记账，再 EventBus 通知。返回 handler 是否成功。

        CTP gateway 主路径与本方法同序；单测与文档以此为准。
        """
        handler = getattr(self, "_fill_handler", None)
        handler_ok = True
        if handler is not None:
            try:
                result = handler(report)
                if result is False:
                    handler_ok = False
            except Exception as exc:  # noqa: BLE001
                handler_ok = False
                logger.warning("fill_handler 异常: {}", exc)
        bus = getattr(self, "_event_bus", None)
        if bus is not None:
            try:
                bus.publish_safe(self.FILL_EVENT, report, suppress_log=True)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "EventBus {} publish 异常: {}", self.FILL_EVENT, exc
                )
        return handler_ok

    # ── 撤单 ────────────────────────────────────────────────
    # 默认实现返回 not supported（gui_trader 默认能力）。CTP 覆盖。

    def cancel_ref(self, order_ref: str) -> OrderResult:
        """按本地引用号撤单。"""
        return OrderResult(ok=False, message="not supported: cancel_ref")

    def cancel_all_working(self, symbol: str = "") -> OrderResult:
        """撤销所有未完成委托。symbol 为空撤全部。"""
        return OrderResult(ok=False, message="not supported: cancel_all_working")

    def cancel_latest(self, symbol: str = "") -> OrderResult:
        """撤销最新一笔未完成委托。"""
        return OrderResult(ok=False, message="not supported: cancel_latest")

    # ── 查询 ────────────────────────────────────────────────
    # 默认实现返回 not supported（tuple[False, ...]）。CTP 覆盖真实查询。

    def fetch_account_snapshot(self) -> tuple[bool, str]:
        """拉取账户快照（资金、持仓、可用资金等）。"""
        return False, "not supported: fetch_account_snapshot"

    def fetch_contracts(self, keyword: str = "") -> tuple[bool, str]:
        """按关键字拉取合约列表。"""
        return False, "not supported: fetch_contracts"

    def fetch_contract_costs(self, symbol: str) -> tuple[bool, dict[str, Any]]:
        """拉取某合约的手续费/保证金/乘数等。"""
        return False, {}

    def fetch_working_orders(self) -> tuple[bool, str]:
        """拉取所有未完成委托。"""
        return False, "not supported: fetch_working_orders"

    def fetch_trades(self) -> tuple[bool, str]:
        """拉取当日成交明细。"""
        return False, "not supported: fetch_trades"

    # ── 状态查询 ────────────────────────────────────────────

    def has_working_order(self, symbol: str | None = None) -> bool:
        """是否存在未完成委托。symbol=None 全量检查。"""
        return False

    def blocks_new_opens(self) -> bool:
        """通道是否在熔断/对账异常状态，应暂停开新仓。"""
        return False

    # ── 对账 ────────────────────────────────────────────────

    def reconcile(self, *args: Any, **kwargs: Any) -> tuple[bool, str]:
        """触发三方对账（本地/柜台/交易通道）。默认 no-op。"""
        return True, "no-op: executor 无需对账"
