"""
高级风险度量：历史 VaR / CVaR、参数 VaR（正态假设）、Cornish-Fisher（考虑偏度峰度）。

纯 numpy/pandas：Cornish-Fisher 需要正态分布的 z_p 分位数，用 Abramowitz-Stegun 近似；
偏度/峰度用 pandas.skew/kurtosis。不引入 scipy.stats。
"""

from __future__ import annotations

import numpy as np
import pandas as pd


# ── 正态分布分位数（Abramowitz-Stegun 近似，足够精确） ────────────────────────

def _norm_ppf(p: float) -> float:
    """标准正态的 p 分位数（逆 CDF）。p ∈ (0, 1)。

    Abramowitz & Stegun formula 26.2.23，最大绝对误差 < 3e-7。
    """
    # 处理边界
    if p <= 0.0:
        return -np.inf
    if p >= 1.0:
        return np.inf

    # 对称处理：p > 0.5 算 1-p 再取反
    sign = -1.0 if p < 0.5 else 1.0
    pp = min(p, 1.0 - p)
    t = np.sqrt(-2.0 * np.log(pp))
    # 多项式系数
    c0 = 2.515517
    c1 = 0.802853
    c2 = 0.010328
    d1 = 1.432788
    d2 = 0.189269
    d3 = 0.001308
    numer = c0 + c1 * t + c2 * t * t
    denom = 1.0 + d1 * t + d2 * t * t + d3 * t * t * t
    return sign * (t - numer / denom)


# ── 历史 VaR / CVaR ──────────────────────────────────────────────────────────

def historical_var(returns: pd.Series | np.ndarray, confidence: float = 0.95) -> float:
    """历史 VaR = 下尾分位数的绝对值（通常给正数）。

    confidence=0.95 → 5% 分位数 = 最差的 5% 日收益。
    """
    r = pd.to_numeric(returns, errors="coerce").dropna()
    if len(r) < 10:
        return np.nan
    alpha = 1.0 - confidence
    q = np.quantile(r, alpha)
    return float(abs(q))


def historical_cvar(returns: pd.Series | np.ndarray, confidence: float = 0.95) -> float:
    """历史 CVaR = 超过 VaR 的那部分下尾的均值（绝对值）。

    CVaR 比 VaR 对尾部更敏感，是风险平价常用的风险度量。
    """
    r = pd.to_numeric(returns, errors="coerce").dropna()
    if len(r) < 10:
        return np.nan
    alpha = 1.0 - confidence
    var_q = np.quantile(r, alpha)
    tail = r[r <= var_q]
    if len(tail) == 0:
        return float(abs(var_q))
    return float(abs(tail.mean()))


# ── 参数 VaR（正态假设） ─────────────────────────────────────────────────────

def parametric_var(
    returns: pd.Series | np.ndarray,
    confidence: float = 0.95,
    annualization: float = 1.0,
) -> float:
    """正态假设下的 VaR：VaR_α = μ - z_α * σ。

    annualization=250 时把 σ 年化。
    """
    r = pd.to_numeric(returns, errors="coerce").dropna()
    if len(r) < 10:
        return np.nan
    mu = r.mean()
    sigma = r.std(ddof=1) * np.sqrt(annualization)
    z = _norm_ppf(1.0 - confidence)  # 负的
    return float(abs(mu + z * sigma))


def parametric_cvar(
    returns: pd.Series | np.ndarray,
    confidence: float = 0.95,
    annualization: float = 1.0,
) -> float:
    """正态假设下的 CVaR = μ - σ * φ(z_α) / (1 - α)。

    φ = 标准正态 PDF，z_α = norm.ppf(α)（负的）。
    """
    r = pd.to_numeric(returns, errors="coerce").dropna()
    if len(r) < 10:
        return np.nan
    mu = r.mean()
    sigma = r.std(ddof=1) * np.sqrt(annualization)
    alpha = 1.0 - confidence
    z = _norm_ppf(alpha)
    phi = np.exp(-0.5 * z * z) / np.sqrt(2 * np.pi)
    return float(abs(mu - sigma * phi / alpha))


# ── Cornish-Fisher VaR（考虑偏度 + 峰度） ────────────────────────────────────

def cornish_fischer_var(
    returns: pd.Series | np.ndarray,
    confidence: float = 0.95,
    annualization: float = 1.0,
) -> float:
    """Cornish-Fisher VaR：在正态假设基础上修正偏度 S 和超额峰度 K。

    公式：z_cf = z + (z^2 - 1)*S/6 + (z^3 - 3*z)*K/24 - (2*z^3 - 5*z)*S^2/36
    然后 VaR_cf = |μ - z_cf * σ|。

    优点：捕获肥尾和偏斜；缺点：极端样本下不稳定（K 很大时 z_cf 会爆炸）。
    """
    r = pd.to_numeric(returns, errors="coerce").dropna()
    if len(r) < 30:
        # 样本不够算偏度峰度，退化成正态 VaR
        return parametric_var(r, confidence=confidence, annualization=annualization)

    mu = r.mean()
    sigma = r.std(ddof=1) * np.sqrt(annualization)
    skew = r.skew()
    kurt = r.kurtosis()  # pandas kurtosis 是超额峰度（正态=0）

    alpha = 1.0 - confidence
    z = _norm_ppf(alpha)
    # Cornish-Fisher 展开（三阶偏度 + 四阶峰度项）
    z_cf = (
        z
        + (z * z - 1.0) * skew / 6.0
        + (z ** 3 - 3.0 * z) * kurt / 24.0
        - (2.0 * z ** 3 - 5.0 * z) * (skew ** 2) / 36.0
    )
    # 防爆炸：z_cf 不超过 ±6
    z_cf = np.clip(z_cf, -6.0, 6.0)
    return float(abs(mu - z_cf * sigma))


# ── 滚动指标（时序上看 VaR/CVaR 的变化） ──────────────────────────────────────

def rolling_var(
    returns: pd.Series,
    window: int = 250,
    confidence: float = 0.95,
    method: str = "historical",
) -> pd.Series:
    """滚动 VaR 序列：每天算一次过去 window 天的 VaR。

    method: "historical" / "parametric" / "cornish_fisher"
    """
    r = pd.to_numeric(returns, errors="coerce")

    def _calc(window_vals: np.ndarray) -> float:
        if len(window_vals) < 10:
            return np.nan
        s = pd.Series(window_vals)
        if method == "parametric":
            return parametric_var(s, confidence=confidence)
        if method == "cornish_fisher":
            return cornish_fischer_var(s, confidence=confidence)
        # historical
        return historical_var(s, confidence=confidence)

    return r.rolling(int(window), min_periods=max(10, int(window) // 2)).apply(_calc, raw=True)


def rolling_cvar(
    returns: pd.Series,
    window: int = 250,
    confidence: float = 0.95,
) -> pd.Series:
    """滚动历史 CVaR 序列。"""
    r = pd.to_numeric(returns, errors="coerce")

    def _calc(window_vals: np.ndarray) -> float:
        if len(window_vals) < 10:
            return np.nan
        return historical_cvar(pd.Series(window_vals), confidence=confidence)

    return r.rolling(int(window), min_periods=max(10, int(window) // 2)).apply(_calc, raw=True)


# ── 尾部风险预算 / 溃疡指数 / 最大回撤持续期 ──────────────────────────────────

def ulcer_index(equity_curve: pd.Series | np.ndarray) -> float:
    """溃疡指数（Ulcer Index）—— 回撤深度 × 回撤持续期 的平方根。

    Martin & McCann (1989) 提出，同时惩罚回撤的"深"和"久"。
    适合对比不同策略的下行风险——两个策略最大回撤相同，但一个回撤拖了 20 根、一个 10 根，
    ulcer_index 前者是后者的 √2 倍。

    计算步骤：
    1. 历史高点序列 running_max
    2. 回撤 = equity / running_max - 1（负值序列）
    3. ulcer_index = sqrt(mean(drawdown²)) —— 平方惩罚深度，均值惩罚持续期

    参数：
    - equity_curve：净值曲线（任何起点都行，内部会自动算）
    """
    eq = pd.to_numeric(equity_curve, errors="coerce").dropna()
    if len(eq) < 2:
        return np.nan
    peak = eq.cummax()
    dd = eq / peak - 1.0  # 回撤（负值或 0）
    # 只算非正的回撤（忽略净值创新高时 dd=0 的点——那些点不计入"溃疡"）
    dd_neg = dd[dd < 0]
    if len(dd_neg) == 0:
        return 0.0
    return float(np.sqrt(np.mean(dd_neg.to_numpy() ** 2)))


def max_drawdown_duration(equity_curve: pd.Series | np.ndarray) -> int:
    """最大回撤持续期：从历史高点到净值恢复新高的最长天数/根数。

    计算步骤：
    1. running_max = 历史高点
    2. 每根 bar 判断：是否创历史新高？是 → 回撤"归零"，duration 重新计数
    3. running duration 最大值 = 最长从高点到新高恢复的时间
    """
    eq = pd.to_numeric(equity_curve, errors="coerce").dropna()
    if len(eq) < 2:
        return 0
    peak = eq.cummax()
    is_new_high = eq >= peak  # 创历史新高（或新高附近浮点误差）
    # 每根新高触发一次"周期结束"，duration 归零
    durations: list[int] = []
    current = 0
    for v in is_new_high.to_numpy():
        if v:
            durations.append(current)
            current = 0
        else:
            current += 1
    durations.append(current)  # 最后一个没新高的周期
    return int(max(durations)) if durations else 0


def tail_risk_budget(
    returns_dict: dict[str, pd.Series | np.ndarray],
    *,
    target_cvar_budget: float = 0.05,
    confidence: float = 0.95,
) -> dict[str, float]:
    """尾部风险预算：按 CVaR 等风险贡献分配"可承受的尾部风险预算"。

    路线图 3.3.3 列了"tail_risk_budget"——给定一个总尾部风险预算（如 5% CVaR），
    按每个资产/策略的 CVaR 大小等风险分配。

    和 risk_parity（按波动率）不同，这是**只看尾部**的分配——高偏度/高峰度资产
    即使波动率和另一个资产相同，CVaR 也更大，分到的预算更少。

    返回 dict：{asset_name: risk_budget_proportion}，总和 ≈ 1.0。

    计算步骤：
    1. 每个资产算 historical_cvar（95%）
    2. 每个资产的"风险权重" = CVaR / sum(CVaR)
    3. 按权重分配 target_cvar_budget：{name: weight_i * target_cvar_budget}
    """
    cvar_values: dict[str, float] = {}
    for name, rets in returns_dict.items():
        try:
            cvar_values[name] = historical_cvar(rets, confidence=confidence)
        except Exception:
            cvar_values[name] = np.nan

    valid = {k: abs(v) for k, v in cvar_values.items() if np.isfinite(v)}
    if not valid:
        return {}
    total = sum(valid.values())
    if total == 0:
        return {k: 0.0 for k in valid}
    # 风险权重按"绝对 CVaR 比例"分配，权重越小分到的预算越多（反向）
    # 经典 Risk Budgeting：权重 = 1/CVaR / sum(1/CVaR)，即 CVaR 小的分到更多
    inv = {k: 1.0 / v for k, v in valid.items()}
    inv_total = sum(inv.values())
    budgets = {k: (v / inv_total) * target_cvar_budget for k, v in inv.items()}
    return budgets


# ── 封装类 ────────────────────────────────────────────────────────────────────

class AdvancedRiskMetrics:
    """高级风险度量入口：一站式算 VaR/CVaR/偏度/峰度/滚动序列。"""

    def summary(self, returns: pd.Series, confidence: float = 0.95) -> dict[str, float]:
        r = pd.to_numeric(returns, errors="coerce").dropna()
        return {
            "mean": float(r.mean()) if len(r) else np.nan,
            "vol_daily": float(r.std(ddof=1)) if len(r) else np.nan,
            "vol_annual": float(r.std(ddof=1) * np.sqrt(250)) if len(r) else np.nan,
            "skew": float(r.skew()) if len(r) >= 3 else np.nan,
            "excess_kurtosis": float(r.kurtosis()) if len(r) >= 4 else np.nan,
            f"historical_VaR_{int(confidence*100)}": historical_var(r, confidence=confidence),
            f"historical_CVaR_{int(confidence*100)}": historical_cvar(r, confidence=confidence),
            f"parametric_VaR_{int(confidence*100)}": parametric_var(r, confidence=confidence),
            f"cornish_fisher_VaR_{int(confidence*100)}": cornish_fischer_var(r, confidence=confidence),
        }

    def full_summary(
        self,
        returns: pd.Series,
        equity_curve: pd.Series | None = None,
        *,
        confidence: float = 0.95,
    ) -> dict[str, float]:
        """扩展版 summary：在 VaR/CVaR 基础上追加 ulcer_index / max_drawdown_duration。"""
        base = self.summary(returns, confidence=confidence)
        if equity_curve is not None:
            base["ulcer_index"] = ulcer_index(equity_curve)
            base["max_dd_duration"] = float(max_drawdown_duration(equity_curve))
            eq = pd.to_numeric(equity_curve, errors="coerce").dropna()
            if len(eq) > 1:
                peak = eq.cummax()
                dd = eq / peak - 1.0
                base["max_drawdown"] = float(dd.min())
        return base

    def historical_var(self, returns: pd.Series, confidence: float = 0.95) -> float:
        return historical_var(returns, confidence=confidence)

    def historical_cvar(self, returns: pd.Series, confidence: float = 0.95) -> float:
        return historical_cvar(returns, confidence=confidence)

    def parametric_var(self, returns: pd.Series, confidence: float = 0.95) -> float:
        return parametric_var(returns, confidence=confidence)

    def cornish_fischer_var(self, returns: pd.Series, confidence: float = 0.95) -> float:
        return cornish_fischer_var(returns, confidence=confidence)

    def rolling_var(self, returns: pd.Series, window: int = 250, confidence: float = 0.95) -> pd.Series:
        return rolling_var(returns, window=window, confidence=confidence)

    def rolling_cvar(self, returns: pd.Series, window: int = 250, confidence: float = 0.95) -> pd.Series:
        return rolling_cvar(returns, window=window, confidence=confidence)
