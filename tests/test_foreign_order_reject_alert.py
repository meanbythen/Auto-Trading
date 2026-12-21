"""障碍 1 修复验收：foreign order 的拒单必须记 error，不能静默。

场景：CTP 条件止损单触发后，柜台自动生成的限价单 OrderRef 是柜台编号，
本地 table 里查不到。这种 foreign order 被交易所拒时：
  - on_reject：找不到 order 也要记 logger.error，让用户知道止损可能没执行
  - on_order_status：foreign order 变 rejected 时记 logger.error

修复前：on_reject 找不到 order 直接 return 什么都不打；
        on_order_status 里 foreign rejected 只记 info。

项目用 loguru，标准 logging.caplog 抓不到，改用 monkeypatch 捕获 logger.error/info 调用。
"""

from __future__ import annotations

import threading

import pytest

from src.trader import ctp_gateway
from src.trader.ctp_gateway import CtpGateway


class _Settings:
    """最小 gateway settings。"""

    account_kind = "sim"
    user_id = "test"


def _bare_gateway() -> CtpGateway:
    """构造一个不调 __init__ 的 gateway，只带 on_reject/on_order_status 需要的最小状态。"""
    from src.trader.ctp_logic import OrderTable

    gw = CtpGateway.__new__(CtpGateway)
    gw._lock = threading.Lock()
    gw.table = OrderTable()
    gw.foreign_reports = 0
    gw.settings = _Settings()
    gw._waiters = {}
    gw.order_event_handler = None
    gw._ready_event = threading.Event()
    return gw


class _LogCapture:
    """捕获 loguru 的 error / info 调用。"""

    def __init__(self) -> None:
        self.errors: list[str] = []
        self.infos: list[str] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def _error(msg: str, *args, **kwargs) -> None:
            self.errors.append(str(msg).format(*args, **kwargs) if args else str(msg))

        def _info(msg: str, *args, **kwargs) -> None:
            self.infos.append(str(msg).format(*args, **kwargs) if args else str(msg))

        monkeypatch.setattr(ctp_gateway.logger, "error", _error)
        monkeypatch.setattr(ctp_gateway.logger, "info", _info)


def test_on_reject_foreign_order_logs_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """on_reject 找不到 order 时必须记 error。"""
    cap = _LogCapture()
    cap.install(monkeypatch)
    gw = _bare_gateway()

    gw.on_reject("99999", "价格非最小单位的倍数")

    assert any("99999" in m for m in cap.errors), f"foreign reject 没记 error：{cap.errors}"
    assert any("价格非最小单位的倍数" in m for m in cap.errors)


def test_on_order_status_foreign_rejected_logs_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """on_order_status 里 foreign order 变 rejected 时必须记 error。"""
    cap = _LogCapture()
    cap.install(monkeypatch)
    gw = _bare_gateway()

    gw.on_order_status(
        "88888",  # 柜台编号，本地 table 没有
        "rejected",
        0,
        "价格超出涨跌停",
        exchange_id="SHFE",
        order_sys_id="123",
        front_id=1,
        session_id=2,
        detail={
            "symbol": "bu2612",
            "direction": "2",
            "offset": "1",
            "price": 3800.0,
            "volume": 1,
        },
    )

    assert any("88888" in m for m in cap.errors), f"foreign rejected 没记 error：{cap.errors}"
    assert any("bu2612" in m for m in cap.errors)


def test_on_order_status_local_rejected_stays_info(monkeypatch: pytest.MonkeyPatch) -> None:
    """本地 order 的 rejected 仍走 info 路径（非 foreign）。"""
    from src.trader.ctp_logic import TrackedOrder

    cap = _LogCapture()
    cap.install(monkeypatch)
    gw = _bare_gateway()
    order = TrackedOrder(
        order_ref="1",
        symbol="bu2612",
        direction="2",
        offset="1",
        volume=1,
        price=3800.0,
    )
    gw.table.add(order)

    gw.on_order_status("1", "rejected", 0, "资金不足")

    # 本地 order 走 info 路径
    assert any("1" in m for m in cap.infos)
    # 不应误触发 foreign error 路径
    assert not any("条件止损" in m for m in cap.errors)
