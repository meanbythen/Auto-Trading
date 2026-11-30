"""G3 滚动样本外：CF/TA 日线 EMA 双均线平台（45/105，参数冻结）。

口径（与策略设计标准一致）：
- 数据：TQ 主力连续日线 2016-01 ~ 2026-11，剔除最后一根未收盘日线；
- 规则：项目 ema_swing 引擎，方向均线 45/105，信号 5/10/20，
  止损 EMA60、多空分界 EMA120、倾角 EMA20/5°，收盘确认、次日开盘成交；
- 成本：G4 口径，双边手续费 + 双边 1 跳滑点，折算 c_R；
- 1R = 2.5 × ATR20（信号日），每笔净 R = 价格盈亏 R − c_R；
- 分段：2016–2018 / 2019–2022 / 2023–2026，另查最近 24 个月；
- 判定：≥2/3 段为正，且最近 24 个月不为负。
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd

from src.backtest.engine import run_backtest
from src.utils.config_loader import load_config

PAIR = "45/105"
SYMBOLS = {
    "cf": {"mult": 5.0, "tick": 5.0, "fee": 4.3},
    "ta": {"mult": 5.0, "tick": 2.0, "fee": 3.0},
}
SEGMENTS = [
    ("S1 2016-2018", "2016-01-05", "2018-12-31"),
    ("S2 2019-2022", "2019-01-01", "2022-12-31"),
    ("S3 2023-2026", "2023-01-01", "2026-11-30"),
]
LAST24 = ("2024-12-01", "2026-11-30")
OUT = Path(__file__).resolve().parent / "out"


def load_bars(symbol: str) -> pd.DataFrame:
    df = pd.read_csv(ROOT / "data" / "klines" / f"{symbol}@tq_1d.csv")
    df["datetime"] = pd.to_datetime(df["datetime"])
    df = df.set_index("datetime")
    return df[["open", "high", "low", "close", "volume"]]


def atr20(df: pd.DataFrame, n: int = 20) -> pd.Series:
    h, l, c = df["high"], df["low"], df["close"]
    pc = c.shift(1)
    tr = pd.concat([(h - l), (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def stats(trades: pd.DataFrame) -> dict:
    if trades.empty:
        return {"trades": 0, "net_r": 0.0, "pf": None, "win": 0.0, "max_dd_r": 0.0,
                "net": 0.0, "r_per_year": 0.0}
    rs = trades["net_r"].to_numpy()
    pos, neg = rs[rs > 0], rs[rs < 0]
    pf = float(pos.sum() / abs(neg.sum())) if len(neg) and neg.sum() != 0 else None
    cum = np.cumsum(rs)
    dd = float(np.max(np.maximum.accumulate(cum) - cum)) if len(cum) else 0.0
    days = (trades["exit_date"].max() - trades["exit_date"].min()).days or 1
    return {
        "trades": int(len(rs)),
        "net_r": round(float(rs.sum()), 2),
        "pf": round(pf, 2) if pf is not None else None,
        "win": round(float((rs > 0).mean()), 3),
        "max_dd_r": round(dd, 2),
        "net": round(float(trades["gross"].sum()), 1),
        "r_per_year": round(float(rs.sum()) / (days / 365.25), 2),
    }


def run_symbol(symbol: str, meta: dict | None = None) -> pd.DataFrame:
    meta = meta or SYMBOLS[symbol]
    df = load_bars(symbol).iloc[:-1]
    atr = atr20(df)
    cfg = load_config()
    cfg["_project_root"] = str(ROOT)
    st = cfg.setdefault("strategy", {})
    st["engine"] = "ema_swing"
    st["timeframe"] = "1d"
    st["trail_timeframe"] = "1d"
    st["symbols"] = [symbol]
    box = st.setdefault("ema_swing", {})
    fast, slow = (int(x) for x in PAIR.split("/"))
    box["dir_ema_pair"] = PAIR
    box["dir_ema_fast"] = fast
    box["dir_ema_slow"] = slow
    cfg.setdefault("backtest", {})["slippage_ticks"] = 0
    res = run_backtest(cfg, symbol=symbol, bars_signal=df, bars_trail=df, volume=1, warmup=160)

    rows = []
    for t in res.trades:
        entry_ts = pd.Timestamp(t.entry_time)
        i = df.index.get_loc(entry_ts)
        a = float(atr.iloc[i - 1])
        risk_money = 2.5 * a * meta["mult"]
        cost_r = 2 * (meta["fee"] / meta["mult"] + 1 * meta["tick"]) / a
        rows.append({
            "symbol": symbol,
            "entry_date": entry_ts,
            "exit_date": pd.Timestamp(t.exit_time),
            "side": t.side,
            "gross": float(t.pnl),
            "atr": a,
            "gross_r": float(t.pnl) / risk_money,
            "cost_r": cost_r,
            "net_r": float(t.pnl) / risk_money - cost_r,
        })
    return pd.DataFrame(rows)


def slice_stats(trades: pd.DataFrame, start: str, end: str) -> dict:
    if trades.empty:
        return stats(trades)
    mask = (trades["exit_date"] >= pd.Timestamp(start)) & (trades["exit_date"] <= pd.Timestamp(end))
    return stats(trades.loc[mask])


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    all_trades = {s: run_symbol(s) for s in SYMBOLS}
    portfolio = pd.concat(all_trades.values(), ignore_index=True).sort_values("exit_date")

    report: dict = {"pair": PAIR, "segments": SEGMENTS, "last24": LAST24, "symbols": {}}
    for name, tr in all_trades.items():
        seg = {label: slice_stats(tr, a, b) for label, a, b in SEGMENTS}
        last24 = slice_stats(tr, *LAST24)
        positive = sum(1 for v in seg.values() if v["net_r"] > 0)
        report["symbols"][name] = {
            "segments": seg,
            "last24": last24,
            "positive_segments": positive,
            "g3_pass": positive >= 2 and last24["net_r"] >= 0,
        }

    seg = {label: slice_stats(portfolio, a, b) for label, a, b in SEGMENTS}
    last24 = slice_stats(portfolio, *LAST24)
    positive = sum(1 for v in seg.values() if v["net_r"] > 0)
    report["portfolio"] = {
        "segments": seg,
        "last24": last24,
        "positive_segments": positive,
        "g3_pass": positive >= 2 and last24["net_r"] >= 0,
    }

    for name, tr in all_trades.items():
        tr.to_csv(OUT / f"g3_trades_{name}.csv", index=False, encoding="utf-8-sig")
    portfolio.to_csv(OUT / "g3_trades_portfolio.csv", index=False, encoding="utf-8-sig")
    (OUT / "g3.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    for name in [*SYMBOLS, "portfolio"]:
        block = report["symbols"].get(name) or report["portfolio"]
        print(f"\n[{name}] G3 {'PASS' if block['g3_pass'] else 'FAIL'} "
              f"positive={block['positive_segments']}/3")
        for label, _a, _b in [*SEGMENTS, ("L24 2024-12~2026-11", *LAST24)]:
            v = block["last24"] if label.startswith("L24") else block["segments"][label]
            pf = f"{v['pf']:.2f}" if v["pf"] is not None else "-"
            print(f"  {label:<24} trades={v['trades']:>2} netR={v['net_r']:>7.2f} "
                  f"PF={pf:>5} win={v['win']:.3f} ddR={v['max_dd_r']:>5.2f} "
                  f"R/yr={v['r_per_year']:>6.2f}")
    print(f"\n结果已写入 {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
