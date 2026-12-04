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


def test_rolling_atr_matches_full_series_at_every_step(bars: pd.DataFrame) -> None:
    """Wilder ATR 增量逐根更新必须与全量 TA-Lib 实现一致。

    注：Wilder EMA 有长记忆——不能只 seed 最后 period 根，必须完整喂入整个 series。
    """
    period = 20
    expected_s = full_atr(bars["high"], bars["low"], bars["close"], period=period)
    state = RollingATR(period)
    for i in range(len(bars)):
        v = state.update(
            float(bars["high"].iloc[i]),
            float(bars["low"].iloc[i]),
            float(bars["close"].iloc[i]),
        )
        exp = expected_s.iloc[i]
        if pd.isna(exp):
            assert v is None or (isinstance(v, float) and np.isnan(v))
        else:
            assert v == pytest.approx(float(exp), rel=0, abs=1e-9)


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

    # Wilder ATR period=5: 第一根跳过（无 prev_close），之后攒 5 根 TR 才出值
    # 第 6 根 update 后 value = SMA(TR[1..5]) = 1.0
    atr_state = RollingATR(5)
    for _ in range(5):  # 前 5 次：跳过 1 根 + 攒 4 根 TR，还没够
        atr_state.update(10.0, 9.0, 9.5)
    assert atr_state.value is None  # warm-up 没结束
    atr_state.update(10.0, 9.0, 9.5)  # 第 6 次：攒够 5 根 TR，出值
    assert atr_state.value == pytest.approx(1.0)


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
    dev = strategy.kk_dev
    checked = 0

    # 让 strategy 完整 seed 一次到足够长（超过 head_ok 重建阈值），
    # 然后从同一起点分别走 strategy.head_ok 增量和手算增量。
    # 目标：strategy 的 head_ok 路径 == 手算的逐根 RollingATR + RollingSMA。
    atr_s = RollingATR(period)
    sma_s = RollingSMA(period)

    # 先让 strategy seed（它内部用 tail(period+1) seed），
    # 手动也用同样的 tail(period+1) 来 seed 对齐
    seed_end = period + 5
    seed_bars = bars.iloc[:seed_end]
    strategy._keltner_bands("fu2701", seed_bars)
    tail_seed = seed_bars.tail(period + 1)
    atr_s.seed(tail_seed["high"].astype(float), tail_seed["low"].astype(float), tail_seed["close"].astype(float))
    sma_s.seed(tail_seed["close"].astype(float))

    for i in range(seed_end, len(bars)):
        row = bars.iloc[i]
        atr_s.update(float(row["high"]), float(row["low"]), float(row["close"]))
        sma_s.update(float(row["close"]))

        got = strategy._keltner_bands("fu2701", bars.iloc[: i + 1])
        exp_atr = atr_s.value
        exp_sma = sma_s.value
        if exp_atr is None or exp_atr <= 0 or exp_sma is None:
            assert got is None
            continue
        expected = (exp_sma + dev * exp_atr, exp_sma - dev * exp_atr, exp_sma)
        assert got == pytest.approx(expected, rel=1e-9, abs=1e-9)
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
