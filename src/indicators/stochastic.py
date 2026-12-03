"""
Stochastic Oscillator (KDJ)。

纯 pandas/numpy，零外部依赖。口径与 TA-Lib 一致。
"""

# ruff: noqa: E741  # h/l/c 单字母变量是KDJ标准命名
from __future__ import annotations

import numpy as np
import pandas as pd



def stochastic(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    fastk_period: int = 14,
    slowk_period: int = 3,
    slowd_period: int = 3,
) -> tuple[pd.Series, pd.Series]:
    """随机指标 KDJ。

    %K = (close - lowest_low) / (highest_high - lowest_low) × 100    （rolling 14）
    %K_smooth = SMA(%K, slowk_period)                                （rolling 3）
    %D = SMA(%K_smooth, slowd_period)                                （rolling 3）
    J = 3 × %K_smooth - 2 × %D

    经典阈值：%K > 80 超买，%K < 20 超卖。
    slowk/slowd 传统上用 3，形成 KDJ 三个字母的 K 和 D。
    """
    h = pd.to_numeric(high, errors="coerce")
    l = pd.to_numeric(low, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")

    # Rolling min/max
    lowest_low = l.rolling(int(fastk_period), min_periods=fastk_period).min()
    highest_high = h.rolling(int(fastk_period), min_periods=fastk_period).max()
    range_ = (highest_high - lowest_low).replace(0.0, np.nan)

    k_raw = 100.0 * (c - lowest_low) / range_
    k_smooth = k_raw.rolling(int(slowk_period), min_periods=slowk_period).mean()
    d_line = k_smooth.rolling(int(slowd_period), min_periods=slowd_period).mean()

    return k_smooth, d_line


def stoch_fast(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    fastk_period: int = 14,
    fastd_period: int = 3,
) -> tuple[pd.Series, pd.Series]:
    """Fast Stochastic：%K 直接是 (close-L)/(H-L)×100，无 slowk 平滑。"""
    h = pd.to_numeric(high, errors="coerce")
    l = pd.to_numeric(low, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")
    lowest_low = l.rolling(int(fastk_period), min_periods=fastk_period).min()
    highest_high = h.rolling(int(fastk_period), min_periods=fastk_period).max()
    range_ = (highest_high - lowest_low).replace(0.0, np.nan)
    k = 100.0 * (c - lowest_low) / range_
    d = k.rolling(int(fastd_period), min_periods=fastd_period).mean()
    return k, d


def stochrsi(
    close: pd.Series,
    rsi_period: int = 14,
    stoch_period: int = 14,
    k_smooth: int = 3,
    d_smooth: int = 3,
) -> tuple[pd.Series, pd.Series]:
    """Stochastic RSI：对 RSI 本身算 Stochastic，比纯 RSI 更敏感。

    RSI 先算，然后把 RSI 当作 close，算 stoch。0-1 之间（不是 0-100）。
    """
    from .basic import rsi as _rsi
    r = _rsi(close, rsi_period)
    low_r = r.rolling(int(stoch_period), min_periods=stoch_period).min()
    high_r = r.rolling(int(stoch_period), min_periods=stoch_period).max()
    range_ = (high_r - low_r).replace(0.0, np.nan)
    k_raw = (r - low_r) / range_
    k = k_raw.rolling(int(k_smooth), min_periods=k_smooth).mean()
    d = k.rolling(int(d_smooth), min_periods=d_smooth).mean()
    return k, d


def kdj(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    fastk_period: int = 14,
    slowk_period: int = 3,
    slowd_period: int = 3,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """KDJ 完整版本：返回 (K, D, J)。J = 3K - 2D。"""
    k, d = stochastic(high, low, close, fastk_period, slowk_period, slowd_period)
    j = 3.0 * k - 2.0 * d
    return k, d, j
