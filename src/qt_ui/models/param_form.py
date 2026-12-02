"""通用策略参数表单：按 ENGINE_SECTION_DEFAULTS 递归生成控件。

不为每套策略手写面板；参数中文名复用 backtest/param_meta.PARAM_LABELS_CN。
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from src.backtest.param_meta import PARAM_HINTS_CN, PARAM_LABELS_CN, PARAM_VALUE_LABELS_CN
from src.strategy.factory import param_section
from src.strategy.params import ENGINE_SECTION_DEFAULTS

_NUMBER_INT = (int,)
_NUMBER_FLOAT = (float,)

# 旧版兼容键：配置里继续保留，面板上不再显示，改由「方向选择器 / 信号发生器」两个中文框控制。
HIDDEN_KEYS: dict[str, frozenset[str]] = {
    "ema_swing": frozenset(
        {
            "ema_fast",
            "ema_slow",
            "dir_ema_fast",
            "dir_ema_slow",
            "sig_ema_a",
            "sig_ema_b",
            "sig_ema_c",
            # 收盘清仓统一在「交易配置」总开关 / 策略腿「清仓」字段里调，这里不再重复。
            "flatten_at_close",
        }
    ),
}

# 均线波段：这些开关不再单独占一行，直接跟在对应参数右边。
INLINE_FLAGS: frozenset[str] = frozenset(
    {
        "use_dir_filter",
        "exit_on_dir",
        "use_sig_filter",
        "exit_on_sig",
        "use_sar",
        "exit_on_sar",
        "use_bias_filter",
        "logical_exit_boundary",
    }
)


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


class _EmaListEditor(QWidget):
    """方向两根 / 信号三根均线：像旧版那样逐个数字自由改，不再用固定下拉。"""

    changed = Signal()

    def __init__(self, count: int, values: list[int], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self._spins: list[QSpinBox] = []
        for index in range(count):
            spin = QSpinBox()
            spin.setRange(2, 500)
            spin.setValue(int(values[index]) if index < len(values) else 2)
            spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
            spin.setAlignment(Qt.AlignCenter)
            spin.setFixedWidth(52)
            row.addWidget(spin)
            if index < count - 1:
                box = QLabel("/")
                box.setStyleSheet("color: #8A94A6;")
                row.addWidget(box)
            self._spins.append(spin)
            spin.valueChanged.connect(self.changed)
        row.addStretch(1)

    def numbers(self) -> list[int]:
        return [int(spin.value()) for spin in self._spins]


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
        self._hidden_values: dict[tuple[str, ...], Any] = {}
        self._ema_editors: dict[str, _EmaListEditor] = {}
        self._flag_boxes: dict[str, QCheckBox] = {}

    def load(self, engine: str, params: dict[str, Any]) -> None:
        self.section = param_section(engine)
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._widgets.clear()
        self._hidden_values.clear()
        self._ema_editors.clear()
        self._flag_boxes.clear()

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
        form_layout.setHorizontalSpacing(10)
        form_layout.setVerticalSpacing(7)
        form_layout.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        form_layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form_layout.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self._render_dict(form_layout, merged, ())
        self._layout.addWidget(form)
        self._layout.addStretch(1)

    def _render_dict(self, form: QFormLayout, values: dict[str, Any], prefix: tuple[str, ...]) -> None:
        hidden = HIDDEN_KEYS.get(self.section, frozenset())
        flags_map: dict[str, list[tuple[str, str]]] = {}
        if self.section == "ema_swing":
            # 开关跟参数并排，不单独占一行；SAR 确认自己占一行，不跟加速因子混在一起。
            hidden = hidden | INLINE_FLAGS
            flags_map = {
                "dir_ema_pair": [("use_dir_filter", "开仓"), ("exit_on_dir", "止损")],
                "sig_ema_triple": [("use_sig_filter", "开仓"), ("exit_on_sig", "止损")],
                "max_entry_bias_atr": [("use_bias_filter", "开仓")],
                "side_ema": [("logical_exit_boundary", "破线也平")],
            }
        for key, value in values.items():
            path = prefix + (str(key),)
            if (
                self.section == "ema_swing"
                and not prefix
                and str(key) == "sar_af_start"
            ):
                # SAR 参数之前先单独给「启用SAR确认」一行开关：开仓确认 / 翻向止损。
                form.addRow(
                    self._plain_label("启用SAR确认"),
                    self._flags_only_row(
                        [("use_sar", "开仓"), ("exit_on_sar", "止损")],
                        values,
                    ),
                )
            # 方向选择器 / 信号发生器：像旧版那样拆成逐个数输入，右边跟开仓/止损开关。
            if not prefix and str(key) in ("dir_ema_pair", "sig_ema_triple"):
                editor = _EmaListEditor(
                    2 if str(key) == "dir_ema_pair" else 3,
                    self._ema_numbers(values, str(key)),
                )
                self._ema_editors[str(key)] = editor
                self._connect_changed(editor)
                wrapper = self._row_with_flags(editor, flags_map.get(str(key), []), values, path)
                form.addRow(self._form_label(path), wrapper)
                continue
            if not prefix and str(key) in ("sar_af_start", "max_entry_bias_atr", "side_ema"):
                widget = self._make_widget(path, value)
                self._widgets[path] = widget
                self._connect_changed(widget)
                wrapper = self._row_with_flags(widget, flags_map.get(str(key), []), values, path)
                form.addRow(self._form_label(path), wrapper)
                continue
            if not prefix and str(key) in hidden:
                self._hidden_values[path] = copy.deepcopy(value)
                continue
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
                sub_layout.setHorizontalSpacing(10)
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
            form.addRow(self._form_label(path), self._row_with_flags(widget, [], values, path))

    @staticmethod
    def _form_label(path: tuple[str, ...]) -> QLabel:
        """标签固定窄列、过长自动换行，给右边控件留足位置。"""
        return ParamForm._plain_label(_label(path))

    @staticmethod
    def _plain_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setFixedWidth(112)
        label.setStyleSheet("color: #8A94A6;")
        return label

    def _flags_only_row(self, flags: list[tuple[str, str]], values: dict[str, Any]) -> QWidget:
        """只放开关的一行：没有数值框，标签在左列，说明放在悬停提示里。"""
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        for key, text in flags:
            box = QCheckBox(text)
            box.setChecked(bool(values.get(key, True)))
            box.setToolTip(PARAM_HINTS_CN.get(key) or PARAM_LABELS_CN.get(key, key))
            box.setStyleSheet("QCheckBox { spacing: 3px; }")
            box.toggled.connect(self.changed)
            self._flag_boxes[key] = box
            layout.addWidget(box)
        layout.addStretch(1)
        return row

    def _row_with_flags(
        self,
        widget: QWidget,
        flags: list[tuple[str, str]],
        values: dict[str, Any],
        path: tuple[str, ...] | None = None,
    ) -> QWidget:
        """控件左对齐、定宽；右边跟「开仓/止损」开关和一句灰色说明。"""
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(widget)
        for key, text in flags:
            box = QCheckBox(text)
            box.setChecked(bool(values.get(key, True)))
            box.setToolTip(PARAM_HINTS_CN.get(key) or PARAM_LABELS_CN.get(key, key))
            box.setStyleSheet("QCheckBox { spacing: 3px; }")
            box.toggled.connect(self.changed)
            self._flag_boxes[key] = box
            layout.addWidget(box)
        hint = ""
        if path:
            hint = PARAM_HINTS_CN.get(".".join(path)) or PARAM_HINTS_CN.get(path[-1]) or ""
        if hint:
            note = QLabel(hint)
            note.setObjectName("CardNote")
            note.setWordWrap(True)
            note.setStyleSheet("color: #7E8899;")
            layout.addWidget(note, 1)
        else:
            layout.addStretch(1)
        return row

    @staticmethod
    def _ema_numbers(values: dict[str, Any], key: str) -> list[int]:
        """读当前根数：先认「60/120」标签，认不出再用分开的旧键。"""
        count = 2 if key == "dir_ema_pair" else 3
        nums = [int(item) for item in re.findall(r"\d+", str(values.get(key) or ""))]
        if len(nums) >= count:
            return nums[:count]
        if key == "dir_ema_pair":
            raw = [
                values.get("dir_ema_fast", values.get("ema_fast", 60)),
                values.get("dir_ema_slow", values.get("ema_slow", 120)),
            ]
        else:
            raw = [
                values.get("sig_ema_a", 5),
                values.get("sig_ema_b", 10),
                values.get("sig_ema_c", 30),
            ]
        out: list[int] = []
        for i, item in enumerate(raw[:count]):
            try:
                out.append(int(float(item)))
            except (TypeError, ValueError):
                out.append(5 + i * 5)
        return out

    def _connect_changed(self, widget: QWidget) -> None:
        if isinstance(widget, _EmaListEditor):
            widget.changed.connect(self.changed)
        elif isinstance(widget, QComboBox):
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
            widget.setFixedWidth(120)
            return widget
        if isinstance(value, float):
            widget = QDoubleSpinBox()
            widget.setDecimals(4)
            widget.setRange(-1_000_000.0, 1_000_000.0)
            widget.setSingleStep(0.1)
            widget.setValue(float(value))
            widget.setFixedWidth(120)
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
                combo.setFixedWidth(150)
                return combo
            edit = QLineEdit(value)
            edit.setFixedWidth(180)
            return edit
        if isinstance(value, (list, tuple)):
            edit = QLineEdit(json.dumps(list(value), ensure_ascii=False))
            edit.setToolTip("JSON 数组，例如 [1, 2] 或 [\"a\", \"b\"]")
            edit.setFixedWidth(220)
            return edit
        edit = QLineEdit(str(value))
        return edit

    def values(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        # 隐藏的旧键原样带回去，保存时不会被裁掉。
        for path, value in self._hidden_values.items():
            box = out
            for key in path[:-1]:
                box = box.setdefault(key, {})
            box[path[-1]] = copy.deepcopy(value)
        for path, widget in self._widgets.items():
            value = self._widget_value(widget)
            box = out
            for key in path[:-1]:
                box = box.setdefault(key, {})
            box[path[-1]] = value
        # 方向 / 信号均线：标签和分开的旧键一起写，回测和优化都认。
        for key, editor in self._ema_editors.items():
            nums = editor.numbers()
            out[key] = "/".join(str(n) for n in nums)
            if key == "dir_ema_pair":
                out["dir_ema_fast"], out["dir_ema_slow"] = nums
                out["ema_fast"], out["ema_slow"] = nums
            else:
                out["sig_ema_a"], out["sig_ema_b"], out["sig_ema_c"] = nums
        for key, box in self._flag_boxes.items():
            out[key] = box.isChecked()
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
