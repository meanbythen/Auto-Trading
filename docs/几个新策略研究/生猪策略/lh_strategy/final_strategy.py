"""
================================================================================
生猪期货（LH）最终交易策略 —— 锁定版
================================================================================
信号：日线唐奇安通道突破（N=15）
  · 今日收盘 > 前15日最高价 → 次日开盘做多
  · 今日收盘 < 前15日最低价 → 次日开盘做空
出场（先触发者生效）：
  · 初始 ATR 吊灯止损：入场价 ∓ K×ATR(20)，固定不移动
  · 通道反向：收盘跌破15日低(多)/涨破15日高(空) → 次日开盘平
仓位：ATR 归一，手数 = min(权益×risk_pct ÷ (K×ATR×乘数),
                              权益×max_margin_pct ÷ (价格×乘数×保证金率))
      lot_mode="integer" → 真整手（向下取整，不足1手拒单）—— 实盘用这个
      lot_mode="frac"    → 小数手（仅用于复现研究报告里的数字）
成本：滑点 1 跳/边 + 手续费双边（LH 基线万2）
退出闸：连亏4笔停手 / 滚动20笔PF<1暂停 / 回撤>6%当月停做

口径纪律：
  · 信号用收盘价，成交用次日开盘价（杜绝未来函数）
  · ATR 用截至昨日的数据，不含当根
  · 盯市/保证金基数用结算价
参数来自 2026-11-28 的七道门禁验证，已锁定。**不要在同一批样本上重新调参。**
合约乘数/手续费率/保证金率为交易所公开基线，实盘前核对最新公告。
================================================================================
"""
from __future__ import annotations
import os
import re
import json
import math
from dataclasses import dataclass, asdict
from typing import Literal

import numpy as np
import pandas as pd
import requests

# ----------------------------- 锁定参数 ---------------------------------------
@dataclass(frozen=True)
class Config:
    N: int = 15                    # 唐奇安通道长度
    ATR_N: int = 20                # ATR 周期
    K: float = 2.5                 # 初始止损 = K × ATR
    exit_mode: Literal["channel", "atr", "both"] = "channel"
    risk_pct: float = 0.01         # 单笔风险预算占权益
    max_margin_pct: float = 0.30   # 保证金占用上限
    slip_ticks: float = 1.0        # 单边滑点（跳）
    fee_rate: float | None = None  # None 表示用品种基线费率
    lot_mode: Literal["integer", "frac"] = "integer"
    init_equity: float = 1_000_000
    allow_short: bool = True
    cooldown: int = 0              # 出场后冷却根数

CFG = Config()

# 品种规格：乘数、最小变动、保证金率基线、手续费率基线
SPEC = {
    "LH": dict(mult=16, tick=5.0, margin=0.08, fee=0.0002,  name="生猪"),
    "JD": dict(mult=10, tick=1.0, margin=0.07, fee=0.00015, name="鸡蛋"),
    "C":  dict(mult=10, tick=1.0, margin=0.06, fee=0.00012, name="玉米"),
    "M":  dict(mult=10, tick=1.0, margin=0.07, fee=0.00015, name="豆粕"),
    "FU": dict(mult=10, tick=1.0, margin=0.10, fee=0.0002,  name="燃油"),
    "LU": dict(mult=10, tick=1.0, margin=0.10, fee=0.0002,  name="低硫燃油"),
    "BU": dict(mult=10, tick=1.0, margin=0.09, fee=0.0002,  name="沥青"),
}

# ----------------------------- 数据层 -----------------------------------------
_S = requests.Session()
_S.trust_env = False
_UA = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn"}
_CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

def fetch_daily(symbol: str = "LH0", use_cache: bool = True) -> pd.DataFrame:
    """新浪期货主力连续日线。symbol 如 LH0 / JD0 / C0。字段见下。"""
    os.makedirs(_CACHE, exist_ok=True)
    path = os.path.join(_CACHE, f"{symbol}.csv")
    if use_cache and os.path.exists(path):
        df = pd.read_csv(path)
        if len(df):
            df["date"] = pd.to_datetime(df["date"])
            return df
    url = ("https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_t=/"
           f"InnerFuturesNewService.getDailyKLine?symbol={symbol}")
    txt = _S.get(url, headers=_UA, timeout=15).content.decode("utf-8", "ignore")
    m = re.search(r"\((\[.*\])\)\s*;?\s*$", txt.strip(), re.S)
    if not m:
        raise RuntimeError(f"取数失败或返回格式异常: {symbol}")
    rows = json.loads(m.group(1))
    df = pd.DataFrame([{
        "date": r["d"], "o": float(r["o"]), "h": float(r["h"]),
        "l": float(r["l"]), "c": float(r["c"]),
        "v": float(r.get("v") or 0), "oi": float(r.get("p") or 0),
        "s": float(r.get("s") or 0),           # 结算价
    } for r in rows])
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values("date").reset_index(drop=True)
    df.to_csv(path, index=False)
    return df

def indicators(df: pd.DataFrame, cfg: Config = CFG) -> pd.DataFrame:
    """前视安全地计算通道上下轨与 ATR。"""
    d = df.copy().reset_index(drop=True)
    tr = pd.concat([
        d["h"] - d["l"],
        (d["h"] - d["c"].shift(1)).abs(),
        (d["l"] - d["c"].shift(1)).abs(),
    ], axis=1).max(axis=1).fillna(d["h"] - d["l"])
    d["upper"] = d["h"].shift(1).rolling(cfg.N).max()
    d["lower"] = d["l"].shift(1).rolling(cfg.N).min()
    d["atr"]   = tr.rolling(cfg.ATR_N).mean().shift(1)   # 截至昨日，不含当根
    return d

# ----------------------------- 回测引擎 ---------------------------------------
def run_backtest(df: pd.DataFrame, symbol: str = "LH0", cfg: Config = CFG,
                 start: str | None = None, end: str | None = None) -> dict:
    spec_key = symbol[:-1] if symbol.endswith("0") else symbol
    sp = SPEC[spec_key]
    mult, tick = sp["mult"], sp["tick"]
    tick_value = mult * tick
    fee = sp["fee"] if cfg.fee_rate is None else cfg.fee_rate

    d = indicators(df, cfg)
    if start: d = d[d["date"] >= pd.Timestamp(start)]
    if end:   d = d[d["date"] <= pd.Timestamp(end)]
    d = d.reset_index(drop=True)
    n = len(d)
    if n < cfg.N + cfg.ATR_N + 5:
        return {"trades": [], "equity": [], "stats": {}, "note": "样本不足"}

    o, h, l, c, s = (d[k].values for k in ("o", "h", "l", "c", "s"))
    up, lo_, atr, dt = (d[k].values for k in ("upper", "lower", "atr", "date"))

    eq = cfg.init_equity
    pos, entry_px, entry_i, lots, stop, entry_atr = 0, 0.0, -1, 0.0, 0.0, 0.0
    last_exit_i = -99
    trades: list[dict] = []
    equity_curve: list[dict] = []

    def close(i: int, px: float, reason: str) -> None:
        nonlocal eq, pos, lots
        if pos == 0:
            return
        gross = (px - entry_px) * pos * mult * lots
        fee_cost = (entry_px + px) * mult * lots * fee
        slip_cost = cfg.slip_ticks * tick_value * lots * 2
        net = gross - fee_cost - slip_cost
        eq += net
        if i > entry_i:
            seg_h, seg_l = h[entry_i + 1:i + 1], l[entry_i + 1:i + 1]
            fav = (seg_h.max() - entry_px) * pos if pos > 0 else (entry_px - seg_l.min())
            adv = (seg_l.min() - entry_px) * pos if pos > 0 else (entry_px - seg_h.max())
        else:
            fav = adv = 0.0
        trades.append({
            "side": "long" if pos > 0 else "short",
            "entry_date": str(dt[entry_i])[:10], "exit_date": str(dt[i])[:10],
            "entry_px": round(entry_px, 2), "exit_px": round(px, 2),
            "lots": round(lots, 3), "bars": i - entry_i,
            "gross": round(gross, 2), "fee": round(fee_cost, 2),
            "slip": round(slip_cost, 2), "net": round(net, 2),
            "ticks_per_lot": round(net / (max(lots, 1e-9) * tick_value), 3),
            "mfe_ticks": round(fav / tick, 2), "mae_ticks": round(-adv / tick, 2),
            "entry_atr": round(entry_atr, 2), "reason": reason,
        })
        pos, lots = 0, 0.0

    for i in range(1, n):
        # ---- 持仓管理 ----
        if pos != 0 and i > entry_i:
            # channel 模式：初始止损固定不移动；atr/both 模式才做吊灯追踪
            if cfg.exit_mode in ("atr", "both"):
                a = atr[i] if not np.isnan(atr[i]) else entry_atr
                stop = max(stop, h[entry_i + 1:i + 1].max() - cfg.K * a) if pos > 0 \
                    else min(stop, l[entry_i + 1:i + 1].min() + cfg.K * a)
            if (pos > 0 and l[i] <= stop) or (pos < 0 and h[i] >= stop):
                px = (min(o[i], stop) if o[i] <= stop else stop) if pos > 0 \
                    else (max(o[i], stop) if o[i] >= stop else stop)
                close(i, px, "atr_stop")
                last_exit_i = i
                continue
            rev = (c[i] < lo_[i]) if pos > 0 else (c[i] > up[i])
            if cfg.exit_mode in ("channel", "both") and rev:
                close(i, o[i], "channel")
                last_exit_i = i
                continue

        # ---- 入场：t 日收盘出信号，t+1 开盘成交（此处 i 即 t+1）----
        if pos == 0 and i - 1 >= cfg.N:
            a = atr[i - 1]
            sig = 0
            if not np.isnan(up[i - 1]) and c[i - 1] > up[i - 1]:
                sig = 1
            elif not np.isnan(lo_[i - 1]) and c[i - 1] < lo_[i - 1]:
                sig = -1
            if not cfg.allow_short and sig < 0:
                sig = 0
            if sig and (i - last_exit_i) > cfg.cooldown and a and not np.isnan(a) and a > 0:
                px = o[i]
                stop_dist = cfg.K * a
                lots_risk = eq * cfg.risk_pct / (stop_dist * mult)
                lots_margin = eq * cfg.max_margin_pct / (px * mult * sp["margin"])
                raw = min(lots_risk, lots_margin)
                lots = math.floor(raw + 1e-9) if cfg.lot_mode == "integer" else raw
                if lots >= 1.0 if cfg.lot_mode == "integer" else lots > 0:
                    pos, entry_px, entry_i, entry_atr = sig, px, i, a
                    stop = px - stop_dist if sig > 0 else px + stop_dist

        equity_curve.append({"date": str(dt[i])[:10], "equity": round(eq, 2), "pos": pos})

    if pos != 0:
        close(n - 1, s[n - 1], "eod_settle")   # 期末按结算价平

    st = {}
    if trades:
        nets = np.array([t["net"] for t in trades])
        wins, losses = nets[nets > 0], nets[nets < 0]
        eqs = np.array([e["equity"] for e in equity_curve], dtype=float)
        peak = np.maximum.accumulate(eqs)
        dd = (eqs - peak) / peak
        st = {
            "n": len(trades), "net": round(float(nets.sum()), 2),
            "pf": round(float(wins.sum() / abs(losses.sum())) if losses.sum() else float("inf"), 3),
            "winrate": round(len(wins) / len(trades), 3),
            "avg_ticks": round(float(np.mean([t["ticks_per_lot"] for t in trades])), 3),
            "median_ticks": round(float(np.median([t["ticks_per_lot"] for t in trades])), 3),
            "max_dd": round(float(dd.min()), 4),
            "final_eq": round(float(eq), 2),
            "ret": round(float(eq / cfg.init_equity - 1), 4),
            "cost_total": round(sum(t["fee"] + t["slip"] for t in trades), 2),
        }
    return {"trades": trades, "equity": equity_curve, "stats": st,
            "config": asdict(cfg)}

# ----------------------------- 实盘退出闸 -------------------------------------
class LiveRiskGate:
    """逐笔更新，返回 (是否允许继续交易, 触发原因)。"""
    def __init__(self, max_consec_loss: int = 4, roll_pf_n: int = 20,
                 max_dd: float = 0.06, cooldown_trades: int = 5):
        self.max_cl = max_consec_loss
        self.roll_n = roll_pf_n
        self.max_dd = max_dd
        self.cool = cooldown_trades
        self.nets: list[float] = []
        self.consec = 0
        self.peak = CFG.init_equity
        self.equity = CFG.init_equity
        self.paused = 0

    def on_trade(self, net: float) -> tuple[bool, str]:
        self.nets.append(net)
        self.equity += net
        self.peak = max(self.peak, self.equity)
        if self.paused > 0:
            self.paused -= 1
            return False, "冷静期中"
        self.consec = self.consec + 1 if net < 0 else 0
        if self.consec >= self.max_cl:
            self.paused = self.cool
            self.consec = 0
            return False, f"连亏{self.max_cl}笔 → 停手{self.cool}笔"
        w = self.nets[-self.roll_n:]
        if len(w) >= self.roll_n:
            pf = sum(x for x in w if x > 0) / abs(sum(x for x in w if x < 0)) \
                if any(x < 0 for x in w) else float("inf")
            if pf < 1:
                return False, f"滚动{self.roll_n}笔PF={pf:.2f}<1 → 暂停复盘"
        dd = (self.equity - self.peak) / self.peak
        if dd <= -self.max_dd:
            return False, f"回撤{dd:.1%} ≥ {self.max_dd:.0%} → 当月停做"
        return True, "ok"

# ----------------------------- 入口 -------------------------------------------
def _show(title: str, r: dict) -> None:
    st = r["stats"]
    print(f"\n{title}")
    if not st:
        print("  样本不足 / 无成交")
        return
    print(f"  笔数={st['n']:<4} PF={st['pf']:<7} 胜率={st['winrate']:<6} "
          f"跳/笔={st['avg_ticks']:<8} 净额={st['net']:>10.0f} 最大回撤={st['max_dd']}")

if __name__ == "__main__":
    df = fetch_daily("LH0")
    print(f"LH0: {len(df)} 根, {df.date.min().date()} ~ {df.date.max().date()}")
    print(f"锁定参数: N={CFG.N} ATR_N={CFG.ATR_N} K={CFG.K} "
          f"exit={CFG.exit_mode} risk={CFG.risk_pct:.0%} slip={CFG.slip_ticks}跳/边")

    r_int = run_backtest(df, "LH0", cfg=Config(lot_mode="integer"))
    r_frac = run_backtest(df, "LH0", cfg=Config(lot_mode="frac"))
    _show("【整手实盘口径】integer lots", r_int)
    _show("【小数手研究口径】fractional lots（复现报告用）", r_frac)

    print("\n分段滚动（整手口径，参数固定不重选）")
    for label, s, e in [("21-22", "2021-01-01", "2022-12-31"),
                        ("23-24", "2023-01-01", "2024-12-31"),
                        ("25-26", "2025-01-01", "2026-12-31")]:
        _show(f"  {label}", run_backtest(df, "LH0", cfg=Config(lot_mode="integer"), start=s, end=e))

    print("\n退出闸演示（喂入整手口径逐笔净额）")
    gate = LiveRiskGate()
    for t in r_int["trades"]:
        ok, why = gate.on_trade(t["net"])
        if why != "ok":
            print(f"  {t['exit_date']}: {why}")
