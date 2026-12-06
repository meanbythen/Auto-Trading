"""
端到端 ML 因子挖掘示例（Auto-Trading 因子研究框架实测）。

流程：
 1. akshare 拉期货主力连续日线 → OHLCV DataFrame
 2. 40+ 条因子表达式批量计算（Alpha 风格 + 技术指标）
 3. 因子预处理（MAD 去极值 + 时序 rank 标准化）
 4. 三种 ML 模型训练 + 弱因子筛选
 5. 因子绩效评估（IC/ICIR/分位收益/多空 Sharpe/换手率）
 6. LightGBM feature_importance 生成 Top-10 因子排名
 7. 自动挑最优因子生成 Tear Sheet PNG
 8. 输出 Markdown 总结报告
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pandas as pd

# ── 1. 拉数据 ──────────────────────────────────────────────────────────────────

def load_futures_main(symbol: str = "TA0", start: str = "20200101", end: str = "20261205") -> pd.DataFrame:
    import akshare as ak
    df = ak.futures_main_sina(symbol=symbol, start_date=start, end_date=end)
    df = df.rename(columns={
        "日期": "date", "开盘价": "open", "最高价": "high",
        "最低价": "low", "收盘价": "close", "成交量": "volume",
        "持仓量": "open_interest",
    })
    df["date"] = pd.to_datetime(df["date"])
    df = df.set_index("date").sort_index()
    for c in ["open", "high", "low", "close", "volume"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df[df["close"] > 0].dropna(subset=["open", "high", "low", "close"])
    return df[["open", "high", "low", "close", "volume", "open_interest"]]


# ── 2. 因子表达式集 ────────────────────────────────────────────────────────────

FACTOR_EXPRS: dict[str, str] = {
    # ── 动量类 (6)：注意排除"与标签同源"的短窗因子，只留滞后版本 ──
    "mom_10": "ts_delta(close, 10)",
    "mom_20": "ts_delta(close, 20)",
    "roc_20": "rate_of_change(close, 20)",
    "roc_60": "rate_of_change(close, 60)",
    "ts_rank_close_20": "ts_rank(close, 20)",
    "ts_rank_close_60": "ts_rank(close, 60)",

    # --- 波动率类 (4) ---
    "ts_std_20": "ts_std(close, 20)",
    "ts_std_60": "ts_std(close, 60)",
    "bollinger_bw_20": "bollinger_bandwidth(close)",
    "donchian_width_20": "ts_max(high, 20) - ts_min(low, 20)",

    # --- 量价类 (6) ---
    "obv_slope": "obv_slope(close, volume)",
    "vol_rank_20": "ts_rank(volume, 20)",
    "vol_rank_60": "ts_rank(volume, 60)",
    "ts_corr_vol_price_20": "ts_corr(close, volume, 20)",
    "ts_corr_vol_price_60": "ts_corr(close, volume, 60)",
    "volume_mean_ratio_20": "volume / ts_mean(volume, 20)",

    # --- 技术指标类 (10) ---
    "rsi_14": "rsi(close, 14)",
    "rsi_28": "rsi(close, 28)",
    "adx_14": "adx(high, low, close, 14)",
    "plus_di_14": "plus_di(high, low, close, 14)",
    "minus_di_14": "minus_di(high, low, close, 14)",
    "bollinger_pos": "bollinger_position(close)",
    "donchian_pos_20": "donchian_position(high, low, close, 20)",
    "cci_14": "cci(high, low, close, 14)",
    "williams_r": "williams_r(high, low, close, 14)",
    "stoch_k": "stochastic(high, low, close)[0]",

    # --- Alpha 风格组合 (10) ---
    "alpha_vol_mom": "ts_rank(obv(close, volume), 20) - ts_rank(volume, 60)",
    "alpha_corr_vol_low": "-1 * ts_corr(low, volume, 30)",
    "alpha_delta_vol": "-1 * rank(ts_delta(volume, 5))",
    "alpha_rank_std": "-1 * rank(ts_std(abs_(close - open), 5))",
    "alpha_corr_open_vol": "-1 * ts_corr(open, volume, 10)",
    "alpha_decay_close": "ts_decay_linear(close, 10)",
    "alpha_argmax_high": "ts_argmax(high, 20)",
    "alpha_argmin_low": "ts_argmin(low, 20)",
    "alpha_quantile_close": "ts_quantile(close, 20, 0.8)",
    "alpha_vol_resi": "ts_resi(ts_std(close, 5), 20)",
}


# ── 主流程 ─────────────────────────────────────────────────────────────────────

def run_pipeline(symbol: str = "TA0", horizon: int = 5) -> None:
    from src.factor.expression import build_factor_frame_from_exprs
    from src.factor.processor import process_factor
    from src.factor.performance import (
        evaluate_factor, tear_sheet, forward_return,
    )
    from src.factor.models.ml import MLStrategySignal

    t0 = time.time()
    out_dir = _ROOT / "build" / "factor_demo"
    out_dir.mkdir(parents=True, exist_ok=True)

    # ── Step 1: 数据 ──────────────────────────────────────────────────────
    print(f"[{symbol}] 拉取数据...")
    df = load_futures_main(symbol)
    print(f"  OHLCV rows={len(df)}, {df.index[0].date()} → {df.index[-1].date()}")

    # ── Step 2: 批量因子计算 ───────────────────────────────────────────────
    print(f"[{symbol}] 批量计算 {len(FACTOR_EXPRS)} 条因子表达式...")
    raw = build_factor_frame_from_exprs(FACTOR_EXPRS, df)
    valid = raw.notna().sum()
    print(f"  因子有效样本数统计（最小值={valid.min()}, 最大值={valid.max()}）")

    # ── Step 3: 预处理 + 标签 ──────────────────────────────────────────────
    print(f"[{symbol}] MAD 去极值 + rank 标准化...")
    features = pd.DataFrame(index=df.index)
    for col in raw.columns:
        features[col] = process_factor(raw[col], winsorize="mad", standardize="rank", window=60)
    features = features.dropna(how="all")

    labels = forward_return(df["close"], horizon, mode="cum")
    labels = labels.reindex(features.index)

    # 对齐：用宽松 mask（有效列数 >= 30 + label 有效），因为单条因子 rolling 窗口起点不同
    mask = features.notna().sum(axis=1).ge(30) & labels.notna()
    X = features.loc[mask].astype(float)
    y = labels.loc[mask].astype(float)
    # 再 drop X 里依然含 NaN 的行
    X = X.dropna()
    y = y.reindex(X.index)
    mask2 = y.notna()
    X = X[mask2]
    y = y[mask2]
    print(f"  ML 训练样本 {len(X)} 根，{X.index[0].date()} → {X.index[-1].date()}，有效因子数={X.shape[1]}")

    # ── Step 4: 三种模型训练 ────────────────────────────────────────────────
    print(f"[{symbol}] ML 训练（时序不打乱 split 80/20）...")
    ml = MLStrategySignal()

    # LassoCV
    t1 = time.time()
    res_lasso = ml.train_lasso(X, y)
    print(f"  LassoCV    train_r2={res_lasso.train_r2:.4f}  [{time.time()-t1:.1f}s]")

    # LightGBM（主力模型）
    t1 = time.time()
    res_lgbm = ml.train_lightgbm(X, y, valid_ratio=0.2, n_estimators=500)
    print(f"  LightGBM   train_r2={res_lgbm.train_r2:.4f}  valid_r2={res_lgbm.valid_r2:.4f}  [{time.time()-t1:.1f}s]")

    # MLP
    t1 = time.time()
    res_mlp = ml.train_mlp(X, y)
    print(f"  MLP        train_r2={res_mlp.train_r2:.4f}  valid_r2={res_mlp.valid_r2:.4f}  [{time.time()-t1:.1f}s]")

    # ── Step 5: 因子重要性排名（LightGBM + Lasso 双排序） ──────────────────
    print(f"[{symbol}] 因子重要性排名...")
    imp_lgbm = res_lgbm.feature_importance
    imp_lasso = res_lasso.feature_importance
    imp_mlp = res_mlp.feature_importance

    # 综合排名：三种模型 rank 平均
    rank_lgbm = imp_lgbm.rank(ascending=False)
    rank_lasso = imp_lasso.rank(ascending=False)
    rank_mlp = imp_mlp.rank(ascending=False)
    avg_rank = (rank_lgbm + rank_lasso + rank_mlp) / 3
    top10 = avg_rank.nsmallest(10)

    print("  Top-10 因子（综合排名）:")
    for i, (name, r) in enumerate(top10.items(), 1):
        imp_l = imp_lgbm.get(name, 0)
        imp_a = imp_lasso.get(name, 0)
        print(f"    {i:2d}. {name:30s} LGBM={imp_l:6.1f}  Lasso={imp_a:.4f}  avg_rank={r:.1f}")

    # ── Step 6: 因子绩效评估 ────────────────────────────────────────────────
    print(f"[{symbol}] 全因子 IC/ICIR/分位收益评估...")
    perf_rows = []
    for col in features.columns:
        # 只对有效样本算
        f = features[col].dropna()
        c = df["close"].reindex(f.index)
        try:
            perf = evaluate_factor(f, c, horizon=horizon, mode="cum", window=60, n_quantile=5)
            perf_rows.append({
                "factor": col,
                "ic_mean": perf.ic_mean,
                "icir": perf.icir,
                "q5_q1": perf.q5_q1,
                "ls_sharpe": perf.ls_sharpe,
                "turnover": perf.turnover_mean,
                "n": perf.n_samples,
            })
        except Exception:
            perf_rows.append({
                "factor": col, "ic_mean": None, "icir": None,
                "q5_q1": None, "ls_sharpe": None, "turnover": None, "n": 0,
            })

    perf_df = pd.DataFrame(perf_rows).sort_values("icir", ascending=False).reset_index(drop=True)
    perf_path = out_dir / f"{symbol}_factor_performance.csv"
    perf_df.to_csv(perf_path, index=False)
    print(f"  绩效表保存: {perf_path}")

    # ── Step 7: 最优因子 Tear Sheet ───────────────────────────────────────
    best_icir = perf_df.dropna(subset=["icir"]).sort_values("icir", ascending=False).head(3)
    print(f"[{symbol}] Top-ICIR 因子 Tear Sheet:")
    for _, row in best_icir.iterrows():
        f_name = row["factor"]
        icir_val = row["icir"]
        ic_val = row["ic_mean"]
        print(f"  {f_name}  IC={ic_val:+.4f}  ICIR={icir_val:+.2f}")
        try:
            tear_sheet(
                features[f_name].dropna(),
                df["close"],
                horizon=horizon, mode="cum", window=60, n_quantile=5,
                save_path=str(out_dir / f"{symbol}_tear_{f_name}.png"),
            )
        except Exception as e:
            print(f"    Tear sheet err: {e}")

    # ── Step 8: Markdown 报告 ──────────────────────────────────────────────
    report = out_dir / f"{symbol}_ml_factor_report.md"
    with report.open("w", encoding="utf-8") as f:
        f.write(f"# {symbol} 期货主力连续 — ML 因子挖掘报告\n\n")
        f.write(f"> 生成时间: {time.strftime('%Y-%m-%d %H:%M:%S')}  \n")
        f.write(f"> 数据区间: {df.index[0].date()} → {df.index[-1].date()}  ({len(df)} 根日线)  \n")
        f.write(f"> 预测 horizon: {horizon} 根累计收益  \n\n")

        f.write("## 1. ML 模型训练结果\n\n")
        f.write("| 模型 | train_r2 | valid_r2 | 备注 |\n")
        f.write("|------|---------|---------|------|\n")
        f.write(f"| LassoCV | {res_lasso.train_r2:.4f} | — | 线性稀疏因子筛选 |\n")
        f.write(f"| **LightGBM** | **{res_lgbm.train_r2:.4f}** | **{res_lgbm.valid_r2:.4f}** | **主力模型** |\n")
        f.write(f"| MLP | {res_mlp.train_r2:.4f} | {res_mlp.valid_r2:.4f} | 神经网络非线性 |\n\n")

        f.write("## 2. Top-10 因子重要性（LightGBM + Lasso + MLP 综合排名）\n\n")
        f.write("| # | 因子 | LGBM importance | Lasso | avg_rank |\n")
        f.write("|---|------|----------------|-------|----------|\n")
        for i, (name, r) in enumerate(top10.items(), 1):
            f.write(f"| {i} | `{name}` | {imp_lgbm.get(name, 0):.1f} | {imp_lasso.get(name, 0):.4f} | {r:.1f} |\n")

        f.write("\n## 3. Top-ICIR 因子（因子自身预测稳定性）\n\n")
        f.write("| 因子 | IC mean | ICIR | Q5-Q1 | LS Sharpe | Turnover |\n")
        f.write("|------|---------|------|-------|-----------|----------|\n")
        for _, row in best_icir.iterrows():
            f.write(f"| `{row['factor']}` | {row['ic_mean']:+.4f} | {row['icir']:+.2f} | {row['q5_q1']:+.4f} | {row['ls_sharpe']:.2f} | {row['turnover']:.3f} |\n")

        f.write("\n## 4. 全部因子绩效表\n\n")
        f.write("| 因子 | IC | ICIR | Q5-Q1 | LS Sharpe | TO | n |\n")
        f.write("|------|----|------|-------|-----------|----|---|\n")
        for _, row in perf_df.head(20).iterrows():
            f.write(f"| `{row['factor']}` | {row['ic_mean']:+.4f} | {row['icir']:+.2f} | {row['q5_q1']:+.4f} | {row['ls_sharpe']:.2f} | {row['turnover']:.3f} | {int(row['n'])} |\n")

        f.write("\n## 5. 运行时间\n\n")
        f.write(f"总耗时: {time.time()-t0:.1f}s\n")

    print(f"\n✅ 报告: {report}")
    print(f"✅ 因子绩效: {perf_path}")
    print(f"✅ Tear Sheet 目录: {out_dir}")
    print(f"  全部输出在: {out_dir}")


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser(description="端到端 ML 因子挖掘示例")
    p.add_argument("--symbol", default="TA0", help="主力连续合约代码，如 TA0 / CF0 / HC0 / AU0")
    p.add_argument("--horizon", type=int, default=5, help="预测 horizon（根）")
    p.add_argument("--start", default="20200101")
    p.add_argument("--end", default="20261205")
    args = p.parse_args()
    run_pipeline(symbol=args.symbol, horizon=args.horizon)
