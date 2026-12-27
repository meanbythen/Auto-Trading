"""账户统计：区间整体情况、收益走势、品种结构、品种盈亏与胜率、盈亏日历。"""

from __future__ import annotations

import calendar
import math
from datetime import date, datetime, time
from typing import Any

from PySide6.QtCore import QDate, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDateEdit,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.account.signal_stats import (
    SPAN_DAYS,
    SignalReport,
    analyze_book,
    apply_ctp_override,
    format_factor,
    format_utilization,
    format_win_rate,
    span_bounds,
)
from src.qt_ui.theme import tokens
from src.qt_ui.widgets.card import Card
from src.utils.trading_day import futures_trading_day

STAT_TITLES = (
    ("win", "胜率"),
    ("payoff", "盈亏比"),
    ("drawdown", "最大回撤"),
    ("usage", "最大使用率"),
)

SYMBOL_HEADERS = ["品种", "笔数", "胜率", "盈亏比", "盈亏", "回撤", "使用率"]

LINE_COLORS = {
    "权益": "#4C8DFF",
    "市值权益": "#FF9F0A",
    "资金使用率": "#30D158",
    "收益率": "#FF9F0A",
    "盈亏": "#4C8DFF",
}

PIE_COLORS = (
    "#4C8DFF",
    "#36B6FF",
    "#2BD9C3",
    "#B78BFF",
    "#FFB84C",
    "#FF6B9A",
    "#8BC34A",
    "#FF8A65",
)


def _axis_money(value: float) -> str:
    """坐标轴上的金额，过万用「万」，避免挤在一起。"""
    if abs(value) >= 10000:
        return f"{value / 10000:.1f}万"
    return f"{value:,.0f}"


def _spread_indices(count: int, limit: int) -> list[int]:
    """在 count 个点里均匀挑不超过 limit 个下标，两边都要取到。"""
    if count <= 0:
        return []
    if count <= limit:
        return list(range(count))
    return sorted({round(index * (count - 1) / (limit - 1)) for index in range(limit)})


class _TrendChart(QWidget):
    """收益走势：折线（金额/百分比可分左右轴）或柱状（盈亏/收益率）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(220)
        self.setMouseTracking(True)
        self._mode = "权益"
        self._lines: list[tuple[str, list[tuple[datetime, float]], str, bool]] = []
        self._bars: list[tuple[date, float]] | None = None
        self._bars_percent = False
        self._empty = "还没有数据"
        self._hover_x: float | None = None
        self._hover_y: float = 0.0

    def set_lines(
        self,
        mode: str,
        series: list[tuple[str, list[tuple[datetime, float]], str, bool]],
        empty: str,
    ) -> None:
        self._mode = mode
        self._lines = list(series)
        self._bars = None
        self._empty = empty
        self._hover_x = None
        self.update()

    def set_bars(
        self,
        mode: str,
        points: list[tuple[date, float]],
        percent: bool,
        empty: str,
    ) -> None:
        self._mode = mode
        self._lines = []
        self._bars = list(points)
        self._bars_percent = percent
        self._empty = empty
        self._hover_x = None
        self.update()

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        self._hover_x = float(event.position().x())
        self._hover_y = float(event.position().y())
        self.update()

    def leaveEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        self._hover_x = None
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event: Any) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(tokens.SURFACE_1))
        painter.setFont(QFont("Microsoft YaHei UI", 8))
        if self._bars is not None:
            self._paint_bars(painter)
        else:
            self._paint_lines(painter)
        painter.end()

    # ---------- 折线 ----------
    def _paint_lines(self, painter: QPainter) -> None:
        width = max(self.width(), 1)
        height = max(self.height(), 1)
        series = [(name, points, color, percent) for name, points, color, percent in self._lines if points]
        if not series:
            self._empty_text(painter, self._empty)
            return
        money_values = [value for _n, points, _c, percent in series if not percent for _m, value in points]
        percent_values = [value for _n, points, _c, percent in series if percent for _m, value in points]
        dual = bool(money_values) and bool(percent_values)
        left_pad = 64
        right_pad = 56 if dual else 14
        top, bottom = 14, 24
        plot_w = max(width - left_pad - right_pad, 10)
        plot_h = max(height - top - bottom, 10)
        money_range = _value_range(money_values, include_zero=False)
        percent_range = _value_range(percent_values, include_zero=True)
        left_range = money_range if money_values else percent_range
        left_percent = not money_values

        def y_of(value: float, value_range: tuple[float, float]) -> float:
            low, high = value_range
            return top + plot_h * (1 - (value - low) / (high - low))

        for step in range(5):
            ratio = step / 4
            value = left_range[0] + (left_range[1] - left_range[0]) * ratio
            y = top + plot_h * (1 - ratio)
            painter.setPen(QPen(QColor(tokens.BORDER_SOFT), 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(left_pad, y), QPointF(width - right_pad, y))
            painter.setPen(QColor(tokens.TEXT_MUTED))
            if left_percent:
                text = f"{value:.1f}%"
            else:
                text = _axis_money(value)
            painter.drawText(2, int(y) + 4, text)

        if dual:
            for step in range(5):
                ratio = step / 4
                value = percent_range[0] + (percent_range[1] - percent_range[0]) * ratio
                y = top + plot_h * (1 - ratio)
                painter.setPen(QColor(tokens.TEXT_MUTED))
                painter.drawText(
                    QRectF(width - right_pad + 2, y - 8, right_pad - 4, 16),
                    int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                    f"{value:.1f}%",
                )

        moments = sorted({moment for _n, points, _c, _p in series for moment, _v in points})
        span_start = moments[0]
        span_end = moments[-1]
        total_seconds = max((span_end - span_start).total_seconds(), 1.0)

        def x_of(moment: datetime) -> float:
            if len(moments) == 1:
                return left_pad + plot_w / 2
            return left_pad + plot_w * (moment - span_start).total_seconds() / total_seconds

        painter.setPen(QColor(tokens.TEXT_SECONDARY))
        for index in _spread_indices(len(moments), 4):
            moment = moments[index]
            x = x_of(moment)
            painter.drawText(
                QRectF(x - 32, height - bottom + 4, 64, 16),
                int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
                moment.strftime("%m/%d"),
            )

        for _name, points, color, percent in series:
            value_range = percent_range if percent else money_range
            polygon = QPolygonF()
            for moment, value in points:
                polygon.append(QPointF(x_of(moment), y_of(value, value_range)))
            painter.setPen(QPen(QColor(color), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPolyline(polygon)
            if len(points) == 1:
                painter.setBrush(QColor(color))
                painter.drawEllipse(polygon.at(0), 3, 3)

        self._draw_line_hover(
            painter, series, moments, x_of, left_pad, right_pad, top, plot_h
        )

    def _draw_line_hover(
        self,
        painter: QPainter,
        series: list[tuple[str, list[tuple[datetime, float]], str, bool]],
        moments: list[datetime],
        x_of: Any,
        left_pad: int,
        right_pad: int,
        top: int,
        plot_h: int,
    ) -> None:
        """鼠标停在某一天时竖一条线，并在旁边浮出当天的数值。"""
        if self._hover_x is None or not moments:
            return
        width = max(self.width(), 1)
        x = min(max(self._hover_x, left_pad), width - right_pad)
        moment = min(moments, key=lambda item: abs(x_of(item) - x))
        line_x = x_of(moment)
        painter.setPen(QPen(QColor("#D7DEEA"), 1))
        painter.drawLine(QPointF(line_x, top), QPointF(line_x, top + plot_h))
        rows: list[tuple[str, str, str]] = []
        for name, points, color, percent in series:
            if not points:
                continue
            nearest = min(
                points,
                key=lambda item: abs((item[0] - moment).total_seconds()),
            )
            text = f"{nearest[1]:.2f}%" if percent else f"{nearest[1]:,.2f}"
            rows.append((name, color, text))
        self._draw_tooltip(painter, line_x, moment, rows)

    # ---------- 柱状 ----------
    def _paint_bars(self, painter: QPainter) -> None:
        width = max(self.width(), 1)
        height = max(self.height(), 1)
        points = self._bars or []
        if not points:
            self._empty_text(painter, self._empty)
            return
        left_pad, right_pad, top, bottom = 64, 14, 14, 24
        plot_w = max(width - left_pad - right_pad, 10)
        plot_h = max(height - top - bottom, 10)
        values = [value for _day, value in points]
        low, high = _value_range(values, include_zero=True)

        def y_of(value: float) -> float:
            return top + plot_h * (1 - (value - low) / (high - low))

        for step in range(5):
            ratio = step / 4
            value = low + (high - low) * ratio
            y = top + plot_h * (1 - ratio)
            painter.setPen(QPen(QColor(tokens.BORDER_SOFT), 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(left_pad, y), QPointF(width - right_pad, y))
            painter.setPen(QColor(tokens.TEXT_MUTED))
            text = f"{value:.1f}%" if self._bars_percent else _axis_money(value)
            painter.drawText(2, int(y) + 4, text)

        zero_y = y_of(0.0)
        painter.setPen(QPen(QColor(tokens.BORDER), 1))
        painter.drawLine(QPointF(left_pad, zero_y), QPointF(width - right_pad, zero_y))

        gap = plot_w / max(len(points), 1)
        bar_w = max(min(gap * 0.56, 30.0), 3.0)
        for index, (_day, value) in enumerate(points):
            x = left_pad + gap * index + (gap - bar_w) / 2
            y = y_of(value)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(tokens.PNL_PROFIT if value >= 0 else tokens.PNL_LOSS))
            if value >= 0:
                painter.drawRect(QRectF(x, y, bar_w, max(zero_y - y, 1)))
            else:
                painter.drawRect(QRectF(x, zero_y, bar_w, max(y - zero_y, 1)))

        painter.setPen(QColor(tokens.TEXT_SECONDARY))
        for index in _spread_indices(len(points), 4):
            day = points[index][0]
            x = left_pad + gap * index + gap / 2
            painter.drawText(
                QRectF(x - 32, height - bottom + 4, 64, 16),
                int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
                day.strftime("%m/%d"),
            )

        self._draw_bar_hover(painter, points, left_pad, right_pad, top, plot_h, gap)

    def _draw_bar_hover(
        self,
        painter: QPainter,
        points: list[tuple[date, float]],
        left_pad: int,
        right_pad: int,
        top: int,
        plot_h: int,
        gap: float,
    ) -> None:
        if self._hover_x is None or not points or gap <= 0:
            return
        width = max(self.width(), 1)
        x = min(max(self._hover_x, left_pad), width - right_pad)
        index = int((x - left_pad) / gap)
        index = min(max(index, 0), len(points) - 1)
        day, value = points[index]
        line_x = left_pad + gap * index + gap / 2
        painter.setPen(QPen(QColor("#D7DEEA"), 1))
        painter.drawLine(QPointF(line_x, top), QPointF(line_x, top + plot_h))
        text = f"{value:+.2f}%" if self._bars_percent else f"{value:+,.2f}"
        color = tokens.PNL_PROFIT if value >= 0 else tokens.PNL_LOSS
        self._draw_tooltip(
            painter, line_x, datetime.combine(day, time.min), [(self._mode, color, text)]
        )

    def _draw_tooltip(
        self,
        painter: QPainter,
        anchor_x: float,
        moment: datetime,
        rows: list[tuple[str, str, str]],
    ) -> None:
        title = (
            moment.strftime("%Y/%m/%d %H:%M")
            if (moment.hour or moment.minute)
            else moment.strftime("%Y/%m/%d")
        )
        painter.setFont(QFont("Microsoft YaHei UI", 9))
        metrics = painter.fontMetrics()
        width = metrics.horizontalAdvance(title)
        for name, _color, text in rows:
            width = max(
                width, metrics.horizontalAdvance(name) + metrics.horizontalAdvance(text) + 28
            )
        box_w = float(max(width + 24, 156))
        box_h = float(28 + 18 * len(rows))
        box_x = anchor_x + 14
        if box_x + box_w > self.width() - 6:
            box_x = anchor_x - box_w - 14
        box_x = max(6.0, box_x)
        box_y = min(
            max(self._hover_y - box_h / 2, 6.0),
            max(self.height() - box_h - 6.0, 6.0),
        )
        painter.setPen(QPen(QColor(tokens.BORDER), 1))
        painter.setBrush(QColor(tokens.SURFACE_2))
        painter.drawRoundedRect(QRectF(box_x, box_y, box_w, box_h), 5, 5)
        painter.setPen(QColor(tokens.TEXT))
        painter.drawText(int(box_x + 12), int(box_y + 21), title)
        for index, (name, color, text) in enumerate(rows):
            y = box_y + 40 + index * 18
            painter.setPen(QColor(tokens.TEXT_SECONDARY))
            painter.drawText(int(box_x + 12), int(y), name)
            painter.setPen(QColor(color))
            painter.drawText(
                QRectF(box_x + 12, y - 13, box_w - 24, 16),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                text,
            )

    def _empty_text(self, painter: QPainter, text: str) -> None:
        painter.setPen(QColor(tokens.TEXT_MUTED))
        painter.drawText(16, max(self.height(), 1) // 2, text)


def _value_range(values: list[float], *, include_zero: bool) -> tuple[float, float]:
    """给一条线或一组柱子留一点上下空白。"""
    if not values:
        return (0.0, 1.0)
    low = min(values)
    high = max(values)
    if include_zero:
        low = min(low, 0.0)
        high = max(high, 0.0)
    if high - low < 1e-9:
        pad = max(abs(high) * 0.1, 1.0)
        return (low - pad, high + pad)
    pad = (high - low) * 0.08
    return (low - pad, high + pad)


def pie_slice_at(
    px: float,
    py: float,
    *,
    cx: float,
    cy: float,
    radius: float,
    hole_r: float,
    shares: list[float],
) -> int | None:
    """
    判断鼠标落在环形图哪一块。

    与绘制一致：从正上方（12 点）起顺时针扫。屏幕坐标 y 向下。
    返回扇区下标；落在中空、环外或无数据时返回 None。
    """
    if not shares or radius <= 0:
        return None
    dx = px - cx
    dy = py - cy
    dist = math.hypot(dx, dy)
    if dist < hole_r or dist > radius:
        return None
    # 标准极角：0° 在正右，逆时针为正。屏幕 y 向下，用 -dy 翻成数学坐标系。
    angle = math.degrees(math.atan2(-dy, dx)) % 360.0
    # 转成「从正上顺时针扫过了多少度」：正上=0，正右=90，正下=180，正左=270。
    clockwise_from_top = (90.0 - angle) % 360.0
    acc = 0.0
    last = len(shares) - 1
    for idx, share in enumerate(shares):
        span = max(0.0, float(share)) * 360.0
        next_acc = acc + span
        # 最后一块吃掉 360° 浮点尾差，避免缝上点不中。
        if idx == last:
            if clockwise_from_top >= acc - 1e-9:
                return idx
        elif acc <= clockwise_from_top < next_acc:
            return idx
        acc = next_acc
    return None


class _TurnoverPie(QWidget):
    """品种结构：环形图，右侧列品种和占比；鼠标悬停显示精确浮窗。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(220)
        self.setMouseTracking(True)
        self._items: list[tuple[str, float, float]] = []
        self._hover_index: int | None = None
        self._hover_point: QPointF | None = None

    def set_data(self, items: list[tuple[str, float]]) -> None:
        total = sum(max(amount, 0.0) for _name, amount in items)
        self._items = [
            (name, amount, amount / total) for name, amount in items if total > 0
        ]
        self._hover_index = None
        self.update()

    def _pie_geometry(self) -> tuple[QRectF, float, float, float]:
        """与 paintEvent 共用：矩形、圆心半径、内孔半径。"""
        size = min(max(self.height() - 24, 80), max(int(self.width() * 0.46), 80), 190)
        rect = QRectF(10, (self.height() - size) / 2, size, size)
        radius = size / 2.0
        hole_r = radius * 0.31
        return rect, radius, hole_r, float(size)

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        pos = event.position()
        self._hover_point = pos
        self._hover_index = self._hit_test(float(pos.x()), float(pos.y()))
        # 同一块里移动也要重画，浮窗才能跟着鼠标走。
        self.update()

    def leaveEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        self._hover_index = None
        self._hover_point = None
        self.update()
        super().leaveEvent(event)

    def _hit_test(self, px: float, py: float) -> int | None:
        """返回命中的扇形下标；没命中返回 None。"""
        if not self._items:
            return None
        rect, radius, hole_r, _size = self._pie_geometry()
        return pie_slice_at(
            px,
            py,
            cx=rect.center().x(),
            cy=rect.center().y(),
            radius=radius,
            hole_r=hole_r,
            shares=[share for _name, _amount, share in self._items],
        )

    def paintEvent(self, _event: Any) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(tokens.SURFACE_1))
        painter.setFont(QFont("Microsoft YaHei UI", 9))
        width = max(self.width(), 1)
        height = max(self.height(), 1)
        if not self._items:
            painter.setPen(QColor(tokens.TEXT_MUTED))
            painter.drawText(16, height // 2, "这段时间还没有成交")
            painter.end()
            return
        rect, _radius, _hole_r, size = self._pie_geometry()
        start = 90 * 16
        for index, (_name, _amount, share) in enumerate(self._items):
            # Qt：正角度逆时针；负 span = 从 start 顺时针画，与命中测试一致。
            span = int(round(-share * 360 * 16))
            painter.setPen(Qt.PenStyle.NoPen)
            color = QColor(PIE_COLORS[index % len(PIE_COLORS)])
            if self._hover_index == index:
                # 悬停高亮：同色加亮描边
                painter.setBrush(color.lighter(115))
                painter.setPen(QPen(color, 2))
            else:
                painter.setBrush(color)
            painter.drawPie(rect, start, span)
            start += span
        hole = rect.adjusted(size * 0.31, size * 0.31, -size * 0.31, -size * 0.31)
        painter.setBrush(QColor(tokens.SURFACE_1))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(hole)

        legend_x = int(rect.right()) + 22
        legend_w = max(width - legend_x - 12, 60)
        painter.setPen(QColor(tokens.TEXT_MUTED))
        painter.setFont(QFont("Microsoft YaHei UI", 8))
        painter.drawText(legend_x, 30, "品种")
        painter.drawText(
            QRectF(legend_x + legend_w - 80, 18, 80, 16),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            "占比",
        )
        painter.setFont(QFont("Microsoft YaHei UI", 9))
        row_y = 52
        for index, (name, _amount, share) in enumerate(self._items[:12]):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(PIE_COLORS[index % len(PIE_COLORS)]))
            painter.drawEllipse(QPointF(legend_x + 5, row_y - 4), 4, 4)
            painter.setPen(QColor(tokens.TEXT))
            painter.drawText(legend_x + 16, row_y, name)
            painter.setPen(QColor(tokens.TEXT_SECONDARY))
            painter.drawText(
                QRectF(legend_x + legend_w - 80, row_y - 10, 80, 16),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                f"{share * 100:.2f}%",
            )
            row_y += 22

        self._draw_pie_hover(painter)
        painter.end()

    def _draw_pie_hover(self, painter: QPainter) -> None:
        if self._hover_index is None or self._hover_point is None:
            return
        if self._hover_index < 0 or self._hover_index >= len(self._items):
            return
        name, amount, share = self._items[self._hover_index]
        painter.setFont(QFont("Microsoft YaHei UI", 9))
        metrics = painter.fontMetrics()
        title = name
        value_text = f"{amount:,.2f}  ({share * 100:.2f}%)"
        w = max(
            metrics.horizontalAdvance(title),
            metrics.horizontalAdvance(value_text),
        ) + 28
        box_w = float(max(w, 156))
        box_h = 42.0
        px = float(self._hover_point.x()) + 14
        py = float(self._hover_point.y()) - box_h - 6
        if px + box_w > self.width() - 6:
            px = float(self._hover_point.x()) - box_w - 14
        px = max(6.0, px)
        py = min(max(py, 6.0), max(self.height() - box_h - 6.0, 6.0))
        painter.setPen(QPen(QColor(tokens.BORDER), 1))
        painter.setBrush(QColor(tokens.SURFACE_2))
        painter.drawRoundedRect(QRectF(px, py, box_w, box_h), 5, 5)
        painter.setPen(QColor(tokens.TEXT))
        painter.drawText(int(px + 10), int(py + 18), title)
        painter.setPen(QColor(tokens.TEXT_SECONDARY))
        painter.drawText(int(px + 10), int(py + 35), value_text)


class _SymbolChart(QWidget):
    """品种盈亏与胜率：柱子是盈亏，点是胜率；鼠标悬停显示精确浮窗。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(220)
        self.setMouseTracking(True)
        self._rows: list[tuple[str, float, float | None]] = []
        self._hover_index: int | None = None
        self._hover_point: QPointF | None = None

    def set_data(self, rows: list[tuple[str, float, float | None]]) -> None:
        self._rows = list(rows)
        self.setMinimumWidth(max(360, len(rows) * 76))
        self._hover_index = None
        self.update()

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        pos = event.position()
        self._hover_point = pos
        idx = self._hit_test(float(pos.x()))
        if idx != self._hover_index:
            self._hover_index = idx
            self.update()

    def leaveEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        self._hover_index = None
        self._hover_point = None
        self.update()
        super().leaveEvent(event)

    def _hit_test(self, px: float) -> int | None:
        if not self._rows:
            return None
        left_pad, right_pad = 58, 58
        plot_w = max(self.width() - left_pad - right_pad, 10)
        gap = plot_w / max(len(self._rows), 1)
        if gap <= 0:
            return None
        index = int((px - left_pad) / gap)
        index = min(max(index, 0), len(self._rows) - 1)
        return index

    def paintEvent(self, _event: Any) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(tokens.SURFACE_1))
        painter.setFont(QFont("Microsoft YaHei UI", 8))
        width = max(self.width(), 1)
        height = max(self.height(), 1)
        rows = self._rows
        if not rows:
            painter.setPen(QColor(tokens.TEXT_MUTED))
            painter.drawText(16, height // 2, "这段时间还没有平仓品种")
            painter.end()
            return
        left_pad, right_pad, top, bottom = 58, 58, 14, 26
        plot_w = max(width - left_pad - right_pad, 10)
        plot_h = max(height - top - bottom, 10)
        pnl_values = [pnl for _symbol, pnl, _rate in rows]
        low, high = _value_range(pnl_values, include_zero=True)

        def y_of(pnl: float) -> float:
            return top + plot_h * (1 - (pnl - low) / (high - low))

        for step in range(5):
            ratio = step / 4
            value = low + (high - low) * ratio
            y = top + plot_h * (1 - ratio)
            painter.setPen(QPen(QColor(tokens.BORDER_SOFT), 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(left_pad, y), QPointF(width - right_pad, y))
            painter.setPen(QColor(tokens.TEXT_MUTED))
            painter.drawText(2, int(y) + 4, _axis_money(value))
            rate = ratio * 100
            painter.drawText(
                QRectF(width - right_pad + 2, y - 8, right_pad - 4, 16),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                f"{rate:.2f}%",
            )

        zero_y = y_of(0.0)
        painter.setPen(QPen(QColor(tokens.BORDER), 1))
        painter.drawLine(QPointF(left_pad, zero_y), QPointF(width - right_pad, zero_y))

        gap = plot_w / max(len(rows), 1)
        bar_w = max(min(gap * 0.5, 26.0), 4.0)
        for index, (symbol, pnl, rate) in enumerate(rows):
            x = left_pad + gap * index + (gap - bar_w) / 2
            y = y_of(pnl)
            painter.setPen(Qt.PenStyle.NoPen)
            color = tokens.PNL_PROFIT if pnl >= 0 else tokens.PNL_LOSS
            if self._hover_index == index:
                # 悬停高亮：描边 + 加亮
                painter.setBrush(QColor(color).lighter(115))
                painter.setPen(QPen(QColor(color), 2))
            else:
                painter.setBrush(QColor(color))
            if pnl >= 0:
                painter.drawRect(QRectF(x, y, bar_w, max(zero_y - y, 1)))
            else:
                painter.drawRect(QRectF(x, zero_y, bar_w, max(y - zero_y, 1)))
            if rate is not None:
                dot_y = top + plot_h * (1 - max(0.0, min(rate, 1.0)))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(tokens.WARN))
                painter.drawEllipse(QPointF(x + bar_w / 2, dot_y), 3.5, 3.5)
            painter.setPen(QColor(tokens.TEXT_SECONDARY))
            painter.drawText(
                QRectF(left_pad + gap * index, height - bottom + 6, gap, 16),
                int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
                symbol,
            )

        self._draw_symbol_hover(painter, gap, left_pad, right_pad, top, plot_h)
        painter.end()

    def _draw_symbol_hover(
        self,
        painter: QPainter,
        gap: float,
        left_pad: int,
        right_pad: int,
        top: int,
        plot_h: int,
    ) -> None:
        if self._hover_index is None or self._hover_point is None:
            return
        idx = self._hover_index
        if idx < 0 or idx >= len(self._rows):
            return
        symbol, pnl, rate = self._rows[idx]
        px = float(self._hover_point.x())
        line_x = left_pad + gap * idx + gap / 2
        painter.setPen(QPen(QColor("#D7DEEA"), 1))
        painter.drawLine(QPointF(line_x, top), QPointF(line_x, top + plot_h))

        painter.setFont(QFont("Microsoft YaHei UI", 9))
        metrics = painter.fontMetrics()
        lines = [(symbol, None), ("盈亏", "#4C8DFF", f"{pnl:+,.2f}")]
        if rate is not None:
            lines.append(("胜率", tokens.WARN, f"{rate * 100:.2f}%"))
        # 算宽
        body_w = 0
        for _label, _c, text in lines[1:]:
            body_w = max(body_w, metrics.horizontalAdvance("盈亏") + metrics.horizontalAdvance(text) + 28)
        body_w = max(body_w, metrics.horizontalAdvance(symbol) + 24)
        box_w = float(max(body_w, 128))
        box_h = float(28 + 18 * len(lines[1:]))
        box_x = px + 14
        if box_x + box_w > self.width() - 6:
            box_x = px - box_w - 14
        box_x = max(6.0, box_x)
        box_y = min(max(float(self._hover_point.y()) - box_h / 2, 6.0), max(self.height() - box_h - 6.0, 6.0))
        painter.setPen(QPen(QColor(tokens.BORDER), 1))
        painter.setBrush(QColor(tokens.SURFACE_2))
        painter.drawRoundedRect(QRectF(box_x, box_y, box_w, box_h), 5, 5)
        painter.setPen(QColor(tokens.TEXT))
        painter.drawText(int(box_x + 10), int(box_y + 18), symbol)
        for i, (label, color, text) in enumerate(lines[1:]):
            row_y = box_y + 38 + i * 18
            painter.setPen(QColor(tokens.TEXT_SECONDARY))
            painter.drawText(int(box_x + 10), int(row_y), label)
            painter.setPen(QColor(color))
            painter.drawText(
                QRectF(box_x + 10, row_y - 13, box_w - 20, 16),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                text,
            )


class AccountStatsPanel(QWidget):
    """按当前账本和所选区间刷新整体情况、收益走势、品种结构和日历。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._book: dict[str, Any] | None = None
        self._cfg: dict[str, Any] = {}
        self._span = "全部"
        self._span_start: date | None = None
        self._span_end: date = futures_trading_day()
        self._trend_tab = "权益"
        self._return_mode = "累计收益率"
        self._pnl_mode = "当日盈亏"
        self._cal_mode = "金额"
        # 日历口径：逐日盯市（默认，对齐同花顺/结算单）｜平仓落账（只在平仓日记整笔）。
        self._cal_basis = "逐日盯市"
        self._root: Any = None
        self._structure_tab = "按成交额"  # 按成交额 / 按盈利占比 / 按亏损占比
        self._report: SignalReport | None = None
        self._cal_month = futures_trading_day().replace(day=1)
        self._detail_values: dict[str, QLabel] = {}
        self._build_ui()

    # ---------- 界面 ----------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(12)
        layout.addWidget(self._build_span_card())
        layout.addWidget(self._build_overview())
        layout.addWidget(self._build_trend_card())
        layout.addLayout(self._build_structure_row())
        layout.addWidget(self._build_symbol_table())
        layout.addWidget(self._build_calendar_card())
        layout.addStretch(1)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)

    def _build_span_card(self) -> Card:
        card = Card("统计区间", "自定义区间按期货交易日算，夜盘归到次日。")
        row = QHBoxLayout()
        row.setSpacing(6)
        self._span_buttons: dict[str, QPushButton] = {}
        for name in (*SPAN_DAYS.keys(), "指定"):
            button = QPushButton(name)
            button.setMinimumWidth(62)
            button.clicked.connect(lambda _checked=False, key=name: self._on_span(key))
            self._span_buttons[name] = button
            row.addWidget(button)
        row.addStretch(1)
        card.body().addLayout(row)

        custom = QWidget()
        custom_row = QHBoxLayout(custom)
        custom_row.setContentsMargins(0, 0, 0, 0)
        custom_row.setSpacing(8)
        today = futures_trading_day()
        today_q = QDate(today.year, today.month, today.day)
        self._start_edit = QDateEdit()
        self._start_edit.setCalendarPopup(True)
        self._start_edit.setDisplayFormat("yyyy-MM-dd")
        self._start_edit.setDate(today_q.addMonths(-1))
        self._end_edit = QDateEdit()
        self._end_edit.setCalendarPopup(True)
        self._end_edit.setDisplayFormat("yyyy-MM-dd")
        self._end_edit.setDate(today_q)
        custom_row.addWidget(self._start_edit)
        custom_row.addWidget(QLabel("—"))
        custom_row.addWidget(self._end_edit)
        query = QPushButton("查询")
        query.setObjectName("Primary")
        query.clicked.connect(self.refresh)
        custom_row.addWidget(query)
        custom_row.addStretch(1)
        card.body().addWidget(custom)
        self._custom_row = custom
        custom.setVisible(False)
        self._style_choices(self._span_buttons, self._span)
        return card

    def _build_overview(self) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        outer = QVBoxLayout(card)
        outer.setContentsMargins(16, 12, 16, 12)
        outer.setSpacing(4)

        title = QLabel("交易盈亏")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet(f"color: {tokens.TEXT_SECONDARY}; font-size: 10pt;")
        outer.addWidget(title)
        self.overview_pnl = QLabel("-")
        self.overview_pnl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.overview_pnl.setStyleSheet(
            f"color: {tokens.TEXT_MUTED}; font-size: 24pt; font-weight: 600;"
            f" font-family: {tokens.FONT_MONO};"
        )
        outer.addWidget(self.overview_pnl)
        self.overview_return = QLabel("收益率 —")
        self.overview_return.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.overview_return.setStyleSheet(
            f"color: {tokens.TEXT_SECONDARY}; font-size: 10pt;"
        )
        outer.addWidget(self.overview_return)
        self.overview_range = QLabel("")
        self.overview_range.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.overview_range.setStyleSheet(
            f"color: {tokens.TEXT_MUTED}; font-size: 8pt;"
        )
        outer.addWidget(self.overview_range)

        metrics = QHBoxLayout()
        metrics.setSpacing(8)
        self.stat_values: dict[str, QLabel] = {}
        for key, label in STAT_TITLES:
            box = QVBoxLayout()
            box.setSpacing(1)
            value = QLabel("—")
            value.setAlignment(Qt.AlignmentFlag.AlignCenter)
            value.setStyleSheet(
                f"color: {tokens.TEXT}; font-size: 13pt;"
                f" font-family: {tokens.FONT_MONO};"
            )
            title_label = QLabel(label)
            title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            title_label.setStyleSheet(
                f"color: {tokens.TEXT_MUTED}; font-size: 9pt;"
            )
            box.addWidget(value)
            box.addWidget(title_label)
            metrics.addLayout(box, 1)
            self.stat_values[key] = value
        outer.addSpacing(6)
        outer.addLayout(metrics)
        outer.addSpacing(8)

        panels = QHBoxLayout()
        panels.setSpacing(10)
        left, self._left_values = self._detail_panel(
            "权益变动",
            (
                ("start_equity", "期初权益"),
                ("deposit", "入金"),
                ("withdraw", "出金"),
                ("close_pnl", "平仓盈亏"),
                ("commission", "手续费"),
                ("pnl", "交易盈亏"),
                ("other", "其他差额"),
                ("end_equity", "期末权益"),
                ("margin", "持仓保证金"),
                ("available", "可用资金"),
            ),
        )
        right, self._right_values = self._detail_panel(
            "交易质量",
            (
                ("trades", "成交笔数"),
                ("win_days", "盈利天数"),
                ("loss_days", "亏损天数"),
                ("drawdown", "最大回撤"),
                ("usage", "最大使用率"),
                ("return", "收益率"),
            ),
        )
        self._detail_values = {**self._left_values, **self._right_values}
        panels.addWidget(left, 1)
        panels.addWidget(right, 1)
        outer.addLayout(panels)
        return card

    @staticmethod
    def _detail_panel(
        title: str, rows: tuple[tuple[str, str], ...]
    ) -> tuple[QFrame, dict[str, QLabel]]:
        frame = QFrame()
        frame.setObjectName("CardInner")
        grid = QGridLayout(frame)
        grid.setContentsMargins(12, 10, 12, 10)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)
        grid.setColumnStretch(1, 1)
        head = QLabel(title)
        head.setStyleSheet(f"color: {tokens.TEXT_MUTED}; font-size: 8pt;")
        grid.addWidget(head, 0, 0, 1, 2)
        values: dict[str, QLabel] = {}
        for row, (key, label) in enumerate(rows, start=1):
            name = QLabel(label)
            name.setStyleSheet(f"color: {tokens.TEXT_SECONDARY}; font-size: 9pt;")
            value = QLabel("—")
            value.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            value.setStyleSheet(
                f"color: {tokens.TEXT}; font-size: 9pt; font-family: {tokens.FONT_MONO};"
            )
            grid.addWidget(name, row, 0)
            grid.addWidget(value, row, 1)
            values[key] = value
        return frame, values

    def _build_trend_card(self) -> Card:
        card = Card("收益走势", "权益按金额；资金使用率按右轴百分比。")
        tab_row = QHBoxLayout()
        tab_row.addStretch(1)
        self._tab_buttons: dict[str, QPushButton] = {}
        for name in ("权益", "收益率", "盈亏"):
            button = QPushButton("账户权益" if name == "权益" else name)
            button.setMinimumWidth(96)
            button.clicked.connect(
                lambda _checked=False, key=name: self._on_trend_tab(key)
            )
            self._tab_buttons[name] = button
            tab_row.addWidget(button)
        tab_row.addStretch(1)
        card.body().addLayout(tab_row)

        self._option_hosts: dict[str, QWidget] = {}
        self._equity_checks: dict[str, QCheckBox] = {}
        equity_host = QWidget()
        equity_row = QHBoxLayout(equity_host)
        equity_row.setContentsMargins(0, 0, 0, 0)
        equity_row.setSpacing(18)
        equity_row.addStretch(1)
        for name in ("权益", "市值权益", "资金使用率"):
            check = QCheckBox("账户权益" if name == "权益" else name)
            check.setChecked(name == "权益")
            color = LINE_COLORS[name]
            check.setStyleSheet(
                f"QCheckBox::indicator:checked {{ background-color: {color};"
                f" border-color: {color}; }}"
            )
            if name == "资金使用率":
                check.toggled.connect(lambda _checked=False: self._refresh_trend())
            else:
                check.toggled.connect(
                    lambda checked=False, key=name: self._on_equity_toggle(key, checked)
                )
            self._equity_checks[name] = check
            equity_row.addWidget(check)
        equity_row.addStretch(1)
        card.body().addWidget(equity_host)
        self._option_hosts["权益"] = equity_host

        self._return_radios: dict[str, QRadioButton] = {}
        return_host = QWidget()
        return_row = QHBoxLayout(return_host)
        return_row.setContentsMargins(0, 0, 0, 0)
        return_row.setSpacing(18)
        return_row.addStretch(1)
        group = QButtonGroup(return_host)
        for name in ("当日收益率", "累计收益率", "最大本金收益率"):
            radio = QRadioButton(name)
            radio.setChecked(name == self._return_mode)
            radio.toggled.connect(
                lambda checked=False, key=name: self._on_return_mode(key, checked)
            )
            group.addButton(radio)
            self._return_radios[name] = radio
            return_row.addWidget(radio)
        return_row.addStretch(1)
        card.body().addWidget(return_host)
        self._option_hosts["收益率"] = return_host

        self._pnl_radios: dict[str, QRadioButton] = {}
        pnl_host = QWidget()
        pnl_row = QHBoxLayout(pnl_host)
        pnl_row.setContentsMargins(0, 0, 0, 0)
        pnl_row.setSpacing(18)
        pnl_row.addStretch(1)
        pnl_group = QButtonGroup(pnl_host)
        for name in ("当日盈亏", "累计盈亏"):
            radio = QRadioButton(name)
            radio.setChecked(name == self._pnl_mode)
            radio.toggled.connect(
                lambda checked=False, key=name: self._on_pnl_mode(key, checked)
            )
            pnl_group.addButton(radio)
            self._pnl_radios[name] = radio
            pnl_row.addWidget(radio)
        pnl_row.addStretch(1)
        card.body().addWidget(pnl_host)
        self._option_hosts["盈亏"] = pnl_host

        self.chart = _TrendChart()
        card.body().addWidget(self.chart, 1)
        self._style_choices(self._tab_buttons, self._trend_tab)
        for name, host in self._option_hosts.items():
            host.setVisible(name == self._trend_tab)
        return card

    def _build_structure_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(12)
        pie_card = Card("品种结构", "环形图展示各品种贡献占比")
        pie_tabs = QHBoxLayout()
        pie_tabs.setSpacing(6)
        pie_tabs.addStretch(1)
        self._pie_tabs: dict[str, QPushButton] = {}
        for name in ("按成交额", "按盈利占比", "按亏损占比"):
            button = QPushButton(name)
            button.setMinimumWidth(96)
            button.clicked.connect(
                lambda _checked=False, key=name: self._on_structure_tab(key)
            )
            self._pie_tabs[name] = button
            pie_tabs.addWidget(button)
        pie_tabs.addStretch(1)
        pie_card.body().addLayout(pie_tabs)
        self.pie = _TurnoverPie()
        pie_card.body().addWidget(self.pie, 1)
        row.addWidget(pie_card, 1)
        self._style_choices(self._pie_tabs, self._structure_tab)

        chart_card = Card("品种盈亏与胜率", "柱是盈亏（左轴），点是胜率（右轴）")
        legend = QHBoxLayout()
        legend.setSpacing(16)
        legend.addStretch(1)
        profit = QLabel("▬ 盈亏")
        profit.setStyleSheet(f"color: {tokens.PNL_PROFIT}; font-size: 9pt;")
        rate = QLabel("● 胜率")
        rate.setStyleSheet(f"color: {tokens.WARN}; font-size: 9pt;")
        legend.addWidget(profit)
        legend.addWidget(rate)
        legend.addStretch(1)
        chart_card.body().addLayout(legend)
        self.symbol_chart = _SymbolChart()
        chart_scroll = QScrollArea()
        chart_scroll.setWidgetResizable(True)
        chart_scroll.setFrameShape(QFrame.Shape.NoFrame)
        chart_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        chart_scroll.setWidget(self.symbol_chart)
        chart_card.body().addWidget(chart_scroll, 1)
        row.addWidget(chart_card, 1)
        return row

    def _build_symbol_table(self) -> Card:
        card = Card("分品种明细")
        self.symbol_table = QTableWidget(0, len(SYMBOL_HEADERS))
        self.symbol_table.setHorizontalHeaderLabels(SYMBOL_HEADERS)
        self.symbol_table.verticalHeader().setVisible(False)
        self.symbol_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.symbol_table.setAlternatingRowColors(True)
        self.symbol_table.setMinimumHeight(130)
        self.symbol_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        card.body().addWidget(self.symbol_table)
        return card

    def _build_calendar_card(self) -> Card:
        card = Card(
            "盈亏日历",
            "按期货交易日；红为赚、绿为亏。逐日盯市=按每天结算价把持仓浮盈浮亏记到当天"
            "（对齐同花顺/期货公司结算单）；平仓落账=只在平仓日记整笔实际盈亏（含手续费）。",
        )
        basis_row = QHBoxLayout()
        basis_row.setSpacing(18)
        basis_row.addStretch(1)
        self._cal_basis_radios: dict[str, QRadioButton] = {}
        basis_group = QButtonGroup(card)
        for name in ("逐日盯市", "平仓落账"):
            radio = QRadioButton(name)
            radio.setChecked(name == self._cal_basis)
            radio.setToolTip(
                "逐日盯市：每天按结算价重估持仓，隔夜仓位浮动也记当天；对齐同花顺/结算单"
                if name == "逐日盯市"
                else "平仓落账：只在平仓当天记这笔的真实盈亏（实际开平点位＋手续费），持仓期间不记"
            )
            radio.toggled.connect(
                lambda checked=False, key=name: self._on_cal_basis(key, checked)
            )
            basis_group.addButton(radio)
            self._cal_basis_radios[name] = radio
            basis_row.addWidget(radio)
        basis_row.addStretch(1)
        card.body().addLayout(basis_row)

        mode_row = QHBoxLayout()
        mode_row.setSpacing(18)
        mode_row.addStretch(1)
        self._cal_radios: dict[str, QRadioButton] = {}
        group = QButtonGroup(card)
        for name in ("金额", "收益率"):
            radio = QRadioButton(name)
            radio.setChecked(name == self._cal_mode)
            radio.toggled.connect(
                lambda checked=False, key=name: self._on_cal_mode(key, checked)
            )
            group.addButton(radio)
            self._cal_radios[name] = radio
            mode_row.addWidget(radio)
        mode_row.addStretch(1)
        card.body().addLayout(mode_row)

        head = QHBoxLayout()
        head.setSpacing(6)
        head.addStretch(1)
        prev_btn = QPushButton("‹")
        prev_btn.setObjectName("Ghost")
        prev_btn.setFixedWidth(32)
        prev_btn.clicked.connect(lambda: self._shift_month(-1))
        head.addWidget(prev_btn)
        self.cal_month_label = QLabel("")
        self.cal_month_label.setStyleSheet("font-weight: 600; font-size: 11pt;")
        self.cal_month_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cal_month_label.setMinimumWidth(130)
        head.addWidget(self.cal_month_label)
        next_btn = QPushButton("›")
        next_btn.setObjectName("Ghost")
        next_btn.setFixedWidth(32)
        next_btn.clicked.connect(lambda: self._shift_month(1))
        head.addWidget(next_btn)
        head.addStretch(1)
        card.body().addLayout(head)

        self.calendar_grid = QGridLayout()
        self.calendar_grid.setHorizontalSpacing(4)
        self.calendar_grid.setVerticalSpacing(4)
        card.body().addLayout(self.calendar_grid)

        self.cal_total_label = QLabel("")
        self.cal_total_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cal_total_label.setStyleSheet("font-size: 11pt; font-weight: 600;")
        card.body().addWidget(self.cal_total_label)
        note = QLabel("— 以上数据仅供参考，请以期货公司结算为准 —")
        note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        note.setStyleSheet(f"color: {tokens.TEXT_MUTED}; font-size: 8pt;")
        card.body().addWidget(note)
        return card

    @staticmethod
    def _style_choices(buttons: dict[str, QPushButton], selected: str) -> None:
        for name, button in buttons.items():
            button.setObjectName("Primary" if name == selected else "Ghost")
            button.style().unpolish(button)
            button.style().polish(button)

    # ---------- 刷新 ----------
    def set_book(
        self,
        book: dict[str, Any] | None,
        cfg: dict[str, Any],
        root: Any = None,
    ) -> None:
        self._book = book if isinstance(book, dict) else None
        self._cfg = cfg or {}
        self._root = root
        self.refresh()

    def refresh(self) -> None:
        book = self._book
        start, end = self._bounds()
        self._span_start = start
        self._span_end = end
        if not book:
            self._report = None
            self.overview_pnl.setText("-")
            self.overview_pnl.setStyleSheet(
                f"color: {tokens.TEXT_MUTED}; font-size: 24pt; font-weight: 600;"
                f" font-family: {tokens.FONT_MONO};"
            )
            self.overview_return.setText("收益率 —")
            self.overview_return.setStyleSheet(
                f"color: {tokens.TEXT_SECONDARY}; font-size: 10pt;"
            )
            self.overview_range.setText("")
            for value in self.stat_values.values():
                value.setText("—")
            for value in self._detail_values.values():
                value.setText("—")
            self.symbol_table.setRowCount(0)
            self.chart.set_bars("当日盈亏", [], False, "还没有成交")
            self.pie.set_data([])
            self.symbol_chart.set_data([])
            self._render_calendar()
            return

        rates = self._margin_rates()
        settlements = self._settlements(book)
        report = analyze_book(
            book,
            start=start,
            end=end,
            margin_rates=rates,
            settlements=settlements,
        )
        apply_ctp_override(report, book, start, end, margin_rates=rates)
        self._report = report
        self._fill_overview(report)
        self._fill_symbols(report)
        self._refresh_trend()
        self._fill_structure(report)
        self._render_calendar()

    def _bounds(self) -> tuple[date | None, date]:
        if self._span == "指定":
            start = self._qdate(self._start_edit)
            end = self._qdate(self._end_edit)
            if start > end:
                start, end = end, start
            return start, end
        return span_bounds(self._span, futures_trading_day())

    @staticmethod
    def _qdate(edit: QDateEdit) -> date:
        value = edit.date()
        return date(value.year(), value.month(), value.day())

    def _fill_overview(self, report: SignalReport) -> None:
        summary = report.summary
        stat = report.account
        tone = (
            tokens.PNL_PROFIT
            if summary.pnl > 0
            else (tokens.PNL_LOSS if summary.pnl < 0 else tokens.TEXT_MUTED)
        )
        self.overview_pnl.setText(f"{summary.pnl:+,.2f}")
        self.overview_pnl.setStyleSheet(
            f"color: {tone}; font-size: 24pt; font-weight: 600;"
            f" font-family: {tokens.FONT_MONO};"
        )
        if summary.return_rate is None:
            self.overview_return.setText("收益率 —")
            self.overview_return.setStyleSheet(
                f"color: {tokens.TEXT_MUTED}; font-size: 10pt;"
            )
        else:
            rate = summary.return_rate * 100
            rate_tone = (
                tokens.PNL_PROFIT
                if rate > 0
                else (tokens.PNL_LOSS if rate < 0 else tokens.TEXT_MUTED)
            )
            self.overview_return.setText(f"收益率 {rate:+.2f}%")
            self.overview_return.setStyleSheet(
                f"color: {rate_tone}; font-size: 10pt;"
            )
        if summary.range_start is not None and summary.range_end is not None:
            self.overview_range.setText(
                f"{summary.range_start.isoformat()} 至 {summary.range_end.isoformat()}"
            )
        else:
            self.overview_range.setText("")

        self.stat_values["win"].setText(format_win_rate(stat.win_rate))
        self.stat_values["payoff"].setText(format_factor(stat.payoff_ratio))
        self.stat_values["drawdown"].setText(f"{stat.max_drawdown:,.2f}")
        self.stat_values["usage"].setText(format_utilization(stat.utilization))

        self._fill_detail(
            {
                "start_equity": f"{summary.start_equity:,.2f}",
                "deposit": f"{summary.deposit:,.2f}",
                "withdraw": f"{summary.withdraw:,.2f}",
                "close_pnl": f"{summary.close_pnl:+,.2f}",
                "commission": f"{summary.commission:,.2f}",
                "pnl": f"{summary.pnl:+,.2f}",
                "other": f"{summary.other:+,.2f}",
                "end_equity": f"{summary.end_equity:,.2f}",
                "margin": f"{summary.margin:,.2f}",
                "available": f"{summary.available:,.2f}",
                "trades": str(stat.closed),
                "win_days": str(summary.win_days),
                "loss_days": str(summary.loss_days),
                "drawdown": f"{stat.max_drawdown:,.2f}",
                "usage": format_utilization(stat.utilization),
                "return": (
                    f"{summary.return_rate * 100:+.2f}%"
                    if summary.return_rate is not None
                    else "—"
                ),
            }
        )
        pnl_tone = (
            tokens.PNL_PROFIT
            if summary.pnl > 0
            else (tokens.PNL_LOSS if summary.pnl < 0 else tokens.TEXT)
        )
        self._detail_values["pnl"].setStyleSheet(
            f"color: {pnl_tone}; font-size: 9pt; font-family: {tokens.FONT_MONO};"
        )
        close_tone = (
            tokens.PNL_PROFIT
            if summary.close_pnl > 0
            else (tokens.PNL_LOSS if summary.close_pnl < 0 else tokens.TEXT)
        )
        self._detail_values["close_pnl"].setStyleSheet(
            f"color: {close_tone}; font-size: 9pt; font-family: {tokens.FONT_MONO};"
        )
        other_tone = (
            tokens.PNL_PROFIT
            if summary.other > 0
            else (tokens.PNL_LOSS if summary.other < 0 else tokens.TEXT)
        )
        self._detail_values["other"].setStyleSheet(
            f"color: {other_tone}; font-size: 9pt; font-family: {tokens.FONT_MONO};"
        )

    def _fill_detail(self, values: dict[str, str]) -> None:
        for key, text in values.items():
            label = self._detail_values.get(key)
            if label is not None:
                label.setText(text)

    def _refresh_trend(self) -> None:
        report = self._report
        if report is None:
            self.chart.set_bars("当日盈亏", [], False, "还没有成交")
            return
        if self._trend_tab == "权益":
            series: list[tuple[str, list[tuple[datetime, float]], str, bool]] = []
            if self._equity_checks["权益"].isChecked():
                series.append(
                    ("账户权益", report.static_equity, LINE_COLORS["权益"], False)
                )
            if self._equity_checks["市值权益"].isChecked():
                series.append(
                    ("市值权益", report.market_equity, LINE_COLORS["市值权益"], False)
                )
            if self._equity_checks["资金使用率"].isChecked():
                series.append(
                    ("资金使用率", report.usage, LINE_COLORS["资金使用率"], True)
                )
            if not series:
                series.append(
                    ("账户权益", report.static_equity, LINE_COLORS["权益"], False)
                )
            self.chart.set_lines("权益", series, "这段时间还没有账户权益数据")
            return
        if self._trend_tab == "收益率":
            if self._return_mode == "当日收益率":
                points = [
                    (day, rate * 100.0)
                    for day, rate in sorted(report.daily_returns.items())
                    if self._in_span(day)
                ]
                self.chart.set_bars(
                    "当日收益率", points, True, "这段时间还没有平仓盈亏"
                )
                return
            if self._return_mode == "最大本金收益率":
                self.chart.set_lines(
                    "最大本金收益率",
                    [("最大本金收益率", report.max_principal_returns, LINE_COLORS["收益率"], True)],
                    "这段时间还没有权益数据",
                )
                return
            self.chart.set_lines(
                "累计收益率",
                [("累计收益率", report.returns, LINE_COLORS["收益率"], True)],
                "这段时间还没有权益数据",
            )
            return
        # 盈亏柱/累计盈亏跟日历默认口径一致：有逐日盯市数据就用盯市，没有退回平仓落账。
        daily = report.daily_pnl_mtm or report.daily_pnl
        if self._pnl_mode == "累计盈亏":
            points: list[tuple[datetime, float]] = []
            total = 0.0
            for day, value in sorted(daily.items()):
                if not self._in_span(day):
                    continue
                total = round(total + value, 2)
                points.append((datetime.combine(day, time.min), total))
            self.chart.set_lines(
                "累计盈亏", [("累计盈亏", points, LINE_COLORS["盈亏"], False)], "这段时间还没有平仓盈亏"
            )
            return
        points = [
            (day, value)
            for day, value in sorted(daily.items())
            if self._in_span(day)
        ]
        self.chart.set_bars("当日盈亏", points, False, "这段时间还没有平仓盈亏")

    def _fill_structure(self, report: SignalReport) -> None:
        self.pie.set_data(self._pie_data(report))
        rows = [
            (item.symbol, item.stat.net_pnl, item.stat.win_rate)
            for item in report.symbols
        ]
        self.symbol_chart.set_data(rows)

    def _pie_data(self, report: SignalReport) -> list[tuple[str, float]]:
        """按当前 tab 生成饼图数据。"""
        tab = self._structure_tab
        if tab == "按成交额":
            return sorted(
                report.turnover.items(), key=lambda item: item[1], reverse=True
            )
        # 按盈利占比：只放 net_pnl > 0 的品种，数值是 net_pnl
        if tab == "按盈利占比":
            items = [
                (item.symbol, item.stat.net_pnl)
                for item in report.symbols
                if item.stat.net_pnl > 0
            ]
            return sorted(items, key=lambda item: item[1], reverse=True)
        # 按亏损占比：只放 net_pnl < 0 的品种，数值取绝对值
        if tab == "按亏损占比":
            items = [
                (item.symbol, abs(item.stat.net_pnl))
                for item in report.symbols
                if item.stat.net_pnl < 0
            ]
            return sorted(items, key=lambda item: item[1], reverse=True)
        return []

    def _on_structure_tab(self, name: str) -> None:
        self._structure_tab = name
        self._style_choices(self._pie_tabs, name)
        if self._report is not None:
            self.pie.set_data(self._pie_data(self._report))
        else:
            self.pie.set_data([])

    def _fill_symbols(self, report: SignalReport) -> None:
        rows = report.symbols
        self.symbol_table.setRowCount(len(rows))
        for row, item in enumerate(rows):
            one = item.stat
            values = [
                item.symbol,
                str(one.closed),
                format_win_rate(one.win_rate),
                format_factor(one.payoff_ratio),
                f"{one.net_pnl:+.2f}",
                f"{one.max_drawdown:.2f}",
                format_utilization(one.utilization),
            ]
            for col, text in enumerate(values):
                cell = QTableWidgetItem(text)
                if col == 4:
                    cell.setForeground(
                        QColor(
                            tokens.PNL_PROFIT
                            if one.net_pnl > 0
                            else (tokens.PNL_LOSS if one.net_pnl < 0 else tokens.TEXT)
                        )
                    )
                self.symbol_table.setItem(row, col, cell)
        self.symbol_table.resizeRowsToContents()

    def _in_span(self, day: date) -> bool:
        if self._span_start is not None and day < self._span_start:
            return False
        return day <= self._span_end

    def _margin_rates(self) -> dict[str, float]:
        rates: dict[str, float] = {}
        for key, info in (
            ((self._cfg.get("risk") or {}).get("contracts") or {})
        ).items():
            if not isinstance(info, dict):
                continue
            try:
                rates[str(key).lower()] = float(info.get("margin_rate_pct") or 0)
            except (TypeError, ValueError):
                continue
        return rates

    # ---------- 交互 ----------
    def _on_span(self, name: str) -> None:
        self._span = name
        self._style_choices(self._span_buttons, name)
        self._custom_row.setVisible(name == "指定")
        self.refresh()

    def _on_trend_tab(self, name: str) -> None:
        self._trend_tab = name
        self._style_choices(self._tab_buttons, name)
        for key, host in self._option_hosts.items():
            host.setVisible(key == name)
        self._refresh_trend()

    def _on_chart_mode(self, name: str) -> None:
        """兼容旧调用：权益 / 收益率 / 盈亏；「每日盈亏」归到盈亏卡。"""
        if name == "每日盈亏":
            self._pnl_mode = "当日盈亏"
            self._pnl_radios["当日盈亏"].setChecked(True)
            self._on_trend_tab("盈亏")
            return
        self._on_trend_tab(name)

    def _on_equity_toggle(self, name: str, checked: bool) -> None:
        """权益和市值权益互斥；资金使用率可以跟任意一条一起看。"""
        other = "市值权益" if name == "权益" else "权益"
        if checked:
            target = self._equity_checks[other]
            if target.isChecked():
                target.blockSignals(True)
                target.setChecked(False)
                target.blockSignals(False)
        elif not self._equity_checks[other].isChecked():
            # 两个都不选图就空了，保持当前这个选中。
            box = self._equity_checks[name]
            box.blockSignals(True)
            box.setChecked(True)
            box.blockSignals(False)
        self._refresh_trend()

    def _on_return_mode(self, name: str, checked: bool) -> None:
        if not checked:
            return
        self._return_mode = name
        self._refresh_trend()

    def _on_pnl_mode(self, name: str, checked: bool) -> None:
        if not checked:
            return
        self._pnl_mode = name
        self._refresh_trend()

    def _on_cal_mode(self, name: str, checked: bool) -> None:
        if not checked:
            return
        self._cal_mode = name
        self._render_calendar()

    def _on_cal_basis(self, name: str, checked: bool) -> None:
        if not checked:
            return
        self._cal_basis = name
        self._render_calendar()

    def _settlements(self, book: dict[str, Any]) -> dict[str, dict[str, float]]:
        """逐日盯市用的每日结算价；没有根目录（如测试直接塞账本）就返回空。"""
        if self._root is None:
            return {}
        try:
            from src.account.settlement import settlements_for_book

            return settlements_for_book(book, self._root)
        except Exception:  # noqa: BLE001
            return {}

    def _calendar_maps(
        self, report: SignalReport | None
    ) -> tuple[dict[date, float], dict[date, float], bool]:
        """按当前口径取日历用的每日盈亏和日收益率；返回 (daily, returns, 是否退回平仓落账)。"""
        if report is None:
            return {}, {}, False
        if self._cal_basis == "逐日盯市" and report.daily_pnl_mtm:
            return report.daily_pnl_mtm, report.daily_returns_mtm, False
        return report.daily_pnl, report.daily_returns, self._cal_basis == "逐日盯市"

    def _shift_month(self, delta: int) -> None:
        total = self._cal_month.year * 12 + self._cal_month.month - 1 + delta
        self._cal_month = date(total // 12, total % 12 + 1, 1)
        self._render_calendar()

    # ---------- 日历 ----------
    def _render_calendar(self) -> None:
        while self.calendar_grid.count():
            item = self.calendar_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        shown = self._cal_month
        self.cal_month_label.setText(f"{shown.year}年{shown.month}月")
        report = self._report
        daily, returns, fell_back = self._calendar_maps(report)
        month_days = [
            day
            for day in daily
            if day.year == shown.year and day.month == shown.month
        ]
        month_pnl = round(sum(daily[day] for day in month_days), 2)
        month_rate = sum(returns.get(day, 0.0) for day in month_days) * 100.0
        if self._cal_mode == "收益率":
            tone = (
                tokens.PNL_PROFIT
                if month_rate > 0
                else (tokens.PNL_LOSS if month_rate < 0 else tokens.TEXT_MUTED)
            )
            self.cal_total_label.setText(
                f"{shown.month}月累计收益率："
                f'<span style="color:{tone};">{month_rate:+.2f}%</span>'
            )
        else:
            tone = (
                tokens.PNL_PROFIT
                if month_pnl > 0
                else (tokens.PNL_LOSS if month_pnl < 0 else tokens.TEXT_MUTED)
            )
            self.cal_total_label.setText(
                f"{shown.month}月累计收益："
                f'<span style="color:{tone};">{month_pnl:+,.2f}</span>'
            )
        if fell_back:
            self.cal_total_label.setText(
                self.cal_total_label.text() + "（缺结算价，暂按平仓落账）"
            )
        self.cal_total_label.setTextFormat(Qt.TextFormat.RichText)

        for col, name in enumerate(("日", "一", "二", "三", "四", "五", "六")):
            label = QLabel(name)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setStyleSheet(f"color: {tokens.TEXT_MUTED}; font-size: 9pt;")
            self.calendar_grid.addWidget(label, 0, col)

        weeks = calendar.Calendar(firstweekday=6).monthdayscalendar(
            shown.year, shown.month
        )
        for row, week in enumerate(weeks, start=1):
            for col, day in enumerate(week):
                if not day:
                    continue
                current = date(shown.year, shown.month, day)
                pnl = daily.get(current)
                rate = returns.get(current)
                if self._cal_mode == "收益率":
                    text = "--" if rate is None else f"{rate * 100:+.2f}%"
                    tone = (
                        tokens.PNL_PROFIT
                        if (rate or 0) > 0
                        else (tokens.PNL_LOSS if (rate or 0) < 0 else tokens.TEXT_MUTED)
                    )
                    background = self._day_background(
                        None if rate is None else rate * 100
                    )
                else:
                    text = "--" if pnl is None else f"{pnl:+,.0f}"
                    tone = (
                        tokens.PNL_PROFIT
                        if (pnl or 0) > 0
                        else (tokens.PNL_LOSS if (pnl or 0) < 0 else tokens.TEXT_MUTED)
                    )
                    background = self._day_background(pnl)
                cell = QLabel(
                    f'<span style="color:{tokens.TEXT_SECONDARY};">{day}</span>'
                    f'<br/><span style="color:{tone};">{text}</span>'
                )
                cell.setTextFormat(Qt.TextFormat.RichText)
                cell.setAlignment(
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
                )
                cell.setMinimumHeight(46)
                cell.setStyleSheet(
                    "font-size: 9pt; padding: 4px; border-radius: 6px;"
                    f" background: {background};"
                )
                self.calendar_grid.addWidget(cell, row, col)

    @staticmethod
    def _day_background(value: float | None) -> str:
        if value is None:
            return tokens.SURFACE_1
        if value > 0:
            return "rgba(255, 69, 58, 0.16)"
        if value < 0:
            return "rgba(48, 209, 88, 0.14)"
        return tokens.SURFACE_1
