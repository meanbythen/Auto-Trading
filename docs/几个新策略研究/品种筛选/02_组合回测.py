# -*- coding: utf-8 -*-
"""
趋势策略组合回测与参数稳健性检验
=================================
依赖 _01_品种打分.py 生成的 data/ 目录与 info（也可直接复用其函数）

输出：
  1. 单品种不同参数的年化 R（找"参数不敏感"的品种）
  2. 组合净值曲线 equity.png
  3. 参数敏感性表
"""

import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from futures_utils import load, roll_adjust, backtest, get_info

plt.rcParams["axes.unicode_minus"] = False
for f in ["Noto Sans CJK SC", "Microsoft YaHei", "SimHei"]:
    plt.rcParams["font.sans-serif"] = [f]
    break

# 核心池（A 级）+ 资金可落地品种
BASKET = ["HC0", "PX0", "AU0", "CF0", "EB0", "BC0", "SA0", "PK0", "CU0", "TA0"]


def run_basket(codes, info_all, entry=20, exitn=10, stop=2.0, start="2014-01-01"):
    recs = []
    for c in codes:
        base = c[:-1]
        d = load(c)
        d, _ = roll_adjust(d)
        bt = backtest(d, info_all[base], entry_n=entry, exit_n=exitn, stop_n=stop)
        if bt is None:
            continue
        t = bt["tbl"].copy()
        t["code"] = c
        recs.append(t)
    t = pd.concat(recs)
    t = t[t["t"] >= pd.Timestamp(start)]
    daily = t.set_index("t")["r"].resample("D").sum().fillna(0)
    eq = daily.cumsum()
    dd = (eq - eq.cummax()).min()
    yrs = (daily.index[-1] - daily.index[0]).days / 365.25
    return dict(交易笔数=len(t), 年化R=round(daily.sum() / yrs, 2), 最大回撤R=round(dd, 1),
                卡玛=round((daily.sum() / yrs) / abs(dd), 2), 胜率=round((t.r > 0).mean() * 100, 1),
                单笔期望R=round(t.r.mean(), 2), 平均持仓天=round(t.hold.mean(), 1)), eq


def main():
    info_all = get_info()

    print("=== 单品种参数稳健性（2019-01 起，年化 R）===")
    print(f"{'品种':<6}{'10/5':>8}{'20/10':>8}{'40/20':>8}{'55/20':>8}{'60/30':>8}")
    for c in BASKET:
        vals = []
        for e, x in [(10, 5), (20, 10), (40, 20), (55, 20), (60, 30)]:
            r, _ = run_basket([c], info_all, entry=e, exitn=x, start="2019-01-01")
            vals.append(r["年化R"])
        print(f"{c:<6}" + "".join(f"{v:>8.1f}" for v in vals))

    print("\n=== 组合：参数敏感性（2019-01 起）===")
    for e, x, s in [(10, 5, 2), (20, 10, 2), (20, 10, 2.5), (20, 10, 3), (30, 15, 2), (40, 20, 2)]:
        r, _ = run_basket(BASKET, info_all, entry=e, exitn=x, stop=s, start="2019-01-01")
        print(f"入场{e}/离场{x}/{s}N -> {r}")

    print("\n=== 组合：全样本 ===")
    r, eq1 = run_basket(BASKET, info_all, start="2014-01-01")
    print("2014-2026:", r)
    r, eq2 = run_basket(BASKET, info_all, start="2019-01-01")
    print("2019-2026:", r)

    fig, ax = plt.subplots(figsize=(10, 4.6), dpi=160)
    ax.plot(eq1.index, eq1.values, lw=1.5, label="组合累计 R（2014 起）")
    ax.plot(eq2.index, eq2.values, lw=1.5, ls="--", label="组合累计 R（2019 起）")
    ax.axhline(0, color="#888", lw=0.8)
    ax.set_ylabel("累计 R（1R = 入场日 1 个 ATR）")
    ax.set_title("唐奇安 20/10 + 2N 止损 · 10 品种等风险组合")
    ax.legend()
    ax.grid(alpha=0.25)
    plt.tight_layout()
    plt.savefig("equity.png", bbox_inches="tight")
    print("已输出 equity.png")


if __name__ == "__main__":
    main()
