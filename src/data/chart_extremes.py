"""K 线主图孤立高低点（波段拐点）识别。

仿照同花顺主图：在全量 K 线上做 ZigZag 波段拐点识别，找出相互间隔达到
一定幅度的孤立高点/低点，仅在可见窗口内输出价格标注点。
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any


@dataclass(frozen=True)
class PriceExtreme:
    """孤立高低点：index 为 bars 中的位置，kind 为 "high" 或 "low"。"""

    index: int
    kind: str
    price: float


def _finite_row(bars: Any, pos: int) -> tuple[float, float, float] | None:
    try:
        row = bars.iloc[pos]
        high = float(row["high"])
        low = float(row["low"])
        close = float(row.get("close", (high + low) / 2.0))
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(value) for value in (high, low, close)):
        return None
    if high < low:
        high, low = low, high
    return high, low, close


def _zigzag_pivots(
    rows: list[tuple[int, float, float, float]],
    threshold: float,
) -> list[PriceExtreme]:
    """标准 ZigZag：每次反向达到 threshold 确认前一个拐点，最后保留当前腿极值。"""
    if len(rows) < 2 or threshold <= 0:
        return []
    first_pos, first_high, first_low, _ = rows[0]
    # 当前高点候选（含高点上那根 K 线的低点）与低点候选（含低点上那根 K 线的高点）
    high_pos, high_price, high_bar_low = first_pos, first_high, first_low
    low_pos, low_price, low_bar_high = first_pos, first_low, first_high
    direction = 0  # 0 未定，1 向上，-1 向下
    pivots: list[PriceExtreme] = []

    def append_pivot(pos: int, kind: str, price: float) -> None:
        if pivots and pivots[-1].index == pos and pivots[-1].kind == kind:
            return
        pivots.append(PriceExtreme(pos, kind, price))

    for pos, h, l, _close in rows[1:]:
        if direction == 0:
            if h > high_price:
                high_pos, high_price, high_bar_low = pos, h, l
            if l < low_price:
                low_pos, low_price, low_bar_high = pos, l, h
            if high_price - low_price < threshold or high_pos == low_pos:
                continue
            if low_pos < high_pos:
                append_pivot(low_pos, "low", low_price)
                direction = 1
                # 回落低点从当前高点上那根 K 线的低点起算
                low_pos, low_price, low_bar_high = high_pos, high_bar_low, high_price
            else:
                append_pivot(high_pos, "high", high_price)
                direction = -1
                # 反弹高点从当前低点上那根 K 线的高点起算
                high_pos, high_price, high_bar_low = low_pos, low_bar_high, low_price
            continue

        if direction == 1:
            if h > high_price:
                high_pos, high_price, high_bar_low = pos, h, l
                low_pos, low_price, low_bar_high = pos, l, h
            elif l < low_price:
                low_pos, low_price, low_bar_high = pos, l, h
            if low_pos > high_pos and high_price - low_price >= threshold:
                append_pivot(high_pos, "high", high_price)
                direction = -1
                high_pos, high_price, high_bar_low = low_pos, low_bar_high, low_price
            continue

        # direction == -1
        if l < low_price:
            low_pos, low_price, low_bar_high = pos, l, h
            high_pos, high_price, high_bar_low = pos, h, l
        elif h > high_price:
            high_pos, high_price, high_bar_low = pos, h, l
        if high_pos > low_pos and high_price - low_price >= threshold:
            append_pivot(low_pos, "low", low_price)
            direction = 1
            low_pos, low_price, low_bar_high = high_pos, high_bar_low, high_price

    # 最后一条腿的极值尚未被反向确认：仍作为当前孤立高/低点标注。
    if direction == 1:
        append_pivot(high_pos, "high", high_price)
    elif direction == -1:
        append_pivot(low_pos, "low", low_price)
    return pivots


def find_isolated_extremes(
    bars: Any,
    *,
    start: int | None = None,
    end: int | None = None,
    min_move_ratio: float = 0.006,
    range_multiple: float = 2.2,
) -> list[PriceExtreme]:
    """在全量 bars 上识别孤立高低点，再按 [start, end) 可见窗口过滤。

    阈值取 max(平均单根振幅 × range_multiple, 最后收盘价 × min_move_ratio)，
    过滤掉幅度很小的日常抖动，只保留类似同花顺的波段高低点。
    """
    try:
        total = len(bars)
    except TypeError:
        return []
    rows: list[tuple[int, float, float, float]] = []
    for pos in range(total):
        parsed = _finite_row(bars, pos)
        if parsed is not None:
            high, low, close = parsed
            rows.append((pos, high, low, close))
    if len(rows) < 3:
        return []
    avg_range = sum(high - low for _pos, high, low, _close in rows) / len(rows)
    reference = abs(rows[-1][3])
    if not math.isfinite(reference) or reference <= 0:
        reference = abs((rows[-1][1] + rows[-1][2]) / 2.0)
    threshold = max(avg_range * max(0.0, float(range_multiple)), reference * max(0.0, float(min_move_ratio)))
    if not math.isfinite(threshold) or threshold <= 0:
        return []
    pivots = _zigzag_pivots(rows, threshold)
    lo = 0 if start is None else max(0, int(start))
    hi = total if end is None else min(total, int(end))
    return [pivot for pivot in pivots if lo <= pivot.index < hi]
