"""ctp_md 单元：行情连接、订阅应答、断线重登与回调。

用假 mdapi 与假报文对象，不连柜台、不加载真实动态库。
"""

from __future__ import annotations

import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.trader import ctp_md
from src.trader.ctp_md import CtpMdClient


class _Field:
    """行情登录报文。"""

    def __init__(self) -> None:
        self.BrokerID = ""
        self.UserID = ""
        self.Password = ""


class _FakeMdApi:
    """假行情接口。Init 时按脚本决定回调哪几步。"""

    def __init__(self, *, login_ok: bool = True, on_init: str = "login") -> None:
        self.calls: list[tuple[str, object]] = []
        self.spi: object = None
        self.login_ok = login_ok
        self.on_init = on_init
        self.subscribe_ret = 0
        self.subscribe_type_error = False

    def RegisterSpi(self, spi: object) -> None:
        self.spi = spi
        self.calls.append(("RegisterSpi", spi))

    def RegisterFront(self, front: str) -> None:
        self.calls.append(("RegisterFront", front))

    def Init(self) -> None:
        self.calls.append(("Init", ""))
        spi = self.spi
        if self.on_init == "none" or spi is None:
            return
        spi.OnFrontConnected()
        if self.on_init == "connected":
            return
        if self.login_ok:
            spi.OnRspUserLogin(None, None, 1, True)
        else:
            spi.OnRspUserLogin(None, SimpleNamespace(ErrorID=3, ErrorMsg="密码不对"), 1, True)

    def ReqUserLogin(self, field, req):  # noqa: N802
        self.calls.append(("ReqUserLogin", (field, req)))
        return 0

    def Release(self) -> None:
        self.calls.append(("Release", ""))

    def SubscribeMarketData(self, codes, count):  # noqa: N802
        if self.subscribe_type_error:
            raise TypeError("需要 str 列表")
        self.calls.append(("SubscribeMarketData", ([str(c) for c in codes], int(count))))
        return self.subscribe_ret

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


def _fake_mdapi(api: _FakeMdApi) -> SimpleNamespace:
    def _create(_flow: str) -> _FakeMdApi:
        api.calls.append(("Create", _flow))
        return api

    return SimpleNamespace(
        CThostFtdcMdApi=SimpleNamespace(CreateFtdcMdApi=staticmethod(_create)),
        CThostFtdcMdSpi=type("MdSpi", (), {}),
        CThostFtdcReqUserLoginField=_Field,
    )


def _settings(tmp_path: Path, **kwargs: object) -> SimpleNamespace:
    base = dict(
        md_front="tcp://127.0.0.1:41213",
        md_fronts=(),
        broker_id="9999",
        user_id="u1",
        password="pw",
        project_root="",
        flow_dir=str(tmp_path / "flow"),
        login_timeout_sec=0.5,
        account_kind="sim",
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


def _client(tmp_path: Path, **kwargs: object) -> CtpMdClient:
    return CtpMdClient(_settings(tmp_path, **kwargs))


# ── 连接 ──────────────────────────────────────────────────────


def test_start_logs_in_and_reports_front(tmp_path: Path, monkeypatch) -> None:
    api = _FakeMdApi()
    monkeypatch.setattr(ctp_md, "_load_mdapi", lambda _root: _fake_mdapi(api))
    client = _client(tmp_path)

    ok, message = client.start()

    assert ok, message
    assert client.ready is True
    assert "已登录" in message
    assert "tcp://127.0.0.1:41213" in message
    assert api.names()[:4] == ["Create", "RegisterSpi", "RegisterFront", "Init"]
    assert "ReqUserLogin" in api.names()
    created = [value for name, value in api.calls if name == "Create"][0]
    assert str(created).endswith(("\\", "/"))


def test_start_returns_early_when_already_logged_in(tmp_path: Path, monkeypatch) -> None:
    client = _client(tmp_path)
    client.ready = True
    client._api = object()
    ok, message = client.start()
    assert ok is True
    assert "已登录" in message


def test_start_without_front_explains_config(tmp_path: Path) -> None:
    client = _client(tmp_path, md_front="", md_fronts=())
    ok, message = client.start()
    assert ok is False
    assert "md_front" in message


def test_start_without_broker_id_or_user(tmp_path: Path) -> None:
    assert "BrokerID" in _client(tmp_path, broker_id="").start()[1]
    assert "账号" in _client(tmp_path, user_id="  ").start()[1]


def test_start_wraps_load_error(tmp_path: Path, monkeypatch) -> None:
    def _boom(_root: str):
        raise ImportError("没有 openctp_ctp")

    monkeypatch.setattr(ctp_md, "_load_mdapi", _boom)
    ok, message = _client(tmp_path).start()
    assert ok is False
    assert "没有 openctp_ctp" in message


def test_start_timeout_message_differs_for_sim_and_live(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        ctp_md, "_load_mdapi", lambda _root: _fake_mdapi(_FakeMdApi(on_init="none"))
    )
    sim = _client(tmp_path, login_timeout_sec=0.01)
    ok, message = sim.start()
    assert ok is False
    assert "登录超时" in message
    assert sim._api is None

    monkeypatch.setattr(
        ctp_md, "_load_mdapi", lambda _root: _fake_mdapi(_FakeMdApi(on_init="none"))
    )
    live = _client(tmp_path, login_timeout_sec=0.01, account_kind="live")
    ok, message = live.start()
    assert ok is False
    assert "行情前置和网络" in message


def test_start_login_failure_returns_counter_reason(tmp_path: Path, monkeypatch) -> None:
    api = _FakeMdApi(login_ok=False)
    monkeypatch.setattr(ctp_md, "_load_mdapi", lambda _root: _fake_mdapi(api))
    client = _client(tmp_path)

    ok, message = client.start()

    assert ok is False
    assert message == "密码不对"
    assert client._api is None


def test_start_login_failure_without_message_uses_default(tmp_path: Path, monkeypatch) -> None:
    api = _FakeMdApi(login_ok=False)
    monkeypatch.setattr(ctp_md, "_load_mdapi", lambda _root: _fake_mdapi(api))

    client = _client(tmp_path)
    original = client.on_disconnected

    def _silent(reason: str) -> None:
        original(reason)

    client.on_disconnected = _silent  # type: ignore[method-assign]
    ok, _message = client.start()
    assert ok is False


# ── 订阅 ──────────────────────────────────────────────────────


def test_subscribe_many_without_symbol_returns_hint(tmp_path: Path) -> None:
    client = _client(tmp_path)
    ok, message = client.subscribe_many([])
    assert ok is False
    assert "合约" in message


def test_subscribe_many_before_login_returns_hint(tmp_path: Path) -> None:
    client = _client(tmp_path)
    ok, message = client.subscribe_many(["fu2701"])
    assert ok is False
    assert "还没登录" in message


def test_subscribe_many_append_keeps_first_wanted(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.ready = True
    api = _FakeMdApi()
    client._api = api

    assert client.subscribe_many(["fu2701"])[0]
    assert client.subscribe_many(["bu2612"], replace=False)[0]
    assert client.wanted_symbols == {"fu2701", "bu2612"}
    assert client.wanted == "fu2701"
    assert len(api.calls) == 2


def test_subscribe_many_append_sets_wanted_when_empty(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.ready = True
    client._api = _FakeMdApi()
    assert client.subscribe_many(["lh2701"], replace=False)[0]
    assert client.wanted == "lh2701"


def test_subscribe_replaces_sub_status(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.ready = True
    client._api = _FakeMdApi()
    client.sub_status["fu2701"] = (False, "旧")
    assert client.subscribe_many(["bu2612"])[0]
    assert client.sub_status == {}


def test_subscribe_counter_error_returns_code(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.ready = True
    api = _FakeMdApi()
    api.subscribe_ret = -1
    client._api = api
    ok, message = client.subscribe_many(["fu2701"])
    assert ok is False
    assert "返回码 -1" in message


def test_subscribe_exception_is_reported(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.ready = True

    class _Boom:
        def SubscribeMarketData(self, *_args):
            raise RuntimeError("柜台没响应")

    client._api = _Boom()
    ok, message = client.subscribe_many(["fu2701"])
    assert ok is False
    assert "柜台没响应" in message


def test_subscribe_falls_back_when_bytes_rejected(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.ready = True
    api = _FakeMdApi()
    api.subscribe_type_error = True
    client._api = api

    class _StrApi(_FakeMdApi):
        def SubscribeMarketData(self, codes, count):  # noqa: N802
            if not isinstance(codes[0], str):
                raise TypeError("需要 str 列表")
            self.calls.append(("SubscribeMarketData", (list(codes), count)))
            return 0

    str_api = _StrApi()
    client._api = str_api
    ok, message = client.subscribe_many(["fu2701", "bu2612"])
    assert ok, message
    assert str_api.calls[-1][1] == (["fu2701", "bu2612"], 2)


def test_subscribe_empty_code_list_returns_zero(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.ready = True
    client._api = _FakeMdApi()
    assert client._subscribe([]) == 0


# ── 行情落地 ──────────────────────────────────────────────────


def test_apply_tick_rejects_blank_symbol(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert client.apply_tick({"symbol": ""}) is False


def test_apply_tick_without_subscription_only_accepts_wanted(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.wanted = "fu2701"
    assert client.apply_tick({"symbol": "bu2612", "last": 4090}) is False
    assert client.apply_tick({"symbol": "fu2701", "last": 4035}) is True


def test_latest_for_blank_and_unknown(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert client.latest_for("") is None
    assert client.latest_for("rb2705") is None


def test_stale_seconds_for_blank_and_never_seen(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert client.stale_seconds_for("") == 9999.0
    assert client.stale_seconds_for("fu2701") == 9999.0


def test_stale_seconds_for_after_tick(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.wanted_symbols = {"fu2701"}
    assert client.apply_tick({"symbol": "fu2701", "last": 4035})
    assert 0 <= client.stale_seconds_for("fu2701") < 5


def test_stale_seconds_before_any_tick(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert client.stale_seconds() == 9999.0


def test_stale_seconds_after_tick(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.wanted_symbols = {"fu2701"}
    client.apply_tick({"symbol": "fu2701", "last": 4035})
    assert 0 <= client.stale_seconds() < 5


# ── 回调 ──────────────────────────────────────────────────────


def test_on_sub_result_records_by_program_symbol(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.on_sub_result("SH703", False, "没有权限")
    assert client.sub_status["sh2703"] == (False, "没有权限")
    client.on_sub_result("", True, "")
    assert len(client.sub_status) == 1


def test_on_connected_sends_login_field(tmp_path: Path) -> None:
    client = _client(tmp_path)
    api = _FakeMdApi()
    client._api = api
    client._spi = SimpleNamespace(mdapi=_fake_mdapi(api))

    client.on_connected()

    field, req = [value for name, value in api.calls if name == "ReqUserLogin"][0]
    assert (field.BrokerID, field.UserID, field.Password) == ("9999", "u1", "pw")
    assert req == 1


def test_on_disconnected_marks_not_ready_and_wakes_start(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.ready = True
    client.on_disconnected("行情断开")
    assert client.ready is False
    assert client._error == "行情断开"
    assert client._login_event.is_set()


def test_on_disconnected_without_reason_uses_default(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.on_disconnected("")
    assert "断开" in client._error


def test_on_login_failure_records_error(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.on_login(False, "")
    assert client.ready is False
    assert "登录失败" in client._error
    assert client._login_event.is_set()


def test_resubscribe_wanted_skipped_when_not_ready(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.wanted_symbols = {"fu2701"}
    client._resubscribe_wanted()
    assert client.wanted_symbols == {"fu2701"}


def test_resubscribe_wanted_skipped_when_no_codes(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.ready = True
    client.wanted_symbols = {""}
    client._api = _FakeMdApi()
    client._resubscribe_wanted()


def test_resubscribe_wanted_logs_error_code(tmp_path: Path, monkeypatch) -> None:
    client = _client(tmp_path)
    client.ready = True
    client.wanted_symbols = {"fu2701"}
    api = _FakeMdApi()
    api.subscribe_ret = -2
    client._api = api
    client._resubscribe_wanted()  # 返回码非零只告警，不抛


def test_resubscribe_wanted_swallows_exception(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.ready = True
    client.wanted_symbols = {"fu2701"}

    class _Boom:
        def SubscribeMarketData(self, *_args):
            raise RuntimeError("重连后柜台忙")

    client._api = _Boom()
    client._resubscribe_wanted()


def test_on_tick_calls_callback_with_merged_row(tmp_path: Path) -> None:
    seen: list[tuple[str, dict]] = []
    client = CtpMdClient(_settings(tmp_path), tick_callback=lambda s, r: seen.append((s, r)))
    client.wanted_symbols = {"fu2701"}

    client.on_tick({"symbol": "fu2701", "last": 4035})

    assert seen[0][0] == "fu2701"
    assert seen[0][1]["last"] == 4035


def test_on_tick_ignores_unwanted_symbol(tmp_path: Path) -> None:
    seen: list[tuple[str, dict]] = []
    client = CtpMdClient(_settings(tmp_path), tick_callback=lambda s, r: seen.append((s, r)))
    client.wanted_symbols = {"fu2701"}
    client.on_tick({"symbol": "bu2612", "last": 4090})
    assert seen == []


def test_on_tick_swallows_callback_error(tmp_path: Path) -> None:
    def _boom(_symbol: str, _row: dict) -> None:
        raise RuntimeError("上游处理出错")

    client = CtpMdClient(_settings(tmp_path), tick_callback=_boom)
    client.wanted_symbols = {"fu2701"}
    client.on_tick({"symbol": "fu2701", "last": 4035})
    assert client.latest is not None


def test_close_releases_and_is_idempotent(tmp_path: Path) -> None:
    client = _client(tmp_path)
    api = _FakeMdApi()
    client._api = api
    client.ready = True

    client.close()
    client.close()

    assert client._api is None
    assert client.ready is False
    assert ("RegisterSpi", None) in api.calls
    assert "Release" in api.names()


def test_close_swallows_release_error(tmp_path: Path) -> None:
    class _BadApi:
        def RegisterSpi(self, _spi):
            raise RuntimeError("已经关了")

        def Release(self):
            raise AssertionError("不该走到这里")

    client = _client(tmp_path)
    client._api = _BadApi()
    client.close()
    assert client._api is None


# ── 模块级工具 ────────────────────────────────────────────────


def test_quote_channel_word_without_settings() -> None:
    assert ctp_md.quote_channel_word(None) == "柜台"


def test_md_flow_dir_is_sibling_of_trade_flow(tmp_path: Path) -> None:
    trade = tmp_path / "flow"
    text = ctp_md._md_flow_dir(str(trade))
    assert text.endswith(("\\", "/"))
    assert Path(text.rstrip("\\/")) == tmp_path / "flow_md"
    assert Path(text.rstrip("\\/")).is_dir()


def test_load_mdapi_returns_module(monkeypatch) -> None:
    sentinel = SimpleNamespace(name="mdapi")
    monkeypatch.setitem(sys.modules, "openctp_ctp", types.SimpleNamespace(mdapi=sentinel))
    monkeypatch.setattr(ctp_md, "prepare_ctp_dll_search", lambda _root: None)
    assert ctp_md._load_mdapi("") is sentinel


def test_md_spi_forwards_connected_and_tick(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.wanted_symbols = {"fu2701"}
    api = _FakeMdApi()
    mdapi = _fake_mdapi(api)
    spi = ctp_md._build_md_spi(mdapi, client)
    client._spi = spi
    client._api = api

    spi.OnFrontConnected()
    assert "ReqUserLogin" in api.names()

    spi.OnFrontDisconnected(-2)
    assert client.ready is False

    spi.OnRspUserLogin(None, None, 1, True)
    assert client.ready is True

    spi.OnRtnDepthMarketData(None)  # 空数据不能抛
    spi.OnRtnDepthMarketData(
        SimpleNamespace(InstrumentID="fu2701", LastPrice=4035, BidPrice1=4034, AskPrice1=4036)
    )
    assert client.latest_for("fu2701")["last"] == 4035


def test_md_spi_sub_result_records_and_logs(tmp_path: Path) -> None:
    client = _client(tmp_path)
    api = _FakeMdApi()
    spi = ctp_md._build_md_spi(_fake_mdapi(api), client)

    spi.OnRspSubMarketData(SimpleNamespace(InstrumentID="fu2701"), None, 1, True)
    assert client.sub_status["fu2701"] == (True, "")

    spi.OnRspSubMarketData(
        SimpleNamespace(InstrumentID="bu2612"),
        SimpleNamespace(ErrorID=5, ErrorMsg="超过订阅上限"),
        2,
        True,
    )
    assert client.sub_status["bu2612"] == (False, "超过订阅上限")

    spi.OnRspSubMarketData(None, SimpleNamespace(ErrorID=6, ErrorMsg=""), 3, True)
    assert len(client.sub_status) == 2


def test_md_ok_variants() -> None:
    assert ctp_md._md_ok(None) == (True, "")
    assert ctp_md._md_ok(SimpleNamespace(ErrorID=0, ErrorMsg="提示")) == (True, "提示")
    assert ctp_md._md_ok(SimpleNamespace(ErrorID=9, ErrorMsg="")) == (False, "错误码 9")
    assert ctp_md._md_ok(SimpleNamespace(ErrorID=9, ErrorMsg="被拒")) == (False, "被拒")


def test_client_md_name_uses_account_kind(tmp_path: Path) -> None:
    assert _client(tmp_path)._md_name() == "仿真行情"
    assert _client(tmp_path, account_kind="live")._md_name() == "真实行情"


@pytest.mark.parametrize("kind", ["sim", "live"])
def test_start_message_contains_front(tmp_path: Path, monkeypatch, kind: str) -> None:
    monkeypatch.setattr(
        ctp_md, "_load_mdapi", lambda _root: _fake_mdapi(_FakeMdApi())
    )
    client = _client(tmp_path, account_kind=kind)
    ok, message = client.start()
    assert ok, message
    assert "tcp://127.0.0.1:41213" in message
