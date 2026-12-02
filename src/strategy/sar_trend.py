"""
SAR 波段趋势（抛物线转向 + MA20 方向过滤）

功能：SAR 翻多且价格站上 MA20 做多；SAR 翻空且价格跌破 MA20 做空；SAR 反向时离场。
原理：对应《策略基础逻辑》第 4 套。SAR 本身就是移动止损，不需要再叠固定止损，
     所以这里把 SAR 线直接当 trail_stop。EMA 过滤用来挡掉一半的震荡翻转。
注意：跳空大的品种（燃油一类）SAR 基点会错位，靠市场状态过滤（ADX/ATR 分位）兜底。
"""

from __future__ import annotations

import math
from typing import Any

import pandas as pd

from .indicators import ema_series, parabolic_sar
from .trend_base import TrendStrategyBase
from .types import PositionState, forming_price_range


class SarTrendStrategy(TrendStrategyBase):
    """SAR 翻转 + MA20 方向的波段策略。"""

    section = "sar_trend"
    label = "SAR波段"

    def __init__(self, cfg: dict[str, Any]) -> None:
        super().__init__(cfg)
        # 收盘清仓、信号/止损周期都在 TrendStrategyBase 里跟公共配置，这里只读 SAR 参数。
        self.af_start = float(self.box.get("af_start", 0.02) or 0.02)
        self.af_step = float(self.box.get("af_step", 0.02) or 0.02)
        self.af_max = float(self.box.get("af_max", 0.2) or 0.2)
        self.ma_filter = max(2, int(self.box.get("ma_filter", 20) or 20))

    def need_bars(self) -> int:
        return max(self.ma_filter, self.atr_period) + 5

    def bind_history(
        self,
        bars: pd.DataFrame | None,
        trend_bars: pd.DataFrame | None = None,
    ) -> None:
        """回测开始前算一遍整段 SAR 和均线。

        SAR 是逐根递推的纯 Python 循环，逐根重算会按根数平方变慢；
        这里一次算完，prepare 只按位置取，数值与原算法完全一致。
        """
        _ = trend_bars
        self._hist_index = None
        self._hist_prep = None
        if bars is None or len(bars) < self.required_bars:
            return
        if not {"close", "high", "low"}.issubset(bars.columns):
            return
        close = pd.to_numeric(bars["close"], errors="coerce")
        sar = parabolic_sar(
            bars["high"],
            bars["low"],
            af_start=self.af_start,
            af_step=self.af_step,
            af_max=self.af_max,
        )
        ma = ema_series(close, self.ma_filter)
        close_v = close.to_numpy(dtype=float, copy=False)
        sar_v = sar.to_numpy(dtype=float, copy=False)
        ma_v = ma.to_numpy(dtype=float, copy=False)
        n = len(bars)
        prep: list[dict[str, Any] | None] = [None] * n
        for i in range(self.required_bars - 1, n):
            if math.isnan(sar_v[i]) or math.isnan(ma_v[i]):
                continue
            bull_now = close_v[i] > sar_v[i]
            bull_prev = close_v[i - 1] > sar_v[i - 1]
            prep[i] = {
                "sar": float(sar_v[i]),
                "sar_prev": float(sar_v[i - 1]),
                "ma": float(ma_v[i]),
                "bull": bull_now,
                "flipped_up": bull_now and not bull_prev,
                "flipped_down": (not bull_now) and bull_prev,
            }
        self._hist_index = pd.DatetimeIndex(bars.index)
        self._hist_prep = prep

    def prepare(self, bars: pd.DataFrame) -> dict[str, Any] | None:
        cached = self._prep_at(bars)
        if cached is not None:
            return cached
        close = pd.to_numeric(bars["close"], errors="coerce")
        sar = parabolic_sar(
            bars["high"],
            bars["low"],
            af_start=self.af_start,
            af_step=self.af_step,
            af_max=self.af_max,
        )
        ma = ema_series(close, self.ma_filter)
        if len(sar) < 2 or pd.isna(sar.iloc[-1]) or pd.isna(ma.iloc[-1]):
            return None
        close_now = float(close.iloc[-1])
        sar_now = float(sar.iloc[-1])
        sar_prev = float(sar.iloc[-2])
        bull_now = close_now > sar_now
        bull_prev = float(close.iloc[-2]) > sar_prev
        return {
            "sar": sar_now,
            "sar_prev": sar_prev,
            "ma": float(ma.iloc[-1]),
            "bull": bull_now,
            "flipped_up": bull_now and not bull_prev,
            "flipped_down": (not bull_now) and bull_prev,
        }

    def entry_signal(
        self,
        bars: pd.DataFrame,
        bar: pd.Series,
        ind: dict[str, Any],
    ) -> tuple[str, float, str, dict[str, Any]] | None:
        close = float(bar["close"])
        ma = float(ind["ma"])
        sar = float(ind["sar"])
        if self._forming is not None:
            price_range = forming_price_range(self._forming)
            if price_range is None:
                return None
            fh, fl = price_range
            if not ind["bull"] and fh >= max(sar, ma):
                entry = max(sar, ma)
                stop = min(sar, entry)
                return (
                    "long",
                    stop,
                    f"SAR翻多做多 盘中最高{fh:.2f}越过SAR{self.ma_filter}分界{entry:.2f} 止损{stop:.2f}",
                    {"sar": sar, "ma": ma, "trigger_price": entry},
                )
            if ind["bull"] and fl <= min(sar, ma):
                entry = min(sar, ma)
                stop = max(sar, entry)
                return (
                    "short",
                    stop,
                    f"SAR翻空做空 盘中最低{fl:.2f}跌破SAR分界{entry:.2f} 止损{stop:.2f}",
                    {"sar": sar, "ma": ma, "trigger_price": entry},
                )
            return None
        if ind["flipped_up"] and close > ma:
            stop = min(sar, close - 1e-9)
            return (
                "long",
                stop,
                f"SAR翻多做多 收盘{close:.2f}>MA{self.ma_filter}={ma:.2f} SAR止损{stop:.2f}",
                {"sar": sar, "ma": ma},
            )
        if ind["flipped_down"] and close < ma:
            stop = max(sar, close + 1e-9)
            return (
                "short",
                stop,
                f"SAR翻空做空 收盘{close:.2f}<MA{self.ma_filter}={ma:.2f} SAR止损{stop:.2f}",
                {"sar": sar, "ma": ma},
            )
        return None

    def exit_reason(
        self,
        bars: pd.DataFrame,
        bar: pd.Series,
        pos: PositionState,
        ind: dict[str, Any],
    ) -> str | None:
        close = float(bar["close"])
        sar = float(ind["sar"])
        if pos.side == "long" and not ind["bull"]:
            return f"SAR波段平多 SAR翻空 收盘{close:.2f}<SAR{sar:.2f}"
        if pos.side == "short" and ind["bull"]:
            return f"SAR波段平空 SAR翻多 收盘{close:.2f}>SAR{sar:.2f}"
        return None

    def trail_stop(
        self,
        bars: pd.DataFrame,
        bar: pd.Series,
        pos: PositionState,
        ind: dict[str, Any],
    ) -> float:
        """SAR 线当移动止损，只往有利方向收。"""
        sar = float(ind["sar"])
        current = float(pos.trail_stop or pos.initial_stop)
        stop = max(current, sar) if pos.side == "long" else min(current, sar)
        pos.trail_stop = stop
        return stop
