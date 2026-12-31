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
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from src.backtest.param_meta import PARAM_HINTS_CN, PARAM_LABELS_CN, PARAM_VALUE_LABELS_CN
from src.strategy.factory import param_section
from src.strategy.params import ENGINE_SECTION_DEFAULTS, section_default

_NUMBER_INT = (int,)
_NUMBER_FLOAT = (float,)

# 这些键从面板上拿掉，保存时也不再写回。多因子的收盘清仓改由策略腿的「清仓」决定。
DROPPED_KEYS: dict[str, frozenset[str]] = {
    "multi_factor": frozenset({"flatten_at_close", "cta_filter.require_di_align"}),
}

# 旧版兼容键：配置里继续保留，面板上不再显示。
# 开仓闸门（乖离、斜率、ADX、缠绕、收盘前几分钟）改到策略腿的「信号过滤器」，这里不再排第二遍。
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
            "max_entry_bias_atr",
            "bias_atr_period",
            "bias_mode",
            "bias_quantile",
            "bias_quantile_window",
            "slope_ema",
            "slope_min_deg",
            "slope_min_t",
            "slope_lookback",
            "slope_method",
            "slope_adaptive",
            "slope_adaptive_quantile",
            "slope_adaptive_window",
            "slope_adaptive_daily",
            "adx_timeframe",
            "slow_trend_release",
            "slow_trend_bars",
            "adx_period",
            "adx_mode",
            "adx_flat",
            "adx_trend",
            "adx_threshold_mode",
            "adx_quantile_window",
            "ema_spread_atr_mult",
            "dir_gap_min_pct",
            "no_open_before_close_min",
            # 离交叉根数已搬到「信号过滤器」，这里只留配置位，不再重复显示。
            "max_bars_from_cross",
            # 三线发散已搬到「信号过滤器」，这里只留配置位，不再重复显示。
            "use_ema_divergence_filter",
            "divergence_mode",
            "divergence_lookback",
            "divergence_min_slope",
            "divergence_min_t",
            "divergence_min_r2",
        }
    ),
    # 顺大逆小：方向和三线的根数用「方向选择器 / 信号发生器」两行改，分开的旧键不再重复显示。
    # 三线发散同样只在「信号过滤器」改，这里不重复摆一份控件。
    "pullback_trend": frozenset(
        {
            "dir_ema_fast",
            "dir_ema_slow",
            "sig_ema_a",
            "sig_ema_b",
            "sig_ema_c",
            "use_ema_divergence_filter",
            "divergence_mode",
            "divergence_lookback",
            "divergence_min_slope",
            "divergence_min_t",
            "divergence_min_r2",
        }
    ),
}

# 方向 / 信号 / 出场分成三块。突破类策略没有单独的长窗口方向，不硬拆。
SECTION_GROUPS: dict[str, tuple[tuple[str, tuple[str, ...]], ...]] = {
    "ema_swing": (
        ("方向选择器", ("dir_ema_pair",)),
        (
            "信号发生器",
            ("sig_ema_triple", "max_bars_from_cross"),
        ),
        (
            "出场逻辑",
            (
                "stop_ema",
                "side_ema",
                "sar_af_start",
                "sar_af_step",
                "sar_af_max",
                "stop_style",
                "price_stop",
                "stop_atr_mult",
                "slope_exit",
            ),
        ),
    ),
    "pullback_trend": (
        ("方向选择器", ("dir_ema_pair", "cross_buffer_atr")),
        (
            "信号发生器（逆小趋势回调）",
            ("sig_ema_triple", "pullback_rule", "stop_ema", "pullback_touch_atr"),
        ),
        ("出场逻辑", ("stop_source", "stop_buffer_atr", "stop_atr_mult")),
    ),
    "multi_factor": (
        ("方向选择器", ("trend_timeframe", "bias_ma")),
        (
            "信号发生器",
            (
                "ma_short",
                "ma_long",
                "channel",
                "boll_window",
                "boll_dev",
                "threshold",
                "use_sar",
                # 分歧上限不放这里。有行情过滤时，它跟「因子分歧」开关排在一起。
                "disagree_max",
            ),
        ),
        ("出场逻辑", ("atr_period", "atr_stop_mult")),
    ),
    "multi_tf": (
        ("方向选择器", ("slow_window",)),
        ("信号发生器", ("fast_window", "rsi_window", "rsi_signal")),
    ),
    "dual_fractal": (
        ("方向选择器", ("trend_timeframe", "trend_mode", "trend_ema", "htf_donchian")),
        ("信号发生器", ("macd_fast", "macd_slow", "macd_signal", "adx_period", "adx_min")),
        ("出场逻辑", ("atr_period", "atr_mult")),
    ),
}

# 多因子行情过滤：每个开关和它管的数字放在同一块，块与块之间用分割线隔开。
# 因子分歧的门槛（disagree_max）写在外层，排版时挪到这个开关下面。
_CTA_FILTER_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("", ("enabled",)),
    (
        "ADX",
        (
            "use_adx",
            "adx_period",
            "adx_mode",
            "adx_flat",
            "adx_trend",
            "adx_threshold_mode",
            "adx_quantile_window",
            "adx_rising",
            "adx_rise_bars",
            "weak_mode",
            "weak_score",
            "weak_size",
            "weak_votes",
        ),
    ),
    (
        "波动",
        (
            "use_atr",
            "atr_lookback",
            "atr_low_pct",
            "adx_exempt",
            "adx_exempt_atr_floor",
        ),
    ),
    ("因子分歧", ("use_disagree",)),
)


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
        "use_slope_filter",
        "use_adx_filter",
        "use_ema_spread_filter",
        "use_dir_gap_filter",
    }
)


def _label(path: tuple[str, ...]) -> str:
    dotted = ".".join(path)
    if dotted in PARAM_LABELS_CN:
        return PARAM_LABELS_CN[dotted]
    if path[-1] in PARAM_LABELS_CN:
        return PARAM_LABELS_CN[path[-1]]
    return path[-1].replace("_", " ")


def _factory_value(section: str, path: tuple[str, ...]) -> Any:
    """按参数路径取出厂缺省；嵌套分组（如 slope_gate.min_t）也能取到。"""
    box: Any = ENGINE_SECTION_DEFAULTS.get(section) or {}
    for key in path:
        if not isinstance(box, dict) or key not in box:
            return None
        box = box[key]
    return box


def _fmt_factory(value: Any) -> str:
    """出厂值显示成最短可读文本：开关写开/关，数组/字典写 JSON。"""
    if isinstance(value, bool):
        return "开" if value else "关"
    if isinstance(value, float):
        return f"{value:g}"
    if isinstance(value, (list, tuple, dict)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _hint_with_factory(hint: str, section: str, path: tuple[str, ...] | None) -> str:
    """在说明末尾补「出厂 X」，方便改坏后照原值改回来；已有默认/出厂就不再重复。"""
    if not path:
        return hint
    value = _factory_value(section, path)
    if value is None:
        return hint
    if "出厂" in hint or "默认" in hint:
        return hint
    tag = f"出厂 {_fmt_factory(value)}"
    return f"{hint}；{tag}" if hint else tag


def _deep_merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in (extra or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


class _EmaListEditor(QWidget):
    """方向两根 / 信号三根均线：像旧版那样逐个数字自由改，不再用固定下拉。

    方向选择器带「单线」勾选：勾上只显示第一根，表示线上多、线下空，不看双线交叉。
    """

    changed = Signal()

    def __init__(
        self,
        count: int,
        values: list[int],
        parent: QWidget | None = None,
        *,
        allow_single: bool = False,
        single: bool = False,
    ) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self._spins: list[QSpinBox] = []
        self._separators: list[QLabel] = []
        self.single_check: QCheckBox | None = None
        for index in range(count):
            spin = QSpinBox()
            # 旧版均线根数是自由填写的，这里只挡 0 和负数，上限放宽到 10000。
            spin.setRange(1, 10000)
            spin.setValue(int(values[index]) if index < len(values) else 2)
            spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
            spin.setAlignment(Qt.AlignCenter)
            spin.setFixedWidth(52)
            row.addWidget(spin)
            if index < count - 1:
                box = QLabel("/")
                box.setStyleSheet("color: #8A94A6;")
                row.addWidget(box)
                self._separators.append(box)
            self._spins.append(spin)
            spin.valueChanged.connect(self.changed)
        if allow_single:
            self.single_check = QCheckBox("单线")
            self.single_check.setToolTip(
                "只填一根均线：收盘在线上做多、线下做空，不看双线交叉"
            )
            self.single_check.setStyleSheet("QCheckBox { spacing: 3px; }")
            self.single_check.setChecked(bool(single))
            self.single_check.toggled.connect(self._on_single_toggled)
            row.addWidget(self.single_check)
            self._apply_single_visibility()
        row.addStretch(1)

    def _on_single_toggled(self, _checked: bool) -> None:
        self._apply_single_visibility()
        self.changed.emit()

    def _apply_single_visibility(self) -> None:
        single = self.is_single()
        for spin in self._spins[1:]:
            spin.setVisible(not single)
        for sep in self._separators:
            sep.setVisible(not single)

    def is_single(self) -> bool:
        return bool(self.single_check is not None and self.single_check.isChecked())

    def numbers(self) -> list[int]:
        if self.is_single():
            return [int(self._spins[0].value())]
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

        # ── L1 参数反射兜底：从策略类拿 param_names 白名单 ──────────
        # 如果策略子类覆盖了 parameters 列表（vn.py 风格反射），
        # 只展示白名单里声明过的顶层参数；嵌套 dict（如 slope_gate）总是保留。
        # 没覆盖就展示全部（向后兼容）。
        try:
            _filter_by_param_names(merged, self.section)
        except Exception:  # noqa: BLE001 - 反射路径失败不影响旧路径
            pass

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
        dropped = DROPPED_KEYS.get(self.section, frozenset())
        flags_map: dict[str, list[tuple[str, str]]] = {}
        if self.section == "ema_swing":
            # 开关跟参数并排，不单独占一行；SAR 确认自己占一行，不跟加速因子混在一起。
            hidden = hidden | INLINE_FLAGS
            flags_map = {
                "dir_ema_pair": [("use_dir_filter", "开仓"), ("exit_on_dir", "止损")],
                "sig_ema_triple": [("use_sig_filter", "开仓"), ("exit_on_sig", "止损")],
                "side_ema": [("logical_exit_boundary", "破线也平")],
            }
        ordered_keys = [str(key) for key in values]
        group_titles: dict[str, str] = {}
        if not prefix and self.section in SECTION_GROUPS:
            ordered_keys = []
            # 分歧上限跟着行情过滤里的开关走，避免信号区再单独露一行。
            park_disagree = (
                self.section == "multi_factor"
                and isinstance(values.get("cta_filter"), dict)
            )
            for title, keys in SECTION_GROUPS[self.section]:
                for name in keys:
                    if park_disagree and name == "disagree_max":
                        continue
                    if name in values and name not in group_titles:
                        group_titles[name] = title
                        ordered_keys.append(name)
            ordered_keys += [
                str(key)
                for key in values
                if str(key) not in group_titles
                and not (park_disagree and str(key) == "disagree_max")
            ]
        last_group = ""
        for key in ordered_keys:
            value = values[key]
            group_title = group_titles.get(key, "")
            if group_title and group_title != last_group:
                self._add_group_header(form, group_title)
                last_group = group_title
            path = prefix + (str(key),)
            if (
                self.section == "ema_swing"
                and not prefix
                and str(key) == "sar_af_start"
            ):
                # SAR 翻向止损单独一行。开仓确认改到策略腿的信号过滤器，避免和加速因子挤在一起。
                form.addRow(
                    self._plain_label("SAR翻向止损"),
                    self._flags_only_row(
                        [("exit_on_sar", "止损")],
                        values,
                    ),
                )
            # 方向选择器 / 信号发生器：像旧版那样拆成逐个数输入，右边跟开仓/止损开关。
            if not prefix and str(key) in ("dir_ema_pair", "sig_ema_triple"):
                is_dir = str(key) == "dir_ema_pair"
                dir_single = is_dir and len(
                    re.findall(r"\d+", str(values.get(key) or ""))
                ) == 1
                editor = _EmaListEditor(
                    2 if is_dir else 3,
                    self._ema_numbers(values, str(key)),
                    allow_single=is_dir,
                    single=dir_single,
                )
                self._ema_editors[str(key)] = editor
                self._connect_changed(editor)
                # 方向/信号均线很常用，后面不再跟说明，免得把这一行挤到下一行。
                wrapper = self._row_with_flags(editor, flags_map.get(str(key), []), values, None)
                form.addRow(self._form_label(path), wrapper)
                continue
            if not prefix and str(key) in ("sar_af_start", "side_ema"):
                widget = self._make_widget(path, value)
                self._widgets[path] = widget
                self._connect_changed(widget)
                wrapper = self._row_with_flags(widget, flags_map.get(str(key), []), values, path)
                form.addRow(self._form_label(path), wrapper)
                continue
            dotted = ".".join((*prefix, str(key)))
            if dotted in dropped or (not prefix and str(key) in dropped):
                continue
            if not prefix and str(key) in hidden:
                self._hidden_values[path] = copy.deepcopy(value)
                continue
            if (
                not prefix
                and self.section == "multi_factor"
                and str(key) == "cta_filter"
                and isinstance(value, dict)
            ):
                self._render_cta_filter(form, value, values)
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
            self._add_scalar_row(form, path, value, flags_map.get(str(key), []), values)

    def _add_scalar_row(
        self,
        form: QFormLayout,
        path: tuple[str, ...],
        value: Any,
        flags: list[tuple[str, str]],
        values: dict[str, Any],
    ) -> None:
        """普通参数一行：左边名字，中间控件，右边开关或说明。"""
        widget = self._make_widget(path, value)
        self._widgets[path] = widget
        self._connect_changed(widget)
        form.addRow(self._form_label(path), self._row_with_flags(widget, flags, values, path))

    def _render_cta_filter(
        self,
        form: QFormLayout,
        filt: dict[str, Any],
        parent: dict[str, Any],
    ) -> None:
        """行情过滤按 ADX、波动、因子分歧分段。开关紧挨着自己的数字。"""
        dropped = DROPPED_KEYS.get(self.section, frozenset())
        group = QWidget()
        group_layout = QVBoxLayout(group)
        group_layout.setContentsMargins(0, 4, 0, 0)
        group_layout.setSpacing(4)
        title = QLabel("行情过滤")
        title.setStyleSheet("color: #EEF4F9; font-weight: 600;")
        group_layout.addWidget(title)
        sub = QWidget()
        sub_layout = QFormLayout(sub)
        sub_layout.setContentsMargins(10, 0, 0, 0)
        sub_layout.setHorizontalSpacing(10)
        sub_layout.setVerticalSpacing(7)
        sub_layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        sub_layout.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        used: set[str] = set()
        grouped = {name for _, keys in _CTA_FILTER_GROUPS for name in keys}
        for header, keys in _CTA_FILTER_GROUPS:
            rows = [
                name
                for name in keys
                if name in filt and f"cta_filter.{name}" not in dropped
            ]
            show_disagree = header == "因子分歧" and "disagree_max" in parent
            if not rows and not show_disagree:
                continue
            if header:
                self._add_group_header(sub_layout, header)
            for name in rows:
                used.add(name)
                self._add_scalar_row(sub_layout, ("cta_filter", name), filt[name], [], filt)
            if show_disagree:
                self._add_scalar_row(sub_layout, ("disagree_max",), parent["disagree_max"], [], parent)
        # 以后新加的过滤项没写进分组时，仍显示在最后，避免保存时被丢掉。
        for name, item in filt.items():
            if name in used or name in grouped:
                continue
            if f"cta_filter.{name}" in dropped or isinstance(item, dict):
                continue
            self._add_scalar_row(sub_layout, ("cta_filter", name), item, [], filt)
        group_layout.addWidget(sub)
        form.addRow(group)

    @staticmethod
    def _add_group_header(form: QFormLayout, title: str) -> None:
        """组标题 + 细分隔线：卡片里用小标题切分段，比大片空白更容易找。"""
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 6, 0, 2)
        layout.setSpacing(3)
        line = QFrame()
        line.setObjectName("GroupDivider")
        line.setFrameShape(QFrame.HLine)
        line.setFrameShadow(QFrame.Plain)
        line.setStyleSheet("color: #2A3444;")
        layout.addWidget(line)
        label = QLabel(title)
        label.setStyleSheet("color: #B8C4D4; font-weight: 600; font-size: 12px;")
        layout.addWidget(label)
        form.addRow(box)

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
            box.setToolTip(_hint_with_factory(PARAM_HINTS_CN.get(key) or "", self.section, (key,)))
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
            box.setToolTip(_hint_with_factory(PARAM_HINTS_CN.get(key) or "", self.section, (key,)))
            box.setStyleSheet("QCheckBox { spacing: 3px; }")
            box.toggled.connect(self.changed)
            self._flag_boxes[key] = box
            layout.addWidget(box)
        hint = ""
        if path:
            hint = PARAM_HINTS_CN.get(".".join(path)) or PARAM_HINTS_CN.get(path[-1]) or ""
            hint = _hint_with_factory(hint, self.section, path)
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
        if key == "dir_ema_pair" and len(nums) == 1:
            return [nums[0], nums[0]]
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

    @staticmethod
    def _make_float_widget(value: float) -> QDoubleSpinBox:
        """小数参数用双精度框：旧版的乖离率上限、斜率门槛都可能填 3.5。"""
        widget = QDoubleSpinBox()
        widget.setDecimals(4)
        widget.setRange(-1_000_000.0, 1_000_000.0)
        widget.setSingleStep(0.1)
        widget.setValue(float(value))
        widget.setFixedWidth(120)
        return widget

    def _make_widget(self, path: tuple[str, ...], value: Any) -> QWidget:
        key = path[-1]
        dotted = ".".join(path)
        if isinstance(value, bool):
            widget = QCheckBox("启用")
            widget.setChecked(value)
            return widget
        if isinstance(value, int) and not isinstance(value, bool):
            # 以出厂缺省的类型为准：乖离率上限这类参数在旧版就是小数（3.5），
            # 配置里临时写成 0 时 YAML 会存成整数，不能因此把它锁成整数框。
            if isinstance(section_default(self.section, key, None), float):
                return self._make_float_widget(float(value))
            widget = QSpinBox()
            widget.setRange(-1_000_000, 1_000_000)
            widget.setValue(value)
            widget.setFixedWidth(120)
            return widget
        if isinstance(value, float):
            return self._make_float_widget(value)
        if key == "adx_timeframe" and isinstance(value, str):
            # 复用配置页、回测页那只周期下拉，最上面加「跟信号周期」。
            from src.data.periods import canonical_period, period_label
            from src.qt_ui.models.catalog import PeriodComboBox

            combo = PeriodComboBox("15")
            combo.setObjectName("adx_timeframe")
            combo.insertItem(0, "跟信号周期")
            raw = str(value or "").strip()
            if not raw or raw in {"signal", "same", "跟信号周期"}:
                combo.setCurrentText("跟信号周期")
            else:
                combo.setCurrentText(period_label(canonical_period(raw)))
            combo.setFixedWidth(160)
            return combo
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
                if editor.is_single():
                    # 单线：标签只写一个数，分开的旧键都记同一根。
                    out[key] = str(nums[0])
                    out["dir_ema_fast"] = out["dir_ema_slow"] = nums[0]
                    out["ema_fast"] = out["ema_slow"] = nums[0]
                else:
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
            if widget.objectName() == "adx_timeframe":
                from src.data.periods import canonical_period

                text = widget.currentText().strip()
                if text in {"", "跟信号周期"}:
                    return ""
                # 存周期代码（D、60），不存「日线」这两个字，旧配置读得出。
                return canonical_period(text)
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


# ── L1 参数反射：策略类声明 parameters 白名单时，ParamForm 只展示这些顶层参数 ──

def _filter_by_param_names(merged: dict[str, Any], section: str) -> None:
    """按策略类的 parameters 白名单过滤 merged dict 的顶层标量键。

    规则：
    - param_names 为空（策略没覆盖 parameters）→ 不做任何改动，展示全部（向后兼容）
    - 嵌套 dict（如 slope_gate、filters）总是保留，不进内部再过滤
    - 顶层标量参数：只保留 param_names 里声明过的，其余从 merged 里移除

    失败（REGISTRY 取不到类）时静默跳过，让旧路径继续工作。
    """
    try:
        from src.strategy.base import param_names_for_strategy
        from src.strategy.factory import REGISTRY
    except Exception:  # noqa: BLE001
        return

    cls = REGISTRY.get(section) or None
    # REGISTRY 的 engine key 同时有正式名和别名，section 就是 param_section 返回的正式名
    if cls is None:
        return

    param_names = param_names_for_strategy(cls, section)
    if not param_names:
        return  # 没声明白名单，展示全部

    allowed = set(param_names)
    for key in list(merged.keys()):
        if isinstance(merged[key], dict):
            continue  # 嵌套 dict 总是保留
        if key not in allowed:
            merged.pop(key)
