"""增量指标状态：逐根更新结果必须与全量实现一致。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from src.indicators.basic import rsi as full_rsi
from src.strategy.indicators import average_true_range as full_atr
from src.strategy.incremental import RollingATR, RollingSMA, WilderRSI
from src.strategy.keltner import KeltnerStrategy
from src.strategy.multi_tf import MultiTimeframeStrategy


@pytest.fixture(scope="module")
def bars() -> pd.DataFrame:
    count = 500
    index = pd.date_range("2026-01-05 09:00", periods=count, freq="5min", name="datetime")
    rng = np.random.default_rng(20260105)
    close = 3800.0 * np.exp(np.cumsum(rng.normal(0.0, 0.0008, count)))
    open_ = np.concatenate(([close[0]], close[:-1]))
    spread = np.abs(rng.normal(0.0, 1.0, count)) + 0.5
    return pd.DataFrame(
        {
            "open": open_,
            "high": np.maximum(open_, close) + spread,
            "low": np.minimum(open_, close) - spread,
            "close": close,
            "volume": rng.integers(10, 100, count).astype(float),
        },
        index=index,
    )


def test_wilders_rsi_matches_full_series_at_every_step(bars: pd.DataFrame) -> None:
    expected = full_rsi(bars["close"], 14)
    state = WilderRSI(14)
    seen: list[float | None] = []
    for value in bars["close"].to_numpy(dtype=float):
        seen.append(state.update(value))

    mismatched = [
        (i, expected.iloc[i + 1], got)
        for i, got in enumerate(seen[1:], start=1)
        if got is not None and not np.isclose(expected.iloc[i], got, rtol=0, atol=1e-12)
    ]
    assert not mismatched, f"RSI 与全量实现不一致：{mismatched[:3]}"


def test_rolling_sma_matches_pandas_tail_mean(bars: pd.DataFrame) -> None:
    window = 20
    expected = bars["close"].rolling(window).mean().iloc[-1]
    state = RollingSMA(window)
    state.seed(bars["close"].tail(window).to_numpy(dtype=float))
    assert state.value == pytest.approx(float(expected), rel=0, abs=1e-9)

    # 再喂新值：应与把窗口向前滚动一格的全量结果一致
    extra = pd.Series([3801.5])
    frame = pd.concat([bars["close"].tail(window), extra], ignore_index=True)
    state.update(3801.5)
    assert state.value == pytest.approx(
        float(frame.rolling(window).mean().iloc[-1]), rel=0, abs=1e-9
    )


def test_rolling_atr_matches_full_series_tail(bars: pd.DataFrame) -> None:
    period = 20
    expected = full_atr(bars["high"], bars["low"], bars["close"], period=period).iloc[-1]
    state = RollingATR(period)
    tail = bars.tail(period + 1)
    state.seed(
        tail["high"].to_numpy(dtype=float),
        tail["low"].to_numpy(dtype=float),
        tail["close"].to_numpy(dtype=float),
    )
    assert state.value == pytest.approx(float(expected), rel=0, abs=1e-9)


def test_states_report_none_before_window_is_full() -> None:
    sma = RollingSMA(5)
    atr = RollingATR(5)
    rsi = WilderRSI(5)

    assert sma.update(1.0) is None
    assert atr.update(10.0, 9.0, 9.5) is None
    assert rsi.update(10.0) is None

    for value in (2.0, 3.0, 4.0, 5.0):
        sma.update(value)
    assert sma.value == pytest.approx(3.0)

    for _ in range(4):
        atr.update(10.0, 9.0, 9.5)
    assert atr.value == pytest.approx(1.0)


def _strategy_cfg(engine: str) -> dict:
    return {
        "dry_run": True,
        "strategy": {
            "engine": engine,
            "timeframe": "5",
            "trail_timeframe": "15",
            "symbols": ["fu2701"],
            "flatten_times": ["14:55", "22:55"],
        },
        "trade": {"symbol": "fu2701", "volume": 1, "executor": "sim"},
        "risk": {"capital": 100_000},
        "schedule": {"trading_sessions": [["09:00", "23:00"]]},
    }


def test_keltner_bands_match_full_rolling_on_every_bar(bars: pd.DataFrame) -> None:
    strategy = KeltnerStrategy(_strategy_cfg("keltner"))
    period = strategy.kk_length
    checked = 0
    for i in range(period + 2, len(bars)):
        got = strategy._keltner_bands("fu2701", bars.iloc[: i + 1])
        close = bars["close"].iloc[: i + 1]
        sma = float(close.rolling(period).mean().iloc[-1])
        atr = float(full_atr(bars["high"], bars["low"], bars["close"], period).iloc[i])
        if pd.isna(atr) or atr <= 0:
            assert got is None
            continue
        expected = (
            sma + strategy.kk_dev * atr,
            sma - strategy.kk_dev * atr,
            sma,
        )
        assert got == pytest.approx(expected, rel=0, abs=1e-9)
        checked += 1
    assert checked > 400


def test_multi_tf_rsi_matches_full_series_on_every_bar(bars: pd.DataFrame) -> None:
    strategy = MultiTimeframeStrategy(_strategy_cfg("multi_tf"))
    expected = full_rsi(bars["close"], strategy.rsi_window)
    for i in range(strategy.rsi_window + 1, len(bars)):
        got = strategy._rsi_last("fu2701", bars.iloc[: i + 1])
        if pd.isna(expected.iloc[i]):
            assert np.isnan(got)
            continue
        assert got == pytest.approx(float(expected.iloc[i]), rel=0, abs=1e-12)


def test_non_finite_values_do_not_poison_state() -> None:
    sma = RollingSMA(3)
    assert sma.seed([1.0, 2.0, 3.0]) == pytest.approx(2.0)
    sma.update(float("nan"))
    assert sma.value == pytest.approx(2.0)

    rsi = WilderRSI(14)
    seed = [100.0, 101.0, 100.5, 101.5]
    rsi.seed(seed)
    before = rsi.value
    rsi.update(float("nan"))
    assert rsi.value == before
