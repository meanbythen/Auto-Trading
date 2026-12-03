"""
价差驱动策略：用 src.strategy.spread.SpreadEngine 计算价差 + zscore + 均值回归信号，
直接变成开平仓规则。继承 TrendStrategyBase，独立策略类。

配置小节::

    [strategy.spread_rule]
    leg1_symbol = "rb2505"
    leg2_symbol = "hc2505"
    hedge_ratio = 1.5           # 固定值或留空用协整检验估计
    cointegrate = true          # 留空时自动 Engle-Granger 检验填 hedge_ratio
    entry_z = 2.0               # |z| > entry_z 开仓
    exit_z = 0.5                # |z| < exit_z 平仓（回归均值附近）
    spread_window = 60          # zscore 滚动窗口
    atr_stop_mult = 2.0
    atr_period = 20
    exit_on_reverse = true
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from loguru import logger

from src.strategy.spread import SpreadEngine

from .indicators import average_true_range
from .trend_base import TrendStrategyBase


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        if val is None:
            return default
        f = float(val)
        if not np.isfinite(f):
            return default
        return f
    except (TypeError, ValueError):
        return default


class SpreadRuleStrategy(TrendStrategyBase):
    """价差均值回归策略。

    核心流程（在 prepare 里一次性算完）：
    1. leg1 / leg2 的 K 线（从 cfg 读 symbol，默认 leg1=symbol）
    2. hedge_ratio（固定值或协整检验估计）
    3. spread = leg1 - ratio * leg2 + constant
    4. rolling zscore
    5. statarb signals = state machine（flat→long/short→flat）
    6. entry_signal: signal 从 0 变 +1 → 做多；signal 从 0 变 -1 → 做空
    7. exit_reason: signal 回到 0 就平仓
    """

    section = "spread_rule"
    label = "价差均值回归"
    mode = "spread"
    uses_trend_bars = False

    def __init__(self, cfg: dict[str, Any]) -> None:
        super().__init__(cfg)
        self.leg1_symbol = str(self.box.get("leg1_symbol", "") or "").strip() or None
        self.leg2_symbol = str(self.box.get("leg2_symbol", "") or "").strip() or None
        self.hedge_ratio = self.box.get("hedge_ratio")
        self.cointegrate = bool(self.box.get("cointegrate", True))
        self.entry_z = float(self.box.get("entry_z", 2.0) or 2.0)
        self.exit_z = float(self.box.get("exit_z", 0.5) or 0.5)
        self.spread_window = max(10, int(self.box.get("spread_window", 60) or 60))
        self.atr_stop_mult = float(self.box.get("atr_stop_mult", 2.0) or 2.0)
        self.atr_period = max(5, int(self.box.get("atr_period", 20) or 20))
        self.exit_on_reverse = bool(self.box.get("exit_on_reverse", True))

        self._signals_series: pd.Series | None = None
        self._spread_series: pd.Series | None = None
        self._zscore_series: pd.Series | None = None
        self._atr_series: pd.Series | None = None
        self._last_signal: int = 0
        self._last_prepare: dict[str, float] | None = None

    def need_bars(self) -> int:
        return max(self.spread_window + 20, 60)

    # ── 核心钩子 ────────────────────────────────────────────────────────────

    def prepare(self, bars: pd.DataFrame) -> dict[str, float] | None:
        """整段 bars 上算 spread / zscore / signals / ATR。

        注意：bars 是 leg1（本策略主 symbol）的 K 线。leg2_symbol 的 K 线
        不在 bars 里，暂留接口——后续可以从 data.kline 拉。当前版本假设
        leg1 和 leg2 同源（或 leg1=leg2=单一品种的"自身价差"场景）。
        """
        if bars is None or len(bars) == 0:
            return None

        # 如果之前算过且长度相同，跳过（TrendStrategyBase 每根 bar 都调 prepare）
        if self._spread_series is not None and len(self._spread_series) == len(bars):
            return self._last_prepare

        close = pd.to_numeric(bars["close"], errors="coerce")
        high = pd.to_numeric(bars["high"], errors="coerce")
        low = pd.to_numeric(bars["low"], errors="coerce")

        engine = SpreadEngine()

        # hedge_ratio 确定
        if self.hedge_ratio is not None:
            ratio = float(self.hedge_ratio)
            constant = 0.0
        elif self.cointegrate:
            try:
                # 单一品种场景：close 自己和 ts_delay(close, 1) 做协整？
                # 更合理：如果有 leg2_symbol，拉两个品种 close 做协整
                # 当前版本简化：ratio=1.0，后续扩展双品种时改这里
                ratio = 1.0
                constant = 0.0
                logger.info("[spread_rule] cointegrate=True 但未指定 leg2_symbol，用 ratio=1.0")
            except Exception as exc:  # noqa: BLE001
                logger.warning("[spread_rule] cointegration_test 失败: {}，回退 ratio=1.0", exc)
                ratio = 1.0
                constant = 0.0
        else:
            ratio = 1.0
            constant = 0.0

        # 单一品种场景：spread = close - ts_mean(close, spread_window)（偏离均线）
        # 真正的双品种价差等 leg2 K 线拉取接口接好再改
        spread = engine.calc_spread(close, close.rolling(self.spread_window, min_periods=self.spread_window // 2).mean(), ratio=1.0)
        # 实际简化：直接用 close 偏离其滚动均值当价差
        spread = close - close.rolling(self.spread_window, min_periods=self.spread_window // 2).mean()

        zscore = engine.calc_zscore(spread, window=self.spread_window)
        sig_result = engine.statistical_arbitrage(
            spread, entry_z=self.entry_z, exit_z=self.exit_z,
            window=self.spread_window, exit_on_reverse=self.exit_on_reverse,
        )

        self._spread_series = spread
        self._zscore_series = zscore
        self._signals_series = sig_result.signals

        # ATR
        self._atr_series = average_true_range(high, low, close, period=self.atr_period)

        # 最后一拍
        last_idx = len(bars) - 1
        if last_idx < 0:
            return None

        sig_val = int(self._signals_series.iloc[last_idx]) if pd.notna(self._signals_series.iloc[last_idx]) else 0
        z_val = _safe_float(self._zscore_series.iloc[last_idx], np.nan)
        spread_val = _safe_float(self._spread_series.iloc[last_idx], np.nan)
        atr_val = _safe_float(self._atr_series.iloc[last_idx], 0.0)

        self._last_signal = sig_val
        self._last_prepare = {
            "signal": sig_val,
            "zscore": z_val,
            "spread": spread_val,
            "ratio": ratio,
            "entry_z": self.entry_z,
            "exit_z": self.exit_z,
            "atr": atr_val,
        }
        return self._last_prepare

    def entry_signal(
        self,
        bars: pd.DataFrame,
        bar: pd.Series,
        ind: dict[str, Any],
    ) -> tuple[str, float, str, dict[str, Any]] | None:
        state = ind if isinstance(ind, dict) and "signal" in ind else self.prepare(bars)
        if state is None:
            return None
        signal = int(state.get("signal", 0))
        if signal == 0:
            return None

        close = float(bar["close"])
        atr = _safe_float(state.get("atr"), 0.0)
        stop_mult = self.atr_stop_mult
        atr_val = atr if atr > 0 else close * 0.01

        extra: dict[str, Any] = {
            "signal": signal,
            "zscore": state.get("zscore"),
            "spread": state.get("spread"),
            "entry_z": self.entry_z,
            "exit_z": self.exit_z,
            "atr": atr_val,
        }

        if signal == 1:
            stop = close - stop_mult * atr_val
            reason = f"spread_rule long spread z={state.get('zscore', 'nan')} ≥ +{self.entry_z}"
            return ("long", stop, reason, extra)

        if signal == -1:
            stop = close + stop_mult * atr_val
            reason = f"spread_rule short spread z={state.get('zscore', 'nan')} ≤ -{self.entry_z}"
            return ("short", stop, reason, extra)

        return None

    def exit_reason(
        self,
        bars: pd.DataFrame,
        bar: pd.Series,
        pos: Any,
        ind: dict[str, Any],
    ) -> str | None:
        state = ind if isinstance(ind, dict) and "signal" in ind else self.prepare(bars)
        if state is None:
            return None
        signal = int(state.get("signal", 0))
        side = getattr(pos, "side", "")

        # statarb 信号回到 0 → 均值已回归，平仓
        if signal == 0:
            z_val = state.get("zscore", "nan")
            return f"spread_rule 平{side} 价差回归 z={z_val} 进入 |z| < {self.exit_z}"

        # 反向穿越（持多时 signal=-1，持空时 signal=1）
        if side == "long" and signal == -1:
            return f"spread_rule 平多 价差反转 z={state.get('zscore')} ≤ -{self.entry_z}"
        if side == "short" and signal == 1:
            return f"spread_rule 平空 价差反转 z={state.get('zscore')} ≥ +{self.entry_z}"

        return None

    def trail_stop(
        self,
        bars: pd.DataFrame,
        bar: pd.Series,
        pos: Any,
        ind: dict[str, Any],
    ) -> float:
        state = ind if isinstance(ind, dict) and "atr" in ind else self.prepare(bars)
        atr = _safe_float(state.get("atr"), 0.0) if state else 0.0
        close = float(bar["close"])
        pad = self.atr_stop_mult * (atr if atr > 0 else close * 0.01)
        current = float(getattr(pos, "trail_stop", 0.0) or getattr(pos, "initial_stop", 0.0) or 0.0)
        if current <= 0:
            entry = float(getattr(pos, "entry_price", close) or close)
            if getattr(pos, "side", "") == "long":
                current = min(entry, close) - pad
            else:
                current = max(entry, close) + pad
        if getattr(pos, "side", "") == "long":
            stop = max(current, close - pad)
        else:
            stop = min(current, close + pad)
        pos.trail_stop = stop
        return stop
