"""交易 -> 风控管理：全局资金配额、日亏、凯利、动态减仓与下单频率。

只改组合级风控，策略腿自己的风控模块仍归「交易配置」管。
"""

from __future__ import annotations

import copy
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QDoubleValidator
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.widgets.dialogs import confirm, error, warn, wrap_slot
from src.qt_ui.context import AppContext
from src.qt_ui.widgets.card import Card, FormGrid
from src.risk import dynamic as dynamic_mod
from src.risk import risk_cash
from src.risk.kelly import (
    FRACTION_LABELS,
    SOURCE_AUTO,
    SOURCE_MANUAL,
    fraction_from_label,
    label_from_fraction,
    parse_payoff,
    parse_win_rate,
    read_manual_factors,
    status_text,
    win_rate_pct_display,
)
from src.risk.sizing import DEFAULT_MARGIN_USAGE_PCT
from src.risk.starter_presets import (
    SIMPLE_LIVE_LABEL,
    dual_leg_commodity_preset,
    merge_risk_preset,
    preset_help_text,
    simple_live_help_text,
    simple_live_preset,
)


class RiskPage(QWidget):
    """全局风控设置页。"""

    # 「风险金额」表：一行一条策略腿。手数=当前持仓或计划手数，风险=打到止损亏多少。
    # 入场/止损/距离合成一列，右侧窄栏里才放得下。
    _RC_HEADERS = (
        "合约",
        "策略 · 周期",
        "状态",
        "方向",
        "手数",
        "入场 / 止损",
        "每手风险(元)",
        "这笔风险(元)",
        "占权益%",
    )
    _RC_STATUS_COLORS = {
        "持仓": "#30D158",
        "持仓·无腿": "#FF9F0A",
        "计划开仓": "#FF9F0A",
        "被拦": "#FF453A",
        "无信号": "#8A94A6",
        "无K线": "#8A94A6",
        "未启用": "#6B7280",
        "引擎失败": "#FF453A",
    }

    def __init__(self, context: AppContext, window: QWidget | None = None) -> None:
        super().__init__()
        self.context = context
        self.window = window
        self._dirty = False
        self._loading = False
        self._splitter_dirty = False
        self._applying_sizes = False
        self._kelly_live_cache: tuple[float, str] | None = None
        self._preset_ids: dict[str, str] = {}
        self._preset_renaming = False
        self._renaming_id = ""
        self._view_mode = "simple"  # simple | full；只影响看见什么，不改开仓公式
        self._advanced_form_widgets: list[QWidget] = []
        # 「风险金额」卡：算过的逐腿结果、上限金额、提示。没算过时保持 None。
        self._rc_rows: list[risk_cash.LegRisk] | None = None
        self._rc_limits: risk_cash.RiskLimits | None = None
        self._rc_notes: list[str] = []
        self._rc_kelly_rows: list[dict[str, Any]] | None = None
        self._rc_status: dict[str, Any] | None = None
        self._rc_sig: str = ""
        self._rc_refreshing = False
        self._build_ui()
        self.reload()

    # ---------- 配置 Tab ----------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        self.status = QLabel(
            "「保存到配置文件」= 程序真正在用的那份；「存为新档」= 另留备份，两者不要混。"
        )
        self.status.setObjectName("CardNote")
        root.addWidget(self.status)

        # 左：展示档 / 存档 / 模板；右：写进正在用的配置文件
        bar = QHBoxLayout()
        bar.setSpacing(8)
        view_label = QLabel("展示")
        view_label.setStyleSheet("color: #8A94A6;")
        bar.addWidget(view_label)
        self.view_mode = QComboBox()
        self.view_mode.addItem("精简（日常够用）", "simple")
        self.view_mode.addItem("完整（组合/高级）", "full")
        self.view_mode.setToolTip(
            "只改本页显示哪些项，不改开仓公式。"
            "精简档隐藏凯利、VaR、冷却、动态减仓等；数字仍可在完整档改。"
        )
        self.view_mode.currentIndexChanged.connect(self._on_view_mode_changed)
        bar.addWidget(self.view_mode)
        archive_label = QLabel("风控存档")
        archive_label.setStyleSheet("color: #8A94A6;")
        bar.addWidget(archive_label)
        self.preset_combo = QComboBox()
        self.preset_combo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.preset_combo.setMinimumWidth(180)
        self.preset_combo.setMaximumWidth(360)
        bar.addWidget(self.preset_combo)
        self.new_preset_btn = QPushButton("存为新档")
        self.new_preset_btn.setObjectName("Ghost")
        self.new_preset_btn.setToolTip(
            "另存一份备份到 data/risk_presets.json（最多 30 份）。"
            "不等于写进正在用的配置；常驻仍看「保存到配置文件」写过的内容。"
        )
        self.new_preset_btn.clicked.connect(self.save_as_new_preset)
        bar.addWidget(self.new_preset_btn)
        self.overwrite_preset_btn = QPushButton("覆盖存档")
        self.overwrite_preset_btn.setObjectName("Ghost")
        self.overwrite_preset_btn.setToolTip("用当前表单覆盖下拉里选中的备份（仍不自动改正在用的配置）")
        self.overwrite_preset_btn.clicked.connect(self.overwrite_selected_preset)
        bar.addWidget(self.overwrite_preset_btn)
        self.rename_preset_btn = QPushButton("修改名称")
        self.rename_preset_btn.setObjectName("Ghost")
        self.rename_preset_btn.setToolTip("点后可改存档名，再点「保存名称」写回")
        self.rename_preset_btn.clicked.connect(self.toggle_rename_preset)
        bar.addWidget(self.rename_preset_btn)
        self.apply_preset_btn = QPushButton("一键应用")
        self.apply_preset_btn.setObjectName("Ghost")
        self.apply_preset_btn.setToolTip(
            "把选中备份盖到表单，并写入 config/config.yaml（相当于应用 + 保存到配置文件）"
        )
        self.apply_preset_btn.clicked.connect(self.apply_preset)
        bar.addWidget(self.apply_preset_btn)
        self.delete_preset_btn = QPushButton("删除存档")
        self.delete_preset_btn.setObjectName("Ghost")
        self.delete_preset_btn.setToolTip("只删备份，不改正在用的配置文件")
        self.delete_preset_btn.clicked.connect(self.delete_preset)
        bar.addWidget(self.delete_preset_btn)
        simple_btn = QPushButton("一键精简存档")
        simple_btn.setObjectName("Ghost")
        simple_btn.setToolTip(simple_live_help_text())
        simple_btn.clicked.connect(self._one_click_simple_archive)
        bar.addWidget(simple_btn)
        starter_btn = QPushButton("起步模板")
        starter_btn.setObjectName("Ghost")
        starter_btn.setToolTip(preset_help_text())
        starter_btn.clicked.connect(self._apply_dual_leg_preset)
        bar.addWidget(starter_btn)
        smart_btn = QPushButton("智能风控")
        smart_btn.setObjectName("Ghost")
        smart_btn.setToolTip(
            "按当前权益、启用策略腿和交易统计自动算一套风控方案（保守/平衡/进取三档），"
            "可预览、应用到表单、接入回测校准与对比；不会自动写配置"
        )
        smart_btn.clicked.connect(self.open_smart_risk)
        bar.addWidget(smart_btn)
        reload_btn = QPushButton("重新载入")
        reload_btn.setObjectName("Ghost")
        reload_btn.setToolTip(
            "放弃页面上还没保存的改动，从 config/config.yaml 重新读回。"
            "不会删存档，也不会把表单写盘。"
        )
        reload_btn.clicked.connect(self.reload)
        bar.addWidget(reload_btn)
        bar.addStretch(1)
        save_btn = QPushButton("保存到配置文件")
        save_btn.setObjectName("Primary")
        save_btn.setToolTip(
            "把当前表单写入 config/config.yaml——程序真正在用的那份。"
            "和「存为新档」不是一回事：那边只是备份，不会替代这一步。"
        )
        save_btn.clicked.connect(lambda: self.save())
        bar.addWidget(save_btn)
        root.addLayout(bar)

        tabs = QTabWidget()

        # ---- Tab 0：三层风控配置 ----
        tab0 = QWidget()
        tab0_layout = QVBoxLayout(tab0)
        tab0_layout.setContentsMargins(4, 4, 4, 4)
        tab0_scroll = QScrollArea()
        tab0_scroll.setWidgetResizable(True)
        tab0_scroll.setFrameShape(QFrame.NoFrame)
        tab0_body = QWidget()
        tab0_body_layout = QVBoxLayout(tab0_body)
        tab0_body_layout.setContentsMargins(0, 0, 8, 0)
        tab0_body_layout.setSpacing(10)

        # Layer 1：腿级默认
        self._card_l1 = self._build_layer1_card()
        tab0_body_layout.addWidget(self._card_l1)
        # Layer 2：品种级
        self._card_l2 = self._build_layer2_card()
        tab0_body_layout.addWidget(self._card_l2)
        # Layer 3：组合级
        self._card_l3 = self._build_layer3_card()
        tab0_body_layout.addWidget(self._card_l3)
        # 仓位计算 + 持仓管理（风险金额卡在右侧常驻栏）
        self._card_sizing = self._build_position_sizing_card()
        tab0_body_layout.addWidget(self._card_sizing)
        self._card_mgmt = self._build_position_management_card()
        tab0_body_layout.addWidget(self._card_mgmt)
        tab0_body_layout.addStretch(1)

        tab0_scroll.setWidget(tab0_body)
        tab0_layout.addWidget(tab0_scroll, 1)
        tabs.addTab(tab0, "三层风控配置")

        # ---- Tab 1：高级风险分析（只读工具；精简档隐藏） ----
        tab1 = QWidget()
        tab1_layout = QVBoxLayout(tab1)
        tab1_layout.setContentsMargins(4, 4, 4, 4)
        tab1_layout.setSpacing(10)
        tab1_layout.addWidget(self._build_advanced_risk_card())
        tab1_layout.addStretch(1)
        self._tab_advanced_idx = tabs.addTab(tab1, "高级风险分析")

        # ---- Tab 2：实时状态 ----
        tab2 = QWidget()
        tab2_layout = QVBoxLayout(tab2)
        tab2_layout.setContentsMargins(4, 4, 4, 4)
        self._layer_status = QLabel("未接入 GlobalRiskManager 运行态")
        self._layer_status.setObjectName("CardNote")
        self._layer_status.setWordWrap(True)
        tab2_layout.addWidget(self._layer_status)
        refresh_status_btn = QPushButton("刷新实时状态")
        refresh_status_btn.setObjectName("Ghost")
        refresh_status_btn.clicked.connect(self._refresh_layer_status)
        tab2_layout.addWidget(refresh_status_btn)
        tab2_layout.addStretch(1)
        tabs.addTab(tab2, "实时风控状态")

        self.tabs = tabs
        # 右侧常驻「风险金额」：改左边任何一层都能顺手看到钱；切 Tab 不跟着消失。
        self._card_risk_cash = self._build_risk_cash_card()
        panel = QScrollArea()
        panel.setWidgetResizable(True)
        panel.setFrameShape(QFrame.NoFrame)
        panel_body = QWidget()
        panel_layout = QVBoxLayout(panel_body)
        panel_layout.setContentsMargins(0, 0, 4, 0)
        panel_layout.setSpacing(10)
        panel_layout.addWidget(self._card_risk_cash)
        panel_layout.addStretch(1)
        panel.setWidget(panel_body)
        panel.setMinimumWidth(400)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(tabs)
        splitter.addWidget(panel)
        splitter.setChildrenCollapsible(False)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.splitterMoved.connect(self._on_splitter_moved)
        self._splitter = splitter
        self._apply_splitter_sizes()
        root.addWidget(splitter, 1)

    def _apply_splitter_sizes(self) -> None:
        """按 ui.risk_splitter 恢复左右分栏宽度；没存过就用默认 3:2。"""
        ui = self.context.cfg.get("ui") if isinstance(self.context.cfg, dict) else {}
        raw = ui.get("risk_splitter") if isinstance(ui, dict) else None
        sizes: list[int] | None = None
        if isinstance(raw, (list, tuple)) and len(raw) == 2:
            try:
                sizes = [max(1, int(raw[0])), max(1, int(raw[1]))]
            except (TypeError, ValueError):
                sizes = None
        self._applying_sizes = True
        try:
            self._splitter.setSizes(sizes or [900, 540])
        finally:
            self._applying_sizes = False

    @wrap_slot
    def _on_splitter_moved(self, *_args: object) -> None:
        """拖过分栏线：提示要点「保存到配置文件」才写盘（切页也会自动保存）。"""
        if self._applying_sizes:
            return
        self._splitter_dirty = True
        if not self._dirty:
            self.status.setText("分栏宽度已改动：点「保存到配置文件」记录；切页也会自动保存")
            self.status.setStyleSheet("color: #FF9F0A;")

    # ───────── Layer 1：腿级风控（默认值，策略腿可覆盖）─────────
    def _build_layer1_card(self) -> Card:
        card = Card(
            "Layer 1 · 腿级风控",
            "腿与腿完全隔离；默认值在每个策略腿单独配置时可覆盖。"
            "止损方向安全、冷却期、下单节奏都是腿自己的。",
        )
        form = FormGrid()

        self.l1_max_loss = QDoubleSpinBox()
        self.l1_max_loss.setRange(0, 1e7)
        self.l1_max_loss.setDecimals(2)
        self.l1_max_loss.setGroupSeparatorShown(True)
        self.l1_max_loss.setSuffix(" 元")
        self.l1_max_loss.valueChanged.connect(self.mark_dirty)
        form.add("单日最大亏损", self.l1_max_loss, "当日该腿亏损达此值停止开新仓；0=不限")

        self.l1_max_dd = QDoubleSpinBox()
        self.l1_max_dd.setRange(0, 100)
        self.l1_max_dd.setDecimals(2)
        self.l1_max_dd.setSingleStep(0.5)
        self.l1_max_dd.setSuffix(" %")
        self.l1_max_dd.valueChanged.connect(self.mark_dirty)
        form.add("回撤熔断", self.l1_max_dd, "该腿权益从峰值回撤超此%停止开仓；0=不限")
        self._advanced_form_widgets.append(self.l1_max_dd)

        self.l1_min_interval = QSpinBox()
        self.l1_min_interval.setRange(0, 86400)
        self.l1_min_interval.setSuffix(" 秒")
        self.l1_min_interval.valueChanged.connect(self.mark_dirty)
        form.add("下单最小间隔", self.l1_min_interval, "该腿两次开仓之间的最小间隔；平仓不影响")

        self.l1_max_orders = QSpinBox()
        self.l1_max_orders.setRange(0, 10000)
        self.l1_max_orders.setSuffix(" 单")
        self.l1_max_orders.valueChanged.connect(self.mark_dirty)
        form.add("每日最多开仓", self.l1_max_orders, "该腿当日开仓次数上限；0=不限")

        self.l1_cool_after = QSpinBox()
        self.l1_cool_after.setRange(0, 100)
        self.l1_cool_after.setSuffix(" 笔")
        self.l1_cool_after.valueChanged.connect(self.mark_dirty)
        form.add("连亏几笔冷却", self.l1_cool_after, "连续亏损达此值触发冷却；0=关闭冷却")
        self._advanced_form_widgets.append(self.l1_cool_after)

        self.l1_cool_duration = QSpinBox()
        self.l1_cool_duration.setRange(0, 86400)
        self.l1_cool_duration.setSuffix(" 秒")
        self.l1_cool_duration.valueChanged.connect(self.mark_dirty)
        form.add("冷却时长", self.l1_cool_duration, "触发冷却后多久恢复开仓；平仓不解锁")
        self._advanced_form_widgets.append(self.l1_cool_duration)

        self._form_l1 = form
        card.body().addWidget(form)
        return card

    # ───────── Layer 2：品种级风控（跨腿聚合）─────────────────
    def _build_layer2_card(self) -> Card:
        card = Card(
            "Layer 2 · 品种级风控",
            "跨腿聚合：同一品种的多条腿净/毛敞口、板块集中度。"
            "策略腿配置里没有这个层的选项，统一在这里改。",
        )
        form = FormGrid()

        self.l2_max_net = QDoubleSpinBox()
        self.l2_max_net.setRange(0, 10000)
        self.l2_max_net.setDecimals(1)
        self.l2_max_net.setSingleStep(0.5)
        self.l2_max_net.setSuffix(" 手")
        self.l2_max_net.valueChanged.connect(self.mark_dirty)
        form.add("单品种净敞口上限", self.l2_max_net, "多头手数减空头手数的绝对值；0=不限")

        self.l2_max_gross = QDoubleSpinBox()
        self.l2_max_gross.setRange(0, 10000)
        self.l2_max_gross.setDecimals(1)
        self.l2_max_gross.setSingleStep(0.5)
        self.l2_max_gross.setSuffix(" 手")
        self.l2_max_gross.valueChanged.connect(self.mark_dirty)
        form.add("单品种毛敞口上限", self.l2_max_gross, "多头+空头合计手数；0=不限")

        self.l2_max_sector = QDoubleSpinBox()
        self.l2_max_sector.setRange(0, 1000)
        self.l2_max_sector.setDecimals(1)
        self.l2_max_sector.setSingleStep(1.0)
        self.l2_max_sector.setSuffix(" %")
        self.l2_max_sector.valueChanged.connect(self.mark_dirty)
        form.add("板块集中度", self.l2_max_sector, "同一板块毛敞口价值 / 权益 × 100；0=不限")
        self._advanced_form_widgets.append(self.l2_max_sector)

        self._form_l2 = form
        card.body().addWidget(form)
        return card

    # ───────── Layer 3：组合级风控（跨品种跨腿）──────────────
    def _build_layer3_card(self) -> Card:
        card = Card(
            "Layer 3 · 组合级风控",
            "账户热度是全账户总闸（持仓到止损最大亏损之和 ÷ 权益）。"
            "下面敞口 / VaR / 对冲比是硬闸，0=关闭；小账户可先只开热度。"
            "跑实盘前需先把合约乘数填全（合约乘数映射）。",
        )
        form = FormGrid()

        # 账户热度总闸（与 GRM 敞口/VaR 同属 portfolio 段，但语义是「全账户还能冒多少险」）
        self.l3_heat_mode = QComboBox()
        self.l3_heat_mode.addItem("观察（只记日志）", "observe")
        self.l3_heat_mode.addItem("强制拦截", "enforce")
        self.l3_heat_mode.addItem("关闭", "off")
        self.l3_heat_mode.currentIndexChanged.connect(self.mark_dirty)
        form.add(
            "热度模式",
            self.l3_heat_mode,
            "观察=超限只写日志不拦单；强制=真拦开仓；关闭=不查热度",
        )

        self.l3_max_heat = QDoubleSpinBox()
        self.l3_max_heat.setRange(0, 100)
        self.l3_max_heat.setDecimals(2)
        self.l3_max_heat.setSingleStep(0.5)
        self.l3_max_heat.setSuffix(" %")
        self.l3_max_heat.valueChanged.connect(self.mark_dirty)
        form.add(
            "账户热度上限",
            self.l3_max_heat,
            "已持仓+本笔到止损的预计亏损 ÷ 权益；0=不限。凯利只管单笔，热度管全账户",
        )

        self.l3_max_net_pct = QDoubleSpinBox()
        self.l3_max_net_pct.setRange(0, 500)
        self.l3_max_net_pct.setDecimals(1)
        self.l3_max_net_pct.setSingleStep(5.0)
        self.l3_max_net_pct.setSuffix(" %")
        self.l3_max_net_pct.setValue(50.0)
        self.l3_max_net_pct.valueChanged.connect(self.mark_dirty)
        form.add("组合净敞口上限", self.l3_max_net_pct, "全组合净敞口价值 / 权益 × 100；0=不限")
        self._advanced_form_widgets.append(self.l3_max_net_pct)

        self.l3_max_gross_pct = QDoubleSpinBox()
        self.l3_max_gross_pct.setRange(0, 2000)
        self.l3_max_gross_pct.setDecimals(1)
        self.l3_max_gross_pct.setSingleStep(10.0)
        self.l3_max_gross_pct.setSuffix(" %")
        self.l3_max_gross_pct.setValue(150.0)
        self.l3_max_gross_pct.valueChanged.connect(self.mark_dirty)
        form.add("组合毛敞口上限", self.l3_max_gross_pct, "全组合毛敞口价值 / 权益 × 100；0=不限")
        self._advanced_form_widgets.append(self.l3_max_gross_pct)

        self.l3_max_var = QDoubleSpinBox()
        self.l3_max_var.setRange(0, 100)
        self.l3_max_var.setDecimals(2)
        self.l3_max_var.setSingleStep(0.1)
        self.l3_max_var.setSuffix(" %")
        self.l3_max_var.setValue(2.0)
        self.l3_max_var.valueChanged.connect(self.mark_dirty)
        form.add("VaR(95%) 上限", self.l3_max_var, "历史模拟法 95% VaR / 权益 × 100；0=不限")
        self._advanced_form_widgets.append(self.l3_max_var)

        self.l3_max_cvar = QDoubleSpinBox()
        self.l3_max_cvar.setRange(0, 100)
        self.l3_max_cvar.setDecimals(2)
        self.l3_max_cvar.setSingleStep(0.1)
        self.l3_max_cvar.setSuffix(" %")
        self.l3_max_cvar.setValue(4.0)
        self.l3_max_cvar.valueChanged.connect(self.mark_dirty)
        form.add("CVaR(95%) 上限", self.l3_max_cvar, "条件 VaR / 权益 × 100；0=不限")
        self._advanced_form_widgets.append(self.l3_max_cvar)

        self.l3_var_lookback = QSpinBox()
        self.l3_var_lookback.setRange(30, 500)
        self.l3_var_lookback.setSuffix(" 天")
        self.l3_var_lookback.setValue(60)
        self.l3_var_lookback.valueChanged.connect(self.mark_dirty)
        form.add("VaR 历史样本", self.l3_var_lookback, "每日收盘后 record_daily_pnl 累计的样本天数")
        self._advanced_form_widgets.append(self.l3_var_lookback)

        self.l3_hedge_min = QDoubleSpinBox()
        self.l3_hedge_min.setRange(0, 100)
        self.l3_hedge_min.setDecimals(2)
        self.l3_hedge_min.setSingleStep(0.1)
        self.l3_hedge_min.setValue(0.5)
        self.l3_hedge_min.valueChanged.connect(self.mark_dirty)
        form.add("多空比下限", self.l3_hedge_min, "多头手数 / 空头手数；低于此值或高于上限被拦")
        self._advanced_form_widgets.append(self.l3_hedge_min)

        self.l3_hedge_max = QDoubleSpinBox()
        self.l3_hedge_max.setRange(0, 100)
        self.l3_hedge_max.setDecimals(2)
        self.l3_hedge_max.setSingleStep(0.1)
        self.l3_hedge_max.setValue(2.0)
        self.l3_hedge_max.valueChanged.connect(self.mark_dirty)
        form.add("多空比上限", self.l3_hedge_max, "多头手数 / 空头手数")
        self._advanced_form_widgets.append(self.l3_hedge_max)

        self.l3_hedge_min_gross = QDoubleSpinBox()
        self.l3_hedge_min_gross.setRange(0, 100)
        self.l3_hedge_min_gross.setDecimals(1)
        self.l3_hedge_min_gross.setSingleStep(0.5)
        self.l3_hedge_min_gross.setSuffix(" %")
        self.l3_hedge_min_gross.setValue(20.0)
        self.l3_hedge_min_gross.valueChanged.connect(self.mark_dirty)
        form.add("对冲比跳过阈值", self.l3_hedge_min_gross, "毛敞口 / 权益 < 此值时对冲比不检查（单边敞口太小无意义）")
        self._advanced_form_widgets.append(self.l3_hedge_min_gross)

        self._form_l3 = form
        card.body().addWidget(form)
        return card

    def _build_position_sizing_card(self) -> Card:
        """仓位计算：资金配额 + 固定风险 + 凯利（可选）+ 下单手数上限。"""
        card = Card("仓位计算", "单笔开仓手数 = min(风险手数, 保证金上限, 下单上限)")

        # ---- 资金与仓位 ----
        title = QLabel("基础参数")
        title.setObjectName("CardSectionTitle")
        card.body().addWidget(title)
        form = FormGrid()
        self.capital = QDoubleSpinBox()
        self.capital.setRange(0, 1e12)
        self.capital.setDecimals(2)
        self.capital.setGroupSeparatorShown(True)
        self.capital.setSuffix(" 元")
        self.capital.valueChanged.connect(self.mark_dirty)
        form.add(
            "初始本金",
            self.capital,
            "估算手数用。实盘对账后会按柜台余额自动改写这里，手填的值会被覆盖",
        )
        self.risk_pct = QDoubleSpinBox()
        self.risk_pct.setRange(0, 100)
        self.risk_pct.setDecimals(2)
        self.risk_pct.setSingleStep(0.1)
        self.risk_pct.setSuffix(" %")
        self.risk_pct.valueChanged.connect(self._on_kelly_changed)
        form.add("单笔风险", self.risk_pct, "每笔最多亏资金配额的百分比；止损越远开得越少")
        self.max_trade_risk_pct = QDoubleSpinBox()
        self.max_trade_risk_pct.setRange(0, 100)
        self.max_trade_risk_pct.setDecimals(2)
        self.max_trade_risk_pct.setSingleStep(0.1)
        self.max_trade_risk_pct.setSuffix(" %")
        self.max_trade_risk_pct.valueChanged.connect(self.mark_dirty)
        form.add(
            "单笔风险上限",
            self.max_trade_risk_pct,
            "止损金额（含开平费与滑点）占权益的上限；超过就整笔不开，不缩手数。0=不限",
        )
        self.margin_pct = QDoubleSpinBox()
        self.margin_pct.setRange(0, 100)
        self.margin_pct.setDecimals(2)
        self.margin_pct.setSingleStep(0.1)
        self.margin_pct.setSuffix(" %")
        self.margin_pct.valueChanged.connect(self.mark_dirty)
        form.add("保证金占用", self.margin_pct, "新仓最多占用资金配额的比例；0=按全部权益")
        # 这是实盘手数开关。默认不勾。勾上后要点保存，常驻运行时下一轮才按新手数算。
        self.vol_margin_budget = QCheckBox("两个以上品种时，波动大的少占保证金")
        self.vol_margin_budget.toggled.connect(self.mark_dirty)
        form.add(
            "按波动分保证金",
            self.vol_margin_budget,
            "默认关。保存后实盘才改手数。只有一个品种时手数不变。",
        )
        card.body().addWidget(form)

        # ---- 下单手数上限 ----
        title2 = QLabel("下单上限")
        title2.setObjectName("CardSectionTitle")
        card.body().addWidget(title2)
        form2 = FormGrid()
        self.max_volume = QSpinBox()
        self.max_volume.setRange(1, 1000)
        self.max_volume.setSuffix(" 手")
        self.max_volume.valueChanged.connect(self.mark_dirty)
        form2.add("单笔最大手数", self.max_volume, "仓位计算时的单笔上限，默认 20；不是发单前的额外拦截")
        card.body().addWidget(form2)

        # ---- 凯利公式（精简档整块隐藏）----
        self._kelly_title = QLabel("凯利公式（可选 · 只管本品种这一笔）")
        self._kelly_title.setObjectName("CardSectionTitle")
        card.body().addWidget(self._kelly_title)
        form3 = FormGrid()
        self.kelly_enabled = QCheckBox("启用凯利公式")
        self.kelly_enabled.toggled.connect(self._on_kelly_changed)
        form3.add("开关", self.kelly_enabled)
        self.kelly_fraction = QComboBox()
        for label in FRACTION_LABELS:
            self.kelly_fraction.addItem(label)
        self.kelly_fraction.currentIndexChanged.connect(self._on_kelly_changed)
        form3.add("凯利占用", self.kelly_fraction, "推荐四分之一；全凯利波动很大")
        self.kelly_max = QDoubleSpinBox()
        self.kelly_max.setRange(0.05, 10)
        self.kelly_max.setDecimals(2)
        self.kelly_max.setSingleStep(0.05)
        self.kelly_max.setSuffix(" %")
        self.kelly_max.valueChanged.connect(self._on_kelly_changed)
        form3.add("凯利每笔最多", self.kelly_max, "与「单笔风险」取更小值，不能突破固定风险")
        self.kelly_source = QComboBox()
        self.kelly_source.addItems([SOURCE_AUTO, SOURCE_MANUAL])
        self.kelly_source.currentIndexChanged.connect(self._on_kelly_changed)
        form3.add("参数来源", self.kelly_source, "自动按每条腿最近净平仓算")
        self.kelly_win = QLineEdit()
        self.kelly_win.setPlaceholderText("如 46")
        self.kelly_win.setValidator(QDoubleValidator(0.0, 100.0, 2, self.kelly_win))
        self.kelly_win.textChanged.connect(self._on_kelly_changed)
        form3.add("凯利胜率 %", self.kelly_win, "只在「手填」时生效")
        self.kelly_payoff = QLineEdit()
        self.kelly_payoff.setPlaceholderText("如 1.2")
        self.kelly_payoff.setValidator(QDoubleValidator(0.01, 100.0, 2, self.kelly_payoff))
        self.kelly_payoff.textChanged.connect(self._on_kelly_changed)
        form3.add("凯利盈亏比", self.kelly_payoff, "平均盈利 ÷ 平均亏损，不是盈利因子")
        self._kelly_form = form3
        card.body().addWidget(form3)

        self.kelly_status = QLabel("")
        self.kelly_status.setObjectName("CardNote")
        self.kelly_status.setWordWrap(True)
        card.body().addWidget(self.kelly_status)
        return card

    # ---------- 风险金额（百分比 → 具体金额） ----------
    def _build_risk_cash_card(self) -> Card:
        """把百分比限制换算成钱，并逐腿列出「打到止损最多亏多少」。"""
        card = Card(
            "风险金额 · 开仓预览与盘面监控",
            "这里既是百分比换算成钱，也是开仓预览/实时风险看板："
            "启动常驻前可看如果现在启动，各策略腿会开仓、被拦还是只持仓；"
            "启动常驻后按实盘状态和最新已收盘 K 线实时刷新，展示持仓、待开信号和盘面风险。"
            "凯利开启时「每笔风险预算」按实际生效的风险%（含凯利回退/封顶）换算。"
            "持仓腿用实际入场价与止损；空仓腿用本地缓存 K 线（优先实盘写入的 market.sqlite）跑一次真实引擎取止损，不联网、不下单。"
            "手数与实盘同一套取小：柜台单笔上限、（多腿时）组合保证金分配与波动预算、凯利账本样本都算在内。",
        )
        metrics = QHBoxLayout()
        metrics.setSpacing(18)
        self.rc_equity, _ = self._metric_box(metrics, "账户权益（元）")
        self.rc_budget, self.rc_budget_title = self._metric_box(metrics, "每笔风险预算（元）")
        self.rc_max_trade, _ = self._metric_box(metrics, "单笔风险上限（元）")
        self.rc_heat, _ = self._metric_box(metrics, "组合热度上限（元）")
        metrics.addStretch(1)
        card.body().addLayout(metrics)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.rc_time = QLabel("还没算过：点右侧「按当前配置重算」，用页面上的数字直接算，不用先保存。")
        self.rc_time.setObjectName("CardNote")
        self.rc_time.setWordWrap(True)
        bar.addWidget(self.rc_time, 1)
        self.rc_auto = QCheckBox("实时刷新（5秒）")
        self.rc_auto.setChecked(True)
        self.rc_auto.setToolTip(
            "页面显示期间每 5 秒刷新一次。\n"
            "只有出现新 K 线、持仓变化、权益/配置改动或新平仓样本时才重跑引擎；\n"
            "其余时间只刷新实盘账户与状态，不重复评估、不刷日志。"
        )
        self.rc_auto.toggled.connect(self._on_rc_auto_toggled)
        bar.addWidget(self.rc_auto)
        self.rc_refresh = QPushButton("按当前配置重算")
        self.rc_refresh.setObjectName("Ghost")
        self.rc_refresh.setToolTip(
            "按页面当前填的数字算（不必先保存）。\n"
            "空仓腿会读 data/klines 的本地缓存（优先 market.sqlite）跑一次引擎，通常一两秒；不下单、不联网。"
        )
        self.rc_refresh.clicked.connect(self.refresh_risk_cash)
        bar.addWidget(self.rc_refresh)
        card.body().addLayout(bar)

        self._rc_timer = QTimer(self)
        self._rc_timer.setInterval(5000)
        self._rc_timer.timeout.connect(self._on_rc_auto_tick)

        self.rc_live = QLabel("")
        self.rc_live.setObjectName("CardNote")
        self.rc_live.setWordWrap(True)
        card.body().addWidget(self.rc_live)

        self.rc_actions = QLabel("")
        self.rc_actions.setObjectName("CardNote")
        self.rc_actions.setWordWrap(True)
        card.body().addWidget(self.rc_actions)

        self.rc_table = QTableWidget(0, len(self._RC_HEADERS))
        self.rc_table.setHorizontalHeaderLabels(list(self._RC_HEADERS))
        self.rc_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.rc_table.setAlternatingRowColors(True)
        self.rc_table.setMinimumHeight(150)
        self.rc_table.setMinimumWidth(420)
        # 列宽策略固定下来：前几列按内容自适应，最后一列「占权益%」吃掉剩余宽度。
        # 不要每次刷新再调 resizeColumnsToContents()+stretchLastSection：那样会把
        # 最后一列压回内容宽，右侧露出空白，看起来像列宽坏了。
        header = self.rc_table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(
            len(self._RC_HEADERS) - 1, QHeaderView.ResizeMode.Stretch
        )
        card.body().addWidget(self.rc_table)

        self.rc_summary = QLabel("")
        self.rc_summary.setObjectName("CardNote")
        self.rc_summary.setWordWrap(True)
        card.body().addWidget(self.rc_summary)

        # 改数字就先把上限金额刷新出来（纯算术，不跑引擎）。
        for box in (self.capital, self.risk_pct, self.max_trade_risk_pct):
            box.valueChanged.connect(self._refresh_risk_limits)
        self.l3_max_heat.valueChanged.connect(self._refresh_risk_limits)
        return card

    @staticmethod
    def _metric_box(row: QHBoxLayout, label: str) -> tuple[QLabel, QLabel]:
        """一行指标：上面数值，下面小字标题（和账户页同一个样式）。"""
        box = QVBoxLayout()
        box.setSpacing(1)
        value = QLabel("—")
        value.setObjectName("MetricValue")
        value.setStyleSheet("font-size: 13pt;")
        title = QLabel(label)
        title.setObjectName("MetricLabel")
        box.addWidget(value)
        box.addWidget(title)
        row.addLayout(box)
        return value, title

    def _refresh_risk_limits(self, *_args: object) -> None:
        """百分比 → 金额上限。改数字就刷新，只做算术，不跑引擎。"""
        if not hasattr(self, "rc_equity"):
            return
        try:
            cfg = self._collect()
        except Exception:  # noqa: BLE001 - 表单还没建完时不刷新
            return
        legs = risk_cash.enabled_legs(cfg)
        limits = risk_cash.limits_from_cfg(cfg, legs_enabled=len(legs))
        self._rc_limits = limits
        self.rc_equity.setText(f"{limits.equity:,.0f}")
        self._render_budget_metric(cfg, limits, legs)
        self.rc_max_trade.setText(
            f"{limits.max_trade_cash:,.0f}" if limits.max_trade_pct > 0 else "不限"
        )
        self.rc_heat.setText(f"{limits.heat_cash:,.0f}" if limits.heat_pct > 0 else "不限")
        self._render_risk_rows()

    def _render_budget_metric(
        self,
        cfg: dict[str, Any],
        limits: risk_cash.RiskLimits,
        legs: list[dict[str, Any]],
    ) -> None:
        """顶部每笔风险预算按实际生效的风险%显示（凯利开启时含回退与封顶）。"""
        fixed = limits.per_trade_pct
        if fixed <= 0:
            self.rc_budget.setText("不限")
            self.rc_budget_title.setText("每笔风险预算（元）")
            self.rc_budget.setToolTip("")
            return
        kelly_rows = self._rc_kelly_rows
        if kelly_rows is None:
            root = getattr(self.context, "root_dir", None) or Path.cwd()
            kelly_rows = risk_cash.kelly_rows_for(cfg, root)
            self._rc_kelly_rows = kelly_rows
        quotes: list[tuple[str, float, str]] = []
        for leg in legs:
            symbol = str(leg.get("symbol") or "").strip()
            if not symbol:
                continue
            pct, why = risk_cash.effective_per_trade_pct(cfg, symbol, kelly_rows=kelly_rows)
            quotes.append((symbol, pct, why))
        if not quotes:
            quotes = [("", fixed, f"固定风险 {fixed:g}%")]
        pcts = [pct for _, pct, _ in quotes]
        effective = min(pcts)
        cash = limits.equity * max(0.0, effective) / 100.0
        self.rc_budget.setText(f"{cash:,.0f}")
        unique = sorted({round(pct, 4) for pct in pcts})
        if len(unique) == 1 and abs(unique[0] - fixed) <= 1e-9:
            self.rc_budget_title.setText("每笔风险预算（元）")
        elif len(unique) == 1:
            self.rc_budget_title.setText(f"每笔风险预算（生效 {unique[0]:g}%，元）")
        else:
            self.rc_budget_title.setText(
                f"每笔风险预算（生效 {unique[0]:g}~{unique[-1]:g}%，元）"
            )
        lines = [
            f"配置单笔风险 {fixed:g}% = {limits.equity * fixed / 100.0:,.0f} 元",
            f"按生效口径（最低 {effective:g}%）= {cash:,.0f} 元",
        ]
        for symbol, pct, why in quotes:
            lines.append(f"{symbol or '本腿'}：{pct:g}%｜{why}")
        self.rc_budget.setToolTip("\n".join(lines))

    def _on_rc_auto_tick(self) -> None:
        if not hasattr(self, "rc_auto") or not self.rc_auto.isChecked():
            return
        if not self.isVisible():
            return
        self.refresh_risk_cash(auto=True)

    def _on_rc_auto_toggled(self, checked: bool) -> None:
        if not hasattr(self, "_rc_timer"):
            return
        if checked and self.isVisible():
            self._rc_timer.start()
        elif not checked:
            self._rc_timer.stop()

    def _rc_start_auto(self) -> None:
        if not hasattr(self, "_rc_timer") or getattr(self, "rc_auto", None) is None:
            return
        if self.rc_auto.isChecked() and not self._rc_timer.isActive():
            self._rc_timer.start()

    def _rc_stop_auto(self) -> None:
        if hasattr(self, "_rc_timer"):
            self._rc_timer.stop()

    @wrap_slot
    def refresh_risk_cash(self, *_args: object, auto: bool = False) -> None:
        """重算：读一次持仓/实盘状态 + 本地缓存 K 线，逐腿算风险金额并刷新预览。"""
        if self._rc_refreshing:
            return
        self._rc_refreshing = True
        try:
            self._refresh_risk_cash_impl(auto=auto)
        finally:
            self._rc_refreshing = False

    def _refresh_risk_cash_impl(self, *, auto: bool) -> None:
        try:
            cfg = self._collect()
        except Exception:  # noqa: BLE001 - 表单还没建完时不刷新
            return
        root = getattr(self.context, "root_dir", None) or Path.cwd()
        kelly_rows = risk_cash.kelly_rows_for(cfg, root)
        self._rc_kelly_rows = kelly_rows
        self._refresh_risk_limits()
        limits = self._rc_limits
        if limits is None:
            return
        running = bool(getattr(self.context, "running", False))
        snapshot = None
        status: dict[str, Any] | None = None
        if running:
            try:
                snapshot = self.context.worker.positions_snapshot()
            except Exception:  # noqa: BLE001 - 快照取不出来就只用账本
                snapshot = None
            try:
                status = dict(self.context.worker.status_snapshot() or {})
            except Exception:  # noqa: BLE001 - 状态取不到仍可算预览
                status = None
        self._rc_status = status
        try:
            positions = risk_cash.program_positions(root, cfg, snapshot=snapshot)
        except Exception as exc:  # noqa: BLE001 - 持仓读不出来要说清楚
            self.rc_time.setText(f"算不出来：{exc}")
            return
        sig = self._rc_signature(cfg, limits, positions)
        if auto and self._rc_rows is not None and sig == self._rc_sig:
            # K 线、持仓、配置都没变：不重跑引擎，只刷新实盘状态与画面。
            self._render_risk_rows()
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            rows, notes, newest = risk_cash.build_rows(
                cfg,
                positions=positions,
                bars_for=lambda symbol, tf: risk_cash.load_cached_bars(root, symbol, tf),
                # 和实盘算仓同源：柜台单笔上限、账本凯利样本、（多腿时）组合分配与波动预算。
                max_per_order=self._effective_max_volume(cfg),
                kelly_rows=kelly_rows,
            )
        except Exception as exc:  # noqa: BLE001 - 算不出来要说清楚，不能装成 0
            self.rc_time.setText(f"算不出来：{exc}")
            return
        finally:
            QApplication.restoreOverrideCursor()

        book_equity = risk_cash.ledger_equity(root, cfg)
        if (
            book_equity > 0
            and limits.equity > 0
            and abs(book_equity - limits.equity) > max(1.0, limits.equity * 0.005)
        ):
            notes.append(
                f"账本/柜台权益 {book_equity:,.0f} 元与配置权益 {limits.equity:,.0f} 元不一致，"
                "金额按配置权益算；常驻对账后会自动同步"
            )
        self._rc_rows = rows
        self._rc_notes = notes
        self._rc_sig = sig
        stamp = time.strftime("%H:%M:%S")
        if newest is not None:
            self.rc_time.setText(
                f"上次引擎计算 {stamp}；用到的最新K线 {newest:%Y-%m-%d %H:%M}"
                "（data/klines 本地缓存，优先实盘写入的 market.sqlite）。"
            )
        else:
            self.rc_time.setText(
                f"上次引擎计算 {stamp}；没有读到本地K线，空仓腿只能显示「无K线」，不估算金额。"
            )
        self._render_risk_rows()

    def _rc_signature(
        self,
        cfg: dict[str, Any],
        limits: risk_cash.RiskLimits,
        positions: dict[str, dict[str, Any]],
    ) -> str:
        """自动刷新签名：只有 K 线、持仓、权益、关键配置或凯利样本变化才重跑引擎。"""
        import hashlib
        import json

        from src.strategy.leg_config import parse_legs

        root = getattr(self.context, "root_dir", None) or Path.cwd()
        strategy = cfg.get("strategy") if isinstance(cfg.get("strategy"), dict) else {}
        stamps: list[tuple[str, str, str]] = []
        for leg in parse_legs(cfg):
            if not leg.get("enabled", True):
                continue
            symbol = str(leg.get("symbol") or "").strip()
            if not symbol:
                continue
            tf = str(leg.get("timeframe") or strategy.get("timeframe") or "")
            stamps.append((symbol, tf, risk_cash.latest_bar_stamp(root, symbol, tf)))
            trail = str(leg.get("trail_timeframe") or "")
            if trail and trail != tf:
                stamps.append((symbol, trail, risk_cash.latest_bar_stamp(root, symbol, trail)))
        payload = {
            "risk": cfg.get("risk") or {},
            "strategy": cfg.get("strategy") or {},
            "max_per_order": self._effective_max_volume(cfg),
            "equity": round(float(limits.equity or 0.0), 2),
            "positions": positions,
            "bars": stamps,
            "kelly_n": len(self._rc_kelly_rows) if isinstance(self._rc_kelly_rows, list) else None,
        }
        raw = json.dumps(payload, sort_keys=True, default=str)
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()

    def _render_risk_rows(self) -> None:
        """把缓存的逐腿结果画到实盘状态、动作预览、表格和合计行上。"""
        limits = self._rc_limits
        if limits is None:
            return
        self._render_live_status()
        if self._rc_rows is None:
            self.rc_actions.setText("")
            self.rc_summary.setText("还没算过逐腿金额：点「按当前配置重算」。")
            return
        summary = risk_cash.summarize(self._rc_rows, limits)
        self._fill_risk_cash_table(self._rc_rows, limits)
        self._render_actions(limits)
        self.rc_summary.setText(self._risk_cash_summary_html(limits, summary, self._rc_rows))

    @staticmethod
    def _side_text(side: str) -> str:
        text = str(side or "").strip().lower()
        if text in ("long", "buy", "多", "做多"):
            return "多"
        if text in ("short", "sell", "空", "做空"):
            return "空"
        return ""

    def _render_live_status(self) -> None:
        """常驻未启动显示启动预览；运行中显示实盘账户、安全闸门与行情健康。"""
        if not hasattr(self, "rc_live"):
            return
        red, green, orange, grey = "#FF453A", "#30D158", "#FF9F0A", "#8A94A6"
        running = bool(getattr(self.context, "running", False))
        if not running:
            self.rc_live.setText(
                f"<span style=\"color:{orange}\">常驻未启动</span>"
                f" <span style=\"color:{grey}\">· 当前是启动前预览：按当前配置和本地最新已收盘 K 线评估，"
                "不下单、不联网；启动常驻后这里自动切换为实盘状态与盘面风险监控。</span>"
            )
            return
        status = self._rc_status or {}
        parts = [f"<span style=\"color:{green}\">常驻运行中</span>"]
        if status.get("orders_paused"):
            parts.append(f"<span style=\"color:{red}\">下单已暂停</span>")
        if status.get("halted"):
            reason = str(status.get("halt_reason") or status.get("halt_kind") or "").strip()
            parts.append(
                f"<span style=\"color:{red}\">风控熔断{'：' + reason if reason else ''}</span>"
            )
        if status.get("dry_run"):
            parts.append(f"<span style=\"color:{grey}\">模拟</span>")
        last_scan = str(status.get("last_scan_at") or "").strip()
        if last_scan:
            parts.append(
                f"<span style=\"color:{grey}\">最近扫描 {last_scan[-8:] if len(last_scan) >= 8 else last_scan}</span>"
            )
        parts.append(f"<span style=\"color:{grey}\">刷新 {time.strftime('%H:%M:%S')}</span>")
        lines = ["｜".join(parts)]
        money: list[str] = []
        try:
            cap = float(status.get("capital") or 0.0)
        except (TypeError, ValueError):
            cap = 0.0
        if cap > 0:
            money.append(f"动态权益 {cap:,.0f}")
        cash = status.get("cash_available")
        if cash is not None:
            try:
                money.append(f"可用资金 {float(cash):,.0f}")
            except (TypeError, ValueError):
                pass
        pnl = status.get("daily_pnl")
        if pnl is not None:
            try:
                value = float(pnl)
                color = red if value < 0 else green if value > 0 else grey
                money.append(f"<span style=\"color:{color}\">日盈亏 {value:+,.0f}</span>")
            except (TypeError, ValueError):
                pass
        positions = status.get("positions")
        if isinstance(positions, dict):
            money.append(f"程序持仓 {len(positions)} 笔")
        if money:
            lines.append("｜".join(money))
        frozen = status.get("frozen_symbols")
        if isinstance(frozen, (list, tuple, set)) and frozen:
            names = "、".join(str(item) for item in list(frozen)[:6])
            lines.append(f"<span style=\"color:{orange}\">冻结合约：{names}</span>")
        last_error = str(status.get("last_error") or "").strip()
        if last_error:
            lines.append(f"<span style=\"color:{red}\">最近错误：{last_error[:160]}</span>")
        health = status.get("market_health")
        if isinstance(health, dict) and health:
            counts = {"ok": 0, "cache": 0, "fallback": 0, "stale": 0, "error": 0}
            bad: list[str] = []
            for key, item in health.items():
                if not isinstance(item, dict):
                    continue
                state = str(item.get("status") or "").lower()
                if state in counts:
                    counts[state] += 1
                if state in ("stale", "error") or item.get("stale") or item.get("error"):
                    detail = str(item.get("error") or state or "过期").strip()
                    bad.append(f"{key}：{detail}")
            health_text = (
                f"<span style=\"color:{grey}\">盘面行情：正常 {counts['ok']} / 缓存 {counts['cache']}"
                f" / 回退 {counts['fallback']} / 过期 {counts['stale']} / 异常 {counts['error']}"
            )
            if bad:
                health_text += "（" + "；".join(bad[:3]) + "）"
            health_text += "</span>"
            lines.append(health_text)
        self.rc_live.setText("<br>".join(lines))

    def _render_actions(self, limits: risk_cash.RiskLimits) -> None:
        """按逐腿结果列出：如果启动常驻/下一轮扫描会开仓、被拦或只持仓的腿。"""
        rows = self._rc_rows
        if not rows:
            self.rc_actions.setText("")
            return
        red, green, orange, grey = "#FF453A", "#30D158", "#FF9F0A", "#8A94A6"
        running = bool(getattr(self.context, "running", False))
        planned = [r for r in rows if r.status == "计划开仓" and r.volume > 0]
        blocked = [r for r in rows if r.status == "被拦"]
        held = [r for r in rows if r.status in ("持仓", "持仓·无腿")]
        silent = [r for r in rows if r.status == "无信号"]
        disabled = [r for r in rows if r.status == "未启用"]
        errors = [r for r in rows if r.status in ("无K线", "引擎失败")]
        title = "实时动作" if running else "启动预览"
        if not planned and not blocked and not held:
            head = f"<b>{title}</b>：当前没有需要开仓、被拦或持仓监控的动作。"
        elif running:
            head = f"<b>{title}</b>：按最新已收盘 K 线，接下来的扫描会处理以下信号："
        else:
            head = f"<b>{title}</b>：如果现在启动常驻，按当前配置预计会做这些："
        lines = [head]
        for row in planned:
            pct = (row.risk_cash / limits.equity * 100.0) if limits.equity > 0 else 0.0
            lines.append(
                f"<span style=\"color:{orange}\">· {row.symbol} 开{self._side_text(row.side)} {row.volume} 手</span>"
                f" @ {row.entry:,.2f}，止损 {row.stop:,.2f}，到止损风险 {row.risk_cash:,.0f} 元（{pct:.2f}%）"
            )
        for row in blocked:
            lines.append(
                f"<span style=\"color:{red}\">· {row.symbol} 开{self._side_text(row.side)}被拦</span>："
                f"{row.note or '风控未通过'}"
            )
        for row in held:
            pct = (row.risk_cash / limits.equity * 100.0) if limits.equity > 0 else 0.0
            stop_text = f"{row.stop:,.2f}" if row.stop > 0 else "—"
            risk_text = (
                f"风险 {row.risk_cash:,.0f} 元（{pct:.2f}%）"
                if row.risk_cash > 0
                else f"风险未知（{row.note or '算不出风险'}）"
            )
            lines.append(
                f"<span style=\"color:{green}\">· {row.symbol} 持{self._side_text(row.side)} {row.volume} 手</span>"
                f"，止损 {stop_text}，{risk_text}"
            )
        if silent:
            names = "、".join(row.symbol for row in silent)
            lines.append(f"<span style=\"color:{grey}\">· 无开仓信号 {len(silent)} 条：{names}</span>")
        if disabled:
            lines.append(f"<span style=\"color:{grey}\">· 未启用 {len(disabled)} 条，不会动作</span>")
        for row in errors:
            lines.append(f"<span style=\"color:{red}\">· {row.symbol} {row.status}</span>：{row.note}")
        caveat = (
            "实盘下单还受扫描线程的去重、已处理 K 线、下单暂停、日亏停和柜台校验约束；这里只做策略与算仓预览。"
            if running
            else "预览只跑策略引擎与当前风控算仓，不检查实盘去重、下单暂停、日亏停和柜台资金；真正启动后以实盘扫描日志为准。不下单、不联网。"
        )
        lines.append(f"<span style=\"color:{grey}\">· {caveat}</span>")
        self.rc_actions.setText("<br>".join(lines))

    def _fill_risk_cash_table(self, rows: list[risk_cash.LegRisk], limits: risk_cash.RiskLimits) -> None:
        table = self.rc_table
        table.setRowCount(len(rows))
        equity = limits.equity
        for index, row in enumerate(rows):
            pct = (row.risk_cash / equity * 100.0) if equity > 0 else 0.0
            values = [
                row.symbol,
                " · ".join(text for text in (row.strategy, self._risk_cash_period(row.timeframe)) if text),
                row.status,
                self._side_text(row.side) or "—",
                str(row.volume),
                self._risk_cash_prices(row),
                f"{row.risk_per_lot:,.0f}" if row.risk_per_lot > 0 else "—",
                f"{row.risk_cash:,.0f}" if row.risk_cash > 0 else "—",
                f"{pct:.2f}" if row.risk_cash > 0 else "—",
            ]
            for column, text in enumerate(values):
                item = QTableWidgetItem(text)
                align = (
                    Qt.AlignmentFlag.AlignLeft
                    if column < 4
                    else Qt.AlignmentFlag.AlignRight
                )
                item.setTextAlignment(align)
                if column == 2:
                    item.setForeground(
                        QColor(self._RC_STATUS_COLORS.get(row.status, "#C7CEDA"))
                    )
                elif column == 3 and text in ("多", "空"):
                    item.setForeground(QColor("#FF6B6B" if text == "多" else "#30D158"))
                item.setToolTip(row.note)
                table.setItem(index, column, item)
        # 列宽由表头模式统一控制（前面自适应、末列铺满），这里不再手动改列宽。

    @staticmethod
    def _risk_cash_prices(row: risk_cash.LegRisk) -> str:
        """入场 / 止损（止损距离）挤在一格：右侧窄栏才放得下。"""
        if row.entry <= 0:
            return "—"
        text = f"{row.entry:,.2f} / " + (f"{row.stop:,.2f}" if row.stop > 0 else "—")
        if row.stop_distance > 0:
            text += f"（{row.stop_distance:.2f}）"
        return text

    @staticmethod
    def _risk_cash_period(timeframe: str) -> str:
        if not timeframe:
            return ""
        try:
            from src.data.periods import period_label

            return period_label(timeframe)
        except Exception:  # noqa: BLE001
            return str(timeframe)

    def _risk_cash_summary_html(
        self,
        limits: risk_cash.RiskLimits,
        summary: risk_cash.RiskSummary,
        rows: list[risk_cash.LegRisk] | None = None,
    ) -> str:
        red, green, grey = "#FF453A", "#30D158", "#8A94A6"
        total_color = red if summary.over_cap else "#E6EAF2"
        lines = [
            f"合计 <b style=\"color:{total_color}\">{summary.total_cash:,.0f}</b> 元"
            f"（{summary.counted} 条腿算得出止损，占权益 {summary.total_pct:.2f}%）"
        ]
        if rows:
            held_cash = sum(
                row.risk_cash for row in rows if row.status in ("持仓", "持仓·无腿")
            )
            preview_cash = sum(row.risk_cash for row in rows if row.status == "计划开仓")
            if held_cash > 0 or preview_cash > 0:
                lines.append(
                    f"<span style=\"color:{grey}\">其中当前持仓 {held_cash:,.0f} 元，"
                    f"预览开仓 {preview_cash:,.0f} 元</span>"
                )
        if summary.legs_cap_cash > 0:
            if summary.over_legs_cap:
                mark = (
                    f"<span style=\"color:{red}\">超 "
                    f"{summary.total_cash - summary.legs_cap_cash:,.0f} 元</span>"
                )
            else:
                mark = (
                    f"<span style=\"color:{green}\">还剩 "
                    f"{summary.legs_cap_cash - summary.total_cash:,.0f} 元</span>"
                )
            lines.append(
                f"单笔上限 × {limits.legs_enabled} 条启用腿：每条 {limits.max_trade_cash:,.0f} 元，"
                f"合计上限 {summary.legs_cap_cash:,.0f} 元（{mark}）"
            )
        else:
            lines.append(
                f"<span style=\"color:{grey}\">单笔风险上限没设（0%），这一层不拦；"
                "想卡住就把上面「单笔风险上限」填个百分比</span>"
            )
        if summary.heat_cash > 0:
            if summary.over_heat:
                mark = (
                    f"<span style=\"color:{red}\">超 "
                    f"{summary.total_cash - summary.heat_cash:,.0f} 元</span>"
                )
            else:
                mark = (
                    f"<span style=\"color:{green}\">还剩 "
                    f"{summary.heat_cash - summary.total_cash:,.0f} 元</span>"
                )
            lines.append(
                f"组合热度上限 {limits.heat_pct:g}% = {summary.heat_cash:,.0f} 元（{mark}）"
            )
        else:
            lines.append(
                f"<span style=\"color:{grey}\">组合热度上限没设（0%），这一层不拦</span>"
            )
        if summary.tightest_cash > 0:
            lines.append(f"实际先卡住的是 {summary.tightest_cash:,.0f} 元那条线")
        for note in self._rc_notes[:4]:
            lines.append(f"<span style=\"color:{grey}\">· {note}</span>")
        return "<br>".join(lines)

    def _build_position_management_card(self) -> Card:
        """持仓管理：动态减仓（已持仓位的回撤/波动应对）。"""
        card = Card("持仓管理", "已持仓位的自动减仓；Layer 1 只管开仓闸门不管减仓")
        form = FormGrid()
        self.dyn_enabled = QCheckBox("启用动态减仓")
        self.dyn_enabled.toggled.connect(self.mark_dirty)
        form.add("开关", self.dyn_enabled)
        self.dyn_dd_half = QDoubleSpinBox()
        self.dyn_dd_half.setRange(0.5, 50)
        self.dyn_dd_half.setDecimals(2)
        self.dyn_dd_half.setSuffix(" %")
        self.dyn_dd_half.valueChanged.connect(self.mark_dirty)
        form.add("回撤减半", self.dyn_dd_half, "从账户最高点回落到这里，持仓从 ≥2 手减到一半（至少 1 手）")
        self.dyn_dd_pause = QDoubleSpinBox()
        self.dyn_dd_pause.setRange(0.5, 50)
        self.dyn_dd_pause.setDecimals(2)
        self.dyn_dd_pause.setSuffix(" %")
        self.dyn_dd_pause.valueChanged.connect(self.mark_dirty)
        form.add("回撤停手", self.dyn_dd_pause, "再往下就暂停开新仓；回撤收回来会恢复")
        self.dyn_atr_half = QDoubleSpinBox()
        self.dyn_atr_half.setRange(1.01, 10)
        self.dyn_atr_half.setDecimals(2)
        self.dyn_atr_half.setSuffix(" 倍")
        self.dyn_atr_half.valueChanged.connect(self.mark_dirty)
        form.add(
            "波动几倍减半",
            self.dyn_atr_half,
            "当前波动相对近 20 根中位，默认 1.8 倍；只减半，不暂停",
        )
        card.body().addWidget(form)
        return card

    # ---------- 高级风险分析（Tab 1，只读工具）----------
    def _build_advanced_risk_card(self) -> Card:
        """多品种组合的高级风险分析：HRP/ERP/FullSummary + 尾部风险预算。

        纯分析工具，不改任何配置；数据来自本地 data/klines/*.@tq_1d.csv。
        """
        card = Card(
            "高级风险分析",
            "多品种组合的风险平价 / 层次风险平价 / CVaR 尾部预算 / VaR / 溃疡指数",
        )
        form = FormGrid()

        # 品种选择：手动填 CSV 名（如 "bu2701, fu2701, ag"），自动补 @tq_1d.csv
        self.adv_symbols = QLineEdit("bu2701, fu2701, ag")
        self.adv_symbols.setPlaceholderText("逗号分隔的品种 CSV 名（data/klines/<name>@tq_1d.csv）")
        form.add("品种列表", self.adv_symbols)

        # 分析类型（4 选 1）
        self.adv_analysis = QComboBox()
        self.adv_analysis.addItem("HRP 层次风险平价权重", "hrp")
        self.adv_analysis.addItem("ERP 等风险贡献权重", "erp")
        self.adv_analysis.addItem("尾部 CVaR 风险预算", "cvar_budget")
        self.adv_analysis.addItem("单品种完整风险报告", "summary")
        form.add("分析类型", self.adv_analysis)

        # 置信度（VaR/CVaR）
        self.adv_confidence = QDoubleSpinBox()
        self.adv_confidence.setRange(0.50, 0.99)
        self.adv_confidence.setDecimals(2)
        self.adv_confidence.setSingleStep(0.01)
        self.adv_confidence.setSuffix("  (95%)")
        self.adv_confidence.setValue(0.95)
        form.add("VaR/CVaR 置信度", self.adv_confidence)

        # CVaR 总预算（tail_risk_budget 用）
        self.adv_budget = QDoubleSpinBox()
        self.adv_budget.setRange(0.001, 0.20)
        self.adv_budget.setDecimals(3)
        self.adv_budget.setSingleStep(0.005)
        self.adv_budget.setSuffix("  (总 CVaR 预算)")
        self.adv_budget.setValue(0.05)
        form.add("尾部风险总预算", self.adv_budget)

        # 计算按钮
        compute_btn = QPushButton("开始计算")
        compute_btn.setObjectName("Primary")
        compute_btn.clicked.connect(self._on_advanced_compute)
        form.add_full(compute_btn)

        # 结果表
        self.adv_table = QTableWidget(0, 0)
        self.adv_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.adv_table.horizontalHeader().setStretchLastSection(True)
        self.adv_table.setAlternatingRowColors(True)
        self.adv_table.setMinimumHeight(200)
        card.body().addWidget(form)
        card.body().addWidget(self.adv_table, 1)
        return card

    def _load_returns(self, symbols_text: str) -> dict[str, Any]:
        """从 data/klines/*.@tq_1d.csv 拉日收益率。返回 {name: pd.Series} + 错误列表。"""
        import pandas as pd
        from pathlib import Path

        result: dict[str, Any] = {"returns": {}, "errors": []}
        root = getattr(self.context, "root_dir", None) or Path.cwd()
        klines_dir = Path(root) / "data" / "klines"
        symbols = [s.strip() for s in symbols_text.split(",") if s.strip()]
        for sym in symbols:
            # 接受 "bu2701" 或 "bu2701@tq_1d.csv" 两种写法
            csv_name = sym if sym.endswith(".csv") else f"{sym}@tq_1d.csv"
            csv_path = klines_dir / csv_name
            if not csv_path.exists():
                result["errors"].append(f"{sym}: 找不到 {csv_name}")
                continue
            try:
                df = pd.read_csv(csv_path, parse_dates=["datetime"])
                if "close" not in df.columns:
                    result["errors"].append(f"{sym}: CSV 缺少 close 列")
                    continue
                close = df.set_index("datetime")["close"].astype(float)
                rets = close.pct_change().dropna()
                if len(rets) < 100:
                    result["errors"].append(f"{sym}: 只有 {len(rets)} 根收益率，太少")
                    continue
                result["returns"][sym] = rets
            except Exception as e:
                result["errors"].append(f"{sym}: {e}")
        return result

    @wrap_slot
    def _on_advanced_compute(self) -> None:
        tab = self.adv_analysis.currentData()
        confidence = float(self.adv_confidence.value())
        budget = float(self.adv_budget.value())
        loaded = self._load_returns(self.adv_symbols.text())
        rets = loaded["returns"]
        if loaded["errors"]:
            self.status.setText(f"⚠️ 加载错误: {'; '.join(loaded['errors'][:3])}")
            self.status.setObjectName("CardNote")
            self.adv_table.setRowCount(0)
            return
        if not rets:
            self.status.setText("⚠️ 没有任何品种数据，请检查 data/klines 目录")
            return

        try:
            self._status_text = "计算中..."
            from src.risk import (
                AdvancedRiskMetrics,
                equal_risk_weights_from_returns,
                hrp_weights,
                inverse_volatility_weights,
                tail_risk_budget,
            )

            sym_order = list(rets.keys())
            # 收益率 DataFrame（对齐 + dropna）
            import pandas as pd

            rets_df = pd.concat(rets, axis=1).dropna()

            if tab in {"hrp", "erp"}:
                # hrp_weights / equal_risk_weights_from_returns / inverse_volatility_weights
                # 全部接受 returns_dict，返回 dict[str, float]
                if tab == "hrp":
                    weights = hrp_weights(rets)
                    title = "HRP 层次风险平价权重"
                else:
                    weights = equal_risk_weights_from_returns(rets)
                    title = "ERP 等风险贡献权重"
                ivp = inverse_volatility_weights(rets)
                rows = []
                for sym in sym_order:
                    rows.append((
                        sym,
                        f"{weights.get(sym, 0.0):.4f}",
                        f"{ivp.get(sym, 0.0):.4f}",
                    ))
                self._fill_table([("品种", ""), (title, ""), ("逆波动(参考)", "")], rows)
                self.status.setText(f"✅ {title} — {len(rets)} 品种，样本 {len(rets_df)} 根")

            elif tab == "cvar_budget":
                budgets = tail_risk_budget(rets, target_cvar_budget=budget, confidence=confidence)
                rows = [(sym, f"{budgets.get(sym, 0.0):.4f}") for sym in sym_order]
                self._fill_table([("品种", ""), (f"CVaR 预算 (总{budget:.1%})", "")], rows)
                self.status.setText(f"✅ 尾部风险预算 — {len(rets)} 品种，置信度 {confidence:.0%}")

            elif tab == "summary":
                arm = AdvancedRiskMetrics()
                rows = []
                for sym in sym_order:
                    r = rets[sym]
                    eq = (1 + r).cumprod()
                    full = arm.full_summary(r, eq, confidence=confidence)
                    rows.append((sym, full))
                # 所有指标名取并集
                all_keys: list[str] = []
                seen = set()
                for _, f in rows:
                    for k in f:
                        if k not in seen:
                            all_keys.append(k)
                            seen.add(k)
                headers = [("品种", "")] + [(k, "") for k in all_keys]
                cells = [
                    (sym,) + tuple(
                        (f"{full[k]:.4%}" if any(x in k for x in ["Vol", "VaR", "CVaR", "max_dd"]) and isinstance(full.get(k), float) else f"{full[k]:.4f}" if isinstance(full.get(k), float) else str(full.get(k)))
                        if k in full else "-"
                        for k in all_keys
                    )
                    for sym, full in rows
                ]
                self._fill_table(headers, cells)
                self.status.setText(f"✅ 完整风险报告 — {len(rets)} 品种")

        except Exception as e:
            self.status.setText(f"⚠️ 计算失败: {e}")
            self.adv_table.setRowCount(0)

    def _fill_table(self, headers: list[tuple[str, str]], rows: list[tuple[Any, ...]]) -> None:
        """headers: [(key, label), ...]  若 label="" 则显示 key；rows: 行数据（tuple 长度 = headers 长度）。"""
        table = self.adv_table
        table.clear()
        table.setColumnCount(len(headers))
        table.setHorizontalHeaderLabels([lbl if lbl else key for key, lbl in headers])
        table.setRowCount(len(rows))
        for ri, row in enumerate(rows):
            for ci, val in enumerate(row):
                item = QTableWidgetItem(str(val))
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight)
                table.setItem(ri, ci, item)
        table.resizeColumnsToContents()

    # ---------- 读写 ----------
    @wrap_slot
    def reload(self) -> None:
        cfg = self.context.cfg or {}
        risk = cfg.get("risk") or {}
        kelly = risk.get("kelly") if isinstance(risk.get("kelly"), dict) else {}
        dyn = dynamic_mod.DynamicExposure.from_config(cfg)

        self._loading = True
        try:
            self.capital.setValue(float(risk.get("capital") or 0))
            self.risk_pct.setValue(float(risk.get("risk_per_trade_pct", 0.5)))
            self.max_trade_risk_pct.setValue(float(risk.get("max_trade_risk_pct") or 0))
            self.margin_pct.setValue(
                float(risk.get("margin_usage_pct", DEFAULT_MARGIN_USAGE_PCT))
            )
            from src.risk.margin_budget import budget_enabled

            # 配置没写就保持不勾。保存这一页才会把勾选写进交易配置。
            self.vol_margin_budget.setChecked(budget_enabled(cfg))

            # ── 三层风控（61.4 新体系）───────────────────────────────
            self._load_layers(risk)

            self.kelly_enabled.setChecked(bool(kelly.get("enabled")))
            self.kelly_fraction.setCurrentText(
                label_from_fraction(kelly.get("fraction", 0.25))
            )
            self.kelly_max.setValue(float(kelly.get("max_f_pct", 1.0)))
            self.kelly_source.setCurrentText(
                SOURCE_AUTO if kelly.get("auto_from_ledger", True) else SOURCE_MANUAL
            )
            win, payoff = read_manual_factors(kelly)
            self.kelly_win.setText(win_rate_pct_display(win))
            self.kelly_payoff.setText("" if payoff is None else f"{payoff:g}")

            self.dyn_enabled.setChecked(bool(dyn.enabled))
            self.dyn_dd_half.setValue(float(dyn.dd_half_pct))
            self.dyn_dd_pause.setValue(float(dyn.dd_pause_pct))
            self.dyn_atr_half.setValue(float(dyn.atr_half_mult))

            self.max_volume.setValue(self._effective_max_volume(cfg))
        finally:
            self._loading = False
        self._sync_kelly_enabled()
        self._refresh_kelly_status()
        self._dirty = False
        self._splitter_dirty = False
        keep = self._preset_ids.get(self.preset_combo.currentText()) if hasattr(self, "preset_combo") else None
        self._refresh_presets(keep)
        self._load_view_mode_from_cfg()
        # 每次载入都按配置里的 ui.risk_splitter 恢复左右分栏宽度。
        self._apply_splitter_sizes()
        self.status.setText(
            "已载入。改完点右侧「保存到配置文件」；想留备份再点「存为新档」。「重新载入」= 放弃未保存改动"
        )
        self.status.setStyleSheet("color: #8A94A6;")
        # 配置换了一份，上次算的逐腿金额随之作废，只留上限数字。
        self._rc_rows = None
        self._rc_notes = []
        self._rc_kelly_rows = None
        self._refresh_risk_limits()

    def _load_layers(self, risk: dict) -> None:
        """从 config.yaml 读取三层风控配置。"""
        # Layer 1
        leg_cfg = risk.get("leg") if isinstance(risk.get("leg"), dict) else {}
        default = leg_cfg.get("default") if isinstance(leg_cfg.get("default"), dict) else {}
        self.l1_max_loss.setValue(float(default.get("max_daily_loss") or 0))
        self.l1_max_dd.setValue(float(default.get("max_drawdown_pct") or 0))
        self.l1_min_interval.setValue(int(default.get("min_order_interval_sec") or 0))
        self.l1_max_orders.setValue(int(default.get("max_orders_per_day") or 0))
        self.l1_cool_after.setValue(int(default.get("cool_down_after_consecutive_losses") or 0))
        self.l1_cool_duration.setValue(int(default.get("cool_down_duration_sec") or 0))

        # Layer 2
        sym_cfg = risk.get("symbol") if isinstance(risk.get("symbol"), dict) else {}
        self.l2_max_net.setValue(float(sym_cfg.get("max_net_exposure_per_symbol") or 0))
        self.l2_max_gross.setValue(float(sym_cfg.get("max_gross_exposure_per_symbol") or 0))
        self.l2_max_sector.setValue(float(sym_cfg.get("max_sector_concentration_pct") or 0))

        # Layer 3（含账户热度总闸）
        port_cfg = risk.get("portfolio") if isinstance(risk.get("portfolio"), dict) else {}
        mode = str(port_cfg.get("mode") or "observe").strip().lower()
        mode_idx = self.l3_heat_mode.findData(mode)
        self.l3_heat_mode.setCurrentIndex(mode_idx if mode_idx >= 0 else 0)
        self.l3_max_heat.setValue(float(port_cfg.get("max_heat_pct") or 0))
        self.l3_max_net_pct.setValue(float(port_cfg.get("max_net_exposure_pct") or 0))
        self.l3_max_gross_pct.setValue(float(port_cfg.get("max_gross_exposure_pct") or 0))
        self.l3_max_var.setValue(float(port_cfg.get("max_var_95_pct") or 0))
        self.l3_max_cvar.setValue(float(port_cfg.get("max_cvar_95_pct") or 0))
        self.l3_var_lookback.setValue(int(port_cfg.get("var_lookback_days") or 60))
        self.l3_hedge_min.setValue(float(port_cfg.get("hedge_ratio_min") or 0))
        self.l3_hedge_max.setValue(float(port_cfg.get("hedge_ratio_max") or 0))
        self.l3_hedge_min_gross.setValue(float(port_cfg.get("hedge_ratio_min_gross_pct") or 0))

    def _effective_max_volume(self, cfg: dict[str, Any]) -> int:
        ctp = (cfg.get("trade") or {}).get("ctp") or {}
        try:
            from src.trader.ctp_limits import effective_max_order_volume
            from src.trader.ctp_profile import resolve_ctp_profile

            resolved = resolve_ctp_profile(
                ctp,
                account=cfg.get("account") or {},
                kind=ctp.get("account_kind"),
            )
            return int(
                effective_max_order_volume(
                    ctp.get("max_order_volume"), resolved.get("max_order_volume")
                )
            )
        except Exception:  # noqa: BLE001 - 档案缺失时退回公共值
            try:
                return max(1, int(ctp.get("max_order_volume") or 20))
            except (TypeError, ValueError):
                return 20

    def _kelly_cfg_from_form(self) -> dict[str, Any]:
        risk = self.context.cfg.get("risk") or {}
        old = risk.get("kelly") if isinstance(risk.get("kelly"), dict) else {}
        box = dict(old) if isinstance(old, dict) else {}
        box["enabled"] = bool(self.kelly_enabled.isChecked())
        box["fraction"] = fraction_from_label(self.kelly_fraction.currentText())
        box["max_f_pct"] = max(0.05, min(10.0, float(self.kelly_max.value())))
        box["auto_from_ledger"] = self.kelly_source.currentText() != SOURCE_MANUAL

        rate = parse_win_rate(self.kelly_win.text())
        if rate is None:
            box.pop("win_rate_pct", None)
            box.pop("win_rate", None)
        else:
            box["win_rate_pct"] = round(rate * 100.0, 4)
        payoff = parse_payoff(self.kelly_payoff.text())
        if payoff is None:
            box.pop("payoff", None)
        else:
            box["payoff"] = payoff
        box.pop("snapshot", None)
        box.pop("min_trades", None)
        return box

    def _collect(self) -> dict[str, Any]:
        cfg = copy.deepcopy(self.context.cfg)
        risk = cfg.setdefault("risk", {})
        risk["capital"] = float(self.capital.value())
        risk["risk_per_trade_pct"] = float(self.risk_pct.value())
        risk["max_trade_risk_pct"] = float(self.max_trade_risk_pct.value())
        risk["margin_usage_pct"] = float(self.margin_pct.value())
        # 实盘算手数读这个键。不勾就写成关，避免页面上关着、文件里还留着开。
        risk["vol_margin_budget"] = bool(self.vol_margin_budget.isChecked())
        risk["kelly"] = self._kelly_cfg_from_form()

        # ── 三层风控（61.4 新体系）───────────────────────────────
        leg_cfg = risk.setdefault("leg", {})
        default = leg_cfg.setdefault("default", {})
        default["max_daily_loss"] = float(self.l1_max_loss.value())
        default["max_drawdown_pct"] = float(self.l1_max_dd.value())
        default["min_order_interval_sec"] = int(self.l1_min_interval.value())
        default["max_orders_per_day"] = int(self.l1_max_orders.value())
        default["cool_down_after_consecutive_losses"] = int(self.l1_cool_after.value())
        default["cool_down_duration_sec"] = int(self.l1_cool_duration.value())
        # 经稳定端口双写腿默认与根键
        from src.risk.limits_view import RiskLimitsView

        RiskLimitsView.from_values(
            max_daily_loss=float(self.l1_max_loss.value()),
            min_order_interval_sec=int(self.l1_min_interval.value()),
            max_orders_per_day=int(self.l1_max_orders.value()),
        ).apply_to_risk(risk)

        sym_cfg = risk.setdefault("symbol", {})
        sym_cfg["max_net_exposure_per_symbol"] = float(self.l2_max_net.value())
        sym_cfg["max_gross_exposure_per_symbol"] = float(self.l2_max_gross.value())
        sym_cfg["max_sector_concentration_pct"] = float(self.l2_max_sector.value())

        port_cfg = risk.setdefault("portfolio", {})
        # 账户热度总闸：必须写入，不能再 pop（此前误当旧字段清掉）
        heat_mode = self.l3_heat_mode.currentData()
        port_cfg["mode"] = str(heat_mode or "observe")
        port_cfg["max_heat_pct"] = float(self.l3_max_heat.value())
        port_cfg["max_net_exposure_pct"] = float(self.l3_max_net_pct.value())
        port_cfg["max_gross_exposure_pct"] = float(self.l3_max_gross_pct.value())
        port_cfg["max_var_95_pct"] = float(self.l3_max_var.value())
        port_cfg["max_cvar_95_pct"] = float(self.l3_max_cvar.value())
        port_cfg["var_lookback_days"] = int(self.l3_var_lookback.value())
        port_cfg["hedge_ratio_min"] = float(self.l3_hedge_min.value())
        port_cfg["hedge_ratio_max"] = float(self.l3_hedge_max.value())
        port_cfg["hedge_ratio_min_gross_pct"] = float(self.l3_hedge_min_gross.value())
        # corr_threshold 已废弃；热度字段保留
        port_cfg.pop("corr_threshold", None)

        # 旧 global 段（如果还留着，迁移到 portfolio_policy 后清掉）
        risk.pop("global", None)

        old_dyn = risk.get("dynamic") if isinstance(risk.get("dynamic"), dict) else {}
        dyn = dict(old_dyn) if isinstance(old_dyn, dict) else {}
        fallback = dynamic_mod.DynamicExposure()
        dyn["enabled"] = bool(self.dyn_enabled.isChecked())
        dyn["dd_half_pct"] = float(self.dyn_dd_half.value())
        dyn["dd_pause_pct"] = float(self.dyn_dd_pause.value())
        dyn["atr_half_mult"] = max(1.01, float(self.dyn_atr_half.value()))
        dyn.setdefault("atr_period", fallback.atr_period)
        dyn.setdefault("atr_lookback", fallback.atr_lookback)
        dyn.setdefault("reduce_held", fallback.reduce_held)
        risk["dynamic"] = dyn

        self._apply_max_volume(cfg, int(self.max_volume.value()))
        return cfg

    @staticmethod
    def _apply_max_volume(cfg: dict[str, Any], volume: int) -> None:
        trade = cfg.setdefault("trade", {})
        ctp = trade.get("ctp") if isinstance(trade.get("ctp"), dict) else {}
        if not isinstance(ctp, dict):
            ctp = {}
            trade["ctp"] = ctp
        value = max(1, min(1000, int(volume)))
        ctp["max_order_volume"] = value
        profiles = ctp.get("ctp_profiles")
        if not isinstance(profiles, dict) or not profiles:
            return
        from src.trader.ctp_profile import profile_name_for_kind

        selected = str(ctp.get("ctp_profile") or "").strip()
        name = (
            selected
            if selected in profiles
            else profile_name_for_kind(ctp, ctp.get("account_kind"))
        )
        item = profiles.get(name)
        if isinstance(item, dict):
            item["max_order_volume"] = value

    # ---------- 精简 / 完整展示 ----------
    @staticmethod
    def _set_form_row_visible(widget: QWidget, visible: bool) -> None:
        """按 FormGrid 行显隐：标签、值、说明一起藏。"""
        parent = widget.parentWidget()
        # 勾选框可能包在 host 里
        host = widget
        grid_host = parent
        if parent is not None and not isinstance(parent, FormGrid):
            host = parent
            grid_host = parent.parentWidget()
        if not isinstance(grid_host, FormGrid):
            widget.setVisible(visible)
            return
        idx = grid_host.grid.indexOf(host)
        if idx < 0:
            widget.setVisible(visible)
            return
        row, _col, _rs, _cs = grid_host.grid.getItemPosition(idx)
        for col in range(grid_host.grid.columnCount()):
            item = grid_host.grid.itemAtPosition(row, col)
            if item is not None and item.widget() is not None:
                item.widget().setVisible(visible)

    def _load_view_mode_from_cfg(self) -> None:
        ui = self.context.cfg.get("ui") if isinstance(self.context.cfg, dict) else {}
        mode = "simple"
        if isinstance(ui, dict):
            raw = str(ui.get("risk_view") or "simple").strip().lower()
            if raw in {"simple", "full"}:
                mode = raw
        self._view_mode = mode
        idx = self.view_mode.findData(mode)
        self.view_mode.blockSignals(True)
        self.view_mode.setCurrentIndex(idx if idx >= 0 else 0)
        self.view_mode.blockSignals(False)
        self._apply_view_mode(mode, persist=False)

    def _on_view_mode_changed(self, *_args: object) -> None:
        if self._loading:
            return
        mode = str(self.view_mode.currentData() or "simple")
        self._apply_view_mode(mode, persist=True)

    def _apply_view_mode(self, mode: str, *, persist: bool) -> None:
        """精简=少显示；完整=全显示。不改表单数值与开仓公式。"""
        simple = mode != "full"
        self._view_mode = "simple" if simple else "full"
        for widget in self._advanced_form_widgets:
            self._set_form_row_visible(widget, not simple)
        # 凯利整块、动态减仓卡、高级分析 Tab
        for w in (self._kelly_title, self._kelly_form, self.kelly_status):
            w.setVisible(not simple)
        self._card_mgmt.setVisible(not simple)
        # 高级分析 Tab：精简时藏起来（仍保留实时状态）
        if hasattr(self, "tabs") and hasattr(self, "_tab_advanced_idx"):
            self.tabs.setTabVisible(self._tab_advanced_idx, not simple)
            if simple and self.tabs.currentIndex() == self._tab_advanced_idx:
                self.tabs.setCurrentIndex(0)
        # 卡片说明随档切换
        if simple:
            self._card_l1.note_label.setText(
                "日常够用：日亏、开仓间隔、每日次数。回撤/冷却在「完整」档。"
            )
            self._card_l2.note_label.setText("单品种最多几手；板块集中度在「完整」档。")
            self._card_l3.note_label.setText(
                "双腿时可开账户热度；VaR/对冲比等在「完整」档（填 0=关）。"
            )
            self._card_sizing.note_label.setText(
                "本金、单笔风险%、保证金、单笔最大手数。凯利在「完整」档。"
            )
        else:
            self._card_l1.note_label.setText(
                "腿与腿完全隔离；默认值在每个策略腿单独配置时可覆盖。"
            )
            self._card_l2.note_label.setText(
                "跨腿聚合：同一品种的多条腿净/毛敞口、板块集中度。"
            )
            self._card_l3.note_label.setText(
                "账户热度是全账户总闸；下面敞口/VaR/对冲比填 0=关。"
            )
            self._card_sizing.note_label.setText(
                "单笔开仓手数 = min(风险手数, 保证金上限, 下单上限)"
            )
        if persist:
            try:
                cfg = copy.deepcopy(self.context.cfg)
                ui = cfg.setdefault("ui", {})
                if not isinstance(ui, dict):
                    ui = {}
                    cfg["ui"] = ui
                ui["risk_view"] = self._view_mode
                self.context.save(cfg)
            except Exception as exc:  # noqa: BLE001
                self.status.setText(f"展示档已切换，但记住偏好失败：{exc}")
                self.status.setStyleSheet("color: #FF9F0A;")
                return
        tip = "精简档：只显示日常项" if simple else "完整档：显示全部风控项"
        self.status.setText(tip + "（不改开仓公式；数值仍按配置文件）")
        self.status.setStyleSheet("color: #8A94A6;")

    def _fill_risk_patch_into_form(self, merged: dict[str, Any]) -> None:
        """把 merge 后的 risk 字典灌进控件（不写盘）。"""
        self._loading = True
        try:
            self.risk_pct.setValue(float(merged.get("risk_per_trade_pct") or 0))
            self.max_trade_risk_pct.setValue(float(merged.get("max_trade_risk_pct") or 0))
            self.margin_pct.setValue(float(merged.get("margin_usage_pct") or 0))
            from src.strategy.types import config_flag

            self.vol_margin_budget.setChecked(
                config_flag(merged.get("vol_margin_budget"), default=False)
            )
            kelly = merged.get("kelly") if isinstance(merged.get("kelly"), dict) else {}
            self.kelly_enabled.setChecked(bool(kelly.get("enabled", False)))
            self.kelly_fraction.setCurrentText(
                label_from_fraction(float(kelly.get("fraction") or 0.25))
            )
            self.kelly_max.setValue(float(kelly.get("max_f_pct") or 1.0))
            auto = bool(kelly.get("auto_from_ledger", True))
            self.kelly_source.setCurrentText(SOURCE_AUTO if auto else SOURCE_MANUAL)
            self._load_layers(merged)
            dyn = merged.get("dynamic") if isinstance(merged.get("dynamic"), dict) else {}
            if "enabled" in dyn:
                self.dyn_enabled.setChecked(bool(dyn.get("enabled")))
            if "dd_half_pct" in dyn:
                self.dyn_dd_half.setValue(float(dyn.get("dd_half_pct") or 0))
            if "dd_pause_pct" in dyn:
                self.dyn_dd_pause.setValue(float(dyn.get("dd_pause_pct") or 0))
            if "atr_half_mult" in dyn:
                self.dyn_atr_half.setValue(float(dyn.get("atr_half_mult") or 1.8))
        finally:
            self._loading = False
        self._sync_kelly_enabled()
        self._refresh_kelly_status()

    # ---------- 智能风控 ----------
    @wrap_slot
    def open_smart_risk(self) -> None:
        """打开智能风控对话框（预览后由用户确认才填表/保存）。"""
        from src.qt_ui.widgets.smart_risk_dialog import SmartRiskDialog

        backtest_page = None
        pages = getattr(self.window, "_pages", None) if self.window is not None else None
        if isinstance(pages, dict):
            backtest_page = pages.get("research_backtest")
        dialog = SmartRiskDialog(
            self.context, self, backtest_page=backtest_page, parent=self
        )
        dialog.exec()

    def apply_smart_plan(self, plan: Any) -> dict[str, Any]:
        """把智能风控方案填进表单（不写盘）。返回合并后的 risk 字典。"""
        risk: dict[str, Any] = {}
        if isinstance(self.context.cfg.get("risk"), dict):
            risk = copy.deepcopy(self.context.cfg["risk"])
        try:
            form_cfg = self._collect()
            if isinstance(form_cfg.get("risk"), dict):
                risk = copy.deepcopy(form_cfg["risk"])
        except Exception:  # noqa: BLE001 - 表单异常时退回已保存配置
            pass
        merged = merge_risk_preset(risk, plan.risk_patch)
        self._fill_risk_patch_into_form(merged)
        self.max_volume.setValue(int(plan.max_order_volume))
        self.mark_dirty()
        self.status.setText(
            f"已填入智能风控（{plan.profile_label}档）：点「保存到配置文件」才生效"
        )
        self.status.setStyleSheet("color: #FF9F0A;")
        return merged

    @wrap_slot
    def _one_click_simple_archive(self) -> None:
        """填精简数 → 保存到配置文件 → 另存「精简实盘」档 → 切到精简展示。"""
        from datetime import datetime

        from src.qt_ui.models.risk_presets import add_preset

        if not confirm(
            self,
            "一键精简存档",
            "将写入精简风控（日亏/间隔/次数/1 手；关掉凯利、热度、VaR、冷却等），\n"
            "保存到正在用的配置文件，并另留一份存档。\n\n"
            "不改策略止损与开仓公式。确定？",
        ):
            return
        risk = {}
        if isinstance(self.context.cfg.get("risk"), dict):
            risk = copy.deepcopy(self.context.cfg["risk"])
        try:
            form_cfg = self._collect()
            if isinstance(form_cfg.get("risk"), dict):
                risk = copy.deepcopy(form_cfg["risk"])
        except Exception:  # noqa: BLE001
            pass
        merged = merge_risk_preset(risk, simple_live_preset())
        self._fill_risk_patch_into_form(merged)
        self.max_volume.setValue(1)
        self.mark_dirty()
        self.save(auto=False)
        if self._dirty:
            # save 失败时不要继续存档
            return
        try:
            cfg = self._collect()
            stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            entry = add_preset(
                self.context.root_dir,
                cfg,
                name=f"{SIMPLE_LIVE_LABEL}-{stamp}",
            )
        except Exception as exc:  # noqa: BLE001
            error(self, "存档失败", f"配置已写入，但备份失败：{exc}")
            return
        self._refresh_presets(select_id=str(entry.get("id") or ""))
        # 切到精简展示并记住
        idx = self.view_mode.findData("simple")
        self.view_mode.blockSignals(True)
        self.view_mode.setCurrentIndex(idx if idx >= 0 else 0)
        self.view_mode.blockSignals(False)
        self._apply_view_mode("simple", persist=True)
        self.status.setText(
            f"已精简并保存；存档「{entry.get('name')}」。靠策略止损 + 日亏/手数即可。"
        )
        self.status.setStyleSheet("color: #30D158;")

    # ---------- 风控存档 ----------
    def _refresh_presets(self, select_id: str | None = None) -> None:
        """刷新风控存档下拉。"""
        from src.qt_ui.models.risk_presets import load_presets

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
            self._preset_ids[label] = vid
            labels.append(label)
            if select_id and vid == select_id:
                chosen = label
        if not labels:
            labels = ["（还没有风控存档）"]
        elif not chosen:
            chosen = labels[0]
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        self.preset_combo.addItems(labels)
        if chosen in labels:
            self.preset_combo.setCurrentText(chosen)
        self.preset_combo.blockSignals(False)
        self.preset_combo.updateGeometry()

    @wrap_slot
    def save_as_new_preset(self) -> None:
        """当前风控另存为新档。"""
        from src.qt_ui.models.risk_presets import add_preset

        if self._dirty:
            self.save(auto=False)
        try:
            cfg = self._collect()
            entry = add_preset(self.context.root_dir, cfg)
        except Exception as exc:  # noqa: BLE001
            error(self, "存档失败", str(exc))
            return
        self._refresh_presets(select_id=str(entry.get("id") or ""))
        self.status.setText(f"已存为新档: {entry.get('name')}")
        self.status.setStyleSheet("color: #30D158;")

    @wrap_slot
    def overwrite_selected_preset(self) -> None:
        """覆盖选中的风控存档。"""
        from src.qt_ui.models.risk_presets import get_preset, update_preset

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
            f"用当前风控覆盖这条存档？\n\n{label}\n\n名字保留，内容换成现在这一套。",
        ):
            return
        if self._dirty:
            self.save(auto=False)
        try:
            cfg = self._collect()
            result = update_preset(self.context.root_dir, vid, cfg)
        except Exception as exc:  # noqa: BLE001
            error(self, "覆盖失败", str(exc))
            return
        self._refresh_presets(select_id=vid)
        self.status.setText(f"已覆盖存档: {result.get('name')}")
        self.status.setStyleSheet("color: #30D158;")

    @wrap_slot
    def toggle_rename_preset(self) -> None:
        """修改名称 ↔ 保存名称。"""
        if not self._preset_renaming:
            vid = self._preset_ids.get(self.preset_combo.currentText())
            if not vid:
                warn(self, "还没有存档", "请先点「存为新档」，再来改名。")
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
        from src.qt_ui.models.risk_presets import rename_preset

        name = self.preset_combo.currentText().strip()
        if not name:
            warn(self, "名称不能为空", "请输入存档名称。")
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

    @wrap_slot
    def apply_preset(self) -> None:
        """一键应用选中风控存档并写回 config.yaml。"""
        from src.qt_ui.models.risk_presets import apply_payload_to_config, get_preset, summary_text

        vid = self._preset_ids.get(self.preset_combo.currentText())
        if not vid:
            warn(self, "还没有存档", "请先点「存为新档」或「起步模板」后再存档。")
            return
        entry = get_preset(self.context.root_dir, vid)
        payload = (entry or {}).get("payload")
        if not isinstance(payload, dict):
            error(self, "找不到存档", "这一份读不出来，请重新保存一次。")
            return
        label = self.preset_combo.currentText()
        if not confirm(
            self,
            "一键应用风控存档",
            f"将用这一份盖住当前风控，并写入配置文件：\n\n{label}\n\n"
            f"{summary_text(payload)}\n\n确定？",
        ):
            return
        merged = apply_payload_to_config(self.context.cfg, payload)
        try:
            self.context.save(merged)
        except Exception as exc:  # noqa: BLE001
            error(self, "一键应用失败", f"写配置文件失败：{exc}")
            return
        if self.context.running:
            try:
                self.context.worker.apply_runtime_config(merged)
            except Exception as exc:  # noqa: BLE001
                self.status.setText(f"已写入文件，但同步常驻失败：{exc}")
                self.status.setStyleSheet("color: #FF453A;")
                self.reload()
                self._refresh_presets(vid)
                return
        self._dirty = False
        self.reload()
        self._refresh_presets(vid)
        tip = "；常驻已同步，下一轮扫描生效" if self.context.running else ""
        self.status.setText(f"已一键应用风控存档：{label}{tip}")
        self.status.setStyleSheet("color: #30D158;")

    @wrap_slot
    def delete_preset(self) -> None:
        """删除选中的风控存档（不改正在用的配置）。"""
        from src.qt_ui.models.risk_presets import delete_preset

        vid = self._preset_ids.get(self.preset_combo.currentText())
        if not vid:
            warn(self, "还没有存档", "没有可删的风控存档。")
            return
        label = self.preset_combo.currentText()
        if not confirm(self, "删除存档", f"删除这份风控备份？\n\n{label}\n\n不会改正在用的配置。"):
            return
        try:
            removed = delete_preset(self.context.root_dir, vid)
        except Exception as exc:  # noqa: BLE001
            error(self, "删除失败", str(exc))
            return
        self._refresh_presets()
        self.status.setText(f"已删除风控存档：{removed}")
        self.status.setStyleSheet("color: #8A94A6;")

    @wrap_slot
    def _apply_dual_leg_preset(self) -> None:
        """把双腿商品起步模板填进表单；不写盘，需再保存或存为新档。"""
        if self._loading:
            return
        risk = {}
        if isinstance(self.context.cfg.get("risk"), dict):
            risk = copy.deepcopy(self.context.cfg["risk"])
        try:
            form_cfg = self._collect()
            if isinstance(form_cfg.get("risk"), dict):
                risk = copy.deepcopy(form_cfg["risk"])
        except Exception:  # noqa: BLE001
            pass
        merged = merge_risk_preset(risk, dual_leg_commodity_preset())
        self._fill_risk_patch_into_form(merged)
        self.mark_dirty()
        self.status.setText(
            "已填入起步模板。要生效请点「保存到配置文件」；想留备份再点「存为新档」"
        )
        self.status.setStyleSheet("color: #FF9F0A;")

    # ---------- 保存 ----------
    def mark_dirty(self) -> None:
        if self._loading or self._dirty:
            return
        self._dirty = True
        self.status.setText("有未保存修改：点「保存到配置文件」写回正在用的配置；切页也会自动保存")
        self.status.setStyleSheet("color: #FF9F0A;")

    @wrap_slot
    def save(self, *, auto: bool = False) -> None:
        try:
            cfg = self._collect()
            sizes = [int(x) for x in self._splitter.sizes()]
            if len(sizes) == 2 and all(x > 0 for x in sizes):
                ui = cfg.setdefault("ui", {})
                if not isinstance(ui, dict):
                    ui = {}
                    cfg["ui"] = ui
                ui["risk_splitter"] = sizes
            self.context.save(cfg)
        except Exception as exc:  # noqa: BLE001
            self.status.setText(f"保存失败：{exc}")
            self.status.setStyleSheet("color: #FF453A;")
            return
        self._dirty = False
        self._splitter_dirty = False
        running = self.context.running
        if running:
            try:
                self.context.worker.apply_runtime_config(cfg)
            except Exception as exc:  # noqa: BLE001
                self.status.setText(f"已写入文件，但同步给常驻失败：{exc}")
                self.status.setStyleSheet("color: #FF453A;")
                return
        if auto:
            self.status.setText("离开页面已自动保存到 config/config.yaml")
        elif running:
            self.status.setText("已保存；运行中的常驻已同步手数与频率，下一轮生效")
        else:
            self.status.setText("已保存到 config/config.yaml")
        self.status.setStyleSheet("color: #30D158;")

    def save_if_dirty(self) -> None:
        if self._dirty or self._splitter_dirty:
            self.save(auto=True)

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        self._rc_stop_auto()
        self.save_if_dirty()
        super().hideEvent(event)

    def on_show(self) -> None:
        if not self._dirty:
            self.reload()
        elif not self._splitter_dirty:
            self._apply_splitter_sizes()
        # 「风险金额」要的是现状：进页面就算一次，省得每次都点按钮。
        self.refresh_risk_cash()
        self._rc_start_auto()

    # ---------- 凯利状态 ----------
    def _on_kelly_changed(self, *_args: object) -> None:
        if self._loading:
            return
        self._kelly_live_cache = None
        self._sync_kelly_enabled()
        self._refresh_kelly_status()
        if hasattr(self, "rc_budget"):
            self._refresh_risk_limits()
        self.mark_dirty()

    def _sync_kelly_enabled(self) -> None:
        manual = self.kelly_source.currentText() == SOURCE_MANUAL
        for widget in (self.kelly_win, self.kelly_payoff):
            widget.setEnabled(manual)

    def _refresh_kelly_status(self) -> None:
        cfg = {"risk": {"risk_per_trade_pct": float(self.risk_pct.value())}}
        cfg["risk"]["kelly"] = self._kelly_cfg_from_form()
        text = status_text(cfg)
        if cfg["risk"]["kelly"].get("enabled") and cfg["risk"]["kelly"].get(
            "auto_from_ledger", True
        ):
            text += self._kelly_live_text(cfg)
        self.kelly_status.setText(text)

    def _kelly_symbol(self) -> str:
        strategy = self.context.cfg.get("strategy") or {}
        for leg in strategy.get("legs") or []:
            if not isinstance(leg, dict):
                continue
            symbol = str(leg.get("symbol") or "").strip()
            if symbol:
                return symbol
        for item in strategy.get("symbols") or []:
            text = str(item or "").strip()
            if text:
                return text
        trade = self.context.cfg.get("trade") or {}
        return str(trade.get("symbol") or "").strip()

    def _kelly_live_text(self, cfg: dict[str, Any]) -> str:
        now = time.monotonic()
        if self._kelly_live_cache and now - self._kelly_live_cache[0] < 5.0:
            return self._kelly_live_cache[1]
        try:
            text = self._kelly_live_text_now(cfg)
        except Exception:  # noqa: BLE001 - 账本异常不能拖垮风控页
            text = ""
        self._kelly_live_cache = (now, text)
        return text

    def _kelly_live_text_now(self, cfg: dict[str, Any]) -> str:
        from src.account.signal_book import load_book, matched_closes
        from src.risk.kelly import (
            DEFAULT_MIN_SAMPLES,
            DEFAULT_WINDOW,
            full_kelly_f,
            kelly_box,
            summarize_closed_rows,
        )

        box = kelly_box(cfg)
        window = int(box.get("window", DEFAULT_WINDOW) or DEFAULT_WINDOW)
        min_samples = int(box.get("min_samples", DEFAULT_MIN_SAMPLES) or DEFAULT_MIN_SAMPLES)
        symbol = self._kelly_symbol()
        book = load_book(self.context.root_dir)
        rows = matched_closes(book) if book is not None else []
        stats = summarize_closed_rows(rows, symbol, window=window)
        count = int(stats["sample_count"])
        flat = int(stats.get("flat_count", 0) or 0)
        shown = symbol or "本腿"
        note = f"，另有 {flat} 笔打平未计" if flat else ""
        if count < min_samples:
            fixed = float(cfg["risk"].get("risk_per_trade_pct", 1.0) or 0.0)
            max_f = float(box.get("max_f_pct", 10.0) or 10.0)
            return (
                f" ｜ 当前 {shown}：净样本 {count}/{min_samples} 笔{note}，"
                f"暂按固定风险 {min(fixed, max_f):g}%。"
            )
        rate = float(stats["win_rate"])
        payoff = float(stats["payoff"])
        if full_kelly_f(rate, payoff) <= 1e-12:
            fixed = float(cfg["risk"].get("risk_per_trade_pct", 1.0) or 0.0)
            max_f = float(box.get("max_f_pct", 10.0) or 10.0)
            tail = f"负期望，回退固定风险 {min(fixed, max_f):g}%"
        else:
            tail = "正期望"
        return (
            f" ｜ 当前 {shown}：最近 {count} 笔{note}，"
            f"胜率 {rate:.0%}、盈亏比 {payoff:.2f}（{tail}）。"
        )

    # ---------- 实时状态（Tab 2，读 GlobalRiskManager 运行态）----------
    def _refresh_layer_status(self) -> None:
        """尝试从运行中的 GlobalRiskManager 拉三层 snapshot 展示。"""
        try:
            worker = getattr(self.context, "worker", None)
            runner = getattr(worker, "runner", None) if worker else None
            mgr = getattr(runner, "global_risk", None) if runner else None
            if mgr is None:
                self._layer_status.setText(
                    "⚠️ 未接入三层风控运行态。请先启动常驻（CTP 运行 → 策略自动真实账户）。"
                )
                return
            snap = mgr.snapshot()
            lines = ["=== Layer 1 · 腿级状态 ==="]
            legs = snap.get("legs") or {}
            if not legs:
                lines.append("  （暂无注册腿）")
            for leg_name, state in legs.items():
                daily = state.get("daily_pnl", 0)
                halted = state.get("halted", False)
                halt_kind = state.get("halt_kind", "")
                consec = state.get("consecutive_losses", 0)
                interval_left = state.get("interval_left", 0)
                lines.append(
                    f"  {leg_name}: 日亏 {daily:+.0f}  |  连亏 {consec} 笔"
                    f"  |  {'🔴 ' + halt_kind if halted else '🟢 正常'}"
                    f"{'  | 距下次开仓 ≥' + str(interval_left) + 's' if interval_left else ''}"
                )
            lines.append("\n=== Layer 2 · 品种级状态 ===")
            syms = snap.get("symbols") or {}
            if not syms:
                lines.append("  （暂无品种持仓）")
            else:
                for sym, pos in syms.items():
                    long_ = pos.get("long_lots", 0)
                    short_ = pos.get("short_lots", 0)
                    lines.append(f"  {sym}: 多 {long_} 手  |  空 {short_} 手  |  净 {long_ - short_:+}")
                sector_gross = snap.get("sector_gross") or syms.get("_sector_gross") or snap.get("_sector_gross") or {}
                sector_value = snap.get("sector_value") or {}
                if sector_gross:
                    eq_now = float((snap.get("portfolio") or {}).get("equity") or 0)
                    parts = []
                    for sec, lots in sector_gross.items():
                        text = f"{sec} {lots}手"
                        val = sector_value.get(sec)
                        if val is not None:
                            text += f"/{float(val):,.0f}元"
                            if eq_now > 0:
                                text += f"({float(val) / eq_now * 100:.1f}%)"
                        parts.append(text)
                    lines.append("  板块毛敞口: " + "  ".join(parts))
            lines.append("\n=== Layer 3 · 组合级状态 ===")
            portfolio = snap.get("portfolio") or {}
            eq = portfolio.get("equity", 0)
            net = portfolio.get("net_lots", 0)
            gross = portfolio.get("gross_lots", 0)
            net_v = portfolio.get("net_value_proxy", 0)
            gross_v = portfolio.get("gross_value_proxy", 0)
            net_pct = (net_v / eq * 100) if eq else 0
            gross_pct = (gross_v / eq * 100) if eq else 0
            lines.append(
                f"  权益 {eq:,.0f}  |  净手数 {net:+}  |  毛手数 {gross}"
                f"\n  净敞口 {net_v:,.0f} ({net_pct:.1f}%)  |  毛敞口 {gross_v:,.0f} ({gross_pct:.1f}%)"
            )
            var95 = portfolio.get("var_95_pct")
            cvar95 = portfolio.get("cvar_95_pct")
            if var95 is not None:
                lines.append(f"  VaR(95%) {var95:.2f}%  |  CVaR(95%) {cvar95:.2f}%" if cvar95 is not None else f"  VaR(95%) {var95:.2f}%")
            hist = portfolio.get("daily_pnl_history")
            if hist:
                lines.append(f"  历史日盈亏样本: {len(hist)} 天")
            budget = getattr(getattr(runner, "risk", None), "risk_budget", None)
            if isinstance(budget, dict) and budget:
                lines.append("\n=== 账户风险预算 ===")
                if not budget.get("enabled"):
                    lines.append("  未启用（risk.budget.enabled=false）")
                else:
                    lines.append(
                        f"  每笔风险 {float(budget.get('effective_risk_pct', 0) or 0):.2f}%"
                        f"（基准 {float(budget.get('base_risk_pct', 0) or 0):.2f}%）"
                        f" | 年化波动 {float(budget.get('annual_vol_pct', 0) or 0):.1f}%"
                        f" / 目标 {float(budget.get('target_vol_pct', 0) or 0):.1f}%"
                        f" | 波动系数 {float(budget.get('vol_scale', 1) or 1):.2f}"
                        f" | 相关性系数 {float(budget.get('corr_scale', 1) or 1):.2f}"
                    )
                    legs_budget = budget.get("leg_risk_pct") or {}
                    if isinstance(legs_budget, dict) and legs_budget:
                        legs_text = "  ".join(
                            f"{name} {float(pct):.2f}%" for name, pct in legs_budget.items()
                        )
                        lines.append(f"  逐腿风险预算: {legs_text}")
                    stage = int(budget.get("stage", 0) or 0)
                    paused = bool(budget.get("paused"))
                    review = bool(budget.get("manual_review"))
                    lines.append(
                        f"  回撤 {float(budget.get('drawdown_pct', 0) or 0):.2f}%"
                        f" | 阶段 {stage}"
                        f" | {'🔴 暂停开新仓' if paused else '🟢 正常'}"
                        f"{' | 需人工复核' if review else ''}"
                    )
                    max_legs = budget.get("max_concurrent_legs")
                    if max_legs is not None:
                        lines.append(f"  同时最多持有腿数: {int(max_legs)}")
                    pause_reason = str(budget.get("pause_reason") or "")
                    if pause_reason:
                        lines.append(f"  暂停原因: {pause_reason}")
            self._layer_status.setText("\n".join(lines))
        except Exception as e:  # noqa: BLE001
            self._layer_status.setText(f"⚠️ 读取失败: {e}")


__all__ = ["RiskPage"]
