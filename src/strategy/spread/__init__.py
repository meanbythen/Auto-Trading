"""src.strategy.spread 子包：价差交易引擎（路线图 3.4.1）。"""

from .engine import CointegrationResult, SpreadEngine, StatArbSignal

__all__ = [
    "SpreadEngine",
    "CointegrationResult",
    "StatArbSignal",
]
