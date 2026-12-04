"""SAR 与同花顺内置 SAR 同口径 — AT 保守版。

2026-11-30 夜盘燃油 15 分钟逐根核对后确认的口径：
1) SAR = 上一根 SAR + AF × (上一根最高价/最低价 − 上一根 SAR)；
2) AF 每根递增一个步长，不是只在创新高/新低时递增；
3) 多头修正为「不高于本根与前一根最低价，且不低于上一根 SAR」；空头对称；
4) 本根最低价跌破 SAR（空头为最高价涨过 SAR）就翻向。

这些都是 **AT 保守版（parabolic_sar_conservative）** 的行为边界。
默认 parabolic_sar() 已切 TA-Lib Wilder 标准实现。
"""

from __future__ import annotations

import pandas as pd

from src.strategy.indicators import parabolic_sar_conservative as parabolic_sar
from src.strategy.indicators import parabolic_sar_conservative_last as parabolic_sar_last


def test_sar_is_capped_by_current_and_previous_low() -> None:
    """上涨段：SAR 被本根与前一根最低价压住，不会悬在价格下方很远。"""
    high = pd.Series([10.0, 11.0, 12.0, 13.0, 14.0])
    low = pd.Series([9.0, 10.0, 11.0, 12.0, 13.0])

    sar = parabolic_sar(high, low)

    # 逐根：9.00 → 9.00 → 9.08 → 9.26 → 9.55（上一根最高价做参照，AF 每根递增）
    assert [round(float(x), 2) for x in sar] == [9.0, 9.0, 9.08, 9.26, 9.55]
    assert all(float(sar.iloc[i]) <= float(low.iloc[i]) for i in range(len(sar)))


def test_sar_gap_down_flips_on_the_first_bar() -> None:
    """上涨段后跳空低开跌破 SAR，第一根就翻空，SAR 等于前一段最高点。"""
    high = pd.Series([10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 16.0, 12.0, 9.0])
    low = pd.Series([9.0, 10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 8.0, 8.0])

    sar = parabolic_sar(high, low)

    # 高点 16 就是前一根创的 → 翻空那根 SAR 直接落在 16；再下一根沿趋势下移。
    assert float(sar.iloc[7]) == 16.0
    assert round(float(sar.iloc[8]), 2) == 15.84


def test_sar_reversal_steps_down_when_peak_is_not_the_previous_bar() -> None:
    """前一段最高点不是紧挨着的那根创的：翻空 SAR 从高点再走一个步长。"""
    high = pd.Series([10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 16.0, 15.0, 9.0])
    low = pd.Series([9.0, 10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 14.0, 8.0])

    sar = parabolic_sar(high, low)

    # 高点 16 出现在倒数第三根，翻空那根 = 16 + 0.02 × (8 − 16) = 15.84
    assert round(float(sar.iloc[8]), 2) == 15.84


def test_sar_af_increments_every_bar_and_uses_previous_extreme() -> None:
    """同花顺口径：翻空后 AF 每根加 0.02，极值取上一根最低价，不在等创新低。"""
    high = pd.Series([10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 16.0, 10.0, 10.0, 10.0])
    low = pd.Series([9.0, 10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 9.0, 9.0, 9.0])

    sar = parabolic_sar(high, low)

    assert float(sar.iloc[7]) == 16.0
    # 16 → 16 + 0.02×(9−16)=15.86；下一根 AF=0.04 → 15.86 + 0.04×(9−15.86)=15.59
    assert round(float(sar.iloc[8]), 2) == 15.86
    assert round(float(sar.iloc[9]), 2) == 15.59


def test_sar_direction_is_the_state_not_close_vs_sar() -> None:
    """翻向那根收盘价可能还在 SAR 上方，方向要看多空状态，不能拿收盘价比。"""
    high = pd.Series([10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 16.0, 15.0, 9.0])
    low = pd.Series([9.0, 10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 14.0, 8.0])

    value, bull = parabolic_sar_last(high, low)

    assert round(value, 2) == 15.84
    assert bull is False
