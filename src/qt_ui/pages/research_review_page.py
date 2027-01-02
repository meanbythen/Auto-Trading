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
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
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
        # 只有刚生成成功的复盘才能解读。失败或还没生成时，按钮保持不可用。
        self._review_ready = False
        self._review_symbol = ""
        self._review_day = ""
        self._review_tf = ""
        self._review_strategy = ""
        self._build_ui()
        self._setup_page_state()
        self._refresh_sources_hint()
        self._load_llm_fields()
        self._refresh_llm_key_status()

    def _setup_page_state(self) -> None:
        """记住复盘条件（品种、看哪段、周期、策略对照）；复盘日期默认仍跟今天走。"""
        from src.qt_ui.page_state import PageState

        self._page_state = PageState(self.context, "research_review")
        self._page_state.bind("date", self.date_edit, rolling_today=True)
        self._page_state.bind("symbol", self.symbol)
        self._page_state.bind("scope", self.scope)
        self._page_state.bind("tf", self.tf)
        self._page_state.bind("trail", self.trail)
        self._page_state.bind("engine", self.engine)
        self._page_state.restore()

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
        self.note.setPlaceholderText("当日仓位、基差、库存、品种资讯等补充（可选）")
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

        self.auto_push = QCheckBox("收盘后自动出复盘并推送到飞书")
        self.auto_push.setToolTip(
            "打开后，窗口开着就会在日盘收完后，给每条已启用的策略腿生成复盘，"
            "并把摘要发到交易配置里已经打开的飞书通知。不调用大模型，不改策略，也不下单。"
        )
        self.auto_push.toggled.connect(self._save_auto_push)
        card.body().addWidget(self.auto_push)
        self.auto_push_hint = QLabel("")
        self.auto_push_hint.setObjectName("CardNote")
        self.auto_push_hint.setWordWrap(True)
        card.body().addWidget(self.auto_push_hint)
        self._load_auto_push()

        # 大模型只在人点了之后才调用。服务商可以换，提示词仍是复盘自己的。
        llm_form = FormGrid()
        self.llm_provider = QComboBox()
        from src.llm.providers import PROVIDERS

        for item in PROVIDERS.values():
            self.llm_provider.addItem(item.label, item.provider_id)
        llm_form.add("大模型", self.llm_provider, "先选服务商。密钥按服务商分开保存")

        self.llm_model = QLineEdit()
        llm_form.add("模型名", self.llm_model, "留空则用这家的默认模型")

        self.llm_base_url = QLineEdit()
        llm_form.add("接口地址", self.llm_base_url, "留空则用官方地址。第三方中转必须填写")
        card.body().addWidget(llm_form)

        # 密钥框用圆点显示，保存后立刻清空，避免留在屏幕上。
        self.llm_key = QLineEdit()
        self.llm_key.setEchoMode(QLineEdit.Password)
        self.llm_key.setPlaceholderText("粘贴当前服务商的密钥，只存在这台电脑")
        key_row = QHBoxLayout()
        key_row.setSpacing(8)
        key_row.addWidget(self.llm_key, 1)
        self.save_key_btn = QPushButton("保存接入设置")
        self.save_key_btn.setObjectName("Ghost")
        self.save_key_btn.clicked.connect(self.save_llm_key)
        key_row.addWidget(self.save_key_btn)
        card.body().addLayout(key_row)

        self.llm_key_status = QLabel("")
        self.llm_key_status.setObjectName("CardNote")
        self.llm_key_status.setWordWrap(True)
        card.body().addWidget(self.llm_key_status)

        self.interpret_btn = QPushButton("让大模型解读")
        self.interpret_btn.setObjectName("Ghost")
        self.interpret_btn.setEnabled(False)
        self.interpret_btn.clicked.connect(self.interpret_review)
        card.body().addWidget(self.interpret_btn)

        ask_row = QHBoxLayout()
        ask_row.setSpacing(8)
        self.ask_edit = QLineEdit()
        self.ask_edit.setPlaceholderText("例如：今天为什么没开仓，或：这个拦截合理吗")
        self.ask_edit.returnPressed.connect(self.ask_followup)
        ask_row.addWidget(self.ask_edit, 1)
        self.ask_btn = QPushButton("追问 AI")
        self.ask_btn.setObjectName("Ghost")
        self.ask_btn.setEnabled(False)
        self.ask_btn.clicked.connect(self.ask_followup)
        ask_row.addWidget(self.ask_btn)
        card.body().addLayout(ask_row)
        self.chat_output = QPlainTextEdit()
        self.chat_output.setReadOnly(True)
        self.chat_output.setFixedHeight(140)
        self.chat_output.setPlaceholderText("追问只对着这一天、这一个合约。模型只解读，不改策略，也不下单。")
        card.body().addWidget(self.chat_output)
        llm_hint = QLabel(
            "先点「生成复盘」，报告出来后再点「让大模型解读」。"
            "模型只根据这份报告说话，不改策略，也不下单。"
            "解读会附在报告后面，并写明这是模型意见，不是下单指令。"
            "没填密钥或调用失败时，原来的复盘还在。"
            "策略优化页也可以手动请模型建议下一轮搜哪里。"
            "报告出来后还可以追问，例如「今天为什么没开仓」。追问记住这份合约、策略和周期。"
        )
        llm_hint.setObjectName("CardNote")
        llm_hint.setWordWrap(True)
        card.body().addWidget(llm_hint)
        # 密钥框建好之后再听下拉变化，避免刚创建时控件还不存在。
        self.llm_provider.currentIndexChanged.connect(lambda _index: self._on_llm_provider_changed())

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
        self._load_llm_fields()
        self._refresh_llm_key_status()
        self._load_auto_push()

    def _load_auto_push(self) -> None:
        """按配置回填开关。回填时不写文件。"""
        from src.review.auto_push import settings_from_cfg

        enabled = bool(settings_from_cfg(self.context.cfg)["enabled"])
        self.auto_push.blockSignals(True)
        self.auto_push.setChecked(enabled)
        self.auto_push.blockSignals(False)
        self._refresh_auto_push_hint()

    def _refresh_auto_push_hint(self) -> None:
        """告诉用户开关开了没有，以及飞书通道有没有打开。"""
        from src.ops.notify import NotifyConfig

        if not self.auto_push.isChecked():
            self.auto_push_hint.setText(
                "默认关闭。打开后，日盘收完大约 15 分钟，程序会给已启用的策略腿出复盘并推送摘要。"
                "窗口要开着。有夜盘的品种也在日盘收完后复盘，因为这一天的夜盘前一晚已经走完。"
            )
            return
        channel = NotifyConfig.from_cfg(self.context.cfg)
        if channel.enabled:
            self.auto_push_hint.setText(
                "已打开。日盘收完后会自动出复盘，摘要发到已打开的通知通道。完整报告仍在 data/reviews。"
                "不会自动调用大模型。"
            )
            return
        self.auto_push_hint.setText(
            "开关已打开，但交易配置里的通知通道还关着。请先打开飞书通知并保存，否则复盘能生成，手机收不到。"
        )

    @wrap_slot
    def _save_auto_push(self, checked: bool) -> None:
        """勾选后立刻写入配置。不改交易规则。"""
        cfg = self.context.clone_cfg()
        box = cfg.get("review")
        if not isinstance(box, dict):
            box = {}
        box["auto_push"] = bool(checked)
        box.setdefault("auto_push_grace_minutes", 15)
        cfg["review"] = box
        try:
            self.context.save(cfg)
        except Exception as exc:  # noqa: BLE001
            error(self, "开关没保存", f"自动复盘开关没写进配置：\n{exc}")
            self._load_auto_push()
            return
        self._refresh_auto_push_hint()
        if checked:
            self.context.emit_log("已打开收盘后自动复盘并推送")
        else:
            self.context.emit_log("已关闭收盘后自动复盘并推送")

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
        # 周期在主线程先读好。后台线程不要去碰界面上的下拉框。
        signal_tf = read_period(self.tf)
        strategy_label = self.engine.currentText().strip()

        self._review_ready = False
        self.interpret_btn.setEnabled(False)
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
                self.context.post_to_main(
                    lambda t=text, tf=signal_tf, label=strategy_label: self._finish_review(
                        t, symbol, raw_day, tf, label
                    )
                )
            except Exception as exc:  # noqa: BLE001 - 后台异常统一回主线程提示
                message = str(exc)
                self.context.post_to_main(lambda m=message: self._fail_review(m))

        threading.Thread(target=_work, name="QtReview", daemon=True).start()

    def _finish_review(
        self,
        text: str,
        symbol: str,
        raw_day: str,
        timeframe: str = "",
        strategy: str = "",
    ) -> None:
        self.output.setPlainText(text)
        self._review_ready = True
        self._review_symbol = symbol
        self._review_day = raw_day
        self._review_tf = timeframe
        self._review_strategy = strategy
        self._set_running(False)
        self._show_followup_session()
        self.status.setText(f"复盘完成：{symbol} {raw_day}。要看模型意见，再点「让大模型解读」。也可以直接追问。")
        self.context.emit_log(f"复盘完成 {symbol} {raw_day}")

    def _fail_review(self, message: str) -> None:
        self._review_ready = False
        self._set_running(False)
        self.output.setPlainText(f"复盘失败：\n{message}")
        self.status.setText("复盘失败")
        self.context.emit_log(f"复盘失败: {message}")
        error(self, "复盘失败", message)

    def _selected_provider_id(self) -> str:
        """下拉框当前选中的服务商编号。"""
        value = self.llm_provider.currentData()
        return str(value or "deepseek")

    def _load_llm_fields(self) -> None:
        """把已保存的服务商、模型、地址填回界面。密钥不回填。"""
        from src.llm.providers import DEFAULT_PROVIDER
        from src.llm.settings import settings_from_cfg

        try:
            settings = settings_from_cfg(self.context.cfg)
            provider_id = settings.provider.provider_id
            model = str((self.context.cfg.get("llm") or {}).get("model") or "")
            base_url = str((self.context.cfg.get("llm") or {}).get("base_url") or "")
        except Exception:  # noqa: BLE001 - 配置坏了时仍让页面打开，按 DeepSeek 显示
            provider_id = DEFAULT_PROVIDER
            model = ""
            base_url = ""
        index = self.llm_provider.findData(provider_id)
        self.llm_provider.blockSignals(True)
        self.llm_provider.setCurrentIndex(index if index >= 0 else 0)
        self.llm_provider.blockSignals(False)
        self.llm_model.setText(model)
        self.llm_base_url.setText(base_url)
        self._refresh_llm_placeholders()

    def _refresh_llm_placeholders(self) -> None:
        """按当前服务商提示默认模型和地址。"""
        from src.llm.providers import get_provider

        try:
            provider = get_provider(self._selected_provider_id())
        except ValueError:
            return
        self.llm_model.setPlaceholderText(provider.default_model or "填写模型名")
        if provider.base_url_required:
            self.llm_base_url.setPlaceholderText("必须填写，例如 https://你的地址/v1")
        else:
            self.llm_base_url.setPlaceholderText(provider.base_url)
        hint = provider.model_hint
        self.llm_key.setPlaceholderText(f"粘贴 {provider.label} 的密钥，只存在这台电脑")
        if hint:
            self.llm_model.setToolTip(hint)
        else:
            self.llm_model.setToolTip("")

    def _on_llm_provider_changed(self) -> None:
        """换服务商时清掉还没保存的密钥，并刷新「这家有没有密钥」。"""
        self.llm_key.clear()
        self._refresh_llm_placeholders()
        self._refresh_llm_key_status()

    def _llm_cfg_from_form(self) -> dict[str, Any]:
        """用界面上的选择组成 llm 配置。密钥不放进去。"""
        old = self.context.cfg.get("llm") if isinstance(self.context.cfg.get("llm"), dict) else {}
        skills = old.get("enabled_skills") if isinstance(old, dict) else None
        if not isinstance(skills, list) or not skills:
            skills = ["review"]
        return {
            "provider": self._selected_provider_id(),
            "model": self.llm_model.text().strip(),
            "base_url": self.llm_base_url.text().strip(),
            "enabled_skills": list(skills),
        }

    def _refresh_llm_key_status(self) -> None:
        """只显示当前服务商的密钥有没有，不把密钥填回输入框。"""
        from src.llm.providers import get_provider
        from src.review.llm_comment import has_saved_key

        try:
            provider = get_provider(self._selected_provider_id())
            preview = dict(self.context.cfg)
            preview["llm"] = self._llm_cfg_from_form()
            saved = has_saved_key(preview)
            label = provider.label
        except Exception:  # noqa: BLE001 - 密钥库读失败时按「还没有」显示，不把异常内容摊到界面
            logger.debug("检查大模型密钥失败", exc_info=True)
            saved = False
            label = "当前服务商"
        if saved:
            self.llm_key_status.setText(f"本机已有 {label} 的密钥。要更换时，重新粘贴后再点「保存接入设置」。")
        else:
            self.llm_key_status.setText(
                f"还没有 {label} 的密钥。粘贴后点「保存接入设置」。密钥不写进配置文件，也不进 git。"
            )

    @wrap_slot
    def save_llm_key(self) -> None:
        """保存服务商、模型和地址。输入框里有密钥时，一并写入本机加密库。"""
        from src.llm.errors import LlmError
        from src.llm.settings import settings_from_cfg
        from src.review.llm_comment import save_api_key

        preview = dict(self.context.cfg)
        preview["llm"] = self._llm_cfg_from_form()
        try:
            settings_from_cfg(preview)
        except LlmError as exc:
            warn(self, "接入设置不对", str(exc))
            return

        typed = self.llm_key.text().strip()
        if typed:
            try:
                save_api_key(typed, preview)
            except LlmError as exc:
                warn(self, "密钥没保存", str(exc))
                return
            except Exception as exc:  # noqa: BLE001 - 加密库不可用时明确告诉用户，不改存明文
                error(self, "密钥没保存", f"本机密钥库写不进去：\n{exc}")
                return
            self.llm_key.clear()

        cfg = self.context.clone_cfg()
        cfg["llm"] = preview["llm"]
        try:
            self.context.save(cfg)
        except Exception as exc:  # noqa: BLE001 - 配置没写上要告诉用户，密钥若已保存仍保留
            error(self, "接入设置没保存", f"服务商选择没写进配置：\n{exc}")
            return
        self._refresh_llm_key_status()
        self.context.emit_log(f"大模型接入设置已保存：{settings_from_cfg(cfg).provider.label}")
        info(self, "接入设置已保存", "以后点「让大模型解读」会用这家服务商。密钥不会显示在屏幕上。")

    @wrap_slot
    def interpret_review(self) -> None:
        """复盘生成之后，由人点一下才调用模型。失败时右边仍显示原来的复盘。"""
        from src.review.llm_comment import current_provider_label, has_saved_key, strip_comment

        if self._running:
            return
        if not self._review_ready:
            warn(self, "还没有复盘", "请先点「生成复盘」，等报告出来后再点「让大模型解读」。")
            return
        saved_llm = self.context.cfg.get("llm") if isinstance(self.context.cfg.get("llm"), dict) else {}
        form_llm = self._llm_cfg_from_form()
        if (
            str(saved_llm.get("provider") or "deepseek") != form_llm["provider"]
            or str(saved_llm.get("model") or "") != form_llm["model"]
            or str(saved_llm.get("base_url") or "") != form_llm["base_url"]
        ):
            warn(self, "还没保存接入设置", "服务商、模型或地址改过了。请先点「保存接入设置」，再解读。")
            return
        if not has_saved_key(self.context.cfg):
            label = current_provider_label(self.context.cfg)
            warn(self, "还没有密钥", f"请先粘贴 {label} 的密钥并点「保存接入设置」。原来的复盘还在。")
            return

        # 失败时把点击前屏幕上的全文放回去，包括上一次已经附上的解读。
        shown = self.output.toPlainText()
        original = strip_comment(shown)
        symbol = self._review_symbol
        raw_day = self._review_day
        timeframe = self._review_tf
        self._set_running(True)
        self.status.setText("正在请大模型解读…原来的复盘还在，请稍等。")
        self.context.emit_log(f"开始解读复盘 {symbol} {raw_day}")

        cfg = self.context.clone_cfg()

        def _work() -> None:
            try:
                from src.review.llm_comment import interpret_review

                text = interpret_review(original, cfg=cfg)
                self.context.post_to_main(
                    lambda t=text: self._finish_interpret(t, symbol, raw_day, timeframe)
                )
            except Exception as exc:  # noqa: BLE001 - 解读失败不能盖掉原来的复盘
                message = str(exc)
                self.context.post_to_main(lambda m=message, body=shown: self._fail_interpret(m, body))

        threading.Thread(target=_work, name="QtReviewLlm", daemon=True).start()

    def _finish_interpret(self, text: str, symbol: str, raw_day: str, timeframe: str) -> None:
        """解读成功：右边换成带意见的全文，并写回同一份归档。"""
        self._set_running(False)
        self.interpret_btn.setEnabled(True)
        self.output.setPlainText(text)
        saved = self._save_interpreted_review(text, symbol, raw_day, timeframe)
        if saved:
            self.status.setText(f"解读完成：{symbol} {raw_day}。这是模型意见，不是下单指令。")
        else:
            self.status.setText("解读完成，但没能写回归档文件。右边的文字还在。")
        self.context.emit_log(f"复盘解读完成 {symbol} {raw_day}")
        self._show_followup_session()

    def _show_followup_session(self) -> None:
        """把已经记下的追问显示出来。还没有追问时给出示例。"""
        from src.review.followup import format_transcript, load_session, session_id_for

        if not self._review_symbol or not self._review_day:
            self.chat_output.clear()
            return
        session_key = session_id_for(self._review_day, self._review_symbol, self._review_tf)
        session = load_session(self.context.root_dir, session_key)
        self.chat_output.setPlainText(format_transcript(session))

    @wrap_slot
    def ask_followup(self) -> None:
        """对着当前这份复盘再问一句。失败时报告和已有追问都保留。"""
        from src.review.followup import ask_followup
        from src.review.llm_comment import current_provider_label, has_saved_key

        if self._running:
            return
        if not self._review_ready:
            warn(self, "还没有复盘", "请先点「生成复盘」，再追问这一天的这份报告。")
            return
        question = self.ask_edit.text().strip()
        if not question:
            warn(self, "还没写问题", "例如：今天为什么没开仓，或：这个拦截合理吗。")
            return
        if not has_saved_key(self.context.cfg):
            label = current_provider_label(self.context.cfg)
            warn(self, "还没有密钥", f"请先粘贴 {label} 的密钥并点「保存接入设置」。原来的复盘还在。")
            return

        report = self.output.toPlainText()
        symbol = self._review_symbol
        raw_day = self._review_day
        timeframe = self._review_tf
        strategy = self._review_strategy
        cfg = self.context.clone_cfg()
        self._set_running(True)
        self.status.setText(f"正在追问 {symbol} {raw_day}…原来的复盘还在。")
        self.context.emit_log(f"开始追问复盘 {symbol} {raw_day}")

        def _work() -> None:
            try:
                answer, _session = ask_followup(
                    root=self.context.root_dir,
                    report=report,
                    symbol=symbol,
                    trade_date=raw_day,
                    strategy=strategy,
                    timeframe=timeframe,
                    question=question,
                    cfg=cfg,
                )
                self.context.post_to_main(lambda a=answer: self._finish_followup(a, symbol, raw_day))
            except Exception as exc:  # noqa: BLE001 - 追问失败不能改掉报告
                message = str(exc)
                self.context.post_to_main(lambda m=message: self._fail_followup(m))

        threading.Thread(target=_work, name="QtReviewFollowup", daemon=True).start()

    def _finish_followup(self, answer: str, symbol: str, raw_day: str) -> None:
        """追问成功：清空输入，刷新会话。右边的复盘报告不动。"""
        self._set_running(False)
        self.ask_edit.clear()
        self._show_followup_session()
        self.status.setText(f"追问完成：{symbol} {raw_day}。这是模型意见，不是下单指令。")
        self.context.emit_log(f"复盘追问完成 {symbol} {raw_day}")

    def _fail_followup(self, message: str) -> None:
        """追问失败：已有对话和右边的报告都留着。"""
        self._set_running(False)
        self._show_followup_session()
        self.status.setText("追问失败，原来的复盘还在")
        self.context.emit_log(f"复盘追问失败: {message}")
        error(self, "追问失败", message)

    def _fail_interpret(self, message: str, original: str) -> None:
        """解读失败：把原来的复盘放回去，不让失败信息盖掉报告。"""
        self._set_running(False)
        self.interpret_btn.setEnabled(bool(self._review_ready))
        self.output.setPlainText(original)
        self.status.setText("解读失败，原来的复盘还在")
        self.context.emit_log(f"复盘解读失败: {message}")
        error(self, "解读失败", message)

    def _save_interpreted_review(self, text: str, symbol: str, raw_day: str, timeframe: str) -> bool:
        """把带解读的全文写回刚才那份复盘文件。写失败只返回 False，不抛到界面外。"""
        from datetime import date as date_cls

        from src.review.archive import review_stem, reviews_dir

        try:
            trade_date = date_cls.fromisoformat(raw_day)
            folder = reviews_dir(self.context.root_dir)
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"{review_stem(trade_date, symbol, timeframe)}.txt"
            path.write_text(text, encoding="utf-8")
            return True
        except Exception:  # noqa: BLE001 - 归档失败不影响屏幕上已经看到的解读
            logger.debug("复盘解读写回归档失败", exc_info=True)
            return False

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
        # 查询右侧的空白区放整页级操作；单条报告的操作走表格右键菜单。
        folder_btn = QPushButton("打开归档文件夹")
        close_btn = QPushButton("关闭")
        filters.addWidget(QLabel("品种"))
        filters.addWidget(sym_box)
        filters.addWidget(QLabel("周期"))
        filters.addWidget(tf_box)
        filters.addWidget(query_btn)
        filters.addSpacing(20)
        filters.addWidget(folder_btn)
        filters.addWidget(close_btn)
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
        viewer.setPlaceholderText("双击一行看全文，或右键选「看报告」")
        lay.addWidget(viewer, 2)

        chat_output = QPlainTextEdit()
        chat_output.setReadOnly(True)
        chat_output.setMaximumHeight(110)
        chat_output.setPlaceholderText("追问记录会显示在这里")
        lay.addWidget(chat_output)

        ask_row = QHBoxLayout()
        ask_edit = QLineEdit()
        ask_edit.setPlaceholderText("对着选中的这份报告追问，例如：今天为什么没开仓")
        ask_btn = QPushButton("追问")
        ask_row.addWidget(ask_edit, 1)
        ask_row.addWidget(ask_btn)
        lay.addLayout(ask_row)

        hint = QLabel("右键表格任意一行：看报告、让大模型解读。双击一行也能直接看全文。")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        rows_cache: list[dict[str, Any]] = []
        busy = {"on": False}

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
                viewer.setPlainText(
                    f"共 {len(found)} 篇。双击一行看全文，或右键选「看报告」。"
                )

        def _show_selected() -> None:
            row_index = table.currentRow()
            if row_index < 0 or row_index >= len(rows_cache):
                warn(dlg, "还没选报告", "请先在表里点一行。")
                return
            path = rows_cache[row_index].get("path")
            text = load_review_text(path) if path else ""
            viewer.setPlainText(text or "这篇报告文件已经不在了。")

        # ---- 让大模型解读 + 追问：完全复用复盘页那一套接口 ----
        def _selected() -> dict[str, Any] | None:
            row_index = table.currentRow()
            if row_index < 0 or row_index >= len(rows_cache):
                warn(dlg, "还没选报告", "请先在表里点一行。")
                return None
            return rows_cache[row_index]

        def _day_text(row: dict[str, Any]) -> str:
            day = row.get("date")
            return day.isoformat() if isinstance(day, date) else str(day or "")

        def _session_key(row: dict[str, Any]) -> str:
            from src.review.followup import session_id_for

            return session_id_for(
                _day_text(row), str(row.get("symbol") or ""), str(row.get("timeframe") or "")
            )

        def _refresh_chat(row: dict[str, Any] | None) -> None:
            from src.review.followup import format_transcript, load_session

            if row is None:
                chat_output.clear()
                return
            chat_output.setPlainText(format_transcript(load_session(root, _session_key(row))))

        def _set_busy(flag: bool, text: str = "") -> None:
            busy["on"] = flag
            ask_btn.setEnabled(not flag)
            if text:
                hint.setText(text)

        def _check_key(target: QWidget) -> bool:
            from src.review.llm_comment import current_provider_label, has_saved_key

            if has_saved_key(self.context.cfg):
                return True
            label = current_provider_label(self.context.cfg)
            warn(target, "还没有密钥", f"请先在左边粘贴 {label} 的密钥并点「保存接入设置」。")
            return False

        def _interpret() -> None:
            from src.review.llm_comment import interpret_review, strip_comment

            if busy["on"]:
                return
            row = _selected()
            if row is None or not _check_key(dlg):
                return
            path = row.get("path")
            text = load_review_text(path) if path else ""
            if not text.strip():
                warn(dlg, "这是空报告", "这篇报告没有内容，没法解读。")
                return
            original = strip_comment(text)
            viewer.setPlainText(original)
            _set_busy(True, "正在请大模型解读…原文还在，请稍等。")
            cfg = self.context.clone_cfg()

            def _finish(result: str) -> None:
                _set_busy(False, "解读完成。这是模型意见，不是下单指令。")
                viewer.setPlainText(result)
                if path:
                    try:
                        from pathlib import Path

                        Path(str(path)).write_text(result, encoding="utf-8")
                    except OSError:  # 写回归档失败不影响屏幕上已看到的解读
                        logger.debug("复盘报告解读写回归档失败", exc_info=True)
                self.context.emit_log(f"复盘报告解读完成 {row.get('symbol')} {_day_text(row)}")
                _refresh_chat(row)

            def _fail(message: str) -> None:
                _set_busy(False, "解读失败，原文还在")
                viewer.setPlainText(original)
                error(dlg, "解读失败", message)

            def _work() -> None:
                try:
                    result = interpret_review(original, cfg=cfg)
                    self.context.post_to_main(lambda t=result: _finish(t))
                except Exception as exc:  # noqa: BLE001 - 失败不能盖掉原文
                    message = str(exc)
                    self.context.post_to_main(lambda m=message: _fail(m))

            threading.Thread(target=_work, name="QtReviewArchiveLlm", daemon=True).start()

        def _ask() -> None:
            from src.review.followup import ask_followup

            if busy["on"]:
                return
            row = _selected()
            if row is None or not _check_key(dlg):
                return
            question = ask_edit.text().strip()
            if not question:
                warn(dlg, "还没写问题", "例如：今天为什么没开仓，或：这个拦截合理吗。")
                return
            report = viewer.toPlainText().strip()
            if not report:
                warn(dlg, "还没有报告", "先双击一行看报告或右键选「让大模型解读」，再追问。")
                return
            symbol = str(row.get("symbol") or "")
            raw_day = _day_text(row)
            timeframe = str(row.get("timeframe") or "")
            strategy = (
                strategy_display_name(str(row.get("engine"))) if row.get("engine") else "只看盘面"
            )
            cfg = self.context.clone_cfg()
            _set_busy(True, f"正在追问 {symbol} {raw_day}…")

            def _done(_answer: str) -> None:
                _set_busy(False, f"追问完成：{symbol} {raw_day}。这是模型意见，不是下单指令。")
                ask_edit.clear()
                _refresh_chat(row)
                self.context.emit_log(f"复盘报告追问完成 {symbol} {raw_day}")

            def _err(message: str) -> None:
                _set_busy(False, "追问失败，追问记录还在")
                _refresh_chat(row)
                error(dlg, "追问失败", message)

            def _work() -> None:
                try:
                    answer, _session = ask_followup(
                        root=root,
                        report=report,
                        symbol=symbol,
                        trade_date=raw_day,
                        strategy=strategy,
                        timeframe=timeframe,
                        question=question,
                        cfg=cfg,
                    )
                    self.context.post_to_main(lambda a=answer: _done(a))
                except Exception as exc:  # noqa: BLE001 - 失败不能改掉报告
                    message = str(exc)
                    self.context.post_to_main(lambda m=message: _err(m))

            threading.Thread(target=_work, name="QtReviewArchiveFollowup", daemon=True).start()

        def _row_menu(pos) -> None:
            """右键单行：看这篇报告，或让大模型解读这一篇。"""
            row_index = table.indexAt(pos).row()
            if row_index < 0 or row_index >= len(rows_cache):
                return
            table.selectRow(row_index)
            menu = QMenu(table)
            act_show = menu.addAction("看报告")
            act_interpret = menu.addAction("让大模型解读")
            chosen = menu.exec(table.viewport().mapToGlobal(pos))
            if chosen is act_show:
                _show_selected()
            elif chosen is act_interpret:
                _interpret()

        table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        table.customContextMenuRequested.connect(_row_menu)
        query_btn.clicked.connect(_fill)
        ask_btn.clicked.connect(_ask)
        ask_edit.returnPressed.connect(_ask)
        table.itemDoubleClicked.connect(lambda *_args: _show_selected())
        table.itemSelectionChanged.connect(
            lambda: _refresh_chat(
                rows_cache[table.currentRow()]
                if 0 <= table.currentRow() < len(rows_cache)
                else None
            )
        )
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
        self.save_key_btn.setEnabled(not running)
        # 生成或解读进行中不能再点。空闲时，只有已经生成成功的复盘才能解读。
        self.interpret_btn.setEnabled((not running) and self._review_ready)
        self.ask_btn.setEnabled((not running) and self._review_ready)
        self.ask_edit.setEnabled(not running)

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
