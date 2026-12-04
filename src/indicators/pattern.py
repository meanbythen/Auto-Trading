"""
K线形态识别：吞没、十字星、锤子、射击之星、早晨/黄昏之星等。

吞没 / 晨星 / 昏星 / 三白兵 / 三黑鸦 走 TA-Lib（零参数）。
十字星 / 锤子 / 射击之星 TA-Lib 用固定阈值，自定义阈值时自实现。
"""

# ruff: noqa: E741  # o/h/l/c/v 单字母变量是K线标准命名
from __future__ import annotations

import numpy as np
import pandas as pd

from ._base import _talib


# ── 通用辅助 ─────────────────────────────────────────────────────────────────

def _body(open_: pd.Series, close: pd.Series) -> pd.Series:
    """实体（带正负）。close > open 为正阳线。"""
    return pd.to_numeric(close, errors="coerce") - pd.to_numeric(open_, errors="coerce")


def _upper_shadow(high: pd.Series, open_: pd.Series, close: pd.Series) -> pd.Series:
    h = pd.to_numeric(high, errors="coerce")
    o = pd.to_numeric(open_, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")
    return h - pd.concat([o, c], axis=1).max(axis=1)


def _lower_shadow(low: pd.Series, open_: pd.Series, close: pd.Series) -> pd.Series:
    l = pd.to_numeric(low, errors="coerce")
    o = pd.to_numeric(open_, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")
    return pd.concat([o, c], axis=1).min(axis=1) - l


def _range(high: pd.Series, low: pd.Series) -> pd.Series:
    return (pd.to_numeric(high, errors="coerce") - pd.to_numeric(low, errors="coerce")).clip(lower=1e-9)


# ── TA-Lib 输入包装 ──────────────────────────────────────────────────────────

def _ohlc_arrays(open_: pd.Series, high: pd.Series, low: pd.Series, close: pd.Series):
    """把四个 Series 转成 float64 ndarray，TA-Lib CDL* 直接吃。"""
    return (
        pd.to_numeric(open_, errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
        pd.to_numeric(high, errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
        pd.to_numeric(low, errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
        pd.to_numeric(close, errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
    )


# ── 单根形态 ─────────────────────────────────────────────────────────────────

def is_bullish_engulfing(
    open_: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
) -> pd.Series:
    """看涨吞没。TA-Lib CDLENGULFING。"""
    o_a, h_a, l_a, c_a = _ohlc_arrays(open_, high, low, close)
    result = _talib.CDLENGULFING(o_a, h_a, l_a, c_a)
    return pd.Series(result == 100, index=close.index)


def is_bearish_engulfing(
    open_: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
) -> pd.Series:
    """看跌吞没。TA-Lib CDLENGULFING。"""
    o_a, h_a, l_a, c_a = _ohlc_arrays(open_, high, low, close)
    result = _talib.CDLENGULFING(o_a, h_a, l_a, c_a)
    return pd.Series(result == -100, index=close.index)


def is_doji(
    open_: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    body_range_ratio: float = 0.1,
) -> pd.Series:
    """十字星。

    TA-Lib CDLDOJI 固定 body_range_ratio ≈ 0.1。自定义阈值时自实现。
    """
    if float(body_range_ratio) == 0.1:
        o_a, h_a, l_a, c_a = _ohlc_arrays(open_, high, low, close)
        result = _talib.CDLDOJI(o_a, h_a, l_a, c_a)
        return pd.Series(result != 0, index=close.index)
    body = _body(open_, close).abs()
    range_ = _range(high, low)
    return body <= range_ * body_range_ratio


def is_hammer(
    open_: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    shadow_body_ratio: float = 2.0,
    max_opposite_shadow_ratio: float = 0.5,
) -> pd.Series:
    """锤子线。

    TA-Lib CDLHAMMER 固定 shadow_body_ratio=2.0, max_opposite_shadow_ratio=0.5。
    自定义阈值时自实现。
    """
    if float(shadow_body_ratio) == 2.0 and float(max_opposite_shadow_ratio) == 0.5:
        o_a, h_a, l_a, c_a = _ohlc_arrays(open_, high, low, close)
        result = _talib.CDLHAMMER(o_a, h_a, l_a, c_a)
        return pd.Series(result == 100, index=close.index)
    body_abs = _body(open_, close).abs()
    upper = _upper_shadow(high, open_, close)
    lower = _lower_shadow(low, open_, close)
    range_ = _range(high, low)
    long_lower = lower >= body_abs * shadow_body_ratio
    short_upper = upper <= range_ * max_opposite_shadow_ratio
    return long_lower & short_upper & (body_abs > 0)


def is_shooting_star(
    open_: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    shadow_body_ratio: float = 2.0,
    max_opposite_shadow_ratio: float = 0.5,
) -> pd.Series:
    """射击之星。

    TA-Lib CDLSHOOTINGSTAR 固定 shadow_body_ratio=2.0, max_opposite_shadow_ratio=0.5。
    自定义阈值时自实现。
    """
    if float(shadow_body_ratio) == 2.0 and float(max_opposite_shadow_ratio) == 0.5:
        o_a, h_a, l_a, c_a = _ohlc_arrays(open_, high, low, close)
        result = _talib.CDLSHOOTINGSTAR(o_a, h_a, l_a, c_a)
        return pd.Series(result == -100, index=close.index)
    body_abs = _body(open_, close).abs()
    upper = _upper_shadow(high, open_, close)
    lower = _lower_shadow(low, open_, close)
    range_ = _range(high, low)
    long_upper = upper >= body_abs * shadow_body_ratio
    short_lower = lower <= range_ * max_opposite_shadow_ratio
    return long_upper & short_lower & (body_abs > 0)


# ── 三根组合形态 ─────────────────────────────────────────────────────────────

def is_morning_star(
    open_: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    body_range_ratio: float = 0.1,
) -> pd.Series:
    """早晨之星（看涨反转）。TA-Lib CDLMORNINGSTAR。"""
    o_a, h_a, l_a, c_a = _ohlc_arrays(open_, high, low, close)
    result = _talib.CDLMORNINGSTAR(o_a, h_a, l_a, c_a)
    return pd.Series(result == 100, index=close.index)


def is_evening_star(
    open_: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    body_range_ratio: float = 0.1,
) -> pd.Series:
    """黄昏之星（看跌反转）。TA-Lib CDLEVENINGSTAR。"""
    o_a, h_a, l_a, c_a = _ohlc_arrays(open_, high, low, close)
    result = _talib.CDLEVENINGSTAR(o_a, h_a, l_a, c_a)
    return pd.Series(result == -100, index=close.index)


def is_three_white_soldiers(
    open_: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
) -> pd.Series:
    """三白兵（趋势延续）。TA-Lib CDL3WHITESOLDIERS。"""
    o_a, h_a, l_a, c_a = _ohlc_arrays(open_, high, low, close)
    result = _talib.CDL3WHITESOLDIERS(o_a, h_a, l_a, c_a)
    return pd.Series(result == 100, index=close.index)


def is_three_black_crows(
    open_: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
) -> pd.Series:
    """三黑鸦（趋势延续/反转）。TA-Lib CDL3BLACKCROWS。"""
    o_a, h_a, l_a, c_a = _ohlc_arrays(open_, high, low, close)
    result = _talib.CDL3BLACKCROWS(o_a, h_a, l_a, c_a)
    return pd.Series(result == -100, index=close.index)
