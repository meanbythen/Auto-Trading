"""Trader 工厂：create_trader 边角分支。"""
from __future__ import annotations

import pytest

from src.trader.factory import create_trader, list_executors


def test_list_executors_contains_big_three():
    names = list_executors()
    assert "sim" in names
    assert "gui" in names
    assert "ctp" in names


def test_create_trader_defaults_to_sim_when_executor_empty_and_not_live(tmp_path):
    """factory.py L68：executor 空 + 非实盘 → fallback 到 DEFAULT_EXECUTOR。"""
    cfg = {"trade": {}, "dry_run": True, "_project_root": str(tmp_path)}
    trader = create_trader(cfg)
    assert type(trader).__name__ == "SimTrader"


def test_create_trader_missing_trade_also_fallback(tmp_path):
    """trade 字段完全缺省时也是 dry_run 模式，落到 sim。"""
    cfg = {"dry_run": True, "_project_root": str(tmp_path)}
    trader = create_trader(cfg)
    assert type(trader).__name__ == "SimTrader"


def test_create_trader_bad_executor_fallback_when_not_live(tmp_path):
    """通道名写错时非实盘不崩，回退 sim。"""
    cfg = {"trade": {"executor": "bogus"}, "dry_run": True, "_project_root": str(tmp_path)}
    trader = create_trader(cfg)
    assert type(trader).__name__ == "SimTrader"


def test_create_trader_bad_executor_raises_when_live(tmp_path):
    """实盘下通道名写错宁可崩也不静默换成 sim。"""
    cfg = {"trade": {"executor": "bogus"}, "dry_run": False}
    with pytest.raises(ValueError, match="未知 trade.executor"):
        create_trader(cfg)


def test_create_trader_empty_executor_raises_when_live(tmp_path):
    """实盘下 executor 空也拒绝。"""
    cfg = {"trade": {}, "dry_run": False}
    with pytest.raises(ValueError, match="未填写"):
        create_trader(cfg)
