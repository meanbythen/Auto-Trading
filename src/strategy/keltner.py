"""
KeltnerStrategy — VnPy 原版 KingKeltnerStrategy 严格复刻。

核心逻辑（逐行对齐 VnPy 官方示例策略）：
  1. Keltner 通道：中轨 = SMA(close, kk_length)，半宽 = kk_dev × ATR(high,low,close, kk_length)
     上轨 = SMA + kk_dev × ATR；下轨 = SMA - kk_dev × ATR
     注意：VnPy 原版用 SMA 不是 EMA，ATR 周期跟 SMA 共用同一个 kk_length 参数。
  2. 入场：上轨被突破开多，下轨被突破开空（原版是 OCO 同时挂两边，我们逐根检查）
  3. 止损：固定百分比 trailing —— 多单止损 = intra_trade_high × (1 - trailing_percent/100)
     空单止损 = intra_trade_low × (1 + trailing_percent/100)
  4. 默认参数（VnPy 原版）：kk_length=11, kk_dev=1.6, trailing_percent=0.8, fixed_size=1

原版没有：不对称 k_up/k_down（dev 单一）、ATR trailing（用百分比 trailing）、
趋势过滤/行情闸门（原版完全不接 ADX/ATR filter）。

保留我们 framework 的增强：session_scope / flatten_at_close / stop_mode（touch/close）。
这些是执行机制，不改变核心信号逻辑。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pandas as pd
from loguru import logger

from .base import StrategyBase
from .market_state import MarketFilter, trend_params_for_section
from .incremental import RollingATR, RollingSMA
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


def _sma(series: pd.Series, period: int) -> pd.Series:
    return pd.to_numeric(series, errors="coerce").rolling(period).mean()


class KeltnerStrategy(StrategyBase):
    """Keltner 通道突破 + 固定百分比 trailing（VnPy KingKeltnerStrategy 复刻）。"""

    def __init__(self, cfg: dict[str, Any]) -> None:
        super().__init__()
        self.cfg = cfg
        st = cfg.get("strategy", {}) or {}
        box = st.get("keltner") or {}
        trade = cfg.get("trade", {}) or {}

        self.timeframe = str(st.get("timeframe", "5"))
        self.trail_timeframe = str(st.get("trail_timeframe") or self.timeframe)
        self.symbols: list[str] = list(st.get("symbols") or [trade.get("symbol", "bu2612")])
        self.volume = int(trade.get("volume", 1))
        self.stop_mode = stop_mode_from_cfg(cfg)
        self.stop_on_touch = self.stop_mode == STOP_MODE_TOUCH

        # VnPy 原版参数
        self.kk_length = max(2, int(box.get("kk_length", 11) or 11))
        self.kk_dev = float(box.get("kk_dev", 1.6) or 1.6)
        if self.kk_dev <= 0:
            self.kk_dev = 1.6
        self.trailing_percent = float(box.get("trailing_percent", 0.8) or 0.8)
        if self.trailing_percent <= 0:
            self.trailing_percent = 0.8

        # VnPy 原版不接任何行情过滤，严格复刻 market_filter 留空。
        self.market_filter = MarketFilter(trend_params_for_section(cfg, "keltner"))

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
        # 持仓以来的极值（百分比 trailing 用）
        self._intra_high: dict[str, float] = {}
        self._intra_low: dict[str, float] = {}
        # Keltner 通道定长增量状态：SMA 与 ATR 各保留最近 period 根。
        self._bands_state: dict[str, tuple[RollingSMA, RollingATR]] = {}
        self._bands_seen: dict[str, int] = {}
        self._bands_last_ts: dict[str, Any] = {}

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
        from src.strategy.fill_accounting import apply_open_lots, resolve_stop_after_fill

        pos = self.positions.setdefault(symbol, PositionState(symbol=symbol))
        pending = self._pending.pop(symbol, None) or {}
        if action in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN):
            side = "long" if action == StrategyAction.BUY_OPEN else "short"
            apply_open_lots(pos, side, float(price or 0.0), int(volume or 0))
            when = pending.get("time") or datetime.now()
            pos.opened_at = when.isoformat(timespec="seconds")
            self._last_entry_bar[symbol] = str(pending.get("bar_id") or "")
            # VnPy 原版：on_trade 时才设 long_stop/short_stop；真正出场用百分比 trailing
            self._intra_high[symbol] = price
            self._intra_low[symbol] = price
            stop_in = float(initial_stop or price or 0.0)
            stop, _ = resolve_stop_after_fill(
                side, float(price or 0.0), stop_in, atr=None, atr_mult=2.0,
                log_ctx=f"symbol={symbol} engine=keltner",
            )
            pos.initial_stop = stop
            pos.trail_stop = stop
        elif action == StrategyAction.CLOSE:
            if not pos.reduce_close(volume):
                if pending:
                    self._pending[symbol] = pending
                return
            self.positions[symbol] = PositionState(symbol=symbol)
            self._intra_high.pop(symbol, None)
            self._intra_low.pop(symbol, None)

    def _keltner_bands(
        self, symbol: str, bars: pd.DataFrame
    ) -> tuple[float, float, float] | None:
        """计算 Keltner 通道三轨。SMA 与 ATR 都走定长增量状态。

        两者都是定长滚动均值：只保留最近 period 根，每来一根更新一次。
        旧写法每根都拿整段历史重算 rolling，回测耗时随历史长度线性放大。
        """
        period = max(2, int(self.kk_length))
        state = self._bands_state.get(symbol)
        seen = self._bands_seen.get(symbol, 0)
        head_ok = (
            state is not None
            and 0 < seen <= len(bars)
            and bars.index[seen - 1] == self._bands_last_ts.get(symbol)
        )
        if head_ok:
            sma, atr = state
            if len(bars) == seen + 1:
                row = bars.iloc[-1]
                sma.update(float(row["close"]))
                atr.update(float(row["high"]), float(row["low"]), float(row["close"]))
            else:
                patch = bars.iloc[seen:]
                for close, high, low in zip(
                    patch["close"].astype(float),
                    patch["high"].astype(float),
                    patch["low"].astype(float),
                    strict=False,
                ):
                    sma.update(close)
                    atr.update(high, low, close)
        else:
            recent = bars.tail(period + 1)
            sma = RollingSMA(period)
            atr = RollingATR(period)
            sma.seed(recent["close"].astype(float))
            atr.seed(
                recent["high"].astype(float),
                recent["low"].astype(float),
                recent["close"].astype(float),
            )
        self._bands_state[symbol] = (sma, atr)
        self._bands_seen[symbol] = len(bars)
        self._bands_last_ts[symbol] = bars.index[-1]

        mid = sma.value
        band = atr.value
        if mid is None or band is None or not (band > 0):
            return None

        upper = float(mid) + self.kk_dev * float(band)
        lower = float(mid) - self.kk_dev * float(band)
        return float(upper), float(lower), float(mid)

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
        need = self.kk_length + 5
        if self.market_filter.enabled:
            need = max(need, self.market_filter.params.need_bars)
        if bars is None or len(bars) < need:
            return StrategyDecision(
                StrategyAction.HOLD, symbol,
                f"K线不足（需要 {need} 根），Keltner 还没算稳",
            )

        bands = self._keltner_bands(symbol, bars)
        if bands is None:
            return StrategyDecision(StrategyAction.HOLD, symbol, "Keltner 通道尚未稳定")
        upper, lower, mid = bands

        bar = bars.iloc[-1]
        bar_id = str(bar.name)
        close = float(bar["close"])
        high = float(bar["high"])
        low = float(bar["low"])

        if pos.side != "flat" and self.is_flatten_time(now):
            return self._close_decision(
                symbol, pos, now, bar_id, f"收盘清仓，Keltner {pos.side}",
            )

        # ── 持有中管理
        if pos.side != "flat":
            return self._manage(symbol, pos, now, bar_id, close, high, low)

        # ── 空仓等通道突破
        if self.is_flatten_time(now):
            return StrategyDecision(StrategyAction.HOLD, symbol, "收盘清仓时段，不再开新仓")
        if not self.in_entry_session(now, symbol):
            return StrategyDecision(StrategyAction.HOLD, symbol, "非交易时段")
        if self._signaled_bar.get(symbol) == bar_id:
            return StrategyDecision(StrategyAction.HOLD, symbol, "这一根已经处理过 Keltner")

        # VnPy 原版：OCO 同时挂上轨多单 stop buy 和下轨空单 stop short
        # 我们逐根检查：收盘突破上轨 → 开多；跌破下轨 → 开空
        if close > upper:
            return self._open(symbol, now, bar_id, close, "long", upper, lower, mid)
        if close < lower:
            return self._open(symbol, now, bar_id, close, "short", upper, lower, mid)

        return StrategyDecision(
            StrategyAction.HOLD, symbol,
            (
                f"Keltner 等待突破 上轨={upper:.2f} 下轨={lower:.2f} "
                f"中轨={mid:.2f} close={close:.2f}"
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
    ) -> StrategyDecision:
        # 更新持仓极值（百分比 trailing 用）
        intra_high = max(self._intra_high.get(symbol, high), high)
        intra_low = min(self._intra_low.get(symbol, low), low)
        self._intra_high[symbol] = intra_high
        self._intra_low[symbol] = intra_low

        # VnPy 原版 trailing：多单止损 = intra_trade_high × (1 - trailing_percent/100)
        # 空单止损 = intra_trade_low × (1 + trailing_percent/100)
        if pos.side == "long":
            trail_stop = intra_high * (1 - self.trailing_percent / 100)
        else:
            trail_stop = intra_low * (1 + self.trailing_percent / 100)

        pos.trail_stop = trail_stop
        pos.trail_armed = True

        judge_stop = trail_stop
        if self.stop_on_touch and stop_triggered(
            side=pos.side, stop=judge_stop, close=close, high=high, low=low, mode=self.stop_mode
        ):
            pct = self.trailing_percent
            return self._close_decision(
                symbol, pos, now, bar_id,
                f"Keltner 百分比 trailing {pct:.1f}% 止损 {judge_stop:.2f}",
                stop_price=judge_stop,
            )

        # 收盘也判定一次（close 模式）
        if pos.side == "long" and close < judge_stop:
            return self._close_decision(
                symbol, pos, now, bar_id,
                f"Keltner 多单收盘跌破 trailing {judge_stop:.2f}",
                stop_price=judge_stop,
            )
        if pos.side == "short" and close > judge_stop:
            return self._close_decision(
                symbol, pos, now, bar_id,
                f"Keltner 空单收盘升破 trailing {judge_stop:.2f}",
                stop_price=judge_stop,
            )

        return StrategyDecision(
            StrategyAction.HOLD, symbol,
            (
                f"Keltner 持有{pos.side} trail={trail_stop:.2f} "
                f"intra_high={intra_high:.2f} intra_low={intra_low:.2f}"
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
        upper: float,
        lower: float,
        mid: float,
    ) -> StrategyDecision:
        # 初始止损给通道中轨作为参考（VnPy 原版 on_trade 才设 ATR stop）
        init_stop = mid
        action = StrategyAction.BUY_OPEN if side == "long" else StrategyAction.SELL_OPEN
        self._pending[symbol] = {"time": now, "stop": init_stop, "bar_id": bar_id}
        self._signaled_bar[symbol] = bar_id
        text = (
            f"Keltner {'突破上轨' if side == 'long' else '跌破下轨'}做{'多' if side == 'long' else '空'} "
            f"entry={entry:.2f} 上轨={upper:.2f} 下轨={lower:.2f} trailing={self.trailing_percent:.1f}%"
        )
        logger.info("{} {}", symbol, text)
        return StrategyDecision(
            action, symbol, text,
            stop_price=init_stop, entry_price=entry,
            meta={"signal": "keltner", "bar_id": bar_id,
                  "upper": upper, "lower": lower, "mid": mid},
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
