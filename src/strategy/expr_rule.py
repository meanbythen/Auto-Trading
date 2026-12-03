"""
表达式驱动策略：用 src.factor.expression 的 eval_factor_expr 把用户写的因子表达式
直接变成开平仓规则。不需要硬编码因子逻辑，scan.py 过门的表达式可以直接复用。

继承 TrendStrategyBase，子类只实现 prepare / entry_signal / exit_reason。
和 MultiFactorStrategy 并存，互不污染。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from loguru import logger

from src.factor.expression import eval_factor_expr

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


def _rolling_threshold(series: pd.Series, *, window: int, q_long: float, q_short: float) -> tuple[pd.Series, pd.Series]:
    """滚动分位数：series 在过去 window 根里的 q_long 和 q_short 分位。

    返回 (threshold_long_series, threshold_short_series)，长度和 series 对齐。
    用 expanding 或 rolling quantile（pandas 内置），简单稳定。
    """
    s = pd.to_numeric(series, errors="coerce")
    lo = s.rolling(window, min_periods=max(2, window // 2)).quantile(q_short)
    hi = s.rolling(window, min_periods=max(2, window // 2)).quantile(q_long)
    return hi, lo


class ExprRuleStrategy(TrendStrategyBase):
    """因子表达式直接驱动的策略类。

    配置小节::

        [strategy.expr_rule]
        expr = "bollinger_position(close)"   # 任一条 eval_factor_expr 能算的表达式
        threshold_long = 0.8                # 因子值 ≥ 0.8 做多
        threshold_short = 0.2                # 因子值 ≤ 0.2 做空
        # 不写 threshold_long/short 时，用滚动分位（默认 q95/q05）
        q_long = 0.95
        q_short = 0.05
        threshold_window = 200
        # 平仓规则
        exit_on_reverse = true               # 反向穿阈值即平仓
        exit_on_exit_expr = false            # 可选：第二条 exit_expr
        exit_expr = ""
        # 其他
        atr_stop_mult = 2.0
        expr_uses_daily = false              # 若信号周期日线，expr 里可能要日线数据
    """

    section = "expr_rule"
    label = "表达式规则"
    mode = "expr"
    uses_trend_bars = False

    def __init__(self, cfg: dict[str, Any]) -> None:
        super().__init__(cfg)
        self.expr = str(self.box.get("expr", "") or "").strip()
        if not self.expr:
            logger.warning("[expr_rule] 配置里没写 expr，策略跑起来只会等空仓")
        self.threshold_long = self.box.get("threshold_long")
        self.threshold_short = self.box.get("threshold_short")
        self.q_long = float(self.box.get("q_long", 0.95) or 0.95)
        self.q_short = float(self.box.get("q_short", 0.05) or 0.05)
        self.threshold_window = max(20, int(self.box.get("threshold_window", 200) or 200))
        self.exit_on_reverse = bool(self.box.get("exit_on_reverse", True))
        self.exit_expr = str(self.box.get("exit_expr", "") or "").strip() or None
        self.atr_stop_mult = float(self.box.get("atr_stop_mult", 2.0) or 2.0)
        self._expr_series: pd.Series | None = None
        self._threshold_long_series: pd.Series | None = None
        self._threshold_short_series: pd.Series | None = None
        self._atr_series: pd.Series | None = None
        self._last_prepare: dict[str, float] | None = None

    def need_bars(self) -> int:
        return max(self.threshold_window + 10, 60)

    # ── 核心钩子：prepare / entry_signal / exit_reason ───────────────────────

    def prepare(self, bars: pd.DataFrame) -> dict[str, float] | None:
        """整段 bars 上算因子 + 阈值 + ATR，逐根返回最后一拍的值。"""
        if self._expr_series is not None and len(self._expr_series) == len(bars):
            return self._last_prepare

        if bars is None or len(bars) == 0:
            return None

        try:
            expr_series = eval_factor_expr(self.expr, bars)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[expr_rule] expr 解析失败: {} — {}", self.expr, exc)
            self._expr_series = None
            return None

        self._expr_series = pd.to_numeric(expr_series, errors="coerce")

        # 阈值：优先用配置里写的固定值，否则滚动分位
        close = pd.to_numeric(bars["close"], errors="coerce")
        high = pd.to_numeric(bars["high"], errors="coerce")
        low = pd.to_numeric(bars["low"], errors="coerce")
        self._atr_series = average_true_range(high, low, close, period=self.atr_period)

        if self.threshold_long is None or self.threshold_short is None:
            self._threshold_long_series, self._threshold_short_series = _rolling_threshold(
                self._expr_series, window=self.threshold_window, q_long=self.q_long, q_short=self.q_short
            )
        else:
            self._threshold_long_series = pd.Series(
                float(self.threshold_long), index=self._expr_series.index
            )
            self._threshold_short_series = pd.Series(
                float(self.threshold_short), index=self._expr_series.index
            )

        # exit_expr 可选
        self._exit_expr_series: pd.Series | None = None
        if self.exit_expr:
            try:
                self._exit_expr_series = pd.to_numeric(eval_factor_expr(self.exit_expr, bars), errors="coerce")
            except Exception:  # noqa: BLE001
                self._exit_expr_series = None

        # 最后一拍的值
        last_idx = len(bars) - 1
        if last_idx < 0:
            return None
        expr_val = _safe_float(self._expr_series.iloc[last_idx], np.nan)
        t_long = _safe_float(self._threshold_long_series.iloc[last_idx], np.nan)
        t_short = _safe_float(self._threshold_short_series.iloc[last_idx], np.nan)
        atr = _safe_float(self._atr_series.iloc[last_idx], 0.0) if self._atr_series is not None else 0.0

        self._last_prepare = {
            "expr": expr_val,
            "threshold_long": t_long,
            "threshold_short": t_short,
            "atr": atr,
        }
        return self._last_prepare

    def entry_signal(
        self,
        bars: pd.DataFrame,
        bar: pd.Series,
        ind: dict[str, Any],
    ) -> tuple[str, float, str, dict[str, Any]] | None:
        state = ind if isinstance(ind, dict) and "expr" in ind else self.prepare(bars)
        if state is None or state.get("atr", 0) <= 0:
            return None
        expr_val = _safe_float(state.get("expr"), np.nan)
        t_long = _safe_float(state.get("threshold_long"), np.nan)
        t_short = _safe_float(state.get("threshold_short"), np.nan)
        atr = _safe_float(state.get("atr"), 0.0)
        close = float(bar["close"])

        if not np.isfinite(expr_val) or not np.isfinite(t_long) or not np.isfinite(t_short):
            return None

        extra: dict[str, Any] = {
            "expr": expr_val,
            "threshold_long": t_long,
            "threshold_short": t_short,
            "atr": atr,
        }

        if expr_val >= t_long:
            stop = close - self.atr_stop_mult * atr
            reason = f"expr_rule 做多 {self.expr}={expr_val:.3f} ≥ {t_long:.3f} 止损{stop:.2f}"
            return ("long", stop, reason, extra)

        if expr_val <= t_short:
            stop = close + self.atr_stop_mult * atr
            reason = f"expr_rule 做空 {self.expr}={expr_val:.3f} ≤ {t_short:.3f} 止损{stop:.2f}"
            return ("short", stop, reason, extra)

        return None

    def exit_reason(
        self,
        bars: pd.DataFrame,
        bar: pd.Series,
        pos: Any,
        ind: dict[str, Any],
    ) -> str | None:
        state = ind if isinstance(ind, dict) and "expr" in ind else self.prepare(bars)
        if state is None:
            return None
        expr_val = _safe_float(state.get("expr"), np.nan)
        t_long = _safe_float(state.get("threshold_long"), np.nan)
        t_short = _safe_float(state.get("threshold_short"), np.nan)

        if self.exit_on_reverse:
            side = getattr(pos, "side", "")
            if side == "long" and np.isfinite(t_short) and expr_val <= t_short:
                return f"expr_rule 平多 因子反向穿越 {expr_val:.3f} ≤ {t_short:.3f}"
            if side == "short" and np.isfinite(t_long) and expr_val >= t_long:
                return f"expr_rule 平空 因子反向穿越 {expr_val:.3f} ≥ {t_long:.3f}"

        # exit_expr 可选：exit_expr(df) 过阈值触发平仓
        if self._exit_expr_series is not None:
            last_val = _safe_float(self._exit_expr_series.iloc[-1], np.nan)
            if np.isfinite(last_val) and last_val >= 0.5:
                return f"expr_rule exit_expr 触发 {self.exit_expr}={last_val:.3f}"

        return None

    def trail_stop(
        self,
        bars: pd.DataFrame,
        bar: pd.Series,
        pos: Any,
        ind: dict[str, Any],
    ) -> float:
        """ATR 跟踪止损，只往有利方向收。"""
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
