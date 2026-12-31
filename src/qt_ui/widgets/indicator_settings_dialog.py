"""仿照同花顺的指标设置窗口。

左侧「已添加」树按主图/副图分组列出指标（副图可勾选启用），顶部「添加指标 /
删除自定义」对主图和副图都生效；右侧编辑选中指标的每条线：启用、周期/参数、颜色。
线宽不单独设置，沿用 K 线图当前绘制样式。窗口是独立原生非模态窗口，支持拖动、
边缘缩放、最小化与最大化，确定/应用后实时回写 K 线页的指标配置。
"""

from __future__ import annotations

import copy
from typing import Any

from PySide6.QtCore import QAbstractItemModel, QEvent, QModelIndex, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QMouseEvent, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QColorDialog,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.data.chart_indicators import (
    INDICATOR_GROUP_DESCRIPTIONS,
    INDICATOR_GROUP_LABELS,
    SUB_PRESET_IDS,
    custom_indicator_default_color,
    custom_indicator_panel,
    default_indicator_color,
    new_custom_indicator,
    new_sub_indicator,
    normalize_indicator_config,
    sub_indicator_desc,
    sub_param_spec,
    suggest_custom_label,
)
from src.qt_ui.theme import tokens
from src.strategy.rule_dsl import (
    INDICATOR_LIBRARY,
    RuleConfigError,
    validate_indicator_params,
)

_GROUPS = ("MA", "EMA", "BOLL", "SAR", "KC", "DC", "ST", "ICH")
_TREE_MAIN_GROUP = "__tree_main__"
_TREE_SUB_GROUP = "__tree_sub__"
_TREE_GROUP_MARKERS = frozenset({_TREE_MAIN_GROUP, _TREE_SUB_GROUP})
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


_LIBRARY_BY_KIND = {str(item.get("kind") or ""): item for item in INDICATOR_LIBRARY}
_PARAM_CHOICES: dict[str, tuple[str, ...]] = {
    "field": ("open", "high", "low", "close"),
    "source": ("open", "high", "low", "close", "volume"),
    "output": (
        "tenkan",
        "kijun",
        "senkou_a",
        "senkou_b",
        "cloud_top",
        "cloud_bottom",
        "chikou",
    ),
}


def _paint_color_button(button: QPushButton, color_hex: str) -> None:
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


def _clear_layout(layout: QHBoxLayout | QVBoxLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())
    # type: ignore[arg-type]


def _build_library_param_widget(name: str, spec: dict[str, Any]) -> QWidget:
    default = spec.get("default")
    if name in _PARAM_CHOICES:
        combo = QComboBox()
        combo.addItems(list(_PARAM_CHOICES[name]))
        current = str(default or "")
        if current:
            index = combo.findText(current)
            if index >= 0:
                combo.setCurrentIndex(index)
        combo.setFixedWidth(110)
        return combo
    if name == "formula" or isinstance(default, str):
        edit = QLineEdit(str(default or ""))
        edit.setFixedWidth(170)
        return edit
    if isinstance(default, bool):
        combo = QComboBox()
        combo.addItems(["是", "否"])
        combo.setCurrentIndex(0 if default else 1)
        combo.setFixedWidth(70)
        return combo
    if isinstance(default, int):
        spin = QSpinBox()
        spin.setRange(1, 1000)
        spin.setValue(max(1, int(default)))
        spin.setFixedWidth(90)
        return spin
    double_spin = QDoubleSpinBox()
    double_spin.setRange(-1_000_000.0, 1_000_000.0)
    double_spin.setDecimals(4)
    double_spin.setSingleStep(0.01)
    try:
        double_spin.setValue(float(default))
    except (TypeError, ValueError):
        double_spin.setValue(0.0)
    double_spin.setFixedWidth(100)
    return double_spin


def _read_param_widget(widget: QWidget) -> Any:
    if isinstance(widget, QDoubleSpinBox):
        return round(float(widget.value()), 4)
    if isinstance(widget, QSpinBox):
        return int(widget.value())
    if isinstance(widget, QComboBox):
        return str(widget.currentText())
    if isinstance(widget, QLineEdit):
        return str(widget.text()).strip()
    return ""


def _set_param_widget(widget: QWidget, value: Any) -> None:
    if isinstance(widget, QDoubleSpinBox):
        try:
            widget.setValue(float(value))
        except (TypeError, ValueError):
            pass
    elif isinstance(widget, QSpinBox):
        try:
            widget.setValue(int(value))
        except (TypeError, ValueError):
            pass
    elif isinstance(widget, QComboBox):
        index = widget.findText(str(value if value is not None else ""))
        if index >= 0:
            widget.setCurrentIndex(index)
    elif isinstance(widget, QLineEdit):
        widget.setText(str(value if value is not None else ""))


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


def _indicator_color_icon(color_hex: str) -> QIcon:
    """左侧列表的彩色竖条，仿照同花顺指标管理的分组色标。"""
    color = QColor(color_hex)
    if not color.isValid():
        color = QColor("#4DA3FF")
    pixmap = QPixmap(8, 16)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawRoundedRect(QRectF(2.0, 2.0, 4.0, 12.0), 2.0, 2.0)
    painter.end()
    return QIcon(pixmap)


class AddIndicatorDialog(QDialog):
    """从项目指标库挑一个指标，填参数/名称/颜色后返回待添加配置。"""

    def __init__(
        self,
        existing: list[dict[str, Any]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._existing = list(existing or [])
        self._kind = ""
        self._param_widgets: dict[str, QWidget] = {}
        self.result_item: dict[str, Any] | None = None
        self.setWindowTitle("添加指标（来自指标库）")
        self.setModal(True)
        self.resize(780, 500)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 10)
        outer.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索指标名称或 kind…")
        self.search_edit.textChanged.connect(self._filter_kinds)
        outer.addWidget(self.search_edit)

        body = QHBoxLayout()
        body.setSpacing(12)
        self.kind_list = QListWidget()
        self.kind_list.setFixedWidth(270)
        self.kind_list.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        for item in INDICATOR_LIBRARY:
            kind = str(item.get("kind") or "")
            row = QListWidgetItem(f"{item.get('label', kind)}（{kind}）")
            row.setData(Qt.ItemDataRole.UserRole, kind)
            self.kind_list.addItem(row)
        self.kind_list.currentRowChanged.connect(self._load_kind)
        body.addWidget(self.kind_list)

        right = QVBoxLayout()
        right.setSpacing(8)
        self.title_label = QLabel("")
        self.title_label.setObjectName("CardTitle")
        right.addWidget(self.title_label)
        self.formula_label = QLabel("")
        self.formula_label.setObjectName("CardNote")
        self.formula_label.setWordWrap(True)
        right.addWidget(self.formula_label)
        self.panel_label = QLabel("")
        self.panel_label.setObjectName("CardNote")
        right.addWidget(self.panel_label)
        self.params_page = QWidget()
        self.params_layout = QHBoxLayout(self.params_page)
        self.params_layout.setContentsMargins(0, 2, 0, 2)
        self.params_layout.setSpacing(8)
        right.addWidget(self.params_page)
        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        name_row.addWidget(QLabel("显示名称"))
        self.name_edit = QLineEdit()
        self.name_edit.setFixedWidth(200)
        name_row.addWidget(self.name_edit)
        name_row.addStretch(1)
        right.addLayout(name_row)
        color_row = QHBoxLayout()
        color_row.setSpacing(8)
        color_row.addWidget(QLabel("线/点颜色"))
        self.color_btn = QPushButton("")
        self.color_btn.setFixedWidth(118)
        self.color_btn.clicked.connect(lambda _checked=False: self._choose_color())
        color_row.addWidget(self.color_btn)
        color_row.addStretch(1)
        right.addLayout(color_row)
        right.addStretch(1)
        body.addLayout(right, 1)
        outer.addLayout(body, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        ok_btn = QPushButton("添加")
        ok_btn.setObjectName("Primary")
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(self._on_add)
        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(ok_btn)
        buttons.addWidget(cancel_btn)
        outer.addLayout(buttons)

        self.kind_list.setCurrentRow(0)

    def _filter_kinds(self, text: str) -> None:
        needle = str(text or "").strip().lower()
        first_visible = -1
        for row in range(self.kind_list.count()):
            item = self.kind_list.item(row)
            visible = not needle or needle in item.text().lower()
            item.setHidden(not visible)
            if visible and first_visible < 0:
                first_visible = row
        current = self.kind_list.currentRow()
        if current < 0 or self.kind_list.item(current).isHidden():
            self.kind_list.setCurrentRow(first_visible)

    def _load_kind(self, row: int) -> None:
        if row < 0 or row >= self.kind_list.count():
            return
        kind = str(self.kind_list.item(row).data(Qt.ItemDataRole.UserRole) or "")
        spec = _LIBRARY_BY_KIND.get(kind)
        if spec is None:
            return
        self._kind = kind
        self.title_label.setText(str(spec.get("label") or kind))
        self.formula_label.setText(str(spec.get("formula") or "该指标没有额外公式说明。"))
        if custom_indicator_panel(kind) == "main":
            self.panel_label.setText("主图指标：与 K 线共用价格轴，勾选启用后叠加在蜡烛图上。")
        else:
            self.panel_label.setText(
                "副图指标：加入指标设置的副图列表，勾选启用后在 K 线副图区域下拉切换显示。"
            )
        _clear_layout(self.params_layout)
        self._param_widgets = {}
        defaults: dict[str, Any] = {}
        for param in spec.get("params") or []:
            name = str(param.get("name") or "")
            if not name:
                continue
            desc = str(param.get("desc") or name)
            defaults[name] = param.get("default")
            label = QLabel(desc)
            label.setToolTip(f"{name}：{desc}")
            widget = _build_library_param_widget(name, param)
            self._param_widgets[name] = widget
            self.params_layout.addWidget(label)
            self.params_layout.addWidget(widget)
        if not self._param_widgets:
            self.params_layout.addWidget(QLabel("该指标无参数"))
        self.params_layout.addStretch(1)
        self.name_edit.setText(suggest_custom_label(kind, defaults))
        self._set_color(custom_indicator_default_color(len(self._existing)))

    def _set_color(self, color_hex: str) -> None:
        _paint_color_button(self.color_btn, color_hex)

    def _choose_color(self) -> None:
        current = QColor(str(self.color_btn.property("color") or "#4DA3FF"))
        picked = QColorDialog.getColor(current, self, "选择指标颜色")
        if picked.isValid():
            self._set_color(picked.name())

    def _current_params(self) -> dict[str, Any]:
        return {
            name: _read_param_widget(widget)
            for name, widget in self._param_widgets.items()
        }

    def _on_add(self) -> None:
        if not self._kind:
            return
        params = self._current_params()
        try:
            validate_indicator_params(self._kind, params)
        except RuleConfigError as exc:
            QMessageBox.warning(self, "添加指标", f"参数不合法：{exc}")
            return
        label = self.name_edit.text().strip() or suggest_custom_label(self._kind, params)
        color = str(self.color_btn.property("color") or "")
        try:
            self.result_item = new_custom_indicator(
                self._kind,
                params,
                existing=self._existing,
                label=label,
                color=color,
            )
        except ValueError as exc:
            QMessageBox.warning(self, "添加指标", str(exc))
            return
        self.accept()


class IndicatorSettingsDialog(QDialog):
    """独立指标设置窗口：左侧指标列表，右侧参数与颜色。"""

    settings_applied = Signal(dict)

    MIN_WIDTH = 720
    MIN_HEIGHT = 420
    WINDOW_FLAGS = (
        Qt.WindowType.Dialog
        | Qt.WindowType.WindowTitleHint
        | Qt.WindowType.WindowSystemMenuHint
        | Qt.WindowType.WindowMinimizeButtonHint
        | Qt.WindowType.WindowMaximizeButtonHint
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
        self._custom_param_widgets: dict[str, QWidget] = {}

        self.setObjectName("IndicatorSettingsDialog")
        self.setWindowTitle("指标设置")
        self.setWindowFlags(self.WINDOW_FLAGS)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setSizeGripEnabled(True)
        self.setMinimumSize(self.MIN_WIDTH, self.MIN_HEIGHT)
        self.resize(920, 560)
        self._build_ui()
        self._rebuild_group_list("MA")

    # ---------- 构建 ----------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 10)
        outer.setSpacing(10)

        body = QHBoxLayout()
        body.setSpacing(12)
        self._suppress_tree = False
        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(6)
        list_title = QLabel("已添加")
        list_title.setObjectName("CardTitle")
        left.addWidget(list_title)
        list_tools = QHBoxLayout()
        list_tools.setContentsMargins(0, 0, 0, 0)
        list_tools.setSpacing(6)
        self.add_indicator_btn = QPushButton("添加指标")
        self.add_indicator_btn.setToolTip(
            "从项目指标库选择指标：价格轴型指标加入主图，振荡/量能类加入副图"
        )
        self.add_indicator_btn.clicked.connect(self._open_add_indicator_dialog)
        list_tools.addWidget(self.add_indicator_btn, 1)
        self.remove_indicator_btn = QPushButton("删除自定义")
        self.remove_indicator_btn.setEnabled(False)
        self.remove_indicator_btn.setToolTip(
            "删除左侧当前选中的自定义指标（主图、副图均可）；内置指标不可删除"
        )
        self.remove_indicator_btn.clicked.connect(self._remove_current_custom)
        list_tools.addWidget(self.remove_indicator_btn, 1)
        left.addLayout(list_tools)
        self.indicator_tree = QTreeWidget()
        self.indicator_tree.setHeaderHidden(True)
        self.indicator_tree.setFixedWidth(214)
        self.indicator_tree.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.indicator_tree.setIndentation(14)
        self.indicator_tree.setRootIsDecorated(True)
        self.indicator_tree.currentItemChanged.connect(self._on_tree_current_changed)
        self.indicator_tree.itemChanged.connect(self._on_tree_item_changed)
        left.addWidget(self.indicator_tree, 1)
        body.addLayout(left)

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

        self.custom_params_page = QWidget()
        custom_outer = QVBoxLayout(self.custom_params_page)
        custom_outer.setContentsMargins(0, 0, 0, 0)
        custom_outer.setSpacing(6)
        custom_name_row = QHBoxLayout()
        custom_name_row.setSpacing(8)
        custom_name_row.addWidget(QLabel("显示名称"))
        self.custom_name_edit = QLineEdit()
        self.custom_name_edit.setFixedWidth(220)
        custom_name_row.addWidget(self.custom_name_edit)
        custom_name_row.addStretch(1)
        custom_outer.addLayout(custom_name_row)
        custom_param_host = QWidget()
        self.custom_params_layout = QHBoxLayout(custom_param_host)
        self.custom_params_layout.setContentsMargins(0, 0, 0, 0)
        self.custom_params_layout.setSpacing(8)
        custom_outer.addWidget(custom_param_host)
        self.custom_params_page.setVisible(False)
        right.addWidget(self.custom_params_page)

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
    def _custom_item(self, item_id: str) -> dict[str, Any] | None:
        for item in self._working.get("custom") or []:
            if isinstance(item, dict) and item.get("id") == item_id:
                return item
        return None

    def _sub_item(self, item_id: str) -> dict[str, Any] | None:
        for item in self._working.get("sub") or []:
            if isinstance(item, dict) and item.get("id") == item_id:
                return item
        return None

    def _sync_sub_list_label(self, item_id: str, label: str) -> None:
        row = self._find_tree_item(item_id)
        if row is None:
            return
        self._suppress_tree = True
        row.setText(0, label)
        self._suppress_tree = False

    def _find_tree_item(self, target: str) -> QTreeWidgetItem | None:
        for index in range(self.indicator_tree.topLevelItemCount()):
            group_root = self.indicator_tree.topLevelItem(index)
            for child_index in range(group_root.childCount()):
                child = group_root.child(child_index)
                data = str(child.data(0, Qt.ItemDataRole.UserRole) or "")
                if data == target or child.text(0) == target:
                    return child
        return None

    def _tree_group_color(self, group: str, item: dict[str, Any] | None) -> str:
        if isinstance(item, dict):
            for line in item.get("lines") or []:
                if isinstance(line, dict) and line.get("color"):
                    return str(line["color"])
            if item.get("color"):
                return str(item["color"])
        section = self._working.get(group)
        if isinstance(section, dict):
            lines = section.get("lines") or []
            for line in lines:
                if isinstance(line, dict) and line.get("enabled") and line.get("color"):
                    return str(line["color"])
            for line in lines:
                if isinstance(line, dict) and line.get("color"):
                    return str(line["color"])
        return "#4DA3FF"

    @staticmethod
    def _make_tree_group_item(label: str, marker: str, tooltip: str) -> QTreeWidgetItem:
        root = QTreeWidgetItem([label])
        root.setData(0, Qt.ItemDataRole.UserRole, marker)
        root.setToolTip(0, tooltip)
        root.setFlags(Qt.ItemFlag.ItemIsEnabled)
        font = root.font(0)
        font.setBold(True)
        root.setFont(0, font)
        return root

    def _make_tree_indicator_item(
        self,
        text: str,
        item_id: str,
        color_hex: str,
        *,
        checkable: bool = False,
        checked: bool = True,
        tooltip: str = "",
    ) -> QTreeWidgetItem:
        child = QTreeWidgetItem([text])
        child.setData(0, Qt.ItemDataRole.UserRole, item_id)
        child.setIcon(0, _indicator_color_icon(color_hex))
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if checkable:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        child.setFlags(flags)
        if checkable:
            child.setCheckState(
                0,
                Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked,
            )
        if tooltip:
            child.setToolTip(0, tooltip)
        return child

    def _rebuild_group_list(self, select_key: str | None = None) -> None:
        target = str(select_key or self._current_group or _GROUPS[0])
        self._suppress_tree = True
        self.indicator_tree.blockSignals(True)
        self.indicator_tree.clear()
        main_root = self._make_tree_group_item(
            "主图",
            _TREE_MAIN_GROUP,
            "主图指标：叠加在 K 线主图价格区",
        )
        for group in _GROUPS:
            main_root.addChild(
                self._make_tree_indicator_item(
                    INDICATOR_GROUP_LABELS[group],
                    group,
                    self._tree_group_color(group, None),
                )
            )
        for item in self._working.get("custom") or []:
            if not isinstance(item, dict) or item.get("panel") == "sub":
                continue
            item_id = str(item.get("id") or "")
            if not item_id:
                continue
            main_root.addChild(
                self._make_tree_indicator_item(
                    str(item.get("label") or item.get("kind") or item_id),
                    item_id,
                    self._tree_group_color(item_id, item),
                    tooltip="自定义主图指标（来自指标库）",
                )
            )
        sub_root = self._make_tree_group_item(
            "副图（勾选启用）",
            _TREE_SUB_GROUP,
            "副图指标：勾选启用后，在 K 线副图区域下拉切换显示",
        )
        for item in self._working.get("sub") or []:
            if not isinstance(item, dict):
                continue
            item_id = str(item.get("id") or "")
            if not item_id:
                continue
            sub_root.addChild(
                self._make_tree_indicator_item(
                    str(item.get("label") or item.get("kind") or item_id),
                    item_id,
                    self._tree_group_color(item_id, item),
                    checkable=True,
                    checked=bool(item.get("enabled")),
                    tooltip="勾选启用；在 K 线副图区域下拉切换显示",
                )
            )
        self.indicator_tree.addTopLevelItem(main_root)
        self.indicator_tree.addTopLevelItem(sub_root)
        main_root.setExpanded(True)
        sub_root.setExpanded(True)
        self.indicator_tree.blockSignals(False)
        self._suppress_tree = False

        selected_item = self._find_tree_item(target)
        if selected_item is None:
            selected_item = self._find_tree_item(_GROUPS[0])
        self._current_group = ""
        if selected_item is not None:
            self.indicator_tree.setCurrentItem(selected_item)
            selected_key = str(
                selected_item.data(0, Qt.ItemDataRole.UserRole) or ""
            )
            if self._current_group != selected_key:
                self._on_tree_current_changed(selected_item, None)

    def select_group(self, group: str) -> None:
        text = str(group or "").strip()
        key = text.upper()
        target = key if key in _GROUPS else text
        item = self._find_tree_item(target)
        if item is None:
            return
        parent = item.parent()
        if parent is not None:
            parent.setExpanded(True)
        self.indicator_tree.setCurrentItem(item)
        if self._current_group != str(item.data(0, Qt.ItemDataRole.UserRole) or ""):
            self._on_tree_current_changed(item, None)

    def _on_tree_current_changed(
        self,
        current: QTreeWidgetItem | None,
        previous: QTreeWidgetItem | None,
    ) -> None:
        if self._suppress_tree or current is None:
            return
        item_id = str(current.data(0, Qt.ItemDataRole.UserRole) or "")
        if not item_id or item_id in _TREE_GROUP_MARKERS:
            return
        if item_id == self._current_group:
            return
        if self._current_group:
            self._capture_current_group()
        if item_id in _GROUPS or self._custom_item(item_id) is not None:
            self._load_group(item_id)
        else:
            self._load_sub_group(item_id)

    def _on_tree_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if self._suppress_tree or column != 0:
            return
        item_id = str(item.data(0, Qt.ItemDataRole.UserRole) or "")
        if not item_id or item_id in _TREE_GROUP_MARKERS:
            return
        sub = self._sub_item(item_id)
        if sub is None:
            return
        sub["enabled"] = item.checkState(0) == Qt.CheckState.Checked

    def _load_group(self, group: str) -> None:
        if group not in _GROUPS:
            self._load_custom_group(group)
            return
        self._current_group = group
        self._row_controls = []
        self._custom_param_widgets = {}
        self.lines_table.setRowCount(0)
        self.title_label.setText(INDICATOR_GROUP_LABELS[group])
        self.desc_label.setText(INDICATOR_GROUP_DESCRIPTIONS[group])
        for name, page in self._param_pages.items():
            page.setVisible(name == group)
        self.custom_params_page.setVisible(False)
        self.line_tools.setVisible(group in {"MA", "EMA"})
        self.remove_indicator_btn.setEnabled(False)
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

    def _load_custom_group(self, group: str) -> None:
        item = self._custom_item(group)
        self._current_group = group
        self._row_controls = []
        self._custom_param_widgets = {}
        self.lines_table.setRowCount(0)
        if item is None:
            return
        kind = str(item.get("kind") or "")
        spec = _LIBRARY_BY_KIND.get(kind) or {}
        self.title_label.setText(str(item.get("label") or kind))
        self.desc_label.setText(
            f"主图指标 · 来自指标库：{spec.get('label', kind)}（{kind}）。"
            f"{spec.get('formula') or ''}"
        )
        for page in self._param_pages.values():
            page.setVisible(False)
        self.custom_params_page.setVisible(True)
        self.line_tools.setVisible(False)
        self.remove_indicator_btn.setEnabled(True)
        self.custom_name_edit.setText(str(item.get("label") or ""))
        _clear_layout(self.custom_params_layout)
        params = item.get("params") or {}
        for param in spec.get("params") or []:
            name = str(param.get("name") or "")
            if not name:
                continue
            desc = str(param.get("desc") or name)
            label = QLabel(desc)
            label.setToolTip(f"{name}：{desc}")
            widget = _build_library_param_widget(name, param)
            _set_param_widget(widget, params.get(name, param.get("default")))
            self._custom_param_widgets[name] = widget
            self.custom_params_layout.addWidget(label)
            self.custom_params_layout.addWidget(widget)
        if not self._custom_param_widgets:
            self.custom_params_layout.addWidget(QLabel("该指标无参数"))
        self.custom_params_layout.addStretch(1)
        self._append_custom_row(item)

    def _load_sub_group(self, group: str) -> None:
        item = self._sub_item(group)
        self._current_group = group
        self._row_controls = []
        self._custom_param_widgets = {}
        self.lines_table.setRowCount(0)
        if item is None:
            return
        kind = str(item.get("kind") or "")
        self.title_label.setText(str(item.get("label") or kind))
        self.desc_label.setText(
            f"副图指标 · {kind}。{sub_indicator_desc(kind)}"
            "（在左侧勾选启用后，可在 K 线副图区域下拉切换显示）"
        )
        for page in self._param_pages.values():
            page.setVisible(False)
        self.custom_params_page.setVisible(True)
        self.line_tools.setVisible(False)
        self.remove_indicator_btn.setEnabled(group not in SUB_PRESET_IDS)
        self.custom_name_edit.setText(str(item.get("label") or ""))
        _clear_layout(self.custom_params_layout)
        params = item.get("params") or {}
        for param in sub_param_spec(kind):
            name = str(param.get("name") or "")
            if not name:
                continue
            desc = str(param.get("desc") or name)
            label = QLabel(desc)
            label.setToolTip(f"{name}：{desc}")
            widget = _build_library_param_widget(name, param)
            _set_param_widget(widget, params.get(name, param.get("default")))
            self._custom_param_widgets[name] = widget
            self.custom_params_layout.addWidget(label)
            self.custom_params_layout.addWidget(widget)
        if not self._custom_param_widgets:
            self.custom_params_layout.addWidget(QLabel("该指标无参数"))
        self.custom_params_layout.addStretch(1)
        for line in item.get("lines") or []:
            if isinstance(line, dict):
                self._append_sub_row(line)

    def _append_sub_row(self, line: dict[str, Any]) -> None:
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
            if bool(line.get("enabled", True))
            else Qt.CheckState.Unchecked
        )
        enabled_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lines_table.setItem(row, 0, enabled_item)
        name_item = QTableWidgetItem(str(line.get("label") or line.get("key") or ""))
        name_item.setTextAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.lines_table.setItem(row, 1, name_item)
        param_label = QLabel("—")
        param_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lines_table.setCellWidget(row, 2, param_label)
        color_hex = str(line.get("color") or custom_indicator_default_color(row))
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
                "period_spin": None,
                "color_btn": color_btn,
                "role": str(line.get("key") or ""),
            }
        )

    def _append_custom_row(self, item: dict[str, Any]) -> None:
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
            if bool(item.get("enabled"))
            else Qt.CheckState.Unchecked
        )
        enabled_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lines_table.setItem(row, 0, enabled_item)
        name_item = QTableWidgetItem(str(item.get("label") or ""))
        name_item.setTextAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.lines_table.setItem(row, 1, name_item)
        param_label = QLabel("—")
        param_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lines_table.setCellWidget(row, 2, param_label)
        color_hex = str(item.get("color") or custom_indicator_default_color(0))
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
                "period_spin": None,
                "color_btn": color_btn,
                "role": "",
            }
        )

    def _add_library_item(
        self,
        kind: str,
        params: dict[str, Any] | None,
        *,
        label: str | None = None,
        color: str | None = None,
    ) -> str:
        normalized_kind = str(kind or "").strip().lower()
        if custom_indicator_panel(normalized_kind) == "main":
            item = new_custom_indicator(
                normalized_kind,
                dict(params or {}),
                existing=self._working.get("custom") or [],
                label=label,
                color=color,
            )
            self._working.setdefault("custom", []).append(item)
        else:
            item = new_sub_indicator(
                normalized_kind,
                dict(params or {}),
                existing=self._working.get("sub") or [],
                label=label,
                color=color,
            )
            self._working.setdefault("sub", []).append(item)
        self._rebuild_group_list(str(item["id"]))
        return str(item["id"])

    def _open_add_indicator_dialog(self) -> None:
        self._capture_current_group()
        existing = list(self._working.get("custom") or []) + list(
            self._working.get("sub") or []
        )
        dialog = AddIndicatorDialog(existing, self)
        if (
            dialog.exec() == QDialog.DialogCode.Accepted
            and dialog.result_item is not None
        ):
            result = dialog.result_item
            self._add_library_item(
                str(result.get("kind") or ""),
                result.get("params") or {},
                label=str(result.get("label") or "") or None,
                color=str(result.get("color") or "") or None,
            )

    def add_indicator(
        self,
        kind: str,
        params: dict[str, Any] | None = None,
        *,
        label: str | None = None,
        color: str | None = None,
    ) -> str:
        """从指标库添加一条指标并选中它；主图进主图列表，副图进副图列表。"""
        self._capture_current_group()
        cleaned = dict(params or {})
        validate_indicator_params(kind, cleaned)
        return self._add_library_item(kind, cleaned, label=label, color=color)

    def _remove_current_custom(self) -> None:
        group = self._current_group
        if group in _GROUPS or group in SUB_PRESET_IDS:
            return
        self._working["custom"] = [
            item
            for item in (self._working.get("custom") or [])
            if not (isinstance(item, dict) and item.get("id") == group)
        ]
        self._working["sub"] = [
            item
            for item in (self._working.get("sub") or [])
            if not (isinstance(item, dict) and item.get("id") == group)
        ]
        self._custom_param_widgets = {}
        self._rebuild_group_list("MA")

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
        _paint_color_button(button, color_hex)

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
            custom_item = self._custom_item(group)
            if custom_item is not None:
                if self._row_controls:
                    controls = self._row_controls[0]
                    custom_item["enabled"] = (
                        controls["enabled_item"].checkState()
                        == Qt.CheckState.Checked
                    )
                    custom_item["color"] = str(
                        controls["color_btn"].property("color")
                        or custom_item.get("color")
                        or ""
                    ).upper()
                name = self.custom_name_edit.text().strip()
                if name:
                    custom_item["label"] = name
                params = dict(custom_item.get("params") or {})
                for name_key, widget in self._custom_param_widgets.items():
                    params[name_key] = _read_param_widget(widget)
                custom_item["params"] = params
                return
            sub_item = self._sub_item(group)
            if sub_item is None:
                return
            name = self.custom_name_edit.text().strip()
            if name:
                sub_item["label"] = name
                self._sync_sub_list_label(group, name)
                rows_for_name = sub_item.get("lines") or []
                if group not in SUB_PRESET_IDS and len(rows_for_name) == 1:
                    rows_for_name[0]["label"] = name
            params = dict(sub_item.get("params") or {})
            for name_key, widget in self._custom_param_widgets.items():
                params[name_key] = _read_param_widget(widget)
            sub_item["params"] = params
            rows = sub_item.get("lines") or []
            for index, controls in enumerate(self._row_controls):
                if index >= len(rows):
                    break
                row = rows[index]
                row["enabled"] = (
                    controls["enabled_item"].checkState() == Qt.CheckState.Checked
                )
                row["color"] = str(
                    controls["color_btn"].property("color") or row.get("color") or ""
                ).upper()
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
        for item in self._working.get("custom") or []:
            if not isinstance(item, dict) or not item.get("enabled"):
                continue
            label = str(item.get("label") or item.get("kind") or "自定义指标")
            try:
                validate_indicator_params(
                    str(item.get("kind") or ""),
                    item.get("params") or {},
                )
            except RuleConfigError as exc:
                return f"主图指标「{label}」参数不合法：{exc}"
        for item in self._working.get("sub") or []:
            if not isinstance(item, dict) or not item.get("enabled"):
                continue
            kind = str(item.get("kind") or "")
            if kind not in _LIBRARY_BY_KIND:
                continue
            label = str(item.get("label") or kind)
            try:
                validate_indicator_params(kind, item.get("params") or {})
            except RuleConfigError as exc:
                return f"副图指标「{label}」参数不合法：{exc}"
        macd = next(
            (
                item
                for item in (self._working.get("sub") or [])
                if isinstance(item, dict) and item.get("kind") == "macd"
            ),
            None,
        )
        if macd is not None:
            params = macd.get("params") or {}
            if int(params.get("fast", 12)) >= int(params.get("slow", 26)):
                return "MACD 快线周期必须小于慢线周期。"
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
