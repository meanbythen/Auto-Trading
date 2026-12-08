"""PERF-12 / PERF-13：keltner、multi_tf 增量指标相对整段重算的吞吐。

增量改造在一次性基线里约 2.1× / 2.2×；这里收成可重复的 PERF 用例，
默认只记录不卡 PR（与其它 PERF 一样，PERF_STRICT=1 才硬失败）。
"""

from __future__ import annotations

import time

import pytest

from src.strategy.keltner import KeltnerStrategy
from src.strategy.multi_tf import MultiTimeframeStrategy

pytestmark = pytest.mark.perf

WARMUP = 5
LOOPS = 40
SYMBOL = "bu2612"


def _cfg(engine: str) -> dict:
    return {
        "dry_run": True,
        "strategy": {
            "engine": engine,
            "timeframe": "15",
            "trail_timeframe": "15",
            "symbols": [SYMBOL],
            "flatten_times": ["14:55", "22:55"],
            engine: {},
        },
        "trade": {"symbol": SYMBOL, "volume": 1, "executor": "sim"},
        "risk": {"capital": 1_000_000, "contracts": {"bu": {"multiplier": 10}}},
        "schedule": {"trading_sessions": [["09:00", "23:00"]]},
    }


def _clear_keltner(strategy: KeltnerStrategy) -> None:
    """清掉增量状态，逼下一次走整段 seed。"""
    strategy._bands_state.clear()
    strategy._bands_seen.clear()
    strategy._bands_last_ts.clear()


def _clear_multi_tf(strategy: MultiTimeframeStrategy) -> None:
    strategy._rsi_state.clear()
    strategy._rsi_seen.clear()
    strategy._rsi_last_ts.clear()


def _speedup_samples(
    *,
    cold_ms: list[float],
    hot_ms: list[float],
) -> list[float]:
    """每轮冷/热耗时比；越高说明增量越赚。"""
    ratios: list[float] = []
    for cold, hot in zip(cold_ms, hot_ms, strict=False):
        if hot <= 0:
            continue
        ratios.append(cold / hot)
    return ratios


def test_perf_keltner_incremental_speedup(perf_recorder, perf_bars) -> None:
    """keltner：同窗口先增量 evaluate，再清状态整段重算，比吞吐。"""
    strategy = KeltnerStrategy(_cfg("keltner"))
    frame = perf_bars.iloc[-800:]
    # 先 seed 一次，后面 hot 路径才是真增量
    strategy.evaluate(SYMBOL, frame.iloc[:-LOOPS], now=frame.index[-LOOPS - 1])

    cold_ms: list[float] = []
    hot_ms: list[float] = []
    for step in range(LOOPS):
        window = frame.iloc[: frame.shape[0] - LOOPS + step + 1]
        stamp = window.index[-1]

        started = time.perf_counter()
        strategy.evaluate(SYMBOL, window, now=stamp)
        hot_ms.append((time.perf_counter() - started) * 1000.0)

        _clear_keltner(strategy)
        started = time.perf_counter()
        strategy.evaluate(SYMBOL, window, now=stamp)
        cold_ms.append((time.perf_counter() - started) * 1000.0)
        # 清完再喂一次，保证下一轮 hot 仍从已 seed 状态续算
        strategy.evaluate(SYMBOL, window, now=stamp)

    ratios = _speedup_samples(cold_ms=cold_ms[WARMUP:], hot_ms=hot_ms[WARMUP:])
    perf_recorder.record(
        "PERF-12",
        ratios,
        unit="x",
        threshold=1.2,
        higher_is_better=True,
        relative_floor=1.0,
        note=f"keltner 增量相对整段重算加速比，窗口约 {len(frame)} 根，{LOOPS} 轮",
    )


def test_perf_multi_tf_incremental_speedup(perf_recorder, perf_bars) -> None:
    """multi_tf：RSI 增量相对整段 seed 的加速比。"""
    strategy = MultiTimeframeStrategy(_cfg("multi_tf"))
    frame = perf_bars.iloc[-800:]
    strategy.evaluate(SYMBOL, frame.iloc[:-LOOPS], now=frame.index[-LOOPS - 1])

    cold_ms: list[float] = []
    hot_ms: list[float] = []
    for step in range(LOOPS):
        window = frame.iloc[: frame.shape[0] - LOOPS + step + 1]
        stamp = window.index[-1]

        started = time.perf_counter()
        strategy.evaluate(SYMBOL, window, now=stamp)
        hot_ms.append((time.perf_counter() - started) * 1000.0)

        _clear_multi_tf(strategy)
        started = time.perf_counter()
        strategy.evaluate(SYMBOL, window, now=stamp)
        cold_ms.append((time.perf_counter() - started) * 1000.0)
        strategy.evaluate(SYMBOL, window, now=stamp)

    ratios = _speedup_samples(cold_ms=cold_ms[WARMUP:], hot_ms=hot_ms[WARMUP:])
    perf_recorder.record(
        "PERF-13",
        ratios,
        unit="x",
        threshold=1.2,
        higher_is_better=True,
        relative_floor=1.0,
        note=f"multi_tf RSI 增量相对整段重算加速比，窗口约 {len(frame)} 根，{LOOPS} 轮",
    )
