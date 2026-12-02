"""实盘主腿：单腿按腿参数建策略，两腿自动多品种，真实账户未放行时退回单腿。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from src.scheduler import runner as runner_module


class _FakeStrategy:
    def __init__(self, cfg: dict[str, Any]) -> None:
        st = cfg["strategy"]
        self.positions: dict[str, Any] = {}
        self.symbols = list(st.get("symbols") or [])
        self.timeframe = st.get("timeframe")
        self.engine_name = st.get("engine")
        self.stop_atr_mult = (st.get("ema_swing") or {}).get("stop_atr_mult")


def _cfg(root: Path) -> dict[str, Any]:
    return {
        "dry_run": True,
        "trade": {"symbol": "fu2701", "executor": "sim", "volume": 1},
        "strategy": {
            "engine": "daily_body",
            "timeframe": "5",
            "trail_timeframe": "5",
            "symbols": ["fu2701"],
            "ema_swing": {"stop_atr_mult": 2.5},
            "daily_body": {"eth_minutes": 20},
            "legs": [
                {
                    "symbol": "fu2701",
                    "engine": "ema_swing",
                    "timeframe": "15",
                    "trail_timeframe": "15",
                    "params": {"ema_swing": {"stop_atr_mult": 3.0}},
                }
            ],
        },
        "schedule": {"scan_interval_sec": 30, "trading_sessions": [["09:00", "15:00"]]},
        "risk": {"sizing_mode": "fixed", "capital": 10000, "max_daily_loss": 1000},
        "data": {},
        "_project_root": str(root),
    }


def _build(monkeypatch: pytest.MonkeyPatch, cfg: dict[str, Any]):
    captured: list[dict[str, Any]] = []

    def fake_create_strategy(config: dict[str, Any]) -> _FakeStrategy:
        captured.append(config)
        return _FakeStrategy(config)

    monkeypatch.setattr(runner_module, "create_strategy", fake_create_strategy)
    import src.strategy.factory as factory

    monkeypatch.setattr(factory, "create_strategy", fake_create_strategy)
    return runner_module.TradingBot(cfg), captured


def _add_second_leg(cfg: dict[str, Any]) -> None:
    cfg["strategy"]["symbols"] = ["fu2701", "lh2701"]
    cfg["strategy"]["legs"].append(
        {
            "symbol": "lh2701",
            "engine": "daily_body",
            "timeframe": "30",
            "trail_timeframe": "30",
            "params": {"daily_body": {"eth_minutes": 30}},
        }
    )


def test_single_leg_uses_its_own_params(tmp_path, monkeypatch) -> None:
    bot, captured = _build(monkeypatch, _cfg(tmp_path))

    assert bot.strategy.engine_name == "ema_swing"
    assert bot.strategy.timeframe == "15"
    assert bot.strategy.stop_atr_mult == 3.0
    assert bot.strategy.symbols == ["fu2701"]
    assert bot._multi_enabled is False
    assert bot.symbols == ["fu2701"]
    assert len(captured) == 1


def test_two_legs_enable_multi_symbol_router(tmp_path, monkeypatch) -> None:
    cfg = _cfg(tmp_path)
    _add_second_leg(cfg)
    cfg["live"] = {"multi_symbol": {"allow_live": True}}

    bot, _captured = _build(monkeypatch, cfg)

    assert bot._multi_enabled is True
    assert bot._multi_symbols == ["fu2701", "lh2701"]
    assert type(bot.strategy).__name__ == "LegStrategyRouter"
    summary = {row["symbol"]: row for row in bot.strategy.leg_summary()}
    assert summary["fu2701"]["engine"] == "ema_swing"
    assert summary["fu2701"]["timeframe"] == "15"
    assert summary["lh2701"]["engine"] == "daily_body"
    assert summary["lh2701"]["timeframe"] == "30"


def test_live_account_without_allow_live_falls_back_to_primary_leg(tmp_path, monkeypatch) -> None:
    cfg = _cfg(tmp_path)
    _add_second_leg(cfg)
    cfg["trade"]["ctp"] = {"account_kind": "live"}
    cfg["live"] = {"multi_symbol": {"allow_live": False}}

    bot, _captured = _build(monkeypatch, cfg)

    assert bot._multi_enabled is False
    # 退回单腿后仍用主腿自己的参数，而不是全局模板。
    assert bot.strategy.engine_name == "ema_swing"
    assert bot.strategy.timeframe == "15"
    assert bot.strategy.stop_atr_mult == 3.0


def test_per_leg_modules_build_sizers_stops_and_flatten(tmp_path, monkeypatch) -> None:
    cfg = _cfg(tmp_path)
    cfg["risk"].update({"risk_per_trade_pct": 0.5, "sizing_mode": "risk_pct"})
    cfg["trade"]["volume"] = 1
    cfg["strategy"]["generic_stop"] = {"kind": "off"}
    cfg["strategy"]["flatten_times"] = ["14:55"]
    cfg["strategy"]["flatten_at_close"] = True
    cfg["strategy"]["legs"][0]["modules"] = {
        "risk": {"sizing_mode": "fixed", "fixed_volume": 3},
        "stop": {"stop_mode": "close", "generic_stop": {"kind": "sar", "lookback": 30}},
        "flatten": {"flatten_times": ["22:50"], "flatten_at_close": False},
    }
    _add_second_leg(cfg)
    cfg["live"] = {"multi_symbol": {"allow_live": True}}

    bot, _captured = _build(monkeypatch, cfg)

    fu = bot._sizer_for("fu2701")
    lh = bot._sizer_for("lh2701")
    assert fu is not None and lh is not None
    assert fu.mode == "fixed"
    assert fu.fixed_volume == 3
    assert lh.mode == "risk_pct"
    assert lh.fixed_volume == 1  # 第二条腿没有风险模块，继承组合级

    fu_stop = bot._generic_stop_for("fu2701")
    lh_stop = bot._generic_stop_for("lh2701")
    assert fu_stop is not None and lh_stop is not None
    assert fu_stop.cfg.kind == "sar"
    assert fu_stop.cfg.lookback == 30
    assert lh_stop.cfg.kind == "off"

    bot._refresh_sessions()
    assert bot._symbol_flatten_clocks("fu2701") == ["22:50"]
    assert bot._symbol_flatten_clocks("lh2701") == ["14:55"]
    assert bot._leg_flatten_at_close("fu2701") is False
    assert bot._leg_flatten_at_close("lh2701") is True

    # 主腿隔夜（fu 关掉），另一条腿要清仓：定时器仍要按 lh 的 14:55 预约。
    next_at = bot._next_flatten_at(datetime(2026, 12, 1, 9, 0))
    assert next_at == datetime(2026, 12, 1, 14, 55)

    bot.set_capital(250_000)
    assert fu.capital == 250_000
    assert lh.capital == 250_000
    assert bot.sizer.capital == 250_000


def test_primary_leg_follows_trade_symbol(tmp_path, monkeypatch) -> None:
    cfg = _cfg(tmp_path)
    _add_second_leg(cfg)
    cfg["trade"]["symbol"] = "lh2701"

    _bot, captured = _build(monkeypatch, cfg)

    primary_cfg = captured[0]
    assert primary_cfg["strategy"]["engine"] == "daily_body"
    assert primary_cfg["strategy"]["timeframe"] == "30"
    assert primary_cfg["strategy"]["symbols"] == ["lh2701"]
    assert primary_cfg["trade"]["symbol"] == "lh2701"
