"""
顺大逆小（可隔夜）。

功能：方向选择器判了多空以后，假设这一段不会再反叉，就只做顺那个方向的开仓；
     进场位置反过来找：等短期三线（出厂 EMA5/10/30）逆着大方向（回调），
     并且价格回到止损均线（出厂 EMA120）附近再顺势进，止损贴着结构放。
原理：大方向由 EMA60/120 定，快慢线差值还要超过 cross_buffer_atr×ATR 才算方向站稳；
     回调时三线已经反向排列，价格离止损均线很近，进场点就在止损点附近，
     止损距离天然比原均线波段小（原策略允许离止损均线 2.5×ATR 才开），
     同样的止损口径下，盈亏比更高。
     止损口径三选一（stop_source）：止损均线再让 buffer / 进场价±倍数ATR / 进场那根 SAR，
     开仓时定死，之后不再移动；逻辑止损只留「方向均线反向交叉（带缓冲）」这一条，
     不用「三线排列破坏」——进场时三线本来就是逆的，这条会一开就平。
     空仓时，日盘/夜盘收盘前若干分钟不再开新仓（出厂 30，可改；午休 11:30 不算收盘）。
"""

from __future__ import annotations

from datetime import datetime
import math
from typing import Any

import pandas as pd

from .ema_swing import EmaSwingStrategy, _fast_stacked, _non_negative_float
from .indicators import parabolic_sar_last
from .types import StrategyDecision

# 逆小趋势判据：opposite=短期三线完全反向排列（出厂）；loose=只要不再顺势排列。
PULLBACK_RULES = ("opposite", "loose")
# 止损口径：ema=止损均线再让 buffer（出厂）；atr=进场价±倍数ATR；sar=进场那根 SAR。
STOP_SOURCES = ("ema", "atr", "sar")


class PullbackTrendStrategy(EmaSwingStrategy):
    """顺大逆小：只做方向选择器给的方向，等短期三线逆过来、价格回到止损均线附近再进。

    引擎名、配置节都用 pullback_trend / 「顺大逆小」；
    方向选择器、三线、止损均线、离场开关全部沿用均线波段那一套。
    """

    SIGNAL_NAME = "pullback_trend"  # 成交记录、回测表上的引擎名
    SECTION = "pullback_trend"  # 配置文件里这一节的名字
    DISPLAY_NAME = "顺大逆小"

    def __init__(self, cfg: dict[str, Any]) -> None:
        super().__init__(cfg)
        st = cfg.get("strategy", {}) or {}
        box = st.get(self.SECTION) or {}
        # 逆小趋势判据：要不要三线完全反向排列。
        self.pullback_rule = parse_pullback_rule(box.get("pullback_rule", "opposite"))
        # 回踩到位：收盘离止损均线不超过这么多倍 ATR（0=不限深度，只要求不破线）。
        self.pullback_touch_atr = _non_negative_float(
            box.get("pullback_touch_atr", 0.6), 0.6
        )
        # 止损口径三选一；开仓时算一次，之后不移动。
        self.stop_source = parse_stop_source(box.get("stop_source", "ema"))
        # 均线止损外扩：止损挂在均线外侧，避免贴着线被一根插针扫掉。
        self.stop_buffer_atr = _non_negative_float(
            box.get("stop_buffer_atr", 0.3), 0.3
        )
        # 接管柜台仓不走回踩流程，按 ATR 倍数兜底，方向一定正确。
        self.price_stop = "atr"
        # 本根开仓时的回踩说明，拼进成交记录。
        self._pull_note = ""

    def _entry_extra_gate(
        self,
        side: str,
        close: float,
        *,
        va: float,
        vb: float,
        vc: float,
        e_fast: float,
        e_slow: float,
        e_stop: float,
        e_side: float,
        atr: float | None,
        sar_now: float | None,
        symbol: str,
        bar_id: str,
        bars: pd.DataFrame,
    ) -> tuple[str, str, float] | None:
        """顺大逆小的开仓门槛：方向站稳 + 短期三线逆过来 + 回踩到止损均线附近。

        三条同时成立才放行；放行时顺带给出这一单的固定止损价。
        """
        _ = (e_side, symbol, bar_id)
        self._pull_note = ""
        if atr is None or not math.isfinite(float(atr)) or float(atr) <= 0:
            return "pullback", "ATR 算不出，回踩位置判不了，先不开", 0.0
        atr_v = float(atr)
        want = "多" if side == "long" else "空"

        # ① 方向要真的站稳：双线看快慢线差值超过缓冲；单线只看收盘在线哪一侧，不加缓冲。
        if self.dir_single:
            line = float(e_fast)
            gap = float(close) - line
        else:
            line = 0.0
            gap = float(e_fast) - float(e_slow)
            buffer_v = max(0.0, float(self.cross_buffer_atr)) * atr_v
            if buffer_v > 0 and abs(gap) < buffer_v:
                return (
                    "pullback",
                    f"EMA{self.fast_ma}/{self.slow_ma} 差值 {gap:+.2f} 没超过缓冲 "
                    f"{buffer_v:.2f}（{self.cross_buffer_atr:g}×ATR），方向还没站稳，先不开",
                    0.0,
                )
        if (side == "long" and gap <= 0) or (side == "short" and gap >= 0):
            if self.dir_single:
                where = "下方" if side == "long" else "上方"
                return (
                    "pullback",
                    f"方向选择器给的是{want}，但收盘 {close:.2f} 已在 "
                    f"单线 EMA{self.fast_ma}={line:.2f} {where}，不做逆势单",
                    0.0,
                )
            return (
                "pullback",
                f"方向选择器给的是{want}，但 EMA{self.fast_ma}={e_fast:.2f} 已在 "
                f"EMA{self.slow_ma}={e_slow:.2f} {'下方' if side == 'long' else '上方'}，"
                f"不做逆势单",
                0.0,
            )

        # ② 逆小趋势：短期三线要逆着大方向（回调），才是在小趋势的反面进货。
        opp = "short" if side == "long" else "long"
        if self.pullback_rule == "opposite":
            counter = _fast_stacked(opp, va, vb, vc)
        else:
            counter = not _fast_stacked(side, va, vb, vc)
        if not counter:
            if va > vb > vc:
                arranged = "多头排列"
            elif va < vb < vc:
                arranged = "空头排列"
            else:
                arranged = "还没排好"
            return (
                "pullback",
                f"短期 EMA{self.sig_a}/{self.sig_b}/{self.sig_c} 还是{arranged}，没有回调，"
                f"等逆小趋势再来顺势开{want}",
                0.0,
            )

        # ③ 回踩到位：收盘不能穿到止损均线另一侧，且离均线不超过 touch×ATR。
        away = (close - e_stop) if side == "long" else (e_stop - close)
        touch_v = self.pullback_touch_atr * atr_v
        if away < 0:
            return (
                "pullback",
                f"收盘 {close:.2f} 已经{'跌破' if side == 'long' else '站上'}"
                f"止损均线 EMA{self.stop_ema}={e_stop:.2f}，结构破了，不接",
                0.0,
            )
        if touch_v > 0 and away > touch_v:
            return (
                "pullback",
                f"离止损均线 EMA{self.stop_ema}={e_stop:.2f} 还有 {away / atr_v:.2f}×ATR"
                f"（要 ≤ {self.pullback_touch_atr:g}×ATR），没回到位，等回踩",
                0.0,
            )

        stop, label = self._pullback_stop(
            side, close, e_stop=float(e_stop), atr=atr_v, sar_now=sar_now, bars=bars
        )
        risk = abs(close - stop)
        self._pull_note = (
            f"逆小趋势回调（EMA{self.sig_a}/{self.sig_b}/{self.sig_c} 与方向相反），"
            f"收盘离止损均线 {away / atr_v:.2f}×ATR；止损 {label}={stop:.2f}，"
            f"止损距离 {risk / atr_v:.2f}×ATR"
        )
        return "", "", stop

    def _pullback_stop(
        self,
        side: str,
        entry: float,
        *,
        e_stop: float,
        atr: float,
        sar_now: float | None,
        bars: pd.DataFrame,
    ) -> tuple[float, str]:
        """这一单的固定止损价和它的名字。口径按 stop_source，开仓时定死。"""
        if self.stop_source == "atr":
            mult = self.stop_atr_mult * atr
            stop = entry - mult if side == "long" else entry + mult
            return stop, f"{self.stop_atr_mult:g}×ATR{self.bias_atr_period}"
        if self.stop_source == "sar":
            sar_v = self._entry_sar(bars, sar_now)
            # SAR 要站在仓位的保护一侧才拿来当止损；回踩时常见它在另一侧，那就退回均线。
            if sar_v > 0 and (
                (side == "long" and entry > sar_v) or (side == "short" and entry < sar_v)
            ):
                return sar_v, "SAR"
        pad = self.stop_buffer_atr * atr
        stop = e_stop - pad if side == "long" else e_stop + pad
        return stop, f"EMA{self.stop_ema}{'-' if side == 'long' else '+'}{self.stop_buffer_atr:g}×ATR"

    def _entry_sar(self, bars: pd.DataFrame, sar_now: float | None) -> float:
        """进场那根 SAR。选止损口径=sar 时用；本引擎不开 SAR 确认，所以要自己算一次。"""
        if sar_now is not None and float(sar_now) > 0:
            return float(sar_now)
        if bars is None or len(bars) == 0:
            return 0.0
        if "high" not in bars.columns or "low" not in bars.columns:
            return 0.0
        state = parabolic_sar_last(
            bars["high"],
            bars["low"],
            af_start=self.sar_af_start,
            af_step=self.sar_af_step,
            af_max=self.sar_af_max,
        )
        if state is None:
            return 0.0
        value = float(state[0])
        return value if math.isfinite(value) and value > 0 else 0.0

    def _stop_label(self) -> str:
        """固定止损线的名字：均线外扩 / ATR 倍数 / SAR。"""
        if self.stop_source == "atr":
            return f"{self.stop_atr_mult:g}×ATR{self.bias_atr_period}"
        if self.stop_source == "sar":
            return "SAR"
        return f"EMA{self.stop_ema}±{self.stop_buffer_atr:g}×ATR"

    def _open(
        self,
        symbol: str,
        now: datetime,
        bar_id: str,
        entry: float,
        side: str,
        stop: float,
        e_a: float,
        e_b: float,
        e_c: float,
        *,
        rollover: bool = False,
        volume: int | None = None,
        factor_snapshot: dict[str, Any] | None = None,
        slow_note: str = "",
    ) -> StrategyDecision:
        """开仓说明里补一句回踩位置，方便复盘看这笔是不是真的逆小趋势进的。"""
        note = slow_note or self._pull_note
        return super()._open(
            symbol,
            now,
            bar_id,
            entry,
            side,
            stop,
            e_a,
            e_b,
            e_c,
            rollover=rollover,
            volume=volume,
            factor_snapshot=factor_snapshot,
            slow_note=note,
        )


def parse_pullback_rule(value: Any) -> str:
    """逆小趋势判据：opposite=三线完全反向排列（默认）；loose=只要不再顺势排列。"""
    text = str(value or "").strip().lower()
    if text in {"loose", "relaxed", "不再顺势", "放松"}:
        return "loose"
    return "opposite"


def parse_stop_source(value: Any) -> str:
    """止损口径：ema=止损均线（默认）；atr=进场价±倍数ATR；sar=进场那根 SAR。"""
    text = str(value or "").strip().lower()
    if text in {"atr", "倍数atr", "倍数"}:
        return "atr"
    if text in {"sar", "抛物线", "parabolic"}:
        return "sar"
    return "ema"
