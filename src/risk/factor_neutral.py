"""
因子中性化风控：计算组合在各因子上的暴露 → 中性化 → 风格分散度。

对接 Phase 2 的 src.factor（因子包）：
- factor_returns 直接来自 lab.sweep_exprs 或 datasets.compute_alphas 算出的因子 Series
- 风格暴露的回归需要组合收益和因子收益对齐（都是日度）

纯 numpy/pandas OLS，无 scipy。
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def calc_factor_exposure(
    portfolio_returns: pd.Series,
    factor_returns: pd.DataFrame,
) -> pd.DataFrame:
    """用 OLS 回归算组合在每个因子上的暴露（回归系数）。

    portfolio_returns 是组合日收益率 Series；
    factor_returns 是 DataFrame：每列是一个因子的日"收益"（因子值的日变化或因子值本身）。

    输出 DataFrame 单列 exposure：index=因子名，value=β。
    暴露接近 0 = 因子中性；暴露大 = 风格集中。
    """
    p = pd.to_numeric(portfolio_returns, errors="coerce").dropna()
    X = factor_returns.reindex(p.index).astype(float).fillna(0.0)
    ones = pd.Series(1.0, index=p.index, name="__const__")
    X_full = pd.concat([ones, X], axis=1)
    valid = p.notna() & X_full.notna().all(axis=1)
    if valid.sum() < X_full.shape[1] + 1:
        return pd.DataFrame({"exposure": np.nan}, index=factor_returns.columns)

    y = p.loc[valid].to_numpy(dtype=float)
    Xv = X_full.loc[valid].to_numpy(dtype=float)
    lam = 1e-6 * np.eye(Xv.shape[1])
    beta = np.linalg.solve(Xv.T @ Xv + lam, Xv.T @ y)
    # beta[0] = alpha（截距）；beta[1:] 是各因子的暴露
    exposure = beta[1:]
    return pd.DataFrame({"exposure": exposure}, index=factor_returns.columns)


def neutralize_portfolio(
    weights: dict[str, float],
    asset_factor_exposure: pd.DataFrame,
    target_exposure: float = 0.0,
) -> dict[str, float]:
    """调整组合权重，使组合在某一组因子上的总暴露接近 target_exposure。

    weights: {asset: weight}
    asset_factor_exposure: DataFrame：index=asset，columns=因子名，value=资产在该因子上的暴露
    target_exposure: 目标暴露（默认 0 表示完全中性）

    做法：w_new = w_old - λ * (asset_exposures - target)
    其中 λ 选到让组合暴露恰好等于 target。（闭式解，单因子时精确；多因子时近似最小化调整）
    """
    w = pd.Series(weights, dtype=float)
    # 对齐资产
    expo = asset_factor_exposure.reindex(w.index).astype(float).fillna(0.0)
    # 组合原暴露
    port_expo = (w @ expo).to_dict()  # dict[factor] = 当前暴露
    # 算每个因子需要的调整量 Δe = target - current
    delta_expo = {k: target_exposure - v for k, v in port_expo.items()}

    # 对每个因子算资产层面的调整比例 λ_k = (target - e_k) / sum_i expo_{i,k}^2
    # 然后 w_i += λ_k * expo_{i,k}（简单相加，实际是最小二乘解多因子约束，但近似可接受）
    w_new = w.copy()
    for factor_name, factor_delta in delta_expo.items():
        col = expo[factor_name].to_numpy(dtype=float)
        denom = (col ** 2).sum()
        if denom < 1e-12:
            continue
        lam = factor_delta / denom
        w_new = w_new + lam * col
    # 防负权重（空头场景另议，这里做多为主就截断）
    w_new = w_new.clip(lower=1e-8)
    w_new /= w_new.sum()
    return {idx: float(val) for idx, val in w_new.items()}


def style_diversification_score(exposure: pd.DataFrame) -> float:
    """风格分散度：暴露绝对值的倒数加权平均。

    S = 1 / mean_k |β_k|
    暴露接近 0 → 分数高（好）；暴露大 → 分数低（风格集中）。
    """
    abs_beta = exposure["exposure"].abs().replace(0.0, np.nan)
    if abs_beta.isna().all():
        return 0.0
    mean_abs = abs_beta.mean()
    if mean_abs is None or mean_abs < 1e-12:
        return 0.0
    return float(1.0 / mean_abs)


# ── 封装类 ────────────────────────────────────────────────────────────────────

class FactorNeutralRisk:
    """因子中性化风控器入口。"""

    def calc_factor_exposure(
        self,
        portfolio_returns: pd.Series,
        factor_returns: pd.DataFrame,
    ) -> pd.DataFrame:
        return calc_factor_exposure(portfolio_returns, factor_returns)

    def neutralize_portfolio(
        self,
        weights: dict[str, float],
        asset_factor_exposure: pd.DataFrame,
        target_exposure: float = 0.0,
    ) -> dict[str, float]:
        return neutralize_portfolio(weights, asset_factor_exposure, target_exposure=target_exposure)

    def style_diversification_score(self, exposure: pd.DataFrame) -> float:
        return style_diversification_score(exposure)
