"""历史回测页：条件、成交模拟、开仓限制、策略评估与结果。"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from datetime import date, datetime
from pathlib import Path
import json
from typing import Any, Callable

from loguru import logger
from PySide6.QtCore import QDate, QSize, Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.models.catalog import engine_choices, period_combo, read_period, universe_symbols
from src.qt_ui.widgets.card import Card
from src.qt_ui.widgets.dialogs import confirm, error, info, warn, wrap_slot


def symbols_from_cfg(cfg: dict[str, Any]) -> list[str]:
    strategy = cfg.get("strategy") or {}
    legs = strategy.get("legs") or []
    symbols = [str(item.get("symbol") or "") for item in legs if isinstance(item, dict)]
    symbols = [item for item in symbols if item]
    if not symbols:
        symbols = [str(item) for item in (strategy.get("symbols") or [])]
    # 全局可选合约 = 配置里已有的合约 + 「品种与合约.xlsx」启用=是的合约。
    for item in universe_symbols(cfg):
        if item not in symbols:
            symbols.append(item)
    return symbols


def date_edit(default: QDate) -> QDateEdit:
    """回测/优化用日期选择器：点日历选，不允许选到未来。"""
    edit = QDateEdit()
    edit.setCalendarPopup(True)
    edit.setDisplayFormat("yyyy-MM-dd")
    edit.setMinimumDate(QDate(1900, 1, 1))
    edit.setMaximumDate(QDate.currentDate())
    edit.setDate(default)
    return edit


def date_text(edit: QDateEdit) -> str:
    return edit.date().toString("yyyy-MM-dd")


def _fit_combo_width(box: QComboBox, *, pad: int = 40) -> None:
    """
    下拉框宽度刚好包住最长选项（含箭头），不撑满、也不截字。
    原理：用字体量每条文字宽度，再加一点边距；设成 Fixed，避免被布局拉长。
    """
    box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
    box.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    fm = box.fontMetrics()
    widest = fm.horizontalAdvance(box.currentText() or "")
    for i in range(box.count()):
        widest = max(widest, fm.horizontalAdvance(box.itemText(i)))
    box.setFixedWidth(max(widest + pad, 72))


def _report_checkbox_style() -> str:
    """
    历史报告勾选框样式：白底、深色边框；选中后黑勾。
    原理：用主题目录里的两张 SVG 当 indicator 图，盖过暗色主题默认几乎看不见的勾选框。
    """
    theme = Path(__file__).resolve().parent.parent / "theme"
    unchecked = (theme / "checkbox_unchecked.svg").as_posix()
    checked = (theme / "checkbox_checked.svg").as_posix()
    return (
        "QCheckBox { background: transparent; spacing: 0px; }"
        "QCheckBox::indicator {"
        "  width: 15px; height: 15px;"
        "  border: none;"
        f"  image: url({unchecked});"
        "}"
        "QCheckBox::indicator:unchecked {"
        f"  image: url({unchecked});"
        "}"
        "QCheckBox::indicator:checked {"
        f"  image: url({checked});"
        "}"
    )


def _make_report_checkbox(*, exp_id: str, checked: bool) -> QWidget:
    """居中放一个白底黑勾复选框；实验编号记在 property 里供批量删除读取。"""
    box = QCheckBox()
    box.setChecked(checked)
    box.setProperty("exp_id", exp_id)
    box.setCursor(Qt.CursorShape.PointingHandCursor)
    box.setStyleSheet(_report_checkbox_style())
    cell = QWidget()
    lay = QHBoxLayout(cell)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lay.addWidget(box)
    return cell


def extend_end_for_night(end: str, cfg: dict[str, Any]) -> str:
    """勾了「含当晚夜盘」：结束日只算到 20:59，当晚 21:00 起的夜盘属于下一交易日。"""
    from src.utils.holidays import calendar_from_config
    from src.utils.trading_day import next_trading_day

    try:
        calendar = calendar_from_config(cfg, cfg.get("_project_root"))
        return next_trading_day(end, calendar=calendar).isoformat()
    except Exception as exc:  # noqa: BLE001 - 日历异常时保持原结束日，不拦回测
        logger.warning("含当晚夜盘推算失败，沿用原结束日 {}: {}", end, exc)
        return end


# 这些策略除了总开关，自己那一节也要跟着收盘清仓，避免仍到点强平。
FLATTEN_NESTED_SECTIONS = {
    "multi_factor": "multi_factor",
    "multi": "multi_factor",
    "cta": "multi_factor",
    "bollinger": "bollinger",
    "boll": "bollinger",
    "sar_trend": "sar_trend",
    "sar": "sar_trend",
    "parabolic_sar": "sar_trend",
}


def exchange_limits_enabled(backtest: dict[str, Any] | None) -> bool:
    """读「用 K 线自带涨跌停价」开关。没写就是关，避免旧配置突然改成交。"""
    from src.strategy.types import config_flag

    box = backtest if isinstance(backtest, dict) else {}
    liquidity = box.get("liquidity") if isinstance(box.get("liquidity"), dict) else {}
    return config_flag(liquidity.get("use_exchange_limits"), default=False)


def apply_run_switches(
    cfg: dict[str, Any],
    *,
    flatten_at_close: bool,
    chain_capital: bool = False,
    fill_on_next_open: bool = True,
    mirror_live_gates: bool = False,
    slippage_ticks: float = 1.0,
    use_exchange_limits: bool | None = None,
    use_kelly: bool | None = None,
) -> None:
    """收盘清仓、真实账户口径与成交模拟只写进本次回测/优化副本，不改交易配置。

    use_exchange_limits 不传时，保留配置里原来的涨跌停开关。
    界面勾选会传 True 或 False，只改这一次副本里的 backtest.liquidity。
    """
    strategy = cfg.setdefault("strategy", {})
    strategy["flatten_at_close"] = flatten_at_close
    section = FLATTEN_NESTED_SECTIONS.get(str(strategy.get("engine") or ""))
    if section:
        box = strategy.setdefault(section, {})
        if isinstance(box, dict):
            box["flatten_at_close"] = flatten_at_close
    backtest = cfg.setdefault("backtest", {})
    backtest["chain_capital"] = chain_capital
    backtest["fill_on_next_open"] = fill_on_next_open
    backtest["mirror_live_gates"] = mirror_live_gates
    backtest["slippage_ticks"] = float(slippage_ticks)
    if use_kelly is not None:
        backtest["use_kelly"] = bool(use_kelly)
    # 不传就不动原来的流动性设置，避免把「一字板、成交量上限」清掉。
    if use_exchange_limits is not None:
        liquidity = backtest.get("liquidity")
        if not isinstance(liquidity, dict):
            liquidity = {}
            backtest["liquidity"] = liquidity
        liquidity["use_exchange_limits"] = bool(use_exchange_limits)



def apply_sizing_switches(
    cfg: dict[str, Any],
    *,
    vol_margin_budget: bool,
) -> None:
    """按波动分保证金只写进本次回测或优化副本，不改交易配置。

    实盘手数读的是「风控管理」保存进配置文件的那个开关。
    研究页勾上只影响这一次计算，不会把实盘开关打开。
    不勾则这次副本写成关，就算配置文件里曾经打开，这一次也不跟着少占。
    """
    risk = cfg.get("risk")
    if not isinstance(risk, dict):
        risk = {}
        cfg["risk"] = risk
    # 只改这一个键，每笔风险、仓位上限、固定手数都留着。
    risk["vol_margin_budget"] = bool(vol_margin_budget)


def _leg_scope(cfg: dict[str, Any], symbol: str) -> dict[str, str]:
    """按合约取「策略腿」里的引擎与周期；没匹配到腿就用第一条腿，再退回全局模板。"""
    strategy = cfg.get("strategy") or {}
    leg = None
    try:
        from src.strategy.leg_config import legs_for_symbol, parse_legs

        leg = legs_for_symbol(cfg, symbol)
        if leg is None:
            legs = parse_legs(cfg)
            leg = legs[0] if legs else None
    except Exception:  # noqa: BLE001 - 配置结构异常时退回全局，不拦回填
        leg = None
    if leg:
        return {
            "engine": str(leg.get("engine") or strategy.get("engine") or ""),
            "timeframe": str(leg.get("timeframe") or strategy.get("timeframe") or "15"),
            "trail_timeframe": str(
                leg.get("trail_timeframe") or leg.get("timeframe") or "15"
            ),
        }
    return {
        "engine": str(strategy.get("engine") or ""),
        "timeframe": str(strategy.get("timeframe") or "15"),
        "trail_timeframe": str(strategy.get("trail_timeframe") or "15"),
    }


def sync_after_config_write(window: Any) -> str:
    """配置落盘后，让没有未保存改动的「交易配置」「策略腿」页跟着重新读。

    返回没能自动刷新的页名（有未保存改动时不动它们，避免把用户正在改的内容覆盖掉）。
    """
    if window is None:
        return ""
    blocked: list[str] = []
    pages = getattr(window, "_pages", {})
    for key, name in (("config", "交易配置"), ("strategy_legs", "策略腿")):
        page = pages.get(key)
        if page is None:
            continue
        if bool(getattr(page, "_dirty", False)):
            blocked.append(name)
            continue
        try:
            page.reload()
        except Exception:  # noqa: BLE001 - 刷新失败只提示，不影响已经保存的配置
            blocked.append(name)
    return "、".join(blocked)


def leg_from_report_bundle(bundle: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """从回测归档的配置快照里取出跟这份报告对应的那条策略腿。

    取腿的规则放在 src/strategy/leg_config.leg_from_bundle（不依赖 Qt），
    AI 分析页做代码级审查时也调用同一个实现，避免两处挑腿规则跑偏。
    """
    from src.strategy.leg_config import leg_from_bundle

    return leg_from_bundle(bundle)


class _OfatNameLabel(QLabel):
    """变量名。点名字和点左边的勾选框效果一样。"""

    def __init__(self, text: str, checkbox: QCheckBox) -> None:
        super().__init__(text)
        self._checkbox = checkbox
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._checkbox.toggle()
            return
        super().mousePressEvent(event)


class BacktestPanel(QWidget):
    """单品种/换月历史回测，条件与结果对齐旧版历史回测页。"""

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
        self._table_busy = False
        self._loaded = False
        # 本次回测套用的智能风控方案（没选用时为 None），用于日志摘要。
        self._last_smart_plan: Any = None
        # 策略编辑器借本页条件跑「规则回测」时，结果走回调，不写本页结果框。
        self._done_hook: Callable[[str], None] | None = None
        self._build_ui()
        self.context.bridge.task_done.connect(self._on_task_done)

    # ---------- 界面 ----------
    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        left = QScrollArea()
        left.setWidgetResizable(True)
        left.setFrameShape(QFrame.NoFrame)
        left.setMinimumWidth(400)
        left_content = QWidget()
        left_box = QVBoxLayout(left_content)
        left_box.setContentsMargins(0, 0, 8, 0)
        left_box.setSpacing(10)
        left_box.addWidget(self._build_condition_card())
        left_box.addWidget(self._build_table_card())
        left_box.addWidget(self._build_fill_card())
        left_box.addWidget(self._build_limits_card())
        left_box.addWidget(self._build_eval_card())
        left_box.addWidget(self._build_actions())
        left_box.addStretch(1)
        left.setWidget(left_content)

        result_card = Card(
            "历史回测结果",
            "最近一次在 data/backtest_last.json；历史全文与当时配置可点「查看历史报告」",
        )
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setPlaceholderText("点「开始历史回测」后在这里显示绩效、评估与成交明细")
        result_card.body().addWidget(self.output, 1)

        # 用 QSplitter 组合左右分栏（用户可拖动中间分隔线）
        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(left)
        splitter.addWidget(result_card)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([480, 720])
        root.addWidget(splitter, 1)

    def _build_condition_card(self) -> Card:
        card = Card("回测条件", "按策略腿参数跑；没匹配到腿时用组合默认模板")
        form = _form()
        self.engine = QComboBox()
        for label, code in engine_choices():
            self.engine.addItem(label, code)
        form.add("策略引擎", self.engine)

        self.source = QComboBox()
        from src.data.quote_check import BACKTEST_SOURCE_LABELS

        self.source.addItems(list(BACKTEST_SOURCE_LABELS))
        self.source.currentTextChanged.connect(self._refresh_source_hint)
        form.add("行情数据源", self.source)
        self.source_hint = QLabel("")
        self.source_hint.setObjectName("CardNote")
        self.source_hint.setWordWrap(True)
        form.add_full(self.source_hint)

        self.symbol = QComboBox()
        self.symbol.setEditable(True)
        form.add("回测品种", self.symbol, "下拉读取「品种与合约.xlsx」启用=是的合约，也可手填；改表后点下面「按配置页重新填入」同步")

        self.timeframe = period_combo("15")
        form.add("信号周期", self.timeframe)
        self.trail = period_combo("15")
        form.add("止损周期", self.trail)

        self.range = QComboBox()
        self.range.addItems(["全部可用", "最近3天", "最近7天", "最近14天", "自定义"])
        form.add("时间段", self.range)

        today = QDate.currentDate()
        self.start = date_edit(QDate(today.year(), 1, 1))
        form.add("开始日期", self.start, "点日历选择，默认当年1月1日")
        self.end = date_edit(today)
        form.add("结束日期", self.end, "点日历选择，默认今天；只算到当天 20:59")

        self.include_night = QCheckBox("含当晚夜盘（结束日推到下一交易日）")
        form.add("夜盘", self.include_night, "把结束日当晚 21:00 起的夜盘算进来")
        self.flatten = QCheckBox("到点强平，仓不留过收盘")
        form.add("收盘清仓", self.flatten, "开=到清仓时刻强平；关=仓可以隔夜")
        self.rollover = QCheckBox("按主力合约换月连续回测")
        form.add(
            "主力换月",
            self.rollover,
            "换月日仍用旧合约，次日切新主力。旧仓收盘平掉，新主力按名义市值把原方向开回去，止损按价差平移",
        )
        self.chain = QCheckBox("手数跟着账户剩余权益走")
        form.add("真实账户口径", self.chain, "开=上一段权益接到下一段；关=每笔都按同一份起始资金")
        card.body().addWidget(form)
        return card

    def _build_table_card(self) -> Card:
        card = Card("主力合约表", "按「主力时段」分段回测时用它决定换月日")
        row = QHBoxLayout()
        self.table_btn = QPushButton("更新主力合约表")
        self.table_btn.clicked.connect(self._update_main_table)
        row.addWidget(self.table_btn)
        self.table_open_btn = QPushButton("打开表格")
        self.table_open_btn.setObjectName("Ghost")
        self.table_open_btn.clicked.connect(self._open_main_table)
        row.addWidget(self.table_open_btn)
        row.addStretch(1)
        card.body().addLayout(row)
        self.table_state = QLabel("")
        self.table_state.setObjectName("CardNote")
        card.body().addWidget(self.table_state)
        return card

    def _build_fill_card(self) -> Card:
        card = Card("成交模拟", "只影响这一次回测副本，不改磁盘配置")
        form = _form()
        self.fill_next_open = QCheckBox("信号那根收盘确认，下一根开盘价成交")
        form.add("下一根开盘", self.fill_next_open, "关=按信号那根收盘价成交，容易偏乐观")
        self.mirror = QCheckBox("过期K、追价过大的根放弃开仓")
        form.add("实盘镜像闸门", self.mirror, "和实盘一样，过期K或滑点过大就不开这一根")
        # 默认不勾。勾上只拦「K 线自己写了涨跌停价、并且开仓价打穿」的情况，不改实盘报价。
        self.exchange_limits = QCheckBox("这根K线自己带了涨跌停价时，打穿不开仓")
        form.add(
            "交易所涨跌停价",
            self.exchange_limits,
            "默认关，仍用一字板。打开后没有涨跌停价就仍用一字板。",
        )
        self.slippage = QDoubleSpinBox()
        self.slippage.setRange(0.0, 1000.0)
        self.slippage.setDecimals(1)
        self.slippage.setSingleStep(0.5)
        self.slippage.setSuffix(" 跳")
        form.add("滑点", self.slippage, "0=不加滑点；每跳价格优先用品种表的「每跳价格」")
        card.body().addWidget(form)
        row = QHBoxLayout()
        hint_btn = QPushButton("用实盘滑点建议填入")
        hint_btn.setObjectName("Ghost")
        hint_btn.clicked.connect(self._apply_slippage_hint)
        row.addWidget(hint_btn)
        row.addStretch(1)
        card.body().addLayout(row)
        note = QLabel(
            "从成交滑点记录算出建议跳数（不利方向绝对值的 70 分位），点一下才填入，不会自动改配置。"
            "没有真实成交时不要用。打开镜像闸门后，复盘页「生成复盘」报告里的「今日一致性」可做同日对照。"
        )
        note.setObjectName("CardNote")
        note.setWordWrap(True)
        card.body().addWidget(note)
        return card

    def _build_limits_card(self) -> Card:
        card = Card(
            "开仓和止损限制",
            "回测只认本页数字，不自动跟「风控管理」页同步。"
            "在风控页改完后，请点「按配置页重新填入」再跑。"
            "启用限制后走与实盘同一套算仓/日亏/间隔；关掉则固定 1 手。",
        )
        form = _form()
        self.limits_on = QCheckBox("启用开仓限制")
        form.add("启用限制", self.limits_on, "关掉后固定 1 手，不算每笔风险%")
        self.smart_scheme = QComboBox()
        self.smart_scheme.addItem("当前页面（不用智能方案）", "")
        from src.risk.smart_risk import list_profiles

        for prof in list_profiles():
            self.smart_scheme.addItem(
                f"智能风控·{prof.label}（回撤目标{prof.target_dd_pct:g}%）", prof.key
            )
        self.smart_scheme.setToolTip(
            "选一档后，本次回测会用该档智能风控方案覆盖本页的每笔风险%、热度、日亏、"
            "回撤降仓和单笔手数上限（只影响本次回测副本，不改实盘配置）。"
            "权益取本页「账户权益」；方案在开跑时按启用策略腿与本地K线现算。"
        )
        form.add(
            "智能风控方案",
            self.smart_scheme,
            "只影响这一次回测；想先看方案或跑对比，到「风控管理 → 智能风控」",
        )
        self.sizing = QComboBox()
        self.sizing.addItem("按风险比例", "risk_pct")
        self.sizing.addItem("固定手数", "fixed")
        self.sizing.setEnabled(False)
        form.add(
            "仓位模式",
            self.sizing,
            "有止损时：fixed=最多开固定手数，仍先按每笔风险%算再取小。"
            "无止损策略（如多因子投票）：选固定手数才能开仓；选风险%会因算不出手数而不开。"
            "交叉测试默认按固定手数对照，和本页「风险%」口径不同。",
        )
        self.capital = QDoubleSpinBox()
        self.capital.setRange(0.0, 1e9)
        # 旧版权益可填 41857.8 这类小数，不能用整数框四舍五入。
        self.capital.setDecimals(2)
        self.capital.setGroupSeparatorShown(True)
        form.add("账户权益(元)", self.capital, "可改成准备投入的资金；点「按配置页重新填入」抄回当前余额")
        self.risk_pct = _spin(
            form,
            "每笔风险%",
            0.0,
            100.0,
            2,
            "本页这项才进回测；风控页改了必须点「按配置页重新填入」",
        )
        self.margin_usage = _spin(form, "仓位上限%", 0.0, 100.0, 1, "跟配置页一致；权益×此比例内交保证金")
        # 实盘开关在风控管理页。这里只决定这一次回测算不算这两层，不写配置文件。
        self.use_kelly = QCheckBox("回测启用凯利动态仓位")
        form.add(
            "凯利公式",
            self.use_kelly,
            "只影响本次回测。不勾：按本页仓位模式和每笔风险%算；"
            "勾上：按回测已平仓样本动态算凯利风险%（仍受凯利风险下限和单笔风险上限约束）。",
        )
        self.vol_margin_budget = QCheckBox("两个以上品种时，波动大的少占保证金")
        form.add(
            "按波动分保证金",
            self.vol_margin_budget,
            "只影响这一次。单品种手数不变。不改实盘。",
        )
        self.volume_ro = _int_spin(form, "固定手数", 1, 1000, "跟配置页一致")
        self.min_volume = _int_spin(form, "最少手数", 1, 1000, "跟配置文件 risk.min_volume 一致")
        self.max_loss = _spin(
            form,
            "日最大亏损(元)",
            0.0,
            1e9,
            2,
            "对应风控页 Layer1「单日最大亏损」；0=不限",
        )
        self.interval = _int_spin(
            form, "开盘最小间隔秒", 0, 86400, "对应风控页 Layer1「下单最小间隔」"
        )
        self.max_orders = _int_spin(
            form, "每天最多开仓", 1, 10000, "对应风控页 Layer1「每日最多开仓」；0 在风控页表示不限"
        )
        card.body().addWidget(form)
        row = QHBoxLayout()
        copy_btn = QPushButton("按配置页重新填入")
        copy_btn.setObjectName("Ghost")
        copy_btn.setToolTip("把风控管理/配置里正在用的权益、每笔风险%、日亏等抄到本页")
        copy_btn.clicked.connect(self._copy_from_config)
        row.addWidget(copy_btn)
        write_btn = QPushButton("把本页参数写入配置页")
        write_btn.setObjectName("Ghost")
        write_btn.clicked.connect(self._write_to_config)
        row.addWidget(write_btn)
        row.addStretch(1)
        card.body().addLayout(row)
        return card

    def _build_eval_card(self) -> Card:
        card = Card("策略评估", "阈值默认来自 docs/策略评估标准/评估指标.md")
        form = _form()
        self.ev_enabled = QCheckBox("回测完成后给通过/观察/淘汰结论")
        form.add("启用评估", self.ev_enabled)
        self.ev_stress = QCheckBox("再跑滑点 +1 跳与参数扰动 10%")
        form.add("压力测试", self.ev_stress)
        self.ev_gate = QCheckBox("优化碰到红线时不写入参数")
        form.add("优化闸门", self.ev_gate)

        self.ev_pf = _spin(form, "最低盈利因子", 0.0, 10.0, 2, "默认1.3；低于它是红线")
        self.ev_r = _spin(form, "最低收益期望", -1.0, 5.0, 3, "默认0.12；低于它只给观察")
        self.ev_calmar = _spin(form, "最低卡尔玛", 0.0, 20.0, 2, "默认1.0；低于0.8是红线")
        self.ev_dd = _spin(form, "最大回撤(小数)", 0.0, 1.0, 3, "默认0.15=15%；超过0.20是红线")
        self.ev_trades = _int_spin(form, "样本参考线(笔)", 0, 100000, "默认150；低于它只提示")
        self.ev_observe = _int_spin(form, "样本观察线(笔)", 0, 100000, "默认100；低于它提示样本偏少")
        self.ev_streak = _int_spin(form, "最大连亏(笔)", 0, 1000, "默认8；超过只给观察")
        card.body().addWidget(form)
        return card

    def _build_actions(self) -> QWidget:
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.run_btn = QPushButton("开始历史回测")
        self.run_btn.setObjectName("Primary")
        self.run_btn.clicked.connect(self.run)
        layout.addWidget(self.run_btn)
        self.status = QLabel("")
        self.status.setObjectName("CardNote")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        row0 = QHBoxLayout()
        save_btn = QPushButton("保存当前页配置")
        save_btn.setObjectName("Ghost")
        save_btn.clicked.connect(self._save_page_state)
        row0.addWidget(save_btn)
        load_btn = QPushButton("加载已保存")
        load_btn.setObjectName("Ghost")
        load_btn.clicked.connect(self._load_page_state)
        row0.addWidget(load_btn)
        row0.addStretch(1)
        layout.addLayout(row0)

        row1 = QHBoxLayout()
        for text, slot in (
            ("1 分钟/Tick 复核", self._minute_review),
            ("滑点灵敏度", self._slippage_scan),
            ("导出本次历史回测", self._export_backtest),
            ("查看历史报告", self._browse_backtest_reports),
        ):
            btn = QPushButton(text)
            btn.setObjectName("Ghost")
            btn.clicked.connect(slot)
            row1.addWidget(btn)
        layout.addLayout(row1)
        row2 = QHBoxLayout()
        for text, slot in (
            ("画出因子衰减图", self._factor_decay),
            ("把条件同步到「策略优化」页", self._sync_to_optimize),
        ):
            btn = QPushButton(text)
            btn.setObjectName("Ghost")
            btn.clicked.connect(slot)
            row2.addWidget(btn)
        layout.addLayout(row2)
        row3 = QHBoxLayout()
        for text, slot in (
            ("控制变量对照", self._ofat_scan),
            ("导出控制变量对照", self._export_ofat),
        ):
            btn = QPushButton(text)
            btn.setObjectName("Ghost")
            btn.clicked.connect(slot)
            row3.addWidget(btn)
        tip = QLabel("一次只改一个条件，连跑多轮完整历史回测并对比报告（不是交叉测试）。")
        tip.setObjectName("CardNote")
        tip.setWordWrap(True)
        layout.addLayout(row3)
        layout.addWidget(tip)
        return box

    # ---------- 数据 ----------
    def on_show(self) -> None:
        self._refresh_symbols()
        self._refresh_table_state()
        if not self._loaded:
            # 有用户保存过的页面配置就用它，否则按配置页抄一份。
            if self._page_state_path().exists():
                self._load_page_state(show_message=False)
            else:
                self._load_from_cfg()
            self._loaded = True
        # 结束日期跟随当前交易日——page state 里存的旧日期不可信
        from src.utils.trading_day import futures_trading_day
        today = futures_trading_day()
        self.end.setDate(QDate(today.year, today.month, today.day))

    def _refresh_symbols(self) -> None:
        symbols = symbols_from_cfg(self.context.cfg)
        current = self.symbol.currentText().strip()
        self.symbol.clear()
        self.symbol.addItems(symbols)
        if current:
            self.symbol.setCurrentText(current)
        elif symbols:
            self.symbol.setCurrentIndex(0)

    def _load_from_cfg(self) -> None:
        cfg = self.context.cfg
        strategy = cfg.get("strategy") or {}
        backtest = cfg.get("backtest") or {}
        risk = cfg.get("risk") or {}
        symbol = self.symbol.currentText().strip()

        # 配置页已拆成「交易配置 + 策略腿」：引擎与周期按这条腿读，没腿才用全局模板。
        scope = _leg_scope(cfg, symbol)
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
        self.use_kelly.setChecked(bool(backtest.get("use_kelly", False)))
        self.fill_next_open.setChecked(bool(backtest.get("fill_on_next_open", True)))
        # 研究页默认打开镜像闸门（配置没写时勾上）；挂机配置显式写 false 仍会关掉。
        self.mirror.setChecked(bool(backtest.get("mirror_live_gates", True)))
        self.exchange_limits.setChecked(exchange_limits_enabled(backtest))
        self.slippage.setValue(_as_float(backtest.get("slippage_ticks"), 1.0))
        from src.risk.margin_budget import budget_enabled

        # 配置里没写这个键时就是关，避免旧页面一打开就少占保证金。
        self.vol_margin_budget.setChecked(budget_enabled(cfg))

        self.limits_on.setChecked(bool(risk.get("apply_limits", True)))
        self.capital.setValue(_as_float(risk.get("capital"), 100000.0))
        index = self.sizing.findData(str(risk.get("sizing_mode") or "risk_pct"))
        self.sizing.setCurrentIndex(max(0, index))

        from src.backtest.evaluation import EvaluationThresholds

        thresholds = EvaluationThresholds.from_cfg(cfg)
        self.ev_enabled.setChecked(thresholds.enabled)
        self.ev_stress.setChecked(thresholds.stress_on_backtest)
        self.ev_gate.setChecked(thresholds.gate_on_optimize)
        self.ev_pf.setValue(thresholds.profit_factor_min)
        self.ev_r.setValue(thresholds.r_expect_min)
        self.ev_calmar.setValue(thresholds.calmar_min)
        self.ev_dd.setValue(thresholds.max_drawdown_pct)
        self.ev_trades.setValue(thresholds.trades_min)
        self.ev_observe.setValue(thresholds.trades_observe)
        self.ev_streak.setValue(thresholds.max_consecutive_losses)
        self._refresh_limits_display()
        self._refresh_source_hint()

    def _refresh_limits_display(self) -> None:
        """开仓限制的默认值来自配置页；改这里只影响本次回测。

        日亏/间隔/次数优先读 risk.leg.default（风控页 Layer 1），
        旧配置才落在 risk 根上；只读根键会在「按配置页重新填入」时变成 0。
        """
        from src.risk.limits_view import RiskLimitsView

        risk = self.context.cfg.get("risk") or {}
        if not isinstance(risk, dict):
            risk = {}
        trade = self.context.cfg.get("trade") or {}
        self.risk_pct.setValue(_as_float(risk.get("risk_per_trade_pct"), 0.0))
        self.margin_usage.setValue(_as_float(risk.get("margin_usage_pct"), 0.0))
        self.volume_ro.setValue(int(_as_float(trade.get("volume"), 1)))
        self.min_volume.setValue(int(_as_float(risk.get("min_volume"), 1)))
        limits = RiskLimitsView.from_risk(risk)
        self.max_loss.setValue(_as_float(limits.max_daily_loss, 0.0))
        self.interval.setValue(int(_as_float(limits.min_order_interval_sec, 0)))
        self.max_orders.setValue(max(1, int(_as_float(limits.max_orders_per_day, 1))))

    def _copy_from_config(self) -> None:
        """从当前配置抄一份到本页；引擎与周期按所选合约的策略腿，不改磁盘。"""
        self._refresh_symbols()
        self._load_from_cfg()
        scope = _leg_scope(self.context.cfg, self.symbol.currentText().strip())
        self.context.emit_log(
            "已按配置页重新填入历史回测条件："
            f"{self.symbol.currentText().strip()} 用 {scope['engine']} "
            f"{scope['timeframe']}/{scope['trail_timeframe']} 周期"
        )

    def _select_source(self, code: str) -> None:
        from src.data.quote_check import normalize_source

        want = normalize_source(code)
        for index in range(self.source.count()):
            if normalize_source(self.source.itemText(index)) == want:
                self.source.setCurrentIndex(index)
                return
        self.source.setCurrentIndex(0)

    def _refresh_source_hint(self) -> None:
        from src.data.quote_check import is_ths_source

        if is_ths_source(self.source.currentText()):
            self.source_hint.setText(
                "同花顺图：只用已经点「从同花顺图读取K线」存进本地的那一份，不会抢鼠标；没有库存请先读图。"
            )
        else:
            self.source_hint.setText("")

    def _main_table_path(self) -> Path:
        from src.backtest.rollover import resolve_main_table

        found = resolve_main_table({"_project_root": str(self.context.root_dir)})
        return found if found else (self.context.root_dir / "config" / "主力合约表.xlsx")

    def _refresh_table_state(self) -> None:
        path = self._main_table_path()
        if path.exists():
            stamp = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            self.table_state.setText(f"更新于 {stamp}")
        else:
            self.table_state.setText("还没有表，点「更新主力合约表」生成")

    # ---------- 组装本次回测 cfg ----------
    def _prepare(
        self, engine_override: str | None = None
    ) -> tuple[dict[str, Any], str, str, str, str] | None:
        symbol = self.symbol.currentText().strip()
        if not symbol:
            warn(self, "还没有品种", "请先填写要回测的合约，例如 fu2701。")
            return None
        cfg = self.context.clone_cfg()
        strategy = cfg.setdefault("strategy", {})
        engine = str(self.engine.currentData() or strategy.get("engine") or "")
        if engine_override:
            # 策略编辑器用：临时换成正在编辑的规则，不改页面下拉。
            engine = engine_override
        if engine:
            strategy["engine"] = engine
        from src.data.quote_check import normalize_source

        cfg.setdefault("data", {})["source"] = normalize_source(self.source.currentText())
        strategy["timeframe"] = read_period(self.timeframe)
        strategy["trail_timeframe"] = read_period(self.trail)
        strategy["symbols"] = [symbol]
        self._apply_switches(cfg)
        self._apply_limits(cfg, symbol)
        self._apply_smart_scheme(cfg)
        self._apply_evaluation(cfg)
        start, end = self._resolve_range()
        if self.include_night.isChecked():
            adjusted = extend_end_for_night(end, cfg)
            if adjusted != end:
                self.context.emit_log(f"含结束日当晚夜盘：结束日 {end} → 实际按 {adjusted} 取K线")
                end = adjusted
        # 合约命中策略腿且引擎一致时，按这条腿的参数和周期跑；否则用页面选择。
        try:
            from src.strategy.factory import normalize_engine
            from src.strategy.leg_config import cfg_for_leg, legs_for_symbol

            leg = legs_for_symbol(cfg, symbol)
            if leg and normalize_engine(engine) == normalize_engine(leg.get("engine")):
                cfg = cfg_for_leg(cfg, leg, symbol=symbol)
                strategy = cfg["strategy"]
                engine = str(strategy.get("engine") or engine)
        except Exception as exc:  # noqa: BLE001
            logger.warning("按策略腿取参数失败，改用页面模板参数: {}", exc)
        return cfg, symbol, start, end, engine

    def _resolve_range(self) -> tuple[str, str]:
        from datetime import timedelta

        from src.utils.trading_day import futures_trading_day

        preset = self.range.currentText()
        today = futures_trading_day()
        days = {"最近3天": 3, "最近7天": 7, "最近14天": 14}.get(preset)
        if days:
            return (today - timedelta(days=days)).isoformat(), today.isoformat()
        return date_text(self.start), date_text(self.end)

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
            use_kelly=self.use_kelly.isChecked(),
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
            "开仓限制已写入本次回测 | 测试权益={:g} 风险%={} 模式={} 品种={}",
            risk["capital"],
            risk["risk_per_trade_pct"],
            risk["sizing_mode"],
            symbol or "?",
        )

    def _apply_smart_scheme(self, cfg: dict[str, Any]) -> None:
        """本次回测副本套用智能风控方案；失败退回页面风控，不拦回测。"""
        self._last_smart_plan = None
        key = str(self.smart_scheme.currentData() or "").strip()
        if not key:
            return
        from src.risk.smart_risk import apply_plan, build_plan

        try:
            plan = build_plan(
                cfg,
                self.context.root_dir,
                profile_key=key,
                use_ledger=False,
            )
            updated = apply_plan(cfg, plan)
            risk = updated.setdefault("risk", {})
            risk["apply_limits"] = True
            trade = updated.setdefault("trade", {})
            trade["volume"] = max(1, int(plan.max_order_volume))
            cfg.clear()
            cfg.update(updated)
            self._last_smart_plan = plan
            logger.info(
                "本次回测套用智能风控·{} | 每笔风险={}% 热度={}% 日亏={} 元 单笔最大手数={}",
                plan.profile_label,
                plan.survival.risk_pct,
                plan.stress.get("heat_pct", 0),
                plan.risk_patch["leg"]["default"]["max_daily_loss"],
                plan.max_order_volume,
            )
        except Exception as exc:  # noqa: BLE001 - 方案算不出来仍可跑基线
            logger.warning("智能风控方案套用失败，本次回测仍用页面风控: {}", exc)
            self.context.emit_log(f"智能风控方案套用失败，本次回测仍用页面风控：{exc}")

    def _limits_run_summary(
        self,
        cfg: dict[str, Any],
        symbol: str,
        start: str,
        end: str,
        engine: str,
        use_rollover: bool,
    ) -> str:
        """开跑前把「本次真正生效」的风控写进日志，避免只改了风控页却以为回测已变。"""
        risk = cfg.get("risk") if isinstance(cfg.get("risk"), dict) else {}
        trade = cfg.get("trade") if isinstance(cfg.get("trade"), dict) else {}
        apply = bool(risk.get("apply_limits", True))
        page_pct = float(self.risk_pct.value())
        cfg_pct = float((self.context.cfg.get("risk") or {}).get("risk_per_trade_pct") or 0)
        tip = ""
        if apply and abs(page_pct - cfg_pct) > 1e-9:
            tip = (
                f"｜注意：本页每笔风险 {page_pct:g}% ≠ 风控页 {cfg_pct:g}%，"
                f"回测只用本页；要跟风控页一致请点「按配置页重新填入」"
            )
        if not apply:
            limits = "开仓限制=关（固定1手）"
        else:
            limits = (
                f"开仓限制=开 模式={risk.get('sizing_mode')} "
                f"每笔风险={risk.get('risk_per_trade_pct')}% "
                f"固定上限={trade.get('volume')}手 "
                f"日亏={risk.get('max_daily_loss')} "
                f"间隔={risk.get('min_order_interval_sec')}s"
            )
        smart = ""
        plan = getattr(self, "_last_smart_plan", None)
        if plan is not None:
            smart = (
                f"｜智能风控={plan.profile_label}档 每笔风险={plan.survival.risk_pct:g}% "
                f"热度={plan.stress.get('heat_pct', 0):g}% "
                f"回撤≥{plan.survival.target_dd_pct:g}%概率={plan.survival.max_dd_prob:.1%}"
            )
        return (
            f"开始历史回测 {symbol} engine={engine} 行情={self.source.currentText()} "
            f"区间={start}~{end} 换月={'是' if use_rollover else '否'}｜{limits}{smart}{tip}"
        )

    def _apply_evaluation(self, cfg: dict[str, Any]) -> None:
        box = cfg.setdefault("evaluation", {})
        box.update(
            {
                "enabled": self.ev_enabled.isChecked(),
                "stress_on_backtest": self.ev_stress.isChecked(),
                "gate_on_optimize": self.ev_gate.isChecked(),
                "profit_factor_min": float(self.ev_pf.value()),
                "r_expect_min": float(self.ev_r.value()),
                "calmar_min": float(self.ev_calmar.value()),
                "max_drawdown_pct": float(self.ev_dd.value()),
                "trades_min": int(self.ev_trades.value()),
                "trades_observe": int(self.ev_observe.value()),
                "max_consecutive_losses": int(self.ev_streak.value()),
            }
        )

    # ---------- 主流程 ----------
    @wrap_slot
    def run(self) -> None:
        if self._running:
            return
        if self.context.running:
            self.status.setText("常驻扫描正在运行，请先停止再做回测。")
            return
        self._done_hook = None
        prepared = self._prepare()
        if prepared is None:
            return
        cfg, symbol, start, end, engine = prepared
        use_rollover = self.rollover.isChecked()
        chain = self.chain.isChecked()
        self._begin("回测进行中，请稍候…")
        self.context.emit_log(self._limits_run_summary(cfg, symbol, start, end, engine, use_rollover))

        def _work() -> None:
            try:
                text = self._run_backtest_work(
                    cfg,
                    symbol,
                    start,
                    end,
                    engine,
                    use_rollover,
                    chain,
                    header="历史回测",
                    on_start=lambda: self.context.post_to_main(
                        lambda: self.context.emit_log("回测完成，开始滑点压力测试与参数扰动…")
                    ),
                )
                self.context.bridge.task_done.emit("backtest", text)
            except Exception as exc:  # noqa: BLE001
                self.context.bridge.task_done.emit("backtest_error", str(exc))

        threading.Thread(target=_work, name="QtBacktest", daemon=True).start()

    def run_with_engine(
        self,
        engine: str,
        *,
        header: str = "规则回测",
        on_done: Callable[[str], None] | None = None,
    ) -> bool:
        """用指定引擎（如策略编辑器正在编辑的规则）跑一次回测。

        条件、开关和限制仍取本页；结果通过 on_done 回调给调用方，不写本页结果框。
        返回是否真的开始了（常驻扫描中或条件不全时不开始）。
        """
        if self._running:
            return False
        if self.context.running:
            self.status.setText("常驻扫描正在运行，请先停止再做回测。")
            return False
        prepared = self._prepare(engine_override=engine)
        if prepared is None:
            return False
        cfg, symbol, start, end, engine = prepared
        use_rollover = self.rollover.isChecked()
        chain = self.chain.isChecked()
        self._done_hook = on_done
        self._begin(f"{header}进行中，请稍候…")
        self.context.emit_log(
            f"开始{header} {symbol} engine={engine} 行情={self.source.currentText()} "
            f"区间={start}~{end} 换月={'是' if use_rollover else '否'}"
        )

        def _work() -> None:
            try:
                text = self._run_backtest_work(
                    cfg,
                    symbol,
                    start,
                    end,
                    engine,
                    use_rollover,
                    chain,
                    header=header,
                    on_start=lambda: self.context.post_to_main(
                        lambda: self.context.emit_log(f"{header}完成，开始滑点压力测试与参数扰动…")
                    ),
                )
                self.context.bridge.task_done.emit("backtest", text)
            except Exception as exc:  # noqa: BLE001
                self.context.bridge.task_done.emit("backtest_error", str(exc))

        threading.Thread(target=_work, name="QtRuleBacktest", daemon=True).start()
        return True

    def _run_backtest_work(
        self,
        cfg: dict[str, Any],
        symbol: str,
        start: str,
        end: str,
        engine: str,
        use_rollover: bool,
        chain: bool,
        *,
        header: str,
        on_start: Callable[[], None] | None = None,
    ) -> str:
        """跑回测、写报告、返回报告文本。阻塞调用，只在后台线程里用。"""
        import copy

        from src.backtest.engine import save_backtest_report
        from src.backtest.evaluation import EvaluationThresholds
        from src.backtest.report_text import backtest_summary_text
        from src.backtest.rollover import dispatch_backtest
        from src.backtest.stress import evaluate_with_stress
        from src.research.kernel import record_run

        run_cfg = copy.deepcopy(cfg) if isinstance(cfg, dict) else {}
        run_cfg.setdefault("backtest", {})["rollover_main"] = bool(use_rollover)
        result = dispatch_backtest(
            run_cfg,
            symbol=symbol,
            start_date=start,
            end_date=end,
            engine=engine,
            chain_capital=chain,
            source="backtest",
        )
        try:
            record_run(result.run, root=self.context.root_dir)
        except Exception:  # noqa: BLE001 - 研究记录失败不影响报告
            pass

        def _runner(local_cfg: dict[str, Any], **kwargs: Any) -> Any:
            boxed = copy.deepcopy(local_cfg) if isinstance(local_cfg, dict) else {}
            boxed.setdefault("backtest", {})["rollover_main"] = bool(use_rollover)
            return dispatch_backtest(boxed, **kwargs)

        result.evaluation, _slip, _pert, stress_note = evaluate_with_stress(
            cfg,
            result,
            symbol=symbol,
            engine=engine,
            start_date=start,
            end_date=end,
            chain_capital=chain,
            thresholds=EvaluationThresholds.from_cfg(cfg),
            runner=_runner,
            on_start=on_start,
        )
        # L2/L3：路径风险 + 成交层蒙特卡洛（只展示，不改过关结论）
        from src.backtest.analyze import analyze_backtest

        # 如果控制变量对照（OFAT）刚跑过、且品种/引擎/区间/主力连续对得上，
        # 把它的 runs 转成 trials 挂到 result，让 DSR / 参数平原 / PBO 真算起来。
        # OFAT 和历史回测在同一个页面、共用同一份配置——这个关联不需要界面复选框。
        try:
            from src.backtest.robustness import adapt_ofat_to_trials

            ofat_path = self.context.root_dir / "data" / "ofat_last.json"
            if ofat_path.is_file():
                import json as _json

                ofat = _json.loads(ofat_path.read_text(encoding="utf-8"))
                if (
                    str(ofat.get("symbol") or "").upper() == str(symbol or "").upper()
                    and str(ofat.get("engine") or "").lower() == str(engine or "").lower()
                    and str(ofat.get("start_date") or "") == str(start or "")
                    and str(ofat.get("end_date") or "") == str(end or "")
                    and bool(ofat.get("use_rollover")) == bool(use_rollover)
                ):
                    trials = adapt_ofat_to_trials(ofat)
                    trials_returns = ofat.get("trials_returns") or []
                    if trials:
                        result.robustness_trials = trials
                        if trials_returns:
                            result.robustness_trials_returns = trials_returns
                            n_rows = len(trials_returns)
                            n_cols = max((len(r) for r in trials_returns), default=0)
                            logger.info(
                                "历史回测自动关联 OFAT 结果做过拟合评估：{} 组 trials + PBO 矩阵 {}×{}",
                                len(trials),
                                n_rows,
                                n_cols,
                            )
                        else:
                            logger.info(
                                "历史回测自动关联 OFAT 结果做过拟合评估：{} 组 trials（无 PBO 矩阵）",
                                len(trials),
                            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("读 ofat_last.json 做过拟合评估失败（可忽略）: {}", exc)

        # 如果策略优化页（optimizer）刚跑过一轮、且品种/引擎/区间对得上，
        # 把它的 trials（含 period_pnls）转成 trials + PBO 矩阵挂到 result。
        # optimizer 原生就有 period_pnls（8 桶分桶 PnL），不需要改引擎。
        # 如果 OFAT 和 optimizer 两份都有，比时间戳用更新的那份覆盖。
        try:
            from src.backtest.robustness import adapt_optimizer_to_trials, period_pnls_to_matrix

            opt_path = self.context.root_dir / "data" / "optimize_last.json"
            if opt_path.is_file():
                import json as _json

                opt = _json.loads(opt_path.read_text(encoding="utf-8"))
                if (
                    str(opt.get("symbol") or "").upper() == str(symbol or "").upper()
                    and str(opt.get("engine") or "").lower() == str(engine or "").lower()
                    and str(opt.get("start_date") or "") == str(start or "")
                    and str(opt.get("end_date") or "") == str(end or "")
                ):
                    # 优先级：如果 OFAT 已经关联成功，比时间戳用更新的
                    opt_finished = str(opt.get("finished_at") or "")
                    existing_trials = getattr(result, "robustness_trials", None)
                    if existing_trials and ofat_path.is_file():
                        try:
                            existing_payload = _json.loads(
                                ofat_path.read_text(encoding="utf-8")
                            )
                            ofat_ran = str(existing_payload.get("ran_at") or "")
                            # OFAT 更新 → 跳过 optimizer
                            if ofat_ran >= opt_finished and len(existing_trials) > 0:
                                logger.debug(
                                    "OFAT 结果比 optimizer 新（{} vs {}），跳过 optimizer 关联",
                                    ofat_ran,
                                    opt_finished,
                                )
                            else:
                                # optimizer 更新 → 覆盖
                                trials = adapt_optimizer_to_trials(opt)
                                pbo_matrix = period_pnls_to_matrix(opt.get("trials") or [])
                                if trials:
                                    result.robustness_trials = trials
                                    if pbo_matrix:
                                        result.robustness_trials_returns = pbo_matrix
                                        n_rows = len(pbo_matrix)
                                        n_cols = max((len(r) for r in pbo_matrix), default=0)
                                        logger.info(
                                            "历史回测自动关联 optimizer 结果做过拟合评估：{} 组 trials + PBO 矩阵 {}×{}（覆盖 OFAT）",
                                            len(trials),
                                            n_rows,
                                            n_cols,
                                        )
                                    else:
                                        logger.info(
                                            "历史回测自动关联 optimizer 结果做过拟合评估：{} 组 trials（无足够 period_pnls 组 PBO 矩阵）",
                                            len(trials),
                                        )
                        except Exception:  # noqa: BLE001
                            pass  # 比时间戳时出错就跳过覆盖

                    elif not existing_trials:
                        # OFAT 没关联成功 → 直接用 optimizer
                        trials = adapt_optimizer_to_trials(opt)
                        pbo_matrix = period_pnls_to_matrix(opt.get("trials") or [])
                        if trials:
                            result.robustness_trials = trials
                            if pbo_matrix:
                                result.robustness_trials_returns = pbo_matrix
                                n_rows = len(pbo_matrix)
                                n_cols = max((len(r) for r in pbo_matrix), default=0)
                                logger.info(
                                    "历史回测自动关联 optimizer 结果做过拟合评估：{} 组 trials + PBO 矩阵 {}×{}",
                                    len(trials),
                                    n_rows,
                                    n_cols,
                                )
                            else:
                                logger.info(
                                    "历史回测自动关联 optimizer 结果做过拟合评估：{} 组 trials（无足够 period_pnls 组 PBO 矩阵）",
                                    len(trials),
                                )
        except Exception as exc:  # noqa: BLE001
            logger.debug("读 optimize_last.json 做过拟合评估失败（可忽略）: {}", exc)

        analyze_backtest(result, cfg=cfg)
        path = self.context.root_dir / "data" / "backtest_last.json"
        save_backtest_report(result, path)
        return backtest_summary_text(
            result,
            cfg=cfg,
            root_dir=self.context.root_dir,
            report_path=path,
            stress_note=stress_note,
            engine_fallback=engine,
            header=f"{header}完成",
        )

    def _begin(self, message: str) -> None:
        self._running = True
        self.run_btn.setEnabled(False)
        self.status.setText(message)
        if self._done_hook is not None:
            self._done_hook(message)
        else:
            self.output.setPlainText(message)

    def _finish(self) -> None:
        self._running = False
        self.run_btn.setEnabled(True)

    def _on_task_done(self, name: str, payload: object) -> None:
        if name in ("backtest", "backtest_error"):
            hook = self._done_hook
            self._done_hook = None
            if hook is not None:
                # 策略编辑器的规则回测：结果写回它自己的报告框。
                text = str(payload)
                if name == "backtest_error":
                    text = f"回测失败：\n{payload}"
                hook(text)
                self.status.setText("回测完成" if name == "backtest" else "回测失败")
                self._finish()
                return
        if name == "backtest":
            text = str(payload)
            self.output.setPlainText(text)
            self.status.setText("回测完成")
            # 完整报告另存 txt，导出 Excel「回测报告全文」时用；并挂到实验归档
            try:
                (self.context.root_dir / "data" / "backtest_last.txt").write_text(
                    text, encoding="utf-8"
                )
            except OSError as exc:
                logger.warning("未能写入 backtest_last.txt: {}", exc)
            try:
                from src.backtest.report_archive import attach_report_text

                attach_report_text(self.context.root_dir, text)
            except Exception as exc:  # noqa: BLE001
                logger.warning("挂载历史报告全文失败: {}", exc)
            self._finish()
        elif name == "backtest_error":
            self.output.setPlainText(f"回测失败：\n{payload}")
            self.status.setText("回测失败")
            self._finish()
        elif name == "ofat":
            self.output.setPlainText(str(payload))
            self.status.setText("控制变量对照完成")
            self._finish()
        elif name == "ofat_error":
            self.output.setPlainText(f"控制变量对照失败：\n{payload}")
            self.status.setText("对照失败")
            self._finish()
        elif name == "table_done":
            self._table_busy = False
            self.table_btn.setEnabled(True)
            self.table_btn.setText("更新主力合约表")
            self.table_state.setText(str(payload))
        elif name == "table_error":
            self._table_busy = False
            self.table_btn.setEnabled(True)
            self.table_btn.setText("更新主力合约表")
            self.table_state.setText("更新失败，表没有改动")
            error(self, "主力合约表更新失败", str(payload))
        elif name == "export_done":
            self._finish()
            self.output.setPlainText(str(payload))
            info(self, "已导出", str(payload))
        elif name == "export_error":
            self._finish()
            error(self, "导出失败", str(payload))
        elif name == "decay_done":
            self._finish()
            path, text = payload  # type: ignore[misc]
            self.output.setPlainText(str(text))
            info(self, "因子衰减图", str(text))
            _open_path(str(path))
        elif name == "decay_error":
            self._finish()
            warn(self, "还不能画图", str(payload))

    # ---------- 辅助按钮 ----------
    def _update_main_table(self) -> None:
        if self._table_busy:
            return
        path = self._main_table_path()
        if not confirm(
            self,
            "更新主力合约表",
            f"现在重新下载日行情并重算主力时段？\n\n输出：{path}\n\n"
            "「手动修正」页会原样保留。大商所品种要逐个拉日线，会慢一些。",
            ok_text="开始更新",
        ):
            return
        self._table_busy = True
        self.table_btn.setEnabled(False)
        self.table_btn.setText("更新中…")
        self.table_state.setText("正在更新，请稍候…")
        self.context.emit_log("开始更新主力合约表（手动触发）…")
        start = f"{date.today().year}-01-01"
        root = self.context.root_dir

        def _progress(message: str) -> None:
            self.context.post_to_main(lambda m=message: self.context.emit_log(m))

        def _work() -> None:
            try:
                from src.backtest.main_table import update_table

                summary = update_table(root, start=start, out=path, progress=_progress)
                self.context.emit_log(
                    f"主力合约表已更新：{summary['products']} 个品种、{summary['periods']} 段 | "
                    f"区间 {summary['start']}~{summary['end']}"
                )
                self.context.bridge.task_done.emit("table_done", self._table_stamp())
            except Exception as exc:  # noqa: BLE001
                logger.exception("主力合约表更新失败")
                text = str(exc)
                if isinstance(exc, PermissionError):
                    text = f"写不进表，文件正被占用。请先关闭 Excel 里打开的{path.name}再更新。\n（{exc}）"
                self.context.post_to_main(lambda m=text: self.context.emit_log(f"主力合约表更新失败: {m}"))
                self.context.bridge.task_done.emit("table_error", text)

        threading.Thread(target=_work, name="QtMainTable", daemon=True).start()

    def _table_stamp(self) -> str:
        path = self._main_table_path()
        if not path.exists():
            return "还没有表，点「更新主力合约表」生成"
        stamp = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        return f"更新于 {stamp}"

    def _open_main_table(self) -> None:
        path = self._main_table_path()
        if not path.exists():
            info(self, "还没有主力合约表", "先点「更新主力合约表」生成，再打开。")
            return
        if not _open_path(str(path)):
            error(self, "无法打开", f"打不开主力合约表。\n\n{path}")

    def _apply_slippage_hint(self) -> None:
        from src.account.slippage_log import summarize
        from src.backtest.slippage import build_ladder, ladder_lines

        symbol = self.symbol.currentText().strip()
        record = summarize(self.context.root_dir)
        ladder = build_ladder(self.context.cfg, symbol=symbol, root=self.context.root_dir)
        if ladder.actual is None and not record["n"]:
            info(self, "实盘滑点", "还没有滑点记录。有真实成交（尤其是 CTP 回报）之后才会给出建议。")
            return
        if ladder.actual is not None:
            suggested = float(ladder.actual)
            scope = f"同品种真实成交 {ladder.actual_n} 笔"
        else:
            suggested = float(record["suggested"] or 0)
            scope = "真实成交" if record["used_real"] else "全部记录（含点击假定成交，仅供参考）"
        if not confirm(
            self,
            "填入回测滑点",
            "\n".join(ladder_lines(ladder))
            + f"\n\n建议回测填 {suggested:g} 跳（{scope}）。\n\n"
            "「填入」只改本页数字；「填入并写校准」还会把建议写入 data/slippage_calibration.json"
            "（仍不改交易配置文件）。要填入吗？",
            ok_text="填入",
        ):
            return
        self.slippage.setValue(suggested)
        self.context.emit_log(f"回测滑点已改成建议值 {suggested:g} 跳（未自动保存配置文件）")
        if confirm(
            self,
            "写入滑点校准",
            f"要把建议 {suggested:g} 跳写成校准记录吗？\n"
            "以后打开「用实盘校准滑点」时回测可引用这份记录；不会改 config / strategy.toml。",
            ok_text="写入校准",
        ):
            from src.account.slippage_log import save_slippage_calibration

            try:
                record = save_slippage_calibration(
                    self.context.root_dir,
                    cfg=self.context.cfg,
                    backtest_assumed=float(suggested),
                )
                self.context.emit_log(
                    f"滑点校准已写入：建议 {float(record.get('live_suggested') or suggested):g} 跳"
                    f"（样本 {int(record.get('sample_n') or 0)}）"
                )
            except Exception as exc:  # noqa: BLE001
                error(self, "写入校准失败", str(exc))

    def _minute_review(self) -> None:
        from src.backtest.minute_review import (
            format_minute_review,
            load_one_minute_bars,
            review_trades_on_minutes,
            trades_from_backtest_file,
        )

        report_path = self.context.root_dir / "data" / "backtest_last.json"
        trades = trades_from_backtest_file(report_path)
        if not trades:
            warn(self, "还没有回测成交", "请先点「开始历史回测」，有成交后再做 1 分钟复核。")
            return
        if self._running:
            return
        symbol = str(trades[0].symbol or self.symbol.currentText() or "")
        start = min((str(item.entry_time)[:10] for item in trades if item.entry_time), default="")
        end = max((str(item.exit_time)[:10] for item in trades if item.exit_time), default="")
        cfg = self.context.clone_cfg()
        self._begin("正在用 1 分钟复核上一回测的止损…")
        self.context.emit_log(f"开始 1 分钟复核 {symbol} {len(trades)} 笔")

        def _work() -> None:
            try:
                minutes = load_one_minute_bars(cfg, symbol, start=start or None, end=end or None)
                report = review_trades_on_minutes(trades, minutes)
                text = format_minute_review(report)
                self.context.bridge.task_done.emit("backtest", text)
            except Exception as exc:  # noqa: BLE001
                logger.exception("1 分钟复核失败")
                self.context.bridge.task_done.emit("backtest_error", str(exc))

        threading.Thread(target=_work, name="QtMinuteReview", daemon=True).start()

    def _slippage_scan(self) -> None:
        if self._running:
            return
        prepared = self._prepare()
        if prepared is None:
            return
        cfg, symbol, start, end, engine = prepared
        self._begin("滑点灵敏度进行中…K线只拉一次，之后每档滑点各跑一遍。")
        self.context.emit_log(f"开始滑点灵敏度 {symbol} 区间={start}~{end}")
        current = float(self.slippage.value())

        def _work() -> None:
            try:
                from src.backtest.engine import FillModel
                from src.backtest.sensitivity import format_slip_scan, run_slippage_scan
                from src.risk.sizing import PositionSizer

                scan = run_slippage_scan(cfg, symbol=symbol, start_date=start, end_date=end, engine=engine)
                text = format_slip_scan(
                    scan,
                    symbol=symbol,
                    current_slip=current,
                    tick=FillModel.from_cfg(cfg, symbol).price_tick,
                    mult=PositionSizer(cfg).multiplier_for(symbol),
                )
                self.context.post_to_main(lambda: self.context.emit_log(f"滑点灵敏度完成 {symbol}"))
                self.context.bridge.task_done.emit("backtest", text)
            except Exception as exc:  # noqa: BLE001
                logger.exception("滑点灵敏度失败")
                self.context.bridge.task_done.emit("backtest_error", str(exc))

        threading.Thread(target=_work, name="QtSlippageScan", daemon=True).start()

    def _pick_ofat_factors(
        self, engine: str
    ) -> tuple[list[str], dict[str, list[Any]]] | None:
        """
        弹出勾选 + 自定义档位；可从交易/风控清单添加因素。
        返回 (因素 id 列表, id→档位)；取消或校验失败返回 None。
        对照只改临时拷贝，不写回交易配置。
        """
        from src.backtest.ofat import (
            MAX_OFAT_FACTORS,
            MAX_OFAT_LEVELS,
            arrange_factors,
            builtin_factors,
            catalog_factors,
            catalog_groups,
            level_slot_texts,
            load_ofat_ui_prefs,
            ofat_section,
            parse_levels_slots,
            save_ofat_ui_prefs,
            section_rank,
        )

        catalog = {f.id: f for f in catalog_factors(engine=engine)}
        builtin_ids = {f.id for f in builtin_factors(engine=engine)}
        saved = load_ofat_ui_prefs(self.context.root_dir, engine)
        saved_checked = set(saved.get("checked") or []) if saved else set()
        saved_slots = (saved.get("slots") or {}) if saved else {}
        saved_extra = list(saved.get("extra_ids") or []) if saved else []
        use_saved = bool(saved)

        # 本页初始行：默认因素 + 已保存的 extra
        page_ids: list[str] = [f.id for f in builtin_factors(engine=engine)]
        for eid in saved_extra:
            if eid in catalog and eid not in page_ids:
                page_ids.append(eid)
        # 同一类（例如 ADX 的开关、门槛、周期）排在一起，不受「后来才补上」的影响。
        page_ids = [fac.id for fac in arrange_factors([catalog[fid] for fid in page_ids if fid in catalog])]

        dlg = QDialog(self)
        dlg.setWindowTitle("控制变量对照 · 选择因素与档位")
        dlg.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        dlg.setSizeGripEnabled(True)
        dlg.resize(920, 560)
        dlg.setMinimumSize(720, 420)
        lay = QVBoxLayout(dlg)
        tip = QLabel(
            "一次只改一个条件、其余固定（OFAT）。"
            f"最多勾选 {MAX_OFAT_FACTORS} 个因素参与运行。\n"
            f"开关类 2 格；数字/选项最多 {MAX_OFAT_LEVELS} 格，一框一档，不填的为空。"
            "可用「从清单添加」纳入交易/风控项；清单加进来的可点「删除」去掉，策略默认项不可删。\n"
            "本页对照只改临时拷贝，不写回交易配置 / config。"
            "点「保存」记住本引擎勾选与档位。"
        )
        tip.setWordWrap(True)
        lay.addWidget(tip)

        # 工具按钮放在列表上方，方便边改边添加/保存
        tool_row = QHBoxLayout()
        add_btn = QPushButton("从清单添加…")
        add_btn.setToolTip("从交易/风控/策略白名单勾选，加入本页对照列表")
        save_btn = QPushButton("保存")
        save_btn.setToolTip("把当前勾选与各格档位按本引擎写入本机，下次打开自动恢复")
        tool_row.addWidget(add_btn)
        tool_row.addWidget(save_btn)
        tool_row.addStretch(1)
        lay.addLayout(tool_row)

        # 表头三列跟下面的行对齐：全选对勾选框，控制变量对变量名，测试挡位对档位格。
        # 勾选框列宽按「全选」本身来，变量名列按最长的名字来，这样档位起点不用另挪。
        fm = dlg.fontMetrics()
        select_all = QCheckBox("全选")
        select_all.setStyleSheet("font-weight: bold;")
        select_all.setToolTip("点一次全选下面的变量，再点一次全部取消")
        dlg.style().polish(select_all)
        select_w = max(
            select_all.sizeHint().width() + 2,
            16 + 8 + fm.horizontalAdvance("全选") + 8,
        )
        select_all.setFixedWidth(select_w)
        name_w = 180
        for fac in catalog.values():
            name_w = max(name_w, fm.horizontalAdvance(f"{fac.label}（{fac.group}）") + 12)
        header = QWidget()
        header_lay = QHBoxLayout(header)
        header_lay.setContentsMargins(0, 4, 0, 4)
        header_lay.setSpacing(8)
        col_var = QLabel("控制变量")
        col_var.setFixedWidth(name_w)
        col_var.setStyleSheet("font-weight: bold;")
        col_levels = QLabel("测试挡位")
        col_levels.setStyleSheet("font-weight: bold;")
        header_lay.addWidget(select_all, 0)
        header_lay.addWidget(col_var, 0)
        header_lay.addWidget(col_levels, 0)
        header_lay.addStretch(1)
        lay.addWidget(header)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        body_lay = QVBoxLayout(body)
        body_lay.setContentsMargins(0, 0, 0, 0)
        body_lay.setSpacing(6)
        default_on = {
            "use_slope_filter",
            "use_dir_gap_filter",
            "use_sar",
            "use_bias_filter",
            "max_entry_bias_atr",
            "flatten_at_close",
        }
        # (勾选框, 档位框们, 因素, 行容器) —— 行容器便于整行删除
        rows: list[tuple[QCheckBox, list[QLineEdit], Any, QWidget]] = []
        # 每一组前面的分割线和标题。组里的行都删光后，线也去掉。
        banners: dict[str, QWidget] = {}
        extra_ids: list[str] = [x for x in page_ids if x not in builtin_ids]
        select_busy = {"on": False}

        def _banner(title: str) -> QWidget:
            """一组对照项前面的分割线和组名。"""
            host = QWidget()
            column = QVBoxLayout(host)
            column.setContentsMargins(0, 14, 0, 2)
            column.setSpacing(4)
            line = QFrame()
            line.setFrameShape(QFrame.Shape.HLine)
            line.setFrameShadow(QFrame.Shadow.Sunken)
            caption = QLabel(title)
            caption.setStyleSheet("font-weight: 600;")
            column.addWidget(line)
            column.addWidget(caption)
            return host

        def _insert_before_stretch(widget: QWidget) -> None:
            if body_lay.count() and body_lay.itemAt(body_lay.count() - 1).spacerItem():
                body_lay.insertWidget(body_lay.count() - 1, widget)
            else:
                body_lay.addWidget(widget)

        def _place_row(row_w: QWidget, fac: Any, box: QCheckBox, slot_edits: list[QLineEdit]) -> None:
            """把这一行插进它所属的那一组，组还没有时先补分割线。"""
            section = ofat_section(fac)
            rank = section_rank(section)
            insert_at = len(rows)
            for index, (_box, _edits, other, _widget) in enumerate(rows):
                if section_rank(ofat_section(other)) > rank:
                    insert_at = index
                    break
            if section not in banners:
                banner = _banner(section)
                banners[section] = banner
                if insert_at < len(rows):
                    next_section = ofat_section(rows[insert_at][2])
                    anchor = banners.get(next_section, rows[insert_at][3])
                    body_lay.insertWidget(body_lay.indexOf(anchor), banner)
                else:
                    _insert_before_stretch(banner)
            last = banners[section]
            for _box, _edits, other, widget in rows:
                if ofat_section(other) == section:
                    last = widget
            body_lay.insertWidget(body_lay.indexOf(last) + 1, row_w)
            rows.insert(insert_at, (box, slot_edits, fac, row_w))

        def _refresh_select_all() -> None:
            """只有下面每一行都勾上时，「全选」才勾上。勾了一部分时保持空框。"""
            if select_busy["on"]:
                return
            flags = [box.isChecked() for box, _edits, _fac, _row in rows]
            select_all.blockSignals(True)
            select_all.setChecked(bool(flags) and all(flags))
            select_all.blockSignals(False)

        def _toggle_all(*_args: object) -> None:
            """没全选就全部勾上；已经全选就全部取消。"""
            flags = [box.isChecked() for box, _edits, _fac, _row in rows]
            want = not (bool(flags) and all(flags))
            select_busy["on"] = True
            for box, _edits, _fac, _row in rows:
                box.setChecked(want)
            select_busy["on"] = False
            _refresh_select_all()

        select_all.clicked.connect(_toggle_all)

        def _remove_extra_row(fac_id: str) -> None:
            """只允许删「从清单添加」的项；策略默认因素不动。"""
            if fac_id in builtin_ids:
                return
            for i, (box, slot_edits, fac, row_w) in enumerate(rows):
                if fac.id != fac_id:
                    continue
                section = ofat_section(fac)
                rows.pop(i)
                if fac_id in extra_ids:
                    extra_ids.remove(fac_id)
                body_lay.removeWidget(row_w)
                row_w.setParent(None)
                row_w.deleteLater()
                still = any(ofat_section(other) == section for _b, _e, other, _w in rows)
                banner = banners.get(section)
                if not still and banner is not None:
                    banners.pop(section, None)
                    body_lay.removeWidget(banner)
                    banner.setParent(None)
                    banner.deleteLater()
                _refresh_select_all()
                break

        def _make_row(fac: Any, *, checked: bool) -> None:
            removable = fac.id not in builtin_ids
            row_w = QWidget()
            row = QHBoxLayout(row_w)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            box = QCheckBox()
            box.setFixedWidth(select_w)
            tip_bits = []
            if fac.note:
                tip_bits.append(fac.note)
            tip_bits.append(f"类型={fac.kind}；右侧每格一档，空格跳过")
            if removable:
                tip_bits.append("此项从清单添加，可点「删除」从本页去掉")
            else:
                tip_bits.append("策略默认对照项，不可从本页删除")
            tip = "\n".join(tip_bits)
            box.setToolTip(tip)
            box.setChecked(checked)
            box.toggled.connect(lambda *_a: _refresh_select_all())
            row.addWidget(box, 0)
            # 名字单独一列，和表头「控制变量」同一宽度，点名字也能勾选。
            name = _OfatNameLabel(f"{fac.label}（{fac.group}）", box)
            name.setFixedWidth(name_w)
            name.setToolTip(tip)
            row.addWidget(name, 0)
            slot_n = 2 if fac.kind == "bool" else MAX_OFAT_LEVELS
            slot_edits: list[QLineEdit] = []
            presets = level_slot_texts(fac.levels, slots=slot_n)
            remembered = saved_slots.get(fac.id) if use_saved else None
            for i in range(slot_n):
                if isinstance(remembered, list) and i < len(remembered):
                    initial = str(remembered[i] if remembered[i] is not None else "")
                else:
                    initial = presets[i] if i < len(presets) else ""
                edit = QLineEdit(initial)
                edit.setFixedWidth(72 if fac.kind != "bool" else 88)
                edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
                if fac.kind == "bool":
                    edit.setPlaceholderText("true/false")
                    edit.setToolTip("开关：true/false 或 1/0；空=不用这一档")
                elif fac.kind == "number":
                    edit.setPlaceholderText("如 2.5")
                    edit.setToolTip("数字档；空=不用这一档")
                else:
                    edit.setPlaceholderText("档位")
                    edit.setToolTip("空=不用这一档")
                row.addWidget(edit, 0)
                slot_edits.append(edit)
            row.addStretch(1)
            if removable:
                del_btn = QPushButton("删除")
                del_btn.setFixedWidth(52)
                del_btn.setToolTip("从本页去掉此项（策略默认项不会出现此按钮）")
                del_btn.clicked.connect(lambda _=False, fid=fac.id: _remove_extra_row(fid))
                row.addWidget(del_btn, 0)
            _place_row(row_w, fac, box, slot_edits)

        body_lay.addStretch(1)
        for fid in page_ids:
            fac = catalog.get(fid)
            if fac is None:
                continue
            if use_saved:
                checked = fac.id in saved_checked
            else:
                checked = fac.id in default_on
            _make_row(fac, checked=checked)
        _refresh_select_all()
        scroll.setWidget(body)
        lay.addWidget(scroll, 1)

        buttons = QDialogButtonBox()
        run_btn = buttons.addButton("运行", QDialogButtonBox.ButtonRole.AcceptRole)
        cancel_btn = buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        run_btn.setDefault(True)

        def _present_ids() -> set[str]:
            return {fac.id for _, _, fac, _ in rows}

        def _on_add_from_catalog() -> None:
            present = _present_ids()
            pick = QDialog(dlg)
            pick.setWindowTitle("从清单添加对照变量")
            pick.resize(480, 420)
            pick_lay = QVBoxLayout(pick)
            pick_lay.addWidget(
                QLabel("勾选要加入本页的项（已在列表中的不再显示）。仍是一次只改一个条件。")
            )
            pick_scroll = QScrollArea()
            pick_scroll.setWidgetResizable(True)
            pick_body = QWidget()
            pick_body_lay = QVBoxLayout(pick_body)
            pick_boxes: list[tuple[QCheckBox, str]] = []
            groups = catalog_groups(engine=engine)
            for group_name, items in groups.items():
                visible = [f for f in items if f.id not in present]
                if not visible:
                    continue
                pick_body_lay.addWidget(QLabel(f"—— {group_name} ——"))
                for fac in visible:
                    cb = QCheckBox(f"{fac.label}")
                    note = fac.note or f"路径={'/'.join(fac.path)}"
                    cb.setToolTip(note)
                    pick_body_lay.addWidget(cb)
                    pick_boxes.append((cb, fac.id))
            if not pick_boxes:
                pick_body_lay.addWidget(QLabel("清单里的项都已在本页。"))
            pick_body_lay.addStretch(1)
            pick_scroll.setWidget(pick_body)
            pick_lay.addWidget(pick_scroll, 1)
            pick_btns = QDialogButtonBox(
                QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
            )
            pick_btns.button(QDialogButtonBox.StandardButton.Ok).setText("加入")
            pick_btns.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
            pick_btns.accepted.connect(pick.accept)
            pick_btns.rejected.connect(pick.reject)
            pick_lay.addWidget(pick_btns)
            if pick.exec() != QDialog.DialogCode.Accepted:
                return
            added = 0
            for cb, fid in pick_boxes:
                if not cb.isChecked():
                    continue
                fac = catalog.get(fid)
                if fac is None or fid in _present_ids():
                    continue
                # 清单项才可删；若误勾到已是策略默认的 id，不会出现删除钮
                _make_row(fac, checked=True)
                if fid not in builtin_ids and fid not in extra_ids:
                    extra_ids.append(fid)
                added += 1
            _refresh_select_all()
            if added:
                info(dlg, "已加入", f"新加了 {added} 个对照变量，可改档位后点「运行」。")

        def _collect_ui_state() -> tuple[list[str], dict[str, list[str]]]:
            checked_ids: list[str] = []
            slot_map: dict[str, list[str]] = {}
            for box, slot_edits, fac, _ in rows:
                texts = [e.text() for e in slot_edits]
                slot_map[fac.id] = texts
                if box.isChecked():
                    checked_ids.append(fac.id)
            return checked_ids, slot_map

        def _on_save() -> None:
            checked_ids, slot_map = _collect_ui_state()
            if len(checked_ids) > MAX_OFAT_FACTORS:
                warn(
                    dlg,
                    "勾选过多",
                    f"一次最多对照 {MAX_OFAT_FACTORS} 个因素，请先去掉几项再保存。",
                )
                return
            for box, slot_edits, fac, _ in rows:
                if not box.isChecked():
                    continue
                try:
                    parse_levels_slots([e.text() for e in slot_edits], fac.kind)
                except ValueError as exc:
                    warn(dlg, f"「{fac.label}」档位有误", str(exc))
                    return
            path = save_ofat_ui_prefs(
                self.context.root_dir,
                engine,
                checked=checked_ids,
                slots=slot_map,
                extra_ids=extra_ids,
            )
            info(dlg, "已保存", f"本引擎对照设置已写入：\n{path}")

        add_btn.clicked.connect(_on_add_from_catalog)
        save_btn.clicked.connect(_on_save)
        run_btn.clicked.connect(dlg.accept)
        cancel_btn.clicked.connect(dlg.reject)
        lay.addWidget(buttons)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None

        chosen: list[str] = []
        levels_map: dict[str, list[Any]] = {}
        for box, slot_edits, fac, _ in rows:
            if not box.isChecked():
                continue
            chosen.append(fac.id)
            try:
                levels_map[fac.id] = parse_levels_slots(
                    [e.text() for e in slot_edits], fac.kind
                )
            except ValueError as exc:
                warn(self, f"「{fac.label}」档位有误", str(exc))
                return None
        if not chosen:
            warn(self, "未勾选", "请至少勾选一个因素。")
            return None
        if len(chosen) > MAX_OFAT_FACTORS:
            warn(
                self,
                "勾选过多",
                f"一次最多对照 {MAX_OFAT_FACTORS} 个因素，请先去掉几项。",
            )
            return None
        return chosen, levels_map

    def _ofat_scan(self) -> None:
        """控制变量对照：与本页历史回测同一配置、同一实盘链路。"""
        if self._running:
            return
        # 与「开始历史回测」共用 _prepare，读品种/区间/引擎/开关
        prepared = self._prepare()
        if prepared is None:
            return
        cfg, symbol, start, end, engine = prepared
        picked = self._pick_ofat_factors(engine)
        if not picked:
            return
        chosen, levels_map = picked
        # 粗算轮次，避免用户误勾太多
        from src.backtest.ofat import (
            baseline_value,
            factor_with_levels,
            list_factors,
        )

        catalog = {f.id: f for f in list_factors(engine=engine)}
        factors = [
            factor_with_levels(catalog[fid], levels_map[fid])
            for fid in chosen
            if fid in catalog
        ]
        rounds = 1
        for fac in factors:
            base_v = baseline_value(cfg, fac)
            rounds += sum(1 for lv in fac.levels if str(lv) != str(base_v))
        if rounds > 40 and not confirm(
            self,
            "轮次较多",
            f"大约要跑 {rounds} 轮完整回测，可能要很久。仍要继续吗？",
        ):
            return
        use_rollover = self.rollover.isChecked()
        chain = self.chain.isChecked()
        self._begin(f"控制变量对照进行中（约 {rounds} 轮）…")

        def _work() -> None:
            try:
                from src.backtest.ofat import format_ofat_report, run_ofat, save_ofat_report

                def _progress(done: int, total: int, note: str) -> None:
                    self.context.post_to_main(
                        lambda d=done, t=total, n=note: self.status.setText(
                            f"控制变量对照 {d}/{t}：{n}"
                        )
                    )
                    self.context.emit_log(f"控制变量 {done}/{total} {note}")

                payload = run_ofat(
                    cfg,
                    symbol=symbol,
                    start_date=start,
                    end_date=end,
                    engine=engine,
                    use_rollover=use_rollover,
                    chain_capital=chain,
                    factor_ids=chosen,
                    factor_levels=levels_map,
                    progress=_progress,
                    include_report_text=False,
                )
                path = save_ofat_report(
                    payload, self.context.root_dir / "data" / "ofat_last.json"
                )
                text = format_ofat_report(payload) + f"\n\n结果文件  {path}"
                self.context.bridge.task_done.emit("ofat", text)
            except Exception as exc:  # noqa: BLE001
                logger.exception("控制变量对照失败")
                self.context.bridge.task_done.emit("ofat_error", str(exc))

        threading.Thread(target=_work, name="QtOfatScan", daemon=True).start()

    def _export_ofat(self) -> None:
        report = self.context.root_dir / "data" / "ofat_last.json"
        if not report.exists():
            warn(self, "还不能导出", "请先点「控制变量对照」，跑完后再导出。")
            return
        if self._running:
            return
        from src.export.book import default_workbook_path

        default = default_workbook_path(self.context.root_dir)
        path, _ = QFileDialog.getSaveFileName(
            self, "导出控制变量对照到统一 Excel", str(default), "Excel 文件 (*.xlsx)"
        )
        if not path:
            return
        self._begin("正在导出控制变量对照…")

        def _work() -> None:
            try:
                from src.export.bundle import export_ofat

                out = export_ofat(self.context.root_dir, path)
                text = f"已写入「控制变量对照」表。\n文件：\n{out}"
                self.context.emit_log(f"控制变量对照已导出 {out}")
                self.context.bridge.task_done.emit("export_done", text)
            except Exception as exc:  # noqa: BLE001
                logger.exception("导出控制变量对照失败")
                self.context.bridge.task_done.emit("export_error", str(exc))

        threading.Thread(target=_work, name="QtOfatExport", daemon=True).start()

    def _browse_backtest_reports(self) -> None:
        """弹窗：按日期/品种/策略/周期查历史回测全文与当时配置。"""
        from src.backtest.param_history import strategy_display_name
        from src.backtest.report_archive import (
            delete_experiment_archive,
            filter_choices,
            list_backtest_reports,
            load_report_bundle,
        )

        root = self.context.root_dir
        dlg = QDialog(self)
        dlg.setWindowTitle("历史回测报告")
        # 允许最大化 / 最小化 / 拖边缩放（默认对话框在 Windows 上往往只有关闭）
        dlg.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        dlg.setSizeGripEnabled(True)
        dlg.setMinimumSize(720, 480)
        dlg.resize(960, 640)
        lay = QVBoxLayout(dlg)
        tip = QLabel(
            "每次历史回测都会归档到 data/experiments/。"
            "这里可按条件查询报告全文，并查看当时的详细配置（已脱敏）。"
        )
        tip.setWordWrap(True)
        lay.addWidget(tip)

        filters = QHBoxLayout()
        from src.utils.trading_day import futures_trading_day

        today = futures_trading_day()
        date_from = date_edit(QDate(today.year - 1, today.month, today.day))
        date_to = date_edit(QDate(today.year, today.month, today.day))
        filters.addWidget(QLabel("从"))
        filters.addWidget(date_from)
        filters.addWidget(QLabel("到"))
        filters.addWidget(date_to)

        choices = filter_choices(root)
        sym_box = QComboBox()
        sym_box.setEditable(True)
        sym_box.addItem("（全部品种）", "")
        for s in choices["symbols"]:
            sym_box.addItem(s, s)
        eng_box = QComboBox()
        eng_box.addItem("（全部策略）", "")
        for e in choices["engines"]:
            eng_box.addItem(strategy_display_name(e) or e, e)
        tf_box = QComboBox()
        tf_box.addItem("（全部周期）", "")
        for t in choices["timeframes"]:
            tf_box.addItem(f"{t} 分", t)
        # 下拉/按钮按文字定宽，保证「（全部周期）」等显示完整；右侧留白
        _fit_combo_width(sym_box, pad=48)  # 可编辑，多留一点输入余量
        _fit_combo_width(eng_box)
        _fit_combo_width(tf_box)
        query_btn = QPushButton("查询")
        query_btn.setObjectName("Primary")
        query_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        # 查询右侧的空白区放整页级操作；单条操作走表格右键菜单。
        open_folder_btn = QPushButton("打开归档文件夹")
        batch_del_btn = QPushButton("批量删除")
        batch_del_btn.setObjectName("Ghost")
        batch_del_btn.setToolTip("删除勾选的报告（全文、配置、归档目录），不可恢复")
        close_btn = QPushButton("关闭")
        filters.addWidget(QLabel("品种"))
        filters.addWidget(sym_box)
        filters.addWidget(QLabel("策略"))
        filters.addWidget(eng_box)
        filters.addWidget(QLabel("周期"))
        filters.addWidget(tf_box)
        filters.addWidget(query_btn)
        filters.addSpacing(20)
        filters.addWidget(open_folder_btn)
        filters.addWidget(batch_del_btn)
        filters.addWidget(close_btn)
        filters.addStretch(1)
        lay.addLayout(filters)

        # 最左：复选框、序号。点表头可排序（勾选/序号除外）；删单条走表格右键菜单
        check_col = 0
        seq_col = 1
        col_labels = [
            "",  # 复选列表头改用与行内同款白底方框图标（不可勾选，点击仍全选）
            "序号",
            "时间",
            "品种",
            "策略",
            "周期",
            "净盈亏",
            "笔数",
            "胜率",
            "盈亏比",
            "收益期望",
            "卡尔玛",
            "最大连亏",
            "最大回撤",
            "回撤天数",
            "年化收益",
            "单笔盈利占比",
            "盈利覆盖",
            "收益率",
            "日波动",
            "VaR95",
            "实验编号",
        ]
        # (字段名, 类型 num/str) —— 与 col_labels 一一对应；勾选/序号列为 None
        col_sort_spec: list[tuple[str, str] | None] = [
            None,
            None,
            ("created_at", "str"),
            ("symbol", "str"),
            ("engine", "str"),
            ("timeframe", "str"),
            ("net_pnl", "num"),
            ("trades", "num"),
            ("win_rate", "num"),
            ("payoff", "num"),
            ("expectancy", "num"),
            ("calmar", "num"),
            ("consecutive_losses", "num"),
            ("max_drawdown_pct", "num"),
            ("drawdown_days", "num"),
            ("annual_return", "num"),
            ("max_win_share", "num"),
            ("profit_cover", "num"),
            ("return_rate", "num"),
            ("vol_daily", "num"),
            ("var95", "num"),
            ("experiment_id", "str"),
        ]
        id_col = len(col_labels) - 1

        table = QTableWidget(0, len(col_labels))
        table.setHorizontalHeaderLabels(col_labels)
        # 关键指标列旁注分母，避免同名混读（收益率≠年化；回撤≠VaR）
        _header_tips = {
            "最大回撤": "权益曲线峰值口径：从最高点掉了多少（金额与%）",
            "年化收益": "净盈亏÷配置本金，再按自然日折年；分母不是保证金",
            "收益率": "净盈亏÷峰值占用保证金；与年化分母不同，勿直接对照",
            "日波动": "权益日收益率的标准差（路径风险）；不是实盘日盈亏金额",
            "VaR95": "历史法·日收益率分位数（≥20 天）；实盘限额 VaR 另看日盈亏金额",
            "回撤天数": "权益从峰值掉到谷底隔了多少个交易日",
            "单笔盈利占比": "最大一笔盈利 ÷ 净盈亏；看成绩是不是靠少数暴赚",
        }
        for col_i, label in enumerate(col_labels):
            tip = _header_tips.get(label)
            if not tip:
                continue
            item = table.horizontalHeaderItem(col_i)
            if item is None:
                item = QTableWidgetItem(label)
                table.setHorizontalHeaderItem(col_i, item)
            item.setToolTip(tip)
        # 勾选列表头：与行内同款白底方框图标（不可勾选，点击仍全选/取消）
        _check_icon = QIcon(
            str(Path(__file__).resolve().parent.parent / "theme" / "checkbox_unchecked.svg")
        )
        _check_header = QTableWidgetItem()
        _check_header.setIcon(_check_icon)
        _check_header.setToolTip("点这里：全选/取消勾选（此框本身不能勾）")
        _check_header.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        table.setHorizontalHeaderItem(check_col, _check_header)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.setIconSize(QSize(15, 15))
        # 勾选 / 序号：固定窄列
        header.setSectionResizeMode(check_col, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(seq_col, QHeaderView.ResizeMode.Fixed)
        table.setColumnWidth(check_col, 40)
        table.setColumnWidth(seq_col, 48)
        table.verticalHeader().setDefaultSectionSize(28)
        table.setAlternatingRowColors(True)
        header.setCascadingSectionResizes(False)
        lay.addWidget(table, 1)

        viewer = QPlainTextEdit()
        viewer.setReadOnly(True)
        viewer.setPlaceholderText("右键表格任意一行：看报告、看当时配置、恢复策略腿或删除")
        lay.addWidget(viewer, 2)

        rows_cache: list[dict[str, Any]] = []
        # 默认按「时间」列（下标 2）从新到旧
        sort_state: dict[str, Any] = {"col": 2, "asc": False}

        def _selected_id() -> str | None:
            r = table.currentRow()
            if r < 0 or r >= len(rows_cache):
                return None
            return str(rows_cache[r].get("experiment_id") or "") or None

        def _fmt_pct(value: Any) -> str:
            if value is None or value == "":
                return ""
            try:
                return f"{float(value) * 100:.1f}%"
            except (TypeError, ValueError):
                return ""

        def _fmt_num(value: Any, *, places: int = 2) -> str:
            if value is None or value == "":
                return ""
            try:
                return f"{float(value):,.{places}f}"
            except (TypeError, ValueError):
                return ""

        def _fmt_money(value: Any) -> str:
            if value is None or value == "":
                return ""
            try:
                return f"{float(value):,.0f}"
            except (TypeError, ValueError):
                return ""

        def _row_checkbox(row: int) -> QCheckBox | None:
            cell = table.cellWidget(row, check_col)
            if cell is None:
                return None
            if isinstance(cell, QCheckBox):
                return cell
            return cell.findChild(QCheckBox)

        def _checked_ids() -> list[str]:
            """当前勾选的实验编号（按表行顺序）。"""
            ids: list[str] = []
            for r in range(table.rowCount()):
                box = _row_checkbox(r)
                if box is None or not box.isChecked():
                    continue
                eid = str(box.property("exp_id") or "").strip()
                if eid:
                    ids.append(eid)
            return ids

        _check_icons = Path(__file__).resolve().parent.parent / "theme"
        _icon_checked = QIcon(str(_check_icons / "checkbox_checked.svg"))
        _icon_blank = QIcon(str(_check_icons / "checkbox_unchecked.svg"))

        def _sync_check_header() -> None:
            """表头全选框跟着行状态走：全勾上显示勾，只要有一条没勾就空白。"""
            boxes = [_row_checkbox(r) for r in range(table.rowCount())]
            boxes = [box for box in boxes if box is not None]
            all_on = bool(boxes) and all(box.isChecked() for box in boxes)
            item = table.horizontalHeaderItem(check_col)
            if item is None:
                return
            item.setIcon(_icon_checked if all_on else _icon_blank)
            item.setToolTip(
                "已全选：再点一次取消勾选" if all_on else "点这里：全选/取消勾选"
            )

        def _sync_sort_indicator() -> None:
            """只在可排序列上画三角；勾选/序号列永远不显示升降序箭头。"""
            sort_col = int(sort_state["col"])
            if (
                sort_col in {check_col, seq_col}
                or sort_col < 0
                or sort_col >= len(col_sort_spec)
                or col_sort_spec[sort_col] is None
            ):
                header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
                return
            header.setSortIndicator(
                sort_col,
                Qt.SortOrder.AscendingOrder
                if sort_state["asc"]
                else Qt.SortOrder.DescendingOrder,
            )

        def _paint_table() -> None:
            """按当前排序把 rows_cache 画进表格；重画前记住勾选，画完再恢复。"""
            kept_checks = set(_checked_ids())
            spec = col_sort_spec[int(sort_state["col"])]
            if spec is not None:
                key, kind = spec

                def _key(row: dict[str, Any]) -> Any:
                    raw = row.get(key)
                    if kind == "num":
                        try:
                            if raw is None or raw == "":
                                return float("-inf")
                            return float(raw)
                        except (TypeError, ValueError):
                            return float("-inf")
                    if key == "engine":
                        return strategy_display_name(str(raw or "")) or str(raw or "")
                    return str(raw or "")

                rows_cache.sort(key=_key, reverse=not bool(sort_state["asc"]))
                _sync_sort_indicator()

            table.setRowCount(0)
            for row in rows_cache:
                i = table.rowCount()
                table.insertRow(i)
                eng_id = str(row.get("engine") or "")
                exp_id = str(row.get("experiment_id") or "")
                table.setCellWidget(
                    i,
                    check_col,
                    _make_report_checkbox(
                        exp_id=exp_id, checked=exp_id in kept_checks
                    ),
                )
                row_box = _row_checkbox(i)
                if row_box is not None:
                    row_box.toggled.connect(_sync_check_header)
                seq_item = QTableWidgetItem(str(i + 1))
                seq_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                seq_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                table.setItem(i, seq_col, seq_item)
                # 最大回撤优先显示百分比，没有再显示金额
                dd_text = _fmt_pct(row.get("max_drawdown_pct"))
                if not dd_text:
                    dd_text = _fmt_money(row.get("max_drawdown"))
                streak = row.get("consecutive_losses")
                try:
                    streak_text = "" if streak is None else str(int(float(streak)))
                except (TypeError, ValueError):
                    streak_text = ""
                dd_days = row.get("drawdown_days")
                try:
                    dd_days_text = "" if dd_days is None or dd_days == "" else str(int(float(dd_days)))
                except (TypeError, ValueError):
                    dd_days_text = ""
                vals = [
                    str(row.get("created_at") or "")[:19].replace("T", " "),
                    str(row.get("symbol") or ""),
                    strategy_display_name(eng_id) or eng_id,
                    str(row.get("timeframe") or ""),
                    _fmt_money(row.get("net_pnl")),
                    "" if row.get("trades") is None else str(row.get("trades")),
                    _fmt_pct(row.get("win_rate")),
                    _fmt_num(row.get("payoff"), places=2),
                    _fmt_num(row.get("expectancy"), places=2),
                    _fmt_num(row.get("calmar"), places=2),
                    streak_text,
                    dd_text,
                    dd_days_text,
                    _fmt_pct(row.get("annual_return")),
                    _fmt_pct(row.get("max_win_share")),
                    _fmt_money(row.get("profit_cover")),
                    _fmt_pct(row.get("return_rate")),
                    _fmt_pct(row.get("vol_daily")),
                    _fmt_pct(row.get("var95")),
                    exp_id,
                ]
                for offset, text in enumerate(vals):
                    table.setItem(i, seq_col + 1 + offset, QTableWidgetItem(text))
            # 列宽 = max(内容宽, 表头文字宽) + 固定余量（给排序三角箭头留空）
            sort_arrow_pad = 28
            side_pad = 12
            fm = header.fontMetrics()
            for c, label in enumerate(col_labels):
                if c in {check_col, seq_col}:
                    continue
                table.resizeColumnToContents(c)
                content_w = int(table.columnWidth(c))
                header_w = int(fm.horizontalAdvance(label)) + sort_arrow_pad + side_pad
                width = max(content_w, header_w)
                if c == id_col:
                    width = max(160, min(280, width))
                table.setColumnWidth(c, width)
            table.setColumnWidth(check_col, 40)
            table.setColumnWidth(seq_col, max(48, int(fm.horizontalAdvance("序号")) + 16))
            arrow = "↑" if sort_state["asc"] else "↓"
            label = col_labels[int(sort_state["col"])]
            n_checked = len(_checked_ids())
            viewer.setPlainText(
                f"共 {len(rows_cache)} 条（按「{label}」{arrow}），已勾选 {n_checked} 条。"
                f"点表头可换排序；右键一行可看当时配置、恢复策略腿或删除单条；勾选后可批量删除。"
            )
            _sync_check_header()

        def _toggle_all_checks() -> None:
            """点「□」表头：全选或全不选。"""
            ids_now = _checked_ids()
            turn_on = len(ids_now) < table.rowCount()
            for r in range(table.rowCount()):
                box = _row_checkbox(r)
                if box is not None:
                    box.setChecked(turn_on)
            _sync_check_header()

        def _do_query() -> None:
            nonlocal rows_cache
            sym = str(sym_box.currentData() if sym_box.currentData() is not None else sym_box.currentText() or "")
            if sym_box.currentIndex() == 0:
                sym = ""
            elif not sym:
                sym = sym_box.currentText().strip()
                if sym == "（全部品种）":
                    sym = ""
            eng = str(eng_box.currentData() or "")
            tf = str(tf_box.currentData() or "")
            d0 = date_from.date().toPython()
            d1 = date_to.date().toPython()
            rows_cache = list_backtest_reports(
                root,
                date_from=d0,
                date_to=d1,
                symbol=sym or None,
                engine=eng or None,
                timeframe=tf or None,
            )
            _paint_table()

        def _on_header_clicked(section: int) -> None:
            # 勾选列：只做全选/取消，不参与排序
            if section == check_col:
                _toggle_all_checks()
                _sync_sort_indicator()
                # Qt 点表头有时会事后改指示器，延后一拍再拨回真正排序列
                QTimer.singleShot(0, _sync_sort_indicator)
                return
            # 序号列：不排序、不显示升降序箭头
            if section in {seq_col} or col_sort_spec[section] is None:
                _sync_sort_indicator()
                QTimer.singleShot(0, _sync_sort_indicator)
                return
            if int(sort_state["col"]) == section:
                sort_state["asc"] = not bool(sort_state["asc"])
            else:
                sort_state["col"] = section
                # 数字列默认从大到小，文字列默认从小到大
                kind = col_sort_spec[section][1]
                sort_state["asc"] = kind != "num"
            _paint_table()

        def _delete_one(exp_id: str) -> None:
            eid = str(exp_id or "").strip()
            if not eid:
                return
            if not confirm(
                dlg,
                "确认删除？",
                f"将永久删除实验 {eid} 的报告、配置和归档文件夹，不能恢复。\n确定删除吗？",
            ):
                return
            try:
                delete_experiment_archive(root, eid)
            except Exception as exc:  # noqa: BLE001
                error(dlg, "删除失败", str(exc))
                return
            viewer.setPlainText(f"已删除 {eid}")
            _do_query()

        def _row_menu(pos) -> None:
            """右键单行：看报告、看当时配置、恢复当时的策略腿，或删除这一条。"""
            row = table.indexAt(pos).row()
            if row < 0 or row >= len(rows_cache):
                return
            eid = str(rows_cache[row].get("experiment_id") or "").strip()
            if not eid:
                return
            table.selectRow(row)
            menu = QMenu(table)
            act_show = menu.addAction("看报告")
            act_restore = menu.addAction("恢复当时策略腿")
            act_cfg = menu.addAction("看当时配置")
            act_del = menu.addAction("删除这条报告")
            chosen = menu.exec(table.viewport().mapToGlobal(pos))
            if chosen is act_show:
                _show_report()
            elif chosen is act_restore:
                _restore_leg()
            elif chosen is act_cfg:
                _show_cfg()
            elif chosen is act_del:
                _delete_one(eid)

        table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        table.customContextMenuRequested.connect(_row_menu)

        def _delete_batch() -> None:
            ids = _checked_ids()
            if not ids:
                warn(dlg, "还没勾选", "请先勾选要删除的报告，或点「□」表头全选。")
                return
            if not confirm(
                dlg,
                "确认批量删除？",
                f"将永久删除选中的 {len(ids)} 条报告（全文、配置、归档目录），不能恢复。\n确定删除吗？",
            ):
                return
            ok = 0
            failed: list[str] = []
            for eid in ids:
                try:
                    delete_experiment_archive(root, eid)
                    ok += 1
                except Exception as exc:  # noqa: BLE001
                    failed.append(f"{eid}：{exc}")
            _do_query()
            if failed:
                error(
                    dlg,
                    "部分删除失败",
                    f"成功 {ok} 条，失败 {len(failed)} 条：\n" + "\n".join(failed[:8]),
                )
            else:
                viewer.setPlainText(f"已批量删除 {ok} 条。")
                info(dlg, "已删除", f"已完整删除 {ok} 条报告。")

        def _show_report() -> None:
            exp_id = _selected_id()
            if not exp_id:
                warn(dlg, "还没选中", "请先在表里点一行。")
                return
            bundle = load_report_bundle(root, exp_id)
            note = ""
            if not bundle.get("has_report_text_file"):
                note = "（本条只有简要摘要；升级后新跑的回测会带完整全文）\n\n"
            viewer.setPlainText(note + str(bundle.get("report_text") or ""))

        def _show_cfg() -> None:
            exp_id = _selected_id()
            if not exp_id:
                warn(dlg, "还没选中", "请先在表里点一行。")
                return
            bundle = load_report_bundle(root, exp_id)
            cfg = bundle.get("config_snapshot") or {}
            if not cfg:
                viewer.setPlainText("这条归档里没有配置快照。")
                return
            text = json.dumps(cfg, ensure_ascii=False, indent=2)
            header = (
                f"实验 {exp_id}\n"
                f"品种 {bundle.get('symbol')}｜策略 {bundle.get('engine')}｜"
                f"周期 {bundle.get('timeframe')}\n"
                f"目录 {bundle.get('folder')}\n\n"
            )
            viewer.setPlainText(header + text)

        def _restore_leg() -> None:
            exp_id = _selected_id()
            if not exp_id:
                warn(dlg, "还没选中", "请先在表里点一行。")
                return
            bundle = load_report_bundle(root, exp_id)
            state, text = self._apply_restore_leg(bundle)
            viewer.setPlainText(text)
            if state == "added":
                dlg.accept()
            elif state == "duplicate":
                info(dlg, "已有该策略腿", text)

        def _open_folder() -> None:
            exp_id = _selected_id()
            if not exp_id:
                warn(dlg, "还没选中", "请先在表里点一行。")
                return
            bundle = load_report_bundle(root, exp_id)
            _open_path(str(bundle.get("folder") or ""))

        query_btn.clicked.connect(_do_query)
        header.sectionClicked.connect(_on_header_clicked)
        open_folder_btn.clicked.connect(_open_folder)
        batch_del_btn.clicked.connect(_delete_batch)
        close_btn.clicked.connect(dlg.accept)
        table.doubleClicked.connect(lambda *_: _show_report())
        _do_query()
        dlg.exec()

    def _apply_restore_leg(self, bundle: dict[str, Any]) -> tuple[str, str]:
        """把一份回测归档里的策略腿加进「策略腿」页，返回（结果, 给用户看的话）。

        结果：added=已新增并切页，duplicate=已有完全一致的腿，failed=做不了。

        本页的 window 是构造时传进来的主窗口属性，把 QWidget.window() 这个方法名遮住了，
        所以只能写 self.window；写成 self.window() 会当成调用主窗口对象，
        抛 TypeError: 'MainWindow' object is not callable（67.22.2 修的就是这一处）。
        """
        leg, why = leg_from_report_bundle(bundle)
        if leg is None:
            return "failed", why
        window = self.window
        if window is None:
            return "failed", "主窗口还没准备好，先打开一次「策略腿」页再回来恢复。"
        pages = getattr(window, "_pages", None)
        legs_page = pages.get("strategy_legs") if isinstance(pages, dict) else None
        restore = getattr(legs_page, "restore_leg", None)
        if not callable(restore):
            return "failed", "「策略腿」页还没准备好，先打开一次再回来恢复。"
        added, seq = restore(leg)
        if not added:
            return "duplicate", f"已有该策略腿，序号[{seq}]，没有重复添加。"
        navigate = getattr(window, "navigate", None)
        if callable(navigate):
            navigate("strategy_legs")
        return "added", (
            f"已恢复策略腿：{leg.get('symbol') or ''}（序号[{seq}]）。"
            "已切到「策略腿」页，确认后点保存。"
        )

    def _export_backtest(self) -> None:
        report = self.context.root_dir / "data" / "backtest_last.json"
        if not report.exists():
            warn(self, "还不能导出", "请先点「开始历史回测」，跑完后再导出。")
            return
        if self._running:
            return
        from src.export.book import default_workbook_path

        default = default_workbook_path(self.context.root_dir)
        path, _ = QFileDialog.getSaveFileName(
            self, "导出历史回测到统一 Excel", str(default), "Excel 文件 (*.xlsx)"
        )
        if not path:
            return
        self._begin("正在追加到统一 Excel…")

        def _work() -> None:
            try:
                from src.export.bundle import export_backtest

                out, summary_added, trade_added, summary_total, trade_total = export_backtest(
                    self.context.root_dir, path
                )
                text = (
                    f"已追加到多张表，原来的记录还在：\n"
                    f"回测摘要 新增 {summary_added} 行，合计 {summary_total} 行\n"
                    f"回测成交 新增 {trade_added} 行，合计 {trade_total} 行\n"
                    f"回测信号 已追加本次没开成的信号和原因\n"
                    f"回测报告全文 已追加界面完整报告"
                    f"（在「回测信号」右边；若 Excel 正开着原文件，可能写到了另一份）\n\n"
                    f"文件：\n{out}\n\n"
                    f"不想翻 Excel 时，可点「查看历史报告」按日期/品种查询。"
                )
                self.context.emit_log(
                    f"历史回测已追加到 {out} | 摘要新增{summary_added}合计{summary_total}"
                    f" | 成交新增{trade_added}合计{trade_total}"
                )
                self.context.bridge.task_done.emit("export_done", text)
            except Exception as exc:  # noqa: BLE001
                logger.exception("导出历史回测失败")
                self.context.bridge.task_done.emit("export_error", str(exc))

        threading.Thread(target=_work, name="QtBacktestExport", daemon=True).start()

    def _factor_decay(self) -> None:
        if self._running:
            return
        self._begin("正在画因子衰减图…")

        def _work() -> None:
            try:
                from src.export.factor_decay_plot import factor_summary, write_factor_decay_plot

                path, frame = write_factor_decay_plot(self.context.root_dir)
                lines = [f"已保存 {path}", f"一共 {len(frame)} 笔带四因子分数的成交。"]
                summary = factor_summary(frame)
                for row in summary.to_dict(orient="records"):
                    lines.append(
                        f"{row['因子']}：总盈亏 {row['总盈亏']:.2f}，有分摊 {row['交易次数']} 笔，"
                        f"赚钱 {row['盈利次数']} 笔"
                    )
                self.context.bridge.task_done.emit("decay_done", (str(path), "\n".join(lines)))
            except Exception as exc:  # noqa: BLE001
                logger.exception("画出因子衰减图失败")
                self.context.bridge.task_done.emit("decay_error", str(exc))

        threading.Thread(target=_work, name="QtFactorDecay", daemon=True).start()

    def _sync_to_optimize(self) -> None:
        from src.data.periods import period_label

        engine = str(self.engine.currentData() or "")
        self.context.research_prefill = {
            "engine": engine,
            "symbol": self.symbol.currentText().strip(),
            "timeframe": period_label(read_period(self.timeframe)),
            "trail": period_label(read_period(self.trail)),
            "night": self.include_night.isChecked(),
            "start": date_text(self.start),
            "end": date_text(self.end),
        }
        info(
            self,
            "已同步",
            "策略、品种、周期、夜盘和日期已准备复制到「策略优化」页。\n"
            "切到那个页时自动填入；其余参数仍按配置页。",
        )
        self.context.emit_log(
            f"已把历史回测条件同步到策略优化页：{engine} {self.symbol.currentText().strip()} "
            f"{date_text(self.start)}~{date_text(self.end)}"
        )

    def _write_to_config(self) -> None:
        symbol = self.symbol.currentText().strip()
        if not symbol:
            warn(self, "还没有品种", "请先在历史回测页选一个合约，再写入配置页。")
            return
        from src.data.quote_check import is_ths_source, normalize_source
        from src.data.periods import period_label

        engine = str(self.engine.currentData() or "")
        source_label = self.source.currentText()
        keep_source = is_ths_source(source_label)
        timeframe = read_period(self.timeframe)
        trail = read_period(self.trail)
        flatten = self.flatten.isChecked()
        if not confirm(
            self,
            "写入配置页",
            "下面内容会写入配置并保存。实盘以后按这套策略和手数跑。\n"
            "账户权益仍是当前余额；回测日期不写入。\n\n"
            f"策略  {self.engine.currentText()}\n"
            f"品种  {symbol}\n"
            f"信号周期  {period_label(timeframe)}    止损周期  {period_label(trail)}\n"
            f"行情来源  {'同花顺图不写入实盘（配置页仍用现在那家）' if keep_source else source_label}\n"
            f"收盘清仓  {'开' if flatten else '关'}\n\n"
            "确定写入？",
            ok_text="写入并保存",
            cancel_text="不写入",
        ):
            return
        cfg = self.context.clone_cfg()
        strategy = cfg.setdefault("strategy", {})
        strategy["engine"] = engine
        strategy["timeframe"] = timeframe
        strategy["trail_timeframe"] = trail
        strategy["flatten_at_close"] = flatten
        # 策略腿是唯一来源：命中这条合约的腿就改它；没有腿才退回全局。
        legs = strategy.get("legs")
        if isinstance(legs, list) and legs:
            from src.strategy.leg_config import (
                LEG_PARAMS_VERSION,
                derive_from_legs,
                normalize_strategy_legs,
                snapshot_leg_params,
            )

            target = next(
                (
                    leg
                    for leg in legs
                    if isinstance(leg, dict)
                    and str(leg.get("symbol") or "").lower() == symbol.lower()
                ),
                None,
            )
            if target is None:
                target = {
                    "symbol": symbol,
                    "engine": engine,
                    "timeframe": timeframe,
                    "trail_timeframe": trail,
                    "params": snapshot_leg_params(strategy),
                    "params_version": LEG_PARAMS_VERSION,
                    "modules": {},
                }
                legs.append(target)
            else:
                # 已有腿保留自己的参数，只换引擎、周期和止损周期。
                target["engine"] = engine
                target["timeframe"] = timeframe
                target["trail_timeframe"] = trail
                target.setdefault("params", snapshot_leg_params(strategy))
                target.setdefault("params_version", LEG_PARAMS_VERSION)
                target.setdefault("modules", {})
            # 回写全局派生字段（engine/timeframe/symbols/多品种名单），和策略腿页保存一致。
            derive_from_legs(cfg)
            normalize_strategy_legs(cfg)
        else:
            symbols = [str(x) for x in (strategy.get("symbols") or []) if str(x)]
            if symbol.lower() not in {x.lower() for x in symbols}:
                symbols.insert(0, symbol)
            strategy["symbols"] = symbols
        if not keep_source:
            cfg.setdefault("data", {})["source"] = normalize_source(source_label)
        source_risk = self.context.cfg.get("risk") or {}
        risk = cfg.setdefault("risk", {})
        # 账户权益不写：配置页的权益仍是实盘余额，回测页手填的只影响这次回测。
        risk["sizing_mode"] = str(self.sizing.currentData() or source_risk.get("sizing_mode") or "risk_pct")
        risk["risk_per_trade_pct"] = float(self.risk_pct.value())
        risk["margin_usage_pct"] = float(self.margin_usage.value())
        risk["min_volume"] = int(self.min_volume.value())
        from src.risk.limits_view import RiskLimitsView

        RiskLimitsView.from_values(
            max_daily_loss=float(self.max_loss.value()),
            min_order_interval_sec=int(self.interval.value()),
            max_orders_per_day=int(self.max_orders.value()),
        ).apply_to_risk(risk)
        risk.pop("margin_per_lot", None)
        risk.pop("max_position", None)
        cfg.setdefault("trade", {})["volume"] = int(self.volume_ro.value())
        self.context.save(cfg)
        blocked = sync_after_config_write(self.window)
        tail = (
            f"\n有未保存改动的页没有自动刷新：{blocked}。请自己确认后再保存。"
            if blocked
            else "\n「交易配置」与「策略腿」页已按新配置刷新。"
        )
        info(
            self,
            "已写入",
            "交易配置已换成历史回测本页的策略、品种、周期、来源与收盘清仓，并保存。\n"
            "账户权益没有改，仍是配置页的实盘余额。"
            + tail,
        )
        self.context.emit_log(f"历史回测参数已写入配置并保存：{engine} {symbol}")
    # ---------- 页面配置持久化 ----------
    def _page_state_path(self) -> Path:
        return self.context.root_dir / "data" / "backtest_page_state.json"

    def _collect_page_state(self) -> dict[str, Any]:
        def qd(d):
            return (d.year(), d.month(), d.day())
        return {
            "version": 1,
            "saved_at": datetime.now().isoformat(timespec="seconds"),
            "symbol": self.symbol.currentText().strip(),
            "engine": self.engine.currentText(),
            "timeframe": self.timeframe.currentText(),
            "trail": self.trail.currentText(),
            "range": self.range.currentText(),
            "start": qd(self.start.date()),
            "end": qd(self.end.date()),
            "include_night": self.include_night.isChecked(),
            "flatten": self.flatten.isChecked(),
            "rollover": self.rollover.isChecked(),
            "chain": self.chain.isChecked(),
            "source": self.source.currentText(),
            "fill_next_open": self.fill_next_open.isChecked(),
            "mirror": self.mirror.isChecked(),
            "exchange_limits": self.exchange_limits.isChecked(),
            "use_kelly": self.use_kelly.isChecked(),
            "vol_margin_budget": self.vol_margin_budget.isChecked(),
            "slippage": float(self.slippage.value()),
            "limits_on": self.limits_on.isChecked(),
            "smart_scheme": self.smart_scheme.currentData(),
            "sizing": self.sizing.currentData(),
            "capital": float(self.capital.value()),
            "risk_pct": float(self.risk_pct.value()),
            "margin_usage": float(self.margin_usage.value()),
            "volume_ro": int(self.volume_ro.value()),
            "min_volume": int(self.min_volume.value()),
            "max_loss": float(self.max_loss.value()),
            "interval": int(self.interval.value()),
            "max_orders": int(self.max_orders.value()),
            "ev_enabled": self.ev_enabled.isChecked(),
            "ev_stress": self.ev_stress.isChecked(),
            "ev_gate": self.ev_gate.isChecked(),
            "ev_pf": float(self.ev_pf.value()),
            "ev_r": float(self.ev_r.value()),
            "ev_calmar": float(self.ev_calmar.value()),
            "ev_dd": float(self.ev_dd.value()),
            "ev_trades": int(self.ev_trades.value()),
            "ev_observe": int(self.ev_observe.value()),
            "ev_streak": int(self.ev_streak.value()),
        }

    def _apply_page_state(self, state: dict[str, Any]) -> None:
        def gd(tup):
            return QDate(tup[0], tup[1], tup[2])
        s = state
        try:
            if s.get("symbol"):
                self.symbol.setCurrentText(str(s["symbol"]))
            if s.get("engine"):
                self.engine.setCurrentText(str(s["engine"]))
            if s.get("timeframe"):
                self.timeframe.setCurrentText(str(s["timeframe"]))
            if s.get("trail"):
                self.trail.setCurrentText(str(s["trail"]))
            if s.get("range"):
                self.range.setCurrentText(str(s["range"]))
            if isinstance(s.get("start"), (list, tuple)) and len(s["start"]) == 3:
                self.start.setDate(gd(s["start"]))
            if isinstance(s.get("end"), (list, tuple)) and len(s["end"]) == 3:
                self.end.setDate(gd(s["end"]))
            if "include_night" in s:
                self.include_night.setChecked(bool(s["include_night"]))
            if "flatten" in s:
                self.flatten.setChecked(bool(s["flatten"]))
            if "rollover" in s:
                self.rollover.setChecked(bool(s["rollover"]))
            if "chain" in s:
                self.chain.setChecked(bool(s["chain"]))
            if s.get("source"):
                self.source.setCurrentText(str(s["source"]))
            if "fill_next_open" in s:
                self.fill_next_open.setChecked(bool(s["fill_next_open"]))
            if "mirror" in s:
                self.mirror.setChecked(bool(s["mirror"]))
            if "exchange_limits" in s:
                self.exchange_limits.setChecked(bool(s["exchange_limits"]))
            if "use_kelly" in s:
                self.use_kelly.setChecked(bool(s["use_kelly"]))
            # 旧的页面记忆没有这一项时保持不勾，不从别的页把实盘开关抄过来。
            if "vol_margin_budget" in s:
                self.vol_margin_budget.setChecked(bool(s["vol_margin_budget"]))
            if "slippage" in s:
                self.slippage.setValue(float(s["slippage"]))
            if "limits_on" in s:
                self.limits_on.setChecked(bool(s["limits_on"]))
            if "smart_scheme" in s:
                smart_idx = self.smart_scheme.findData(str(s.get("smart_scheme") or ""))
                if smart_idx >= 0:
                    self.smart_scheme.setCurrentIndex(smart_idx)
            if "sizing" in s:
                idx = self.sizing.findData(s["sizing"])
                if idx >= 0:
                    self.sizing.setCurrentIndex(idx)
            if "capital" in s:
                self.capital.setValue(float(s["capital"]))
            if "risk_pct" in s:
                self.risk_pct.setValue(float(s["risk_pct"]))
            if "margin_usage" in s:
                self.margin_usage.setValue(float(s["margin_usage"]))
            if "volume_ro" in s:
                self.volume_ro.setValue(int(s["volume_ro"]))
            if "min_volume" in s:
                self.min_volume.setValue(int(s["min_volume"]))
            if "max_loss" in s:
                self.max_loss.setValue(float(s["max_loss"]))
            if "interval" in s:
                self.interval.setValue(int(s["interval"]))
            if "max_orders" in s:
                self.max_orders.setValue(int(s["max_orders"]))
            if "ev_enabled" in s:
                self.ev_enabled.setChecked(bool(s["ev_enabled"]))
            if "ev_stress" in s:
                self.ev_stress.setChecked(bool(s["ev_stress"]))
            if "ev_gate" in s:
                self.ev_gate.setChecked(bool(s["ev_gate"]))
            if "ev_pf" in s:
                self.ev_pf.setValue(float(s["ev_pf"]))
            if "ev_r" in s:
                self.ev_r.setValue(float(s["ev_r"]))
            if "ev_calmar" in s:
                self.ev_calmar.setValue(float(s["ev_calmar"]))
            if "ev_dd" in s:
                self.ev_dd.setValue(float(s["ev_dd"]))
            if "ev_trades" in s:
                self.ev_trades.setValue(int(s["ev_trades"]))
            if "ev_observe" in s:
                self.ev_observe.setValue(int(s["ev_observe"]))
            if "ev_streak" in s:
                self.ev_streak.setValue(int(s["ev_streak"]))
        except Exception as exc:  # noqa: BLE001
            logger.warning("恢复回测页配置失败（跳过不匹配的字段）: {}", exc)

    def _save_page_state(self) -> None:
        path = self._page_state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            state = self._collect_page_state()
            path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            self.status.setText(f"✓ 已保存到 {path.name}（{state.get('saved_at', '')}）")
        except Exception as exc:  # noqa: BLE001
            logger.error("保存回测页配置失败: {}", exc)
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
            self._refresh_symbols()
            msg = f"已加载保存的配置（{state.get('saved_at', '?')}）"
            self.status.setText(msg)
            if show_message:
                from src.qt_ui.helpers import info
                info(self, "已加载", msg)
        except Exception as exc:  # noqa: BLE001
            logger.error("加载回测页配置失败: {}", exc)
            if show_message:
                from src.qt_ui.helpers import error
                error(self, "加载失败", f"读 {path} 出错：{exc}")


def _form() -> Any:
    from src.qt_ui.widgets.card import FormGrid

    return FormGrid()


def _spin(
    form: Any, label: str, low: float, high: float, decimals: int, hint: str = ""
) -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setRange(low, high)
    box.setDecimals(decimals)
    box.setSingleStep(0.01)
    form.add(label, box, hint)
    return box


def _int_spin(form: Any, label: str, low: int, high: int, hint: str = "") -> QSpinBox:
    box = QSpinBox()
    box.setRange(low, high)
    form.add(label, box, hint)
    return box


def _as_float(value: object, default: float) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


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
