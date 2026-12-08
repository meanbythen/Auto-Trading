"""RiskLimitsView / SizingPolicy 端口单测。"""

from __future__ import annotations

from src.risk.limits_view import RiskLimitsView
from src.risk.sizing_policy import SizingPolicy
from src.risk.sizing import PositionSizer


def test_limits_view_prefers_leg_default() -> None:
    cfg = {
        "risk": {
            "leg": {
                "default": {
                    "max_daily_loss": 3000.0,
                    "min_order_interval_sec": 90,
                    "max_orders_per_day": 4,
                }
            }
        }
    }
    view = RiskLimitsView.from_cfg(cfg)
    assert view.max_daily_loss == 3000.0
    assert view.min_order_interval_sec == 90
    assert view.max_orders_per_day == 4


def test_limits_view_apply_dual_writes() -> None:
    cfg: dict = {"risk": {}}
    RiskLimitsView.from_values(
        max_daily_loss=1600.0,
        min_order_interval_sec=60,
        max_orders_per_day=10,
    ).apply_to(cfg)
    risk = cfg["risk"]
    assert risk["max_daily_loss"] == 1600.0
    assert risk["leg"]["default"]["max_daily_loss"] == 1600.0
    assert risk["leg"]["default"]["max_orders_per_day"] == 10


def test_sizing_policy_global_only() -> None:
    cfg = {
        "risk": {
            "sizing_mode": "risk_pct",
            "risk_per_trade_pct": 20.0,
            "capital": 40000.0,
            "margin_usage_pct": 80.0,
        },
        "trade": {"volume": 2},
    }
    p = SizingPolicy.from_cfg(cfg)
    assert p.sizing_mode == "risk_pct"
    assert p.risk_per_trade_pct == 20.0
    assert p.fixed_volume == 2
    assert not p.from_leg_override


def test_sizing_policy_leg_fixed_override() -> None:
    cfg = {
        "risk": {"sizing_mode": "risk_pct", "risk_per_trade_pct": 20.0, "capital": 40000},
        "trade": {"volume": 5},
    }
    leg = {
        "modules": {
            "risk": {"sizing_mode": "fixed", "fixed_volume": 1, "risk_per_trade_pct": 1.0}
        }
    }
    p = SizingPolicy.from_cfg(cfg, leg=leg)
    assert p.from_leg_override
    assert p.sizing_mode == "fixed"
    assert p.fixed_volume == 1
    assert p.risk_per_trade_pct == 1.0


def test_position_sizer_uses_policy() -> None:
    cfg = {
        "risk": {
            "sizing_mode": "fixed",
            "risk_per_trade_pct": 1.0,
            "capital": 100000,
            "contracts": {"fu": {"multiplier": 10}},
        },
        "trade": {"volume": 3},
    }
    sizer = PositionSizer(cfg)
    assert sizer.mode == "fixed"
    assert sizer.fixed_volume == 3
