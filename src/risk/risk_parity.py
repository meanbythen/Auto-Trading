"""
风险平价 / 逆波动 / 目标波动 / CVaR 风险平价。

全纯 numpy：
- 风险平价（Equal Risk Contribution）用闭式解（只有对角协方差时）或简单迭代法（一般协方差）
- 逆波动（Inverse Volatility）闭式解，简单
- 目标波动（Target Volatility）按组合历史波动缩放
- CVaR 风险平价对 CVaR 的微分需要数值近似，但可以用滚动尾均值做代理

不引入 scipy.optimize / sklearn。
"""

from __future__ import annotations

import numpy as np
import pandas as pd


# ── 基础风险贡献 ──────────────────────────────────────────────────────────────

def risk_contribution(
    weights: np.ndarray | pd.Series,
    covariance: np.ndarray | pd.DataFrame,
) -> np.ndarray:
    """每个资产的风险贡献 = w_i * (Σ w)_i / std(w·r)。

    Σ 是协方差矩阵；std(w·r) = sqrt(w' Σ w)。
    风险贡献总和恰等于组合波动率。
    """
    w = np.asarray(weights, dtype=float)
    Sigma = np.asarray(covariance, dtype=float)
    port_var = w @ Sigma @ w
    port_std = float(np.sqrt(max(float(port_var), 0.0)))  # type: ignore[call-overload]
    if port_std < 1e-12:
        return np.zeros_like(w)
    marginal = Sigma @ w / port_std  # 边际风险贡献
    return w * marginal  # 每个资产的绝对风险贡献


# ── 逆波动率（Inverse Volatility） ──────────────────────────────────────────

def inverse_volatility_weights(
    returns_dict: dict[str, pd.Series],
) -> dict[str, float]:
    """w_i ∝ 1 / σ_i，归一化。最简单、最稳的分配法。

    隐含假设：资产之间不相关。当相关性低时和风险平价很接近。
    """
    names = list(returns_dict.keys())
    if not names:
        return {}
    vols = np.array([float(pd.to_numeric(returns_dict[n], errors="coerce").std()) for n in names])
    vols = np.where(vols > 0, vols, np.inf)
    inv = 1.0 / vols
    inv[~np.isfinite(inv)] = 0.0
    if inv.sum() < 1e-12:
        return {n: 1.0 / len(names) for n in names}
    inv /= inv.sum()
    return {names[i]: float(inv[i]) for i in range(len(names))}


# ── 风险平价（Equal Risk Contribution） ──────────────────────────────────────

def equal_risk_weights(
    covariance: np.ndarray | pd.DataFrame,
    max_iter: int = 100,
    tol: float = 1e-8,
) -> np.ndarray:
    """求解每个资产对组合风险的贡献相等的权重 w。

    算法（迭代法，无 scipy）：
    1. 初始权重 = 1/n
    2. 风险贡献 RC_i = w_i * (Σw)_i / sqrt(w'Σw)
    3. 调整 w_i ∝ w_i * (target RC / RC_i)  —— RC 太小 ⇒ 权重增大，RC 太大 ⇒ 权重减小
    4. 归一化，重复到收敛

    稳定性保护：
    - w 下界 1e-4（避免某个资产被挤没 → RC → 0 → delta → ∞）
    - 每次迭代 clip 权重
    """
    Sigma = np.asarray(covariance, dtype=float)
    n = Sigma.shape[0]
    w = np.ones(n) / n
    target_rc = 1.0 / n

    for _ in range(max_iter):
        rc = risk_contribution(w, Sigma)
        # RC 可能有微小负值（数值精度），取绝对值防除零
        safe_rc = np.maximum(np.abs(rc), 1e-6)
        delta = target_rc / safe_rc
        w_new = w * delta
        w_new = np.clip(w_new, 1e-4, None)  # 下界保护
        w_new /= w_new.sum()
        if np.abs(w_new - w).max() < tol:
            w = w_new
            break
        w = w_new

    w = np.clip(w, 1e-4, None)
    w /= w.sum()
    return w


def equal_risk_weights_from_returns(
    returns_dict: dict[str, pd.Series],
) -> dict[str, float]:
    """方便入口：收益率 dict → 协方差 → 风险平价权重 → dict。"""
    names = list(returns_dict.keys())
    if not names:
        return {}
    if len(names) == 1:
        return {names[0]: 1.0}
    frame = pd.DataFrame(returns_dict)
    Sigma = frame.cov().to_numpy(dtype=float)
    weights = equal_risk_weights(Sigma)
    return {names[i]: float(weights[i]) for i in range(len(names))}

def target_volatility_weights(
    returns_dict: dict[str, pd.Series],
    target_vol: float = 0.15,
    weights: dict[str, float] | None = None,
    risk_free_rate: float = 0.0,
    annualization: float = 250.0,
) -> dict[str, float]:
    """把组合按历史年化波动率缩放到 target_vol。

    weights 不传时默认等权。target_vol=0.15 指年化 15%。
    如果历史波动 > target_vol → 缩小仓位；如果历史波动低 → 扩大（通常会设 max leverage 在外层）。
    返回的权重是**缩放后的风险预算**（sum 不等于 1，可能 < 1）。
    """
    names = list(returns_dict.keys())
    if not names:
        return {}
    w = np.array([weights.get(n, 1.0 / len(names)) for n in names], dtype=float) if weights else np.ones(len(names)) / len(names)
    frame = pd.DataFrame(returns_dict)
    Sigma = frame.cov().to_numpy(dtype=float)
    port_var = w @ Sigma @ w
    port_vol_daily = np.sqrt(max(port_var, 0.0))
    port_vol_annual = port_vol_daily * np.sqrt(annualization)
    if port_vol_annual < 1e-12:
        # 历史没波动（不可能发生但防呆）
        scale = 1.0
    else:
        scale = target_vol / port_vol_annual
    scaled = w * scale
    return {names[i]: float(scaled[i]) for i in range(len(names))}


# ── CVaR 风险平价（尾部风险贡献相等） ────────────────────────────────────────

def cvar_risk_contribution(
    weights: np.ndarray,
    returns_frame: pd.DataFrame,
    alpha: float = 0.95,
) -> np.ndarray:
    """用滚动尾部样本做 CVaR 风险贡献（数值近似）。

    CVaR_α(w·r) ≈ E[w·r | w·r ≤ q_α(w·r)]
    对 w_i 的边际贡献 ≈ E[r_i | w·r ≤ q_α]
    绝对贡献 = w_i * 边际贡献
    """
    n = weights.shape[0]
    returns_frame.columns.tolist()
    port_ret = returns_frame.to_numpy(dtype=float) @ weights
    threshold = np.quantile(port_ret, 1.0 - alpha)  # VaR 点（下尾）
    tail_mask = port_ret <= threshold
    if tail_mask.sum() < 2:
        return np.zeros(n)
    tail_rets = returns_frame.to_numpy(dtype=float)[tail_mask]
    marginal = tail_rets.mean(axis=0)
    return weights * marginal  # 绝对值


def cvar_risk_parity(
    returns_dict: dict[str, pd.Series],
    alpha: float = 0.95,
    max_iter: int = 100,
    tol: float = 1e-8,
) -> dict[str, float]:
    """在 CVaR 空间里做风险平价（尾部风险贡献相等）。"""
    names = list(returns_dict.keys())
    if not names:
        return {}
    if len(names) == 1:
        return {names[0]: 1.0}

    frame = pd.DataFrame(returns_dict)
    n = len(names)
    w = np.ones(n) / n
    target = 1.0 / n

    for _ in range(max_iter):
        rc = cvar_risk_contribution(w, frame, alpha)
        safe = np.where(np.abs(rc) > 1e-10, rc, 1e-10)
        # 尾部风险贡献通常是负的，取绝对值调整
        delta = target / np.abs(safe)
        w_new = w * delta
        w_new = np.clip(w_new, 1e-8, None)
        w_new /= w_new.sum()
        if np.abs(w_new - w).max() < tol:
            w = w_new
            break
        w = w_new

    w = np.clip(w, 1e-4, None)
    w /= w.sum()
    return {names[i]: float(w[i]) for i in range(len(names))}


# ── 封装类 ────────────────────────────────────────────────────────────────────

class RiskParityAllocator:
    """风险平价分配器入口：给一组日收益率 → 输出多种分配方案对比。"""

    def risk_contribution(self, weights: dict[str, float], returns_dict: dict[str, pd.Series]) -> dict[str, float]:
        frame = pd.DataFrame(returns_dict)
        Sigma = frame.cov().to_numpy(dtype=float)
        w = np.array([weights.get(n, 0.0) for n in frame.columns], dtype=float)
        rc = risk_contribution(w, Sigma)
        return {frame.columns[i]: float(rc[i]) for i in range(len(frame.columns))}

    def equal_risk_weights(self, returns_dict: dict[str, pd.Series]) -> dict[str, float]:
        return equal_risk_weights_from_returns(returns_dict)

    def inverse_volatility_weights(self, returns_dict: dict[str, pd.Series]) -> dict[str, float]:
        return inverse_volatility_weights(returns_dict)

    def cvoc_weights(
        self,
        returns_dict: dict[str, pd.Series],
        target_vol: float = 0.15,
        base_weights: dict[str, float] | None = None,
    ) -> dict[str, float]:
        """CVaR-on-Volatility：先 inverse vol 算基准分配，再缩放到目标波动。"""
        base = base_weights or inverse_volatility_weights(returns_dict)
        return target_volatility_weights(returns_dict, target_vol=target_vol, weights=base)
