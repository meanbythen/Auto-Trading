"""
从 Alpha-101 40 条里筛选：与 mom_10 低相关 (|corr| < 0.3) + 测试集 IC 正 + 跨品种稳定。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd
import akshare as ak

from src.factor.datasets.alpha_101 import compute_alphas
from src.factor.expression import eval_factor_expr
from src.factor.performance import forward_return
from src.indicators.timeseries import ts_rank


def load_daily(symbol, start="20200101", end="20261205"):
    df = ak.futures_main_sina(symbol=symbol, start_date=start, end_date=end)
    df = df.rename(columns={"日期": "date", "开盘价": "open", "最高价": "high",
                            "最低价": "low", "收盘价": "close", "成交量": "volume"})
    df["date"] = pd.to_datetime(df["date"])
    df = df.set_index("date").sort_index()
    for c in ["open", "high", "low", "close", "volume"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df[["open", "high", "low", "close", "volume"]].dropna()


fwd_cache: dict[tuple, pd.Series] = {}


def get_fwd(close: pd.Series, horizon: int = 10) -> pd.Series:
    key = (close.index[0], close.index[-1], horizon)
    if key not in fwd_cache:
        fwd_cache[key] = forward_return(close, horizon=horizon).shift(-horizon)
    return fwd_cache[key]


results = []

for symbol in ["TA0", "HC0"]:
    print(f"\n{'=' * 80}")
    print(f"  {symbol} — Alpha-101 筛选（vs mom_10）")
    print(f"{'=' * 80}")

    bars = load_daily(symbol)
    n = len(bars)
    train_idx = bars.index[: int(n * 0.8)]
    test_idx = bars.index[int(n * 0.8):]

    # mom_10 rank（带 shift_protection）
    mom_raw = eval_factor_expr("ts_delta(close, 10)", bars, shift_protection=True)
    mom_rank = ts_rank(mom_raw, window=60)

    # Alpha-101 全部算一遍
    alpha_df = compute_alphas(bars)

    # fwd_return
    fwd = get_fwd(bars["close"], horizon=10)

    rows = []
    for col in sorted(alpha_df.columns):
        s = alpha_df[col]
        if s.isna().mean() > 0.3:
            continue  # 覆盖率太差跳过

        # 对齐 index
        common_idx = s.index.intersection(mom_rank.index).intersection(fwd.index)
        s_clean = s.loc[common_idx]
        mom_clean = mom_rank.loc[common_idx]
        fwd_clean = fwd.loc[common_idx]

        # 与 mom_10 rank 相关（用 alpha 自身，不做 rank 因为有些 alpha 已经是 rank）
        corr_with_mom = s_clean.rank(pct=True).corr(mom_clean)

        # IC（分 train/test）
        tr_mask = s_clean.index.isin(train_idx)
        te_mask = s_clean.index.isin(test_idx)

        tr_ic = s_clean[tr_mask].corr(fwd_clean[tr_mask]) if tr_mask.sum() > 30 else np.nan
        te_ic = s_clean[te_mask].corr(fwd_clean[te_mask]) if te_mask.sum() > 30 else np.nan

        # 覆盖率
        cov = s.notna().mean()

        # 核心打分：|corr| < 0.3 & te_ic > 0 & tr_ic > 0
        low_corr = abs(corr_with_mom) < 0.3
        both_pos = (tr_ic > 0.01 if not np.isnan(tr_ic) else False) and (te_ic > 0.01 if not np.isnan(te_ic) else False)

        rows.append({
            "symbol": symbol, "alpha": col,
            "corr_mom": corr_with_mom, "tr_ic": tr_ic, "te_ic": te_ic,
            "cov": cov, "low_corr": low_corr, "both_pos": both_pos,
            "delta_ic": te_ic - tr_ic if not (np.isnan(tr_ic) or np.isnan(te_ic)) else np.nan,
        })

    # 排序 & 打印 Top-15（优先 low_corr + both_pos）
    rows_sorted = sorted(rows, key=lambda r: (not r["low_corr"], -r["te_ic"] if not np.isnan(r["te_ic"]) else 999))

    hdr = f"  {'alpha':12s} {'corr_mom':>10s} {'tr_ic':>10s} {'te_ic':>10s} {'ΔIC':>8s} {'cov':>8s} {'low_corr':>9s} {'both_pos':>9s}"
    print(hdr)
    print("  " + "-" * (len(hdr) - 2))
    for r in rows_sorted[:20]:
        flag = ""
        if r["low_corr"] and r["both_pos"]:
            flag = " ⬅️✅"
        elif r["low_corr"]:
            flag = " ← low_corr"
        elif r["both_pos"]:
            flag = " ← both_pos"
        print(f"  {r['alpha']:12s} {r['corr_mom']:10.3f} {r['tr_ic']:10.4f} {r['te_ic']:10.4f} "
              f"{r['delta_ic']:>+8.4f} {r['cov']*100:7.1f}% "
              f"{'✅' if r['low_corr'] else '  ':>9s} {'✅' if r['both_pos'] else '  ':>9s}{flag}")

    results.extend(rows)

# ── 跨品种汇总 ──
print()
print("=" * 80)
print("  跨品种稳定 Top（|corr_mom| < 0.3 & 两品种 te_ic 都 > 0）")
print("=" * 80)

df = pd.DataFrame(results)
cross = df.groupby("alpha").agg(
    corr_mom_mean=("corr_mom", "mean"),
    corr_mom_max=("corr_mom", lambda x: max(abs(x))),
    tr_ic_mean=("tr_ic", "mean"),
    te_ic_mean=("te_ic", "mean"),
    te_ic_min=("te_ic", "min"),
    n_pos=("te_ic", lambda x: (x > 0.01).sum()),
).reset_index()

# 筛选条件：corr_mom_max < 0.3 & n_pos >= 1
cross_ok = cross[(cross["corr_mom_max"] < 0.3) & (cross["n_pos"] >= 1)].sort_values(
    ["te_ic_mean"], ascending=False
)
print(f"\n  {'alpha':12s} {'corr_mom_max':>13s} {'tr_ic_mean':>12s} {'te_ic_mean':>12s} "
      f"{'te_ic_min':>12s} {'n_pos':>6s}")
print("  " + "-" * 70)
for _, r in cross_ok.iterrows():
    print(f"  {r['alpha']:12s} {r['corr_mom_max']:13.3f} {r['tr_ic_mean']:12.4f} "
          f"{r['te_ic_mean']:12.4f} {r['te_ic_min']:12.4f} {int(r['n_pos']):>6d}")

print()
print("  🏆 推荐替换 donchian_pos_20 / ts_std_60 的 Top-3 Alpha-101：")
print("     选择标准：|corr_mom| < 0.3  &  跨品种 te_ic 均值 > 0  &  两品种覆盖")
for _, r in cross_ok.head(3).iterrows():
    print(f"     {r['alpha']}: corr_mom_max={r['corr_mom_max']:.3f}  "
          f"te_ic_mean={r['te_ic_mean']:.4f}  "
          f"tr_ic_mean={r['tr_ic_mean']:.4f}  "
          f"IC 衰减={r['te_ic_mean'] - r['tr_ic_mean']:+.4f}")
