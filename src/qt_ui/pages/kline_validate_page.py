"""K线校验页：多源覆盖、时间口径、同刻 OHLC、15分钟复核与 EMA60/120 交叉。

只读本地库存，不下单、不改K线；同花顺读图仍在「K线管理」页单独执行。
"""

from __future__ import annotations

import threading
from typing import Any

from loguru import logger
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.models.catalog import period_combo
from src.qt_ui.pages.backtest_page import symbols_from_cfg
from src.qt_ui.pages.data_common import PLACEHOLDER_SYMBOL, _note, open_local_file
from src.qt_ui.theme import tokens as T
from src.qt_ui.widgets.card import Card, FormGrid
from src.qt_ui.widgets.dialogs import error, info, warn, wrap_slot

_FILTERS = (
    "全部",
    "仅问题（收盘差≥1跳或阴阳不一致）",
    "收盘差≥1跳",
    "阴阳不一致",
)
_DISPLAY_LIMIT = 500


def _status_cn(status: str) -> str:
    return {"ok": "通过", "watch": "需关注", "empty": "无数据"}.get(status, status)


class KlineValidatePage(QWidget):
    """K线校验：复用 quality 并排结果，补同口径15分钟与 EMA 交叉对照。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._result: Any = None
        self._detail_rows: list[dict[str, Any]] = []
        self._running = False
        self._closing = False
        self._build_ui()
        self._reload_symbols()
        self._setup_page_state()
        self._on_period_changed(self.period_combo.currentText())

    def _setup_page_state(self) -> None:
        """记住上次选的合约、周期和结果筛选，重启不用重新点。"""
        from src.qt_ui.page_state import PageState

        self._page_state = PageState(self.context, "kline_validate")
        self._page_state.bind("symbol", self.symbol_combo)
        self._page_state.bind("period", self.period_combo)
        self._page_state.bind("period_custom", self.period_custom)
        self._page_state.bind("filter", self.filter_combo)
        self._page_state.restore()

    # ------------------------------ 构建 ------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        content = QWidget()
        left = QVBoxLayout(content)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(10)

        intro = QLabel(
            "多源K线一致性校验：覆盖、时间口径、同刻OHLC、同口径15分钟复核、EMA60/120与交叉点。"
            "只读本地库存，不联网、不下单；同花顺读图请到「K线管理」单独执行。"
        )
        intro.setObjectName("CardNote")
        intro.setWordWrap(True)
        left.addWidget(intro)
        left.addWidget(self._build_param_card())
        left.addWidget(self._build_result_card(), 1)
        scroll.setWidget(content)
        root.addWidget(scroll, 1)

    def _build_param_card(self) -> Card:
        card = Card("校验对象", "合约与周期只在本页用于校验；读图采集在「K线管理」")
        form = FormGrid()
        self.symbol_combo = QComboBox()
        self.symbol_combo.setEditable(True)
        self.symbol_combo.setMinimumWidth(160)
        self.symbol_combo.setMaximumWidth(240)
        form.add("合约", self.symbol_combo)
        self.period_combo = period_combo(
            str(((self.context.cfg.get("strategy") or {}).get("timeframe") or "15"))
        )
        self.period_combo.setMinimumWidth(140)
        self.period_combo.currentTextChanged.connect(self._on_period_changed)
        form.add("K线周期", self.period_combo)
        self.period_custom = QLineEdit()
        self.period_custom.setPlaceholderText("分钟数，如 120")
        self.period_custom.setMaximumWidth(110)
        self.period_custom.setVisible(False)
        form.add("自定义周期", self.period_custom)
        card.body().addWidget(form)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.run_btn = QPushButton("开始校验")
        self.run_btn.setObjectName("Primary")
        self.run_btn.clicked.connect(self._on_run)
        row.addWidget(self.run_btn, 1)
        self.export_btn = QPushButton("导出Excel")
        self.export_btn.setObjectName("Ghost")
        self.export_btn.clicked.connect(self._on_export)
        row.addWidget(self.export_btn)
        self.quality_btn = QPushButton("检查行情质量")
        self.quality_btn.setObjectName("Ghost")
        self.quality_btn.clicked.connect(self._on_check_quote_quality)
        row.addWidget(self.quality_btn)
        card.body().addLayout(row)

        self.status_label = QLabel("选好合约与周期后点「开始校验」。")
        self.status_label.setObjectName("CardNote")
        self.status_label.setWordWrap(True)
        card.body().addWidget(self.status_label)
        card.body().addWidget(
            _note(
                "校验结论会区分：多源一致、价格数据不一致、周期聚合/时间口径差异（15分钟底层一致但目标周期不同）、"
                "15分钟底层数据不一致、EMA 历史起点/预热差异、EMA 交叉不一致、只有一家数据等。"
                "结论只基于本地已存数据，不替代人工核对。"
            )
        )
        return card

    def _build_result_card(self) -> Card:
        card = Card("校验结果", "导出Excel含总览、结论明细、EMA、15分钟复核与同刻明细")
        self.tabs = QTabWidget()
        self.tabs.setMinimumHeight(360)

        self.conclusion_view = QPlainTextEdit()
        self.conclusion_view.setReadOnly(True)
        self.conclusion_view.setPlaceholderText("点「开始校验」后，这里显示完整结论。")
        self.tabs.addTab(self.conclusion_view, "结论")

        self.source_table = self._make_table()
        self.tabs.addTab(self.source_table, "来源与EMA")

        self.ema_pair_table = self._make_table()
        self.tabs.addTab(self.ema_pair_table, "EMA交叉对照")

        self.same_view = QPlainTextEdit()
        self.same_view.setReadOnly(True)
        self.same_view.setPlaceholderText("15分钟同口径复核结果会显示在这里。")
        self.tabs.addTab(self.same_view, "15分钟复核")

        detail_page = QWidget()
        detail_layout = QVBoxLayout(detail_page)
        detail_layout.setContentsMargins(0, 6, 0, 0)
        detail_layout.setSpacing(8)
        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        filter_row.addWidget(QLabel("筛选"))
        self.filter_combo = QComboBox()
        self.filter_combo.addItems(list(_FILTERS))
        self.filter_combo.currentTextChanged.connect(lambda _t: self._apply_detail_filter())
        filter_row.addWidget(self.filter_combo)
        self.detail_count_label = QLabel("还没有校验结果")
        self.detail_count_label.setObjectName("CardNote")
        filter_row.addWidget(self.detail_count_label, 1)
        detail_layout.addLayout(filter_row)
        self.detail_table = self._make_table()
        detail_layout.addWidget(self.detail_table, 1)
        self.tabs.addTab(detail_page, "同刻明细")

        card.body().addWidget(self.tabs, 1)
        return card

    @staticmethod
    def _make_table() -> QTableWidget:
        table = QTableWidget(0, 0)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setAlternatingRowColors(True)
        table.setHorizontalScrollMode(QTableWidget.ScrollMode.ScrollPerPixel)
        table.setVerticalScrollMode(QTableWidget.ScrollMode.ScrollPerPixel)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        table.horizontalHeader().setStretchLastSection(True)
        table.verticalHeader().setVisible(False)
        table.setMinimumHeight(220)
        return table

    # ------------------------------ 输入与运行 ------------------------------

    def _reload_symbols(self) -> None:
        symbols = [str(item).strip() for item in symbols_from_cfg(self.context.cfg) if str(item).strip()]
        symbols = symbols or [PLACEHOLDER_SYMBOL]
        current = self.symbol_combo.currentText().strip()
        self.symbol_combo.blockSignals(True)
        self.symbol_combo.clear()
        self.symbol_combo.addItems(symbols)
        index = self.symbol_combo.findText(current)
        self.symbol_combo.setCurrentIndex(index if index >= 0 else 0)
        self.symbol_combo.blockSignals(False)

    @wrap_slot
    def _on_period_changed(self, text: str) -> None:
        custom = text.strip() in {"自定义", "custom"}
        self.period_custom.setVisible(custom)
        if custom:
            self.period_custom.setFocus()

    def _period(self) -> str:
        from src.data.periods import canonical_period

        return canonical_period(self.period_combo.currentText(), self.period_custom.text())

    def _symbol(self) -> str:
        return self.symbol_combo.currentText().strip()

    def collect_result(self) -> Any:
        """同步计算一次校验结果（供按钮线程和测试使用）。"""
        from src.data.kline_validate import validate_kline

        return validate_kline(
            self.context.root_dir,
            self._symbol(),
            self._period(),
            cfg=self.context.cfg,
        )

    @wrap_slot
    def _on_run(self) -> None:
        if self._running:
            info(self, "正在校验", "上一轮校验还没结束，请稍等。")
            return
        symbol = self._symbol()
        if not symbol or symbol == PLACEHOLDER_SYMBOL:
            warn(self, "还不能校验", "请先选择一个合约。")
            return
        self._running = True
        self.run_btn.setEnabled(False)
        period = self._period()
        root = self.context.root_dir
        cfg = self.context.cfg
        self.status_label.setText(f"正在校验 {symbol} {period}…")

        def work() -> None:
            from src.data.kline_validate import validate_kline

            try:
                result = validate_kline(root, symbol, period, cfg=cfg)
                self.context.post_to_main(lambda r=result: self._finish_ok(r))
            except Exception as exc:  # noqa: BLE001
                logger.exception("K线校验失败")
                msg = str(exc)
                self.context.post_to_main(lambda m=msg: self._finish_error(m))

        threading.Thread(target=work, name="QtKlineValidate", daemon=True).start()

    def _finish_ok(self, result: Any) -> None:
        self._running = False
        self.run_btn.setEnabled(not self._closing)
        self._apply_result(result)

    def _finish_error(self, message: str) -> None:
        self._running = False
        self.run_btn.setEnabled(not self._closing)
        self.status_label.setText(f"校验失败：{message}")
        error(self, "校验失败", message)

    def run_sync(self) -> Any:
        """同步执行并刷新界面，返回结果。"""
        result = self.collect_result()
        self._apply_result(result)
        return result

    # ------------------------------ 结果展示 ------------------------------

    def _apply_result(self, result: Any) -> None:
        from src.data.kline_validate import (
            EMA_COLUMNS,
            EMA_PAIR_COLUMNS,
            format_validation_text,
            json_line,
        )
        from src.data.periods import period_label

        self._result = result
        self.conclusion_view.setPlainText(format_validation_text(result))
        self.status_label.setText(
            f"{result.symbol} {period_label(result.period)}：{result.conclusion}（{_status_cn(result.status)}）"
            f" | 校验时间 {result.checked_at}"
        )
        color = {"ok": T.OK, "watch": T.WARN, "empty": T.TEXT_MUTED}.get(result.status, T.TEXT_MUTED)
        self.status_label.setStyleSheet(f"color: {color};")
        self._fill_table(self.source_table, EMA_COLUMNS, [item.as_row() for item in result.ema_sources])
        self._fill_table(self.ema_pair_table, EMA_PAIR_COLUMNS, [pair.as_row() for pair in result.ema_pairs])

        same = result.same_caliber
        same_lines = [same.message, ""]
        for row in same.rebuilt:
            same_lines.append(
                f"{row['来源']}：15分钟 {row['15分钟根数']} 根 → 重拼 {row['重拼根数']} 根；"
                f"本地目标 {row['本地目标根数']} 根，同刻重叠 {row['同刻重叠']} 根，"
                f"收盘差≥1跳 {row['收盘差≥1跳%']}%，最大差 {row['收盘最大差跳']} 跳。{row['说明']}"
            )
        if same.rebuilt_pairs:
            same_lines.append("")
            same_lines.append("按15分钟重拼目标周期后两两对照：")
            for row in same.rebuilt_pairs:
                same_lines.append("  " + json_line(row))
        self.same_view.setPlainText("\n".join(same_lines))

        cmp = result.book.clean_cmp or {}
        self._detail_rows = list(cmp.get("bar_rows") or [])
        self._apply_detail_filter()

    def _apply_detail_filter(self) -> None:
        from src.data.quality import bar_table_columns

        columns = bar_table_columns()
        choice = self.filter_combo.currentText()
        rows = self._detail_rows
        if choice == "仅问题（收盘差≥1跳或阴阳不一致）":
            rows = [
                row
                for row in rows
                if float(row.get("收盘最大差跳") or 0) >= 0.5 or row.get("阴阳一致") == "否"
            ]
        elif choice == "收盘差≥1跳":
            rows = [row for row in rows if float(row.get("收盘最大差跳") or 0) >= 0.5]
        elif choice == "阴阳不一致":
            rows = [row for row in rows if row.get("阴阳一致") == "否"]
        total = len(rows)
        shown = rows[:_DISPLAY_LIMIT]
        self.detail_count_label.setText(
            f"共 {total} 行，界面显示前 {len(shown)} 行；导出Excel可看全部。"
            if total > len(shown)
            else f"共 {total} 行"
        )
        self._fill_table(self.detail_table, columns, shown)

    def _fill_table(
        self,
        table: QTableWidget,
        columns: list[str],
        rows: list[dict[str, Any]],
    ) -> None:
        table.clear()
        table.setColumnCount(len(columns))
        table.setHorizontalHeaderLabels(columns)
        table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, col in enumerate(columns):
                value = row.get(col)
                text = "" if value is None else str(value)
                item = QTableWidgetItem(text)
                if isinstance(value, (int, float)):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                table.setItem(r, c, item)
        table.resizeColumnsToContents()
        for c in range(table.columnCount()):
            if table.columnWidth(c) > 240:
                table.setColumnWidth(c, 240)

    # ------------------------------ 导出与旧版质量报告 ------------------------------

    @wrap_slot
    def _on_export(self) -> None:
        from src.data.kline_validate import write_validation_report

        if self._result is None:
            warn(self, "还没有校验结果", "请先点「开始校验」，再导出Excel。")
            return
        try:
            path = write_validation_report(self.context.root_dir, self._result)
        except Exception as exc:  # noqa: BLE001
            logger.exception("导出K线校验失败")
            error(self, "导出失败", str(exc))
            return
        self.status_label.setText(f"已导出：{path}")
        info(self, "已导出", f"校验报告已保存：\n{path}")
        open_local_file(path)

    @wrap_slot
    def _on_check_quote_quality(self) -> None:
        """保留旧版并排行情质量报告（复用 quality.inspect_quote_book）。"""
        from src.data.quality import inspect_quote_book, write_quality_report

        symbol = self._symbol()
        period = self._period()
        if not symbol or symbol == PLACEHOLDER_SYMBOL:
            warn(self, "还不能检查", "请先选一个合约。")
            return
        try:
            report = inspect_quote_book(self.context.root_dir, symbol, period, cfg=self.context.cfg)
            path = write_quality_report(self.context.root_dir, report)
        except Exception as exc:  # noqa: BLE001
            logger.exception("检查行情质量失败")
            error(self, "检查失败", str(exc))
            return
        title = {"ok": "行情能用", "watch": "该看一眼", "empty": "还没有库存"}.get(
            report.status, "行情质量"
        )
        status_text = {"ok": "ok", "watch": "watch", "empty": "empty"}.get(report.status, report.status)
        self.status_label.setText(f"行情质量 {symbol} {status_text} | {path}")
        info(self, title, f"{report.message}\n\n已保存 {path}")
        open_local_file(path)

    def on_show(self) -> None:
        if self.symbol_combo.findText(PLACEHOLDER_SYMBOL) >= 0 and self.symbol_combo.count() <= 1:
            self._reload_symbols()

    def shutdown(self) -> None:
        self._closing = True
        state = getattr(self, "_page_state", None)
        if state is not None:
            state.flush()
