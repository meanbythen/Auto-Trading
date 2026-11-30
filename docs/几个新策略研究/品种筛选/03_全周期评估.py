# -*- coding: utf-8 -*-
"""
全品种趋势可交易性重评估（日线 + 15 分钟复核）
================================================
- 数据：新浪主力连续日线 2014-01 ~ 2026-11，换月比例复权
- 规则：唐奇安 20/10 突破 + 2N 硬止损，5 组参数稳健性 + 三段滚动样本外
- 多周期：本地 market.sqlite 15 分钟数据，按持仓量拼主力连续，同一套规则、仅 ATR 归一、不重新调参
输出：eval_daily.csv / eval_intraday.csv / full_eval.json
"""
import json
import os
import re
import sqlite3
import warnings
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
DB = r"d:\Auto-Trading\data\klines\market.sqlite"
INFO_JSON = os.path.join(HERE, "info_cache.json")
START, END = "20140101", "20261128"
PARAMS = [(10, 5), (20, 10), (40, 20), (55, 20), (60, 30)]
SEGMENTS = [("2014-01-01", "2018-12-31"), ("2019-01-01", "2022-12-31"), ("2023-01-01", "2026-12-31")]
EXCLUDE_FIN = {"IF", "TF", "IH", "IC", "TS", "IM", "T", "TL"}

TARGETS = [
    ("HC", "热轧卷板"), ("PX", "对二甲苯"), ("AU", "黄金"), ("CF", "棉花"), ("EB", "苯乙烯"), ("BC", "国际铜"),
    ("SA", "纯碱"), ("PK", "花生"), ("CU", "铜"), ("TA", "PTA"), ("LC", "碳酸锂"), ("EC", "集运指数(欧线)"),
    ("LH", "生猪"), ("JM", "焦煤"), ("RB", "螺纹钢"), ("BR", "丁二烯橡胶"), ("J", "焦炭"), ("AO", "氧化铝"),
    ("SP", "纸浆"), ("PG", "液化石油气"), ("V", "PVC"), ("PP", "聚丙烯"), ("P", "棕榈油"), ("C", "玉米"),
    ("M", "豆粕"), ("SI", "工业硅"), ("SN", "锡"), ("AG", "白银"), ("AL", "铝"), ("A", "豆一"), ("Y", "豆油"),
    ("LU", "低硫燃料油"), ("NI", "镍"), ("FB", "纤维板"), ("SS", "不锈钢"), ("CJ", "红枣"), ("L", "塑料"),
    ("SC", "原油"), ("FG", "玻璃"), ("RU", "橡胶"), ("ZN", "锌"), ("SR", "白糖"), ("BU", "沥青"), ("SM", "锰硅"),
    ("OI", "菜油"), ("EG", "乙二醇"), ("I", "铁矿石"), ("PF", "短纤"), ("B", "豆二"), ("RM", "菜粕"),
    ("CY", "棉纱"), ("AP", "苹果"), ("JD", "鸡蛋"), ("SF", "硅铁"), ("MA", "甲醇"), ("CS", "淀粉"), ("PB", "铅"),
    ("UR", "尿素"), ("NR", "20号胶"), ("RR", "粳米"), ("SH", "烧碱"), ("RS", "菜籽"), ("FU", "燃料油"),
    ("PR", "瓶片"), ("BZ", "纯苯"), ("PS", "多晶硅"), ("LG", "原木"), ("PL", "丙烯"), ("PT", "铂"),
    ("PD", "钯"), ("AD", "铸造铝合金"), ("OP", "胶版印刷纸"), ("ZC", "动力煤"),
]


# ---------------------------------------------------------------- 数据
def fetch_daily(code, retries=4):
    import akshare as ak
    os.makedirs(DATA_DIR, exist_ok=True)
    path = os.path.join(DATA_DIR, f"{code}0.csv")
    if os.path.exists(path) and os.path.getsize(path) > 20000:
        return code, "cache"
    last = ""
    for _ in range(retries):
        try:
            df = ak.futures_main_sina(symbol=f"{code}0", start_date=START, end_date=END)
            if df is not None and len(df) > 200:
                df.to_csv(path, index=False)
                return code, len(df)
        except Exception as e:  # noqa
            last = repr(e)[:120]
    return code, f"FAIL {last}"


def load_daily(code):
    path = os.path.join(DATA_DIR, f"{code}0.csv")
    if not os.path.exists(path):
        return None
    d = pd.read_csv(path)
    cols = {"日期": "date", "开盘价": "o", "最高价": "h", "最低价": "l",
            "收盘价": "c", "成交量": "v", "持仓量": "oi"}
    if not set(cols).issubset(d.columns):
        return None
    d = d.rename(columns=cols)
    d["date"] = pd.to_datetime(d["date"], errors="coerce")
    d = d[["date", "o", "h", "l", "c", "v", "oi"]].dropna()
    for k in "ohlc":
        d[k] = pd.to_numeric(d[k], errors="coerce")
    d = d[(d.o > 0) & (d.h > 0) & (d.l > 0) & (d.c > 0)]
    d["h"] = d[["o", "h", "c"]].max(axis=1)
    d["l"] = d[["o", "l", "c"]].min(axis=1)
    return d.drop_duplicates("date").sort_values("date").reset_index(drop=True)


def atr(d, n=20):
    pc = d.c.shift(1)
    tr = pd.concat([d.h - d.l, (d.h - pc).abs(), (d.l - pc).abs()], axis=1).max(axis=1)
    return tr.rolling(n, min_periods=n).mean()


def roll_adjust(d, atr_n=20):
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


# ---------------------------------------------------------------- 指标
def structure(d, info, years=5):
    end = d.date.max()
    mask = d.date >= end - pd.Timedelta(days=365 * years + 30)
    s = d[mask].reset_index(drop=True)
    if len(s) < 120:
        return None
    sa = atr(d, 20)[mask].reset_index(drop=True)
    lr = np.log(s.c).diff().dropna()

    def vr(q):
        rq = np.log(s.c).diff(q).dropna()
        return rq.var() / (q * lr.var())

    rng = s.h - s.l
    up = s.h - s[["o", "c"]].max(axis=1)
    dn = s[["o", "c"]].min(axis=1) - s.l
    per_yr = 250 / len(s)

    # ADX14
    hh, ll, cc = s.h, s.l, s.c
    up_m = hh.diff()
    dn_m = -ll.diff()
    plus = np.where((up_m > dn_m) & (up_m > 0), up_m, 0.0)
    minus = np.where((dn_m > up_m) & (dn_m > 0), dn_m, 0.0)
    tr = pd.concat([hh - ll, (hh - cc.shift()).abs(), (ll - cc.shift()).abs()], axis=1).max(axis=1)
    atr14 = tr.ewm(alpha=1 / 14, adjust=False).mean()
    pdi = pd.Series(plus).ewm(alpha=1 / 14, adjust=False).mean() / atr14 * 100
    mdi = pd.Series(minus).ewm(alpha=1 / 14, adjust=False).mean() / atr14 * 100
    dx = (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan) * 100
    adx = dx.ewm(alpha=1 / 14, adjust=False).mean()

    return dict(
        VR5=vr(5), VR20=vr(20), VR60=vr(60),
        ER20=(s.c.diff(20).abs() / s.c.diff().abs().rolling(20).sum()).median(),
        cross20_per_yr=((s.c - s.c.rolling(20).mean()).apply(np.sign).diff().abs() > 0).sum() * per_yr,
        shadow_per_yr=((rng > 0.6 * sa) & (np.maximum(up, dn) / rng.replace(0, np.nan) > 0.6)).sum() * per_yr,
        gap_per_yr=((s.o - s.c.shift(1)).abs() > 0.4 * sa).sum() * per_yr,
        revbar_per_yr=((rng > 1.0 * sa) & ((s.c - s.o).abs() / rng.replace(0, np.nan) < 0.35)).sum() * per_yr,
        extreme_per_yr=((lr.abs() > 0.05).sum()) * per_yr,
        ATRpct=(sa / s.c).median() * 100,
        ADX14=adx.median(),
        skew=lr.skew(), kurt=lr.kurt(),
        amt_yi=(s.v * s.c * info["mult"]).median() / 1e8,
        price=s.c.iloc[-1],
    )


def backtest(d, info, entry_n=20, exit_n=10, stop_n=2.0, start=None):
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
    fee = info.get("fee_per_lot") or 1.0
    tick = info.get("tick") or 0.0
    cost_pt = 2 * fee / info["mult"] + 2 * tick
    t["r"] = ((t.exit - t.entry) * t.dir - cost_pt) / t.R
    if start:
        t = t[t.t >= pd.Timestamp(start)]
        if len(t) < 5:
            return None
    yrs = max((t.t.max() - t.t.min()).days / 365.25, 0.5)
    eq = t.r.cumsum()
    dd = (eq - eq.cummax()).min()
    wins, loss = t.r[t.r > 0], t.r[t.r <= 0]
    return dict(trades=len(t), R_yr=t.r.sum() / yrs, maxDD=dd,
                calmar=(t.r.sum() / yrs) / abs(dd) if dd < 0 else np.nan,
                winrate=(t.r > 0).mean() * 100, avgR=t.r.mean(),
                avg_win=wins.mean() if len(wins) else 0, avg_loss=loss.mean() if len(loss) else 0,
                pf=wins.sum() / abs(loss.sum()) if loss.sum() != 0 else np.nan,
                hold=t.hold.mean(), tbl=t, cost_pt=cost_pt)


def zscore(x, invert=False):
    x = pd.to_numeric(x, errors="coerce")
    z = (x - x.median()) / (x.quantile(.75) - x.quantile(.25) + 1e-9)
    return -z if invert else z


def evaluate_daily():
    with open(INFO_JSON, encoding="utf-8") as f:
        infos = json.load(f)
    rows = []
    for code, name in TARGETS:
        info = infos.get(code)
        if not info or info.get("fee_per_lot") is None:
            continue
        d = load_daily(code)
        if d is None or len(d) < 200:
            continue
        d, _ = roll_adjust(d)
        bt = backtest(d, info)
        if bt is None:
            continue
        rs = []
        for e, x in PARAMS:
            r = backtest(d, info, entry_n=e, exit_n=x)
            rs.append(r["R_yr"] if r else np.nan)
        seg = []
        for s0, s1 in SEGMENTS:
            sub = d[(d.date >= s0) & (d.date <= s1)].reset_index(drop=True)
            r = backtest(sub, info) if len(sub) > 260 else None
            seg.append(r["R_yr"] if r else np.nan)
        st = structure(d, info)
        if st is None:
            continue
        st.update(dict(code=code, name=name, years=round(len(d) / 250, 1),
                       margin=info.get("margin_per_lot"), notional=st["price"] * info["mult"],
                       ATR_yuan=st["ATRpct"] / 100 * st["price"] * info["mult"],
                       R20=bt["R_yr"], calmar=bt["calmar"], winrate=bt["winrate"],
                       R_med=np.nanmedian(rs), R_pos=int(np.nansum(np.array(rs) > 0)),
                       R_std=np.nanstd(rs), avgR=bt["avgR"], pf=bt["pf"], hold=bt["hold"],
                       trades=bt["trades"], cost_R=bt["cost_pt"] / (st["ATRpct"] / 100 * st["price"]),
                       seg1=seg[0], seg2=seg[1], seg3=seg[2],
                       seg_pos=int(np.nansum(np.array(seg) > 0))))
        rows.append(st)
        print(f"{name:<10} R20={st['R20']:>6.2f} Rmed={st['R_med']:>6.2f} "
              f"pos={st['R_pos']} seg={st['seg_pos']}/3 VR20={st['VR20']:.2f}")
    res = pd.DataFrame(rows)
    weights = dict(R_med=.30, R_pos=.14, calmar=.14, VR20=.05, ER20=.04,
                   gap_per_yr=-.09, shadow_per_yr=-.08, revbar_per_yr=-.06, extreme_per_yr=-.07)
    sc = sum(zscore(res[k], invert=v < 0) * abs(v) for k, v in weights.items())
    res["score"] = (sc - sc.min()) / (sc.max() - sc.min()) * 95 + 5
    res["twoN"] = res["ATR_yuan"] * 2
    res["stop25"] = res["ATR_yuan"] * 2.5

    def tier(r):
        if (r.R_med >= 2.5 and r.R_pos >= 4 and r.extreme_per_yr <= 8
                and r.amt_yi >= 30 and r.years >= 3 and r.seg_pos >= 2):
            return "A 核心"
        if (r.R_pos >= 2 and r.R_med >= 0 and r.VR20 >= 0.75 and r.amt_yi >= 30
                and r.gap_per_yr <= 40 and r.years >= 3):
            return "B 条件"
        return "C 放弃"

    res["tier"] = res.apply(tier, axis=1)
    res = res.sort_values("score", ascending=False)
    res.to_csv(os.path.join(HERE, "eval_daily.csv"), index=False, encoding="utf-8-sig")
    return res


# ---------------------------------------------------------------- 15 分钟
def load_intraday(product, period="15"):
    con = sqlite3.connect(DB)
    q = """select symbol, ts, open, high, low, close, volume, oi from bars
           where period=? and upper(symbol) glob ? order by ts"""
    df = pd.read_sql(q, con, params=(period, product + "[0-9]*"))
    con.close()
    if df.empty:
        return None
    df["ts"] = pd.to_datetime(df["ts"])
    df = df.dropna(subset=["close"])
    df = df[df.close > 0]
    # 每个时点取持仓量最大的合约
    df = df.sort_values(["ts", "oi"]).groupby("ts", as_index=False).tail(1)
    df = df.sort_values("ts").reset_index(drop=True)
    # 换合约时按 前收/新开 比例回溯复权，保证跨合约价格连续
    syms = df["symbol"].values
    c = df["close"].values.copy()
    o = df["open"].values.copy()
    n = len(df)
    factors = np.ones(n)
    factor = 1.0
    for j in range(n - 1, -1, -1):
        factors[j] = factor
        if j > 0 and syms[j] != syms[j - 1] and o[j]:
            f = c[j - 1] / o[j]
            if 0.5 < f < 2.0:
                factor *= f
    for col in ["open", "high", "low", "close"]:
        df[col] = df[col].values * factors
    out = df.rename(columns={"ts": "date"})[["date", "open", "high", "low", "close", "volume", "oi"]]
    out = out.rename(columns={"open": "o", "high": "h", "low": "l", "close": "c", "volume": "v"})
    out["h"] = out[["o", "h", "c"]].max(axis=1)
    out["l"] = out[["o", "l", "c"]].min(axis=1)
    out = out.drop_duplicates("date").sort_values("date").reset_index(drop=True)
    return out


def evaluate_intraday():
    with open(INFO_JSON, encoding="utf-8") as f:
        infos = json.load(f)
    rows = []
    for period, minbars in [("15", 3000), ("5", 5000)]:
        for code, name in TARGETS:
            info = infos.get(code)
            if not info:
                continue
            d = load_intraday(code, period)
            if d is None or len(d) < minbars:
                continue
            d, nroll = roll_adjust(d)
            bt = backtest(d, info, entry_n=20, exit_n=10, stop_n=2.0)
            if bt is None:
                continue
            st = structure(d, info, years=2)
            if st is None:
                continue
            rs = [backtest(d, info, e, x) for e, x in PARAMS]
            rs = [r["R_yr"] if r else np.nan for r in rs]
            rows.append(dict(period=period, code=code, name=name, bars=len(d),
                             start=str(d.date.min())[:16], end=str(d.date.max())[:16],
                             R20=bt["R_yr"], R_med=np.nanmedian(rs),
                             R_pos=int(np.nansum(np.array(rs) > 0)),
                             winrate=bt["winrate"], avgR=bt["avgR"], pf=bt["pf"],
                             VR20=st["VR20"], shadow_per_yr=st["shadow_per_yr"],
                             gap_per_yr=st["gap_per_yr"], extreme_per_yr=st["extreme_per_yr"],
                             roll=nroll))
            print(f"{period}m {name:<8} bars={len(d):>6} R20={bt['R_yr']:>7.1f} "
                  f"med={np.nanmedian(rs):>7.1f}")
    res = pd.DataFrame(rows)
    if len(res):
        res.to_csv(os.path.join(HERE, "eval_intraday.csv"), index=False, encoding="utf-8-sig")
    return res


def main():
    codes = [c for c, _ in TARGETS]
    with ThreadPoolExecutor(max_workers=4) as ex:
        for r in ex.map(fetch_daily, codes):
            print(r)
    daily = evaluate_daily()
    intra = evaluate_intraday()
    out = dict(
        generated=pd.Timestamp.now().strftime("%Y-%m-%d %H:%M"),
        daily=daily.to_dict(orient="records"),
        intraday=intra.to_dict(orient="records") if len(intra) else [],
    )
    with open(os.path.join(HERE, "full_eval.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1, default=str)
    print("daily", daily.shape, "intraday", intra.shape)
    print(daily.tier.value_counts().to_dict())


if __name__ == "__main__":
    main()
