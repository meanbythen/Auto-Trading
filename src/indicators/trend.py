"""
趋势类指标：ADX、+DI/-DI、CCI。

纯 pandas/numpy，零外部依赖。ADX 用 Wilder 递归平滑，口径与 TA-Lib 一致。
"""

# ruff: noqa: E741  # h/l/c 单字母变量是趋势指标标准命名
from __future__ import annotations

import numpy as np
import pandas as pd

from ._base import ewma, numpify


# ── ADX / DMI 体系 ──────────────────────────────────────────────────────────

def _wilders_smooth(series: pd.Series, period: int) -> pd.Series:
    """Wilder 递归平滑。alpha = 1/period。ewm(alpha=1/period, adjust=False) 等价。"""
    return ewma(series, period)


def _true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    """真实波幅 TR = max(H-L, |H-prevC|, |L-prevC|)。"""
    h = numpify(high)
    l = numpify(low)
    c = numpify(close)
    prev_c = np.empty_like(c)
    prev_c[0] = np.nan
    prev_c[1:] = c[:-1]
    tr = np.fmax(h - l, np.fmax(np.abs(h - prev_c), np.abs(l - prev_c)))
    return pd.Series(tr, index=close.index)


def plus_di(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 14,
) -> pd.Series:
    """方向指标 +DI（上升方向强度）。

    计算链：
      1. UP_move / DOWN_move：方向差额
      2. +DM / -DM：方向运动（只取正差额，负值归零）
      3. +DI = 100 × Wilder(+DM) / Wilder(TR)
    """
    h = pd.to_numeric(high, errors="coerce")
    l = pd.to_numeric(low, errors="coerce")
    tr = _true_range(h, l, pd.to_numeric(close, errors="coerce"))

    up_move = h - h.shift(1)
    down_move = l.shift(1) - l

    plus_dm = pd.Series(np.where((up_move > down_move) & (up_move > 0), up_move, 0.0), index=h.index)
    # -dm 不写，下面只算 +DI

    period_i = int(period)
    atr_series = _wilders_smooth(tr, period_i)
    plus_dm_series = _wilders_smooth(plus_dm, period_i)

    return 100.0 * plus_dm_series / atr_series.replace(0.0, np.nan)


def minus_di(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 14,
) -> pd.Series:
    """方向指标 -DI（下降方向强度）。"""
    h = pd.to_numeric(high, errors="coerce")
    l = pd.to_numeric(low, errors="coerce")
    tr = _true_range(h, l, pd.to_numeric(close, errors="coerce"))

    up_move = h - h.shift(1)
    down_move = l.shift(1) - l

    minus_dm = pd.Series(np.where((down_move > up_move) & (down_move > 0), down_move, 0.0), index=h.index)

    period_i = int(period)
    atr_series = _wilders_smooth(tr, period_i)
    minus_dm_series = _wilders_smooth(minus_dm, period_i)

    return 100.0 * minus_dm_series / atr_series.replace(0.0, np.nan)


def dx(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 14,
) -> pd.Series:
    """方向运动指数 DX = 100 × |+DI - -DI| / (+DI + -DI)。0~100。"""
    pd_ = plus_di(high, low, close, period)
    md_ = minus_di(high, low, close, period)
    denom = (pd_ + md_).replace(0.0, np.nan)
    return 100.0 * (pd_ - md_).abs() / denom


def adx(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 14,
) -> pd.Series:
    """ADX：DX 的 Wilder 平滑。衡量趋势本身的强度，不区分方向。

    ADX > 25 = 强趋势市场（不管涨跌），ADX < 20 = 震荡。
    """
    d = dx(high, low, close, period)
    # ADX = Wilder 平滑(DX)。period 通常用和 DI/DX 相同的 14。
    return _wilders_smooth(d, int(period))


def adx_three(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 14,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """一次算齐 ADX, +DI, -DI，少重复算。"""
    h = pd.to_numeric(high, errors="coerce")
    l = pd.to_numeric(low, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")
    tr = _true_range(h, l, c)

    up_move = h - h.shift(1)
    down_move = l.shift(1) - l

    plus_dm = pd.Series(np.where((up_move > down_move) & (up_move > 0), up_move, 0.0), index=h.index)
    minus_dm = pd.Series(np.where((down_move > up_move) & (down_move > 0), down_move, 0.0), index=h.index)

    p = int(period)
    atr_series = _wilders_smooth(tr, p)
    pd_i = _wilders_smooth(plus_dm, p)
    md_i = _wilders_smooth(minus_dm, p)

    pd_line = 100.0 * pd_i / atr_series.replace(0.0, np.nan)
    md_line = 100.0 * md_i / atr_series.replace(0.0, np.nan)

    dx_denom = (pd_line + md_line).replace(0.0, np.nan)
    dx_line = 100.0 * (pd_line - md_line).abs() / dx_denom

    adx_line = _wilders_smooth(dx_line, p)

    return adx_line, pd_line, md_line


# ── CCI ──────────────────────────────────────────────────────────────────────

def cci(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 20,
    constant: float = 0.015,
) -> pd.Series:
    """商品通道指数 CCI = (TP - SMA(TP)) / (constant × MAD(TP))。

    TP = (H+L+C)/3。MAD 是 mean absolute deviation。
    constant=0.015 是 Lambert 经典值，让 N 分布下约 92% 样本落在 ±100。
    CCI > 100 超买，CCI < -100 超卖。
    """
    h = pd.to_numeric(high, errors="coerce")
    l = pd.to_numeric(low, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")
    tp = (h + l + c) / 3.0
    sma_tp = tp.rolling(int(period), min_periods=period).mean()
    mad = tp.rolling(int(period), min_periods=period).apply(
        lambda x: float(np.nanmean(np.abs(x - np.nanmean(x)))), raw=True
    )
    denom = float(constant) * mad
    return (tp - sma_tp) / denom.replace(0.0, np.nan)
