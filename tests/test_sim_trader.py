"""SimTrader 纯模拟成交器。测所有 Trivial 方法 + place_order 核心路径。"""
from __future__ import annotations

import json

from src.trader.base import OrderRequest
from src.trader.sim_trader import SimTrader


def test_connect_returns_ready(tmp_path):
    t = SimTrader(tmp_path)
    ok, msg = t.connect()
    assert ok is True
    assert "sim" in msg.lower() or "就绪" in msg


def test_shutdown_is_noop(tmp_path):
    t = SimTrader(tmp_path)
    t.shutdown()  # 不抛


def test_set_fill_handler(tmp_path):
    t = SimTrader(tmp_path)
    called = []
    t.set_fill_handler(lambda payload: called.append(payload))
    # place_order 应该触发 fill handler
    req = OrderRequest(symbol="m2701", side="buy_open", volume=2, price=3280.0)
    t.place_order(req)
    assert len(called) == 1
    assert called[0]["symbol"] == "m2701"


def test_cancel_ref_always_ok(tmp_path):
    t = SimTrader(tmp_path)
    r = t.cancel_ref("7")
    assert r.ok is True
    assert "无需撤单" in r.message


def test_cancel_all_working_always_ok(tmp_path):
    t = SimTrader(tmp_path)
    r = t.cancel_all_working()
    assert r.ok is True
    assert "全部" in r.message

    r2 = t.cancel_all_working("m2701")
    assert r2.ok is True
    assert "m2701" in r2.message


def test_cancel_latest_always_ok(tmp_path):
    t = SimTrader(tmp_path)
    r = t.cancel_latest()
    assert r.ok is True
    assert "无需撤单" in r.message


def test_fetch_account_snapshot_returns_sim_count(tmp_path):
    t = SimTrader(tmp_path)
    ok, payload = t.fetch_account_snapshot()
    assert ok is True
    data = json.loads(payload)
    assert data["sim_orders"] == 0

    req = OrderRequest(symbol="m2701", side="buy_open", volume=2, price=3280.0)
    t.place_order(req)
    ok2, payload2 = t.fetch_account_snapshot()
    assert json.loads(payload2)["sim_orders"] == 1


def test_fetch_contracts_always_empty(tmp_path):
    t = SimTrader(tmp_path)
    ok, payload = t.fetch_contracts("anything")
    assert ok is True
    assert json.loads(payload) == []


def test_fetch_contract_costs(tmp_path):
    t = SimTrader(tmp_path)
    ok, info = t.fetch_contract_costs("m2701")
    assert ok is True
    assert info["symbol"] == "m2701"
    assert info["margin_rate"] == 0.10
    assert info["multiplier"] == 10.0


def test_fetch_working_orders_always_empty(tmp_path):
    t = SimTrader(tmp_path)
    req = OrderRequest(symbol="m2701", side="buy_open", volume=2, price=3280.0)
    t.place_order(req)
    ok, payload = t.fetch_working_orders()
    assert ok is True
    assert json.loads(payload) == []  # sim 立即成交，无挂单


def test_fetch_trades_returns_all_orders(tmp_path):
    t = SimTrader(tmp_path)
    req = OrderRequest(symbol="m2701", side="buy_open", volume=2, price=3280.0)
    t.place_order(req)
    ok, payload = t.fetch_trades()
    trades = json.loads(payload)
    assert ok is True
    assert len(trades) == 1
    assert trades[0]["symbol"] == "m2701"


def test_has_working_order_always_false(tmp_path):
    t = SimTrader(tmp_path)
    assert t.has_working_order() is False
    assert t.has_working_order("m2701") is False


def test_blocks_new_opens_always_false(tmp_path):
    t = SimTrader(tmp_path)
    assert t.blocks_new_opens() is False


def test_reconcile_always_ok(tmp_path):
    t = SimTrader(tmp_path)
    ok, msg = t.reconcile()
    assert ok is True
    assert "无需" in msg


def test_capabilities_is_sim(tmp_path):
    t = SimTrader(tmp_path)
    cap = t.capabilities
    assert cap is not None
    # sim 通道应当支持模拟成交
    assert hasattr(cap, "orders_via_broker")


def test_place_order_persists_to_jsonl(tmp_path):
    t = SimTrader(tmp_path)
    req = OrderRequest(symbol="m2701", side="buy_open", volume=3, price=3280.0, trace_id="t1")
    r = t.place_order(req)
    assert r.ok is True
    assert "SIM-" in r.order_id
    # 文件存在
    content = (tmp_path / "sim_orders.jsonl").read_text(encoding="utf-8")
    assert "m2701" in content
    assert "SIM-" in content
