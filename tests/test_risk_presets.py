"""风控存档：多份留底、覆盖、应用、删改名。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from src.qt_ui.models.risk_presets import (
    add_preset,
    apply_payload_to_config,
    delete_preset,
    extract_risk_payload,
    get_preset,
    preset_name,
    rename_preset,
    summary_text,
    update_preset,
)


def _sample_cfg() -> dict:
    return {
        "risk": {
            "capital": 41665.0,
            "risk_per_trade_pct": 4.0,
            "margin_usage_pct": 60.0,
            "contracts": {"fu": {"multiplier": 10}},
            "kelly": {"enabled": True, "max_f_pct": 4.0},
            "portfolio": {"mode": "observe", "max_heat_pct": 8.0},
        },
        "trade": {"ctp": {"max_order_volume": 1}},
        "strategy": {"engine": "ema_swing"},
    }


def test_preset_name_includes_risk_and_heat() -> None:
    payload = extract_risk_payload(_sample_cfg())
    name = preset_name(payload, datetime(2026, 12, 8, 15, 49, 0))
    assert "单笔4%" in name
    assert "热度8%" in name
    assert "2026-12-08 15:49:00" in name


def test_add_update_apply_delete(tmp_path: Path) -> None:
    cfg = _sample_cfg()
    entry = add_preset(tmp_path, cfg, datetime(2026, 12, 8, 15, 49, 0), name="激进热度")
    assert entry["name"] == "激进热度"
    assert get_preset(tmp_path, entry["id"])["payload"]["risk"]["risk_per_trade_pct"] == 4.0

    cfg["risk"]["risk_per_trade_pct"] = 5.0
    updated = update_preset(tmp_path, entry["id"], cfg)
    assert updated["name"] == "激进热度"
    assert get_preset(tmp_path, entry["id"])["payload"]["risk"]["risk_per_trade_pct"] == 5.0

    current = {
        "risk": {"capital": 99999.0, "risk_per_trade_pct": 0.5, "contracts": {"lh": {"multiplier": 16}}},
        "trade": {"ctp": {"max_order_volume": 20}},
        "strategy": {"engine": "keep_me"},
    }
    applied = apply_payload_to_config(current, get_preset(tmp_path, entry["id"])["payload"])
    assert applied["strategy"]["engine"] == "keep_me"
    assert applied["risk"]["risk_per_trade_pct"] == 5.0
    # 存档自带 contracts / capital 时用存档的
    assert applied["risk"]["contracts"]["fu"]["multiplier"] == 10
    assert applied["risk"]["capital"] == 41665.0
    assert applied["trade"]["ctp"]["max_order_volume"] == 1

    renamed = rename_preset(tmp_path, entry["id"], "稳健热度")
    assert renamed == "稳健热度"
    assert "激进" not in summary_text(get_preset(tmp_path, entry["id"])["payload"])
    assert "单笔风险：5.0%" in summary_text(get_preset(tmp_path, entry["id"])["payload"])

    removed = delete_preset(tmp_path, entry["id"])
    assert removed == "稳健热度"
    assert get_preset(tmp_path, entry["id"]) is None


def test_apply_fills_missing_contracts_from_current(tmp_path: Path) -> None:
    cfg = _sample_cfg()
    del cfg["risk"]["contracts"]
    del cfg["risk"]["capital"]
    entry = add_preset(tmp_path, cfg)
    current = {"risk": {"capital": 99999.0, "contracts": {"lh": {"multiplier": 16}}}}
    applied = apply_payload_to_config(current, entry["payload"])
    assert applied["risk"]["contracts"]["lh"]["multiplier"] == 16
    assert applied["risk"]["capital"] == 99999.0
