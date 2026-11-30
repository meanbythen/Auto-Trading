"""G6 生存约束：CF / TA（EMA 45/105）。

判定（策略设计标准 §3 G6）：
- f × DD_R ≤ 20%；
- 单笔 f ∈ [0.5%, 2%]；
- 组合总风险敞口（所有持仓止损额之和）≤ 权益的 6%~8%；
- 同板块最多 1 个持仓。

口径：1 手风险按标准仓公式 = 2.5 × ATR20 × 合约乘数；同时给出按真实
EMA60 初始止损距离计算的 1 手风险，用于检查“标准公式是否低估风险”。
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

from g3_rolling_oos import atr20, load_bars  # noqa: E402

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
MULT = {"cf": 5.0, "ta": 5.0}
EQUITIES = [200_000, 250_000, 300_000]
F_MIN, F_MAX, DD_BUDGET, EXPOSURE_MAX = 0.005, 0.02, 0.20, 0.08


def max_dd_r(series: pd.Series) -> float:
    cum = np.cumsum(series.to_numpy())
    return float(np.max(np.maximum.accumulate(cum) - cum)) if len(cum) else 0.0


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def main() -> int:
    trades = pd.read_csv(OUT / "g3_trades_portfolio.csv", parse_dates=["entry_date", "exit_date"])
    trades = trades.sort_values("exit_date")
    dd_port = max_dd_r(trades["net_r"])
    dd_sym = {
        s: max_dd_r(trades.loc[trades["symbol"] == s, "net_r"].sort_index())
        for s in ("cf", "ta")
    }

    risk = {}
    for s, mult in MULT.items():
        df = load_bars(s).iloc[:-1]
        a = float(atr20(df).iloc[-1])
        c = float(df["close"].iloc[-1])
        e60 = float(ema(df["close"], 60).iloc[-1])
        stop_dist = abs(c - e60)
        risk[s] = {
            "price": c,
            "atr20": round(a, 2),
            "ema60": round(e60, 2),
            "risk_2_5atr_yuan": round(2.5 * a * mult, 1),
            "risk_ema60_yuan": round(stop_dist * mult, 1),
        }

    rows = []
    for eq in EQUITIES:
        total = 0.0
        item = {"equity": eq}
        worst_std = 0.0
        worst_real = 0.0
        for s in MULT:
            f_std = risk[s]["risk_2_5atr_yuan"] / eq
            f_real = risk[s]["risk_ema60_yuan"] / eq
            item[f"{s}_f_2.5N"] = round(f_std, 4)
            item[f"{s}_f_ema60"] = round(f_real, 4)
            total += risk[s]["risk_2_5atr_yuan"]
            worst_std = max(worst_std, f_std)
            worst_real = max(worst_real, f_real)
        item["exposure"] = round(total / eq, 4)
        # 标准公式：账户最大回撤 ≈ f × DD_R；f 取组合内单笔最大风险比例
        item["dd_pct_2.5N"] = round(worst_std * dd_port, 4)
        item["dd_pct_ema60"] = round(worst_real * dd_port, 4)
        item["g6_pass"] = bool(
            F_MIN <= worst_std <= F_MAX
            and worst_std * dd_port <= DD_BUDGET
            and item["exposure"] <= EXPOSURE_MAX
        )
        rows.append(item)

    report = {
        "dd_r": {"portfolio": round(dd_port, 2), **{k: round(v, 2) for k, v in dd_sym.items()}},
        "risk_per_lot": risk,
        "equities": rows,
        "limits": {"f_min": F_MIN, "f_max": F_MAX, "dd_budget": DD_BUDGET,
                   "exposure_max": EXPOSURE_MAX},
    }
    (OUT / "g6.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("回撤（R）：组合", round(dd_port, 2), "| CF", round(dd_sym["cf"], 2),
          "| TA", round(dd_sym["ta"], 2))
    print("\n1 手风险（元）：")
    for s, v in risk.items():
        print(f"  {s}: 价 {v['price']:.0f} ATR20 {v['atr20']:.1f} EMA60 {v['ema60']:.0f} "
              f"2.5N={v['risk_2_5atr_yuan']:.0f} EMA60止损={v['risk_ema60_yuan']:.0f}")
    print("\n账户规模检验：")
    for r in rows:
        print(f"  {r['equity']:>7,}: CF f={r['cf_f_2.5N']:.2%} TA f={r['ta_f_2.5N']:.2%} "
              f"总敞口={r['exposure']:.2%} DD(2.5N)={r['dd_pct_2.5N']:.2%} "
              f"DD(EMA60)={r['dd_pct_ema60']:.2%} G6={'PASS' if r['g6_pass'] else 'FAIL'}")
    print(f"\n结果已写入 {OUT / 'g6.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
