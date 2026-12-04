"""
indicators 包的基础设施。

功能：统一的列检查、滚动统计、指数加权等底层 helper。
原理：全部纯 pandas/numpy，零外部依赖。

TA-Lib 在 .venv 必装（0.8.3），所有上层模块直接 import `_talib`。
"""

from __future__ import annotations

from typing import Iterable

import numpy as np
import pandas as pd
import talib as _talib  # noqa: F401  # 供同包 basic/trend/stochastic/channel/pattern 模块 re-export


def require_columns(df: pd.DataFrame, required: Iterable[str]) -> None:
    """检查 DataFrame 是否有所需列；缺就抛 ValueError，比静默 NaN 更安全。"""
    missing = set(str(c) for c in required) - set(df.columns)
    if missing:
        raise ValueError(f"K线缺少列: {sorted(missing)}")


def numpify(series: pd.Series) -> np.ndarray:
    """把 Series 转成 float64 ndarray，NaN 保留。"""
    s = pd.to_numeric(series, errors="coerce")
    return s.to_numpy(dtype=np.float64, na_value=np.nan, copy=False)


def ewma(series: pd.Series, span: int) -> pd.Series:
    """指数加权移动平均（EMA）。span 越大越平滑。

    adjust=False 等价于传统 EMA（第一个值用 close 本身，不是 SMA）。
    """
    return pd.to_numeric(series, errors="coerce").ewm(span=int(span), adjust=False).mean()


def rolling_z(series: pd.Series, window: int) -> pd.Series:
    """滚动 Z 分：(x - rolling_mean) / rolling_std。std=0 时返回 NaN。"""
    s = pd.to_numeric(series, errors="coerce")
    mean = s.rolling(window, min_periods=window).mean()
    std = s.rolling(window, min_periods=window).std()
    return (s - mean) / std.replace(0.0, np.nan)


def rolling_rank_pct(series: pd.Series, window: int) -> pd.Series:
    """滚动百分位排名：当前值在最近 window 根里的位置（0~1 之间）。"""
    s = pd.to_numeric(series, errors="coerce")

    def _rank_pct(window_vals: np.ndarray) -> float:
        if np.isnan(window_vals).all():
            return np.nan
        cleaned = window_vals[~np.isnan(window_vals)]
        if cleaned.size == 0:
            return np.nan
        current = cleaned[-1]
        # 有多少比例 ≤ current
        return float(np.sum(cleaned <= current) / cleaned.size)

    return s.rolling(window, min_periods=window).apply(_rank_pct, raw=True)


def rolling_slope(series: pd.Series, window: int) -> pd.Series:
    """滚动线性回归斜率。纯 numpy 实现，比 rolling.apply 快。"""
    s = pd.to_numeric(series, errors="coerce")
    x = np.arange(float(window))
    x_mean = x.mean()
    x_var = ((x - x_mean) ** 2).sum()
    if x_var == 0:
        return pd.Series(np.nan, index=s.index)

    def _slope(y_window: np.ndarray) -> float:
        if np.isnan(y_window).all():
            return np.nan
        if np.any(np.isnan(y_window)):
            return np.nan
        y_mean = y_window.mean()
        cov = ((x - x_mean) * (y_window - y_mean)).sum()
        return cov / x_var

    return s.rolling(window, min_periods=window).apply(_slope, raw=True)


def rolling_rsquare(series: pd.Series, window: int) -> pd.Series:
    """滚动线性回归 R²（拟合度）。0=完全不拟合，1=完美直线。"""
    s = pd.to_numeric(series, errors="coerce")
    x = np.arange(float(window))
    x_mean = x.mean()
    x_var = ((x - x_mean) ** 2).sum()
    if x_var == 0:
        return pd.Series(np.nan, index=s.index)

    def _rsquare(y_window: np.ndarray) -> float:
        if np.isnan(y_window).all() or np.any(np.isnan(y_window)):
            return np.nan
        y_mean = y_window.mean()
        cov = ((x - x_mean) * (y_window - y_mean)).sum()
        slope = cov / x_var
        intercept = y_mean - slope * x_mean
        pred = slope * x + intercept
        ss_res = ((y_window - pred) ** 2).sum()
        ss_tot = ((y_window - y_mean) ** 2).sum()
        if ss_tot == 0:
            return np.nan
        return float(1.0 - ss_res / ss_tot)

    return s.rolling(window, min_periods=window).apply(_rsquare, raw=True)


def rolling_residual(series: pd.Series, window: int) -> pd.Series:
    """滚动线性回归残差：最后一个点的实际值 - 回归预测值。正值=高于趋势线。"""
    s = pd.to_numeric(series, errors="coerce")
    x = np.arange(float(window))
    x_mean = x.mean()
    x_var = ((x - x_mean) ** 2).sum()
    if x_var == 0:
        return pd.Series(np.nan, index=s.index)

    def _resi(y_window: np.ndarray) -> float:
        if np.isnan(y_window).all() or np.any(np.isnan(y_window)):
            return np.nan
        y_mean = y_window.mean()
        cov = ((x - x_mean) * (y_window - y_mean)).sum()
        slope = cov / x_var
        intercept = y_mean - slope * x_mean
        predicted = slope * x[-1] + intercept
        return float(y_window[-1] - predicted)

    return s.rolling(window, min_periods=window).apply(_resi, raw=True)


def rolling_corr(s1: pd.Series, s2: pd.Series, window: int) -> pd.Series:
    """两个序列的滚动 Pearson 相关系数。"""
    a = pd.to_numeric(s1, errors="coerce")
    b = pd.to_numeric(s2, errors="coerce")
    return a.rolling(window, min_periods=window).corr(b)


def rolling_decay_linear(series: pd.Series, window: int) -> pd.Series:
    """线性衰减加权均值：近期权重更大。

    权重 = [w, w-1, ..., 1]，归一化后乘 rolling 窗口。
    """
    s = pd.to_numeric(series, errors="coerce")
    weights = np.arange(window, 0, -1, dtype=np.float64)
    denom = weights.sum()

    def _decay(window_vals: np.ndarray) -> float:
        if np.isnan(window_vals).all() or np.any(np.isnan(window_vals)):
            return np.nan
        return float((window_vals * weights).sum() / denom)

    return s.rolling(window, min_periods=window).apply(_decay, raw=True)


def rolling_cov(s1: pd.Series, s2: pd.Series, window: int) -> pd.Series:
    """滚动协方差。"""
    a = pd.to_numeric(s1, errors="coerce")
    b = pd.to_numeric(s2, errors="coerce")
    return a.rolling(window, min_periods=window).cov(b)


def rolling_delta(series: pd.Series, n: int) -> pd.Series:
    """差分：当前值 - n 根前的值。等价于 ts_delta。"""
    s = pd.to_numeric(series, errors="coerce")
    return s - s.shift(int(n))


def rolling_quantile(series: pd.Series, window: int, q: float) -> pd.Series:
    """滚动分位数。q=0.5 是中位数，q=0.9 是 90% 分位。"""
    s = pd.to_numeric(series, errors="coerce")
    return s.rolling(window, min_periods=window).quantile(q)


def rolling_product(series: pd.Series, window: int) -> pd.Series:
    """滚动乘积（复利累计效果）。"""
    s = pd.to_numeric(series, errors="coerce")
    return s.rolling(window, min_periods=window).apply(np.prod, raw=True)


def rolling_argmax(series: pd.Series, window: int) -> pd.Series:
    """滚动最大值位置（1-based：最后一根位置为 window）。"""
    s = pd.to_numeric(series, errors="coerce")

    def _amax(window_vals: np.ndarray) -> float:
        if np.isnan(window_vals).all():
            return np.nan
        return float(np.nanargmax(window_vals) + 1)

    return s.rolling(window, min_periods=window).apply(_amax, raw=True)


def rolling_argmin(series: pd.Series, window: int) -> pd.Series:
    """滚动最小值位置（1-based）。"""
    s = pd.to_numeric(series, errors="coerce")

    def _amin(window_vals: np.ndarray) -> float:
        if np.isnan(window_vals).all():
            return np.nan
        return float(np.nanargmin(window_vals) + 1)

    return s.rolling(window, min_periods=window).apply(_amin, raw=True)


def rolling_delay(series: pd.Series, n: int) -> pd.Series:
    """固定窗口延迟值：返回 n 根前的序列。等价于 ts_delay。"""
    return pd.to_numeric(series, errors="coerce").shift(int(n))
