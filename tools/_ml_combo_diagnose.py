"""诊断脚本：分析等权组合 vs ML 加权组合的差异根因"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pandas as pd
from src.factor.expression import eval_factor_expr
from src.factor.performance import evaluate_factor
from src.indicators.timeseries import ts_rank
import akshare as ak


def load_daily(symbol, start="20200101", end="20261205"):
    df = ak.futures_main_sina(symbol=symbol, start_date=start, end_date=end)
    df = df.rename(columns={"日期": "date", "开盘价": "open", "最高价": "high",
                            "最低价": "low", "收盘价": "close", "成交量": "volume"})
    df["date"] = pd.to_datetime(df["date"])
    df = df.set_index("date").sort_index()
    for c in ["open", "high", "low", "close", "volume"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df[["open", "high", "low", "close", "volume"]].dropna()


FACTORS = {
    "mom_10": "ts_delta(close, 10)",
    "ts_std_60": "ts_std(close, 60)",
    "donchian_pos_20": "donchian_position(high, low, close, 20)",
}

ML_WEIGHTS = {
    "TA0": {"mom_10": 0.732, "ts_std_60": 0.175, "donchian_pos_20": 0.093},
    "HC0": {"mom_10": 0.829, "ts_std_60": 0.112, "donchian_pos_20": 0.059},
}

for symbol in ["TA0", "HC0"]:
    bars = load_daily(symbol)
    n = len(bars)
    train = bars.iloc[: int(n * 0.8)]
    test = bars.iloc[int(n * 0.8):]

    print()
    print("=" * 70)
    print(f"  {symbol} 因子诊断（{len(bars)} bars, train={len(train)}, test={len(test)}）")
    print("=" * 70)

    # ── 1. IC / ICIR 分训练集 vs 测试集 ──────────────────────────────
    print()
    print("  [1] IC / ICIR（shift_protection=True 防泄露）")
    hdr = f"  {'因子':20s} {'IC_train':>10s} {'IC_test':>10s} {'ΔIC':>8s} {'ICIR_train':>12s} {'ICIR_test':>12s} {'覆盖率':>8s}"
    print(hdr)
    print("  " + "-" * (len(hdr) - 2))
    for fname, expr in FACTORS.items():
        f_full = eval_factor_expr(expr, bars, shift_protection=True)
        f_tr = f_full.iloc[: int(n * 0.8)]
        f_te = f_full.iloc[int(n * 0.8):]
        c_tr = train["close"]
        c_te = test["close"]
        metrics_tr = evaluate_factor(f_tr, c_tr, horizon=10)
        metrics_te = evaluate_factor(f_te, c_te, horizon=10)
        ic_tr = metrics_tr.ic_mean
        ic_te = metrics_te.ic_mean
        icir_tr = metrics_tr.icir
        icir_te = metrics_te.icir
        cov = f_full.notna().mean()
        print(f"  {fname:20s} {ic_tr:10.4f} {ic_te:10.4f} {ic_te-ic_tr:+8.4f} "
              f"{icir_tr:12.4f} {icir_te:12.4f} {cov * 100:7.1f}%")

    # ── 2. 因子间相关性（rank 后）──
    print()
    print("  [2] 因子 rank 相关性矩阵（全量数据）")
    rank_df = pd.DataFrame(index=bars.index)
    for fname, expr in FACTORS.items():
        raw = eval_factor_expr(expr, bars)
        rank_df[fname] = ts_rank(raw, window=60)
    corr = rank_df.corr()
    print("     " + "  ".join(f"{c:>12s}" for c in corr.columns))
    for rname, row in corr.iterrows():
        print(f"  {rname}" + "  ".join(f"{v:>12.3f}" for v in row))

    # ── 3. Combo 合成后分布特征 ──────────────────────────────
    print()
    print("  [3] Combo 合成后统计分布")
    weights_ml = ML_WEIGHTS[symbol]
    combo_ml = sum(rank_df[f].fillna(0.5) * w for f, w in weights_ml.items())
    combo_eq = sum(rank_df[f].fillna(0.5) / 3 for f in FACTORS)

    for name, combo in [("ML 加权", combo_ml), ("等权 1/3", combo_eq)]:
        print(f"  {name}:")
        print(f"    mean={combo.mean():.4f}  std={combo.std():.4f}  "
              f"skew={combo.skew():.4f}  kurt={combo.kurtosis():.4f}")
        q = combo.quantile([0.05, 0.15, 0.5, 0.85, 0.95])
        print(f"    quantiles: 5%={q[0.05]:.3f}  15%={q[0.15]:.3f}  "
              f"50%={q[0.5]:.3f}  85%={q[0.85]:.3f}  95%={q[0.95]:.3f}")
        # 集中度：top 因子贡献了多少方差
        total_var = 0
        for fname in FACTORS:
            contrib = weights_ml[fname] ** 2 * rank_df[fname].var()
            total_var += contrib
        top_fname = max(FACTORS, key=lambda f: weights_ml[f] ** 2 * rank_df[f].var())
        print(f"    ⚠️ ML 加权方差集中: top={top_fname} 贡献 "
              f"{weights_ml[top_fname]**2 * rank_df[top_fname].var() / total_var * 100:.1f}%")

    # ── 4. Combo 单调性（与 forward_return 的 rank corr）──
    from src.factor.performance import forward_return
    fwd = forward_return(bars["close"], horizon=10).shift(-10)
    both_ml = pd.concat([combo_ml, fwd], axis=1).dropna()
    both_eq = pd.concat([combo_eq, fwd], axis=1).dropna()
    ic_ml = both_ml.iloc[:, 0].corr(both_ml.iloc[:, 1])
    ic_eq = both_eq.iloc[:, 0].corr(both_eq.iloc[:, 1])
    print()
    print("  [4] Combo IC（全量，combo vs forward_return(10)）")
    print(f"  ML 加权 IC={ic_ml:.4f}")
    print(f"  等权 1/3 IC={ic_eq:.4f}")

    # 分训练/测试段
    for seg in ("train", "test"):
        seg_combo_ml = combo_ml.iloc[: int(n * 0.8)] if seg == "train" else combo_ml.iloc[int(n * 0.8):]
        seg_combo_eq = combo_eq.iloc[: int(n * 0.8)] if seg == "train" else combo_eq.iloc[int(n * 0.8):]
        seg_fwd = fwd.iloc[: int(n * 0.8)] if seg == "train" else fwd.iloc[int(n * 0.8):]
        bm = pd.concat([seg_combo_ml, seg_fwd], axis=1).dropna()
        be = pd.concat([seg_combo_eq, seg_fwd], axis=1).dropna()
        print(f"  {seg:5s}: ML IC={bm.iloc[:, 0].corr(bm.iloc[:, 1]):.4f}  "
              f"EQ IC={be.iloc[:, 0].corr(be.iloc[:, 1]):.4f}")

    # ── 5. 纯 mom_10 vs combo IC 对比 ──
    print()
    print("  [5] mom_10 单独 vs Combo IC（谁是核心 alpha？）")
    mom_raw = eval_factor_expr("ts_delta(close, 10)", bars)
    mom_rank = ts_rank(mom_raw, window=60)
    for seg in ("全量", "train", "test"):
        if seg == "全量":
            seg_mom, seg_fwd_seg = mom_rank, fwd
        elif seg == "train":
            seg_mom = mom_rank.iloc[: int(n * 0.8)]
            seg_fwd_seg = fwd.iloc[: int(n * 0.8)]
        else:
            seg_mom = mom_rank.iloc[int(n * 0.8):]
            seg_fwd_seg = fwd.iloc[int(n * 0.8):]
        bm = pd.concat([seg_mom, seg_fwd_seg], axis=1).dropna()
        ic_mom = bm.iloc[:, 0].corr(bm.iloc[:, 1])
        bcm = pd.concat([(combo_ml if seg == "全量" else combo_ml.iloc[: int(n*0.8)] if seg=="train" else combo_ml.iloc[int(n*0.8):]), seg_fwd_seg], axis=1).dropna()
        ic_combo = bcm.iloc[:, 0].corr(bcm.iloc[:, 1])
        diff = ic_combo - ic_mom
        print(f"  {seg:5s}: mom_10 IC={ic_mom:.4f}  combo_ml IC={ic_combo:.4f}  "
              f"{'combo 更好' if diff > 0 else 'mom_10 更好'} (Δ={diff:+.4f})")

print()
print("=" * 70)
print("  诊断结论")
print("=" * 70)
print("""
  1. 看 [1] IC 衰减：哪些因子测试集 IC 暴跌 → ML importance 被训练集泄露拉高
  2. 看 [2] 相关性：mom_10 和 donchian_pos_20 是否高度同质 → 同质因子加权放大噪声
  3. 看 [3] 方差集中度：ML 加权是不是本质上就是 mom_10 单因子
  4. 看 [4] [5] Combo IC vs mom_10 IC：组合到底有没有带来额外信息
""")
