"""策略优化独立页：网格搜索、参数版本历史与参数曲面。

后台线程只通过 AppContext.post_to_main / QtBridge.task_done 回主线程；
这里只复用 src.backtest 等后台模块，不修改它们的算法。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from loguru import logger
from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.models.catalog import engine_choices, period_combo, read_period
from src.qt_ui.pages.backtest_page import (
    apply_run_switches,
    apply_sizing_switches,
    exchange_limits_enabled,
    date_edit as _date_edit,
    date_text as _date_text,
    extend_end_for_night,
    symbols_from_cfg as _symbols_from_cfg,
)
from src.qt_ui.widgets.card import Card, FormGrid
from src.qt_ui.widgets.dialogs import confirm, error, info, warn, wrap_slot

RANGE_PRESETS = ("全部可用", "最近3天", "最近7天", "最近14天", "自定义")
RECENT_DAYS = {"最近3天": 3, "最近7天": 7, "最近14天": 14}
DEPTHS = ("精简", "标准", "完整")
MODES = ("一次切断", "滚动前进")


def _duration_text(seconds: float) -> str:
    """秒数写成「12秒」「3分05秒」「1小时20分」，给进度提示和预计剩余时间用。"""
    sec = int(max(0.0, seconds))
    if sec < 60:
        return f"{sec}秒"
    minutes, sec = divmod(sec, 60)
    if minutes < 60:
        return f"{minutes}分{sec:02d}秒"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}小时{minutes:02d}分"


def _open_path(path: str) -> bool:
    try:
        if sys.platform.startswith("win"):
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("打不开 {}: {}", path, exc)
        return False


def _export_fail_text(path: str, exc: BaseException) -> str:
    from src.export.book import is_excel_locked, locked_file_hint

    if is_excel_locked(exc):
        return locked_file_hint(path)
    return str(exc)


def _export_saved_note(chosen: str, written: Any) -> str:
    from src.export.book import export_lock_note

    return export_lock_note(chosen, written)


class OptimizePanel(QWidget):
    """网格优化：训练段打分、检验段验收，只出报告不自动写配置。"""

    def __init__(
        self,
        context: AppContext,
        window: QWidget | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.context = context
        self.window = window
        self._running = False
        self._loaded = False
        self._opt_started_at: float | None = None
        self._opt_progress_at = 0.0
        self._last_opt_params: dict[str, Any] = {}
        self._last_opt_engine = ""
        self._last_opt_accepted = False
        self._last_opt_reason = ""
        self._last_opt_trials: list[dict[str, Any]] = []
        self._last_opt_ctx: dict[str, Any] = {}
        self._last_evolve_better = False
        self._last_evolve_reason = ""
        self._last_opt_compared = False
        # 上一轮训练段材料、模型建议，以及确认后第二轮要搜的网格。
        self._guide_context: dict[str, Any] = {}
        self._guide_advice = ""
        self._guide_next_grid: dict[str, list[Any]] | None = None
        self._guide_next_skip: list[dict[str, Any]] = []
        self._use_narrow = False
        self._hist_id_by_label: dict[str, str] = {}
        self._surface_dialog: QDialog | None = None
        self._build_ui()
        self.context.bridge.task_done.connect(self._on_task_done)

    # ---------- 界面 ----------
    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        left = QScrollArea()
        left.setWidgetResizable(True)
        left.setFrameShape(QFrame.Shape.NoFrame)
        left.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        left.setMinimumWidth(420)
        content = QWidget()
        box = QVBoxLayout(content)
        box.setContentsMargins(0, 0, 8, 0)
        box.setSpacing(10)
        box.addWidget(self._build_condition_card())
        box.addWidget(self._build_limits_card())
        box.addWidget(self._build_start_card())
        box.addWidget(self._build_write_card())
        box.addWidget(self._build_history_card())
        box.addStretch(1)
        left.setWidget(content)

        result_card = Card("策略优化结果", "报告保存在 data/optimize_last.json")
        self.progress_label = QLabel("尚未开始")
        self.progress_label.setObjectName("CardNote")
        self.progress_label.setWordWrap(True)
        result_card.body().addWidget(self.progress_label)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(10)
        result_card.body().addWidget(self.progress)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setPlaceholderText("点左侧「开始策略优化」后在这里显示进度与最优参数")
        result_card.body().addWidget(self.output, 1)
        surface_row = QHBoxLayout()
        self.surface_btn = QPushButton("参数曲面")
        self.surface_btn.setObjectName("Ghost")
        self.surface_btn.clicked.connect(self._open_opt_surface)
        surface_row.addWidget(self.surface_btn)
        surface_note = QLabel("用本轮试验画两个参数的得分热力图，不重跑回测")
        surface_note.setObjectName("CardNote")
        surface_note.setWordWrap(True)
        surface_row.addWidget(surface_note, 1)
        result_card.body().addLayout(surface_row)
        self.guide_output = QPlainTextEdit()
        self.guide_output.setReadOnly(True)
        self.guide_output.setFixedHeight(150)
        self.guide_output.setPlaceholderText(
            "一轮优化完成后，可请大模型根据训练段成绩建议下一轮搜哪里。这是建议，不是写入配置。"
        )
        result_card.body().addWidget(self.guide_output)

        # 用 QSplitter 组合左右分栏（用户可拖动中间分隔线）
        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(left)
        splitter.addWidget(result_card)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([500, 750])
        root.addWidget(splitter, 1)

        self.output.setPlainText(
            "点左侧「开始策略优化」。第一次选旋钮：开关关掉即可。\n"
            "衰减后打开「对照正在用的参数」再搜，默认不改实盘。\n"
            "全面更好时，写入按钮会变成「写入并切实盘」。切坏了用下方回溯或重置出厂。\n"
        )

    @staticmethod
    def _note(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("CardNote")
        label.setWordWrap(True)
        return label

    def _build_condition_card(self) -> Card:
        from src.data.quote_check import SOURCE_LABELS

        card = Card("优化条件", "训练段挑参数，检验段只验收。只生成报告，最优参数需人工确认后再写入配置")
        card.body().addWidget(
            self._note(
                "第一次选旋钮：直接开始优化。已经在用、后来衰减了：打开「对照正在用的参数」再搜，"
                "默认不改实盘。写入前会备份这一套策略的参数版本；需要整页还原时再留配置存档。"
            )
        )
        form = FormGrid()

        self.engine = QComboBox()
        for label, code in engine_choices():
            self.engine.addItem(label, code)
        self.engine.currentIndexChanged.connect(lambda _index: self._refresh_opt_history())
        form.add("策略引擎", self.engine)

        self.source = QComboBox()
        self.source.addItems(list(SOURCE_LABELS))
        form.add("行情数据源", self.source)

        self.symbol = QComboBox()
        self.symbol.setEditable(True)
        self.symbol.setMinimumWidth(160)
        form.add("策略优化品种", self.symbol)
        card.body().addWidget(
            self._note(
                "下拉读取「品种与合约.xlsx」启用=是的合约，也可手填。"
                "改了回测条件后，可在历史回测页点「把条件同步到策略优化页」。"
            )
        )

        self.timeframe = period_combo("15")
        form.add("信号周期", self.timeframe)
        self.trail = period_combo("15")
        form.add("止损周期", self.trail)

        self.range = QComboBox()
        self.range.addItems(list(RANGE_PRESETS))
        form.add("时间段", self.range)

        today = QDate.currentDate()
        self.start = _date_edit(QDate(today.year(), 1, 1))
        form.add("开始日期", self.start, "点日历选择，默认当年1月1日")
        self.end = _date_edit(today)
        form.add("结束日期", self.end, "点日历；只算到当天 20:59")

        self.include_night = QCheckBox("含当晚夜盘（结束日推到下一交易日）")
        form.add("含当晚夜盘", self.include_night)

        self.depth = QComboBox()
        for item in DEPTHS:
            self.depth.addItem(item, item)
        self.depth.setCurrentText("标准")
        form.add("搜索深度", self.depth)

        self.algorithm = QComboBox()
        self.algorithm.addItem("穷举", "穷举")
        self.algorithm.addItem("遗传", "遗传")
        self.algorithm.setCurrentText("穷举")
        self.algorithm.currentIndexChanged.connect(self._on_algorithm_changed)
        form.add("搜索算法", self.algorithm, "穷举=遍历；遗传=DEAP GA，大空间快3000x，自动回退穷举")

        self.ga_pop = QSpinBox()
        self.ga_pop.setRange(20, 500)
        self.ga_pop.setValue(100)
        self.ga_pop.setSingleStep(10)
        form.add("GA种群大小", self.ga_pop, "每代个体数。默认100；大空间可拉到200-300")

        self.ga_ngen = QSpinBox()
        self.ga_ngen.setRange(5, 100)
        self.ga_ngen.setValue(30)
        self.ga_ngen.setSingleStep(5)
        form.add("GA进化代数", self.ga_ngen, "迭代代数。默认30；复杂空间可到50-80")

        self._ga_param_boxes = (self.ga_pop, self.ga_ngen)
        self._on_algorithm_changed(self.algorithm.currentIndex())

        self.open_table_btn = QPushButton("打开优化参数表")
        self.open_table_btn.setObjectName("Ghost")
        self.open_table_btn.clicked.connect(self._open_optimizer_file)
        form.add_full(self.open_table_btn)
        card.body().addWidget(
            self._note("config/优化参数.xlsx：改网格档位和中文名，保存后下次优化生效")
        )

        self.trials = QSpinBox()
        # 旧版只要求至少 5 组，不设上限；这里也放宽到实际跑不动的量级。
        self.trials.setRange(5, 100_000)
        self.trials.setValue(1600)
        form.add("最多试几组", self.trials, "理论组合超过这个数就随机抽；没超过就全跑")

        self.holdout = QDoubleSpinBox()
        self.holdout.setRange(10.0, 50.0)
        self.holdout.setDecimals(0)
        self.holdout.setSingleStep(1.0)
        self.holdout.setSuffix(" %")
        self.holdout.setValue(30.0)
        form.add("检验比例%", self.holdout, "默认30，可填10～50。剩下的才用来挑参数")

        self.mode = QComboBox()
        for item in MODES:
            self.mode.addItem(item, item)
        form.add("检验方式", self.mode)

        self.walk_steps = QSpinBox()
        self.walk_steps.setRange(1, 20)
        self.walk_steps.setValue(3)
        form.add("滚动段数", self.walk_steps, "仅滚动前进用，默认3。段数越多越久")

        self.freeze = QCheckBox("冻结最后半年")
        form.add("冻结最后半年", self.freeze)

        self.freeze_days = QSpinBox()
        self.freeze_days.setRange(30, 730)
        self.freeze_days.setValue(180)
        form.add("冻结天数", self.freeze_days, "默认180天。这段只验收一次，搜索碰不到；看过就不能再当验收")

        self.rollover = QCheckBox("按主力合约换月连续回测")
        form.add(
            "主力换月",
            self.rollover,
            "具体合约勾上后，换月点平旧仓并按名义市值把原方向映射到新主力；默认关，跟你传的合约一致",
        )

        card.body().addWidget(form)
        # 持久化按钮行：保存/加载页面配置（和历史回测、交叉测试页一致）
        btn_row = QHBoxLayout()
        self.save_state_btn = QPushButton("保存当前页配置")
        self.save_state_btn.setObjectName("Ghost")
        self.save_state_btn.setToolTip(
            "把当前优化参数（品种/引擎/周期/日期/搜索深度/最多试几组/检验方式/开仓限制等）"
            "存到 data/optimize_page_state.json；下次打开页面自动恢复"
        )
        self.save_state_btn.clicked.connect(self._save_page_state)
        btn_row.addWidget(self.save_state_btn)
        self.load_state_btn = QPushButton("加载已保存")
        self.load_state_btn.setObjectName("Ghost")
        self.load_state_btn.setToolTip("恢复上次保存的优化页配置")
        self.load_state_btn.clicked.connect(lambda: self._load_page_state(show_message=True))
        btn_row.addWidget(self.load_state_btn)
        btn_row.addStretch(1)
        card.body().addLayout(btn_row)
        card.body().addWidget(
            self._note(
                "一次切断：按比例切一刀。滚动前进：把检验段拆成多段，走一步再验一步。"
                "打开「冻结最后半年」时，最后这段永远不参与挑参数；过关后再验收一次，"
                "看过就不能用同一段再调参。优化结束后还会把检验成交打乱，分不清规则还是运气时不写入。"
                "其它启用的合约会用同一组参数再跑一遍（不再重搜）。开仓限制跟下面的限制卡共用，"
                "点开始不会被交易配置改回去。"
            )
        )
        return card

    def _on_algorithm_changed(self, _index: int) -> None:
        """穷举时禁用 GA 参数框，遗传时启用。"""
        is_ga = self.algorithm.currentText() == "遗传"
        for box in self._ga_param_boxes:
            box.setEnabled(is_ga)

    def _build_limits_card(self) -> Card:
        card = Card(
            "开仓和止损限制",
            "账户权益可改，只影响本次优化副本，不改磁盘配置；关掉「启用限制」后固定 1 手",
        )
        form = FormGrid()
        self.limits_on = QCheckBox("启用开仓限制")
        form.add("启用限制", self.limits_on)
        self.sizing = QComboBox()
        self.sizing.addItem("按风险比例", "risk_pct")
        self.sizing.addItem("固定手数", "fixed")
        self.sizing.setEnabled(False)
        form.add("仓位模式", self.sizing)
        self.capital = QDoubleSpinBox()
        self.capital.setRange(0.0, 1e9)
        # 旧版权益可填 41857.8 这类小数，不能用整数框四舍五入。
        self.capital.setDecimals(2)
        self.capital.setGroupSeparatorShown(True)
        self.capital.setValue(100000.0)
        form.add("账户权益(元)", self.capital, "可改成准备投入的资金；只影响本次优化副本")
        self.risk_pct = self._double_spin(form, "每笔风险%", 0.0, 100.0, 2, "跟配置页一致，2 表示权益的 2%")
        self.margin_usage = self._double_spin(form, "仓位上限%", 0.0, 100.0, 1, "跟配置页一致；权益×此比例内交保证金")
        # 实盘开关在风控管理页。这里只决定这一次优化算不算这两层，不写配置文件。
        self.vol_margin_budget = QCheckBox("两个以上品种时，波动大的少占保证金")
        form.add(
            "按波动分保证金",
            self.vol_margin_budget,
            "只影响这一次。单品种手数不变。不改实盘。",
        )
        self.volume_ro = self._int_spin(form, "固定手数", 1, 1000, "跟配置页一致")
        self.min_volume = self._int_spin(form, "最少手数", 1, 1000, "跟配置文件 risk.min_volume 一致")
        self.max_loss = self._double_spin(form, "日最大亏损(元)", 0.0, 1e9, 2, "当天亏到这里就停开；0=不限")
        self.interval = self._int_spin(form, "开盘最小间隔秒", 0, 86400, "跟配置页一致")
        self.max_orders = self._int_spin(form, "每天最多开仓", 1, 10000, "跟配置页一致，次数换日清零")
        card.body().addWidget(form)

        switch_form = FormGrid()
        self.flatten = QCheckBox("到点强平，仓不留过收盘")
        switch_form.add("收盘清仓", self.flatten)
        self.chain = QCheckBox("手数跟着账户剩余权益走")
        switch_form.add("真实账户口径", self.chain)
        self.fill_next_open = QCheckBox("信号那根收盘确认，下一根开盘价成交")
        switch_form.add("下一根开盘", self.fill_next_open)
        self.mirror = QCheckBox("过期K、追价过大的根放弃开仓")
        switch_form.add("实盘镜像闸门", self.mirror)
        # 与历史回测页同一开关。默认关，只影响本次优化副本，不改实盘报价。
        self.exchange_limits = QCheckBox("这根K线自己带了涨跌停价时，打穿不开仓")
        switch_form.add(
            "交易所涨跌停价",
            self.exchange_limits,
            "默认关，仍用一字板。打开后没有涨跌停价就仍用一字板。",
        )
        self.slippage = QDoubleSpinBox()
        self.slippage.setRange(0.0, 1000.0)
        self.slippage.setDecimals(1)
        self.slippage.setSingleStep(0.5)
        self.slippage.setSuffix(" 跳")
        switch_form.add("滑点", self.slippage, "0=不加滑点；每跳价格优先用品种表的「每跳价格」")
        card.body().addWidget(switch_form)
        card.body().addWidget(self._note("以上开关只写进本次优化副本，不改交易配置。"))
        return card

    def _build_start_card(self) -> Card:
        card = Card("开始优化", "训练段挑参数，检验段只验收，跑完不自动写配置")
        self.compare = QCheckBox("对照正在用的参数")
        card.body().addWidget(self.compare)
        card.body().addWidget(
            self._note(
                "关掉：第一次选旋钮，只出搜索成绩。打开：衰减后重跑，多和现在这套对照，跑完不自动写。"
                "两种都用同一套搜索。"
            )
        )
        self.run_btn = QPushButton("开始策略优化")
        self.run_btn.setObjectName("Primary")
        self.run_btn.setMinimumHeight(40)
        self.run_btn.clicked.connect(self.run)
        card.body().addWidget(self.run_btn)
        # 模型只在两轮之间当顾问。没跑完一轮之前不能点。
        self.guide_btn = QPushButton("让大模型建议下一轮搜哪里")
        self.guide_btn.setObjectName("Ghost")
        self.guide_btn.setEnabled(False)
        self.guide_btn.clicked.connect(self.ask_optimize_guide)
        card.body().addWidget(self.guide_btn)
        self.narrow_btn = QPushButton("按建议再搜一轮")
        self.narrow_btn.setObjectName("Ghost")
        self.narrow_btn.setEnabled(False)
        self.narrow_btn.clicked.connect(self.run_narrow_search)
        card.body().addWidget(self.narrow_btn)
        card.body().addWidget(
            self._note(
                "先照旧跑一轮。建议只根据训练段成绩，不看检验段和冻结的最后半年。"
                "你确认后，才用收窄的档位再跑穷举或遗传。写入仍走原来的检验。"
            )
        )
        self.status = QLabel("尚未开始")
        self.status.setObjectName("CardNote")
        self.status.setWordWrap(True)
        card.body().addWidget(self.status)
        return card

    def _build_write_card(self) -> Card:
        card = Card("写入配置", "写入只更新全局默认模板，已有策略腿保留各自参数")
        pick = QHBoxLayout()
        pick.addWidget(self._note("写入第几组"))
        self.write_index = QSpinBox()
        # 旧版是自由填写，这里只挡住 0 和负数。
        self.write_index.setRange(1, 100_000)
        self.write_index.setValue(1)
        self.write_index.setFixedWidth(70)
        pick.addWidget(self.write_index)
        pick_note = self._note("1=训练最优；其它组会先复核检验")
        pick.addWidget(pick_note, 1)
        card.body().addLayout(pick)
        self.save_preset = QCheckBox("同时留下整页配置存档")
        card.body().addWidget(self.save_preset)
        card.body().addWidget(
            self._note(
                "整页存档在「交易配置 → 配置存档」里，可一键换回策略、品种、模拟开关。"
                "对照全面更好时，按钮会写成「写入并切实盘」，并且一定会留这份存档。"
                "没更好仍可写入，会多问一次。常驻在跑时不能写。"
            )
        )
        self.write_btn = QPushButton("把所选参数写入配置")
        self.write_btn.setObjectName("Ghost")
        self.write_btn.setMinimumHeight(34)
        self.write_btn.clicked.connect(self._on_apply_opt_params)
        card.body().addWidget(self.write_btn)
        card.body().addWidget(
            self._note(
                "写入只更新全局默认模板：已有策略腿保留各自参数，新加的腿才继承这次结果。"
                "要改某条腿，请到「策略配置」页选中该腿再调参数。"
            )
        )
        return card

    def _build_history_card(self) -> Card:
        card = Card("参数版本历史（只还原这一套旋钮）", "和整页配置存档不是同一份")
        card.body().addWidget(
            self._note(
                "这里只改当前选中的这一套策略参数，不改正在用的策略名、品种、周期，也不改另外几套。"
                "写入、切实盘、回溯前都会自动加一条。出厂默认不能删，用来重置初始。"
            )
        )
        self.hist_combo = QComboBox()
        self.hist_combo.setMinimumWidth(280)
        self.hist_combo.currentTextChanged.connect(self._sync_hist_name_box)
        card.body().addWidget(self.hist_combo)

        name_row = QHBoxLayout()
        self.hist_name = QLineEdit("出厂默认")
        name_row.addWidget(self.hist_name, 1)
        self.hist_rename_btn = QPushButton("改名")
        self.hist_rename_btn.setObjectName("Ghost")
        self.hist_rename_btn.clicked.connect(self._on_rename_opt_history)
        name_row.addWidget(self.hist_rename_btn)
        self.hist_delete_btn = QPushButton("删除")
        self.hist_delete_btn.setObjectName("Ghost")
        self.hist_delete_btn.clicked.connect(self._on_delete_opt_history)
        name_row.addWidget(self.hist_delete_btn)
        card.body().addLayout(name_row)

        hist_btns = QHBoxLayout()
        self.hist_refresh_btn = QPushButton("刷新列表")
        self.hist_refresh_btn.setObjectName("Ghost")
        self.hist_refresh_btn.clicked.connect(lambda: self._refresh_opt_history())
        hist_btns.addWidget(self.hist_refresh_btn)
        self.hist_restore_btn = QPushButton("回溯到选中版本")
        self.hist_restore_btn.setObjectName("Danger")
        self.hist_restore_btn.clicked.connect(self._on_restore_opt_history)
        hist_btns.addWidget(self.hist_restore_btn)
        hist_btns.addStretch(1)
        card.body().addLayout(hist_btns)

        self.hist_reset_btn = QPushButton("重置当前策略为出厂默认")
        self.hist_reset_btn.setObjectName("Ghost")
        self.hist_reset_btn.clicked.connect(self._on_reset_factory_params)
        card.body().addWidget(self.hist_reset_btn)

        excel_row = QHBoxLayout()
        self.hist_export_btn = QPushButton("导出追加到Excel")
        self.hist_export_btn.setObjectName("Ghost")
        self.hist_export_btn.clicked.connect(self._on_export_params_excel)
        excel_row.addWidget(self.hist_export_btn, 1)
        self.hist_import_btn = QPushButton("从Excel导入")
        self.hist_import_btn.setObjectName("Ghost")
        self.hist_import_btn.clicked.connect(self._on_import_params_excel)
        excel_row.addWidget(self.hist_import_btn, 1)
        card.body().addLayout(excel_row)
        card.body().addWidget(
            self._note(
                "程序内只留最近30条。导出会同时写「优化参数」表（参数版本）和"
                "「优化结果」表（最近一次的完整成绩，第一列测试时间分清是哪一次），"
                "都在 data/Auto-Trading导出.xlsx。"
            )
        )
        return card

    @staticmethod
    def _double_spin(
        form: FormGrid, label: str, low: float, high: float, decimals: int, hint: str = ""
    ) -> QDoubleSpinBox:
        box = QDoubleSpinBox()
        box.setRange(low, high)
        box.setDecimals(decimals)
        box.setSingleStep(0.01)
        form.add(label, box, hint)
        return box

    @staticmethod
    def _int_spin(form: FormGrid, label: str, low: int, high: int, hint: str = "") -> QSpinBox:
        box = QSpinBox()
        box.setRange(low, high)
        form.add(label, box, hint)
        return box

    # ---------- 打开页面时填充 ----------
    def on_show(self) -> None:
        symbols = _symbols_from_cfg(self.context.cfg)
        current = self.symbol.currentText()
        self.symbol.clear()
        self.symbol.addItems(symbols)
        if current:
            self.symbol.setCurrentText(current)
        elif symbols:
            self.symbol.setCurrentIndex(0)
        if not self._loaded:
            self._load_from_cfg()
            self._loaded = True
        # 如果用户保存过页面配置，用它覆盖默认值；否则保持从配置文件抄一份。
        self._load_page_state(show_message=False)
        self._restore_guide_context()
        prefill = getattr(self.context, "research_prefill", None)
        if prefill:
            self.context.research_prefill = {}
            index = self.engine.findData(str(prefill.get("engine") or ""))
            if index >= 0:
                self.engine.setCurrentIndex(index)
            for key, widget in (("timeframe", self.timeframe), ("trail", self.trail)):
                text = str(prefill.get(key) or "")
                if text:
                    widget.setCurrentText(text)
            if prefill.get("night") is not None:
                self.include_night.setChecked(bool(prefill["night"]))
            symbol = str(prefill.get("symbol") or "")
            if symbol:
                if self.symbol.findText(symbol) < 0:
                    self.symbol.addItem(symbol)
                self.symbol.setCurrentText(symbol)
            for key, widget in (("start", self.start), ("end", self.end)):
                value = QDate.fromString(str(prefill.get(key) or ""), "yyyy-MM-dd")
                if value.isValid():
                    widget.setDate(value)
        self._refresh_opt_history()

    def _load_from_cfg(self) -> None:
        """第一次打开时把配置里的策略、周期与限制带进来，之后保持页面上的选择。

        交易配置已拆成「交易配置 + 策略腿」：引擎和周期按当前合约的腿读。
        """
        cfg = self.context.cfg
        strategy = cfg.get("strategy") or {}
        backtest = cfg.get("backtest") or {}
        risk = cfg.get("risk") or {}
        trade = cfg.get("trade") or {}
        from src.qt_ui.pages.backtest_page import _leg_scope

        scope = _leg_scope(cfg, self.symbol.currentText().strip())

        index = self.engine.findData(scope["engine"])
        if index >= 0:
            self.engine.setCurrentIndex(index)
        self._select_source(str((cfg.get("data") or {}).get("source") or ""))

        from src.data.periods import period_label

        self.timeframe.setCurrentText(period_label(scope["timeframe"]))
        self.trail.setCurrentText(period_label(scope["trail_timeframe"]))
        self.include_night.setChecked(bool(backtest.get("include_end_night", False)))
        self.flatten.setChecked(bool(strategy.get("flatten_at_close", True)))
        self.chain.setChecked(bool(backtest.get("chain_capital", False)))
        self.fill_next_open.setChecked(bool(backtest.get("fill_on_next_open", True)))
        # 研究页默认打开镜像闸门（配置没写时勾上）；挂机配置显式写 false 仍会关掉。
        self.mirror.setChecked(bool(backtest.get("mirror_live_gates", True)))
        self.exchange_limits.setChecked(exchange_limits_enabled(backtest))
        self.slippage.setValue(self._as_float(backtest.get("slippage_ticks"), 1.0))
        from src.risk.margin_budget import budget_enabled

        # 配置里没写这个键时就是关。优化页勾选不写回交易配置。
        self.vol_margin_budget.setChecked(budget_enabled(cfg))

        self.limits_on.setChecked(bool(risk.get("apply_limits", True)))
        self.capital.setValue(self._as_float(risk.get("capital"), 100000.0))
        index = self.sizing.findData(str(risk.get("sizing_mode") or "risk_pct"))
        self.sizing.setCurrentIndex(max(0, index))
        self.risk_pct.setValue(self._as_float(risk.get("risk_per_trade_pct"), 0.0))
        self.margin_usage.setValue(self._as_float(risk.get("margin_usage_pct"), 0.0))
        self.volume_ro.setValue(int(self._as_float(trade.get("volume"), 1)))
        self.min_volume.setValue(int(self._as_float(risk.get("min_volume"), 1)))
        from src.risk.limits_view import RiskLimitsView

        limits = RiskLimitsView.from_risk(risk)
        self.max_loss.setValue(self._as_float(limits.max_daily_loss, 0.0))
        self.interval.setValue(int(self._as_float(limits.min_order_interval_sec, 0)))
        self.max_orders.setValue(
            max(1, int(self._as_float(limits.max_orders_per_day, 1)))
        )

    def _select_source(self, code: str) -> None:
        from src.data.quote_check import normalize_source

        want = normalize_source(code)
        for index in range(self.source.count()):
            if normalize_source(self.source.itemText(index)) == want:
                self.source.setCurrentIndex(index)
                return
        self.source.setCurrentIndex(0)

    @staticmethod
    def _as_float(value: object, default: float) -> float:
        try:
            return float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return default

    # ---------- 组装本次优化 cfg ----------
    def _resolve_range(self) -> tuple[str, str]:
        preset = self.range.currentText()
        from src.utils.trading_day import futures_trading_day

        today = futures_trading_day()
        days = RECENT_DAYS.get(preset)
        if days:
            return (today - timedelta(days=days)).isoformat(), today.isoformat()
        return _date_text(self.start), _date_text(self.end)

    def _apply_switches(self, cfg: dict[str, Any]) -> None:
        """收盘清仓与成交模拟只写本次副本，不改交易配置。"""
        apply_run_switches(
            cfg,
            flatten_at_close=self.flatten.isChecked(),
            chain_capital=self.chain.isChecked(),
            fill_on_next_open=self.fill_next_open.isChecked(),
            mirror_live_gates=self.mirror.isChecked(),
            slippage_ticks=float(self.slippage.value()),
            use_exchange_limits=self.exchange_limits.isChecked(),
        )

    def _apply_limits(self, cfg: dict[str, Any], symbol: str) -> None:
        # 先写下手数开关。后面「关掉限制」会提前返回，不能把勾选漏掉。
        apply_sizing_switches(
            cfg,
            vol_margin_budget=self.vol_margin_budget.isChecked(),
        )
        risk = cfg.setdefault("risk", {})
        trade = cfg.setdefault("trade", {})
        risk["apply_limits"] = self.limits_on.isChecked()
        risk["capital"] = float(self.capital.value())
        risk.pop("margin_per_lot", None)
        risk.pop("max_position", None)
        if not risk["apply_limits"]:
            trade["volume"] = 1
            risk["sizing_mode"] = "fixed"
            return
        risk["sizing_mode"] = str(self.sizing.currentData() or "risk_pct")
        risk["risk_per_trade_pct"] = float(self.risk_pct.value())
        risk["margin_usage_pct"] = float(self.margin_usage.value())
        trade["volume"] = int(self.volume_ro.value())
        risk["min_volume"] = int(self.min_volume.value())
        from src.risk.limits_view import RiskLimitsView

        RiskLimitsView.from_values(
            max_daily_loss=float(self.max_loss.value()),
            min_order_interval_sec=int(self.interval.value()),
            max_orders_per_day=int(self.max_orders.value()),
        ).apply_to_risk(risk)
        logger.info(
            "开仓限制已写入本次优化 | 测试权益={:g} 风险%={} 模式={} 品种={}",
            risk["capital"],
            risk["risk_per_trade_pct"],
            risk["sizing_mode"],
            symbol or "?",
        )

    # ---------- 主流程 ----------
    @wrap_slot
    def run(self) -> None:
        if self._running:
            return
        if self.context.running:
            self.status.setText("常驻扫描正在运行，请先停止再优化。")
            return
        # 普通「开始」走完整参数表。只有「按建议再搜一轮」才带上收窄后的网格。
        use_narrow = bool(self._use_narrow)
        self._use_narrow = False
        if use_narrow and not self._guide_next_grid:
            self.status.setText("还没有可执行的建议。请先让大模型建议下一轮搜哪里。")
            return
        if not use_narrow:
            self._guide_next_grid = None
            self._guide_next_skip = []
            self.narrow_btn.setEnabled(False)
        evolve_only = self.compare.isChecked()
        self._last_evolve_better = False
        self._last_evolve_reason = ""
        self._last_opt_compared = False
        self._sync_write_button()

        symbol = self.symbol.currentText().strip()
        if not symbol:
            self.status.setText("请先填写要优化的合约。")
            return

        engine = str(self.engine.currentData() or "")
        cfg = self.context.clone_cfg()
        self._apply_limits(cfg, symbol)
        strategy = cfg.setdefault("strategy", {})
        strategy["engine"] = engine
        from src.data.quote_check import normalize_source

        cfg.setdefault("data", {})["source"] = normalize_source(self.source.currentText())
        strategy["timeframe"] = read_period(self.timeframe)
        strategy["trail_timeframe"] = read_period(self.trail)
        strategy["symbols"] = [symbol]
        self._apply_switches(cfg)

        start, end = self._resolve_range()
        if self.include_night.isChecked():
            adjusted = extend_end_for_night(end, cfg)
            if adjusted != end:
                self.context.emit_log(f"含结束日当晚夜盘：{end} → 实际按 {adjusted} 取K线")
                end = adjusted

        max_trials = max(5, int(self.trials.value()))
        holdout_pct = float(self.holdout.value())
        walk_steps = max(1, int(self.walk_steps.value()))
        freeze_days = min(730, max(30, int(self.freeze_days.value())))
        bt_run = cfg.setdefault("backtest", {})
        bt_run["freeze_final_oos"] = self.freeze.isChecked()
        bt_run["freeze_final_days"] = freeze_days
        depth = self.depth.currentText().strip() or "标准"
        mode = self.mode.currentText().strip() or "一次切断"
        cross_symbols = list(_symbols_from_cfg(cfg))

        from src.backtest.optimizer import describe_run_switches

        switch_text = describe_run_switches(engine, flatten_at_close=self.flatten.isChecked())
        from src.backtest.engine import FillModel

        fill_text = FillModel.from_cfg(cfg, symbol).describe()

        from src.risk.limits_view import RiskLimitsView

        risk_now = cfg.get("risk") or {}
        trade_now = cfg.get("trade") or {}
        limits_now = RiskLimitsView.from_risk(risk_now)
        limit_snap = {
            "apply_limits": bool(risk_now.get("apply_limits", True)),
            "sizing_mode": risk_now.get("sizing_mode"),
            "capital": risk_now.get("capital"),
            "risk_per_trade_pct": risk_now.get("risk_per_trade_pct"),
            "fixed_volume": trade_now.get("volume"),
            "min_volume": risk_now.get("min_volume"),
            "max_daily_loss": limits_now.max_daily_loss,
            "min_order_interval_sec": limits_now.min_order_interval_sec,
            "max_orders_per_day": limits_now.max_orders_per_day,
            "skipped_opens": {},
        }

        job_name = "模拟重跑优化（只出报告）" if evolve_only else "开始策略优化"
        self.context.emit_log(
            f"{job_name}… engine={engine} depth={depth} mode={mode} "
            f"检验比例={holdout_pct:.0f}% "
            f"冻结={'开'+str(freeze_days)+'天' if self.freeze.isChecked() else '关'} "
            f"symbol={symbol} 行情={self.source.currentText()} "
            f"限制={'开' if limit_snap['apply_limits'] else '关'} "
            f"trials<={max_trials} 区间={start or '起'}~{end or '止'}"
        )

        self._running = True
        self.run_btn.setEnabled(False)
        self.guide_btn.setEnabled(False)
        self.narrow_btn.setEnabled(False)
        self.status.setText("优化进行中…")
        self._opt_started_at = time.monotonic()
        self._opt_progress_at = 0.0
        self._show_progress(0, 1, "准备行情", force=True)

        try:
            from src.backtest.optimizer import describe_grid, grid_for_engine

            # 第二轮用确认过的收窄网格。第一轮仍按搜索深度读参数表。
            if use_narrow and self._guide_next_grid:
                search_grid = {key: list(vals) for key, vals in self._guide_next_grid.items()}
                search_skip = [dict(rule) for rule in self._guide_next_skip]
            else:
                search_grid = grid_for_engine(engine, depth, cfg)
                search_skip = []
            preview = describe_grid(search_grid)
        except Exception as exc:  # noqa: BLE001
            if use_narrow:
                self._running = False
                self.run_btn.setEnabled(True)
                self._sync_guide_buttons()
                self.status.setText(f"第二轮的参数范围读不出来：{exc}")
                return
            search_grid = None
            search_skip = []
            preview = ""
        algorithm_name = self.algorithm.currentText().strip() or "穷举"
        timeframe_text = read_period(self.timeframe)
        mode_hint = (
            f"滚动前进 {walk_steps} 段"
            if mode == "滚动前进"
            else f"一次切断，检验比例约 {holdout_pct:.0f}%"
        )
        evolve_hint = "这轮只出报告，不会改正在用的参数。\n" if evolve_only else ""
        self.output.setPlainText(
            f"策略优化进行中（{mode_hint}，depth={depth}，最多{max_trials}组）…\n"
            f"{evolve_hint}"
            f"请不要关闭窗口。\n\n本次搜索旋钮：\n{preview}\n"
        )

        def _progress(done: int, total: int, phase: str) -> None:
            self.context.post_to_main(lambda d=done, t=total, p=phase: self._show_progress(d, t, p))

        def _work() -> None:
            try:
                from src.backtest.metrics import format_risk_metrics_lines
                from src.backtest.optimizer import (
                    describe_params,
                    format_perf_block,
                    optimize_strategy,
                    save_optimization_report,
                )
                from src.backtest.robustness import analyze_experiment, format_robustness_lines

                algorithm = algorithm_name
                ga_pop_size = int(self.ga_pop.value())
                ga_ngen = int(self.ga_ngen.value())

                # —— 主力换月开关 ——
                cfg.setdefault("backtest", {})["rollover_main"] = bool(self.rollover.isChecked())

                result = optimize_strategy(
                    cfg,
                    symbol=symbol,
                    grid=search_grid,
                    max_trials=max_trials,
                    start_date=start,
                    end_date=end,
                    engine=engine,
                    depth=depth,
                    holdout_pct=holdout_pct,
                    mode=mode,
                    walk_steps=walk_steps,
                    cross_symbols=cross_symbols,
                    progress=_progress,
                    algorithm=algorithm,
                    ga_pop_size=ga_pop_size,
                    ga_ngen=ga_ngen,
                    skip_rules=search_skip,
                )
                path = self.context.root_dir / "data" / "optimize_last.json"
                save_optimization_report(result, path)
                # 只留下训练段材料，给下一轮建议用。检验段和冻结半年不写进这份文件。
                from src.backtest.optimize_guide import save_guide_context

                save_guide_context(
                    self.context.root_dir,
                    {
                        "engine": result.engine,
                        "symbol": result.symbol,
                        "depth": result.depth,
                        "mode": result.mode,
                        "algorithm": algorithm,
                        "timeframe": timeframe_text,
                        "grid": search_grid or {},
                        "best_params": dict(result.best_params or {}),
                        "trials": list(result.trials or []),
                    },
                )
                from src.research.kernel import record_run

                record_run(result.run, root=cfg.get("_project_root"))

                evolve_block: list[str] = []
                evolve_can_apply = False
                evolve_reason = ""
                if evolve_only:
                    from src.backtest.optimizer import (
                        check_params_on_holdout,
                        current_params_from_config,
                        judge_better_than_current,
                        save_evolve_report,
                    )

                    old_params = current_params_from_config(
                        cfg, engine, list((result.best_params or {}).keys())
                    )
                    self.context.post_to_main(
                        lambda: self._show_progress(1, 1, "对照现在的参数", force=True)
                    )
                    old_checked = check_params_on_holdout(
                        cfg,
                        params=old_params,
                        symbol=symbol,
                        engine=engine,
                        depth=depth,
                        holdout_pct=holdout_pct,
                        start_date=start,
                        end_date=end,
                        cross_symbols=cross_symbols,
                    )
                    verdict = judge_better_than_current(
                        result.holdout_performance or {},
                        old_checked.get("holdout_performance") or {},
                        accepted=bool(result.accepted),
                        new_params=dict(result.best_params or {}),
                        old_params=old_params,
                    )
                    evolve_can_apply = bool(verdict.get("can_apply_live"))
                    evolve_reason = str(verdict.get("reason") or "")
                    report_path = self.context.root_dir / "data" / "evolve_last.json"
                    save_evolve_report(
                        {
                            "symbol": result.symbol,
                            "engine": result.engine,
                            "new_params": dict(result.best_params or {}),
                            "old_params": old_params,
                            "new_accepted": bool(result.accepted),
                            "new_accept_reason": str(result.accept_reason or ""),
                            "new_holdout": dict(result.holdout_performance or {}),
                            "old_holdout": dict(old_checked.get("holdout_performance") or {}),
                            "old_accepted": bool(old_checked.get("accepted")),
                            "verdict": verdict,
                            "optimize_report": str(path),
                        },
                        report_path,
                    )
                    evolve_block = [
                        "",
                        "—— 和现在这套对照（模拟重跑，没有改实盘）——",
                        f"现在的参数  {describe_params(old_params)}",
                        f"现在检验净盈亏  {float((old_checked.get('holdout_performance') or {}).get('net_pnl') or 0):.0f}"
                        f"  回撤 {float((old_checked.get('holdout_performance') or {}).get('max_drawdown') or 0):.0f}"
                        f"  盈利因子 {float((old_checked.get('holdout_performance') or {}).get('profit_factor') or 0):.2f}",
                        f"新的检验净盈亏  {float((result.holdout_performance or {}).get('net_pnl') or 0):.0f}"
                        f"  回撤 {float((result.holdout_performance or {}).get('max_drawdown') or 0):.0f}"
                        f"  盈利因子 {float((result.holdout_performance or {}).get('profit_factor') or 0):.2f}",
                        *(str(x) for x in (verdict.get("checks") or [])),
                        str(verdict.get("reason") or ""),
                        f"对照报告  {report_path}",
                    ]
                    if evolve_can_apply:
                        evolve_block.append(
                            "左侧写入按钮会改成「写入并切实盘（先存档）」。切之前会留下整页配置存档和参数版本。"
                        )
                    else:
                        evolve_block.append(
                            "默认不建议切实盘。仍可点「把所选参数写入配置」，程序会再问一次。"
                        )

                train = result.train_performance or result.best_performance or {}
                hold = result.holdout_performance or {}
                top = result.trials[:8]
                mode_line = f"检验方式  {result.mode}，检验比例 {result.holdout_pct:.0f}%"
                if result.mode == "滚动前进":
                    mode_line += f"，实际 {result.walk_steps} 段"
                roll = getattr(result, "rollover", None) or {}
                if roll.get("enabled"):
                    segs = list(roll.get("segments") or [])
                    mode_line += f"，主力换月 开（{len(segs)} 段，换月平旧仓并映射到新主力）"
                else:
                    mode_line += "，主力换月 关（单合约）"

                from src.backtest.evaluation import format_evaluation_lines
                from src.backtest.frozen_oos import format_freeze_lines
                from src.backtest.monte_carlo import (
                    format_execution_monte_carlo_lines,
                    format_monte_carlo_lines,
                )
                from src.backtest.report_text import format_limit_lines

                lines = [
                    f"策略优化完成  {result.symbol}",
                    f"策略      {result.engine}（搜索深度 {result.depth}）",
                    mode_line,
                    switch_text,
                    fill_text,
                    format_limit_lines(getattr(result, "best_limits", None) or limit_snap),
                    f"K线根数   一共{result.bars}根",
                    f"训练段    {result.train_bars}根，到 {result.train_end or '切断处'}，用来挑参数",
                    f"检验段    {result.holdout_bars}根，从 {result.holdout_start or '切断处'} 起，不参与挑参数",
                    f"挑出的参数  {describe_params(result.best_params)}",
                    "",
                    *format_perf_block(
                        "训练成绩",
                        train,
                        bars=result.train_bars,
                        span=f"到 {result.train_end or '切断处'}",
                        data_from=str(result.start_date or ""),
                        data_to=str(result.train_end or result.end_date or ""),
                    ),
                    "",
                    *format_perf_block(
                        "检验成绩",
                        hold,
                        bars=result.holdout_bars,
                        span=f"从 {result.holdout_start or '切断处'} 起",
                        data_from=str(result.holdout_start or result.start_date or ""),
                        data_to=str(result.end_date or ""),
                    ),
                    *format_risk_metrics_lines(train),
                ]
                lines.append("")
                lines.append("—— 稳健性（公开渠道常用）——")
                lines.append(
                    f"检验效率  {float(getattr(result, 'walk_efficiency', 0) or 0):.2f}"
                    "（检验净盈亏÷训练净盈亏；大约 0.50 以上较稳，低于 0.30 很虚）"
                )
                if result.mode == "滚动前进":
                    lines.append(
                        f"检验段赚钱比例  {float(getattr(result, 'oos_win_rate', 0) or 0):.0%}"
                        "（赚钱的滚动段÷有成绩的段；不到一半不能写入）"
                    )
                    stab = str(getattr(result, "param_stability", "") or "")
                    if stab:
                        lines.append(f"参数稳定  {stab}")
                robust_summary = analyze_experiment(
                    {
                        "trials": list(result.trials or []),
                        "trades": [{"pnl": float(x)} for x in (result.best_pnls or [])],
                    }
                )
                lines.extend(format_robustness_lines(robust_summary))
                if result.walk_folds:
                    lines.append("")
                    lines.append("—— 滚动每一段 ——")
                    for fold in result.walk_folds:
                        tp = fold.get("train_performance") or {}
                        hp = fold.get("holdout_performance") or {}
                        lines.append(
                            f"第{fold.get('fold')}段 训练到{fold.get('train_end')} "
                            f"净盈亏{float(tp.get('net_pnl') or 0):.0f}；"
                            f"检验{fold.get('holdout_start')}~{fold.get('holdout_end')} "
                            f"净盈亏{float(hp.get('net_pnl') or 0):.0f} "
                            f"{'过关' if fold.get('accepted') else '未过'}"
                        )
                if result.cross_symbol_rows:
                    lines.append("")
                    lines.append("—— 多品种验收（参数原样，不再重搜）——")
                    for row in result.cross_symbol_rows:
                        if row.get("error"):
                            lines.append(f"{row.get('symbol')}  失败：{row.get('error')}")
                            continue
                        cover = float(row.get("net_pnl") or 0) - float(row.get("max_drawdown") or 0)
                        lines.append(
                            f"{row.get('symbol')}  成交{int(row.get('trades') or 0)}笔 "
                            f"胜率{float(row.get('win_rate') or 0):.0%} "
                            f"净盈亏{float(row.get('net_pnl') or 0):.0f} "
                            f"盈利因子{float(row.get('profit_factor') or 0):.2f} "
                            f"最大回撤{float(row.get('max_drawdown') or 0):.0f} "
                            f"覆盖{cover:.0f}"
                        )

                mc_box = getattr(result, "monte_carlo", None) or {}
                lines.extend(
                    [
                        "",
                        *format_freeze_lines(getattr(result, "freeze", None)),
                        "",
                        *format_monte_carlo_lines(mc_box),
                        *format_execution_monte_carlo_lines(
                            mc_box.get("execution") if isinstance(mc_box, dict) else None
                        ),
                        *(
                            format_evaluation_lines(result.evaluation, title="策略评估")
                            if result.evaluation
                            else []
                        ),
                        "",
                        str(result.accept_reason or ""),
                        f"报告      {path}",
                        "",
                        "—— 本次搜索的旋钮与取值范围 ——",
                        result.grid_describe or "",
                        "",
                        "—— 训练段得分靠前的几组 ——",
                    ]
                )
                for i, row in enumerate(top, 1):
                    pr = row.get("performance") or {}
                    cover = float(pr.get("net_pnl") or 0) - float(pr.get("max_drawdown") or 0)
                    lines.append(
                        f"#{i} score={float(row.get('score', 0)):.3f} "
                        f"trades={pr.get('trades', 0)} "
                        f"wr={float(pr.get('win_rate', 0)):.0%} "
                        f"net={float(pr.get('net_pnl', 0)):.0f} "
                        f"cover={cover:.0f} | {describe_params(row.get('params'))}"
                    )
                lines.append("")
                if evolve_only:
                    lines.extend(evolve_block)
                elif result.accepted:
                    lines.append(
                        "可以在左侧「写入第几组」填 #编号（默认 1=训练最优），再点「把所选参数写入配置」。"
                        "选其它组时会先按检验段重新复核，复核没过就不写。"
                    )
                    lines.append(
                        "策略、品种、周期和开仓限制要另外点历史回测页「把本页参数写入配置页」，这次不会自动写进去。"
                    )
                else:
                    lines.append(
                        "第 1 组没有通过检验，不能直接写；可以换「写入第几组」选其它组，"
                        "程序会按检验段重新复核，过了才允许写入。"
                    )

                verdict = "可以写入" if result.accepted else "不能写入"
                if evolve_only:
                    verdict = "可以切实盘" if evolve_can_apply else "不切实盘"
                self.context.post_to_main(
                    lambda: self.context.emit_log(
                        f"{'模拟重跑' if evolve_only else '策略优化'}完成 {result.symbol} | "
                        f"训练得分={result.best_score:.3f} | {verdict} | "
                        f"{describe_params(result.best_params)}"
                    )
                )
                payload = {
                    "text": "\n".join(lines),
                    "accepted": bool(result.accepted),
                    "reason": str(result.accept_reason or ""),
                    "params": dict(result.best_params or {}),
                    "engine": engine,
                    "trials": list(result.trials or []),
                    "ctx": {
                        "symbol": result.symbol,
                        "engine": result.engine,
                        "depth": result.depth,
                        "holdout_pct": result.holdout_pct,
                        "start_date": str(result.start_date or ""),
                        "end_date": str(result.end_date or ""),
                        "cross_symbols": list(cross_symbols or []),
                    },
                    "compared": bool(evolve_only),
                    "can_live": bool(evolve_can_apply),
                    "evolve_reason": evolve_reason,
                }
                self.context.bridge.task_done.emit("optimize", payload)
            except Exception as exc:  # noqa: BLE001
                logger.exception("策略优化失败")
                self.context.bridge.task_done.emit("optimize_error", str(exc))

        threading.Thread(target=_work, name="QtOptimize", daemon=True).start()

    def _on_task_done(self, name: str, payload: object) -> None:
        if name == "optimize":
            data = payload if isinstance(payload, dict) else {"text": str(payload)}
            self._last_opt_params = dict(data.get("params") or {})
            self._last_opt_engine = str(data.get("engine") or "")
            self._last_opt_accepted = bool(data.get("accepted"))
            self._last_opt_reason = str(data.get("reason") or "")
            self._last_opt_trials = list(data.get("trials") or [])
            self._last_opt_ctx = dict(data.get("ctx") or {})
            self._last_opt_compared = bool(data.get("compared"))
            self._last_evolve_better = bool(data.get("can_live"))
            self._last_evolve_reason = str(data.get("evolve_reason") or "")
            self.output.setPlainText(str(data.get("text") or ""))
            self.status.setText("优化完成")
            self._finish_progress(ok=True)
            self._sync_write_button()
            self._restore_guide_context()
            self.guide_output.clear()
            self._guide_advice = ""
        elif name == "optimize_guide":
            data = payload if isinstance(payload, dict) else {"text": str(payload)}
            self._guide_advice = str(data.get("text") or "")
            self.guide_output.setPlainText(self._guide_advice)
            next_grid = data.get("grid")
            self._guide_next_grid = dict(next_grid) if isinstance(next_grid, dict) else None
            self._guide_next_skip = [dict(rule) for rule in (data.get("skip") or []) if isinstance(rule, dict)]
            self.status.setText(str(data.get("status") or "建议已出来。确认后才会再搜一轮。"))
            self._running = False
            self.run_btn.setEnabled(True)
            self._sync_guide_buttons()
            return
        elif name == "optimize_guide_error":
            self.guide_output.setPlainText(f"这次没有拿到建议：\n{payload}\n上一轮优化结果还在。")
            self.status.setText("建议没有完成，上一轮结果还在")
            self._running = False
            self.run_btn.setEnabled(True)
            self._sync_guide_buttons()
            return
        elif name == "optimize_error":
            self.output.setPlainText(f"优化失败：\n{payload}")
            self.status.setText("优化失败")
            self._finish_progress(ok=False)
        else:
            return
        self._running = False
        self.run_btn.setEnabled(True)
        self._sync_guide_buttons()

    def _sync_guide_buttons(self) -> None:
        """有训练段成绩才能请建议；建议读出范围后才能再搜一轮。"""
        ready = bool(self._guide_context.get("trials")) and bool(self._guide_context.get("grid"))
        self.guide_btn.setEnabled(ready and not self._running)
        self.narrow_btn.setEnabled(bool(self._guide_next_grid) and not self._running)

    def _restore_guide_context(self) -> None:
        """打开页面或一轮跑完后，读回只含训练段的材料。"""
        from src.backtest.optimize_guide import load_guide_context

        self._guide_context = load_guide_context(self.context.root_dir)
        self._sync_guide_buttons()

    @wrap_slot
    def ask_optimize_guide(self) -> None:
        """一轮跑完后，由人点一下才问模型。失败时上一轮结果不动。"""
        from src.review.llm_comment import current_provider_label, has_saved_key

        if self._running:
            return
        if not self._guide_context.get("trials"):
            warn(self, "还没有优化结果", "请先点「开始策略优化」，完成后再请模型建议。")
            return
        if not has_saved_key(self.context.cfg):
            label = current_provider_label(self.context.cfg)
            warn(self, "还没有密钥", f"请先到复盘页粘贴 {label} 的密钥并点「保存接入设置」。")
            return
        self._running = True
        self.run_btn.setEnabled(False)
        self.guide_btn.setEnabled(False)
        self.narrow_btn.setEnabled(False)
        self.status.setText("正在请大模型根据训练段成绩提建议…")
        cfg = self.context.clone_cfg()
        context = dict(self._guide_context)

        def _work() -> None:
            try:
                from src.backtest.optimize_guide import ask_optimize_guide, narrow_grid, parse_advice

                text = ask_optimize_guide(context, cfg=cfg)
                grid = context.get("grid") if isinstance(context.get("grid"), dict) else {}
                payload: dict[str, Any] = {
                    "text": text,
                    "status": "建议已出来。看过之后，再点「按建议再搜一轮」。",
                }
                try:
                    # 读得出范围，确认按钮才能用。读不出时建议原文仍留给人看。
                    plan = parse_advice(text, grid)
                    payload["grid"] = narrow_grid(grid, plan, context.get("best_params") or {})
                    payload["skip"] = list(plan.skip_rules)
                except Exception as parse_exc:  # noqa: BLE001
                    payload["status"] = f"建议已写出，但还不能直接再搜：{parse_exc}"
                self.context.bridge.task_done.emit("optimize_guide", payload)
            except Exception as exc:  # noqa: BLE001 - 建议失败不能盖掉上一轮优化结果
                self.context.bridge.task_done.emit("optimize_guide_error", str(exc))

        threading.Thread(target=_work, name="QtOptimizeGuide", daemon=True).start()

    @wrap_slot
    def run_narrow_search(self) -> None:
        """人确认后，才用收窄后的档位再跑原来的穷举或遗传。"""
        from src.backtest.optimize_guide import describe_plan, narrow_grid, parse_advice

        if self._running:
            return
        advice = self._guide_advice or self.guide_output.toPlainText()
        grid = self._guide_context.get("grid") if isinstance(self._guide_context.get("grid"), dict) else {}
        try:
            plan = parse_advice(advice, grid)
            narrowed = narrow_grid(grid, plan, self._guide_context.get("best_params") or {})
        except Exception as exc:  # noqa: BLE001
            warn(self, "建议还不能执行", str(exc))
            return
        if not confirm(self, "按建议再搜一轮", describe_plan(narrowed, plan), ok_text="开始第二轮"):
            return
        self._guide_next_grid = narrowed
        self._guide_next_skip = list(plan.skip_rules)
        self._use_narrow = True
        self.run()

    # ---------- 进度 ----------
    def _show_progress(self, done: int, total: int, phase: str = "", *, force: bool = False) -> None:
        total = max(1, int(total))
        done = max(0, min(int(done), total))
        now = time.monotonic()
        if not force and now - self._opt_progress_at < 0.4:
            return
        self._opt_progress_at = now
        started = self._opt_started_at or now
        elapsed = max(0.0, now - started)
        self.progress.setValue(int(done / total * 1000))
        if done <= 0:
            self.progress_label.setText(f"{phase}… 已用 {_duration_text(elapsed)}")
            return
        percent = done / total * 100.0
        eta = ""
        if done < total:
            eta = f"，预计还要 {_duration_text(elapsed / done * (total - done))}"
        self.progress_label.setText(
            f"{phase} {done}/{total}（{percent:.0f}%），已用 {_duration_text(elapsed)}{eta}"
        )

    def _finish_progress(self, *, ok: bool) -> None:
        elapsed = time.monotonic() - (self._opt_started_at or time.monotonic())
        self.progress.setValue(1000 if ok else 0)
        self.progress_label.setText(
            f"完成，用时 {_duration_text(elapsed)}" if ok else f"失败，用时 {_duration_text(elapsed)}"
        )
        self._opt_started_at = None
        self._opt_progress_at = 0.0

    def _sync_write_button(self) -> None:
        """对照全面更好时，写入按钮改成切实盘；否则仍是原来的写入。"""
        if self._last_evolve_better:
            self.save_preset.setChecked(True)
            self.write_btn.setText("写入并切实盘（先存档）")
            name = "Primary"
        else:
            self.write_btn.setText("把所选参数写入配置")
            name = "Ghost"
        if self.write_btn.objectName() != name:
            self.write_btn.setObjectName(name)
            self.write_btn.style().unpolish(self.write_btn)
            self.write_btn.style().polish(self.write_btn)

    # ---------- 写入配置 ----------
    @wrap_slot
    def _on_apply_opt_params(self) -> None:
        """按「写入第几组」写入：第 1 组直接写；其它组先重新复核检验，过了再写。"""
        if self.context.running:
            warn(
                self,
                "请先停止",
                "常驻正在跑，不会自己换成新参数。\n请先点「停止常驻」，再写入，然后重新启动。",
            )
            return
        if not self._last_opt_params:
            warn(self, "还没有策略优化结果", "请先在本页点「开始策略优化」，完成后再写入。")
            return
        idx = int(self.write_index.value())
        trials = list(self._last_opt_trials)
        live_switch = self._last_evolve_better
        save_page_preset = self.save_preset.isChecked() or live_switch
        if not trials or idx == 1:
            self._write_optimized_params(
                None, group_index=1, live_switch=live_switch, save_page_preset=save_page_preset
            )
            return
        if idx < 1 or idx > len(trials):
            warn(self, "组号超出范围", f"这次优化共 {len(trials)} 组，只能填 1～{len(trials)}。")
            return
        trial = trials[idx - 1]
        params = dict(trial.get("params") or {})
        if not params:
            warn(self, "这组没有参数", "换个组号再试。")
            return
        self._recheck_and_write_optimized(idx, params, trial)

    def _recheck_and_write_optimized(
        self, idx: int, params: dict[str, Any], trial: dict[str, Any]
    ) -> None:
        """非最优组：后台按检验段重新验收 + 多品种，通过了才让写入。"""
        ctx = dict(self._last_opt_ctx or {})
        if not ctx.get("symbol"):
            warn(self, "缺少复核信息", "请重新跑一次策略优化，再选组写入。")
            return
        self.context.emit_log(f"复核第 {idx} 组参数（检验段 + 多品种）…")
        self._opt_started_at = time.monotonic()
        self._opt_progress_at = 0.0
        self._show_progress(0, 1, f"复核第 {idx} 组", force=True)
        cfg = self.context.clone_cfg()
        bt_run = cfg.setdefault("backtest", {})
        bt_run["freeze_final_oos"] = self.freeze.isChecked()
        bt_run["freeze_final_days"] = min(730, max(30, int(self.freeze_days.value())))
        save_page_preset = self.save_preset.isChecked() or self._last_evolve_better

        def _progress(done: int, total: int, phase: str) -> None:
            self.context.post_to_main(lambda d=done, t=total, p=phase: self._show_progress(d, t, p))

        def _run() -> None:
            try:
                from src.backtest.optimizer import check_params_on_holdout

                checked = check_params_on_holdout(
                    cfg,
                    params=params,
                    symbol=str(ctx.get("symbol") or ""),
                    engine=str(ctx.get("engine") or ""),
                    depth=str(ctx.get("depth") or "标准"),
                    holdout_pct=ctx.get("holdout_pct"),
                    start_date=str(ctx.get("start_date") or "") or None,
                    end_date=str(ctx.get("end_date") or "") or None,
                    cross_symbols=list(ctx.get("cross_symbols") or []),
                    progress=_progress,
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("复核第 {} 组失败", idx)
                self.context.post_to_main(lambda: self._finish_progress(ok=False))
                self.context.post_to_main(
                    lambda m=str(exc): error(self, "复核失败", m)
                )
                return
            accepted = bool(checked.get("accepted"))
            self.context.post_to_main(lambda: self._finish_progress(ok=accepted))
            if not accepted:
                reason = str(checked.get("reason") or "检验段没过")
                self.context.post_to_main(
                    lambda r=reason: (
                        self.context.emit_log(f"第 {idx} 组复核没过: {r}"),
                        warn(
                            self,
                            f"第 {idx} 组不能写入",
                            r + "\n\n可以换一组，或到历史回测页手动验证。配置没有改。",
                        ),
                    )
                )
                return
            self.context.post_to_main(
                lambda: self.context.emit_log(f"第 {idx} 组复核通过，准备写入。")
            )
            self.context.post_to_main(
                lambda: self._write_optimized_params(
                    params,
                    group_index=idx,
                    score=trial.get("score"),
                    performance=trial.get("performance") or {},
                    confirm_extra=checked,
                    live_switch=self._last_evolve_better,
                    save_page_preset=save_page_preset,
                )
            )

        threading.Thread(target=_run, name="QtOptRecheck", daemon=True).start()

    def _write_optimized_params(
        self,
        params: dict[str, Any] | None = None,
        *,
        group_index: int = 1,
        score: float | None = None,
        performance: dict[str, Any] | None = None,
        confirm_extra: dict[str, Any] | None = None,
        live_switch: bool = False,
        save_page_preset: bool = False,
    ) -> None:
        """把选中的参数写入磁盘配置，并先备份当前版本便于回溯。"""
        use = dict(params or self._last_opt_params or {})
        if not use:
            warn(self, "还没有策略优化结果", "请先在本页点「开始策略优化」，完成后再写入。")
            return
        if params is None and not self._last_opt_accepted:
            reason = self._last_opt_reason or "后一段验收没过。"
            warn(self, "这次不能写入", reason + "\n\n配置里的参数没有改。")
            return
        save_page_preset = bool(save_page_preset) or live_switch or self.save_preset.isChecked()
        if self._last_opt_compared and not live_switch:
            extra = self._last_evolve_reason or "对照没有全面优于现在这套。"
            if not confirm(
                self,
                "对照没有更好",
                extra + "\n\n仍可以按原来的方式写入，但建议先不要切实盘。\n确定继续写入？",
                ok_text="继续写入",
                cancel_text="先不写",
            ):
                return

        from src.backtest.optimizer import describe_params, describe_run_switches
        from src.backtest.param_history import strategy_display_name

        engine = self._last_opt_engine or str(self.engine.currentData() or "")
        name = strategy_display_name(engine)
        switch_text = describe_run_switches(engine, flatten_at_close=self.flatten.isChecked())
        picked = str(self.engine.currentData() or "")
        mismatch = ""
        if picked and picked != engine:
            mismatch = (
                f"下拉框现在选的是{strategy_display_name(picked)}，"
                f"这次写入的是刚才策略优化的{name}。\n\n"
            )
        period_note = (
            "若参数里带有信号周期或 ETH 分钟数，这两项会一并写入；正在用的策略名和启用合约仍不改。\n"
            if engine in ("daily_body",)
            else "正在用的策略、品种、周期不会改。另外几套的参数也不会改。\n"
        )
        group_note = "" if group_index == 1 else f"这次写入的是第 {group_index} 组（不是训练最优那组）。\n"
        recheck_text = ""
        if confirm_extra:
            train = confirm_extra.get("train_performance") or {}
            hold = confirm_extra.get("holdout_performance") or {}
            recheck_text = (
                f"复核成绩  训练净赚 {float(train.get('net_pnl') or 0):.0f}，"
                f"检验净赚 {float(hold.get('net_pnl') or 0):.0f}"
                f"（{int(hold.get('trades') or 0)} 笔）\n"
                f"复核结论  {confirm_extra.get('reason') or '通过'}\n\n"
            )
        title = "写入并切实盘" if live_switch else "写入配置"
        archive_line = (
            "切之前会留下整页配置存档（交易配置 → 配置存档，可一键应用），并备份这一套策略的参数版本。\n"
            if save_page_preset
            else "写入前会备份这一套策略的参数版本（下面「参数版本历史」）。这次不留整页配置存档。\n"
        )
        head = (
            f"把对照后挑出的{name}写入正在用的配置。\n"
            "默认本来不切；这次是因为对照全面更好，并且你点了确认。\n"
            if live_switch
            else f"写入刚才策略优化得到的{name}。\n"
        ) + archive_line
        if not confirm(
            self,
            title,
            f"{head}"
            f"{group_note}"
            f"{period_note}"
            "写入前会自动备份。\n\n"
            f"{mismatch}"
            f"{recheck_text}"
            f"这次打分用的开关会一起留下：\n{switch_text}\n\n"
            "开仓限制（权益、手数、保证金）这次不写。"
            "若历史回测页和配置页的数字不同，写入后历史回测页会变回配置页的数字。"
            "要留下历史回测页的策略、品种、周期和开仓限制，请先点「把本页参数写入配置页」。\n\n"
            f"即将写入的参数：\n{describe_params(use)}\n\n确定？"
            + (
                "\n\n切坏了：下面选旧版本点「回溯」（只还原这一套旋钮）；"
                "交易配置 → 配置存档可一键应用整页存档；要出厂点「重置当前策略为出厂默认」。"
                if save_page_preset or live_switch
                else "\n\n若效果不好：下面选旧版本点「回溯」，或重置为出厂默认。"
            ),
            ok_text="写入并保存",
            cancel_text="不写入",
        ):
            return
        try:
            from src.backtest.optimizer import apply_params_to_config, apply_run_switches
            from src.backtest.param_history import add_version

            cfg = self.context.clone_cfg()
            sym = self.symbol.currentText().strip()
            if save_page_preset:
                from src.qt_ui.models.config_presets import add_preset

                stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                prefix = "切实盘前" if live_switch else "优化写入前"
                entry = add_preset(
                    self.context.root_dir,
                    cfg,
                    name=f"{prefix}-{sym or '未填'}-{name}-{stamp}",
                )
                self.context.emit_log(f"已留下整页配置存档: {entry.get('name')}")
            add_version(
                self.context.root_dir,
                cfg,
                note="写入优化前自动备份",
                source="backup",
                engine=engine,
                symbol=sym or None,
            )
            cfg = apply_run_switches(cfg, engine, flatten_at_close=self.flatten.isChecked())
            new_cfg = apply_params_to_config(cfg, use, engine=engine)
            self.context.save(new_cfg)
            from src.qt_ui.pages.backtest_page import sync_after_config_write

            sync_after_config_write(self.window)

            perf = dict(performance or {})
            if score is None:
                try:
                    import json

                    rep = self.context.root_dir / "data" / "optimize_last.json"
                    if rep.exists():
                        payload = json.loads(rep.read_text(encoding="utf-8"))
                        score = payload.get("best_score")
                        perf = payload.get("best_performance") or {}
                except Exception:  # noqa: BLE001
                    pass
            add_version(
                self.context.root_dir,
                new_cfg,
                note=f"写入优化参数（第 {group_index} 组） {describe_params(use)}",
                source="optimize",
                score=float(score) if score is not None else None,
                performance=perf,
                opt_params=dict(use),
                engine=engine,
                symbol=sym or None,
            )
            index = self.engine.findData(engine)
            if index >= 0:
                self.engine.setCurrentIndex(index)
            self._refresh_opt_history()
            self.context.emit_log(
                f"{'已切实盘' if live_switch else '已写入优化参数'}"
                f"（第 {group_index} 组，只改了 {name}，已备份历史）: {describe_params(use)}"
            )
            self._last_evolve_better = False
            self._sync_write_button()
            preset_msg = "配置页多了一份整页存档，可一键应用回去。\n" if save_page_preset else ""
            info(
                self,
                "已切实盘" if live_switch else "已写入",
                f"已保存{name}的参数，以及这次打分用到的开关。\n"
                "正在用的策略、品种和周期没有改。开仓限制也没有改。\n"
                "已有策略腿保留自己的参数；这次结果作为全局默认模板，新加的腿会继承。\n"
                f"{preset_msg}"
                "这一套旋钮的备份在下方「参数版本历史」。\n"
                "若效果不好：选旧版本 →「回溯到选中版本」。"
                "要出厂：点「重置当前策略为出厂默认」。",
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("写入优化参数失败")
            error(self, "写入失败", str(exc))

    # ---------- 参数版本历史 ----------
    def _refresh_opt_history(self, select_id: str | None = None) -> None:
        """刷新「参数版本」下拉列表。select_id 有值时，刷新后仍停在这一条。"""
        try:
            from src.backtest.param_history import list_version_labels

            engine = str(self.engine.currentData() or "") or None
            pairs = list_version_labels(self.context.root_dir, engine)
            self._hist_id_by_label = {label: vid for label, vid in pairs}
            labels = [p[0] for p in pairs] or ["（暂无历史）"]
            chosen = labels[0]
            if select_id:
                for label, vid in pairs:
                    if vid == select_id:
                        chosen = label
                        break
            self.hist_combo.blockSignals(True)
            self.hist_combo.clear()
            self.hist_combo.addItems(labels)
            self.hist_combo.setCurrentText(chosen)
            self.hist_combo.blockSignals(False)
            self._sync_hist_name_box()
        except Exception as exc:  # noqa: BLE001
            logger.warning("刷新参数历史失败: {}", exc)

    def _sync_hist_name_box(self, _label: str | None = None) -> None:
        """下拉换了一条时，名字框跟着换成这一条现在的名字。出厂默认不能改。"""
        from src.backtest.param_history import FACTORY_DEFAULT_ID, get_version, version_display_name

        label = self.hist_combo.currentText()
        vid = self._hist_id_by_label.get(label, "")
        factory = not vid or vid == FACTORY_DEFAULT_ID
        if factory:
            self.hist_name.setText("出厂默认")
        else:
            entry = get_version(self.context.root_dir, vid) or {}
            self.hist_name.setText(version_display_name(entry))
        self.hist_name.setEnabled(not factory)
        self.hist_rename_btn.setEnabled(not factory)
        self.hist_delete_btn.setEnabled(not factory)

    def _on_rename_opt_history(self) -> None:
        from src.backtest.param_history import FACTORY_DEFAULT_ID, rename_version

        label = self.hist_combo.currentText()
        vid = self._hist_id_by_label.get(label)
        if not vid or vid == FACTORY_DEFAULT_ID:
            warn(self, "不能改名", "出厂默认要留着当重置锚点，不能改名。")
            return
        new_name = self.hist_name.text()
        try:
            rename_version(self.context.root_dir, vid, new_name)
        except ValueError as exc:
            warn(self, "改名没有成功", str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            logger.exception("参数版本改名失败")
            error(self, "改名失败", str(exc))
            return
        self._refresh_opt_history(select_id=vid)
        self.context.emit_log(f"参数版本已改名: {new_name.strip()}")

    def _on_delete_opt_history(self) -> None:
        from src.backtest.param_history import FACTORY_DEFAULT_ID, delete_version

        label = self.hist_combo.currentText()
        vid = self._hist_id_by_label.get(label)
        if not vid or vid == FACTORY_DEFAULT_ID:
            warn(self, "不能删除", "出厂默认要留着当重置锚点，不能删除。")
            return
        if not confirm(
            self,
            "删除历史版本",
            f"只从历史列表里删掉这一条，当前参数不会变：\n\n{label}\n\n确定删除？",
            ok_text="删除",
            cancel_text="取消",
        ):
            return
        try:
            removed = delete_version(self.context.root_dir, vid)
        except ValueError as exc:
            warn(self, "没有删掉", str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            logger.exception("删除参数版本失败")
            error(self, "删除失败", str(exc))
            return
        self._refresh_opt_history()
        self.context.emit_log(f"已删除参数版本: {removed}")

    def _open_optimizer_file(self) -> None:
        """用系统默认程序打开优化参数表，不装 IDE 也能直接改网格档位和中文名。"""
        from src.backtest.param_table import ensure_param_table, resolve_param_table_path

        path = resolve_param_table_path(self.context.cfg)
        try:
            ensure_param_table(path)
            if not _open_path(str(path)):
                raise OSError(f"打不开 {path}")
        except Exception as exc:  # noqa: BLE001
            logger.exception("打开优化参数表失败")
            error(self, "打不开优化参数表", f"{exc}\n\n路径：{path}")

    def _apply_history_version(self, vid: str, *, confirm_title: str, confirm_body: str) -> bool:
        """共用：把指定历史版本（含出厂默认）写回配置。返回是否真正执行了回溯。"""
        if not confirm(self, confirm_title, confirm_body, ok_text="确认", cancel_text="取消"):
            return False
        try:
            from src.backtest.param_history import (
                FACTORY_DEFAULT_ID,
                add_version,
                apply_engine_snapshot,
                get_version,
                strategy_display_name,
            )

            entry = get_version(self.context.root_dir, vid)
            if not entry or not entry.get("snapshot"):
                error(self, "回溯失败", f"找不到版本 {vid}")
                return False
            engine = str(self.engine.currentData() or "")
            name = strategy_display_name(engine)
            cfg = self.context.clone_cfg()
            sym = self.symbol.currentText().strip()
            add_version(
                self.context.root_dir,
                cfg,
                note="回溯/重置前自动备份",
                source="backup",
                engine=engine,
                symbol=sym or None,
            )
            new_cfg = apply_engine_snapshot(cfg, entry["snapshot"], engine)
            self.context.save(new_cfg)

            note = (
                f"已把{name}重置为出厂默认"
                if vid == FACTORY_DEFAULT_ID
                else f"已把{name}回溯到 {vid}"
            )
            add_version(
                self.context.root_dir,
                new_cfg,
                note=note,
                source="restore",
                score=entry.get("score"),
                performance=entry.get("performance") or {},
                opt_params=entry.get("opt_params") or {},
                engine=engine,
                symbol=sym or None,
            )
            self._refresh_opt_history()
            self.context.emit_log(note)
            section = {
                "daily_body": "daily_body",
                "trend_follow": "trend_follow",
                "supertrend": "supertrend",
                "dual_ma": "dual_ma",
                "ma_cross": "dual_ma",
                "ema_swing": "ema_swing",
                "macd_swing": "ema_swing",
                "swing_trend": "swing_trend",
                "swing_box": "swing_box",
                "dual_donchian": "dual_donchian",
                "dual_fractal": "dual_fractal",
            }.get(engine, engine)
            shown = (new_cfg.get("strategy") or {}).get(section)
            self.output.setPlainText(
                f"{note}\n时间: {entry.get('time')}\n"
                f"说明: {entry.get('note')}\n"
                f"只改了: {name}\n\n"
                f"这一套现在的参数:\n{shown}\n\n"
                "正在用的策略、品种、周期，以及另外几套的参数都没有改。"
            )
            extra = ""
            if engine in ("daily_body", "dual_ma", "ma_cross"):
                extra = "\n收盘清仓也会回到这一版。听这个总开关的策略会一起变。"
            info(
                self,
                "完成",
                f"只恢复了{name}的参数。\n"
                "正在用的策略、品种和周期没有改。"
                f"{extra}",
            )
            return True
        except Exception as exc:  # noqa: BLE001
            logger.exception("回溯/重置失败")
            error(self, "失败", str(exc))
            return False

    def _on_restore_opt_history(self) -> None:
        label = self.hist_combo.currentText()
        vid = self._hist_id_by_label.get(label)
        if not vid:
            warn(self, "无法回溯", "请先选择一个有效的历史版本。")
            return
        self._apply_history_version(
            vid,
            confirm_title="确认回溯",
            confirm_body=(
                f"只把策略优化页当前选中的策略，改成这个版本里记下的参数：\n\n{label}\n\n"
                "正在用的策略、品种、周期，以及另外几套的参数都不会动。\n"
                "回溯前会再自动备份一次。确定？"
            ),
        )

    def _on_reset_factory_params(self) -> None:
        from src.backtest.param_history import FACTORY_DEFAULT_ID

        self._apply_history_version(
            FACTORY_DEFAULT_ID,
            confirm_title="重置当前策略为出厂默认",
            confirm_body=(
                "只把策略优化页当前选中的这一套策略，恢复成程序最初的参数。\n"
                "另外几套策略保持现在的数。\n"
                "正在用的策略、品种、周期、账号和同花顺坐标都不会改。\n\n"
                "重置前会自动备份当前参数。确定？"
            ),
        )

    # ---------- Excel ----------
    def _on_export_params_excel(self) -> None:
        """把参数历史追加到「优化参数」表，并把最近一次优化追加到「优化结果」表。"""
        path = ""
        try:
            from src.backtest.param_excel import default_excel_path, export_append_excel
            from src.export.bundle import export_optimize

            default_path = default_excel_path(self.context.root_dir)
            path, _ = QFileDialog.getSaveFileName(
                self,
                "导出/追加策略优化参数与优化结果到 Excel",
                str(default_path),
                "Excel 文件 (*.xlsx);;所有文件 (*.*)",
            )
            if not path:
                return
            out, added, total = export_append_excel(
                self.context.root_dir, path, include_factory=True
            )
            opt_msg = ""
            try:
                out, opt_added, opt_total = export_optimize(self.context.root_dir, out)
                opt_msg = (
                    f"\n「优化结果」表：本次新追加 {opt_added} 行（含全部候选组），"
                    f"合计 {opt_total} 行。"
                )
            except ValueError:
                opt_msg = "\n「优化结果」表：还没有跑过策略优化，这次没写。"
            msg = (
                f"已写入「优化参数」表{opt_msg}\n\n"
                f"文件：{out}\n"
                f"参数版本本次新追加：{added} 条\n"
                f"该表合计：{total} 条\n\n"
                "「优化结果」表第一列「测试时间」是这次优化跑完的时刻，用来分清是哪一次。\n"
                "同一个文件里还有交易记录、资金变动记录、复盘、回测摘要、回测成交、回测信号等表。\n"
                "已存在的版本ID / 同一次优化不会重复写入。"
                f"{_export_saved_note(path, out)}"
            )
            self.context.emit_log(f"参数与优化结果已导出追加到Excel: {out} (参数+{added}, 共{total})")
            self.output.setPlainText(msg)
            info(self, "导出完成", msg)
        except ImportError:
            error(
                self,
                "缺少组件",
                "需要 openpyxl 才能写 Excel。\n请在项目目录执行：\n  pip install openpyxl",
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("导出Excel失败")
            error(self, "导出失败", _export_fail_text(path, exc))

    def _on_import_params_excel(self) -> None:
        """从本地 Excel 导入参数版本，合并进程序历史（仍只留最近30条）。"""
        try:
            from src.backtest.param_excel import default_excel_path, import_from_excel

            default_path = default_excel_path(self.context.root_dir)
            path, _ = QFileDialog.getOpenFileName(
                self,
                "从 Excel 导入策略优化参数",
                str(default_path.parent),
                "Excel 文件 (*.xlsx);;所有文件 (*.*)",
            )
            if not path:
                return
            if not confirm(
                self,
                "确认导入",
                "将从 Excel 读入参数版本并合并到程序历史。\n"
                "程序内仍只保留最近 30 条（多的请继续用 Excel 存档）。\n\n"
                "导入不会自动改当前正在用的配置；需要的话再选版本「回溯」。\n\n确定导入？",
                ok_text="导入",
                cancel_text="取消",
            ):
                return
            n_in, n_keep = import_from_excel(self.context.root_dir, path)
            self._refresh_opt_history()
            msg = (
                "导入完成。\n\n"
                f"Excel 有效行：{n_in}\n"
                f"程序内现保留：{n_keep} 条\n\n"
                "请在上方历史列表选择版本，点「回溯到选中版本」才会改当前配置。"
            )
            self.context.emit_log(f"已从Excel导入参数: {path} | 有效{n_in} | 程序内{n_keep}")
            self.output.setPlainText(msg)
            info(self, "导入完成", msg)
        except ImportError:
            error(
                self,
                "缺少组件",
                "需要 openpyxl 才能读 Excel。\n请在项目目录执行：\n  pip install openpyxl",
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("导入Excel失败")
            error(self, "导入失败", str(exc))

    # ---------- 参数曲面 ----------
    def _open_opt_surface(self) -> None:
        """用本轮 trials 打开参数曲面窗口，不重跑回测。"""
        trials = list(self._last_opt_trials)
        if not trials:
            info(self, "还没有试验", "先跑一轮策略优化，再用这一轮的参数组合画曲面。")
            return
        from src.backtest.surface import numeric_param_keys

        keys = numeric_param_keys(trials)
        if len(keys) < 2:
            info(self, "参数不足", "本轮试验里不足两个数值参数，画不出二维曲面。")
            return
        old = self._surface_dialog
        if old is not None:
            try:
                old.close()
            except Exception:  # noqa: BLE001
                pass

        dialog = QDialog(self)
        dialog.setWindowTitle("参数曲面")
        dialog.resize(820, 620)
        outer = QVBoxLayout(dialog)
        top = QHBoxLayout()
        top.addWidget(QLabel("横轴"))
        self._surface_x = QComboBox()
        self._surface_x.addItems(keys)
        top.addWidget(self._surface_x)
        top.addWidget(QLabel("纵轴"))
        self._surface_y = QComboBox()
        self._surface_y.addItems(keys)
        self._surface_y.setCurrentIndex(1)
        top.addWidget(self._surface_y)
        self._surface_status = QLabel("")
        self._surface_status.setObjectName("CardNote")
        top.addWidget(self._surface_status, 1)
        outer.addLayout(top)

        table = QTableWidget()
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        outer.addWidget(table, 1)
        bottom = QHBoxLayout()
        draw_btn = QPushButton("画图")
        draw_btn.setObjectName("Primary")
        bottom.addWidget(draw_btn)
        export_btn = QPushButton("导出 CSV")
        export_btn.setObjectName("Ghost")
        bottom.addWidget(export_btn)
        bottom.addWidget(
            self._note("颜色越绿得分越高，灰格表示这组参数没跑到"), 1
        )
        outer.addLayout(bottom)

        state: dict[str, Any] = {"surface": None}

        def _draw() -> None:
            from src.backtest.surface import build_surface

            surface = build_surface(trials, self._surface_x.currentText(), self._surface_y.currentText())
            state["surface"] = surface
            if not surface.get("ok"):
                table.clear()
                table.setRowCount(1)
                table.setColumnCount(1)
                table.setItem(0, 0, QTableWidgetItem(str(surface.get("error") or "画不出来")))
                self._surface_status.setText("")
                return
            self._paint_surface(table, surface)
            self._surface_status.setText(
                f"{len(surface['cells'])} 格 · 最高 {float(surface['best']['score']):.3f}"
            )

        def _export() -> None:
            from src.backtest.surface import save_surface_csv

            surface = state.get("surface")
            if not surface or not surface.get("ok"):
                info(dialog, "还没有曲面", "先点「画图」，再导出。")
                return
            path = self.context.root_dir / "data" / "param_surface.csv"
            save_surface_csv(surface, path)
            self._surface_status.setText(f"已导出 {path}")

        draw_btn.clicked.connect(_draw)
        export_btn.clicked.connect(_export)
        self._surface_dialog = dialog
        dialog.show()
        _draw()

    def _paint_surface(self, table: QTableWidget, surface: dict[str, Any]) -> None:
        """把曲面画成热力图。行=纵轴（从高到低），列=横轴。"""
        xs = [float(value) for value in surface.get("x_values") or []]
        ys = [float(value) for value in surface.get("y_values") or []]
        if len(xs) < 2 or len(ys) < 2:
            return
        scores = {
            (float(cell["x"]), float(cell["y"])): float(cell["score"])
            for cell in surface.get("cells") or []
        }
        rows = list(reversed(ys))
        values = list(scores.values())
        low = min(values) if values else 0.0
        high = max(values) if values else 1.0
        best = surface.get("best") or {}

        table.clear()
        table.setRowCount(len(rows))
        table.setColumnCount(len(xs))
        table.setHorizontalHeaderLabels([f"{value:g}" for value in xs])
        table.setVerticalHeaderLabels([f"{value:g}" for value in rows])
        for r, y in enumerate(rows):
            for c, x in enumerate(xs):
                score = scores.get((x, y))
                item = QTableWidgetItem("" if score is None else f"{score:.2f}")
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if score is not None:
                    item.setBackground(QColor(self._surface_color(score, low, high)))
                if best and abs(float(best.get("x") or 0) - x) < 1e-9 and abs(
                    float(best.get("y") or 0) - y
                ) < 1e-9:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                table.setItem(r, c, item)

    @staticmethod
    def _surface_color(value: float, low: float, high: float) -> str:
        ratio = 0.0 if high - low < 1e-12 else max(0.0, min(1.0, (value - low) / (high - low)))
        red = int(196 + (86 - 196) * ratio)
        green = int(88 + (160 - 88) * ratio)
        blue = int(80 + (96 - 80) * ratio)
        return f"#{red:02x}{green:02x}{blue:02x}"

    # ---------- 页面配置持久化 ----------
    def _page_state_path(self) -> Path:
        return self.context.root_dir / "data" / "optimize_page_state.json"

    def _collect_page_state(self) -> dict[str, Any]:
        def qd(d):
            return (d.year(), d.month(), d.day())
        sizing_data = self.sizing.currentData()
        return {
            "version": 1,
            "saved_at": datetime.now().isoformat(timespec="seconds"),
            "symbol": self.symbol.currentText().strip(),
            "engine": self.engine.currentData(),
            "timeframe": self.timeframe.currentText(),
            "trail": self.trail.currentText(),
            "source": self.source.currentText(),
            "range": self.range.currentText(),
            "start": qd(self.start.date()),
            "end": qd(self.end.date()),
            "include_night": self.include_night.isChecked(),
            "depth": self.depth.currentText(),
            "algorithm": self.algorithm.currentText(),
            "ga_pop": int(self.ga_pop.value()),
            "ga_ngen": int(self.ga_ngen.value()),
            "trials": int(self.trials.value()),
            "holdout": float(self.holdout.value()),
            "mode": self.mode.currentText(),
            "walk_steps": int(self.walk_steps.value()),
            "freeze": self.freeze.isChecked(),
            "freeze_days": int(self.freeze_days.value()),
            "limits_on": self.limits_on.isChecked(),
            "sizing": sizing_data if sizing_data is not None else "",
            "capital": float(self.capital.value()),
            "risk_pct": float(self.risk_pct.value()),
            "margin_usage": float(self.margin_usage.value()),
            "volume_ro": int(self.volume_ro.value()),
            "min_volume": int(self.min_volume.value()),
            "max_loss": float(self.max_loss.value()),
            "interval": int(self.interval.value()),
            "max_orders": int(self.max_orders.value()),
            "flatten": self.flatten.isChecked(),
            "chain": self.chain.isChecked(),
            "fill_next_open": self.fill_next_open.isChecked(),
            "mirror": self.mirror.isChecked(),
            "exchange_limits": self.exchange_limits.isChecked(),
            "vol_margin_budget": self.vol_margin_budget.isChecked(),
            "slippage": float(self.slippage.value()),
        }

    def _apply_page_state(self, state: dict[str, Any]) -> None:
        def gd(tup):
            return QDate(tup[0], tup[1], tup[2])
        s = state
        try:
            if s.get("symbol"):
                self.symbol.setCurrentText(str(s["symbol"]))
            if s.get("engine"):
                idx = self.engine.findData(str(s["engine"]))
                if idx >= 0:
                    self.engine.setCurrentIndex(idx)
            if s.get("timeframe"):
                self.timeframe.setCurrentText(str(s["timeframe"]))
            if s.get("trail"):
                self.trail.setCurrentText(str(s["trail"]))
            if s.get("source"):
                self.source.setCurrentText(str(s["source"]))
            if s.get("range"):
                self.range.setCurrentText(str(s["range"]))
            if isinstance(s.get("start"), (list, tuple)) and len(s["start"]) == 3:
                self.start.setDate(gd(s["start"]))
            if isinstance(s.get("end"), (list, tuple)) and len(s["end"]) == 3:
                self.end.setDate(gd(s["end"]))
            for key, widget in [
                ("include_night", self.include_night),
                ("freeze", self.freeze),
                ("limits_on", self.limits_on),
                ("flatten", self.flatten),
                ("chain", self.chain),
                ("fill_next_open", self.fill_next_open),
                ("mirror", self.mirror),
                ("exchange_limits", self.exchange_limits),
                ("vol_margin_budget", self.vol_margin_budget),
            ]:
                if key in s:
                    widget.setChecked(bool(s[key]))
            if s.get("depth"):
                self.depth.setCurrentText(str(s["depth"]))
            if s.get("algorithm"):
                self.algorithm.setCurrentText(str(s["algorithm"]))
            if "ga_pop" in s:
                self.ga_pop.setValue(int(s["ga_pop"]))
            if "ga_ngen" in s:
                self.ga_ngen.setValue(int(s["ga_ngen"]))
            if "trials" in s:
                self.trials.setValue(int(s["trials"]))
            if "holdout" in s:
                self.holdout.setValue(float(s["holdout"]))
            if s.get("mode"):
                self.mode.setCurrentText(str(s["mode"]))
            if "walk_steps" in s:
                self.walk_steps.setValue(int(s["walk_steps"]))
            if "freeze_days" in s:
                self.freeze_days.setValue(int(s["freeze_days"]))
            if s.get("sizing"):
                idx = self.sizing.findData(str(s["sizing"]))
                if idx >= 0:
                    self.sizing.setCurrentIndex(idx)
            if "capital" in s:
                self.capital.setValue(float(s["capital"]))
            for key, widget in [
                ("risk_pct", self.risk_pct),
                ("margin_usage", self.margin_usage),
                ("max_loss", self.max_loss),
                ("slippage", self.slippage),
            ]:
                if key in s:
                    widget.setValue(float(s[key]))
            for key, widget in [
                ("volume_ro", self.volume_ro),
                ("min_volume", self.min_volume),
                ("interval", self.interval),
                ("max_orders", self.max_orders),
            ]:
                if key in s:
                    widget.setValue(int(s[key]))
        except Exception as exc:  # noqa: BLE001
            logger.warning("恢复优化页配置失败（跳过不匹配的字段）: {}", exc)

    def _save_page_state(self) -> None:
        path = self._page_state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            state = self._collect_page_state()
            path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            self.status.setText(f"✓ 已保存到 {path.name}（{state.get('saved_at', '')}）")
        except Exception as exc:  # noqa: BLE001
            logger.error("保存优化页配置失败: {}", exc)
            from src.qt_ui.helpers import error

            error(self, "保存失败", f"写 {path} 出错：{exc}")

    def _load_page_state(self, show_message: bool = True) -> None:
        path = self._page_state_path()
        if not path.exists():
            if show_message:
                from src.qt_ui.helpers import info

                info(self, "没有已保存的配置", "先填好参数，点「保存当前页配置」存一份。")
            return
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            self._apply_page_state(state)
        except Exception as exc:  # noqa: BLE001
            logger.error("加载优化页配置失败: {}", exc)
            if show_message:
                from src.qt_ui.helpers import error

                error(self, "加载失败", f"读 {path} 出错：{exc}")


__all__ = ["OptimizePanel"]
