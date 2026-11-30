# -*- coding: utf-8 -*-
"""组合层复核：核心池 / 资金可落地池的收益、回撤、参数与成本敏感性。

运行前先跑 03_全周期评估.py 生成 data/ 与 info_cache.json。
输出 portfolio_eval.json。
"""
import importlib.util
import json
import os

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("ev", os.path.join(HERE, "03_全周期评估.py"))
ev = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ev)

INFOS = json.load(open(os.path.join(HERE, "info_cache.json"), encoding="utf-8"))


def basket(codes, entry=20, exitn=10, stop=2.5, start="2019-01-01", extra_slip=0.0):
    recs = []
    for c in codes:
        d = ev.load_daily(c)
        d, _ = ev.roll_adjust(d)
        bt = ev.backtest(d, INFOS[c], entry, exitn, stop)
        if bt is None:
            continue
        t = bt["tbl"].copy()
        t["code"] = c
        if extra_slip:
            t["r"] = t["r"] - 2 * extra_slip * INFOS[c]["tick"] / t["R"]
        recs.append(t)
    t = pd.concat(recs).sort_values("t").reset_index(drop=True)
    t = t[t.t >= pd.Timestamp(start)].reset_index(drop=True)
    yrs = max((t.t.max() - t.t.min()).days / 365.25, 0.5)
    eq = t.r.cumsum()
    dd = (eq - eq.cummax()).min()
    wins, loss = t.r[t.r > 0], t.r[t.r <= 0]
    return dict(n=len(t), R_yr=round(t.r.sum() / yrs, 2), maxDD=round(dd, 1),
                calmar=round((t.r.sum() / yrs) / abs(dd), 2) if dd < 0 else None,
                win=round((t.r > 0).mean() * 100, 1), avgR=round(t.r.mean(), 3),
                pf=round(wins.sum() / abs(loss.sum()), 2), hold=round(t.hold.mean(), 1),
                avgwin=round(wins.mean(), 2), avgloss=round(loss.mean(), 2),
                maxwin=round(t.r.max(), 2), maxloss=round(t.r.min(), 2)), t


P1 = ["HC", "AU", "CF", "BC"]
P2 = ["HC", "CF", "EB", "PX", "SA", "PK"]
P3 = ["HC", "SA", "PK"]
P4 = ["HC", "AU", "CF", "BC", "SA", "JM", "PK", "EB", "PX"]

out = {}
for name, pool in [("核心A池", P1), ("6品种落地池", P2), ("3品种集中池", P3), ("广谱池", P4)]:
    for start in ["2014-01-01", "2019-01-01"]:
        r, _ = basket(pool, start=start)
        out[f"{name}|{start[:4]}"] = r
        print(name, start[:4], r)

print("\n参数敏感性（核心A池，2019起，年化R / 卡玛）")
sens = []
for e, x in [(10, 5), (20, 10), (40, 20), (55, 20), (60, 30)]:
    for s in [2.0, 2.5, 3.0]:
        r, _ = basket(P1, e, x, s, "2019-01-01")
        sens.append(dict(entry=e, exit=x, stop=s, R_yr=r["R_yr"], calmar=r["calmar"], dd=r["maxDD"]))
        print(f"  {e}/{x}/{s}N -> R/yr {r['R_yr']}  DD {r['maxDD']}  Calmar {r['calmar']}")

print("\n成本敏感性（核心A池，2019起，额外滑点跳数）")
costs = []
for sl in [0, 1, 2]:
    r, _ = basket(P1, start="2019-01-01", extra_slip=sl)
    costs.append(dict(extra_ticks=sl, R_yr=r["R_yr"], calmar=r["calmar"]))
    print(f"  +{sl}跳/边 -> R/yr {r['R_yr']}  Calmar {r['calmar']}")

print("\n资金门槛（2.5N 止损，按 5 年 ATR 中位数）")
cap = []
for c in ["HC", "SA", "PK", "V", "PP", "TA", "SP", "PX", "EB", "CF", "JM", "BC", "AU"]:
    d = ev.load_daily(c)
    d, _ = ev.roll_adjust(d)
    st = ev.structure(d, INFOS[c], years=5)
    stop25 = 2.5 * st["ATRpct"] / 100 * d.c.iloc[-1] * INFOS[c]["mult"]
    cap.append(dict(code=c, name=dict(ev.TARGETS)[c], stop25=round(stop25, 0),
                    pct30k=round(stop25 / 30000 * 100, 1),
                    pct200k=round(stop25 / 200000 * 100, 1),
                    pct5000k=round(stop25 / 5000000 * 100, 1),
                    margin=INFOS[c]["margin_per_lot"]))
cap = pd.DataFrame(cap).sort_values("stop25")
print(cap.to_string(index=False))

json.dump(dict(portfolio=out, sens=sens, costs=costs, capital=cap.to_dict("records")),
          open(os.path.join(HERE, "portfolio_eval.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1, default=float)
