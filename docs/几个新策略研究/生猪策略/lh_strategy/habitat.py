"""门禁4/5/6：成本容量 + 同栖息地(JD/C/M) + 异栖息地(FU/LU/BU)复核。
同一套参数，不重新调参，只按 ATR 归一（引擎已按品种 mult/tick/margin 自动换算）。
"""
import numpy as np
from engine import fetch_daily, run_backtest

# 平台中心参数，全程固定
P = dict(N=15, K=2.5, mode="channel", min_lots=0)

def run_one(sym, **overrides):
    spec=sym[:-1] if sym.endswith("0") else sym
    df=fetch_daily(sym)
    p=dict(P); p.update(overrides)
    r=run_backtest(df,spec,**p)
    return r, df

if __name__=="__main__":
    print("门禁5/6：同一套参数(N15/K2.5/channel/ATR归一)，不调参")
    print(f"{'品种':<6}{'类别':<10}{'样本':<24}{'笔':>4}{'PF':>7}{'跳/笔':>9}{'胜率':>7}{'回撤':>8}")
    print("-"*78)
    groups=[("同栖息地-养殖饲料链",["JD0","C0","M0"]),
            ("目标",["LH0"]),
            ("异栖息地-能源化工",["FU0","LU0","BU0"])]
    for label,syms in groups:
        for sym in syms:
            r,df=run_one(sym)
            st=r["stats"]
            span=f"{df.date.min().date()}~{df.date.max().date()}"
            if not st:
                print(f"{sym:<6}{label:<10}{span:<24}{0:>4}"); continue
            print(f"{sym:<6}{label:<10}{span:<24}{st['n']:>4}{st['pf']:>7}{st['avg_ticks']:>9.1f}"
                  f"{st['winrate']:>7}{st['max_dd']:>8}")

    print("\n门禁4：成本敏感性 —— LH 滑点从0跳到3跳，PF/跳笔变化")
    for slip in [0,0.5,1.0,1.5,2.0,3.0]:
        r,_=run_one("LH0",slip_ticks=slip)
        st=r["stats"]
        print(f"  滑点{slip:>4}跳/边: 笔{st['n']:>3} PF={st['pf']:>6} 跳/笔={st['avg_ticks']:>7.1f} 成本合计={st['cost_total']:>9.0f}")

    print("\n门禁4：手续费敏感性（基线万2，测试万1/万2/万5）")
    for fee in [0.0001,0.0002,0.0005]:
        r,_=run_one("LH0",fee=fee)
        st=r["stats"]
        print(f"  费率{fee*10000:>4.0f}BP: 笔{st['n']:>3} PF={st['pf']:>6} 跳/笔={st['avg_ticks']:>7.1f}")

    print("\n门禁4：成交量容量 —— LH主力连续 日成交量分布（手）")
    df=fetch_daily("LH0")
    v=df.v.values
    print(f"  全样本 中位{int(np.median(v)):,} 最小{int(v.min()):,} 最大{int(v.max()):,} 近60日中位{int(np.median(v[-60:])):,}")
    print(f"  若单笔下单<=日成交量万分之一 = {int(np.median(v[-60:])*0.0001)} 手；本策略单笔均值手数见下")
    r,_=run_one("LH0"); lots=[t["lots"] for t in r["trades"]]
    print(f"  本策略单笔手数 中位{np.median(lots):.2f} 最大{max(lots):.2f} -> 占近60日成交量 {np.median(lots)/np.median(v[-60:])*100:.4f}%")
