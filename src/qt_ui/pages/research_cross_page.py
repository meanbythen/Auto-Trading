"""交叉测试独立页：策略 × 合约 × 周期交叉匹配，每组跑一遍历史回测。

后台线程只通过 AppContext.post_to_main 回主线程更新界面，结果写 data/symbol_picks.json。
"""

from __future__ import annotations

import json
import math
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from loguru import logger
from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.pages.backtest_page import date_edit as _date_edit, date_text as _date_text
from src.qt_ui.pages.research_factor_page import CROSS_PREFILL_EVENT
from src.qt_ui.pages.research_page import _symbols_from_cfg
from src.qt_ui.widgets.card import Card, FormGrid
from src.qt_ui.widgets.dialogs import error, info, safe_join, warn, wrap_slot

DATE_PRESETS = ("全部可用", "最近3天", "最近7天", "最近14天", "自定义")
RECENT_DAYS = {"最近3天": 3, "最近7天": 7, "最近14天": 14}


def _as_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_int(value: Any, default: int) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _add_check_item(widget: QListWidget, code: str, text: str, checked: bool) -> None:
    """加一行可勾选条目，代码存在 UserRole 里，显示文字可以和代码不同。"""
    item = QListWidgetItem(text)
    item.setData(Qt.ItemDataRole.UserRole, code)
    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
    item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
    widget.addItem(item)


def _checked_codes(widget: QListWidget) -> list[str]:
    """按当前勾选顺序取出代码。"""
    codes: list[str] = []
    for row in range(widget.count()):
        item = widget.item(row)
        if item.checkState() != Qt.CheckState.Checked:
            continue
        code = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if code:
            codes.append(code)
    return codes


# 每个自然日大概有多少根K线。日盘大约 225 分钟，夜盘按常见的 2 小时估算。
# 用来在点「开始」之前估耗时，不是精确根数。周线按五个交易日一根。
_BARS_PER_DAY = {"5": 69, "15": 23, "30": 12, "60": 6, "D": 1, "W": 0.2}
# 逐根扫描的保守速度：每根大约 1.5 毫秒。宁可比实际稍慢，避免勾很多却显示「一两分钟」。
_SEC_PER_BAR = 0.0015
# 每一段回测固定要花的准备时间（读K线、建策略）。换月时每一段都要再准备一次。
_CHUNK_OVERHEAD_SEC = 0.6
# 没填起止日期时，库存可长可短，按两年估，避免把空白日期当成 0 天。
_OPEN_ENDED_DAYS = 730
# 组数或预计时间超过这里，就提醒先少勾一些。60 组大约是 10 个品种 × 1 套策略 × 6 档周期。
_BUSY_COMBOS = 36
_BUSY_SECONDS = 8 * 60


def preview_span_days(start: str, end: str) -> tuple[int, str]:
    """把页面上的起止日期换成估算用的天数。

    全部可用时起止是空的，库存长短不固定，按两年估，并在句子里说明这个假设。
    填了日期就用结束日减开始日，至少算 1 天。
    """
    if not start or not end:
        return _OPEN_ENDED_DAYS, "日期不限，按大约 2 年估算。"
    try:
        start_day = datetime.fromisoformat(str(start)[:10])
        end_day = datetime.fromisoformat(str(end)[:10])
    except ValueError:
        return _OPEN_ENDED_DAYS, "日期不限，按大约 2 年估算。"
    return max(1, (end_day - start_day).days), ""


def estimate_cross_seconds(
    symbols: int,
    engines: int,
    periods: list[str],
    *,
    span_days: int,
    rollover: bool,
    workers: int,
) -> float:
    """估算这一轮交叉测试的计算时间，单位是秒。

    原理：同一品种、同一周期的几套策略放在一个进程里连着跑，K线只读一次。
    不同品种、不同周期分成多块，按进程数同时跑。所以墙上时间看的是
    「品种数 ÷ 进程数」要排几轮，再乘上每一轮里最慢的那一档周期。
    换月不把K线乘几倍（各段加起来还是这一段行情），但每一段都要重新准备一次。
    第一次从网上把K线下载下来的时间不算在这里，界面上另写一句。
    """
    if symbols < 1 or engines < 1 or not periods:
        return 0.0
    slots = max(1, int(workers))
    days = max(1, int(span_days))
    # 大约 55 个自然日换一次主力。一年大概 6 段，和烧碱 2026 年那张表一致。
    segments = 1
    if rollover:
        segments = min(12, max(1, int(round(days / 55)) or 1))
    waves = math.ceil(symbols / slots)
    total = 0.0
    for period in periods:
        bars = _BARS_PER_DAY.get(str(period), 23) * days
        chunk = segments * _CHUNK_OVERHEAD_SEC + engines * bars * _SEC_PER_BAR
        total += waves * chunk
    return total


def format_cross_duration(seconds: float) -> str:
    """把秒数说成「大约 N 秒 / 分钟 / 小时」。不到 1 分钟按秒，避免写成 0 分钟。"""
    total = max(1, int(round(max(0.0, seconds))))
    if total < 60:
        return f"大约 {total} 秒"
    minutes = max(1, int(round(total / 60)))
    if minutes < 90:
        return f"大约 {minutes} 分钟"
    hours, mins = divmod(minutes, 60)
    if mins == 0:
        return f"大约 {hours} 小时"
    return f"大约 {hours} 小时 {mins} 分钟"


def cross_plan_preview(
    *,
    symbols: int,
    engines: int,
    periods: list[str],
    span_days: int,
    span_note: str,
    rollover: bool,
    rollover_from_config: bool,
    workers: int,
) -> str:
    """勾选变化时给用户看的两行字：组数，以及预计要多久。

    组数 = 品种 × 策略 × 周期，和点「开始」之后日志里的算法相同。
    三样里有一样没勾，组数就是 0，并写明还缺哪一样。
    """
    period_codes = [str(item) for item in periods if str(item)]
    missing: list[str] = []
    if symbols <= 0:
        missing.append("品种")
    if engines <= 0:
        missing.append("策略")
    if not period_codes:
        missing.append("周期")
    if missing:
        return (
            f"现在是 0 组，还没勾{'、'.join(missing)}。"
            "品种、策略、周期都勾上才会开测。"
        )
    combos = symbols * engines * len(period_codes)
    seconds = estimate_cross_seconds(
        symbols,
        engines,
        period_codes,
        span_days=span_days,
        rollover=rollover,
        workers=workers,
    )
    slots = max(1, int(workers))
    if rollover and rollover_from_config:
        roll = "页面没勾换月，配置里仍开着，所以按换月估算。"
    elif rollover:
        roll = "这次按主力换月估算，会比只跑一张合约更久。"
    else:
        roll = "每个品种只跑勾选的那张合约。"
    lines = [
        f"{symbols} 个品种 × {engines} 套策略 × {len(period_codes)} 档周期 = {combos} 组",
        (
            f"预计{format_cross_duration(seconds)}。"
            f"{slots} 个进程一起算。{span_note}{roll}"
            "行情已经在电脑里时按这个数；第一次下载会更久。"
        ),
    ]
    if combos >= _BUSY_COMBOS or seconds >= _BUSY_SECONDS:
        lines.append("组数比较多，可以先少勾几档周期或几个品种。")
    return "\n".join(lines)


class _ResultView(QPlainTextEdit):
    """结果框：双击某一行时把行号发出去，用来打开这一行的K线。"""

    lineDoubleClicked = Signal(int)

    def mouseDoubleClickEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        super().mouseDoubleClickEvent(event)
        cursor = self.cursorForPosition(event.position().toPoint())
        self.lineDoubleClicked.emit(cursor.blockNumber())


class CrossTestPage(QWidget):
    """交叉测试页：左侧勾选条件，右侧显示报告。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._running = False
        self._cancel = threading.Event()
        self._last_rows: list[dict[str, Any]] = []
        self._build_ui()
        # 有用户保存过的页面配置就用它恢复（品种/策略/周期勾选、日期、行情源等）。
        # 文件不存在就跳过，不强制弹消息。
        self._load_page_state(show_message=False)
        # 恢复勾选之后再算一次。加载过程里每次勾选都会算，这里兜住「文件不存在」的情况。
        self._refresh_plan()
        # 因子挖掘页识别完市场状态后，把可用引擎勾进这里；只勾选，不自动开始。
        self.context.events.subscribe(CROSS_PREFILL_EVENT, self._on_prefill_engines)

    # ---------- 界面 ----------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        # 条件块比页面高时滚动，不让 Qt 压缩列表行距（列表有固定高度，压缩会互相贴住）。
        left = QScrollArea()
        left.setWidgetResizable(True)
        left.setFrameShape(QFrame.NoFrame)
        left.setWidget(self._build_form_card())

        result_widget = self._build_result_card()

        # 用 QSplitter 组合左右分栏（用户可拖动中间分隔线）
        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(left)
        splitter.addWidget(result_widget)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([450, 700])
        root.addWidget(splitter, 1)
        self._refresh_plan()

    def _build_form_card(self) -> Card:
        card = Card(
            "交叉测试条件",
            "勾选策略、合约、周期后交叉匹配，每个组合跑一遍历史回测；信号和止损用同一个周期。",
        )
        form = FormGrid()

        self.symbol_list = QListWidget()
        self.symbol_list.setFixedHeight(110)
        form.add("品种", self._with_select_buttons(self.symbol_list, "symbol"))

        self.engine_list = QListWidget()
        self.engine_list.setFixedHeight(160)
        form.add("策略", self._with_select_buttons(self.engine_list, "engine"))
        self._fill_engines()

        self.period_list = QListWidget()
        self.period_list.setFixedHeight(130)
        form.add("周期", self._with_select_buttons(self.period_list, "period"))
        self._fill_periods(self._default_period())

        # 放在三份名单正下方：勾选时不用滚到「开始」按钮，就能看见组数和预计时间。
        self.plan_label = QLabel("正在计算勾选组合…")
        self.plan_label.setObjectName("CrossPlan")
        self.plan_label.setWordWrap(True)
        self.plan_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.add_full(self.plan_label)

        self.date_range = QComboBox()
        for preset in DATE_PRESETS:
            self.date_range.addItem(preset)
        form.add("日期", self.date_range)

        # 日期框始终可点：改日期就自动切到「自定义」，避免选着「全部可用」时点日历没反应。
        today = QDate.currentDate()
        self.date_start = _date_edit(QDate(today.year(), 1, 1))
        self.date_start.setToolTip("改这里会自动把上面的「日期」切到自定义")
        self.date_start.dateChanged.connect(self._on_date_edited)
        form.add("开始日期", self.date_start, "点日历选择，默认当年1月1日")

        self.date_end = _date_edit(today)
        self.date_end.setToolTip("改这里会自动把上面的「日期」切到自定义")
        self.date_end.dateChanged.connect(self._on_date_edited)
        form.add("结束日期", self.date_end, "点日历选择，默认今天；只算到当天 20:59")

        risk = self.context.cfg.get("risk") or {}
        strategy = self.context.cfg.get("strategy") or {}
        trade = self.context.cfg.get("trade") or {}

        self.capital = QDoubleSpinBox()
        self.capital.setRange(0.0, 1e9)
        self.capital.setDecimals(2)
        self.capital.setSingleStep(1000.0)
        self.capital.setSuffix(" 元")
        self.capital.setValue(_as_float(risk.get("capital"), 0.0))
        form.add("账户权益", self.capital, "可改成准备投入的资金；点「按配置页重新填入」抄回当前余额")

        self.volume = QSpinBox()
        self.volume.setRange(1, 10000)
        self.volume.setValue(max(1, _as_int(trade.get("volume"), 1)))
        form.add("手数", self.volume, "本页显示值；各组合同手数")

        self.risk_pct = QDoubleSpinBox()
        self.risk_pct.setRange(0.0, 100.0)
        self.risk_pct.setDecimals(2)
        self.risk_pct.setSuffix(" %")
        self.risk_pct.setValue(_as_float(risk.get("risk_per_trade_pct"), 0.0))
        form.add("每笔风险", self.risk_pct, "本页显示值；点「按配置页重新填入」才从交易配置抄来")

        from src.risk.limits_view import RiskLimitsView

        limits = RiskLimitsView.from_risk(risk)
        self.interval = QSpinBox()
        self.interval.setRange(0, 86400)
        self.interval.setSuffix(" 秒")
        self.interval.setValue(max(0, _as_int(limits.min_order_interval_sec, 0)))
        form.add("开仓间隔", self.interval, "本页显示值")

        self.max_orders = QSpinBox()
        self.max_orders.setRange(1, 10000)
        self.max_orders.setValue(max(1, _as_int(limits.max_orders_per_day, 1)))
        form.add("每天最多开仓", self.max_orders, "本页显示值")

        self.flatten = QCheckBox("收盘前清仓")
        self.flatten.setChecked(bool(strategy.get("flatten_at_close")))
        form.add("收盘清仓", self.flatten)

        self.rollover = QCheckBox("按主力合约换月连续回测")
        self.rollover.setToolTip(
            "勾选则强制主力换月跑（跨多个主力合约分段）；"
            "不勾选则按合约符号自动判断——如 lh0/au0/主力连续 会自动换月，具体合约 lh2703 固定跑"
        )
        form.add("主力换月", self.rollover)

        from src.data.quote_check import SOURCE_LABELS, normalize_source

        self.source = QComboBox()
        self.source.addItems(list(SOURCE_LABELS))
        current_source = normalize_source(str((self.context.cfg.get("data") or {}).get("source") or ""))
        for index in range(self.source.count()):
            if normalize_source(self.source.itemText(index)) == current_source:
                self.source.setCurrentIndex(index)
                break
        form.add("行情源", self.source, "K线按这里选的来源下载；同一品种、周期下载一次后，后面的策略接着用")

        card.body().addWidget(form)
        # 勾选、换日期、切换换月都会重算组数。建完这些控件再连，避免半成品界面去读还不存在的日期框。
        for widget in (self.symbol_list, self.engine_list, self.period_list):
            widget.itemChanged.connect(lambda _item: self._refresh_plan())
        self.date_range.currentTextChanged.connect(lambda _text: self._refresh_plan())
        self.rollover.toggled.connect(lambda _on: self._refresh_plan())

        row = QHBoxLayout()
        self.start_btn = QPushButton("开始交叉测试")
        self.start_btn.setObjectName("Primary")
        self.start_btn.clicked.connect(self.start)
        row.addWidget(self.start_btn)
        self.stop_btn = QPushButton("停止")
        self.stop_btn.setObjectName("Ghost")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop)
        row.addWidget(self.stop_btn)
        self.fill_btn = QPushButton("按配置页重新填入")
        self.fill_btn.setObjectName("Ghost")
        self.fill_btn.clicked.connect(self.fill_from_config)
        row.addWidget(self.fill_btn)
        row.addStretch(1)
        card.body().addLayout(row)

        tools = QGridLayout()
        tools.setHorizontalSpacing(8)
        tools.setVerticalSpacing(6)
        self.check_all_btn = QPushButton("全选")
        self.check_all_btn.setObjectName("Ghost")
        self.check_all_btn.clicked.connect(lambda: self._check_all(True))
        tools.addWidget(self.check_all_btn, 0, 0)
        self.check_none_btn = QPushButton("全不选")
        self.check_none_btn.setObjectName("Ghost")
        self.check_none_btn.clicked.connect(lambda: self._check_all(False))
        tools.addWidget(self.check_none_btn, 0, 1)
        # 长按钮单独占一行，窄窗口下也不会把左侧整块撑出横向滚动条。
        self.opt_cross_btn = QPushButton("用最近优化参数做多品种验收")
        self.opt_cross_btn.setObjectName("Ghost")
        self.opt_cross_btn.setToolTip("先在策略优化页跑完一轮；这里把当时挑出的参数，原样拿到勾选品种上再跑一遍，不再重新搜参数")
        self.opt_cross_btn.clicked.connect(self.opt_cross_validate)
        tools.addWidget(self.opt_cross_btn, 1, 0, 1, 2)
        self.export_btn = QPushButton("导出本次交叉测试")
        self.export_btn.setObjectName("Ghost")
        self.export_btn.clicked.connect(self.export_cross)
        tools.addWidget(self.export_btn, 3, 0, 1, 2)
        self.save_state_btn = QPushButton("保存当前页配置")
        self.save_state_btn.setObjectName("Ghost")
        self.save_state_btn.setToolTip("把当前勾选的品种/策略/周期、日期、行情源等存到 data/cross_test_page_state.json；下次打开页面自动恢复")
        self.save_state_btn.clicked.connect(self._save_page_state)
        tools.addWidget(self.save_state_btn, 4, 0, 1, 2)
        tools.setColumnStretch(0, 0)
        tools.setColumnStretch(1, 1)
        card.body().addLayout(tools)

        self.status = QLabel("勾选条件后点「开始交叉测试」。")
        self.status.setObjectName("CardNote")
        self.status.setWordWrap(True)
        card.body().addWidget(self.status)
        card.body().addStretch(1)
        return card

    def _build_result_card(self) -> Card:
        card = Card("测试结果", "报告同时保存在 data/symbol_picks.json；双击结果行可看K线")
        # 顶部进度 + 组合数统计
        self.progress_label = QLabel("尚未开始")
        self.progress_label.setObjectName("CardNote")
        self.progress_label.setWordWrap(True)
        card.body().addWidget(self.progress_label)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(10)
        card.body().addWidget(self.progress)
        self.output = _ResultView()
        self.output.setReadOnly(True)
        self.output.setPlaceholderText("点「开始交叉测试」后，这里显示每个策略、合约、周期组合的成绩")
        self.output.lineDoubleClicked.connect(self._on_result_double_clicked)
        card.body().addWidget(self.output, 1)
        return card

    def _with_select_buttons(self, list_widget: QListWidget, scope: str) -> QWidget:
        """给一个 QListWidget 包上「全选 / 全不选」按钮组，返回可塞进 FormGrid 的 widget。

        scope: "symbol" / "engine" / "period" — 对应三个独立的选择方法。
        每个列表上方独立控制，互不干扰；全局 check_all_btn 仍然保持（把三个列表一起勾选）。
        """
        host = QWidget()
        box = QVBoxLayout(host)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(2)

        btns = QHBoxLayout()
        btns.setContentsMargins(0, 0, 0, 0)
        btns.setSpacing(4)
        btn_all = QPushButton("全选")
        btn_all.setObjectName("Ghost")
        btn_all.setFixedHeight(20)
        btn_all.setStyleSheet("font-size: 11px; padding: 0 6px;")
        btn_none = QPushButton("全不选")
        btn_none.setObjectName("Ghost")
        btn_none.setFixedHeight(20)
        btn_none.setStyleSheet("font-size: 11px; padding: 0 6px;")
        btn_all.clicked.connect(lambda: self._scope_check(list_widget, True))
        btn_none.clicked.connect(lambda: self._scope_check(list_widget, False))
        btns.addWidget(btn_all)
        btns.addWidget(btn_none)
        btns.addStretch(1)
        box.addLayout(btns)

        box.addWidget(list_widget)
        return host

    @staticmethod
    def _scope_check(list_widget: QListWidget, value: bool) -> None:
        """对单个 QListWidget 批量勾选/取消。"""
        state = Qt.CheckState.Checked if value else Qt.CheckState.Unchecked
        for row in range(list_widget.count()):
            item = list_widget.item(row)
            item.setCheckState(state)

    def _check_all(self, value: bool) -> None:
        """把三份勾选名单全部勾上或全部去掉。"""
        for widget in (self.symbol_list, self.engine_list, self.period_list):
            for row in range(widget.count()):
                item = widget.item(row)
                item.setCheckState(Qt.CheckState.Checked if value else Qt.CheckState.Unchecked)

    def _fill_engines(self) -> None:
        from src.strategy.factory import cross_engine_choices

        items = cross_engine_choices()
        raw = (self.context.cfg.get("strategy") or {}).get("cross_engines")
        checked = {str(item).strip() for item in (raw or []) if str(item).strip()}
        known = {code for code, _label in items}
        checked &= known
        for code, label in items:
            text = label if label == code else f"{label}    {code}"
            _add_check_item(self.engine_list, code, text, code in checked if checked else True)

    def _fill_periods(self, prefer: str = "15") -> None:
        from src.screen.picker import CROSS_PERIODS

        for code, label in CROSS_PERIODS:
            text = label if label == code else f"{label}    {code}"
            _add_check_item(self.period_list, code, text, code == prefer)

    def _default_period(self) -> str:
        """当前信号周期的代码；配置页拆成策略腿后按第一条腿读。"""
        from src.qt_ui.pages.backtest_page import _leg_scope

        return _leg_scope(self.context.cfg, "")["timeframe"]

    def fill_from_config(self) -> None:
        """把配置页的周期、行情、手数、风险和账户权益抄到交叉测试页，不改磁盘。"""
        from src.data.quote_check import normalize_source

        cfg = self.context.cfg
        risk = cfg.get("risk") or {}
        trade = cfg.get("trade") or {}
        strategy = cfg.get("strategy") or {}
        source = normalize_source(str((cfg.get("data") or {}).get("source") or ""))
        for index in range(self.source.count()):
            if normalize_source(self.source.itemText(index)) == source:
                self.source.setCurrentIndex(index)
                break
        period = self._default_period()
        self.period_list.clear()
        self._fill_periods(period)
        self.engine_list.clear()
        self._fill_engines()
        from src.risk.limits_view import RiskLimitsView

        limits = RiskLimitsView.from_risk(risk)
        self.capital.setValue(_as_float(risk.get("capital"), 0.0))
        self.volume.setValue(max(1, _as_int(trade.get("volume"), 1)))
        self.risk_pct.setValue(_as_float(risk.get("risk_per_trade_pct"), 0.0))
        self.interval.setValue(max(0, _as_int(limits.min_order_interval_sec, 0)))
        self.max_orders.setValue(max(1, _as_int(limits.max_orders_per_day, 1)))
        self.flatten.setChecked(bool(strategy.get("flatten_at_close")))
        self._fill_symbols()
        self._refresh_plan()
        self.status.setText("已按配置页填入周期、行情、手数、风险、开仓次数与账户权益。")
        self.context.emit_log(
            f"已按配置页填好交叉测试条件，周期 {period}，行情 {self.source.currentText()}"
        )

    def _fill_symbols(self) -> None:
        """重画品种名单：老条目保留勾选状态，新条目默认勾上。"""
        symbols = list(dict.fromkeys(_symbols_from_cfg(self.context.cfg)))
        previous = {
            str(self.symbol_list.item(row).data(Qt.ItemDataRole.UserRole) or "")
            for row in range(self.symbol_list.count())
        }
        checked = set(_checked_codes(self.symbol_list))
        self.symbol_list.clear()
        for code in symbols:
            _add_check_item(self.symbol_list, code, code, True if code not in previous else code in checked)
        self._refresh_plan()

    def _refresh_plan(self) -> None:
        """按当前勾选重写「多少组、预计多久」。测试进行中不改右侧进度条。"""
        if not hasattr(self, "plan_label"):
            return
        try:
            start, end = self._date_range()
        except ValueError as exc:
            self._show_plan(str(exc))
            return
        from src.screen.picker import contracts_for_cross, cross_worker_count, engines_from_codes

        symbols = len(contracts_for_cross(_checked_codes(self.symbol_list)))
        engines = len(engines_from_codes(_checked_codes(self.engine_list)))
        periods = _checked_codes(self.period_list)
        span_days, span_note = preview_span_days(start, end)
        # 页面没勾时，配置里的 rollover_main 仍会让这一轮换月。预计时间要跟真正会跑的路径一致。
        config_roll = bool((self.context.cfg.get("backtest") or {}).get("rollover_main"))
        checkbox = bool(self.rollover.isChecked())
        text = cross_plan_preview(
            symbols=symbols,
            engines=engines,
            periods=periods,
            span_days=span_days,
            span_note=span_note,
            rollover=checkbox or config_roll,
            rollover_from_config=config_roll and not checkbox,
            workers=cross_worker_count(self.context.cfg),
        )
        self._show_plan(text)

    def _show_plan(self, text: str) -> None:
        """左侧名单下面和右侧结果区各放一份，滚动条件区时右边仍能看见。"""
        self.plan_label.setText(text)
        if hasattr(self, "progress_label") and not self._running:
            self.progress_label.setText(text)

    # ---------- 页面生命周期 ----------
    def on_show(self) -> None:
        """按配置刷新品种名单，保留已经勾选的项；不自动开跑。"""
        self._fill_symbols()

    def _on_prefill_engines(self, event: Any) -> None:
        """因子挖掘页发来状态识别到的引擎：勾上对应策略，不自动开始。"""
        ids = {str(item) for item in (event.data.get("engines") or []) if str(item)}
        if not ids:
            return
        hit = 0
        for row in range(self.engine_list.count()):
            item = self.engine_list.item(row)
            code = str(item.data(Qt.ItemDataRole.UserRole) or "")
            chosen = code in ids
            item.setCheckState(Qt.CheckState.Checked if chosen else Qt.CheckState.Unchecked)
            hit += int(chosen)
        self.status.setText(f"已预填交叉测试引擎 {hit} 个（只勾选，不会自动开始）")
        self.context.emit_log(f"已预填交叉测试引擎 {hit} 个（只勾选，不会自动开始）")
        self._refresh_plan()

    def _on_date_edited(self, _value: Any) -> None:
        """手动改日期就说明要自定义区间，跟着切换预设，并重算预计时间。"""
        if self.date_range.currentText() != "自定义":
            self.date_range.setCurrentText("自定义")
        self._refresh_plan()

    # ---------- 运行 ----------
    @wrap_slot
    def start(self) -> None:
        self.context.emit_log(f"[交叉] start() 被调用，_running={self._running}")
        self._start_inner()

    def _start_inner(self) -> None:
        if self._running:
            return
        engine_codes = _checked_codes(self.engine_list)
        symbol_codes = _checked_codes(self.symbol_list)
        periods = _checked_codes(self.period_list)
        self.context.emit_log(
            f"[交叉] 勾选原始数据: engines={len(engine_codes)}, symbols={len(symbol_codes)}, periods={len(periods)}"
        )
        if not engine_codes:
            warn(self, "还没有策略", "请在「策略」里至少勾一套。")
            return
        if not symbol_codes:
            warn(self, "还没有合约", "请先在「品种」里勾选至少一个合约。")
            return
        if not periods:
            warn(self, "还没有周期", "请在「周期」里至少勾一档。信号和止损用同一个。")
            return
        try:
            start_date, end_date = self._date_range()
        except ValueError as exc:
            error(self, "日期不对", str(exc))
            return

        from src.data.quote_check import normalize_source
        from src.screen.picker import contracts_for_cross, engines_from_codes

        engines = engines_from_codes(engine_codes)
        contracts = contracts_for_cross(symbol_codes)
        self.context.emit_log(
            f"[交叉] engines_from_codes→{[e[0] for e in engines]}, contracts_for_cross→{[c[0] for c in contracts]}"
        )
        if not engines or not contracts:
            error(self, "条件无效", "勾选的策略或合约不在当前可用名单里，请重新勾选。")
            return

        settings: dict[str, Any] = {
            "timeframe": periods[0],
            "trail_timeframe": periods[0],
            "start_date": start_date,
            "end_date": end_date,
            "flatten_at_close": self.flatten.isChecked(),
            "has_flatten": True,
            "fixed_volume": int(self.volume.value()),
            "risk_per_trade_pct": float(self.risk_pct.value()),
            "min_order_interval_sec": int(self.interval.value()),
            "max_orders_per_day": int(self.max_orders.value()),
            "capital": float(self.capital.value()),
        }
        self.context.emit_log(f"[交叉] settings={settings}")
        cfg = self.context.clone_cfg()
        cfg.setdefault("data", {})["source"] = normalize_source(self.source.currentText())
        if self.rollover.isChecked():
            cfg.setdefault("backtest", {})["rollover_main"] = True
        self.context.emit_log("[交叉] cfg source set, about to enter _work...")

        self._running = True
        self._cancel.clear()
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        combo = len(engines) * len(contracts) * len(periods)
        # 把组合数缓存到实例，方便进度/完成阶段引用
        self._combo_total = combo
        self.progress.setValue(0)
        self.progress_label.setText(
            f"共 {combo} 组：{len(engines)} 套策略 × {len(contracts)} 个合约 × {len(periods)} 档周期。正在预取K线…"
        )
        self.status.setText(f"正在交叉匹配，共 {combo} 组，请稍候…")
        # 启动时立刻把条件写到输出框，避免 K线拉取阶段输出框完全静默
        self.output.clear()
        self.output.appendPlainText(
            f"交叉测试启动\n"
            f"  策略 {len(engines)} 套 × 合约 {len(contracts)} 个 × 周期 {len(periods)} 档"
            f" = {combo} 组\n"
            f"  合约: {safe_join(contracts)}\n"
            f"  周期: {', '.join(periods) if periods else '(空)'}\n"
            f"  日期: {start_date or '全部'} ~ {end_date or '全部'}"
        )
        self.context.emit_log(
            f"开始交叉测试：{len(engines)} 套策略 × {len(contracts)} 个合约 × {len(periods)} 个周期 = {combo} 组"
        )

        def _work() -> None:
            self.context.emit_log("[交叉] 后台线程已启动，进入 screen_cross_parallel...")
            try:
                from src.screen.picker import format_report, save_picks, screen_cross_parallel

                self.context.emit_log(f"[交叉] 调用 screen_cross_parallel，universe={contracts}, engines={[e[1] for e in engines]}, periods={periods}")
                result = screen_cross_parallel(
                    cfg,
                    settings,
                    universe=contracts,
                    engines=engines,
                    periods=periods,
                    on_progress=self._progress,
                    cancel=self._cancel.is_set,
                )
                self.context.emit_log(f"[交叉] screen_cross_parallel 返回，rows={len(result.get('rows') or [])}, stopped={result.get('stopped')}")
                text = format_report(result)
                payload = {
                    "baseline": {},
                    "candidates": result.get("candidates") or [],
                    "rows": result.get("rows") or [],
                    "report": text,
                    "ran_at": result.get("ran_at") or "",
                    "volume": result.get("volume") or settings["fixed_volume"],
                    "mode": result.get("mode") or "baseline",
                    "settings": result.get("settings") or {},
                    "skipped_thin": result.get("skipped_thin") or 0,
                }
                save_picks(self.context.root_dir / "data" / "symbol_picks.json", payload)
                self.context.emit_log("[交叉] 结果已保存 symbol_picks.json，投递主线程 _finish")
                self.context.post_to_main(lambda: self._finish(text, result))
            except Exception as exc:  # noqa: BLE001 - 后台异常统一回主线程提示
                import traceback
                tb = traceback.format_exc()
                self.context.emit_log(f"[交叉] 后台异常: {exc}\n{tb}")
                message = str(exc)
                self.context.post_to_main(lambda m=message: self._fail(m))

        threading.Thread(target=_work, name="QtCrossTest", daemon=True).start()

    def _progress(self, index: int, total: int, label: str) -> None:
        """进度只更新状态标签，不逐条写日志。"""
        self.context.post_to_main(lambda i=index, t=total, text=label: self._show_progress(i, t, text))

    def _show_progress(self, index: int, total: int, label: str) -> None:
        if not self._running:
            return
        pct = 1000 if total <= 0 else int(index * 1000 / total)
        self.progress.setValue(pct)
        self.progress_label.setText(
            f"进度 {index}/{total}（{pct / 10:.1f}%）— {label}"
        )
        self.status.setText(f"正在测 {index}/{total}：{label}")
        self.output.appendPlainText(f"[{index}/{total}] {label}")

    def _finish(self, text: str, result: dict[str, Any]) -> None:
        self._running = False
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.progress.setValue(1000)
        rows = result.get("rows") or []
        better = sum(1 for row in rows if str(row.get("picked") or "") == "较好")
        suffix = "（已停止）" if result.get("stopped") else ""
        total = getattr(self, "_combo_total", len(rows))
        self.progress_label.setText(
            f"完成{suffix}：共 {total} 组，跑完 {len(rows)} 组，较好 {better} 组。"
        )
        self.output.setPlainText(text)
        self._last_rows = [dict(row) for row in rows]
        self.status.setText(f"完成{suffix}：{len(rows)} 组，较好 {better} 组。")
        self.context.emit_log(f"交叉测试完成：{len(rows)} 组，较好 {better} 组")

    def _fail(self, message: str) -> None:
        self._running = False
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.progress.setValue(0)
        self.progress_label.setText(f"测试失败：{message[:80]}")
        self.status.setText("测试失败")
        self.output.setPlainText(f"测试失败：\n{message}")
        self.context.emit_log(f"测试失败: {message}")
        error(self, "测试失败", message)

    def stop(self) -> None:
        if not self._running:
            self.status.setText("现在没有在做交叉测试。")
            return
        self._cancel.set()
        self.stop_btn.setEnabled(False)
        self.status.setText("已请求停止，当前组合跑完就停。")
        self.progress_label.setText(self.progress_label.text() + "（停止中…）")
        self.context.emit_log("已请求停止交叉测试")

    # ---------- 页面配置持久化 ----------
    def _page_state_path(self) -> Path:
        return self.context.root_dir / "data" / "cross_test_page_state.json"

    def _collect_page_state(self) -> dict[str, Any]:
        def _checked_items(list_widget) -> list[str]:
            return [
                list_widget.item(i).text()
                for i in range(list_widget.count())
                if list_widget.item(i).checkState() == Qt.Checked
            ]

        return {
            "symbol_items": _checked_items(self.symbol_list),
            "engine_items": _checked_items(self.engine_list),
            "period_items": _checked_items(self.period_list),
            "date_range_preset": self.date_range.currentText(),
            "date_start": self.date_start.date().toString("yyyy-MM-dd"),
            "date_end": self.date_end.date().toString("yyyy-MM-dd"),
            "capital": float(self.capital.value()),
            "volume": int(self.volume.value()),
            "flatten": bool(self.flatten.isChecked()),
            "source": self.source.currentText(),
            "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    def _save_page_state(self) -> None:
        path = self._page_state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            state = self._collect_page_state()
            path.write_text(
                json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            self.status.setText(
                f"✓ 已保存到 {path.name}（{state.get('saved_at', '')}）"
            )
            self.context.emit_log("交叉测试页配置已保存")
        except Exception as exc:  # noqa: BLE001
            from src.qt_ui.helpers import error

            error(self, "保存失败", f"写 {path} 出错：{exc}")

    def _load_page_state(self, show_message: bool = True) -> None:
        """恢复上次保存的页面状态；文件不存在就跳过。"""
        path = self._page_state_path()
        if not path.exists():
            return
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            logger.warning("恢复交叉测试页配置失败（JSON 解析失败）: {}", exc)
            return

        try:
            # 品种勾选
            saved_symbols = set(state.get("symbol_items") or [])
            for i in range(self.symbol_list.count()):
                item = self.symbol_list.item(i)
                item.setCheckState(
                    Qt.Checked if item.text() in saved_symbols else Qt.Unchecked
                )
            # 策略勾选
            saved_engines = set(state.get("engine_items") or [])
            for i in range(self.engine_list.count()):
                item = self.engine_list.item(i)
                item.setCheckState(
                    Qt.Checked if item.text() in saved_engines else Qt.Unchecked
                )
            # 周期勾选
            saved_periods = set(state.get("period_items") or [])
            for i in range(self.period_list.count()):
                item = self.period_list.item(i)
                item.setCheckState(
                    Qt.Checked if item.text() in saved_periods else Qt.Unchecked
                )
            # 日期
            preset = state.get("date_range_preset")
            if preset and self.date_range.findText(preset) >= 0:
                self.date_range.setCurrentText(preset)
            ds = state.get("date_start")
            de = state.get("date_end")
            if ds:
                self.date_start.setDate(QDate.fromString(ds, "yyyy-MM-dd"))
            if de:
                self.date_end.setDate(QDate.fromString(de, "yyyy-MM-dd"))
            # 数值
            if "capital" in state:
                self.capital.setValue(float(state["capital"]))
            if "volume" in state:
                self.volume.setValue(int(state["volume"]))
            if "flatten" in state:
                self.flatten.setChecked(bool(state["flatten"]))
            src_text = state.get("source")
            if src_text and self.source.findText(src_text) >= 0:
                self.source.setCurrentText(src_text)
        except Exception as exc:  # noqa: BLE001
            logger.warning("恢复交叉测试页配置失败（跳过不匹配的字段）: {}", exc)

    # ---------- 最近优化参数验收 / 组合回测 / 导出 ----------
    def _begin_run(self, label: str) -> None:
        self._running = True
        self._cancel.clear()
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.status.setText(label)

    def _end_run(self) -> None:
        self._running = False
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)

    def _recent_optimization(self) -> dict[str, Any] | None:
        """读 data/optimize_last.json 的最近一次优化结果；没有就提示先跑优化页。"""
        import json

        path = self.context.root_dir / "data" / "optimize_last.json"
        if not path.exists():
            warn(self, "还没有优化结果", "请先到「策略优化」页跑完一轮，再回来做多品种验收。")
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            error(self, "优化结果读不出来", str(exc))
            return None
        params = dict(payload.get("best_params") or {})
        engine = str(payload.get("engine") or "").strip()
        if not params or not engine:
            warn(self, "优化结果不完整", "最近一次优化没有留下参数或策略，请重跑一轮。")
            return None
        return payload

    @wrap_slot
    def opt_cross_validate(self) -> None:
        """用最近优化参数在勾选品种上做样本外验收，不重新搜参数。"""
        if self._running:
            info(self, "正在测试", "上一轮还没结束。可以点「停止」。")
            return
        payload = self._recent_optimization()
        if payload is None:
            return
        symbols = _checked_codes(self.symbol_list)
        if not symbols:
            warn(self, "还没有合约", "请先在「品种」里勾选至少一个合约。")
            return
        params = dict(payload.get("best_params") or {})
        engine = str(payload.get("engine") or "")
        start = str(payload.get("start_date") or "")
        end = str(payload.get("end_date") or "")
        cfg = self.context.clone_cfg()
        from src.data.quote_check import normalize_source

        cfg.setdefault("data", {})["source"] = normalize_source(self.source.currentText())
        self._begin_run(f"正在用最近优化参数验收 {len(symbols)} 个合约…")
        self.context.emit_log(f"开始多品种验收：参数来自最近一次策略优化（{engine}），共 {len(symbols)} 个合约")

        def _work() -> None:
            try:
                from src.backtest.optimizer import validate_params_on_symbols

                rows = validate_params_on_symbols(
                    cfg,
                    params=params,
                    engine=engine,
                    symbols=symbols,
                    start_date=start or None,
                    end_date=end or None,
                )
                text = self._format_accept(rows, engine, str(payload.get("start_date") or ""), end)
                self.context.post_to_main(lambda: self._finish_accept(text, rows))
            except Exception as exc:  # noqa: BLE001 - 后台异常统一回主线程提示
                message = str(exc)
                self.context.post_to_main(lambda m=message: self._fail(m))

        threading.Thread(target=_work, name="QtCrossAccept", daemon=True).start()

    def _format_accept(
        self,
        rows: list[dict[str, Any]],
        engine: str,
        start: str,
        end: str,
    ) -> str:
        span = f"{start or '不限'} ~ {end or '不限'}"
        lines = [
            f"多品种验收  参数来自最近一次策略优化（{engine}）· 区间 {span}",
            "品种 | 笔数 | 胜率 | 盈利因子 | 平均R | 累计R | 净盈亏 | 最大回撤 | 说明",
        ]
        for row in rows:
            err = str(row.get("error") or "")
            trades = int(row.get("trades") or 0)
            lines.append(
                " | ".join(
                    [
                        str(row.get("symbol") or ""),
                        "—" if err else str(trades),
                        "—" if err else f"{_as_float(row.get('win_rate'), 0.0):.0%}",
                        "—" if err else f"{_as_float(row.get('profit_factor'), 0.0):.2f}",
                        "—" if err else f"{_as_float(row.get('avg_r'), 0.0):+.2f}",
                        "—" if err else f"{_as_float(row.get('total_r'), 0.0):+.2f}",
                        "—" if err else f"{_as_float(row.get('net_pnl'), 0.0):,.0f}",
                        "—" if err else f"{_as_float(row.get('max_drawdown'), 0.0):,.0f}",
                        err or "已测",
                    ]
                )
            )
        lines.append("")
        lines.append("各品种成绩已列出。要不要写入配置，仍以策略优化页的检验结论为准。")
        return "\n".join(lines)

    def _finish_accept(self, text: str, rows: list[dict[str, Any]]) -> None:
        self._end_run()
        self._last_rows = [dict(row) for row in rows]
        self.output.setPlainText(text)
        self.status.setText(f"多品种验收完成：{len(rows)} 个合约。")
        self.context.emit_log(f"多品种验收完成：{len(rows)} 个合约")

    def export_cross(self) -> None:
        """把最近一轮交叉测试追加到统一 Excel 的「交叉测试」表，不盖掉以前的轮次。"""
        report = self.context.root_dir / "data" / "symbol_picks.json"
        if not report.exists():
            warn(self, "还不能导出", "请先点「开始交叉测试」，跑完后再导出。")
            return
        from src.export.book import default_workbook_path

        default_path = default_workbook_path(self.context.root_dir)
        path, _picked = QFileDialog.getSaveFileName(
            self,
            "导出交叉测试到统一 Excel",
            str(default_path),
            "Excel 文件 (*.xlsx)",
        )
        if not path:
            return
        try:
            from src.export.bundle import export_cross as export_cross_book

            out, added, total = export_cross_book(self.context.root_dir, path)
        except ValueError as exc:
            warn(self, "还不能导出", str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - 导出失败只提示
            error(self, "导出失败", str(exc))
            return
        from src.screen.picker import clear_saved_picks

        try:
            clear_saved_picks(report)
        except OSError:
            pass
        self.output.setPlainText("结果已导出，界面上的表已清空。要再看，打开导出的 Excel。")
        self.status.setText(f"已导出：新增 {added} 行，表里共 {total} 行。")
        self.context.emit_log(f"交叉测试已导出到 {out}，新增 {added} 行，共 {total} 行")
        info(
            self,
            "已导出",
            f"已追加到工作表「交叉测试」。\n这次新增 {added} 行，表里共 {total} 行。\n\n文件：\n{out}",
        )

    # ---------- 双击看K线 ----------
    def _on_result_double_clicked(self, line_no: int) -> None:
        block = self.output.document().findBlockByNumber(line_no)
        text = block.text() if block.isValid() else ""
        if not text.strip():
            return
        rows = [row for row in self._last_rows if str(row.get("symbol") or "") and str(row.get("symbol")) in text]
        symbol = str(rows[0].get("symbol")) if rows else ""
        period = str(rows[0].get("timeframe") or "") if rows else ""
        if not symbol:
            for code in _checked_codes(self.symbol_list):
                if code and code.lower() in text.lower():
                    symbol = code
                    break
        if not period:
            periods = _checked_codes(self.period_list)
            period = periods[0] if periods else self._default_period()
        if not symbol:
            self.status.setText("这一行没有识别出合约，双击带合约代码的行试试。")
            return
        from src.qt_ui.widgets.kline_dialog import open_kline_dialog

        cfg = self.context.clone_cfg()
        cfg.setdefault("_project_root", str(self.context.root_dir))
        open_kline_dialog(self, cfg, symbol, period, self.context.post_to_main)

    # ---------- 工具 ----------
    def _date_range(self) -> tuple[str, str]:
        """把「日期」选项换成起止日期；非自定义时忽略两个日期框。"""
        preset = self.date_range.currentText()
        if preset == "自定义":
            start = _date_text(self.date_start)
            end = _date_text(self.date_end)
            if start and end and start > end:
                raise ValueError("开始日期不能晚于结束日期。")
            return start, end
        if preset in RECENT_DAYS:
            from src.utils.trading_day import futures_trading_day

            today = futures_trading_day()
            return (today - timedelta(days=RECENT_DAYS[preset])).isoformat(), today.isoformat()
        return "", ""
