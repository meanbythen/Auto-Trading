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
    inst = sc._instrument("m2701")
    assert inst["symbol"] == "m2701"
    assert inst["exchange"] == "DCE"
    assert inst["product_class"] == "1"
    assert inst["last"] == 3000.0
    assert inst["bid"] == 2999.0
    assert inst["ask"] == 3001.0
    assert inst["upper"] == pytest.approx(3300.0)
    assert inst["lower"] == pytest.approx(2700.0)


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
        "positions": {"m2701|long": {"today": 2, "yesterday": 0}},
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
    state.record_locked("insert", "订单已接收", symbol="m2701")
    assert len(state.events) == 1
    assert state.events[0]["kind"] == "insert"
    assert state.events[0]["data"]["symbol"] == "m2701"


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
