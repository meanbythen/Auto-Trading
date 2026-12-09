"""策略腿页：每条腿 = 合约 + 策略 + 周期，可再加独立风控、策略外止损与清仓。

左侧是列表；右侧跟着当前选中的腿或字段切换：
策略参数 / 这条腿的仓位覆盖 / 这条腿的策略外止损 / 这条腿的清仓时刻。
"""

from __future__ import annotations

import copy
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from src.data.periods import period_label
from src.qt_ui.context import AppContext
from src.qt_ui.models.catalog import engine_choices as _engine_choices
from src.qt_ui.models.catalog import period_combo as _period_combo
from src.qt_ui.models.catalog import read_period as _read_period
from src.qt_ui.models.catalog import symbol_combo as _symbol_combo
from src.qt_ui.models.config_model import STOP_MODE_LABELS, validate_legs
from src.qt_ui.models.param_form import ParamForm
from src.qt_ui.widgets.card import FormGrid
from src.qt_ui.widgets.dialogs import confirm, wrap_slot
from src.strategy.generic_stop import GENERIC_STOP_LABELS
from src.strategy.leg_config import (
    LEG_PARAMS_VERSION,
    derive_from_legs,
    leg_is_enabled,
    normalize_strategy_legs,
    parse_legs,
    prune_leg_modules,
    snapshot_leg_params,
)

# 按钮/确认框用短名；右侧标题用更完整的 _FIELD_TITLES。
_FIELD_LABELS = {"risk": "仓位覆盖", "stop": "止损", "flatten": "清仓时刻"}
_FIELD_TITLES = {"risk": "仓位覆盖", "stop": "策略外止损", "flatten": "清仓时刻"}

# 列表列宽：表头和每一行共用，保证纵向对齐（顺序必须与 LegRow / 表头一致）。
_COL_ENABLE = 44
_COL_SYMBOL = 112  # 含下拉箭头；大写合约如 SH2703 在 84 宽时左侧会被裁掉
_COL_ENGINE = 140
_COL_PARAM = 76
_COL_PERIOD = 84
_COL_RISK = 84
_COL_STOP = 90
_COL_FLATTEN = 104
_COL_OPS = 60

# 表头文案与列宽；和下面每一行控件一一对应。
_HEADER_COLS: tuple[tuple[str, int], ...] = (
    ("启用", _COL_ENABLE),
    ("合约", _COL_SYMBOL),
    ("策略", _COL_ENGINE),
    ("策略参数", _COL_PARAM),
    ("周期", _COL_PERIOD),
    ("仓位覆盖", _COL_RISK),
    ("止损", _COL_STOP),
    ("清仓", _COL_FLATTEN),
    ("操作", _COL_OPS),
)


def _double(value: Any, default: float, *, decimals: int = 4) -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setDecimals(decimals)
    box.setRange(0.0, 100_000.0)
    try:
        box.setValue(float(value))
    except (TypeError, ValueError):
        box.setValue(default)
    return box


def _int(value: Any, default: int, *, low: int = 0, high: int = 9999) -> QSpinBox:
    box = QSpinBox()
    box.setRange(low, high)
    try:
        box.setValue(int(value))
    except (TypeError, ValueError):
        box.setValue(default)
    return box


class _Editor(QWidget):
    """右侧字段编辑器的公共信号。"""

    changed = Signal()


class RiskEditor(_Editor):
    """这条腿的仓位覆盖：只改手数算法，不改日亏等组合闸门。"""

    MODES = [("按风险比例", "risk_pct"), ("固定手数", "fixed")]

    def __init__(self, value: dict[str, Any], defaults: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        base = copy.deepcopy(defaults)
        base.update(value or {})
        form = FormGrid()
        self.mode = QComboBox()
        for label, code in self.MODES:
            self.mode.addItem(label, code)
        index = self.mode.findData(str(base.get("sizing_mode") or "risk_pct"))
        self.mode.setCurrentIndex(max(0, index))
        form.add("仓位模式", self.mode, "只覆盖这条腿；没加本字段时继承风控页仓位计算")

        self.risk_pct = _double(base.get("risk_per_trade_pct"), 0.5)
        form.add("单笔风险%", self.risk_pct, "止损越远开得越少")
        self.margin_pct = _double(base.get("margin_usage_pct"), 80.0)
        form.add("保证金占用%", self.margin_pct, "本腿最多占用这么多权益作保证金")
        self.min_volume = _int(base.get("min_volume"), 1, low=0, high=9999)
        form.add("最小手数", self.min_volume)
        self.fixed_volume = _int(base.get("fixed_volume"), 1, low=0, high=9999)
        form.add("固定手数", self.fixed_volume, "仓位模式=固定手数时用")
        self.ignore_margin = QCheckBox("不设保证金上限")
        self.ignore_margin.setChecked(bool(base.get("ignore_margin_cap")))
        form.add("保证金上限", self.ignore_margin, "只对本腿生效；一般不要开")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(form)
        note = QLabel(
            "本字段一旦添加，风控页的仓位模式、单笔风险%、保证金占用% 对这条腿不再生效；"
            "日亏/间隔/次数仍用风控页 Layer1。"
        )
        note.setObjectName("CardNote")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch(1)
        for widget in (
            self.mode,
            self.risk_pct,
            self.margin_pct,
            self.min_volume,
            self.fixed_volume,
            self.ignore_margin,
        ):
            self._connect(widget)

    def _connect(self, widget: QWidget) -> None:
        if isinstance(widget, QComboBox):
            widget.currentIndexChanged.connect(self.changed)
        elif isinstance(widget, (QSpinBox, QDoubleSpinBox)):
            widget.valueChanged.connect(self.changed)
        elif isinstance(widget, QCheckBox):
            widget.toggled.connect(self.changed)

    def collect(self) -> dict[str, Any]:
        mode = str(self.mode.currentData())
        out = {
            "sizing_mode": mode,
            "risk_per_trade_pct": float(self.risk_pct.value()),
            "margin_usage_pct": float(self.margin_pct.value()),
            "min_volume": int(self.min_volume.value()),
        }
        if self.ignore_margin.isChecked():
            out["ignore_margin_cap"] = True
        if mode == "fixed":
            out["fixed_volume"] = int(self.fixed_volume.value())
        return out


class StopEditor(_Editor):
    """这条腿的策略外止损：止损周期 + 触发方式 + 通用止损。"""

    def __init__(
        self,
        value: dict[str, Any],
        defaults: dict[str, Any],
        *,
        signal_timeframe: str,
        trail_timeframe: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        base = copy.deepcopy(defaults)
        base.update(value or {})
        generic = base.get("generic_stop") if isinstance(base.get("generic_stop"), dict) else {}
        self._signal_tf = str(signal_timeframe or "15")
        self._auto_trail = not str(trail_timeframe or "").strip() or str(trail_timeframe) == self._signal_tf

        form = FormGrid()
        self.trail = _period_combo(str(trail_timeframe or self._signal_tf))
        form.add("止损周期", self.trail, "策略自身止损和策略外止损都用这一档")
        self.stop_mode = QComboBox()
        for code, label in STOP_MODE_LABELS.items():
            self.stop_mode.addItem(label, code)
        index = self.stop_mode.findData(str(base.get("stop_mode") or "close"))
        self.stop_mode.setCurrentIndex(max(0, index))
        form.add("止损触发方式", self.stop_mode, "触及=碰线就走；收盘=收线确认")

        self.kind = QComboBox()
        for code, label in GENERIC_STOP_LABELS.items():
            self.kind.addItem(label, code)
        index = self.kind.findData(str(generic.get("kind") or "off"))
        self.kind.setCurrentIndex(max(0, index))
        form.add("策略外止损", self.kind, "独立于策略自身止损，谁先触发就平；关闭=不加")

        self.lookback = _int(generic.get("lookback"), 20, low=1, high=500)
        form.add("回看根数", self.lookback, "前高低点 / Chandelier 用；出厂 20")
        self.atr_period = _int(generic.get("atr_period"), 14, low=1, high=500)
        form.add("ATR根数", self.atr_period, "Chandelier 用；出厂 14")
        self.atr_mult = _double(generic.get("atr_mult"), 3.0, decimals=2)
        form.add("ATR倍数", self.atr_mult, "Chandelier 用，默认 3.0")
        self.sar_start = _double(generic.get("sar_af_start"), 0.02)
        form.add("SAR初始加速", self.sar_start, "SAR 用，默认 0.02")
        self.sar_step = _double(generic.get("sar_af_step"), 0.02)
        form.add("SAR加速步长", self.sar_step, "SAR 用，默认 0.02")
        self.sar_max = _double(generic.get("sar_af_max"), 0.2)
        form.add("SAR加速上限", self.sar_max, "SAR 用，默认 0.2")
        self.be_mult = _double(generic.get("be_atr_mult"), 1.0, decimals=2)
        form.add("浮盈触发倍数", self.be_mult, "盈利1ATR后保本用，单位 ATR；出厂 1")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(form)
        note = QLabel(
            "本字段只覆盖这条腿：止损周期、触发方式和策略外止损都优先于全局。\n"
            "策略自己的止损仍按策略参数执行，两者谁先触发就平。"
        )
        note.setObjectName("CardNote")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch(1)
        for widget in (
            self.trail,
            self.stop_mode,
            self.kind,
            self.lookback,
            self.atr_period,
            self.atr_mult,
            self.sar_start,
            self.sar_step,
            self.sar_max,
            self.be_mult,
        ):
            self._connect(widget)

    def _connect(self, widget: QWidget) -> None:
        if isinstance(widget, QComboBox):
            widget.currentIndexChanged.connect(self.changed)
        elif isinstance(widget, (QSpinBox, QDoubleSpinBox)):
            widget.valueChanged.connect(self.changed)

    def set_signal_timeframe(self, timeframe: str) -> None:
        """信号周期改了：止损周期若原本跟着它，就一起改；用户单独设过的不动。"""
        new_tf = str(timeframe or "")
        if not new_tf:
            return
        current = _read_period(self.trail)
        if self._auto_trail or current == self._signal_tf:
            label = _period_combo(new_tf).currentText()
            self.trail.setCurrentText(label)
            self._auto_trail = True
        self._signal_tf = new_tf

    def collect(self) -> dict[str, Any]:
        return {
            "trail_timeframe": _read_period(self.trail),
            "stop_mode": str(self.stop_mode.currentData()),
            "generic_stop": {
                "kind": str(self.kind.currentData()),
                "lookback": int(self.lookback.value()),
                "atr_period": int(self.atr_period.value()),
                "atr_mult": float(self.atr_mult.value()),
                "sar_af_start": float(self.sar_start.value()),
                "sar_af_step": float(self.sar_step.value()),
                "sar_af_max": float(self.sar_max.value()),
                "be_atr_mult": float(self.be_mult.value()),
            },
        }


class FlattenEditor(_Editor):
    """这条腿的清仓：留空按品种表；不勾到点平仓就隔夜持有。"""

    def __init__(self, value: dict[str, Any], defaults: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        base = copy.deepcopy(defaults)
        base.update(value or {})
        times = value.get("flatten_times")
        text = ", ".join(str(x) for x in times) if isinstance(times, (list, tuple)) else str(times or "")
        form = FormGrid()
        self.times = QLineEdit(text)
        self.times.setPlaceholderText("如 14:55, 22:55；留空=按品种表")
        form.add("清仓时刻", self.times, "只改这条腿，不改 Excel；留空用品种表，表里也没有才用全局兜底")
        self.at_close = QCheckBox("到点平仓")
        self.at_close.setChecked(bool(base.get("flatten_at_close")))
        form.add("收盘清仓", self.at_close, "不勾=隔夜持有，只靠止损和策略信号离场")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(form)
        note = QLabel("不勾「到点平仓」时，这条腿可以持过收盘；勾上才按上面的时刻强平。")
        note.setObjectName("CardNote")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch(1)
        self.times.textEdited.connect(self.changed)
        self.at_close.toggled.connect(self.changed)
        self.at_close.toggled.connect(self._sync_times_enabled)
        self._sync_times_enabled()

    @wrap_slot
    def _sync_times_enabled(self, *_args: object) -> None:
        """隔夜持有时时刻用不上，灰掉避免误以为还会平仓。"""
        self.times.setEnabled(self.at_close.isChecked())

    def collect(self) -> dict[str, Any]:
        from src.qt_ui.models.config_model import text_to_clocks

        return {
            "flatten_times": text_to_clocks(self.times.text()),
            "flatten_at_close": bool(self.at_close.isChecked()),
        }


class LegRow(QFrame):
    """列表里的一条策略腿：固定三字段 + 可添加字段 + 操作。"""

    changed = Signal()

    def __init__(self, page: "StrategyLegsPage", leg: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.page = page
        self.setObjectName("Card")
        self.params: dict[str, Any] = copy.deepcopy(leg.get("params") or {})
        self.modules: dict[str, _Editor] = {}
        self._engine_choices = _engine_choices()
        timeframe = str(leg.get("timeframe") or "15")
        self._trail = str(leg.get("trail_timeframe") or timeframe)
        self._trail_follows = self._trail == timeframe

        row = QHBoxLayout(self)
        row.setContentsMargins(10, 8, 10, 8)
        row.setSpacing(6)

        cfg = getattr(getattr(self.page, "context", None), "cfg", None)
        # 行首「启用」：勾选才进常驻扫行情/开仓/止损；不勾仍可历史回测。
        # 外包一层固定宽容器并居中，才能和表头「启用」竖着对齐。
        self.enabled = QCheckBox()
        self.enabled.setChecked(leg_is_enabled(leg))
        self.enabled.setToolTip(
            "勾选：启动常驻后拉取行情、算开仓信号、监控止损。\n"
            "不勾：不进实盘交易；历史回测、交叉测试仍可用这条腿的参数。"
        )
        self.enabled.toggled.connect(self._on_changed)
        enable_host = QWidget()
        enable_host.setFixedWidth(_COL_ENABLE)
        enable_lay = QHBoxLayout(enable_host)
        enable_lay.setContentsMargins(0, 0, 0, 0)
        enable_lay.setSpacing(0)
        enable_lay.addWidget(self.enabled, 0, Qt.AlignCenter)
        row.addWidget(enable_host)

        self.symbol = _symbol_combo(
            str(leg.get("symbol") or ""),
            cfg,
            extra=[item.symbol_text() for item in getattr(self.page, "rows", [])],
            width=_COL_SYMBOL,
        )
        # 可编辑下拉在窄宽度时，左侧大写字母容易被边框裁掉；给输入框多留一点左边距。
        symbol_line = self.symbol.lineEdit()
        if symbol_line is not None:
            symbol_line.setTextMargins(6, 0, 2, 0)
        row.addWidget(self.symbol)

        self.engine = QComboBox()
        self.engine.setFixedWidth(_COL_ENGINE)
        for label, code in self._engine_choices:
            self.engine.addItem(label, code)
        engine = str(leg.get("engine") or (self._engine_choices[0][1] if self._engine_choices else "daily_body"))
        index = self.engine.findData(engine)
        if index < 0:
            self.engine.addItem(engine, engine)
            index = self.engine.count() - 1
        self.engine.setCurrentIndex(index)
        row.addWidget(self.engine)

        self.param_btn = QPushButton("策略参数")
        self.param_btn.setObjectName("Primary")
        self.param_btn.setFixedWidth(_COL_PARAM)
        self.param_btn.setToolTip("选中后右侧显示这条腿的策略参数")
        self.param_btn.clicked.connect(lambda: self.page.select(self, "params"))
        row.addWidget(self.param_btn)

        self.timeframe = _period_combo(str(leg.get("timeframe") or "15"))
        self.timeframe.setFixedWidth(_COL_PERIOD)
        row.addWidget(self.timeframe)

        self.risk_btn = QPushButton()
        self.risk_btn.setObjectName("Ghost")
        self.risk_btn.setFixedWidth(_COL_RISK)
        self.risk_btn.clicked.connect(lambda: self._on_field_clicked("risk"))
        row.addWidget(self.risk_btn)

        self.stop_btn = QPushButton()
        self.stop_btn.setObjectName("Ghost")
        self.stop_btn.setFixedWidth(_COL_STOP)
        self.stop_btn.clicked.connect(lambda: self._on_field_clicked("stop"))
        row.addWidget(self.stop_btn)

        self.flatten_btn = QPushButton()
        self.flatten_btn.setObjectName("Ghost")
        self.flatten_btn.setFixedWidth(_COL_FLATTEN)
        self.flatten_btn.clicked.connect(lambda: self._on_field_clicked("flatten"))
        row.addWidget(self.flatten_btn)

        self.remove_btn = QPushButton("移除")
        self.remove_btn.setObjectName("Ghost")
        self.remove_btn.setToolTip("删除这条策略腿")
        self.remove_btn.setFixedWidth(_COL_OPS)
        self.remove_btn.clicked.connect(lambda: self.page.remove_row(self))
        row.addWidget(self.remove_btn)

        self.symbol.currentTextChanged.connect(self._on_changed)
        self.engine.currentIndexChanged.connect(self._on_engine_changed)
        self.timeframe.currentTextChanged.connect(self._on_timeframe_changed)

        trail = str(leg.get("trail_timeframe") or leg.get("timeframe") or "15")
        for key, value in (leg.get("modules") or {}).items():
            if key in _FIELD_LABELS and isinstance(value, dict):
                editor = self.page.create_editor(self, key, value, trail_timeframe=trail)
                self.modules[key] = editor
        self._refresh_buttons()

    # ---------- 字段读写 ----------
    def engine_code(self) -> str:
        data = self.engine.currentData()
        return str(data) if data is not None else self.engine.currentText()

    def symbol_text(self) -> str:
        return self.symbol.currentText().strip()

    def timeframe_text(self) -> str:
        return _read_period(self.timeframe)

    def _on_changed(self, *_args: object) -> None:
        self.changed.emit()
        self.page.mark_dirty()

    def _on_engine_changed(self, *_args: object) -> None:
        self._on_changed()
        self.page.on_row_engine_changed(self)

    def _on_timeframe_changed(self, _text: str) -> None:
        self._on_changed()
        timeout = self.timeframe_text()
        if self._trail_follows:
            self._trail = timeout
        editor = self.modules.get("stop")
        if isinstance(editor, StopEditor):
            editor.set_signal_timeframe(timeout)
        self._refresh_buttons()

    def _on_field_clicked(self, key: str) -> None:
        if key not in self.modules:
            self.add_field(key)
        self.page.select(self, key)

    def _refresh_buttons(self) -> None:
        """未添加的字段显示「＋ xxx」，添加后直接显示这条腿自己的取值。"""
        # 空状态短名要和表头一致：「仓位覆盖」不是组合风控页的日亏/间隔。
        empty = {"risk": "＋ 仓位", "stop": "＋ 止损", "flatten": "＋ 清仓"}
        tips = {
            "risk": "点一下添加这条腿的仓位覆盖（手数算法）；已添加时显示当前取值",
            "stop": "点一下添加这条腿的策略外止损；已添加时显示止损周期",
            "flatten": "点一下添加这条腿的清仓时刻；已添加时显示当前取值",
        }
        for key, button in (
            ("risk", self.risk_btn),
            ("stop", self.stop_btn),
            ("flatten", self.flatten_btn),
        ):
            if key not in self.modules:
                button.setText(empty[key])
                button.setToolTip(tips[key])
                continue
            summary = self._summary(key)
            button.setText(summary)
            button.setToolTip(f"{tips[key]}\n当前：{summary}")

    def _summary(self, key: str) -> str:
        editor = self.modules.get(key)
        if editor is None:
            return ""
        data = editor.collect()
        if key == "risk":
            if str(data.get("sizing_mode")) == "fixed":
                return f"固定{int(data.get('fixed_volume') or 1)}手"
            pct = float(data.get("risk_per_trade_pct") or 0.0)
            return f"风险{pct:g}%"
        if key == "stop":
            return period_label(str(data.get("trail_timeframe") or self.timeframe_text()))
        if not data.get("flatten_at_close"):
            return "隔夜"
        times = [str(x) for x in (data.get("flatten_times") or [])]
        if not times:
            # 本腿没填时刻时，直接把真正会生效的钟点显示出来（品种表优先于全局兜底）。
            from src.utils.session_clock import flatten_times_for_symbol

            try:
                times = list(
                    flatten_times_for_symbol(
                        self.page.context.cfg, self.symbol.currentText().strip()
                    )
                )
            except Exception:  # noqa: BLE001 - 界面显示失败不影响保存
                times = []
        return "、".join(times) if times else "按品种表"

    def refresh_field_summaries(self) -> None:
        self._refresh_buttons()

    def add_field(self, key: str) -> _Editor:
        if key in self.modules:
            return self.modules[key]
        editor = self.page.create_editor(
            self,
            key,
            {},
            trail_timeframe=self._trail or self.timeframe_text(),
        )
        self.modules[key] = editor
        self._refresh_buttons()
        self.page.mark_dirty()
        return editor

    def remove_field(self, key: str) -> None:
        editor = self.modules.pop(key, None)
        if editor is not None:
            if key == "stop" and isinstance(editor, StopEditor):
                # 止损字段没了就不该再留单独止损周期，回到跟信号周期同档。
                self._trail = self.timeframe_text()
                self._trail_follows = True
            self.page.drop_editor(editor)
        self._refresh_buttons()
        self.page.mark_dirty()

    def module_values(self) -> dict[str, Any]:
        return {key: editor.collect() for key, editor in self.modules.items()}

    def collect(self) -> dict[str, Any]:
        timeframe = self.timeframe_text()
        modules: dict[str, Any] = {}
        trail = self._trail or timeframe
        for key, editor in self.modules.items():
            data = editor.collect()
            if key == "stop":
                trail = str(data.pop("trail_timeframe", timeframe) or timeframe)
            modules[key] = data
        return {
            "symbol": self.symbol_text(),
            "engine": self.engine_code(),
            "timeframe": timeframe,
            "trail_timeframe": trail,
            "enabled": bool(self.enabled.isChecked()),
            "params": copy.deepcopy(self.params),
            "params_version": LEG_PARAMS_VERSION,
            "modules": modules,
        }

    def set_selected(self, section: str | None) -> None:
        self.setProperty("selected", "true" if section else "false")
        self.style().unpolish(self)
        self.style().polish(self)


class StrategyLegsPage(QWidget):
    """策略腿独立页：列表 + 跟随选中项切换的右侧编辑区。"""

    def __init__(self, context: AppContext, window: QWidget | None = None) -> None:
        super().__init__()
        self.context = context
        self.window = window
        self.rows: list[LegRow] = []
        self.active_row: LegRow | None = None
        self.active_section: str | None = None
        self._dirty = False
        self._loading = False
        self._splitter_dirty = False
        self._applying_sizes = False
        self._build_ui()
        self.reload()

    # ---------- 界面 ----------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        bar = QHBoxLayout()
        self.status = QLabel("1 条腿=单品种，2 条及以上自动多品种；改完点保存，切页也会自动保存")
        self.status.setObjectName("CardNote")
        self.status = QLabel(
            "行首勾选=实盘启用；1 条启用腿=单品种，2 条及以上自动多品种；改完点保存，切页也会自动保存"
        )
        self.status.setObjectName("CardNote")
        bar.addWidget(self.status, 1)
        reload_btn = QPushButton("重新载入")
        reload_btn.setObjectName("Ghost")
        reload_btn.clicked.connect(self.reload)
        bar.addWidget(reload_btn)
        save_btn = QPushButton("保存当前页配置")
        save_btn.setObjectName("Primary")
        save_btn.clicked.connect(lambda: self.save())
        bar.addWidget(save_btn)
        root.addLayout(bar)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        self.splitter = splitter

        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.NoFrame)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 8, 0)
        left_layout.setSpacing(8)

        head = QWidget()
        head_row = QHBoxLayout(head)
        # 与 LegRow 同一套左右边距和列间距，表头才能和下面的勾选/输入框竖着对齐。
        head_row.setContentsMargins(10, 0, 10, 4)
        head_row.setSpacing(6)
        for text, width in _HEADER_COLS:
            label = QLabel(text)
            label.setObjectName("CardNote")
            label.setFixedWidth(width)
            label.setAlignment(Qt.AlignCenter)
            head_row.addWidget(label)
        left_layout.addWidget(head)

        self.rows_host = QWidget()
        self.rows_layout = QVBoxLayout(self.rows_host)
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(6)
        left_layout.addWidget(self.rows_host)

        add_row = QHBoxLayout()
        add_leg = QPushButton("＋ 添加一条腿")
        add_leg.setObjectName("Ghost")
        add_leg.clicked.connect(self.add_leg)
        add_row.addWidget(add_leg)
        add_row.addStretch(1)
        left_layout.addLayout(add_row)
        note = QLabel(
            "一条腿最少要填合约、策略、周期。行首「启用」勾上才进常驻实盘；不勾只做历史回测等研究。\n"
            "「仓位覆盖」只改本腿怎么算手数（不是风控页的日亏/间隔）；点「＋ 仓位 / ＋ 止损 / ＋ 清仓」添加，再点回到右侧编辑。「操作」删除整条腿。\n"
            "同一合约只能有一条腿；腿里的合约保存时会写进「品种与合约.xlsx」的启用列。"
        )
        note.setObjectName("CardNote")
        note.setWordWrap(True)
        left_layout.addWidget(note)
        left_layout.addStretch(1)
        left_scroll.setWidget(left)

        # 标题和说明固定在滚动区外：参数面板往下翻时也能看到当前编辑的是哪条腿，
        # 避免选错行改了别的腿却以为改动没生效。
        right_host = QWidget()
        right_host.setMinimumWidth(420)
        right_host_layout = QVBoxLayout(right_host)
        right_host_layout.setContentsMargins(8, 0, 0, 0)
        right_host_layout.setSpacing(8)

        title_row = QHBoxLayout()
        self.panel_title = QLabel("策略腿")
        self.panel_title.setObjectName("CardTitle")
        title_row.addWidget(self.panel_title)
        title_row.addStretch(1)
        self.remove_field_btn = QPushButton("移除此字段")
        self.remove_field_btn.setObjectName("Danger")
        self.remove_field_btn.clicked.connect(self.remove_active_field)
        self.remove_field_btn.hide()
        title_row.addWidget(self.remove_field_btn)
        right_host_layout.addLayout(title_row)

        self.panel_note = QLabel("先在左侧选中一条策略腿")
        self.panel_note.setObjectName("CardNote")
        self.panel_note.setWordWrap(True)
        right_host_layout.addWidget(self.panel_note)

        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QFrame.NoFrame)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(8)

        self.stack = QStackedWidget()
        self.param_form = ParamForm()
        self.param_form.changed.connect(self.mark_dirty)
        self.placeholder = QLabel("选中一条策略腿后，这里显示它的策略参数或独立字段。")
        self.placeholder.setObjectName("CardNote")
        self.placeholder.setWordWrap(True)
        self.stack.addWidget(self.placeholder)
        self.stack.addWidget(self.param_form)
        right_layout.addWidget(self.stack, 1)
        right_scroll.setWidget(right)
        right_host_layout.addWidget(right_scroll, 1)

        splitter.addWidget(left_scroll)
        splitter.addWidget(right_host)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.splitterMoved.connect(self._on_splitter_moved)
        self._apply_splitter_sizes()
        root.addWidget(splitter, 1)

    def _apply_splitter_sizes(self) -> None:
        raw = (self.context.cfg.get("ui") or {}).get("legs_splitter")
        sizes: list[int] | None = None
        if isinstance(raw, (list, tuple)) and len(raw) == 2:
            try:
                sizes = [max(1, int(raw[0])), max(1, int(raw[1]))]
            except (TypeError, ValueError):
                sizes = None
        self._applying_sizes = True
        try:
            self.splitter.setSizes(sizes or [820, 460])
        finally:
            self._applying_sizes = False

    @wrap_slot
    def _on_splitter_moved(self, *_args: object) -> None:
        if not self._applying_sizes:
            self._splitter_dirty = True

    # ---------- 编辑器 ----------
    def module_defaults(self) -> dict[str, Any]:
        cfg = self.context.cfg
        risk = cfg.get("risk") or {}
        trade = cfg.get("trade") or {}
        strategy = cfg.get("strategy") or {}
        generic = strategy.get("generic_stop") if isinstance(strategy.get("generic_stop"), dict) else {}
        return {
            "sizing_mode": risk.get("sizing_mode", "risk_pct"),
            "risk_per_trade_pct": risk.get("risk_per_trade_pct", 0.5),
            "margin_usage_pct": risk.get("margin_usage_pct", 80),
            "min_volume": risk.get("min_volume", 1),
            "fixed_volume": trade.get("volume", 1),
            "stop_mode": strategy.get("stop_mode", "close"),
            "generic_stop": dict(generic),
            "flatten_at_close": bool(strategy.get("flatten_at_close")),
        }

    def create_editor(
        self,
        row: LegRow,
        key: str,
        value: dict[str, Any],
        *,
        trail_timeframe: str,
    ) -> _Editor:
        defaults = self.module_defaults()
        if key == "risk":
            editor: _Editor = RiskEditor(value, defaults)
        elif key == "stop":
            editor = StopEditor(
                value,
                defaults,
                signal_timeframe=row.timeframe_text(),
                trail_timeframe=trail_timeframe,
            )
        elif key == "flatten":
            editor = FlattenEditor(value, defaults)
        else:
            raise ValueError(f"未知策略腿字段: {key}")
        editor.changed.connect(self.mark_dirty)
        editor.changed.connect(row.refresh_field_summaries)
        self.stack.addWidget(editor)
        return editor

    def drop_editor(self, editor: _Editor) -> None:
        self.stack.removeWidget(editor)
        editor.setParent(None)
        editor.deleteLater()

    # ---------- 交互 ----------
    def select(self, row: LegRow | None, section: str = "params") -> None:
        if row is None:
            self._flush()
            self.active_row = None
            self.active_section = None
            for item in self.rows:
                item.set_selected(None)
            self.stack.setCurrentWidget(self.placeholder)
            self.panel_title.setText("策略腿")
            self.panel_note.setText("先在左侧选中一条策略腿")
            self.remove_field_btn.hide()
            return
        if row is self.active_row and section == self.active_section:
            return
        self._flush()
        self.active_row = row
        self.active_section = section
        for item in self.rows:
            item.set_selected(section if item is row else None)
        if section in _FIELD_LABELS:
            if section not in row.modules:
                row.add_field(section)
            editor = row.modules[section]
            self.stack.setCurrentWidget(editor)
            symbol = row.symbol_text() or "未填合约"
            self.panel_title.setText(f"{_FIELD_TITLES[section]} · {symbol}")
            self.remove_field_btn.show()
            notes = {
                "risk": "只改本腿怎么算手数（仓位模式/单笔风险%/固定手数）；日亏、开仓间隔、每天次数仍在「交易→风控管理」页，对每条腿都生效。",
                "stop": "策略外止损叠加在策略自身止损之外；止损周期、触发方式和通用止损只覆盖本腿。",
                "flatten": "只覆盖这条腿；留空时按「品种与合约.xlsx」的清仓时刻。",
            }
            self.panel_note.setText(notes.get(section, ""))
            return
        self.param_form.load(row.engine_code(), row.params)
        self.stack.setCurrentWidget(self.param_form)
        self.panel_title.setText(f"策略参数 · {row.symbol_text() or '未填合约'}")
        self.panel_note.setText("只写入这条腿；切走前会自动暂存。")
        self.remove_field_btn.hide()

    def on_row_engine_changed(self, row: LegRow) -> None:
        if row is self.active_row and self.active_section == "params":
            self._flush()
            self.param_form.load(row.engine_code(), row.params)

    def _flush(self) -> None:
        if self.active_row is None or self.active_section != "params":
            return
        section = self.param_form.section
        if section:
            self.active_row.params[section] = self.param_form.values()

    @wrap_slot
    def add_leg(self) -> None:
        self._flush()
        strategy = self.context.cfg.get("strategy") or {}
        engine = (
            self.active_row.engine_code()
            if self.active_row is not None
            else str(strategy.get("engine") or "daily_body")
        )
        timeframe = (
            self.active_row.timeframe_text()
            if self.active_row is not None
            else str(strategy.get("timeframe") or "15")
        )
        leg = {
            "symbol": "",
            "engine": engine or "daily_body",
            "timeframe": timeframe or "15",
            "trail_timeframe": timeframe or "15",
            "enabled": True,
            "params": snapshot_leg_params(strategy),
            "params_version": LEG_PARAMS_VERSION,
            "modules": {},
        }
        row = self._append_row(leg)
        self.select(row, "params")
        self.mark_dirty()

    def remove_row(self, row: LegRow) -> None:
        self._flush()
        index = self.rows.index(row)
        self.rows.remove(row)
        for editor in list(row.modules.values()):
            self.drop_editor(editor)
        row.setParent(None)
        row.deleteLater()
        self.mark_dirty()
        if not self.rows:
            self.active_row = None
            self.active_section = None
            self.select(None)
            return
        if row is self.active_row:
            self.active_row = None
            self.select(self.rows[min(index, len(self.rows) - 1)], "params")

    @wrap_slot
    def remove_active_field(self) -> None:
        row = self.active_row
        section = self.active_section
        if row is None or section not in _FIELD_LABELS:
            return
        label = _FIELD_LABELS[section]
        if not confirm(self, "移除此字段", f"确定把 {row.symbol_text() or '这条腿'} 的「{label}」移除？"):
            return
        self.active_section = None
        row.remove_field(section)
        self.select(row, "params")

    # ---------- 数据 ----------
    def _selection_key(self) -> tuple[str, str, int]:
        """记下当前编辑的是哪条腿：优先合约，其次行号，方便保存后重建仍停在原处。"""
        row = self.active_row
        section = str(self.active_section or "params")
        if row is None:
            return "", section, -1
        try:
            index = self.rows.index(row)
        except ValueError:
            index = -1
        return row.symbol_text(), section, index

    def _restore_selection(self, key: tuple[str, str, int]) -> None:
        """按保存前记下的合约/行号恢复选中；找不到再退回第一条。"""
        if not self.rows:
            self.select(None)
            return
        symbol, section, index = key
        target: LegRow | None = None
        if symbol:
            for row in self.rows:
                if row.symbol_text() == symbol:
                    target = row
                    break
        if target is None and 0 <= index < len(self.rows):
            target = self.rows[index]
        if target is None:
            target = self.rows[0]
        want = section if section in (*_FIELD_LABELS, "params") else "params"
        if want in _FIELD_LABELS and want not in target.modules:
            want = "params"
        self.select(target, want)

    @wrap_slot
    def reload(self) -> None:
        keep = self._selection_key()
        self.context.reload()
        self._dirty = False
        self._splitter_dirty = False
        self.status.setText(
            "行首勾选=实盘启用；1 条启用腿=单品种，2 条及以上自动多品种；改完点保存，切页也会自动保存"
        )
        self.status.setStyleSheet("")
        self._clear_rows()
        legs = parse_legs(self.context.cfg)
        for leg in legs:
            self._append_row(leg)
        self._restore_selection(keep)
        self._apply_splitter_sizes()

    def _clear_rows(self) -> None:
        self.active_row = None
        self.active_section = None
        for row in self.rows:
            for editor in list(row.modules.values()):
                self.drop_editor(editor)
            row.setParent(None)
            row.deleteLater()
        self.rows.clear()

    def _append_row(self, leg: dict[str, Any]) -> LegRow:
        row = LegRow(self, leg, self.rows_host)
        row.changed.connect(self.mark_dirty)
        self.rows_layout.addWidget(row)
        self.rows.append(row)
        return row

    def mark_dirty(self) -> None:
        if self._loading or self._dirty:
            return
        self._dirty = True
        self.status.setText("有未保存修改：点「保存当前页配置」写回；切到其他页会自动保存")
        self.status.setStyleSheet("color: #FF9F0A;")

    # ---------- 保存 ----------
    @wrap_slot
    def save(self, *, auto: bool = False) -> None:
        self._flush()
        legs = [row.collect() for row in self.rows]
        problem = validate_legs(legs)
        if problem:
            self.status.setText(f"未保存：{problem}")
            self.status.setStyleSheet("color: #FF453A;")
            return
        try:
            cfg = copy.deepcopy(self.context.cfg)
            strategy = cfg.setdefault("strategy", {})
            if not isinstance(strategy, dict):
                strategy = {}
                cfg["strategy"] = strategy
            strategy["legs"] = [
                {**copy.deepcopy(leg), "modules": prune_leg_modules(leg.get("modules"))}
                for leg in legs
            ]
            derive_from_legs(cfg)
            normalize_strategy_legs(cfg)
            sizes = [int(x) for x in self.splitter.sizes()]
            if len(sizes) == 2 and all(x > 0 for x in sizes):
                cfg.setdefault("ui", {})["legs_splitter"] = sizes
            self.context.save(cfg)
        except Exception as exc:  # noqa: BLE001
            self.status.setText(f"保存失败：{exc}")
            self.status.setStyleSheet("color: #FF453A;")
            return
        self._dirty = False
        self._splitter_dirty = False
        if auto:
            self.status.setText("离开页面已自动保存到 config/config.yaml")
            self.status.setStyleSheet("color: #30D158;")
            return
        # 手动保存会 reload 重建列表：先记下当前腿，reload 后再选回来，避免跳到第一条。
        keep = self._selection_key()
        suffix = "；常驻运行中，停止后重新启动才会用新策略腿" if self.context.running else ""
        self.reload()
        self._restore_selection(keep)
        self.status.setText(f"已保存到 config/config.yaml{suffix}")
        self.status.setStyleSheet("color: #30D158;")

    def save_if_dirty(self) -> None:
        """切走页面时：有未保存改动才写回，避免空保存。"""
        if self._dirty or self._splitter_dirty:
            self.save(auto=True)

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        self.save_if_dirty()
        super().hideEvent(event)

    def on_show(self) -> None:
        if not self._dirty:
            self.reload()
        elif not self._splitter_dirty:
            self._apply_splitter_sizes()


__all__ = ["StrategyLegsPage", "LegRow", "RiskEditor", "StopEditor", "FlattenEditor"]
