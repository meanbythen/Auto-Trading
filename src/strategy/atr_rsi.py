"""
AtrRsiStrategy — VnPy 经典 RSI 超买超卖 + ATR trailing 止损。

原版逻辑（VnPy 示例策略 AtrRsiStrategy）：
  1. RSI 低于 oversold 阈值开多，高于 overbought 阈值开空
  2. ATR trailing 止损：多单止损 = 最高价 − ATR×mult；空单反之
  3. 默认 80 超买 / 20 超卖；常用 14 周期 RSI；ATR×2 trailing

跟我们现有策略的区别：
  - 不是趋势跟随，是**反转/均值回归**逻辑（RSI 从极端回升才开仓）
  - 没有 Donchian/EMA 突破，纯指标阈值触发
  - RSI 从极值回归时才有信号——RSI 一直很低/很高但不回弹，不会开仓

注意：RSI 超买超卖在震荡市表现好，强趋势里 RSI 会长期在极值附近，
容易被"RSI 一直超买就不断反手做空"反复打脸。所以 VnPy 原版建议
只在日线或更长周期用，或者加趋势过滤。我们默认开 ADX 闸门。

参数：
  rsi_period / oversold / overbought  RSI 周期和阈值（14 / 20 / 80）
  rsi_confirm  RSI 从极值回升多少才算"反转确认"（默认 2，即 RSI 从 18 升到 22）
  atr_period / atr_mult  ATR trailing 止损
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pandas as pd
from loguru import logger

from src.indicators.basic import rsi as _rsi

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


def _rsi_series(close: pd.Series, period: int) -> pd.Series:
    """RMA 平滑的 RSI，口径跟 src/indicators/basic.rsi 一致。"""
    return _rsi(close, period=period)


class AtrRsiStrategy(StrategyBase):
    """RSI 超买超卖反转 + ATR trailing 止损。"""

    def __init__(self, cfg: dict[str, Any]) -> None:
        super().__init__()
        self.cfg = cfg
        st = cfg.get("strategy", {}) or {}
        box = st.get("atr_rsi") or {}
        trade = cfg.get("trade", {}) or {}

        self.timeframe = str(st.get("timeframe", "15"))
        self.trail_timeframe = str(st.get("trail_timeframe") or self.timeframe)
        self.symbols: list[str] = list(st.get("symbols") or [trade.get("symbol", "bu2612")])
        self.volume = int(trade.get("volume", 1))
        self.stop_mode = stop_mode_from_cfg(cfg)
        self.stop_on_touch = self.stop_mode == STOP_MODE_TOUCH

        # RSI 参数
        self.rsi_period = max(2, int(box.get("rsi_period", 14) or 14))
        self.oversold = float(box.get("oversold", 20) or 20)
        self.overbought = float(box.get("overbought", 80) or 80)
        # RSI 从极值回升多少才算"反转确认"。
        # 默认 2：多单要求 RSI 从 <oversold 回升到 >oversold+2（从 18 回到 22）。
        # 0 表示极值本身就算触发（更激进）。
        try:
            self.rsi_confirm = max(0.0, float(box.get("rsi_confirm", 2.0) or 2.0))
        except (TypeError, ValueError):
            self.rsi_confirm = 2.0

        # ATR trailing
        self.atr_period = max(2, int(box.get("atr_period", 14) or 14))
        self.atr_mult = float(box.get("atr_mult", 2.0) or 2.0)
        if self.atr_mult <= 0:
            self.atr_mult = 2.0

        # RSI 反转天生怕趋势——RSI 在强趋势里会长期粘在极值附近。
        # 默认开启 ADX/ATR 闸门，震荡才开仓。
        self.market_filter = MarketFilter(trend_params_for_section(cfg, "atr_rsi"))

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
        from src.strategy.fill_accounting import book_open_fill

        pos = self.positions.setdefault(symbol, PositionState(symbol=symbol))
        pending = self._pending.pop(symbol, None) or {}
        if action in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN):
            side = "long" if action == StrategyAction.BUY_OPEN else "short"
            stop_in = float(initial_stop if initial_stop is not None else pending.get("stop") or price)
            book_open_fill(
                pos,
                side=side,
                price=float(price or 0.0),
                volume=int(volume or 0),
                stop_in=stop_in,
                atr=None,
                atr_mult=float(getattr(self, "atr_multiplier", 2.0) or 2.0),
                log_ctx=f"symbol={symbol} engine=atr_rsi",
            )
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
        need = max(self.rsi_period, self.atr_period) + 5
        if self.market_filter.enabled:
            need = max(need, self.market_filter.params.need_bars)
        if bars is None or len(bars) < need:
            return StrategyDecision(
                StrategyAction.HOLD,
                symbol,
                f"K线不足，算不出 RSI{self.rsi_period} (需要 {need} 根)",
            )

        close_s = pd.to_numeric(bars["close"], errors="coerce")
        high_s = pd.to_numeric(bars["high"], errors="coerce")
        low_s = pd.to_numeric(bars["low"], errors="coerce")

        rsi = _rsi_series(close_s, self.rsi_period)
        if pd.isna(rsi.iloc[-1]) or pd.isna(rsi.iloc[-2]):
            return StrategyDecision(StrategyAction.HOLD, symbol, "RSI 还没算稳")

        rsi_now = float(rsi.iloc[-1])
        rsi_prev = float(rsi.iloc[-2])

        atr = float(
            average_true_range(high_s, low_s, close_s, period=self.atr_period).iloc[-1]
        )
        if pd.isna(atr) or atr <= 0:
            atr = max(abs(float(close_s.iloc[-1])) * 0.005, 1.0)
        stop_pad = self.atr_mult * atr

        bar = bars.iloc[-1]
        bar_id = str(bar.name)
        close = float(close_s.iloc[-1])
        high = float(high_s.iloc[-1])
        low = float(low_s.iloc[-1])

        if pos.side != "flat" and self.is_flatten_time(now):
            return self._close_decision(
                symbol, pos, now, bar_id,
                f"收盘清仓，ATR-RSI {pos.side}",
            )

        # ── 持有中：ATR trailing + RSI 反向极值触发平仓
        if pos.side != "flat":
            return self._manage(
                symbol, pos, now, bar_id, close, high, low,
                rsi_now, rsi_prev, stop_pad,
            )

        # ── 空仓等 RSI 反转
        if self.is_flatten_time(now):
            return StrategyDecision(StrategyAction.HOLD, symbol, "收盘清仓时段，不再开新仓")
        if not self.in_entry_session(now, symbol):
            return StrategyDecision(StrategyAction.HOLD, symbol, "非交易时段")
        if self._signaled_bar.get(symbol) == bar_id:
            return StrategyDecision(StrategyAction.HOLD, symbol, "这一根已经处理过 ATR-RSI")

        state = self.market_filter.check(bars)
        if not state.ok:
            return StrategyDecision(
                StrategyAction.HOLD,
                symbol,
                f"行情不匹配（RSI 反转怕趋势）：{state.reason}",
            )

        # 多单触发：RSI 从 oversold 以下回升到 oversold+confirm 以上
        long_armed = rsi_prev < self.oversold
        long_fire = rsi_now > self.oversold + self.rsi_confirm
        # 空单触发：RSI 从 overbought 以上下落到 overbought-confirm 以下
        short_armed = rsi_prev > self.overbought
        short_fire = rsi_now < self.overbought - self.rsi_confirm

        if long_armed and long_fire:
            stop = close - stop_pad
            return self._open(symbol, now, bar_id, close, "long", stop, rsi_now)
        if short_armed and short_fire:
            stop = close + stop_pad
            return self._open(symbol, now, bar_id, close, "short", stop, rsi_now)

        hint = f"RSI{self.rsi_period}={rsi_now:.1f} (prev={rsi_prev:.1f})"
        if long_armed and not long_fire:
            hint += f" 超卖区等回升到>{self.oversold + self.rsi_confirm:.1f}"
        elif short_armed and not short_fire:
            hint += f" 超买区等下落到<{self.overbought - self.rsi_confirm:.1f}"
        elif rsi_now < self.oversold:
            hint += " 已超卖，等回升确认"
        elif rsi_now > self.overbought:
            hint += " 已超买，等下落确认"
        return StrategyDecision(
            StrategyAction.HOLD, symbol,
            hint + f" {state.describe()}",
            stop_price=close - stop_pad,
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
        rsi_now: float,
        rsi_prev: float,
        stop_pad: float,
    ) -> StrategyDecision:
        # 更新极值 + ATR trailing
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

        prev_stop = float(pos.trail_stop or pos.initial_stop or 0.0)
        if pos.side == "long":
            pos.trail_stop = max(prev_stop, new_stop)
        else:
            pos.trail_stop = min(prev_stop, new_stop)
        pos.trail_armed = True

        judge_stop = prev_stop or float(pos.trail_stop or 0)
        if self.stop_on_touch and stop_triggered(
            side=pos.side, stop=judge_stop, close=close, high=high, low=low, mode=self.stop_mode
        ):
            return self._close_decision(
                symbol, pos, now, bar_id,
                f"ATR-RSI trailing 止损 {judge_stop:.2f}",
                stop_price=judge_stop,
            )

        # RSI 反向极值：多单时 RSI 从上往下穿 overbought，说明超买了
        if pos.side == "long" and rsi_now > self.overbought and rsi_prev <= self.overbought:
            return self._close_decision(
                symbol, pos, now, bar_id,
                f"RSI={rsi_now:.1f} 穿超买 {self.overbought}，平多",
            )
        if pos.side == "short" and rsi_now < self.oversold and rsi_prev >= self.oversold:
            return self._close_decision(
                symbol, pos, now, bar_id,
                f"RSI={rsi_now:.1f} 穿超卖 {self.oversold}，平空",
            )

        return StrategyDecision(
            StrategyAction.HOLD, symbol,
            (
                f"ATR-RSI 持有{pos.side} trail={pos.trail_stop:.2f} "
                f"RSI{self.rsi_period}={rsi_now:.1f}"
            ),
            stop_price=pos.trail_stop, entry_price=pos.entry_price,
        )

    def _open(
        self,
        symbol: str,
        now: datetime,
        bar_id: str,
        entry: float,
        side: str,
        stop: float,
        rsi_now: float,
    ) -> StrategyDecision:
        risk = abs(entry - stop)
        if risk <= 0:
            pad = max(abs(entry) * 0.001, 1.0)
            stop = entry - pad if side == "long" else entry + pad
        action = StrategyAction.BUY_OPEN if side == "long" else StrategyAction.SELL_OPEN
        self._pending[symbol] = {"time": now, "stop": stop, "bar_id": bar_id}
        self._signaled_bar[symbol] = bar_id
        direction = "回升" if side == "long" else "下落"
        hint = "超卖" if side == "long" else "超买"
        text = (
            f"ATR-RSI {hint}后{direction}确认做{'多' if side == 'long' else '空'} "
            f"RSI={rsi_now:.1f} entry={entry:.2f} 止损={stop:.2f}"
        )
        logger.info("{} {}", symbol, text)
        return StrategyDecision(
            action, symbol, text,
            stop_price=stop, entry_price=entry,
            meta={"signal": "atr_rsi", "bar_id": bar_id, "rsi": rsi_now},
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
