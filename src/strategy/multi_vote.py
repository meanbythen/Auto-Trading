"""
MultiVoteStrategy — VnPy 原版 MultiSignalStrategy 严格复刻。

核心逻辑（逐行对齐 VnPy 官方示例策略）：
  1. 三个独立信号组件（CtaSignal 模式）各自返回 -1/0/+1：
     - RsiSignal: RSI(rsi_window) ≥ rsi_long → +1；≤ rsi_short → -1；否则 0
       rsi_long = 50 + rsi_level；rsi_short = 50 - rsi_level
     - CciSignal: CCI(cci_window) ≥ cci_level → +1；≤ -cci_level → -1；否则 0
     - MaSignal: SMA(fast_window) > SMA(slow_window) → +1；< → -1；= → 0
  2. 合成：直接求和（算术，不是投票门槛）。target_pos = rsi + cci + ma，范围 -3 到 +3
     VnPy 原版用 TargetPosTemplate 把 target_pos 作为目标仓位数，
     即 target_pos=3 → 3 手多；target_pos=-2 → 2 手空；target_pos=0 → 平仓。
  3. 无止损（原版就没有，出场靠 target_pos 变化）

跟 multi_factor（加权打分）是两套不同的汇聚机制：
  - multi_factor：均线+唐奇安+布林+SAR 加权求和过阈值
  - multi_vote（VnPy MultiSignal）：RSI+CCI+SMA 直接求和 → 目标仓位

默认参数（VnPy 原版）：
  rsi_window=14, rsi_level=20 → rsi_long=70, rsi_short=30
  cci_window=30, cci_level=10
  fast_window=5, slow_window=20
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pandas as pd
from loguru import logger

from src.indicators.basic import rsi as _rsi
from src.indicators.trend import cci as _cci

from .base import StrategyBase
from .market_state import MarketFilter, trend_params_for_section
from .session_scope import scope_allows, scope_from_cfg
from .types import (
    PositionState,
    StrategyAction,
    StrategyDecision,
    flatten_at_close_from_cfg,
)


def _sma(series: pd.Series, period: int) -> pd.Series:
    return pd.to_numeric(series, errors="coerce").rolling(period).mean()


def _rsi_signal(close: pd.Series, window: int, level: float) -> int:
    """VnPy RsiSignal：返回 -1/0/+1。"""
    rsi_series = _rsi(close, period=window)
    v = float(rsi_series.iloc[-1])
    if pd.isna(v):
        return 0
    rsi_long = 50 + level
    rsi_short = 50 - level
    if v >= rsi_long:
        return 1
    if v <= rsi_short:
        return -1
    return 0


def _cci_signal(high: pd.Series, low: pd.Series, close: pd.Series,
                window: int, level: float) -> int:
    """VnPy CciSignal：返回 -1/0/+1。"""
    cci_series = _cci(high, low, close, period=window)
    v = float(cci_series.iloc[-1])
    if pd.isna(v):
        return 0
    if v >= level:
        return 1
    if v <= -level:
        return -1
    return 0


def _ma_signal(close: pd.Series, fast_window: int, slow_window: int) -> int:
    """VnPy MaSignal：返回 -1/0/+1。"""
    fast = _sma(close, fast_window)
    slow = _sma(close, slow_window)
    f = float(fast.iloc[-1])
    s = float(slow.iloc[-1])
    if pd.isna(f) or pd.isna(s):
        return 0
    if f > s:
        return 1
    if f < s:
        return -1
    return 0


class MultiVoteStrategy(StrategyBase):
    """RSI+CCI+SMA 三指标直接求和（VnPy MultiSignalStrategy 复刻）。"""

    def __init__(self, cfg: dict[str, Any]) -> None:
        super().__init__()
        self.cfg = cfg
        st = cfg.get("strategy", {}) or {}
        box = st.get("multi_vote") or {}
        trade = cfg.get("trade", {}) or {}

        self.timeframe = str(st.get("timeframe", "15"))
        self.trail_timeframe = str(st.get("trail_timeframe") or self.timeframe)
        self.symbols: list[str] = list(st.get("symbols") or [trade.get("symbol", "bu2612")])
        self.volume = int(trade.get("volume", 1))

        # VnPy 原版参数
        self.rsi_window = max(2, int(box.get("rsi_window", 14) or 14))
        self.rsi_level = float(box.get("rsi_level", 20) or 20)
        self.cci_window = max(2, int(box.get("cci_window", 30) or 30))
        self.cci_level = float(box.get("cci_level", 10) or 10)
        self.fast_window = max(2, int(box.get("fast_window", 5) or 5))
        self.slow_window = max(self.fast_window + 1, int(box.get("slow_window", 20) or 20))

        # VnPy 原版无 market_filter
        self.market_filter = MarketFilter(trend_params_for_section(cfg, "multi_vote"))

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
        **kwargs: Any,
    ) -> None:
        # 与其它引擎同一套开仓记账；无计划止损时 stop_in=0，不把成交价写成止损。
        from src.strategy.fills_accounting import atr_from_bars, book_open_fill

        pos = self.positions.setdefault(symbol, PositionState(symbol=symbol))
        pending = self._pending.pop(symbol, None) or {}
        if action in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN):
            side = "long" if action == StrategyAction.BUY_OPEN else "short"
            stop_in = float(
                initial_stop if initial_stop is not None else pending.get("stop") or 0.0
            )
            atr_v = atr_from_bars(kwargs.get("bars"), 14)
            book_open_fill(
                pos,
                side=side,
                price=float(price or 0.0),
                volume=int(volume or 0),
                stop_in=stop_in,
                atr=atr_v,
                atr_mult=2.0,
                pct_fallback=0.005,
                log_ctx=f"symbol={symbol} engine=multi_vote",
            )
            when = pending.get("time") or datetime.now()
            pos.opened_at = when.isoformat(timespec="seconds")
            self._last_entry_bar[symbol] = str(pending.get("bar_id") or "")
        elif action == StrategyAction.CLOSE:
            if not pos.reduce_close(volume):
                if pending:
                    self._pending[symbol] = pending
                return
            self.positions[symbol] = PositionState(symbol=symbol)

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

        need = max(self.rsi_window, self.cci_window, self.slow_window) + 5
        if bars is None or len(bars) < need:
            return StrategyDecision(
                StrategyAction.HOLD, symbol,
                f"K线不足（需要 {need} 根），Multi-Vote 还没算稳",
            )

        close_s = pd.to_numeric(bars["close"], errors="coerce")
        high_s = pd.to_numeric(bars["high"], errors="coerce")
        low_s = pd.to_numeric(bars["low"], errors="coerce")

        rsi_sig = _rsi_signal(close_s, self.rsi_window, self.rsi_level)
        cci_sig = _cci_signal(high_s, low_s, close_s, self.cci_window, self.cci_level)
        ma_sig = _ma_signal(close_s, self.fast_window, self.slow_window)

        target_pos = rsi_sig + cci_sig + ma_sig  # VnPy 原版：算术求和
        # target_pos 范围 -3 到 +3（三指标各 ±1）

        bar = bars.iloc[-1]
        bar_id = str(bar.name)
        close = float(close_s.iloc[-1])

        score = f"RSI={rsi_sig:+d} CCI={cci_sig:+d} SMA={ma_sig:+d} → target_pos={target_pos:+d}"

        if pos.side != "flat" and self.is_flatten_time(now):
            return self._close_decision(
                symbol, pos, now, bar_id, f"收盘清仓，Multi-Vote {pos.side}",
            )

        # ── 持有中：target_pos 反向或归零 → 平仓
        if pos.side != "flat":
            if pos.side == "long" and target_pos <= 0:
                return self._close_decision(
                    symbol, pos, now, bar_id,
                    f"Multi-Vote 多单：target_pos={target_pos:+d}（原>0），{score}",
                )
            if pos.side == "short" and target_pos >= 0:
                return self._close_decision(
                    symbol, pos, now, bar_id,
                    f"Multi-Vote 空单：target_pos={target_pos:+d}（原<0），{score}",
                )
            return StrategyDecision(
                StrategyAction.HOLD, symbol,
                f"Multi-Vote 持有{pos.side} {score}",
                entry_price=pos.entry_price,
            )

        # ── 空仓
        if self.is_flatten_time(now):
            return StrategyDecision(StrategyAction.HOLD, symbol, "收盘清仓时段，不再开新仓")
        if not self.in_entry_session(now, symbol):
            return StrategyDecision(StrategyAction.HOLD, symbol, "非交易时段")
        if self._signaled_bar.get(symbol) == bar_id:
            return StrategyDecision(StrategyAction.HOLD, symbol, "这一根已经处理过 Multi-Vote")

        if target_pos > 0:
            return self._open(symbol, now, bar_id, close, "long", target_pos, score)
        if target_pos < 0:
            return self._open(symbol, now, bar_id, close, "short", target_pos, score)

        return StrategyDecision(StrategyAction.HOLD, symbol, f"Multi-Vote 无方向 {score}")

    def _open(
        self,
        symbol: str,
        now: datetime,
        bar_id: str,
        entry: float,
        side: str,
        target_pos: int,
        score: str,
    ) -> StrategyDecision:
        action = StrategyAction.BUY_OPEN if side == "long" else StrategyAction.SELL_OPEN
        self._pending[symbol] = {"time": now, "bar_id": bar_id}
        self._signaled_bar[symbol] = bar_id
        text = (
            f"Multi-Vote 做{'多' if side == 'long' else '空'} target_pos={target_pos:+d} "
            f"entry={entry:.2f} {score}（无ATR止损，出场靠target_pos反向/归零）"
        )
        logger.info("{} {}", symbol, text)
        return StrategyDecision(
            action, symbol, text, entry_price=entry,
            meta={"signal": "multi_vote", "bar_id": bar_id, "target_pos": target_pos},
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
            StrategyAction.CLOSE, symbol, reason, entry_price=pos.entry_price,
        )
