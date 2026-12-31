"""仿照同花顺的指标设置窗口。

左侧列出指标项（MA / EMA / BOLL / SAR / 通道 / 超级趋势），右侧编辑选中指标的
每条线：启用、周期/参数、颜色。线宽不单独设置，沿用 K 线图当前绘制样式。
窗口是独立原生非模态窗口，确定/应用后实时回写 K 线页的指标配置。
"""

from __future__ import annotations

import copy
from typing import Any

from PySide6.QtCore import QAbstractItemModel, QEvent, QModelIndex, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QColorDialog,
    QDialog,
    QDoubleSpinBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.data.chart_indicators import (
    INDICATOR_GROUP_DESCRIPTIONS,
    INDICATOR_GROUP_LABELS,
    default_indicator_color,
    normalize_indicator_config,
)
from src.qt_ui.theme import tokens

_GROUPS = ("MA", "EMA", "BOLL", "SAR", "KC", "DC", "ST", "ICH")
_ROLE_LINE_NAMES: dict[str, dict[str, str]] = {
    "BOLL": {"mid": "中轨", "up": "上轨", "low": "下轨"},
    "SAR": {"up": "多头点", "down": "空头点"},
    "KC": {"mid": "中轨", "up": "上轨", "low": "下轨"},
    "DC": {"mid": "中轨", "up": "上轨", "low": "下轨"},
    "ST": {"up": "多头线", "down": "空头线"},
    "ICH": {
        "tenkan": "转换线",
        "kijun": "基准线",
        "senkou_a": "先行A",
        "senkou_b": "先行B",
        "chikou": "迟行线",
    },
}
# (字段, 标签, 类型, 下限, 上限, 小数位, 步长, 宽度)
_PARAM_SPECS: dict[str, tuple[tuple[str, str, str, float, float, int, float, int], ...]] = {
    "BOLL": (
        ("period", "周期", "int", 2, 500, 0, 1, 90),
        ("std", "标准差倍数", "float", 0.1, 20.0, 2, 0.1, 100),
    ),
    "SAR": (
        ("step", "加速步长", "float", 0.001, 0.2, 3, 0.01, 100),
        ("max", "加速上限", "float", 0.02, 1.0, 3, 0.05, 100),
    ),
    "KC": (
        ("ema", "EMA周期", "int", 2, 500, 0, 1, 90),
        ("atr", "ATR周期", "int", 2, 500, 0, 1, 90),
        ("mult", "倍数", "float", 0.1, 10.0, 2, 0.1, 90),
    ),
    "DC": (("period", "周期", "int", 2, 500, 0, 1, 90),),
    "ST": (
        ("period", "ATR周期", "int", 2, 500, 0, 1, 90),
        ("mult", "倍数", "float", 0.1, 10.0, 2, 0.1, 90),
    ),
    "ICH": (
        ("tenkan", "转换周期", "int", 2, 500, 0, 1, 90),
        ("kijun", "基准周期", "int", 2, 500, 0, 1, 90),
        ("senkou_b", "先行B周期", "int", 2, 500, 0, 1, 90),
    ),
}


class _ContrastCheckDelegate(QStyledItemDelegate):
    """表格启用列：浅色未选底框、蓝底白勾，与深色窗口背景强对比。"""

    BOX_SIZE = 16.0

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        style_option = QStyleOptionViewItem(option)
        self.initStyleOption(style_option, index)
        style_option.features &= ~QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator
        style_option.text = ""
        widget = style_option.widget
        style = widget.style() if widget is not None else QApplication.style()
        style.drawControl(
            QStyle.ControlElement.CE_ItemViewItem,
            style_option,
            painter,
            widget,
        )
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        box = _centered_rect(option.rect, self.BOX_SIZE)
        checked = _is_checked(index.data(Qt.ItemDataRole.CheckStateRole))
        if checked:
            box_pen = QPen(QColor(tokens.ACCENT_TEXT), 1.2)
            box_brush = QColor(tokens.ACCENT)
        else:
            box_pen = QPen(QColor(tokens.TEXT_MUTED), 1.2)
            box_brush = QColor(tokens.TEXT)
        painter.setPen(box_pen)
        painter.setBrush(box_brush)
        painter.drawRoundedRect(box, 4.0, 4.0)
        if checked:
            check_pen = QPen(
                QColor(tokens.ACCENT_TEXT),
                2.0,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
            painter.setPen(check_pen)
            path = QPainterPath()
            path.moveTo(box.left() + 3.2, box.center().y() + 0.4)
            path.lineTo(box.left() + 6.6, box.bottom() - 3.4)
            path.lineTo(box.right() - 3.0, box.top() + 4.0)
            painter.drawPath(path)
        painter.restore()

    def editorEvent(
        self,
        event: QEvent,
        model: QAbstractItemModel,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> bool:
        if (
            event.type() == QEvent.Type.MouseButtonRelease
            and isinstance(event, QMouseEvent)
            and event.button() == Qt.MouseButton.LeftButton
        ):
            box = _centered_rect(option.rect, 24.0)
            if box.contains(event.position()):
                next_state = (
                    Qt.CheckState.Unchecked.value
                    if _is_checked(index.data(Qt.ItemDataRole.CheckStateRole))
                    else Qt.CheckState.Checked.value
                )
                model.setData(index, next_state, Qt.ItemDataRole.CheckStateRole)
                return True
        return super().editorEvent(event, model, option, index)


def _is_checked(value: object) -> bool:
    if value is None:
        return False
    return value == Qt.CheckState.Checked or value == Qt.CheckState.Checked.value


def _centered_rect(rect: QRect, size: float) -> QRectF:
    center = rect.center()
    return QRectF(
        center.x() - size / 2.0,
        center.y() - size / 2.0,
        size,
        size,
    )


class IndicatorSettingsDialog(QDialog):
    """独立指标设置窗口：左侧指标列表，右侧参数与颜色。"""

    settings_applied = Signal(dict)

    MIN_WIDTH = 720
    MIN_HEIGHT = 460
    WINDOW_FLAGS = (
        Qt.WindowType.Dialog
        | Qt.WindowType.WindowTitleHint
        | Qt.WindowType.WindowSystemMenuHint
        | Qt.WindowType.WindowCloseButtonHint
    )

    def __init__(
        self,
        config: object,
        cfg: object = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._cfg = cfg
        self._working = copy.deepcopy(normalize_indicator_config(config, cfg))
        self._current_group = ""
        self._row_controls: list[dict[str, Any]] = []

        self.setObjectName("IndicatorSettingsDialog")
        self.setWindowTitle("指标设置")
        self.setWindowFlags(self.WINDOW_FLAGS)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setSizeGripEnabled(True)
        self.setMinimumSize(self.MIN_WIDTH, self.MIN_HEIGHT)
        self.resize(860, 560)
        self._build_ui()
        self._load_group("MA")
        self.group_list.setCurrentRow(0)

    # ---------- 构建 ----------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 10)
        outer.setSpacing(10)

        body = QHBoxLayout()
        body.setSpacing(12)
        self.group_list = QListWidget()
        self.group_list.setFixedWidth(190)
        self.group_list.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        for group in _GROUPS:
            self.group_list.addItem(INDICATOR_GROUP_LABELS[group])
        self.group_list.currentRowChanged.connect(self._on_group_changed)
        body.addWidget(self.group_list)

        right = QVBoxLayout()
        right.setSpacing(8)
        self.title_label = QLabel("")
        self.title_label.setObjectName("CardTitle")
        right.addWidget(self.title_label)
        self.desc_label = QLabel("")
        self.desc_label.setObjectName("CardNote")
        self.desc_label.setWordWrap(True)
        right.addWidget(self.desc_label)

        self._param_pages: dict[str, QWidget] = {}
        self._param_spins: dict[str, dict[str, QWidget]] = {}
        for group, specs in _PARAM_SPECS.items():
            page = QWidget()
            page_layout = QHBoxLayout(page)
            page_layout.setContentsMargins(0, 2, 0, 2)
            page_layout.setSpacing(8)
            spins: dict[str, QWidget] = {}
            for field, label, kind, low, high, decimals, step, width in specs:
                page_layout.addWidget(QLabel(label))
                if kind == "int":
                    spin: QWidget = QSpinBox()
                    spin.setRange(int(low), int(high))
                else:
                    double_spin = QDoubleSpinBox()
                    double_spin.setRange(low, high)
                    double_spin.setDecimals(decimals)
                    double_spin.setSingleStep(step)
                    spin = double_spin
                spin.setFixedWidth(width)
                page_layout.addWidget(spin)
                spins[field] = spin
            page_layout.addStretch(1)
            page.setVisible(False)
            right.addWidget(page)
            self._param_pages[group] = page
            self._param_spins[group] = spins
        self.boll_params = self._param_pages["BOLL"]
        self.boll_period_spin = self._param_spins["BOLL"]["period"]
        self.boll_std_spin = self._param_spins["BOLL"]["std"]

        self.lines_table = QTableWidget(0, 4)
        self.lines_table.setHorizontalHeaderLabels(["启用", "指标线", "参数", "颜色"])
        self.lines_table.verticalHeader().setVisible(False)
        self.lines_table.verticalHeader().setDefaultSectionSize(34)
        self.lines_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.lines_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.lines_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        header = self.lines_table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.lines_table.setColumnWidth(0, 52)
        self.lines_table.setColumnWidth(1, 110)
        self.lines_table.setColumnWidth(2, 120)
        self.lines_table.setColumnWidth(3, 150)
        self._check_delegate = _ContrastCheckDelegate(self.lines_table)
        self.lines_table.setItemDelegateForColumn(0, self._check_delegate)
        right.addWidget(self.lines_table, 1)

        self.line_tools = QWidget()
        tools_layout = QHBoxLayout(self.line_tools)
        tools_layout.setContentsMargins(0, 0, 0, 0)
        tools_layout.setSpacing(8)
        self.add_line_btn = QPushButton("添加均线")
        self.add_line_btn.clicked.connect(self._add_line)
        self.remove_line_btn = QPushButton("删除选中")
        self.remove_line_btn.clicked.connect(self._remove_selected_line)
        tools_layout.addWidget(self.add_line_btn)
        tools_layout.addWidget(self.remove_line_btn)
        tools_layout.addStretch(1)
        self.hint_label = QLabel("勾选要显示的线，点颜色块可改颜色；线宽沿用系统样式。")
        self.hint_label.setObjectName("CardNote")
        tools_layout.addWidget(self.hint_label)
        right.addWidget(self.line_tools)
        body.addLayout(right, 1)
        outer.addLayout(body, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        self.apply_btn = QPushButton("应用")
        self.apply_btn.clicked.connect(self._on_apply)
        self.ok_btn = QPushButton("确定")
        self.ok_btn.setObjectName("Primary")
        self.ok_btn.setDefault(True)
        self.ok_btn.clicked.connect(self._on_ok)
        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(self.apply_btn)
        buttons.addWidget(self.ok_btn)
        buttons.addWidget(self.cancel_btn)
        outer.addLayout(buttons)

    # ---------- 分组切换 ----------
    def select_group(self, group: str) -> None:
        key = str(group or "").strip().upper()
        if key not in _GROUPS:
            return
        self.group_list.setCurrentRow(_GROUPS.index(key))

    def _on_group_changed(self, row: int) -> None:
        if row < 0 or row >= len(_GROUPS):
            return
        group = _GROUPS[row]
        if group == self._current_group:
            return
        if self._current_group:
            self._capture_current_group()
        self._load_group(group)

    def _load_group(self, group: str) -> None:
        self._current_group = group
        self._row_controls = []
        self.lines_table.setRowCount(0)
        self.title_label.setText(INDICATOR_GROUP_LABELS[group])
        self.desc_label.setText(INDICATOR_GROUP_DESCRIPTIONS[group])
        for name, page in self._param_pages.items():
            page.setVisible(name == group)
        self.line_tools.setVisible(group in {"MA", "EMA"})
        if group in self._param_spins:
            section = self._working[group]
            for field, spin in self._param_spins[group].items():
                if isinstance(spin, QSpinBox):
                    spin.setValue(int(section.get(field, 0)))
                else:
                    spin.setValue(float(section.get(field, 0.0)))
        lines = self._working[group]["lines"]
        for index, line in enumerate(lines):
            self._append_row(group, index, line)

    def _append_row(self, group: str, index: int, line: dict[str, Any]) -> None:
        row = self.lines_table.rowCount()
        self.lines_table.insertRow(row)

        enabled_item = QTableWidgetItem("")
        enabled_item.setFlags(
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsUserCheckable
            | Qt.ItemFlag.ItemIsSelectable
        )
        enabled_item.setCheckState(
            Qt.CheckState.Checked
            if bool(line.get("enabled"))
            else Qt.CheckState.Unchecked
        )
        enabled_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lines_table.setItem(row, 0, enabled_item)

        role_names = _ROLE_LINE_NAMES.get(group)
        if role_names is not None:
            role = str(line.get("role") or "")
            name = role_names.get(role, str(line.get("label") or role or f"线{index + 1}"))
            name_item = QTableWidgetItem(name)
            param_label = QLabel("—")
            param_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            period_spin: QSpinBox | None = None
        else:
            period = int(line.get("period", 5))
            name_item = QTableWidgetItem(f"{group}{index + 1}")
            period_spin = QSpinBox()
            period_spin.setRange(1, 500)
            period_spin.setValue(period)
            period_spin.setFrame(False)
            self.lines_table.setCellWidget(row, 2, period_spin)
        name_item.setTextAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.lines_table.setItem(row, 1, name_item)
        if role_names is not None:
            self.lines_table.setCellWidget(row, 2, param_label)

        color_hex = str(line.get("color") or "")
        if not color_hex:
            if role_names is not None:
                color_hex = default_indicator_color(
                    f"{group}_{str(line.get('role') or 'MID').upper()}"
                )
            else:
                color_hex = default_indicator_color(
                    f"{group}{int(line.get('period', 5))}"
                )
        color_btn = QPushButton("")
        color_btn.setFixedWidth(118)
        color_btn.setProperty("color", color_hex.upper())
        color_btn.clicked.connect(
            lambda _checked=False, button=color_btn: self._choose_color(button)
        )
        self._apply_color_button(color_btn, color_hex)
        self.lines_table.setCellWidget(row, 3, color_btn)

        self._row_controls.append(
            {
                "enabled_item": enabled_item,
                "name_item": name_item,
                "period_spin": period_spin,
                "color_btn": color_btn,
                "role": str(line.get("role") or ""),
            }
        )

    # ---------- 颜色与行操作 ----------
    @staticmethod
    def _apply_color_button(button: QPushButton, color_hex: str) -> None:
        color = QColor(color_hex)
        if not color.isValid():
            color = QColor("#4DA3FF")
        text_color = "#111827" if color.lightness() > 150 else "#F9FAFB"
        button.setText(color.name().upper())
        button.setProperty("color", color.name().upper())
        button.setStyleSheet(
            "QPushButton {"
            f" background-color: {color.name()}; color: {text_color};"
            " border: 1px solid rgba(255,255,255,0.25);"
            " padding: 4px 8px;"
            "}"
        )

    def _choose_color(self, button: QPushButton) -> None:
        current = QColor(str(button.property("color") or "#4DA3FF"))
        picked = QColorDialog.getColor(current, self, "选择指标线颜色")
        if picked.isValid():
            self._apply_color_button(button, picked.name())

    def _add_line(self) -> None:
        group = self._current_group
        if group not in {"MA", "EMA"}:
            return
        self._capture_current_group()
        lines = self._working[group]["lines"]
        used = {int(row["period"]) for row in lines}
        candidates = [5, 10, 15, 20, 30, 60, 90, 120, 180, 250]
        period = next((item for item in candidates if item not in used), 0)
        if period == 0:
            period = min(500, (max(used) if used else 0) + 10)
            while period in used and period < 500:
                period += 1
        lines.append(
            {
                "enabled": True,
                "period": period,
                "color": default_indicator_color(f"{group}{period}"),
            }
        )
        self._load_group(group)
        self.lines_table.selectRow(self.lines_table.rowCount() - 1)

    def _remove_selected_line(self) -> None:
        group = self._current_group
        if group not in {"MA", "EMA"}:
            return
        row = self.lines_table.currentRow()
        if row < 0:
            row = self.lines_table.rowCount() - 1
        self._capture_current_group()
        lines = self._working[group]["lines"]
        if len(lines) <= 1 or row < 0 or row >= len(lines):
            return
        lines.pop(row)
        self._load_group(group)

    # ---------- 读取/校验/应用 ----------
    def _capture_current_group(self) -> None:
        group = self._current_group
        if group not in _GROUPS:
            return
        role_names = _ROLE_LINE_NAMES.get(group)
        if role_names is not None:
            for field, spin in self._param_spins.get(group, {}).items():
                if isinstance(spin, QSpinBox):
                    self._working[group][field] = int(spin.value())
                else:
                    self._working[group][field] = round(float(spin.value()), 3)
            rows = self._working[group]["lines"]
            for index, controls in enumerate(self._row_controls):
                if index >= len(rows):
                    break
                row = rows[index]
                row["enabled"] = (
                    controls["enabled_item"].checkState()
                    == Qt.CheckState.Checked
                )
                row["color"] = str(
                    controls["color_btn"].property("color") or row.get("color") or ""
                ).upper()
                role = controls["role"] or str(row.get("role") or "")
                row["role"] = role
                row["label"] = role_names.get(role, str(row.get("label") or role))
            return
        lines: list[dict[str, Any]] = []
        for controls in self._row_controls:
            spin = controls["period_spin"]
            period = int(spin.value()) if spin is not None else 5
            lines.append(
                {
                    "enabled": (
                        controls["enabled_item"].checkState()
                        == Qt.CheckState.Checked
                    ),
                    "period": period,
                    "color": str(
                        controls["color_btn"].property("color")
                        or default_indicator_color(f"{group}{period}")
                    ).upper(),
                }
            )
        self._working[group]["lines"] = lines

    def _validate_working(self) -> str:
        for group in ("MA", "EMA"):
            periods = [
                int(row.get("period") or 0)
                for row in self._working[group]["lines"]
            ]
            if len(periods) != len(set(periods)):
                return f"{group} 均线存在重复周期，请改成不同周期后再应用。"
            if any(period < 1 or period > 500 for period in periods):
                return f"{group} 均线周期必须在 1~500 之间。"
        sar = self._working.get("SAR") or {}
        if float(sar.get("step", 0.02)) > float(sar.get("max", 0.2)) + 1e-9:
            return "SAR 加速步长不能大于加速上限。"
        return ""

    def current_config(self) -> dict[str, Any]:
        self._capture_current_group()
        return normalize_indicator_config(self._working, self._cfg)

    def _emit_config(self) -> bool:
        self._capture_current_group()
        error = self._validate_working()
        if error:
            QMessageBox.warning(self, "指标设置", error)
            return False
        self.settings_applied.emit(
            normalize_indicator_config(self._working, self._cfg)
        )
        return True

    def _on_apply(self) -> None:
        self._emit_config()

    def _on_ok(self) -> None:
        if self._emit_config():
            self.accept()

    def reject(self) -> None:
        super().reject()
