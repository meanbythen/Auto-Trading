"""乖离率（BIAS）评估：入场价相对 EMA60 的偏离，按 % 分桶看交易质量。

BIAS = |信号收盘价 − EMA60| / 信号收盘价 × 100%
（ema_swing 的初始止损就是 EMA60，所以 BIAS ≈ 止损距/价格）

目的：判断“离止损太远”的交易是否更差，为开仓闸门找阈值。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from g3_rolling_oos import atr20, load_bars, run_symbol, stats  # noqa: E402

SYMBOLS = {
    "cf": {"mult": 5.0, "tick": 5.0, "fee": 4.3},
    "ta": {"mult": 5.0, "tick": 2.0, "fee": 3.0},
    "lh": {"mult": 16.0, "tick": 5.0, "fee": 22.71},
}
BUCKETS = [(0, 0.5), (0.5, 1.0), (1.0, 1.5), (1.5, 2.0), (2.0, 3.0), (3.0, 99)]
OUT = Path(__file__).resolve().parent / "out"


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def add_bias(sym: str, trades: pd.DataFrame) -> pd.DataFrame:
    df = load_bars(sym).iloc[:-1]
    e60 = ema(df["close"], 60)
    a20 = atr20(df)
    rows = []
    for _, t in trades.iterrows():
        i = df.index.get_loc(pd.Timestamp(t["entry_date"]))
        sig = max(0, i - 1)
        px = float(df["close"].iloc[sig])
        dist = abs(px - float(e60.iloc[sig]))
        rows.append((dist / px * 100.0, dist / float(a20.iloc[sig])))
    out = trades.copy()
    out["bias_pct"] = [r[0] for r in rows]
    out["bias_atr"] = [r[1] for r in rows]
    return out


def bucket_stats(df: pd.DataFrame, lo: float, hi: float, col: str = "bias_pct") -> dict:
    part = df[(df[col] >= lo) & (df[col] < hi)]
    if part.empty:
        return {"n": 0}
    rs = part["net_r"].to_numpy()
    pos, neg = rs[rs > 0], rs[rs < 0]
    pf = float(pos.sum() / abs(neg.sum())) if len(neg) and neg.sum() != 0 else None
    return {
        "n": int(len(rs)),
        "net_r": round(float(rs.sum()), 2),
        "avg_r": round(float(rs.mean()), 3),
        "win": round(float((rs > 0).mean()), 3),
        "pf": round(pf, 2) if pf is not None else None,
    }


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    frames = []
    for sym, meta in SYMBOLS.items():
        tr = add_bias(sym, run_symbol(sym, meta))
        tr["symbol"] = sym
        frames.append(tr)
        print(f"{sym}: {len(tr)} 笔，BIAS 中位 {tr['bias_pct'].median():.2f}% "
              f"均值 {tr['bias_pct'].mean():.2f}% 最大 {tr['bias_pct'].max():.2f}%")
    allt = pd.concat(frames, ignore_index=True).sort_values("exit_date")
    report: dict = {"n": len(allt), "buckets": {}, "cutoffs": {}, "atr_buckets": {},
                    "atr_cutoffs": {}, "by_symbol": {}}

    print("\n按 BIAS 分桶（三品种合并）：")
    for lo, hi in BUCKETS:
        v = bucket_stats(allt, lo, hi)
        report["buckets"][f"{lo}-{hi}"] = v
        label = f"{lo}~{hi}%" if hi < 99 else f">{lo}%"
        print(f"  {label:<10} n={v.get('n', 0):>3} netR={v.get('net_r', 0):>7.2f} "
              f"avgR={v.get('avg_r', 0):>6.3f} win={v.get('win', 0):.3f} PF={v.get('pf')}")

    print("\n阈值切分（≤X% vs >X%）：")
    for cut in (0.5, 1.0, 1.5, 2.0, 2.5, 3.0):
        low = bucket_stats(allt, 0, cut)
        high = bucket_stats(allt, cut, 99)
        report["cutoffs"][str(cut)] = {"le": low, "gt": high}
        print(f"  {cut:>3.1f}%: ≤ n={low.get('n', 0):>3} netR={low.get('net_r', 0):>7.2f} "
              f"avg={low.get('avg_r', 0):>6.3f} PF={low.get('pf')} | "
              f"> n={high.get('n', 0):>3} netR={high.get('net_r', 0):>7.2f} "
              f"avg={high.get('avg_r', 0):>6.3f} PF={high.get('pf')}")

    print("\n分品种（全部交易）：")
    for sym in SYMBOLS:
        part = allt[allt["symbol"] == sym]
        v = bucket_stats(part, 0, 99)
        report["by_symbol"][sym] = v
        print(f"  {sym}: n={v['n']} netR={v['net_r']} avgR={v['avg_r']} win={v['win']} PF={v['pf']} "
              f"| BIAS%中位{part['bias_pct'].median():.2f} BIAS/ATR中位{part['bias_atr'].median():.2f}")

    print("\n按 BIAS/ATR 分桶（三品种合并）：")
    for lo, hi in [(0, 1), (1, 2), (2, 3), (3, 4), (4, 6), (6, 99)]:
        v = bucket_stats(allt, lo, hi, "bias_atr")
        report["atr_buckets"][f"{lo}-{hi}"] = v
        label = f"{lo}~{hi}ATR" if hi < 99 else f">{lo}ATR"
        print(f"  {label:<10} n={v.get('n', 0):>3} netR={v.get('net_r', 0):>7.2f} "
              f"avgR={v.get('avg_r', 0):>6.3f} win={v.get('win', 0):.3f} PF={v.get('pf')}")

    print("\nATR 阈值切分（≤X vs >X）：")
    for cut in (1.0, 1.5, 2.0, 2.5, 3.0, 4.0):
        low = bucket_stats(allt, 0, cut, "bias_atr")
        high = bucket_stats(allt, cut, 99, "bias_atr")
        report["atr_cutoffs"][str(cut)] = {"le": low, "gt": high}
        print(f"  {cut:>3.1f}ATR: ≤ n={low.get('n', 0):>3} netR={low.get('net_r', 0):>7.2f} "
              f"avg={low.get('avg_r', 0):>6.3f} PF={low.get('pf')} | "
              f"> n={high.get('n', 0):>3} netR={high.get('net_r', 0):>7.2f} "
              f"avg={high.get('avg_r', 0):>6.3f} PF={high.get('pf')}")

    allt.to_csv(OUT / "bias_trades.csv", index=False, encoding="utf-8-sig")
    (OUT / "bias_eval.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\n结果已写入 {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
