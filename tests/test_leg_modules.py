"""腿级可选模块：risk/stop/flatten 的覆盖与白名单。"""

from __future__ import annotations

from src.qt_ui.models.config_model import build_cfg
from src.strategy.leg_config import (
    cfg_for_leg,
    normalize_strategy_legs,
    parse_legs,
    prune_leg_modules,
)


def _cfg(modules: dict | None = None) -> dict:
    return {
        "data": {"source": "akshare"},
        "schedule": {"scan_interval_sec": 30, "trading_sessions": [["09:00", "15:00"]]},
        "trade": {"symbol": "fu2701", "volume": 1},
        "risk": {
            "capital": 100_000,
            "max_daily_loss": 5_000,
            "sizing_mode": "risk_pct",
            "contracts": {"fu": {"margin": 3000}},
        },
        "strategy": {
            "engine": "daily_body",
            "timeframe": "5",
            "trail_timeframe": "5",
            "symbols": ["fu2701"],
            "stop_mode": "touch",
            "generic_stop": {"kind": "off"},
            "flatten_times": ["14:55"],
            "flatten_at_close": True,
            "legs": [
                {
                    "symbol": "fu2701",
                    "engine": "ema_swing",
                    "timeframe": "15",
                    "trail_timeframe": "15",
                    "params": {},
                    "modules": modules or {},
                }
            ],
        },
    }


def test_prune_modules_drops_unknown_and_empty() -> None:
    cleaned = prune_leg_modules(
        {
            "risk": {"sizing_mode": "fixed", "fixed_volume": 2, "capital": 999, "unknown": 1},
            "stop": {"stop_mode": "close", "generic_stop": {"kind": "sar", "junk": 1}},
            "flatten": {"flatten_times": ["22:50"], "junk": 1},
            "other": {"x": 1},
        }
    )
    assert cleaned == {
        "risk": {"sizing_mode": "fixed", "fixed_volume": 2},
        "stop": {"stop_mode": "close", "generic_stop": {"kind": "sar"}},
        "flatten": {"flatten_times": ["22:50"]},
    }
    assert prune_leg_modules({}) == {}


def test_cfg_for_leg_risk_never_overrides_account_fields() -> None:
    cfg = _cfg(
        {
            "risk": {
                "sizing_mode": "fixed",
                "fixed_volume": 3,
                "risk_per_trade_pct": 1.2,
                "capital": 1,
                "max_daily_loss": 1,
                "contracts": {"fu": {"margin": 1}},
            }
        }
    )
    out = cfg_for_leg(cfg, parse_legs(cfg)[0])
    assert out["trade"]["volume"] == 3
    assert out["risk"]["sizing_mode"] == "fixed"
    assert out["risk"]["risk_per_trade_pct"] == 1.2
    # 组合级字段不能被腿覆盖。
    assert out["risk"]["capital"] == 100_000
    assert out["risk"]["max_daily_loss"] == 5_000
    assert out["risk"]["contracts"]["fu"]["margin"] == 3000


def test_cfg_for_leg_fixed_volume_only_applies_in_fixed_mode() -> None:
    cfg = _cfg({"risk": {"sizing_mode": "risk_pct", "fixed_volume": 9}})
    out = cfg_for_leg(cfg, parse_legs(cfg)[0])
    assert out["trade"]["volume"] == 1  # 非固定模式不拿 fixed_volume 改手数


def test_cfg_for_leg_overlays_stop_and_flatten() -> None:
    cfg = _cfg(
        {
            "stop": {"stop_mode": "close", "generic_stop": {"kind": "sar", "lookback": 30}},
            "flatten": {"flatten_times": ["22:50", "14:55"], "flatten_at_close": False},
        }
    )
    out = cfg_for_leg(cfg, parse_legs(cfg)[0])
    st = out["strategy"]
    assert st["stop_mode"] == "close"
    assert st["generic_stop"] == {"kind": "sar", "lookback": 30}
    assert st["flatten_times"] == ["22:50", "14:55"]
    assert st["flatten_at_close"] is False
    # 品种表优先，腿级清仓时刻必须同步写进去。
    assert out["risk"]["contracts"]["fu"]["flatten_times"] == ["22:50", "14:55"]
    assert out["risk"]["contracts"]["fu"]["margin"] == 3000


def test_cfg_for_leg_without_modules_keeps_global() -> None:
    cfg = _cfg({})
    out = cfg_for_leg(cfg, parse_legs(cfg)[0])
    assert out["trade"]["volume"] == 1
    assert out["strategy"]["stop_mode"] == "touch"
    assert out["strategy"]["generic_stop"] == {"kind": "off"}
    assert out["strategy"]["flatten_times"] == ["14:55"]
    assert out["strategy"]["flatten_at_close"] is True


def test_normalize_keeps_modules_and_parse_round_trips() -> None:
    cfg = _cfg({"stop": {"stop_mode": "close"}})
    normalize_strategy_legs(cfg)
    leg = parse_legs(cfg)[0]
    assert leg["modules"] == {"stop": {"stop_mode": "close"}}
    assert cfg["strategy"]["legs"][0]["modules"] == {"stop": {"stop_mode": "close"}}


def test_build_cfg_applies_combo_and_legs() -> None:
    base = _cfg({})
    combo = {
        "source": "tq",
        "scan_interval": 45,
        "capital": 200_000,
        "max_daily_loss": 8_000,
        "sessions": "09:00-11:30, 13:30-15:00",
        "allow_live": True,
        "stop_mode": "close",
        "generic_stop_kind": "chandelier",
        "generic_lookback": 25,
        "generic_atr_period": 20,
        "generic_atr_mult": 3.0,
        "generic_sar_step": 0.02,
        "flatten_times": "14:50, 22:50",
        "flatten_at_close": True,
    }
    legs = [
        {
            "symbol": "lh2701",
            "engine": "ema_swing",
            "timeframe": "30",
            "trail_timeframe": "30",
            "params": {"ema_swing": {"stop_atr_mult": 3.0}},
            "modules": {"risk": {"sizing_mode": "risk_pct", "risk_per_trade_pct": 0.8}},
        }
    ]
    out = build_cfg(base, combo, legs)
    assert out["data"]["source"] == "tq"
    assert out["schedule"]["scan_interval_sec"] == 45
    assert out["schedule"]["trading_sessions"] == [["09:00", "11:30"], ["13:30", "15:00"]]
    assert out["risk"]["capital"] == 200_000
    assert out["risk"]["max_daily_loss"] == 8_000
    assert out["live"]["multi_symbol"]["allow_live"] is True
    assert out["strategy"]["stop_mode"] == "close"
    assert out["strategy"]["generic_stop"]["lookback"] == 25
    assert out["strategy"]["flatten_times"] == ["14:50", "22:50"]
    # 腿写回 + 派生。
    assert out["strategy"]["legs"][0]["symbol"] == "lh2701"
    assert out["strategy"]["symbols"] == ["lh2701"]
    assert out["trade"]["symbol"] == "lh2701"
    assert out["live"]["multi_symbol"]["enabled"] is False
