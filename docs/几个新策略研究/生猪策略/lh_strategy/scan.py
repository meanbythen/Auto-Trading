"""门禁2：参数平台扫描 —— 在LH上扫 N × K × mode，看邻域是否稳定(平台)还是单点尖峰。"""
import sys
import itertools
import pandas as pd
from engine import fetch_daily, run_backtest

def grid(spec, df, Ns, Ks, modes, **kw):
    rows=[]
    for N,K,mode in itertools.product(Ns,Ks,modes):
        r = run_backtest(df, spec, N=N, K=K, mode=mode, **kw)
        s=r["stats"]
        if s:
            rows.append({"N":N,"K":K,"mode":mode,"n":s["n"],"pf":s["pf"],
                         "ticks":s["avg_ticks"],"ret":s["ret"],"win":s["winrate"],"dd":s["max_dd"]})
    return pd.DataFrame(rows)

def plateau_report(g, key, valcol="ticks"):
    """对固定其它维度的每个切面，报告该参数轴上相邻点是否同号/稳定。"""
    out=[]
    for (mode,), sub in g.groupby(["mode"]):
        pivot = sub.pivot_table(index="N", columns="K", values=valcol)
        pivot = pivot.reindex(index=sorted(pivot.index), columns=sorted(pivot.columns, key=float))
        out.append((mode,pivot))
    return out

if __name__=="__main__":
    sym = sys.argv[1] if len(sys.argv)>1 else "LH0"
    spec = sym[:-1] if sym.endswith("0") else sym
    df = fetch_daily(sym)
    Ns=[10,15,20,25,30,40,50,60,80,100]
    Ks=[1.5,2.0,2.5,3.0,4.0]
    modes=["atr","channel","both"]
    g = grid(spec, df, Ns, Ks, modes)
    g.to_csv(f"data/{sym}_grid.csv", index=False)
    print(f"=== {sym} 全网格 {len(g)} 组 ===")
    print(g.sort_values("ticks",ascending=False).head(15).to_string(index=False))
    print(f"\n正期望(ticks>0)组数: {(g.ticks>0).sum()}/{len(g)}  PF>1: {(g.pf>1).sum()}/{len(g)}")
    for mode,piv in plateau_report(g,"mode"):
        print(f"\n--- mode={mode}  跳/笔  (行=N,列=K) ---")
        print(piv.round(1).to_string())
