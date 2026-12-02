"""交叉测试独立页：策略 × 合约 × 周期交叉匹配，每组跑一遍历史回测。

后台线程只通过 AppContext.post_to_main 回主线程更新界面，结果写 data/symbol_picks.json。
"""

from __future__ import annotations

import threading
from datetime import timedelta
from typing import Any

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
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
from src.qt_ui.widgets.dialogs import error, warn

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


class CrossTestPage(QWidget):
    """交叉测试页：左侧勾选条件，右侧显示报告。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._running = False
        self._cancel = threading.Event()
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
        form.add("品种", self.symbol_list)

        self.engine_list = QListWidget()
        self.engine_list.setFixedHeight(160)
        form.add("策略", self.engine_list)
        self._fill_engines()

        self.period_list = QListWidget()
        self.period_list.setFixedHeight(130)
        form.add("周期", self.period_list)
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
        form.add("开始日期", self.date_start)

        self.date_end = _date_edit(today)
        self.date_end.setToolTip("改这里会自动把上面的「日期」切到自定义")
        self.date_end.dateChanged.connect(self._on_date_edited)
        form.add("结束日期", self.date_end)

        risk = self.context.cfg.get("risk") or {}
        strategy = self.context.cfg.get("strategy") or {}
        trade = self.context.cfg.get("trade") or {}

        self.capital = QDoubleSpinBox()
        self.capital.setRange(0.0, 1e9)
        self.capital.setDecimals(2)
        self.capital.setSingleStep(1000.0)
        self.capital.setSuffix(" 元")
        self.capital.setValue(_as_float(risk.get("capital"), 0.0))
        form.add("账户权益", self.capital)

        self.volume = QSpinBox()
        self.volume.setRange(1, 10000)
        self.volume.setValue(max(1, _as_int(trade.get("volume"), 1)))
        form.add("手数", self.volume)

        self.risk_pct = QDoubleSpinBox()
        self.risk_pct.setRange(0.0, 100.0)
        self.risk_pct.setDecimals(2)
        self.risk_pct.setSuffix(" %")
        self.risk_pct.setValue(_as_float(risk.get("risk_per_trade_pct"), 0.0))
        form.add("每笔风险", self.risk_pct)

        self.interval = QSpinBox()
        self.interval.setRange(0, 86400)
        self.interval.setSuffix(" 秒")
        self.interval.setValue(max(0, _as_int(risk.get("min_order_interval_sec"), 0)))
        form.add("开仓间隔", self.interval)

        self.max_orders = QSpinBox()
        self.max_orders.setRange(1, 10000)
        self.max_orders.setValue(max(1, _as_int(risk.get("max_orders_per_day"), 1)))
        form.add("每天最多开仓", self.max_orders)

        self.flatten = QCheckBox("收盘前清仓")
        self.flatten.setChecked(bool(strategy.get("flatten_at_close")))
        form.add("收盘清仓", self.flatten)

        from src.data.quote_check import SOURCE_LABELS, normalize_source

        self.source = QComboBox()
        self.source.addItems(list(SOURCE_LABELS))
        current_source = normalize_source(str((self.context.cfg.get("data") or {}).get("source") or ""))
        for index in range(self.source.count()):
            if normalize_source(self.source.itemText(index)) == current_source:
                self.source.setCurrentIndex(index)
                break
        form.add("行情源", self.source)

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

        self.status = QLabel("勾选条件后点「开始交叉测试」。")
        self.status.setObjectName("CardNote")
        self.status.setWordWrap(True)
        card.body().addWidget(self.status)
        card.body().addStretch(1)
        return card

    def _build_result_card(self) -> Card:
        card = Card("测试结果", "报告同时保存在 data/symbol_picks.json")
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setPlaceholderText("点「开始交叉测试」后，这里显示每个策略、合约、周期组合的成绩")
        card.body().addWidget(self.output, 1)
        return card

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
        better = sum(1 for row in rows if str(row.get("picked") or "") == "较好")
        suffix = "（已停止）" if result.get("stopped") else ""
        self.status.setText(f"完成{suffix}：{len(rows)} 组，较好 {better} 组。")
        self.context.emit_log(f"交叉测试完成：{len(rows)} 组，较好 {better} 组")

    def _fail(self, message: str) -> None:
        self._running = False
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.status.setText("交叉测试失败")
        self.output.setPlainText(f"交叉测试失败：\n{message}")
        self.context.emit_log(f"交叉测试失败: {message}")
        error(self, "交叉测试失败", message)

    def stop(self) -> None:
        if not self._running:
            self.status.setText("现在没有在做交叉测试。")
            return
        self._cancel.set()
        self.stop_btn.setEnabled(False)
        self.status.setText("已请求停止，当前组合跑完就停。")
        self.context.emit_log("已请求停止交叉测试")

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
