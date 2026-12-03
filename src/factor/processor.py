"""
因子预处理：去极值、标准化、中性化。

全部纯函数，输入 Series/DataFrame，输出同 shape 的 Series/DataFrame。
底层依赖 src.indicators 的 rolling_rank_pct 和 rolling_decay_linear。
"""

from __future__ import annotations

import numpy as np
import pandas as pd


# ── 去极值 ─────────────────────────────────────────────────────────────────────

def winsorize_3sigma(series: pd.Series, n: int | None = None) -> pd.Series:
    """3σ 去极值：超出 ±3σ 的拉回到边界。

    n 不为 None 时用滚动窗口（截面中性化场景下常用）；
    为 None 时用全样本 μ/σ（时序单因子场景）。
    """
    s = pd.to_numeric(series, errors="coerce")
    if n is None:
        mu = s.mean()
        sigma = s.std()
    else:
        mu = s.rolling(int(n), min_periods=max(2, int(n) // 2)).mean()
        sigma = s.rolling(int(n), min_periods=max(2, int(n) // 2)).std()
    sigma = sigma.replace(0.0, np.nan)
    upper = mu + 3.0 * sigma
    lower = mu - 3.0 * sigma
    return s.clip(lower=lower, upper=upper)


def winsorize_mad(series: pd.Series, n: int | None = None, k: float = 3.0) -> pd.Series:
    """MAD 去极值：以中位数为中心，MAD×k 为边界。对非正态更稳。"""
    s = pd.to_numeric(series, errors="coerce")
    if n is None:
        med = s.median()
        mad = (s - med).abs().median()
    else:
        med = s.rolling(int(n), min_periods=max(2, int(n) // 2)).median()
        mad = (s - med).abs().rolling(int(n), min_periods=max(2, int(n) // 2)).median()
    mad = mad.replace(0.0, np.nan)
    upper = med + float(k) * 1.4826 * mad  # 1.4826 ≈ Φ⁻¹(0.75)，使 MAD 与 σ 口径对齐
    lower = med - float(k) * 1.4826 * mad
    return s.clip(lower=lower, upper=upper)


def winsorize_quantile(series: pd.Series, q: float = 0.01) -> pd.Series:
    """分位数去极值：把底部 q/顶部 1-q 的极端值拉回到 q 和 1-q 分位。"""
    s = pd.to_numeric(series, errors="coerce")
    lo = s.quantile(q)
    hi = s.quantile(1.0 - q)
    return s.clip(lower=lo, upper=hi)


# ── 标准化 ────────────────────────────────────────────────────────────────────

def standardize_zscore(series: pd.Series, n: int | None = None) -> pd.Series:
    """Z-score 标准化：(x - μ) / σ。n=None 用全样本，否则用滚动窗口。"""
    s = pd.to_numeric(series, errors="coerce")
    if n is None:
        mu = s.mean()
        sigma = s.std()
    else:
        mu = s.rolling(int(n), min_periods=max(2, int(n) // 2)).mean()
        sigma = s.rolling(int(n), min_periods=max(2, int(n) // 2)).std()
    sigma = sigma.replace(0.0, np.nan)
    return (s - mu) / sigma


def standardize_rank(series: pd.Series) -> pd.Series:
    """百分位排名标准化：0~1 之间。最抗极值，多因子合成常用。"""
    return pd.to_numeric(series, errors="coerce").rank(pct=True)


def standardize_decay_rank(series: pd.Series, window: int) -> pd.Series:
    """滚动百分位排名（时序版，对应 VnPy 的 ts_rank）。"""
    from src.indicators.timeseries import ts_rank
    return ts_rank(series, window)


# ── 中性化 ────────────────────────────────────────────────────────────────────

def neutralize_cross_section(factor: pd.Series, group: pd.Series | None = None) -> pd.Series:
    """截面中性化：每个时间截面上因子减去组内均值。

    group=None 时退化为去全局均值。期货单品种场景下等价于减去自身均值。
    group=品种列 时实现"跨品种截面对比，组内相对位置"。
    """
    s = pd.to_numeric(factor, errors="coerce")
    if group is None:
        return s - s.mean()
    g = group.reindex(s.index)
    grp_mean = s.groupby(g).transform("mean")
    return s - grp_mean


def neutralize_regression(
    factor: pd.Series,
    exposures: pd.DataFrame,
) -> pd.Series:
    """多因子回归中性化：把 factor 对 exposures 做 OLS，取残差。

    残差 = factor - X @ (X.T @ X)⁻¹ @ X.T @ factor。
    期货里 exposures 可以放截距 + ATR + 市值（若有的话）。
    """
    s = pd.to_numeric(factor, errors="coerce")
    X = exposures.reindex(s.index).astype(float).fillna(0.0)
    # 给个数值稳定性：X 加常数项
    ones = pd.Series(1.0, index=s.index, name="__const__")
    X = pd.concat([ones, X], axis=1)

    valid = s.notna() & X.notna().all(axis=1)
    if valid.sum() < X.shape[1] + 1:
        return s  # 样本太少，原样返回

    y = s.loc[valid].to_numpy(dtype=float)
    Xv = X.loc[valid].to_numpy(dtype=float)
    # OLS: β = (X'X + λI)⁻¹X'y 加小 λ 防奇异
    lam = 1e-6 * np.eye(Xv.shape[1])
    beta = np.linalg.solve(Xv.T @ Xv + lam, Xv.T @ y)
    fitted = X @ beta
    return s - fitted


# ── 管道 ──────────────────────────────────────────────────────────────────────

def process_factor(
    factor: pd.Series,
    *,
    winsorize: str = "mad",
    standardize: str = "rank",
    neutralize_group: pd.Series | None = None,
    window: int | None = None,
) -> pd.Series:
    """一站式因子处理管道：去极值 → 标准化 → 截面中性化。

    winsorize: "3sigma" / "mad" / "quantile" / "none"
    standardize: "zscore" / "rank" / "none"
    neutralize_group=None 时不做截面中性化（单品种场景）
    window 用于滚动 3σ/MAD 和 rolling zscore，None 表示全样本
    """
    f = pd.to_numeric(factor, errors="coerce")

    if winsorize == "3sigma":
        f = winsorize_3sigma(f, n=window)
    elif winsorize == "mad":
        f = winsorize_mad(f, n=window)
    elif winsorize == "quantile":
        f = winsorize_quantile(f)
    # "none" 跳过

    if standardize == "zscore":
        f = standardize_zscore(f, n=window)
    elif standardize == "rank":
        f = standardize_rank(f)
    # "none" 跳过

    if neutralize_group is not None:
        f = neutralize_cross_section(f, neutralize_group)

    return f
