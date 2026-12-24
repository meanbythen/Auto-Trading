"""交易配置页：各策略共用的开仓、时段、仓位、开仓设置与止损设置。

策略腿自己的合约/策略/周期/参数、独立风控与止损器在「策略腿」页。
"""

from __future__ import annotations

import copy
import os
import shutil
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from PySide6.QtWidgets import (
    QAbstractSpinBox,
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
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from PySide6.QtCore import QTimer

from src.qt_ui.context import AppContext
from src.qt_ui.models.config_model import STOP_MODE_LABELS, apply_combo, read_combo, text_to_clocks
from src.qt_ui.widgets.card import Card, FormGrid
from src.qt_ui.widgets.dialogs import confirm, error, info, warn, wrap_slot
from src.utils.log_center import CHANNEL_SYSTEM
from src.strategy.generic_stop import GENERIC_STOP_LABELS
from src.strategy.session_scope import SCOPE_LABELS
from src.strategy.types import ENTRY_MODE_LABELS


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


def _double(value: Any, default: float, *, decimals: int = 4, suffix: str = "") -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setDecimals(decimals)
    box.setRange(0.0, 100_000.0)
    if suffix:
        box.setSuffix(suffix)
    try:
        box.setValue(float(value))
    except (TypeError, ValueError):
        box.setValue(default)
    return box


def _int(value: Any, default: int, *, low: int = 0, high: int = 9999, suffix: str = "") -> QSpinBox:
    box = QSpinBox()
    box.setRange(low, high)
    if suffix:
        box.setSuffix(suffix)
    try:
        box.setValue(int(value))
    except (TypeError, ValueError):
        box.setValue(default)
    return box


class ConfigPage(QWidget):
    """交易配置页：只放各策略共用的交易设置。"""

    def __init__(self, context: AppContext, window: QWidget | None = None) -> None:
        super().__init__()
        self.context = context
        self.window = window
        self._combo_widgets: dict[str, QWidget] = {}
        self._preset_ids: dict[str, str] = {}
        self._preset_renaming = False
        self._renaming_id = ""
        self._dirty = False
        self._loading = False
        self._build_ui()
        self.reload()

    # ---------- 界面 ----------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        self.status = QLabel("修改后点「保存当前页配置」写回 config.yaml；切到其他页会自动保存")
        self.status.setObjectName("CardNote")
        root.addWidget(self.status)

        # 存档与六个按钮放在同一行：按钮紧跟输入框，剩余空间留在行尾；
        # 存档框宽度按最长存档名自适应，长名字最多到 420 像素，不会把按钮挤到最右边。
        controls = QHBoxLayout()
        controls.setSpacing(8)
        preset_label = QLabel("配置存档")
        preset_label.setStyleSheet("color: #8A94A6;")
        preset_label.setMinimumWidth(60)
        controls.addWidget(preset_label)
        self.preset_combo = QComboBox()
        self.preset_combo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.preset_combo.setMinimumWidth(200)
        self.preset_combo.setMaximumWidth(420)
        controls.addWidget(self.preset_combo)
        self.new_preset_btn = QPushButton("存为新档")
        self.new_preset_btn.setObjectName("Ghost")
        self.new_preset_btn.setToolTip("把当前 config.yaml 状态另存为一条新存档（不动已有存档）")
        self.new_preset_btn.clicked.connect(self.save_as_new_preset)
        controls.addWidget(self.new_preset_btn)
        self.overwrite_preset_btn = QPushButton("覆盖存档")
        self.overwrite_preset_btn.setObjectName("Ghost")
        self.overwrite_preset_btn.setToolTip("用当前 config.yaml 状态覆盖下拉里选中的那条存档")
        self.overwrite_preset_btn.clicked.connect(self.overwrite_selected_preset)
        controls.addWidget(self.overwrite_preset_btn)
        self.rename_preset_btn = QPushButton("修改名称")
        self.rename_preset_btn.setObjectName("Ghost")
        self.rename_preset_btn.setToolTip("点「修改名称」后可直接编辑存档名，再点「保存名称」写回")
        self.rename_preset_btn.clicked.connect(self.toggle_rename_preset)
        controls.addWidget(self.rename_preset_btn)
        self.apply_preset_btn = QPushButton("一键应用")
        self.apply_preset_btn.setObjectName("Ghost")
        self.apply_preset_btn.clicked.connect(self.apply_preset)
        controls.addWidget(self.apply_preset_btn)
        self.delete_preset_btn = QPushButton("删除存档")
        self.delete_preset_btn.setObjectName("Ghost")
        self.delete_preset_btn.clicked.connect(self.delete_preset)
        controls.addWidget(self.delete_preset_btn)
        self.baseline_btn = QPushButton("设为基线")
        self.baseline_btn.setObjectName("Ghost")
        self.baseline_btn.setToolTip("把选中的存档标记为全流程优化基线；之后调参可一键恢复，不再是恢复出厂设置")
        self.baseline_btn.clicked.connect(self.set_baseline_preset)
        controls.addWidget(self.baseline_btn)
        self.reset_btn = QPushButton("恢复出厂设置")
        self.reset_btn.setObjectName("Danger")
        self.reset_btn.clicked.connect(self._reset_clicked)
        controls.addWidget(self.reset_btn)
        reload_btn = QPushButton("重新载入")
        reload_btn.setObjectName("Ghost")
        reload_btn.clicked.connect(self.reload)
        controls.addWidget(reload_btn)
        save_btn = QPushButton("保存当前页配置")
        save_btn.setObjectName("Primary")
        save_btn.clicked.connect(lambda: self.save())
        controls.addWidget(save_btn)
        controls.addStretch(1)
        root.addLayout(controls)

        self.preset_note = QLabel("整页存档：策略、品种、开关和开仓设置一起留下，可一键换回。")
        self.preset_note.setObjectName("CardNote")
        self.preset_note.setWordWrap(True)
        root.addWidget(self.preset_note)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.setSpacing(10)
        layout.addWidget(self._build_source_card())
        layout.addWidget(self._build_shared_card())
        layout.addWidget(self._build_entry_card())
        layout.addWidget(self._build_stop_card())
        layout.addWidget(self._build_alert_card())
        layout.addWidget(self._build_remote_control_card())
        layout.addStretch(1)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)
        self._bind_combo_dirty()

    def _build_source_card(self) -> Card:
        card = Card("行情与运行", "行情源、扫描间隔与多品种实盘放行；所有策略共用")
        form = FormGrid()
        from src.data.quote_check import SOURCE_LABELS, normalize_source

        self._combo_widgets["source"] = combo = QComboBox()
        for label in SOURCE_LABELS:
            combo.addItem(str(label), normalize_source(label))
        form.add("行情源", combo)

        self._combo_widgets["scan_interval"] = spin = _int(30, 30, low=1, high=3600, suffix=" 秒")
        spin.setToolTip("全程序只看这一处；多品种也按这个间隔逐条扫描")
        form.add("扫描间隔", spin)

        self._combo_widgets["login_times"] = login_times = QLineEdit()
        login_times.setPlaceholderText("如 08:50, 20:50；留空=不自动启动")
        form.add(
            "定时启动",
            login_times,
            "到这些时刻自动启动常驻；周末和节假日（含临时休市日）不触发",
        )

        self._combo_widgets["allow_live"] = allow = QCheckBox("真实账户放行（只对真实账户生效）")
        allow.setToolTip("2 条及以上策略腿就是多品种；真实账户再开这一道，仿真账户不用")
        form.add("多品种实盘", allow)
        card.body().addWidget(form)
        return card

    def _build_shared_card(self) -> Card:
        card = Card("各策略共用的开仓、时段与仓位", "策略腿只选合约、策略和周期；这里决定怎么开、什么时候开、开多少")
        form = FormGrid()

        self._combo_widgets["max_entry_slip_atr"] = slip_atr = _double(0.5, 0.5, decimals=2)
        slip_atr.setSingleStep(0.1)
        slip_atr.setRange(0.0, 1000.0)
        slip_atr.setToolTip("信号价和现价差超过它就不开这一根，等下一根；0=关闭")
        form.add("开仓滑点上限(×ATR)", slip_atr, "信号价和现价差超过它就不开这一根，等下一根；0=关闭")

        self._combo_widgets["max_entry_slip_points"] = slip_points = _double(0.0, 0.0, decimals=1)
        slip_points.setSingleStep(1.0)
        slip_points.setRange(0.0, 1_000_000.0)
        form.add(
            "开仓滑点上限(点)",
            slip_points,
            "直接写死多少点；0=不用。和上一行同时开，取更严的那个",
        )

        self._combo_widgets["skip_open_gap_atr_mult"] = gap_mult = _double(2.0, 2.0, decimals=2)
        gap_mult.setSingleStep(0.1)
        gap_mult.setRange(0.0, 100.0)
        gap_mult.setToolTip(
            "开盘相对上一段收盘跳空超过「倍数×开盘前ATR」时，"
            "暂停到开盘后第一根信号K收完；用新K把跳空价算进指标后再判。"
            "没那么大跳空则照常按信号开仓（含隔夜信号）。0=关闭。"
        )
        form.add(
            "开盘跳空上限(×ATR)",
            gap_mult,
            "跳空严重才暂停一根信号K再重算；连续行情不耽误；默认2.0，0=关",
        )

        self._combo_widgets["open_wait_signal_bars"] = wait_bars = QSpinBox()
        wait_bars.setRange(0, 20)
        wait_bars.setValue(0)
        wait_bars.setToolTip(
            "硬性规定：开盘后必须先等这么多根已收盘信号K才许新开。"
            "按「跳空才暂停一根」的用法请保持 0；一般不用开。"
        )
        form.add(
            "开盘后硬性等K(根)",
            wait_bars,
            "一般填0；只有想无论跳空都晚N根时才改",
        )

        self._combo_widgets["session_scope"] = scope = QComboBox()
        for code, label in SCOPE_LABELS.items():
            scope.addItem(label, code)
        form.add("交易时段", scope, "具体时段仍由「品种与合约.xlsx」的「交易时段」列决定")

        self._combo_widgets["capital"] = capital = QDoubleSpinBox()
        capital.setRange(0, 1e12)
        capital.setDecimals(2)
        capital.setGroupSeparatorShown(True)
        capital.setSuffix(" 元")
        capital.setReadOnly(True)
        capital.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        form.add(
            "账户权益(元)",
            capital,
            "当前启用账户的余额，和「账户分析」的当前余额同源；要改去「账户分析」或「风控管理」",
        )

        form.add_full(self._build_universe_row())

        self._combo_widgets["sizing_mode"] = sizing = QComboBox()
        sizing.addItem("按风险比例", "risk_pct")
        sizing.addItem("固定手数", "fixed")
        form.add("仓位模式", sizing, "策略腿里的「独立风控」可以单独覆盖这一条腿")

        self._combo_widgets["trade_volume"] = volume = _int(1, 1, low=1, high=9999)
        form.add("固定手数(后备)", volume, "仓位模式=fixed 时用；或缺止损价时")

        self._combo_widgets["flatten_times"] = flatten = QLineEdit()
        flatten.setPlaceholderText("如 14:55, 22:55；留空=按品种表")
        form.add("清仓时刻", flatten, "仅当「品种与合约.xlsx」该品种这一行没填时作兜底")

        self._combo_widgets["flatten_at_close"] = flatten_close = QCheckBox("到清仓时刻强制平仓")
        flatten_close.setToolTip("组合级总开关。策略腿单独设了「清仓」时以那一条腿为准")
        form.add("收盘清仓", flatten_close, "开=到点强平（除非策略写死关闭）；关=仓可留过清仓时刻，只靠止损")

        # 换月接仓是全账户一条规则。实盘腿是具体合约，不会自动换月；
        # 回测、优化勾了「按主力合约换月」时按这里决定旧仓要不要搬到新合约。
        self._combo_widgets["rollover_map"] = rollover_map = QComboBox()
        rollover_map.addItem("旧仓映射到新合约", "notional")
        rollover_map.addItem("不接仓，新主力重新开", "signal")
        rollover_map.setToolTip(
            "只在勾了「按主力合约换月」的回测、优化、交叉测试里生效。\n"
            "旧仓映射：换月时旧合约平掉，同一方向按价差搬到新主力。\n"
            "不接仓：旧合约平掉，新主力等策略自己再出信号。\n"
            "实盘按策略腿上填的那张合约交易，不会自动换月。"
        )
        form.add(
            "换月接仓",
            rollover_map,
            "回测勾了主力换月才用；实盘不自动换月。默认把旧仓映射到新合约",
        )

        self._combo_widgets["option_live_enabled"] = option_live = QCheckBox("允许期权实盘")
        option_live.setToolTip("关=真实账户只平不开期权，仿真账户不受影响")
        form.add("允许期权实盘", option_live, "账户开通期权权限后再打开；仿真账户不受影响")

        self._combo_widgets["auto_shutdown"] = shutdown = QCheckBox("收盘后关机")
        shutdown.setToolTip("开=当日最后清仓后再关电脑；倒计时内可 shutdown /a 取消")
        form.add("收盘后关机", shutdown, "开=当日最后清仓后再关电脑；有夜盘会等到夜里")

        card.body().addWidget(form)
        self.universe_summary = QLabel("")
        self.universe_summary.setObjectName("CardNote")
        self.universe_summary.setWordWrap(True)
        card.body().addWidget(self.universe_summary)
        return card

    def _build_universe_row(self) -> QWidget:
        host = QWidget()
        row = QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        label = QLabel("品种与合约表")
        label.setStyleSheet("color: #8A94A6;")
        label.setMinimumWidth(76)
        row.addWidget(label)
        self._combo_widgets["universe_table"] = self.universe_path = QLineEdit()
        self.universe_path.setPlaceholderText("config/品种与合约.xlsx")
        self.universe_path.setMinimumWidth(240)
        row.addWidget(self.universe_path)
        open_btn = QPushButton("打开表格")
        open_btn.setObjectName("Ghost")
        open_btn.clicked.connect(self.open_universe_table)
        row.addWidget(open_btn)
        reload_btn = QPushButton("重新读取")
        reload_btn.setObjectName("Ghost")
        reload_btn.clicked.connect(lambda: self.reload_universe_table())
        row.addWidget(reload_btn)
        refresh_btn = QPushButton("刷新全市场主力")
        refresh_btn.setObjectName("Primary")
        refresh_btn.clicked.connect(self.refresh_universe_from_tq)
        row.addWidget(refresh_btn)
        row.addStretch(1)
        return host

    def _build_entry_card(self) -> Card:
        card = Card("开仓设置（所有策略共用）", "决定这一根 K 线收线前还是收线后才进")
        form = FormGrid()
        self._combo_widgets["entry_mode"] = entry = QComboBox()
        for code, label in ENTRY_MODE_LABELS.items():
            entry.addItem(label, code)
        form.add("开仓触发方式", entry)
        card.body().addWidget(form)
        note = QLabel(
            "触发即开仓：盘中用未收线K线的最高/最低碰到触发价就市价开仓，不等收线。\n"
            "支持：日内实体、趋势跟随、SuperTrend、布林突破、以损定开、凯利突破、"
            "SAR波段、长线箱体、双周期通道。\n"
            "其余策略（双均线、均线波段、多因子、长线趋势、双周期分型、自定义规则）"
            "没有固定触发价，仍按收盘价确认。"
        )
        note.setObjectName("CardNote")
        note.setWordWrap(True)
        card.body().addWidget(note)
        return card

    def _build_stop_card(self) -> Card:
        card = Card("止损设置（所有策略共用）", "止损周期在策略腿的「止损」里单独设置；这里决定触发方式和策略外通用止损")
        row = QHBoxLayout()
        row.setSpacing(12)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(8)
        left_form = FormGrid()
        self._combo_widgets["stop_mode"] = stop_mode = QComboBox()
        for code, label in STOP_MODE_LABELS.items():
            stop_mode.addItem(label, code)
        left_form.add("止损触发方式", stop_mode, "触及=碰线就走；收盘=收线确认")

        self._combo_widgets["generic_stop_kind"] = kind = QComboBox()
        for code, label in GENERIC_STOP_LABELS.items():
            kind.addItem(label, code)
        left_form.add("通用止损", kind, "独立于策略自身止损，谁先触发就平")
        left_layout.addWidget(left_form)
        left_note = QLabel(
            "通用止损叠加在策略自身止损之外；策略腿里的「止损」字段可以单独覆盖这条腿。\n"
            "通用止损本身也在优化网格里：精简/标准只比类型，完整再搜回看根数、SAR 步长和 ATR 参数。"
        )
        left_note.setObjectName("CardNote")
        left_note.setWordWrap(True)
        left_layout.addWidget(left_note)
        left_layout.addStretch(1)

        right = QFrame()
        right.setObjectName("CardInner")
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(12, 10, 12, 12)
        right_layout.setSpacing(6)
        title = QLabel("通用止损参数")
        title.setStyleSheet("color: #0A84FF; font-weight: 600;")
        right_layout.addWidget(title)
        self.stop_panel_note = QLabel("")
        self.stop_panel_note.setObjectName("CardNote")
        self.stop_panel_note.setWordWrap(True)
        right_layout.addWidget(self.stop_panel_note)
        self.stop_stack = QStackedWidget()
        self._stop_panels: dict[str, QWidget] = {}
        self._stop_kind_order: list[str] = []
        self._build_stop_panels()
        right_layout.addWidget(self.stop_stack)
        right_layout.addStretch(1)
        right.setMinimumWidth(330)

        row.addWidget(left, 1)
        row.addWidget(right, 1)
        card.body().addLayout(row)
        kind.currentIndexChanged.connect(self._on_stop_kind_changed)
        self._on_stop_kind_changed()
        return card

    def _stop_panel(self, kind: str) -> tuple[QWidget, FormGrid]:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        form = FormGrid()
        layout.addWidget(form)
        self._stop_panels[kind] = panel
        self._stop_kind_order.append(kind)
        self.stop_stack.addWidget(panel)
        return panel, form

    def _build_stop_panels(self) -> None:
        off_panel, _ = self._stop_panel("off")
        off_layout = off_panel.layout()
        off_note = QLabel("当前关闭。上面选 SAR / 前高低点 / Chandelier 吊灯 / 盈利1ATR后保本，这里会出现对应参数。")
        off_note.setObjectName("CardNote")
        off_note.setWordWrap(True)
        off_layout.addWidget(off_note)

        _, sar_form = self._stop_panel("sar")
        self._combo_widgets["generic_sar_start"] = sar_start = _double(0.02, 0.02)
        sar_form.add("SAR初始加速", sar_start, "默认 0.02，常用 0.01~0.04")
        self._combo_widgets["generic_sar_step"] = sar_step = _double(0.02, 0.02)
        sar_form.add("SAR加速步长", sar_step, "默认 0.02；越大越灵敏")
        self._combo_widgets["generic_sar_max"] = sar_max = _double(0.2, 0.2)
        sar_form.add("SAR加速上限", sar_max, "默认 0.2，常用 0.1~0.3")

        _, prior_form = self._stop_panel("prior_extreme")
        self._combo_widgets["generic_lookback"] = lookback = _int(20, 20, low=1, high=500)
        prior_form.add("回看根数", lookback, "最近 N 根，2~200，默认 20")

        _, chandelier_form = self._stop_panel("chandelier")
        self._combo_widgets["chandelier_lookback"] = chand_lookback = _int(20, 20, low=1, high=500)
        chandelier_form.add("回看根数", chand_lookback, "最近 N 根，2~200，默认 20")
        self._combo_widgets["generic_atr_period"] = atr_period = _int(14, 14, low=1, high=500)
        chandelier_form.add("ATR根数", atr_period, "默认 14，常用 10~20")
        self._combo_widgets["generic_atr_mult"] = atr_mult = _double(3.0, 3.0, decimals=2)
        chandelier_form.add("ATR倍数", atr_mult, "默认 3.0，常用 2.5~4")

        _, be_form = self._stop_panel("breakeven")
        self._combo_widgets["generic_be_atr_mult"] = be_mult = _double(1.0, 1.0, decimals=2)
        be_form.add(
            "浮盈触发倍数",
            be_mult,
            "单位 ATR，默认 1.0；越小越早保本，也越容易被正常回踩扫掉",
        )

    def _build_alert_card(self) -> Card:
        """通知通道卡片：external 开关 + 单通道编辑 + min_level + 限流 + 测试发送 + stats。"""

        card = Card(
            "通知通道",
            "熔断、断线、对账差异等事件推到手机；支持多通道同时发。"
            "通道凭据只存本地 config/config.yaml，日志不打印。",
        )
        form = FormGrid()

        # external 下拉
        self._combo_widgets["alert_external"] = external = QComboBox()
        external.addItem("关闭", "off")
        external.addItem("单通道（webhook 兼容）", "webhook")
        external.addItem("多通道", "channels")
        form.add("外发开关", external, "关闭后任何告警都不外发；重启进程生效")
        external.currentIndexChanged.connect(lambda *_: self.mark_dirty())

        # kind 下拉
        self._combo_widgets["alert_kind"] = kind_combo = QComboBox()
        kind_labels = {
            "feishu": "飞书机器人",
            "dingtalk": "钉钉机器人",
            "serverchan": "Server酱（微信）",
            "pushplus": "PushPlus（微信）",
            "email": "邮件 SMTP",
        }
        for k, label in kind_labels.items():
            kind_combo.addItem(label, k)
        form.add("通道类型", kind_combo)

        # 凭据面板：按 kind 动态显示不同字段
        creds_container = QWidget()
        creds_layout = QVBoxLayout(creds_container)
        creds_layout.setContentsMargins(0, 0, 0, 0)
        creds_layout.setSpacing(6)

        # 飞书 url（独立）
        self.alert_feishu_url = QLineEdit()
        self.alert_feishu_url.setPlaceholderText("https://open.feishu.cn/open-apis/bot/v2/hook/xxx")
        self.alert_feishu_url.textEdited.connect(lambda *_: self.mark_dirty())

        # 钉钉 url（独立）
        self.alert_dingtalk_url = QLineEdit()
        self.alert_dingtalk_url.setPlaceholderText("https://oapi.dingtalk.com/robot/send?access_token=xxx")
        self.alert_dingtalk_url.textEdited.connect(lambda *_: self.mark_dirty())

        # Server酱：key
        self.alert_serverchan_key = QLineEdit()
        self.alert_serverchan_key.setPlaceholderText("SCT123456Tabcdefghijk")
        self.alert_serverchan_key.textEdited.connect(lambda *_: self.mark_dirty())

        # PushPlus：token
        self.alert_pushplus_token = QLineEdit()
        self.alert_pushplus_token.setPlaceholderText("abcdefghijklmnop")
        self.alert_pushplus_token.textEdited.connect(lambda *_: self.mark_dirty())

        # 邮件：host + port + user + pass + from + to + tls
        self.alert_smtp_host = QLineEdit()
        self.alert_smtp_host.setPlaceholderText("smtp.qq.com")
        self.alert_smtp_host.textEdited.connect(lambda *_: self.mark_dirty())

        self.alert_smtp_port = QSpinBox()
        self.alert_smtp_port.setRange(1, 65535)
        self.alert_smtp_port.setValue(465)
        self.alert_smtp_port.setSuffix(" 端口")
        self.alert_smtp_port.valueChanged.connect(lambda *_: self.mark_dirty())

        self.alert_smtp_user = QLineEdit()
        self.alert_smtp_user.setPlaceholderText("xxx@qq.com")
        self.alert_smtp_user.textEdited.connect(lambda *_: self.mark_dirty())

        self.alert_smtp_pass = QLineEdit()
        self.alert_smtp_pass.setEchoMode(QLineEdit.Password)
        self.alert_smtp_pass.setPlaceholderText("SMTP 授权码")
        self.alert_smtp_pass.textEdited.connect(lambda *_: self.mark_dirty())

        self.alert_smtp_from = QLineEdit()
        self.alert_smtp_from.setPlaceholderText("xxx@qq.com（可选，默认同 user）")
        self.alert_smtp_from.textEdited.connect(lambda *_: self.mark_dirty())

        self.alert_smtp_to = QLineEdit()
        self.alert_smtp_to.setPlaceholderText("b@163.com, c@gmail.com")
        self.alert_smtp_to.textEdited.connect(lambda *_: self.mark_dirty())

        self.alert_smtp_use_tls = QCheckBox("启用 TLS（465 默认启用，587 STARTTLS）")
        self.alert_smtp_use_tls.setChecked(True)
        self.alert_smtp_use_tls.toggled.connect(lambda *_: self.mark_dirty())

        # 用 QStackedWidget 按 kind 切换
        self.alert_creds_stack = QStackedWidget()

        feishu_page = QWidget()
        fl = QVBoxLayout(feishu_page)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.addWidget(QLabel("飞书 Webhook URL："))
        fl.addWidget(self.alert_feishu_url)

        dingtalk_page = QWidget()
        dl = QVBoxLayout(dingtalk_page)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.addWidget(QLabel("钉钉 Webhook URL："))
        dl.addWidget(self.alert_dingtalk_url)

        # serverchan
        sc_page = QWidget()
        scl = QVBoxLayout(sc_page)
        scl.setContentsMargins(0, 0, 0, 0)
        scl.addWidget(QLabel("Server酱 SendKey："))
        scl.addWidget(self.alert_serverchan_key)

        # pushplus
        pp_page = QWidget()
        ppl = QVBoxLayout(pp_page)
        ppl.setContentsMargins(0, 0, 0, 0)
        ppl.addWidget(QLabel("PushPlus Token："))
        ppl.addWidget(self.alert_pushplus_token)

        # email
        email_page = QWidget()
        el = QVBoxLayout(email_page)
        el.setContentsMargins(0, 0, 0, 0)
        el.setSpacing(6)
        row1 = QHBoxLayout()
        row1.setSpacing(8)
        row1.addWidget(QLabel("SMTP 服务器"))
        self.alert_smtp_host.setMinimumWidth(200)
        row1.addWidget(self.alert_smtp_host, 1)
        row1.addWidget(self.alert_smtp_port)
        el.addLayout(row1)
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        row2.addWidget(QLabel("用户"))
        self.alert_smtp_user.setMinimumWidth(180)
        row2.addWidget(self.alert_smtp_user, 1)
        row2.addWidget(QLabel("授权码"))
        self.alert_smtp_pass.setMinimumWidth(180)
        row2.addWidget(self.alert_smtp_pass, 1)
        el.addLayout(row2)
        row3 = QHBoxLayout()
        row3.setSpacing(8)
        row3.addWidget(QLabel("发件人"))
        self.alert_smtp_from.setMinimumWidth(180)
        row3.addWidget(self.alert_smtp_from, 1)
        row3.addWidget(QLabel("收件人（逗号分隔）"))
        self.alert_smtp_to.setMinimumWidth(240)
        row3.addWidget(self.alert_smtp_to, 1)
        el.addLayout(row3)
        el.addWidget(self.alert_smtp_use_tls)

        self.alert_creds_stack.addWidget(feishu_page)    # index 0
        self.alert_creds_stack.addWidget(dingtalk_page)  # index 1
        self.alert_creds_stack.addWidget(sc_page)        # index 2
        self.alert_creds_stack.addWidget(pp_page)        # index 3
        self.alert_creds_stack.addWidget(email_page)     # index 4

        # kind → stack index 映射
        self._alert_kind_to_stack = {
            "feishu": 0,
            "dingtalk": 1,
            "serverchan": 2,
            "pushplus": 3,
            "email": 4,
        }

        kind_combo.currentIndexChanged.connect(
            lambda *_: self.alert_creds_stack.setCurrentIndex(
                self._alert_kind_to_stack.get(kind_combo.currentData() or "feishu", 0)
            )
        )

        form.add("凭据", self.alert_creds_stack)

        # min_level
        self._combo_widgets["alert_min_level"] = level_combo = QComboBox()
        level_combo.addItem("警告（warning）", "warning")
        level_combo.addItem("错误（error）", "error")
        form.add("最低级别", level_combo, "低于此级别的告警不外发")
        level_combo.currentIndexChanged.connect(lambda *_: self.mark_dirty())

        # rate_limit
        self._combo_widgets["alert_rate_limit"] = rate = QSpinBox()
        rate.setRange(0, 9999)
        rate.setValue(10)
        rate.setSuffix(" 条/小时")
        rate.setSpecialValueText("不限")
        form.add("每小时限流", rate, "0 表示不限；同一 code 超过就只记本地")
        rate.valueChanged.connect(lambda *_: self.mark_dirty())

        card.body().addWidget(form)

        # 底部行：测试发送按钮 + stats
        bottom = QHBoxLayout()
        bottom.setSpacing(10)

        test_btn = QPushButton("测试发送")
        test_btn.setObjectName("Primary")
        test_btn.setToolTip("保存后点这里会立即发一条测试告警到已配置通道")
        test_btn.clicked.connect(self._on_alert_test_send)
        bottom.addWidget(test_btn)

        self._alert_stats = QLabel("已发 0 · 失败 0 · 队列丢 0")
        self._alert_stats.setObjectName("CardNote")
        bottom.addWidget(self._alert_stats, 1)

        card.body().addLayout(bottom)

        # 定时刷新 stats（每 2 秒）
        self._alert_stats_timer = QTimer(self)
        self._alert_stats_timer.setInterval(2000)
        self._alert_stats_timer.timeout.connect(self._refresh_alert_stats)
        self._alert_stats_timer.start()

        # 初始填充（等 reload）
        self._alert_loading = False

        return card

    def _build_remote_control_card(self) -> Card:
        """飞书遥控收指令：与外发 Webhook 独立；默认关。"""
        card = Card(
            "飞书遥控（收指令）",
            "本机界面常开时，可用飞书自建应用长连接远程「停止/启动常驻、查状态」。"
            "群自定义机器人 Webhook 只能外发，收指令必须另建企业自建应用。"
            "App Secret 请放环境变量，不要写进日志。",
        )
        form = FormGrid()

        self.remote_enabled = QCheckBox("开启飞书遥控")
        self.remote_enabled.toggled.connect(lambda *_: self.mark_dirty())
        form.add("开关", self.remote_enabled, "关掉后不收任何指令；保存配置后生效")

        self.remote_app_id = QLineEdit()
        self.remote_app_id.setPlaceholderText("cli_xxxxxxxx")
        self.remote_app_id.textEdited.connect(lambda *_: self.mark_dirty())
        form.add("App ID", self.remote_app_id, "飞书开放平台 → 自建应用 → 凭证与基础信息")

        self.remote_secret_env = QLineEdit()
        self.remote_secret_env.setPlaceholderText("FEISHU_APP_SECRET")
        self.remote_secret_env.textEdited.connect(lambda *_: self.mark_dirty())
        form.add("密钥环境变量名", self.remote_secret_env, "本机设置该变量为 App Secret；界面不存密钥正文")

        self.remote_allow_ids = QLineEdit()
        self.remote_allow_ids.setPlaceholderText("ou_xxx, ou_yyy")
        self.remote_allow_ids.textEdited.connect(lambda *_: self.mark_dirty())
        form.add("白名单 open_id", self.remote_allow_ids, "空=拒绝所有人；多个用逗号分隔")

        self.remote_prefix = QLineEdit()
        self.remote_prefix.setPlaceholderText("遥控")
        self.remote_prefix.textEdited.connect(lambda *_: self.mark_dirty())
        form.add("指令前缀", self.remote_prefix, "必须发「前缀 + 空格 + 停止常驻/启动常驻/状态」")

        self.remote_rate = QSpinBox()
        self.remote_rate.setRange(0, 120)
        self.remote_rate.setValue(6)
        self.remote_rate.setSuffix(" 次/分钟")
        self.remote_rate.setSpecialValueText("不限")
        self.remote_rate.valueChanged.connect(lambda *_: self.mark_dirty())
        form.add("每分钟限流", self.remote_rate, "同一用户超过后本分钟不再执行")

        card.body().addWidget(form)

        tip = QLabel(
            "步骤：建自建应用 → 开「机器人」→ 权限必须含 "
            "im:message.p2p_msg:readonly 与 im:message:send_as_bot → "
            "本机先连上长连接，再在后台选「长连接」并订阅 im.message.receive_v1 → "
            "每次改权限/事件都要发布版本 → 白名单可先填 ou_pending，连上后新发「遥控 状态」抄回执里的 ou_。"
            "可选依赖：pip install lark-oapi"
        )
        tip.setObjectName("CardNote")
        tip.setWordWrap(True)
        card.body().addWidget(tip)

        row = QHBoxLayout()
        test_btn = QPushButton("测试解析")
        test_btn.setObjectName("Ghost")
        test_btn.setToolTip("用本页前缀试解析「停止常驻」，不启停常驻、不连飞书")
        test_btn.clicked.connect(self._on_remote_parse_test)
        row.addWidget(test_btn)
        row.addStretch(1)
        card.body().addLayout(row)
        return card

    def _on_stop_kind_changed(self, *_args: object) -> None:
        kind = str(self._combo_widgets["generic_stop_kind"].currentData() or "off")  # type: ignore[attr-defined]
        if kind not in self._stop_panels:
            kind = "off"
        # 前高低点和 Chandelier 共用同一个「回看根数」，切类型时把当前值带过去，避免另一项被悄悄改掉。
        previous = getattr(self, "_stop_kind_current", "")
        source_key = "chandelier_lookback" if previous in {"chandelier", "sar", "off", "breakeven"} else "generic_lookback"
        if previous and previous != kind:
            value = self._combo_widgets[source_key].value()  # type: ignore[attr-defined]
            for key in ("generic_lookback", "chandelier_lookback"):
                widget = self._combo_widgets[key]
                if int(widget.value()) != int(value):  # type: ignore[attr-defined]
                    widget.blockSignals(True)  # type: ignore[attr-defined]
                    widget.setValue(int(value))  # type: ignore[attr-defined]
                    widget.blockSignals(False)  # type: ignore[attr-defined]
        self._stop_kind_current = kind
        self.stop_stack.setCurrentWidget(self._stop_panels[kind])
        notes = {
            "off": "只用各策略自身的止损，不额外加公共止损。",
            "sar": "按止损周期的K线算 SAR。刚开仓时 SAR 若还在持仓反方向，先不启用，等它转向后再生效。",
            "prior_extreme": "多单守最近 N 根最低，空单守最近 N 根最高；窗口不含当前这根。",
            "chandelier": "多单止损=最近 N 根最高−k×ATR，空单=最近 N 根最低+k×ATR；随新高/新低移动。",
            "breakeven": "开仓后浮盈达到 k×ATR，就把止损抬到开仓价；没赚到之前不生效。",
        }
        self.stop_panel_note.setText(notes.get(kind, ""))

    # ---------- 数据 ----------
    @wrap_slot
    def reload(self) -> None:
        # 记下当前选中的存档：重新读配置后仍停在那一份，不要跳回第一条。
        # 一键应用后「保存当前页配置」再触发本页 reload 时，下拉也必须留在刚应用的那份。
        keep_preset = self._preset_ids.get(self.preset_combo.currentText()) or None
        self.context.reload()
        self._dirty = False
        self.status.setText("修改后点「保存当前页配置」写回 config.yaml；切到其他页会自动保存")
        self.status.setStyleSheet("")
        values = read_combo(self.context.cfg)
        # 显示当前启用账本的权益，和「账户分析」的当前余额同一个数。
        # 配置里的 risk.capital 只在登录、成交入账时写盘；持仓时动态权益随行情跳，
        # 只读这一格不该停在上一次写盘的数字上。
        values["capital"] = self._display_capital(float(values["capital"]))
        self._loading = True
        try:
            self._fill_combo(values)
        finally:
            self._loading = False
        self._refresh_universe_summary()
        self._refresh_presets(keep_preset)

    def _display_capital(self, stored: float) -> float:
        """当前启用账本的权益；读不到账本时退回配置里的账户权益。

        华泰账取柜台动态权益，同花顺账取资金变动合计，口径与「账户分析」一致。
        """
        try:
            from src.risk.dynamic import live_equity_and_peak

            equity, _peak = live_equity_and_peak(self.context.root_dir)
        except Exception:  # noqa: BLE001 - 读账本失败只影响这一格显示
            return stored
        if equity is not None and float(equity) > 0:
            return round(float(equity), 2)
        return stored

    def _fill_combo(self, values: dict[str, Any]) -> None:
        source = self._combo_widgets["source"]
        index = source.findData(values["source"])  # type: ignore[attr-defined]
        source.setCurrentIndex(max(0, index))  # type: ignore[attr-defined]
        self._combo_widgets["scan_interval"].setValue(int(values["scan_interval"]))  # type: ignore[attr-defined]
        self._combo_widgets["login_times"].setText(", ".join(values.get("login_times") or []))  # type: ignore[attr-defined]
        self._combo_widgets["allow_live"].setChecked(bool(values["allow_live"]))  # type: ignore[attr-defined]

        scope = self._combo_widgets["session_scope"]
        index = scope.findData(values["session_scope"])  # type: ignore[attr-defined]
        scope.setCurrentIndex(max(0, index))  # type: ignore[attr-defined]
        sizing = self._combo_widgets["sizing_mode"]
        index = sizing.findData(values["sizing_mode"])  # type: ignore[attr-defined]
        sizing.setCurrentIndex(max(0, index))  # type: ignore[attr-defined]
        self._combo_widgets["capital"].setValue(float(values["capital"]))  # type: ignore[attr-defined]

        self._combo_widgets["max_entry_slip_atr"].setValue(float(values["max_entry_slip_atr"]))  # type: ignore[attr-defined]
        self._combo_widgets["max_entry_slip_points"].setValue(float(values["max_entry_slip_points"]))  # type: ignore[attr-defined]
        self._combo_widgets["open_wait_signal_bars"].setValue(int(values.get("open_wait_signal_bars", 0) or 0))  # type: ignore[attr-defined]
        self._combo_widgets["skip_open_gap_atr_mult"].setValue(float(values.get("skip_open_gap_atr_mult", 2.0) or 0))  # type: ignore[attr-defined]
        self._combo_widgets["trade_volume"].setValue(int(values["trade_volume"]))  # type: ignore[attr-defined]
        table = str(values.get("universe_table") or "").strip()
        if not table:
            from src.risk.universe_table import DEFAULT_REL_PATH

            table = DEFAULT_REL_PATH
        self.universe_path.setText(table)
        self._combo_widgets["flatten_times"].setText(", ".join(values["flatten_times"]))  # type: ignore[attr-defined]
        self._combo_widgets["flatten_at_close"].setChecked(bool(values["flatten_at_close"]))  # type: ignore[attr-defined]
        rollover_map = self._combo_widgets["rollover_map"]
        index = rollover_map.findData(str(values.get("rollover_map") or "notional"))  # type: ignore[attr-defined]
        rollover_map.setCurrentIndex(max(0, index))  # type: ignore[attr-defined]
        self._combo_widgets["option_live_enabled"].setChecked(bool(values["option_live_enabled"]))  # type: ignore[attr-defined]
        self._combo_widgets["auto_shutdown"].setChecked(bool(values["auto_shutdown"]))  # type: ignore[attr-defined]

        entry = self._combo_widgets["entry_mode"]
        index = entry.findData(values["entry_mode"])  # type: ignore[attr-defined]
        entry.setCurrentIndex(max(0, index))  # type: ignore[attr-defined]

        stop_mode = self._combo_widgets["stop_mode"]
        index = stop_mode.findData(values["stop_mode"])  # type: ignore[attr-defined]
        stop_mode.setCurrentIndex(max(0, index))  # type: ignore[attr-defined]
        kind = self._combo_widgets["generic_stop_kind"]
        index = kind.findData(values["generic_stop_kind"])  # type: ignore[attr-defined]
        kind.setCurrentIndex(max(0, index))  # type: ignore[attr-defined]
        self._combo_widgets["generic_lookback"].setValue(int(values["generic_lookback"]))  # type: ignore[attr-defined]
        self._combo_widgets["chandelier_lookback"].setValue(int(values["generic_lookback"]))  # type: ignore[attr-defined]
        self._combo_widgets["generic_atr_period"].setValue(int(values["generic_atr_period"]))  # type: ignore[attr-defined]
        self._combo_widgets["generic_atr_mult"].setValue(float(values["generic_atr_mult"]))  # type: ignore[attr-defined]
        self._combo_widgets["generic_sar_start"].setValue(float(values["generic_sar_start"]))  # type: ignore[attr-defined]
        self._combo_widgets["generic_sar_step"].setValue(float(values["generic_sar_step"]))  # type: ignore[attr-defined]
        self._combo_widgets["generic_sar_max"].setValue(float(values["generic_sar_max"]))  # type: ignore[attr-defined]
        self._combo_widgets["generic_be_atr_mult"].setValue(float(values["generic_be_atr_mult"]))  # type: ignore[attr-defined]
        self._fill_alert(values)
        self._fill_remote_control()
        self._on_stop_kind_changed()

    def _combo_values(self) -> dict[str, Any]:
        source = self._combo_widgets["source"]
        scope = self._combo_widgets["session_scope"]
        sizing = self._combo_widgets["sizing_mode"]
        entry = self._combo_widgets["entry_mode"]
        stop_mode = self._combo_widgets["stop_mode"]
        kind = self._combo_widgets["generic_stop_kind"]
        kind_code = str(kind.currentData() or "off")  # type: ignore[attr-defined]
        lookback = (
            self._combo_widgets["generic_lookback"].value()  # type: ignore[attr-defined]
            if kind_code == "prior_extreme"
            else self._combo_widgets["chandelier_lookback"].value()  # type: ignore[attr-defined]
        )
        return {
            "source": str(source.currentData() or "akshare"),  # type: ignore[attr-defined]
            "scan_interval": int(self._combo_widgets["scan_interval"].value()),  # type: ignore[attr-defined]
            "allow_live": self._combo_widgets["allow_live"].isChecked(),  # type: ignore[attr-defined]
            "option_live_enabled": self._combo_widgets["option_live_enabled"].isChecked(),  # type: ignore[attr-defined]
            "entry_mode": str(entry.currentData() or "close"),  # type: ignore[attr-defined]
            "session_scope": str(scope.currentData() or "all"),  # type: ignore[attr-defined]
            "sizing_mode": str(sizing.currentData() or "risk_pct"),  # type: ignore[attr-defined]
            "universe_table": self.universe_path.text().strip(),
            "trade_volume": int(self._combo_widgets["trade_volume"].value()),  # type: ignore[attr-defined]
            "flatten_times": text_to_clocks(self._combo_widgets["flatten_times"].text()),  # type: ignore[attr-defined]
            "login_times": text_to_clocks(self._combo_widgets["login_times"].text()),  # type: ignore[attr-defined]
            "flatten_at_close": self._combo_widgets["flatten_at_close"].isChecked(),  # type: ignore[attr-defined]
            "rollover_map": str(self._combo_widgets["rollover_map"].currentData() or "notional"),  # type: ignore[attr-defined]
            "auto_shutdown": self._combo_widgets["auto_shutdown"].isChecked(),  # type: ignore[attr-defined]
            "stop_mode": str(stop_mode.currentData() or "close"),  # type: ignore[attr-defined]
            "generic_stop_kind": kind_code,
            "generic_lookback": int(lookback),
            "generic_atr_period": int(self._combo_widgets["generic_atr_period"].value()),  # type: ignore[attr-defined]
            "generic_atr_mult": float(self._combo_widgets["generic_atr_mult"].value()),  # type: ignore[attr-defined]
            "generic_sar_start": float(self._combo_widgets["generic_sar_start"].value()),  # type: ignore[attr-defined]
            "generic_sar_step": float(self._combo_widgets["generic_sar_step"].value()),  # type: ignore[attr-defined]
            "generic_sar_max": float(self._combo_widgets["generic_sar_max"].value()),  # type: ignore[attr-defined]
            "generic_be_atr_mult": float(self._combo_widgets["generic_be_atr_mult"].value()),  # type: ignore[attr-defined]
            "max_entry_slip_atr": float(self._combo_widgets["max_entry_slip_atr"].value()),  # type: ignore[attr-defined]
            "max_entry_slip_points": float(self._combo_widgets["max_entry_slip_points"].value()),  # type: ignore[attr-defined]
            "open_wait_signal_bars": int(self._combo_widgets["open_wait_signal_bars"].value()),  # type: ignore[attr-defined]
            "skip_open_gap_atr_mult": float(self._combo_widgets["skip_open_gap_atr_mult"].value()),  # type: ignore[attr-defined]
        }

    def _collect_cfg(self) -> dict[str, Any]:
        cfg = copy.deepcopy(self.context.cfg)
        apply_combo(cfg, self._combo_values())
        # alerts 是 runtime.alerts 嵌套结构，apply_combo 不处理，单独组装
        alert_cfg = self._collect_alerts_from_ui()
        runtime = cfg.setdefault("runtime", {})
        if alert_cfg is not None:
            if alert_cfg:
                runtime["alerts"] = alert_cfg
            elif "alerts" in runtime:
                del runtime["alerts"]
        runtime["remote_control"] = self._collect_remote_control_from_ui()
        return cfg

    # ---------- 飞书遥控：UI ↔ 配置 ----------
    def _fill_remote_control(self) -> None:
        runtime = self.context.cfg.get("runtime") or {}
        box = runtime.get("remote_control") or {}
        if not isinstance(box, dict):
            box = {}
        enabled = box.get("enabled", False)
        if isinstance(enabled, str):
            on = enabled.strip().lower() in {"1", "true", "yes", "on"}
        else:
            on = bool(enabled)
        self.remote_enabled.setChecked(on)
        self.remote_app_id.setText(str(box.get("app_id") or ""))
        self.remote_secret_env.setText(str(box.get("app_secret_env") or "FEISHU_APP_SECRET"))
        ids = box.get("allow_open_ids") or []
        if isinstance(ids, list):
            self.remote_allow_ids.setText(", ".join(str(x).strip() for x in ids if str(x).strip()))
        else:
            self.remote_allow_ids.setText(str(ids or ""))
        self.remote_prefix.setText(str(box.get("command_prefix") or "遥控"))
        try:
            self.remote_rate.setValue(int(box.get("rate_limit_per_minute", 6)))
        except (TypeError, ValueError):
            self.remote_rate.setValue(6)

    def _collect_remote_control_from_ui(self) -> dict[str, Any]:
        ids = [
            part.strip()
            for part in self.remote_allow_ids.text().replace("，", ",").split(",")
            if part.strip()
        ]
        return {
            "enabled": bool(self.remote_enabled.isChecked()),
            "provider": "feishu",
            "app_id": self.remote_app_id.text().strip(),
            "app_secret_env": self.remote_secret_env.text().strip() or "FEISHU_APP_SECRET",
            "allow_open_ids": ids,
            "command_prefix": self.remote_prefix.text().strip() or "遥控",
            "allowed_chats": ["p2p"],
            "rate_limit_per_minute": int(self.remote_rate.value()),
        }

    @wrap_slot
    def _on_remote_parse_test(self) -> None:
        from src.ops.remote_control import parse_command

        prefix = self.remote_prefix.text().strip() or "遥控"
        sample = f"{prefix} 停止常驻"
        code = parse_command(sample, prefix=prefix)
        if code:
            info(self, "解析成功", f"示例「{sample}」→ 指令码 {code}\n不会启停常驻，也不会连接飞书。")
        else:
            warn(self, "解析失败", f"示例「{sample}」无法识别。请检查前缀是否正确。")

    # ---------- 通知通道：UI ↔ 配置 ----------
    def _fill_alert(self, _values: dict[str, Any]) -> None:
        """reload 时把 runtime.alerts 回填到卡片。"""
        runtime = self.context.cfg.get("runtime") or {}
        alerts = runtime.get("alerts") or {}
        if not isinstance(alerts, dict):
            alerts = {}

        external = str(alerts.get("external") or "off").strip().lower()
        ext_combo = self._combo_widgets["alert_external"]
        ext_index = ext_combo.findData(external)
        ext_combo.setCurrentIndex(max(0, ext_index))

        # 单通道 webhook 兼容旧格式；多通道只显示第一个通道的 kind/凭据（简化）
        kind = "feishu"
        channel_raw: dict[str, Any] = {}
        if external == "webhook":
            webhook = alerts.get("webhook") or {}
            if isinstance(webhook, dict):
                kind = str(webhook.get("kind") or "feishu").strip().lower()
                channel_raw = dict(webhook)
        elif external == "channels":
            channels = alerts.get("channels") or []
            if isinstance(channels, list) and channels:
                first = channels[0]
                if isinstance(first, dict):
                    kind = str(first.get("kind") or "feishu").strip().lower()
                    channel_raw = dict(first)

        kind_combo = self._combo_widgets["alert_kind"]
        kind_index = kind_combo.findData(kind)
        kind_combo.setCurrentIndex(max(0, kind_index))
        self.alert_creds_stack.setCurrentIndex(self._alert_kind_to_stack.get(kind, 0))

        # 凭据
        url_val = str(channel_raw.get("url") or "")
        self.alert_feishu_url.setText(url_val)
        self.alert_dingtalk_url.setText(url_val)  # reload 时两个都填，collect 时按 kind 取
        self.alert_serverchan_key.setText(str(channel_raw.get("key") or channel_raw.get("sct_key") or ""))
        self.alert_pushplus_token.setText(str(channel_raw.get("token") or channel_raw.get("push_token") or ""))
        self.alert_smtp_host.setText(str(channel_raw.get("smtp_host") or channel_raw.get("host") or ""))
        try:
            self.alert_smtp_port.setValue(int(channel_raw.get("smtp_port") or channel_raw.get("port") or 465))
        except (TypeError, ValueError):
            self.alert_smtp_port.setValue(465)
        self.alert_smtp_user.setText(str(channel_raw.get("smtp_user") or channel_raw.get("user") or ""))
        self.alert_smtp_pass.setText(str(channel_raw.get("smtp_pass") or channel_raw.get("password") or ""))
        self.alert_smtp_from.setText(str(channel_raw.get("smtp_from") or channel_raw.get("from") or ""))
        to_raw = channel_raw.get("smtp_to") or channel_raw.get("to") or []
        if isinstance(to_raw, list):
            self.alert_smtp_to.setText(", ".join(str(t) for t in to_raw))
        elif isinstance(to_raw, str):
            self.alert_smtp_to.setText(to_raw)
        self.alert_smtp_use_tls.setChecked(bool(channel_raw.get("smtp_use_tls", channel_raw.get("use_tls", True))))

        # min_level
        level = str(alerts.get("min_level") or "error").strip().lower()
        level_combo = self._combo_widgets["alert_min_level"]
        level_index = level_combo.findData(level)
        level_combo.setCurrentIndex(max(0, level_index))

        # rate_limit
        try:
            self._combo_widgets["alert_rate_limit"].setValue(int(alerts.get("rate_limit_per_hour", 10)))
        except (TypeError, ValueError):
            self._combo_widgets["alert_rate_limit"].setValue(10)

    def _collect_alerts_from_ui(self) -> dict[str, Any] | None:
        """把 UI 里的通知卡片内容组装成 runtime.alerts dict。external=off 返回 None。"""
        external = str(self._combo_widgets["alert_external"].currentData() or "off").strip().lower()
        if external == "off":
            return None

        kind = str(self._combo_widgets["alert_kind"].currentData() or "feishu").strip().lower()
        ch: dict[str, Any] = {"kind": kind}

        if kind == "feishu":
            url = self.alert_feishu_url.text().strip()
            if url:
                ch["url"] = url
        elif kind == "dingtalk":
            url = self.alert_dingtalk_url.text().strip()
            if url:
                ch["url"] = url
        elif kind == "serverchan":
            key = self.alert_serverchan_key.text().strip()
            if key:
                ch["key"] = key
        elif kind == "pushplus":
            token = self.alert_pushplus_token.text().strip()
            if token:
                ch["token"] = token
        elif kind == "email":
            host = self.alert_smtp_host.text().strip()
            user = self.alert_smtp_user.text().strip()
            pwd = self.alert_smtp_pass.text().strip()
            if not (host and user and pwd):
                return {"external": external}  # 凭据不完整就只写 external，通道自动无效
            ch["smtp_host"] = host
            ch["smtp_port"] = int(self.alert_smtp_port.value())
            ch["smtp_user"] = user
            ch["smtp_pass"] = pwd
            ch["smtp_use_tls"] = bool(self.alert_smtp_use_tls.isChecked())
            frm = self.alert_smtp_from.text().strip()
            if frm:
                ch["smtp_from"] = frm
            to_text = self.alert_smtp_to.text().strip()
            if to_text:
                ch["smtp_to"] = [s.strip() for s in to_text.split(",") if s.strip()]

        min_level = str(self._combo_widgets["alert_min_level"].currentData() or "error").strip().lower()
        rate_limit = int(self._combo_widgets["alert_rate_limit"].value())

        if external == "webhook":
            return {
                "external": "webhook",
                "min_level": min_level,
                "rate_limit_per_hour": rate_limit,
                "webhook": ch,
            }
        else:  # channels
            # 保留原配置里其他通道——UI 只编辑第一个；如果原来有 channels 列表，保留其余项
            runtime = self.context.cfg.get("runtime") or {}
            old_channels = (runtime.get("alerts") or {}).get("channels") or []
            rest = [c for c in old_channels if isinstance(c, dict) and str(c.get("kind")) != kind] if isinstance(old_channels, list) else []
            # 如果原来就有同 kind 的其他条目，把它们也带上（简化处理：只保留 kind 相同的第一个 + 其他 kind）
            return {
                "external": "channels",
                "min_level": min_level,
                "rate_limit_per_hour": rate_limit,
                "channels": [ch] + rest,
            }

    def _on_alert_test_send(self) -> None:
        """点测试按钮：用当前 UI 值组装 alerts → configure → 发一条测试告警。"""
        from src.ops.notify import configure as notify_configure, notify as notify_send

        try:
            alerts = self._collect_alerts_from_ui()
            if alerts is None or not alerts:
                self.status.setText("测试失败：外发开关是「关闭」")
                self.status.setStyleSheet("color: #f33;")
                return

            notify_configure({"runtime": {"alerts": alerts}})
            sent = notify_send({
                "level": "error",
                "code": "gui_test",
                "message": f"来自 config_page.py 的测试发送（{alerts.get('external')}）",
                "run_id": self.context.run_id if hasattr(self.context, "run_id") else "",
            })
            if sent:
                self.status.setText("测试告警已入队，2 秒后看右下角 stats 变化")
                self.status.setStyleSheet("color: #0a0;")
            else:
                cfg = notify_configure({"runtime": {"alerts": alerts}})
                self.status.setText(f"测试告警未入队（{cfg.problem or '配置校验未通过'}）")
                self.status.setStyleSheet("color: #f33;")
        except Exception as exc:  # noqa: BLE001
            self.status.setText(f"测试异常：{exc}")
            self.status.setStyleSheet("color: #f33;")

    def _refresh_alert_stats(self) -> None:
        """定时刷新 stats 标签（每 2 秒）。"""
        from src.ops.notify import stats as notify_stats

        try:
            s = notify_stats()
            channels = s.get("channels", {})
            per_ch = " · ".join(f"{n}: {v['sent']}发/{v['failed']}败" for n, v in channels.items())
            self._alert_stats.setText(
                f"已发 {s.get('total_sent', 0)} · 失败 {s.get('total_failed', 0)} · 队列丢 {s.get('dropped', 0)}"
                + (f" ｜ {per_ch}" if per_ch else "")
            )
        except Exception:  # noqa: BLE001
            self._alert_stats.setText("已发 0 · 失败 0 · 队列丢 0")

    def _refresh_universe_summary(self) -> None:
        risk = self.context.cfg.get("risk") or {}
        contracts = risk.get("contracts") if isinstance(risk.get("contracts"), dict) else {}
        path = self.universe_path.text().strip() or "config/品种与合约.xlsx"
        self.universe_summary.setText(
            f"当前表：{path}；已载入 {len(contracts)} 个品种的保证金/乘数/时段/清仓时刻。"
            "填了「清仓时刻」列就以表为准，路径和按钮只影响下次读取。"
        )

    # ---------- 配置存档 ----------
    def _refresh_presets(self, select_id: str | None = None) -> None:
        """刷新存档下拉；select_id 有值时停在那一份。"""
        from src.qt_ui.models.config_presets import load_presets

        if self._preset_renaming:
            self._set_rename_mode(False)
        items = load_presets(self.context.root_dir)
        self._preset_ids = {}
        labels: list[str] = []
        chosen = ""
        for item in items:
            label = str(item.get("name") or item.get("id") or "")
            vid = str(item.get("id") or "")
            if not label or not vid:
                continue
            if label in self._preset_ids:
                label = f"{label} ({vid})"
            if item.get("baseline"):
                label = f"⭐ {label}"
            self._preset_ids[label] = vid
            labels.append(label)
            if select_id and vid == select_id:
                chosen = label
        if not labels:
            labels = ["（还没有保存过配置）"]
        elif not chosen:
            chosen = labels[0]
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        self.preset_combo.addItems(labels)
        if chosen in labels:
            self.preset_combo.setCurrentText(chosen)
        self.preset_combo.blockSignals(False)
        # 存档名变化后重新按内容计算宽度。
        self.preset_combo.updateGeometry()
        self._update_reset_btn()

    def _update_reset_btn(self) -> None:
        """根据是否存在基线，切换「恢复出厂设置」/「恢复基线 ⭐」按钮文字。"""
        from src.qt_ui.models.config_presets import get_baseline

        baseline = get_baseline(self.context.root_dir)
        if baseline:
            self.reset_btn.setText("恢复基线 ⭐")
            self.reset_btn.setToolTip(
                f"一键回到基线存档「{baseline.get('name')}」，"
                f"而不是恢复出厂设置。常驻运行中需先停止。"
            )
        else:
            self.reset_btn.setText("恢复出厂设置")
            self.reset_btn.setToolTip("用 config.example.yaml 覆盖可编辑设置，保留账户/连接等运行必需项")

    def _reset_clicked(self) -> None:
        """根据是否有基线，分流到 restore_baseline 或 factory_reset。"""
        from src.qt_ui.models.config_presets import get_baseline

        if get_baseline(self.context.root_dir):
            self.restore_baseline()
        else:
            self.factory_reset()

    @wrap_slot
    def set_baseline_preset(self) -> None:
        """把选中的存档标记为基线；已标记的再点一次变成取消。"""
        from src.qt_ui.models.config_presets import clear_baseline, load_presets, set_baseline

        vid = self._preset_ids.get(self.preset_combo.currentText())
        if not vid:
            warn(self, "还没有存档", "请先点「保存当前页配置」，再来设基线。")
            return
        items = load_presets(self.context.root_dir)
        is_already = any(str(item.get("id") or "") == vid and item.get("baseline") for item in items)
        label = self.preset_combo.currentText().lstrip("⭐ ").strip()
        if is_already:
            if confirm(
                self,
                "取消基线",
                f"把「{label}」的基线标记取消？（存档本身不会删除）",
            ):
                clear_baseline(self.context.root_dir)
                self.context.emit_log(f"已取消基线: {label}", CHANNEL_SYSTEM)
        else:
            if not confirm(
                self,
                "设为基线",
                f"把「{label}」标记为全流程优化基线？\n"
                f"之后改参数调回这个按钮会一键恢复，不再是恢复出厂设置。",
            ):
                return
            entry = set_baseline(self.context.root_dir, vid)
            self.context.emit_log(f"已标记基线存档: {entry.get('name')}", CHANNEL_SYSTEM)
        self._refresh_presets()

    def restore_baseline(self) -> None:
        """一键恢复基线存档；有基线时才会走到这里。"""
        from src.qt_ui.models.config_presets import apply_preset_to_config, get_baseline, switch_summary

        baseline = get_baseline(self.context.root_dir)
        if not baseline:
            return
        saved = baseline.get("config")
        if not isinstance(saved, dict):
            error(self, "基线读不出来", "基线存档的内容损坏了，请重新标记一份。")
            return
        if self.context.running:
            warn(
                self,
                "请先停止常驻",
                "程序正在跑，不会自己换成新开关。\n请先点「停止常驻」，再恢复基线，然后重新启动。",
            )
            return
        label = str(baseline.get("name") or "基线")
        if not confirm(
            self,
            "恢复基线",
            f"将用基线存档「{label}」盖住当前配置，并写入 config.yaml：\n\n"
            f"{switch_summary(saved)}\n\n确定恢复？",
        ):
            return
        merged = apply_preset_to_config(self.context.cfg, saved)
        try:
            self.context.save(merged)
        except Exception as exc:  # noqa: BLE001
            error(self, "恢复基线失败", f"写 config.yaml 时出错：{exc}")
            return
        self.reload()
        self.status.setText(f"已恢复基线: {label}")
        self.status.setStyleSheet("color: #30D158;")
        self.context.emit_log(f"已恢复基线存档: {label}", CHANNEL_SYSTEM)

    @wrap_slot
    def save_as_new_preset(self) -> None:
        """把当前配置另存为一条新存档（不覆盖已有）。"""
        from src.qt_ui.models.config_presets import add_preset

        # 有未保存修改时先写盘，避免存档和 config.yaml 不一致
        if self._dirty:
            self.save(auto=False)
        try:
            cfg = self._collect_cfg()
            entry = add_preset(self.context.root_dir, cfg)
        except Exception as exc:  # noqa: BLE001
            error(self, "存档失败", str(exc))
            return
        self._refresh_presets(select_id=entry.get("id"))
        self.status.setText(f"已存为新档: {entry.get('name')}")
        self.status.setStyleSheet("color: #30D158;")
        self.context.emit_log(f"配置存档已留下: {entry.get('name')}", CHANNEL_SYSTEM)

    @wrap_slot
    def overwrite_selected_preset(self) -> None:
        """用当前配置覆盖下拉里选中的那条存档。"""
        from src.qt_ui.models.config_presets import get_preset, update_preset

        vid = self._preset_ids.get(self.preset_combo.currentText())
        if not vid:
            warn(self, "还没有存档", "请先点「存为新档」建一条，再来覆盖。")
            return
        entry = get_preset(self.context.root_dir, vid)
        if not entry:
            error(self, "找不到存档", "这条存档被删了，请重新选择。")
            return
        label = str(entry.get("name") or vid)
        if not confirm(
            self,
            "覆盖存档",
            f"用当前配置覆盖这条存档？\n\n{label}\n\n存档 id 和名字保留，内容替换成当前状态。",
        ):
            return
        if self._dirty:
            self.save(auto=False)
        try:
            cfg = self._collect_cfg()
            result = update_preset(self.context.root_dir, vid, cfg)
        except Exception as exc:  # noqa: BLE001
            error(self, "覆盖失败", str(exc))
            return
        self._refresh_presets(select_id=vid)
        self.status.setText(f"已覆盖存档: {result.get('name')}")
        self.status.setStyleSheet("color: #30D158;")
        self.context.emit_log(f"已覆盖配置存档: {result.get('name')}", CHANNEL_SYSTEM)

    @wrap_slot
    def toggle_rename_preset(self) -> None:
        """同一个按钮两态：先「修改名称」进入编辑，再「保存名称」写回。"""
        if not self._preset_renaming:
            vid = self._preset_ids.get(self.preset_combo.currentText())
            if not vid:
                warn(self, "还没有存档", "请先点「保存当前页配置」，再来修改名称。")
                return
            self._renaming_id = vid
            self._set_rename_mode(True)
            return
        self._save_renamed_preset()

    def _set_rename_mode(self, editing: bool) -> None:
        self._preset_renaming = editing
        self.rename_preset_btn.setText("保存名称" if editing else "修改名称")
        self.preset_combo.setEditable(editing)
        if editing:
            self.preset_combo.setInsertPolicy(QComboBox.NoInsert)
            line = self.preset_combo.lineEdit()
            if line is not None:
                line.setFocus()
                line.selectAll()
        else:
            self._renaming_id = ""

    def _save_renamed_preset(self) -> None:
        from src.qt_ui.models.config_presets import rename_preset

        name = self.preset_combo.currentText().strip()
        if not name:
            warn(self, "名称不能为空", "请输入存档名称，或点其他按钮离开编辑状态。")
            line = self.preset_combo.lineEdit()
            if line is not None:
                line.setFocus()
                line.selectAll()
            return
        pid = self._renaming_id
        try:
            saved = rename_preset(self.context.root_dir, pid, name)
        except ValueError as exc:
            warn(self, "修改名称失败", str(exc))
            return
        self._set_rename_mode(False)
        self._refresh_presets(pid)
        self.status.setText(f"存档名称已改为：{saved}")
        self.status.setStyleSheet("color: #30D158;")
        self.context.emit_log(f"配置存档已改名: {saved}", CHANNEL_SYSTEM)

    @wrap_slot
    def apply_preset(self) -> None:
        """把选中的整页存档写回配置页和 config.yaml；常驻正在跑时不应用。"""
        from src.qt_ui.models.config_presets import apply_preset_to_config, get_preset, switch_summary

        vid = self._preset_ids.get(self.preset_combo.currentText())
        if not vid:
            warn(self, "还没有存档", "请先点「保存当前页配置」，再来一键应用。")
            return
        if self.context.running:
            warn(
                self,
                "请先停止常驻",
                "程序正在跑，不会自己换成新开关。\n请先点「停止常驻」，再一键应用，然后重新启动。",
            )
            return
        entry = get_preset(self.context.root_dir, vid)
        saved = (entry or {}).get("config")
        if not isinstance(saved, dict):
            error(self, "找不到存档", "这一份配置读不出来，请重新保存一次。")
            return
        label = self.preset_combo.currentText()
        if not confirm(
            self,
            "一键应用配置",
            f"将用这一份盖住当前配置页，并写入配置文件：\n\n{label}\n\n{switch_summary(saved)}\n\n确定？",
        ):
            return
        merged = apply_preset_to_config(self.context.cfg, saved)
        try:
            self.context.save(merged)
        except Exception as exc:  # noqa: BLE001 - 写盘失败只提示
            error(self, "一键应用配置", f"写配置文件失败：{exc}")
            return
        self._dirty = False
        self.reload()
        self._refresh_presets(vid)
        from src.qt_ui.pages.backtest_page import sync_after_config_write

        blocked = sync_after_config_write(self.window)
        self.status.setText(f"已一键应用配置：{label}")
        self.status.setStyleSheet("color: #30D158;")
        self.context.emit_log(f"已一键应用配置: {label}", CHANNEL_SYSTEM)
        if blocked:
            note = f"（{blocked} 有未保存修改，没有自动刷新）"
        else:
            note = ""
        info(self, "已应用", f"配置页已经换成这一份{note}。请再看一眼开关，然后启动常驻。")

    @wrap_slot
    def delete_preset(self) -> None:
        """删掉下拉里选中的那一份整页存档；不改当前正在用的配置。"""
        from src.qt_ui.models.config_presets import delete_preset as remove_preset

        vid = self._preset_ids.get(self.preset_combo.currentText())
        if not vid:
            warn(self, "没有可删的存档", "请先在下拉框里选一份已经保存的配置。")
            return
        label = self.preset_combo.currentText()
        if not confirm(self, "删除配置存档", f"只删除这一份备份，当前配置不会变：\n\n{label}\n\n确定删除？"):
            return
        try:
            removed = remove_preset(self.context.root_dir, vid)
        except ValueError as exc:
            warn(self, "没有删掉", str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - 删除失败只提示
            error(self, "删除失败", str(exc))
            return
        self._refresh_presets()
        self.status.setText(f"已删除配置存档：{removed}")
        self.status.setStyleSheet("color: #30D158;")
        self.context.emit_log(f"已删除配置存档: {removed}", CHANNEL_SYSTEM)

    # ---------- 品种表 ----------
    def _universe_path(self, cfg: dict[str, Any] | None = None) -> Path:
        from src.risk.universe_table import resolve_universe_path

        return resolve_universe_path(cfg or self._collect_cfg(), root=self.context.root_dir)

    @wrap_slot
    def open_universe_table(self) -> None:
        from src.risk.universe_table import ensure_universe_table

        try:
            cfg = self._collect_cfg()
            path = self._universe_path(cfg)
            ensure_universe_table(path, cfg)
            os.startfile(str(path))  # noqa: S606 - 仅打开本地表格
        except Exception as exc:  # noqa: BLE001
            error(self, "打开表格", f"打不开品种与合约表：{exc}")

    def reload_universe_table(self, *, silent: bool = False) -> bool:
        """重新读品种表并写回配置；会同步策略腿的启用合约。"""
        from src.risk.universe_table import apply_universe_table_to_cfg
        from src.strategy.leg_config import normalize_strategy_legs

        try:
            cfg = self._collect_cfg()
            path = self._universe_path(cfg)
            symbols, contracts = apply_universe_table_to_cfg(cfg, path=path, create_if_missing=True)
            legs = normalize_strategy_legs(cfg)
            if legs:
                symbols = [str(leg["symbol"]) for leg in legs]
            self.context.save(cfg)
        except Exception as exc:  # noqa: BLE001
            if not silent:
                error(self, "读取品种与合约表失败", f"读不到品种与合约表，请先关掉 Excel 再试。\n\n{exc}")
            return False
        self.reload()
        if not silent:
            info(
                self,
                "品种与合约",
                f"已读取关注 {len(symbols)} 个合约、{len(contracts)} 个品种，并写进配置。\n{path}",
            )
        return True

    @wrap_slot
    def refresh_universe_from_tq(self) -> None:
        """后台刷新全市场主力，完成后回主线程重新读表。"""
        if not confirm(
            self,
            "刷新全市场主力",
            "将向天勤查询全市场主力合约，并改写「品种与合约.xlsx」。\n"
            "需要已安装 tqsdk 且配置了天勤账号。过程约一两分钟，期间不要关闭程序。\n\n确定开始？",
            ok_text="开始刷新",
        ):
            return

        def worker() -> None:
            try:
                from tools.refresh_universe import refresh_universe_table

                rows = refresh_universe_table(dry_run=False)
            except Exception as exc:  # noqa: BLE001
                message = f"{exc}"
                self.context.post_to_main(
                    lambda: error(
                        self,
                        "刷新失败",
                        f"{message}\n\n可能原因：天勤 tqsdk 未安装，或账号密码没填。",
                    )
                )
                return
            self.context.post_to_main(lambda: self._on_universe_refreshed(rows))

        threading.Thread(target=worker, name="UniverseRefresh", daemon=True).start()
        info(self, "正在刷新", "正在问天勤查询全市场主力，完成后会自动重新读表并提示结果。")

    def _on_universe_refreshed(self, rows: list[dict[str, Any]]) -> None:
        total = len(rows)
        enabled = sum(1 for row in rows if row.get("enabled", True))
        if self.reload_universe_table(silent=True):
            info(
                self,
                "主力合约刷新完成",
                f"天勤主力查询 {total} 个品种成功。\n"
                f"启用={enabled}，停用={total - enabled}。\n\n"
                "保证金比例请在表里手填；想启用新品种，在 Excel 里把「启用」改成「是」。",
            )
        else:
            warn(self, "刷新完成但读表失败", "主力合约已刷新，但重新读取品种表失败，请点「重新读取」。")

    # ---------- 保存 ----------
    @wrap_slot
    def factory_reset(self) -> None:
        """用 config.example.yaml 还原可编辑设置；账户/连接/本金等运行必需项保留。"""
        example = self.context.config_path.parent / "config.example.yaml"
        if not example.exists():
            error(self, "恢复出厂设置", f"找不到出厂配置：{example}")
            return
        message = (
            "将用 config/config.example.yaml 覆盖：\n"
            "交易设置、策略腿与参数、风控（本金/合约表除外）、调度、回测/评估、dry_run。\n\n"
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
        self.context.emit_log(f"已恢复出厂设置，原配置备份在 {backup.name}", CHANNEL_SYSTEM)

    def mark_dirty(self) -> None:
        if self._loading or self._dirty:
            return
        self._dirty = True
        self.status.setText("有未保存修改：点「保存当前页配置」写回；切到其他页会自动保存")
        self.status.setStyleSheet("color: #FF9F0A;")

    def _bind_combo_dirty(self) -> None:
        for widget in self._combo_widgets.values():
            if isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(lambda *_: self.mark_dirty())
            elif isinstance(widget, (QSpinBox, QDoubleSpinBox)):
                widget.valueChanged.connect(lambda *_: self.mark_dirty())
            elif isinstance(widget, QCheckBox):
                widget.toggled.connect(lambda *_: self.mark_dirty())
            elif isinstance(widget, QLineEdit):
                widget.textEdited.connect(lambda *_: self.mark_dirty())

    @wrap_slot
    def save(self, *, auto: bool = False) -> None:
        try:
            cfg = self._collect_cfg()
            self.context.save(cfg)
        except Exception as exc:  # noqa: BLE001
            self.status.setText(f"保存失败：{exc}")
            self.status.setStyleSheet("color: #FF453A;")
            return
        self._dirty = False
        if auto:
            self.status.setText("离开页面已自动保存到 config/config.yaml")
        else:
            suffix = "；常驻运行中，停止后重新启动才会用新配置" if self.context.running else ""
            self.status.setText(f"已保存到 config/config.yaml{suffix}")
            self.status.setStyleSheet("color: #30D158;")
            if not auto:
                self.reload()

    def save_if_dirty(self) -> None:
        if self._dirty:
            self.save(auto=True)

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        self.save_if_dirty()
        super().hideEvent(event)

    def on_show(self) -> None:
        if not self._dirty:
            self.reload()
