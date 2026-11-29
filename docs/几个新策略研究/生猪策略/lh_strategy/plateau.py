"""门禁2严格版：给每个格子标笔数，识别样本塌缩型尖峰；平台=邻域同号且笔数足够。"""
import pandas as pd
import sys

def show(csv, val="ticks"):
    g=pd.read_csv(csv)
    print("=== 笔数矩阵 (行=N,列=K) ===")
    pv=g.pivot_table(index="N",columns="K",values="n")
    print(pv.reindex(index=sorted(pv.index),columns=sorted(pv.columns)).astype(int).to_string())
    print("\n=== 跳/笔矩阵 ===")
    pv2=g.pivot_table(index="N",columns="K",values=val)
    print(pv2.reindex(index=sorted(pv2.index),columns=sorted(pv2.columns)).round(1).to_string())
    print("\n=== PF矩阵 ===")
    pv3=g.pivot_table(index="N",columns="K",values="pf")
    print(pv3.reindex(index=sorted(pv3.index),columns=sorted(pv3.columns)).round(2).to_string())

    # 平台判据：以(K=2.5,N∈[20,30,50])邻域，统计跳/笔>0且笔数>=8的格子占比
    print("\n=== 邻域稳健性：跳/笔>0 且 笔数>=8 的格子 ===")
    good=g[(g.ticks>0)&(g.n>=8)]
    print(f"合格格子 {len(good)}/{len(g)}")
    for mode,sub in g.groupby("mode"):
        gg=sub[(sub.ticks>0)&(sub.n>=8)]
        print(f"  {mode}: {len(gg)}/{len(sub)}  (N,K) = {list(zip(gg.N,gg.K))}")

if __name__=="__main__":
    show(sys.argv[1] if len(sys.argv)>1 else "data/LH0_grid.csv")
