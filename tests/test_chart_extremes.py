"""K 线孤立高低点（波段拐点）识别测试。"""

from __future__ import annotations

import pandas as pd

from src.data.chart_extremes import find_isolated_extremes


def _swing_bars() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "high": [92, 95, 100, 98, 94, 96, 105, 108, 102, 97],
            "low": [90, 92, 94, 91, 88, 90, 92, 100, 95, 91],
            "close": [91, 94, 99, 92, 89, 95, 104, 101, 96, 92],
        }
    )


def test_find_isolated_extremes_outputs_alternating_swing_pivots() -> None:
    pivots = find_isolated_extremes(
        _swing_bars(), min_move_ratio=0.03, range_multiple=1.2
    )
    assert [(item.index, item.kind, item.price) for item in pivots] == [
        (0, "low", 90.0),
        (2, "high", 100.0),
        (4, "low", 88.0),
        (7, "high", 108.0),
        (9, "low", 91.0),
    ]


def test_find_isolated_extremes_uses_full_series_then_filters_window() -> None:
    bars = _swing_bars()
    all_pivots = find_isolated_extremes(
        bars, min_move_ratio=0.03, range_multiple=1.2
    )
    window = find_isolated_extremes(
        bars,
        start=2,
        end=8,
        min_move_ratio=0.03,
        range_multiple=1.2,
    )
    assert window == [item for item in all_pivots if 2 <= item.index < 8]
    assert [item.kind for item in window] == ["high", "low", "high"]


def test_find_isolated_extremes_ignores_noise_below_threshold() -> None:
    # 单根振幅 2、价格 100：阈值取 max(2*2.2, 100*0.01)=4.4，小幅抖动不应出点。
    bars = pd.DataFrame(
        {
            "high": [100, 101, 100.5, 101.2, 100.8, 101.4, 101.0],
            "low": [99, 99.5, 99.2, 99.8, 99.5, 100.0, 99.6],
            "close": [99.5, 100.5, 100, 100.8, 100.1, 100.9, 99.8],
        }
    )
    assert find_isolated_extremes(bars, min_move_ratio=0.01) == []


def test_extreme_price_label_uses_plain_number_without_thousands_separator() -> None:
    from src.qt_ui.widgets.kline_chart import KlineChartWidget

    assert KlineChartWidget._fmt_plain_price(3600.5, 100.0) == "3600.50"
    assert KlineChartWidget._fmt_plain_price(8935.0, 100.0) == "8935.00"
    assert KlineChartWidget._fmt_plain_price(0.1234, 0.5) == "0.123"


def test_find_isolated_extremes_handles_empty_and_invalid_rows() -> None:
    assert find_isolated_extremes(pd.DataFrame({"high": [], "low": []})) == []
    assert (
        find_isolated_extremes(
            pd.DataFrame(
                {
                    "high": [float("nan"), 1.0, float("nan"), 2.0],
                    "low": [float("nan"), 0.5, float("nan"), 1.0],
                    "close": [float("nan"), 0.8, float("nan"), 1.5],
                }
            )
        )
        == []
    )
    assert find_isolated_extremes(object()) == []  # type: ignore[arg-type]
