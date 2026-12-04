"""策略层增量指标状态。

只服务逐根推进的场景：保留 O(1) 状态，避免每根 K 线都拿整段历史重算。
数值口径必须与 `src.indicators` 里的全量实现一致，差异由单测兜住。
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Iterable


class WilderRSI:
    """增量 Wilder RSI，与 `src.indicators.basic.rsi()` 的 ewm(adjust=False) 对齐。"""

    __slots__ = ("period", "_alpha", "_prev", "_avg_gain", "_avg_loss", "_value")

    def __init__(self, period: int = 14) -> None:
        self.period = max(1, int(period))
        self._alpha = 1.0 / self.period
        self._prev: float | None = None
        self._avg_gain: float | None = None
        self._avg_loss: float | None = None
        self._value: float | None = None

    @property
    def value(self) -> float | None:
        return self._value

    def seed(self, closes: Iterable[float]) -> float | None:
        """用一段历史重新起算；用于首次调用或数据回退。"""
        self._prev = None
        self._avg_gain = None
        self._avg_loss = None
        self._value = None
        for close in closes:
            self.update(close)
        return self._value

    def update(self, close: float) -> float | None:
        price = float(close)
        if not math.isfinite(price):
            self._prev = None
            return self._value
        if self._prev is None:
            self._prev = price
            return self._value
        delta = price - self._prev
        self._prev = price
        gain = max(delta, 0.0)
        loss = max(-delta, 0.0)
        if self._avg_gain is None:
            self._avg_gain = gain
            self._avg_loss = loss
        else:
            self._avg_gain = self._alpha * gain + (1.0 - self._alpha) * self._avg_gain
            self._avg_loss = self._alpha * loss + (1.0 - self._alpha) * self._avg_loss
        if not self._avg_loss:
            self._value = None
        else:
            rs = self._avg_gain / self._avg_loss
            self._value = 100.0 - (100.0 / (1.0 + rs))
        return self._value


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
    """定长真实波幅均值（SMA 口径），与 `average_true_range()` 对齐。"""

    __slots__ = ("period", "_prev_close", "_tr", "_value")

    def __init__(self, period: int = 14) -> None:
        self.period = max(1, int(period))
        self._prev_close: float | None = None
        self._tr: deque[float] = deque(maxlen=self.period)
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
        self._tr.clear()
        self._value = None
        for high, low, close in zip(highs, lows, closes, strict=False):
            self.update(high, low, close)
        return self._value

    def update(self, high: float, low: float, close: float) -> float | None:
        hi, lo, cl = float(high), float(low), float(close)
        if not (math.isfinite(hi) and math.isfinite(lo) and math.isfinite(cl)):
            self._prev_close = None
            return self._value
        if self._prev_close is None:
            tr = hi - lo
        else:
            prev = self._prev_close
            tr = max(hi - lo, abs(hi - prev), abs(lo - prev))
        self._prev_close = cl
        self._tr.append(tr)
        if len(self._tr) < self.period:
            self._value = None
        else:
            self._value = math.fsum(self._tr) / self.period
        return self._value
