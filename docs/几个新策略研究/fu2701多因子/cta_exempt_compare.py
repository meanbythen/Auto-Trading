"""fu 系列多因子 CTA 闸门对比：现状 / 关闭ATR / 强ADX豁免。

单合约 fu2701 + 另外三个合约做稳健性检查。固定 1 手，只改 multi_factor.cta_filter。
数据：data/klines/<合约>@tq_5m.csv 与 _1d.csv。
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

import src.backtest.engine as engine_mod  # noqa: E402
from src.backtest.engine import run_backtest  # noqa: E402
from src.utils.config_loader import load_config  # noqa: E402

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
KL = ROOT / "data" / "klines"
CONTRACTS = ["fu2701", "fu2509", "fu2601", "fu2603"]


def load_csv(symbol: str, period: str) -> pd.DataFrame:
    df = pd.read_csv(KL / f"{symbol}@tq_{period}.csv")
    df["datetime"] = pd.to_datetime(df["datetime"])
    return df.set_index("datetime").sort_index()


def base_cfg(symbol: str) -> dict:
    cfg = load_config()
    cfg["_project_root"] = str(ROOT)
    st = cfg.setdefault("strategy", {})
    st["engine"] = "multi_factor"
    st["timeframe"] = "5"
    st["trail_timeframe"] = "5"
    st["symbols"] = [symbol]
    st.setdefault("multi_factor", {})["trend_timeframe"] = "D"
    cfg.setdefault("risk", {})["capital"] = 1_000_000
    cfg.setdefault("backtest", {})["chain_capital"] = False
    return cfg


def summarize(res) -> dict:
    p = res.performance
    return {
        "trades": p.trades,
        "net_pnl": round(p.net_pnl, 1),
        "win_rate": round(p.win_rate * 100, 1),
        "pf": round(p.profit_factor, 2),
        "max_dd": round(p.max_drawdown, 1),
        "max_dd_pct": round(p.max_drawdown_pct * 100, 1),
        "avg_trade": round(p.net_pnl / p.trades, 1) if p.trades else 0.0,
        "gross_profit": round(p.gross_profit, 1),
        "gross_loss": round(p.gross_loss, 1),
    }


VARIANTS = {
    "现状": {"use_atr": True, "adx_exempt": 0.0, "adx_exempt_atr_floor": 0.0},
    "关闭ATR": {"use_atr": False, "adx_exempt": 0.0, "adx_exempt_atr_floor": 0.0},
    "ADX30豁免": {"use_atr": True, "adx_exempt": 30.0, "adx_exempt_atr_floor": 0.0},
}


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    bars = {c: load_csv(c, "5m") for c in CONTRACTS}
    daily = {c: load_csv(c, "1d") for c in CONTRACTS}

    original_fetch = engine_mod._fetch_bars_cached

    def offline_fetch(provider, symbol, period, **kwargs):
        key = str(symbol)
        if key in daily and str(period).upper() in {"D", "1D", "1d"}:
            return daily[key].copy()
        return original_fetch(provider, symbol, period=period, **kwargs)

    engine_mod._fetch_bars_cached = offline_fetch

    per_contract: dict[str, dict[str, dict]] = {}
    for contract in CONTRACTS:
        per_contract[contract] = {}
        for name, patch in VARIANTS.items():
            cfg = copy.deepcopy(base_cfg(contract))
            cta = cfg["strategy"]["multi_factor"].setdefault("cta_filter", {})
            cta.update(patch)
            res = run_backtest(
                cfg,
                symbol=contract,
                bars_signal=bars[contract],
                bars_trail=bars[contract],
                volume=1,
                warmup=240,
                initial_capital=1_000_000,
            )
            per_contract[contract][name] = summarize(res)
            rows = [
                {
                    "entry": str(t.entry_time),
                    "exit": str(t.exit_time),
                    "side": t.side,
                    "pnl": round(float(t.pnl), 1),
                    "reason_exit": t.reason_exit,
                }
                for t in res.trades
            ]
            pd.DataFrame(rows).to_csv(
                OUT / f"trades_{contract}_{name}.csv", index=False, encoding="utf-8-sig"
            )
            print(
                f"{contract} {name}: {res.performance.trades} 笔 "
                f"净 {res.performance.net_pnl:.0f} PF {res.performance.profit_factor:.2f} "
                f"回撤 {res.performance.max_drawdown:.0f}"
            )

    combined: dict[str, dict] = {}
    for name in VARIANTS:
        picks = [per_contract[c][name] for c in CONTRACTS]
        gp = sum(p["gross_profit"] for p in picks)
        gl = sum(p["gross_loss"] for p in picks)
        combined[name] = {
            "trades": sum(p["trades"] for p in picks),
            "net_pnl": round(sum(p["net_pnl"] for p in picks), 1),
            "win_rate": round(
                sum(p["win_rate"] * p["trades"] for p in picks)
                / max(1, sum(p["trades"] for p in picks)),
                1,
            ),
            "pf": round(gp / abs(gl), 2) if gl else None,
            "worst_dd": round(max(p["max_dd"] for p in picks), 1),
        }
    report = {"per_contract": per_contract, "combined": combined}
    (OUT / "compare_all.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("\n合并：")
    for name, v in combined.items():
        print(
            f"  {name}: {v['trades']} 笔 净 {v['net_pnl']:.0f} 胜率 {v['win_rate']:.1f}% "
            f"PF {v['pf']} 单合约最大回撤 {v['worst_dd']:.0f}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
