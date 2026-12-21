"""sim_counter_client.py 的纯函数 + SimCounterClient 事件路由 / release 早返回测试。

不启动真实仿真柜台进程；事件路由通过直接调 `_on_event` 覆盖。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.trader import sim_counter_client as scc


# ── _as_int 纯函数 ──

def test_as_int_int_passthrough():
    assert scc._as_int(42) == 42


def test_as_int_string_number():
    assert scc._as_int("7") == 7


def test_as_int_bogus_returns_minus_one():
    assert scc._as_int(None) == -1
    assert scc._as_int("abc") == -1
    assert scc._as_int(3.7) == 3  # float 转 int 是合法的


# ── SimCounterClient 事件路由 ──

class CapturingListener:
    """记录 listener 被调用的事件名和参数。"""

    def __init__(self):
        self.calls: list[tuple[str, tuple]] = []

    def on_connected(self):
        self.calls.append(("connected", ()))

    def on_auth(self, ok, message):
        self.calls.append(("auth", (ok, message)))

    def on_login(self, ok, front_id, session_id, trading_day, message, max_order_ref):
        self.calls.append(("login", (ok, front_id, session_id, trading_day, message, max_order_ref)))

    def on_confirm(self, ok, message):
        self.calls.append(("confirm", (ok, message)))

    def on_reject(self, order_ref, message):
        self.calls.append(("reject", (order_ref, message)))

    def on_cancel_error(self, order_ref, message):
        self.calls.append(("cancel_error", (order_ref, message)))

    def on_order_status(
        self, order_ref, status_code, filled, message, exchange,
        order_sys_id, front_id, session_id, instrument,
    ):
        self.calls.append(("order_status", (order_ref, status_code, filled, message, exchange,
                                             order_sys_id, front_id, session_id, instrument)))

    def on_trade(self, order_ref, price, volume, data):
        self.calls.append(("trade", (order_ref, price, volume, data)))

    def on_query_order(self, order_ref, status_code, filled, symbol, is_last,
                       exchange, order_sys_id, front_id, session_id, price,
                       volume, direction, offset, message, insert_time, hedge, remaining):
        self.calls.append(("query_order", (order_ref, status_code, filled, symbol, is_last)))

    def on_position_row(self, row, is_last):
        self.calls.append(("position", (row, is_last)))

    def on_account(self, row, is_last):
        self.calls.append(("account", (row, is_last)))

    def on_query_trade(self, row, is_last):
        self.calls.append(("query_trade", (row, is_last)))

    def on_contract_row(self, row, is_last):
        self.calls.append(("contract", (row, is_last)))

    def on_margin_row(self, row, is_last):
        self.calls.append(("margin", (row, is_last)))

    def on_commission_row(self, row, is_last):
        self.calls.append(("commission", (row, is_last)))

    def on_instrument(self, row, is_last, message):
        self.calls.append(("instrument", (row, is_last, message)))

    def on_disconnected(self, reason):
        self.calls.append(("disconnected", (reason,)))


def _make_client(listener=None):
    c = scc.SimCounterClient()
    c.listener = listener or CapturingListener()
    return c


def test_on_event_connected():
    listener = CapturingListener()
    _make_client(listener)._on_event("connected", {})
    assert listener.calls == [("connected", ())]


def test_on_event_auth_ok():
    listener = CapturingListener()
    _make_client(listener)._on_event("auth", {"ok": True, "message": "ok"})
    assert listener.calls == [("auth", (True, "ok"))]


def test_on_event_auth_missing_fields_default():
    listener = CapturingListener()
    _make_client(listener)._on_event("auth", {})
    assert listener.calls == [("auth", (False, ""))]


def test_on_event_login_fields_parsed():
    listener = CapturingListener()
    _make_client(listener)._on_event("login", {
        "ok": True, "front_id": "1", "session_id": "xyz",
        "trading_day": "20261221", "message": "", "max_order_ref": "99",
    })
    name, args = listener.calls[0]
    assert name == "login"
    # front_id / session_id 走 _as_int，应该转成 int
    assert args[1] == 1          # front_id
    assert args[2] == -1         # session_id 不是合法 int → -1


def test_on_event_confirm():
    listener = CapturingListener()
    _make_client(listener)._on_event("confirm", {"ok": True, "message": ""})
    assert listener.calls[0][0] == "confirm"


def test_on_event_reject_default_message():
    listener = CapturingListener()
    _make_client(listener)._on_event("reject", {"order_ref": "5"})
    assert listener.calls[0] == ("reject", ("5", "柜台拒单"))


def test_on_event_cancel_error_default_message():
    listener = CapturingListener()
    _make_client(listener)._on_event("cancel_error", {"order_ref": "3"})
    assert listener.calls[0] == ("cancel_error", ("3", "撤单失败"))


def test_on_event_order_status_parses_fields():
    listener = CapturingListener()
    _make_client(listener)._on_event("order_status", {
        "order_ref": "7", "status_code": "2", "filled": "3",
        "message": "ok", "exchange": "DCE", "order_sys_id": "X",
        "front_id": "2", "session_id": "1",
        "symbol": "m2501", "direction": "1", "offset": "1",
        "price": 3280, "volume": 5, "insert_time": "12:00:00",
        "hedge": "", "remaining": 2,
    })
    name, args = listener.calls[0]
    assert name == "order_status"
    assert args[0] == "7"           # order_ref
    assert args[2] == 3             # filled → int(_as_int)
    assert args[5] == "X"           # order_sys_id
    assert args[6] == 2             # front_id → int
    assert args[7] == 1             # session_id → int
    # instrument dict 作为最后一个参数
    instrument = args[8]
    assert instrument["symbol"] == "m2501"
    assert instrument["volume"] == 5


def test_on_event_trade_price_float():
    listener = CapturingListener()
    _make_client(listener)._on_event("trade", {
        "order_ref": "7", "price": "3280.5", "volume": "2", "foo": "bar",
    })
    name, args = listener.calls[0]
    assert name == "trade"
    assert args[1] == 3280.5
    assert args[2] == 2
    assert args[3]["foo"] == "bar"


def test_on_event_query_order_with_row():
    listener = CapturingListener()
    _make_client(listener)._on_event("query_order", {
        "row": {"order_ref": "1", "status_code": "0", "filled": "0",
                "symbol": "m2501", "exchange": "DCE", "order_sys_id": "",
                "front_id": "1", "session_id": "1", "price": 3280,
                "volume": 5, "direction": "1", "offset": "1",
                "message": "", "insert_time": "", "hedge": "", "remaining": 5},
        "is_last": True,
    })
    name, args = listener.calls[0]
    assert name == "query_order"
    assert args[0] == "1"
    assert args[3] == "m2501"
    assert args[4] is True


def test_on_event_query_order_no_row_short_signature():
    """query_order 没 row 时只传 (order_ref, status_code, filled, symbol, is_last) 5 个参数。"""
    called = []

    class _ShortOnly:
        def on_query_order(self, order_ref, status_code, filled, symbol, is_last):
            called.append((order_ref, status_code, filled, symbol, is_last))

        # 让 SimCounterClient._on_closed 不崩
        def on_disconnected(self, reason): pass

    c = scc.SimCounterClient()
    c.listener = _ShortOnly()
    c._on_event("query_order", {"is_last": True})
    assert called == [("", "", 0, "", True)]


def test_on_event_position_account_trade():
    listener = CapturingListener()
    c = _make_client(listener)
    c._on_event("position", {"row": {"symbol": "m2501"}, "is_last": True})
    c._on_event("account", {"row": {"balance": 1000}, "is_last": True})
    c._on_event("query_trade", {"row": None, "is_last": True})
    assert [c[0] for c in listener.calls] == ["position", "account", "query_trade"]


def test_on_event_contract_margin_commission_instrument():
    listener = CapturingListener()
    c = _make_client(listener)
    c._on_event("contract", {"row": {}, "is_last": True})
    c._on_event("margin", {"row": {}, "is_last": True})
    c._on_event("commission", {"row": {}, "is_last": True})
    c._on_event("instrument", {"row": {}, "is_last": False, "message": "ok"})
    assert [c[0] for c in listener.calls] == ["contract", "margin", "commission", "instrument"]


def test_on_event_no_listener_is_noop():
    c = _make_client(listener=None)
    c._on_event("connected", {})  # 不抛


def test_on_event_unknown_event_is_noop():
    listener = CapturingListener()
    _make_client(listener)._on_event("totally_unknown", {"x": 1})
    assert listener.calls == []


# ── SimCounterClient.release / _on_closed 路径 ──

def test_release_no_connection_is_noop():
    c = scc.SimCounterClient()
    # connection=None 时直接返回，不抛
    c.release()


def test_on_closed_releasing_is_noop():
    listener = CapturingListener()
    c = _make_client(listener)
    c._releasing = True
    c._on_closed("done")
    assert listener.calls == []


def test_on_closed_no_listener_is_noop():
    c = scc.SimCounterClient()
    c._on_closed("boom")  # listener=None 时安全返回


# ── SimCounterClient._request 在 connection 为 None 时抛 ──

def test_request_no_connection_raises():
    c = scc.SimCounterClient()
    with pytest.raises(ConnectionError, match="尚未启动"):
        c._request("any")


# ── SimCounterClient passthrough 方法（mock connection.request） ──

class _FakeConnection:
    def __init__(self):
        self.calls: list[tuple[str, dict | None]] = []
        self.closed = False

    def request(self, action, payload=None):
        self.calls.append((action, payload))
        return {"ok": True}


def _attach_fake_connection(c: scc.SimCounterClient) -> _FakeConnection:
    fake = _FakeConnection()
    c.connection = fake  # type: ignore[assignment]
    return fake


def test_authenticate_payload():
    c = scc.SimCounterClient()
    fake = _attach_fake_connection(c)
    c.authenticate(SimpleNamespace(broker_id="99", app_id="appx"))
    assert fake.calls == [("authenticate", {"broker_id": "99", "app_id": "appx"})]


def test_login_payload():
    c = scc.SimCounterClient()
    fake = _attach_fake_connection(c)
    c.login(SimpleNamespace(broker_id="99", user_id="u1"))
    assert fake.calls == [("login", {"broker_id": "99", "user_id": "u1"})]


def test_confirm_payload():
    c = scc.SimCounterClient()
    fake = _attach_fake_connection(c)
    c.confirm(SimpleNamespace(user_id="u1"))
    assert fake.calls == [("confirm", {"user_id": "u1"})]


def test_insert_payload_copied():
    c = scc.SimCounterClient()
    fake = _attach_fake_connection(c)
    order = {"symbol": "m2501", "price": 3280, "volume": 5}
    c.insert(SimpleNamespace(), order)
    assert fake.calls == [("insert", order)]
    # 验证是浅拷贝，后续改原 dict 不影响 payload
    order["price"] = 0
    assert fake.calls[0][1]["price"] == 3280


def test_cancel_payload_copied():
    c = scc.SimCounterClient()
    fake = _attach_fake_connection(c)
    order = {"order_ref": "7"}
    c.cancel(SimpleNamespace(), order)
    assert fake.calls == [("cancel", order)]


def test_query_orders_no_payload():
    c = scc.SimCounterClient()
    fake = _attach_fake_connection(c)
    c.query_orders(SimpleNamespace())
    assert fake.calls == [("query_orders", None)]


def test_query_positions_no_payload():
    c = scc.SimCounterClient()
    fake = _attach_fake_connection(c)
    c.query_positions(SimpleNamespace())
    assert fake.calls == [("query_positions", None)]


def test_query_account_no_payload():
    c = scc.SimCounterClient()
    fake = _attach_fake_connection(c)
    c.query_account(SimpleNamespace())
    assert fake.calls == [("query_account", None)]


def test_query_trades_no_payload():
    c = scc.SimCounterClient()
    fake = _attach_fake_connection(c)
    c.query_trades(SimpleNamespace())
    assert fake.calls == [("query_trades", None)]


def test_query_instruments_keyword():
    c = scc.SimCounterClient()
    fake = _attach_fake_connection(c)
    c.query_instruments(SimpleNamespace(), keyword="m")
    assert fake.calls == [("query_instruments", {"keyword": "m"})]


def test_query_margin_rate_symbol():
    c = scc.SimCounterClient()
    fake = _attach_fake_connection(c)
    c.query_margin_rate(SimpleNamespace(), "m2501")
    assert fake.calls == [("query_margin_rate", {"symbol": "m2501"})]


def test_query_commission_rate_symbol():
    c = scc.SimCounterClient()
    fake = _attach_fake_connection(c)
    c.query_commission_rate(SimpleNamespace(), "m2501")
    assert fake.calls == [("query_commission_rate", {"symbol": "m2501"})]


def test_query_depth_symbol():
    c = scc.SimCounterClient()
    fake = _attach_fake_connection(c)
    c.query_depth(SimpleNamespace(), "m2501")
    assert fake.calls == [("query_depth", {"symbol": "m2501"})]


def test_release_happy_path():
    """release 调 connection.request('release')，然后 connection.close。"""
    c = scc.SimCounterClient()
    _attach_fake_connection(c)

    class _FakeConnWithClose(_FakeConnection):
        def close(self, notify=False):  # noqa: D401
            self.closed = True

    # 替换 connection 为带 close 的版本
    fake2 = _FakeConnWithClose()
    c.connection = fake2  # type: ignore[assignment]
    c.release()

    assert c._releasing is True
    assert fake2.closed is True
    assert fake2.calls[0][0] == "release"


def test_release_request_errors_swallowed():
    """connection.request('release') 抛 ConnectionError / RuntimeError / TimeoutError 都被吞掉。"""
    c = scc.SimCounterClient()

    class _BadConn:
        closed = False

        def request(self, action, payload=None):
            raise RuntimeError("counter gone")

        def close(self, notify=False):
            self.closed = True

    bad = _BadConn()
    c.connection = bad  # type: ignore[assignment]
    c.release()
    assert bad.closed is True  # finally 里的 close 还是调了
    assert c.connection is None


def test_start_invokes_connection_and_sets_state(monkeypatch):
    """SimCounterClient.start 构造 _IpcConnection，然后发 start 请求。"""
    recorded = {}

    class _FakeIpc:
        def __init__(self, host, port, on_event, on_closed, timeout):
            recorded["host"] = host
            recorded["port"] = port
            recorded["timeout"] = timeout
            recorded["on_event"] = on_event
            recorded["on_closed"] = on_closed

        def request(self, action, payload=None):
            recorded["last_action"] = action
            recorded["last_payload"] = payload

    monkeypatch.setattr(scc, "_IpcConnection", _FakeIpc)

    c = scc.SimCounterClient(host="h", port=1234)
    c.start(SimpleNamespace(broker_id="99", user_id="u1", app_id="app", login_timeout_sec=5.0),
            listener=object())

    assert recorded["host"] == "h"
    assert recorded["port"] == 1234
    assert recorded["last_action"] == "start"
    assert recorded["last_payload"]["protocol"] == scc.PROTOCOL_VERSION
    assert recorded["last_payload"]["broker_id"] == "99"
    # connection 被挂上
    assert c.connection is not None
    assert c._releasing is False


# ── _IpcConnection 边角 ──

def test_ipc_connect_oserror_raises_connectionerror(monkeypatch):
    """L44-45：socket.create_connection 抛 OSError → 转成 ConnectionError。"""
    import socket

    def _bad_connect(*a, **kw):
        raise OSError("refused")

    monkeypatch.setattr(socket, "create_connection", _bad_connect)
    with pytest.raises(ConnectionError, match="连不上本机仿真柜台"):
        scc._IpcConnection("127.0.0.1", 9999, lambda *a, **kw: None, lambda *a, **kw: None, 5.0)


def test_ipc_request_when_closed_raises():
    """L64：connection closed 后再 request → ConnectionError。"""
    conn = scc._IpcConnection.__new__(scc._IpcConnection)
    conn._closed = True
    with pytest.raises(ConnectionError, match="已断开"):
        conn.request("ping")


def test_on_event_listener_none_returns_early():
    """L264：listener is None → return。"""
    c = scc.SimCounterClient()
    # listener 没设，_on_event 应该直接 return 不崩
    c._on_event("connected", {})


# ── SimCounterClient 边角 ──

def test_cancel_sends_action_cancel():
    """cancel 发 action='cancel' + order_ref。"""
    c = scc.SimCounterClient()
    fake = _attach_fake_connection(c)
    c.cancel(SimpleNamespace(), {"order_ref": "R001"})
    assert fake.calls[0][0] == "cancel"
    assert fake.calls[0][1]["order_ref"] == "R001"
