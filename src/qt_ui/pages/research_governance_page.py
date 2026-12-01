"""研究治理页：假设登记、追踪链查询、治理视图与再认证体检。

只调用治理、再认证模块，不在界面里拼文件路径，也不触发回测或交易动作。
所有治理调用都 try/except 兜底，出错只在对应输出框或状态标签里提示。
"""

from __future__ import annotations

import json
from typing import Any

from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.pages.research_page import _symbols_from_cfg
from src.qt_ui.theme import tokens as T
from src.qt_ui.widgets.card import Card, FormGrid
from src.qt_ui.widgets.dialogs import warn

MISSING = "—"


class GovernancePage(QWidget):
    """研究治理页：登记、查询与体检，不直接改交易配置。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._build_ui()
        self._refresh_symbols()
        self._refresh_hypotheses()
        self._refresh_governance()

    # ------------------------------ 构建 ------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        content = QWidget()
        inner = QVBoxLayout(content)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.setSpacing(10)

        inner.addWidget(self._build_hypothesis_card())
        inner.addWidget(self._build_trace_card())
        inner.addWidget(self._build_governance_card())
        inner.addWidget(self._build_certification_card())
        inner.addStretch(1)

        scroll.setWidget(content)
        root.addWidget(scroll, 1)

    def _build_hypothesis_card(self) -> Card:
        card = Card(
            "假设登记",
            "先登记假设，再用实验验证；只写治理记录，不改交易配置。",
        )
        form = FormGrid()

        self.hyp_title = QLineEdit()
        form.add("标题", self.hyp_title)

        self.hyp_statement = QLineEdit()
        self.hyp_statement.setPlaceholderText("这条假设想说什么")
        form.add("陈述", self.hyp_statement)

        self.hyp_symbol = QComboBox()
        self.hyp_symbol.setMinimumWidth(160)
        form.add("品种", self.hyp_symbol)

        self.hyp_period = QLineEdit()
        self.hyp_period.setPlaceholderText("如 15 / D")
        form.add("周期", self.hyp_period)

        self.hyp_params = QLineEdit()
        self.hyp_params.setPlaceholderText('JSON，如 {"fast":[5,20]}（可空）')
        form.add("参数范围", self.hyp_params)

        self.hyp_accept = QLineEdit()
        form.add("验收标准", self.hyp_accept)

        card.body().addWidget(form)

        row = QHBoxLayout()
        register = QPushButton("登记假设")
        register.setObjectName("Primary")
        register.clicked.connect(self._register_hypothesis)
        row.addWidget(register)
        refresh = QPushButton("刷新列表")
        refresh.setObjectName("Ghost")
        refresh.clicked.connect(self._refresh_hypotheses)
        row.addWidget(refresh)
        row.addStretch(1)
        card.body().addLayout(row)

        self.hyp_status = QLabel("")
        self.hyp_status.setObjectName("CardNote")
        self.hyp_status.setWordWrap(True)
        card.body().addWidget(self.hyp_status)

        self.hyp_output = QPlainTextEdit()
        self.hyp_output.setReadOnly(True)
        self.hyp_output.setMinimumHeight(120)
        self.hyp_output.setPlaceholderText("登记后的假设会显示在这里")
        card.body().addWidget(self.hyp_output)
        return card

    def _build_trace_card(self) -> Card:
        card = Card("追踪链查询", "按策略与品种查假设、实验、评审单、上线与变更记录。")
        form = FormGrid()

        self.trace_strategy = QLineEdit()
        self.trace_strategy.setPlaceholderText("策略引擎代码")
        engine = str((self.context.cfg.get("strategy") or {}).get("engine") or "")
        self.trace_strategy.setText(engine)
        form.add("策略", self.trace_strategy)

        self.trace_symbol = QComboBox()
        self.trace_symbol.setMinimumWidth(160)
        form.add("品种", self.trace_symbol)

        card.body().addWidget(form)

        row = QHBoxLayout()
        query = QPushButton("查询追踪链")
        query.setObjectName("Primary")
        query.clicked.connect(self._query_trace)
        row.addWidget(query)
        self.frozen_label = QLabel("未查询")
        self.frozen_label.setObjectName("CardNote")
        self.frozen_label.setWordWrap(True)
        row.addWidget(self.frozen_label, 1)
        card.body().addLayout(row)

        self.trace_output = QPlainTextEdit()
        self.trace_output.setReadOnly(True)
        self.trace_output.setMinimumHeight(160)
        self.trace_output.setPlaceholderText("查询结果会显示在这里")
        card.body().addWidget(self.trace_output)
        return card

    def _build_governance_card(self) -> Card:
        card = Card("治理视图", "最近决策、最近变更与失败实验的汇总。")
        row = QHBoxLayout()
        refresh = QPushButton("刷新")
        refresh.setObjectName("Ghost")
        refresh.clicked.connect(self._refresh_governance)
        row.addWidget(refresh)
        row.addStretch(1)
        card.body().addLayout(row)

        self.governance_output = QPlainTextEdit()
        self.governance_output.setReadOnly(True)
        self.governance_output.setMinimumHeight(180)
        self.governance_output.setPlaceholderText("点「刷新」后显示治理记录")
        card.body().addWidget(self.governance_output)
        return card

    def _build_certification_card(self) -> Card:
        card = Card(
            "再认证体检",
            "把策略、风控与关注合约参数收成指纹并和上次快照比对；只写快照文件，不改配置。",
        )
        row = QHBoxLayout()
        run = QPushButton("运行再认证")
        run.setObjectName("Primary")
        run.clicked.connect(self._run_certification)
        row.addWidget(run)
        self.cert_status = QLabel("")
        self.cert_status.setObjectName("CardNote")
        self.cert_status.setWordWrap(True)
        row.addWidget(self.cert_status, 1)
        card.body().addLayout(row)

        self.cert_output = QPlainTextEdit()
        self.cert_output.setReadOnly(True)
        self.cert_output.setMinimumHeight(120)
        self.cert_output.setPlaceholderText("体检结果会显示在这里")
        card.body().addWidget(self.cert_output)
        return card

    # ------------------------------ 刷新 ------------------------------

    def on_show(self) -> None:
        self._refresh_symbols()
        self._refresh_hypotheses()
        self._refresh_governance()

    def _refresh_symbols(self) -> None:
        symbols = [item for item in _symbols_from_cfg(self.context.cfg) if item]
        for combo in (self.hyp_symbol, self.trace_symbol):
            current = combo.currentText()
            combo.clear()
            combo.addItems(symbols)
            if current and combo.findText(current) >= 0:
                combo.setCurrentText(current)
            elif symbols:
                combo.setCurrentIndex(0)
        if not self.trace_strategy.text().strip():
            engine = str((self.context.cfg.get("strategy") or {}).get("engine") or "")
            self.trace_strategy.setText(engine)

    def _refresh_hypotheses(self) -> None:
        try:
            from src.research import governance as gov

            rows = gov.list_hypotheses(self.context.root_dir)
        except Exception as exc:  # noqa: BLE001 - 治理是辅助，不能拖垮页面
            self.hyp_output.setPlainText(f"读取失败：{exc}")
            return
        if not rows:
            self.hyp_output.setPlainText("暂无登记的假设。")
            return
        lines: list[str] = []
        for row in rows:
            lines.append(
                f"{row.get('id') or MISSING}  [{row.get('status') or MISSING}]  "
                f"{row.get('title') or MISSING}  "
                f"{row.get('symbol') or MISSING}/{row.get('period') or MISSING}"
            )
        self.hyp_output.setPlainText("\n".join(lines))

    def _refresh_governance(self) -> None:
        try:
            from src.research import governance as gov
        except Exception as exc:  # noqa: BLE001
            self.governance_output.setPlainText(f"读取失败：{exc}")
            return

        root = self.context.root_dir
        blocks: list[str] = []

        blocks.append("最近决策")
        try:
            decisions = gov.list_decisions(root, limit=10)
        except Exception as exc:  # noqa: BLE001
            blocks.append(f"  读取失败：{exc}")
        else:
            if not decisions:
                blocks.append("  暂无")
            for row in decisions:
                blocks.append(
                    f"  {row.get('id') or MISSING}  {str(row.get('ts') or '')[:19]}  "
                    f"{row.get('strategy') or MISSING}/{row.get('symbol') or MISSING}  "
                    f"{row.get('decision') or MISSING}"
                )

        blocks.append("")
        blocks.append("最近变更")
        try:
            changes = gov.list_changes(root, limit=10)
        except Exception as exc:  # noqa: BLE001
            blocks.append(f"  读取失败：{exc}")
        else:
            if not changes:
                blocks.append("  暂无")
            for row in changes:
                moment = str(row.get("effective_at") or row.get("ts") or "")[:19]
                blocks.append(
                    f"  {row.get('id') or MISSING}  {moment}  "
                    f"{row.get('strategy') or MISSING}/{row.get('symbol') or MISSING}  "
                    f"{row.get('what') or MISSING}"
                )

        blocks.append("")
        blocks.append("失败实验")
        try:
            failed = gov.list_failed_experiments(root)
        except Exception as exc:  # noqa: BLE001
            blocks.append(f"  读取失败：{exc}")
        else:
            if not failed:
                blocks.append("  暂无")
            for row in failed:
                reason = str(row.get("failure_reason") or "")
                if not reason:
                    reason = f"失败 {row.get('failed_count') or 0} 次"
                blocks.append(
                    f"  {row.get('experiment_id') or MISSING}  "
                    f"{str(row.get('created_at') or '')[:19]}  "
                    f"{row.get('strategy') or MISSING}/{row.get('symbol') or MISSING}  {reason}"
                )

        self.governance_output.setPlainText("\n".join(blocks))

    # ------------------------------ 动作 ------------------------------

    def _register_hypothesis(self) -> None:
        title = self.hyp_title.text().strip()
        if not title:
            warn(self, "标题不能为空", "请先填写假设标题。")
            self.hyp_status.setText("标题不能为空")
            return

        raw = self.hyp_params.text().strip()
        param_ranges: Any = None
        if raw:
            try:
                param_ranges = json.loads(raw)
            except ValueError:
                warn(
                    self,
                    "参数范围格式不对",
                    '参数范围要写成 JSON，例如 {"fast":[5,20]}；也可以留空。',
                )
                self.hyp_status.setText("参数范围 JSON 解析失败")
                return

        try:
            from src.research import governance as gov

            hyp = gov.register_hypothesis(
                self.context.root_dir,
                title=title,
                statement=self.hyp_statement.text().strip(),
                symbol=self.hyp_symbol.currentText().strip(),
                period=self.hyp_period.text().strip(),
                param_ranges=param_ranges,
                acceptance=self.hyp_accept.text().strip(),
            )
        except Exception as exc:  # noqa: BLE001
            self.hyp_status.setText(f"登记失败：{exc}")
            self.hyp_output.setPlainText(f"登记失败：{exc}")
            return

        self.hyp_title.clear()
        self.hyp_statement.clear()
        self.hyp_period.clear()
        self.hyp_params.clear()
        self.hyp_accept.clear()
        self._refresh_hypotheses()
        self.hyp_status.setText(f"已登记 {hyp.get('id') or ''}")
        self.context.emit_log(f"研究治理：已登记假设 {hyp.get('id') or ''} {title}")

    def _query_trace(self) -> None:
        strategy = self.trace_strategy.text().strip()
        if not strategy:
            self.trace_output.setPlainText("请先填策略名。")
            self._set_frozen("缺策略", danger=True)
            return

        symbol = self.trace_symbol.currentText().strip()
        try:
            from src.research import governance as gov

            trace = gov.trace_strategy(self.context.root_dir, strategy, symbol)
            lines = gov.format_trace_lines(trace)
            self.trace_output.setPlainText("\n".join(lines))
        except Exception as exc:  # noqa: BLE001
            self.trace_output.setPlainText(f"查询失败：{exc}")
            self._set_frozen(f"查询失败：{exc}", danger=True)
            return

        try:
            frozen, reason = gov.is_frozen(self.context.root_dir, strategy, symbol)
        except Exception as exc:  # noqa: BLE001
            self._set_frozen(f"冻结查询失败：{exc}", danger=True)
            return

        if frozen:
            self._set_frozen(f"变更冻结中：{reason}", danger=True)
        else:
            self._set_frozen(f"未冻结：{reason}", danger=False)
        self.context.emit_log(
            f"研究治理：追踪链 {strategy}/{symbol} 冻结={'是' if frozen else '否'}"
        )

    def _set_frozen(self, text: str, *, danger: bool) -> None:
        self.frozen_label.setText(text)
        self.frozen_label.setStyleSheet(f"color: {T.DANGER};" if danger else "")

    def _run_certification(self) -> None:
        try:
            from src.review.certification import (
                format_certification_lines,
                run_certification,
            )

            report = run_certification(self.context.cfg, root=self.context.root_dir, write=True)
            lines = format_certification_lines(report)
        except Exception as exc:  # noqa: BLE001
            self.cert_output.setPlainText(f"再认证失败：{exc}")
            self.cert_status.setText(f"再认证失败：{exc}")
            return

        self.cert_output.setPlainText("\n".join(lines))
        state = str(report.get("status") or "已体检")
        errors = int(report.get("errors") or 0)
        self.cert_status.setText(
            f"{state} · {errors} 项错误，先补参数" if errors else state
        )
        self.context.emit_log(
            f"研究治理：再认证 {state}，错误 {errors} 项，"
            f"指纹 {report.get('fingerprint') or MISSING}"
        )
