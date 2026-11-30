# -*- coding: utf-8 -*-
"""
Phase 2：三段 OOS、ADX 条件版、核心 A 权重调整
================================================
基于 backtest_v1.py 的组合引擎，不改基础规则，只加三个开关：
  1) 三段独立回测：2014–2018 / 2019–2022 / 2023–2026
  2) ADX14 入场阈值：0(off) / 18 / 20 / 22 / 25
  3) 核心 A 权重倍数：1.0 / 1.5 / 2.0 / 2.5

输出：out/phase2.json、out/phase2_report.md
"""
import importlib.util
import json
import os

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("bt", os.path.join(HERE, "backtest_v1.py"))
bt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bt)

OUT = os.path.join(HERE, "out")
os.makedirs(OUT, exist_ok=True)

CORE = bt.CORE
CORRECTED = {**bt.CORE, **bt.SATELLITE}
WEAK = {**bt.CORE, **bt.SATELLITE, **bt.WEAK}
SEGMENTS = [("S1_2014_2018", "2014-01-01", "2018-12-31"),
            ("S2_2019_2022", "2019-01-01", "2022-12-31"),
            ("S3_2023_2026", "2023-01-01", "2026-12-31")]


def one(weights, cfg=None, start=None, end=None):
    s, tr, eq = bt.run(weights, cfg or bt.Config(), start, end)
    return s


def seg_bundle(weights, cfg=None):
    out = {}
    for name, s, e in SEGMENTS:
        out[name] = one(weights, cfg, s, e)
    return out


def fmt(s):
    return f"{s['annual_pct']:+.2f}% / {s['max_dd_pct']:.2f}% / Sh{s['sharpe']} / n{s.get('trades',0)}"


results = {}

print("=" * 70)
print("STEP 1：三段 OOS（base 配置）")
print("=" * 70)
for uname, w in [("core", CORE), ("corrected", CORRECTED), ("weak_added", WEAK)]:
    seg = seg_bundle(w)
    results[f"seg|{uname}"] = seg
    print(f"\n[{uname}]")
    for k, v in seg.items():
        print(f"  {k}: {fmt(v)}")

print("\n" + "=" * 70)
print("STEP 2：ADX 条件版（修正池）")
print("=" * 70)
adx_results = {}
for adx in [0, 18, 20, 22, 25]:
    cfg = bt.Config(adx_min=adx)
    full = one(CORRECTED, cfg)
    seg = seg_bundle(CORRECTED, cfg)
    adx_results[adx] = dict(full=full, segments=seg)
    pos = sum(1 for v in seg.values() if v["annual_pct"] > 0)
    print(f"ADX>={adx:<2} full {fmt(full)} | OOS正 {pos}/3 | "
          f"S1 {seg['S1_2014_2018']['annual_pct']:+.1f} "
          f"S2 {seg['S2_2019_2022']['annual_pct']:+.1f} "
          f"S3 {seg['S3_2023_2026']['annual_pct']:+.1f}")
results["adx"] = adx_results

print("\n" + "=" * 70)
print("STEP 3：核心 A 权重（修正池，ADX 默认关闭）")
print("=" * 70)
w_results = {}
for cm in [1.0, 1.5, 2.0, 2.5]:
    cfg = bt.Config(core_mult=cm)
    full = one(CORRECTED, cfg)
    seg = seg_bundle(CORRECTED, cfg)
    w_results[cm] = dict(full=full, segments=seg)
    pos = sum(1 for v in seg.values() if v["annual_pct"] > 0)
    print(f"核心x{cm:<3} full {fmt(full)} | OOS正 {pos}/3 | "
          f"S1 {seg['S1_2014_2018']['annual_pct']:+.1f} "
          f"S2 {seg['S2_2019_2022']['annual_pct']:+.1f} "
          f"S3 {seg['S3_2023_2026']['annual_pct']:+.1f}")
results["core_mult"] = w_results

print("\n" + "=" * 70)
print("STEP 3b：ADX × 核心权重 网格（修正池，全样本）")
print("=" * 70)
grid = {}
for adx in [0, 18, 20, 22]:
    for cm in [1.0, 1.5, 2.0]:
        s = one(CORRECTED, bt.Config(adx_min=adx, core_mult=cm))
        grid[f"adx{adx}_core{cm}"] = s
        print(f"ADX>={adx:<2} corex{cm:<3} ann={s['annual_pct']:>5.2f}% dd={s['max_dd_pct']:>6.2f}% "
              f"sharpe={s['sharpe']} calmar={s['calmar']} pf={s['pf']} n={s.get('trades')}")
results["grid"] = grid

# 挑选“全样本 Calmar 最高且三段至少 2 段为正”的候选，做最终分段复核
ranked = []
for k, v in grid.items():
    adx = int(k.split("_")[0].replace("adx", ""))
    cm = float(k.split("_")[1].replace("core", ""))
    seg = seg_bundle(CORRECTED, bt.Config(adx_min=adx, core_mult=cm))
    pos = sum(1 for x in seg.values() if x["annual_pct"] > 0)
    ranked.append((v.get("calmar") or -9, pos, k, adx, cm, seg))
ranked.sort(reverse=True)
best = None
for calmar, pos, k, adx, cm, seg in ranked:
    if pos >= 2:
        best = dict(key=k, adx=adx, core=cm, calmar=calmar, pos=pos,
                    full=grid[k], segments=seg)
        break
if best is None:
    best = dict(key=ranked[0][2], adx=ranked[0][3], core=ranked[0][4],
                calmar=ranked[0][0], pos=ranked[0][1], full=grid[ranked[0][2]],
                segments=ranked[0][5])
results["best"] = best
print(f"\nBEST: {best['key']} calmar={best['calmar']} OOS正={best['pos']}/3")
for k, v in best["segments"].items():
    print(f"  {k}: {fmt(v)}")

# 保存最优配置的交易与权益，便于复核
sbest, trbest, eqbest = bt.run(CORRECTED, bt.Config(adx_min=best["adx"], core_mult=best["core"]))
trbest.to_csv(os.path.join(OUT, "trades_best.csv"), index=False, encoding="utf-8-sig")
eqbest.to_csv(os.path.join(OUT, "equity_best.csv"), encoding="utf-8-sig")

# 对照：激进版（ADX 关闭、核心 1.5）
sagg, tragg, eqagg = bt.run(CORRECTED, bt.Config(adx_min=0, core_mult=1.5))
tragg.to_csv(os.path.join(OUT, "trades_aggressive.csv"), index=False, encoding="utf-8-sig")
eqagg.to_csv(os.path.join(OUT, "equity_aggressive.csv"), encoding="utf-8-sig")
results["aggressive"] = sagg

json.dump(results, open(os.path.join(OUT, "phase2.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)

# ---------------- Markdown
lines = ["# Phase 2：三段 OOS、ADX、核心权重", ""]

lines += ["## 1. 三段 OOS（base）", "",
          "| 池 | S1 2014–2018 | S2 2019–2022 | S3 2023–2026 | 正段数 |",
          "|---|---|---|---|---|"]
for uname in ["core", "corrected", "weak_added"]:
    seg = results[f"seg|{uname}"]
    row = [f"{seg[k]['annual_pct']:+.2f}% / {seg[k]['max_dd_pct']:.1f}% / Sh{seg[k]['sharpe']}"
           for k, _, _ in SEGMENTS]
    pos = sum(1 for k, _, _ in SEGMENTS if seg[k]["annual_pct"] > 0)
    lines.append(f"| {uname} | " + " | ".join(row) + f" | {pos}/3 |")

lines += ["", "## 2. ADX 条件版（修正池）", "",
          "| ADX阈值 | 全样本年化 | 回撤 | Sharpe | Calmar | OOS正 | S1 | S2 | S3 |",
          "|---|---|---|---|---|---|---|---|---|"]
for adx, d in adx_results.items():
    f, seg = d["full"], d["segments"]
    pos = sum(1 for v in seg.values() if v["annual_pct"] > 0)
    lines.append(f"| >={adx} | {f['annual_pct']:+.2f}% | {f['max_dd_pct']:.2f}% | {f['sharpe']} | "
                 f"{f['calmar']} | {pos}/3 | "
                 f"{seg['S1_2014_2018']['annual_pct']:+.1f}% | "
                 f"{seg['S2_2019_2022']['annual_pct']:+.1f}% | "
                 f"{seg['S3_2023_2026']['annual_pct']:+.1f}% |")

lines += ["", "## 3. 核心 A 权重（修正池）", "",
          "| 核心倍数 | 全样本年化 | 回撤 | Sharpe | Calmar | OOS正 | S1 | S2 | S3 |",
          "|---|---|---|---|---|---|---|---|---|"]
for cm, d in w_results.items():
    f, seg = d["full"], d["segments"]
    pos = sum(1 for v in seg.values() if v["annual_pct"] > 0)
    lines.append(f"| x{cm} | {f['annual_pct']:+.2f}% | {f['max_dd_pct']:.2f}% | {f['sharpe']} | "
                 f"{f['calmar']} | {pos}/3 | "
                 f"{seg['S1_2014_2018']['annual_pct']:+.1f}% | "
                 f"{seg['S2_2019_2022']['annual_pct']:+.1f}% | "
                 f"{seg['S3_2023_2026']['annual_pct']:+.1f}% |")

lines += ["", "## 4. 网格与最优候选", "",
          "| 候选 | 全样本年化 | 回撤 | Sharpe | Calmar | OOS正 |",
          "|---|---|---|---|---|---|"]
for k, v in sorted(grid.items(), key=lambda x: -(x[1].get("calmar") or -9)):
    lines.append(f"| {k} | {v['annual_pct']:+.2f}% | {v['max_dd_pct']:.2f}% | {v['sharpe']} | "
                 f"{v['calmar']} | - |")
lines += ["", f"**BEST：{best['key']}**，Calmar {best['calmar']}，OOS 正 {best['pos']}/3。", ""]
for k, v in best["segments"].items():
    lines.append(f"- {k}: {fmt(v)}")

open(os.path.join(OUT, "phase2_report.md"), "w", encoding="utf-8").write("\n".join(lines) + "\n")
print("\nsaved", os.path.join(OUT, "phase2_report.md"))
