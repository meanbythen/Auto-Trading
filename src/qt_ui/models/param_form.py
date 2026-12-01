"""通用策略参数表单：按 ENGINE_SECTION_DEFAULTS 递归生成控件。

不为每套策略手写面板；参数中文名复用 backtest/param_meta.PARAM_LABELS_CN。
"""

from __future__ import annotations

import copy
import json
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from src.backtest.param_meta import PARAM_LABELS_CN, PARAM_VALUE_LABELS_CN
from src.strategy.factory import param_section
from src.strategy.params import ENGINE_SECTION_DEFAULTS

_NUMBER_INT = (int,)
_NUMBER_FLOAT = (float,)


def _label(path: tuple[str, ...]) -> str:
    dotted = ".".join(path)
    if dotted in PARAM_LABELS_CN:
        return PARAM_LABELS_CN[dotted]
    if path[-1] in PARAM_LABELS_CN:
        return PARAM_LABELS_CN[path[-1]]
    return path[-1].replace("_", " ")


def _deep_merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in (extra or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


class ParamForm(QWidget):
    """一组策略参数的编辑控件；load() 重建，values() 收集。"""

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(10)
        self.section = ""
        self._widgets: dict[tuple[str, ...], QWidget] = {}

    def load(self, engine: str, params: dict[str, Any]) -> None:
        self.section = param_section(engine)
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._widgets.clear()

        merged = copy.deepcopy(ENGINE_SECTION_DEFAULTS.get(self.section, {}))
        given = params.get(self.section)
        if isinstance(given, dict):
            merged = _deep_merge(merged, given)
        if not merged:
            note = QLabel("这套策略没有可编辑的内置参数。自定义规则请在「策略编辑器」里改 YAML。")
            note.setWordWrap(True)
            note.setStyleSheet("color: #8A94A6;")
            self._layout.addWidget(note)
            self._layout.addStretch(1)
            return
        form = QWidget()
        form_layout = QFormLayout(form)
        form_layout.setContentsMargins(0, 0, 0, 0)
        form_layout.setHorizontalSpacing(14)
        form_layout.setVerticalSpacing(7)
        form_layout.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        form_layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form_layout.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self._render_dict(form_layout, merged, ())
        self._layout.addWidget(form)
        self._layout.addStretch(1)

    def _render_dict(self, form: QFormLayout, values: dict[str, Any], prefix: tuple[str, ...]) -> None:
        for key, value in values.items():
            path = prefix + (str(key),)
            if isinstance(value, dict):
                group = QWidget()
                group_layout = QVBoxLayout(group)
                group_layout.setContentsMargins(0, 4, 0, 0)
                group_layout.setSpacing(4)
                title = QLabel(_label(path))
                title.setStyleSheet("color: #EEF4F9; font-weight: 600;")
                group_layout.addWidget(title)
                sub = QWidget()
                sub_layout = QFormLayout(sub)
                sub_layout.setContentsMargins(10, 0, 0, 0)
                sub_layout.setHorizontalSpacing(14)
                sub_layout.setVerticalSpacing(7)
                sub_layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
                sub_layout.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
                self._render_dict(sub_layout, value, path)
                group_layout.addWidget(sub)
                form.addRow(group)
                continue
            widget = self._make_widget(path, value)
            self._widgets[path] = widget
            self._connect_changed(widget)
            form.addRow(_label(path), widget)

    def _connect_changed(self, widget: QWidget) -> None:
        if isinstance(widget, QComboBox):
            widget.currentIndexChanged.connect(self.changed)
        elif isinstance(widget, QDoubleSpinBox):
            widget.valueChanged.connect(self.changed)
        elif isinstance(widget, QSpinBox):
            widget.valueChanged.connect(self.changed)
        elif isinstance(widget, QCheckBox):
            widget.toggled.connect(self.changed)
        elif isinstance(widget, QLineEdit):
            widget.textEdited.connect(self.changed)

    def _make_widget(self, path: tuple[str, ...], value: Any) -> QWidget:
        key = path[-1]
        dotted = ".".join(path)
        if isinstance(value, bool):
            widget = QCheckBox("启用")
            widget.setChecked(value)
            return widget
        if isinstance(value, int) and not isinstance(value, bool):
            widget = QSpinBox()
            widget.setRange(-1_000_000, 1_000_000)
            widget.setValue(value)
            return widget
        if isinstance(value, float):
            widget = QDoubleSpinBox()
            widget.setDecimals(4)
            widget.setRange(-1_000_000.0, 1_000_000.0)
            widget.setSingleStep(0.1)
            widget.setValue(float(value))
            return widget
        if isinstance(value, str):
            choices = PARAM_VALUE_LABELS_CN.get(dotted) or PARAM_VALUE_LABELS_CN.get(key)
            if choices:
                combo = QComboBox()
                for code, label in choices.items():
                    combo.addItem(str(label), str(code))
                index = combo.findData(value)
                if index < 0:
                    combo.addItem(value, value)
                    index = combo.count() - 1
                combo.setCurrentIndex(index)
                return combo
            edit = QLineEdit(value)
            return edit
        if isinstance(value, (list, tuple)):
            edit = QLineEdit(json.dumps(list(value), ensure_ascii=False))
            edit.setToolTip("JSON 数组，例如 [1, 2] 或 [\"a\", \"b\"]")
            return edit
        edit = QLineEdit(str(value))
        return edit

    def values(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for path, widget in self._widgets.items():
            value = self._widget_value(widget)
            box = out
            for key in path[:-1]:
                box = box.setdefault(key, {})
            box[path[-1]] = value
        return out

    @staticmethod
    def _widget_value(widget: QWidget) -> Any:
        if isinstance(widget, QCheckBox):
            return bool(widget.isChecked())
        if isinstance(widget, QSpinBox):
            return int(widget.value())
        if isinstance(widget, QDoubleSpinBox):
            return float(widget.value())
        if isinstance(widget, QComboBox):
            data = widget.currentData()
            return str(data) if data is not None else widget.currentText()
        if isinstance(widget, QLineEdit):
            text = widget.text().strip()
            if text.startswith("[") and text.endswith("]"):
                try:
                    return json.loads(text)
                except json.JSONDecodeError:
                    pass
            return text
        return None
