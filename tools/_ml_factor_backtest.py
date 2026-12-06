"""
ML 因子回测验证 v2（直接传 K 线，绕过 KlineProvider）。

expr_rule：每个因子单独跑日线回测
基准引擎：dual_ma / bollinger / sar_trend / multi_factor
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pandas as pd
from loguru import logger

logger.remove()
logger.add(sys.stderr, level="ERROR")

# ── 2026-12-05 ML 因子挖掘 Top-10（三品种交叉验证） ────────────────────────
# shift_protection=True 防泄露后的真实因子（非虚高 IC）
# TA0/HC0/AU0 同时出现在 Top-10 的高稳定因子优先
TOP_FACTORS = [
    # ── 动量类（三品种全 Top-4） ──
    ("ts_delta(close, 10)", "mom_10", "both"),
    ("ts_delta(close, 20)", "mom_20", "both"),
    ("rate_of_change(close, 60)", "roc_60", "long_only"),
    ("ts_rank(close, 20)", "ts_rank_close_20", "long_only"),
    # ── 波动率类 ──
    ("ts_std(close, 20)", "ts_std_20", "long_only"),
    ("ts_std(close, 60)", "ts_std_60", "long_only"),
    # ── 技术指标类（趋势强度因子，三品种同时验证） ──
    ("rsi(close, 14)", "rsi_14", "long_only"),
    ("plus_di(high, low, close, 14)", "plus_di_14", "long_only"),
    ("minus_di(high, low, close, 14)", "minus_di_14", "short_only"),
    ("adx(high, low, close, 14)", "adx_14", "both"),
    ("cci(high, low, close, 14)", "cci_14", "both"),
    ("williams_r(high, low, close, 14)", "williams_r", "short_only"),
    # ── 通道类 ──
    ("bollinger_position(close)", "bollinger_pos", "both"),
    ("donchian_position(high, low, close, 20)", "donchian_pos_20", "both"),
    ("bollinger_bandwidth(close)", "bollinger_bw_20", "both"),
    # ── 量价类 ──
    ("ts_corr(close, volume, 60)", "ts_corr_vol_price_60", "both"),
    # ── Alpha 风格（Cross-verified） ──
    ("ts_decay_linear(close, 10)", "alpha_decay_close", "long_only"),
    ("ts_quantile(close, 20, 0.8)", "alpha_quantile_close", "long_only"),
]

BASELINE_ENGINES = [
    ("dual_ma", "Dual MA"),
    ("bollinger", "Bollinger Break"),
    ("sar_trend", "SAR Trend"),
    ("multi_factor", "Multi-Factor CTA"),
]


def load_daily(symbol: str, start: str, end: str) -> pd.DataFrame:
    import akshare as ak
    df = ak.futures_main_sina(symbol=symbol, start_date=start.replace("-", ""), end_date=end.replace("-", ""))
    df = df.rename(columns={"日期":"date","开盘价":"open","最高价":"high","最低价":"low","收盘价":"close","成交量":"volume"})
    df["date"] = pd.to_datetime(df["date"])
    df = df.set_index("date").sort_index()
    for c in ["open", "high", "low", "close", "volume"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df[["open", "high", "low", "close", "volume"]].dropna()


def base_cfg(symbol: str) -> dict:
    product = symbol.rstrip("0123456789").lower()
    mult = {"ta": 5, "hc": 10, "au": 1000, "rb": 10, "fu": 10}.get(product, 10)
    return {
        "risk": {
            "capital": 1_000_000,
            "contracts": {product: {"multiplier": mult, "margin_rate_pct": 0.10, "name": product.upper()}},
            "position_ratio": 0.3,
            "max_positions": 1,
            "warmup_bars": 60,
        },
        "trade": {"commission_rate": 0.0003, "slippage_points": 1},
        "backtest": {"chain_capital": False, "warmup": 80},
        "_project_root": str(ROOT),
    }


def make_expr_cfg(expr: str, direction: str, symbol: str) -> dict:
    cfg = base_cfg(symbol)
    cfg["strategy"] = {
        "engine": "expr_rule",
        "timeframe": "D",
        "trail_timeframe": "D",
        "symbols": [],
        "expr_rule": {
            "expr": expr,
            "threshold_window": 200,
            "atr_stop_mult": 2.0,
            "exit_on_reverse": True,
        },
    }
    r = cfg["strategy"]["expr_rule"]
    if direction == "long_only":
        r["q_long"], r["q_short"] = 0.95, 0.02
    elif direction == "short_only":
        r["q_long"], r["q_short"] = 0.98, 0.05
    else:
        r["q_long"], r["q_short"] = 0.95, 0.05
    return cfg


def make_engine_cfg(engine: str, symbol: str) -> dict:
    cfg = base_cfg(symbol)
    cfg["strategy"] = {
        "engine": engine,
        "timeframe": "D",
        "trail_timeframe": "D",
        "symbols": [],
    }
    if engine == "multi_factor":
        cfg["strategy"]["multi_factor"] = {
            "threshold": 0.6, "atr_stop_mult": 2.5, "use_sar": True,
            "cta_filter": {"enabled": False},
        }
    return cfg


def run_one(cfg: dict, symbol: str, bars: pd.DataFrame, label: str) -> dict | None:
    from src.backtest.engine import run_backtest, clear_bars_cache
    clear_bars_cache()
    try:
        result = run_backtest(cfg, symbol=symbol, bars_signal=bars)
    except Exception as e:
        return {"label": label, "error": str(e)[:80]}
    p = result.performance
    return {
        "label": label, "engine": cfg["strategy"]["engine"],
        "trades": p.trades, "win_rate": p.win_rate,
        "net_pnl": p.net_pnl, "profit_factor": p.profit_factor,
        "max_drawdown": p.max_drawdown, "max_drawdown_pct": p.max_drawdown_pct,
        "expectancy": p.expectancy, "score": p.score,
        "bars": result.bars, "period": "D",
    }


def run_all_for_symbol(symbol: str, start: str, end: str) -> list[dict]:
    bars = load_daily(symbol, start, end)
    print(f"\n  {symbol}: {len(bars)} bars ({bars.index[0].date()} → {bars.index[-1].date()})")

    results = []
    for expr, name, direction in TOP_FACTORS:
        cfg = make_expr_cfg(expr, direction, symbol)
        label = f"expr_{name}"
        t0 = time.time()
        res = run_one(cfg, symbol, bars, label)
        if res and "error" not in res:
            res["expr"] = expr; res["direction"] = direction
            results.append(res)
            dt = time.time() - t0
            print(f"    ✓ {label:30s} trades={res['trades']:4d} pnl={res['net_pnl']:+8.0f} wr={res['win_rate']:.0%} PF={res['profit_factor']:.2f} [{dt:.1f}s]")
        elif res:
            print(f"    ✗ {label}: {res['error']}")

    for engine, display in BASELINE_ENGINES:
        cfg = make_engine_cfg(engine, symbol)
        label = f"base_{engine}"
        t0 = time.time()
        res = run_one(cfg, symbol, bars, label)
        if res and "error" not in res:
            res["expr"] = ""; res["direction"] = "baseline"
            results.append(res)
            dt = time.time() - t0
            print(f"    ✓ {label:30s} trades={res['trades']:4d} pnl={res['net_pnl']:+8.0f} wr={res['win_rate']:.0%} PF={res['profit_factor']:.2f} [{dt:.1f}s]")
        elif res:
            print(f"    ✗ {label}: {res['error']}")

    return results


def print_table(results: list[dict], title: str) -> None:
    if not results:
        print("  (no results)"); return
    df = pd.DataFrame(results).sort_values("score", ascending=False)
    print(f"\n  {'='*130}")
    print(f"  {title} — 按综合得分排序")
    print(f"  {'='*130}")
    cols = ["label", "trades", "win_rate", "net_pnl", "profit_factor", "max_drawdown_pct", "expectancy", "score"]
    print(df[cols].to_string(
        index=False,
        formatters={
            "win_rate": lambda x: f"{x:.1%}",
            "max_drawdown_pct": lambda x: f"{x:.1%}",
            "net_pnl": lambda x: f"{x:+.0f}",
            "profit_factor": lambda x: f"{x:.2f}",
            "expectancy": lambda x: f"{x:.3f}",
            "score": lambda x: f"{x:.3f}",
        },
    ))
    top = df.iloc[0]
    print(f"\n  🏆 Best: {top['label']} score={top['score']:.3f} pnl={top['net_pnl']:+.0f} trades={top['trades']}")
    profitable = df[df["net_pnl"] > 0]
    print(f"  ✅ Profitable: {len(profitable)}/{len(df)} strategies ({len(profitable)/len(df):.0%})")


def main():
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--symbols", nargs="+", default=["TA0", "HC0"])
    p.add_argument("--start", default="2020-01-01")
    p.add_argument("--end", default="2026-12-05")
    args = p.parse_args()

    out_dir = ROOT / "build" / "factor_backtest"
    out_dir.mkdir(parents=True, exist_ok=True)

    all_results = []
    for symbol in args.symbols:
        print(f"\n{'='*60}")
        print(f"  ML Factor Backtest: {symbol}  {args.start} → {args.end}")
        print(f"{'='*60}")
        results = run_all_for_symbol(symbol, args.start, args.end)
        for r in results: r["symbol"] = symbol
        all_results.extend(results)
        print_table(results, f"{symbol} Daily")

    # 保存
    df_all = pd.DataFrame(all_results)
    df_all.to_csv(out_dir / "all_results.csv", index=False, encoding="utf-8-sig")

    # ── Markdown 汇总 ──
    report = out_dir / "summary.md"
    with report.open("w", encoding="utf-8") as f:
        f.write("# ML 因子回测验证报告\n\n")
        f.write(f"> 回测区间: {args.start} → {args.end} (日线)  \n")
        f.write(f"> 品种: {', '.join(args.symbols)}  \n")
        f.write("> 引擎: expr_rule (因子表达式直接驱动) + 内置基准\n\n")

        for symbol in args.symbols:
            sdf = df_all[df_all["symbol"] == symbol].sort_values("score", ascending=False)
            if sdf.empty: continue
            f.write(f"## {symbol}\n\n")
            f.write("| 策略 | 交易数 | 胜率 | 净盈亏 | PF | 回撤% | 期望 | 得分 |\n")
            f.write("|------|--------|------|--------|----|-------|------|------|\n")
            for _, r in sdf.iterrows():
                f.write(f"| {r['label']} | {r['trades']} | {r['win_rate']:.1%} | "
                        f"{r['net_pnl']:+.0f} | {r['profit_factor']:.2f} | "
                        f"{r['max_drawdown_pct']:.1%} | {r['expectancy']:.3f} | {r['score']:.3f} |\n")
            prof = (sdf["net_pnl"] > 0).sum()
            f.write(f"\n🏆 Best: **{sdf.iloc[0]['label']}**  \n")
            f.write(f"✅ Profitable: {prof}/{len(sdf)} ({prof/len(sdf):.0%})\n\n")

        if len(args.symbols) >= 2:
            cross = df_all.groupby("label")["score"].mean().sort_values(ascending=False)
            f.write("## 跨品种综合排名（平均 score）\n\n")
            f.write("| # | 策略 | avg score |\n|---|------|-----------|\n")
            for i, (label, score) in enumerate(cross.head(10).items(), 1):
                f.write(f"| {i} | {label} | {score:.3f} |\n")

    print(f"\n✅ CSV: {out_dir / 'all_results.csv'}")
    print(f"✅ Report: {report}")


if __name__ == "__main__":
    raise SystemExit(main())
