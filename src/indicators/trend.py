"""
趋势类指标：ADX、+DI/-DI、CCI。

全部走 TA-Lib（.venv 已装 0.8.3）。TA-Lib CCI 固定 constant=0.015，
非标准 constant 时 fallback 自实现。
"""

# ruff: noqa: E741  # h/l/c 单字母变量是趋势指标标准命名
from __future__ import annotations

import numpy as np
import pandas as pd

from ._base import _talib


# ── ADX / DMI 体系 ──────────────────────────────────────────────────────────

def plus_di(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 14,
) -> pd.Series:
    """方向指标 +DI（上升方向强度）。"""
    h = pd.to_numeric(high, errors="coerce")
    l = pd.to_numeric(low, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")
    arr = _talib.PLUS_DI(h.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                         l.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                         c.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                         int(period))
    return pd.Series(arr, index=close.index)


def minus_di(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 14,
) -> pd.Series:
    """方向指标 -DI（下降方向强度）。"""
    h = pd.to_numeric(high, errors="coerce")
    l = pd.to_numeric(low, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")
    arr = _talib.MINUS_DI(h.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                          l.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                          c.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                          int(period))
    return pd.Series(arr, index=close.index)


def dx(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 14,
) -> pd.Series:
    """方向运动指数 DX = 100 × |+DI - -DI| / (+DI + -DI)。"""
    h = pd.to_numeric(high, errors="coerce")
    l = pd.to_numeric(low, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")
    arr = _talib.DX(h.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                    l.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                    c.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                    int(period))
    return pd.Series(arr, index=close.index)


def adx(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 14,
) -> pd.Series:
    """ADX：DX 的 Wilder 平滑。衡量趋势强度，不区分方向。"""
    h = pd.to_numeric(high, errors="coerce")
    l = pd.to_numeric(low, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")
    arr = _talib.ADX(h.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                     l.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                     c.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                     int(period))
    return pd.Series(arr, index=close.index)


def adx_three(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 14,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """一次算齐 (ADX, +DI, -DI) — 三次 TA-Lib 调用。"""
    h = pd.to_numeric(high, errors="coerce")
    l = pd.to_numeric(low, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")
    h_a = h.to_numpy(dtype=np.float64, na_value=np.nan, copy=False)
    l_a = l.to_numpy(dtype=np.float64, na_value=np.nan, copy=False)
    c_a = c.to_numpy(dtype=np.float64, na_value=np.nan, copy=False)
    adx_arr = _talib.ADX(h_a, l_a, c_a, int(period))
    pdi_arr = _talib.PLUS_DI(h_a, l_a, c_a, int(period))
    mdi_arr = _talib.MINUS_DI(h_a, l_a, c_a, int(period))
    idx = close.index
    return (pd.Series(adx_arr, index=idx),
            pd.Series(pdi_arr, index=idx),
            pd.Series(mdi_arr, index=idx))


# ── CCI ──────────────────────────────────────────────────────────────────────

def cci(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 20,
    constant: float = 0.015,
) -> pd.Series:
    """商品通道指数 CCI。

    TA-Lib 固定 constant=0.015（Lambert 经典值）。非标准 constant 时自实现。
    """
    h = pd.to_numeric(high, errors="coerce")
    l = pd.to_numeric(low, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")
    if float(constant) == 0.015:
        arr = _talib.CCI(h.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                         l.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                         c.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
                         int(period))
        return pd.Series(arr, index=close.index)
    # ── fallback：支持自定义 constant ──
    tp = (h + l + c) / 3.0
    sma_tp = tp.rolling(int(period), min_periods=period).mean()
    mad = tp.rolling(int(period), min_periods=period).apply(
        lambda x: float(np.nanmean(np.abs(x - np.nanmean(x)))), raw=True
    )
    denom = float(constant) * mad
    return (tp - sma_tp) / denom.replace(0.0, np.nan)
