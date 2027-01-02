"""
历史回测 AI 分析页。

功能：挑一份历史回测归档，让大模型结合行情画像、分段绩效、过拟合检验给出分析；可以继续追问。
原理：素材由 src/backtest/ai_digest 从归档算好，模型只负责解读，不预测点位、不下单。
      服务商、密钥、脱敏、追问会话都复用已有实现，本页只管筛选、排版和调用的线程调度。
      模型输出只留在本页和 data/backtest_ai/，不写回回测归档，保持归档是原始证据。
"""

from __future__ import annotations

import threading
from datetime import date
from pathlib import Path
from typing import Any

from loguru import logger
from PySide6.QtCore import QDate
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.backtest import report_archive
from src.backtest.ai_comment import (
    ask_backtest,
    format_transcript,
    interpret_backtest,
    load_session,
    strip_comment,
)
from src.backtest.ai_digest import build_digest, digest_meta
from src.backtest.strategy_code_review import (
    build_review_material,
    max_chars_from_cfg,
    review_strategy_code,
    save_review,
)
from src.backtest.param_history import strategy_display_name
from src.data.periods import period_label
from src.qt_ui.context import AppContext
from src.qt_ui.pages.backtest_page import date_edit, date_text
from src.qt_ui.theme import tokens
from src.qt_ui.widgets.card import Card
from src.qt_ui.widgets.dialogs import error, warn, wrap_slot

# 左栏只有 600 宽，列多了要横向滚动，所以只留挑选报告必须看的几项。
# 最大回撤等完整数字在右侧分析摘要里，不在这里重复。
COLUMNS = ("归档时间", "品种", "策略", "信号周期", "净盈亏", "胜率")


def _fmt_money(value: Any) -> str:
    try:
        return f"{float(value):,.0f}"
    except (TypeError, ValueError):
        return "—"


def _fmt_pct(value: Any) -> str:
    try:
        return f"{float(value) * 100:.1f}%"
    except (TypeError, ValueError):
        return "—"


def _short_time(value: Any) -> str:
    """归档时间在左栏只放得下「月-日 时:分」，年份对挑选报告没帮助。"""
    text = str(value or "").replace("T", " ")
    if len(text) >= 16:
        return text[5:16]
    return text


class AiAnalysisPage(QWidget):
    """独立页：左边选历史回测，右边看 AI 分析并追问。"""

    def __init__(self, context: AppContext) -> None:
        super().__init__()
        self.context = context
        self._rows: list[dict[str, Any]] = []
        self._busy = False
        self._loaded_once = False
        self._digest = ""
        self._current_exp = ""
        self._current_symbol = ""
        self._current_engine = ""
        self._current_tf = ""

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(10)

        title = QLabel("AI 分析")
        title.setStyleSheet(f"font-size: 20px; font-weight: 600; color: {tokens.TEXT};")
        outer.addWidget(title)
        tip = QLabel(
            "挑一份历史回测归档，把行情画像、分段绩效、过拟合检验和同品种其他策略一起交给大模型分析。"
            "「代码级审查」再进一步：把这条腿的引擎源码、引擎直接引用的辅助模块和回测绩效一起送审，"
            "判断理论是否站得住、代码有没有写全，并给出分阶段的迭代路径。"
            "只给判断和建议，不会下单，也不会预测点位。密钥沿用复盘页的接入设置。"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet(f"color: {tokens.TEXT_MUTED};")
        outer.addWidget(tip)

        # 左右分栏：左边选归档，右边看分析。中间可拖动，右侧默认更宽。
        splitter = QSplitter()
        splitter.setChildrenCollapsible(False)

        card = Card("历史回测归档", "来自 data/experiments，每次历史回测都会自动归档")
        filters = QGridLayout()
        filters.setHorizontalSpacing(8)
        filters.setVerticalSpacing(6)
        today = date.today()
        self.date_from = date_edit(QDate(today.year - 1, today.month, today.day))
        self.date_to = date_edit(QDate(today.year, today.month, today.day))
        self.sym_box = QComboBox()
        self.sym_box.addItem("（全部品种）", "")
        self.engine_box = QComboBox()
        self.engine_box.addItem("（全部策略）", "")
        self.tf_box = QComboBox()
        self.tf_box.addItem("（全部周期）", "")
        self.query_btn = QPushButton("查询")
        self.query_btn.setObjectName("Primary")
        filters.addWidget(QLabel("从"), 0, 0)
        filters.addWidget(self.date_from, 0, 1)
        filters.addWidget(QLabel("到"), 0, 2)
        filters.addWidget(self.date_to, 0, 3)
        filters.addWidget(QLabel("品种"), 1, 0)
        filters.addWidget(self.sym_box, 1, 1)
        filters.addWidget(QLabel("策略"), 1, 2)
        filters.addWidget(self.engine_box, 1, 3)
        filters.addWidget(QLabel("周期"), 2, 0)
        filters.addWidget(self.tf_box, 2, 1)
        filters.addWidget(self.query_btn, 2, 3)
        filters.setColumnStretch(1, 1)
        filters.setColumnStretch(3, 1)
        card.body().addLayout(filters)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(list(COLUMNS))
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        # 左栏窄，六列均分，避免横向滚动条把最后一行压掉。
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        header.setStretchLastSection(False)
        card.body().addWidget(self.table, 1)
        splitter.addWidget(card)

        result_card = Card("AI 分析", "先选一行，再点「生成分析」或「代码级审查」；追问只针对当前这份回测")
        self.provider_label = QLabel("")
        self.provider_label.setStyleSheet(f"color: {tokens.TEXT_MUTED};")
        result_card.body().addWidget(self.provider_label)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setPlaceholderText("选中一份回测后点「生成分析」")
        result_card.body().addWidget(self.output, 2)

        self.chat_output = QPlainTextEdit()
        self.chat_output.setReadOnly(True)
        self.chat_output.setMaximumHeight(110)
        self.chat_output.setPlaceholderText("追问记录会显示在这里")
        result_card.body().addWidget(self.chat_output)

        ask_row = QHBoxLayout()
        self.ask_edit = QLineEdit()
        self.ask_edit.setPlaceholderText("对着这份回测追问，例如：这套参数在震荡段为什么亏")
        self.ask_btn = QPushButton("追问")
        ask_row.addWidget(self.ask_edit, 1)
        ask_row.addWidget(self.ask_btn)
        result_card.body().addLayout(ask_row)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setStyleSheet(f"color: {tokens.TEXT_MUTED};")
        result_card.body().addWidget(self.status)

        btn_row = QHBoxLayout()
        self.analyze_btn = QPushButton("生成分析")
        self.analyze_btn.setObjectName("Primary")
        self.review_btn = QPushButton("代码级审查")
        self.save_btn = QPushButton("保存分析")
        btn_row.addWidget(self.analyze_btn)
        btn_row.addWidget(self.review_btn)
        btn_row.addWidget(self.save_btn)
        btn_row.addStretch(1)
        result_card.body().addLayout(btn_row)
        splitter.addWidget(result_card)

        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([600, 760])
        outer.addWidget(splitter, 1)

        self.query_btn.clicked.connect(self.refresh)
        self.analyze_btn.clicked.connect(self.analyze)
        self.review_btn.clicked.connect(self.review_code)
        self.save_btn.clicked.connect(self.save_analysis)
        self.ask_btn.clicked.connect(self.ask)
        self.ask_edit.returnPressed.connect(self.ask)
        self.table.itemSelectionChanged.connect(self._on_select)
        self._setup_page_state()

    def _setup_page_state(self) -> None:
        """记住筛选条件；结束日期默认仍跟今天走。下拉项是打开时才填的，填完再套一次。"""
        from src.qt_ui.page_state import PageState

        self._page_state = PageState(self.context, "ai_analysis")
        self._page_state.bind("date_from", self.date_from)
        self._page_state.bind("date_to", self.date_to, rolling_today=True)
        self._page_state.bind("symbol", self.sym_box)
        self._page_state.bind("engine", self.engine_box)
        self._page_state.bind("tf", self.tf_box)
        self._page_state.restore()

    # ---------- 生命周期 ----------

    def on_show(self) -> None:
        if self._loaded_once:
            self._refresh_key_hint()
            return
        self._loaded_once = True
        self._fill_filters()
        self._page_state.apply_values()
        self.refresh()
        self._refresh_key_hint()

    def _refresh_key_hint(self) -> None:
        from src.review.llm_comment import current_provider_label, has_saved_key

        label = current_provider_label(self.context.cfg)
        if has_saved_key(self.context.cfg):
            self.provider_label.setText(f"当前服务商：{label}（已在复盘页配好密钥）")
        else:
            self.provider_label.setText(
                f"当前服务商：{label}，还没有密钥。请先到「复盘」页粘贴密钥并点「保存接入设置」。"
            )

    # ---------- 筛选与列表 ----------

    def _fill_filters(self) -> None:
        try:
            choices = report_archive.filter_choices(self.context.root_dir)
        except Exception as exc:  # noqa: BLE001 - 归档索引坏了不该让页面打不开
            logger.warning("读取回测筛选选项失败: {}", exc)
            return
        for symbol in choices.get("symbols", []):
            self.sym_box.addItem(symbol, symbol)
        for engine in choices.get("engines", []):
            self.engine_box.addItem(strategy_display_name(engine), engine)
        for tf in choices.get("timeframes", []):
            self.tf_box.addItem(period_label(tf), tf)

    @wrap_slot
    def refresh(self) -> None:
        try:
            start = date.fromisoformat(date_text(self.date_from))
            end = date.fromisoformat(date_text(self.date_to))
        except ValueError:
            warn(self, "日期不对", "请按 YYYY-MM-DD 填写。")
            return
        symbol = str(self.sym_box.currentData() or "")
        engine = str(self.engine_box.currentData() or "")
        timeframe = str(self.tf_box.currentData() or "")
        try:
            rows = report_archive.list_backtest_reports(
                self.context.root_dir,
                date_from=start,
                date_to=end,
                symbol=symbol or None,
                engine=engine or None,
                timeframe=timeframe or None,
            )
        except Exception as exc:  # noqa: BLE001 - 归档读失败要告诉人，但不崩页面
            error(self, "读不到回测归档", str(exc))
            return
        self._rows = rows
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            values = (
                _short_time(row.get("created_at")),
                str(row.get("symbol") or ""),
                strategy_display_name(str(row.get("engine") or "")) if row.get("engine") else "—",
                period_label(str(row.get("timeframe") or "")) if row.get("timeframe") else "—",
                _fmt_money(row.get("net_pnl")),
                _fmt_pct(row.get("win_rate")),
            )
            for col, text in enumerate(values):
                self.table.setItem(index, col, QTableWidgetItem(text))
        if rows:
            self.status.setText(f"共 {len(rows)} 份回测归档。选中一行后点「生成分析」。")
        else:
            self.status.setText("这个范围里没有回测归档，先去「历史回测」跑一次。")

    def _selected_row(self) -> dict[str, Any] | None:
        index = self.table.currentRow()
        if index < 0 or index >= len(self._rows):
            warn(self, "还没选回测", "请先在表里点一行。")
            return None
        return self._rows[index]

    def _on_select(self) -> None:
        row = self._selected_row_silent()
        if row is None:
            self.chat_output.clear()
            return
        exp = str(row.get("experiment_id") or "")
        self._current_exp = exp
        try:
            session = load_session(self.context.root_dir, exp)
        except Exception:  # noqa: BLE001 - 会话读不到就当没有
            session = {"turns": []}
        self.chat_output.setPlainText(format_transcript(session))

    def _selected_row_silent(self) -> dict[str, Any] | None:
        index = self.table.currentRow()
        if index < 0 or index >= len(self._rows):
            return None
        return self._rows[index]

    # ---------- 分析 ----------

    def _check_ready(self) -> dict[str, Any] | None:
        from src.review.llm_comment import current_provider_label, has_saved_key

        row = self._selected_row()
        if row is None:
            return None
        if not has_saved_key(self.context.cfg):
            label = current_provider_label(self.context.cfg)
            warn(self, "还没有密钥", f"请先到「复盘」页粘贴 {label} 的密钥并点「保存接入设置」。")
            return None
        return row

    def _set_busy(self, flag: bool, text: str = "") -> None:
        self._busy = flag
        self.analyze_btn.setEnabled(not flag)
        self.review_btn.setEnabled(not flag)
        self.ask_btn.setEnabled(not flag)
        self.query_btn.setEnabled(not flag)
        if text:
            self.status.setText(text)

    @wrap_slot
    def analyze(self) -> None:
        if self._busy:
            return
        row = self._check_ready()
        if row is None:
            return
        exp = str(row.get("experiment_id") or "")
        if not exp:
            warn(self, "这份归档没有编号", "归档索引缺少 experiment_id，无法生成摘要。")
            return
        self._set_busy(True, "正在整理回测摘要并请大模型分析…")
        cfg = self.context.clone_cfg()

        def _finish(digest: str, text: str, meta: dict[str, Any]) -> None:
            self._set_busy(False, "分析完成。这是模型意见，不是下单指令。")
            self._digest = digest
            self.output.setPlainText(text)
            self._current_exp = exp
            self._current_symbol = str(meta.get("symbol") or "")
            self._current_engine = str(meta.get("engine") or "")
            self._current_tf = str(meta.get("timeframe") or "")
            self.context.emit_log(f"回测 AI 分析完成 {self._current_symbol} {exp}")
            self._refresh_chat(exp)

        def _fail(message: str) -> None:
            self._set_busy(False, "分析失败，摘要没有改动")
            error(self, "分析失败", message)

        def _work() -> None:
            try:
                digest = build_digest(self.context.root_dir, exp)
                meta = digest_meta(self.context.root_dir, exp)
                text = interpret_backtest(digest, cfg=cfg)
                self.context.post_to_main(lambda d=digest, t=text, m=meta: _finish(d, t, m))
            except Exception as exc:  # noqa: BLE001 - 失败要显示原因，不能静默
                message = str(exc)
                self.context.post_to_main(lambda e=message: _fail(e))

        threading.Thread(target=_work, name="QtBacktestAi", daemon=True).start()

    def _refresh_chat(self, experiment_id: str) -> None:
        try:
            session = load_session(self.context.root_dir, experiment_id)
        except Exception:  # noqa: BLE001
            session = {"turns": []}
        self.chat_output.setPlainText(format_transcript(session))

    # ---------- 代码级审查 ----------

    @wrap_slot
    def review_code(self) -> None:
        """把这份回测实际跑的那条策略腿的源码交给大模型做代码级审查。

        材料里带引擎源码（含行号）、它直接引用的辅助模块、这条腿的参数和回测绩效；
        回答会同时存到 data/strategy_reviews/。
        """
        if self._busy:
            return
        row = self._check_ready()
        if row is None:
            return
        exp = str(row.get("experiment_id") or "")
        if not exp:
            warn(self, "这份归档没有编号", "归档索引缺少 experiment_id，没法定位策略源码。")
            return
        self._set_busy(True, "正在整理策略源码并送审…（引擎全文加辅助模块，比生成分析慢）")
        cfg = self.context.clone_cfg()

        def _finish(text: str, meta: dict[str, Any]) -> None:
            saved = ""
            try:
                path = save_review(
                    self.context.root_dir,
                    str(meta.get("experiment_id") or exp),
                    str(meta.get("engine") or ""),
                    text,
                    meta=meta,
                )
                saved = f" 已存 {path}"
            except OSError as exc:
                saved = f" 保存失败：{exc}"
            self._set_busy(False, "代码级审查完成。" + saved)
            self.output.setPlainText(text)
            self._current_exp = exp
            self._current_symbol = str(meta.get("symbol") or "")
            self._current_engine = str(meta.get("engine") or "")
            self._current_tf = str(meta.get("timeframe") or "")
            self.context.emit_log(
                f"策略代码级审查完成 {self._current_engine} {self._current_symbol} {exp}"
                f"（材料 {meta.get('chars')} 字）"
            )
            self._refresh_chat(exp)

        def _fail(message: str) -> None:
            self._set_busy(False, "代码级审查失败，原有内容没有改动")
            error(self, "代码级审查失败", message)

        def _work() -> None:
            try:
                material, meta = build_review_material(
                    self.context.root_dir,
                    exp,
                    max_chars=max_chars_from_cfg(cfg),
                )
                text = review_strategy_code(material, cfg=cfg)
                self.context.post_to_main(lambda t=text, m=meta: _finish(t, m))
            except Exception as exc:  # noqa: BLE001 - 失败要显示原因，不能静默
                message = str(exc)
                self.context.post_to_main(lambda e=message: _fail(e))

        threading.Thread(target=_work, name="QtStrategyCodeReview", daemon=True).start()

    # ---------- 追问 ----------

    @wrap_slot
    def ask(self) -> None:
        if self._busy or self._check_ready() is None:
            return
        question = self.ask_edit.text().strip()
        if not question:
            warn(self, "还没写问题", "例如：这套参数在震荡段为什么亏。")
            return
        digest = strip_comment(self.output.toPlainText())
        if not digest.strip():
            warn(self, "还没有分析", "先点「生成分析」，再追问。")
            return
        exp = self._current_exp
        if not exp:
            warn(self, "还没有选回测", "请先选一行并点「生成分析」。")
            return
        cfg = self.context.clone_cfg()
        symbol = self._current_symbol
        strategy = strategy_display_name(self._current_engine) if self._current_engine else "—"
        timeframe = self._current_tf
        self._set_busy(True, f"正在追问 {symbol or exp}…")

        def _done(_answer: str) -> None:
            self._set_busy(False, "追问完成。这是模型意见，不是下单指令。")
            self.ask_edit.clear()
            self._refresh_chat(exp)
            self.context.emit_log(f"回测 AI 追问完成 {symbol or exp}")

        def _err(message: str) -> None:
            self._set_busy(False, "追问失败，已有记录还在")
            error(self, "追问失败", message)

        def _work() -> None:
            try:
                answer, _session = ask_backtest(
                    root=self.context.root_dir,
                    digest=digest,
                    experiment_id=exp,
                    symbol=symbol,
                    strategy=strategy,
                    timeframe=timeframe,
                    question=question,
                    cfg=cfg,
                )
                self.context.post_to_main(lambda a=answer: _done(a))
            except Exception as exc:  # noqa: BLE001
                message = str(exc)
                self.context.post_to_main(lambda e=message: _err(e))

        threading.Thread(target=_work, name="QtBacktestAiAsk", daemon=True).start()

    # ---------- 保存 ----------

    @wrap_slot
    def save_analysis(self) -> None:
        text = self.output.toPlainText().strip()
        if not text:
            warn(self, "还没有分析", "先点「生成分析」。")
            return
        exp = self._current_exp or "unknown"
        folder = Path(self.context.root_dir) / "data" / "backtest_ai"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"{exp}.md"
            path.write_text(text + "\n", encoding="utf-8")
        except OSError as exc:
            error(self, "保存失败", str(exc))
            return
        self.status.setText(f"已保存到 {path}")
        self.context.emit_log(f"回测 AI 分析已保存 {path}")
