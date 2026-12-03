"""
时间序列因子算子：ts_delay, ts_rank, ts_slope, ts_corr 等 20+ 个。

全部是薄包装，底层实现在 _base.py。这里只做函数签名适配 + 统一命名空间，
方便 factor/expression.py 直接 `from src.indicators.timeseries import ts_rank`。

设计说明：VnPy 用 polars + sliding_window_view 做向量化；我们用纯 pandas 
rolling.apply。rolling.apply 在大窗口上慢，正确性优先，后续瓶颈再优化。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from ._base import (
    rolling_argmax,
    rolling_argmin,
    rolling_corr,
    rolling_cov,
    rolling_decay_linear,
    rolling_delay,
    rolling_product,
    rolling_rank_pct,
    rolling_residual,
    rolling_rsquare,
    rolling_slope,
    rolling_delta,
)


# ── 基础窗口 ─────────────────────────────────────────────────────────────────

def ts_delay(series: pd.Series, window: int) -> pd.Series:
    """取 window 根前的值。等价于 series.shift(window)。"""
    return rolling_delay(series, window)


def ts_min(series: pd.Series, window: int) -> pd.Series:
    """滚动窗口内最小值。"""
    s = pd.to_numeric(series, errors="coerce")
    return s.rolling(int(window), min_periods=window).min()


def ts_max(series: pd.Series, window: int) -> pd.Series:
    """滚动窗口内最大值。"""
    s = pd.to_numeric(series, errors="coerce")
    return s.rolling(int(window), min_periods=window).max()


def ts_sum(series: pd.Series, window: int) -> pd.Series:
    """滚动窗口求和。"""
    s = pd.to_numeric(series, errors="coerce")
    return s.rolling(int(window), min_periods=window).sum()


def ts_mean(series: pd.Series, window: int) -> pd.Series:
    """滚动窗口均值。"""
    s = pd.to_numeric(series, errors="coerce")
    return s.rolling(int(window), min_periods=window).mean()


def ts_std(series: pd.Series, window: int) -> pd.Series:
    """滚动窗口标准差（样本标准差 ddof=1，pandas 默认）。"""
    s = pd.to_numeric(series, errors="coerce")
    return s.rolling(int(window), min_periods=window).std()


def ts_var(series: pd.Series, window: int) -> pd.Series:
    """滚动窗口方差。"""
    s = pd.to_numeric(series, errors="coerce")
    return s.rolling(int(window), min_periods=window).var()


# ── 排名 / 极值位置 ───────────────────────────────────────────────────────────

def ts_rank(series: pd.Series, window: int) -> pd.Series:
    """滚动百分位排名：当前值在最近 window 根里的位置（0~1 之间）。

    接近 1.0 = 历史高位，接近 0.0 = 历史低位。因子构造里大量用到。
    """
    return rolling_rank_pct(series, window)


def ts_argmax(series: pd.Series, window: int) -> pd.Series:
    """窗口内最大值出现的位置（1-based：最大值在窗口末尾返回 window）。"""
    return rolling_argmax(series, window)


def ts_argmin(series: pd.Series, window: int) -> pd.Series:
    """窗口内最小值出现的位置（1-based）。"""
    return rolling_argmin(series, window)


def ts_quantile(series: pd.Series, window: int, quantile: float) -> pd.Series:
    """滚动分位数。quantile=0.5 是中位数，0.9 是 90% 分位。"""
    s = pd.to_numeric(series, errors="coerce")
    return s.rolling(int(window), min_periods=window).quantile(float(quantile))


# ── 回归类 ────────────────────────────────────────────────────────────────────

def ts_slope(series: pd.Series, window: int) -> pd.Series:
    """滚动线性回归斜率。正值=上升趋势，正值大=趋势速度快。"""
    return rolling_slope(series, window)


def ts_rsquare(series: pd.Series, window: int) -> pd.Series:
    """滚动线性回归 R²（拟合度）。0=完全不拟合（随机游走），1=完美直线。
    衡量趋势"稳定性"：同样斜率，R² 越高说明趋势越纯粹。
    """
    return rolling_rsquare(series, window)


def ts_resi(series: pd.Series, window: int) -> pd.Series:
    """滚动线性回归残差：最后一个点 - 回归预测值。

    正值 = 价格在趋势线上方（可能超涨）；负值 = 下方（可能超跌）。
    因子构造里用于"趋势偏离度"因子。
    """
    return rolling_residual(series, window)


# ── 相关性 / 协方差 ───────────────────────────────────────────────────────────

def ts_corr(series1: pd.Series, series2: pd.Series, window: int) -> pd.Series:
    """两序列的滚动 Pearson 相关系数。常用作量价背离检测。"""
    return rolling_corr(series1, series2, window)


def ts_cov(series1: pd.Series, series2: pd.Series, window: int) -> pd.Series:
    """滚动协方差。也可以从 ts_corr × ts_std(s1) × ts_std(s2) 算。"""
    return rolling_cov(series1, series2, window)


# ── 其他 ─────────────────────────────────────────────────────────────────────

def ts_delta(series: pd.Series, window: int) -> pd.Series:
    """差分：当前值 - window 根前的值。等价于 series - series.shift(window)。"""
    return rolling_delta(series, window)


def ts_decay_linear(series: pd.Series, window: int) -> pd.Series:
    """线性衰减加权均值：近期权重更大（权重 w, w-1, ..., 1 归一化）。

    和 EMA 类似但权重函数不同。EMA 用指数衰减，这里是线性。
    """
    return rolling_decay_linear(series, window)


def ts_product(series: pd.Series, window: int) -> pd.Series:
    """滚动乘积。常用于 (1+r) 的复利累计效果。"""
    return rolling_product(series, window)


# ── 截面算子（单品种退化版） ───────────────────────────────────────────────────
# VnPy 的 cs_rank / cs_standardize 是多品种截面操作；单品种期货上退化为
# 时序滚动版本，但提供统一入口让多品种扩展时不用改上层调用。

def rank(series: pd.Series) -> pd.Series:
    """截面排名（多品种时对同一交易日的所有品种排名；单品种时等于 rank(pct=True)）。

    单品种期货场景下直接用 pandas 内置 rank。
    """
    return pd.to_numeric(series, errors="coerce").rank(pct=True)


def log(series: pd.Series) -> pd.Series:
    """自然对数。VnPy math_function.log 的对应。"""
    s = pd.to_numeric(series, errors="coerce")
    return pd.Series(np.log(s), index=s.index)


def abs_(series: pd.Series) -> pd.Series:
    """绝对值。"""
    return pd.to_numeric(series, errors="coerce").abs()


def sign(series: pd.Series) -> pd.Series:
    """符号函数：正值 +1，负值 -1，零 0。"""
    s = pd.to_numeric(series, errors="coerce")
    return pd.Series(np.sign(s), index=s.index)


def delta(series: pd.Series, n: int = 1) -> pd.Series:
    """差分的别名，方便因子表达式书写：delta(close, 1)。"""
    return rolling_delta(series, n)
