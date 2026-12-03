"""
基础技术指标：RSI、Momentum、ROC、OBV、William's %R。

纯 pandas/numpy，零外部依赖。每个函数接收 Series 返回 Series，全纯函数。
"""

# ruff: noqa: E741  # o/h/l/c/v 单字母变量是量化标准命名
from __future__ import annotations

import numpy as np
import pandas as pd



# ── RSI ──────────────────────────────────────────────────────────────────────

def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """相对强弱指标（Wilder 平滑法，与 TA-Lib 口径一致）。

    RSI = 100 - 100 / (1 + avg_gain / avg_loss)
    avg_gain / avg_loss 用 Wilder 指数平滑（alpha = 1/period），不是简单 rolling mean。

    0 < RSI < 100。R > 70 超买，R < 30 超卖（经典阈值，不是铁律）。
    """
    s = pd.to_numeric(close, errors="coerce")
    delta = s.diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    # Wilder 平滑：ewm(alpha=1/period) 等价于 span = 2*period - 1
    alpha = 1.0 / max(1, int(period))
    avg_gain = gain.ewm(alpha=alpha, adjust=False).mean()
    avg_loss = loss.ewm(alpha=alpha, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    return 100.0 - (100.0 / (1.0 + rs))


def rsi_rolling_mean(close: pd.Series, period: int = 14) -> pd.Series:
    """Rolling Mean 版本 RSI（因子目录里已有的实现，保留供对比）。"""
    s = pd.to_numeric(close, errors="coerce")
    delta = s.diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    # 预热用 rolling mean，之后用 Wilder 平滑
    avg_gain = gain.rolling(period, min_periods=period).mean()
    avg_loss = loss.rolling(period, min_periods=period).mean()
    # Wilder 从第 period 根开始接着平滑
    start = period
    if start < len(avg_gain):
        for i in range(start + 1, len(avg_gain)):
            avg_gain.iloc[i] = (avg_gain.iloc[i - 1] * (period - 1) + gain.iloc[i]) / period
            avg_loss.iloc[i] = (avg_loss.iloc[i - 1] * (period - 1) + loss.iloc[i]) / period
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    return 100.0 - (100.0 / (1.0 + rs))


# ── 动量类 ────────────────────────────────────────────────────────────────────

def momentum(close: pd.Series, period: int = 10) -> pd.Series:
    """动量：当前收盘价 - period 根前收盘价。正值=上涨动量，负值=下跌。"""
    s = pd.to_numeric(close, errors="coerce")
    return s - s.shift(int(period))


def rate_of_change(close: pd.Series, period: int = 10) -> pd.Series:
    """变化率：(close / close[period] - 1) × 100。和动量口径不同，适合水平尺度不同的品种比较。"""
    s = pd.to_numeric(close, errors="coerce")
    return (s / s.shift(int(period)) - 1.0) * 100.0


# ── OBV ──────────────────────────────────────────────────────────────────────

def obv(close: pd.Series, volume: pd.Series) -> pd.Series:
    """能量潮：涨跌方向×成交量 的累计和。

    direction = sign(close.diff())。上一根涨 +volume，跌 -volume。
    """
    c = pd.to_numeric(close, errors="coerce")
    v = pd.to_numeric(volume, errors="coerce").fillna(0)
    direction = np.sign(c.diff()).fillna(0.0)
    return (direction * v).cumsum()


def obv_slope(close: pd.Series, volume: pd.Series, period: int = 20) -> pd.Series:
    """OBV 斜率：近 period 根的 OBV 变化量 / 同期总成交量。衡量资金净流入强度。"""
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
    """Williams %R：(period_high - close) / (period_high - period_low) × -100。

    和 Stochastic %K 逻辑相同，只是取负号且范围 -100~0。
    接近 0 = 超买，接近 -100 = 超卖。
    """
    h = pd.to_numeric(high, errors="coerce")
    l = pd.to_numeric(low, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")
    period_high = h.rolling(period, min_periods=period).max()
    period_low = l.rolling(period, min_periods=period).min()
    range_ = (period_high - period_low).replace(0.0, np.nan)
    return (period_high - c) / range_ * -100.0


# ── Chaikin A/D Line ──────────────────────────────────────────────────────────

def chaikin_ad(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    volume: pd.Series,
) -> pd.Series:
    """Chaikin Accumulation/Distribution 能量线（累计）。

    每根贡献 = volume × [(close-low) - (high-close)] / (high-low)
    即把成交量按收盘在振幅中的位置加权累计。
    """
    h = pd.to_numeric(high, errors="coerce")
    l = pd.to_numeric(low, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")
    v = pd.to_numeric(volume, errors="coerce").fillna(0)
    range_ = (h - l).replace(0.0, np.nan)
    clv = ((c - l) - (h - c)) / range_  # Close Location Value, -1 ~ +1
    return (clv * v).cumsum()


# ── 辅助：典型价格 ───────────────────────────────────────────────────────────

def typical_price(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    """典型价格 = (high + low + close) / 3。CCI、Keltner 等用。"""
    return (pd.to_numeric(high, errors="coerce") +
            pd.to_numeric(low, errors="coerce") +
            pd.to_numeric(close, errors="coerce")) / 3.0
