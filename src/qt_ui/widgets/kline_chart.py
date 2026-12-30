"""完整时间轴 K 线控件（纯 QPainter 绘制）。

x 轴按 ChartSeries 的时间槽序号排列：缺失 K 线的槽位留空，不压缩时间轴。
支持滚轮缩放、拖拽平移和十字光标；后续叠加指标/信号时复用同一套时间槽。
"""

from __future__ import annotations

from typing import Any

import pandas as pd
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QWidget

from src.data.chart_timeline import ChartSeries
from src.data.periods import period_label
from src.qt_ui.theme import tokens

UP_COLOR = "#E5484D"
DOWN_COLOR = "#2ECC8A"


class KlineChartWidget(QWidget):
    """蜡烛 + 成交量；缺失槽位为空。"""

    hovered = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._series: ChartSeries | None = None
        self._preferred_count = 120
        self._view_start = 0
        self._hover_index: int | None = None
        self._mouse_y: float = 0.0
        self._drag_last_x: int | None = None
        self._drag_last_start = 0
        self.setMouseTracking(True)
        self.setMinimumSize(640, 360)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    # ---------- 数据与视图 ----------
    @property
    def series(self) -> ChartSeries | None:
        return self._series

    def set_series(self, series: ChartSeries | None, *, reset_view: bool = True) -> None:
        old_series = self._series
        old_len = len(old_series.slots) if old_series is not None else 0
        old_at_end = False
        old_start = self._view_start
        if old_series is not None and old_len > 0:
            old_start, old_end = self.visible_range()
            old_at_end = old_end >= old_len
        self._series = series
        if series is None or len(series.slots) == 0:
            self._view_start = 0
            self._hover_index = None
            self.update()
            return
        if reset_view:
            self._preferred_count = min(120, len(series.slots))
            self._view_start = max(0, len(series.slots) - self._preferred_count)
            self._hover_index = None
        elif old_series is not None and old_at_end and len(series.slots) > old_len:
            # 原来停在最右端：新增实时槽位后继续跟随最新一根。
            self._view_start = len(series.slots) - self._effective_count()
        else:
            self._view_start = max(0, min(old_start, len(series.slots) - 1))
        self._clamp_view()
        self.update()

    def _effective_count(self) -> int:
        if self._series is None:
            return 0
        total = len(self._series.slots)
        if total <= 0:
            return 0
        return max(1, min(int(self._preferred_count), total))

    def _clamp_view(self) -> None:
        if self._series is None or len(self._series.slots) == 0:
            self._view_start = 0
            return
        count = self._effective_count()
        self._view_start = max(0, min(int(self._view_start), len(self._series.slots) - count))

    def visible_range(self) -> tuple[int, int]:
        if self._series is None or len(self._series.slots) == 0:
            return (0, 0)
        count = self._effective_count()
        start = max(0, min(int(self._view_start), len(self._series.slots) - count))
        return start, start + count

    def view_info(self) -> dict[str, Any]:
        """当前窗口的统计，供页面状态栏和测试使用。"""
        if self._series is None:
            return {
                "view_start": 0,
                "view_count": 0,
                "visible_bars": 0,
                "visible_missing": 0,
                "visible_gaps": 0,
                "forming_visible": False,
            }
        start, end = self.visible_range()
        present = self._series.present.iloc[start:end]
        visible_gaps = [
            gap
            for gap in self._series.gaps
            if gap.end_index >= start and gap.start_index < end
        ]
        return {
            "view_start": start,
            "view_count": end - start,
            "visible_bars": int(present.sum()) if len(present) else 0,
            "visible_missing": int((~present).sum()) if len(present) else 0,
            "visible_gaps": len(visible_gaps),
            "forming_visible": bool(
                self._series.forming_slot is not None
                and self._series.forming_slot in self._series.slots[start:end]
            ),
        }

    def pan_by(self, slots: int) -> None:
        if self._series is None:
            return
        self._view_start += int(slots)
        self._clamp_view()
        self.update()

    def zoom(self, delta: int, *, anchor_index: int | None = None) -> None:
        if self._series is None:
            return
        old_count = self._effective_count()
        factor = 0.85 if delta > 0 else 1.18
        new_preferred = int(round(max(20, min(600, self._preferred_count * factor))))
        self._preferred_count = max(20, min(len(self._series.slots), new_preferred))
        new_count = self._effective_count()
        if anchor_index is not None and old_count > 0:
            old_start, _ = self.visible_range()
            ratio = max(0.0, min(1.0, (anchor_index - old_start) / max(1, old_count)))
            self._view_start = int(round(anchor_index - ratio * new_count))
        self._clamp_view()
        self.update()

    # ---------- 坐标计算 ----------
    def _margins(self) -> tuple[int, int, int, int, float, float, float, float]:
        width = max(320, self.width())
        height = max(240, self.height())
        left = 12
        right = 76
        top = 24
        bottom = 24
        plot_w = max(80.0, width - left - right)
        plot_h = max(120.0, height - top - bottom)
        vol_h = max(48.0, plot_h * 0.20)
        price_h = max(80.0, plot_h - vol_h - 10.0)
        vol_top = top + price_h + 10.0
        return left, right, top, bottom, plot_w, price_h, vol_top, vol_h

    def _price_bounds(self, start: int, end: int) -> tuple[float, float] | None:
        if self._series is None:
            return None
        frame = self._series.bars.iloc[start:end]
        valid = frame[frame["close"].notna()]
        if len(valid) == 0:
            return None
        high = float(valid["high"].max())
        low = float(valid["low"].min())
        if not (high == high) or not (low == low):
            return None
        span = high - low
        if span < 1e-9:
            span = max(abs(high) * 0.002, 1.0)
        pad = span * 0.06
        return high + pad, low - pad

    # ---------- 绘制 ----------
    def paintEvent(self, _event: object) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(tokens.BG))
        if self._series is None or len(self._series.slots) == 0:
            self._draw_center_hint(painter, "暂无 K 线数据")
            return

        data = self._series
        left, right, top, bottom, plot_w, price_h, vol_top, vol_h = self._margins()
        start, end = self.visible_range()
        count = max(1, end - start)
        step = plot_w / count
        bounds = self._price_bounds(start, end)
        self._draw_grid(painter, left, top, plot_w, price_h, vol_top, vol_h)
        if bounds is None:
            self._draw_center_hint(
                painter,
                f"当前区间无 K 线数据（缺 {int((~data.present.iloc[start:end]).sum())} 根）",
            )
            self._draw_legend(painter, left, top, start, end)
            self._draw_time_axis(painter, left, top, plot_w, price_h, vol_top, vol_h, start, end)
            return
        high, low = bounds
        price_span = max(1e-9, high - low)
        frame = data.bars.iloc[start:end]
        max_vol = 0.0
        for value in frame["volume"].dropna().tolist():
            try:
                max_vol = max(max_vol, float(value))
            except (TypeError, ValueError):
                continue
        max_vol = max_vol or 1.0
        body_w = max(1.0, min(step * 0.68, 18.0))

        # 横轴价格刻度
        painter.setFont(QFont("Consolas", 9))
        for tick in range(5):
            ratio = tick / 4.0
            y = top + price_h * ratio
            price = high - price_span * ratio
            painter.setPen(QPen(QColor(tokens.BORDER_SOFT), 1))
            painter.drawLine(QPointF(left, y), QPointF(left + plot_w, y))
            painter.setPen(QColor(tokens.TEXT_MUTED))
            painter.drawText(
                QRectF(left + plot_w + 6, y - 8, right - 8, 16),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                self._fmt_price(price, price_span),
            )

        # 蜡烛与成交量
        for offset in range(count):
            pos = start + offset
            if not bool(data.present.iloc[pos]):
                continue
            row = data.bars.iloc[pos]
            try:
                open_p = float(row["open"])
                high_p = float(row["high"])
                low_p = float(row["low"])
                close_p = float(row["close"])
                volume = float(row["volume"]) if pd.notna(row["volume"]) else 0.0
            except (TypeError, ValueError):
                continue
            if not all(value == value for value in (open_p, high_p, low_p, close_p)):
                continue
            x = left + step * (offset + 0.5)
            up = close_p >= open_p
            color = QColor(UP_COLOR if up else DOWN_COLOR)
            is_forming = data.forming_slot is not None and data.slots[pos] == data.forming_slot

            y_high = top + price_h * (high - high_p) / price_span
            y_low = top + price_h * (high - low_p) / price_span
            y_open = top + price_h * (high - open_p) / price_span
            y_close = top + price_h * (high - close_p) / price_span
            painter.setPen(QPen(color, 1))
            painter.drawLine(QPointF(x, y_high), QPointF(x, y_low))
            body_top = min(y_open, y_close)
            body_h = max(1.0, abs(y_close - y_open))
            body_rect = QRectF(x - body_w / 2, body_top, body_w, body_h)
            if is_forming:
                # 形成中 K 线：半透明实体 + 虚线边框，与已收盘柱区分。
                border = QColor(color)
                border.setAlpha(220)
                fill = QColor(color)
                fill.setAlpha(75)
                painter.setPen(QPen(border, 1, Qt.PenStyle.DashLine))
                painter.setBrush(fill)
                painter.drawRect(body_rect)
                painter.setBrush(Qt.BrushStyle.NoBrush)
            else:
                painter.fillRect(body_rect, color)

            if volume > 0:
                bar_h = max(1.0, vol_h * min(1.0, volume / max_vol))
                vol_color = QColor(color)
                if is_forming:
                    vol_color.setAlpha(130)
                painter.fillRect(
                    QRectF(x - body_w / 2, vol_top + vol_h - bar_h, body_w, bar_h),
                    vol_color,
                )

        self._draw_legend(painter, left, top, start, end)
        self._draw_time_axis(painter, left, top, plot_w, price_h, vol_top, vol_h, start, end)
        self._draw_crosshair(
            painter,
            data,
            left,
            top,
            plot_w,
            price_h,
            vol_top,
            vol_h,
            start,
            count,
            step,
            price_span,
        )

    def _draw_center_hint(self, painter: QPainter, text: str) -> None:
        painter.setPen(QColor(tokens.TEXT_MUTED))
        painter.setFont(QFont("Microsoft YaHei UI", 10))
        painter.drawText(self.rect(), int(Qt.AlignmentFlag.AlignCenter), text)

    def _draw_grid(
        self,
        painter: QPainter,
        left: int,
        top: int,
        plot_w: float,
        price_h: float,
        vol_top: float,
        vol_h: float,
    ) -> None:
        painter.setPen(QPen(QColor(tokens.BORDER_SOFT), 1))
        painter.drawLine(QPointF(left, top), QPointF(left, top + price_h))
        painter.drawLine(QPointF(left + plot_w, top), QPointF(left + plot_w, top + price_h))
        painter.drawLine(QPointF(left, vol_top - 5), QPointF(left + plot_w, vol_top - 5))
        painter.drawLine(QPointF(left, vol_top + vol_h), QPointF(left + plot_w, vol_top + vol_h))

    def _draw_legend(self, painter: QPainter, left: int, top: int, start: int, end: int) -> None:
        if self._series is None:
            return
        present = self._series.present.iloc[start:end]
        have = int(present.sum()) if len(present) else 0
        missing = int((~present).sum()) if len(present) else 0
        forming = (
            " · 形成中"
            if self._series.forming_slot is not None
            and self._series.forming_slot in self._series.slots[start:end]
            else ""
        )
        text = (
            f"{self._series.symbol} · {period_label(self._series.period)} · "
            f"可见 {end - start} 根 / 有 {have} / 缺 {missing}{forming}"
        )
        painter.setFont(QFont("Microsoft YaHei UI", 9))
        painter.setPen(QColor(tokens.TEXT_SECONDARY))
        painter.drawText(QRectF(left + 4, 2, max(100, self.width() - 90), 20), int(Qt.AlignmentFlag.AlignVCenter), text)

    def _draw_time_axis(
        self,
        painter: QPainter,
        left: int,
        top: int,
        plot_w: float,
        price_h: float,
        vol_top: float,
        vol_h: float,
        start: int,
        end: int,
    ) -> None:
        if self._series is None:
            return
        data = self._series
        count = max(1, end - start)
        step = plot_w / count
        tick_count = min(6, max(2, end - start))
        painter.setFont(QFont("Consolas", 9))
        painter.setPen(QColor(tokens.TEXT_MUTED))
        for tick in range(tick_count):
            offset = 0 if tick == 0 else int(round((count - 1) * tick / max(1, tick_count - 1)))
            pos = min(len(data.slots) - 1, start + offset)
            stamp = data.slots[pos]
            x = left + step * (offset + 0.5)
            label = (
                stamp.strftime("%Y-%m-%d")
                if data.period in {"D", "W"}
                else (
                    stamp.strftime("%m-%d %H:%M")
                    if (data.slots[start].date() != data.slots[min(len(data.slots) - 1, end - 1)].date())
                    else stamp.strftime("%H:%M")
                )
            )
            painter.drawText(
                QRectF(x - 50, vol_top + vol_h + 4, 100, 18),
                int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop),
                label,
            )

    def _draw_crosshair(
        self,
        painter: QPainter,
        data: ChartSeries,
        left: int,
        top: int,
        plot_w: float,
        price_h: float,
        vol_top: float,
        vol_h: float,
        start: int,
        count: int,
        step: float,
        price_span: float,
    ) -> None:
        if self._hover_index is None or self._hover_index < start or self._hover_index >= start + count:
            return
        pos = self._hover_index
        offset = pos - start
        x = left + step * (offset + 0.5)
        painter.setPen(QPen(QColor(tokens.TEXT_MUTED), 1, Qt.PenStyle.DashLine))
        painter.drawLine(QPointF(x, top), QPointF(x, vol_top + vol_h))
        if top <= self._mouse_y <= top + price_h:
            painter.drawLine(QPointF(left, self._mouse_y), QPointF(left + plot_w, self._mouse_y))
        stamp = data.slots[pos]
        present = bool(data.present.iloc[pos])
        forming = data.forming_slot is not None and data.slots[pos] == data.forming_slot
        if present:
            row = data.bars.iloc[pos]
            title = ("形成中 · " if forming else "") + stamp.strftime("%Y-%m-%d %H:%M")
            lines = [
                f"开 {self._fmt_price(float(row['open']), price_span)}  "
                f"高 {self._fmt_price(float(row['high']), price_span)}",
                f"低 {self._fmt_price(float(row['low']), price_span)}  "
                f"收 {self._fmt_price(float(row['close']), price_span)}",
                f"量 {self._fmt_number(row['volume'])}  "
                f"仓 {self._fmt_number(row.get('oi', float('nan')))}",
            ]
        else:
            title = stamp.strftime("%Y-%m-%d %H:%M")
            lines = ["该槽位无 K 线（缺口）"]
        lines.insert(0, title)
        box_w = 188
        box_h = 18 * len(lines) + 10
        box_x = min(max(left + 8, left + plot_w - box_w - 8), self.width() - box_w - 4)
        box_y = top + 4
        painter.fillRect(QRectF(box_x, box_y, box_w, box_h), QColor(tokens.SURFACE_2))
        painter.setPen(QPen(QColor(tokens.BORDER), 1))
        painter.drawRect(QRectF(box_x, box_y, box_w, box_h))
        painter.setFont(QFont("Consolas", 9))
        painter.setPen(QColor(tokens.TEXT))
        for index, line in enumerate(lines):
            painter.drawText(
                QRectF(box_x + 8, box_y + 5 + index * 18, box_w - 16, 18),
                int(Qt.AlignmentFlag.AlignVCenter),
                line,
            )

    @staticmethod
    def _fmt_price(value: float, span: float) -> str:
        digits = 3 if abs(span) < 1.0 else 2
        return f"{value:,.{digits}f}"

    @staticmethod
    def _fmt_number(value: Any) -> str:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return "-"
        if number != number:
            return "-"
        if abs(number) >= 10000:
            return f"{number / 10000:,.2f}万"
        if number == int(number):
            return f"{int(number):,}"
        return f"{number:,.2f}"

    # ---------- 交互 ----------
    def _index_at_x(self, x: float) -> int | None:
        if self._series is None or len(self._series.slots) == 0:
            return None
        left, _right, _top, _bottom, plot_w, _ph, _vt, _vh = self._margins()
        if x < left or x > left + plot_w:
            return None
        start, end = self.visible_range()
        count = max(1, end - start)
        step = plot_w / count
        index = start + int((x - left) / step)
        return max(start, min(end - 1, index))

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        pos = event.position()
        if self._drag_last_x is not None and self._series is not None:
            left, _r, _t, _b, plot_w, _ph, _vt, _vh = self._margins()
            start, end = self.visible_range()
            count = max(1, end - start)
            step = plot_w / count
            delta_slots = int(round((self._drag_last_x - pos.x()) / max(step, 1e-6)))
            if delta_slots:
                self._view_start = self._drag_last_start + delta_slots
                self._clamp_view()
                self.update()
            return
        self._mouse_y = float(pos.y())
        index = self._index_at_x(float(pos.x()))
        if index != self._hover_index:
            self._hover_index = index
            self.update()
            self._emit_hover()
        elif index is not None:
            self.update()

    def leaveEvent(self, _event: Any) -> None:  # noqa: N802 - Qt 命名
        self._hover_index = None
        self.update()
        self.hovered.emit(None)

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_last_x = int(event.position().x())
            self._drag_last_start = int(self._view_start)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_last_x = None
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def wheelEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        index = self._index_at_x(float(event.position().x()))
        delta = 1 if event.angleDelta().y() > 0 else -1
        self.zoom(delta, anchor_index=index)
        event.accept()

    def _emit_hover(self) -> None:
        if self._series is None or self._hover_index is None:
            self.hovered.emit(None)
            return
        pos = self._hover_index
        if pos < 0 or pos >= len(self._series.slots):
            self.hovered.emit(None)
            return
        stamp = self._series.slots[pos]
        present = bool(self._series.present.iloc[pos])
        payload: dict[str, Any] = {
            "index": int(pos),
            "time": stamp.strftime("%Y-%m-%d %H:%M"),
            "present": present,
            "forming": bool(
                self._series.forming_slot is not None
                and self._series.slots[pos] == self._series.forming_slot
            ),
        }
        if present:
            row = self._series.bars.iloc[pos]
            payload.update(
                {
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                    "close": float(row["close"]),
                    "volume": float(row["volume"]) if pd.notna(row["volume"]) else None,
                    "oi": float(row["oi"]) if pd.notna(row.get("oi")) else None,
                }
            )
        self.hovered.emit(payload)
