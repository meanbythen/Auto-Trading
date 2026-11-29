"""门禁3：多年限滚动样本外。固定平台中心参数，逐年/多段检验；并用前段选参→后段验证。"""
from engine import fetch_daily, run_backtest

SYM="LH0"; SPEC="LH"
# 平台中心参数（来自门禁2的连续正期望区）
PARAMS=[("N15K2.5", dict(N=15,K=2.5,mode="channel")),
        ("N20K2.5", dict(N=20,K=2.5,mode="channel")),
        ("N10K3.0", dict(N=10,K=3.0,mode="channel"))]

def seg_report(df, spec, params, segs):
    print(f"{'参数':<10} {'段':<14} {'笔':>4} {'PF':>6} {'跳/笔':>8} {'胜率':>6} {'回撤':>7} {'净额':>10}")
    print("-"*70)
    res={}
    for pname,p in params:
        for label,s,e in segs:
            r=run_backtest(df,spec,start=s,end=e,**p)
            st=r["stats"]
            if not st:
                print(f"{pname:<10} {label:<14} {0:>4}")
                continue
            print(f"{pname:<10} {label:<14} {st['n']:>4} {st['pf']:>6} {st['avg_ticks']:>8.1f} "
                  f"{st['winrate']:>6} {st['max_dd']:>7} {st['net']:>10.0f}")
            res[(pname,label)]=st
    return res

if __name__=="__main__":
    df=fetch_daily(SYM)
    print(f"{SYM}: {len(df)}根 {df.date.min().date()} ~ {df.date.max().date()}\n")
    # 分年段（多年限、多段样本外）
    segs=[("2021",  "2021-01-01","2021-12-31"),
          ("2022",  "2022-01-01","2022-12-31"),
          ("2023",  "2023-01-01","2023-12-31"),
          ("2024",  "2024-01-01","2024-12-31"),
          ("2025",  "2025-01-01","2025-12-31"),
          ("2026",  "2026-01-01","2026-12-31")]
    print("### A. 逐年样本外（参数固定，非逐段重选冠军）")
    seg_report(df,SPEC,PARAMS,segs)

    print("\n### B. 两段切分：前半段(2021-2023) vs 后半段(2024-2026)")
    segs2=[("前段21-23","2021-01-01","2023-12-31"),
           ("后段24-26","2024-01-01","2026-12-31")]
    seg_report(df,SPEC,PARAMS,segs2)

    print("\n### C. 三段滚动检验")
    segs3=[("21-22","2021-01-01","2022-12-31"),
           ("23-24","2023-01-01","2024-12-31"),
           ("25-26","2025-01-01","2026-12-31")]
    seg_report(df,SPEC,PARAMS,segs3)
