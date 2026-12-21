"""ctp_td 单元：动态库装载、报文填写、柜台回调转发。

全部用假 tdapi 与假报文对象，不接触真实柜台、不加载真实动态库。
"""

from __future__ import annotations

import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.trader import ctp_td


class _CtpField:
    """CTP 报文对象：真接口里字段本来就存在，这里给同样的默认值。"""

    InstrumentID = ""
    reserve1 = ""
    ExchangeID = ""
    OrderSysID = ""
    HedgeFlag = ""
    StopPrice = 0.0

    def __init__(self, **kwargs: object) -> None:
        for key, value in kwargs.items():
            setattr(self, key, value)


class _FakeApi:
    """假交易接口：只记录调用，回固定返回码。"""

    def __init__(self, ret: int = 0) -> None:
        self.calls: list[tuple[str, object]] = []
        self.ret = ret
        self.spi: object = None

    def RegisterSpi(self, spi: object) -> None:
        self.spi = spi
        self.calls.append(("RegisterSpi", spi))

    def RegisterFront(self, front: str) -> None:
        self.calls.append(("RegisterFront", front))

    def SubscribePrivateTopic(self, topic: int) -> None:
        self.calls.append(("SubscribePrivateTopic", topic))

    def SubscribePublicTopic(self, topic: int) -> None:
        self.calls.append(("SubscribePublicTopic", topic))

    def Init(self) -> None:
        self.calls.append(("Init", ""))

    def Release(self) -> None:
        self.calls.append(("Release", ""))

    def _record(self, name: str, field: object, req: int) -> int:
        self.calls.append((name, (field, req)))
        return self.ret

    def ReqAuthenticate(self, field, req):
        return self._record("ReqAuthenticate", field, req)

    def ReqUserLogin(self, field, req):
        return self._record("ReqUserLogin", field, req)

    def ReqSettlementInfoConfirm(self, field, req):
        return self._record("ReqSettlementInfoConfirm", field, req)

    def ReqOrderInsert(self, field, req):
        return self._record("ReqOrderInsert", field, req)

    def ReqOrderAction(self, field, req):
        return self._record("ReqOrderAction", field, req)

    def ReqQryOrder(self, field, req):
        return self._record("ReqQryOrder", field, req)

    def ReqQryInvestorPosition(self, field, req):
        return self._record("ReqQryInvestorPosition", field, req)

    def ReqQryTradingAccount(self, field, req):
        return self._record("ReqQryTradingAccount", field, req)

    def ReqQryTrade(self, field, req):
        return self._record("ReqQryTrade", field, req)

    def ReqQryInstrument(self, field, req):
        return self._record("ReqQryInstrument", field, req)

    def ReqQryInstrumentMarginRate(self, field, req):
        return self._record("ReqQryInstrumentMarginRate", field, req)

    def ReqQryInstrumentCommissionRate(self, field, req):
        return self._record("ReqQryInstrumentCommissionRate", field, req)

    def ReqQryDepthMarketData(self, field, req):
        return self._record("ReqQryDepthMarketData", field, req)

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


def _fake_tdapi(api: _FakeApi, *, version: str = "6.7.11") -> SimpleNamespace:
    """假 tdapi 模块：接口工厂 + 全部报文类。"""

    def _create(_flow: str) -> _FakeApi:
        api.calls.append(("Create", _flow))
        return api

    def _version() -> str:
        return version

    return SimpleNamespace(
        CThostFtdcTraderApi=SimpleNamespace(
            CreateFtdcTraderApi=staticmethod(_create),
            GetApiVersion=staticmethod(_version),
        ),
        CThostFtdcTraderSpi=type("TraderSpi", (), {}),
        CThostFtdcReqAuthenticateField=_CtpField,
        CThostFtdcReqUserLoginField=_CtpField,
        CThostFtdcSettlementInfoConfirmField=_CtpField,
        CThostFtdcInputOrderField=_CtpField,
        CThostFtdcInputOrderActionField=_CtpField,
        CThostFtdcQryOrderField=_CtpField,
        CThostFtdcQryInvestorPositionField=_CtpField,
        CThostFtdcQryTradingAccountField=_CtpField,
        CThostFtdcQryTradeField=_CtpField,
        CThostFtdcQryInstrumentField=_CtpField,
        CThostFtdcQryInstrumentMarginRateField=_CtpField,
        CThostFtdcQryInstrumentCommissionRateField=_CtpField,
        CThostFtdcQryDepthMarketDataField=_CtpField,
        THOST_TERT_QUICK=1,
        THOST_FTDC_HF_Speculation="1",
        THOST_FDC_HF_Speculation="1",
        THOST_FTDC_OPT_LimitPrice="2",
        THOST_FTDC_TC_GFD="3",
        THOST_FTDC_VC_AV="1",
        THOST_FTDC_FCC_NotForceClose="0",
        THOST_FTDC_D_Sell="2",
        THOST_FTDC_CC_LastPriceLesserEqualStopPrice="8",
        THOST_FTDC_CC_LastPriceGreaterEqualStopPrice="6",
        THOST_FTDC_CC_Immediately="1",
        THOST_FTDC_AF_Delete="0",
    )


def _settings(**kwargs: object) -> SimpleNamespace:
    base = dict(
        project_root="",
        flow_dir="",
        user_id="u1",
        broker_id="9999",
        app_id="app",
        auth_code="auth",
        password="pw",
        td_front="tcp://127.0.0.1:41205",
        td_fronts=(),
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


class _RecordingListener:
    """记录回调的 listener；缺方法时由 __getattr__ 造一个。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple, dict]] = []

    def __getattr__(self, name: str):
        def _record(*args: object, **kwargs: object) -> None:
            self.calls.append((name, args, kwargs))

        return _record

    def names(self) -> list[str]:
        return [name for name, _args, _kw in self.calls]


def _ready_client(api: _FakeApi | None = None) -> ctp_td.OpenctpClient:
    """已 start 过的 client：tdapi 与 api 都换成假的，listener 记录回调。"""
    client = ctp_td.OpenctpClient()
    client.tdapi = _fake_tdapi(api or _FakeApi())
    client.api = api or _FakeApi()
    client.listener = _RecordingListener()
    return client


# ── 动态库目录 ────────────────────────────────────────────────


def test_vendor_libs_dir_none_without_project_root() -> None:
    assert ctp_td.vendor_libs_dir(None) is None
    assert ctp_td.vendor_libs_dir("") is None


def test_vendor_libs_dir_prefers_vendor_libs(tmp_path: Path) -> None:
    (tmp_path / "ctp" / "vendor_libs").mkdir(parents=True)
    (tmp_path / "ctp" / "api").mkdir(parents=True)
    assert ctp_td.vendor_libs_dir(tmp_path) == tmp_path / "ctp" / "vendor_libs"


def test_vendor_libs_dir_falls_back_to_legacy_api(tmp_path: Path) -> None:
    (tmp_path / "ctp" / "api").mkdir(parents=True)
    assert ctp_td.vendor_libs_dir(tmp_path) == tmp_path / "ctp" / "api"


def test_vendor_libs_dir_missing_folder_returns_none(tmp_path: Path) -> None:
    assert ctp_td.vendor_libs_dir(tmp_path) is None


def test_ctp_libs_dirs_collects_and_dedupes(tmp_path: Path, monkeypatch) -> None:
    libs = tmp_path / "openctp_ctp.libs"
    libs.mkdir()
    monkeypatch.setattr(sys, "path", [str(tmp_path), str(tmp_path), ""])
    found = ctp_td._ctp_libs_dirs()
    assert found == [libs]


def test_ctp_libs_dirs_includes_meipass(tmp_path: Path, monkeypatch) -> None:
    libs = tmp_path / "openctp_ctp.libs"
    libs.mkdir()
    monkeypatch.setattr(sys, "path", [])
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert ctp_td._ctp_libs_dirs() == [libs]


def test_apply_vendor_libs_noop_without_folder(tmp_path: Path) -> None:
    ctp_td.apply_vendor_libs(tmp_path)
    ctp_td.apply_vendor_libs(None)


def test_apply_vendor_libs_copies_dll_into_libs_dir(tmp_path: Path, monkeypatch) -> None:
    vendor = tmp_path / "ctp" / "vendor_libs"
    vendor.mkdir(parents=True)
    source = vendor / "thosttraderapi_se.dll"
    source.write_bytes(b"NEW")
    libs = tmp_path / "libs" / "openctp_ctp.libs"
    libs.mkdir(parents=True)
    target = libs / "thosttraderapi_se-abc.dll"
    target.write_bytes(b"OLD")
    monkeypatch.setattr(sys, "path", [str(tmp_path / "libs")])

    ctp_td.apply_vendor_libs(tmp_path)

    assert target.read_bytes() == b"NEW"


def test_apply_vendor_libs_skips_identical_payload(tmp_path: Path, monkeypatch) -> None:
    vendor = tmp_path / "ctp" / "vendor_libs"
    vendor.mkdir(parents=True)
    (vendor / "thostmduserapi_se.dll").write_bytes(b"SAME")
    libs = tmp_path / "libs" / "openctp_ctp.libs"
    libs.mkdir(parents=True)
    target = libs / "thostmduserapi_se-xyz.dll"
    target.write_bytes(b"SAME")
    monkeypatch.setattr(sys, "path", [str(tmp_path / "libs")])

    ctp_td.apply_vendor_libs(tmp_path)

    assert target.read_bytes() == b"SAME"


def test_apply_vendor_libs_swallows_copy_error(tmp_path: Path, monkeypatch) -> None:
    vendor = tmp_path / "ctp" / "vendor_libs"
    vendor.mkdir(parents=True)
    (vendor / "thosttraderapi_se.dll").write_bytes(b"NEW")
    libs = tmp_path / "libs" / "openctp_ctp.libs"
    libs.mkdir(parents=True)
    (libs / "thosttraderapi_se-abc.dll").write_bytes(b"OLD")
    monkeypatch.setattr(sys, "path", [str(tmp_path / "libs")])

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise OSError("文件被占用")

    monkeypatch.setattr(ctp_td.shutil, "copyfile", _boom)

    ctp_td.apply_vendor_libs(tmp_path)  # 不应抛


def test_prepare_ctp_dll_search_none_without_folder(tmp_path: Path) -> None:
    assert ctp_td.prepare_ctp_dll_search(tmp_path) is None


def test_prepare_ctp_dll_search_prepends_path(tmp_path: Path, monkeypatch) -> None:
    vendor = tmp_path / "ctp" / "vendor_libs"
    vendor.mkdir(parents=True)
    added: list[str] = []
    monkeypatch.setattr(ctp_td.os, "add_dll_directory", added.append, raising=False)
    monkeypatch.setenv("PATH", "C:\\existing")

    folder = ctp_td.prepare_ctp_dll_search(tmp_path)

    assert folder == vendor
    assert str(vendor) + ctp_td.os.pathsep + "C:\\existing" == ctp_td.os.environ["PATH"]
    assert added == [str(vendor)]


def test_load_tdapi_returns_module(monkeypatch) -> None:
    sentinel = SimpleNamespace(name="tdapi")
    monkeypatch.setitem(sys.modules, "openctp_ctp", types.SimpleNamespace(tdapi=sentinel))
    monkeypatch.setattr(ctp_td, "prepare_ctp_dll_search", lambda _root: None)
    assert ctp_td.load_tdapi(None) is sentinel


def test_load_tdapi_import_error_is_actionable(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "openctp_ctp", types.SimpleNamespace())
    monkeypatch.setattr(ctp_td, "prepare_ctp_dll_search", lambda _root: None)
    with pytest.raises(ImportError, match="openctp-ctp"):
        ctp_td.load_tdapi(None)


# ── 报文填写 ──────────────────────────────────────────────────


def test_fill_contract_writes_new_and_old_field() -> None:
    field = _CtpField()
    ctp_td._fill_contract(field, "bu2612")
    assert field.InstrumentID == "bu2612"
    assert field.reserve1 == "bu2612"
    assert field.ExchangeID == "SHFE"


def test_fill_contract_keeps_explicit_exchange() -> None:
    field = _CtpField()
    ctp_td._fill_contract(field, "SR601", "CZCE")
    assert field.InstrumentID == "SR601"
    assert field.ExchangeID == "CZCE"


def test_fill_contract_skips_missing_attributes() -> None:
    field = SimpleNamespace()
    ctp_td._fill_contract(field, "bu2612")
    assert not hasattr(field, "InstrumentID")


# ── 连接与登录 ────────────────────────────────────────────────


def test_start_registers_spi_and_first_front(tmp_path: Path, monkeypatch) -> None:
    api = _FakeApi()
    tdapi = _fake_tdapi(api)
    monkeypatch.setattr(ctp_td, "load_tdapi", lambda _root: tdapi)
    listener = _RecordingListener()
    client = ctp_td.OpenctpClient()

    client.start(_settings(flow_dir=str(tmp_path / "flow")), listener)

    assert client.listener is listener
    assert client.tdapi is tdapi
    assert client.api is api
    assert "RegisterSpi" in api.names()
    assert ("RegisterFront", "tcp://127.0.0.1:41205") in api.calls
    assert api.names()[-1] == "Init"
    # 流文件目录按账号分子目录，并以分隔符结尾
    created = [value for name, value in api.calls if name == "Create"][0]
    assert created.endswith(("\\", "/"))
    assert Path(str(created).rstrip("\\/")) == tmp_path / "flow" / "u1"


def test_start_defaults_flow_and_user(tmp_path: Path, monkeypatch) -> None:
    api = _FakeApi()
    monkeypatch.setattr(ctp_td, "load_tdapi", lambda _root: _fake_tdapi(api))
    client = ctp_td.OpenctpClient()
    client.start(_settings(user_id="", flow_dir=str(tmp_path)), _RecordingListener())
    created = [value for name, value in api.calls if name == "Create"][0]
    assert Path(str(created).rstrip("\\/")).name == "unknown"


def test_start_survives_missing_api_version(tmp_path: Path, monkeypatch) -> None:
    api = _FakeApi()

    class _NoVersion:
        @staticmethod
        def CreateFtdcTraderApi(flow: str):
            return api

        @staticmethod
        def GetApiVersion():
            raise RuntimeError("库没这个函数")

    tdapi = _fake_tdapi(api)
    tdapi.CThostFtdcTraderApi = _NoVersion
    monkeypatch.setattr(ctp_td, "load_tdapi", lambda _root: tdapi)
    client = ctp_td.OpenctpClient()
    client.start(_settings(flow_dir=str(tmp_path)), _RecordingListener())
    assert "Init" in api.names()


def test_authenticate_login_confirm_send_fields() -> None:
    api = _FakeApi()
    client = _ready_client(api)
    settings = _settings()

    client.authenticate(settings)
    client.login(settings)
    client.confirm(settings)

    assert api.names() == ["ReqAuthenticate", "ReqUserLogin", "ReqSettlementInfoConfirm"]
    auth_field = api.calls[0][1][0]
    assert (auth_field.BrokerID, auth_field.UserID, auth_field.AppID) == ("9999", "u1", "app")
    assert auth_field.AuthCode == "auth"
    login_field = api.calls[1][1][0]
    assert login_field.Password == "pw"
    confirm_field = api.calls[2][1][0]
    assert confirm_field.InvestorID == "u1"
    # 请求号每次递增
    assert [arg[1] for _name, arg in api.calls] == [1, 2, 3]


# ── 报单 / 撤单 ───────────────────────────────────────────────


def test_insert_open_order_uses_immediate_condition() -> None:
    api = _FakeApi()
    client = _ready_client(api)
    order = {
        "symbol": "bu2612",
        "order_ref": "1",
        "direction": "0",
        "offset": "0",
        "price": 4569,
        "volume": 2,
    }

    client.insert(_settings(), order)

    field = api.calls[0][1][0]
    assert field.InstrumentID == "bu2612"
    assert field.Direction == "0"
    assert field.CombOffsetFlag == "0"
    assert field.LimitPrice == 4569.0
    assert field.VolumeTotalOriginal == 2
    assert field.ContingentCondition == "1"
    assert field.StopPrice == 0.0


def test_insert_sell_close_with_stop_price_triggers_on_fall() -> None:
    api = _FakeApi()
    client = _ready_client(api)
    order = {
        "symbol": "bu2612",
        "order_ref": "2",
        "direction": "2",
        "offset": "1",
        "price": 4500,
        "volume": 1,
        "stop_price": 4510,
    }

    client.insert(_settings(), order)

    field = api.calls[0][1][0]
    assert field.StopPrice == 4510.0
    assert field.ContingentCondition == "8"


def test_insert_buy_close_with_stop_price_triggers_on_rise() -> None:
    api = _FakeApi()
    client = _ready_client(api)
    order = {
        "symbol": "m2601",
        "order_ref": "3",
        "direction": "0",
        "offset": "1",
        "price": 3280,
        "volume": 1,
        "stop_price": 3260,
    }

    client.insert(_settings(), order)

    field = api.calls[0][1][0]
    assert field.ContingentCondition == "6"


def test_insert_close_without_stop_price_is_immediate() -> None:
    api = _FakeApi()
    client = _ready_client(api)
    order = {
        "symbol": "m2601",
        "order_ref": "4",
        "direction": "1",
        "offset": "1",
        "price": 3280,
        "volume": 1,
        "stop_price": 0,
    }

    client.insert(_settings(), order)

    field = api.calls[0][1][0]
    assert field.ContingentCondition == "1"


def test_insert_nonzero_return_raises() -> None:
    api = _FakeApi(ret=3)
    client = _ready_client(api)
    order = {
        "symbol": "bu2612",
        "order_ref": "5",
        "direction": "0",
        "offset": "0",
        "price": 4569,
        "volume": 1,
    }
    with pytest.raises(RuntimeError, match="返回码 3"):
        client.insert(_settings(), order)


def test_cancel_sends_sys_id_and_session() -> None:
    api = _FakeApi()
    client = _ready_client(api)
    order = {
        "symbol": "bu2612",
        "order_ref": " 12 ",
        "front_id": 7,
        "session_id": 8,
        "order_sys_id": "12345",
    }

    client.cancel(_settings(), order)

    field = api.calls[0][1][0]
    assert field.OrderRef == "12"
    assert field.FrontID == 7
    assert field.SessionID == 8
    assert field.OrderSysID == "12345".rjust(12)
    assert field.ActionFlag == "0"


def test_cancel_without_sys_id_leaves_it_unset() -> None:
    api = _FakeApi()
    client = _ready_client(api)
    client.cancel(_settings(), {"symbol": "bu2612", "order_ref": "9"})
    field = api.calls[0][1][0]
    assert field.OrderSysID == ""


def test_cancel_nonzero_return_raises() -> None:
    api = _FakeApi(ret=2)
    client = _ready_client(api)
    with pytest.raises(RuntimeError, match="返回码 2"):
        client.cancel(_settings(), {"symbol": "bu2612", "order_ref": "9"})


# ── 查询 ──────────────────────────────────────────────────────


def test_query_orders_and_positions_and_account_and_trades() -> None:
    api = _FakeApi()
    client = _ready_client(api)
    settings = _settings()

    client.query_orders(settings)
    client.query_positions(settings)
    client.query_account(settings)
    client.query_trades(settings)

    assert api.names() == [
        "ReqQryOrder",
        "ReqQryInvestorPosition",
        "ReqQryTradingAccount",
        "ReqQryTrade",
    ]
    for _name, (field, _req) in api.calls:
        assert field.BrokerID == "9999"
        assert field.InvestorID == "u1"


def test_query_instruments_with_and_without_keyword() -> None:
    api = _FakeApi()
    client = _ready_client(api)

    client.query_instruments(_settings(), "bu")
    client.query_instruments(_settings(), "   ")

    first = api.calls[0][1][0]
    second = api.calls[1][1][0]
    assert first.InstrumentID == "bu"
    assert second.InstrumentID == ""


def test_query_margin_rate_sets_hedge_flag() -> None:
    api = _FakeApi()
    client = _ready_client(api)
    client.query_margin_rate(_settings(), "bu2612")
    field = api.calls[0][1][0]
    assert field.InstrumentID == "bu2612"
    assert field.HedgeFlag == "1"


def test_query_commission_rate_and_depth_fill_contract() -> None:
    api = _FakeApi()
    client = _ready_client(api)

    client.query_commission_rate(_settings(), "m2601")
    client.query_depth(_settings(), "bu2612")

    assert api.names() == ["ReqQryInstrumentCommissionRate", "ReqQryDepthMarketData"]
    assert api.calls[0][1][0].InstrumentID == "m2601"
    assert api.calls[1][1][0].ExchangeID == "SHFE"


def test_next_id_increments_from_one() -> None:
    client = ctp_td.OpenctpClient()
    assert client._next_id() == 1
    assert client._next_id() == 2


def test_release_unregisters_and_clears_api() -> None:
    api = _FakeApi()
    client = _ready_client(api)
    client.release()
    assert client.api is None
    assert ("RegisterSpi", None) in api.calls
    assert "Release" in api.names()


def test_release_swallows_errors() -> None:
    class _BadApi:
        def RegisterSpi(self, _spi):
            raise RuntimeError("已经释放过了")

        def Release(self):
            raise AssertionError("不该走到这里")

    client = ctp_td.OpenctpClient()
    client.api = _BadApi()
    client.release()
    assert client.api is None


def test_release_without_api_is_noop() -> None:
    client = ctp_td.OpenctpClient()
    client.release()
    assert client.api is None


# ── 回调转发 ──────────────────────────────────────────────────


def _spi(listener: object | None = None) -> tuple[object, _RecordingListener | None, ctp_td.OpenctpClient]:
    api = _FakeApi()
    client = ctp_td.OpenctpClient()
    client.tdapi = _fake_tdapi(api)
    client.api = api
    client.listener = listener if listener is not None else _RecordingListener()
    return ctp_td.build_spi(client.tdapi, client), client.listener, client


def test_spi_connect_and_disconnect() -> None:
    spi, listener, _client = _spi()
    spi.OnFrontConnected()
    spi.OnFrontDisconnected(-3)
    assert listener.names() == ["on_connected", "on_disconnected"]
    assert "原因码 -3" in listener.calls[1][1][0]


def test_spi_callback_without_listener_method_is_ignored() -> None:
    spi, _listener, _client = _spi(SimpleNamespace())
    spi.OnFrontConnected()  # 没有 on_connected 时不能抛


def test_spi_callback_exception_is_logged_not_raised() -> None:
    class _Boom:
        def on_connected(self):
            raise RuntimeError("listener 出错")

        def __getattr__(self, name):
            def _fail(*_args, **_kwargs):
                raise RuntimeError("listener 出错")

            return _fail

    spi, _listener, _client = _spi(_Boom())
    spi.OnFrontConnected()
    spi.OnFrontDisconnected(1)


def test_spi_auth_and_login_success() -> None:
    spi, listener, _client = _spi()
    spi.OnRspAuthenticate(None, None, 1, True)
    spi.OnRspUserLogin(
        SimpleNamespace(FrontID=3, SessionID=4, TradingDay="20261221", MaxOrderRef="000000000007"),
        None,
        2,
        True,
    )
    assert listener.names() == ["on_auth", "on_login"]
    assert listener.calls[0][1][0] is True
    login_args = listener.calls[1][1]
    assert login_args[0] is True
    assert login_args[1:4] == (3, 4, "20261221")
    assert login_args[5] == "000000000007"


def test_spi_auth_and_login_failure_carry_message() -> None:
    spi, listener, _client = _spi()
    error = SimpleNamespace(ErrorID=7, ErrorMsg="认证码不对")
    spi.OnRspAuthenticate(None, error, 1, True)
    spi.OnRspUserLogin(None, error, 2, True)
    assert listener.calls[0][1] == (False, "认证码不对")
    login_args = listener.calls[1][1]
    assert login_args[:4] == (False, 0, 0, "")
    assert login_args[4] == "认证码不对"


def test_spi_confirm_and_error() -> None:
    spi, listener, _client = _spi()
    spi.OnRspSettlementInfoConfirm(None, None, 1, True)
    spi.OnRspError(SimpleNamespace(ErrorID=1, ErrorMsg="柜台异常"), 2, True)
    assert listener.names() == ["on_confirm"]


def test_spi_order_insert_success_does_not_reject() -> None:
    spi, listener, _client = _spi()
    spi.OnRspOrderInsert(SimpleNamespace(OrderRef="11"), None, 1, True)
    assert listener.names() == []


def test_spi_order_insert_without_data_only_logs() -> None:
    spi, listener, _client = _spi()
    error = SimpleNamespace(ErrorID=3, ErrorMsg="字段非法")
    spi.OnRspOrderInsert(None, error, 1, True)
    assert listener.names() == []


def test_spi_order_insert_rejected_forwards_reject() -> None:
    spi, listener, _client = _spi()
    error = SimpleNamespace(ErrorID=3, ErrorMsg="资金不足")
    spi.OnRspOrderInsert(SimpleNamespace(OrderRef="12"), error, 1, True)
    assert listener.calls[0][0] == "on_reject"
    assert listener.calls[0][1] == ("12", "资金不足")


def test_spi_err_rtn_order_insert_both_branches() -> None:
    spi, listener, _client = _spi()
    error = SimpleNamespace(ErrorID=4, ErrorMsg="交易所拒单")
    spi.OnErrRtnOrderInsert(None, error)
    spi.OnErrRtnOrderInsert(SimpleNamespace(OrderRef="13"), error)
    assert listener.names() == ["on_reject"]
    assert listener.calls[0][1] == ("13", "交易所拒单")


def test_spi_rtn_order_forwards_status_and_extra_fields() -> None:
    spi, listener, _client = _spi()
    spi.OnRtnOrder(None)
    assert listener.names() == []

    data = SimpleNamespace(
        OrderRef="21",
        OrderStatus="1",
        OrderSysID=" 12345 ",
        StatusMsg="部分成交",
        VolumeTraded=1,
        ExchangeID="SHFE",
        FrontID=7,
        SessionID=8,
        InstrumentID="bu2612",
        Direction="0",
        CombOffsetFlag="0",
        LimitPrice=4569,
        VolumeTotalOriginal=2,
        InsertTime="09:05:00",
        CombHedgeFlag="1",
        VolumeTotal=1,
    )
    spi.OnRtnOrder(data)
    name, args = listener.calls[0][0], listener.calls[0][1]
    assert name == "on_order_status"
    assert args[:3] == ("21", "1", 1)
    extra = args[8]
    assert extra["symbol"] == "bu2612"
    assert extra["price"] == 4569.0
    assert extra["remaining"] == 1


def test_spi_order_action_error_branches() -> None:
    spi, listener, _client = _spi()
    error = SimpleNamespace(ErrorID=5, ErrorMsg="撤单失败")
    spi.OnRspOrderAction(SimpleNamespace(OrderRef="31"), None, 1, True)  # 成功不回调
    spi.OnRspOrderAction(None, error, 1, True)  # 无报文不回调
    spi.OnRspOrderAction(SimpleNamespace(OrderRef="32"), error, 1, True)
    assert listener.calls[0][0] == "on_cancel_error"
    assert listener.calls[0][1] == ("32", "撤单失败")

    spi.OnErrRtnOrderAction(None, error)
    spi.OnErrRtnOrderAction(SimpleNamespace(OrderRef="33"), error)
    assert listener.calls[1][1] == ("", "撤单失败")
    assert listener.calls[2][1] == ("33", "撤单失败")


def test_spi_rtn_trade_forwards_fields() -> None:
    spi, listener, _client = _spi()
    spi.OnRtnTrade(None)
    assert listener.names() == []

    data = SimpleNamespace(
        OrderRef="41",
        Price=4569.5,
        Volume=2,
        InstrumentID="bu2612",
        TradeID=" T1 ",
        Direction="0",
        OffsetFlag="0",
        TradeTime="09:05:01",
        TradeDate="20261221",
        ExchangeID="SHFE",
        HedgeFlag="1",
        OrderSysID=" 12345 ",
        Commission=3.5,
        CloseProfit=0,
    )
    spi.OnRtnTrade(data)
    name, args = listener.calls[0][0], listener.calls[0][1]
    assert name == "on_trade"
    assert args[:3] == ("41", 4569.5, 2)
    assert args[3]["trade_id"] == "T1"
    assert args[3]["order_sys_id"] == "12345"
    assert args[3]["commission"] == 3.5


def test_spi_qry_trade_row_and_error() -> None:
    spi, listener, _client = _spi()
    spi.OnRspQryTrade(None, SimpleNamespace(ErrorID=6, ErrorMsg="查成交失败"), 1, True)
    assert listener.calls[0][0] == "on_query_trade"
    assert listener.calls[0][1][0] is None
    assert listener.calls[0][1][1] is True

    data = SimpleNamespace(
        OrderRef="51",
        InstrumentID="bu2612",
        TradeID="T2",
        Direction="1",
        OffsetFlag="1",
        Price=4569,
        Volume=1,
        TradeTime="09:06:00",
        TradeDate="20261221",
        ExchangeID="SHFE",
        HedgeFlag="1",
        OrderSysID="9",
        Commission=1.0,
        CloseProfit=12.0,
    )
    spi.OnRspQryTrade(data, None, 2, False)
    row = listener.calls[1][1][0]
    assert row["symbol"] == "bu2612"
    assert row["close_profit"] == 12.0
    assert listener.calls[1][1][1] is False


def test_spi_qry_order_success_and_tail_error() -> None:
    spi, listener, _client = _spi()
    data = SimpleNamespace(
        OrderRef="61",
        OrderStatus="0",
        VolumeTraded=0,
        InstrumentID="bu2612",
        ExchangeID="SHFE",
        OrderSysID="77",
        FrontID=1,
        SessionID=2,
        LimitPrice=4569,
        VolumeTotalOriginal=1,
        Direction="0",
        CombOffsetFlag="0",
        StatusMsg="",
        InsertTime="09:07:00",
        CombHedgeFlag="1",
        VolumeTotal=1,
    )
    spi.OnRspQryOrder(data, None, 1, True)
    assert listener.calls[0][0] == "on_query_order"
    assert listener.calls[0][1][:4] == ("61", "0", 0, "bu2612")
    assert listener.calls[0][1][4] is True

    spi.OnRspQryOrder(None, SimpleNamespace(ErrorID=8, ErrorMsg="查报单失败"), 2, True)
    empty_name, empty_args, empty_kw = listener.calls[1]
    assert empty_name == "on_query_order"
    assert empty_args == ("", "", 0, "", True)
    assert empty_kw == {"message": "查报单失败", "ok": False}


def test_spi_qry_order_empty_page_without_error_stays_silent() -> None:
    """只查了一页且没有错误：不回调，避免把空页当成查询结束。"""
    spi, listener, _client = _spi()
    spi.OnRspQryOrder(None, None, 1, False)
    assert listener.names() == []


def test_spi_qry_position_row_and_error() -> None:
    spi, listener, _client = _spi()
    spi.OnRspQryInvestorPosition(None, SimpleNamespace(ErrorID=9, ErrorMsg="查持仓失败"), 1, True)
    assert listener.calls[0][0] == "on_position_row"
    assert listener.calls[0][1][0] is None
    assert listener.calls[0][2] == {"ok": False, "message": "查持仓失败"}

    data = SimpleNamespace(
        InstrumentID="bu2612",
        ExchangeID="SHFE",
        PosiDirection="2",
        Position=4,
        TodayPosition=1,
        YdPosition=3,
        OpenCost=4569.0,
        PositionProfit=20.0,
        UseMargin=5000.0,
        HedgeFlag="1",
    )
    spi.OnRspQryInvestorPosition(data, None, 2, True)
    row = listener.calls[1][1][0]
    assert row["symbol"] == "bu2612"
    assert row["today"] == 1
    assert row["yesterday"] == 3
    assert row["open_cost"] == 4569.0
    assert listener.calls[1][2] == {"ok": True, "message": ""}


def test_spi_qry_account_uses_broker_account_id() -> None:
    spi, listener, _client = _spi()
    spi.OnRspQryTradingAccount(None, SimpleNamespace(ErrorID=10, ErrorMsg="查资金失败"), 1, True)
    assert listener.calls[0][0] == "on_account"

    data = SimpleNamespace(
        AccountID="",
        InvestorID="8888",
        PreBalance=100000.0,
        Balance=101000.0,
        Available=99000.0,
        WithdrawQuota=30000.0,
        CurrencyID="",
        Deposit=1000.0,
        Withdraw=0.0,
        CurrMargin=5000.0,
        FrozenMargin=0.0,
        FrozenCash=0.0,
        Commission=2.0,
        CloseProfit=50.0,
        PositionProfit=20.0,
        FundMortgageIn=0.0,
        FundMortgageOut=0.0,
        SpecProductPositionProfit=0.0,
    )
    spi.OnRspQryTradingAccount(data, None, 2, True)
    row = listener.calls[1][1][0]
    assert row["account_id"] == "8888"
    assert row["currency"] == "CNY"
    assert row["balance"] == 101000.0


def test_spi_qry_instrument_row_and_error() -> None:
    spi, listener, _client = _spi()
    spi.OnRspQryInstrument(None, SimpleNamespace(ErrorID=11, ErrorMsg="查合约失败"), 1, True)
    assert listener.calls[0][1][0] is None

    data = SimpleNamespace(
        InstrumentID="bu2612",
        InstrumentName="沥青2612",
        ExchangeID="SHFE",
        ProductClass="1",
        VolumeMultiple=10,
        PriceTick=1.0,
        OpenDate="20251201",
        ExpireDate="20261215",
        StrikePrice=0.0,
        OptionsType="",
        UnderlyingInstrID="bu2612",
    )
    spi.OnRspQryInstrument(data, None, 2, False)
    row = listener.calls[1][1][0]
    assert row["symbol"] == "bu2612"
    assert row["volume_multiple"] == 10
    assert row["underlying_instr_id"] == "bu2612"
    assert listener.calls[1][1][1] is False


def test_spi_qry_margin_rate_row_and_error() -> None:
    spi, listener, _client = _spi()
    spi.OnRspQryInstrumentMarginRate(None, SimpleNamespace(ErrorID=12, ErrorMsg="查保证金失败"), 1, True)
    assert listener.calls[0][1][0] is None

    data = SimpleNamespace(
        InstrumentID="bu2612",
        LongMarginRatioByMoney=0.12,
        ShortMarginRatioByMoney=0.12,
        LongMarginRatioByVolume=0.0,
        ShortMarginRatioByVolume=0.0,
    )
    spi.OnRspQryInstrumentMarginRate(data, None, 2, True)
    row = listener.calls[1][1][0]
    assert row["long_margin_money"] == 0.12


def test_spi_qry_commission_rate_row_and_error() -> None:
    spi, listener, _client = _spi()
    spi.OnRspQryInstrumentCommissionRate(None, SimpleNamespace(ErrorID=13, ErrorMsg="查手续费失败"), 1, True)
    assert listener.calls[0][1][0] is None

    data = SimpleNamespace(
        InstrumentID="bu2612",
        OpenRatioByMoney=0.0001,
        OpenRatioByVolume=0.0,
        CloseRatioByMoney=0.0001,
        CloseRatioByVolume=0.0,
        CloseTodayRatioByMoney=0.0001,
        CloseTodayRatioByVolume=0.0,
    )
    spi.OnRspQryInstrumentCommissionRate(data, None, 2, True)
    row = listener.calls[1][1][0]
    assert row["open_money"] == 0.0001


def test_spi_qry_depth_market_data_three_paths() -> None:
    spi, listener, _client = _spi()
    data = SimpleNamespace(
        InstrumentID="bu2612",
        LastPrice=4569,
        BidPrice1=4568,
        AskPrice1=4570,
        BidVolume1=3,
        AskVolume1=4,
        UpperLimitPrice=5000,
        LowerLimitPrice=4000,
        UpdateTime="09:05:00",
        UpdateMillisec=500,
    )
    spi.OnRspQryDepthMarketData(data, None, 1, True)
    assert listener.calls[0][0] == "on_instrument"
    assert listener.calls[0][1][1] is True
    assert listener.calls[0][1][2] == ""

    spi.OnRspQryDepthMarketData(None, SimpleNamespace(ErrorID=14, ErrorMsg="没有行情"), 2, True)
    assert listener.calls[1][1][0] is None
    assert listener.calls[1][1][2] == "没有行情"


def test_rsp_ok_handles_missing_info() -> None:
    assert ctp_td._rsp_ok(None) == (True, "")
    assert ctp_td._rsp_ok(SimpleNamespace()) == (True, "")
    assert ctp_td._rsp_ok(SimpleNamespace(ErrorID=3, ErrorMsg="错")) == (False, "错")
