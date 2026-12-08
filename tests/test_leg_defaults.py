"""腿级默认日亏/间隔：优先 leg.default，兼容根键。"""

from __future__ import annotations

from src.risk.guardian import RiskGuardian
from src.risk.leg_defaults import resolve_leg_limit, write_leg_and_root


def test_resolve_prefers_leg_default_over_missing_root() -> None:
    risk = {"leg": {"default": {"max_daily_loss": 3000.0, "min_order_interval_sec": 90}}}
    assert float(resolve_leg_limit(risk, "max_daily_loss", fallback=0)) == 3000.0
    assert int(resolve_leg_limit(risk, "min_order_interval_sec", fallback=0)) == 90


def test_resolve_falls_back_to_root() -> None:
    risk = {"max_daily_loss": 1200.0}
    assert float(resolve_leg_limit(risk, "max_daily_loss", fallback=0)) == 1200.0


def test_guardian_reads_leg_default() -> None:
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
    g = RiskGuardian.from_config(cfg)
    assert g.max_daily_loss == 3000.0
    assert g.min_order_interval_sec == 90
    assert g.max_orders_per_day == 4


def test_write_leg_and_root_keeps_both() -> None:
    risk: dict = {}
    write_leg_and_root(
        risk,
        max_daily_loss=3000.0,
        min_order_interval_sec=90,
        max_orders_per_day=4,
    )
    assert risk["max_daily_loss"] == 3000.0
    assert risk["leg"]["default"]["max_daily_loss"] == 3000.0


def test_global_risk_reads_leg_default_and_root_fallback() -> None:
    from src.risk.global_manager import GlobalRiskConfig

    only_leg = GlobalRiskConfig.from_dict(
        {"risk": {"leg": {"default": {"max_daily_loss": 3000.0, "max_orders_per_day": 4}}}}
    )
    assert only_leg.default_leg_policy.max_daily_loss == 3000.0
    assert only_leg.default_leg_policy.max_orders_per_day == 4

    only_root = GlobalRiskConfig.from_dict(
        {"risk": {"max_daily_loss": 1200.0, "min_order_interval_sec": 45}}
    )
    assert only_root.default_leg_policy.max_daily_loss == 1200.0
    assert only_root.default_leg_policy.min_order_interval_sec == 45


def test_reload_policies_keeps_state() -> None:
    from src.risk.global_manager import GlobalRiskManager
    from src.risk.leg_risk import LegRiskState

    mgr = GlobalRiskManager.from_config(
        {"risk": {"leg": {"default": {"max_daily_loss": 1000.0}}}}
    )
    mgr.register_leg("lh")
    _policy, state = mgr._legs["lh"]
    state.daily_pnl = -200.0
    mgr.reload_policies({"risk": {"leg": {"default": {"max_daily_loss": 3000.0}}}})
    new_policy, new_state = mgr._legs["lh"]
    assert new_policy.max_daily_loss == 3000.0
    assert new_state.daily_pnl == -200.0
    assert isinstance(new_state, LegRiskState)
