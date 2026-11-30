"""G5 同栖息地复核：同一套 EMA 45/105 规则，只按 ATR 归一，不重新调参。

可用主力连续数据（market.sqlite）只有 AU/CF/HC/TA/EB/LH，因此：
- TA 的栖息地配对：EB（日收益相关 0.59，聚酯/苯乙烯链）；
- CF 的直接栖息地 CY（棉纱）无主力连续数据，只能用 TA（相关 0.35，纺织链）做参照；
- 非相关品种不过关不构成否决（标准原文）。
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

from g3_rolling_oos import load_bars, run_symbol, stats  # noqa: E402

PAIR = "45/105"
SYMBOLS = {
    "cf": {"mult": 5.0, "tick": 5.0, "fee": 4.3},
    "ta": {"mult": 5.0, "tick": 2.0, "fee": 3.0},
    "eb": {"mult": 5.0, "tick": 1.0, "fee": 3.0},
}
WINDOWS = [
    ("2019-09~2022", "2019-09-26", "2022-12-31"),
    ("2023-2026", "2023-01-01", "2026-11-30"),
    ("L24", "2024-12-01", "2026-11-30"),
]
OUT = Path(__file__).resolve().parent / "out"


def corr_table() -> pd.DataFrame:
    px = pd.DataFrame({s: load_bars(s)["close"] for s in SYMBOLS}).sort_index()
    return px.pct_change().corr()


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    corr = corr_table()
    print("日收益相关：")
    print(corr.round(2).to_string())

    trades = {s: run_symbol(s, SYMBOLS[s]) for s in SYMBOLS}
    report: dict = {"pair": PAIR, "windows": WINDOWS, "corr": corr.round(3).to_dict()}
    for sym, tr in trades.items():
        seg = {}
        for label, a, b in WINDOWS:
            mask = (tr["exit_date"] >= pd.Timestamp(a)) & (tr["exit_date"] <= pd.Timestamp(b))
            seg[label] = stats(tr.loc[mask])
        report[sym] = {"full": stats(tr), "windows": seg}
        print(f"\n[{sym}] full netR={report[sym]['full']['net_r']:+.2f} "
              f"trades={report[sym]['full']['trades']}")
        for label, v in seg.items():
            print(f"  {label:<14} trades={v['trades']:>2} netR={v['net_r']:>7.2f} "
                  f"PF={v['pf'] if v['pf'] is not None else '-'} win={v['win']:.3f}")

    # 同一窗口对照：TA 与 EB 是否同向
    ta, eb = report["ta"]["windows"], report["eb"]["windows"]
    same_sign = sum(
        1 for label, _a, _b in WINDOWS if np.sign(ta[label]["net_r"]) == np.sign(eb[label]["net_r"])
    )
    report["verdict"] = {
        "ta_eb_same_sign_windows": int(same_sign),
        "ta_windows": {k: v["net_r"] for k, v in ta.items()},
        "eb_windows": {k: v["net_r"] for k, v in eb.items()},
    }
    (OUT / "g5.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    for sym, tr in trades.items():
        tr.to_csv(OUT / f"g5_trades_{sym}.csv", index=False, encoding="utf-8-sig")
    print(f"\nTA/EB 同向窗口：{same_sign}/3")
    print(f"结果已写入 {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
