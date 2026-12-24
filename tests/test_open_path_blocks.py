"""开仓链路阻塞点回归（67.14.21）。

覆盖四类会让「信号出了却报不到柜台」的阻塞：
1. 保护性条件止损单长期挂在柜台，不能算「上一笔还没完」把开仓锁死；
2. 「上一笔没完」只拦本品种，不能因为别的合约挂着单停掉整个账户；
3. 重连后发现的未完成单终结后要移出 unknown_working，不能永久挡开仓；
4. 非整数最小变动价位（au 0.02、i 0.5）的本机价位校验要和定价同源。
另外覆盖：撤单到阈值后平仓清障仍要真发撤单、发单前置异常收成拒单而不是熔断。
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from src.scheduler.order_executor import OrderExecutorMixin
from src.trader.base import OrderRequest
from src.trader.ctp_gateway import CtpGateway
from src.trader.ctp_logic import (
    OFFSET_CLOSE_TODAY,
    OFFSET_OPEN,
    SessionTracker,
    TrackedOrder,
    check_order_instruction,
)
from src.trader.ctp_trader import CtpTrader
from src.trader.protective import CtpNativeStopAdapter
from tests.test_ctp_channel import FakeClient, _settings


def _trader() -> tuple[CtpTrader, CtpGateway]:
    """连上了的假通道，对账标记为通过，方便只看开仓闸门本身。"""
    gateway = CtpGateway(_settings(), FakeClient())
    gateway.session = SessionTracker(phase="ready")
    cfg = {"dry_run": False, "risk": {"contracts": {"au": {"price_tick": 0.02}}}}
    trader = CtpTrader(cfg, gateway=gateway)
    trader._books_match = True
    return trader, gateway


def test_protective_stop_does_not_block_any_symbol_open() -> None:
    """柜台挂着的条件止损单是保护单，不该被当成「上一笔没完」。"""
    trader, gateway = _trader()
    gateway.table.add(
        TrackedOrder("7", "fu2703", "2", "1", 1, 3630.0, status="submitted", stop_price=3631.0)
    )
    assert trader.has_working_order() is False
    assert trader.has_working_order(include_protective=True) is True
    assert trader.blocks_new_opens("au2701") is False
    assert trader.blocks_new_opens("fu2703") is False


def test_working_open_order_only_blocks_its_own_symbol() -> None:
    """fu 还有一张没完的开仓单，只拦 fu，不能把 au 的开仓一起停掉。"""
    trader, gateway = _trader()
    gateway.table.add(TrackedOrder("8", "fu2703", "1", OFFSET_OPEN, 1, 3650.0, status="submitted"))
    assert trader.blocks_new_opens("fu2703") is True
    assert trader.blocks_new_opens("au2701") is False


def test_resting_close_order_still_blocks_same_symbol() -> None:
    """普通平仓单占着仓时仍按原约定拦住同品种改价重报。"""
    trader, gateway = _trader()
    gateway.table.add(
        TrackedOrder("11", "fu2703", "1", OFFSET_CLOSE_TODAY, 1, 3600.0, status="submitted")
    )
    assert trader.has_working_order("fu2703") is True
    assert trader.blocks_new_opens("fu2703") is True
    assert trader.blocks_new_opens("au2701") is False


def test_unknown_working_is_pruned_when_order_finishes() -> None:
    """重连查到的未完成单结束后要移出 unknown_working，不能永久挡开仓。"""
    trader, gateway = _trader()
    gateway.table.add(TrackedOrder("9", "au2701", "1", OFFSET_OPEN, 1, 958.0, status="submitted"))
    gateway.table.add(TrackedOrder("10", "lh2703", "1", OFFSET_OPEN, 1, 15000.0, status="submitted"))
    gateway.unknown_working = ["9", "10"]
    assert trader.blocks_new_opens("au2701") is True
    assert trader.blocks_new_opens("lh2703") is True
    assert trader.blocks_new_opens("fu2703") is False

    gateway.table.orders["9"].status = "filled"
    gateway._finish_locked(gateway.table.orders["9"])
    assert gateway.unknown_working == ["10"]
    assert trader.blocks_new_opens("au2701") is False
    assert trader.blocks_new_opens("lh2703") is True


def test_sub_one_price_tick_symbol_is_not_rejected_locally() -> None:
    """au 的 tick 是 0.02，本机价位校验必须用合约自己的 tick，不能拿 1.0 去卡。"""
    trader, _gateway = _trader()
    assert trader._instruction_tick("au2702") == pytest.approx(0.02)
    assert trader._instruction_tick("au2701") == pytest.approx(0.02)
    # 品种表没配的合约退回连接档案的 1.0，fu 仍是整数价位。
    assert trader._instruction_tick("fu2703") == pytest.approx(1.0)
    au_tick = trader._instruction_tick("au2702")
    assert check_order_instruction("au2702", 958.34, 1, price_tick=au_tick, max_volume=0) == ""
    assert "最小变动价位" in check_order_instruction(
        "au2702", 958.33, 1, price_tick=au_tick, max_volume=0
    )


def test_foreign_conditional_stop_does_not_block_opens() -> None:
    """重启后柜台查回来的条件止损（foreign）：明知道它一直挂着，不能挡开仓。

    现场：昨天平仓后漏了一张 STP 条件单，今早重启按委托查询带回来，
    没有 stop_price 就被当成「上一笔还没最终回报」，fu2703 整早开不出仓。
    """
    trader, gateway = _trader()
    order = TrackedOrder(
        "11", "fu2703", "1", OFFSET_CLOSE_TODAY, 1, 3747.0, status="submitted",
        stop_price=3750.0,
    )
    order.foreign = True
    gateway.table.add(order)
    gateway.unknown_working = []
    assert trader.has_working_order("fu2703") is False
    assert trader.blocks_new_opens("fu2703") is False


def test_query_order_keeps_stop_price_and_skips_unknown_working() -> None:
    """委托查询要把 StopPrice 带回来：条件单不进 unknown_working，也不挡开仓。"""
    trader, gateway = _trader()
    gateway.on_query_order(
        "12", "3", 0, "fu2703", True,
        price=3747.0, volume=1, direction="1", offset=OFFSET_CLOSE_TODAY,
        stop_price=3750.0,
    )
    order = gateway.table.get("12")
    assert order is not None
    assert order.stop_price == 3750.0
    assert gateway.unknown_working == []
    assert trader.has_working_order("fu2703") is False
    assert trader.blocks_new_opens("fu2703") is False


def test_stale_conditional_without_position_is_cancelled() -> None:
    """没有持仓的遗留条件单要撤掉：留着会一直占委托、触发也被柜台拒。"""
    from src.scheduler.login_flow import LoginFlowMixin

    trader, gateway = _trader()
    order = TrackedOrder(
        "13", "fu2703", "1", OFFSET_CLOSE_TODAY, 1, 3747.0, status="submitted",
        stop_price=3750.0,
    )
    order.foreign = True
    gateway.table.add(order)
    gateway.positions_ready = True
    gateway.positions = {}
    cancelled: list[str] = []
    gateway.cancel = lambda ref: (cancelled.append(ref), (True, ""))[1]  # type: ignore[assignment]

    failed = LoginFlowMixin._cancel_stale_conditionals(SimpleNamespace(trader=trader), trader)
    assert cancelled == ["13"]
    assert failed == set()


def test_stale_conditional_kept_while_position_open() -> None:
    """还有持仓时那张条件单正在保护仓位，不能撤。"""
    from src.scheduler.login_flow import LoginFlowMixin
    from src.trader.ctp_logic import PositionView

    trader, gateway = _trader()
    order = TrackedOrder(
        "14", "fu2703", "1", OFFSET_CLOSE_TODAY, 1, 3747.0, status="submitted",
        stop_price=3750.0,
    )
    order.foreign = True
    gateway.table.add(order)
    gateway.positions_ready = True
    gateway.positions = {"fu2703": PositionView(long_today=1)}
    cancelled: list[str] = []
    gateway.cancel = lambda ref: (cancelled.append(ref), (True, ""))[1]  # type: ignore[assignment]

    failed = LoginFlowMixin._cancel_stale_conditionals(SimpleNamespace(trader=trader), trader)
    assert cancelled == []
    assert failed == set()


def test_close_cleanup_sends_cancel_even_after_threshold() -> None:
    """撤单笔数到阈值后，平仓前清障仍要真发一次撤单，否则平仓会一直卡住。"""
    trader, gateway = _trader()
    gateway.table.add(TrackedOrder("8", "fu2703", "1", OFFSET_OPEN, 1, 3650.0, status="submitted"))
    gateway.activity.cancels = 20
    trader.fetch_working_orders = lambda: (True, [])  # type: ignore[assignment]

    calls: list[str] = []
    gateway.cancel = lambda ref: (calls.append(ref), (True, f"已发送撤单 {ref}"))[1]  # type: ignore[assignment]

    result = trader.cancel_all_working("fu2703", ignore_threshold=True)
    assert result.ok is True
    assert calls == ["8"]

    calls.clear()
    trader.cancel_all_working("fu2703")
    assert calls == []
    assert "阈值" in (trader.cancel_all_working("fu2703").message or "")


def test_pre_submit_exception_becomes_reject_not_raise() -> None:
    """还没发到柜台就出错，收成一条拒单返回，不该让调度层按「结果未知」熔断。"""
    trader, _gateway = _trader()
    trader.connect()

    def boom(_req: OrderRequest):
        raise RuntimeError("plan broken")

    trader._close_plan = boom  # type: ignore[assignment]
    result = trader.place_order(
        OrderRequest("fu2701", "close", 1, 4029, position_side="long")
    )
    assert result.ok is False
    assert "报单前置处理异常" in result.message


def test_post_submit_exception_still_raises() -> None:
    """已经进了 gateway.submit 之后出错，必须上抛，交给调度层熔断和人工核对。"""
    trader, gateway = _trader()
    trader.connect()

    def boom(**_kwargs):
        raise RuntimeError("client broke")

    gateway.submit = boom  # type: ignore[assignment]
    with pytest.raises(RuntimeError):
        trader.place_order(OrderRequest("fu2701", "buy_open", 1, 4000))


# ── 条件止损单：加仓护栏 / 撤单可重试 / 重启清理 ──────────────────


def test_open_allowed_while_protective_stop_rests() -> None:
    """67.16.0 起一张开仓单对应一张条件单，同品种挂着条件止损也允许加仓。"""
    trader, gateway = _trader()
    gateway.table.add(
        TrackedOrder("7", "fu2703", "2", "1", 1, 3630.0, status="submitted", stop_price=3631.0)
    )
    assert trader.has_working_protective("fu2703") is True
    assert trader.has_working_protective("au2701") is False
    trader.connect()
    result = trader.place_order(OrderRequest("fu2703", "buy_open", 1, 3600))
    # 不再被「条件止损占着仓」拦下（假柜台没有完整回报链路，这里只验证拦截已取消）
    assert "条件止损" not in (result.message or "")


def test_cancel_stop_keeps_ref_when_cancel_fails() -> None:
    """撤单失败不能把 ref 丢掉，否则本进程内再也撤不掉这张条件单。"""
    trader, gateway = _trader()
    adapter = CtpNativeStopAdapter(trader)
    adapter._stops["7"] = {
        "symbol": "fu2703", "side": "long", "volume": 1, "stop_price": 3631.0, "seq": 1,
    }

    gateway.cancel = lambda ref: (False, "查询超时")  # type: ignore[assignment]
    assert adapter.cancel_stop("fu2703") is False
    assert "7" in adapter._stops

    gateway.cancel = lambda ref: (True, f"已发送撤单 {ref}")  # type: ignore[assignment]
    assert adapter.cancel_stop("fu2703") is True
    assert "7" not in adapter._stops


def test_place_stop_keeps_existing_stop() -> None:
    """加仓时各自挂各自的条件单，不撤旧单，两张同时有效。"""
    td = SimpleNamespace(
        THOST_FTDC_D_Sell="2",
        THOST_FTDC_D_Buy="1",
        THOST_FTDC_OF_Close="1",
        THOST_FTDC_OF_CloseToday="3",
        THOST_FTDC_OF_CloseYesterday="4",
    )
    calls: list[str] = []
    gateway = SimpleNamespace(
        client=SimpleNamespace(tdapi=td),
        session=SimpleNamespace(ready=True),
        settings=_settings(),
        cancel=lambda ref: (calls.append(f"cancel:{ref}"), (True, "ok"))[1],
        submit=lambda **kwargs: (
            calls.append("submit"), SimpleNamespace(order_ref="9", status="submitted")
        )[1],
    )
    trader = SimpleNamespace(gateway=gateway, cfg={})
    adapter = CtpNativeStopAdapter(trader)
    adapter._stops["7"] = {
        "symbol": "fu2703", "side": "long", "volume": 1, "stop_price": 3631.0, "seq": 1,
    }

    assert adapter.place_stop("fu2703", "long", 1, 3600.0) is True
    assert calls == ["submit"]
    assert adapter.protected_volume("fu2703", "long") == 2


def test_partial_close_cancels_volume_fifo() -> None:
    """部分减仓只按先进先出撤够手数，剩余条件单继续保护剩余仓位。"""
    trader, gateway = _trader()
    adapter = CtpNativeStopAdapter(trader)
    adapter._stops["7"] = {
        "symbol": "fu2703", "side": "long", "volume": 1, "stop_price": 3631.0, "seq": 1,
    }
    adapter._stops["9"] = {
        "symbol": "fu2703", "side": "long", "volume": 1, "stop_price": 3650.0, "seq": 2,
    }
    cancelled: list[str] = []
    gateway.cancel = lambda ref: (cancelled.append(ref), (True, f"撤 {ref}"))[1]  # type: ignore[assignment]

    assert adapter.cancel_stop("fu2703", side="long", volume=1) is True
    assert cancelled == ["7"]
    assert list(adapter._stops) == ["9"]
    assert adapter.protected_volume("fu2703", "long") == 1


def test_cancel_orphans_after_restart(tmp_path) -> None:
    """重启后按落盘记录撤掉上一次进程留下的条件单，撤掉的就从文件里清掉。"""
    settings = _settings()
    settings.project_root = str(tmp_path)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "protective_stops.json").write_text(
        json.dumps({"pending": [{"symbol": "fu2703", "side": "long", "ref": "7"}]}),
        encoding="utf-8",
    )
    gateway = SimpleNamespace(
        session=SimpleNamespace(ready=True),
        settings=settings,
        cancel=lambda ref: (True, f"已发送撤单 {ref}"),
    )
    adapter = CtpNativeStopAdapter(SimpleNamespace(gateway=gateway, cfg={}))
    results = adapter.cancel_orphans()
    assert results == [("7", True, "已发送撤单 7")]
    saved = json.loads((data_dir / "protective_stops.json").read_text(encoding="utf-8"))
    assert saved["pending"] == []


def test_cancel_orphans_treats_missing_order_as_gone(tmp_path) -> None:
    """手动平仓后柜台回「没有这一笔报单」：这张单已经不在了，不该一直报红字。"""
    settings = _settings()
    settings.project_root = str(tmp_path)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "protective_stops.json").write_text(
        json.dumps({"pending": [{"symbol": "fu2703", "side": "long", "ref": "17"}]}),
        encoding="utf-8",
    )
    gateway = SimpleNamespace(
        session=SimpleNamespace(ready=True),
        settings=settings,
        cancel=lambda ref: (False, f"没有这一笔报单：{ref}"),
    )
    adapter = CtpNativeStopAdapter(SimpleNamespace(gateway=gateway, cfg={}))
    results = adapter.cancel_orphans()
    assert results == [("17", True, "没有这一笔报单：17")]
    saved = json.loads((data_dir / "protective_stops.json").read_text(encoding="utf-8"))
    assert saved["pending"] == []
    assert adapter._failed_orphan_symbols == set()


def test_cancel_orphans_keeps_real_failure(tmp_path) -> None:
    """真撤不掉（柜台未就绪、网络断）仍留在记录里，下次启动接着撤。"""
    settings = _settings()
    settings.project_root = str(tmp_path)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "protective_stops.json").write_text(
        json.dumps({"pending": [{"symbol": "fu2703", "side": "long", "ref": "8"}]}),
        encoding="utf-8",
    )
    gateway = SimpleNamespace(
        session=SimpleNamespace(ready=True),
        settings=settings,
        cancel=lambda ref: (False, "撤单发送失败：柜台未就绪"),
    )
    adapter = CtpNativeStopAdapter(SimpleNamespace(gateway=gateway, cfg={}))
    results = adapter.cancel_orphans()
    assert results == [("8", False, "撤单发送失败：柜台未就绪")]
    saved = json.loads((data_dir / "protective_stops.json").read_text(encoding="utf-8"))
    assert [row["ref"] for row in saved["pending"]] == ["8"]
    assert adapter._failed_orphan_symbols == {"fu2703"}


def test_protective_stop_switch_off() -> None:
    """protective_stop 关掉后开仓不再往柜台挂条件单。"""
    trader, gateway = _trader()
    gateway.settings.protective_stop = False
    req = OrderRequest("fu2703", "buy_open", 1, 3600, stop_price=3550)
    trader._maybe_place_protective_stop(req, 1, fill_price=3600)
    assert not hasattr(trader, "_protective_adapter")


def test_close_waits_for_protective_terminal() -> None:
    """撤完条件单要等它终态，等不到只告警，不拦平仓。"""
    trader, gateway = _trader()
    gateway.table.add(
        TrackedOrder("7", "fu2703", "2", "1", 1, 3630.0, status="submitted", stop_price=3631.0)
    )
    holder = SimpleNamespace(trader=trader)
    assert OrderExecutorMixin._wait_protective_terminal(holder, "fu2703", timeout=0.1) is False
    gateway.table.orders["7"].status = "cancelled"
    assert OrderExecutorMixin._wait_protective_terminal(holder, "fu2703", timeout=0.1) is True


# ── 重启后按当前止损价补挂条件止损 ──────────────────────


def test_reprotect_position_places_stop_at_current_price() -> None:
    """重启补挂用传进来的当前止损价，不按开仓价重算。"""
    trader, _gateway = _trader()
    calls: list[dict] = []

    class _Adapter:
        def supported(self) -> bool:
            return True

        def has_stop(self, symbol: str, side: str | None = None) -> bool:
            return False

        def place_stop(self, **kwargs) -> bool:
            calls.append(kwargs)
            return True

    trader._protective_adapter = _Adapter()  # type: ignore[assignment]
    assert trader.reprotect_position("fu2703", "long", 1, 3550.0) is True
    assert calls == [{"symbol": "fu2703", "side": "long", "volume": 1, "stop_price": 3550.0}]


def test_ensure_protection_tops_up_missing_volume() -> None:
    """部分平仓后剩余仓位缺保护，只补差额手数。"""
    trader, _gateway = _trader()
    calls: list[dict] = []

    class _Adapter:
        def supported(self) -> bool:
            return True

        def protected_volume(self, symbol: str, side: str | None = None) -> int:
            return 1

        def place_stop(self, **kwargs) -> bool:
            calls.append(kwargs)
            return True

    trader._protective_adapter = _Adapter()  # type: ignore[assignment]
    placed = trader.ensure_protection([("fu2703", "long", 2, 3550.0)])
    assert placed == 1
    assert calls == [{"symbol": "fu2703", "side": "long", "volume": 1, "stop_price": 3550.0}]


def test_ensure_protection_releases_stale_records() -> None:
    """柜台条件单自己成交后本地记录虚高：删掉多余记录，不重复挂单、不发撤单。"""
    trader, _gateway = _trader()
    released: list[tuple] = []
    placed: list[dict] = []

    class _Adapter:
        def supported(self) -> bool:
            return True

        def protected_volume(self, symbol: str, side: str | None = None) -> int:
            # 旧会话残留 1 手 + 本次开仓刚挂的 1 手
            return 2

        def release_stop(self, symbol: str, side: str | None = None, volume: int | None = None) -> int:
            released.append((symbol, side, volume))
            return 1

        def place_stop(self, **kwargs) -> bool:
            placed.append(kwargs)
            return True

    trader._protective_adapter = _Adapter()  # type: ignore[assignment]
    assert trader.ensure_protection([("lh2703", "short", 1, 8745.0)]) == 0
    assert released == [("lh2703", "short", 1)]
    assert placed == []


def test_reprotect_position_respects_switch() -> None:
    """protective_stop 关掉后重启也不补挂。"""
    trader, gateway = _trader()
    gateway.settings.protective_stop = False
    assert trader.reprotect_position("fu2703", "long", 1, 3550.0) is False
    assert not hasattr(trader, "_protective_adapter")


def test_reprotect_positions_uses_trail_stop() -> None:
    """补挂时优先用移动止损，没有才退回初始止损。"""
    from src.domain.position import PositionState
    from src.scheduler.login_flow import LoginFlowMixin

    calls: list[list[tuple]] = []

    class _Trader:
        def ensure_protection(self, items) -> int:
            calls.append(list(items))
            return len(items)

    runner = SimpleNamespace(
        trader=_Trader(),
        strategy=SimpleNamespace(
            positions={
                "fu2703": PositionState(
                    side="long", volume=1, initial_stop=3500.0, trail_stop=3550.0, symbol="fu2703"
                )
            }
        ),
        root=None,
    )
    LoginFlowMixin._ensure_protection(runner, verbose=True)
    assert calls == [[("fu2703", "long", 1, 3550.0)]]
