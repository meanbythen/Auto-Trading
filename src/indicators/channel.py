"""
通道类指标：Bollinger Bands、Donchian Channel、Keltner Channel。

纯 pandas/numpy，零外部依赖。
"""

# ruff: noqa: E741  # m/u/l 单字母变量是通道指标标准命名
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from ._base import _talib, ewma, numpify


# ── Bollinger Bands ──────────────────────────────────────────────────────────

def bollinger_bands(
    close: pd.Series,
    period: int = 20,
    nbdevup: float = 2.0,
    nbdevdn: float | None = None,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """布林带：MA ± k × rolling_std。支持不对称 nbdevup/nbdevdn。

    返回 (middle, upper, lower)。period=20, nbdevup=nbdevdn=2 是经典配置。
    """
    s = pd.to_numeric(close, errors="coerce")
    k_upper = float(nbdevup)
    k_lower = float(nbdevdn if nbdevdn is not None else nbdevup)
    # TA-Lib BBANDS 用 SMA 中轨（和自实现一致），返回顺序是 (上轨, 中轨, 下轨)。
    u_arr, m_arr, l_arr = _talib.BBANDS(
        s.to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
        timeperiod=int(period),
        nbdevup=k_upper,
        nbdevdn=k_lower,
        matype=0,  # SMA
    )
    idx = close.index
    return pd.Series(m_arr, index=idx), pd.Series(u_arr, index=idx), pd.Series(l_arr, index=idx)


def bollinger_bands_df(
    close: pd.Series,
    period: int = 20,
    nbdevup: float = 2.0,
    nbdevdn: float | None = None,
) -> pd.DataFrame:
    """布林带返回 DataFrame（列名 middle/upper/lower）。方便一行调用。"""
    m, u, l = bollinger_bands(close, period, nbdevup, nbdevdn)
    return pd.DataFrame({"middle": m, "upper": u, "lower": l}, index=close.index)


def bollinger_position(
    close: pd.Series,
    period: int = 20,
    nbdev: float = 2.0,
) -> pd.Series:
    """价格在布林带中的相对位置（0~1）。

    0.5=中间，接近 1=上轨，接近 0=下轨。
    常用于因子：bollinger_position 很高 + 放量，判断是否过热。
    """
    m, u, l = bollinger_bands(close, period, nbdev, nbdev)
    width = (u - l).replace(0.0, np.nan)
    return (close - l) / width


def bollinger_bandwidth(
    close: pd.Series,
    period: int = 20,
    nbdev: float = 2.0,
) -> pd.Series:
    """布林带宽度 = (upper - lower) / middle。收窄预示方向选择。"""
    m, u, l = bollinger_bands(close, period, nbdev, nbdev)
    return (u - l) / m.replace(0.0, np.nan)


# ── Donchian Channel ─────────────────────────────────────────────────────────

def donchian_channel(
    high: pd.Series,
    low: pd.Series,
    period: int = 20,
) -> tuple[pd.Series, pd.Series]:
    """唐奇安通道：period 根内的最高/最低。海龟突破系统用的就是这个。

    返回 (upper, lower)。中间价 = (upper+lower)/2。
    """
    h = pd.to_numeric(high, errors="coerce")
    l = pd.to_numeric(low, errors="coerce")
    upper = h.rolling(period, min_periods=period).max()
    lower = l.rolling(period, min_periods=period).min()
    return upper, lower


def donchian_position(
    close: pd.Series,
    high: pd.Series,
    low: pd.Series,
    period: int = 20,
) -> pd.Series:
    """收盘在唐奇安通道的相对位置（0~1）。接近 1=突破上沿。"""
    upper, lower = donchian_channel(high, low, period)
    range_ = (upper - lower).replace(0.0, np.nan)
    return (close - lower) / range_


# ── Keltner Channel ──────────────────────────────────────────────────────────

def keltner_channel(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    ema_period: int = 20,
    atr_period: int = 10,
    mult: float = 2.0,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """肯特纳通道：EMA(TP) ± mult × ATR。比 Bollinger 更稳定。

    TP = (H+L+C)/3。ATR_period 传统上用 10，EMA_period 用 20。
    """
    from .basic import typical_price

    tp = typical_price(high, low, close)
    middle = ewma(tp, ema_period)

    # ATR
    h_arr = numpify(high)
    l_arr = numpify(low)
    c_arr = numpify(close)
    prev_close = np.empty_like(c_arr)
    prev_close[0] = np.nan
    prev_close[1:] = c_arr[:-1]
    tr = np.fmax(h_arr - l_arr, np.fmax(np.abs(h_arr - prev_close), np.abs(l_arr - prev_close)))
    tr_series = pd.Series(tr, index=close.index)
    atr = ewma(tr_series, atr_period)

    upper = middle + float(mult) * atr
    lower = middle - float(mult) * atr
    return middle, upper, lower


# ── 通道综合位置 ─────────────────────────────────────────────────────────────

def channel_position(
    close: pd.Series,
    upper: pd.Series,
    lower: pd.Series,
) -> pd.Series:
    """通用的价格在通道中的相对位置（0~1）。

    upper/lower 可以来自任何通道（Bollinger/Donchian/Keltner）。
    """
    range_ = (upper - lower).replace(0.0, np.nan)
    return (close - lower) / range_


# ── Ichimoku Cloud（一目均衡表） ────────────────────────────────────────────

@dataclass
class IchimokuResult:
    """一目均衡表六线 + 一目云结构。"""

    tenkan: pd.Series         # 转换线（短期趋势）
    kijun: pd.Series          # 基准线（中期趋势）
    senkou_a: pd.Series       # 先行带A（tenkan + kijun)/2，前移 kijun 周期
    senkou_b: pd.Series       # 先行带B（52 周期最高最低中值，前移 kijun 周期）
    chikou: pd.Series         # 迟行带（close 后移 kijun 周期）
    cloud_top: pd.Series      # 云顶（max(senkou_a, senkou_b)）
    cloud_bottom: pd.Series   # 云底（min(senkou_a, senkou_b)）


def _midpoint(series_high: pd.Series, series_low: pd.Series, window: int) -> pd.Series:
    """窗口内 (rolling_max + rolling_min) / 2 —— Ichimoku 核心算子。"""
    hi = pd.to_numeric(series_high, errors="coerce").rolling(window, min_periods=window // 2).max()
    lo = pd.to_numeric(series_low, errors="coerce").rolling(window, min_periods=window // 2).min()
    return (hi + lo) / 2


def ichimoku(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series | None = None,
    *,
    tenkan_period: int = 9,
    kijun_period: int = 26,
    senkou_b_period: int = 52,
) -> IchimokuResult:
    """一目均衡表（Ichimoku Kinkō Hyō）。

    经典默认参数：tenkan=9, kijun=26, senkou_b=52（日线）。
    周线/月线可以相应放大（tenkan=3, kijun=9, senkou_b=26）。

    六条线：
    - tenkan（转换线）：近 9 根最高最低中值
    - kijun（基准线）：近 26 根最高最低中值
    - senkou_a（先行带 A）：(tenkan + kijun)/2，向前平移 kijun 根（预示未来云）
    - senkou_b（先行带 B）：近 52 根最高最低中值，向前平移 kijun 根
    - chikou（迟行带）：收盘价向后平移 kijun 根（确认历史趋势）

    cloud_top / cloud_bottom 是 senkou_a/b 的高低——构成"一目云"。

    用法：
    - close 在 cloud 上方 → 多头趋势
    - senkou_a > senkou_b → 云向上倾斜，趋势持续
    - tenkan 上穿 kijun → 短期多信号（类似金叉，但 Ichimoku 意义更丰富）
    - chikou 在 cloud 上方 → 迟行确认，趋势强劲
    """
    close_s = pd.to_numeric(close if close is not None else high, errors="coerce")

    tenkan = _midpoint(high, low, tenkan_period)
    kijun = _midpoint(high, low, kijun_period)

    # senkou_a / senkou_b 向前平移 kijun 根（shift(-kijun_period)）
    senkou_a = ((tenkan + kijun) / 2).shift(-kijun_period)
    senkou_b = _midpoint(high, low, senkou_b_period).shift(-kijun_period)

    # 迟行带：close 向后平移 kijun 根
    chikou = close_s.shift(kijun_period)

    cloud_top = pd.concat([senkou_a, senkou_b], axis=1).max(axis=1)
    cloud_bottom = pd.concat([senkou_a, senkou_b], axis=1).min(axis=1)

    return IchimokuResult(
        tenkan=tenkan.rename("ichimoku_tenkan"),
        kijun=kijun.rename("ichimoku_kijun"),
        senkou_a=senkou_a.rename("ichimoku_senkou_a"),
        senkou_b=senkou_b.rename("ichimoku_senkou_b"),
        chikou=chikou.rename("ichimoku_chikou"),
        cloud_top=cloud_top.rename("ichimoku_cloud_top"),
        cloud_bottom=cloud_bottom.rename("ichimoku_cloud_bottom"),
    )


# ── Mass Index（质量指数） ─────────────────────────────────────────────────

def mass_index(
    high: pd.Series,
    low: pd.Series,
    *,
    rma_period: int = 9,
    sum_period: int = 25,
    threshold: float = 26.5,
) -> pd.Series:
    """Mass Index。

    TA-Lib MASSI 固定 fastperiod=9, slowperiod=25。只有用户用默认参数时走 TA-Lib。
    """
    if int(rma_period) == 9 and int(sum_period) == 25:
        arr = _talib.MASSI(
            pd.to_numeric(high, errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
            pd.to_numeric(low, errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan, copy=False),
            fastperiod=9,
            slowperiod=25,
        )
        s = pd.Series(arr, index=high.index)
        s.name = "mass_index"
        return s
    # ── fallback：支持自定义参数 ──
    tr = pd.to_numeric(high, errors="coerce") - pd.to_numeric(low, errors="coerce")
    rma1 = tr.ewm(alpha=1.0 / rma_period, adjust=False, min_periods=rma_period).mean()
    rma2 = rma1.ewm(alpha=1.0 / rma_period, adjust=False, min_periods=rma_period).mean()
    ratio = rma1 / rma2.replace(0.0, np.nan)
    mi = ratio.rolling(sum_period, min_periods=sum_period // 2).sum()
    mi.name = "mass_index"
    return mi
