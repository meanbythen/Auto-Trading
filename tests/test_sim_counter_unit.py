"""sim_counter.py 纯函数 + CounterState 不依赖 socket 的方法。"""
from __future__ import annotations

import json

import pytest

from src.trader import sim_counter as sc


# ── 常量 ──

def test_constants():
    assert sc.SERVICE_NAME.startswith("auto-trading-program")
    assert sc.PROTOCOL_VERSION == 1
    assert sc.DEFAULT_HOST == "127.0.0.1"
    assert sc.DEFAULT_PORT == 47653
    assert "immediate" in sc.SCENARIOS
    assert "reject" in sc.SCENARIOS
    assert "0" in sc.TERMINAL_CODES
    assert "5" in sc.TERMINAL_CODES
    assert "rejected" in sc.TERMINAL_CODES


# ── _number / _integer ──

def test_number_happy():
    assert sc._number(3.14) == pytest.approx(3.14)
    assert sc._number("2.5") == 2.5


def test_number_default_on_bad():
    assert sc._number(None, default=7.0) == 7.0
    assert sc._number("abc", default=0.0) == 0.0


def test_integer_happy():
    assert sc._integer(3) == 3
    assert sc._integer("42") == 42
    assert sc._integer(3.7) == 3  # float→int 截断


def test_integer_default_on_bad():
    assert sc._integer(None, default=9) == 9
    assert sc._integer("abc", default=-1) == -1


# ── _symbol / _exchange / _product ──

def test_symbol_trimmed():
    # program_symbol 保留原大小写，只去空白
    assert sc._symbol(" m2701 ") == "m2701"
    assert sc._symbol(" SA2701 ") == "SA2701"


def test_symbol_empty():
    assert sc._symbol("") == ""


def test_exchange_dce():
    assert sc._exchange("m2701") == "DCE"


def test_exchange_shfe():
    assert sc._exchange("cu2601") == "SHFE"


def test_product_extracted():
    assert sc._product("m2701") == "m"
    assert sc._product("IF2612") == "if"


# ── _instrument ──

def test_instrument_default_price():
    inst = sc._instrument("fu2701")
    assert inst["symbol"] == "fu2701"
    assert inst["exchange"] == "SHFE"
    assert inst["product_class"] == "1"
    # fu2701 默认 last=2500
    assert inst["last"] == 2500.0
    assert inst["bid"] == 2499.0
    assert inst["ask"] == 2501.0
    assert inst["upper"] == pytest.approx(2750.0)
    assert inst["lower"] == pytest.approx(2250.0)


def test_instrument_custom_last_price():
    inst = sc._instrument("fu2703", last=3783.94)
    assert inst["last"] == pytest.approx(3783.94)
    assert inst["price_tick"] == 1.0


def test_instrument_index_has_multiplier_300():
    for sym in ("if2612", "ih2612"):
        inst = sc._instrument(sym)
        assert inst["volume_multiple"] == 300
        assert inst["price_tick"] == 0.2


# ── _default_instruments ──

def test_default_instruments_populated():
    table = sc._default_instruments()
    assert isinstance(table, dict)
    assert len(table) >= 7
    for key, inst in table.items():
        assert key  # 非空
        assert "symbol" in inst


# ── _now / _clock ──

def test_now_iso_format():
    s = sc._now()
    assert "T" in s


def test_clock_has_colons():
    s = sc._clock()
    assert ":" in s
    parts = s.split(":")
    assert len(parts) == 3
    assert 0 <= int(parts[0]) < 24


# ── CounterState._load / save_locked ──

def test_state_load_missing_file_is_noop(tmp_path):
    state = sc.CounterState(tmp_path / "not_exist.json")
    assert len(state.instruments) > 0


def test_state_load_bad_json_is_noop(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text("not json", encoding="utf-8")
    state = sc.CounterState(p)
    assert len(state.instruments) > 0


def test_state_load_wrong_service_is_noop(tmp_path):
    p = tmp_path / "other.json"
    p.write_text(json.dumps({"service": "not mine"}), encoding="utf-8")
    state = sc.CounterState(p)
    assert len(state.orders) == 0


def test_state_load_happy_path(tmp_path):
    p = tmp_path / "ok.json"
    p.write_text(json.dumps({
        "service": sc.SERVICE_NAME,
        "orders": {"7": {"k": "v"}},
        "trades": [{"id": 1}],
        "positions": {"fu2701|long": {"today": 2, "yesterday": 0}},
        "events": [],
        "scenario": "working",
        "pre_balance": 500000.0,
    }), encoding="utf-8")
    state = sc.CounterState(p)
    assert "7" in state.orders
    assert state.scenario == "working"
    assert state.pre_balance == 500000.0


def test_state_save_locked_writes_file(tmp_path):
    p = tmp_path / "save.json"
    state = sc.CounterState(p)
    state.orders["9"] = {"x": 1}
    state.save_locked()
    raw = json.loads(p.read_text(encoding="utf-8"))
    assert raw["service"] == sc.SERVICE_NAME
    assert "9" in raw["orders"]


# ── CounterState.account_locked / position_rows_locked ──

def test_account_locked_fresh(tmp_path):
    state = sc.CounterState(tmp_path / "a.json")
    acc = state.account_locked()
    assert acc["balance"] == pytest.approx(1_000_000.0)
    assert acc["available"] == pytest.approx(1_000_000.0)
    assert acc["commission"] == 0.0
    assert acc["margin"] == 0.0


def test_position_rows_locked_empty(tmp_path):
    state = sc.CounterState(tmp_path / "p.json")
    assert state.position_rows_locked() == []


def test_max_order_ref_empty_is_zero(tmp_path):
    state = sc.CounterState(tmp_path / "m.json")
    assert state.max_order_ref() == "0"


def test_max_order_ref_skips_non_numbers(tmp_path):
    state = sc.CounterState(tmp_path / "m.json")
    state.orders["7"] = {}
    state.orders["abc"] = {}
    state.orders["42"] = {}
    assert state.max_order_ref() == "42"


# ── CounterState.set_scenario ──

def test_set_scenario_happy(tmp_path):
    state = sc.CounterState(tmp_path / "s.json")
    out = state.set_scenario("working")
    assert out["scenario"] == "working"
    assert out["label"] == sc.SCENARIO_LABELS["working"]


def test_set_scenario_unknown_raises(tmp_path):
    state = sc.CounterState(tmp_path / "s.json")
    with pytest.raises(ValueError, match="未知场景"):
        state.set_scenario("bogus")


# ── CounterState.record_locked ──

def test_record_locked_appends_event(tmp_path):
    state = sc.CounterState(tmp_path / "r.json")
    state.record_locked("insert", "订单已接收", symbol="fu2701")
    assert len(state.events) == 1
    assert state.events[0]["kind"] == "insert"
    assert state.events[0]["data"]["symbol"] == "fu2701"


# ── CounterState.snapshot ──

def test_snapshot_contains_core(tmp_path):
    state = sc.CounterState(tmp_path / "sn.json")
    snap = state.snapshot(host="127.0.0.1", port=47653, sessions=2)
    assert snap["service"] == sc.SERVICE_NAME
    assert snap["protocol"] == sc.PROTOCOL_VERSION
    assert snap["running"] is True
    assert snap["host"] == "127.0.0.1"
    assert snap["port"] == 47653
    assert snap["connections"] == 2
    assert snap["scenario_label"] == sc.SCENARIO_LABELS[state.scenario]
    assert "account" in snap
    assert "instruments" in snap


def test_scenario_label_dict():
    assert sc.SCENARIO_LABELS["immediate"] == "立即全部成交"
    assert sc.SCENARIO_LABELS["reject"] == "柜台拒单"


# ── CounterState._order_row ──

def test_order_row_basic(tmp_path):
    state = sc.CounterState(tmp_path / "or.json")
    row = state._order_row({
        "order_ref": "7",
        "symbol": "fu2701",
        "direction": "0",
        "offset": "0",
        "volume": 5,
        "price": 2500,
    }, session_id=1)
    assert row["order_ref"] == "7"
    assert row["symbol"] == "fu2701"
    assert row["status_code"] == "3"  # 已报
    # order_sys_id 是 rjust(12) 左填充空格，去掉空格后是数字
    assert row["order_sys_id"].strip().isdigit()


def test_order_row_missing_ref_raises(tmp_path):
    state = sc.CounterState(tmp_path / "or.json")
    with pytest.raises(ValueError, match="缺少 order_ref"):
        state._order_row({"symbol": "fu2701"}, 1)


def test_order_row_dup_ref_raises(tmp_path):
    state = sc.CounterState(tmp_path / "or.json")
    # _order_row 本身不往 self.orders 放；靠 insert 触发 dup 检测
    state.insert({"order_ref": "7", "symbol": "fu2701", "direction": "0",
                  "offset": "0", "volume": 1, "price": 2500}, 1)
    # 第二次 insert 同 ref 会抛
    with pytest.raises(ValueError, match="已存在"):
        state.insert({"order_ref": "7", "symbol": "fu2701", "direction": "0",
                      "offset": "0", "volume": 1, "price": 2500}, 1)


# ── CounterState._validate_order_locked ──

def test_validate_missing_contract(tmp_path):
    state = sc.CounterState(tmp_path / "v.json")
    order = state._order_row({
        "order_ref": "1", "symbol": "xxx0001", "direction": "0", "offset": "0",
        "volume": 1, "price": 3000,
    }, 1)
    err = state._validate_order_locked(order)
    assert "找不到合约" in err


def test_validate_bad_direction(tmp_path):
    state = sc.CounterState(tmp_path / "v.json")
    order = state._order_row({
        "order_ref": "2", "symbol": "fu2701", "direction": "9", "offset": "0",
        "volume": 1, "price": 3000,
    }, 1)
    assert "非法买卖方向" in state._validate_order_locked(order)


def test_validate_bad_offset(tmp_path):
    state = sc.CounterState(tmp_path / "v.json")
    order = state._order_row({
        "order_ref": "3", "symbol": "fu2701", "direction": "0", "offset": "99",
        "volume": 1, "price": 3000,
    }, 1)
    assert "非法开平" in state._validate_order_locked(order)


def test_validate_zero_volume(tmp_path):
    state = sc.CounterState(tmp_path / "v.json")
    order = state._order_row({
        "order_ref": "4", "symbol": "fu2701", "direction": "0", "offset": "0",
        "volume": 0, "price": 3000,
    }, 1)
    assert "手数必须大于" in state._validate_order_locked(order)


def test_validate_zero_price(tmp_path):
    state = sc.CounterState(tmp_path / "v.json")
    order = state._order_row({
        "order_ref": "5", "symbol": "fu2701", "direction": "0", "offset": "0",
        "volume": 1, "price": 0,
    }, 1)
    assert "价格必须大于" in state._validate_order_locked(order)


def test_validate_price_out_of_band(tmp_path):
    state = sc.CounterState(tmp_path / "v.json")
    order = state._order_row({
        "order_ref": "6", "symbol": "fu2701", "direction": "0", "offset": "0",
        "volume": 1, "price": 100000,  # 远超 upper
    }, 1)
    assert "涨跌停" in state._validate_order_locked(order)


def test_validate_open_ok(tmp_path):
    state = sc.CounterState(tmp_path / "v.json")
    order = state._order_row({
        "order_ref": "7", "symbol": "fu2701", "direction": "0", "offset": "0",
        "volume": 2, "price": 2500,
    }, 1)
    assert state._validate_order_locked(order) == ""


def test_validate_close_no_position(tmp_path):
    state = sc.CounterState(tmp_path / "v.json")
    # 空仓直接平今
    order = state._order_row({
        "order_ref": "8", "symbol": "fu2701", "direction": "1", "offset": "3",
        "volume": 1, "price": 2500,
    }, 1)
    assert "没有持仓" in state._validate_order_locked(order)


def test_validate_close_today_insufficient(tmp_path):
    state = sc.CounterState(tmp_path / "v.json")
    state.positions["fu2701|long"] = {"today": 1, "yesterday": 0}
    order = state._order_row({
        "order_ref": "9", "symbol": "fu2701", "direction": "1", "offset": "3",  # 平今
        "volume": 5, "price": 2500,
    }, 1)
    assert "平今持仓不足" in state._validate_order_locked(order)


def test_validate_close_yesterday_insufficient(tmp_path):
    state = sc.CounterState(tmp_path / "v.json")
    state.positions["fu2701|long"] = {"today": 0, "yesterday": 1}
    order = state._order_row({
        "order_ref": "10", "symbol": "fu2701", "direction": "1", "offset": "4",  # 平昨
        "volume": 5, "price": 2500,
    }, 1)
    assert "平昨持仓不足" in state._validate_order_locked(order)


def test_validate_close_enough(tmp_path):
    state = sc.CounterState(tmp_path / "v.json")
    state.positions["fu2701|long"] = {"today": 2, "yesterday": 3}
    order = state._order_row({
        "order_ref": "11", "symbol": "fu2701", "direction": "1", "offset": "1",
        "volume": 4, "price": 2500,
    }, 1)
    assert state._validate_order_locked(order) == ""


# ── CounterState.insert（immediate 场景） ──

def test_insert_immediate_full_fill(tmp_path):
    state = sc.CounterState(tmp_path / "ins.json")
    events, disc = state.insert({
        "order_ref": "7", "symbol": "fu2701", "direction": "0", "offset": "0",
        "volume": 5, "price": 2500,
    }, session_id=1)
    assert disc is False
    event_types = [e[0] for e in events]
    assert "order_status" in event_types
    assert "trade" in event_types
    assert state.orders["7"]["status_code"] == "0"  # 全部成交
    assert state.orders["7"]["filled"] == 5
    assert len(state.trades) == 1
    assert state.positions["fu2701|long"]["today"] == 5


def test_insert_reject_scenario(tmp_path):
    state = sc.CounterState(tmp_path / "ins.json")
    state.set_scenario("reject")
    events, disc = state.insert({
        "order_ref": "8", "symbol": "fu2701", "direction": "0", "offset": "0",
        "volume": 2, "price": 2500,
    }, session_id=1)
    assert disc is False
    event_types = [e[0] for e in events]
    assert event_types == ["reject"]
    assert state.orders["8"]["status_code"] == "rejected"


def test_insert_partial_scenario(tmp_path):
    state = sc.CounterState(tmp_path / "ins.json")
    state.set_scenario("partial")
    events, _ = state.insert({
        "order_ref": "9", "symbol": "fu2701", "direction": "0", "offset": "0",
        "volume": 5, "price": 2500,
    }, session_id=1)
    # 5 手 partial → 2 手成交
    assert state.orders["9"]["filled"] == 2
    assert state.orders["9"]["status_code"] == "1"  # 部分成交
    assert len(state.trades) == 1


def test_insert_silent_no_events(tmp_path):
    state = sc.CounterState(tmp_path / "ins.json")
    state.set_scenario("silent")
    events, _ = state.insert({
        "order_ref": "10", "symbol": "fu2701", "direction": "0", "offset": "0",
        "volume": 3, "price": 2500,
    }, session_id=1)
    assert events == []
    assert state.orders["10"]["status_code"] == "3"  # 已报（挂单）


def test_insert_disconnect_returns_true(tmp_path):
    state = sc.CounterState(tmp_path / "ins.json")
    state.set_scenario("disconnect")
    # disconnect 场景下 events 被清空，但 scenario=="disconnect" → disc=True
    events, disc = state.insert({
        "order_ref": "11", "symbol": "fu2701", "direction": "0", "offset": "0",
        "volume": 3, "price": 2500,
    }, session_id=1)
    assert disc is True


def test_insert_validation_error_events(tmp_path):
    state = sc.CounterState(tmp_path / "ins.json")
    events, _ = state.insert({
        "order_ref": "12", "symbol": "xxx0001",  # 无此合约
        "direction": "0", "offset": "0",
        "volume": 1, "price": 3000,
    }, session_id=1)
    event_types = [e[0] for e in events]
    assert event_types == ["reject"]
    assert state.orders["12"]["status_code"] == "rejected"


# ── CounterState.cancel ──

def test_cancel_missing_order(tmp_path):
    state = sc.CounterState(tmp_path / "c.json")
    events = state.cancel("999")
    assert len(events) == 1
    assert events[0][0] == "cancel_error"


def test_cancel_already_filled(tmp_path):
    state = sc.CounterState(tmp_path / "c.json")
    state.set_scenario("immediate")
    state.insert({
        "order_ref": "1", "symbol": "fu2701", "direction": "0", "offset": "0",
        "volume": 2, "price": 2500,
    }, session_id=1)
    events = state.cancel("1")
    assert events[0][0] == "cancel_error"
    assert "已完结" in events[0][1]["message"]


def test_cancel_working_order(tmp_path):
    state = sc.CounterState(tmp_path / "c.json")
    state.set_scenario("silent")
    state.insert({
        "order_ref": "2", "symbol": "fu2701", "direction": "0", "offset": "0",
        "volume": 2, "price": 2500,
    }, session_id=1)
    # silent 场景下 status_code="3"（已报），filled=0，能撤
    events = state.cancel("2")
    assert events[0][0] == "order_status"
    assert state.orders["2"]["status_code"] == "5"  # 已撤
    assert state.orders["2"]["message"] == "已撤单"


# ── CounterState._apply_position_locked ──

def test_apply_position_open_long(tmp_path):
    state = sc.CounterState(tmp_path / "ap.json")
    order = state._order_row({
        "order_ref": "1", "symbol": "fu2701", "direction": "0", "offset": "0",
        "volume": 3, "price": 2500,
    }, session_id=1)
    profit = state._apply_position_locked(order, 3)
    assert profit == 0.0
    assert state.positions["fu2701|long"]["today"] == 3
    assert state.positions["fu2701|long"]["open_cost"] == pytest.approx(2500 * 10 * 3)


def test_apply_position_open_short(tmp_path):
    state = sc.CounterState(tmp_path / "ap.json")
    order = state._order_row({
        "order_ref": "2", "symbol": "fu2701", "direction": "1", "offset": "0",
        "volume": 2, "price": 2505,
    }, session_id=1)
    state._apply_position_locked(order, 2)
    assert state.positions["fu2701|short"]["today"] == 2


def test_apply_position_close_long_profit(tmp_path):
    state = sc.CounterState(tmp_path / "ap.json")
    # 先开多 2 手 @ 2500
    order_open = state._order_row({
        "order_ref": "3", "symbol": "fu2701", "direction": "0", "offset": "0",
        "volume": 2, "price": 2500,
    }, session_id=1)
    state._apply_position_locked(order_open, 2)
    # 平多 2 手 @ 2510（赚 10 * 10 * 2 = 200）
    order_close = state._order_row({
        "order_ref": "4", "symbol": "fu2701", "direction": "1", "offset": "1",
        "volume": 2, "price": 2510,
    }, session_id=1)
    profit = state._apply_position_locked(order_close, 2)
    assert profit == pytest.approx((2510 - 2500) * 10 * 2)  # +200
    assert state.close_profit == pytest.approx(profit)
    assert state.positions["fu2701|long"]["today"] == 0  # 平完


def test_apply_position_close_today_only(tmp_path):
    state = sc.CounterState(tmp_path / "ap.json")
    state.positions["fu2701|long"] = {"today": 3, "yesterday": 2, "open_cost": 100000, "margin": 12000}
    order = state._order_row({
        "order_ref": "5", "symbol": "fu2701", "direction": "1", "offset": "3",  # 平今
        "volume": 2, "price": 2500,
    }, session_id=1)
    state._apply_position_locked(order, 2)
    assert state.positions["fu2701|long"]["today"] == 1  # 平了 2
    assert state.positions["fu2701|long"]["yesterday"] == 2  # 昨仓不动
