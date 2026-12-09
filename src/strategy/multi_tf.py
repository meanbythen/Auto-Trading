"""
MultiTimeframeStrategy — VnPy 原版 MultiTimeframeStrategy 严格复刻。

核心逻辑（逐行对齐 VnPy 官方示例策略）：
  1. 大周期（15min）定方向：SMA(fast_window=5) vs SMA(slow_window=20)
     fast > slow → ma_trend = +1（只做多）
     fast < slow → ma_trend = -1（只做空）
  2. 小周期（5min）入场：
     ma_trend > 0 且 RSI(rsi_window=14) ≥ (50 + rsi_signal=20) = 70 → 开多
     ma_trend < 0 且 RSI ≤ 30 → 开空
  3. 出场：
     多单：ma_trend 翻负 OR RSI < 50 → 平仓
     空单：ma_trend 翻正 OR RSI > 50 → 平仓
  4. 默认参数（VnPy 原版）：rsi_window=14, rsi_signal=20, fast_window=5, slow_window=20, fixed_size=1

原版没有：ATR 止损（完全无止损逻辑，出场靠 RSI 和方向反转）、
趋势过滤/行情闸门。严格复刻就不接。

参数映射到我们 framework：
  timeframe（小周期，信号周期）= 5
  trail_timeframe（大周期，趋势周期）= 15
  multi_tf.fast_window / slow_window  → 大周期 SMA
  multi_tf.rsi_window / rsi_signal  → 小周期 RSI
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import numpy as np
import pandas as pd
from loguru import logger

from .base import StrategyBase
from .incremental import WilderRSI
from .session_scope import scope_allows, scope_from_cfg
from .types import (
    STOP_MODE_TOUCH,
    PositionState,
    StrategyAction,
    StrategyDecision,
    flatten_at_close_from_cfg,
    stop_mode_from_cfg,
)


def _sma(series: pd.Series, period: int) -> float:
    vals = pd.to_numeric(series, errors="coerce").rolling(period).mean()
    last = vals.iloc[-1]
    return float(last) if pd.notna(last) else float("nan")


class MultiTimeframeStrategy(StrategyBase):
    """大周期 SMA 定方向 + 小周期 RSI 阈值入场（VnPy MultiTimeframeStrategy 复刻）。"""

    def __init__(self, cfg: dict[str, Any]) -> None:
        super().__init__()
        self.cfg = cfg
        st = cfg.get("strategy", {}) or {}
        box = st.get("multi_tf") or {}
        trade = cfg.get("trade", {}) or {}

        # VnPy 原版：信号周期 5min，趋势周期 15min
        self.timeframe = str(st.get("timeframe", "5"))
        self.trail_timeframe = str(st.get("trail_timeframe") or "15")
        self.symbols: list[str] = list(st.get("symbols") or [trade.get("symbol", "bu2612")])
        self.volume = int(trade.get("volume", 1))
        self.stop_mode = stop_mode_from_cfg(cfg)
        self.stop_on_touch = self.stop_mode == STOP_MODE_TOUCH

        # VnPy 原版参数
        self.fast_window = max(2, int(box.get("fast_window", 5) or 5))
        self.slow_window = max(self.fast_window + 1, int(box.get("slow_window", 20) or 20))
        self.rsi_window = max(2, int(box.get("rsi_window", 14) or 14))
        self.rsi_signal = float(box.get("rsi_signal", 20) or 20)
        if self.rsi_signal < 0:
            self.rsi_signal = 20

        # VnPy 原版没有 market_filter
        from src.strategy.market_state import MarketFilter, trend_params_for_section
        self.market_filter = MarketFilter(trend_params_for_section(cfg, "multi_tf"))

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
        self._ma_trend: dict[str, int] = {}
        # RSI 逐根增量：只保留 O(1) 状态，避免每根拿整段历史重算 rolling+ewm。
        self._rsi_state: dict[str, WilderRSI] = {}
        self._rsi_seen: dict[str, int] = {}
        self._rsi_last_ts: dict[str, Any] = {}

    def _rsi_last(self, symbol: str, bars: pd.DataFrame) -> float:
        """当前窗口最后一根的 RSI。状态能续算就增量，不能就整段重算。"""
        closes = pd.to_numeric(bars["close"], errors="coerce")
        state = self._rsi_state.get(symbol)
        seen = self._rsi_seen.get(symbol, 0)
        head_ok = (
            state is not None
            and 0 < seen <= len(bars)
            and bars.index[seen - 1] == self._rsi_last_ts.get(symbol)
        )
        if head_ok:
            patch = closes.iloc[seen:].to_numpy(dtype=float)
            if np.isfinite(patch).all():
                for value in patch:
                    state.update(value)
                self._rsi_seen[symbol] = len(bars)
                self._rsi_last_ts[symbol] = bars.index[-1]
                return float("nan") if state.value is None else float(state.value)
        state = WilderRSI(self.rsi_window)
        state.seed(closes.to_numpy(dtype=float))
        self._rsi_state[symbol] = state
        self._rsi_seen[symbol] = len(bars)
        self._rsi_last_ts[symbol] = bars.index[-1]
        return float("nan") if state.value is None else float(state.value)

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
                log_ctx=f"symbol={symbol} engine=multi_tf",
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
        """VnPy 原版逻辑：
          - trail_bars（大周期）算 SMA fast/slow → ma_trend
          - bars（小周期）算 RSI
        """
        now = now or datetime.now()
        pos = self.positions.setdefault(symbol, PositionState(symbol=symbol))

        # 大周期算方向
        ma_trend = 0
        if trail_bars is not None and len(trail_bars) >= self.slow_window + 2:
            trail_close = pd.to_numeric(trail_bars["close"], errors="coerce")
            fast_ma = _sma(trail_close.tail(self.fast_window), self.fast_window)
            slow_ma = _sma(trail_close.tail(self.slow_window), self.slow_window)
            if not (pd.isna(fast_ma) or pd.isna(slow_ma)):
                ma_trend = 1 if fast_ma > slow_ma else -1
        self._ma_trend[symbol] = ma_trend

        # 小周期 RSI
        need = self.rsi_window + 5
        if bars is None or len(bars) < need:
            return StrategyDecision(
                StrategyAction.HOLD, symbol, f"K线不足（需要 {need} 根），Multi-TF 还没算稳",
            )
        rsi = self._rsi_last(symbol, bars)
        if pd.isna(rsi):
            return StrategyDecision(StrategyAction.HOLD, symbol, "RSI 还没算稳")

        bar = bars.iloc[-1]
        bar_id = str(bar.name)
        close = float(bar["close"])

        if ma_trend == 0:
            return StrategyDecision(
                StrategyAction.HOLD, symbol,
                f"大周期 SMA{self.fast_window}/{self.slow_window} 还没定方向",
            )

        if pos.side != "flat" and self.is_flatten_time(now):
            return self._close_decision(
                symbol, pos, now, bar_id, f"收盘清仓，Multi-TF {pos.side}",
            )

        # ── 持有中出场
        if pos.side != "flat":
            return self._manage(symbol, pos, now, bar_id, ma_trend, rsi)

        # ── 空仓
        if self.is_flatten_time(now):
            return StrategyDecision(StrategyAction.HOLD, symbol, "收盘清仓时段，不再开新仓")
        if not self.in_entry_session(now, symbol):
            return StrategyDecision(StrategyAction.HOLD, symbol, "非交易时段")
        if self._signaled_bar.get(symbol) == bar_id:
            return StrategyDecision(StrategyAction.HOLD, symbol, "这一根已经处理过 Multi-TF")

        rsi_long = 50 + self.rsi_signal
        rsi_short = 50 - self.rsi_signal

        if ma_trend > 0 and rsi >= rsi_long:
            return self._open(symbol, now, bar_id, close, "long", ma_trend, rsi, rsi_long, rsi_short)
        if ma_trend < 0 and rsi <= rsi_short:
            return self._open(symbol, now, bar_id, close, "short", ma_trend, rsi, rsi_long, rsi_short)

        hint = f"ma_trend={ma_trend} RSI{self.rsi_window}={rsi:.1f}"
        if ma_trend > 0 and rsi < rsi_long:
            hint += f" 等 RSI≥{rsi_long:.1f}"
        elif ma_trend < 0 and rsi > rsi_short:
            hint += f" 等 RSI≤{rsi_short:.1f}"
        return StrategyDecision(StrategyAction.HOLD, symbol, hint)

    def _manage(
        self,
        symbol: str,
        pos: PositionState,
        now: datetime,
        bar_id: str,
        ma_trend: int,
        rsi: float,
    ) -> StrategyDecision:
        # VnPy 原版出场：
        # 多单：ma_trend 翻负 OR RSI < 50
        # 空单：ma_trend 翻正 OR RSI > 50
        if pos.side == "long":
            if ma_trend < 0:
                return self._close_decision(
                    symbol, pos, now, bar_id,
                    f"Multi-TF 多单：大周期方向翻负（ma_trend={ma_trend}）",
                )
            if rsi < 50:
                return self._close_decision(
                    symbol, pos, now, bar_id,
                    f"Multi-TF 多单：RSI={rsi:.1f} 下穿 50",
                )
        else:
            if ma_trend > 0:
                return self._close_decision(
                    symbol, pos, now, bar_id,
                    f"Multi-TF 空单：大周期方向翻正（ma_trend={ma_trend}）",
                )
            if rsi > 50:
                return self._close_decision(
                    symbol, pos, now, bar_id,
                    f"Multi-TF 空单：RSI={rsi:.1f} 上穿 50",
                )

        return StrategyDecision(
            StrategyAction.HOLD, symbol,
            f"Multi-TF 持有{pos.side} ma_trend={ma_trend} RSI={rsi:.1f}",
            entry_price=pos.entry_price,
        )

    def _open(
        self,
        symbol: str,
        now: datetime,
        bar_id: str,
        entry: float,
        side: str,
        ma_trend: int,
        rsi: float,
        rsi_long: float,
        rsi_short: float,
    ) -> StrategyDecision:
        action = StrategyAction.BUY_OPEN if side == "long" else StrategyAction.SELL_OPEN
        self._pending[symbol] = {"time": now, "bar_id": bar_id}
        self._signaled_bar[symbol] = bar_id
        text = (
            f"Multi-TF 做{'多' if side == 'long' else '空'} "
            f"大周期方向={'向上' if ma_trend > 0 else '向下'} RSI={rsi:.1f} "
            f"entry={entry:.2f}（无ATR止损，出场靠方向反转/RSI50）"
        )
        logger.info("{} {}", symbol, text)
        return StrategyDecision(
            action, symbol, text,
            entry_price=entry,
            meta={"signal": "multi_tf", "bar_id": bar_id, "rsi": rsi, "ma_trend": ma_trend},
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
