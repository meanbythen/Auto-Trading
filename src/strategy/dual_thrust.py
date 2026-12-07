"""
DualThrustStrategy — VnPy 经典唐奇安不对称振幅突破。

原版逻辑（A. W. 琼斯发明，VnPy 示例策略 DualThrustStrategy）：
  1. 前一交易日（或前 N 根）的高低点 close/高低点 range
  2. 上轨 = 前高 + K×range
  3. 下轨 = 前低 - K×range
  4. 多空各自有自己的 K 值（K1/K2），因此「不对称」
  5. 收盘突破上轨开多，ATR trailing 止损；反之开空

跟 trend_follow（Donchian N 根对称高低点）的区别：
  DualThrust 用「昨日振幅 × 系数」做阈值，不是 Donchian 通道回看 N 根的极值。
  这让震荡市更容易被触发，也让多空阈值可以不对称。

参数：
  k_up / k_down  上下轨不对称系数（默认 0.5 / 0.5，原版常用 0.5 / 0.3）
  n  回看多少根 K 线算高低点（默认 1 = 前一根）
  atr_period / atr_mult  ATR trailing 止损
  market_filter  公共 ADX/ATR 行情闸门
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pandas as pd
from loguru import logger

from .base import StrategyBase
from .indicators import average_true_range
from .market_state import MarketFilter, trend_params_for_section
from .session_scope import scope_allows, scope_from_cfg
from .types import (
    STOP_MODE_TOUCH,
    PositionState,
    StrategyAction,
    StrategyDecision,
    flatten_at_close_from_cfg,
    stop_mode_from_cfg,
    stop_triggered,
)


class DualThrustStrategy(StrategyBase):
    """唐奇安不对称振幅突破 + ATR trailing 止损。"""

    def __init__(self, cfg: dict[str, Any]) -> None:
        super().__init__()
        self.cfg = cfg
        st = cfg.get("strategy", {}) or {}
        box = st.get("dual_thrust") or {}
        trade = cfg.get("trade", {}) or {}

        self.timeframe = str(st.get("timeframe", "15"))
        self.trail_timeframe = str(st.get("trail_timeframe") or self.timeframe)
        self.symbols: list[str] = list(st.get("symbols") or [trade.get("symbol", "bu2612")])
        self.volume = int(trade.get("volume", 1))
        self.stop_mode = stop_mode_from_cfg(cfg)
        self.stop_on_touch = self.stop_mode == STOP_MODE_TOUCH

        # DualThrust 核心参数：上下轨不对称系数。
        # 原版常用 K1=0.5 / K2=0.3（多单更严，空单更松）。默认对称 0.5 / 0.5。
        self.k_up = float(box.get("k_up", 0.5) or 0.5)
        self.k_down = float(box.get("k_down", 0.5) or 0.5)
        # 回看多少根 K 线算 reference high/low/close。
        # 日线取 1 = 昨天；分钟线取 N 根（默认 48 根 ≈ 前一交易日的 15m K 线）。
        try:
            self.reference_bars = max(1, int(box.get("reference_bars", 48) or 48))
        except (TypeError, ValueError):
            self.reference_bars = 48

        # ATR trailing 止损
        self.atr_period = max(2, int(box.get("atr_period", 14) or 14))
        self.atr_mult = float(box.get("atr_mult", 2.0) or 2.0)
        if self.atr_mult <= 0:
            self.atr_mult = 2.0

        self.market_filter = MarketFilter(trend_params_for_section(cfg, "dual_thrust"))

        from src.utils.session_clock import flatten_clocks_for_symbol, session_tuples

        live = self.symbols[0] if self.symbols else ""
        self.flatten_times = flatten_clocks_for_symbol(cfg, live)
        self.flatten_at_close = flatten_at_close_from_cfg(
            cfg, box, default=True, follow_global=True
        )
        self.entry_sessions = session_tuples(cfg, live)
        self.session_scope = scope_from_cfg(cfg)

        self.positions: dict[str, PositionState] = {
            s: PositionState(symbol=s) for s in self.symbols
        }
        self._pending: dict[str, dict[str, Any]] = {}
        self._extreme: dict[str, float] = {}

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
        pos = self.positions.setdefault(symbol, PositionState(symbol=symbol))
        pending = self._pending.pop(symbol, None) or {}
        if action in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN):
            new_side = "long" if action == StrategyAction.BUY_OPEN else "short"
            if pos.side == new_side and pos.volume > 0:
                old_cost = pos.entry_price * pos.volume
                pos.volume += volume
                pos.entry_price = (old_cost + price * volume) / pos.volume
            else:
                pos.side = new_side
                pos.volume = volume
                pos.entry_price = price
            stop = float(initial_stop if initial_stop is not None else pending.get("stop") or price)
            pos.initial_stop = stop
            pos.trail_stop = stop
            pos.trail_armed = True
            when = pending.get("time") or datetime.now()
            pos.opened_at = when.isoformat(timespec="seconds")
            self._last_entry_bar[symbol] = str(pending.get("bar_id") or "")
            self._extreme[symbol] = price
        elif action == StrategyAction.CLOSE:
            if not pos.reduce_close(volume):
                if pending:
                    self._pending[symbol] = pending
                return
            self.positions[symbol] = PositionState(symbol=symbol)
            self._extreme.pop(symbol, None)

    def evaluate(
        self,
        symbol: str,
        bars: pd.DataFrame,
        now: datetime | None = None,
        trail_bars: pd.DataFrame | None = None,
    ) -> StrategyDecision:
        _ = trail_bars
        now = now or datetime.now()
        pos = self.positions.setdefault(symbol, PositionState(symbol=symbol))
        need = self.reference_bars + 2
        if self.market_filter.enabled:
            need = max(need, self.market_filter.params.need_bars)
        if bars is None or len(bars) < need:
            return StrategyDecision(
                StrategyAction.HOLD,
                symbol,
                f"K线不足，算不出 DualThrust（需要 {need} 根）",
            )
        if "close" not in bars.columns:
            return StrategyDecision(StrategyAction.HOLD, symbol, "K线没有收盘价")

        close_s = pd.to_numeric(bars["close"], errors="coerce")
        high_s = pd.to_numeric(bars["high"], errors="coerce")
        low_s = pd.to_numeric(bars["low"], errors="coerce")

        # reference = 前 reference_bars 根（不含当前根）
        ref_high = float(high_s.iloc[-self.reference_bars - 1 : -1].max())
        ref_low = float(low_s.iloc[-self.reference_bars - 1 : -1].min())
        ref_range = ref_high - ref_low
        if ref_range <= 0 or pd.isna(ref_range):
            return StrategyDecision(
                StrategyAction.HOLD,
                symbol,
                f"参考振幅异常 range={ref_range:.4f}，跳过",
            )

        # DualThrust 核心：上下轨 = 前高/低 ± K × range
        upper = ref_high + self.k_up * ref_range
        lower = ref_low - self.k_down * ref_range

        bar = bars.iloc[-1]
        bar_id = str(bar.name)
        close = float(close_s.iloc[-1])
        high = float(high_s.iloc[-1])
        low = float(low_s.iloc[-1])

        # ATR trailing 止损参考
        atr = float(
            average_true_range(high_s, low_s, close_s, period=self.atr_period).iloc[-1]
        )
        if pd.isna(atr) or atr <= 0:
            atr = max(abs(close) * 0.005, 1.0)
        stop_pad = self.atr_mult * atr

        if pos.side != "flat" and self.is_flatten_time(now):
            return self._close_decision(
                symbol,
                pos,
                now,
                bar_id,
                f"收盘清仓，DualThrust {pos.side}",
            )

        # ── 持有中管理：ATR trailing + 反向阈值突破
        if pos.side != "flat":
            return self._manage(
                symbol, pos, now, bar_id, close, high, low,
                upper, lower, stop_pad,
            )

        # ── 空仓等突破
        if self.is_flatten_time(now):
            return StrategyDecision(StrategyAction.HOLD, symbol, "收盘清仓时段，不再开新仓")
        if not self.in_entry_session(now, symbol):
            return StrategyDecision(StrategyAction.HOLD, symbol, "非交易时段")
        if self._signaled_bar.get(symbol) == bar_id:
            return StrategyDecision(StrategyAction.HOLD, symbol, "这一根已经处理过 DualThrust")

        state = self.market_filter.check(bars)
        if not state.ok:
            return StrategyDecision(
                StrategyAction.HOLD,
                symbol,
                f"行情不匹配：{state.reason}",
                stop_price=upper if close > ref_high else lower,
            )

        # 收盘突破上轨 → 做多；跌破下轨 → 做空
        if close > upper:
            stop = close - stop_pad
            return self._open(symbol, now, bar_id, close, "long", stop, upper, lower)
        if close < lower:
            stop = close + stop_pad
            return self._open(symbol, now, bar_id, close, "short", stop, upper, lower)

        return StrategyDecision(
            StrategyAction.HOLD,
            symbol,
            (
                f"DualThrust 等待突破 上轨={upper:.2f} 下轨={lower:.2f} "
                f"close={close:.2f} range={ref_range:.2f} {state.describe()}"
            ),
            stop_price=upper if close > ref_high else lower,
        )

    def _manage(
        self,
        symbol: str,
        pos: PositionState,
        now: datetime,
        bar_id: str,
        close: float,
        high: float,
        low: float,
        upper: float,
        lower: float,
        stop_pad: float,
    ) -> StrategyDecision:
        # 更新持仓极值
        extreme = self._extreme.get(symbol)
        if extreme is None:
            extreme = close
        if pos.side == "long":
            extreme = max(extreme, high)
            new_stop = extreme - stop_pad
        else:
            extreme = min(extreme, low)
            new_stop = extreme + stop_pad
        self._extreme[symbol] = extreme

        # 只往有利方向收紧
        prev_stop = float(pos.trail_stop or pos.initial_stop or 0.0)
        if pos.side == "long":
            pos.trail_stop = max(prev_stop, new_stop)
        else:
            pos.trail_stop = min(prev_stop, new_stop)
        pos.trail_armed = True

        # 止损触发
        judge_stop = prev_stop or float(pos.trail_stop or 0)
        if self.stop_on_touch and stop_triggered(
            side=pos.side, stop=judge_stop, close=close, high=high, low=low, mode=self.stop_mode
        ):
            return self._close_decision(
                symbol, pos, now, bar_id,
                f"DualThrust ATR trailing 止损 {judge_stop:.2f}",
                stop_price=judge_stop,
            )

        # 反向阈值突破（多单穿下轨平多；空单穿上轨平空）
        if pos.side == "long" and close < lower:
            return self._close_decision(
                symbol, pos, now, bar_id,
                f"DualThrust 跌破下轨 {lower:.2f}，平多",
            )
        if pos.side == "short" and close > upper:
            return self._close_decision(
                symbol, pos, now, bar_id,
                f"DualThrust 突破上轨 {upper:.2f}，平空",
            )

        return StrategyDecision(
            StrategyAction.HOLD,
            symbol,
            (
                f"DualThrust 持有{pos.side} trail={pos.trail_stop:.2f} "
                f"上轨={upper:.2f} 下轨={lower:.2f}"
            ),
            stop_price=pos.trail_stop,
            entry_price=pos.entry_price,
        )

    def _open(
        self,
        symbol: str,
        now: datetime,
        bar_id: str,
        entry: float,
        side: str,
        stop: float,
        upper: float,
        lower: float,
    ) -> StrategyDecision:
        risk = abs(entry - stop)
        if risk <= 0:
            pad = max(abs(entry) * 0.001, 1.0)
            stop = entry - pad if side == "long" else entry + pad
        action = StrategyAction.BUY_OPEN if side == "long" else StrategyAction.SELL_OPEN
        self._pending[symbol] = {"time": now, "stop": stop, "bar_id": bar_id}
        self._signaled_bar[symbol] = bar_id
        text = (
            f"DualThrust {'突破上轨' if side == 'long' else '跌破下轨'}做{'多' if side == 'long' else '空'} "
            f"entry={entry:.2f} 止损={stop:.2f} "
            f"上轨={upper:.2f} 下轨={lower:.2f}"
        )
        logger.info("{} {}", symbol, text)
        return StrategyDecision(
            action, symbol, text,
            stop_price=stop, entry_price=entry,
            meta={
                "signal": "dual_thrust", "bar_id": bar_id,
                "upper": upper, "lower": lower,
            },
        )

    def _close_decision(
        self,
        symbol: str,
        pos: PositionState,
        now: datetime,
        bar_id: str,
        reason: str,
    ) -> StrategyDecision:
        self._pending[symbol] = {"time": now, "bar_id": bar_id}
        self._signaled_bar[symbol] = bar_id
        return StrategyDecision(
            StrategyAction.CLOSE, symbol, reason,
            stop_price=pos.trail_stop or pos.initial_stop,
            entry_price=pos.entry_price,
        )
