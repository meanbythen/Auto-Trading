"""
基础技术指标：RSI、Momentum、ROC、OBV、William's %R、Chaikin A/D、典型价格。

全部走 TA-Lib（.venv 已装 0.8.3）。TA-Lib 无的衍生品（rsi_rolling_mean / obv_slope）保留自实现。
"""

# ruff: noqa: E741  # o/h/l/c/v 单字母变量是量化标准命名
from __future__ import annotations

import numpy as np
import pandas as pd

from ._base import _talib


# ── RSI ──────────────────────────────────────────────────────────────────────

def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """相对强弱指标（Wilder 平滑法）。"""
    s = pd.to_numeric(close, errors="coerce")
    arr = _talib.RSI(s.to_numpy(dtype=np.float64, na_value=np.nan, copy=False), int(period))
    return pd.Series(arr, index=close.index)


def rsi_rolling_mean(close: pd.Series, period: int = 14) -> pd.Series:
    """Rolling Mean 版本 RSI（对比用，非标准 Wilder；TA-Lib 无此变体）。"""
    s = pd.to_numeric(close, errors="coerce")
    delta = s.diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    avg_gain = gain.rolling(period, min_periods=period).mean()
    avg_loss = loss.rolling(period, min_periods=period).mean()
    start = period
    if start < len(avg_gain):
        for i in range(start + 1, len(avg_gain)):
            avg_gain.iloc[i] = (avg_gain.iloc[i - 1] * (period - 1) + gain.iloc[i]) / period
            avg_loss.iloc[i] = (avg_loss.iloc[i - 1] * (period - 1) + loss.iloc[i]) / period
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    return 100.0 - (100.0 / (1.0 + rs))


# ── 动量类 ────────────────────────────────────────────────────────────────────

def momentum(close: pd.Series, period: int = 10) -> pd.Series:
    """动量：当前收盘价 - period 根前收盘价。"""
    s = pd.to_numeric(close, errors="coerce")
    arr = _talib.MOM(s.to_numpy(dtype=np.float64, na_value=np.nan, copy=False), int(period))
    return pd.Series(arr, index=close.index)


def rate_of_change(close: pd.Series, period: int = 10) -> pd.Series:
    """变化率：(close / close[period] - 1) × 100。"""
    s = pd.to_numeric(close, errors="coerce")
    arr = _talib.ROC(s.to_numpy(dtype=np.float64, na_value=np.nan, copy=False), int(period))
    return pd.Series(arr, index=close.index)


# ── OBV ──────────────────────────────────────────────────────────────────────

def obv(close: pd.Series, volume: pd.Series) -> pd.Series:
    """能量潮：涨跌方向 × 成交量 的累计和。"""
    c = pd.to_numeric(close, errors="coerce")
    v = pd.to_numeric(volume, errors="coerce").fillna(0)
    arr = _talib.OBV(c.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                     v.to_numpy(dtype=np.float64, na_value=np.nan, copy=False))
    return pd.Series(arr, index=close.index)


def obv_slope(close: pd.Series, volume: pd.Series, period: int = 20) -> pd.Series:
    """OBV 斜率：近 period 根的 OBV 变化量 / 同期总成交量。TA-Lib 无此衍生品。"""
    c = pd.to_numeric(close, errors="coerce")
    v = pd.to_numeric(volume, errors="coerce").fillna(0)
    direction = np.sign(c.diff()).fillna(0.0)
    obv_curve = (direction * v).cumsum()
    return (obv_curve - obv_curve.shift(period)) / v.rolling(period, min_periods=period).sum().replace(0.0, np.nan)


# ── Williams %R ───────────────────────────────────────────────────────────────

def williams_r(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 14,
) -> pd.Series:
    """Williams %R：(period_high - close) / (period_high - period_low) × -100。"""
    h = pd.to_numeric(high, errors="coerce")
    l = pd.to_numeric(low, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")
    arr = _talib.WILLR(h.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                       l.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                       c.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                       int(period))
    return pd.Series(arr, index=close.index)


# ── Chaikin A/D Line ──────────────────────────────────────────────────────────

def chaikin_ad(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    volume: pd.Series,
) -> pd.Series:
    """Chaikin Accumulation/Distribution 能量线。"""
    h = pd.to_numeric(high, errors="coerce")
    l = pd.to_numeric(low, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")
    v = pd.to_numeric(volume, errors="coerce").fillna(0)
    arr = _talib.AD(h.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                    l.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                    c.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                    v.to_numpy(dtype=np.float64, na_value=np.nan, copy=False))
    return pd.Series(arr, index=close.index)


# ── 辅助：典型价格 ───────────────────────────────────────────────────────────

def typical_price(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    """典型价格 = (high + low + close) / 3。"""
    h = pd.to_numeric(high, errors="coerce")
    l = pd.to_numeric(low, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")
    arr = _talib.TYPPRICE(h.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                          l.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                          c.to_numpy(dtype=np.float64, na_value=np.nan, copy=False))
    return pd.Series(arr, index=close.index)
