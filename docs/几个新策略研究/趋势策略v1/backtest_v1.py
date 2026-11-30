# -*- coding: utf-8 -*-
"""
趋势策略 v1 · 组合级日线回测
=============================
品种池来自 2026-11-29 修正后的分级：
  核心 A：HC/AU/CF；A 观察：BC；B 可用：SA/EB/JM/PX/TA/AG/SN/BR/EC/LC
  剔除：LH、PK/J/SP/V/PP、全部 C 级

规则：
  唐奇安 20/10 突破 + 2.5N 初始止损（AU/BC 3.0N）+ 10 日反向通道离场
  + 15 根时间止损（未达 +0.5R 离场）+ 0.5N 不追高
  默认不用移动止损（消融显示 3.0N trail 是负贡献）
  组合约束：最多 4 仓、同板块 2 仓、总风险 6%、每日 1 个新开仓

输出：
  out/summary.json、out/report.md、out/trades_*.csv、out/equity_*.csv

运行：
  python "docs/几个新策略研究/趋势策略v1/backtest_v1.py"
"""
import importlib.util
import json
import os
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
RESEARCH = os.path.dirname(HERE)
SCREEN = os.path.join(RESEARCH, "品种筛选")
OUT = os.path.join(HERE, "out")
os.makedirs(OUT, exist_ok=True)

_spec = importlib.util.spec_from_file_location("ev", os.path.join(SCREEN, "03_全周期评估.py"))
ev = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ev)
INFOS = json.load(open(os.path.join(SCREEN, "info_cache.json"), encoding="utf-8"))

# ---------------------------------------------------------------- 品种池
CORE = {"HC": 1.0, "AU": 1.0, "CF": 1.0}
SATELLITE = {
    "BC": 0.5,
    "EB": 0.5, "PX": 0.5, "TA": 0.5, "SN": 0.5, "BR": 0.5,
    "SA": 0.25, "JM": 0.25, "AG": 0.25, "EC": 0.25, "LC": 0.25,
}
WEAK = {"PK": 0.5, "J": 0.5, "SP": 0.5, "V": 0.5, "PP": 0.5}

SECTOR = {
    "HC": "黑色", "JM": "黑色", "J": "黑色",
    "AU": "贵金属", "AG": "贵金属",
    "BC": "有色", "SN": "有色", "LC": "有色",
    "SA": "能化", "EB": "能化", "PX": "能化", "TA": "能化", "BR": "能化",
    "SP": "能化", "V": "能化", "PP": "能化",
    "CF": "农产品", "PK": "农产品",
    "EC": "航运",
}
GAP_CODES = {"AU", "BC"}  # 跳空大，止损放宽到 3.0N


@dataclass
class Config:
    capital: float = 1_000_000.0
    f: float = 0.01
    stop_n: float = 2.5
    trail_n: float = 0.0
    channel_n: int = 10
    time_stop: int = 15
    gap_skip: float = 0.5
    slip: int = 1
    max_pos: int = 4
    max_per_sector: int = 2
    heat: float = 0.06
    margin_cap: float = 0.80
    entries_per_day: int = 1
    adx_min: float = 0.0
    core_mult: float = 1.0


def adx14(d, n=14):
    hh, ll, cc = d.h, d.l, d.c
    up, dn = hh.diff(), -ll.diff()
    plus = np.where((up > dn) & (up > 0), up, 0.0)
    minus = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = pd.concat([hh - ll, (hh - cc.shift()).abs(), (ll - cc.shift()).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / n, adjust=False).mean()
    pdi = pd.Series(plus).ewm(alpha=1 / n, adjust=False).mean() / atr * 100
    mdi = pd.Series(minus).ewm(alpha=1 / n, adjust=False).mean() / atr * 100
    dx = (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan) * 100
    return dx.ewm(alpha=1 / n, adjust=False).mean()


def prepare(code):
    d = ev.load_daily(code)
    if d is None or len(d) < 300:
        return None
    d, _ = ev.roll_adjust(d)
    d["atr"] = ev.atr(d, 20)
    d["hi"] = d.h.rolling(20).max().shift(1)
    d["lo"] = d.l.rolling(20).min().shift(1)
    d["xh"] = d.h.rolling(10).max().shift(1)
    d["xl"] = d.l.rolling(10).min().shift(1)
    d["adx"] = adx14(d)
    d = d.dropna(subset=["atr", "hi", "lo", "xh", "xl"]).reset_index(drop=True)
    return d


def run(weights, cfg: Config, start=None, end=None):
    weights = {c: w * (cfg.core_mult if c in CORE else 1.0) for c, w in weights.items()}
    data, idx = {}, {}
    for c in weights:
        if c not in INFOS:
            continue
        d = prepare(c)
        if d is None:
            continue
        if start:
            d = d[d.date >= pd.Timestamp(start)]
        if end:
            d = d[d.date <= pd.Timestamp(end)]
        d = d.reset_index(drop=True)
        if len(d) < 60:
            continue
        data[c] = d
        idx[c] = {dt: j for j, dt in enumerate(d.date)}
    if not data:
        raise RuntimeError("no data")

    dates = sorted(set().union(*[set(d.date) for d in data.values()]))
    positions = {}
    pending = {}
    trades = []
    eq_rows = []
    realized = 0.0
    equity = cfg.capital

    def close_pos(c, pos, px, reason, date):
        nonlocal realized
        exit_px = px - pos["dir"] * cfg.slip * pos["tick"]
        gross = (exit_px - pos["entry"]) * pos["dir"] * pos["mult"] * pos["lots"]
        exit_cost = pos["fee"] * pos["lots"] + cfg.slip * pos["tick"] * pos["mult"] * pos["lots"]
        realized += gross - exit_cost
        trades.append(dict(
            code=c, entry_date=pos["entry_date"], exit_date=date, dir=pos["dir"],
            entry=round(pos["entry"], 4), exit=round(exit_px, 4), lots=pos["lots"],
            stop_dist=round(pos["stop_dist"], 4),
            r=round((exit_px - pos["entry"]) * pos["dir"] / pos["stop_dist"], 3),
            pnl=round(gross - pos["entry_cost"] - exit_cost, 2),
            reason=reason, bars=pos["bars"], risk_unit=pos["risk"],
        ))
        del positions[c]

    def open_pos(c, pe, bar, date):
        nonlocal realized
        eq = equity
        stop_dist = pe["atr"] * (cfg.stop_n + (0.5 if c in GAP_CODES else 0.0))
        risk_amt = eq * cfg.f * pe["risk"]
        mult, tick, fee = INFOS[c]["mult"], INFOS[c]["tick"], INFOS[c]["fee_per_lot"]
        lots = int(risk_amt // (stop_dist * mult))
        if lots < 1:
            return False
        mrate = (INFOS[c].get("margin_rate") or 12.0) / 100.0
        lots = min(lots, int(eq * cfg.margin_cap // (bar.o * mult * mrate)))
        heat_now = sum(p["lots"] * p["stop_dist"] * p["mult"] for p in positions.values())
        lots = min(lots, int((eq * cfg.heat - heat_now) // (stop_dist * mult)))
        if lots < 1:
            return False
        sec = SECTOR.get(c, "其他")
        if sum(1 for p in positions.values() if p["sector"] == sec) >= cfg.max_per_sector:
            return False
        if len(positions) >= cfg.max_pos:
            return False
        entry = bar.o + pe["dir"] * cfg.slip * tick
        entry_cost = fee * lots + cfg.slip * tick * mult * lots
        realized -= entry_cost
        positions[c] = dict(
            dir=pe["dir"], entry=entry, stop=entry - pe["dir"] * stop_dist,
            stop_dist=stop_dist, N=pe["atr"], lots=lots, mult=mult, tick=tick, fee=fee,
            entry_date=date, bars=0, ext=entry, sector=sec, exit_pending=False,
            risk=pe["risk"], entry_cost=entry_cost,
        )
        return True

    for date in dates:
        bars = {c: data[c].iloc[idx[c][date]] for c in data if date in idx[c]}

        # 1) 开盘：执行昨日收盘决定的离场
        for c, pos in list(positions.items()):
            if c in bars and pos["exit_pending"]:
                close_pos(c, pos, bars[c].o, "signal", date)

        # 2) 开盘：执行挂起入场，按突破强度选 1 个
        cands = []
        for c, pe in list(pending.items()):
            if c in bars and pe["exec_i"] == idx[c][date] and c not in positions:
                bar = bars[c]
                gap = (bar.o - pe["sig_close"]) * pe["dir"]
                if gap > cfg.gap_skip * pe["atr"]:
                    del pending[c]
                    continue
                score = abs(pe["sig_close"] - pe["channel"]) / pe["atr"]
                cands.append((score, c, pe, bar))
        cands.sort(reverse=True)
        n_new = 0
        for _, c, pe, bar in cands:
            if n_new >= cfg.entries_per_day:
                del pending[c]
                continue
            if open_pos(c, pe, bar, date):
                n_new += 1
            del pending[c]

        # 3) 盘中：硬止损
        for c, pos in list(positions.items()):
            bar = bars.get(c)
            if bar is None:
                continue
            if pos["dir"] == 1 and bar.l <= pos["stop"]:
                close_pos(c, pos, min(bar.o, pos["stop"]), "stop", date)
            elif pos["dir"] == -1 and bar.h >= pos["stop"]:
                close_pos(c, pos, max(bar.o, pos["stop"]), "stop", date)

        # 4) 收盘：移动止损、通道离场、时间止损
        for c, pos in list(positions.items()):
            bar = bars.get(c)
            if bar is None:
                continue
            pos["bars"] += 1
            pos["ext"] = max(pos["ext"], bar.c) if pos["dir"] == 1 else min(pos["ext"], bar.c)
            if cfg.trail_n > 0:
                if pos["dir"] == 1:
                    pos["stop"] = max(pos["stop"], pos["ext"] - cfg.trail_n * pos["N"])
                else:
                    pos["stop"] = min(pos["stop"], pos["ext"] + cfg.trail_n * pos["N"])
            if pos["dir"] == 1 and bar.c < bar.xl:
                pos["exit_pending"] = True
            elif pos["dir"] == -1 and bar.c > bar.xh:
                pos["exit_pending"] = True
            if cfg.time_stop and pos["bars"] >= cfg.time_stop:
                r_now = (bar.c - pos["entry"]) * pos["dir"] / pos["stop_dist"]
                if r_now < 0.5:
                    pos["exit_pending"] = True

        # 5) 收盘：新信号，次日开盘执行
        for c in data:
            if c in positions or c in pending or c not in bars:
                continue
            j = idx[c][date]
            bar = bars[c]
            sig = 1 if bar.c > bar.hi else (-1 if bar.c < bar.lo else 0)
            if sig and (cfg.adx_min <= 0 or (pd.notna(bar.adx) and bar.adx >= cfg.adx_min)):
                pending[c] = dict(
                    exec_i=j + 1, dir=sig, sig_close=bar.c, atr=bar.atr,
                    channel=bar.hi if sig == 1 else bar.lo, risk=weights[c],
                )

        # 6) 收盘盯市
        unreal = 0.0
        for c, pos in positions.items():
            if date in idx[c]:
                px = data[c].iloc[idx[c][date]].c
                unreal += (px - pos["entry"]) * pos["dir"] * pos["mult"] * pos["lots"]
        equity = cfg.capital + realized + unreal
        eq_rows.append((date, equity, len(positions), realized))

    # 收尾：按最后收盘平掉未平仓，保证交易统计完整
    for c, pos in list(positions.items()):
        last = data[c].iloc[-1]
        close_pos(c, pos, last.c, "eod", last.date)

    eq = pd.DataFrame(eq_rows, columns=["date", "equity", "npos", "realized"]).set_index("date")
    tr = pd.DataFrame(trades)
    if len(tr):
        tr = tr.sort_values("entry_date").reset_index(drop=True)

    total_ret = eq.equity.iloc[-1] / cfg.capital - 1
    years = max((eq.index[-1] - eq.index[0]).days / 365.25, 1)
    ann = (1 + total_ret) ** (1 / years) - 1
    dd = (eq.equity / eq.equity.cummax() - 1).min()
    daily_ret = eq.equity.pct_change().dropna()
    sharpe = daily_ret.mean() / daily_ret.std() * np.sqrt(252) if daily_ret.std() > 0 else np.nan
    if len(tr):
        wins, losses = tr[tr.r > 0], tr[tr.r <= 0]
        stats = dict(
            trades=len(tr), winrate=round((tr.r > 0).mean() * 100, 1),
            avg_r=round(tr.r.mean(), 3), avg_win=round(wins.r.mean(), 2) if len(wins) else 0,
            avg_loss=round(losses.r.mean(), 2) if len(losses) else 0,
            pf=round(wins.pnl.sum() / abs(losses.pnl.sum()), 2) if len(losses) and losses.pnl.sum() != 0 else np.nan,
            max_win=round(tr.r.max(), 2), max_loss=round(tr.r.min(), 2),
            avg_bars=round(tr.bars.mean(), 1),
            per_product=tr.groupby("code").agg(n=("r", "size"), avg_r=("r", "mean"),
                                               pnl=("pnl", "sum")).round(2).to_dict("index"),
        )
    else:
        stats = dict(trades=0)
    summary = dict(
        capital=cfg.capital, f=cfg.f, years=round(years, 2),
        total_return_pct=round(total_ret * 100, 2), annual_pct=round(ann * 100, 2),
        max_dd_pct=round(dd * 100, 2), sharpe=round(sharpe, 2) if pd.notna(sharpe) else None,
        calmar=round(ann / abs(dd), 2) if dd < 0 else None,
        avg_positions=round(eq.npos.mean(), 2), **stats,
    )
    return summary, tr, eq


VARIANTS = {
    "base": {},
    "trail_3": dict(trail_n=3.0),
    "no_time_stop": dict(time_stop=0),
    "no_gap_skip": dict(gap_skip=99),
    "stop_2.0": dict(stop_n=2.0),
    "stop_3.0": dict(stop_n=3.0),
    "slip_2": dict(slip=2),
    "trail_3_no_time": dict(trail_n=3.0, time_stop=0),
}


def main():
    results = {}
    all_trades = {}
    all_eq = {}
    universes = {
        "core": CORE,
        "corrected": {**CORE, **SATELLITE},
        "weak_added": {**CORE, **SATELLITE, **WEAK},
    }
    for uname, w in universes.items():
        s, tr, eq = run(w, Config())
        results[f"{uname}|base"] = s
        all_trades[uname] = tr
        all_eq[uname] = eq
        print(f"\n[{uname}] {s}")

    s3, tr3, eq3 = run({**CORE, **SATELLITE}, Config(capital=3_000_000))
    results["corrected|3m"] = s3
    all_trades["corrected_3m"] = tr3
    all_eq["corrected_3m"] = eq3
    print(f"\n[corrected|3m] {s3}")

    for vname, ov in VARIANTS.items():
        s, _, _ = run({**CORE, **SATELLITE}, Config(**ov))
        results[f"corrected|{vname}"] = s
        print(f"[corrected|{vname}] ann={s['annual_pct']}% dd={s['max_dd_pct']}% "
              f"sharpe={s['sharpe']} trades={s.get('trades')} pf={s.get('pf')}")

    json.dump(results, open(os.path.join(OUT, "summary.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    for k in ["corrected", "core", "weak_added", "corrected_3m"]:
        if k in all_trades:
            all_trades[k].to_csv(os.path.join(OUT, f"trades_{k}.csv"), index=False, encoding="utf-8-sig")
            all_eq[k].to_csv(os.path.join(OUT, f"equity_{k}.csv"), encoding="utf-8-sig")

    # 简要 Markdown
    lines = ["# 趋势策略 v1 回测结果", "", "| 场景 | 年化% | 最大回撤% | Sharpe | Calmar | 交易数 | 胜率% | 平均R | PF |",
             "|---|---|---|---|---|---|---|---|---|"]
    for k, s in results.items():
        lines.append(f"| {k} | {s['annual_pct']} | {s['max_dd_pct']} | {s['sharpe']} | "
                     f"{s['calmar']} | {s.get('trades', 0)} | {s.get('winrate', '-')} | "
                     f"{s.get('avg_r', '-')} | {s.get('pf', '-')} |")
    open(os.path.join(OUT, "report.md"), "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print("\nsaved to", OUT)


if __name__ == "__main__":
    main()
