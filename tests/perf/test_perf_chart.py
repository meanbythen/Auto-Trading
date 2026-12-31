"""PERF-14 / PERF-15 / PERF-16：K线图阶段6/7 的指标、信号回放与主图渲染耗时。

- PERF-14：约 5000 个时间槽叠加 MA5/10/20/60 + EMA12/26 + BOLL 的计算耗时；
- PERF-15：4000 根 15 分钟 K 线按双均线策略回放开平仓信号的耗时；
- PERF-16：4000 根 K 线 + 指标 + 信号标记一次完整绘制（offscreen）耗时。

默认只记录不卡 PR（PERF_STRICT=1 才硬失败）。
"""

from __future__ import annotations

import os
import time
from typing import Any

import numpy as np
import pandas as pd
import pytest

pytestmark = pytest.mark.perf

SYMBOL = "bu2612"
SLOTS = 5000
REPEATS = 3


def _chart_series(slots: int) -> Any:
    from src.data.chart_timeline import ChartSeries

    rng = np.random.default_rng(20261230)
    index = pd.date_range("2025-01-02 09:00", periods=slots, freq="15min")
    close = 3800.0 * np.exp(np.cumsum(rng.normal(0.0, 0.0008, slots)))
    open_ = np.concatenate(([close[0]], close[:-1]))
    spread = np.abs(rng.normal(0.0, 1.5, slots)) + 0.5
    bars = pd.DataFrame(
        {
            "open": open_,
            "high": np.maximum(open_, close) + spread,
            "low": np.minimum(open_, close) - spread,
            "close": close,
            "volume": rng.integers(50, 500, slots).astype(float),
            "oi": rng.integers(1000, 2000, slots).astype(float),
        },
        index=index,
    )
    present = pd.Series(True, index=index)
    return ChartSeries(
        symbol=SYMBOL,
        period="15",
        start=index[0],
        end=index[-1],
        slots=index,
        bars=bars,
        present=present,
        missing_slots=pd.DatetimeIndex([]),
        gaps=(),
    )


def _dual_ma_cfg() -> dict[str, Any]:
    return {
        "strategy": {
            "engine": "dual_ma",
            "symbols": [SYMBOL],
            "flatten_at_close": False,
            "legs": [
                {
                    "symbol": SYMBOL,
                    "engine": "dual_ma",
                    "timeframe": "15",
                    "params": {
                        "dual_ma": {
                            "short_period": 5,
                            "long_period": 20,
                            "atr_period": 14,
                        }
                    },
                }
            ],
        },
        "trade": {"symbol": SYMBOL},
    }


def test_perf_chart_indicators(perf_recorder) -> None:
    from src.data.chart_indicators import compute_indicator_lines

    series = _chart_series(SLOTS)
    keys = ["MA5", "MA10", "MA20", "MA60", "EMA12", "EMA26", "BOLL"]
    samples: list[float] = []
    for _ in range(REPEATS):
        started = time.perf_counter()
        lines = compute_indicator_lines(series, keys)
        samples.append((time.perf_counter() - started) * 1000.0)
        assert len(lines) == 9  # 4 MA + 2 EMA + BOLL 3 条
    perf_recorder.record(
        "PERF-14",
        samples,
        unit="ms",
        threshold=800,
        relative_floor=50,
        statistic="median",
        note=f"{SLOTS} 槽位计算 MA5/10/20/60 + EMA12/26 + BOLL(20,2)，{REPEATS} 次取中位数",
    )


def test_perf_chart_signal_replay(perf_recorder, perf_bars) -> None:
    from src.data.chart_signals import replay_signals

    bars = perf_bars.copy()
    cfg = _dual_ma_cfg()
    samples: list[float] = []
    for _ in range(REPEATS):
        started = time.perf_counter()
        result = replay_signals(cfg, SYMBOL, "15", bars, cancel=lambda: False)
        samples.append((time.perf_counter() - started) * 1000.0)
        assert result.error == ""
        assert result.bars_n == len(bars)
    perf_recorder.record(
        "PERF-15",
        samples,
        unit="ms",
        threshold=5000,
        relative_floor=200,
        statistic="median",
        note=f"双均线策略逐根回放 {len(bars)} 根 15 分钟 K 线，{REPEATS} 次取中位数",
    )


def test_perf_chart_widget_render(perf_recorder) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from src.data.chart_indicators import compute_indicator_lines
    from src.data.chart_signals import SignalMark
    from src.qt_ui.widgets.kline_chart import KlineChartWidget

    app = QApplication.instance() or QApplication([])
    series = _chart_series(SLOTS)
    overlays = compute_indicator_lines(series, ["MA5", "MA20", "MA60", "BOLL"])
    marks = [
        SignalMark(
            slot=series.slots[pos],
            action=("buy_open", "sell_open", "close")[pos % 3],
            price=float(series.bars["close"].iloc[pos]),
            reason="性能用例",
        )
        for pos in range(0, len(series.slots), 200)
    ]
    widget = KlineChartWidget()
    widget.resize(1280, 720)
    samples: list[float] = []
    try:
        widget.set_series(series, reset_view=True)
        widget._preferred_count = len(series.slots)
        widget._view_start = 0
        widget.set_overlays(overlays)
        widget.set_signals(marks)
        for _ in range(REPEATS):
            started = time.perf_counter()
            pixmap = widget.grab()
            app.processEvents()
            samples.append((time.perf_counter() - started) * 1000.0)
            assert not pixmap.isNull()
    finally:
        widget.set_overlays([])
        widget.set_signals([])
        widget.close()
    perf_recorder.record(
        "PERF-16",
        samples,
        unit="ms",
        threshold=1500,
        relative_floor=100,
        statistic="median",
        note=f"{len(series.slots)} 根全量视图 + 6 条指标线 + {len(marks)} 个信号标记一次绘制",
    )
