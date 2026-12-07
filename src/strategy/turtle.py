"""
TurtleStrategy — VnPy 原版 TurtleSignalStrategy 严格复刻。

核心逻辑（逐行对齐 VnPy 官方示例策略）：
  1. Donchian 通道入场：收盘突破 entry_window（默认 20）根的最高点开多，跌破最低点开空
     Donchian 通道出场：exit_window（默认 10）根的低点（多单）或高点（空单）触发平仓
  2. 止损：on_trade 时用成交价 ± 2 × ATR(atr_window=20) 设固定入场止损
     持仓出场取 max(long_stop, Donchian10 低点) 更严的一侧
  3. 四层加仓（原版 send_buy_orders）：
     第1层 entry_up
     第2层 entry_up + 0.5×ATR
     第3层 entry_up + 1.0×ATR
     第4层 entry_up + 1.5×ATR
     【我们 framework 约束】：PositionState 只跟踪单仓位，不支持多层加仓。
     所以只复刻第 1 层，后续加仓条件在入场后自动触发 framework 重跑 evaluate，
     但仓位状态由 PositionState 维护，不会叠加。

保留我们 framework 的增强：session_scope / flatten_at_close / stop_mode（touch/close）。
这些是执行机制，不改变核心信号逻辑。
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


def _donchian_up(high: pd.Series, window: int) -> pd.Series:
    """Donchian 通道上轨 = 前 window 根（不含当前根）的最高点。"""
    return high.shift(1).rolling(window).max()


def _donchian_down(low: pd.Series, window: int) -> pd.Series:
    """Donchian 通道下轨 = 前 window 根（不含当前根）的最低点。"""
    return low.shift(1).rolling(window).min()


class TurtleStrategy(StrategyBase):
    """Donchian 20/10 通道突破 + ATR 2× 固定止损（VnPy TurtleSignalStrategy 复刻）。"""

    def __init__(self, cfg: dict[str, Any]) -> None:
        super().__init__()
        self.cfg = cfg
        st = cfg.get("strategy", {}) or {}
        box = st.get("turtle") or {}
        trade = cfg.get("trade", {}) or {}

        self.timeframe = str(st.get("timeframe", "15"))
        self.trail_timeframe = str(st.get("trail_timeframe") or self.timeframe)
        self.symbols: list[str] = list(st.get("symbols") or [trade.get("symbol", "bu2612")])
        self.volume = int(trade.get("volume", 1))
        self.stop_mode = stop_mode_from_cfg(cfg)
        self.stop_on_touch = self.stop_mode == STOP_MODE_TOUCH

        # VnPy 原版参数
        self.entry_window = max(2, int(box.get("entry_window", 20) or 20))
        self.exit_window = max(2, int(box.get("exit_window", 10) or 10))
        self.atr_window = max(2, int(box.get("atr_window", 20) or 20))
        if self.exit_window >= self.entry_window:
            self.exit_window = max(2, self.entry_window // 2)

        # VnPy 原版不接任何行情过滤
        self.market_filter = MarketFilter(trend_params_for_section(cfg, "turtle"))

        from src.utils.session_clock import flatten_clocks_for_symbol, session_tuples

        live = self.symbols[0] if self.symbols else ""
        self.flatten_times = flatten_clocks_for_symbol(cfg, live)
        self.flatten_at_close = flatten_at_close_from_cfg(
            cfg, box, default=False, follow_global=False
        )
        self.entry_sessions = session_tuples(cfg, live)
        self.session_scope = scope_from_cfg(cfg)

        self.positions: dict[str, PositionState] = {
            s: PositionState(symbol=s) for s in self.symbols
        }
        self._pending: dict[str, dict[str, Any]] = {}
        # VnPy 原版 on_trade 设的入场 ATR 止损
        self._long_stop_init: dict[str, float] = {}
        self._short_stop_init: dict[str, float] = {}
        self._entry_up: dict[str, float] = {}
        self._entry_down: dict[str, float] = {}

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
            # 同方向加仓 → 累加 volume + 加权均价；否则新开仓
            if pos.side == new_side and pos.volume > 0:
                old_cost = pos.entry_price * pos.volume
                pos.volume += volume
                pos.entry_price = (old_cost + price * volume) / pos.volume
            else:
                pos.side = new_side
                pos.volume = volume
                pos.entry_price = price
            when = pending.get("time") or datetime.now()
            pos.opened_at = when.isoformat(timespec="seconds")
            self._last_entry_bar[symbol] = str(pending.get("bar_id") or "")
            # VnPy 原版 on_trade：long_stop = trade.price - 2 × ATR
            atr = float(pending.get("atr") or 0.0)
            if atr <= 0:
                atr = max(abs(price) * 0.005, 1.0)
            if pos.side == "long":
                stop = price - 2.0 * atr
                self._long_stop_init[symbol] = stop
            else:
                stop = price + 2.0 * atr
                self._short_stop_init[symbol] = stop
            pos.initial_stop = stop
            pos.trail_stop = stop
            pos.trail_armed = True
        elif action == StrategyAction.CLOSE:
            if not pos.reduce_close(volume):
                if pending:
                    self._pending[symbol] = pending
                return
            self.positions[symbol] = PositionState(symbol=symbol)
            self._long_stop_init.pop(symbol, None)
            self._short_stop_init.pop(symbol, None)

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
        need = max(self.entry_window, self.atr_window) + 5
        if self.market_filter.enabled:
            need = max(need, self.market_filter.params.need_bars)
        if bars is None or len(bars) < need:
            return StrategyDecision(
                StrategyAction.HOLD, symbol,
                f"K线不足（需要 {need} 根），Turtle 通道还没算稳",
            )

        close_s = pd.to_numeric(bars["close"], errors="coerce")
        high_s = pd.to_numeric(bars["high"], errors="coerce")
        low_s = pd.to_numeric(bars["low"], errors="coerce")

        # VnPy 原版：空仓时 entry 通道才更新；持仓时 exit 通道一直更新
        if pos.side == "flat":
            entry_up = float(_donchian_up(high_s, self.entry_window).iloc[-1])
            entry_down = float(_donchian_down(low_s, self.entry_window).iloc[-1])
            self._entry_up[symbol] = entry_up
            self._entry_down[symbol] = entry_down
        else:
            entry_up = self._entry_up.get(symbol, float(high_s.iloc[-1]))
            entry_down = self._entry_down.get(symbol, float(low_s.iloc[-1]))

        exit_up = float(_donchian_up(high_s, self.exit_window).iloc[-1])
        exit_down = float(_donchian_down(low_s, self.exit_window).iloc[-1])

        atr = float(
            average_true_range(high_s, low_s, close_s, period=self.atr_window).iloc[-1]
        )
        if pd.isna(atr) or atr <= 0:
            atr = max(abs(float(close_s.iloc[-1])) * 0.005, 1.0)

        bar = bars.iloc[-1]
        bar_id = str(bar.name)
        close = float(close_s.iloc[-1])
        high = float(high_s.iloc[-1])
        low = float(low_s.iloc[-1])

        if pd.isna(entry_up) or pd.isna(entry_down) or pd.isna(exit_up) or pd.isna(exit_down):
            return StrategyDecision(StrategyAction.HOLD, symbol, "Turtle 通道尚未稳定")

        if pos.side != "flat" and self.is_flatten_time(now):
            return self._close_decision(
                symbol, pos, now, bar_id, f"收盘清仓，Turtle {pos.side}",
            )

        # ── 持有中
        if pos.side != "flat":
            return self._manage(
                symbol, pos, now, bar_id, close, high, low,
                atr, exit_up, exit_down,
            )

        # ── 空仓等通道突破
        if self.is_flatten_time(now):
            return StrategyDecision(StrategyAction.HOLD, symbol, "收盘清仓时段，不再开新仓")
        if not self.in_entry_session(now, symbol):
            return StrategyDecision(StrategyAction.HOLD, symbol, "非交易时段")
        if self._signaled_bar.get(symbol) == bar_id:
            return StrategyDecision(StrategyAction.HOLD, symbol, "这一根已经处理过 Turtle")

        if close > entry_up:
            return self._open(symbol, now, bar_id, close, "long", entry_up, entry_down, atr)
        if close < entry_down:
            return self._open(symbol, now, bar_id, close, "short", entry_up, entry_down, atr)

        return StrategyDecision(
            StrategyAction.HOLD, symbol,
            (
                f"Turtle 等待突破 Donchian{self.entry_window} "
                f"上轨={entry_up:.2f} 下轨={entry_down:.2f} close={close:.2f} "
                f"ATR={atr:.2f}"
            ),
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
        atr: float,
        exit_up: float,
        exit_down: float,
    ) -> StrategyDecision:
        # VnPy 原版：exit = max(long_stop, Donchian10 低点) 取更严的
        # long_stop 在 on_trade 时设为 成交价 - 2×ATR；我们在 _open 里算好
        long_stop_init = self._long_stop_init.get(symbol, float(pos.initial_stop or 0.0))
        short_stop_init = self._short_stop_init.get(symbol, float(pos.initial_stop or 0.0))

        if pos.side == "long":
            # max(入场ATR止损, Donchian10低点) 更严的一方
            exit_price = max(long_stop_init, exit_down)
        else:
            exit_price = min(short_stop_init, exit_up)

        pos.trail_stop = exit_price
        pos.trail_armed = True

        # 入场 ATR 止损先判（touch 或 close）
        judge_stop = exit_price
        if self.stop_on_touch and stop_triggered(
            side=pos.side, stop=judge_stop, close=close, high=high, low=low, mode=self.stop_mode
        ):
            if pos.side == "long":
                reason = (
                    f"Turtle 多单触及 max(入场ATR止损={long_stop_init:.2f}, "
                    f"Donchian{self.exit_window}低点={exit_down:.2f})={exit_price:.2f}"
                )
            else:
                reason = (
                    f"Turtle 空单触及 min(入场ATR止损={short_stop_init:.2f}, "
                    f"Donchian{self.exit_window}高点={exit_up:.2f})={exit_price:.2f}"
                )
            return self._close_decision(symbol, pos, now, bar_id, reason, stop_price=judge_stop)

        if pos.side == "long" and close < judge_stop:
            return self._close_decision(
                symbol, pos, now, bar_id,
                f"Turtle 多单收盘跌破出场线 {judge_stop:.2f}",
                stop_price=judge_stop,
            )
        if pos.side == "short" and close > judge_stop:
            return self._close_decision(
                symbol, pos, now, bar_id,
                f"Turtle 空单收盘升破出场线 {judge_stop:.2f}",
                stop_price=judge_stop,
            )

        return StrategyDecision(
            StrategyAction.HOLD, symbol,
            (
                f"Turtle 持有{pos.side} 出场线={exit_price:.2f} "
                f"(ATR止损={long_stop_init if pos.side == 'long' else short_stop_init:.2f}, "
                f"Donchian{self.exit_window}={'低点' if pos.side == 'long' else '高点'}="
                f"{exit_down if pos.side == 'long' else exit_up:.2f})"
            ),
            stop_price=judge_stop, entry_price=pos.entry_price,
        )

    def _open(
        self,
        symbol: str,
        now: datetime,
        bar_id: str,
        entry: float,
        side: str,
        entry_up: float,
        entry_down: float,
        atr: float,
    ) -> StrategyDecision:
        action = StrategyAction.BUY_OPEN if side == "long" else StrategyAction.SELL_OPEN
        # VnPy 原版 on_trade 设止损 = 成交价 ± 2 × ATR
        init_stop = (entry - 2.0 * atr) if side == "long" else (entry + 2.0 * atr)
        self._pending[symbol] = {"time": now, "stop": init_stop, "bar_id": bar_id, "atr": atr}
        self._signaled_bar[symbol] = bar_id
        text = (
            f"Turtle Donchian{self.entry_window} {'上轨' if side == 'long' else '下轨'}突破"
            f"做{'多' if side == 'long' else '空'} entry={entry:.2f} "
            f"入场ATR止损={init_stop:.2f} exit_window={self.exit_window} ATR={atr:.2f}"
        )
        logger.info("{} {}", symbol, text)
        return StrategyDecision(
            action, symbol, text,
            stop_price=init_stop, entry_price=entry,
            meta={"signal": "turtle", "bar_id": bar_id, "atr": atr},
        )

    def _close_decision(
        self,
        symbol: str,
        pos: PositionState,
        now: datetime,
        bar_id: str,
        reason: str,
        stop_price: float | None = None,
    ) -> StrategyDecision:
        self._pending[symbol] = {"time": now, "bar_id": bar_id}
        self._signaled_bar[symbol] = bar_id
        return StrategyDecision(
            StrategyAction.CLOSE, symbol, reason,
            stop_price=stop_price if stop_price is not None else (pos.trail_stop or pos.initial_stop),
            entry_price=pos.entry_price,
        )
