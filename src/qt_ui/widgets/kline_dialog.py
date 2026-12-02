"""K线弹窗：交叉测试结果双击一行时查看该合约的K线。

纯 Qt 绘制（QPainter），不依赖 matplotlib；取数仍走 KlineProvider，
后台线程取完通过调用方给的 post_to_main 排回主线程。
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from src.data.periods import period_label
from src.qt_ui.theme import tokens

MAX_BARS = 240
CHART_PERIODS = ("5", "15", "30", "60", "D", "W")
UP_COLOR = "#E5484D"
DOWN_COLOR = "#2ECC8A"

# 同一合约同一周期只留一个弹窗，再双击时还原置顶。
_WINDOWS: dict[tuple[str, str], "KlineDialog"] = {}


class _KlineChart(QWidget):
    """价格蜡烛 + 成交量。只画最近 MAX_BARS 根，够看形态。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._bars: list[dict[str, float]] = []
        self.setMinimumSize(640, 360)

    def set_bars(self, rows: list[dict[str, float]]) -> None:
        self._bars = rows
        self.update()

    def paintEvent(self, _event: object) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(tokens.BG))
        if not self._bars:
            painter.setPen(QColor(tokens.TEXT_MUTED))
            painter.drawText(self.rect(), int(Qt.AlignmentFlag.AlignCenter), "没有K线数据")
            return

        width = max(400, self.width())
        height = max(240, self.height())
        left, right_pad, top, bottom = 64, 16, 16, 26
        price_h = (height - top - bottom) * 0.74
        volume_top = top + price_h + 14
        volume_h = height - bottom - volume_top
        plot_w = max(60, width - left - right_pad)

        highs = [row["high"] for row in self._bars]
        lows = [row["low"] for row in self._bars]
        high, low = max(highs), min(lows)
        if high - low < 1e-9:
            high += 1.0
            low -= 1.0
        max_vol = max((row.get("volume") or 0.0) for row in self._bars) or 1.0

        painter.setPen(QPen(QColor(tokens.BORDER), 1))
        for index in range(5):
            y = top + price_h * index / 4
            painter.drawLine(int(left), int(y), int(left + plot_w), int(y))

        count = len(self._bars)
        step = plot_w / max(1, count)
        body_w = max(1.0, step * 0.6)
        for index, row in enumerate(self._bars):
            x = left + step * (index + 0.5)
            up = row["close"] >= row["open"]
            color = QColor(UP_COLOR if up else DOWN_COLOR)
            painter.setPen(QPen(color, 1))
            y_high = top + price_h * (high - row["high"]) / (high - low)
            y_low = top + price_h * (high - row["low"]) / (high - low)
            painter.drawLine(int(x), int(y_high), int(x), int(y_low))
            y_open = top + price_h * (high - row["open"]) / (high - low)
            y_close = top + price_h * (high - row["close"]) / (high - low)
            body_top = min(y_open, y_close)
            body_h = max(1.0, abs(y_close - y_open))
            painter.fillRect(
                QRectF(x - body_w / 2, body_top, body_w, body_h),
                color,
            )
            vol_h = volume_h * (row.get("volume") or 0.0) / max_vol
            painter.fillRect(
                QRectF(x - body_w / 2, volume_top + volume_h - vol_h, body_w, vol_h),
                color,
            )

        painter.setFont(QFont("Consolas", 9))
        painter.setPen(QColor(tokens.TEXT_MUTED))
        painter.drawText(
            QRectF(2, top - 8, left - 8, 16),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            f"{high:,.2f}",
        )
        painter.drawText(
            QRectF(2, top + price_h - 8, left - 8, 16),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            f"{low:,.2f}",
        )
        painter.drawLine(int(left), int(volume_top - 7), int(left + plot_w), int(volume_top - 7))


class KlineDialog(QDialog):
    """一个合约、一个周期的K线窗口；换周期重新取数。"""

    def __init__(
        self,
        cfg: dict[str, Any],
        symbol: str,
        period: str,
        post_to_main: Callable[[Callable[[], None]], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._cfg = dict(cfg or {})
        self._symbol = symbol
        self._period = period
        self._post_to_main = post_to_main
        self._load_id = 0
        self.setWindowTitle(f"K线 {symbol} {period_label(period)}")
        self.resize(980, 620)

        box = QVBoxLayout(self)
        box.setContentsMargins(12, 12, 12, 12)
        box.setSpacing(8)

        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel("周期"))
        self.period_box = QComboBox()
        self.period_box.addItems([period_label(code) for code in CHART_PERIODS])
        current = period_label(period)
        if current in [period_label(code) for code in CHART_PERIODS]:
            self.period_box.setCurrentText(current)
        self.period_box.currentTextChanged.connect(self._on_period_pick)
        toolbar.addWidget(self.period_box)
        toolbar.addStretch(1)
        box.addLayout(toolbar)

        self.status = QLabel("正在取K线…")
        self.status.setObjectName("CardNote")
        box.addWidget(self.status)

        self.chart = _KlineChart()
        box.addWidget(self.chart, 1)
        self._start_load()

    def _start_load(self) -> None:
        self._load_id += 1
        gen = self._load_id
        symbol, period = self._symbol, self._period
        threading.Thread(
            target=self._load,
            args=(gen, symbol, period),
            name="QtKlineDialog",
            daemon=True,
        ).start()

    def _load(self, gen: int, symbol: str, period: str) -> None:
        try:
            from src.data.kline import KlineProvider

            bars = KlineProvider(self._cfg).fetch(
                symbol,
                period,
                max_bars=MAX_BARS,
                keep_history=True,
            )
        except Exception as exc:  # noqa: BLE001 - 取数失败只在弹窗里提示
            message = str(exc)
            self._post_to_main(lambda: self._show_error(gen, message))
            return
        rows = _frame_rows(bars)
        self._post_to_main(lambda: self._show(gen, rows))

    def _show(self, gen: int, rows: list[dict[str, float]]) -> None:
        if gen != self._load_id:
            return
        if not rows:
            self.status.setText("没有取到数据")
            return
        self.chart.set_bars(rows)
        self.status.setText(f"{self._symbol} {period_label(self._period)} 最近 {len(rows)} 根")

    def _show_error(self, gen: int, message: str) -> None:
        if gen != self._load_id:
            return
        self.status.setText(f"取不到K线：{message}")

    def _on_period_pick(self, label: str) -> None:
        code = _period_from_label(label, self._period)
        if code == self._period:
            return
        self._period = code
        self.setWindowTitle(f"K线 {self._symbol} {period_label(code)}")
        self.status.setText("正在取K线…")
        self._start_load()


def _frame_rows(bars: Any) -> list[dict[str, float]]:
    """把 DataFrame 的最近 MAX_BARS 根收成画图用的字典；形状不对就返回空。"""
    try:
        frame = bars.tail(MAX_BARS)
        rows = [
            {
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "volume": float(row["volume"]) if "volume" in frame.columns else 0.0,
            }
            for _ts, row in frame.iterrows()
        ]
    except Exception:  # noqa: BLE001 - 数据形状异常时让弹窗显示无数据
        return []
    return rows


def _period_from_label(label: str, fallback: str) -> str:
    for code in CHART_PERIODS:
        if period_label(code) == label:
            return code
    return fallback


def open_kline_dialog(
    parent: QWidget | None,
    cfg: dict[str, Any],
    symbol: str,
    period: str,
    post_to_main: Callable[[Callable[[], None]], None],
) -> KlineDialog:
    """打开一个K线弹窗；同一合约同一周期已经开着时还原并置顶。"""
    key = (str(symbol), str(period))
    win = _WINDOWS.get(key)
    if win is not None:
        try:
            win.showNormal()
            win.raise_()
            win.activateWindow()
            return win
        except RuntimeError:
            _WINDOWS.pop(key, None)
    dialog = KlineDialog(cfg, symbol, period, post_to_main, parent)
    dialog.finished.connect(lambda _code: _WINDOWS.pop(key, None))
    _WINDOWS[key] = dialog
    dialog.show()
    return dialog
