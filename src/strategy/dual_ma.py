"""
双均线趋势（经典金叉/死叉）。

功能：短均线上穿长均线做多，下穿做空；止损跟着长均线走；默认可反手。
     是否 14:55/22:55 清仓，听配置页「收盘清仓」总开关。
原理：教科书级双均线交叉，不加成交量、影线、ATR 倍数等拟合门槛。
     默认短 20、长 60（常见搭配）；配置页可改。短长都是 EMA。用双均线交叉，不靠单根均线判断。
"""

from __future__ import annotations

from datetime import datetime, time as dtime
from typing import Any

import pandas as pd
from loguru import logger

from .base import StrategyBase
from .indicators import average_true_range, ema_series
from .market_state import MarketFilter, trend_params_for_section
from .session_scope import scope_allows, scope_from_cfg
from .types import (
    STOP_MODE_TOUCH,
    PositionState,
    StrategyAction,
    StrategyDecision,
    config_flag,
    stop_mode_from_cfg,
    stop_triggered,
)


def _parse_hhmm(value: str) -> dtime:
    hour, minute = str(value).split(":")
    return dtime(int(hour), int(minute))


class DualMaStrategy(StrategyBase):
    """短均线与长均线交叉开仓；长均线当移动止损。"""

    def __init__(self, cfg: dict[str, Any]) -> None:
        super().__init__()
        self.cfg = cfg
        st = cfg.get("strategy", {}) or {}
        box = st.get("dual_ma") or {}
        trade = cfg.get("trade", {}) or {}

        self.timeframe = str(st.get("timeframe", "15"))
        # 止损周期跟左边公共项，不再强行抄成信号周期。
        self.trail_timeframe = str(st.get("trail_timeframe") or self.timeframe)
        self.symbols: list[str] = list(st.get("symbols") or [trade.get("symbol", "bu2612")])
        self.volume = int(trade.get("volume", 1))
        # 止损触发方式（全策略共用）：touch 影线碰到止损位就平，close 等收盘确认。
        self.stop_mode = stop_mode_from_cfg(cfg)
        self.stop_on_touch = self.stop_mode == STOP_MODE_TOUCH

        try:
            short = max(2, int(box.get("short_period", 20) or 20))
        except (TypeError, ValueError):
            short = 20
        try:
            long = max(3, int(box.get("long_period", 60) or 60))
        except (TypeError, ValueError):
            long = 60
        # 写反了就自动对调，避免短线比长线还慢
        if short >= long:
            short, long = min(short, long - 1), max(short + 1, long)
            if short < 2:
                short = 2
            if long <= short:
                long = short + 1
        self.short_period = short
        self.long_period = long
        self.reverse_on_cross = config_flag(box.get("reverse_on_cross", True), default=True)
        # 文档口径：初始止损 2×ATR（比「开仓那根的高低点」宽，避免被正常波动扫掉）。
        self.atr_period = max(2, int(box.get("atr_period", 14) or 14))
        self.atr_stop_mult = float(box.get("atr_stop_mult", 2.0) or 2.0)
        if self.atr_stop_mult <= 0:
            self.atr_stop_mult = 2.0
        # 双均线自己的趋势过滤：震荡交叉多，ADX 太低或波动压缩就不开。
        self.market_filter = MarketFilter(trend_params_for_section(cfg, "dual_ma"))

        from src.utils.session_clock import flatten_clocks_for_symbol, session_tuples

        live = self.symbols[0] if self.symbols else ""
        self.flatten_times = flatten_clocks_for_symbol(cfg, live)
        self.flatten_at_close = config_flag(st.get("flatten_at_close", True), default=True)
        self.entry_sessions = session_tuples(cfg, live)
        self.session_scope = scope_from_cfg(cfg)

        self.positions: dict[str, PositionState] = {
            s: PositionState(symbol=s) for s in self.symbols
        }
        self._pending: dict[str, dict[str, Any]] = {}
        self._close_side: dict[str, str] = {}
        self._close_entry: dict[str, float] = {}

    @property
    def required_bars(self) -> int:
        """最长均线根数 + ATR + 几根缓冲，算不出稳定就不跑。"""
        base = max(self.long_period, self.atr_period)
        extra = 2
        if self.market_filter.enabled:
            extra = max(extra, self.market_filter.params.need_bars)
        return base + extra + 1

    def bind_history(
        self,
        bars: pd.DataFrame | None,
        trend_bars: pd.DataFrame | None = None,
    ) -> None:
        """回测开始前把整段指标算一遍，逐根 evaluate 只取预计算结果。"""
        _ = trend_bars
        self._hist_index = None
        self._hist_prep = None
        if bars is None or len(bars) < self.required_bars:
            return
        if not {"close", "high", "low"}.issubset(bars.columns):
            return

        n = len(bars)
        close_s = pd.to_numeric(bars["close"], errors="coerce")
        short_s = ema_series(close_s, self.short_period)
        long_s = ema_series(close_s, self.long_period)
        atr_s = average_true_range(
            bars["high"], bars["low"], bars["close"], period=self.atr_period
        )
        atr_v = pd.to_numeric(atr_s, errors="coerce").to_numpy(dtype=float, copy=False)
        close_v = close_s.to_numpy(dtype=float, copy=False)
        short_v = short_s.to_numpy(dtype=float, copy=False)
        long_v = long_s.to_numpy(dtype=float, copy=False)

        prep: list[dict[str, Any] | None] = [None] * n
        short_ok = not (pd.isna(short_s.iloc[-1]) or pd.isna(short_s.iloc[-2]))
        long_ok = not (pd.isna(long_s.iloc[-1]) or pd.isna(long_s.iloc[-2]))
        if not (short_ok and long_ok):
            # 指标还没热，放弃预计算
            return

        for i in range(1, n):
            prep[i] = {
                "close": float(close_v[i]),
                "high": float(bars["high"].iloc[i]),
                "low": float(bars["low"].iloc[i]),
                "short": float(short_v[i]),
                "short_p": float(short_v[i - 1]),
                "long": float(long_v[i]),
                "long_p": float(long_v[i - 1]),
                "atr": float(atr_v[i]) if not pd.isna(atr_v[i]) else None,
            }
        self._hist_index = pd.DatetimeIndex(bars.index)
        self._hist_prep = prep

    def is_flatten_time(self, now: datetime | None = None) -> bool:
        if not self.flatten_at_close:
            return False
        from src.utils.session_clock import in_flatten_window

        return in_flatten_window(self.flatten_times, now or datetime.now())

    def in_entry_session(self, now: datetime, symbol: str | None = None) -> bool:
        if str(self.timeframe).upper() in {"D", "W"}:
            return True
        if not scope_allows(self.session_scope, now):
            return False
        from src.utils.session_clock import in_session_windows, parse_hhmm, sessions_for_symbol

        windows = self.entry_sessions
        if symbol:
            rows = sessions_for_symbol(self.cfg, symbol)
            if rows:
                windows = [(parse_hhmm(a), parse_hhmm(b)) for a, b in rows]
        if not windows:
            return True
        return in_session_windows(windows, now)

    def on_filled(
        self,
        symbol: str,
        action: StrategyAction,
        price: float,
        volume: int,
        initial_stop: float | None = None,
    ) -> None:
        from src.strategy.fill_accounting import atr_from_bars, book_open_fill

        pos = self.positions.setdefault(symbol, PositionState(symbol=symbol))
        pending = self._pending.pop(symbol, None) or {}
        if action in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN):
            new_side = "long" if action == StrategyAction.BUY_OPEN else "short"
            stop_in = float(initial_stop if initial_stop is not None else pending.get("stop") or price)
            atr_period = int(getattr(self, "atr_period", 14) or 14)
            atr_mult = float(getattr(self, "stop_atr_mult", 2.0) or 2.0)
            book_open_fill(
                pos,
                side=new_side,
                price=float(price or 0.0),
                volume=int(volume or 0),
                stop_in=stop_in,
                atr=atr_from_bars(None, atr_period),
                atr_mult=atr_mult,
                log_ctx=f"symbol={symbol} engine=dual_ma",
            )
            when = pending.get("time") or datetime.now()
            pos.opened_at = when.isoformat(timespec="seconds")
            opened_bar = str(pending.get("bar_id") or "")
            if opened_bar:
                self._last_entry_bar[symbol] = opened_bar
        elif action == StrategyAction.CLOSE:
            if not pos.reduce_close(volume):
                if pending:
                    self._pending[symbol] = pending
                return
            self.positions[symbol] = PositionState(symbol=symbol)
            self._close_side.pop(symbol, None)
            self._close_entry.pop(symbol, None)

    def evaluate(
        self,
        symbol: str,
        bars: pd.DataFrame,
        now: datetime | None = None,
        trail_bars: pd.DataFrame | None = None,
    ) -> StrategyDecision:
        """空仓等金叉/死叉；有仓时止损跟长均线，交叉反向则平或反手。"""
        _ = trail_bars
        now = now or datetime.now()
        pos = self.positions.setdefault(symbol, PositionState(symbol=symbol))
        need = self.long_period + 2
        if self.market_filter.enabled:
            need = max(need, self.market_filter.params.need_bars)
        if bars is None or len(bars) < need:
            return StrategyDecision(
                StrategyAction.HOLD,
                symbol,
                f"K线不足，算不出 {self.short_period}/{self.long_period} 双均线",
            )
        if "close" not in bars.columns:
            return StrategyDecision(StrategyAction.HOLD, symbol, "K线没有收盘价")

        close_s = pd.to_numeric(bars["close"], errors="coerce")

        # 回测已 bind_history 预计算整段指标时按位置取；实盘/单根调用返回 None，走下面重算。
        prep = self._prep_at(bars)
        if prep is not None:
            close = float(prep["close"])
            s_now, s_prev = float(prep["short"]), float(prep["short_p"])
            l_now, l_prev = float(prep["long"]), float(prep["long_p"])
            bar = bars.iloc[-1]
            bar_id = str(bar.name)
            atr_now = prep.get("atr")
        else:
            short = ema_series(close_s, self.short_period)
            long = ema_series(close_s, self.long_period)
            if (
                pd.isna(short.iloc[-1])
                or pd.isna(short.iloc[-2])
                or pd.isna(long.iloc[-1])
                or pd.isna(long.iloc[-2])
            ):
                return StrategyDecision(StrategyAction.HOLD, symbol, "双均线还没算稳")

            bar = bars.iloc[-1]
            bar_id = str(bar.name)
            close = float(close_s.iloc[-1])
            s_now, s_prev = float(short.iloc[-1]), float(short.iloc[-2])
            l_now, l_prev = float(long.iloc[-1]), float(long.iloc[-2])
            atr_now = None

        # 金叉 / 死叉：短线相对长线刚换边
        cross_up = s_prev <= l_prev and s_now > l_now
        cross_down = s_prev >= l_prev and s_now < l_now

        if pos.side != "flat" and self.is_flatten_time(now):
            return self._close_decision(
                symbol,
                pos,
                now,
                bar_id,
                f"收盘清仓时间到，双均线{self.short_period}/{self.long_period}强制平仓",
            )

        pad = self._atr_stop_pad(bars, close, atr_now=atr_now)
        if pos.side != "flat":
            return self._manage(
                symbol,
                pos,
                now,
                bar_id,
                close,
                l_now,
                s_now,
                high=float(bar["high"]),
                low=float(bar["low"]),
                cross_up=cross_up,
                cross_down=cross_down,
                stop_pad=pad,
            )

        if self.is_flatten_time(now):
            return StrategyDecision(StrategyAction.HOLD, symbol, "收盘清仓时段，不再开新仓")
        if not self.in_entry_session(now, symbol):
            return StrategyDecision(StrategyAction.HOLD, symbol, "非交易时段")
        if self._signaled_bar.get(symbol) == bar_id:
            return StrategyDecision(StrategyAction.HOLD, symbol, "这一根已经处理过双均线交叉")

        # 文档第 1 条：行情不匹配直接停手。ADX 太低或 ATR 在低分位时不开新仓。
        state = self.market_filter.check(bars)
        if not state.ok:
            return StrategyDecision(
                StrategyAction.HOLD,
                symbol,
                f"行情不匹配：{state.reason}",
                stop_price=l_now,
            )

        pad = self._atr_stop_pad(bars, close, atr_now=atr_now)

        # 文档方向过滤：金叉还要站上长均线才多，死叉还要跌破长均线才空。
        if cross_up and close >= l_now:
            return self._open(symbol, now, bar_id, close, "long", close - pad, s_now, l_now)
        if cross_down and close <= l_now:
            return self._open(symbol, now, bar_id, close, "short", close + pad, s_now, l_now)

        side_txt = "多" if s_now > l_now else ("空" if s_now < l_now else "纠缠")
        return StrategyDecision(
            StrategyAction.HOLD,
            symbol,
            (
                f"双均线偏{side_txt} "
                f"短{self.short_period}={s_now:.2f} 长{self.long_period}={l_now:.2f}，"
                f"等金叉/死叉  {state.describe()}"
            ),
            stop_price=l_now,
        )

    def _manage(
        self,
        symbol: str,
        pos: PositionState,
        now: datetime,
        bar_id: str,
        close: float,
        long_now: float,
        short_now: float,
        *,
        high: float = 0.0,
        low: float = 0.0,
        cross_up: bool,
        cross_down: bool,
        stop_pad: float = 0.0,
    ) -> StrategyDecision:
        # 止损跟长均线，只往有利方向收。先记下上一根已知的止损，本根新收紧的下一根才生效。
        prev_stop = float(pos.trail_stop or pos.initial_stop or 0.0)
        if pos.side == "long":
            trail = long_now
            if pos.trail_stop and pos.trail_stop > 0:
                trail = max(float(pos.trail_stop), long_now)
            pos.trail_stop = trail
        else:
            trail = long_now
            if pos.trail_stop and pos.trail_stop > 0:
                trail = min(float(pos.trail_stop), long_now)
            pos.trail_stop = trail
        pos.trail_armed = True

        opposite = (pos.side == "long" and cross_down) or (pos.side == "short" and cross_up)
        if opposite:
            if (
                self.reverse_on_cross
                and self.in_entry_session(now, symbol)
                and not self.is_flatten_time(now)
            ):
                new_side = "long" if cross_up else "short"
                # 反手止损和首次开仓同一套：2×ATR，不要贴着现价，否则手数会被放大。
                pad = float(stop_pad or 0) or max(abs(close) * 0.005, 1.0)
                new_stop = close - pad if new_side == "long" else close + pad
                return self._open(
                    symbol,
                    now,
                    bar_id,
                    close,
                    new_side,
                    new_stop,
                    short_now,
                    long_now,
                    reverse_from=pos.side,
                )
            return self._close_decision(
                symbol,
                pos,
                now,
                bar_id,
                (
                    f"双均线{'死叉' if cross_down else '金叉'}，"
                    f"平{'多' if pos.side == 'long' else '空'} "
                    f"长均={long_now:.2f}"
                ),
            )

        # 真正触发用上一根已知的跟踪止损；本根新收紧的下一根才参与判定。
        # 反向交叉优先，避免反手被止损抢走。
        judge_stop = prev_stop or float(pos.trail_stop or 0) or long_now
        if self.stop_on_touch and stop_triggered(
            side=pos.side, stop=judge_stop, close=close, high=high, low=low, mode=self.stop_mode
        ):
            return self._close_decision(
                symbol,
                pos,
                now,
                bar_id,
                f"盘中触及跟踪止损 {judge_stop:.2f}，先平",
                stop_price=judge_stop,
            )

        # 短线已回到长线错误一侧（未等到完整交叉判定时的保险）
        if pos.side == "long" and short_now < long_now:
            return self._close_decision(
                symbol,
                pos,
                now,
                bar_id,
                f"多单短均已落到长均下方 {short_now:.2f}<{long_now:.2f}",
            )
        if pos.side == "short" and short_now > long_now:
            return self._close_decision(
                symbol,
                pos,
                now,
                bar_id,
                f"空单短均已升到长均上方 {short_now:.2f}>{long_now:.2f}",
            )

        return StrategyDecision(
            StrategyAction.HOLD,
            symbol,
            (
                f"双均线持有 side={pos.side} "
                f"短{self.short_period}={short_now:.2f} 长{self.long_period}={long_now:.2f}"
            ),
            stop_price=pos.trail_stop or long_now,
            entry_price=pos.entry_price,
        )

    def _atr_stop_pad(self, bars: pd.DataFrame, close: float, *, atr_now: float | None = None) -> float:
        """开仓和反手共用的止损距离：优先 2×ATR，算不出时用价格的千分之五。"""
        if atr_now is None:
            atr_now = float(
                average_true_range(
                    bars["high"], bars["low"], bars["close"], period=self.atr_period
                ).iloc[-1]
            )
        if atr_now and not pd.isna(atr_now) and atr_now > 0:
            return self.atr_stop_mult * atr_now
        return max(abs(close) * 0.005, 1.0)

    def _open(
        self,
        symbol: str,
        now: datetime,
        bar_id: str,
        entry: float,
        side: str,
        stop: float,
        short_now: float,
        long_now: float,
        *,
        reverse_from: str | None = None,
    ) -> StrategyDecision:
        risk = entry - stop if side == "long" else stop - entry
        if risk <= 0 or pd.isna(stop):
            pad = max(abs(entry) * 0.001, 1.0)
            stop = entry - pad if side == "long" else entry + pad
        action = StrategyAction.BUY_OPEN if side == "long" else StrategyAction.SELL_OPEN
        tag = f"{self.short_period}/{self.long_period}"
        if reverse_from:
            text = (
                f"双均线{tag}反手{'多' if side == 'long' else '空'} "
                f"原{reverse_from}→{side} 短={short_now:.2f} 长={long_now:.2f} 止损{stop:.2f}"
            )
        else:
            kind = "金叉" if side == "long" else "死叉"
            text = (
                f"双均线{tag}{kind}做{'多' if side == 'long' else '空'} "
                f"短={short_now:.2f} 长={long_now:.2f} entry={entry:.2f} 止损{stop:.2f}"
            )
        self._pending[symbol] = {"time": now, "stop": stop, "bar_id": bar_id}
        self._signaled_bar[symbol] = bar_id
        if reverse_from:
            self._close_side[symbol] = reverse_from
            pos = self.positions.get(symbol)
            self._close_entry[symbol] = float(pos.entry_price or 0.0) if pos else 0.0
        logger.info("{} {}", symbol, text)
        return StrategyDecision(
            action,
            symbol,
            text,
            stop_price=stop,
            entry_price=entry,
            meta={
                "signal": "dual_ma",
                "bar_id": bar_id,
                "reverse": bool(reverse_from),
                "short_ma": short_now,
                "long_ma": long_now,
            },
        )

    def _close_decision(
        self,
        symbol: str,
        pos: PositionState,
        now: datetime,
        bar_id: str,
        reason: str,
        *,
        stop_price: float | None = None,
        entry_price: float | None = None,
    ) -> StrategyDecision:
        self._pending[symbol] = {"time": now, "bar_id": bar_id}
        self._signaled_bar[symbol] = bar_id
        self._close_side[symbol] = pos.side
        self._close_entry[symbol] = float(entry_price or pos.entry_price or 0.0)
        return StrategyDecision(
            StrategyAction.CLOSE,
            symbol,
            reason,
            stop_price=float(stop_price or pos.trail_stop or pos.initial_stop or 0.0),
            entry_price=entry_price or pos.entry_price,
        )
