# -*- coding: utf-8 -*-
"""
01 品种打分：对国内全部期货品种做「趋势可交易性」量化评估
==========================================================
运行：python 01_品种打分.py
输出：品种评分_原始.csv（含 63 个品种的结构指标 + 策略实测绩效）

依赖：pip install akshare pandas numpy
"""

import os

import numpy as np
import pandas as pd

from futures_utils import (
    DATA_DIR, EXCLUDE_FIN, PARAMS, backtest, fetch_all, get_info,
    load, roll_adjust, structure, zscore,
)

WEIGHTS = dict(R_med=.30, R_pos=.14, calmar=.14, VR20=.05, ER20=.04,
               gap_per_yr=-.09, shadow_per_yr=-.08, revbar_per_yr=-.06, extreme_per_yr=-.07)


def main():
    import akshare as ak
    lst = ak.futures_display_main_sina()
    lst = lst[~lst.symbol.isin(EXCLUDE_FIN)]
    names = dict(zip(lst.symbol, lst.name.str.replace("连续", "", regex=False)))

    fetch_all(lst.symbol.tolist())
    info_all = get_info()

    rows = []
    for code in lst.symbol.tolist():
        base = code[:-1]
        path = os.path.join(DATA_DIR, f"{code}.csv")
        if base not in info_all or not os.path.exists(path):
            continue
        info = info_all[base]
        d = load(code)
        if len(d) < 700:          # 少于约 3 年样本不参与打分
            continue
        d, _ = roll_adjust(d)

        bt = backtest(d, info)
        if bt is None:
            continue

        rs = []
        for e, x in PARAMS:
            r = backtest(d, info, entry_n=e, exit_n=x)
            rs.append(r["R_yr"] if r else np.nan)

        st = structure(d, info)
        st.update(dict(
            code=code, name=names.get(code, code), years=round(len(d) / 250, 1),
            margin=info["margin"], notional=st["price"] * info["mult"],
            ATR_yuan=st["ATRpct"] / 100 * st["price"] * info["mult"],
            R20=bt["R_yr"], calmar=bt["calmar"], winrate=bt["winrate"],
            R_med=np.nanmedian(rs), R_pos=int(np.nansum(np.array(rs) > 0)),
            R_std=np.nanstd(rs), avgR=bt["avgR"], pf=bt["pf"], hold=bt["hold"],
        ))
        rows.append(st)
        print(f"{st['name']:<10} R/yr={st['R20']:>6.2f}  R_med={st['R_med']:>6.2f}  "
              f"VR20={st['VR20']:.2f}  score算完再定")

    res = pd.DataFrame(rows)

    # ---- 综合评分：结构指标 + 实测绩效 ----
    sc = sum(zscore(res[k], invert=v < 0) * abs(v) for k, v in WEIGHTS.items())
    res["score"] = (sc - sc.min()) / (sc.max() - sc.min()) * 95 + 5

    # ---- 分级规则 ----
    res["twoN"] = res["ATR_yuan"] * 2

    def tier(r):
        # A：趋势期望高、5 组参数至少 4 组为正、无极端日（>5% 单日波动每年不超 8 次）
        if (r.R_med >= 2.5 and r.R_pos >= 4 and r.extreme_per_yr <= 8
                and r.amt_yi >= 30 and r.years >= 3):
            return "A 核心"
        if (r.R_pos >= 2 and r.R_med >= 0 and r.VR20 >= 0.75 and r.amt_yi >= 30
                and r.gap_per_yr <= 40 and r.years >= 3):
            return "B 条件"
        return "C 放弃"

    res["tier"] = res.apply(tier, axis=1)
    res = res.sort_values("score", ascending=False)
    res.to_csv("品种评分_原始.csv", index=False, encoding="utf-8-sig")

    show = ["name", "code", "tier", "score", "R_med", "R_pos", "VR20", "gap_per_yr",
            "shadow_per_yr", "ATRpct", "amt_yi", "margin", "ATR_yuan"]
    print(res[show].round(2).to_string(index=False))
    print("\n分级统计：", res.tier.value_counts().to_dict())


if __name__ == "__main__":
    main()
