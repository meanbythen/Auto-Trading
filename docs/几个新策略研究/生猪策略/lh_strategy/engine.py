"""
日线唐奇安通道突破 + ATR归一仓位 —— 可复用回测引擎
用途：为生猪(LH)设计策略，并用同一套规则做参数平台/滚动样本外/栖息地复核。
口径纪律：
  - 信号用收盘价，成交用【次日开盘价】（防未来函数）
  - 期货盯市/保证金基数用结算价 settle；本引擎盈亏按成交价与结算价分开记账
  - 每跳价值 = 乘数 * 最小变动价位
"""
import os
import re
import json
import requests
import pandas as pd
import numpy as np

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
os.makedirs(DATA, exist_ok=True)

# 合约规格：乘数(吨/单位), tick, 每跳价值, 基线保证金率, 基线手续费率(双边各一次), 日成交量参考(手)
SPEC = {
    "LH": {"mult":16, "tick":5.0,  "margin":0.08, "fee":0.0002, "name":"生猪"},
    "JD": {"mult":10, "tick":1.0,  "margin":0.07, "fee":0.00015,"name":"鸡蛋"},
    "C":  {"mult":10, "tick":1.0,  "margin":0.06, "fee":0.00012,"name":"玉米"},
    "M":  {"mult":10, "tick":1.0,  "margin":0.07, "fee":0.00015,"name":"豆粕"},
    "FU": {"mult":10, "tick":1.0,  "margin":0.10, "fee":0.0002, "name":"燃油"},
    "LU": {"mult":10, "tick":1.0,  "margin":0.10, "fee":0.0002, "name":"低硫燃油"},
    "BU": {"mult":10, "tick":1.0,  "margin":0.09, "fee":0.0002, "name":"沥青"},
}
S = requests.Session(); S.trust_env = False
UA = {"User-Agent":"Mozilla/5.0","Referer":"https://finance.sina.com.cn"}

def _jsonp(t):
    m = re.search(r"\((\[.*\])\)\s*;?\s*$", t.strip(), re.S)
    return json.loads(m.group(1)) if m else []

def fetch_daily(sym, use_cache=True):
    """sym 如 'LH0' 主力连续。落 CSV 缓存。"""
    prefix = re.match(r"[A-Za-z]+", sym).group(0).upper()
    cache = os.path.join(DATA, f"{sym}.csv")
    if use_cache and os.path.exists(cache):
        df = pd.read_csv(cache)
        if len(df) > 0:
            df["date"] = pd.to_datetime(df["date"])
            return df
    url = ("https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_t=/"
           f"InnerFuturesNewService.getDailyKLine?symbol={sym}")
    rows = _jsonp(S.get(url, headers=UA, timeout=15).content.decode("utf-8","ignore"))
    df = pd.DataFrame([{
        "date": r["d"], "o":float(r["o"]), "h":float(r["h"]), "l":float(r["l"]),
        "c":float(r["c"]), "v":float(r.get("v") or 0), "oi":float(r.get("p") or 0),
        "s":float(r.get("s") or 0),
    } for r in rows])
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values("date").reset_index(drop=True)
    df.to_csv(cache, index=False)
    return df

def prep(df):
    """计算指标（纯前视安全）。"""
    df = df.copy().reset_index(drop=True)
    df["tr"] = np.maximum.reduce([
        df["h"]-df["l"],
        (df["h"]-df["c"].shift(1)).abs(),
        (df["l"]-df["c"].shift(1)).abs(),
    ])
    df["tr"] = df["tr"].fillna(df["h"]-df["l"])
    return df

def run_backtest(df, spec, *, N=40, ATRN=20, K=2.5, mode="atr",
                 fee=None, slip_ticks=1.0, init_equity=1_000_000,
                 risk_pct=0.01, max_margin_pct=0.30, start=None, end=None,
                 allow_short=True, cooldown=0, min_lots=1.0):
    """
    日线唐奇安突破。信号 t 日收盘产生，t+1 开盘成交。
    mode: 'atr'  吊灯止损(HH/K*ATR)，收盘不创新高即离场的近似
          'channel' 收盘跌破 N日低(多)/涨破 N日高(空) 离场
          'both' 先触发者
    返回 dict(trades, equity_curve, stats)
    """
    sp = SPEC[spec] if isinstance(spec, str) else spec
    fee = sp["fee"] if fee is None else fee
    mult, tick, tv = sp["mult"], sp["tick"], sp["mult"]*sp["tick"]
    d = prep(df)
    if start: d = d[d["date"]>=pd.Timestamp(start)]
    if end:   d = d[d["date"]<=pd.Timestamp(end)]
    d = d.reset_index(drop=True)
    n = len(d)
    if n < N+ATRN+5:
        return {"trades":[], "equity":[], "stats":{}, "note":"样本不足"}
    hi = d["h"].values; lo = d["l"].values; op = d["o"].values
    cl = d["c"].values; se = d["s"].values; dt = d["date"].values

    # 唐奇安上下轨：过去N根（不含当根）的极值
    upper = np.full(n, np.nan); lower = np.full(n, np.nan)
    for i in range(N, n):
        upper[i] = hi[i-N:i].max()
        lower[i] = lo[i-N:i].min()
    # ATR(ATR N) 简单滚动均值
    atr = pd.Series(d["tr"]).rolling(ATRN).mean().shift(1).values  # 用截至昨日的ATR，杜绝当根未来

    equity = init_equity
    pos = 0            # 1 多 / -1 空 / 0 空仓
    entry_px = 0.0; entry_i = -1; lots = 0; stop = 0.0
    entry_atr = 0.0; entry_equity = equity
    trades = []; eq_curve = []
    last_exit_i = -99

    def close_trade(i, px, reason):
        nonlocal equity, pos, entry_px, lots, stop
        if pos == 0: return
        gross = (px - entry_px) * pos * mult * lots
        # 成本：手续费双边 + 滑点
        fee_cost = (entry_px + px) * mult * lots * fee
        slip_cost = slip_ticks * tv * lots * 2
        net = gross - fee_cost - slip_cost
        equity += net
        # MFE/MAE 用持仓期(不含入场根)高低
        if i > entry_i:
            fav = (hi[entry_i+1:i+1].max() - entry_px) * pos if pos>0 else (entry_px - lo[entry_i+1:i+1].min())
            adv = (lo[entry_i+1:i+1].min() - entry_px) * pos if pos>0 else (entry_px - hi[entry_i+1:i+1].max())
        else:
            fav = adv = 0.0
        trades.append({
            "side": "long" if pos>0 else "short",
            "entry_date": str(dt[entry_i])[:10], "exit_date": str(dt[i])[:10],
            "entry_px": round(entry_px,2), "exit_px": round(px,2),
            "lots": round(lots,3), "bars": i-entry_i,
            "gross": round(gross,2), "fee": round(fee_cost,2), "slip": round(slip_cost,2),
            "net": round(net,2),
            "ticks_per_lot": round(net/(max(lots,1e-9)*tv),3),
            "mfe_ticks": round(fav/tick,2), "mae_ticks": round(-adv/tick,2),
            "entry_atr": round(entry_atr,2), "reason": reason,
            "equity_after": round(equity,2),
        })
        pos = 0; lots = 0

    for i in range(1, n):
        # ---- 先更新持仓极值/止损，再判出场 ----
        if pos != 0 and i > entry_i:
            a = atr[i] if not np.isnan(atr[i]) else entry_atr
            if pos > 0:
                if mode in ("atr","both"):
                    cand = hi[entry_i+1:i+1].max() - K*a
                    stop = max(stop, cand)
                # 止损触发：开盘跳空用开盘价，否则用止损价
                if lo[i] <= stop:
                    px = min(op[i], stop) if op[i] <= stop else stop
                    close_trade(i, px, "atr_stop"); last_exit_i = i
                    continue
                sig_exit = cl[i] < lower[i] if mode in ("channel","both") else False
            else:
                if mode in ("atr","both"):
                    cand = lo[entry_i+1:i+1].min() + K*a
                    stop = min(stop, cand)
                if hi[i] >= stop:
                    px = max(op[i], stop) if op[i] >= stop else stop
                    close_trade(i, px, "atr_stop"); last_exit_i = i
                    continue
                sig_exit = cl[i] > upper[i] if mode in ("channel","both") else False
            if sig_exit:
                close_trade(i, op[i], "channel")
                last_exit_i = i
                continue
        # ---- 再判入场：t日收盘出信号 → t+1开盘成交（本循环在 i 用 op[i] 成交，信号来自 i-1）----
        if pos == 0 and i-1 >= N:
            a = atr[i-1]
            sig = 0
            if not np.isnan(upper[i-1]) and cl[i-1] > upper[i-1]: sig = 1
            elif not np.isnan(lower[i-1]) and cl[i-1] < lower[i-1]: sig = -1
            if allow_short is False and sig < 0: sig = 0
            if sig != 0 and (i - last_exit_i) > cooldown and a and not np.isnan(a) and a > 0:
                px = op[i]
                stop_dist = K*a
                # ATR归一仓位：风险预算 / 每手止损金额
                lots_risk = equity*risk_pct / (stop_dist*mult)
                # 保证金上限约束
                lots_margin = equity*max_margin_pct / (px*mult*sp["margin"])
                lots = min(lots_risk, lots_margin)
                if lots >= min_lots:
                    pos = sig; entry_px = px; entry_i = i; entry_atr = a
                    entry_equity = equity
                    stop = px - stop_dist if sig>0 else px + stop_dist
        eq_curve.append({"date":str(dt[i])[:10], "equity":round(equity,2), "pos":pos})

    # 收尾：末根按结算价平
    if pos != 0:
        close_trade(n-1, se[n-1], "eod_settle")

    # ---- 统计 ----
    st = {}
    if trades:
        nets = np.array([t["net"] for t in trades])
        wins = nets[nets>0]; losses = nets[nets<0]
        eqs = np.array([e["equity"] for e in eq_curve], dtype=float)
        peak = np.maximum.accumulate(eqs)
        dd = (eqs-peak)/peak
        st = {
            "n": len(trades),
            "net": round(float(nets.sum()),2),
            "pf": round(float(wins.sum()/abs(losses.sum())) if losses.sum()!=0 else float('inf'),3),
            "winrate": round(len(wins)/len(trades),3),
            "avg_ticks": round(float(np.mean([t["ticks_per_lot"] for t in trades])),3),
            "median_ticks": round(float(np.median([t["ticks_per_lot"] for t in trades])),3),
            "max_dd": round(float(dd.min()),4),
            "max_dd_amt": round(float((eqs-peak).min()),2),
            "final_eq": round(float(equity),2),
            "ret": round(float(equity/init_equity-1),4),
            "avg_bars": round(float(np.mean([t["bars"] for t in trades])),1),
            "mfe_le0_pct": round(float(np.mean([t["mfe_ticks"]<=0 for t in trades])),3),
            "cost_total": round(sum(t["fee"]+t["slip"] for t in trades),2),
        }
    return {"trades":trades, "equity":eq_curve, "stats":st,
            "params":dict(N=N,ATRN=ATRN,K=K,mode=mode,fee=fee,slip_ticks=slip_ticks,
                          risk_pct=risk_pct,max_margin_pct=max_margin_pct)}

def summarize(stats):
    if not stats: return "样本不足"
    return (f"笔数{stats.get('n',0)} PF={stats.get('pf')} 胜率={stats.get('winrate')} "
            f"均跳/笔={stats.get('avg_ticks')} 最大回撤={stats.get('max_dd')} 净={stats.get('net')}")

if __name__ == "__main__":
    df = fetch_daily("LH0")
    spec = "LH"
    r = run_backtest(df, spec, N=40, K=2.5, mode="atr")
    print("LH0", len(df), "根")
    print(summarize(r["stats"]))
