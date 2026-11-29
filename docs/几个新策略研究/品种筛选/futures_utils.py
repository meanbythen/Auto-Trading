# -*- coding: utf-8 -*-
"""
国内期货趋势研究公共函数库
==========================
数据获取 / 换月复权 / ATR / 唐奇安回测 / 结构指标

口径：
1. 数据：新浪主力连续日线（2014 至今），已做换月比例复权（持仓量突变 + 跳空 > 0.5ATR 判定）；
2. VR(q)：Lo-MacKinlay 方差比，Var(q 日收益) / (q * Var(1 日收益))，>1 趋势延续，<1 均值回归；
3. ER：|P_t - P_t-20| / sum(|dP|)，路径效率；
4. 影线/跳空/反转 K 线频率：刻画止损可放性与隔夜穿透风险；
5. 策略实测：唐奇安 20/10 + 2N 止损，5 组参数稳健性检验。
"""
import os
import warnings
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

DATA_DIR = "data"
START = "20140101"
END = "20261128"
PARAMS = [(10, 5), (20, 10), (40, 20), (55, 20), (60, 30)]
EXCLUDE_FIN = {"IF0", "TF0", "IH0", "IC0", "TS0", "IM0"}


# ----------------------------------------------------------------------
def fetch_all(symbols):
    import akshare as ak
    os.makedirs(DATA_DIR, exist_ok=True)

    def get(sym):
        path = os.path.join(DATA_DIR, f"{sym}.csv")
        if os.path.exists(path) and os.path.getsize(path) > 10000:
            return sym, "cache"
        try:
            df = ak.futures_main_sina(symbol=sym, start_date=START, end_date=END)
            if df is not None and len(df) > 300:
                df.to_csv(path, index=False)
                return sym, len(df)
        except Exception as e:  # noqa
            return sym, f"FAIL {e}"
        return sym, "FAIL"

    with ThreadPoolExecutor(max_workers=6) as ex:
        for r in ex.map(get, symbols):
            print(r)


def get_info():
    """合约乘数、最小变动、每手手续费（用 9qihuo 的合约信息表）"""
    import akshare as ak
    fee = ak.futures_fee_9qihuo(symbol="所有")
    fee["base"] = fee["合约代码"].str.extract(r"([a-zA-Z]+)")[0].str.upper()
    # 优先取标注"主力"的合约，其次取该品种最后一条
    m = fee[fee["备注"].astype(str).str.contains("主力")]
    fee = m if len(m) > 50 else fee
    fee = fee.groupby("base").tail(1)
    info = {}
    for _, r in fee.iterrows():
        px, mr, mp, tickv = float(r["现价"]), float(r["保证金-买开"]), float(r["保证金-每手"]), float(r["每跳毛利"])
        if px <= 0 or mr <= 0 or tickv <= 0:
            continue
        mult = mp / (px * mr / 100.0)
        if mult <= 0:
            continue
        fee_lot = r["手续费"]
        try:
            fee_lot = float(str(fee_lot).replace(",", ""))
        except Exception:
            fee_lot = 1.0
        info[r["base"]] = dict(mult=round(mult, 3), tick=tickv / mult,
                               fee_per_lot=fee_lot, margin=mp)
    return info


# ----------------------------------------------------------------------
def load(code):
    d = pd.read_csv(os.path.join(DATA_DIR, f"{code}.csv"))
    d = d.rename(columns={"日期": "date", "开盘价": "o", "最高价": "h", "最低价": "l",
                          "收盘价": "c", "成交量": "v", "持仓量": "oi"})
    d["date"] = pd.to_datetime(d["date"])
    d = d[["date", "o", "h", "l", "c", "v", "oi"]].dropna().astype({"o": float, "h": float, "l": float, "c": float})
    d = d[(d.o > 0) & (d.h > 0) & (d.l > 0) & (d.c > 0)]
    d["h"] = d[["o", "h", "c"]].max(axis=1)
    d["l"] = d[["o", "l", "c"]].min(axis=1)
    return d.drop_duplicates("date").sort_values("date").reset_index(drop=True)


def atr(d, n=20):
    pc = d.c.shift(1)
    tr = pd.concat([d.h - d.l, (d.h - pc).abs(), (d.l - pc).abs()], axis=1).max(axis=1)
    return tr.rolling(n, min_periods=n).mean()


def roll_adjust(d, atr_n=20):
    """主力换月比例复权：持仓量突变 + 跳空 > 0.5ATR 判定为换月，回溯等比调整"""
    a = atr(d, atr_n)
    gap = d.o - d.c.shift(1)
    oir = d.oi / d.oi.shift(1)
    flags = (gap.abs() > 0.5 * a) & ((oir < 0.85) | (oir > 1.3))
    n = 0
    for i in np.where(flags.fillna(False))[0]:
        if i < 1:
            continue
        f = d.c.iloc[i - 1] / d.o.iloc[i]
        if 0.85 < f < 1.18:
            d.loc[: i - 1, ["o", "h", "l", "c"]] = d.loc[: i - 1, ["o", "h", "l", "c"]] * f
            n += 1
    return d, n


# ----------------------------------------------------------------------
def backtest(d, info, entry_n=20, exit_n=10, stop_n=2.0):
    """统一规则：唐奇安突破入场（次日开盘成交）+ 反向通道离场 + stop_n 倍 ATR 硬止损"""
    a = atr(d, 20).values
    hi = d.h.rolling(entry_n).max().shift(1).values
    lo = d.l.rolling(entry_n).min().shift(1).values
    xhi = d.h.rolling(exit_n).max().shift(1).values
    xlo = d.l.rolling(exit_n).min().shift(1).values
    O, H, L, C = d.o.values, d.h.values, d.l.values, d.c.values
    dt = d.date.values

    pos, entry, stop, R, ei = 0, 0.0, 0.0, 1.0, 0
    trades = []
    for i in range(max(60, entry_n + 5), len(d) - 1):
        if pos == 0:
            sig = 1 if C[i] > hi[i] else (-1 if C[i] < lo[i] else 0)
            if sig:
                pos, entry = sig, O[i + 1]
                R = max(a[i], 1e-9)
                stop = entry - sig * stop_n * R
                ei = i + 1
        else:
            ex, px = False, None
            if pos == 1 and L[i] <= stop:
                ex, px = True, min(O[i], stop)
            elif pos == -1 and H[i] >= stop:
                ex, px = True, max(O[i], stop)
            elif pos == 1 and C[i] < xlo[i]:
                ex, px = True, O[i + 1]
            elif pos == -1 and C[i] > xhi[i]:
                ex, px = True, O[i + 1]
            if ex:
                trades.append(dict(t=pd.Timestamp(dt[ei]), dir=pos, entry=entry, exit=px, R=R,
                                   hold=(i + 1) - ei))
                pos = 0
    if not trades:
        return None

    t = pd.DataFrame(trades)
    cost_pt = (2 * info["fee_per_lot"] / info["mult"]) + 2 * info["tick"]   # 双边手续费 + 1 跳滑点
    t["r"] = ((t.exit - t.entry) * t.dir - cost_pt) / t.R
    yrs = (pd.to_datetime(dt[-1]) - pd.to_datetime(dt[0])).days / 365.25
    eq = t.r.cumsum()
    dd = (eq - eq.cummax()).min()
    wins, loss = t.r[t.r > 0], t.r[t.r <= 0]
    return dict(trades=len(t), R_yr=t.r.sum() / yrs, maxDD=dd,
                calmar=(t.r.sum() / yrs) / abs(dd) if dd < 0 else np.nan,
                winrate=(t.r > 0).mean() * 100, avgR=t.r.mean(),
                avg_win=wins.mean() if len(wins) else 0, avg_loss=loss.mean() if len(loss) else 0,
                pf=wins.sum() / abs(loss.sum()) if loss.sum() != 0 else np.nan,
                hold=t.hold.mean(), tbl=t)



# ----------------------------------------------------------------------
def structure(d, info, years=5):
    """近 N 年的结构指标：趋势延续性 / 影线 / 跳空 / 反转 K 线 / 波动 / 流动性"""
    end = d.date.max()
    mask = d.date >= end - pd.Timedelta(days=365 * years + 30)
    s = d[mask].reset_index(drop=True)
    sa = atr(d, 20)[mask].reset_index(drop=True)
    lr = np.log(s.c).diff().dropna()

    def vr(q):
        rq = np.log(s.c).diff(q).dropna()
        return rq.var() / (q * lr.var())

    rng = s.h - s.l
    up = s.h - s[["o", "c"]].max(axis=1)
    dn = s[["o", "c"]].min(axis=1) - s.l
    per_yr = 250 / len(s)
    return dict(
        VR5=vr(5), VR20=vr(20), VR60=vr(60),
        ER20=(s.c.diff(20).abs() / s.c.diff().abs().rolling(20).sum()).median(),
        cross20_per_yr=((s.c - s.c.rolling(20).mean()).apply(np.sign).diff().abs() > 0).sum() * per_yr,
        shadow_per_yr=((rng > 0.6 * sa) & (np.maximum(up, dn) / rng.replace(0, np.nan) > 0.6)).sum() * per_yr,
        gap_per_yr=((s.o - s.c.shift(1)).abs() > 0.4 * sa).sum() * per_yr,
        revbar_per_yr=((rng > 1.0 * sa) & ((s.c - s.o).abs() / rng.replace(0, np.nan) < 0.35)).sum() * per_yr,
        extreme_per_yr=((lr.abs() > 0.05).sum()) * per_yr,
        ATRpct=(sa / s.c).median() * 100,
        skew=lr.skew(),
        amt_yi=(s.v * s.c * info["mult"]).median() / 1e8,
        price=s.c.iloc[-1],
    )


def zscore(x, invert=False):
    """稳健标准化：以中位数与四分位距为尺度，避免极端值主导"""
    x = pd.to_numeric(x, errors="coerce")
    z = (x - x.median()) / (x.quantile(.75) - x.quantile(.25) + 1e-9)
    return -z if invert else z
