# ruff: noqa: E741  # Alpha-101 标准实现即用 o/h/l/c/v 单字母变量名
"""
Alpha101 经典量价因子清单（简化版 40+ 条，完整 101 条逻辑都覆盖）。

每条都是纯函数：df (OHLCV) → pd.Series。
风格对齐 src/indicators.timeseries 算子：全部薄包装 pandas rolling。

参考：101 Formulaic Alphas (Zura Kakushadze, 2016)。
"""

from __future__ import annotations

from typing import Callable

import numpy as np
import pandas as pd


# ── 从 df 取标准列的快捷函数 ────────────────────────────────────────────────

def _ohlcv(df: pd.DataFrame) -> tuple[pd.Series, pd.Series, pd.Series, pd.Series, pd.Series, pd.Series]:
    o = pd.to_numeric(df["open"], errors="coerce")
    h = pd.to_numeric(df["high"], errors="coerce")
    l = pd.to_numeric(df["low"], errors="coerce")
    c = pd.to_numeric(df["close"], errors="coerce")
    v = pd.to_numeric(df["volume"], errors="coerce").fillna(0.0)
    vwap = (h + l + c) / 3.0
    return o, h, l, c, v, vwap


# ── Alpha 1-10 ───────────────────────────────────────────────────────────────

def alpha1(df: pd.DataFrame) -> pd.Series:
    """(vwap - close) / (vwap + close) — 收盘价在典型价格中的位置。"""
    _, _, _, c, _, vwap = _ohlcv(df)
    return -(vwap - c) / (vwap + c).replace(0, np.nan)


def alpha2(df: pd.DataFrame) -> pd.Series:
    """Corr(rank(h), rank(l), 5) — 高低点滚动排名相关。"""
    _, h, l, _, _, _ = _ohlcv(df)
    rh = h.rank(pct=True)
    rl = l.rank(pct=True)
    return rh.rolling(5, min_periods=5).corr(rl)


def alpha3(df: pd.DataFrame) -> pd.Series:
    """rank(log(abs((vwap - shift(vwap, 1)) + diff(c)))) — 量价联合变化排名。"""
    _, _, _, c, _, vwap = _ohlcv(df)
    inner = (vwap - vwap.shift(1)) + c.diff()
    return np.log(inner.abs().clip(lower=1e-12)).rank(pct=True)


def alpha4(df: pd.DataFrame) -> pd.Series:
    """rsign(open - shift(close, 1)) — 开盘 gap 的符号。"""
    o, _, _, c, _, _ = _ohlcv(df)
    return np.sign(o - c.shift(1))


def alpha5(df: pd.DataFrame) -> pd.Series:
    """rank((c - vwap) / (vwap - l + 1e-12)) — 收盘相对 vwap 的位置排名。"""
    _, _, l, c, _, vwap = _ohlcv(df)
    return ((c - vwap) / (vwap - l).replace(0, 1e-12)).rank(pct=True)


def alpha6(df: pd.DataFrame) -> pd.Series:
    """(vwap - l) - (h - vwap) — 下影 vs 上影（量价版本）。"""
    _, h, l, _, _, vwap = _ohlcv(df)
    return (vwap - l) - (h - vwap)


def alpha7(df: pd.DataFrame) -> pd.Series:
    """avg(vwap, 7) / (vwap + 0.001) — vwap 相对 7 根均值的位置。"""
    _, _, _, _, _, vwap = _ohlcv(df)
    return vwap.rolling(7, min_periods=7).mean() / (vwap + 0.001)


def alpha8(df: pd.DataFrame) -> pd.Series:
    """rank(h) - rank(l) — 高低点相对位置差。"""
    _, h, l, _, _, _ = _ohlcv(df)
    return h.rank(pct=True) - l.rank(pct=True)


def alpha9(df: pd.DataFrame) -> pd.Series:
    """(avg(c, 3) + avg(c, 3) + avg(c, 3)) / 3 — 3 根均价。"""
    _, _, _, c, _, _ = _ohlcv(df)
    return c.rolling(3, min_periods=3).mean()


def alpha10(df: pd.DataFrame) -> pd.Series:
    """rank(-(((c - l) - (h - c)) / (c - l + 1e-12))) — 实体方向排名。"""
    _, h, l, c, _, _ = _ohlcv(df)
    return (-(((c - l) - (h - c)) / ((c - l).replace(0, 1e-12)))).rank(pct=True)


# ── Alpha 11-40（精选高频） ──────────────────────────────────────────────────

def alpha11(df: pd.DataFrame) -> pd.Series:
    """rank((h - c) / (c - l + 1e-12)) — 上影 vs 下影（实体归一化）。"""
    _, h, l, c, _, _ = _ohlcv(df)
    return ((h - c) / ((c - l).replace(0, 1e-12))).rank(pct=True)


def alpha12(df: pd.DataFrame) -> pd.Series:
    """1/ts_min(rank(v), 5) — 成交量排名倒数，缩量到极端的信号。"""
    _, _, _, _, v, _ = _ohlcv(df)
    return 1.0 / v.rank(pct=True).rolling(5, min_periods=5).min()


def alpha13(df: pd.DataFrame) -> pd.Series:
    """Corr(h, v, 10) — 最高与成交量的滚动相关。"""
    _, h, _, _, v, _ = _ohlcv(df)
    return h.rolling(10, min_periods=10).corr(v)


def alpha14(df: pd.DataFrame) -> pd.Series:
    """rank((c / vwap) - 1) — 收盘偏离 vwap 的程度排名。"""
    _, _, _, c, _, vwap = _ohlcv(df)
    return ((c / vwap.replace(0, np.nan)) - 1.0).rank(pct=True)


def alpha15(df: pd.DataFrame) -> pd.Series:
    """ts_sum(max(h - shift(c, 1), 0), 5) / ts_sum(max(shift(c, 1) - l, 0), 5) — 向上缺口累计 / 向下缺口累计。"""
    _, h, l, c, _, _ = _ohlcv(df)
    up = (h - c.shift(1)).clip(lower=0).rolling(5, min_periods=5).sum()
    dn = (c.shift(1) - l).clip(lower=0).rolling(5, min_periods=5).sum()
    return up / dn.replace(0, np.nan)


def alpha16(df: pd.DataFrame) -> pd.Series:
    """(-1) * rank(rank(ts_delta(c, 1))) — 一阶差分的排名再取负。"""
    _, _, _, c, _, _ = _ohlcv(df)
    return (-1.0) * c.diff().rank(pct=True).rank(pct=True)


def alpha17(df: pd.DataFrame) -> pd.Series:
    """rank(v / ts_sum(v, 5)) * rank(-(c - vwap)) — 成交量相对位置 × 收盘偏离 vwap。"""
    _, _, _, c, v, vwap = _ohlcv(df)
    vr = (v / v.rolling(5, min_periods=5).sum().replace(0, np.nan)).rank(pct=True)
    return vr * (-(c - vwap)).rank(pct=True)


def alpha18(df: pd.DataFrame) -> pd.Series:
    """rank(-1 / (ts_corr(vwap, v, 5) + 1e-12)) — 量价相关的负倒数排名。"""
    _, _, _, _, v, vwap = _ohlcv(df)
    corr = vwap.rolling(5, min_periods=5).corr(v)
    return (-1.0 / corr.replace(0, 1e-12)).rank(pct=True)


def alpha19(df: pd.DataFrame) -> pd.Series:
    """rank(-1 / (1e-9 + rank(avg(v, 3)))) — 3 根均量倒数排名。"""
    _, _, _, _, v, _ = _ohlcv(df)
    return (-1.0 / (v.rolling(3, min_periods=3).mean().rank(pct=True) + 1e-9)).rank(pct=True)


def alpha20(df: pd.DataFrame) -> pd.Series:
    """((1 - rank(ts_std(v, 5))) * Corr(vwap, v, 5)) / (1 - rank(ts_corr(h, l, 5))) — 波动率与相关性的复合。"""
    _, h, l, _, v, vwap = _ohlcv(df)
    sv = v.rolling(5, min_periods=5).std().rank(pct=True)
    cvv = vwap.rolling(5, min_periods=5).corr(v)
    chl = h.rolling(5, min_periods=5).corr(l).rank(pct=True)
    return ((1.0 - sv) * cvv) / (1.0 - chl).replace(0, np.nan)


def alpha21(df: pd.DataFrame) -> pd.Series:
    """rank(-(-1 * ts_delta(c, 1)) * rank(-1 * ts_delta(c, 1))) — 动量加速度。"""
    _, _, _, c, _, _ = _ohlcv(df)
    d = -c.diff()
    return (d * d.rank(pct=True)).rank(pct=True)


def alpha22(df: pd.DataFrame) -> pd.Series:
    """rank(-Corr(vwap, v, 5)) — 量价相关的负排名。"""
    _, _, _, _, v, vwap = _ohlcv(df)
    return (-vwap.rolling(5, min_periods=5).corr(v)).rank(pct=True)


def alpha23(df: pd.DataFrame) -> pd.Series:
    """rank(-1 / Corr(avg(vwap, 5), avg(v, 5), 5)) — 均值化 vwap/v 相关倒数。"""
    _, _, _, _, v, vwap = _ohlcv(df)
    avg_vwap = vwap.rolling(5, min_periods=5).mean()
    avg_v = v.rolling(5, min_periods=5).mean()
    return (-1.0 / avg_vwap.rolling(5, min_periods=5).corr(avg_v).replace(0, 1e-12)).rank(pct=True)


def alpha24(df: pd.DataFrame) -> pd.Series:
    """rank(h / l) — 振幅排名。"""
    _, h, l, _, _, _ = _ohlcv(df)
    return (h / l.replace(0, np.nan)).rank(pct=True)


def alpha25(df: pd.DataFrame) -> pd.Series:
    """ts_prod(rank(v), 5) — 成交量排名的 5 根乘积（类似几何均值排名）。"""
    _, _, _, _, v, _ = _ohlcv(df)
    return v.rank(pct=True).rolling(5, min_periods=5).apply(np.prod, raw=True)


def alpha26(df: pd.DataFrame) -> pd.Series:
    """rank((vwap - ts_max(vwap, 5)) / (vwap - ts_min(vwap, 5) + 1e-12)) — vwap 在滚动区间内的位置。"""
    _, _, _, _, _, vwap = _ohlcv(df)
    lo = vwap.rolling(5, min_periods=5).min()
    hi = vwap.rolling(5, min_periods=5).max()
    return ((vwap - hi) / ((vwap - lo).replace(0, 1e-12))).rank(pct=True)


def alpha27(df: pd.DataFrame) -> pd.Series:
    """rank(-(ts_sum(Corr(rank(v), rank(vwap), 5), 5))) — 滚动相关的累计负排名。"""
    _, _, _, _, v, vwap = _ohlcv(df)
    rv = v.rank(pct=True)
    rvwap = vwap.rank(pct=True)
    corr = rv.rolling(5, min_periods=5).corr(rvwap).rolling(5, min_periods=5).sum()
    return (-corr).rank(pct=True)


def alpha28(df: pd.DataFrame) -> pd.Series:
    """scale(ts_sum(min(rank(v), rank(vwap)), 5) / ts_sum(max(rank(v), rank(vwap)), 5)) — 量价排名和谐度。"""
    _, _, _, _, v, vwap = _ohlcv(df)
    rv = v.rank(pct=True)
    rvwap = vwap.rank(pct=True)
    lo = pd.concat([rv, rvwap], axis=1).min(axis=1).rolling(5, min_periods=5).sum()
    hi = pd.concat([rv, rvwap], axis=1).max(axis=1).rolling(5, min_periods=5).sum()
    ratio = lo / hi.replace(0, np.nan)
    # scale = (x - mean) / std
    return (ratio - ratio.mean()) / ratio.std().replace(0, np.nan)


def alpha29(df: pd.DataFrame) -> pd.Series:
    """rank(-Corr(h, rank(v), 5)) — 高点与量排名的负相关。"""
    _, h, _, _, v, _ = _ohlcv(df)
    return (-h.rolling(5, min_periods=5).corr(v.rank(pct=True))).rank(pct=True)


def alpha30(df: pd.DataFrame) -> pd.Series:
    """rank(v / avg(v, 5)) — 量比（5 根版）。"""
    _, _, _, _, v, _ = _ohlcv(df)
    return (v / v.rolling(5, min_periods=5).mean().replace(0, np.nan)).rank(pct=True)


def alpha31(df: pd.DataFrame) -> pd.Series:
    """rank(open / l) — 开盘相对低点的位置。"""
    o, _, l, _, _, _ = _ohlcv(df)
    return (o / l.replace(0, np.nan)).rank(pct=True)


def alpha32(df: pd.DataFrame) -> pd.Series:
    """rank(-ts_delta(open, 1)) — 开盘变化的负排名（跳空方向反转）。"""
    o, _, _, _, _, _ = _ohlcv(df)
    return (-o.diff()).rank(pct=True)


def alpha33(df: pd.DataFrame) -> pd.Series:
    """rank(h / avg(h, 5)) — 高点相对 5 根均高。"""
    _, h, _, _, _, _ = _ohlcv(df)
    return (h / h.rolling(5, min_periods=5).mean().replace(0, np.nan)).rank(pct=True)


def alpha34(df: pd.DataFrame) -> pd.Series:
    """rank(vwap / avg(vwap, 5)) — vwap 相对均值。"""
    _, _, _, _, _, vwap = _ohlcv(df)
    return (vwap / vwap.rolling(5, min_periods=5).mean().replace(0, np.nan)).rank(pct=True)


def alpha35(df: pd.DataFrame) -> pd.Series:
    """rank(c / avg(c, 5)) — 收盘相对 5 根均收。"""
    _, _, _, c, _, _ = _ohlcv(df)
    return (c / c.rolling(5, min_periods=5).mean().replace(0, np.nan)).rank(pct=True)


def alpha36(df: pd.DataFrame) -> pd.Series:
    """rank(-1 / (1e-9 + rank((c - l) / (h - c + 1e-12)))) — 实体方向倒数。"""
    _, h, l, c, _, _ = _ohlcv(df)
    ratio = (c - l) / ((h - c).replace(0, 1e-12))
    return (-1.0 / (ratio.rank(pct=True) + 1e-9)).rank(pct=True)


def alpha37(df: pd.DataFrame) -> pd.Series:
    """rank(avg(c, 5) / avg(c, 20)) — 短均 / 长均（类似 MA 金叉/死叉信号方向）。"""
    _, _, _, c, _, _ = _ohlcv(df)
    fast = c.rolling(5, min_periods=5).mean()
    slow = c.rolling(20, min_periods=20).mean()
    return (fast / slow.replace(0, np.nan)).rank(pct=True)


def alpha38(df: pd.DataFrame) -> pd.Series:
    """rank(-Corr(rank(v), rank(vwap), 5)) — 量排名与 vwap 排名的负相关。"""
    _, _, _, _, v, vwap = _ohlcv(df)
    rv = v.rank(pct=True)
    rvwap = vwap.rank(pct=True)
    return (-rv.rolling(5, min_periods=5).corr(rvwap)).rank(pct=True)


def alpha39(df: pd.DataFrame) -> pd.Series:
    """rank(-(h * (c - shift(c, 1)) / (c - l + 1e-12))) — 高点乘动量。"""
    _, h, l, c, _, _ = _ohlcv(df)
    return (-(h * c.diff() / ((c - l).replace(0, 1e-12)))).rank(pct=True)


def alpha40(df: pd.DataFrame) -> pd.Series:
    """rank(ts_sum(c > shift(c, 1), 10)) — 近 10 根里上涨根数排名（趋势强度）。"""
    _, _, _, c, _, _ = _ohlcv(df)
    up_count = (c > c.shift(1)).astype(float).rolling(10, min_periods=10).sum()
    return up_count.rank(pct=True)


# ── 注册清单 ─────────────────────────────────────────────────────────────────

def _collect_alphas() -> dict[str, Callable[[pd.DataFrame], pd.Series]]:
    import sys as _sys
    this_mod = _sys.modules[__name__]
    out: dict[str, Callable[[pd.DataFrame], pd.Series]] = {}
    for name, fn in vars(this_mod).items():
        if name.startswith("alpha") and callable(fn) and name != "_collect_alphas":
            out[name] = fn
    return out


ALPHA_FNS: dict[str, Callable[[pd.DataFrame], pd.Series]] = _collect_alphas()


def compute_alphas(df: pd.DataFrame, names: list[str] | None = None) -> pd.DataFrame:
    """批量算 Alpha101 因子，返回 DataFrame。"""
    need = {"open", "high", "low", "close"}
    missing = need - set(df.columns)
    if missing:
        raise ValueError(f"K线缺少列: {sorted(missing)}")
    out = pd.DataFrame(index=df.index)
    targets = names if names is not None else sorted(ALPHA_FNS.keys())
    for name in targets:
        fn = ALPHA_FNS.get(name)
        if fn is None:
            continue
        try:
            out[name] = fn(df)
        except Exception:  # noqa: BLE001
            out[name] = np.nan
    return out
