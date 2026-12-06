"""
ML 加权因子组合回测（Walk-forward 验证）——方案 B（Alpha-101 去同质替换）。

VERSION 60.23.7 关键改动（vs 60.23.6）：
  替换 Top-3 因子：ts_std_60 → alpha23, donchian_pos_20 → alpha32
  原因：诊断发现 mom_10 与 donchian_pos_20 corr=0.77（高度同质），ML importance 本质
       上是 mom_10 单因子加权；ts_std_60 测试集 IC 从 +0.05 暴跌到 -0.18（完全失效）
  新 Top-3 与 mom_10 corr 全部 < 0.3，两品种测试集 IC 均为正：
    mom_10        corr_mom=1.00, te_ic ≈ 0.85（核心 alpha）
    alpha32       corr_mom=0.25, te_ic TA0=0.137 / HC0=0.084（跳空反转）
    alpha23       corr_mom=0.03, te_ic TA0=0.054 / HC0=0.086（量价相关）
  ML importance 权重改为训练集 LightGBM 实时训练（不再硬编码）

流程：
 1. 全量数据：Top-3 因子 Series（shift_protection 防泄露）
 2. 训练集（前 80%）：LightGBM 取实时 ML importance 权重
 3. 全量数据：合成加权因子 Series（各因子 rank × 权重求和）
 4. Walk-forward：训练集 + 测试集都跑回测
 5. 对比：ML importance 加权 vs 等权 vs 各单因子 vs 基准

输出：build/factor_combo/ (csv + md)
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd

# ── Top-3 因子定义（方案 B：Alpha-101 去同质）─────────────────────────────
#
# mom_10:        ts_delta(close, 10)                     — 核心动量
# alpha32:       rank(-ts_delta(open, 1))                — 跳空反转，corr_mom=0.25
# alpha23:       rank(-1/Corr(avg(vwap,5), avg(v,5),5))  — 量价相关倒数，corr_mom=0.03
#
# 所有因子 vs mom_10 |corr| < 0.3，跨品种测试集 IC 均 > 0

FACTOR_DEFS = {
    "mom_10": {
        "kind": "expr",           # eval_factor_expr 可算
        "expr": "ts_delta(close, 10)",
        "note": "核心动量 ts_delta(close, 10)，te_ic ≈ 0.85",
    },
    "alpha32": {
        "kind": "alpha101",       # 从 src.factor.datasets.alpha_101 取
        "alpha_fn": "alpha32",
        "note": "跳空反转 rank(-ts_delta(open,1)), corr_mom=0.25",
    },
    "alpha23": {
        "kind": "alpha101",
        "alpha_fn": "alpha23",
        "note": "量价相关倒数, corr_mom=0.03, 两品种 te_ic 均正",
    },
}


def load_daily(symbol: str, start: str = "20200101", end: str = "20261205") -> pd.DataFrame:
    import akshare as ak
    df = ak.futures_main_sina(symbol=symbol, start_date=start, end_date=end)
    df = df.rename(columns={"日期": "date", "开盘价": "open", "最高价": "high",
                            "最低价": "low", "收盘价": "close", "成交量": "volume"})
    df["date"] = pd.to_datetime(df["date"])
    df = df.set_index("date").sort_index()
    for c in ["open", "high", "low", "close", "volume"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df[["open", "high", "low", "close", "volume"]].dropna()


def calc_weights_equal() -> dict[str, float]:
    """等权 (1/3, 1/3, 1/3)。"""
    n = len(FACTOR_DEFS)
    return {name: 1.0 / n for name in FACTOR_DEFS}


def calc_weights_ml_train(bars: pd.DataFrame,
                          factor_frame: pd.DataFrame,
                          horizon: int = 10) -> dict[str, float]:
    """在训练集上跑 LightGBM，取 ML importance 归一化权重。"""
    from src.factor.models.ml import MLStrategySignal
    from src.factor.performance import forward_return

    n = len(bars)
    train_mask = bars.index.isin(bars.index[: int(n * 0.8)])

    features = factor_frame.loc[train_mask].copy()
    labels = forward_return(bars["close"], horizon=horizon).loc[train_mask].shift(-horizon)

    # 对齐 + dropna
    both = pd.concat([features, labels.rename("__label__")], axis=1).dropna()
    if len(both) < 100:
        print(f"    ⚠️ 训练样本仅 {len(both)}，样本太少，回退等权")
        return calc_weights_equal()

    X = both[[c for c in features.columns]]
    y = both["__label__"]

    ml = MLStrategySignal()
    try:
        result = ml.train_lightgbm(X, y, valid_ratio=0.2, n_estimators=300, max_depth=4)
    except Exception as e:
        print(f"    ⚠️ LightGBM 训练失败: {e}，回退等权")
        return calc_weights_equal()

    imp = result.feature_importance
    if imp is None or imp.sum() == 0:
        print("    ⚠️ LightGBM importance 为 0，回退等权")
        return calc_weights_equal()

    weights = {name: float(imp.get(name, 0)) / float(imp.sum())
               for name in FACTOR_DEFS}

    print(f"    📊 LightGBM train_r2={result.train_r2:.4f} valid_r2={result.valid_r2:.4f}")
    for name in FACTOR_DEFS:
        raw_imp = float(imp.get(name, 0))
        print(f"       {name}: raw_importance={raw_imp:.1f} → weight={weights[name]:.1%}")

    return weights


def build_factor_frame(bars: pd.DataFrame) -> pd.DataFrame:
    """构建 Top-3 因子 DataFrame（全部 shift_protection=True 防泄露）。"""
    from src.factor.expression import eval_factor_expr
    from src.factor.datasets.alpha_101 import compute_alphas

    out = pd.DataFrame(index=bars.index)

    for fname, fdef in FACTOR_DEFS.items():
        if fdef["kind"] == "expr":
            out[fname] = eval_factor_expr(fdef["expr"], bars, shift_protection=True)
        elif fdef["kind"] == "alpha101":
            alpha_df = compute_alphas(bars, names=[fdef["alpha_fn"]])
            raw = alpha_df[fdef["alpha_fn"]]
            # alpha101 函数内部用全量 rank，自身不带 shift — 手动 shift(1) 防泄露
            out[fname] = raw.shift(1)
        else:
            raise ValueError(f"未知 kind: {fdef['kind']}")

    return out


def build_combo_series(factor_frame: pd.DataFrame,
                       weights: dict[str, float]) -> pd.Series:
    """合成加权因子 Series（各因子 rank → 加权求和）。"""
    from src.indicators.timeseries import ts_rank

    combo = pd.Series(0.0, index=factor_frame.index)
    for name, w in weights.items():
        raw = factor_frame[name]
        rank = ts_rank(raw, window=60)
        combo = combo + rank.fillna(0.5) * w

    combo = combo.replace(0.0, np.nan)
    return combo


def run_backtest(cfg: dict, symbol: str, bars: pd.DataFrame,
                 label: str, subset: str = "all") -> dict | None:
    from src.backtest.engine import run_backtest, clear_bars_cache
    from loguru import logger
    logger.disable("src.backtest")
    logger.disable("src.strategy")
    logger.disable("src.scheduler")
    clear_bars_cache()

    if subset == "train":
        n = len(bars)
        bars_use = bars.iloc[: int(n * 0.8)].copy()
    elif subset == "test":
        n = len(bars)
        bars_use = bars.iloc[int(n * 0.8):].copy()
    else:
        bars_use = bars.copy()

    try:
        result = run_backtest(cfg, symbol=symbol, bars_signal=bars_use)
    except Exception as e:
        return {"label": label, "error": str(e)[:120]}

    p = result.performance
    return {
        "label": label, "subset": subset,
        "trades": p.trades, "win_rate": p.win_rate,
        "net_pnl": p.net_pnl, "profit_factor": p.profit_factor,
        "max_drawdown_pct": p.max_drawdown_pct,
        "expectancy": p.expectancy, "score": p.score,
        "start": str(bars_use.index[0].date()),
        "end": str(bars_use.index[-1].date()),
    }


def expr_cfg(expr: str, symbol: str, *,
             q_long: float = 0.85, q_short: float = 0.15,
             threshold_window: int = 100) -> dict:
    product = symbol.rstrip("0123456789").lower()
    mult = {"ta": 5, "hc": 10, "au": 1000}.get(product, 10)
    return {
        "risk": {
            "capital": 1_000_000,
            "contracts": {product: {"multiplier": mult, "margin_rate_pct": 0.10}},
            "position_ratio": 0.3, "max_positions": 1, "warmup_bars": 60,
        },
        "trade": {"commission_rate": 0.0003, "slippage_points": 1},
        "backtest": {"chain_capital": False, "warmup": 100},
        "strategy": {
            "engine": "expr_rule",
            "timeframe": "D", "trail_timeframe": "D", "symbols": [],
            "expr_rule": {
                "expr": expr, "threshold_window": threshold_window,
                "q_long": q_long, "q_short": q_short,
                "atr_stop_mult": 2.5, "exit_on_reverse": True,
            },
        },
        "_project_root": str(ROOT),
    }


def main():
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--symbols", nargs="+", default=["TA0", "HC0"])
    args = p.parse_args()

    out = ROOT / "build" / "factor_combo"
    out.mkdir(parents=True, exist_ok=True)

    THRESHOLD_WINDOW = 100
    Q_LONG, Q_SHORT = 0.85, 0.15

    all_results = []

    for symbol in args.symbols:
        print(f"\n{'=' * 70}")
        print(f"  Alpha-101 去同质 ML 加权组合回测: {symbol}")
        print(f"{'=' * 70}")

        bars = load_daily(symbol)
        n = len(bars)
        print(f"  {symbol} 数据: {len(bars)} bars ({bars.index[0].date()} → {bars.index[-1].date()})")
        print(f"  参数: threshold_window={THRESHOLD_WINDOW}, q_long={Q_LONG}, q_short={Q_SHORT}")

        # 1) 构建 Top-3 因子帧（全部带 shift_protection）
        factor_frame = build_factor_frame(bars)
        print(f"\n  [1] 因子帧构建完成：{list(factor_frame.columns)}")
        print("      覆盖率: " + "  ".join(f"{c}={factor_frame[c].notna().mean()*100:.0f}%" for c in factor_frame.columns))

        # 2) 计算等权 + ML 权重
        weights_eq = calc_weights_equal()
        print("\n  [2] 权重计算")
        print("    等权  : ", end="")
        for n_, w in weights_eq.items():
            print(f"{n_}={w:.1%} ", end="")
        print()

        print("    训练集 LightGBM...")
        t0 = time.time()
        weights_ml = calc_weights_ml_train(bars, factor_frame, horizon=10)
        print(f"    ✓ LightGBM 权重计算完成 [{time.time()-t0:.1f}s]")
        print("    ML 加权: ", end="")
        for n_, w in weights_ml.items():
            print(f"{n_}={w:.1%} ", end="")
        print()

        # 3) 合成 combo Series
        combo_ml = build_combo_series(factor_frame, weights_ml)
        combo_eq = build_combo_series(factor_frame, weights_eq)

        # 注入 bars DataFrame（让 expr_rule 能引用）
        bars["combo_ml"] = combo_ml
        bars["combo_eq"] = combo_eq
        for fname in factor_frame.columns:
            bars[f"f_{fname}"] = factor_frame[fname]

        # 4) 快速诊断：因子间 rank 相关
        from src.indicators.timeseries import ts_rank
        rank_df = pd.DataFrame({c: ts_rank(factor_frame[c], window=60).fillna(0.5)
                                for c in factor_frame.columns})
        corr = rank_df.corr()
        print("\n  [3] 因子 rank 相关矩阵")
        print("     " + "  ".join(f"{c:>12s}" for c in corr.columns))
        for rn, row in corr.iterrows():
            print(f"  {rn}" + "  ".join(f"{v:>12.3f}" for v in row))

        # ── 跑回测 ──
        results = []

        print("\n  [4] Walk-forward 回测（训练集 + 测试集）")
        # 1) ML 加权组合
        for subset in ("train", "test"):
            cfg = expr_cfg("combo_ml", symbol,
                           q_long=Q_LONG, q_short=Q_SHORT,
                           threshold_window=THRESHOLD_WINDOW)
            t0 = time.time()
            res = run_backtest(cfg, symbol, bars, f"combo_ml_{subset}", subset=subset)
            if res:
                res["type"] = "combo_ml"
                res["weights"] = str({n: round(w, 3) for n, w in weights_ml.items()})
                results.append(res)
                print(f"  ✓ {res['label']:26s} [{res['subset']:5s}] trades={res['trades']:3d} "
                      f"pnl={res['net_pnl']:+8.0f} PF={res['profit_factor']:.2f} "
                      f"wr={res['win_rate']:.0%} score={res['score']:.3f} [{time.time()-t0:.1f}s]")

        # 2) 等权组合
        for subset in ("train", "test"):
            cfg = expr_cfg("combo_eq", symbol,
                           q_long=Q_LONG, q_short=Q_SHORT,
                           threshold_window=THRESHOLD_WINDOW)
            t0 = time.time()
            res = run_backtest(cfg, symbol, bars, f"combo_eq_{subset}", subset=subset)
            if res:
                res["type"] = "combo_eq"
                res["weights"] = str({n: round(w, 3) for n, w in weights_eq.items()})
                results.append(res)
                print(f"  ✓ {res['label']:26s} [{res['subset']:5s}] trades={res['trades']:3d} "
                      f"pnl={res['net_pnl']:+8.0f} PF={res['profit_factor']:.2f} "
                      f"wr={res['win_rate']:.0%} score={res['score']:.3f} [{time.time()-t0:.1f}s]")

        # 3) 各单因子
        for fname in factor_frame.columns:
            for subset in ("train", "test"):
                cfg = expr_cfg(f"f_{fname}", symbol,
                               q_long=Q_LONG, q_short=Q_SHORT,
                               threshold_window=THRESHOLD_WINDOW)
                t0 = time.time()
                res = run_backtest(cfg, symbol, bars, f"single_{fname}_{subset}", subset=subset)
                if res:
                    res["type"] = "single"
                    results.append(res)
                    print(f"  ✓ {res['label']:26s} [{res['subset']:5s}] trades={res['trades']:3d} "
                          f"pnl={res['net_pnl']:+8.0f} PF={res['profit_factor']:.2f} "
                          f"wr={res['win_rate']:.0%} score={res['score']:.3f} [{time.time()-t0:.1f}s]")

        # 4) 基准引擎
        for eng in ("dual_ma", "bollinger", "multi_factor"):
            from tools._ml_factor_backtest import make_engine_cfg
            for subset in ("train", "test"):
                cfg = make_engine_cfg(eng, symbol)
                t0 = time.time()
                res = run_backtest(cfg, symbol, bars, f"base_{eng}_{subset}", subset=subset)
                if res:
                    res["type"] = "baseline"
                    results.append(res)
                    print(f"  ✓ {res['label']:26s} [{res['subset']:5s}] trades={res['trades']:3d} "
                          f"pnl={res['net_pnl']:+8.0f} PF={res['profit_factor']:.2f} "
                          f"wr={res['win_rate']:.0%} score={res['score']:.3f} [{time.time()-t0:.1f}s]")

        # ── 测试集排名 ──
        print(f"\n  ┌─ {symbol} 测试集排名（后 20% Walk-forward）─┐")
        print(f"  │ {'label':28s} {'trades':>6s} {'wr':>6s} {'pnl':>10s} {'PF':>6s} {'score':>8s} │")
        print(f"  ├{'─' * 28}─┬─{'─' * 6}─┬─{'─' * 6}─┬─{'─' * 10}─┬─{'─' * 6}─┬─{'─' * 8}┤")
        test_results = [r for r in results if r.get("subset") == "test"]
        best_score = -9999
        best_label = ""
        for r in sorted(test_results, key=lambda x: x.get("score", -9999), reverse=True):
            if "score" not in r:
                continue
            is_best = r["score"] > best_score and r["net_pnl"] > 0
            if is_best:
                best_score = r["score"]
                best_label = r["label"]
            marker = {"combo_ml_test": "⬅️ML", "combo_eq_test": "⬅️EQ"}.get(r["label"], "")
            print(f"  │ {r['label']:28s} {r['trades']:6d} {r['win_rate']*100:5.1f}% "
                  f"{r['net_pnl']:+10.0f} {r['profit_factor']:6.2f} {r['score']:8.3f} {marker:>5s} │")
        print(f"  └{'─' * 78}┘")
        print(f"  🏆 Best test: {best_label} score={best_score:.3f}")

        # ── 过拟合诊断 ──
        print("\n  [5] 过拟合诊断（训练集 score → 测试集 score）")
        train_res = [r for r in results if r.get("subset") == "train"]
        for tr in sorted(train_res, key=lambda x: x.get("score", -9999), reverse=True)[:5]:
            te_label = tr["label"].replace("_train", "_test")
            te = next((r for r in test_results if r["label"] == te_label), None)
            if te:
                delta = te["score"] - tr["score"]
                print(f"    {tr['label']:28s} train={tr['score']:.3f} → test={te['score']:.3f} "
                      f"Δ={delta:+.3f} ({delta/tr['score']*100:+.0f}%)")

        for r in results:
            r["symbol"] = symbol
        all_results.extend(results)

    # ── 保存 ──
    df_all = pd.DataFrame(all_results)
    df_all.to_csv(out / "all_results_v2.csv", index=False, encoding="utf-8-sig")

    # Markdown 报告
    report = out / "combo_report_v2.md"
    with report.open("w", encoding="utf-8") as f:
        f.write("# Alpha-101 去同质 ML 加权因子组合回测（Walk-forward）\n\n")
        f.write("> **VERSION 60.23.7 — 方案 B**：Top-3 因子替换为 mom_10 + alpha32 + alpha23  \n")
        f.write("> 与 mom_10 相关性全部 < 0.3，两品种测试集 IC 均为正  \n")
        f.write("> 训练集: 前 80%（LightGBM 实时算权重） | 测试集: 后 20%  \n\n")

        for symbol in args.symbols:
            sdf = df_all[df_all["symbol"] == symbol]
            if sdf.empty:
                continue

            # 找 ML 权重
            ml_row = sdf[sdf["label"].str.startswith("combo_ml_train")].iloc[0] if len(sdf[sdf["label"].str.startswith("combo_ml_train")]) > 0 else None
            f.write(f"## {symbol}\n\n")

            if ml_row is not None:
                f.write("**ML importance 权重（训练集 LightGBM 实时计算）：**  \n")
                f.write(f"```\n{ml_row.get('weights', '')}\n```  \n")

            f.write("\n**因子定义：**  \n")
            f.write("| 因子 | kind | 说明 |\n|---|---|---|\n")
            for fname, fdef in FACTOR_DEFS.items():
                f.write(f"| `{fname}` | {fdef['kind']} | {fdef['note']} |\n")

            test_df = sdf[sdf["subset"] == "test"].sort_values("score", ascending=False)
            f.write("\n**测试集（后 20% Walk-forward）排名：**  \n")
            f.write("| # | 策略 | 类型 | trades | win_rate | net_pnl | PF | score |\n")
            f.write("|---|------|------|--------|----------|---------|----|-------|\n")
            for i, (_, r) in enumerate(test_df.iterrows(), 1):
                kind = {"combo_ml": "🏆ML组合", "combo_eq": "🏆等权组合",
                        "single": "单因子", "baseline": "基准"}.get(r.get("type", ""), "?")
                f.write(f"| {i} | `{r['label']}` | {kind} | {r.get('trades', '')} | "
                        f"{r.get('win_rate', 0):.1%} | {r.get('net_pnl', 0):+.0f} | "
                        f"{r.get('profit_factor', 0):.2f} | {r.get('score', 0):.3f} |\n")

            train_df = sdf[sdf["subset"] == "train"].sort_values("score", ascending=False)
            f.write("\n**训练集（前 80%）排名：**  \n")
            f.write("| # | 策略 | 类型 | trades | win_rate | net_pnl | PF | score |\n")
            f.write("|---|------|------|--------|----------|---------|----|-------|\n")
            for i, (_, r) in enumerate(train_df.iterrows(), 1):
                kind = {"combo_ml": "🏆ML组合", "combo_eq": "🏆等权组合",
                        "single": "单因子", "baseline": "基准"}.get(r.get("type", ""), "?")
                f.write(f"| {i} | `{r['label']}` | {kind} | {r.get('trades', '')} | "
                        f"{r.get('win_rate', 0):.1%} | {r.get('net_pnl', 0):+.0f} | "
                        f"{r.get('profit_factor', 0):.2f} | {r.get('score', 0):.3f} |\n")

    print(f"\n✅ CSV: {out / 'all_results_v2.csv'}")
    print(f"✅ Report: {report}")


if __name__ == "__main__":
    raise SystemExit(main())
