"""起步预设：合并后热度与腿限额齐全，且不抹掉 contracts。"""

from __future__ import annotations

from src.risk.starter_presets import (
    dual_leg_commodity_preset,
    merge_risk_preset,
    simple_live_preset,
)


def test_simple_live_turns_off_advanced_gates() -> None:
    patch = simple_live_preset()
    assert patch["kelly"]["enabled"] is False
    assert patch["portfolio"]["mode"] == "off"
    assert float(patch["portfolio"]["max_heat_pct"]) == 0.0
    assert float(patch["leg"]["default"]["max_daily_loss"]) == 3000.0
    assert int(patch["leg"]["default"]["cool_down_after_consecutive_losses"]) == 0
    assert patch["dynamic"]["enabled"] is False
    merged = merge_risk_preset(
        {"dynamic": {"enabled": True, "dd_half_pct": 5.0}, "capital": 1.0},
        patch,
    )
    assert merged["capital"] == 1.0
    assert merged["dynamic"]["enabled"] is False
    assert float(merged["dynamic"]["dd_half_pct"]) == 5.0


def test_dual_leg_preset_has_heat_observe() -> None:
    patch = dual_leg_commodity_preset()
    port = patch["portfolio"]
    assert port["mode"] == "observe"
    assert float(port["max_heat_pct"]) == 8.0
    assert float(patch["risk_per_trade_pct"]) == 4.0
    assert float(patch["kelly"]["max_f_pct"]) == 4.0
    assert float(patch["leg"]["default"]["max_daily_loss"]) == 1600.0
    assert float(patch["symbol"]["max_net_exposure_per_symbol"]) == 1.0


def test_merge_keeps_contracts_and_applies_heat() -> None:
    existing = {
        "capital": 42000.0,
        "contracts": {"fu": {"multiplier": 10}},
        "portfolio": {"max_var_95_pct": 9.0, "corr_threshold": 0.9},
        "leg": {"default": {"max_daily_loss": 99.0}, "legs_by_name": {"a": {}}},
    }
    merged = merge_risk_preset(existing, dual_leg_commodity_preset())
    assert merged["capital"] == 42000.0
    assert merged["contracts"]["fu"]["multiplier"] == 10
    assert merged["leg"]["legs_by_name"]["a"] == {}
    assert float(merged["leg"]["default"]["max_daily_loss"]) == 1600.0
    assert float(merged["portfolio"]["max_heat_pct"]) == 8.0
    assert merged["portfolio"]["mode"] == "observe"
    # 预设把 L3 VaR 关掉；旧 corr 仍留在字典里由界面 pop
    assert float(merged["portfolio"]["max_var_95_pct"]) == 0.0
