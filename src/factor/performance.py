"""
因子绩效分析：IC/ICIR/分位收益/多空组合/换手率/Tear Sheet。

纯 pandas/numpy + matplotlib（matplotlib 画 Tear Sheet 用）。
所有函数纯函数：因子 Series + 未来收益 Series → 各种评价指标。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np
import pandas as pd


ForwardMode = Literal["next", "cum"]


def forward_return(close: pd.Series, horizon: int, mode: ForwardMode = "next") -> pd.Series:
    """未来 horizon 根的收益（对齐到当前，所以 shift(-horizon)）。

    mode="next"  : 第 horizon+1 根的单根收益，适合短期择时
    mode="cum"   : 未来 horizon 根的累计收益 (c / c.shift(horizon) - 1)，适合持仓 horizon 评估
    """
    c = pd.to_numeric(close, errors="coerce")
    if mode == "next":
        return c.pct_change().shift(-int(horizon))
    # cum
    return (c - c.shift(int(horizon))) / c.shift(int(horizon))


# ── IC / ICIR ────────────────────────────────────────────────────────────────

def ic_series(factor: pd.Series, fwd_ret: pd.Series, method: str = "spearman") -> pd.Series:
    """因子值与未来收益的滚动秩相关（IC）。

    多品种截面场景下应该按日期分组算，这里是单品种时序场景——
    把整段 factor 和 fwd_ret 对齐后，每根算一次 Spearman（实际上时序上就用全序列一次 IC）。
    如果要多品种截面 IC，需要在上层把 DataFrame pivot 过来再调用。

    method: "spearman"（秩相关，抗极值，默认）/ "pearson"
    """
    f = pd.to_numeric(factor, errors="coerce")
    r = pd.to_numeric(fwd_ret, errors="coerce")
    aligned = pd.concat([f, r], axis=1, keys=["f", "r"]).dropna()
    if len(aligned) < 10:
        return pd.Series(np.nan, index=f.index)
    if method == "spearman":
        return pd.Series([aligned["f"].corr(aligned["r"], method="spearman")] * len(f), index=f.index)
    return pd.Series([aligned["f"].corr(aligned["r"], method="pearson")] * len(f), index=f.index)


def ic_mean(factor: pd.Series, fwd_ret: pd.Series, method: str = "spearman") -> float:
    """全样本 IC 均值。直接 spearman(factor, fwd_ret) 的结果。"""
    f = pd.to_numeric(factor, errors="coerce")
    r = pd.to_numeric(fwd_ret, errors="coerce")
    m = f.notna() & r.notna()
    if m.sum() < 10:
        return np.nan
    return float(f[m].corr(r[m], method=method))


def icir(factor: pd.Series, fwd_ret: pd.Series, window: int = 60, method: str = "spearman") -> float:
    """ICIR = mean(IC_t) / std(IC_t)，IC 序列按滚动窗口算。

    衡量 IC 的**稳定性**：高 ICIR 说明因子每期都有效，不是靠极端期拉高均值。
    """
    f = pd.to_numeric(factor, errors="coerce")
    r = pd.to_numeric(fwd_ret, errors="coerce")
    ic_vals: list[float] = []
    w = max(10, int(window) // 2)
    for i in range(w, min(len(f), len(r))):
        fw = f.iloc[: i + 1]
        rw = r.iloc[: i + 1]
        mask = fw.notna() & rw.notna()
        if mask.sum() < w:
            ic_vals.append(np.nan)
            continue
        ic_vals.append(fw[mask].corr(rw[mask], method=method))
    ic_s = pd.Series(ic_vals, index=f.index[w : w + len(ic_vals)])
    ic_s = ic_s.dropna()
    if len(ic_s) < 5:
        return np.nan
    mu = ic_s.mean()
    sigma = ic_s.std()
    # ICIR 的 sigma 过小 → 因子 IC 序列几乎恒定（要么过拟合要么退化），
    # 直接返回 NaN 而不是巨大的 ICIR 数字。
    if sigma is None or sigma < 1e-4 or np.isnan(sigma):
        return np.nan
    return float(mu / sigma)


def ic_decay(
    factor: pd.Series,
    close: pd.Series,
    horizons: list[int] = None,
) -> pd.DataFrame:
    """IC 衰减：不同预测 horizon 下的 IC 均值。

    看因子对 1/5/10/20 根后收益的解释力衰减曲线。
    好的动量因子短期 IC 高、长期衰减；好的价值因子短期 IC 低、长期才显现。
    """
    if horizons is None:
        horizons = [1, 3, 5, 10, 20, 40, 60]
    rows: list[dict[str, float | int]] = []
    for h in horizons:
        fr = forward_return(close, h, mode="cum")
        ic_m = ic_mean(factor, fr)
        rows.append({"horizon": h, "ic_spearman": ic_m})
    return pd.DataFrame(rows)


# ── 分位收益（时序单品种版） ──────────────────────────────────────────────────

def quantile_returns_ts(
    factor: pd.Series,
    fwd_ret: pd.Series,
    n_quantile: int = 5,
    window: int = 60,
) -> pd.DataFrame:
    """时序版分位收益：每个时点在过去 window 根里按因子分五档，看未来收益。

    单品种时序上做"分组"的替代：用滚动分位数排名把当前因子值归到某一档。
    返回 DataFrame 列 q1~q{n}（q1=最低档，q{n}=最高档），索引=factor.index。

    注意：这不是真正的截面分组（同一日期跨品种），而是"自身历史上的相对位置"。
    对于"因子高的时候后面大概率涨"的择时因子，这个统计量足够用。
    """
    from src.indicators.timeseries import ts_rank
    f = pd.to_numeric(factor, errors="coerce")
    r = pd.to_numeric(fwd_ret, errors="coerce")
    rank = ts_rank(f, window)
    # 把 0~1 映射到 1~n_quantile 整数档位（floor + clip 上界）。
    # 保留 float dtype（NaN 不做截断），比较 bucket == q 时 NaN 自动返回 False。
    raw = (rank * n_quantile).clip(upper=n_quantile - 1e-9)
    bucket = raw.apply(lambda x: float(int(x) + 1) if pd.notna(x) else np.nan)
    out = pd.DataFrame(index=f.index)
    for q in range(1, n_quantile + 1):
        mask = bucket == q
        out[f"q{q}"] = r.where(mask)
    return out


# ── 多空组合（时序版） ────────────────────────────────────────────────────────

def long_short_ts(
    factor: pd.Series,
    fwd_ret: pd.Series,
    window: int = 60,
    long_q: float = 0.8,
    short_q: float = 0.2,
) -> pd.Series:
    """时序多空：当前因子值在自身历史 top long_q → 多头收益；在 bottom short_q → 空头收益（取反）。

    long_q=0.8 表示 top 20%；short_q=0.2 表示 bottom 20%。
    中间区域返回 NaN（不持仓）。
    """
    from src.indicators.timeseries import ts_rank
    f = pd.to_numeric(factor, errors="coerce")
    r = pd.to_numeric(fwd_ret, errors="coerce")
    rank = ts_rank(f, window)
    ls = pd.Series(np.nan, index=f.index)
    long_mask = rank >= long_q
    short_mask = rank <= short_q
    ls[long_mask] = r[long_mask]
    ls[short_mask] = -r[short_mask]
    return ls


def turnover_ts(
    factor: pd.Series,
    window: int = 60,
    n_quantile: int = 5,
) -> pd.Series:
    """时序换仓率：每根的因子 rank 档位 vs 上一根的档位变化绝对值 / 总档数。

    换手率高 = 因子值波动大，调仓频繁，实盘摩擦成本高。
    """
    from src.indicators.timeseries import ts_rank
    f = pd.to_numeric(factor, errors="coerce")
    rank = ts_rank(f, window)
    raw = (rank * n_quantile).clip(upper=n_quantile - 1e-9)
    bucket = raw.apply(lambda x: float(int(x) + 1) if pd.notna(x) else np.nan)
    prev = bucket.shift(1)
    return (bucket - prev).abs().fillna(0.0) / n_quantile


# ── 汇总 dataclass ────────────────────────────────────────────────────────────

@dataclass
class FactorPerf:
    """因子绩效摘要。"""
    ic_mean: float | None
    icir: float | None
    ic_decay: pd.DataFrame | None
    q5_q1: float | None          # 多空收益均值（时序版 q5 - q1）
    ls_sharpe: float | None      # 时序多空组合的 Sharpe（年化假设 250 根/年）
    turnover_mean: float | None  # 平均换手率
    n_samples: int


def evaluate_factor(
    factor: pd.Series,
    close: pd.Series,
    horizon: int = 10,
    mode: ForwardMode = "cum",
    window: int = 60,
    n_quantile: int = 5,
    horizons_ic: list[int] | None = None,
) -> FactorPerf:
    """一站式评估：算 IC、ICIR、IC 衰减、分位收益差、多空 Sharpe、换手率。"""
    f = pd.to_numeric(factor, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")
    # 强制 f 和 c 对齐到共同 index + 共同 dropna（尾部 fwd_ret 天然 NaN），
    # 保证下游所有布尔索引同源等长，不依赖调用方。
    common = f.index.intersection(c.index)
    f = f.loc[common]
    c = c.loc[common]
    fwd_ret = forward_return(c, horizon, mode)
    both = pd.concat([f, fwd_ret], axis=1, keys=["f", "fr"]).dropna()
    f = both["f"]
    fwd_ret = both["fr"]

    ic_m = ic_mean(f, fwd_ret)
    icir_val = icir(f, fwd_ret, window=max(20, window))
    ic_d = ic_decay(f, c, horizons=horizons_ic)

    # 分位收益
    qr = quantile_returns_ts(f, fwd_ret, n_quantile=n_quantile, window=window)
    q_high = qr[f"q{n_quantile}"].mean()
    q_low = qr["q1"].mean()
    q5_q1 = (q_high - q_low) if not (np.isnan(q_high) or np.isnan(q_low)) else None

    # 多空 Sharpe
    ls = long_short_ts(f, fwd_ret, window=window)
    ls = ls.dropna()
    if len(ls) >= 10 and ls.std() > 0:
        ls_sharpe = float(ls.mean() / ls.std() * np.sqrt(250))
    else:
        ls_sharpe = None

    # 换手率
    to = turnover_ts(f, window=window, n_quantile=n_quantile)
    to_mean = float(to.mean())

    n_valid = int(f.notna().sum())

    return FactorPerf(
        ic_mean=float(ic_m) if ic_m is not None and not np.isnan(ic_m) else None,
        icir=float(icir_val) if icir_val is not None and not np.isnan(icir_val) else None,
        ic_decay=ic_d,
        q5_q1=float(q5_q1) if q5_q1 is not None else None,
        ls_sharpe=ls_sharpe,
        turnover_mean=to_mean,
        n_samples=n_valid,
    )


# ── Tear Sheet（matplotlib，纯本地出图） ────────────────────────────────────

def tear_sheet(
    factor: pd.Series,
    close: pd.Series,
    horizon: int = 10,
    mode: ForwardMode = "cum",
    window: int = 60,
    n_quantile: int = 5,
    save_path: str | None = None,
) -> None:
    """在 matplotlib figure 上画因子 Tear Sheet（IC 衰减 + 分位收益 + 多空累积 + 换手率）。

    不返回任何值，只画图/存图。show() 靠上层调用。
    """
    import matplotlib
    matplotlib.use("Agg")  # 无头
    import matplotlib.pyplot as plt
    plt.rcParams["font.sans-serif"] = ["SimHei", "Microsoft YaHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    f = pd.to_numeric(factor, errors="coerce")
    c = pd.to_numeric(close, errors="coerce")
    # 关键对齐：factor 可能已 dropna（压缩了 index），close 是全量。
    # 取共同有值的索引交集，保证后续所有布尔索引都同源等长。
    common = f.index.intersection(c.index)
    f = f.loc[common]
    c = c.loc[common]
    fwd_ret = forward_return(c, horizon, mode)
    # fwd_ret 尾部 horizon 行天然是 NaN（shift(-horizon) 越界），和 f 共同 dropna。
    both = pd.concat([f, fwd_ret], axis=1, keys=["f", "fr"]).dropna()
    f = both["f"]
    fwd_ret = both["fr"]

    perf = evaluate_factor(f, c, horizon=horizon, mode=mode, window=window, n_quantile=n_quantile)

    fig, axes = plt.subplots(2, 2, figsize=(14, 10))
    fig.suptitle(f"因子 Tear Sheet  horizon={horizon}  window={window}", fontsize=14)

    # 1. IC 衰减
    ax = axes[0, 0]
    if perf.ic_decay is not None:
        ax.bar(perf.ic_decay["horizon"].astype(str), perf.ic_decay["ic_spearman"], color="steelblue")
        ax.axhline(0, color="gray", lw=0.5)
        ax.set_title("IC 衰减曲线")
        ax.set_xlabel("预测 horizon (根)")
        ax.set_ylabel("Spearman IC")

    # 2. 分位收益均值（时序版 q1~q5）
    ax = axes[0, 1]
    qr = quantile_returns_ts(f, fwd_ret, n_quantile=n_quantile, window=window)
    q_means = [qr[f"q{i}"].mean() for i in range(1, n_quantile + 1)]
    ax.bar([f"Q{i}" for i in range(1, n_quantile + 1)], q_means, color="coral")
    ax.axhline(0, color="gray", lw=0.5)
    ax.set_title("分位收益均值 (时序版)")
    ax.set_ylabel("未来收益均值")

    # 3. 多空累积曲线
    ax = axes[1, 0]
    ls = long_short_ts(f, fwd_ret, window=window).dropna()
    if len(ls) > 0:
        cum = (1 + ls).cumprod() - 1
        ax.plot(cum.index, cum.values, color="seagreen", lw=1.2)
        ax.axhline(0, color="gray", lw=0.5)
        ax.set_title(f"多空组合累积收益  Sharpe={perf.ls_sharpe:.2f}" if perf.ls_sharpe else "多空组合累积收益")

    # 4. 换手率序列
    ax = axes[1, 1]
    to = turnover_ts(f, window=window, n_quantile=n_quantile)
    ax.plot(to.index, to.values, color="darkorange", lw=0.8)
    ax.axhline(to.mean(), color="red", lw=0.8, ls="--", label=f"均值 {to.mean():.3f}")
    ax.set_title("换手率 (档位变化)")
    ax.legend()

    # 文本区放 IC / ICIR
    txt = (
        f"IC mean = {perf.ic_mean:.4f}" if perf.ic_mean is not None else "IC mean = N/A"
    )
    if perf.icir is not None:
        txt += f"   ICIR = {perf.icir:.2f}"
    if perf.q5_q1 is not None:
        txt += f"   Q5-Q1 = {perf.q5_q1:.4f}"
    if perf.turnover_mean is not None:
        txt += f"   Turnover = {perf.turnover_mean:.3f}"
    fig.text(0.5, 0.01, txt, ha="center", fontsize=10)

    plt.tight_layout(rect=(0, 0.05, 1, 0.96))
    if save_path:
        plt.savefig(save_path, dpi=100, bbox_inches="tight")
        plt.close(fig)
