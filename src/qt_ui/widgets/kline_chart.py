"""完整时间轴 K 线控件（纯 QPainter 绘制）。

x 轴按 ChartSeries 的时间槽序号排列：缺失 K 线的槽位留空，不压缩时间轴。
支持滚轮缩放、拖拽平移和十字光标；后续叠加指标/信号时复用同一套时间槽。
"""

from __future__ import annotations

import math
from typing import Any

import pandas as pd
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QResizeEvent,
)
from PySide6.QtWidgets import QWidget

from src.data.chart_extremes import find_isolated_extremes
from src.data.chart_timeline import ChartSeries
from src.data.periods import period_label
from src.qt_ui.theme import tokens

UP_COLOR = "#E5484D"
DOWN_COLOR = "#2ECC8A"
CLOSE_MARK_COLOR = "#FF9F0A"
SIGNAL_SHORT_LABELS: dict[str, str] = {
    "buy_open": "多",
    "sell_open": "空",
    "close": "平",
}


def _candle_body_width(step: float) -> float:
    """K 线实体宽度：参照同花顺的紧凑比例，实体约占步距 72%，最宽 26px。

    旧口径 0.68 且上限 18px，在可见 K 线较少（如 24 根）时步距约 36px，
    实体被卡在 18px，留出的间距接近一根 K 线宽；抬高上限后间距收窄到实体
    宽度的四成左右，与同花顺图上的线宽/间距比例接近。
    """
    return max(1.0, min(step * 0.72, 26.0))

OVERLAY_COLORS: dict[str, str] = {
    "MA5": "#F5C542",
    "MA10": "#4DA3FF",
    "MA20": "#C084FC",
    "MA60": "#E5E7EB",
    "EMA5": "#FF9F0A",
    "EMA10": "#2DD4BF",
    "EMA12": "#F472B6",
    "EMA20": "#A3E635",
    "EMA26": "#38BDF8",
    "EMA30": "#FBBF24",
    "EMA60": "#FB7185",
    "EMA120": "#34D399",
    "BOLL_MID": "#8A94A6",
    "BOLL_UP": "#64748B",
    "BOLL_LOW": "#64748B",
}


def overlay_color(key: str) -> QColor:
    """按指标键分配颜色：常用均线用固定高对比色，其余周期自动生成不同色相。"""
    explicit = OVERLAY_COLORS.get(key)
    if explicit is not None:
        return QColor(explicit)
    period_text = ""
    if key.startswith("EMA"):
        period_text = key[3:]
    elif key.startswith("MA"):
        period_text = key[2:]
    if period_text.isdigit():
        period = int(period_text)
        hue = (period * 137.508) % 360.0
        return QColor.fromHslF(hue / 360.0, 0.78, 0.64)
    return QColor(tokens.ACCENT)


class KlineChartWidget(QWidget):
    """蜡烛 + 成交量；可叠加指标线与策略信号标记，缺失槽位为空。"""

    hovered = Signal(object)
    _SUB_HEADER_H = 24.0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._series: ChartSeries | None = None
        self._sub_selector: QWidget | None = None
        self._overlays: list[Any] = []
        self._signals: list[Any] = []
        self._signals_by_slot: dict[pd.Timestamp, list[Any]] = {}
        self._position_markers: list[dict[str, Any]] = []
        self._sub_title = ""
        self._preferred_count = 120
        self._view_start = 0
        self._hover_index: int | None = None
        self._mouse_y: float = 0.0
        self._drag_last_x: int | None = None
        self._drag_last_start = 0
        self.setMouseTracking(True)
        self.setMinimumSize(640, 360)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    # ---------- 指标与信号 ----------
    def set_overlays(self, overlays: list[Any] | None) -> None:
        """设置指标叠加线；每条线提供 key/label/values（values 按时间槽对齐）。"""
        self._overlays = list(overlays or [])
        self.update()

    def set_signals(self, signals: list[Any] | None) -> None:
        """设置策略信号标记；每个标记提供 slot/action/price/reason。"""
        marks = list(signals or [])
        self._signals = marks
        by_slot: dict[pd.Timestamp, list[Any]] = {}
        for mark in marks:
            slot = self._mark_attr(mark, "slot", None)
            if slot is None:
                continue
            try:
                key = pd.Timestamp(slot)
            except (TypeError, ValueError):
                continue
            by_slot.setdefault(key, []).append(mark)
        self._signals_by_slot = by_slot
        self.update()

    def set_position_markers(self, markers: list[Any] | None) -> None:
        """设置当前合约持仓线：每项含 side/lots/price/stop。"""
        cleaned: list[dict[str, Any]] = []
        for item in markers or []:
            if not isinstance(item, dict):
                continue
            side = str(item.get("side") or "").strip().lower()
            if side not in {"long", "short"}:
                continue
            lots_value = self._finite(item.get("lots"))
            price = self._finite(item.get("price"))
            stop = self._finite(item.get("stop"))
            if lots_value is None or price is None:
                continue
            lots = int(lots_value)
            if lots <= 0 or price <= 0:
                continue
            cleaned.append(
                {
                    "side": side,
                    "lots": lots,
                    "price": price,
                    "stop": stop if stop is not None and stop > 0 else 0.0,
                }
            )
        if cleaned == self._position_markers:
            return
        self._position_markers = cleaned
        self.update()

    @property
    def position_markers(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._position_markers]

    @staticmethod
    def _overlay_attr(line: Any, name: str, default: Any = None) -> Any:
        if isinstance(line, dict):
            return line.get(name, default)
        return getattr(line, name, default)

    def _overlay_line_color(self, line: Any) -> QColor:
        """优先用指标设置里选的颜色；未配置则沿用系统默认配色。"""
        raw = str(self._overlay_attr(line, "color", "") or "").strip()
        if raw:
            color = QColor(raw)
            if color.isValid():
                return color
        key = str(self._overlay_attr(line, "key", "") or "")
        return overlay_color(key)

    @staticmethod
    def _mark_attr(mark: Any, name: str, default: Any = None) -> Any:
        if isinstance(mark, dict):
            return mark.get(name, default)
        return getattr(mark, name, default)

    @staticmethod
    def _finite(value: Any) -> float | None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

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
                "overlay_count": len(self._overlays),
                "position_lines": len(self._position_markers),
            }
        start, end = self.visible_range()
        present = self._series.present.iloc[start:end]
        visible_gaps = [
            gap
            for gap in self._series.gaps
            if gap.end_index >= start and gap.start_index < end
        ]
        visible_signals = 0
        for slot in self._series.slots[start:end]:
            visible_signals += len(self._signals_by_slot.get(slot, ()))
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
            "visible_signals": visible_signals,
            "overlay_count": len(self._overlays),
            "position_lines": len(self._position_markers),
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
        # 副图高度 = 原绘制比例 + 独立的标题/图例行，图例行不再压住指标图形。
        vol_h = max(48.0, plot_h * 0.20) + self._SUB_HEADER_H
        price_h = max(80.0, plot_h - vol_h - 10.0)
        vol_top = top + price_h + 10.0
        return left, right, top, bottom, plot_w, price_h, vol_top, vol_h

    def set_sub_selector(self, widget: QWidget | None) -> None:
        """把副图指标下拉框嵌入副图标题行，替代原来的纯文字标题。"""
        if self._sub_selector is not None and self._sub_selector is not widget:
            self._sub_selector.hide()
            self._sub_selector.setParent(None)
        self._sub_selector = widget
        if widget is not None:
            widget.setParent(self)
            widget.show()
            widget.raise_()
            self._position_sub_selector()

    def _position_sub_selector(self) -> None:
        widget = self._sub_selector
        if widget is None:
            return
        left, _right, _top, _bottom, _plot_w, _price_h, vol_top, _vol_h = self._margins()
        widget.setGeometry(int(left + 4), int(vol_top + 1), 126, 22)

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._position_sub_selector()

    def set_sub_title(self, title: str) -> None:
        """设置当前副图区域标题（下拉选中的副图指标名）。"""
        self._sub_title = str(title or "")
        self.update()

    def _sub_panes(self) -> list[tuple[str, list[Any]]]:
        """单个副图区域：装当前下拉选中的副图指标全部输出线。"""
        sub_lines = [
            line
            for line in self._overlays
            if str(self._overlay_attr(line, "panel", "main") or "main") == "sub"
        ]
        return [(self._sub_title, sub_lines)]

    def _sub_pane_boxes(
        self,
        vol_top: float,
        vol_h: float,
    ) -> list[tuple[str, list[Any], float, float]]:
        return [(title, lines, vol_top, vol_h) for title, lines in self._sub_panes()]

    def _plot_bottom(self, vol_top: float, vol_h: float) -> float:
        return vol_top + vol_h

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
        # 主图叠加线跑出新高新低时价格轴要装得下；副图指标不参与价格轴。
        for line in self._overlays:
            panel = str(self._overlay_attr(line, "panel", "main") or "main")
            if panel != "main":
                continue
            values = self._overlay_attr(line, "values", None)
            if values is None:
                continue
            try:
                visible = pd.to_numeric(values.iloc[start:end], errors="coerce").dropna()
            except (AttributeError, TypeError, ValueError):
                continue
            if len(visible):
                high = max(high, float(visible.max()))
                low = min(low, float(visible.min()))
        # 持仓开仓价和止损价也纳入主图价格范围，避免画出视野看不到。
        for marker in self._position_markers:
            for field in ("price", "stop"):
                value = self._finite(marker.get(field))
                if value is None or value <= 0:
                    continue
                high = max(high, value)
                low = min(low, value)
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
        body_w = _candle_body_width(step)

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

        # 蜡烛（成交量等副图指标在下方的副图区域按下拉选择绘制）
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

        self._draw_overlays(painter, left, top, plot_w, price_h, high, price_span, start, count, step)
        self._draw_signals(painter, data, left, top, plot_w, price_h, high, price_span, start, count, step)
        self._draw_extreme_annotations(
            painter,
            data,
            left,
            top,
            plot_w,
            price_h,
            high,
            price_span,
            start,
            end,
            step,
        )
        self._draw_legend(painter, left, top, start, end)
        self._draw_overlay_legend(painter, left, top, plot_w, price_h)
        self._draw_position_markers(painter, left, top, plot_w, price_h, high, price_span)
        self._draw_sub_panes(painter, data, left, plot_w, vol_top, vol_h, start, count, step)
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

    def _draw_overlays(
        self,
        painter: QPainter,
        left: int,
        top: int,
        plot_w: float,
        price_h: float,
        high: float,
        price_span: float,
        start: int,
        count: int,
        step: float,
    ) -> None:
        if not self._overlays:
            return
        _ = plot_w
        for line in self._overlays:
            panel = str(self._overlay_attr(line, "panel", "main") or "main")
            if panel != "main":
                continue
            values = self._overlay_attr(line, "values", None)
            if values is None:
                continue
            color = self._overlay_line_color(line)
            style = str(self._overlay_attr(line, "style", "line") or "line")
            if style == "dots":
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                for offset in range(count):
                    pos = start + offset
                    try:
                        value = float(values.iloc[pos])
                    except (AttributeError, IndexError, TypeError, ValueError):
                        continue
                    if not math.isfinite(value):
                        continue
                    x = left + step * (offset + 0.5)
                    y = top + price_h * (high - value) / price_span
                    painter.drawEllipse(QPointF(x, y), 3.0, 3.0)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                continue
            pen = QPen(color, 1.4)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            path = QPainterPath()
            started = False
            for offset in range(count):
                pos = start + offset
                try:
                    value = float(values.iloc[pos])
                except (AttributeError, IndexError, TypeError, ValueError):
                    started = False
                    continue
                if not math.isfinite(value):
                    # 缺口或未预热：断开折线，不把前后两根硬连起来。
                    started = False
                    continue
                x = left + step * (offset + 0.5)
                y = top + price_h * (high - value) / price_span
                if started:
                    path.lineTo(x, y)
                else:
                    path.moveTo(x, y)
                    started = True
            if not path.isEmpty():
                painter.drawPath(path)

    def _draw_signals(
        self,
        painter: QPainter,
        data: ChartSeries,
        left: int,
        top: int,
        plot_w: float,
        price_h: float,
        high: float,
        price_span: float,
        start: int,
        count: int,
        step: float,
    ) -> None:
        if not self._signals_by_slot:
            return
        _ = plot_w
        painter.setFont(QFont("Microsoft YaHei UI", 9))
        bottom = top + price_h
        for offset in range(count):
            pos = start + offset
            if not bool(data.present.iloc[pos]):
                continue
            marks = self._signals_by_slot.get(data.slots[pos])
            if not marks:
                continue
            row = data.bars.iloc[pos]
            try:
                high_p = float(row["high"])
                low_p = float(row["low"])
            except (TypeError, ValueError):
                continue
            if not all(math.isfinite(value) for value in (high_p, low_p)):
                continue
            x = left + step * (offset + 0.5)
            y_high = top + price_h * (high - high_p) / price_span
            y_low = top + price_h * (high - low_p) / price_span
            for mark in marks:
                action = str(self._mark_attr(mark, "action", "") or "")
                side = str(self._mark_attr(mark, "side", "") or "")
                if action == "buy_open":
                    color, label, up, anchor = QColor(UP_COLOR), "开多", True, y_low
                elif action == "sell_open":
                    color, label, up, anchor = QColor(DOWN_COLOR), "开空", False, y_high
                elif action == "close" and side == "long":
                    # 平多：红色、向下箭头，标在 K 线上方
                    color, label, up, anchor = QColor(UP_COLOR), "平多", False, y_high
                elif action == "close" and side == "short":
                    # 平空：绿色、向上箭头，标在 K 线下方
                    color, label, up, anchor = QColor(DOWN_COLOR), "平空", True, y_low
                else:
                    color, label, up, anchor = (
                        QColor(CLOSE_MARK_COLOR),
                        "平仓",
                        False,
                        y_high,
                    )
                self._draw_signal_arrow(painter, x, anchor, color, label, up, top, bottom)

    def _draw_signal_arrow(
        self,
        painter: QPainter,
        x: float,
        anchor_y: float,
        color: QColor,
        label: str,
        up: bool,
        top: float,
        bottom: float,
    ) -> None:
        painter.setPen(QPen(color, 1))
        painter.setBrush(color)
        if up:
            tip = min(max(anchor_y + 4.0, top + 4.0), bottom - 24.0)
            base = tip + 10.0
            points = [
                QPointF(x, tip),
                QPointF(x - 5.5, base),
                QPointF(x + 5.5, base),
            ]
            text_rect = QRectF(x - 26, base + 1, 52, 14)
            align = int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        else:
            tip = max(min(anchor_y - 4.0, bottom - 24.0), top + 28.0)
            base = tip - 10.0
            points = [
                QPointF(x, tip),
                QPointF(x - 5.5, base),
                QPointF(x + 5.5, base),
            ]
            text_rect = QRectF(x - 26, base - 15, 52, 14)
            align = int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom)
        painter.drawPolygon(QPolygonF(points))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(color)
        painter.drawText(text_rect, align, label)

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
        bottom = self._plot_bottom(vol_top, vol_h)
        painter.drawLine(QPointF(left, bottom), QPointF(left + plot_w, bottom))

    def _sub_legend_entries(
        self,
        title: str,
        lines: list[Any],
    ) -> list[tuple[str, QColor]]:
        """副图顶部各线图例；单线指标图例名与标题相同时只保留标题。"""
        entries: list[tuple[str, QColor]] = []
        title_key = str(title or "").strip().casefold()
        for line in lines:
            label = str(self._overlay_attr(line, "label", "") or "").strip()
            if not label:
                continue
            if len(lines) == 1 and title_key and label.casefold() == title_key:
                continue
            entries.append((label, self._overlay_line_color(line)))
        return entries

    def _draw_sub_panes(
        self,
        painter: QPainter,
        data: ChartSeries,
        left: int,
        plot_w: float,
        vol_top: float,
        vol_h: float,
        start: int,
        count: int,
        step: float,
    ) -> None:
        """单个副图区域：按下拉选中的副图指标画柱状/柱线/折线/散点。"""
        boxes = self._sub_pane_boxes(vol_top, vol_h)
        if not boxes:
            return
        name, lines, pane_top, pane_h = boxes[0]
        header_h = min(self._SUB_HEADER_H, max(0.0, pane_h - 24.0))
        plot_top = pane_top + header_h
        plot_h = max(1.0, pane_h - header_h)
        painter.save()
        painter.setPen(QPen(QColor(tokens.BORDER_SOFT), 1))
        painter.drawLine(QPointF(left, pane_top), QPointF(left + plot_w, pane_top))
        painter.drawLine(
            QPointF(left, pane_top + pane_h),
            QPointF(left + plot_w, pane_top + pane_h),
        )
        if not lines:
            painter.setFont(QFont("Microsoft YaHei UI", 9))
            painter.setPen(QColor(tokens.TEXT_MUTED))
            hint = (
                "未启用副图指标，请在指标设置窗口勾选"
                if not name
                else f"{name} 暂无可显示数据"
            )
            painter.drawText(
                QRectF(left, plot_top, plot_w, plot_h),
                int(Qt.AlignmentFlag.AlignCenter),
                hint,
            )
            painter.restore()
            return
        low = math.inf
        high = -math.inf
        styles: set[str] = set()
        for line in lines:
            style = str(self._overlay_attr(line, "style", "line") or "line")
            styles.add(style)
            values = self._overlay_attr(line, "values", None)
            if values is None:
                continue
            try:
                visible = pd.to_numeric(
                    values.iloc[start : start + count], errors="coerce"
                ).dropna()
            except (AttributeError, TypeError, ValueError):
                continue
            if len(visible):
                low = min(low, float(visible.min()))
                high = max(high, float(visible.max()))
        if not (math.isfinite(low) and math.isfinite(high)):
            low, high = 0.0, 1.0
        if "bars" in styles:
            low = 0.0
            high = max(1.0, high * 1.08)
            span = max(1e-9, high - low)
        else:
            if "hist" in styles:
                low = min(low, 0.0)
                high = max(high, 0.0)
            span = high - low
            if span < 1e-9:
                span = max(abs(high) * 0.002, 1.0)
            pad = span * 0.10
            high += pad
            low -= pad
            span = max(1e-9, high - low)
        zero_y = (
            plot_top + plot_h * (high - 0.0) / span
            if low <= 0.0 <= high
            else plot_top + plot_h
        )
        painter.setPen(QPen(QColor(tokens.BORDER_SOFT), 1, Qt.PenStyle.DotLine))
        mid_y = plot_top + plot_h * 0.5
        painter.drawLine(QPointF(left, mid_y), QPointF(left + plot_w, mid_y))
        if low < 0.0 < high:
            painter.drawLine(QPointF(left, zero_y), QPointF(left + plot_w, zero_y))
        painter.setFont(QFont("Consolas", 8))
        for ratio, y in ((0.0, plot_top), (0.5, mid_y), (1.0, plot_top + plot_h)):
            value = high - span * ratio
            painter.setPen(QColor(tokens.TEXT_MUTED))
            painter.drawText(
                QRectF(left + plot_w + 6, y - 7, 68, 14),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                self._fmt_price(value, span),
            )
        # 标题行：左侧为嵌入的指标下拉框（未挂载下拉框时才退回文字标题），右侧为各线图例。
        painter.setFont(QFont("Microsoft YaHei UI", 8))
        legend_y = pane_top + (header_h - 14.0) / 2.0
        if self._sub_selector is not None:
            legend_x = self._sub_selector.geometry().x() + self._sub_selector.width() + 8.0
        else:
            legend_x = left + 4.0
            if name:
                painter.setPen(QColor(tokens.TEXT_SECONDARY))
                painter.drawText(
                    QRectF(legend_x, legend_y, 120, 14),
                    int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                    name,
                )
                legend_x += painter.fontMetrics().horizontalAdvance(name) + 8.0
        for label, color in self._sub_legend_entries(name, lines):
            painter.setPen(color)
            width = painter.fontMetrics().horizontalAdvance(label)
            painter.drawText(
                QRectF(legend_x, legend_y, width + 2, 14),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                label,
            )
            legend_x += width + 8.0
        painter.save()
        painter.setClipRect(QRectF(left, plot_top, plot_w, plot_h))
        bars_w = max(1.0, min(step * 0.68, 9.0))
        hist_w = max(1.0, min(step * 0.56, 7.0))
        for line in lines:
            values = self._overlay_attr(line, "values", None)
            if values is None:
                continue
            color = self._overlay_line_color(line)
            style = str(self._overlay_attr(line, "style", "line") or "line")
            if style in {"bars", "hist"}:
                painter.setPen(Qt.PenStyle.NoPen)
                bar_w = bars_w if style == "bars" else hist_w
                for offset in range(count):
                    pos = start + offset
                    try:
                        value = float(values.iloc[pos])
                    except (AttributeError, IndexError, TypeError, ValueError):
                        continue
                    if not math.isfinite(value):
                        continue
                    x = left + step * (offset + 0.5)
                    y = plot_top + plot_h * (high - value) / span
                    if style == "bars":
                        try:
                            row = data.bars.iloc[pos]
                            close_p = float(row["close"])
                            open_p = float(row["open"])
                            bar_color = color if close_p >= open_p else QColor(DOWN_COLOR)
                        except (KeyError, TypeError, ValueError):
                            bar_color = color
                    else:
                        bar_color = color if value >= 0 else QColor(DOWN_COLOR)
                    top_y = min(y, zero_y)
                    height = max(1.0, abs(y - zero_y))
                    painter.fillRect(QRectF(x - bar_w / 2, top_y, bar_w, height), bar_color)
                continue
            if style == "dots":
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                for offset in range(count):
                    pos = start + offset
                    try:
                        value = float(values.iloc[pos])
                    except (AttributeError, IndexError, TypeError, ValueError):
                        continue
                    if not math.isfinite(value):
                        continue
                    x = left + step * (offset + 0.5)
                    y = plot_top + plot_h * (high - value) / span
                    painter.drawEllipse(QPointF(x, y), 2.6, 2.6)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                continue
            painter.setPen(QPen(color, 1.4))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            path = QPainterPath()
            started = False
            for offset in range(count):
                pos = start + offset
                try:
                    value = float(values.iloc[pos])
                except (AttributeError, IndexError, TypeError, ValueError):
                    started = False
                    continue
                if not math.isfinite(value):
                    started = False
                    continue
                x = left + step * (offset + 0.5)
                y = plot_top + plot_h * (high - value) / span
                if started:
                    path.lineTo(x, y)
                else:
                    path.moveTo(x, y)
                    started = True
            if not path.isEmpty():
                painter.drawPath(path)
        painter.restore()
        painter.restore()

    def _draw_extreme_annotations(
        self,
        painter: QPainter,
        data: ChartSeries,
        left: int,
        top: float,
        plot_w: float,
        price_h: float,
        high: float,
        price_span: float,
        start: int,
        end: int,
        step: float,
    ) -> None:
        """孤立高低点价格标注：仿同花顺，白字“←价格”贴在极值外侧。"""
        extremes = find_isolated_extremes(data.bars, start=start, end=end)
        if not extremes:
            return
        painter.save()
        painter.setClipRect(QRectF(left, top, plot_w, price_h))
        painter.setFont(QFont("Consolas", 9))
        metrics = painter.fontMetrics()
        text_color = QColor(tokens.TEXT)
        shadow_color = QColor(0, 0, 0, 185)
        arrow_len = 12.0
        arrow_head = 5.0
        for extreme in extremes:
            try:
                row = data.bars.iloc[extreme.index]
                price = float(row["high" if extreme.kind == "high" else "low"])
            except (IndexError, KeyError, TypeError, ValueError):
                continue
            if not math.isfinite(price):
                continue
            x = left + step * (extreme.index - start + 0.5)
            y_point = top + price_h * (high - price) / price_span
            text = self._fmt_plain_price(price, price_span)
            text_w = float(metrics.horizontalAdvance(text))
            text_h = float(metrics.height())
            text_top = (
                y_point - text_h - 5.0
                if extreme.kind == "high"
                else y_point + 5.0
            )
            text_top = max(top + 3.0, min(top + price_h - text_h - 3.0, text_top))
            total_w = arrow_len + 3.0 + text_w
            anchor_x = x
            if anchor_x + total_w > left + plot_w - 4.0:
                anchor_x = max(left + 4.0, left + plot_w - 4.0 - total_w)
            cy = text_top + text_h / 2.0
            for dx, dy, color, width in (
                (1.2, 1.2, shadow_color, 1.8),
                (0.0, 0.0, text_color, 1.4),
            ):
                pen = QPen(color, width)
                painter.setPen(pen)
                painter.drawLine(
                    QPointF(anchor_x + dx, cy + dy),
                    QPointF(anchor_x + arrow_len + dx, cy + dy),
                )
                head = QPolygonF(
                    [
                        QPointF(anchor_x + dx, cy + dy),
                        QPointF(anchor_x + arrow_head + dx, cy - 3.4 + dy),
                        QPointF(anchor_x + arrow_head + dx, cy + 3.4 + dy),
                    ]
                )
                painter.setBrush(color)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawPolygon(head)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(color, 1))
                painter.drawText(
                    QRectF(
                        anchor_x + arrow_len + 3.0 + dx,
                        text_top + dy,
                        text_w + 2.0,
                        text_h,
                    ),
                    int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                    text,
                )
        painter.restore()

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

    def _draw_overlay_legend(
        self,
        painter: QPainter,
        left: int,
        top: int,
        plot_w: float,
        price_h: float,
    ) -> None:
        """主图左上角的指标图例：颜色和名称，数值看十字光标/悬停。"""
        if not self._overlays:
            return
        painter.setFont(QFont("Microsoft YaHei UI", 8))
        metrics = painter.fontMetrics()
        x = left + 6.0
        y = top + 4.0
        line_h = 14.0
        right_limit = left + plot_w - 8.0
        bottom_limit = top + price_h - line_h
        for line in self._overlays:
            panel = str(self._overlay_attr(line, "panel", "main") or "main")
            if panel != "main":
                continue
            label = str(
                self._overlay_attr(line, "label", None)
                or self._overlay_attr(line, "key", "")
                or ""
            )
            if not label:
                continue
            item_w = metrics.horizontalAdvance(label) + 16.0
            if x + item_w > right_limit and x > left + 6.0:
                x = left + 6.0
                y += line_h
            if y > bottom_limit:
                break
            color = self._overlay_line_color(line)
            style = str(self._overlay_attr(line, "style", "line") or "line")
            if style == "dots":
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawEllipse(QPointF(x + 5.0, y + line_h / 2), 3.0, 3.0)
                painter.setBrush(Qt.BrushStyle.NoBrush)
            else:
                painter.setPen(QPen(color, 1.6))
                painter.drawLine(QPointF(x, y + line_h / 2), QPointF(x + 10, y + line_h / 2))
            painter.setPen(QPen(color, 1))
            painter.drawText(
                QRectF(x + 12, y, item_w, line_h),
                int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                label,
            )
            x += item_w + 6.0

    def _draw_position_markers(
        self,
        painter: QPainter,
        left: int,
        top: float,
        plot_w: float,
        price_h: float,
        high: float,
        price_span: float,
    ) -> None:
        """绘制持仓开仓价实线与止损虚线；标签贴在左侧线上方。"""
        if not self._position_markers:
            return
        bottom = top + price_h
        labels: list[tuple[float, str, QColor]] = []
        painter.save()
        painter.setClipRect(QRectF(left, top, plot_w, price_h))
        for marker in self._position_markers:
            side = str(marker.get("side") or "")
            lots = int(marker.get("lots") or 0)
            price = float(marker.get("price") or 0)
            stop = float(marker.get("stop") or 0)
            color = QColor(UP_COLOR if side == "long" else DOWN_COLOR)
            open_y = top + price_h * (high - price) / price_span
            if top - 1 <= open_y <= bottom + 1:
                painter.setPen(QPen(color, 1.4))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawLine(QPointF(left, open_y), QPointF(left + plot_w, open_y))
                side_cn = "多" if side == "long" else "空"
                labels.append(
                    (
                        open_y,
                        f"{side_cn}{lots}手，{self._fmt_price(price, price_span)}",
                        color,
                    )
                )
            if stop > 0:
                stop_y = top + price_h * (high - stop) / price_span
                if top - 1 <= stop_y <= bottom + 1:
                    stop_color = QColor(color)
                    stop_color.setAlpha(190)
                    painter.setPen(QPen(stop_color, 1.2, Qt.PenStyle.DashLine))
                    painter.drawLine(QPointF(left, stop_y), QPointF(left + plot_w, stop_y))
                    labels.append(
                        (
                            stop_y,
                            f"止损 {self._fmt_price(stop, price_span)}",
                            stop_color,
                        )
                    )
        painter.restore()
        if not labels:
            return
        painter.setFont(QFont("Microsoft YaHei UI", 9))
        metrics = painter.fontMetrics()
        label_h = 18.0
        occupied: list[QRectF] = []
        for line_y, text, color in labels:
            width = float(metrics.horizontalAdvance(text) + 12)
            rect = QRectF(left + 6.0, line_y - label_h - 2.0, width, label_h)
            if rect.top() < top:
                rect.moveTop(line_y + 2.0)
            if rect.bottom() > bottom:
                rect.moveBottom(bottom)
            for other in occupied:
                if not rect.intersects(other):
                    continue
                rect.moveTop(other.bottom() + 2.0)
                if rect.bottom() > bottom:
                    rect.moveBottom(other.top() - 2.0)
            if rect.top() < top:
                rect.moveTop(top)
            if rect.bottom() > bottom:
                rect.moveBottom(bottom)
            background = QColor(tokens.SURFACE_2)
            background.setAlpha(225)
            painter.fillRect(rect, background)
            painter.setPen(QPen(QColor(tokens.BORDER), 1))
            painter.drawRect(rect)
            painter.setPen(color)
            painter.drawText(
                rect.adjusted(4, 0, -4, 0),
                int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                text,
            )
            occupied.append(rect)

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
                QRectF(x - 50, self._plot_bottom(vol_top, vol_h) + 4, 100, 18),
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
        painter.drawLine(QPointF(x, top), QPointF(x, self._plot_bottom(vol_top, vol_h)))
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
        overlay_parts: list[str] = []
        for line in self._overlays:
            values = self._overlay_attr(line, "values", None)
            if values is None:
                continue
            try:
                value = float(values.iloc[pos])
            except (AttributeError, IndexError, TypeError, ValueError):
                continue
            if not math.isfinite(value):
                continue
            label = str(
                self._overlay_attr(line, "label", None)
                or self._overlay_attr(line, "key", "")
                or ""
            )
            overlay_parts.append(f"{label} {self._fmt_price(value, price_span)}")
        for start_at in range(0, len(overlay_parts), 2):
            lines.append("  ".join(overlay_parts[start_at : start_at + 2]))
        for mark in self._signals_by_slot.get(stamp, ()):
            action = str(self._mark_attr(mark, "action", "") or "")
            label = str(
                self._mark_attr(mark, "label", None)
                or SIGNAL_SHORT_LABELS.get(action, action)
            )
            price = self._finite(self._mark_attr(mark, "price", None))
            text = f"信号 {label}"
            if price is not None:
                text += f" @{self._fmt_price(price, price_span)}"
            reason = str(self._mark_attr(mark, "reason", "") or "").strip()
            if reason:
                text += f" {reason}"
            if len(text) > 34:
                text = text[:33] + "…"
            lines.append(text)
        lines.insert(0, title)
        box_w = 236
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
    def _fmt_plain_price(value: float, span: float) -> str:
        """孤立高低点标注用普通数值格式，不加千位符。"""
        digits = 3 if abs(span) < 1.0 else 2
        return f"{value:.{digits}f}"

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
        overlays: dict[str, float] = {}
        for line in self._overlays:
            values = self._overlay_attr(line, "values", None)
            if values is None:
                continue
            try:
                value = float(values.iloc[pos])
            except (AttributeError, IndexError, TypeError, ValueError):
                continue
            if not math.isfinite(value):
                continue
            label = str(
                self._overlay_attr(line, "label", None)
                or self._overlay_attr(line, "key", "")
                or ""
            )
            if label:
                overlays[label] = value
        payload["overlays"] = overlays
        signals_payload: list[dict[str, Any]] = []
        for mark in self._signals_by_slot.get(stamp, ()):
            action = str(self._mark_attr(mark, "action", "") or "")
            side = str(self._mark_attr(mark, "side", "") or "")
            label = str(self._mark_attr(mark, "label", None) or "")
            if not label:
                if action == "close":
                    label = "平多" if side == "long" else "平空" if side == "short" else "平仓"
                else:
                    label = SIGNAL_SHORT_LABELS.get(action, action)
            price = self._finite(self._mark_attr(mark, "price", None))
            signals_payload.append(
                {
                    "action": action,
                    "side": side,
                    "label": label,
                    "price": price,
                    "reason": str(self._mark_attr(mark, "reason", "") or ""),
                }
            )
        payload["signals"] = signals_payload
        self.hovered.emit(payload)
