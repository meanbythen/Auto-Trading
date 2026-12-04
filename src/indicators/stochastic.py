"""
Stochastic Oscillator (KDJ) 家族。

stochastic / stoch_fast / stochrsi 走 TA-Lib（.venv 已装 0.8.3）。
kdj（含 J 线）TA-Lib 无，纯自实现。

注意：TA-Lib STOCHRSI 返回 0-100 尺度（和 RSI 同量纲）。
"""

# ruff: noqa: E741  # h/l/c 单字母变量是KDJ标准命名
from __future__ import annotations

import numpy as np
import pandas as pd

from ._base import _talib


def stochastic(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    fastk_period: int = 14,
    slowk_period: int = 3,
    slowd_period: int = 3,
) -> tuple[pd.Series, pd.Series]:
    """随机指标 KDJ — (slow K, slow D)。"""
    h = pd.to_numeric(high, errors="coerce")
    l = pd.to_numeric(low, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")
    k_arr, d_arr = _talib.STOCH(
        h.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
        l.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
        c.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
        fastk_period=int(fastk_period),
        slowk_period=int(slowk_period),
        slowk_matype=0,  # SMA
        slowd_period=int(slowd_period),
        slowd_matype=0,
    )
    idx = close.index
    return pd.Series(k_arr, index=idx), pd.Series(d_arr, index=idx)


def stoch_fast(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    fastk_period: int = 14,
    fastd_period: int = 3,
) -> tuple[pd.Series, pd.Series]:
    """Fast Stochastic — (raw %K, %D)，无 slowk 平滑。"""
    h = pd.to_numeric(high, errors="coerce")
    l = pd.to_numeric(low, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")
    k_arr, d_arr = _talib.STOCHF(
        h.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
        l.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
        c.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
        fastk_period=int(fastk_period),
        fastd_period=int(fastd_period),
        fastd_matype=0,
    )
    idx = close.index
    return pd.Series(k_arr, index=idx), pd.Series(d_arr, index=idx)


def stochrsi(
    close: pd.Series,
    rsi_period: int = 14,
    stoch_period: int = 14,
    k_smooth: int = 3,
    d_smooth: int = 3,
) -> tuple[pd.Series, pd.Series]:
    """Stochastic RSI。TA-Lib 版本返回 0-100 尺度（和 RSI 同量纲）。"""
    s = pd.to_numeric(close, errors="coerce")
    k_arr, d_arr = _talib.STOCHRSI(
        s.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
        timeperiod=int(rsi_period),
        fastk_period=int(stoch_period),
        fastd_period=int(k_smooth),
        fastd_matype=0,
    )
    # TA-Lib STOCHRSI 的第三/第四个参数顺序是 fastk_period / fastd_period
    # 正好对应我们的 stoch_period / k_smooth，d_smooth 参数在 TA-Lib 里没暴露
    idx = close.index
    return pd.Series(k_arr, index=idx), pd.Series(d_arr, index=idx)


def kdj(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    fastk_period: int = 14,
    slowk_period: int = 3,
    slowd_period: int = 3,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """KDJ 完整版本：(K, D, J)。J = 3K - 2D。TA-Lib 无此衍生品。"""
    k, d = stochastic(high, low, close, fastk_period, slowk_period, slowd_period)
    j = 3.0 * k - 2.0 * d
    return k, d, j
