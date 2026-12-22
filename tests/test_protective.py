"""protective.py 纯函数 + CtpNativeStopAdapter 轻量路径测试。

不启动真实 CTP / 柜台，全部通过 mock trader/gateway/session 达成。
"""
from __future__ import annotations

import time
from types import SimpleNamespace


from src.trader import protective as p


# ── _ctp_direction ──

class FakeTd:
    THOST_FTDC_D_Buy = "1"
    THOST_FTDC_D_Sell = "2"


def test_ctp_direction_long_is_sell_close():
    # long 多头 → 平多需要卖平
    assert p._ctp_direction(FakeTd(), "long") == "2"


def test_ctp_direction_short_is_buy_close():
    # short 空头 → 平空需要买平
    assert p._ctp_direction(FakeTd(), "short") == "1"


def test_ctp_direction_no_constants_falls_back():
    # td 上没有 THOST_FTDC_D_* 常量时，靠 getattr 的默认值
    td = object()  # 无任何属性
    assert p._ctp_direction(td, "long") == "2"
    assert p._ctp_direction(td, "short") == "1"


# ── _round_to_tick ──

def test_round_to_tick_normal():
    assert p._round_to_tick(3280.37, 1.0) == 3280.0
    assert p._round_to_tick(3280.6, 1.0) == 3281.0


def test_round_to_tick_small_tick():
    # 0.2 tick 四舍五入
    assert p._round_to_tick(3280.11, 0.2) == 3280.2
    assert p._round_to_tick(3280.09, 0.2) == 3280.0


def test_round_to_tick_zero_or_negative_tick_passthrough():
    # step<=0 直接返回原价
    assert p._round_to_tick(3280.5, 0) == 3280.5
    assert p._round_to_tick(3280.5, -1) == 3280.5


def test_round_to_tick_half_up():
    # 刚好在 0.5 边界——ROUND_HALF_UP 向远离零方向进
    assert p._round_to_tick(2.5, 1.0) == 3.0


# ── _symbol_price_tick ──

class _TraderWithInstructionTick:
    def _instruction_tick(self, symbol):
        return 0.2


class _TraderWithGatewaySettings:
    class gateway:
        class settings:
            price_tick = 1.0


def test_symbol_price_tick_from_instruction():
    assert p._symbol_price_tick(_TraderWithInstructionTick(), "if2501") == 0.2


def test_symbol_price_tick_from_gateway_settings():
    assert p._symbol_price_tick(_TraderWithGatewaySettings(), "m2501") == 1.0


def test_symbol_price_tick_defaults_to_one():
    assert p._symbol_price_tick(object(), "xx2501") == 1.0


def test_symbol_price_tick_instruction_returns_zero_means_broker_validates():
    """_instruction_tick 返回 0 表示「让柜台自己校验」，直接返回 0，不再 fallback。"""

    class T:
        def _instruction_tick(self, symbol):
            return 0

    assert p._symbol_price_tick(T(), "xx2501") == 0.0


# ── _ctp_offset ──

class _TdWithOffsets:
    THOST_FTDC_OF_Close = "1"
    THOST_FTDC_OF_CloseToday = "3"
    THOST_FTDC_OF_CloseYesterday = "4"


def test_ctp_offset_no_trader_returns_close():
    assert p._ctp_offset(_TdWithOffsets()) == "1"


def test_ctp_offset_no_symbol_returns_close():
    assert p._ctp_offset(_TdWithOffsets(), trader=object()) == "1"


def test_ctp_offset_today_only_returns_close_today():
    pos = SimpleNamespace(yd_volume=0, td_volume=5)
    trader = SimpleNamespace(position_for=lambda sym: pos)
    assert p._ctp_offset(_TdWithOffsets(), trader, "m2501") == "3"


def test_ctp_offset_yesterday_only_returns_close_yesterday():
    pos = SimpleNamespace(yd_volume=3, td_volume=0)
    trader = SimpleNamespace(position_for=lambda sym: pos)
    assert p._ctp_offset(_TdWithOffsets(), trader, "m2501") == "4"


def test_ctp_offset_both_returns_close():
    pos = SimpleNamespace(yd_volume=2, td_volume=3)
    trader = SimpleNamespace(position_for=lambda sym: pos)
    assert p._ctp_offset(_TdWithOffsets(), trader, "m2501") == "1"


def test_ctp_offset_position_for_exception_falls_back():
    class _BadTrader:
        def position_for(self, sym):
            raise RuntimeError("boom")

    assert p._ctp_offset(_TdWithOffsets(), _BadTrader(), "m2501") == "1"


def test_ctp_offset_positions_dict_fallback():
    pos = SimpleNamespace(yesterday=4, today=0)  # 属性名备用
    trader = SimpleNamespace(position_for=None, positions={"m2501": pos})
    assert p._ctp_offset(_TdWithOffsets(), trader, "m2501") == "4"


# ── overnight_unprotected_notice ──

def test_overnight_notice_not_live_returns_empty():
    assert p.overnight_unprotected_notice(live=False) == ""


def test_overnight_notice_live_mentions_ctp_native():
    txt = p.overnight_unprotected_notice(live=True)
    assert "CTP 原生条件止损单" in txt


def test_overnight_notice_dry_run_bit():
    assert "模拟还开着" in p.overnight_unprotected_notice(live=True, dry_run=True)
    assert "模拟还开着" not in p.overnight_unprotected_notice(live=True, dry_run=False)


# ── create_protective_adapter ──

def test_create_protective_adapter_returns_ctp_native():
    trader = object()
    adapter = p.create_protective_adapter(trader)
    assert isinstance(adapter, p.CtpNativeStopAdapter)
    assert adapter.trader is trader


# ── CtpNativeStopAdapter.supported ──

def test_supported_no_trader():
    assert p.CtpNativeStopAdapter(trader=None).supported() is False


def test_supported_no_gateway():
    assert p.CtpNativeStopAdapter(trader=SimpleNamespace(gateway=None)).supported() is False


def test_supported_no_session():
    trader = SimpleNamespace(gateway=SimpleNamespace(session=None))
    assert p.CtpNativeStopAdapter(trader=trader).supported() is False


def test_supported_session_not_ready():
    trader = SimpleNamespace(gateway=SimpleNamespace(session=SimpleNamespace(ready=False)))
    assert p.CtpNativeStopAdapter(trader=trader).supported() is False


def test_supported_ready():
    trader = SimpleNamespace(gateway=SimpleNamespace(session=SimpleNamespace(ready=True)))
    assert p.CtpNativeStopAdapter(trader=trader).supported() is True


# ── CtpNativeStopAdapter.cancel_stop ──

def test_cancel_stop_none_gateway_returns_false():
    a = p.CtpNativeStopAdapter(trader=SimpleNamespace(gateway=None))
    assert a.cancel_stop("m2501", side="long") is False


def test_cancel_stop_no_record_side_none_returns_true():
    a = p.CtpNativeStopAdapter(trader=SimpleNamespace(gateway=SimpleNamespace(cancel=lambda r: (True, ""))))
    assert a.cancel_stop("m2501") is True


def _seed(a, symbol: str, side: str, ref: str, volume: int = 1) -> None:
    """往新的多单模型里塞一条记录：(symbol, side) 可重复，各自一手。"""
    a._stops[ref] = {
        "symbol": symbol,
        "side": side,
        "volume": volume,
        "stop_price": 0.0,
        "seq": len(a._stops) + 1,
    }


def test_cancel_stop_no_record_side_specific_returns_true():
    a = p.CtpNativeStopAdapter(trader=SimpleNamespace(gateway=SimpleNamespace(cancel=lambda r: (True, ""))))
    assert a.cancel_stop("m2501", side="long") is True


def test_cancel_stop_specific_side_ok():
    gw = SimpleNamespace(cancel=lambda r: (True, ""))
    a = p.CtpNativeStopAdapter(trader=SimpleNamespace(gateway=gw))
    _seed(a, "m2501", "long", "7")
    assert a.cancel_stop("m2501", side="long") is True
    assert "7" not in a._stops


def test_cancel_stop_specific_side_fail():
    gw = SimpleNamespace(cancel=lambda r: (False, "柜台拒绝"))
    a = p.CtpNativeStopAdapter(trader=SimpleNamespace(gateway=gw))
    _seed(a, "m2501", "long", "7")
    assert a.cancel_stop("m2501", side="long") is False
    assert "7" in a._stops


def test_cancel_stop_all_ok():
    gw = SimpleNamespace(cancel=lambda r: (True, ""))
    a = p.CtpNativeStopAdapter(trader=SimpleNamespace(gateway=gw))
    _seed(a, "m2501", "long", "1")
    _seed(a, "m2501", "short", "2")
    _seed(a, "cu2501", "long", "3")
    assert a.cancel_stop("m2501") is True
    # cu2501 没动
    assert "3" in a._stops


def test_cancel_stop_all_one_fail():
    def cancel(ref):
        return (False, "x") if ref == "2" else (True, "")

    gw = SimpleNamespace(cancel=cancel)
    a = p.CtpNativeStopAdapter(trader=SimpleNamespace(gateway=gw))
    _seed(a, "m2501", "long", "1")
    _seed(a, "m2501", "short", "2")
    assert a.cancel_stop("m2501") is False


# ── place_stop 纯逻辑（mock tdapi + gateway.submit/cancel） ──

def _make_ready_trader(tick=1.0) -> SimpleNamespace:
    td = SimpleNamespace(
        THOST_FTDC_D_Buy="1",
        THOST_FTDC_D_Sell="2",
        THOST_FTDC_OF_Close="1",
        THOST_FTDC_OF_CloseToday="3",
        THOST_FTDC_OF_CloseYesterday="4",
    )

    class _FakeGw:
        def __init__(self):
            self.submits: list[dict] = []
            self.canceled: list[str] = []

        def submit(self, **kw):
            self.submits.append(kw)
            return SimpleNamespace(order_ref="SR001", status="queued")

        def cancel(self, ref):
            self.canceled.append(ref)
            return (True, "")

    class _Session:
        ready = True

    return SimpleNamespace(
        gateway=SimpleNamespace(session=_Session(), client=SimpleNamespace(tdapi=td)),
        _instruction_tick=lambda sym: tick,
        position_for=lambda sym: SimpleNamespace(today=2, yesterday=1),
        # 把 submit / cancel 方法直接挂 gateway 上
        # 但 place_stop 用 gateway.submit / gateway.cancel，需要 patch！
        # 所以我们不直接挂，而是下面 monkey patch
    )


def test_place_stop_not_supported_returns_false():
    a = p.CtpNativeStopAdapter(trader=None)
    assert a.place_stop("m2501", stop_price=3280, volume=2, side="long") is False


def test_place_stop_no_tdapi_returns_false():
    trader = SimpleNamespace(gateway=SimpleNamespace(
        session=SimpleNamespace(ready=True),
        client=SimpleNamespace(tdapi=None),
    ))
    a = p.CtpNativeStopAdapter(trader=trader)
    assert a.place_stop("m2501", stop_price=3280, volume=2, side="long") is False


def test_place_stop_submit_success_sets_ref(monkeypatch):
    trader = _make_ready_trader()

    class _FakeGw:
        def __init__(self):
            self.submits: list[dict] = []

        def submit(self, **kw):
            self.submits.append(kw)
            return SimpleNamespace(order_ref="SR001", status="queued")

        def cancel(self, ref):
            return (True, "")

    gw = _FakeGw()
    trader.gateway = SimpleNamespace(
        session=trader.gateway.session,
        client=trader.gateway.client,
        submit=gw.submit,
        cancel=gw.cancel,
    )
    a = p.CtpNativeStopAdapter(trader=trader)
    ok = a.place_stop("m2501", stop_price=3280, volume=2, side="long")
    assert ok is True
    assert a.has_stop("m2501", "long") is True
    # side="long" → 平多需要卖 → direction="2"
    assert gw.submits[-1]["direction"] == "2"


def test_place_stop_keeps_old_ref(monkeypatch):
    trader = _make_ready_trader()

    class _FakeGw:
        def __init__(self):
            self.submits: list[dict] = []
            self.canceled: list[str] = []

        def submit(self, **kw):
            self.submits.append(kw)
            return SimpleNamespace(order_ref="SR002", status="queued")

        def cancel(self, ref):
            self.canceled.append(ref)
            return (True, "")

    gw = _FakeGw()
    trader.gateway = SimpleNamespace(
        session=trader.gateway.session,
        client=trader.gateway.client,
        submit=gw.submit,
        cancel=gw.cancel,
    )
    a = p.CtpNativeStopAdapter(trader=trader)
    _seed(a, "m2501", "long", "OLDREF")
    a.place_stop("m2501", stop_price=3280, volume=2, side="long")
    # 67.16.0 起加仓各自挂各自的，不撤旧单
    assert gw.canceled == []
    assert a.has_stop("m2501", "long") is True
    assert a.protected_volume("m2501", "long") == 3


def test_place_stop_submit_raises_returns_false(monkeypatch):
    trader = _make_ready_trader()

    class _FakeGw:
        @staticmethod
        def submit(**kw):
            raise RuntimeError("网络断了")

        @staticmethod
        def cancel(ref):
            return (True, "")

    trader.gateway = SimpleNamespace(
        session=trader.gateway.session,
        client=trader.gateway.client,
        submit=_FakeGw.submit,
        cancel=_FakeGw.cancel,
    )
    a = p.CtpNativeStopAdapter(trader=trader)
    assert a.place_stop("m2501", stop_price=3280, volume=2, side="long") is False


def test_place_stop_order_rejected_returns_false(monkeypatch):
    trader = _make_ready_trader()

    class _FakeGw:
        @staticmethod
        def submit(**kw):
            return SimpleNamespace(order_ref="SR003", status="rejected")

        @staticmethod
        def cancel(ref):
            return (True, "")

    trader.gateway = SimpleNamespace(
        session=trader.gateway.session,
        client=trader.gateway.client,
        submit=_FakeGw.submit,
        cancel=_FakeGw.cancel,
    )
    a = p.CtpNativeStopAdapter(trader=trader)
    # rejected 时 place_stop 返回 False，但不登记 _stops
    ok = a.place_stop("m2501", stop_price=3280, volume=2, side="long")
    assert ok is False


def test_place_stop_sell_side_direction_and_limit_price(monkeypatch):
    """side='short' 需要 sell_open 平仓——direction='1'(buy)，limit_price=stop+3*tick。"""
    trader = _make_ready_trader()

    class _FakeGw:
        def __init__(self):
            self.submits: list[dict] = []

        def submit(self, **kw):
            self.submits.append(kw)
            return SimpleNamespace(order_ref="SR010", status="queued")

        def cancel(self, ref):
            return (True, "")

    gw = _FakeGw()
    trader.gateway = SimpleNamespace(
        session=trader.gateway.session,
        client=trader.gateway.client,
        submit=gw.submit,
        cancel=gw.cancel,
    )
    # tick=1，默认 3 跳，price 应该是 stop + 3*tick = 3283（buy 方向）
    trader.gateway.client.tdapi.getInstrumentPriceTick = lambda x: 1
    a = p.CtpNativeStopAdapter(trader=trader)
    ok = a.place_stop("m2501", stop_price=3280, volume=2, side="short")
    assert ok is True
    kw = gw.submits[-1]
    assert kw["direction"] == "1"
    assert kw["price"] == 3283.0


def test_place_stop_keeps_existing_on_new_failure(monkeypatch):
    """新挂单失败不影响已经挂着的那张，旧保护继续有效。"""
    trader = _make_ready_trader()

    class _FakeGw:
        def __init__(self):
            self.submits: list[dict] = []
            self.canceled: list[str] = []

        def submit(self, **kw):
            self.submits.append(kw)
            raise RuntimeError("网络断了")

        def cancel(self, ref):
            self.canceled.append(ref)
            return (False, "柜台超时")

    gw = _FakeGw()
    trader.gateway = SimpleNamespace(
        session=trader.gateway.session,
        client=trader.gateway.client,
        submit=gw.submit,
        cancel=gw.cancel,
    )
    a = p.CtpNativeStopAdapter(trader=trader)
    _seed(a, "m2501", "long", "OLDREF")
    ok = a.place_stop("m2501", stop_price=3280, volume=2, side="long")
    assert ok is False
    assert gw.canceled == []
    assert a.protected_volume("m2501", "long") == 1


def test_cancel_stop_unknown_side_returns_true(monkeypatch):
    """指定一个没有记录的 side 时视为无需撤单，不崩。"""
    trader = _make_ready_trader()

    class _FakeGw:
        @staticmethod
        def submit(**kw):
            raise RuntimeError("no")

        @staticmethod
        def cancel(ref):
            return (True, "")

    trader.gateway = SimpleNamespace(
        session=trader.gateway.session,
        client=trader.gateway.client,
        submit=_FakeGw.submit,
        cancel=_FakeGw.cancel,
    )
    a = p.CtpNativeStopAdapter(trader=trader)
    _seed(a, "m2501", "long", "REF_A")
    _seed(a, "m2501", "short", "REF_B")
    # 没有 side="unknown" 的记录，视为无需撤单
    ok = a.cancel_stop("m2501", "unknown")
    # 源码对 not ref 情况 continue 后 all_ok 保持 True
    assert ok is True


def test_ctp_offset_positions_are_none_returns_close():
    """_ctp_offset 里 trader 没有 positions 属性，fallback Close。"""
    trader = SimpleNamespace()
    td = SimpleNamespace(
        THOST_FTDC_OF_Close="1",
        THOST_FTDC_OF_CloseToday="3",
        THOST_FTDC_OF_CloseYesterday="4",
    )
    result = p._ctp_offset(td=td, trader=trader, symbol="m2501")
    assert result == "1"  # pos is None → fallback Close


def test_symbol_price_tick_first_getattr_throws_falls_back_to_gateway():
    """getattr(trader, '_symbol_price_tick', None) 抛异常时 fallback gateway.settings。"""

    class _Bad:
        def __getattr__(self, name):
            raise RuntimeError("no attr")

    trader = _Bad()
    # gateway.settings.price_tick 也没——最后 fallback DEFAULT_TICK=1
    tick = p._symbol_price_tick(trader, "m2501")
    assert tick == 1.0


# ── 障碍 2：条件单限价可配置跳数 ─────────────────────────────


def _trader_with_submit(*, cfg: dict | None = None, tick: float = 1.0):
    """带 cfg 的 ready trader，submit 记录参数。"""
    trader = _make_ready_trader(tick=tick)
    if cfg is not None:
        trader.cfg = cfg

    class _FakeGw:
        def __init__(self):
            self.submits: list[dict] = []
            self.canceled: list[str] = []

        def submit(self, **kw):
            self.submits.append(kw)
            return SimpleNamespace(order_ref="SR100", status="queued")

        def cancel(self, ref):
            self.canceled.append(ref)
            return (True, "")

    gw = _FakeGw()
    trader.gateway = SimpleNamespace(
        session=trader.gateway.session,
        client=trader.gateway.client,
        submit=gw.submit,
        cancel=gw.cancel,
    )
    return trader, gw


def test_place_stop_default_extra_ticks_is_3():
    """默认让 3 跳：side=long（卖平）limit = stop - 3*tick。"""
    trader, gw = _trader_with_submit()
    a = p.CtpNativeStopAdapter(trader=trader)
    ok = a.place_stop("m2501", stop_price=3280, volume=2, side="long")
    assert ok is True
    assert gw.submits[-1]["price"] == 3280.0 - 3 * 1.0  # 3277.0


def test_place_stop_custom_extra_ticks():
    """cfg.protective_stop_extra_ticks=5 时让 5 跳。"""
    trader, gw = _trader_with_submit(cfg={"protective_stop_extra_ticks": 5})
    a = p.CtpNativeStopAdapter(trader=trader)
    a.place_stop("m2501", stop_price=3280, volume=2, side="long")
    assert gw.submits[-1]["price"] == 3280.0 - 5 * 1.0  # 3275.0


def test_place_stop_extra_ticks_minimum_1():
    """cfg.protective_stop_extra_ticks=0 时被夹到 1 跳。"""
    trader, gw = _trader_with_submit(cfg={"protective_stop_extra_ticks": 0})
    a = p.CtpNativeStopAdapter(trader=trader)
    a.place_stop("m2501", stop_price=3280, volume=2, side="long")
    assert gw.submits[-1]["price"] == 3280.0 - 1 * 1.0  # 3279.0


def test_place_stop_extra_ticks_bad_value_falls_back_3():
    """cfg.protective_stop_extra_ticks 非数字时退回默认 3 跳。"""
    trader, gw = _trader_with_submit(cfg={"protective_stop_extra_ticks": "abc"})
    a = p.CtpNativeStopAdapter(trader=trader)
    a.place_stop("m2501", stop_price=3280, volume=2, side="long")
    assert gw.submits[-1]["price"] == 3280.0 - 3 * 1.0  # 3277.0


def test_place_stop_short_side_extra_ticks():
    """side=short（买平）limit = stop + 3*tick。"""
    trader, gw = _trader_with_submit()
    a = p.CtpNativeStopAdapter(trader=trader)
    a.place_stop("m2501", stop_price=3280, volume=2, side="short")
    assert gw.submits[-1]["price"] == 3280.0 + 3 * 1.0  # 3283.0


# ── 障碍 3：条件单限价涨跌停夹取 ─────────────────────────────


def test_clamp_to_price_limit_from_md():
    """从 gateway.md.latest_for 读涨跌停，限价超涨停被夹住。"""
    gateway = SimpleNamespace(
        md=SimpleNamespace(
            latest_for=lambda sym: {"upper": 3300.0, "lower": 3200.0}
        ),
        _instrument=None,
    )
    assert p._clamp_to_price_limit(gateway, "m2501", 3310.0) == 3300.0
    assert p._clamp_to_price_limit(gateway, "m2501", 3190.0) == 3200.0
    assert p._clamp_to_price_limit(gateway, "m2501", 3280.0) == 3280.0


def test_clamp_to_price_limit_from_instrument():
    """md 没有时从 gateway._instrument 读涨跌停。"""
    gateway = SimpleNamespace(
        md=None,
        _instrument={"upper": 3300.0, "lower": 3200.0},
    )
    assert p._clamp_to_price_limit(gateway, "m2501", 3310.0) == 3300.0
    assert p._clamp_to_price_limit(gateway, "m2501", 3190.0) == 3200.0


# ── 跟随移动止损同步（67.17.0） ──────────────────────────────


def test_sync_stop_below_threshold_keeps_order():
    """改善不足 5 跳时不动，避免每个扫描周期都撤挂一次。"""
    trader, gw = _trader_with_submit()
    a = p.CtpNativeStopAdapter(trader=trader)
    a.place_stop("m2501", stop_price=3280, volume=1, side="long")
    submits = len(gw.submits)
    assert a.sync_stop("m2501", "long", 1, 3283, min_ticks=5) is False
    assert len(gw.submits) == submits
    assert gw.canceled == []
    assert a.stop_prices("m2501", "long") == [3280.0]


def test_sync_stop_improvement_replaces_order():
    """移动止损改善 10 跳：撤旧单，按新价重挂。"""
    trader, gw = _trader_with_submit()
    a = p.CtpNativeStopAdapter(trader=trader)
    a.place_stop("m2501", stop_price=3280, volume=1, side="long")
    assert a.sync_stop("m2501", "long", 1, 3290, min_ticks=5) is True
    assert gw.canceled == ["SR100"]
    assert gw.submits[-1]["stop_price"] == 3290.0
    assert a.stop_prices("m2501", "long") == [3290.0]


def test_sync_stop_never_widens():
    """移动止损回落（不一定发生）时不把止损放宽。"""
    trader, gw = _trader_with_submit()
    a = p.CtpNativeStopAdapter(trader=trader)
    a.place_stop("m2501", stop_price=3290, volume=1, side="long")
    assert a.sync_stop("m2501", "long", 1, 3280, min_ticks=5) is False
    assert gw.canceled == []


def test_sync_stop_short_improves_downward():
    """空头止损往下收也算改善。"""
    trader, gw = _trader_with_submit()
    a = p.CtpNativeStopAdapter(trader=trader)
    a.place_stop("m2501", stop_price=3290, volume=1, side="short")
    assert a.sync_stop("m2501", "short", 1, 3280, min_ticks=5) is True
    assert gw.canceled == ["SR100"]
    assert gw.submits[-1]["stop_price"] == 3280.0


def test_sync_stop_rate_limited():
    """同品种 60 秒内只重挂一次。"""
    trader, gw = _trader_with_submit()
    a = p.CtpNativeStopAdapter(trader=trader)
    a.place_stop("m2501", stop_price=3280, volume=1, side="long")
    assert a.sync_stop("m2501", "long", 1, 3290, min_ticks=5) is True
    assert a.sync_stop("m2501", "long", 1, 3300, min_ticks=5) is False
    assert gw.canceled == ["SR100"]


def test_sync_stop_daily_cap():
    """当日重挂达到上限后不再动。"""
    trader, gw = _trader_with_submit()
    a = p.CtpNativeStopAdapter(trader=trader)
    a.place_stop("m2501", stop_price=3280, volume=1, side="long")
    a._sync_at["m2501"] = time.monotonic() - 120
    a._sync_count["m2501"] = (time.strftime("%Y%m%d"), 20)
    assert a.sync_stop("m2501", "long", 1, 3290, min_ticks=5, daily_cap=20) is False
    assert gw.canceled == []


def test_sync_stop_unknown_tick_skips():
    """合约最小变动未知（0 表示交给柜台校验）时算不出跳数，保守不动。"""
    trader, gw = _trader_with_submit(tick=0.0)
    a = p.CtpNativeStopAdapter(trader=trader)
    a.place_stop("m2501", stop_price=3280, volume=1, side="long")
    assert a.sync_stop("m2501", "long", 1, 3290, min_ticks=5) is False
    assert gw.canceled == []


def test_clamp_to_price_limit_no_data_passthrough():
    """读不到涨跌停时不做限制（保持现状）。"""
    gateway = SimpleNamespace(md=None, _instrument=None)
    assert p._clamp_to_price_limit(gateway, "m2501", 3310.0) == 3310.0


def test_clamp_to_price_limit_md_exception_passthrough():
    """md.latest_for 抛异常时不影响下单。"""
    gateway = SimpleNamespace(
        md=SimpleNamespace(latest_for=lambda sym: (_ for _ in ()).throw(RuntimeError("no data"))),
        _instrument=None,
    )
    assert p._clamp_to_price_limit(gateway, "m2501", 3280.0) == 3280.0


def test_place_stop_limit_clamped_to_upper():
    """place_stop 的限价被涨停夹住。"""
    trader, gw = _trader_with_submit()
    trader.gateway.md = SimpleNamespace(
        latest_for=lambda sym: {"upper": 3282.0, "lower": 3200.0}
    )
    trader.gateway._instrument = None
    a = p.CtpNativeStopAdapter(trader=trader)
    a.place_stop("m2501", stop_price=3280, volume=2, side="short")
    # 默认 3 跳 → 3283，但涨停 3282 → 夹到 3282
    assert gw.submits[-1]["price"] == 3282.0


def test_place_stop_limit_clamped_to_lower():
    """place_stop 的限价被跌停夹住。"""
    trader, gw = _trader_with_submit()
    trader.gateway.md = SimpleNamespace(
        latest_for=lambda sym: {"upper": 3300.0, "lower": 3278.0}
    )
    trader.gateway._instrument = None
    a = p.CtpNativeStopAdapter(trader=trader)
    a.place_stop("m2501", stop_price=3280, volume=2, side="long")
    # 默认 3 跳 → 3277，但跌停 3278 → 夹到 3278
    assert gw.submits[-1]["price"] == 3278.0


# ── 障碍 4：_symbol_price_tick fallback 语义 ─────────────────


def test_instruction_tick_zero_skips_rounding(monkeypatch):
    """_instruction_tick 返回 0 时，_round_to_tick 收到 0 直接返回原价格（不 round）。"""
    assert p._round_to_tick(3283.94, 0) == 3283.94


def test_symbol_price_tick_fallback_to_gateway_settings():
    """_instruction_tick 不存在时，fallback 到 gateway.settings.price_tick。"""
    trader = SimpleNamespace(
        gateway=SimpleNamespace(settings=SimpleNamespace(price_tick=0.5))
    )
    assert p._symbol_price_tick(trader, "rb2501") == 0.5


def test_symbol_price_tick_fallback_warns(monkeypatch):
    """两个都没有时 fallback 1.0 并记 warning。"""
    warnings: list[str] = []

    def _warn(msg, *args, **kwargs):
        warnings.append(str(msg).format(*args, **kwargs) if args else str(msg))

    monkeypatch.setattr(p.logger, "warning", _warn)
    trader = SimpleNamespace(gateway=SimpleNamespace(settings=SimpleNamespace(price_tick=0)))
    tick = p._symbol_price_tick(trader, "xx2501")
    assert tick == 1.0
    assert any("xx2501" in w for w in warnings)


# ── release_stop：柜台条件单自己成交后只删记录，不再发撤单 ──

def test_release_stop_removes_record_without_touching_gateway():
    """条件单被柜台触发成交后 ref 已换成新号，撤单一定失败，只能直接删记录。"""

    def _boom(ref):
        raise AssertionError("release_stop 不应该调用 gateway.cancel")

    a = p.CtpNativeStopAdapter(trader=SimpleNamespace(gateway=SimpleNamespace(cancel=_boom)))
    _seed(a, "lh2703", "short", "5")
    assert a.release_stop("lh2703", "short") == 1
    assert a._stops == {}
    assert a.protected_volume("lh2703", "short") == 0


def test_release_stop_partial_follows_fifo():
    """加仓后有两条记录，只了结一手时删挂得最早的那条。"""
    gw = SimpleNamespace(cancel=lambda ref: (True, ""))
    a = p.CtpNativeStopAdapter(trader=SimpleNamespace(gateway=gw))
    _seed(a, "lh2703", "short", "5")
    _seed(a, "lh2703", "short", "9")
    assert a.release_stop("lh2703", "short", 1) == 1
    assert "5" not in a._stops
    assert "9" in a._stops


def test_release_stop_respects_side_and_symbol():
    gw = SimpleNamespace(cancel=lambda ref: (True, ""))
    a = p.CtpNativeStopAdapter(trader=SimpleNamespace(gateway=gw))
    _seed(a, "lh2703", "short", "5")
    _seed(a, "fu2703", "long", "8")
    assert a.release_stop("lh2703", "long") == 0
    assert a.release_stop("lh2703", "short") == 1
    assert "8" in a._stops


def test_release_stop_no_record_returns_zero():
    gw = SimpleNamespace(cancel=lambda ref: (True, ""))
    a = p.CtpNativeStopAdapter(trader=SimpleNamespace(gateway=gw))
    assert a.release_stop("lh2703", "short") == 0

