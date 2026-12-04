"""策略层增量指标状态。

只服务逐根推进的场景：保留 O(1) 状态，避免每根 K 线都拿整段历史重算。
数值口径必须与 `src.indicators` 里的全量实现一致，差异由单测兜住。
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Iterable


class WilderRSI:
    """增量 Wilder RSI，与 `src.indicators.basic.rsi()`（TA-Lib 版）对齐。

    TA-Lib 口径：前 period 根攒 gain/loss，用 SMA 作初始 avg_gain/avg_loss，
    从 period+1 根开始 Wilder 平滑。前 period 根 RSI = None。
    """

    __slots__ = ("period", "_alpha", "_prev", "_avg_gain", "_avg_loss", "_value", "_history")

    def __init__(self, period: int = 14) -> None:
        self.period = max(1, int(period))
        self._alpha = 1.0 / self.period
        self._prev: float | None = None
        self._avg_gain: float | None = None
        self._avg_loss: float | None = None
        self._value: float | None = None
        self._history: deque[tuple[float, float]] = deque(maxlen=self.period)

    @property
    def value(self) -> float | None:
        return self._value

    def seed(self, closes: Iterable[float]) -> float | None:
        """用一段历史重新起算；用于首次调用或数据回退。"""
        self._prev = None
        self._avg_gain = None
        self._avg_loss = None
        self._value = None
        self._history.clear()
        for close in closes:
            self.update(close)
        return self._value

    def update(self, close: float) -> float | None:
        price = float(close)
        if not math.isfinite(price):
            self._prev = None
            self._history.clear()
            return self._value
        if self._prev is None:
            self._prev = price
            return self._value
        delta = price - self._prev
        self._prev = price
        gain = max(delta, 0.0)
        loss = max(-delta, 0.0)

        if self._avg_gain is None:
            # warm-up：攒前 period 根 gain/loss
            self._history.append((gain, loss))
            if len(self._history) == self.period:
                # 用 SMA 初始化（TA-Lib 口径）
                gains = [g for g, _ in self._history]
                losses = [lo for _, lo in self._history]
                self._avg_gain = sum(gains) / self.period
                self._avg_loss = sum(losses) / self.period
                # 算第一个 RSI（用 init 值）
                self._compute_value()
            # 还没攒够 period 根，_value 保持 None
        else:
            # Wilder 平滑
            self._avg_gain = self._alpha * gain + (1.0 - self._alpha) * self._avg_gain
            self._avg_loss = self._alpha * loss + (1.0 - self._alpha) * self._avg_loss
            self._compute_value()

        return self._value

    def _compute_value(self) -> None:
        """用当前 avg_gain/avg_loss 算 RSI；avg_loss=0 时返回 None。"""
        if self._avg_loss is None or self._avg_loss == 0.0:
            self._value = None
            return
        rs = self._avg_gain / self._avg_loss
        self._value = 100.0 - (100.0 / (1.0 + rs))


class RollingSMA:
    """定长滚动均值：O(window) 内存，更新不随历史长度增长。"""

    __slots__ = ("window", "_values", "_value")

    def __init__(self, window: int) -> None:
        self.window = max(1, int(window))
        self._values: deque[float] = deque(maxlen=self.window)
        self._value: float | None = None

    @property
    def value(self) -> float | None:
        return self._value

    def seed(self, values: Iterable[float]) -> float | None:
        self._values.clear()
        self._value = None
        for value in values:
            self.update(value)
        return self._value

    def update(self, value: float) -> float | None:
        number = float(value)
        if not math.isfinite(number):
            return self._value
        self._values.append(number)
        if len(self._values) < self.window:
            self._value = None
        else:
            self._value = math.fsum(self._values) / self.window
        return self._value


class RollingATR:
    """增量 ATR（Wilder 指数平滑口径），与 `average_true_range()`（TA-Lib 版）对齐。

    TA-Lib 口径：TR[0] 只有 H-L 没有 prev_close 参考，跳过；用 TR[1..period] 算 SMA 初始 avg_atr，
    第一个 ATR 值在 index=period。之后每根做 Wilder 平滑（alpha=1/period）。
    """

    __slots__ = ("period", "_alpha", "_prev_close", "_tr_buf", "_warmup_done", "_avg_atr", "_value")

    def __init__(self, period: int = 14) -> None:
        self.period = max(1, int(period))
        self._alpha = 1.0 / self.period
        self._prev_close: float | None = None
        self._tr_buf: deque[float] = deque()  # warm-up 攒 TR[1..period]
        self._warmup_done = False
        self._avg_atr: float | None = None
        self._value: float | None = None

    @property
    def value(self) -> float | None:
        return self._value

    def seed(
        self,
        highs: Iterable[float],
        lows: Iterable[float],
        closes: Iterable[float],
    ) -> float | None:
        self._prev_close = None
        self._tr_buf.clear()
        self._warmup_done = False
        self._avg_atr = None
        self._value = None
        for high, low, close in zip(highs, lows, closes, strict=False):
            self.update(high, low, close)
        return self._value

    def update(self, high: float, low: float, close: float) -> float | None:
        hi, lo, cl = float(high), float(low), float(close)
        if not (math.isfinite(hi) and math.isfinite(lo) and math.isfinite(cl)):
            self._prev_close = None
            self._avg_atr = None
            self._warmup_done = False
            self._tr_buf.clear()
            return self._value

        if self._prev_close is None:
            # 第一根：只记 prev_close，不算 TR（TA-Lib 跳过 TR[0]）
            self._prev_close = cl
            return self._value

        prev = self._prev_close
        tr = max(hi - lo, abs(hi - prev), abs(lo - prev))
        self._prev_close = cl

        if not self._warmup_done:
            # warm-up：攒 TR[1..period]（共 period 根），然后 SMA 初始化
            self._tr_buf.append(tr)
            if len(self._tr_buf) >= self.period:
                self._avg_atr = sum(self._tr_buf) / self.period
                self._warmup_done = True
                self._value = self._avg_atr
            return self._value

        # Wilder 平滑
        self._avg_atr = self._alpha * tr + (1.0 - self._alpha) * self._avg_atr
        self._value = self._avg_atr
        return self._value
