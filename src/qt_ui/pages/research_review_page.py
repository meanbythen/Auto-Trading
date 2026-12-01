"""复盘独立页：按交易日生成复盘报告，并可保存当天对照基线。

后台线程只通过 AppContext.post_to_main 回主线程更新界面。
"""

from __future__ import annotations

import threading
from datetime import date
from typing import Any

from loguru import logger
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.models.catalog import period_combo, read_period
from src.qt_ui.pages.research_page import _symbols_from_cfg
from src.qt_ui.widgets.card import Card, FormGrid
from src.qt_ui.widgets.dialogs import error, warn
from src.review.replay import ENGINE_BY_LABEL, engine_from_label

SCOPES = ("日盘", "夜盘", "前夜盘+日盘")
EMPTY_SYMBOL = "（还没有）"


class ReviewPage(QWidget):
    """复盘页：左侧条件、右侧报告。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._running = False
        self._build_ui()

    # ---------- 界面 ----------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        columns = QHBoxLayout()
        columns.setSpacing(10)
        columns.addWidget(self._build_form_card(), 2)
        columns.addWidget(self._build_result_card(), 3)
        root.addLayout(columns, 1)

    def _build_form_card(self) -> Card:
        card = Card(
            "复盘条件",
            "用当天真实行情检验策略有效性、稳定性与可信度，结果保存在 data/reviews。",
        )
        form = FormGrid()
        strategy = self.context.cfg.get("strategy") or {}

        self.date_edit = QLineEdit(date.today().isoformat())
        self.date_edit.setPlaceholderText("2026-10-14")
        form.add("复盘日期", self.date_edit)

        self.symbol = QComboBox()
        self.symbol.setMinimumWidth(160)
        symbols = list(dict.fromkeys(_symbols_from_cfg(self.context.cfg))) or [EMPTY_SYMBOL]
        self.symbol.addItems(symbols)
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
        self.note.setFixedHeight(80)
        self.note.setPlaceholderText("当日仓位、基差、库存、快讯等补充（可选）")
        form.add("基本面补充", self.note)

        card.body().addWidget(form)

        row = QHBoxLayout()
        self.run_btn = QPushButton("生成复盘")
        self.run_btn.setObjectName("Primary")
        self.run_btn.clicked.connect(self.generate)
        row.addWidget(self.run_btn)
        self.baseline_btn = QPushButton("保存当天基线")
        self.baseline_btn.setObjectName("Ghost")
        self.baseline_btn.clicked.connect(self.save_baseline)
        row.addWidget(self.baseline_btn)
        row.addStretch(1)
        card.body().addLayout(row)

        self.status = QLabel("选好日期和品种后点「生成复盘」。")
        self.status.setObjectName("CardNote")
        self.status.setWordWrap(True)
        card.body().addWidget(self.status)
        card.body().addStretch(1)
        return card

    def _build_result_card(self) -> Card:
        card = Card("复盘报告", "最近一次报告也会写入 data/reviews")
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setPlaceholderText(
            "报告依次包含：成绩单 → 盘面 → 技术 → 基本面 → 策略对照 → 信号质量(MAE/MFE/R) → "
            "真实记录 → 信号与实盘对照 → 缺陷与改进 → 近几日/回测基准 → 综合。"
        )
        card.body().addWidget(self.output, 1)
        return card

    # ---------- 页面生命周期 ----------
    def on_show(self) -> None:
        """按配置刷新关注品种，保留当前选择；不自动生成。"""
        symbols = list(dict.fromkeys(_symbols_from_cfg(self.context.cfg))) or [EMPTY_SYMBOL]
        current = self.symbol.currentText()
        self.symbol.blockSignals(True)
        self.symbol.clear()
        self.symbol.addItems(symbols)
        index = self.symbol.findText(current)
        if index >= 0:
            self.symbol.setCurrentIndex(index)
        self.symbol.blockSignals(False)

    # ---------- 生成复盘 ----------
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

    # ---------- 保存基线 ----------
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

    # ---------- 工具 ----------
    def _set_running(self, running: bool) -> None:
        self._running = running
        self.run_btn.setEnabled(not running)
        self.baseline_btn.setEnabled(not running)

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
        raw_day = self.date_edit.text().strip()
        try:
            trade_date = date.fromisoformat(raw_day)
        except ValueError:
            error(self, "日期不对", "请按 YYYY-MM-DD 填写，例如 2026-10-14。")
            return None

        symbol = self.symbol.currentText().strip()
        if not symbol or symbol == EMPTY_SYMBOL:
            warn(self, "还没有合约", "请先到交易配置页的关注品种里添加要复盘的合约。")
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
