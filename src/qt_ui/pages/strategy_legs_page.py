"""策略腿页：每条腿一行。

启用、合约、策略、策略参数、周期、过滤器、头寸规模、风险层、清仓；右键某一行唤出
上移/下移/置顶/置底/移除/复制。
行情源不在这条腿上选，仍用交易配置里的全局数据源。信号过滤器每条腿都有，不能删。
"""

from __future__ import annotations

import copy
import json
from typing import Any

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QRadioButton,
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
from src.strategy.entry_filters import EMA_FAMILY, filters_for_leg
from src.strategy.filter_specs import GateSpec, ParamSpec, gate_is_on, gate_specs
from src.strategy.generic_stop import GENERIC_STOP_LABELS
from src.strategy.types import config_flag
from src.strategy.leg_config import (
    LEG_PARAMS_VERSION,
    derive_from_legs,
    leg_is_enabled,
    normalize_strategy_legs,
    parse_legs,
    prune_leg_modules,
    prune_leg_params,
    snapshot_leg_params,
)

# 按钮/确认框用短名；右侧标题用更完整的 _FIELD_TITLES。
# filters 每条腿都有，不能点「移除此字段」。
_FIELD_LABELS = {
    "risk": "头寸规模",
    "stop": "风险层",
    "flatten": "清仓方式",
    "filters": "信号过滤器",
}
_FIELD_TITLES = {
    "risk": "头寸规模",
    "stop": "风险层",
    "flatten": "清仓方式",
    "filters": "信号过滤器",
}
_OPTIONAL_FIELDS = ("risk", "stop", "flatten")

# 列的最小宽度。除「策略」外，实际宽度还会按表头和这一列里最长的内容再撑开。
# 策略列固定六个汉字，不按最长的策略名把整列撑开。行情源不占列，仍读交易配置。
# 序号列只放两位数字，给合约、周期各让出一点宽度。
_SEQ_COL = 1
_SEQ_WIDTH = 34
_ENGINE_COL = 3
_ENGINE_VISIBLE_CHARS = 6
_COL_FLOORS: tuple[int, ...] = (44, _SEQ_WIDTH, 96, 1, 76, 70, 88, 84, 90, 104)
# 周期列按内容算出来偏宽（被下拉里最长的「240分钟(4H)」撑开），收窄两个字把宽度让给右边的列；
# 收窄后仍保证当前选中的周期放得下。
# 合约列不做收窄：下拉框的左右内边距会随界面缩放变大，按「文字宽 + 常量内边距」收到 116 时，
# 合约代码左起第一个字母会被裁掉（fu2703 显示成 u2703），所以这一列仍按内容撑开。
_COL_TRIM_CHARS: dict[int, int] = {5: 2}
_HEADER_TITLES: tuple[str, ...] = (
    "启用",
    "序号",
    "合约",
    "策略",
    "策略参数",
    "周期",
    "过滤器",
    "头寸规模",
    "风险层",
    "清仓",
)
# 按钮样式左右各 14px 内边距、各 1px 边框，再留 8px，粗体和圆角不会把字裁到边上。
_BUTTON_CHROME = 14 + 14 + 2 + 8
# 下拉框：左右各 8px 内边距、箭头 22px、边框各 1px，再留 4px。
_COMBO_CHROME = 8 + 8 + 22 + 2 + 4


def _text_px(widget: QWidget, text: str, *, bold: bool = False) -> int:
    """按控件当前字体量这段字有多宽。粗体用于蓝色主按钮。"""
    widget.ensurePolished()
    font = QFont(widget.font())
    if bold:
        font.setWeight(QFont.Weight.DemiBold)
    return QFontMetrics(font).horizontalAdvance(text or "")


def _button_need(button: QPushButton) -> int:
    """按钮要能放下整段字，左右内边距算在里面。"""
    bold = str(button.objectName() or "") == "Primary"
    return _text_px(button, button.text(), bold=bold) + _BUTTON_CHROME


def _combo_need(combo: QComboBox, *, extra: int = 0) -> int:
    """下拉框按最长的一项来，换选项时字不会被箭头挡住。"""
    texts = [combo.itemText(i) for i in range(combo.count())]
    texts.append(combo.currentText())
    line = combo.lineEdit()
    if line is not None:
        texts.append(line.placeholderText())
    longest = max((_text_px(combo, text) for text in texts), default=0)
    return longest + _COMBO_CHROME + extra


def _engine_column_width(combo: QComboBox) -> int:
    """策略框固定能显示六个汉字，加上箭头和内边距。长名字在下拉里看全称。"""
    sample = "国" * _ENGINE_VISIBLE_CHARS
    return _text_px(combo, sample) + _COMBO_CHROME

# 方向和入场是同一次突破的策略，参数面板上说明这一点，不再拆一个假的长窗口方向。
_BREAKOUT_ENGINES = frozenset({"turtle", "keltner", "dual_thrust", "bollinger", "daily_body"})


def _fixed_host(widget: QWidget, width: int) -> QWidget:
    """固定列宽并把控件居中，表头文字才能和下面的勾选框对齐。"""
    host = QWidget()
    host.setFixedWidth(width)
    lay = QHBoxLayout(host)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(0)
    lay.addWidget(widget, 0, Qt.AlignCenter)
    return host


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


def _positive(value: Any) -> bool:
    """数值本身就是开关（乖离上限、量能倍数）时，大于 0 才算开。"""
    try:
        return float(value) > 0
    except (TypeError, ValueError):
        return False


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
        form.add("浮盈触发倍数", self.be_mult, "上面选「盈利1ATR后保本」时用，单位 ATR；出厂 1")

        self.breakeven = QCheckBox("浮盈达到初始风险后，止损收到成本价")
        self.breakeven.setChecked(bool(base.get("breakeven")))
        self.breakeven_r = _double(base.get("breakeven_r"), 1.0, decimals=2)
        self.breakeven_r.setRange(0.1, 20.0)
        form.add("收到成本价", self.breakeven, "默认不勾。勾上后叠在现有止损上面，只会收紧，不会放宽")
        form.add("初始风险倍数", self.breakeven_r, "1 表示赚到开仓时那笔风险的 1 倍，才把止损收到成本价")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(form)
        note = QLabel(
            "本字段只覆盖这条腿：止损周期、触发方式和策略外止损都优先于全局。\n"
            "策略自己的止损仍按策略参数执行，两者谁先触发就平。\n"
            "「收到成本价」默认关闭。账户亏到一半减仓、再亏停开新仓，在「风控管理」，这条腿不能改。"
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
            self.breakeven_r,
        ):
            self._connect(widget)
        self.breakeven.toggled.connect(self.changed)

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
            "breakeven": bool(self.breakeven.isChecked()),
            "breakeven_r": float(self.breakeven_r.value()),
        }


class FlattenEditor(_Editor):
    """这条腿的清仓方式：每段收盘都平 / 仅周末·长假前 / 隔夜持有。

    三档写在同一个单选框里，避免出现「周末清仓」要先去勾一个读起来像「每天都平」的开关。
    底层仍写 flatten_at_close + flatten_on_friday 两个键，引擎与回测不用改。
    """

    MODE_DAILY = "daily"
    MODE_WEEKEND = "weekend"
    MODE_OVERNIGHT = "overnight"
    MODE_OPTIONS: tuple[tuple[str, str, str], ...] = (
        (MODE_DAILY, "每段收盘都平", "每个交易日的清仓时刻都强平，敞口最小"),
        (
            MODE_WEEKEND,
            "仅周末/长假前",
            "周一到周四照常隔夜；只在周末或长假前最后一段收盘强平。"
            "有夜盘的品种拿到夜盘收盘前，没有夜盘按日盘收盘（各按品种表的交易时段）",
        ),
        (MODE_OVERNIGHT, "隔夜持有", "不留过任何收盘；只靠止损和策略信号离场，敞口最大"),
    )

    def __init__(self, value: dict[str, Any], defaults: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        base = copy.deepcopy(defaults)
        base.update(value or {})
        raw = value or {}
        times = raw.get("flatten_times")
        text = ", ".join(str(x) for x in times) if isinstance(times, (list, tuple)) else str(times or "")
        form = FormGrid()

        self.modes: dict[str, QRadioButton] = {}
        host = QWidget()
        column = QVBoxLayout(host)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(4)
        group = QButtonGroup(host)
        for name, label, tip in self.MODE_OPTIONS:
            radio = QRadioButton(label)
            radio.setToolTip(tip)
            group.addButton(radio)
            column.addWidget(radio)
            self.modes[name] = radio
        form.add("清仓方式", host)

        self.times = QLineEdit(text)
        self.times.setPlaceholderText("如 14:55, 22:55；留空=按品种表")
        form.add("清仓时刻", self.times, "只改这条腿，不改 Excel；留空用品种表，表里也没有才用全局兜底")

        self.modes[self._initial_mode(raw, base)].setChecked(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(form)
        note = QLabel(
            "「每段收盘都平」= 每段收盘按上面的时刻强平；「仅周末/长假前」= 周内照常隔夜，"
            "只在周末或长假前最后一段收盘强平；「隔夜持有」= 只靠止损和策略信号离场。"
            "清仓时刻只有后两档用得上；不添加「清仓方式」就是跟随「交易配置」的收盘清仓总开关。"
        )
        note.setObjectName("CardNote")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch(1)
        self.times.textEdited.connect(self.changed)
        for radio in self.modes.values():
            radio.toggled.connect(self.changed)
            radio.toggled.connect(self._sync_times_enabled)
        self._sync_times_enabled()

    @staticmethod
    def _initial_mode(value: dict[str, Any], base: dict[str, Any]) -> str:
        """没存过就按全局默认选；显式存过「到点平仓=关 + 周末=开」这种死组合按隔夜显示。"""
        at_close = config_flag(
            value.get("flatten_at_close", base.get("flatten_at_close")), default=False
        )
        if not at_close:
            return FlattenEditor.MODE_OVERNIGHT
        weekend = config_flag(
            value.get("flatten_on_friday", base.get("flatten_on_friday")), default=False
        )
        return FlattenEditor.MODE_WEEKEND if weekend else FlattenEditor.MODE_DAILY

    def mode(self) -> str:
        for name, radio in self.modes.items():
            if radio.isChecked():
                return name
        return self.MODE_OVERNIGHT

    @wrap_slot
    def _sync_times_enabled(self, *_args: object) -> None:
        """隔夜持有时时刻用不上，灰掉避免误以为还会平仓。"""
        self.times.setEnabled(self.mode() != self.MODE_OVERNIGHT)

    def collect(self) -> dict[str, Any]:
        from src.qt_ui.models.config_model import text_to_clocks

        mode = self.mode()
        at_close = mode != self.MODE_OVERNIGHT
        return {
            # 隔夜持有不留清仓钟点，免得配置里存一份永远用不上的时刻。
            "flatten_times": text_to_clocks(self.times.text()) if at_close else [],
            "flatten_at_close": at_close,
            "flatten_on_friday": mode == self.MODE_WEEKEND,
        }


class FilterEditor(_Editor):
    """开仓过滤器。策略已经给出多空之后，这里决定还开不开。平仓不受影响。"""

    def __init__(
        self,
        value: dict[str, Any],
        *,
        engine: str,
        params: dict[str, Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        # 已保存的 filters 优先；老存档还没有发散这一块时，靠 params 从策略参数里抄过来。
        data = filters_for_leg(
            {"engine": engine, "modules": {"filters": value}, "params": params or {}}
        )
        self._engine = engine
        # 均线波段（含顺大逆小）的长短均线根数就是方向/信号本身，过滤器不再另给一套，避免两处各改各的。
        self._own_lengths = engine not in EMA_FAMILY
        # (闸门键, 参数名) → 控件。控件由闸门注册表生成，属性名沿用旧版，测试和别处按名字取。
        self._widgets: dict[tuple[str, str], QWidget] = {}

        # 数字框按内容收窄，说明贴在框右边，不再跟最宽的下拉框对齐。
        form = FormGrid(hug=True)
        title = ""
        for gate in sorted(gate_specs(), key=lambda item: item.ui_order):
            rows = self._build_rows(gate, data)
            if not rows:
                continue
            if gate.title != title:
                form.add_full(self._group_header(gate.title))
                title = gate.title
            for label, hint, names in rows:
                controls = [self._widgets[(gate.key, name)] for name in names]
                form.add(
                    label,
                    controls[0] if len(controls) == 1 else self._row(controls),
                    hint,
                )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(form)
        note = QLabel(
            "这些闸门只挡新开仓。时段、跳空、追价、涨跌停、交割月仍按交易配置，这条腿不能把它们放宽。\n"
            "SAR、乖离、斜率、ADX、缠绕、DI、量能都用这条腿的信号周期 K 线，这里不能另选级别。"
            "收盘前停开看的是钟点，不是另取一根更长或更短的 K 线。"
            "均线波段的慢跌放行也用这串信号 K 线，默认关。\n"
            "账户回撤在「风控管理」。均线波段原来已经开着的开关会抄到这里。乖离只看上限，填 0 才是关。"
        )
        note.setObjectName("CardNote")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch(1)
        self._connect_changes()

    def _build_rows(
        self, gate: GateSpec, data: dict[str, Any]
    ) -> list[tuple[str, str, tuple[str, ...]]]:
        """按注册表把这条闸门的控件建好，并给出要显示的行。

        所有带控件名字的参数都会建控件（即使这一档不显示），
        这样均线波段切过来再切回去时，原来填的数字不会被默认值冲掉。
        """
        raw = data.get(gate.key)
        box = raw if isinstance(raw, dict) else {}
        rows: dict[str, list[ParamSpec]] = {}
        for param in gate.fields:
            if not param.widget:
                continue
            value = raw if gate.flat else box.get(param.name, param.default)
            widget = self._make(param, value)
            self._widgets[(gate.key, param.name)] = widget
            # 老属性名（divg_on、bias_max …）保留，测试和别处都按它取控件。
            setattr(self, param.widget, widget)
            if self._shown(param):
                rows.setdefault(param.label, []).append(param)
        ordered = sorted(rows.items(), key=lambda item: min(p.ui_pos for p in item[1]))
        out: list[tuple[str, str, tuple[str, ...]]] = []
        for label, params in ordered:
            first = params[0]
            hint = first.note_shared if (not self._own_lengths and first.note_shared) else first.note
            out.append((label, hint, tuple(p.name for p in params)))
        return out

    def _shown(self, param: ParamSpec) -> bool:
        """这一项在这条腿上要不要显示。长度类只给非均线波段填。"""
        if not param.label or not param.widget:
            return False
        if param.scope == "own":
            return self._own_lengths
        if param.scope == "ema_swing":
            return self._engine == "ema_swing"
        if param.scope == "ema_family":
            return self._engine in EMA_FAMILY
        return True

    @staticmethod
    def _make(param: ParamSpec, value: Any) -> QWidget:
        if param.kind == "bool":
            box = QCheckBox(param.check_text or param.label)
            box.setChecked(bool(value))
            return box
        if param.kind == "enum":
            combo = QComboBox()
            for text, key in param.choices:
                combo.addItem(text, key)
            combo.setCurrentIndex(max(0, combo.findData(str(value or param.default))))
            return combo
        if param.kind == "int":
            return _int(value, int(param.default), low=param.low, high=param.high)
        return _double(value, float(param.default), decimals=param.decimals)

    @staticmethod
    def _read(param: ParamSpec, widget: QWidget) -> Any:
        if param.kind == "bool":
            return bool(widget.isChecked())
        if param.kind == "enum":
            return str(widget.currentData() or param.default)
        if param.kind == "int":
            return int(widget.value())
        return float(widget.value())

    def _connect_changes(self) -> None:
        for widget in self._widgets.values():
            if isinstance(widget, QCheckBox):
                widget.toggled.connect(self.changed)
            elif isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(self.changed)
            else:
                widget.valueChanged.connect(self.changed)

    @staticmethod
    def _row(controls: list[QWidget]) -> QWidget:
        """一组同单位的数字框（如 5 / 10 / 30）排成一行。"""
        host = QWidget()
        row = QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        for index, widget in enumerate(controls):
            if index:
                row.addWidget(QLabel("/"))
            row.addWidget(widget)
        row.addStretch(1)
        return host

    @staticmethod
    def _group_header(title: str) -> QWidget:
        """和策略参数一样：一条细分隔线加小标题，把同一组闸门收在一起。"""
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 6, 0, 2)
        layout.setSpacing(3)
        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setFrameShadow(QFrame.Plain)
        line.setStyleSheet("color: #2A3444;")
        layout.addWidget(line)
        label = QLabel(title)
        label.setStyleSheet("color: #B8C4D4; font-weight: 600; font-size: 12px;")
        layout.addWidget(label)
        return box

    def collect(self) -> dict[str, Any]:
        """按注册表把界面上的取值收成 filters。结构、键序与 empty_filters() 一致。"""
        out: dict[str, Any] = {}
        for gate in gate_specs():
            if gate.flat:
                param = gate.fields[0]
                widget = self._widgets.get((gate.key, param.name))
                out[gate.key] = int(widget.value()) if widget is not None else int(param.default)
                continue
            box: dict[str, Any] = {}
            for param in gate.fields:
                widget = self._widgets.get((gate.key, param.name))
                box[param.name] = param.default if widget is None else self._read(param, widget)
            if gate.mirror:
                # 乖离的勾选已经去掉：上限大于 0 记成开，方便旧逻辑读 enabled；真正起作用的是这个数。
                box[gate.mirror] = _positive(box.get(gate.switch_key))
            out[gate.key] = box
        return out


def _legs_match(left: object, right: object) -> bool:
    """两条腿是否「完全一致」：只比两边都写了的键。

    一边缺这个键时说明它用默认值，默认值不算差异；
    数值、字符串、列表逐个比，嵌套字典递归比。
    """
    if isinstance(left, dict) and isinstance(right, dict):
        return all(_legs_match(left[key], right[key]) for key in set(left) & set(right))
    return left == right


class LegRow(QFrame):
    """列表里的一条策略腿：固定三字段 + 可添加字段；顺序与移除/复制走右键菜单。"""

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
        self.enabled = QCheckBox()
        self.enabled.setChecked(leg_is_enabled(leg))
        self.enabled.setToolTip(
            "勾选：启动常驻后拉取行情、算开仓信号、监控止损。\n"
            "不勾：不进实盘交易；历史回测、交叉测试仍可用这条腿的参数。"
        )
        self.enabled.toggled.connect(self._on_changed)
        self._enable_host = _fixed_host(self.enabled, _COL_FLOORS[0])
        row.addWidget(self._enable_host)

        # 序号：只读，随行号自动变；回测报告里提示「已有该策略腿，序号 x」时按它对。
        self.seq_label = QLabel("")
        self.seq_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.seq_label.setFixedWidth(_COL_FLOORS[_SEQ_COL])
        self.seq_label.setStyleSheet("color: #8E8E93;")
        self.seq_label.setToolTip("这条腿在列表里的序号")
        row.addWidget(self.seq_label)

        self.symbol = _symbol_combo(
            str(leg.get("symbol") or ""),
            cfg,
            extra=[item.symbol_text() for item in getattr(self.page, "rows", [])],
            width=_COL_FLOORS[2],
        )
        # 可编辑下拉在窄宽度时，左侧大写字母容易被边框裁掉；给输入框多留一点左边距。
        symbol_line = self.symbol.lineEdit()
        if symbol_line is not None:
            symbol_line.setTextMargins(6, 0, 2, 0)
        row.addWidget(self.symbol)

        self.engine = QComboBox()
        self.engine.setFixedWidth(_COL_FLOORS[3])
        for label, code in self._engine_choices:
            self.engine.addItem(label, code)
        engine = str(leg.get("engine") or (self._engine_choices[0][1] if self._engine_choices else "daily_body"))
        index = self.engine.findData(engine)
        if index < 0:
            self.engine.addItem(engine, engine)
            index = self.engine.count() - 1
        self.engine.setCurrentIndex(index)
        self.engine.setToolTip(self.engine.currentText())
        # 框本身只留六个字。下拉列表仍按最长的名字展开，点开能看全称。
        longest = max(
            (_text_px(self.engine, self.engine.itemText(i)) for i in range(self.engine.count())),
            default=0,
        )
        self.engine.view().setMinimumWidth(longest + _COMBO_CHROME)
        row.addWidget(self.engine)

        self.param_btn = QPushButton("策略参数")
        self.param_btn.setObjectName("Primary")
        self.param_btn.setFixedWidth(_COL_FLOORS[4])
        self.param_btn.setToolTip("方向、信号、出场。右侧打开后按这三块排")
        self.param_btn.clicked.connect(lambda: self.page.select(self, "params"))
        row.addWidget(self.param_btn)

        self.timeframe = _period_combo(str(leg.get("timeframe") or "15"))
        self.timeframe.setFixedWidth(_COL_FLOORS[5])
        row.addWidget(self.timeframe)

        self.filter_btn = QPushButton("过滤器")
        self.filter_btn.setObjectName("Ghost")
        self.filter_btn.setFixedWidth(_COL_FLOORS[6])
        self.filter_btn.setToolTip("策略给出多空之后还开不开。每条腿都有，不能删")
        self.filter_btn.clicked.connect(lambda: self.page.select(self, "filters"))
        row.addWidget(self.filter_btn)

        self.risk_btn = QPushButton()
        self.risk_btn.setObjectName("Ghost")
        self.risk_btn.setFixedWidth(_COL_FLOORS[7])
        self.risk_btn.clicked.connect(lambda: self._on_field_clicked("risk"))
        row.addWidget(self.risk_btn)

        self.stop_btn = QPushButton()
        self.stop_btn.setObjectName("Ghost")
        self.stop_btn.setFixedWidth(_COL_FLOORS[8])
        self.stop_btn.clicked.connect(lambda: self._on_field_clicked("stop"))
        row.addWidget(self.stop_btn)

        self.flatten_btn = QPushButton()
        self.flatten_btn.setObjectName("Ghost")
        self.flatten_btn.setFixedWidth(_COL_FLOORS[9])
        self.flatten_btn.clicked.connect(lambda: self._on_field_clicked("flatten"))
        row.addWidget(self.flatten_btn)

        # 没有「操作」列：在这一行任意空白处（或列标题之外的控件上）点右键唤出菜单，
        # 上移/下移/置顶/置底改顺序，移除/复制干原来的事。
        self.setToolTip("右键这一行：上移 / 下移 / 置顶 / 置底 / 移除 / 复制")
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_menu)

        self.symbol.currentTextChanged.connect(self._on_changed)
        self.engine.currentIndexChanged.connect(self._on_engine_changed)
        self.timeframe.currentTextChanged.connect(self._on_timeframe_changed)

        trail = str(leg.get("trail_timeframe") or leg.get("timeframe") or "15")
        for key, value in (leg.get("modules") or {}).items():
            if key in _FIELD_LABELS and isinstance(value, dict):
                editor = self.page.create_editor(self, key, value, trail_timeframe=trail)
                self.modules[key] = editor
        if "filters" not in self.modules:
            # 旧配置没有这一格时，按引擎补一份。均线波段抄现有开关，其它策略全关。
            editor = self.page.create_editor(
                self,
                "filters",
                filters_for_leg(leg),
                trail_timeframe=trail,
            )
            self.modules["filters"] = editor
        self._refresh_buttons()

    # ---------- 字段读写 ----------
    def engine_code(self) -> str:
        data = self.engine.currentData()
        return str(data) if data is not None else self.engine.currentText()

    def symbol_text(self) -> str:
        return self.symbol.currentText().strip()

    def timeframe_text(self) -> str:
        return _read_period(self.timeframe)

    def column_content_widths(self) -> list[int]:
        """这一行每一列按当前文字需要多宽。表头会取所有行里的最大值。"""
        # 合约框左侧多留了字距，避免大写字母贴边被裁掉。
        return [
            _COL_FLOORS[0],
            _COL_FLOORS[_SEQ_COL],
            _combo_need(self.symbol, extra=8),
            _engine_column_width(self.engine),
            _button_need(self.param_btn),
            _combo_need(self.timeframe),
            _button_need(self.filter_btn),
            _button_need(self.risk_btn),
            _button_need(self.stop_btn),
            _button_need(self.flatten_btn),
        ]

    def selected_text_widths(self) -> list[int]:
        """每一列现在显示的那一项要多宽（不算输入提示）。

        列宽收窄时用它保底：合约框的提示「如 fu2701」比合约本身长，
        周期框的长项也不一定正显示着，按提示撑开的宽度可以收，正在显示的字不能裁。
        """
        widths = [0] * len(_COL_FLOORS)
        widths[2] = _text_px(self.symbol, self.symbol.currentText()) + _COMBO_CHROME
        widths[5] = _text_px(self.timeframe, self.timeframe.currentText()) + _COMBO_CHROME
        return widths

    def apply_column_widths(self, widths: list[int]) -> None:
        """表头算完后写回这一行，各行同一列左右对齐。"""
        cells = (
            self._enable_host,
            self.seq_label,
            self.symbol,
            self.engine,
            self.param_btn,
            self.timeframe,
            self.filter_btn,
            self.risk_btn,
            self.stop_btn,
            self.flatten_btn,
        )
        for cell, width in zip(cells, widths):
            cell.setFixedWidth(width)

    def set_seq(self, index: int) -> None:
        """写上这一行的序号（从 1 开始）。"""
        self.seq_label.setText(str(index))

    def _build_menu(self) -> QMenu:
        """右键菜单：上移/下移/置顶/置底/移除/复制。

        第一行不能上移/置顶，最后一行不能下移/置底；到位时菜单项仍是灰的，
        看得到位置含义但点不动。
        """
        menu = QMenu(self)
        rows = list(getattr(self.page, "rows", []))
        try:
            index = rows.index(self)
        except ValueError:
            index = -1

        up = menu.addAction("上移")
        up.triggered.connect(lambda: self.page.move_row(self, -1))
        down = menu.addAction("下移")
        down.triggered.connect(lambda: self.page.move_row(self, 1))
        menu.addSeparator()
        top = menu.addAction("置顶")
        top.setToolTip("第一条腿决定默认策略引擎、周期和合约")
        top.triggered.connect(lambda: self.page.move_to_edge(self, True))
        bottom = menu.addAction("置底")
        bottom.triggered.connect(lambda: self.page.move_to_edge(self, False))
        menu.addSeparator()
        remove = menu.addAction("移除")
        remove.setToolTip("删除这条策略腿")
        remove.triggered.connect(lambda: self.page.remove_row(self))
        duplicate = menu.addAction("复制")
        duplicate.setToolTip("参数、过滤器、头寸、风险层、清仓整套抄一份，合约自动换成还没被占用的一张")
        duplicate.triggered.connect(lambda: self.page.duplicate_row(self))

        if index >= 0:
            first = index == 0
            last = index == len(rows) - 1
            up.setEnabled(not first)
            top.setEnabled(not first)
            down.setEnabled(not last)
            bottom.setEnabled(not last)
        return menu

    def _show_menu(self, pos: QPoint) -> None:
        """右键唤出菜单。改顺序、删、复制都交给页面，序号由页面统一重排。

        菜单以行为父对象建，用完立刻 deleteLater：反复右键不会把 QMenu 一个个堆在行上。
        """
        menu = self._build_menu()
        try:
            menu.exec(self.mapToGlobal(pos))
        finally:
            menu.deleteLater()

    def _on_changed(self, *_args: object) -> None:
        self.changed.emit()
        self.page.mark_dirty()
        # 合约名变长时这一列跟着加宽，其它行和表头一起对齐。
        sync = getattr(self.page, "_sync_column_widths", None)
        if callable(sync) and self in getattr(self.page, "rows", []):
            sync()

    def _on_engine_changed(self, *_args: object) -> None:
        self.engine.setToolTip(self.engine.currentText())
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
        """头寸、风险没添加时显示加号；清仓没添加时显示跟随全局的取值；过滤器显示开了几项。"""
        empty = {"risk": "＋ 头寸", "stop": "＋ 风险"}
        tips = {
            "risk": "点一下添加这条腿的头寸规模（手数算法）；已添加时显示当前取值",
            "stop": "点一下添加这条腿的止损和保本；已添加时显示止损周期",
            "flatten": "点一下添加这条腿的清仓方式（每段收盘 / 仅周末长假前 / 隔夜）；未添加时显示跟随全局的取值",
        }
        for key, button in (
            ("risk", self.risk_btn),
            ("stop", self.stop_btn),
            ("flatten", self.flatten_btn),
        ):
            if key not in self.modules:
                if key == "flatten":
                    text = self._inherited_flatten_text()
                    button.setText(text)
                    button.setToolTip(f"{tips[key]}\n当前：{text}（跟随组合全局，点一下只覆盖这条腿）")
                else:
                    button.setText(empty[key])
                    button.setToolTip(tips[key])
                continue
            summary = self._summary(key)
            button.setText(summary)
            button.setToolTip(f"{tips[key]}\n当前：{summary}")
        filt = self.modules.get("filters")
        if isinstance(filt, FilterEditor):
            summary = self._filter_summary(filt.collect())
            self.filter_btn.setText(summary)
            self.filter_btn.setToolTip(f"信号过滤器\n当前：{summary}")
        sync = getattr(self.page, "_sync_column_widths", None)
        if callable(sync) and self in getattr(self.page, "rows", []):
            sync()

    def _inherited_flatten_text(self) -> str:
        """没单独设置时，这条腿真正跟随的清仓方式与钟点（组合全局 strategy.flatten_at_close）。"""
        cfg = getattr(self.page.context, "cfg", None) or {}
        st = cfg.get("strategy") if isinstance(cfg.get("strategy"), dict) else {}
        if not config_flag(st.get("flatten_at_close"), default=False):
            return "全局·隔夜"
        if config_flag(st.get("flatten_on_friday"), default=False):
            return "全局·周末/节前"
        from src.utils.session_clock import flatten_times_for_symbol

        try:
            times = [str(x) for x in flatten_times_for_symbol(cfg, self.symbol_text())]
        except Exception:  # noqa: BLE001 - 界面显示失败不影响保存
            times = []
        return f"全局·{'、'.join(times)}" if times else "全局·按品种表"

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
            text = period_label(str(data.get("trail_timeframe") or self.timeframe_text()))
            if data.get("breakeven"):
                text = f"{text}·保本"
            return text
        if key == "filters":
            return self._filter_summary(data)
        if not data.get("flatten_at_close"):
            return "隔夜"
        if data.get("flatten_on_friday"):
            return "周末/节前"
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

    def _filter_summary(self, data: dict[str, Any]) -> str:
        """数开了几项，按钮上不把每个闸门的名字挤成一行。闸门清单来自注册表。"""
        count = sum(1 for gate in gate_specs() if gate_is_on(gate, data))
        return f"过滤{count}项" if count else "过滤未开"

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
        if key == "filters":
            return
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
        params = copy.deepcopy(self.params)
        # 均线波段的开仓闸门仍由策略自己执行，所以把过滤器写回原参数，两处不会各算一遍。
        if self.engine_code() in EMA_FAMILY and isinstance(modules.get("filters"), dict):
            from src.strategy.entry_filters import sync_ema_params

            params = sync_ema_params(params, modules.get("filters"), self.engine_code())
        return {
            "symbol": self.symbol_text(),
            "engine": self.engine_code(),
            "timeframe": timeframe,
            "trail_timeframe": trail,
            "enabled": bool(self.enabled.isChecked()),
            "params": params,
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
        self._header_labels: list[QLabel] = []
        for text, floor in zip(_HEADER_TITLES, _COL_FLOORS):
            label = QLabel(text)
            label.setObjectName("CardNote")
            label.setFixedWidth(floor)
            label.setAlignment(Qt.AlignCenter)
            head_row.addWidget(label)
            self._header_labels.append(label)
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
            "一条腿一行。行情从哪家来，在「交易配置」里选，这条腿不再单独设数据源。\n"
            "「头寸规模」只改本腿怎么算手数。「过滤器」每条腿都有。「风险层」「清仓」可以不添加。\n"
            "右键某一行：上移 / 下移 / 置顶 / 置底 改顺序，移除＝删掉这条腿，\n"
            "复制＝把这条腿的参数、过滤器、头寸、风险层、清仓整套抄到下一行（合约换成还没被占用的一张，\n"
            "没有空闲的就留空，保存前要自己填）。\n"
            "顺序有用：第一条腿决定默认引擎、周期和合约。序号按当前顺序自动排。\n"
            "合约按你填的那一张交易，不会自动换月。同一合约只能有一条腿。"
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
            "flatten_on_friday": bool(strategy.get("flatten_on_friday")),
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
        elif key == "filters":
            editor = FilterEditor(value, engine=row.engine_code(), params=row.params)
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
            if section in _OPTIONAL_FIELDS:
                self.remove_field_btn.show()
            else:
                self.remove_field_btn.hide()
            notes = {
                "risk": "只改本腿怎么算手数（仓位模式/单笔风险%/固定手数）；日亏、开仓间隔、每天次数仍在「交易→风控管理」页，对每条腿都生效。",
                "stop": "硬止损和可选的保本叠在一起，谁先碰到用谁。账户回撤不在这里改。",
                "flatten": "只覆盖这条腿；留空时按「品种与合约.xlsx」的清仓时刻。到点平仓和策略离场是两回事。",
                "filters": "策略给出做多或做空之后才看这里。平仓不受影响。没开过的闸门默认关。指标用这条腿的信号周期，不能另选 K 线级别。",
            }
            self.panel_note.setText(notes.get(section, ""))
            return
        self.param_form.load(row.engine_code(), row.params)
        self.stack.setCurrentWidget(self.param_form)
        self.panel_title.setText(f"策略参数 · {row.symbol_text() or '未填合约'}")
        self._set_param_note(row)
        self.remove_field_btn.hide()

    def on_row_engine_changed(self, row: LegRow) -> None:
        if row is self.active_row and self.active_section == "params":
            self._flush()
            self.param_form.load(row.engine_code(), row.params)
            self._set_param_note(row)
        self._retarget_filters(row)

    def _set_param_note(self, row: LegRow) -> None:
        if row.engine_code() in _BREAKOUT_ENGINES:
            self.panel_note.setText("这套策略的方向和入场是同一次突破，没有单独的长窗口方向。只写入这条腿。")
        elif row.engine_code() in {"ema_swing", "multi_factor", "multi_tf", "dual_fractal"}:
            self.panel_note.setText("分成方向、信号、出场三块。开仓闸门在「信号过滤器」，不在这里重复。只写入这条腿。")
        else:
            self.panel_note.setText("只写入这条腿；切走前会自动暂存。")

    def _retarget_filters(self, row: LegRow) -> None:
        """换策略后，过滤器按新引擎决定哪些根数可以单独填。已勾的开关保留。"""
        old = row.modules.get("filters")
        data = old.collect() if isinstance(old, FilterEditor) else filters_for_leg(
            {"engine": row.engine_code(), "params": row.params}
        )
        if old is not None:
            self.drop_editor(old)
        editor = self.create_editor(
            row,
            "filters",
            data,
            trail_timeframe=row._trail or row.timeframe_text(),
        )
        row.modules["filters"] = editor
        row._refresh_buttons()
        if row is self.active_row and self.active_section == "filters":
            self.stack.setCurrentWidget(editor)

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
        self._renumber()
        if not self.rows:
            self.active_row = None
            self.active_section = None
            self.select(None)
            self._sync_column_widths()
            return
        if row is self.active_row:
            self.active_row = None
            self.select(self.rows[min(index, len(self.rows) - 1)], "params")
        self._sync_column_widths()

    def duplicate_row(self, row: LegRow) -> None:
        """复制这条腿的全部设置，插在它下面。

        策略参数、过滤器、头寸规模、风险层、清仓都照抄；合约换成一张还没用的，
        同一合约只能有一条腿，找不到空闲合约就留空，由你手填。
        """
        self._flush()
        leg = copy.deepcopy(row.collect())
        leg["symbol"] = ""
        index = self.rows.index(row) + 1
        new_row = self._insert_row(leg, index)
        used = {item.symbol_text().strip().lower() for item in self.rows if item is not new_row}
        new_row.symbol.setCurrentText(self._free_symbol(used))
        self.select(new_row, "params")
        self.mark_dirty()
        picked = new_row.symbol_text()
        hint = f"合约暂填 {picked}" if picked else "请先填合约"
        self.status.setText(f"已复制 {row.symbol_text() or '这条腿'} 的全部设置到下面一行，{hint}后再保存")
        self.status.setStyleSheet("color: #FF9F0A;")

    def _free_symbol(self, used: set[str]) -> str:
        """找一张还没被任何腿占用的合约；都没有就返回空串。"""
        from src.qt_ui.models.catalog import universe_symbols

        strategy = self.context.cfg.get("strategy") or {}
        trade = self.context.cfg.get("trade") or {}
        candidates = list(universe_symbols(self.context.cfg))
        candidates += [str(item) for item in (strategy.get("symbols") or [])]
        candidates.append(str(trade.get("symbol") or ""))
        for item in candidates:
            text = str(item or "").strip()
            if text and text.lower() not in used:
                return text
        return ""

    def move_row(self, row: LegRow, step: int) -> None:
        """上移（step=-1）/ 下移（step=1）一行；已经在首/末行就原地不动。"""
        try:
            index = self.rows.index(row)
        except ValueError:
            return
        self._reorder(row, index + (1 if step > 0 else -1))

    def move_to_edge(self, row: LegRow, to_top: bool) -> None:
        """置顶 / 置底。"""
        self._reorder(row, 0 if to_top else len(self.rows) - 1)

    def _reorder(self, row: LegRow, target: int) -> None:
        """把这一行挪到第 target 个位置：行列表、布局、序号一起改。

        顺序不是纯显示：`derive_from_legs()` 保存时按 `legs[0]` 回写
        `strategy.engine / timeframe / trail_timeframe` 和 `trade.symbol`，
        所以移动一旦换了第一条腿，先确认一次再动。
        """
        try:
            index = self.rows.index(row)
        except ValueError:
            return
        target = max(0, min(target, len(self.rows) - 1))
        if target == index:
            return
        old_first = self.rows[0]
        new_first = self._first_after(row, target)
        changes_default = new_first is not None and new_first is not old_first
        if changes_default and not self._confirm_default_leg(row, old_first, new_first):
            self.status.setText("没有移动：第一条腿决定默认引擎、周期和合约，换默认腿要先确认")
            self.status.setStyleSheet("color: #FF9F0A;")
            return
        self._flush()
        self.rows.pop(index)
        self.rows.insert(target, row)
        self.rows_layout.removeWidget(row)
        self.rows_layout.insertWidget(target, row)
        self._renumber()
        self.mark_dirty()
        self._sync_column_widths()
        note = f"「{row.symbol_text() or '这条腿'}」已移到第 {target + 1} 条，保存后生效"
        if changes_default and new_first is not None:
            note += f"；默认腿改为「{new_first.symbol_text() or '（未填合约）'}」，默认引擎/周期/合约跟着换"
        self.status.setText(note)
        self.status.setStyleSheet("color: #FF9F0A;")

    def _first_after(self, row: LegRow, target: int) -> LegRow | None:
        """按移动后的顺序算第一条腿（默认腿）。"""
        others = [item for item in self.rows if item is not row]
        others.insert(max(0, min(target, len(others))), row)
        return others[0] if others else None

    def _confirm_default_leg(self, row: LegRow, old_first: LegRow, new_first: LegRow) -> bool:
        """换默认腿前的确认：第一条腿决定默认引擎、周期和交易合约。"""
        return confirm(
            self,
            "会改变默认策略腿",
            "第一条腿决定默认引擎、周期和交易合约，保存后会写回 strategy.engine / trade.symbol，"
            "整条实盘链路和默认回测口径都按它。\n\n"
            f"现在：{self._leg_line(old_first)}\n"
            f"移动后：{self._leg_line(new_first)}\n\n"
            f"把「{row.symbol_text() or '这条腿'}」挪过去吗？",
        )

    @staticmethod
    def _leg_line(row: LegRow) -> str:
        """确认框里一行腿的摘要：合约 · 策略 · 周期。"""
        return (
            f"{row.symbol_text() or '（未填合约）'} · "
            f"{row.engine.currentText()} · {row.timeframe.currentText()}"
        )

    def _sync_column_widths(self) -> None:
        """按表头和每一行里最长的内容撑开列宽，所有行同一列对齐。

        原理：按钮有左右内边距，写死像素时「策略参数」四个字会被裁掉。
        这里用字体量出文字宽度，再加上内边距，取这一列的最大值写回表头和每一行。
        策略列除外：固定六个汉字，长名字只在点开下拉时看全称。
        """
        labels = getattr(self, "_header_labels", None) or []
        if len(labels) != len(_COL_FLOORS) or getattr(self, "_fitting_columns", False):
            return
        self._fitting_columns = True
        try:
            widths = [
                max(floor, _text_px(label, label.text()) + 12)
                for floor, label in zip(_COL_FLOORS, labels)
            ]
            for row in self.rows:
                for index, need in enumerate(row.column_content_widths()):
                    # 策略列固定六个字，不取各行里更长的那个名字。
                    if index == _ENGINE_COL:
                        widths[index] = need
                    else:
                        widths[index] = max(widths[index], need)
            # 一个字按页面正文字体量，和下拉框里的字同号；收窄后再跟「现在显示的那一项」比一次。
            char_px = _text_px(self, "0") or 8
            for index, chars in _COL_TRIM_CHARS.items():
                widths[index] = max(
                    widths[index] - chars * char_px,
                    max((row.selected_text_widths()[index] for row in self.rows), default=0),
                )
            for label, width in zip(labels, widths):
                label.setFixedWidth(width)
            for row in self.rows:
                row.apply_column_widths(widths)
        finally:
            self._fitting_columns = False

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
        return self._insert_row(leg, len(self.rows))

    def _insert_row(self, leg: dict[str, Any], index: int) -> LegRow:
        """在第 index 行位置插一条腿；index 等于行数时就追加到末尾。"""
        row = LegRow(self, leg, self.rows_host)
        row.changed.connect(self.mark_dirty)
        self.rows_layout.insertWidget(index, row)
        self.rows.insert(index, row)
        self._renumber()
        self._sync_column_widths()
        return row

    def _renumber(self) -> None:
        """按当前顺序重写序号列，删行/插行后跟着变。"""
        for index, row in enumerate(self.rows, 1):
            row.set_seq(index)

    def restore_leg(self, leg: dict[str, Any]) -> tuple[bool, int]:
        """从历史回测报告恢复一条策略腿：加在列表末尾。

        返回 (是否新增, 序号)。已经有一条完全一致的就不再添加，把它的序号返回，
        界面据此提示「已有该策略腿，序号 x」。
        """
        self._flush()
        target = self._leg_snapshot(leg)
        for index, row in enumerate(self.rows, 1):
            if _legs_match(target, self._leg_snapshot(row.collect())):
                return False, index
        new_row = self._append_row(copy.deepcopy(leg))
        self.select(new_row, "params")
        self.mark_dirty()
        self.status.setText(
            f"已从回测报告恢复策略腿 {new_row.symbol_text() or ''}（序号 {len(self.rows)}），保存后生效"
        )
        self.status.setStyleSheet("color: #FF9F0A;")
        return True, len(self.rows)

    def _leg_snapshot(self, leg: dict[str, Any]) -> dict[str, Any]:
        """把一条腿收成可比较的字典：只留影响交易结果的字段。

        参数版本号不参与；参数、模块先过白名单清理。快照里缺的键保持缺，
        比较时按「两边都有的键」算，免得把默认值补全算成不同的一条腿。
        """
        box = copy.deepcopy(leg or {})
        box.pop("params_version", None)
        box["symbol"] = str(box.get("symbol") or "").strip().upper()
        box["engine"] = str(box.get("engine") or "").strip()
        box["timeframe"] = str(box.get("timeframe") or "").strip()
        box["trail_timeframe"] = str(box.get("trail_timeframe") or box["timeframe"]).strip()
        box["enabled"] = bool(box.get("enabled", True))
        box["params"] = prune_leg_params(box.get("params"))
        box["modules"] = prune_leg_modules(box.get("modules"))
        return json.loads(json.dumps(box, ensure_ascii=False, default=str))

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
