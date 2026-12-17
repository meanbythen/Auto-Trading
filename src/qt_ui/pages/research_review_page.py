"""复盘独立页：按交易日生成复盘报告，并可保存当天对照基线。

后台线程只通过 AppContext.post_to_main 回主线程更新界面。
"""

from __future__ import annotations

import json
import threading
from datetime import date
from typing import Any

from loguru import logger
from PySide6.QtCore import QDate, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.data.periods import period_label
from src.qt_ui.context import AppContext
from src.qt_ui.models.catalog import period_combo, read_period
from src.qt_ui.pages.backtest_page import date_edit, date_text
from src.qt_ui.pages.research_page import _symbols_from_cfg
from src.qt_ui.theme import tokens
from src.qt_ui.widgets.card import Card, FormGrid
from src.qt_ui.widgets.dialogs import confirm, error, info, warn, wrap_slot
from src.review.replay import ENGINE_BY_LABEL, engine_from_label

SCOPES = ("日盘", "夜盘", "前夜盘+日盘")
EMPTY_SYMBOL = "（还没有）"


class EquityChart(QWidget):
    """回测权益曲线：只读 data/backtest_last.json，画折线与高低点。"""

    def __init__(
        self,
        values: list[float],
        times: list[str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._values = values
        self._times = times
        self.setMinimumSize(520, 280)

    def paintEvent(self, _event: object) -> None:  # noqa: N802 - Qt 命名
        if len(self._values) < 2:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(tokens.BG))
        width = max(480, self.width())
        height = max(260, self.height())
        left, right_pad, top, bottom = 78, 18, 18, 34
        plot_w = max(60, width - left - right_pad)
        plot_h = max(60, height - top - bottom)

        values = self._values
        low, high = min(values), max(values)
        if high - low < 1e-9:
            high += 1.0
            low -= 1.0

        # 横向参考线，方便对照高低点。
        painter.setPen(QPen(QColor(tokens.BORDER), 1))
        for index in range(5):
            y = top + plot_h * index / 4
            painter.drawLine(int(left), int(y), int(left + plot_w), int(y))

        step = max(1, len(values) // 2000)
        points = list(range(0, len(values), step))
        if points[-1] != len(values) - 1:
            points.append(len(values) - 1)
        path = QPainterPath()
        for order, index in enumerate(points):
            x = left + plot_w * index / max(1, len(values) - 1)
            y = top + plot_h * (high - values[index]) / (high - low)
            if order == 0:
                path.moveTo(QPointF(x, y))
            else:
                path.lineTo(QPointF(x, y))
        painter.setPen(QPen(QColor(tokens.ACCENT), 2))
        painter.drawPath(path)

        painter.setFont(QFont("Consolas", 9))
        painter.setPen(QColor(tokens.TEXT_MUTED))
        painter.drawText(
            QRectF(2, top - 8, left - 8, 16),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            f"{high:,.0f}",
        )
        painter.drawText(
            QRectF(2, top + plot_h - 8, left - 8, 16),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            f"{low:,.0f}",
        )
        painter.drawText(
            QRectF(left, top + plot_h + 6, plot_w / 2, 18),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop),
            self._times[0] if self._times else "起点",
        )
        painter.drawText(
            QRectF(left + plot_w / 2, top + plot_h + 6, plot_w / 2, 18),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop),
            self._times[-1] if self._times else "终点",
        )
        painter.end()


class ReviewPage(QWidget):
    """复盘页：左侧条件、右侧报告。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._running = False
        self._build_ui()
        self._refresh_sources_hint()

    # ---------- 界面 ----------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        # 条件区比页面高时滚动，不压缩控件间距。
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

    def _build_form_card(self) -> Card:
        card = Card(
            "复盘条件",
            "用当天真实行情检验策略。每天按日期、品种、信号周期归档在 data/reviews，可点「查看复盘报告」。",
        )
        form = FormGrid()
        strategy = self.context.cfg.get("strategy") or {}

        self.date_edit = date_edit(QDate.currentDate())
        self.date_edit.setToolTip("点日历选择，默认今天")
        form.add("复盘日期", self.date_edit, "点日历选择，默认今天")

        self.symbol = QComboBox()
        self.symbol.setEditable(True)
        self.symbol.setMinimumWidth(160)
        self.symbol.setMaximumWidth(240)
        symbols = list(dict.fromkeys(_symbols_from_cfg(self.context.cfg))) or [EMPTY_SYMBOL]
        self.symbol.addItems(symbols)
        self.symbol.currentTextChanged.connect(lambda _text: self._refresh_sources_hint())
        form.add("品种", self.symbol)

        self.scope = QComboBox()
        self.scope.addItems(list(SCOPES))
        self.scope.setCurrentIndex(2)
        form.add("看哪段", self.scope)

        self.tf = period_combo(str(strategy.get("timeframe") or "15"))
        form.add("信号周期", self.tf)

        self.trail = period_combo(str(strategy.get("trail_timeframe") or "15"))
        form.add("止损周期", self.trail)

        self.engine = QComboBox()
        self.engine.setMinimumWidth(200)
        labels = list(ENGINE_BY_LABEL) + ["只看盘面"]
        self.engine.addItems(labels)
        current = str(strategy.get("engine") or "")
        for index, label in enumerate(labels):
            if ENGINE_BY_LABEL.get(label) == current:
                self.engine.setCurrentIndex(index)
                break
        else:
            if not current:
                self.engine.setCurrentText("只看盘面")
        form.add("策略对照", self.engine)

        self.note = QPlainTextEdit()
        self.note.setFixedHeight(90)
        self.note.setPlaceholderText("当日仓位、基差、库存、快讯等补充（可选）")
        form.add("基本面补充", self.note)

        card.body().addWidget(form)

        self.sources_label = QLabel("")
        self.sources_label.setObjectName("CardNote")
        self.sources_label.setWordWrap(True)
        card.body().addWidget(self.sources_label)

        run_row = QHBoxLayout()
        run_row.setSpacing(8)
        self.run_btn = QPushButton("生成复盘")
        self.run_btn.setObjectName("Primary")
        self.run_btn.clicked.connect(self.generate)
        run_row.addWidget(self.run_btn)
        self.browse_btn = QPushButton("查看复盘报告")
        self.browse_btn.setObjectName("Ghost")
        self.browse_btn.clicked.connect(self._browse_review_reports)
        run_row.addWidget(self.browse_btn)
        self.baseline_btn = QPushButton("保存当天基线")
        self.baseline_btn.setObjectName("Ghost")
        self.baseline_btn.clicked.connect(self.save_baseline)
        run_row.addWidget(self.baseline_btn)
        run_row.addStretch(1)
        card.body().addLayout(run_row)

        baseline_hint = QLabel(
            "把这一天「策略会不会开、程序有没有下单、账本有没有记」收成一份对照。"
            "以后改策略可以拿同一天重跑，看出信号笔数有没有变。不是买卖点。"
        )
        baseline_hint.setObjectName("CardNote")
        baseline_hint.setWordWrap(True)
        card.body().addWidget(baseline_hint)

        self.sheet_btn = QPushButton("生成上线评审单")
        self.sheet_btn.setObjectName("Ghost")
        self.sheet_btn.clicked.connect(self.open_release_sheet)
        card.body().addWidget(self.sheet_btn)
        sheet_hint = QLabel(
            "一页看完数据门禁、样本外、镜像差异率、仿真滑点。签字只写「允许小资金挂机」或"
            "「继续观察」，不改配置，也不自动开仓。"
        )
        sheet_hint.setObjectName("CardNote")
        sheet_hint.setWordWrap(True)
        card.body().addWidget(sheet_hint)

        fill_btn = QPushButton("按配置页重新填入")
        fill_btn.setObjectName("Ghost")
        fill_btn.clicked.connect(self.fill_from_config)
        card.body().addWidget(fill_btn)

        equity_btn = QPushButton("看最近一次回测权益曲线")
        equity_btn.setObjectName("Ghost")
        equity_btn.clicked.connect(self.show_backtest_equity)
        card.body().addWidget(equity_btn)

        self.status = QLabel(
            "选好日期和品种后点「生成复盘」。"
            "报告里的「今日一致性」就是同日对照：回测镜像放弃 / 1 分钟复核 / 实盘闸门拦下，"
            "同一天并排看差异原因（追价、过期K、风控等）。要对照先开历史回测的「实盘镜像闸门」。"
        )
        self.status.setObjectName("CardNote")
        self.status.setWordWrap(True)
        card.body().addWidget(self.status)
        card.body().addStretch(1)
        return card

    def _build_result_card(self) -> Card:
        card = Card("复盘报告", "生成后按日期、品种、信号周期归档，可点「查看复盘报告」")
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setPlaceholderText(
            "报告依次包含：成绩单 → 盘面 → 技术 → 基本面 → 策略对照 → 信号质量(MAE/MFE/R) → "
            "真实记录 → 信号与实盘对照 → 缺陷与改进 → 近几日/回测基准 → 综合。"
            "合约和信号周期跟策略腿一致时，末尾再按当天运行日志回溯开仓、拦截、成交和止损。"
        )
        card.body().addWidget(self.output, 1)
        return card

    # ---------- 页面生命周期 ----------
    def on_show(self) -> None:
        """按全局合约列表刷新品种，保留当前选择；不自动生成。"""
        symbols = list(dict.fromkeys(_symbols_from_cfg(self.context.cfg))) or [EMPTY_SYMBOL]
        current = self.symbol.currentText()
        self.symbol.blockSignals(True)
        self.symbol.clear()
        self.symbol.addItems(symbols)
        index = self.symbol.findText(current)
        if index >= 0:
            self.symbol.setCurrentIndex(index)
        elif current:
            self.symbol.insertItem(0, current)
            self.symbol.setCurrentIndex(0)
        self.symbol.blockSignals(False)
        self._refresh_sources_hint()

    # ---------- 推荐来源 ----------
    def _refresh_sources_hint(self) -> None:
        """按当前品种刷新「推荐手动来源」小字，避免一直显示上一个品种的网站。"""
        symbol = self._current_symbol()
        if not symbol:
            self.sources_label.setText("请先在「品种与合约.xlsx」启用要复盘的合约，再看推荐来源。")
            return
        from src.review.sources import sources_hint_lines

        self.sources_label.setText("\n".join(sources_hint_lines(symbol)))

    # ---------- 生成复盘 ----------
    @wrap_slot
    def generate(self) -> None:
        values = self._read_form()
        if values is None or self._running:
            return
        cfg = self._cfg_for(values["symbol"], values["engine"])
        symbol = values["symbol"]
        raw_day = values["raw_day"]
        trade_date = values["trade_date"]
        scope = values["scope"]
        note = self.note.toPlainText().strip()

        self._set_running(True)
        self.status.setText("正在生成复盘…")
        self.output.setPlainText("正在生成复盘…\n需要拉取行情，可能要半分钟。")
        self.context.emit_log(f"开始复盘 {symbol} {raw_day} {scope} | {self.engine.currentText().strip()}")

        def _work() -> None:
            try:
                from src.review import build_review

                text = build_review(
                    cfg,
                    symbol=symbol,
                    trade_date=trade_date,
                    scope=scope,
                    engine=values["engine"],
                    user_note=note,
                    root=self.context.root_dir,
                )
                try:
                    from src.account.slippage_log import quality_text, summarize_text

                    text = (
                        f"{text}\n\n{summarize_text(self.context.root_dir)}"
                        f"\n\n{quality_text(self.context.root_dir, cfg)}"
                    )
                except Exception:  # noqa: BLE001 - 滑点段失败不影响正文
                    logger.debug("滑点汇总失败，已忽略", exc_info=True)
                try:
                    from src.trader.order_timeline import format_recent_text

                    text = f"{text}\n\n{format_recent_text(self.context.root_dir)}"
                except Exception:  # noqa: BLE001 - 时间线段失败不影响正文
                    logger.debug("订单时间线读取失败，已忽略", exc_info=True)
                self.context.post_to_main(lambda t=text: self._finish_review(t, symbol, raw_day))
            except Exception as exc:  # noqa: BLE001 - 后台异常统一回主线程提示
                message = str(exc)
                self.context.post_to_main(lambda m=message: self._fail_review(m))

        threading.Thread(target=_work, name="QtReview", daemon=True).start()

    def _finish_review(self, text: str, symbol: str, raw_day: str) -> None:
        self._set_running(False)
        self.output.setPlainText(text)
        self.status.setText(f"复盘完成：{symbol} {raw_day}")
        self.context.emit_log(f"复盘完成 {symbol} {raw_day}")

    def _fail_review(self, message: str) -> None:
        self._set_running(False)
        self.output.setPlainText(f"复盘失败：\n{message}")
        self.status.setText("复盘失败")
        self.context.emit_log(f"复盘失败: {message}")
        error(self, "复盘失败", message)

    @wrap_slot
    def _browse_review_reports(self) -> None:
        """弹窗：按日期、品种、信号周期查看已经生成的复盘全文。"""
        from src.backtest.param_history import strategy_display_name
        from src.qt_ui.pages.backtest_page import _fit_combo_width, _open_path
        from src.review.archive import (
            list_review_reports,
            load_review_text,
            review_filter_choices,
            reviews_dir,
        )
        from src.utils.trading_day import futures_trading_day

        root = self.context.root_dir
        dlg = QDialog(self)
        dlg.setWindowTitle("复盘报告")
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
        tip = QLabel("每次点「生成复盘」都会按日期、品种、信号周期归档到 data/reviews。这里可以查以前的全文。")
        tip.setWordWrap(True)
        lay.addWidget(tip)

        filters = QHBoxLayout()
        today = futures_trading_day()
        date_from = date_edit(QDate(today.year - 1, today.month, today.day))
        date_to = date_edit(QDate(today.year, today.month, today.day))
        filters.addWidget(QLabel("从"))
        filters.addWidget(date_from)
        filters.addWidget(QLabel("到"))
        filters.addWidget(date_to)

        choices = review_filter_choices(root)
        sym_box = QComboBox()
        sym_box.setEditable(True)
        sym_box.addItem("（全部品种）", "")
        for item in choices["symbols"]:
            sym_box.addItem(item, item)
        tf_box = QComboBox()
        tf_box.addItem("（全部周期）", "")
        for item in choices["timeframes"]:
            tf_box.addItem(period_label(item), item)
        _fit_combo_width(sym_box, pad=48)
        _fit_combo_width(tf_box)
        query_btn = QPushButton("查询")
        query_btn.setObjectName("Primary")
        filters.addWidget(QLabel("品种"))
        filters.addWidget(sym_box)
        filters.addWidget(QLabel("周期"))
        filters.addWidget(tf_box)
        filters.addWidget(query_btn)
        filters.addStretch(1)
        lay.addLayout(filters)

        columns = ["序号", "日期", "品种", "信号周期", "止损周期", "策略", "看哪段", "有效性", "稳定性", "可信度"]
        table = QTableWidget(0, len(columns))
        table.setHorizontalHeaderLabels(columns)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        table.setAlternatingRowColors(True)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        table.setColumnWidth(0, 48)
        lay.addWidget(table, 1)

        viewer = QPlainTextEdit()
        viewer.setReadOnly(True)
        viewer.setPlaceholderText("选中一行后点「看报告」")
        lay.addWidget(viewer, 2)

        btn_row = QHBoxLayout()
        view_btn = QPushButton("看报告")
        view_btn.setObjectName("Primary")
        folder_btn = QPushButton("打开归档文件夹")
        close_btn = QPushButton("关闭")
        btn_row.addWidget(view_btn)
        btn_row.addWidget(folder_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(close_btn)
        lay.addLayout(btn_row)

        rows_cache: list[dict[str, Any]] = []

        def _fill() -> None:
            rows_cache.clear()
            try:
                start = date.fromisoformat(date_text(date_from))
                end = date.fromisoformat(date_text(date_to))
            except ValueError:
                viewer.setPlainText("日期请按 YYYY-MM-DD。")
                return
            symbol = str(sym_box.currentData() or sym_box.currentText() or "").strip()
            if symbol.startswith("（"):
                symbol = ""
            period = str(tf_box.currentData() or "")
            found = list_review_reports(
                root,
                date_from=start,
                date_to=end,
                symbol=symbol,
                timeframe=period,
            )
            rows_cache.extend(found)
            table.setRowCount(len(found))
            for index, row in enumerate(found):
                day = row.get("date")
                values = [
                    str(index + 1),
                    day.isoformat() if isinstance(day, date) else "",
                    str(row.get("symbol") or ""),
                    period_label(str(row.get("timeframe") or "")) if row.get("timeframe") else "（未记录）",
                    period_label(str(row.get("trail_timeframe") or "")) if row.get("trail_timeframe") else "",
                    strategy_display_name(str(row.get("engine"))) if row.get("engine") else "只看盘面",
                    str(row.get("scope") or ""),
                    str(row.get("effectiveness") or ""),
                    str(row.get("stability") or ""),
                    str(row.get("credibility") or ""),
                ]
                for col, text in enumerate(values):
                    item = QTableWidgetItem(text)
                    table.setItem(index, col, item)
            if not found:
                viewer.setPlainText("这个范围里还没有复盘。先在左边点「生成复盘」。")
            else:
                viewer.setPlainText(f"共 {len(found)} 篇。选中一行后点「看报告」。")

        def _show_selected() -> None:
            row_index = table.currentRow()
            if row_index < 0 or row_index >= len(rows_cache):
                warn(dlg, "还没选报告", "请先在表里点一行。")
                return
            path = rows_cache[row_index].get("path")
            text = load_review_text(path) if path else ""
            viewer.setPlainText(text or "这篇报告文件已经不在了。")

        query_btn.clicked.connect(_fill)
        view_btn.clicked.connect(_show_selected)
        table.itemDoubleClicked.connect(lambda *_args: _show_selected())
        folder_btn.clicked.connect(lambda: _open_path(str(reviews_dir(root))))
        close_btn.clicked.connect(dlg.accept)
        _fill()
        dlg.exec()

    # ---------- 保存基线 ----------
    @wrap_slot
    def save_baseline(self) -> None:
        values = self._read_form()
        if values is None or self._running:
            return
        cfg = self._cfg_for(values["symbol"], values["engine"])
        symbol = values["symbol"]
        raw_day = values["raw_day"]
        trade_date = values["trade_date"]
        scope = values["scope"]

        self._set_running(True)
        self.status.setText("正在保存当天基线…")
        self.output.setPlainText("正在保存当天基线…\n会再对照一次策略重放、事件和账本。")
        self.context.emit_log(f"开始保存基线 {symbol} {raw_day}")

        def _work() -> None:
            try:
                from src.review.system_baseline import (
                    CATEGORY_LABELS,
                    load_pack,
                    save_current_baseline,
                )

                path = save_current_baseline(
                    cfg,
                    symbol=symbol,
                    trade_date=trade_date,
                    scope=scope,
                    engine=values["engine"],
                    root=self.context.root_dir,
                )
                pack = load_pack(path)
                case = (pack.get("cases") or [{}])[0]
                cats = [
                    CATEGORY_LABELS.get(str(code), str(code))
                    for code in (case.get("categories") or [])
                ]
                text = (
                    f"已保存当天基线：{path}\n"
                    f"合约 {case.get('symbol')}  策略 {case.get('engine') or '只看盘面'}  {case.get('trade_date')}\n"
                    f"重放开仓 {case.get('replay_opens')} 笔；事件 {case.get('event_orders')} 条；"
                    f"账本 {case.get('book_fills')} 笔。\n"
                    f"分类：{'、'.join(cats) or '—'}\n"
                    "这是对照样本，不是买卖建议。以后改策略可拿同一天重跑，看笔数有没有变。"
                )
                self.context.post_to_main(lambda t=text, p=str(path): self._finish_baseline(t, p))
            except Exception as exc:  # noqa: BLE001 - 后台异常统一回主线程提示
                message = str(exc)
                self.context.post_to_main(lambda m=message: self._fail_baseline(m))

        threading.Thread(target=_work, name="QtReviewBaseline", daemon=True).start()

    def _finish_baseline(self, text: str, path: str) -> None:
        self._set_running(False)
        self.output.setPlainText(text)
        self.status.setText("基线已保存")
        self.context.emit_log(f"基线已保存 {path}")

    def _fail_baseline(self, message: str) -> None:
        self._set_running(False)
        self.output.setPlainText(f"保存基线失败：\n{message}")
        self.status.setText("保存基线失败")
        self.context.emit_log(f"保存基线失败: {message}")
        error(self, "保存基线失败", message)

    # ---------- 上线评审单 ----------
    def open_release_sheet(self) -> None:
        """生成上线评审单：五项证据一页，签字另存，不改任何交易参数。"""
        from src.review.release_sheet import build_release_sheet

        try:
            sheet = build_release_sheet(
                self.context.root_dir,
                self.context.cfg,
                symbol=self._current_symbol(),
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("生成上线评审单失败")
            error(self, "生成失败", f"评审单没生成出来：{exc}")
            return
        self._show_release_sheet_dialog(sheet)

    def _show_release_sheet_dialog(self, sheet: Any) -> None:
        """预览评审单；只有填了签字人才写 release_sheet.json。"""
        from src.review.release_sheet import (
            DECISIONS,
            format_release_sheet,
            save_release_sheet,
            sign_release_sheet,
        )

        dialog = QDialog(self)
        dialog.setWindowTitle("上线评审单")
        dialog.resize(780, 720)
        dialog.setMinimumSize(640, 520)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        preview = QPlainTextEdit()
        preview.setReadOnly(True)
        preview.setPlainText(format_release_sheet(sheet))
        layout.addWidget(preview, 1)

        form = QHBoxLayout()
        form.setSpacing(8)
        form.addWidget(QLabel("签字人"))
        name = QLineEdit()
        name.setPlaceholderText("姓名")
        name.setFixedWidth(120)
        form.addWidget(name)
        form.addWidget(QLabel("决定"))
        decision = QComboBox()
        decision.addItems(list(DECISIONS))
        decision.setCurrentIndex(1)
        decision.setFixedWidth(150)
        form.addWidget(decision)
        note = QLineEdit()
        note.setPlaceholderText("备注（可空）")
        form.addWidget(note, 1)
        layout.addLayout(form)

        def refresh() -> None:
            text = format_release_sheet(sheet)
            preview.setPlainText(text)
            self.output.setPlainText(text)

        def on_save() -> None:
            path = save_release_sheet(self.context.root_dir, format_release_sheet(sheet))
            self.context.emit_log(f"上线评审单已保存：{path}")
            info(dialog, "已保存", f"评审单已写到：\n{path}")

        def on_sign() -> None:
            signer = name.text().strip()
            if not signer:
                warn(dialog, "还差签字人", "请先填签字人名字。")
                return
            if sheet.verdict.startswith("不通过") and not confirm(
                dialog,
                "评审没通过",
                "这份评审单有「不通过」项。仍要签字留档吗？签字不会改配置或放宽风控。",
            ):
                return
            try:
                sign_release_sheet(
                    self.context.root_dir,
                    sheet,
                    signed_by=signer,
                    decision=decision.currentText(),
                    note=note.text(),
                )
            except ValueError as exc:
                warn(dialog, "证据未齐", str(exc))
                return
            refresh()
            self.context.emit_log(
                f"上线评审单已签字：{signer} / {decision.currentText()}（只留档，不改配置）"
            )

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        save_btn = QPushButton("只保存")
        save_btn.setObjectName("Ghost")
        save_btn.clicked.connect(on_save)
        buttons.addWidget(save_btn)
        sign_btn = QPushButton("签字并保存")
        sign_btn.setObjectName("Primary")
        sign_btn.clicked.connect(on_sign)
        buttons.addWidget(sign_btn)
        buttons.addStretch(1)
        close_btn = QPushButton("关闭")
        close_btn.setObjectName("Ghost")
        close_btn.clicked.connect(dialog.accept)
        buttons.addWidget(close_btn)
        layout.addLayout(buttons)

        dialog.exec()

    # ---------- 回测权益曲线 ----------
    def show_backtest_equity(self) -> None:
        """只读 data/backtest_last.json 画权益曲线，不改任何东西。"""
        path = self.context.root_dir / "data" / "backtest_last.json"
        if not path.exists():
            info(self, "还没有回测", "先到历史回测页跑一次，再来看权益曲线。")
            return
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            error(self, "读不出来", f"{path} 解析失败：{exc}")
            return
        values = [float(value) for value in payload.get("equity") or []]
        times = [str(value) for value in payload.get("equity_times") or []]
        if len(values) < 2:
            info(
                self,
                "没有完整曲线",
                "这份回测是旧版本保存的，只存了最后一个权益值。\n重新跑一次回测就会带上完整曲线。",
            )
            return

        dialog = QDialog(self)
        dialog.setWindowTitle("回测权益曲线")
        dialog.resize(900, 520)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(6)
        head = QLabel(
            f"{payload.get('symbol') or '—'} · {payload.get('timeframe') or '—'} 分钟 · "
            f"{len(values)} 个点 · 末值 {values[-1]:,.0f} 元"
        )
        layout.addWidget(head)
        layout.addWidget(EquityChart(values, times), 1)
        footer = QLabel(
            f"{times[0] if times else ''}  ～  {times[-1] if times else ''}    纵轴：权益（元）"
        )
        footer.setObjectName("CardNote")
        layout.addWidget(footer)
        dialog.exec()

    # ---------- 按配置页回填 ----------
    def fill_from_config(self) -> None:
        """把配置页当前策略腿的品种、周期和策略抄到复盘页。不改复盘日期，也不写文件。"""
        from src.qt_ui.pages.backtest_page import _leg_scope
        from src.strategy.leg_config import legs_for_symbol, parse_legs

        cfg = self.context.cfg
        symbols = list(dict.fromkeys(_symbols_from_cfg(cfg)))
        current = self._current_symbol()
        leg = legs_for_symbol(cfg, current) if current else None
        if leg is None:
            legs = parse_legs(cfg)
            leg = legs[0] if legs else None
        target = str((leg or {}).get("symbol") or current or (symbols[0] if symbols else ""))
        if target:
            index = self.symbol.findText(target)
            if index < 0:
                self.symbol.addItem(target)
                index = self.symbol.count() - 1
            self.symbol.setCurrentIndex(index)
        scope = _leg_scope(cfg, target)
        self._set_period(self.tf, scope["timeframe"])
        self._set_period(self.trail, scope["trail_timeframe"])
        label = next(
            (text for text, code in ENGINE_BY_LABEL.items() if code == scope["engine"]),
            "",
        )
        if label and self.engine.findText(label) >= 0:
            self.engine.setCurrentText(label)
        self._refresh_sources_hint()
        shown = self.symbol.currentText().strip() or EMPTY_SYMBOL
        engine_note = f"，策略 {label}" if label else ""
        self.context.emit_log(f"已按配置页填好复盘的品种、周期{engine_note}，品种 {shown}")

    def _set_period(self, combo: QComboBox, code: str) -> None:
        label = period_label(code)
        if combo.findText(label) < 0:
            combo.addItem(label)
        combo.setCurrentText(label)

    # ---------- 工具 ----------
    def _current_symbol(self) -> str:
        symbol = self.symbol.currentText().strip()
        return "" if symbol in {"", EMPTY_SYMBOL} else symbol

    def _set_running(self, running: bool) -> None:
        self._running = running
        self.run_btn.setEnabled(not running)
        self.baseline_btn.setEnabled(not running)
        self.sheet_btn.setEnabled(not running)

    def _cfg_for(self, symbol: str, engine: str | None) -> dict[str, Any]:
        cfg = self.context.clone_cfg()
        st = cfg.setdefault("strategy", {})
        st["timeframe"] = read_period(self.tf)
        st["trail_timeframe"] = read_period(self.trail)
        st["symbols"] = [symbol]
        if engine:
            st["engine"] = engine
        return cfg

    def _read_form(self) -> dict[str, Any] | None:
        """校验并读出表单；日期、品种、策略不对时弹框并返回 None。"""
        raw_day = date_text(self.date_edit)
        try:
            trade_date = date.fromisoformat(raw_day)
        except ValueError:
            error(self, "日期不对", "请按 YYYY-MM-DD 填写，例如 2026-10-14。")
            return None

        symbol = self._current_symbol()
        if not symbol:
            warn(self, "还没有合约", "请先在「品种与合约.xlsx」里启用要复盘的合约。")
            return None

        label = self.engine.currentText().strip()
        if label == "只看盘面":
            engine: str | None = None
        elif label in ENGINE_BY_LABEL:
            engine = ENGINE_BY_LABEL[label]
        else:
            engine = engine_from_label(label)
            if engine is None:
                error(self, "策略不对", "请重新选择「策略对照」。")
                return None

        return {
            "raw_day": raw_day,
            "trade_date": trade_date,
            "symbol": symbol,
            "engine": engine,
            "scope": self.scope.currentText().strip() or SCOPES[2],
        }
