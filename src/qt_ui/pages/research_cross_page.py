"""交叉测试独立页：策略 × 合约 × 周期交叉匹配，每组跑一遍历史回测。

后台线程只通过 AppContext.post_to_main 回主线程更新界面，结果写 data/symbol_picks.json。
"""

from __future__ import annotations

import threading
from datetime import timedelta
from typing import Any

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
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.pages.backtest_page import date_edit as _date_edit, date_text as _date_text
from src.qt_ui.pages.research_factor_page import CROSS_PREFILL_EVENT
from src.qt_ui.pages.research_page import _symbols_from_cfg
from src.qt_ui.widgets.card import Card, FormGrid
from src.qt_ui.widgets.dialogs import error, info, warn

from src.backtest.portfolio import MODE_LABELS

# 组合权重下拉的 labels，直接从 MODE_LABELS 生成——以后加新 mode 只改一处。
PORTFOLIO_WEIGHTS = tuple(MODE_LABELS.values())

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
        # 因子挖掘页识别完市场状态后，把可用引擎勾进这里；只勾选，不自动开始。
        self.context.events.subscribe(CROSS_PREFILL_EVENT, self._on_prefill_engines)

    # ---------- 界面 ----------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        columns = QHBoxLayout()
        columns.setSpacing(10)
        # 条件块比页面高时滚动，不让 Qt 压缩列表行距（列表有固定高度，压缩会互相贴住）。
        left = QScrollArea()
        left.setWidgetResizable(True)
        left.setFrameShape(QFrame.NoFrame)
        left.setWidget(self._build_form_card())
        columns.addWidget(left, 2)
        columns.addWidget(self._build_result_card(), 3)
        root.addLayout(columns, 1)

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

        self.interval = QSpinBox()
        self.interval.setRange(0, 86400)
        self.interval.setSuffix(" 秒")
        self.interval.setValue(max(0, _as_int(risk.get("min_order_interval_sec"), 0)))
        form.add("开仓间隔", self.interval, "本页显示值")

        self.max_orders = QSpinBox()
        self.max_orders.setRange(1, 10000)
        self.max_orders.setValue(max(1, _as_int(risk.get("max_orders_per_day"), 1)))
        form.add("每天最多开仓", self.max_orders, "本页显示值")

        self.flatten = QCheckBox("收盘前清仓")
        self.flatten.setChecked(bool(strategy.get("flatten_at_close")))
        form.add("收盘清仓", self.flatten)

        self.weight = QComboBox()
        for label in PORTFOLIO_WEIGHTS:
            self.weight.addItem(label)
        form.add("组合权重", self.weight, "「组合回测」用；固定上限时还要填下一行的单品种上限")

        self.cap_pct = QDoubleSpinBox()
        self.cap_pct.setRange(0.0, 100.0)
        self.cap_pct.setDecimals(1)
        self.cap_pct.setSuffix(" %")
        self.cap_pct.setValue(20.0)
        form.add("单品种上限", self.cap_pct, "「固定上限」权重用；每个品种最多占初始资金的比例")

        self.use_legs = QCheckBox("按策略腿配置（不同策略/周期）")
        self.use_legs.setToolTip("勾上=用「策略腿」页的合约/策略/周期跑组合回测，不再看上面的品种勾选")
        form.add("组合腿", self.use_legs, "勾上=用「策略腿」页的合约/策略/周期跑组合回测")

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
        self.portfolio_btn = QPushButton("组合回测（勾选的品种）")
        self.portfolio_btn.setObjectName("Ghost")
        self.portfolio_btn.clicked.connect(self.portfolio_backtest)
        tools.addWidget(self.portfolio_btn, 2, 0, 1, 2)
        self.export_btn = QPushButton("导出本次交叉测试")
        self.export_btn.setObjectName("Ghost")
        self.export_btn.clicked.connect(self.export_cross)
        tools.addWidget(self.export_btn, 3, 0, 1, 2)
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
        self.capital.setValue(_as_float(risk.get("capital"), 0.0))
        self.volume.setValue(max(1, _as_int(trade.get("volume"), 1)))
        self.risk_pct.setValue(_as_float(risk.get("risk_per_trade_pct"), 0.0))
        self.interval.setValue(max(0, _as_int(risk.get("min_order_interval_sec"), 0)))
        self.max_orders.setValue(max(1, _as_int(risk.get("max_orders_per_day"), 1)))
        self.flatten.setChecked(bool(strategy.get("flatten_at_close")))
        self._fill_symbols()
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

    def _on_date_edited(self, _value: Any) -> None:
        """手动改日期就说明要自定义区间，跟着切换预设。"""
        if self.date_range.currentText() != "自定义":
            self.date_range.setCurrentText("自定义")

    # ---------- 运行 ----------
    def start(self) -> None:
        if self._running:
            return
        engine_codes = _checked_codes(self.engine_list)
        symbol_codes = _checked_codes(self.symbol_list)
        periods = _checked_codes(self.period_list)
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
        cfg = self.context.clone_cfg()
        cfg.setdefault("data", {})["source"] = normalize_source(self.source.currentText())

        self._running = True
        self._cancel.clear()
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        combo = len(engines) * len(contracts) * len(periods)
        self.status.setText(f"正在交叉匹配，共 {combo} 组，请稍候…")
        self.context.emit_log(
            f"开始交叉测试：{len(engines)} 套策略 × {len(contracts)} 个合约 × {len(periods)} 个周期 = {combo} 组"
        )

        def _work() -> None:
            try:
                from src.screen.picker import format_report, save_picks, screen_cross_parallel

                result = screen_cross_parallel(
                    cfg,
                    settings,
                    universe=contracts,
                    engines=engines,
                    periods=periods,
                    on_progress=self._progress,
                    cancel=self._cancel.is_set,
                )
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
                self.context.post_to_main(lambda: self._finish(text, result))
            except Exception as exc:  # noqa: BLE001 - 后台异常统一回主线程提示
                message = str(exc)
                self.context.post_to_main(lambda m=message: self._fail(m))

        threading.Thread(target=_work, name="QtCrossTest", daemon=True).start()

    def _progress(self, index: int, total: int, label: str) -> None:
        """进度只更新状态标签，不逐条写日志。"""
        self.context.post_to_main(lambda i=index, t=total, text=label: self._show_progress(i, t, text))

    def _show_progress(self, index: int, total: int, label: str) -> None:
        if not self._running:
            return
        self.status.setText(f"正在测 {index}/{total}：{label}")

    def _finish(self, text: str, result: dict[str, Any]) -> None:
        self._running = False
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.output.setPlainText(text)
        rows = result.get("rows") or []
        self._last_rows = [dict(row) for row in rows]
        better = sum(1 for row in rows if str(row.get("picked") or "") == "较好")
        suffix = "（已停止）" if result.get("stopped") else ""
        self.status.setText(f"完成{suffix}：{len(rows)} 组，较好 {better} 组。")
        self.context.emit_log(f"交叉测试完成：{len(rows)} 组，较好 {better} 组")

    def _fail(self, message: str) -> None:
        self._running = False
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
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
        self.context.emit_log("已请求停止交叉测试")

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

    def portfolio_backtest(self) -> None:
        """按勾选的品种（或策略腿）跑组合回测：共享资金、按权重汇总保证金和回撤。只读，不改配置。"""
        if self._running:
            info(self, "正在测试", "上一轮还没结束。可以点「停止」。")
            return
        use_legs = self.use_legs.isChecked()
        legs = None
        if use_legs:
            from src.strategy.leg_config import parse_legs

            legs = parse_legs(self.context.cfg)
            if len(legs) < 2:
                warn(
                    self,
                    "策略腿不够",
                    "配置里的 strategy.legs 至少要有 2 条腿（合约 + 策略 + 周期各不相同）。\n"
                    "没写 legs 时，会按「品种与合约.xlsx」启用的合约各生成一条腿。",
                )
                return
            symbols = [str(item["symbol"]) for item in legs]
        else:
            symbols = _checked_codes(self.symbol_list)
            if len(symbols) < 2:
                warn(self, "品种不够", "组合回测至少勾 2 个品种，才能看同时持仓和相关性。")
                return
        try:
            start, end = self._date_range()
        except ValueError as exc:
            error(self, "日期不对", str(exc))
            return
        cap_pct = float(self.cap_pct.value())
        if cap_pct <= 0 or cap_pct > 100:
            error(self, "数字不对", "单品种上限要在 0～100 之间。")
            return

        from src.backtest.portfolio import MODE_LABELS

        label = self.weight.currentText() or "等权"
        mode = {text: key for key, text in MODE_LABELS.items()}.get(label, "equal")
        caps = {code: cap_pct / 100.0 for code in symbols} if mode == "fixed" else None

        cfg = self.context.clone_cfg()
        from src.data.quote_check import normalize_source

        cfg.setdefault("data", {})["source"] = normalize_source(self.source.currentText())
        capital = float(self.capital.value()) or None

        # 组合风控参数（risk_per_trade_pct / max_daily_loss / margin_usage_pct /
        # risk.portfolio.max_heat_pct / backtest.allowed_slip_ticks）
        # 统一由风控管理页（risk_page）维护，run_portfolio_backtest 直接从 cfg 读取。

        self._begin_run(f"正在跑组合回测（{len(symbols)} 条腿 · {label}）…")
        self.context.emit_log(f"开始组合回测：{len(symbols)} 条腿 · {label}")

        def _work() -> None:
            try:
                from src.backtest.portfolio import format_portfolio_lines, run_portfolio_backtest

                out = run_portfolio_backtest(
                    cfg,
                    symbols,
                    legs=legs,
                    mode=mode,
                    caps=caps,
                    initial_capital=capital,
                    start_date=start or None,
                    end_date=end or None,
                    on_progress=self._progress,
                    cancel=self._cancel.is_set,
                )
                text = "\n".join(format_portfolio_lines(out))
                self.context.post_to_main(lambda: self._finish_portfolio(text))
            except Exception as exc:  # noqa: BLE001 - 后台异常统一回主线程提示
                message = str(exc)
                self.context.post_to_main(lambda m=message: self._fail(m))

        threading.Thread(target=_work, name="QtCrossPortfolio", daemon=True).start()

    def _finish_portfolio(self, text: str) -> None:
        self._end_run()
        self._last_rows = []
        self.output.setPlainText(text)
        self.status.setText("组合回测完成。")
        self.context.emit_log("组合回测完成")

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
