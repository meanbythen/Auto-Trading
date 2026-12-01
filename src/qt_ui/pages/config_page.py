"""交易配置页：组合级设置 + 策略腿模块化卡片 + 右侧策略参数面板。"""

from __future__ import annotations

import copy
import shutil
from datetime import datetime
from typing import Any

import yaml

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.models.catalog import engine_choices as _engine_choices
from src.qt_ui.models.catalog import period_combo as _period_combo
from src.qt_ui.models.catalog import read_period as _read_period
from src.qt_ui.models.config_model import (
    STOP_MODE_LABELS,
    build_cfg,
    read_combo,
    validate_legs,
)
from src.qt_ui.models.param_form import ParamForm
from src.qt_ui.widgets.card import Card, CollapsibleCard, FormGrid
from src.qt_ui.widgets.dialogs import confirm, error
from src.strategy.generic_stop import GENERIC_STOP_LABELS
from src.strategy.leg_config import LEG_MODULE_NAMES, LEG_PARAMS_VERSION, parse_legs, snapshot_leg_params


_FACTORY_KEEP_TOP = ("account", "data", "runtime", "logging", "storage", "app")
_FACTORY_KEEP_TRADE = ("gui", "executor", "go_live")
_FACTORY_KEEP_CTP = (
    "ctp_profiles",
    "ctp_profile",
    "account_kind",
    "user_id",
    "account_id",
    "app_id",
    "auth_code_env",
    "flow_dir",
)
_FACTORY_KEEP_RISK = ("capital", "contracts", "universe_table", "margin_table")


def factory_config(current: dict[str, Any], example: dict[str, Any]) -> dict[str, Any]:
    """用出厂配置覆盖可编辑设置，保留账户/连接/路径/本金等运行必需项。"""
    merged = copy.deepcopy(example)
    for key in _FACTORY_KEEP_TOP:
        if key in current:
            merged[key] = copy.deepcopy(current[key])

    trade = merged.setdefault("trade", {})
    old_trade = current.get("trade") or {}
    for key in _FACTORY_KEEP_TRADE:
        if key in old_trade:
            trade[key] = copy.deepcopy(old_trade[key])
    old_ctp = old_trade.get("ctp") or {}
    ctp = trade.setdefault("ctp", {})
    for key in _FACTORY_KEEP_CTP:
        if key in old_ctp:
            ctp[key] = copy.deepcopy(old_ctp[key])

    risk = merged.setdefault("risk", {})
    old_risk = current.get("risk") or {}
    for key in _FACTORY_KEEP_RISK:
        if key in old_risk:
            risk[key] = copy.deepcopy(old_risk[key])
    return merged


class BaseModule(QFrame):
    removed = Signal(str)
    changed = Signal()

    title = "模块"

    def __init__(self, key: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.key = key
        self.setObjectName("ModuleCard")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 8, 10, 8)
        outer.setSpacing(6)
        header = QHBoxLayout()
        header.setSpacing(8)
        title = QLabel(self.title)
        title.setStyleSheet("color: #EEF4F9; font-weight: 600;")
        header.addWidget(title)
        header.addStretch(1)
        remove = QPushButton("移除")
        remove.setObjectName("Ghost")
        remove.clicked.connect(lambda: self.removed.emit(self.key))
        header.addWidget(remove)
        outer.addLayout(header)
        self.body = QVBoxLayout()
        self.body.setSpacing(4)
        outer.addLayout(self.body)

    def _connect_changed(self, widget: QWidget) -> None:
        """子控件一改就叫醒页面，保存提示才能跟上。"""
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

    def collect(self) -> dict[str, Any]:
        raise NotImplementedError


class RiskModule(BaseModule):
    title = "风控（这条腿单独覆盖）"

    MODES = [("按风险比例", "risk_pct"), ("固定手数", "fixed")]

    def __init__(self, value: dict[str, Any], defaults: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__("risk", parent)
        base = copy.deepcopy(defaults)
        base.update(value or {})
        form = FormGrid()
        self.mode = QComboBox()
        for label, code in self.MODES:
            self.mode.addItem(label, code)
        index = self.mode.findData(str(base.get("sizing_mode") or "risk_pct"))
        self.mode.setCurrentIndex(max(0, index))
        form.add("仓位模式", self.mode)

        self.risk_pct = self._double(base.get("risk_per_trade_pct"), 0.5)
        form.add("单笔风险%", self.risk_pct)
        self.margin_pct = self._double(base.get("margin_usage_pct"), 80.0)
        form.add("保证金占用%", self.margin_pct)
        self.min_volume = QSpinBox()
        self.min_volume.setRange(0, 9999)
        self.min_volume.setValue(int(base.get("min_volume") or 1))
        form.add("最小手数", self.min_volume)
        self.fixed_volume = QSpinBox()
        self.fixed_volume.setRange(0, 9999)
        self.fixed_volume.setValue(int(base.get("fixed_volume") or 1))
        form.add("固定手数", self.fixed_volume)
        self.body.addWidget(form)
        for widget in (
            self.mode,
            self.risk_pct,
            self.margin_pct,
            self.min_volume,
            self.fixed_volume,
        ):
            self._connect_changed(widget)

    @staticmethod
    def _double(value: Any, default: float) -> QDoubleSpinBox:
        box = QDoubleSpinBox()
        box.setDecimals(4)
        box.setRange(0.0, 100_000.0)
        try:
            box.setValue(float(value))
        except (TypeError, ValueError):
            box.setValue(default)
        return box

    def collect(self) -> dict[str, Any]:
        mode = str(self.mode.currentData())
        out = {
            "sizing_mode": mode,
            "risk_per_trade_pct": float(self.risk_pct.value()),
            "margin_usage_pct": float(self.margin_pct.value()),
            "min_volume": int(self.min_volume.value()),
        }
        if mode == "fixed":
            out["fixed_volume"] = int(self.fixed_volume.value())
        return out


class StopModule(BaseModule):
    title = "止损（这条腿单独覆盖）"

    def __init__(self, value: dict[str, Any], defaults: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__("stop", parent)
        base = copy.deepcopy(defaults)
        base.update(value or {})
        generic = base.get("generic_stop") if isinstance(base.get("generic_stop"), dict) else {}
        form = FormGrid()
        self.stop_mode = QComboBox()
        for code, label in STOP_MODE_LABELS.items():
            self.stop_mode.addItem(label, code)
        index = self.stop_mode.findData(str(base.get("stop_mode") or "close"))
        self.stop_mode.setCurrentIndex(max(0, index))
        form.add("止损触发", self.stop_mode)

        self.kind = QComboBox()
        for code, label in GENERIC_STOP_LABELS.items():
            self.kind.addItem(label, code)
        index = self.kind.findData(str(generic.get("kind") or "off"))
        self.kind.setCurrentIndex(max(0, index))
        form.add("通用止损", self.kind)

        self.lookback = QSpinBox()
        self.lookback.setRange(1, 500)
        self.lookback.setValue(int(generic.get("lookback") or 20))
        form.add("回看根数", self.lookback)
        self.atr_period = QSpinBox()
        self.atr_period.setRange(1, 500)
        self.atr_period.setValue(int(generic.get("atr_period") or 14))
        form.add("ATR根数", self.atr_period)
        self.atr_mult = QDoubleSpinBox()
        self.atr_mult.setDecimals(3)
        self.atr_mult.setRange(0.0, 100.0)
        self.atr_mult.setValue(float(generic.get("atr_mult") or 2.0))
        form.add("ATR倍数", self.atr_mult)
        self.sar_step = QDoubleSpinBox()
        self.sar_step.setDecimals(4)
        self.sar_step.setRange(0.0, 10.0)
        self.sar_step.setValue(float(generic.get("sar_af_step") or 0.02))
        form.add("SAR步长", self.sar_step)
        self.body.addWidget(form)
        for widget in (
            self.stop_mode,
            self.kind,
            self.lookback,
            self.atr_period,
            self.atr_mult,
            self.sar_step,
        ):
            self._connect_changed(widget)

    def collect(self) -> dict[str, Any]:
        return {
            "stop_mode": str(self.stop_mode.currentData()),
            "generic_stop": {
                "kind": str(self.kind.currentData()),
                "lookback": int(self.lookback.value()),
                "atr_period": int(self.atr_period.value()),
                "atr_mult": float(self.atr_mult.value()),
                "sar_af_step": float(self.sar_step.value()),
            },
        }


class FlattenModule(BaseModule):
    title = "清仓时刻（这条腿单独覆盖）"

    def __init__(self, value: dict[str, Any], defaults: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__("flatten", parent)
        base = copy.deepcopy(defaults)
        base.update(value or {})
        if isinstance(value.get("flatten_times"), (list, tuple)):
            base["flatten_times_text"] = ", ".join(str(x) for x in value["flatten_times"])
        form = FormGrid()
        self.times = QLineEdit(str(base.get("flatten_times_text") or ""))
        self.times.setPlaceholderText("如 14:55, 22:55；留空表示继承组合")
        form.add("清仓时刻", self.times)
        self.at_close = QCheckBox("收盘前强制清仓")
        self.at_close.setChecked(bool(base.get("flatten_at_close")))
        form.add("收盘清仓", self.at_close)
        self.body.addWidget(form)
        self._connect_changed(self.times)
        self._connect_changed(self.at_close)

    def collect(self) -> dict[str, Any]:
        from src.qt_ui.models.config_model import text_to_clocks

        return {"flatten_times": text_to_clocks(self.times.text()), "flatten_at_close": bool(self.at_close.isChecked())}


class LegCard(CollapsibleCard):
    """一条策略腿：必选字段 + 可选模块。"""

    def __init__(self, page: "ConfigPage", leg: dict[str, Any], index: int, parent: QWidget | None = None) -> None:
        super().__init__(f"策略腿 {index + 1}", parent)
        self.page = page
        self.params: dict[str, Any] = copy.deepcopy(leg.get("params") or {})
        self._modules: dict[str, BaseModule] = {}
        self._engine_choices = _engine_choices()

        self.summary = QLabel("")
        self.summary.setObjectName("CardNote")
        self.summary.installEventFilter(self)
        self._click_targets.append(self.summary)
        self.add_header_widget(self.summary)
        self.active_tag = QLabel("编辑中")
        self.active_tag.setObjectName("Tag")
        self.active_tag.installEventFilter(self)
        self._click_targets.append(self.active_tag)
        self.active_tag.hide()
        self.add_header_widget(self.active_tag)
        self.header_host.setToolTip("点击卡片标题选中这条腿，在右侧修改参数")
        self.header_clicked.connect(self._on_header_clicked)
        edit = QPushButton("编辑参数")
        edit.setObjectName("Ghost")
        edit.clicked.connect(self._on_header_clicked)
        self.add_header_widget(edit)
        delete = QPushButton("删除")
        delete.setObjectName("Ghost")
        delete.clicked.connect(lambda: self.page.remove_leg(self))
        self.add_header_widget(delete)

        form = FormGrid()
        self.symbol = QLineEdit(str(leg.get("symbol") or ""))
        self.symbol.setPlaceholderText("如 fu2701")
        self.symbol.textChanged.connect(self._refresh_summary)
        form.add("合约", self.symbol)

        self.engine = QComboBox()
        for label, code in self._engine_choices:
            self.engine.addItem(label, code)
        engine = str(leg.get("engine") or (self._engine_choices[0][1] if self._engine_choices else "daily_body"))
        index = self.engine.findData(engine)
        if index < 0:
            self.engine.addItem(engine, engine)
            index = self.engine.count() - 1
        self.engine.setCurrentIndex(index)
        self.engine.currentIndexChanged.connect(lambda _i: self.page.on_leg_engine_changed(self))
        form.add("策略", self.engine)

        self.timeframe = _period_combo(str(leg.get("timeframe") or "15"))
        form.add("信号周期", self.timeframe)
        self.trail_timeframe = _period_combo(str(leg.get("trail_timeframe") or leg.get("timeframe") or "15"))
        form.add("止损周期", self.trail_timeframe)
        self.content_layout.addWidget(form)
        self.symbol.textEdited.connect(lambda _text: self.page.mark_dirty())
        self.engine.currentIndexChanged.connect(lambda _index: self.page.mark_dirty())
        self.timeframe.currentTextChanged.connect(lambda _text: self.page.mark_dirty())
        self.trail_timeframe.currentTextChanged.connect(lambda _text: self.page.mark_dirty())

        module_bar = QHBoxLayout()
        module_bar.setSpacing(8)
        add = QToolButton()
        add.setText("＋ 添加模块")
        add.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(add)
        menu.addAction("风控", lambda: self.page.add_module(self, "risk"))
        menu.addAction("止损", lambda: self.page.add_module(self, "stop"))
        menu.addAction("清仓时刻", lambda: self.page.add_module(self, "flatten"))
        add.setMenu(menu)
        module_bar.addWidget(add)
        module_bar.addStretch(1)
        self.content_layout.addLayout(module_bar)

        self.modules_host = QWidget()
        self.modules_layout = QVBoxLayout(self.modules_host)
        self.modules_layout.setContentsMargins(0, 0, 0, 0)
        self.modules_layout.setSpacing(6)
        self.content_layout.addWidget(self.modules_host)

        for key, value in (leg.get("modules") or {}).items():
            if key in LEG_MODULE_NAMES and isinstance(value, dict):
                self._add_module_widget(key, value, refresh=False)
        self._refresh_summary()

    def engine_code(self) -> str:
        data = self.engine.currentData()
        return str(data) if data is not None else self.engine.currentText()

    def _on_header_clicked(self) -> None:
        """点卡片标题即选中并展开；已选中的腿不重载参数，避免冲掉右侧未保存的修改。"""
        self.set_expanded(True)
        if self is not self.page.active:
            self.page.select_leg(self)

    def symbol_text(self) -> str:
        return self.symbol.text().strip()

    def _refresh_summary(self, *_args: object) -> None:
        engine_label_text = self.engine.currentText() if hasattr(self, "engine") else ""
        symbol = self.symbol.text().strip() if hasattr(self, "symbol") else ""
        self.summary.setText(f"{symbol or '未填合约'} · {engine_label_text}")

    def _add_module_widget(self, key: str, value: dict[str, Any], *, refresh: bool = True) -> BaseModule | None:
        if key in self._modules:
            return self._modules[key]
        defaults = self.page.module_defaults()
        if key == "risk":
            widget: BaseModule = RiskModule(value, defaults, self)
        elif key == "stop":
            widget = StopModule(value, defaults, self)
        elif key == "flatten":
            widget = FlattenModule(value, defaults, self)
        else:
            return None
        widget.removed.connect(self.remove_module)
        widget.changed.connect(self.page.mark_dirty)
        self._modules[key] = widget
        self.modules_layout.addWidget(widget)
        if refresh:
            self.set_expanded(True)
        return widget

    def add_module(self, key: str) -> None:
        self._add_module_widget(key, {})
        self.page.mark_dirty()

    def remove_module(self, key: str) -> None:
        widget = self._modules.pop(key, None)
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        self.page.mark_dirty()

    def module_values(self) -> dict[str, Any]:
        return {key: widget.collect() for key, widget in self._modules.items()}

    def collect(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol_text(),
            "engine": self.engine_code(),
            "timeframe": _read_period(self.timeframe),
            "trail_timeframe": _read_period(self.trail_timeframe),
            "params": copy.deepcopy(self.params),
            "params_version": LEG_PARAMS_VERSION,
            "modules": self.module_values(),
        }

    def set_index(self, index: int) -> None:
        self.title_label.setText(f"策略腿 {index + 1}")

    def set_expanded(self, expanded: bool) -> None:
        self.toggle.setChecked(expanded)
        self._on_toggle(expanded)

    def set_selected(self, selected: bool) -> None:
        self.setProperty("selected", "true" if selected else "false")
        self.active_tag.setVisible(selected)
        self.style().unpolish(self)
        self.style().polish(self)


class ParamPanel(QWidget):
    """右侧策略参数面板：跟随当前选中的腿。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.title = QLabel("策略参数")
        self.title.setObjectName("CardTitle")
        self.subtitle = QLabel("先在左侧选中一条策略腿")
        self.subtitle.setObjectName("CardNote")
        self.subtitle.setWordWrap(True)
        layout.addWidget(self.title)
        layout.addWidget(self.subtitle)
        self.form = ParamForm()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(self.form)
        layout.addWidget(scroll, 1)
        self._engine = ""
        self._symbol = ""

    def load(self, engine: str, params: dict[str, Any], symbol: str) -> None:
        self._engine = engine
        self._symbol = symbol
        self.title.setText(f"策略参数 · {symbol or '未填合约'}")
        self.subtitle.setText("只写入这条腿；切走前会自动暂存。")
        self.form.load(engine, params)

    def clear(self) -> None:
        self._engine = ""
        self._symbol = ""
        self.title.setText("策略参数")
        self.subtitle.setText("先在左侧选中一条策略腿")
        self.form.load("daily_body", {})

    def collect_section(self) -> tuple[str, dict[str, Any]]:
        return self.form.section, self.form.values()


class ConfigPage(QWidget):
    """交易配置页。"""

    def __init__(self, context: AppContext, window: QWidget | None = None) -> None:
        super().__init__()
        self.context = context
        self.window = window
        self.active: LegCard | None = None
        self._cards: list[LegCard] = []
        self._combo_widgets: dict[str, QWidget] = {}
        self._dirty = False
        self._splitter_dirty = False
        self._applying_sizes = False
        self._loading = False
        self._build_ui()
        self.reload()

    # ---------- 界面 ----------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        bar = QHBoxLayout()
        self.status = QLabel("修改后点「保存配置」写回 config.yaml；切到其他页会自动保存")
        self.status.setObjectName("CardNote")
        bar.addWidget(self.status, 1)
        self.reset_btn = QPushButton("恢复出厂设置")
        self.reset_btn.setObjectName("Danger")
        self.reset_btn.clicked.connect(self.factory_reset)
        bar.addWidget(self.reset_btn)
        reload_btn = QPushButton("重新载入")
        reload_btn.setObjectName("Ghost")
        reload_btn.clicked.connect(self.reload)
        bar.addWidget(reload_btn)
        save_btn = QPushButton("保存配置")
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
        left_layout.setSpacing(10)
        left_layout.addWidget(self._build_combo_card())
        left_layout.addWidget(self._build_global_card())
        legs_head = QHBoxLayout()
        title = QLabel("策略腿")
        title.setObjectName("CardTitle")
        legs_head.addWidget(title)
        note = QLabel("1 条=单品种，2 条及以上自动多品种；改完点保存，切页也会自动保存")
        note.setObjectName("CardNote")
        legs_head.addWidget(note)
        legs_head.addStretch(1)
        save_legs = QPushButton("保存策略腿")
        save_legs.setObjectName("Primary")
        save_legs.clicked.connect(lambda: self.save())
        legs_head.addWidget(save_legs)
        add_leg = QPushButton("＋ 添加一条腿")
        add_leg.setObjectName("Ghost")
        add_leg.clicked.connect(self._on_add_leg)
        legs_head.addWidget(add_leg)
        left_layout.addLayout(legs_head)
        self.legs_host = QWidget()
        self.legs_layout = QVBoxLayout(self.legs_host)
        self.legs_layout.setContentsMargins(0, 0, 0, 0)
        self.legs_layout.setSpacing(8)
        left_layout.addWidget(self.legs_host)
        left_layout.addStretch(1)
        left_scroll.setWidget(left)

        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QFrame.NoFrame)
        # 右侧策略参数要留出值框的位置，不能只剩标签。
        right_scroll.setMinimumWidth(360)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(8, 0, 0, 0)
        right_layout.setSpacing(8)
        self.param_panel = ParamPanel()
        self.param_panel.form.changed.connect(self.mark_dirty)
        right_layout.addWidget(self.param_panel)
        right_scroll.setWidget(right)

        splitter.addWidget(left_scroll)
        splitter.addWidget(right_scroll)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.splitterMoved.connect(self._on_splitter_moved)
        self._apply_splitter_sizes()
        root.addWidget(splitter, 1)
        self._bind_combo_dirty()

    def _build_combo_card(self) -> Card:
        card = Card("组合设置", "行情、扫描与时段；资金和风控在「风控管理」")
        form = FormGrid()
        from src.data.quote_check import SOURCE_LABELS, normalize_source

        self._combo_widgets["source"] = combo = QComboBox()
        for label in SOURCE_LABELS:
            combo.addItem(str(label), normalize_source(label))
        form.add("行情源", combo)

        self._combo_widgets["scan_interval"] = spin = QSpinBox()
        spin.setRange(1, 3600)
        spin.setSuffix(" 秒")
        form.add("扫描间隔", spin)

        self._combo_widgets["sessions"] = sessions = QLineEdit()
        sessions.setPlaceholderText("如 09:00-11:30, 13:30-15:00, 21:00-02:30")
        form.add("交易时段", sessions)

        self._combo_widgets["allow_live"] = allow = QCheckBox("真实账户放行（只对真实账户生效）")
        form.add("多品种实盘", allow)
        card.body().addWidget(form)
        return card

    def _build_global_card(self) -> Card:
        card = Card("组合默认", "新腿和未添加模块的腿继承这里")
        form = FormGrid()
        self._combo_widgets["stop_mode"] = stop_mode = QComboBox()
        for code, label in STOP_MODE_LABELS.items():
            stop_mode.addItem(label, code)
        form.add("止损触发", stop_mode)

        self._combo_widgets["generic_stop_kind"] = kind = QComboBox()
        for code, label in GENERIC_STOP_LABELS.items():
            kind.addItem(label, code)
        form.add("通用止损", kind)

        self._combo_widgets["generic_lookback"] = lookback = QSpinBox()
        lookback.setRange(1, 500)
        form.add("回看根数", lookback)
        self._combo_widgets["generic_atr_period"] = atr_period = QSpinBox()
        atr_period.setRange(1, 500)
        form.add("ATR根数", atr_period)
        self._combo_widgets["generic_atr_mult"] = atr_mult = QDoubleSpinBox()
        atr_mult.setDecimals(3)
        atr_mult.setRange(0, 100)
        form.add("ATR倍数", atr_mult)
        self._combo_widgets["generic_sar_step"] = sar_step = QDoubleSpinBox()
        sar_step.setDecimals(4)
        sar_step.setRange(0, 10)
        form.add("SAR步长", sar_step)

        self._combo_widgets["flatten_times"] = flatten_times = QLineEdit()
        flatten_times.setPlaceholderText("如 14:55, 22:55")
        form.add("清仓时刻", flatten_times)
        self._combo_widgets["flatten_at_close"] = flatten_close = QCheckBox("收盘前强制清仓")
        form.add("收盘清仓", flatten_close)
        card.body().addWidget(form)
        return card

    # ---------- 数据 ----------
    def reload(self) -> None:
        self.context.reload()
        self._dirty = False
        self._splitter_dirty = False
        self.status.setText("修改后点「保存配置」写回 config.yaml；切到其他页会自动保存")
        self.status.setStyleSheet("")
        values = read_combo(self.context.cfg)
        self._loading = True
        try:
            self._fill_combo(values)
        finally:
            self._loading = False
        self._rebuild_legs()
        self._apply_splitter_sizes()

    def _apply_splitter_sizes(self) -> None:
        """恢复上次保存的左右宽度；没有记录时给右侧留出值框的位置。"""
        raw = (self.context.cfg.get("ui") or {}).get("config_splitter")
        sizes: list[int] | None = None
        if isinstance(raw, (list, tuple)) and len(raw) == 2:
            try:
                sizes = [max(1, int(raw[0])), max(1, int(raw[1]))]
            except (TypeError, ValueError):
                sizes = None
        self._applying_sizes = True
        try:
            self.splitter.setSizes(sizes or [900, 460])
        finally:
            self._applying_sizes = False

    def _on_splitter_moved(self, *_args: Any) -> None:
        if not self._applying_sizes:
            self._splitter_dirty = True

    def factory_reset(self) -> None:
        """用 config.example.yaml 还原可编辑设置；账户/连接/本金等运行必需项保留。"""
        example = self.context.config_path.parent / "config.example.yaml"
        if not example.exists():
            error(self, "恢复出厂设置", f"找不到出厂配置：{example}")
            return
        message = (
            "将用 config/config.example.yaml 覆盖：\n"
            "策略腿与参数、风控（本金/合约表除外）、调度、回测/评估、交易参数、dry_run。\n\n"
            "保留：账户、CTP 连接资料与前置、执行通道、GUI 坐标、数据目录、当前本金与合约表。\n\n"
            "当前配置会先备份为 config.yaml.bak-factory-时间戳。\n"
            "常驻运行中不会立即生效，需停止后重新启动。\n\n确定恢复出厂设置？"
        )
        if not confirm(self, "恢复出厂设置", message):
            return
        try:
            factory = yaml.safe_load(example.read_text(encoding="utf-8")) or {}
            if not isinstance(factory, dict):
                raise ValueError("出厂配置不是 YAML 对象")
            merged = factory_config(self.context.cfg, factory)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            backup = self.context.config_path.with_name(f"config.yaml.bak-factory-{stamp}")
            if self.context.config_path.exists():
                shutil.copy2(self.context.config_path, backup)
            self.context.save(merged)
        except Exception as exc:  # noqa: BLE001
            error(self, "恢复出厂设置", f"恢复失败：{exc}")
            return
        self.reload()
        self.status.setText("已恢复出厂设置；常驻运行中请停止后重新启动")
        self.status.setStyleSheet("color: #30D158;")
        self.context.emit_log(f"已恢复出厂设置，原配置备份在 {backup.name}")

    def mark_dirty(self) -> None:
        """腿上任何控件改过就提示未保存；真正落盘在保存或切页时。"""
        if self._loading or self._dirty:
            return
        self._dirty = True
        self.status.setText("有未保存修改：点「保存配置」写回；切到其他页会自动保存")
        self.status.setStyleSheet("color: #FF9F0A;")

    def _bind_combo_dirty(self) -> None:
        """组合设置/组合默认里的控件改动也要触发自动保存。"""
        for widget in self._combo_widgets.values():
            if isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(lambda *_: self.mark_dirty())
            elif isinstance(widget, (QSpinBox, QDoubleSpinBox)):
                widget.valueChanged.connect(lambda *_: self.mark_dirty())
            elif isinstance(widget, QCheckBox):
                widget.toggled.connect(lambda *_: self.mark_dirty())
            elif isinstance(widget, QLineEdit):
                widget.textEdited.connect(lambda *_: self.mark_dirty())

    def _fill_combo(self, values: dict[str, Any]) -> None:
        source = self._combo_widgets["source"]
        index = source.findData(values["source"])  # type: ignore[attr-defined]
        source.setCurrentIndex(max(0, index))  # type: ignore[attr-defined]
        self._combo_widgets["scan_interval"].setValue(int(values["scan_interval"]))  # type: ignore[attr-defined]
        self._combo_widgets["sessions"].setText(str(values["sessions"]))  # type: ignore[attr-defined]
        self._combo_widgets["allow_live"].setChecked(bool(values["allow_live"]))  # type: ignore[attr-defined]

        stop_mode = self._combo_widgets["stop_mode"]
        index = stop_mode.findData(values["stop_mode"])  # type: ignore[attr-defined]
        stop_mode.setCurrentIndex(max(0, index))  # type: ignore[attr-defined]
        kind = self._combo_widgets["generic_stop_kind"]
        index = kind.findData(values["generic_stop_kind"])  # type: ignore[attr-defined]
        kind.setCurrentIndex(max(0, index))  # type: ignore[attr-defined]
        self._combo_widgets["generic_lookback"].setValue(int(values["generic_lookback"]))  # type: ignore[attr-defined]
        self._combo_widgets["generic_atr_period"].setValue(int(values["generic_atr_period"]))  # type: ignore[attr-defined]
        self._combo_widgets["generic_atr_mult"].setValue(float(values["generic_atr_mult"]))  # type: ignore[attr-defined]
        self._combo_widgets["generic_sar_step"].setValue(float(values["generic_sar_step"]))  # type: ignore[attr-defined]
        self._combo_widgets["flatten_times"].setText(str(values["flatten_times"]))  # type: ignore[attr-defined]
        self._combo_widgets["flatten_at_close"].setChecked(bool(values["flatten_at_close"]))  # type: ignore[attr-defined]

    def _combo_values(self) -> dict[str, Any]:
        source = self._combo_widgets["source"]
        stop_mode = self._combo_widgets["stop_mode"]
        kind = self._combo_widgets["generic_stop_kind"]
        return {
            "source": str(source.currentData() or "akshare"),  # type: ignore[attr-defined]
            "scan_interval": int(self._combo_widgets["scan_interval"].value()),  # type: ignore[attr-defined]
            "sessions": self._combo_widgets["sessions"].text(),  # type: ignore[attr-defined]
            "allow_live": self._combo_widgets["allow_live"].isChecked(),  # type: ignore[attr-defined]
            "stop_mode": str(stop_mode.currentData() or "close"),  # type: ignore[attr-defined]
            "generic_stop_kind": str(kind.currentData() or "off"),  # type: ignore[attr-defined]
            "generic_lookback": int(self._combo_widgets["generic_lookback"].value()),  # type: ignore[attr-defined]
            "generic_atr_period": int(self._combo_widgets["generic_atr_period"].value()),  # type: ignore[attr-defined]
            "generic_atr_mult": float(self._combo_widgets["generic_atr_mult"].value()),  # type: ignore[attr-defined]
            "generic_sar_step": float(self._combo_widgets["generic_sar_step"].value()),  # type: ignore[attr-defined]
            "flatten_times": self._combo_widgets["flatten_times"].text(),  # type: ignore[attr-defined]
            "flatten_at_close": self._combo_widgets["flatten_at_close"].isChecked(),  # type: ignore[attr-defined]
        }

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
            "flatten_times_text": ", ".join(str(x) for x in (strategy.get("flatten_times") or [])),
            "flatten_at_close": bool(strategy.get("flatten_at_close")),
        }

    def _rebuild_legs(self) -> None:
        self._clear_cards()
        legs = parse_legs(self.context.cfg)
        for index, leg in enumerate(legs):
            self._append_card(leg, index)
        if self._cards:
            self.select_leg(self._cards[0])
        else:
            self.active = None
            self.param_panel.clear()

    def _clear_cards(self) -> None:
        self.active = None
        for card in self._cards:
            card.setParent(None)
            card.deleteLater()
        self._cards.clear()

    def _append_card(self, leg: dict[str, Any], index: int) -> LegCard:
        card = LegCard(self, leg, index, self.legs_host)
        self.legs_layout.addWidget(card)
        self._cards.append(card)
        return card

    # ---------- 交互 ----------
    def select_leg(self, card: LegCard) -> None:
        if card is not self.active:
            self._flush_active()
        self.active = card
        for item in self._cards:
            item.set_selected(item is card)
        if card is None:
            self.param_panel.clear()
            return
        self.param_panel.load(card.engine_code(), card.params, card.symbol_text())

    def on_leg_engine_changed(self, card: LegCard) -> None:
        card._refresh_summary()
        if card is self.active:
            self._flush_active()
            self.param_panel.load(card.engine_code(), card.params, card.symbol_text())

    def _flush_active(self) -> None:
        if self.active is None:
            return
        section, values = self.param_panel.collect_section()
        if section:
            self.active.params[section] = values

    def add_module(self, card: LegCard, key: str) -> None:
        if card is not self.active:
            self.select_leg(card)
        card.add_module(key)

    def _on_add_leg(self) -> None:
        self._flush_active()
        strategy = self.context.cfg.get("strategy") or {}
        active_engine = self.active.engine_code() if self.active is not None else str(strategy.get("engine") or "daily_body")
        if not active_engine:
            active_engine = "daily_body"
        leg = {
            "symbol": "",
            "engine": active_engine,
            "timeframe": "15",
            "trail_timeframe": "15",
            "params": snapshot_leg_params(strategy),
            "params_version": 1,
            "modules": {},
        }
        card = self._append_card(leg, len(self._cards))
        self.select_leg(card)
        self.mark_dirty()

    def remove_leg(self, card: LegCard) -> None:
        self._flush_active()
        index = self._cards.index(card)
        self._cards.remove(card)
        card.setParent(None)
        card.deleteLater()
        self.mark_dirty()
        for i, item in enumerate(self._cards):
            item.set_index(i)
        if not self._cards:
            self.active = None
            self.param_panel.clear()
            return
        if card is self.active:
            self.active = None
            self.select_leg(self._cards[min(index, len(self._cards) - 1)])

    # ---------- 保存 ----------
    def save(self, *, auto: bool = False) -> None:
        self._flush_active()
        legs = [card.collect() for card in self._cards]
        problem = validate_legs(legs)
        if problem:
            self.status.setText(f"未保存：{problem}")
            self.status.setStyleSheet("color: #FF453A;")
            return
        try:
            cfg = build_cfg(self.context.cfg, self._combo_values(), legs)
            sizes = [int(x) for x in self.splitter.sizes()]
            if len(sizes) == 2 and all(x > 0 for x in sizes):
                cfg.setdefault("ui", {})["config_splitter"] = sizes
            self.context.save(cfg)
        except Exception as exc:  # noqa: BLE001
            self.status.setText(f"保存失败：{exc}")
            self.status.setStyleSheet("color: #FF453A;")
            return
        self._dirty = False
        self._splitter_dirty = False
        if self.context.running:
            self.context.emit_log(
                "配置已保存；常驻仍在用启动时的配置，停止后重新启动才会用新的策略腿周期"
            )
        if auto:
            self.status.setText("离开页面已自动保存到 config/config.yaml")
        else:
            suffix = "；常驻运行中，停止后重新启动才会用新配置" if self.context.running else ""
            self.status.setText(f"已保存到 config/config.yaml{suffix}")
        self.status.setStyleSheet("color: #30D158;")
        if not auto:
            self.reload()

    def save_if_dirty(self) -> None:
        """切页或关窗口时把没点的修改落盘，避免只改了控件没生效。"""
        if self._dirty or self._splitter_dirty:
            self.save(auto=True)

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        self.save_if_dirty()
        super().hideEvent(event)

    def on_show(self) -> None:
        if not self._cards:
            self.reload()
        elif not self._splitter_dirty:
            # 首次显示时控件才有真实宽度，按保存的比例再分一次。
            self._apply_splitter_sizes()
