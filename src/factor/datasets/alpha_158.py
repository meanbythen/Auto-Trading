# ruff: noqa: E741  # Alpha-158 标准实现即用 o/h/l/c/v 单字母变量名
"""
WorldQuant Alpha 158 经典量价因子（简化版 25 条）。

风格：比 Alpha101 更偏截面统计，但在单品种时序场景下用"滚动窗口"替代截面分组。
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def _ohlcv(df: pd.DataFrame) -> tuple[pd.Series, pd.Series, pd.Series, pd.Series, pd.Series, pd.Series]:
    o = pd.to_numeric(df["open"], errors="coerce")
    h = pd.to_numeric(df["high"], errors="coerce")
    l = pd.to_numeric(df["low"], errors="coerce")
    c = pd.to_numeric(df["close"], errors="coerce")
    v = pd.to_numeric(df["volume"], errors="coerce").fillna(0.0)
    vwap = (h + l + c) / 3.0
    return o, h, l, c, v, vwap


# ── 1-10 （趋势强度类） ─────────────────────────────────────────────────────

def wq1(df: pd.DataFrame) -> pd.Series:
    """ts_rank(c, 9) — 9 根滚动排名，动量基础款。"""
    _, _, _, c, _, _ = _ohlcv(df)
    from src.indicators.timeseries import ts_rank
    return ts_rank(c, 9)


def wq2(df: pd.DataFrame) -> pd.Series:
    """c / avg(c, 10) - 1 — 收盘偏离 10 根均线的程度。"""
    _, _, _, c, _, _ = _ohlcv(df)
    return c / c.rolling(10, min_periods=10).mean().replace(0, np.nan) - 1.0


def wq3(df: pd.DataFrame) -> pd.Series:
    """rank(c) * rank(v) — 收盘排名 × 成交量排名（量价配合度）。"""
    _, _, _, c, v, _ = _ohlcv(df)
    return c.rank(pct=True) * v.rank(pct=True)


def wq4(df: pd.DataFrame) -> pd.Series:
    """ts_rank(c / shift(c, 1), 5) — 日收益率的滚动排名。"""
    _, _, _, c, _, _ = _ohlcv(df)
    from src.indicators.timeseries import ts_rank
    ret = c / c.shift(1) - 1.0
    return ts_rank(ret.fillna(0), 5)


def wq5(df: pd.DataFrame) -> pd.Series:
    """c / max(h, 20) — 收盘相对近 20 根最高点。"""
    _, h, _, c, _, _ = _ohlcv(df)
    return c / h.rolling(20, min_periods=20).max().replace(0, np.nan)


def wq6(df: pd.DataFrame) -> pd.Series:
    """rank(c / shift(c, 5)) — 5 根累计涨跌幅排名。"""
    _, _, _, c, _, _ = _ohlcv(df)
    return (c / c.shift(5).replace(0, np.nan)).rank(pct=True)


def wq7(df: pd.DataFrame) -> pd.Series:
    """corr(c, v, 10) — 10 根量价相关。"""
    _, _, _, c, v, _ = _ohlcv(df)
    return c.rolling(10, min_periods=10).corr(v)


def wq8(df: pd.DataFrame) -> pd.Series:
    """ts_rank(c - shift(c, 10), 20) — 20 根窗口内 10 根动量的排名。"""
    _, _, _, c, _, _ = _ohlcv(df)
    from src.indicators.timeseries import ts_rank
    return ts_rank(c - c.shift(10), 20)


def wq9(df: pd.DataFrame) -> pd.Series:
    """c / avg(c, 20) — 收盘 20 根均线偏离。"""
    _, _, _, c, _, _ = _ohlcv(df)
    return c / c.rolling(20, min_periods=20).mean().replace(0, np.nan) - 1.0


def wq10(df: pd.DataFrame) -> pd.Series:
    """rank(avg(c, 5)) - rank(avg(c, 20)) — 短均排名差（类似 MACD DIF 方向）。"""
    _, _, _, c, _, _ = _ohlcv(df)
    fast = c.rolling(5, min_periods=5).mean().rank(pct=True)
    slow = c.rolling(20, min_periods=20).mean().rank(pct=True)
    return fast - slow


# ── 11-20 （波动/反转类） ──────────────────────────────────────────────────

def wq11(df: pd.DataFrame) -> pd.Series:
    """rank(h / l) * rank(vwap / c) — 振幅 × vwap 偏离收盘。"""
    _, h, l, c, _, vwap = _ohlcv(df)
    amp_rank = (h / l.replace(0, np.nan)).rank(pct=True)
    vwap_dev_rank = (vwap / c.replace(0, np.nan)).rank(pct=True)
    return amp_rank * vwap_dev_rank


def wq12(df: pd.DataFrame) -> pd.Series:
    """-(h - c) / (c - l + 1e-12) — 上影/下影（负值=长上影看跌）。"""
    _, h, l, c, _, _ = _ohlcv(df)
    return -(h - c) / ((c - l).replace(0, 1e-12))


def wq13(df: pd.DataFrame) -> pd.Series:
    """avg(c - l, 5) / avg(h - l, 5) — 5 根窗口内收盘相对低点的平均位置（类似威廉指标）。"""
    _, h, l, c, _, _ = _ohlcv(df)
    avg_body = (c - l).rolling(5, min_periods=5).mean()
    avg_range = (h - l).rolling(5, min_periods=5).mean().replace(0, np.nan)
    return avg_body / avg_range


def wq14(df: pd.DataFrame) -> pd.Series:
    """rank(-ts_delta(c, 1)) * rank(v) — 负动量 × 量（下跌放量，反转信号）。"""
    _, _, _, c, v, _ = _ohlcv(df)
    return (-c.diff()).rank(pct=True) * v.rank(pct=True)


def wq15(df: pd.DataFrame) -> pd.Series:
    """rank(max(h, 5) / min(l, 5)) — 5 根振幅排名，震荡度指标。"""
    _, h, l, _, _, _ = _ohlcv(df)
    hi = h.rolling(5, min_periods=5).max()
    lo = l.rolling(5, min_periods=5).min()
    return (hi / lo.replace(0, np.nan)).rank(pct=True)


def wq16(df: pd.DataFrame) -> pd.Series:
    """ts_decay_linear(c, 10) / avg(c, 10) - 1 — 线性衰减加权均价 vs 普通均价的偏离。"""
    _, _, _, c, _, _ = _ohlcv(df)
    from src.indicators.timeseries import ts_decay_linear
    decay = ts_decay_linear(c, 10)
    mean = c.rolling(10, min_periods=10).mean().replace(0, np.nan)
    return decay / mean - 1.0


def wq17(df: pd.DataFrame) -> pd.Series:
    """rank(c / shift(l, 10)) — 收盘相对 10 根前低点的位置。"""
    _, _, l, c, _, _ = _ohlcv(df)
    return (c / l.shift(10).replace(0, np.nan)).rank(pct=True)


def wq18(df: pd.DataFrame) -> pd.Series:
    """rank(h / shift(c, 5)) — 高点相对 5 根前收盘（跳空幅度）。"""
    _, h, _, c, _, _ = _ohlcv(df)
    return (h / c.shift(5).replace(0, np.nan)).rank(pct=True)


def wq19(df: pd.DataFrame) -> pd.Series:
    """-(v - avg(v, 5)) / ts_std(v, 5) — 成交量的 Z 分（负值=缩量）。"""
    _, _, _, _, v, _ = _ohlcv(df)
    mean = v.rolling(5, min_periods=5).mean()
    std = v.rolling(5, min_periods=5).std().replace(0, np.nan)
    return -(v - mean) / std


def wq20(df: pd.DataFrame) -> pd.Series:
    """-(c - shift(c, 5)) / h — 5 根动量相对当前高点（长上影看跌 × 下跌动量）。"""
    _, h, _, c, _, _ = _ohlcv(df)
    return -(c - c.shift(5)) / h.replace(0, np.nan)


# ── 21-25 （综合类） ────────────────────────────────────────────────────────

def wq21(df: pd.DataFrame) -> pd.Series:
    """Corr(c, rank(v), 10) — 收盘与量排名的滚动相关（比 Corr(c,v) 更抗量的异方差）。"""
    _, _, _, c, v, _ = _ohlcv(df)
    return c.rolling(10, min_periods=10).corr(v.rank(pct=True))


def wq22(df: pd.DataFrame) -> pd.Series:
    """rank(-c * v) — 收盘 × 量的负排名（量价齐涨 → 负值大 → 反转）。"""
    _, _, _, c, v, _ = _ohlcv(df)
    return (-c * v).rank(pct=True)


def wq23(df: pd.DataFrame) -> pd.Series:
    """rank(h - l) * rank(abs(c - vwap)) — 振幅 × 收盘偏离 vwap（不确定性 × 方向感）。"""
    _, h, l, c, _, vwap = _ohlcv(df)
    return (h - l).rank(pct=True) * (c - vwap).abs().rank(pct=True)


def wq24(df: pd.DataFrame) -> pd.Series:
    """-(c - shift(c, 1)) / ts_std(c - shift(c, 1), 10) — 日收益率的 Z 分（极端值反转信号）。"""
    _, _, _, c, _, _ = _ohlcv(df)
    ret = c.diff()
    mean = ret.rolling(10, min_periods=10).mean()
    std = ret.rolling(10, min_periods=10).std().replace(0, np.nan)
    return -(ret - mean) / std


def wq25(df: pd.DataFrame) -> pd.Series:
    """rank(avg(c - vwap, 5)) — 5 根收盘偏离 vwap 均值的排名。"""
    _, _, _, c, _, vwap = _ohlcv(df)
    dev = (c - vwap).rolling(5, min_periods=5).mean()
    return dev.rank(pct=True)


# ── 注册清单 ─────────────────────────────────────────────────────────────────

def _collect_wq() -> dict[str, callable]:
    import sys as _sys
    this_mod = _sys.modules[__name__]
    out: dict[str, callable] = {}
    for name, fn in vars(this_mod).items():
        if name.startswith("wq") and callable(fn) and name != "_collect_wq":
            out[name] = fn
    return out


WQ_FNS: dict[str, callable] = _collect_wq()


def compute_wqs(df: pd.DataFrame, names: list[str] | None = None) -> pd.DataFrame:
    need = {"open", "high", "low", "close"}
    missing = need - set(df.columns)
    if missing:
        raise ValueError(f"K线缺少列: {sorted(missing)}")
    out = pd.DataFrame(index=df.index)
    targets = names if names is not None else sorted(WQ_FNS.keys())
    for name in targets:
        fn = WQ_FNS.get(name)
        if fn is None:
            continue
        try:
            out[name] = fn(df)
        except Exception:  # noqa: BLE001
            out[name] = np.nan
    return out
