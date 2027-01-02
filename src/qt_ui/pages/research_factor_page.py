"""因子挖掘页：从旧版「策略研究 / 因子挖掘」迁移。

左侧按旧版顺序放「因子数据需求」「挖掘条件」「过关条目」，右侧看研究报告。
后台线程拉 K 线、扫因子、写候选池，结果只通过 context.post_to_main 回主线程；
不下单、不改交易配置。红灯时「开始因子挖掘」保持禁用。
"""

from __future__ import annotations

import threading
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from loguru import logger
from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.models.catalog import period_combo, read_period
from src.qt_ui.pages.backtest_page import date_edit, date_text
from src.qt_ui.pages.research_page import _symbols_from_cfg
from src.qt_ui.theme import tokens
from src.qt_ui.widgets.card import Card, FormGrid
from src.qt_ui.widgets.dialogs import error, info, warn, wrap_slot
from src.research.expressions import parse_expr_text as _parse_expr_text

SCOPE_CURRENT = "只扫当前这个"
SCOPE_ALL = "扫关注名单全部"
GOAL_FACTOR = "因子筛选"
GOAL_REGIME = "状态识别"
GOAL_ALL = "全流程"
GOALS = (GOAL_FACTOR, GOAL_REGIME, GOAL_ALL)
RANGE_OPTIONS = ("全部可用", "最近3天", "最近7天", "最近14天", "自定义")
LIGHT_KEYS = (
    ("kline", "K线"),
    ("oi", "持仓量"),
    ("cross", "跨品种"),
    ("fresh", "新鲜度"),
    ("lock", "样本外"),
)
LIGHT_COLORS = {
    "green": ("#14532D", "#BBF7D0"),
    "yellow": ("#713F12", "#FDE68A"),
    "red": ("#7F1D1D", "#FECACA"),
    "off": ("#374151", "#D1D5DB"),
}
LIGHT_MARKS = {"green": "绿", "yellow": "黄", "red": "红", "off": "—"}
SUMMARY_COLORS = {"green": "#4ADE80", "yellow": "#FBBF24", "red": "#F87171"}
CROSS_PREFILL_EVENT = "cross_prefill_engines"


def _clean_date(raw: str) -> str | None:
    """把界面上的日期收成 YYYY-MM-DD；空字符串表示不限制。"""
    text = str(raw or "").strip().replace("/", "-").replace(".", "-")
    return text or None


def _valid_date(text: str) -> bool:
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def _resolve_range(preset: str, start_raw: str, end_raw: str) -> tuple[str | None, str | None]:
    """把「时间段」选项换成具体起止日期，None 表示不截。"""
    today = date.today()
    if preset == "最近3天":
        return (today - timedelta(days=3)).isoformat(), today.isoformat()
    if preset == "最近7天":
        return (today - timedelta(days=7)).isoformat(), today.isoformat()
    if preset == "最近14天":
        return (today - timedelta(days=14)).isoformat(), today.isoformat()
    if preset == "自定义":
        return _clean_date(start_raw), _clean_date(end_raw)
    return None, None


def _extend_end_for_night(end: str | None, include_night: bool) -> str | None:
    """勾了「含当晚夜盘」时，只把这次取数的结束日往后推一天，不回写日期框。"""
    if not end or not include_night:
        return end
    try:
        day = date.fromisoformat(str(end))
    except ValueError:
        return end
    return (day + timedelta(days=1)).isoformat()


class FactorMiningPage(QWidget):
    """因子挖掘与研究目标执行页。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._running = False
        self._backfill_busy = False
        self._backfill_cancel: threading.Event | None = None
        self._last_overall = ""
        self.light_labels: dict[str, QLabel] = {}
        self.pick_boxes: dict[str, QCheckBox] = {}
        self._build_ui()
        self._setup_page_state()

    def _setup_page_state(self) -> None:
        """记住挖掘目标、条件、时间段和表达式；结束日期默认仍跟今天走。"""
        from src.qt_ui.page_state import PageState

        self._page_state = PageState(self.context, "research_factor")
        for key, widget in (
            ("goal", self.goal),
            ("mode", self.mode),
            ("require_oi", self.require_oi),
            ("offhours", self.offhours),
            ("source", self.source),
            ("symbol", self.symbol),
            ("scope", self.scope),
            ("period", self.period),
            ("range", self.range),
            ("start", self.start),
            ("night", self.night),
            ("cross", self.cross),
            ("expr", self.expr_edit),
            ("include_alpha", self.include_alpha),
        ):
            self._page_state.bind(key, widget)
        self._page_state.bind("end", self.end, rolling_today=True)
        self._page_state.restore()

    # ------------------------------ 构建 ------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.NoFrame)
        left_host = QWidget()
        left_layout = QVBoxLayout(left_host)
        left_layout.setContentsMargins(0, 0, 8, 0)
        left_layout.setSpacing(10)
        left_layout.addWidget(self._build_data_card())
        left_layout.addWidget(self._build_condition_card())
        left_layout.addWidget(self._build_picks_card())
        left_layout.addWidget(self._build_actions())
        left_layout.addStretch(1)
        left_scroll.setWidget(left_host)

        right_card = Card(
            "因子研究报告",
            "每次运行都会在 data/factor_mining/runs/ 下留 report.md 与 results.json。",
        )
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setPlaceholderText("点「开始因子挖掘」后在这里显示报告")
        right_card.body().addWidget(self.output, 1)

        # 用 QSplitter 组合左右分栏（用户可拖动中间分隔线）
        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(left_scroll)
        splitter.addWidget(right_card)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([450, 700])
        root.addWidget(splitter, 1)

    def _build_data_card(self) -> Card:
        """因子挖掘基础数据：五盏灯、模式、OI 开关、检查与补齐按钮。"""
        from src.research.data_requirements import MODE_LABELS

        card = Card("因子数据需求", "打开后自动检查当前品种和周期。红灯不能开始扫描。")
        self.light_summary = QLabel("打开后自动检查当前品种和周期。红灯不能开始扫描。")
        self.light_summary.setObjectName("CardNote")
        self.light_summary.setWordWrap(True)
        card.body().addWidget(self.light_summary)

        lights = QGridLayout()
        lights.setHorizontalSpacing(5)
        lights.setVerticalSpacing(4)
        for index, (key, label) in enumerate(LIGHT_KEYS):
            chip = QLabel(f"{label} —")
            chip.setStyleSheet(
                "background-color: #374151; color: #D1D5DB;"
                " border-radius: 8px; padding: 2px 8px;"
            )
            # 三盏一行，窄窗口下也不会把左侧整块撑出横向滚动条。
            lights.addWidget(chip, index // 3, index % 3)
            self.light_labels[key] = chip
        lights.setColumnStretch(2, 1)
        card.body().addLayout(lights)

        form = FormGrid()

        self.goal = QComboBox()
        self.goal.addItems(list(GOALS))
        form.add("研究目标", self.goal)

        self.mode = QComboBox()
        self.mode.addItems(list(MODE_LABELS.values()))
        self._mode_by_label = {label: key for key, label in MODE_LABELS.items()}
        self.mode.setCurrentText(MODE_LABELS.get("standard", self.mode.itemText(0)))
        form.add("研究模式", self.mode)

        self.require_oi = QCheckBox("也算进去")
        self.require_oi.setChecked(True)
        form.add("研究持仓量", self.require_oi, "把持仓量/成交量因子也纳入扫描")

        self.offhours = QCheckBox("非交易时段才补")
        self.offhours.setChecked(True)
        form.add("补齐只在非交易时段", self.offhours, "交易时段先等待，不抢实盘连接")
        card.body().addWidget(form)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self.check_btn = QPushButton("检查数据")
        self.check_btn.setObjectName("Ghost")
        self.check_btn.clicked.connect(self._on_check_factor_data)
        buttons.addWidget(self.check_btn)
        self.backfill_btn = QPushButton("补齐当前周期K线")
        self.backfill_btn.setObjectName("Primary")
        self.backfill_btn.clicked.connect(self._on_backfill_kline)
        buttons.addWidget(self.backfill_btn, 1)
        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.setObjectName("Ghost")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._on_cancel_backfill)
        buttons.addWidget(self.cancel_btn)
        card.body().addLayout(buttons)

        self.data_progress = QLabel("")
        self.data_progress.setObjectName("CardNote")
        self.data_progress.setWordWrap(True)
        card.body().addWidget(self.data_progress)

        # 模式或 OI 一改，灯和「开始」按钮立刻跟着变，不用再点一次检查。
        self.mode.currentTextChanged.connect(lambda *_: self._refresh_data_lights())
        self.require_oi.toggled.connect(lambda *_: self._refresh_data_lights())
        return card

    def _build_condition_card(self) -> Card:
        card = Card(
            "挖掘条件",
            "在历史 K 线上扫因子与后续涨跌的关系；只写研究报告和候选池，不下单。",
        )
        form = FormGrid()

        from src.data.quote_check import SOURCE_LABELS

        self.source = QComboBox()
        self.source.addItems(list(SOURCE_LABELS))
        form.add("行情数据源", self.source)

        self.symbol = QComboBox()
        self.symbol.setEditable(True)
        self.symbol.setMinimumWidth(150)
        self.symbol.setMaximumWidth(240)
        form.add("品种", self.symbol)

        self.scope = QComboBox()
        self.scope.addItems([SCOPE_CURRENT, SCOPE_ALL])
        form.add("扫哪些", self.scope)

        self.period = period_combo("15")
        form.add("K线周期", self.period)

        self.range = QComboBox()
        self.range.addItems(list(RANGE_OPTIONS))
        form.add("时间段", self.range)

        today = QDate.currentDate()
        self.start = date_edit(QDate(today.year(), 1, 1))
        self.start.setToolTip("点日历选择，默认当年1月1日；只在「时间段=自定义」时使用")
        form.add("开始日期", self.start, "点日历选择，默认当年1月1日；只在「时间段=自定义」时使用")

        self.end = date_edit(today)
        self.end.setToolTip("点日历选择，默认今天；只在「时间段=自定义」时使用")
        form.add("结束日期", self.end, "点日历选择，默认今天；只在「时间段=自定义」时使用")

        self.night = QCheckBox("含当晚夜盘")
        form.add("含当晚夜盘", self.night, "只对本次结束日往后推一天")

        self.cross = QCheckBox("至少两合约过关")
        form.add("跨品种", self.cross, "多个品种时，至少两个合约都过关才进池")

        # 表达式因子输入（可选追加，不是核心条件）
        self.expr_edit = QPlainTextEdit()
        self.expr_edit.setPlaceholderText(
            "# 每行一条，格式：标题 | 经济学逻辑 | 表达式\n"
            "# 例如：RSI 偏离50 | RSI 偏离中性值 | rsi(close, 14) - 50\n"
            "# 可用函数：rsi / bollinger_position / ts_rank / ts_corr / kdj / ...\n"
            "# 可用变量：open / high / low / close / volume / oi"
        )
        self.expr_edit.setFixedHeight(90)
        self.expr_edit.setStyleSheet(
            f"font-family: {tokens.FONT_MONO}; font-size: 10pt;"
        )
        form.add("自定义因子（可选）", self.expr_edit, "追加到目录里的硬编码因子之后，过门控才进池")

        self.include_alpha = QCheckBox("并入 Alpha101/158 时序子集")
        self.include_alpha.setChecked(False)
        self.include_alpha.setToolTip(
            "把本仓库已实现的 Alpha101/158 单合约因子一并送进扫描；"
            "仍走同一套 FDR + 样本外硬门。回归风格只提示，不加震荡引擎。"
        )
        form.add("Alpha 批量", self.include_alpha)

        card.body().addWidget(form)
        return card

    def _build_picks_card(self) -> Card:
        card = Card(
            "过关条目",
            "过关条目（勾选=我认可这条逻辑，还要另写成开平规则才能当策略）",
        )
        self.picks_scroll = QScrollArea()
        self.picks_scroll.setWidgetResizable(True)
        self.picks_scroll.setFrameShape(QFrame.NoFrame)
        self.picks_scroll.setFixedHeight(220)
        self.picks_host = QWidget()
        self.picks_layout = QVBoxLayout(self.picks_host)
        self.picks_layout.setContentsMargins(4, 4, 4, 4)
        self.picks_layout.setSpacing(6)
        self.picks_scroll.setWidget(self.picks_host)
        card.body().addWidget(self.picks_scroll)

        save_btn = QPushButton("保存勾选（仍不下单）")
        save_btn.setObjectName("Ghost")
        save_btn.clicked.connect(self._on_save_research_picks)
        card.body().addWidget(save_btn)
        self.save_picks_btn = save_btn

        draft_row = QHBoxLayout()
        gen_btn = QPushButton("一键生成 expr_rule 草稿")
        gen_btn.setObjectName("Ghost")
        gen_btn.setToolTip(
            "把勾选且带表达式的条目生成 [strategy.expr_rule] 文本。"
            "只写研究报告区，不自动改实盘 strategy.toml。"
        )
        gen_btn.clicked.connect(self._on_generate_expr_draft)
        draft_row.addWidget(gen_btn)
        tear_btn = QPushButton("评估表达式 TearSheet")
        tear_btn.setObjectName("Ghost")
        tear_btn.setToolTip("用上方自定义因子框第一行有效表达式，对当前品种画 IC/分层 TearSheet。")
        tear_btn.clicked.connect(self._on_tearsheet_expr)
        draft_row.addWidget(tear_btn)
        draft_row.addStretch(1)
        card.body().addLayout(draft_row)
        return card

    def _build_actions(self) -> QWidget:
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.run_btn = QPushButton("开始因子挖掘")
        self.run_btn.setObjectName("Primary")
        self.run_btn.clicked.connect(self.run)
        layout.addWidget(self.run_btn)
        self.status = QLabel("")
        self.status.setObjectName("CardNote")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        return box

    # ------------------------------ 页面生命周期 ------------------------------

    def on_show(self) -> None:
        symbols = _symbols_from_cfg(self.context.cfg)
        current = self.symbol.currentText()
        self.symbol.clear()
        self.symbol.addItems(symbols)
        if current and self.symbol.findText(current) >= 0:
            self.symbol.setCurrentText(current)
        elif current:
            self.symbol.insertItem(0, current)
            self.symbol.setCurrentIndex(0)
        elif symbols:
            self.symbol.setCurrentIndex(0)
        self._refresh_picks()
        # 先把上次落盘的结果画出来，再按当前条件重新检查。
        from src.research.data_requirements import load_status

        saved = load_status(self.context.root_dir)
        if saved:
            self._paint_lights(saved)
        self._refresh_data_lights()

    # ------------------------------ 数据需求 ------------------------------

    def _factor_period(self) -> str:
        return read_period(self.period)

    def _factor_readiness(self) -> dict[str, Any]:
        """按当前品种、当前扫描周期和模式查本地库存。只读，不下载。"""
        from src.data.bar_store import BarStore
        from src.data.quote_check import normalize_source
        from src.research.data_requirements import evaluate_readiness

        data_cfg = self.context.cfg.get("data") or {}
        store = BarStore(
            Path(self.context.root_dir)
            / data_cfg.get("cache_dir", "data/klines")
            / "market.sqlite"
        )
        try:
            start, end = _resolve_range(
                self.range.currentText(), date_text(self.start), date_text(self.end)
            )
        except ValueError:
            start, end = None, None
        return evaluate_readiness(
            store,
            self._target_symbols(),
            [self._factor_period()],
            mode=self._mode_by_label.get(self.mode.currentText(), "standard"),
            require_oi=bool(self.require_oi.isChecked()),
            require_cross=bool(self.cross.isChecked()),
            start=start,
            end=end,
            source=normalize_source(self.source.currentText()),
        )

    def _paint_lights(self, report: dict[str, Any]) -> None:
        lights = report.get("lights") or {}
        for key, chip in self.light_labels.items():
            item = lights.get(key) or {}
            status = str(item.get("status") or "")
            fg, fg_text = LIGHT_COLORS.get(status, ("#374151", "#E5E7EB"))
            chip.setText(f"{item.get('label', key)} {LIGHT_MARKS.get(status, '?')}")
            chip.setStyleSheet(
                f"background-color: {fg}; color: {fg_text};"
                " border-radius: 8px; padding: 2px 8px;"
            )
        overall = str(report.get("overall") or "")
        summary = str(report.get("summary") or "数据检查没有结果")
        missing = [str(item) for item in (report.get("missing") or []) if str(item).strip()]
        if missing:
            summary = summary + "\n" + "；".join(missing[:3])
        detail = " · ".join(
            f"{item.get('label', key)}：{item.get('detail', '')}"
            for key, item in lights.items()
            if item.get("detail")
        )
        text = summary
        if detail:
            text += "\n" + detail
        color = SUMMARY_COLORS.get(overall, tokens.TEXT_MUTED)
        self.light_summary.setText(text)
        self.light_summary.setStyleSheet(f"color: {color};")
        self._last_overall = overall
        self._set_factor_start_enabled(overall != "red")

    def _set_factor_start_enabled(self, enabled: bool) -> None:
        if not hasattr(self, "run_btn"):
            return
        self.run_btn.setEnabled(bool(enabled) and not self._running)

    def _refresh_data_lights(self) -> dict[str, Any]:
        """重新检查并点亮五盏灯；结果落盘，下次打开页面先看旧结果。"""
        if not self.light_labels:
            return {}
        try:
            report = self._factor_readiness()
        except Exception as exc:  # noqa: BLE001 - 检查失败不拖垮整页
            logger.warning("因子数据检查失败: {}", exc)
            self.light_summary.setText(f"数据检查失败：{exc}")
            self.light_summary.setStyleSheet(f"color: {SUMMARY_COLORS['red']};")
            self._last_overall = "red"
            self._set_factor_start_enabled(False)
            return {}
        self._paint_lights(report)
        from src.research.data_requirements import save_status

        try:
            save_status(self.context.root_dir, report)
        except OSError as exc:
            logger.warning("因子数据状态没写上: {}", exc)
        return report

    def _on_check_factor_data(self) -> None:
        report = self._refresh_data_lights()
        if not report:
            return
        self.context.emit_log(
            f"因子数据检查 {report.get('overall')} {report.get('summary', '')}"
        )
        self.data_progress.setText(str(report.get("summary") or ""))

    # ------------------------------ 补齐 K 线 ------------------------------

    @wrap_slot
    def _on_backfill_kline(self) -> None:
        """后台补齐当前周期的 K 线。默认交易时段直接等待，不抢实盘连接。"""
        from src.data.quote_check import normalize_source

        if self._backfill_busy:
            info(self, "正在补齐", "上一轮 K 线补齐还没结束。")
            return
        symbols = self._target_symbols()
        if not symbols:
            warn(self, "还没有品种", "请先在「品种与合约.xlsx」里启用要挖因子的合约。")
            return
        period = self._factor_period()
        mode = self._mode_by_label.get(self.mode.currentText(), "standard")
        require_oi = bool(self.require_oi.isChecked())
        pause = bool(self.offhours.isChecked())
        cfg = self.context.clone_cfg()
        source = normalize_source(self.source.currentText())
        cfg.setdefault("data", {})["source"] = source

        cancel = threading.Event()
        self._backfill_cancel = cancel
        self._backfill_busy = True
        self.backfill_btn.setEnabled(False)
        self.backfill_btn.setText("补齐中…")
        self.cancel_btn.setEnabled(True)
        self.data_progress.setText("准备补齐 K 线，先检查本地缺口。")
        self.context.emit_log(
            f"开始补齐K线 品种={','.join(symbols)} 周期={period}"
        )
        root_dir = self.context.root_dir

        def _progress(payload: dict[str, Any]) -> None:
            self.context.post_to_main(lambda item=payload: self._on_backfill_progress(item))

        def _work() -> None:
            from src.data.factor_backfill import run_kline_backfill

            try:
                report = run_kline_backfill(
                    cfg,
                    root_dir,
                    symbols,
                    [period],
                    mode=mode,
                    require_oi=require_oi,
                    source=source,
                    pause_when_trading=pause,
                    progress=_progress,
                    cancel=cancel,
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("补齐K线失败")
                message = str(exc)
                self.context.post_to_main(lambda text=message: self._backfill_failed(text))
                return

            self.context.post_to_main(lambda result=report: self._show_backfill_report(result))

        threading.Thread(target=_work, name="QtFactorBackfill", daemon=True).start()

    def _on_backfill_progress(self, payload: dict[str, Any]) -> None:
        event = str(payload.get("event") or "")
        message = str(payload.get("message") or "")
        if event == "task":
            message = f"[{payload.get('index')}/{payload.get('total')}] {message}"
        if message:
            self.data_progress.setText(message)
            self.data_progress.setStyleSheet(f"color: {tokens.TEXT_SECONDARY};")

    def _finish_backfill(self) -> None:
        self._backfill_busy = False
        self._backfill_cancel = None
        self.backfill_btn.setEnabled(True)
        self.backfill_btn.setText("补齐当前周期K线")
        self.cancel_btn.setEnabled(False)

    def _on_cancel_backfill(self) -> None:
        cancel = self._backfill_cancel
        if cancel is not None:
            cancel.set()
            self.context.emit_log("已请求取消 K 线补齐")

    def _backfill_failed(self, message: str) -> None:
        self._finish_backfill()
        self.data_progress.setText(f"补齐失败：{message}")
        self.data_progress.setStyleSheet(f"color: {SUMMARY_COLORS['red']};")
        self.context.emit_log(f"补齐K线失败: {message}")

    def _show_backfill_report(self, report: dict[str, Any]) -> None:
        status = str(report.get("status") or "")
        message = str(report.get("message") or "")
        if status in ("paused", "canceled"):
            color = SUMMARY_COLORS["yellow"]
        elif int(report.get("failed") or 0) > 0:
            color = SUMMARY_COLORS["red"]
        else:
            color = SUMMARY_COLORS["green"]
        self._finish_backfill()
        self.data_progress.setText(message)
        self.data_progress.setStyleSheet(f"color: {color};")
        self.context.emit_log(f"补齐K线结束 {status} {message}")
        self._refresh_data_lights()

    # ------------------------------ 过关条目 ------------------------------

    def _refresh_picks(self) -> None:
        """按候选池文件画出勾选框。文件没有时给一句说明。"""
        from src.research.pool import load_pool

        while self.picks_layout.count():
            item = self.picks_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self.pick_boxes = {}
        pool = load_pool(self.context.root_dir)
        items = pool.get("items") or []
        if not items:
            empty = QLabel("还没有过关的因子。点上面「开始因子挖掘」。")
            empty.setObjectName("CardNote")
            empty.setWordWrap(True)
            self.picks_layout.addWidget(empty)
            self.picks_layout.addStretch(1)
            return
        for item in items:
            key = str(item.get("id") or "")
            if not key:
                continue
            verdict = str(item.get("verdict") or "")
            if verdict == "tradable":
                tag = "可交易"
            elif verdict == "observe":
                tag = "观察"
            else:
                tag = "候选"
            box = QCheckBox(
                f"[{tag}] {item.get('title') or key} · 往后{item.get('horizon')}根"
            )
            box.setChecked(bool(item.get("selected")))
            self.picks_layout.addWidget(box)
            self.pick_boxes[key] = box
        self.picks_layout.addStretch(1)

    @wrap_slot
    def _on_generate_expr_draft(self) -> None:
        """勾选条目 → expr_rule 草稿文本；不写实盘配置。"""
        from src.research.expr_generator import generate_ini_bundle
        from src.research.pool import load_pool
        from src.research.scan import Regularity

        pool = load_pool(self.context.root_dir)
        selected_ids = {
            key for key, box in getattr(self, "pick_boxes", {}).items() if box.isChecked()
        }
        if not selected_ids:
            # 若勾选尚未保存，以当前勾选为准；否则提示
            warn(self, "还没勾选", "请先勾选带表达式的过关条目，再生成草稿。")
            return
        regs: list[Regularity] = []
        skipped: list[str] = []
        for raw in pool.get("items") or []:
            if str(raw.get("id") or "") not in selected_ids:
                continue
            details = dict(raw.get("details") or {})
            expr = str(details.get("expr") or raw.get("expr") or "")
            if not expr or expr.startswith("__alpha__:"):
                skipped.append(str(raw.get("title") or raw.get("id") or ""))
                continue
            regs.append(
                Regularity(
                    id=str(raw.get("id") or ""),
                    title=str(raw.get("title") or ""),
                    logic=str(raw.get("logic") or ""),
                    kind="表达式",
                    horizon=int(raw.get("horizon") or 6),
                    evidence=str(raw.get("evidence") or ""),
                    symbols=list(raw.get("symbols") or []),
                    selected=True,
                    details=details,
                    group=str(raw.get("group") or "expr"),
                    verdict=str(raw.get("verdict") or "candidate"),
                )
            )
        if not regs:
            warn(
                self,
                "没有可生成的表达式",
                "勾选里没有用户表达式（Alpha 批量子集请到组合回测页用等权验收）。\n"
                + ("已跳过：" + "、".join(skipped) if skipped else ""),
            )
            return
        text = generate_ini_bundle(regs)
        header = (
            "# 草稿：请人工检查后粘贴到 strategy.toml；程序不会自动改实盘配置。\n"
            "# 合格口径仍需走策略优化/冻结样本外闸门。\n\n"
        )
        if skipped:
            header += "# 已跳过（无表达式或 Alpha 批量）：" + "、".join(skipped) + "\n\n"
        if hasattr(self, "output"):
            self.output.setPlainText(header + text)
        info(self, "已生成草稿", "草稿写在右侧研究报告区。不会自动改实盘配置。")

    @wrap_slot
    def _on_tearsheet_expr(self) -> None:
        """评估自定义因子框第一条表达式，保存 TearSheet 到 data/research。"""
        from src.data.kline import KlineProvider
        from src.data.periods import drop_forming_bar
        from src.factor.lab import analyze_factor, pretty_print_perf
        from src.research.expressions import parse_expr_text

        raw = self.expr_edit.toPlainText() if hasattr(self, "expr_edit") else ""
        extra = parse_expr_text(raw)
        if not extra:
            warn(self, "没有表达式", "请在「自定义因子」里写至少一行：标题 | 逻辑 | 表达式")
            return
        spec = next(iter(extra.values()))[1]
        symbol = self.symbol.currentText().strip()
        if not symbol:
            warn(self, "没选品种", "请先选一个品种。")
            return
        period = read_period(self.period)
        try:
            provider = KlineProvider(self.context.cfg)
            bars = provider.fetch(symbol, period, keep_history=True)
            bars = drop_forming_bar(bars)
        except Exception as exc:  # noqa: BLE001
            error(self, "拉 K 线失败", str(exc))
            return
        if bars is None or len(bars) < 100:
            warn(self, "K 线太少", "至少需要约 100 根已收盘 K 线。")
            return
        out_dir = Path(self.context.root_dir) / "data" / "research"
        out_dir.mkdir(parents=True, exist_ok=True)
        save_path = out_dir / f"tearsheet_{symbol}_{period}_{spec.id}.png"
        try:
            perf = analyze_factor(
                bars,
                spec.expr,
                horizon=6,
                save_tear_sheet=save_path,
            )
            text = (
                f"表达式：{spec.expr}\n品种：{symbol}  周期：{period}\n图：{save_path}\n\n"
                + pretty_print_perf(spec.title or spec.id, perf)
            )
            if hasattr(self, "output"):
                self.output.setPlainText(text)
            info(self, "TearSheet 已生成", f"图已保存到\n{save_path}")
        except Exception as exc:  # noqa: BLE001
            error(self, "评估失败", str(exc))

    def _on_save_research_picks(self) -> None:
        """只把勾选写回候选池，不启动扫描，也不下单。"""
        from src.research.pool import mark_selected

        chosen = {key for key, box in self.pick_boxes.items() if box.isChecked()}
        mark_selected(self.context.root_dir, chosen)
        self.context.emit_log(f"已保存因子挖掘勾选 {len(chosen)} 条（仍不下单）")
        info(self, "已保存勾选", "勾选已写入候选池。这不会改开平仓，也不会下单。")

    # ------------------------------ 运行 ------------------------------

    def _target_symbols(self) -> list[str]:
        if self.scope.currentText() == SCOPE_CURRENT:
            one = self.symbol.currentText().strip()
            return [one] if one else []
        return [item for item in _symbols_from_cfg(self.context.cfg) if item and item != "（还没有）"]

    @wrap_slot
    def run(self) -> None:
        if self._running:
            return
        if self.context.running:
            warn(self, "常驻扫描运行中", "请先停止常驻扫描，再做因子挖掘。")
            return

        symbols = self._target_symbols()
        if not symbols:
            warn(self, "还没有品种", "请先在「品种与合约.xlsx」里启用要挖因子的合约。")
            return

        # 旧版每次开始前再查一次；红灯弹警告并中止。
        data_report = self._refresh_data_lights()
        if data_report.get("overall") == "red":
            detail = "\n".join(data_report.get("missing") or [])
            warn(
                self,
                "数据还不够",
                (data_report.get("summary") or "K 线数据不满足研究门槛。")
                + ("\n" + detail if detail else "")
                + "\n\n可以点「补齐当前周期K线」，或把研究模式改成快速。",
            )
            return

        start, end = _resolve_range(
            self.range.currentText(), date_text(self.start), date_text(self.end)
        )
        for label, value in (("开始日期", start), ("结束日期", end)):
            if value and not _valid_date(value):
                error(self, "日期不对", f"{label}要写成 YYYY-MM-DD，例如 2026-01-01。")
                return
        end = _extend_end_for_night(end, self.night.isChecked())

        from src.data.quote_check import normalize_source

        period = read_period(self.period)
        source = normalize_source(self.source.currentText())
        require_cross = self.cross.isChecked()
        require_oi = self.require_oi.isChecked()
        goal = self.goal.currentText()

        cfg = self.context.clone_cfg()
        cfg.setdefault("data", {})["source"] = source

        self._running = True
        self.run_btn.setEnabled(False)
        self.status.setText("正在准备行情并挖掘，请稍候…")
        if goal == GOAL_REGIME:
            self.output.setPlainText("正在识别市场状态，请稍候。这不会改策略。")
        else:
            self.output.setPlainText("正在做因子挖掘，请稍候。这不会下单。")
        self.context.emit_log(
            f"开始因子挖掘 目标={goal} 品种={','.join(symbols)} 周期={period}"
        )

        def _work() -> None:
            try:
                import json
                from datetime import datetime

                import pandas as pd

                from src.data import KlineProvider
                from src.data.periods import drop_forming_bar
                from src.research.data_requirements import is_specific_contract
                from src.research.pool import load_pool, save_pool
                from src.research.scan import format_scan_report, scan_regularities
                from src.research.styles import advise_styles, format_style_section

                skipped: list[str] = []
                notes: list[str] = []
                bars_by_symbol: dict[str, Any] = {}
                counts: dict[str, int] = {}
                provider = KlineProvider(cfg)

                for name in symbols:
                    try:
                        frame = provider.fetch(
                            name, period, keep_history=True, start=start, end=end
                        )
                        frame = drop_forming_bar(frame)
                        if frame is None or len(frame) == 0:
                            skipped.append(f"{name}：没有 K 线")
                            continue
                        if require_oi and not is_specific_contract(name):
                            # 主力连续换月时持仓量会跳变，宁可不算 OI，也不拿错数。
                            frame = frame.drop(columns=["oi"], errors="ignore")
                            notes.append(f"{name} 不是具体合约，本次不算持仓量因子")
                        if start:
                            frame = frame[frame.index >= pd.Timestamp(start)]
                        if end:
                            frame = frame[frame.index < pd.Timestamp(end) + pd.Timedelta(days=1)]
                        if frame is None or len(frame) == 0:
                            skipped.append(f"{name}：这段日期没有 K 线")
                            continue
                        bars_by_symbol[name] = frame
                        counts[name] = int(len(frame))
                    except Exception as exc:  # noqa: BLE001 - 单个品种失败不拖垮整页
                        logger.warning("因子挖掘拉行情失败 {}: {}", name, exc)
                        skipped.append(f"{name}：{exc}")

                text = ""
                items: list[Any] = []
                scorecards: list[Any] = []
                engine_ids: set[str] = set()
                diagnostics: dict[str, Any] = {}
                if goal != GOAL_REGIME:
                    previous = load_pool(self.context.root_dir).get("items") or []
                    extra_factors = _parse_expr_text(self.expr_edit.toPlainText()) if hasattr(self, "expr_edit") else None
                    if hasattr(self, "include_alpha") and self.include_alpha.isChecked():
                        from src.research.alpha_batch import build_alpha_extra_factors

                        alpha_extra = build_alpha_extra_factors()
                        if extra_factors:
                            # 用户表达式优先；同名 Alpha 不覆盖
                            merged = dict(alpha_extra)
                            merged.update(extra_factors)
                            extra_factors = merged
                        else:
                            extra_factors = alpha_extra
                    items = scan_regularities(
                        bars_by_symbol,
                        require_cross_symbol=require_cross,
                        previous=previous,
                        cfg=cfg,
                        period=period,
                        record=True,
                        diagnostics=diagnostics,
                        extra_factors=extra_factors,
                    )
                    advice = advise_styles(items)
                    pool_path = save_pool(
                        self.context.root_dir,
                        items,
                        extra={"style_advice": advice.to_dict()},
                    )
                    text = format_scan_report(
                        items,
                        symbols=symbols,
                        bars=counts,
                        skipped=skipped,
                        style_text=format_style_section(advice),
                        notes=notes,
                        diagnostics=diagnostics,
                    )
                    text += f"\n候选池  {pool_path}"
                    # 成绩单附在报告末尾。扫描结论已经写入候选池，这里不再改 verdict。
                    try:
                        from src.research.factor_scorecard import (
                            build_scorecard_notes,
                            format_scorecard_section,
                        )

                        scorecards = build_scorecard_notes(items, bars_by_symbol)
                        text += "\n" + format_scorecard_section(scorecards)
                    except Exception as exc:  # noqa: BLE001  展示失败不推翻已经扫完的结论
                        logger.warning("因子成绩单没附上: {}", exc)
                        scorecards = []
                        text += "\n\n因子成绩单这次没算出来。扫描结论不变，也不会下单。"
                else:
                    text = "状态识别完成（这不是买卖点，挖掘层不会下单）\n"
                    text += "品种  " + ("、".join(counts) if counts else "无") + "\n"
                    if notes:
                        text += "提示：" + "；".join(notes) + "\n"
                    if skipped:
                        text += "没读成的品种：" + "；".join(skipped) + "\n"

                if goal in (GOAL_REGIME, GOAL_ALL):
                    from src.research.regimes import (
                        fit_regimes,
                        format_regime_report,
                        save_regimes,
                    )

                    blocks: list[str] = []
                    for name, frame in bars_by_symbol.items():
                        try:
                            regime = fit_regimes(frame)
                        except Exception as exc:  # noqa: BLE001
                            blocks.append(f"\n{name}：状态识别跳过（{exc}）")
                            continue
                        save_regimes(self.context.root_dir, regime, symbol=name)
                        for entry in regime.engines:
                            for engine in entry.get("engines") or []:
                                engine_id = str(engine.get("id") or "")
                                if engine_id:
                                    engine_ids.add(engine_id)
                        blocks.append(f"\n【{name}】" + format_regime_report(regime))
                    text += "\n".join(blocks) if blocks else "\n状态识别没有可用的数据。"

                # 每次研究留一个可回看的目录：报告原文 + 结构化结果。
                run_dir = (
                    self.context.root_dir
                    / "data"
                    / "factor_mining"
                    / "runs"
                    / datetime.now().strftime("%Y%m%d_%H%M%S")
                )
                run_dir.mkdir(parents=True, exist_ok=True)
                (run_dir / "report.md").write_text(text, encoding="utf-8")
                payload = {
                    "goal": goal,
                    "symbols": list(counts),
                    "period": period,
                    "diagnostics": diagnostics,
                    "items": [item.to_dict() for item in items],
                    "scorecards": scorecards,
                    "engines": sorted(engine_ids),
                }
                (run_dir / "results.json").write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2, default=str),
                    encoding="utf-8",
                )
                text += f"\n研究运行目录  {run_dir}"
            except Exception as exc:  # noqa: BLE001
                logger.exception("因子挖掘失败")
                message = str(exc)
                self.context.post_to_main(lambda text=message: self._finish_error(text))
                return

            _count = len(items)
            _ids = sorted(engine_ids)
            self.context.post_to_main(
                lambda text=text, count=_count, ids=_ids: self._finish(text, count, ids)
            )

        threading.Thread(target=_work, name="QtFactorMining", daemon=True).start()

    def _finish(self, text: str, count: int, engine_ids: list[str]) -> None:
        self._running = False
        self.output.setPlainText(text)
        self.status.setText(f"研究完成，过关 {count} 条" if count else "研究完成")
        self._refresh_picks()
        self._set_factor_start_enabled(self._last_overall != "red")
        if engine_ids:
            self.context.emit_log(
                f"已识别到可用于交叉测试的引擎 {len(engine_ids)} 个：{'、'.join(engine_ids)}"
            )
            # 只发事件给交叉测试页勾选，不自动开始；事件在主线程发出，页面直接改控件。
            self.context.events.publish(CROSS_PREFILL_EVENT, {"engines": engine_ids})
        self.context.emit_log(f"因子挖掘完成 过关{count}条")

    def _finish_error(self, message: str) -> None:
        self._running = False
        self.output.setPlainText(f"因子挖掘失败：\n{message}")
        self.status.setText("因子挖掘失败")
        self._set_factor_start_enabled(self._last_overall != "red")
        self.context.emit_log(f"因子挖掘失败: {message}")
