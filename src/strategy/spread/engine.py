"""
价差交易引擎：协整检验 → 价差构造 → zscore 均值回归 → 统计套利信号。

路线图 3.4.1 完整落地。所有方法纯 pandas/numpy + statsmodels.api。

不依赖 src.strategy（除了本目录），不依赖 src.ui。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass
class CointegrationResult:
    """协整检验结果（Engle-Granger 两步法）。"""

    p_value: float                   # Engle-Granger H0（无协整）p-value
    hedge_ratio: float               # 协整向量（leg1 ~ ratio * leg2 + constant + residual）
    constant: float                  # 协整回归截距
    residuals: pd.Series             # 协整残差（stationary if cointegrated）
    adf_stat: float                  # ADF 统计量（残差的平稳性检验）
    nobs: int                        # 有效样本量

    @property
    def cointegrated(self) -> bool:
        """p_value < 0.05 认为有协整关系（残差平稳）。"""
        return self.p_value < 0.05


@dataclass
class StatArbSignal:
    """统计套利信号 + 辅助指标。"""

    signals: pd.Series               # -1 (short spread), 0 (flat), +1 (long spread)
    spread: pd.Series                # 价差 = leg1 - ratio * leg2
    zscore: pd.Series                # 滚动 zscore
    entry_z: float
    exit_z: float
    exit_on_reverse: bool


# ── SpreadEngine ─────────────────────────────────────────────────────────────

class SpreadEngine:
    """价差交易核心：从协整检验到均值回归信号。

    用法::

        engine = SpreadEngine()
        # 1. 检验协整
        coint = engine.cointegration_test(rb_price, hc_price)
        if coint.cointegrated:
            # 2. 用估计的 hedge ratio 构造价差
            spread = engine.calc_spread(rb_price, hc_price, ratio=coint.hedge_ratio)
            # 3. 滚动 zscore
            z = engine.calc_zscore(spread, window=60)
            # 4. 统计套利信号
            sig = engine.statistical_arbitrage(spread, entry_z=2.0, exit_z=0.5)
    """

    def __init__(self, random_state: int = 42) -> None:
        self.random_state = int(random_state)

    # ── 核心方法 ────────────────────────────────────────────────────────────

    def calc_spread(
        self,
        leg1: pd.Series,
        leg2: pd.Series,
        ratio: float = 1.0,
        *,
        constant: float = 0.0,
    ) -> pd.Series:
        """价差 = leg1 - ratio * leg2 + constant。

        ratio 通常从 cointegration_test 或 rolling_hedge_ratio 得到。
        constant 把价差中心化到 0 附近，便于 zscore。
        """
        s1 = pd.to_numeric(leg1, errors="coerce")
        s2 = pd.to_numeric(leg2, errors="coerce")
        spread = s1 - float(ratio) * s2 + float(constant)
        spread.name = "spread"
        return spread

    def calc_zscore(
        self,
        spread: pd.Series,
        window: int = 60,
        *,
        min_periods: int | None = None,
    ) -> pd.Series:
        """滚动 zscore = (spread - rolling_mean) / rolling_std。

        价差本身可能非平稳，但在足够长的窗口里 zscore 近似平稳（均值 0、方差 1）。
        """
        s = pd.to_numeric(spread, errors="coerce")
        if min_periods is None:
            min_periods = max(10, window // 3)
        rmean = s.rolling(window, min_periods=min_periods).mean()
        rstd = s.rolling(window, min_periods=min_periods).std(ddof=1)
        # std=0 时安全除法
        z = (s - rmean) / rstd.replace(0.0, np.nan)
        z.name = "spread_zscore"
        return z

    def statistical_arbitrage(
        self,
        spread: pd.Series,
        *,
        entry_z: float = 2.0,
        exit_z: float = 0.5,
        window: int = 60,
        exit_on_reverse: bool = True,
    ) -> StatArbSignal:
        """价差均值回归信号生成。

        entry_z=2.0：当 |zscore| > 2 时开仓（spread 被高估或低估）
        exit_z=0.5：当 |zscore| < 0.5 时平仓（回归均值附近）

        exit_on_reverse=True：反向穿越 0 也强制平仓（避免拖单）。

        信号语义：
        +1 = long spread  (买 leg1, 卖 ratio×leg2，赌 spread 收敛到均值)
        -1 = short spread (卖 leg1, 买 ratio×leg2，赌 spread 收敛到均值)
        0 = flat
        """
        if exit_z >= entry_z:
            raise ValueError(f"exit_z({exit_z}) 必须 < entry_z({entry_z})")

        z = self.calc_zscore(spread, window=window)

        # 状态机：flat → long/short → flat
        state = pd.Series(0, index=z.index, dtype=int)
        current = 0
        last_z = np.nan

        for i, z_val in z.items():
            if pd.isna(z_val):
                state[i] = 0
                current = 0
                continue

            if current == 0:
                # 等开仓条件
                if z_val <= -entry_z:
                    current = 1   # long spread (spread 被低估，等涨回来)
                elif z_val >= entry_z:
                    current = -1  # short spread (spread 被高估，等跌回来)
            else:
                # 持仓中，等平仓条件
                if current == 1:
                    # long spread：z 回到 ≥ -exit_z 就平（spread 回归均值上方）
                    if z_val >= -exit_z:
                        current = 0
                    elif exit_on_reverse and z_val > 0:
                        current = 0  # 反向穿越 0，说明 spread 可能过冲了
                elif current == -1:
                    # short spread：z 回到 ≤ +exit_z 就平
                    if z_val <= exit_z:
                        current = 0
                    elif exit_on_reverse and z_val < 0:
                        current = 0
            state[i] = current
            last_z = z_val

        return StatArbSignal(
            signals=state,
            spread=spread,
            zscore=z,
            entry_z=float(entry_z),
            exit_z=float(exit_z),
            exit_on_reverse=exit_on_reverse,
        )

    # ── 协整检验 ─────────────────────────────────────────────────────────────

    def cointegration_test(
        self,
        series1: pd.Series,
        series2: pd.Series,
        *,
        trend: str = "c",  # "c"=常数截距, "ct"=常数+线性趋势, "n"=无
    ) -> CointegrationResult:
        """Engle-Granger 协整检验（statsmodels.api.tsa.coint）。

        H0: 两序列无协整（残差非平稳）
        H1: 存在协整（残差平稳）
        p_value < 0.05 拒绝 H0 → 认为是协整对。

        返回 CointegrationResult，hedge_ratio 和 residuals 可直接给 calc_spread 用。
        """
        import statsmodels.api as sm

        s1 = pd.to_numeric(series1, errors="coerce")
        s2 = pd.to_numeric(series2, errors="coerce")
        common_idx = s1.dropna().index.intersection(s2.dropna().index)
        if len(common_idx) < 60:
            raise ValueError(f"有效样本太少: {len(common_idx)} < 60")

        y = s1.reindex(common_idx)
        x = s2.reindex(common_idx)

        # OLS 回归: leg1 = hedge_ratio * leg2 + constant + residual
        X = sm.add_constant(x)
        model = sm.OLS(y, X).fit()
        constant = float(model.params.get("const", 0.0))
        hedge_ratio = float(model.params.get(x.name if x.name else "x", model.params.iloc[1]))
        residuals = pd.Series(model.resid, index=common_idx, name="residuals")

        # ADF 检验残差平稳性 → 即 Engle-Granger 的 p-value
        # statsmodels.coint() 封装了这个流程，但我们已经算了 OLS，直接 ADF 更透明
        from statsmodels.tsa.stattools import adfuller

        adf_result = adfuller(residuals.to_numpy(), autolag="AIC", result_object=False)
        adf_stat = float(adf_result[0])
        # Engle-Granger 的 p-value 不是标准 ADF p-value（EG 分布不同）
        # 用 statsmodels.api.tsa.coint 拿到正确的 p-value
        try:
            from statsmodels.tsa.stattools import coint as _coint
            _, p_val, _ = _coint(
                y.to_numpy(), x.to_numpy(), trend=trend, autolag="AIC"
            )
            p_value = float(p_val)
        except Exception:  # noqa: BLE001
            # 回退：用残差 ADF 的 MacKinnon p-value
            p_value = float(adf_result[1])

        return CointegrationResult(
            p_value=p_value,
            hedge_ratio=hedge_ratio,
            constant=constant,
            residuals=residuals,
            adf_stat=adf_stat,
            nobs=len(common_idx),
        )

    # ── 辅助：滚动 hedge ratio ───────────────────────────────────────────────

    def rolling_hedge_ratio(
        self,
        leg1: pd.Series,
        leg2: pd.Series,
        window: int = 120,
        *,
        min_periods: int | None = None,
    ) -> pd.Series:
        """滚动 hedge ratio：每 window 根用 OLS 估计 leg1 = ratio * leg2 + constant。

        这是动态价差（rolling hedge）的核心——当两个品种的均衡关系随时间变化时用。
        静态 hedge ratio（协整检验一次估计的）适合更稳定的品种对。
        """
        s1 = pd.to_numeric(leg1, errors="coerce")
        s2 = pd.to_numeric(leg2, errors="coerce")
        if min_periods is None:
            min_periods = max(30, window // 3)

        # numpy.linalg.lstsq 滚动应用
        ratios = pd.Series(np.nan, index=s1.index)
        for end in range(min_periods, len(s1)):
            start = max(0, end - window)
            y = s1.iloc[start : end + 1].to_numpy(dtype=float)
            x = s2.iloc[start : end + 1].to_numpy(dtype=float)
            mask = np.isfinite(y) & np.isfinite(x)
            if mask.sum() < min_periods:
                continue
            yv = y[mask]
            xv = x[mask]
            A = np.column_stack([xv, np.ones(len(xv))])
            try:
                coef, *_ = np.linalg.lstsq(A, yv, rcond=None)
                ratios.iloc[end] = float(coef[0])
            except np.linalg.LinAlgError:
                continue
        ratios.name = "hedge_ratio"
        return ratios


__all__ = [
    "SpreadEngine",
    "CointegrationResult",
    "StatArbSignal",
]
