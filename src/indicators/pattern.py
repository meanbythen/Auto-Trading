"""
K线形态识别：吞没、十字星、锤子、射击之星、早晨/黄昏之星等。

纯 pandas/numpy，零外部依赖。核心函数 detect_* 返回 bool Series，
和 Auto-Trading 已有的 detect_pinbar 风格一致。
"""

# ruff: noqa: E741  # o/h/l/c/v 单字母变量是K线标准命名
from __future__ import annotations

import pandas as pd


# ── 通用辅助 ─────────────────────────────────────────────────────────────────

def _body(open_: pd.Series, close: pd.Series) -> pd.Series:
    """实体（带正负）。close > open 为正阳线。"""
    return pd.to_numeric(close, errors="coerce") - pd.to_numeric(open_, errors="coerce")


def _upper_shadow(high: pd.Series, open_: pd.Series, close: pd.Series) -> pd.Series:
    """上影线长度。"""
    h = pd.to_numeric(high, errors="coerce")
    o = pd.to_numeric(open_, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")
    return h - pd.concat([o, c], axis=1).max(axis=1)


def _lower_shadow(low: pd.Series, open_: pd.Series, close: pd.Series) -> pd.Series:
    """下影线长度。"""
    l = pd.to_numeric(low, errors="coerce")
    o = pd.to_numeric(open_, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")
    return pd.concat([o, c], axis=1).min(axis=1) - l


def _range(high: pd.Series, low: pd.Series) -> pd.Series:
    """振幅。"""
    h = pd.to_numeric(high, errors="coerce")
    l = pd.to_numeric(low, errors="coerce")
    return (h - l).clip(lower=1e-9)


# ── 单根形态 ─────────────────────────────────────────────────────────────────

def is_bullish_engulfing(
    open_: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
) -> pd.Series:
    """看涨吞没：前一根阴线 + 当前阳线完全包住前一根实体。"""
    body = _body(open_, close)
    prev_body = body.shift(1)
    # 当前阳线 + 前一根阴线 + 当前实体 |当前阳线实体| > |前一根阴线实体|
    cur_cover = pd.to_numeric(open_, errors="coerce") < close
    prev_is_down = prev_body < 0
    # 当前收盘 > 前一根开盘 & 当前开盘 < 前一根收盘
    cur_close_above_prev_open = pd.to_numeric(close, errors="coerce") > open_.shift(1)
    cur_open_below_prev_close = pd.to_numeric(open_, errors="coerce") < close.shift(1)
    return cur_cover & prev_is_down & cur_close_above_prev_open & cur_open_below_prev_close


def is_bearish_engulfing(
    open_: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
) -> pd.Series:
    """看跌吞没：前一根阳线 + 当前阴线完全包住前一根实体。"""
    body = _body(open_, close)
    prev_body = body.shift(1)
    cur_down = pd.to_numeric(close, errors="coerce") < open_
    prev_is_up = prev_body > 0
    cur_close_below_prev_open = pd.to_numeric(close, errors="coerce") < open_.shift(1)
    cur_open_above_prev_close = pd.to_numeric(open_, errors="coerce") > close.shift(1)
    return cur_down & prev_is_up & cur_close_below_prev_open & cur_open_above_prev_close


def is_doji(
    open_: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    body_range_ratio: float = 0.1,
) -> pd.Series:
    """十字星：实体长度 < 振幅 × body_range_ratio。经典 0.1 可放宽到 0.2。"""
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
    """锤子线（长下影、短实体、上影短）。通常出现在下跌末端，看涨反转信号。"""
    body_abs = _body(open_, close).abs()
    upper = _upper_shadow(high, open_, close)
    lower = _lower_shadow(low, open_, close)
    range_ = _range(high, low)
    # 下影 ≥ 2× 实体
    long_lower = lower >= body_abs * shadow_body_ratio
    # 上影很短（相对振幅）
    short_upper = upper <= range_ * max_opposite_shadow_ratio
    # 实体偏上半部分
    return long_lower & short_upper & (body_abs > 0)


def is_shooting_star(
    open_: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    shadow_body_ratio: float = 2.0,
    max_opposite_shadow_ratio: float = 0.5,
) -> pd.Series:
    """射击之星（长上影、短实体、下影短）。上涨末端看跌反转信号。"""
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
    """早晨之星：三根组合（阴线 + 小实体 + 阳线）。看涨反转信号。

    形态：
      1. 第一根：阴线（close < open）
      2. 第二根：小实体（十字星级别），低点 < 第一根低点
      3. 第三根：阳线（close > open），收盘 ≈ 第一根实体一半以上
    """
    body = _body(open_, close)
    range_ = _range(high, low)
    body_abs = body.abs()
    is_small_body = body_abs <= range_ * body_range_ratio

    prev1_down = body.shift(2) < 0   # 第一根阴线
    prev2_small = is_small_body.shift(1)  # 第二根小实体
    cur_up = body > 0                 # 第三根阳线

    first_low = pd.to_numeric(low, errors="coerce").shift(2)
    second_low = pd.to_numeric(low, errors="coerce").shift(1)
    second_lower = second_low < first_low   # 第二根低点创新低

    first_open = pd.to_numeric(open_, errors="coerce").shift(2)
    first_close = pd.to_numeric(close, errors="coerce").shift(2)
    half_way = (first_open + first_close) / 2
    cur_above_half = pd.to_numeric(close, errors="coerce") > half_way

    return prev1_down & prev2_small & cur_up & second_lower & cur_above_half


def is_evening_star(
    open_: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    body_range_ratio: float = 0.1,
) -> pd.Series:
    """黄昏之星：三根组合（阳线 + 小实体 + 阴线）。看跌反转信号。"""
    body = _body(open_, close)
    range_ = _range(high, low)
    body_abs = body.abs()
    is_small_body = body_abs <= range_ * body_range_ratio

    prev1_up = body.shift(2) > 0
    prev2_small = is_small_body.shift(1)
    cur_down = body < 0

    first_high = pd.to_numeric(high, errors="coerce").shift(2)
    second_high = pd.to_numeric(high, errors="coerce").shift(1)
    second_higher = second_high > first_high

    first_open = pd.to_numeric(open_, errors="coerce").shift(2)
    first_close = pd.to_numeric(close, errors="coerce").shift(2)
    half_way = (first_open + first_close) / 2
    cur_below_half = pd.to_numeric(close, errors="coerce") < half_way

    return prev1_up & prev2_small & cur_down & second_higher & cur_below_half


def is_three_white_soldiers(
    open_: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
) -> pd.Series:
    """三白兵（三只白色上涨）：连续三根递增阳线，趋势延续信号。"""
    body = _body(open_, close)
    up = body > 0
    # 连续三根阳线
    three_up = up & up.shift(1) & up.shift(2)
    # 每根收盘都在前面那根收盘之上
    cur_above_prev = pd.to_numeric(close, errors="coerce") > close.shift(1)
    prev_above_prev2 = close.shift(1) > close.shift(2)
    # 每根开盘都在前一根实体中间以上
    cur_open_above_prev_body = pd.to_numeric(open_, errors="coerce") > (open_.shift(1) + close.shift(1)) / 2
    return three_up & cur_above_prev & prev_above_prev2 & cur_open_above_prev_body


def is_three_black_crows(
    open_: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
) -> pd.Series:
    """三黑鸦（三只黑色下跌）：连续三根递减阴线。趋势延续或反转。"""
    body = _body(open_, close)
    down = body < 0
    three_down = down & down.shift(1) & down.shift(2)
    cur_below_prev = pd.to_numeric(close, errors="coerce") < close.shift(1)
    prev_below_prev2 = close.shift(1) < close.shift(2)
    cur_open_below_prev_body = pd.to_numeric(open_, errors="coerce") < (open_.shift(1) + close.shift(1)) / 2
    return three_down & cur_below_prev & prev_below_prev2 & cur_open_below_prev_body
