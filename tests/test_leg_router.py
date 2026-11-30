"""实盘策略腿路由：明确区分 strategy.legs 与全局引擎回退。"""

from __future__ import annotations

from loguru import logger

from src.strategy.leg_router import create_leg_router


class _FakeStrategy:
    def __init__(self, cfg):
        self.positions = {}
        self.timeframe = cfg["strategy"]["timeframe"]
        self.engine_name = cfg["strategy"]["engine"]


def _capture(fn):
    messages: list[str] = []
    sink_id = logger.add(lambda message: messages.append(str(message)), level="INFO")
    try:
        result = fn()
    finally:
        logger.remove(sink_id)
    return result, messages


def test_create_leg_router_logs_global_fallback(monkeypatch):
    import src.strategy.factory as factory

    monkeypatch.setattr(factory, "create_strategy", lambda cfg: _FakeStrategy(cfg))
    cfg = {
        "strategy": {
            "engine": "swing_trend",
            "timeframe": "15",
            "symbols": ["fu2701", "lh2703"],
        }
    }

    router, messages = _capture(lambda: create_leg_router(cfg, fallback=object()))

    assert router is not None
    assert any("未配置 strategy.legs" in message for message in messages)
    assert any("swing_trend" in message for message in messages)


def test_create_leg_router_logs_explicit_legs(monkeypatch):
    import src.strategy.factory as factory

    monkeypatch.setattr(factory, "create_strategy", lambda cfg: _FakeStrategy(cfg))
    cfg = {
        "strategy": {
            "engine": "ema_swing",
            "timeframe": "15",
            "legs": [
                {"symbol": "fu2701", "engine": "multi_factor", "timeframe": "5"},
                {"symbol": "lh2703", "engine": "ema_swing", "timeframe": "15"},
            ],
        }
    }

    router, messages = _capture(lambda: create_leg_router(cfg, fallback=object()))

    assert router is not None
    assert any("按 strategy.legs" in message for message in messages)
    assert {row["symbol"]: row["engine"] for row in router.leg_summary()} == {
        "fu2701": "multi_factor",
        "lh2703": "ema_swing",
    }
