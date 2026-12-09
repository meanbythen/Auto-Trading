"""策略腿配置：白名单快照、模板合并、单腿 cfg 与旧配置迁移。"""

from __future__ import annotations

import copy

from src.strategy.leg_config import (
    LEG_PARAMS_VERSION,
    cfg_for_leg,
    derive_from_legs,
    effective_strategy,
    legs_for_symbol,
    legs_param_sections,
    normalize_strategy_legs,
    parse_legs,
    prune_leg_params,
    snapshot_leg_params,
)
from src.strategy.params import ENGINE_SECTION_DEFAULTS


def test_param_sections_cover_engine_defaults() -> None:
    allowed = legs_param_sections()
    assert set(ENGINE_SECTION_DEFAULTS).issubset(allowed)
    assert "rule_dsl" in allowed
    # 全局字段不能混进腿参数。
    for name in ("engine", "timeframe", "symbols", "legs", "generic_stop", "stop_mode"):
        assert name not in allowed


def test_snapshot_keeps_only_whitelisted_sections() -> None:
    strategy = {
        "engine": "ema_swing",
        "timeframe": "15",
        "daily_body": {"eth_minutes": 20},
        "ema_swing": {"stop_atr_mult": 2.5},
        "unknown_section": {"x": 1},
        "macd": {"period": 9},  # 已删引擎
        "symbols": ["fu2701"],
    }
    snap = snapshot_leg_params(strategy)
    assert set(snap) == {"daily_body", "ema_swing"}
    assert snap["ema_swing"]["stop_atr_mult"] == 2.5
    # 深拷贝：改快照不能回写原配置。
    snap["daily_body"]["eth_minutes"] = 99
    assert strategy["daily_body"]["eth_minutes"] == 20


def test_prune_drops_unknown_and_removed_sections() -> None:
    params = {
        "multi_factor": {"threshold": 0.5},
        "macd_swing": {"legacy": 1},
        "macd": {"period": 9},
        "rule_dsl": {"file": "rules/a.yaml", "extra": "drop"},
        "plain": "not a section",
    }
    out = prune_leg_params(params)
    assert out == {"multi_factor": {"threshold": 0.5}, "rule_dsl": {"file": "rules/a.yaml"}}


def test_effective_strategy_merges_with_leg_priority() -> None:
    template = {
        "engine": "ema_swing",
        "ema_swing": {"a": 1, "b": 2},
        "daily_body": {"eth_minutes": 20},
    }
    params = {"ema_swing": {"b": 9}, "unknown": {"x": 1}}
    out = effective_strategy(template, params)
    # 腿里有的键优先，缺的键继续继承模板。
    assert out["ema_swing"] == {"a": 1, "b": 9}
    assert out["daily_body"] == {"eth_minutes": 20}
    assert "unknown" not in out
    assert template["ema_swing"]["b"] == 2


def test_cfg_for_leg_overrides_strategy_and_trade() -> None:
    cfg = {
        "strategy": {
            "engine": "daily_body",
            "timeframe": "5",
            "trail_timeframe": "5",
            "symbols": ["fu2701", "lh2701"],
            "daily_body": {"eth_minutes": 20},
            "ema_swing": {"stop_atr_mult": 2.5, "bias_atr_period": 20},
            "legs": [
                {
                    "symbol": "fu2701",
                    "engine": "ema_swing",
                    "timeframe": "15",
                    "trail_timeframe": "D",
                    "params": {"ema_swing": {"stop_atr_mult": 3.0}},
                },
                {"symbol": "lh2701", "engine": "daily_body"},
            ],
        },
        "trade": {"symbol": "fu2701"},
    }
    leg = parse_legs(cfg)[0]
    out = cfg_for_leg(cfg, leg)
    st = out["strategy"]
    assert st["engine"] == "ema_swing"
    assert st["timeframe"] == "15"
    assert st["trail_timeframe"] == "D"
    assert st["symbols"] == ["fu2701"]
    assert "legs" not in st
    assert st["ema_swing"]["stop_atr_mult"] == 3.0
    assert st["ema_swing"]["bias_atr_period"] == 20  # 模板缺省键仍继承
    assert st["daily_body"]["eth_minutes"] == 20
    assert out["trade"]["symbol"] == "fu2701"
    assert out["_leg_param_source"] == "leg"
    # 原配置不动。
    assert cfg["strategy"]["engine"] == "daily_body"
    assert cfg["strategy"]["legs"][0]["engine"] == "ema_swing"


def test_cfg_for_leg_normalizes_alias_and_falls_back_unknown_engine() -> None:
    cfg = {
        "strategy": {
            "engine": "daily_body",
            "timeframe": "5",
            "legs": [
                {"symbol": "fu2701", "engine": "macd_swing", "timeframe": "15"},
                {"symbol": "lh2701", "engine": "not_a_real_engine", "timeframe": "15"},
            ],
        }
    }
    legs = parse_legs(cfg)
    assert legs[0]["engine"] == "ema_swing"
    assert legs[1]["engine"] == "daily_body"
    assert cfg_for_leg(cfg, legs[0])["strategy"]["engine"] == "ema_swing"
    assert cfg_for_leg(cfg, legs[1])["strategy"]["engine"] == "daily_body"


def test_parse_legs_falls_back_to_symbols_without_params() -> None:
    cfg = {
        "strategy": {
            "engine": "ema_swing",
            "timeframe": "60",
            "trail_timeframe": "60",
            "symbols": ["fu2701", "lh2701"],
        }
    }
    legs = parse_legs(cfg)
    assert [item["symbol"] for item in legs] == ["fu2701", "lh2701"]
    assert all(item["params"] == {} for item in legs)
    assert all(item["enabled"] is True for item in legs)
    assert legs_for_symbol(cfg, "lh2701")["timeframe"] == "60"
    assert legs_for_symbol(cfg, "xx0000") is None


def test_live_legs_skips_disabled() -> None:
    from src.strategy.leg_config import leg_is_enabled, live_legs

    cfg = {
        "strategy": {
            "engine": "ema_swing",
            "timeframe": "15",
            "legs": [
                {"symbol": "fu2701", "engine": "ema_swing", "timeframe": "15", "enabled": True},
                {"symbol": "lh2701", "engine": "ema_swing", "timeframe": "15", "enabled": False},
                {"symbol": "ru2705", "engine": "multi_vote", "timeframe": "60"},
            ],
        }
    }
    all_legs = parse_legs(cfg)
    assert len(all_legs) == 3
    assert not leg_is_enabled(all_legs[1])
    active = live_legs(cfg)
    assert [item["symbol"] for item in active] == ["fu2701", "ru2705"]


def test_normalize_migrates_old_config_and_is_idempotent() -> None:
    cfg = {
        "strategy": {
            "engine": "ema_swing",
            "timeframe": "60",
            "trail_timeframe": "D",
            "symbols": ["fu2701", "lh2701"],
            "ema_swing": {"stop_atr_mult": 2.5},
        },
        "trade": {"symbol": "fu2701"},
        "live": {"multi_symbol": {"enabled": False}},
    }
    legs = normalize_strategy_legs(cfg)
    assert [item["symbol"] for item in legs] == ["fu2701", "lh2701"]
    first = cfg["strategy"]["legs"][0]
    assert first["params"]["ema_swing"]["stop_atr_mult"] == 2.5
    assert first["params_version"] == LEG_PARAMS_VERSION
    # 派生字段由腿写回。
    assert cfg["strategy"]["symbols"] == ["fu2701", "lh2701"]
    assert cfg["trade"]["symbol"] == "fu2701"
    assert cfg["live"]["multi_symbol"]["enabled"] is True
    assert cfg["live"]["multi_symbol"]["symbols"] == ["fu2701", "lh2701"]

    snapshot = copy.deepcopy(cfg["strategy"]["legs"])
    normalize_strategy_legs(cfg)
    assert cfg["strategy"]["legs"] == snapshot


def test_normalize_without_symbols_leaves_no_legs() -> None:
    cfg = {"strategy": {"engine": "daily_body"}}
    assert normalize_strategy_legs(cfg) == []
    assert "legs" not in cfg["strategy"]


def test_derive_single_leg_disables_multi_symbol() -> None:
    cfg = {
        "strategy": {
            "legs": [{"symbol": "fu2701", "engine": "ema_swing", "timeframe": "15"}],
        }
    }
    derive_from_legs(cfg)
    assert cfg["strategy"]["symbols"] == ["fu2701"]
    assert cfg["strategy"]["engine"] == "ema_swing"
    assert cfg["strategy"]["timeframe"] == "15"
    assert cfg["live"]["multi_symbol"]["enabled"] is False
