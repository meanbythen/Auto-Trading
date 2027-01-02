"""研究治理页：假设登记、追踪链查询、治理视图与再认证体检。

只调用治理、再认证模块，不在界面里拼文件路径，也不触发回测或交易动作。
所有治理调用都 try/except 兜底，出错只在对应输出框或状态标签里提示。
"""

from __future__ import annotations

import json
import threading
from typing import Any

from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.pages.research_page import _symbols_from_cfg
from src.qt_ui.theme import tokens as T
from src.qt_ui.widgets.card import Card, FormGrid
from src.qt_ui.widgets.dialogs import wrap_slot

MISSING = "—"
PLACEHOLDER_SYMBOL = "（还没有）"


class GovernancePage(QWidget):
    """研究治理页：登记、查询与体检，不直接改交易配置。"""

    def __init__(
        self,
        context: AppContext,
        window: QWidget | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.context = context
        self.window = window
        self._cap_running = False
        self._build_ui()
        self._refresh_symbols()
        self._setup_page_state()
        self._refresh_hypotheses()
        self._refresh_governance()

    def _setup_page_state(self) -> None:
        """记住假设登记、留痕查询和容量估算里填过的条件。"""
        from src.qt_ui.page_state import PageState

        self._page_state = PageState(self.context, "research_governance")
        for key, widget in (
            ("hyp_title", self.hyp_title),
            ("hyp_statement", self.hyp_statement),
            ("hyp_symbol", self.hyp_symbol),
            ("hyp_period", self.hyp_period),
            ("hyp_params", self.hyp_params),
            ("hyp_accept", self.hyp_accept),
            ("trace_strategy", self.trace_strategy),
            ("trace_symbol", self.trace_symbol),
            ("cap_participation", self.cap_participation),
            ("cap_lookback", self.cap_lookback),
        ):
            self._page_state.bind(key, widget)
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
        inner = QVBoxLayout(content)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.setSpacing(10)

        intro = QLabel(
            "把研究过程留痕：假设先登记、再用实验验证，上线走评审单与变更冻结期。"
            "这里只做登记、体检和查询，不改交易配置、不启动回测、不下单；"
            "容量估算会读取启用合约的 K 线，只做估算。"
        )
        intro.setObjectName("CardNote")
        intro.setWordWrap(True)
        inner.addWidget(intro)

        inner.addWidget(self._build_hypothesis_card())
        inner.addWidget(self._build_trace_card())
        inner.addWidget(self._build_decisions_card())
        inner.addWidget(self._build_changes_card())
        inner.addWidget(self._build_failed_card())
        inner.addWidget(self._build_certification_card())
        inner.addWidget(self._build_capacity_card())
        inner.addStretch(1)

        scroll.setWidget(content)
        root.addWidget(scroll, 1)

    def _build_hypothesis_card(self) -> Card:
        card = Card(
            "① 假设登记",
            "先登记假设，再用实验验证；只写治理记录，不改交易配置。",
        )

        self.hyp_output = QPlainTextEdit()
        self.hyp_output.setReadOnly(True)
        self.hyp_output.setMinimumHeight(130)
        self.hyp_output.setPlaceholderText("登记后的假设会显示在这里")
        card.body().addWidget(self.hyp_output)

        form = FormGrid()

        self.hyp_title = QLineEdit()
        form.add("标题", self.hyp_title)

        self.hyp_statement = QLineEdit()
        self.hyp_statement.setPlaceholderText("这条假设想说什么")
        form.add("陈述", self.hyp_statement, "这条假设想说什么")

        self.hyp_symbol = QComboBox()
        self.hyp_symbol.setMinimumWidth(160)
        form.add("品种", self.hyp_symbol)

        self.hyp_period = QLineEdit()
        self.hyp_period.setPlaceholderText("如 15 / D")
        form.add("周期", self.hyp_period, "如 15 / D")

        self.hyp_params = QLineEdit()
        self.hyp_params.setPlaceholderText('JSON，如 {"fast":[5,20]}（可空）')
        form.add("参数范围", self.hyp_params, "JSON，如 {\"fast\":[5,20]}（可空）")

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
        return card

    def _build_trace_card(self) -> Card:
        card = Card("② 追踪链查询", "按策略与品种查假设、实验、评审单、上线与变更记录。")
        form = FormGrid()

        self.trace_strategy = QLineEdit()
        self.trace_strategy.setPlaceholderText("策略引擎代码")
        self.trace_strategy.setText(self._default_strategy())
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
        self.trace_output.setMinimumHeight(180)
        self.trace_output.setPlaceholderText("查询结果会显示在这里")
        card.body().addWidget(self.trace_output)
        return card

    def _build_decisions_card(self) -> Card:
        card = Card("③ 最近决策", "最近 20 条决策记录；只读治理日志。")
        row = QHBoxLayout()
        refresh = QPushButton("刷新决策")
        refresh.setObjectName("Ghost")
        refresh.clicked.connect(self._refresh_decisions)
        row.addWidget(refresh)
        row.addStretch(1)
        card.body().addLayout(row)
        self.decisions_output = QPlainTextEdit()
        self.decisions_output.setReadOnly(True)
        self.decisions_output.setMinimumHeight(120)
        self.decisions_output.setPlaceholderText("点「刷新决策」后显示")
        card.body().addWidget(self.decisions_output)
        return card

    def _build_changes_card(self) -> Card:
        card = Card("④ 最近变更", "最近 20 条参数/策略变更；只读治理日志。")
        row = QHBoxLayout()
        refresh = QPushButton("刷新变更")
        refresh.setObjectName("Ghost")
        refresh.clicked.connect(self._refresh_changes)
        row.addWidget(refresh)
        row.addStretch(1)
        card.body().addLayout(row)
        self.changes_output = QPlainTextEdit()
        self.changes_output.setReadOnly(True)
        self.changes_output.setMinimumHeight(120)
        self.changes_output.setPlaceholderText("点「刷新变更」后显示")
        card.body().addWidget(self.changes_output)
        return card

    def _build_failed_card(self) -> Card:
        card = Card("⑤ 失败实验", "失败次数与原因；提醒哪些假设还没走通。")
        row = QHBoxLayout()
        refresh = QPushButton("刷新失败实验")
        refresh.setObjectName("Ghost")
        refresh.clicked.connect(self._refresh_failed)
        row.addWidget(refresh)
        row.addStretch(1)
        card.body().addLayout(row)
        self.failed_output = QPlainTextEdit()
        self.failed_output.setReadOnly(True)
        self.failed_output.setMinimumHeight(120)
        self.failed_output.setPlaceholderText("点「刷新失败实验」后显示")
        card.body().addWidget(self.failed_output)
        return card

    def _build_certification_card(self) -> Card:
        card = Card(
            "⑥ 再认证体检",
            "把策略、风控和关注合约参数收成指纹，和上次体检比对。保证金比例、乘数缺失会直接标错；"
            "手续费、每跳缺失只提示。只写 data/review/certification.json，不改配置。",
        )
        row = QHBoxLayout()
        run = QPushButton("体检并记快照")
        run.setObjectName("Primary")
        run.clicked.connect(lambda: self._run_certification(write=True))
        row.addWidget(run)
        peek = QPushButton("只看不写")
        peek.setObjectName("Ghost")
        peek.clicked.connect(lambda: self._run_certification(write=False))
        row.addWidget(peek)
        self.cert_status = QLabel("")
        self.cert_status.setObjectName("CardNote")
        self.cert_status.setWordWrap(True)
        row.addWidget(self.cert_status, 1)
        card.body().addLayout(row)

        self.cert_output = QPlainTextEdit()
        self.cert_output.setReadOnly(True)
        self.cert_output.setMinimumHeight(110)
        self.cert_output.setPlaceholderText("体检结果会显示在这里")
        card.body().addWidget(self.cert_output)
        return card

    def _build_capacity_card(self) -> Card:
        card = Card("⑦ 容量估算", "按启用合约取最近 K 线成交量估算容量；只做估算，不改配置。")
        form = FormGrid()

        self.cap_participation = QDoubleSpinBox()
        self.cap_participation.setRange(0.01, 100.0)
        self.cap_participation.setDecimals(2)
        self.cap_participation.setValue(1.0)
        self.cap_participation.setToolTip("占同期均量的比例，默认 1.0")
        form.add("单笔参与率(%)", self.cap_participation, "占同期均量的比例，默认 1.0")

        self.cap_lookback = QSpinBox()
        self.cap_lookback.setRange(1, 5000)
        self.cap_lookback.setValue(20)
        self.cap_lookback.setToolTip("取最近多少根同周期 K 线，默认 20")
        form.add("回看根数", self.cap_lookback, "取最近多少根同周期 K 线，默认 20")
        card.body().addWidget(form)

        row = QHBoxLayout()
        self.cap_btn = QPushButton("估算启用合约容量")
        self.cap_btn.setObjectName("Primary")
        self.cap_btn.clicked.connect(self._run_capacity)
        row.addWidget(self.cap_btn)
        self.cap_status = QLabel("")
        self.cap_status.setObjectName("CardNote")
        self.cap_status.setWordWrap(True)
        row.addWidget(self.cap_status, 1)
        card.body().addLayout(row)

        self.cap_output = QPlainTextEdit()
        self.cap_output.setReadOnly(True)
        self.cap_output.setMinimumHeight(110)
        self.cap_output.setPlaceholderText("容量估算结果会显示在这里")
        card.body().addWidget(self.cap_output)
        return card

    # ------------------------------ 刷新 ------------------------------

    def on_show(self) -> None:
        self._refresh_symbols()
        self._refresh_hypotheses()
        self._refresh_governance()

    def _refresh_symbols(self) -> None:
        symbols = [item for item in _symbols_from_cfg(self.context.cfg) if item]
        # 和旧版一致：没有启用合约时放占位项，登记/查询时按空品种处理。
        values = symbols or [PLACEHOLDER_SYMBOL]
        for combo in (self.hyp_symbol, self.trace_symbol):
            current = combo.currentText()
            combo.clear()
            combo.addItems(values)
            if current and combo.findText(current) >= 0:
                combo.setCurrentText(current)
            elif symbols:
                combo.setCurrentIndex(0)
        if not self.trace_strategy.text().strip():
            self.trace_strategy.setText(self._default_strategy())

    def _default_strategy(self) -> str:
        """追踪链默认策略：旧版抄历史回测页当前引擎；这里同样优先，再退回策略腿。"""
        try:
            panel = self.window._pages["research_backtest"].panel  # type: ignore[attr-defined]
            engine = str(panel.engine.currentData() or "").strip()
            if engine:
                return engine
        except Exception:  # noqa: BLE001 - 回测页还没建好时退回配置
            pass
        from src.qt_ui.pages.backtest_page import _leg_scope

        return _leg_scope(self.context.cfg, "")["engine"]

    def _default_period(self) -> str:
        """容量估算的 K 线周期：和配置页一致，按第一条策略腿，再退回全局模板。"""
        from src.qt_ui.pages.backtest_page import _leg_scope

        return _leg_scope(self.context.cfg, "")["timeframe"]

    @staticmethod
    def _clean_symbol(text: str) -> str:
        value = str(text or "").strip()
        return "" if value == PLACEHOLDER_SYMBOL else value

    def _refresh_hypotheses(self) -> None:
        try:
            from src.research import governance as gov

            rows = gov.list_hypotheses(self.context.root_dir)
        except Exception as exc:  # noqa: BLE001 - 治理是辅助，不能拖垮页面
            self.hyp_output.setPlainText(f"读取失败：{exc}")
            return
        if not rows:
            self.hyp_output.setPlainText("还没有登记假设。在下面填好点「登记假设」。")
            return
        lines: list[str] = []
        for row in rows:
            line = (
                f"{row.get('id') or MISSING}  {row.get('title') or MISSING}  "
                f"[{row.get('symbol') or MISSING}/{row.get('period') or MISSING}]  "
                f"状态:{row.get('status') or MISSING}"
            )
            conclusion = str(row.get("conclusion") or "")
            if conclusion:
                line += f"  结论:{conclusion}"
            lines.append(line)
        self.hyp_output.setPlainText("\n".join(lines))

    def _refresh_governance(self) -> None:
        """一次刷新三块列表，供页面打开时调用。"""
        self._refresh_decisions()
        self._refresh_changes()
        self._refresh_failed()

    def _refresh_decisions(self) -> None:
        try:
            from src.research import governance as gov

            rows = gov.list_decisions(self.context.root_dir, limit=20)
        except Exception as exc:  # noqa: BLE001
            self.decisions_output.setPlainText(f"读取失败：{exc}")
            return
        if not rows:
            self.decisions_output.setPlainText("暂无决策记录。")
            return
        lines: list[str] = []
        for row in rows:
            lines.append(
                f"{str(row.get('ts') or '')[:19]}  [{row.get('decision_type') or MISSING}] "
                f"{row.get('strategy') or MISSING}/{row.get('symbol') or MISSING}  "
                f"{row.get('decision') or MISSING}"
            )
        self.decisions_output.setPlainText("\n".join(lines))

    def _refresh_changes(self) -> None:
        try:
            from src.research import governance as gov

            rows = gov.list_changes(self.context.root_dir, limit=20)
        except Exception as exc:  # noqa: BLE001
            self.changes_output.setPlainText(f"读取失败：{exc}")
            return
        if not rows:
            self.changes_output.setPlainText("暂无变更记录。")
            return
        lines: list[str] = []
        for row in rows:
            effective = str(row.get("effective_at") or row.get("ts") or "")[:10]
            why = str(row.get("why") or "")
            line = (
                f"{effective}  {row.get('strategy') or MISSING}/{row.get('symbol') or MISSING}  "
                f"{row.get('what') or MISSING}"
            )
            if why:
                line += f"（{why}）"
            lines.append(line)
        self.changes_output.setPlainText("\n".join(lines))

    def _refresh_failed(self) -> None:
        try:
            from src.research import governance as gov

            rows = gov.list_failed_experiments(self.context.root_dir)
        except Exception as exc:  # noqa: BLE001
            self.failed_output.setPlainText(f"读取失败：{exc}")
            return
        if not rows:
            self.failed_output.setPlainText("没有失败实验。")
            return
        lines: list[str] = []
        for row in rows:
            reason = str(row.get("failure_reason") or "")
            failed_count = row.get("failed_count")
            line = (
                f"{row.get('experiment_id') or MISSING}  {row.get('symbol') or MISSING}  "
                f"失败 {failed_count} 次"
            )
            if reason:
                line += f"  原因:{reason}"
            lines.append(line)
        self.failed_output.setPlainText("\n".join(lines))

    # ------------------------------ 动作 ------------------------------

    @staticmethod
    def _set_status(label: QLabel, text: str, *, warn: bool = False) -> None:
        label.setText(text)
        label.setStyleSheet(f"color: {T.DANGER if warn else T.OK};")

    def _clone_cfg(self) -> dict[str, Any]:
        """拿一份配置副本；界面当前填的内容优先，取不到就用启动时加载的配置。"""
        try:
            cfg = self.context.clone_cfg()
            if isinstance(cfg, dict) and cfg:
                return cfg
        except Exception:  # noqa: BLE001 - 克隆失败只影响体检/估算，不能拖垮页面
            pass
        import copy

        base = self.context.cfg
        return copy.deepcopy(base) if isinstance(base, dict) else {}

    def _register_hypothesis(self) -> None:
        title = self.hyp_title.text().strip()
        if not title:
            self._set_status(self.hyp_status, "标题不能为空", warn=True)
            return

        raw = self.hyp_params.text().strip()
        param_ranges: Any
        if raw:
            try:
                param_ranges = json.loads(raw)
            except ValueError:
                # 和旧版一致：解析不了就原样存，治理层不限制类型。
                param_ranges = raw
        else:
            param_ranges = {}

        try:
            from src.research import governance as gov

            hyp = gov.register_hypothesis(
                self.context.root_dir,
                title=title,
                statement=self.hyp_statement.text().strip(),
                symbol=self._clean_symbol(self.hyp_symbol.currentText()),
                period=self.hyp_period.text().strip(),
                param_ranges=param_ranges,
                acceptance=self.hyp_accept.text().strip(),
            )
        except Exception as exc:  # noqa: BLE001
            self._set_status(self.hyp_status, f"登记失败：{exc}", warn=True)
            self.hyp_output.setPlainText(f"登记失败：{exc}")
            return

        self.hyp_title.clear()
        self.hyp_statement.clear()
        self.hyp_period.clear()
        self.hyp_params.clear()
        self.hyp_accept.clear()
        self._refresh_hypotheses()
        self._set_status(self.hyp_status, f"已登记 {hyp.get('id') or ''}")
        self.context.emit_log(f"研究治理：已登记假设 {hyp.get('id') or ''} {title}")

    def _query_trace(self) -> None:
        strategy = self.trace_strategy.text().strip()
        if not strategy:
            self.trace_output.setPlainText("请先填策略名。")
            self._set_frozen("缺策略", color=T.WARN)
            return

        symbol = self._clean_symbol(self.trace_symbol.currentText())
        try:
            from src.research import governance as gov

            trace = gov.trace_strategy(self.context.root_dir, strategy, symbol)
            lines = gov.format_trace_lines(trace)
            self.trace_output.setPlainText("\n".join(lines))
        except Exception as exc:  # noqa: BLE001
            self.trace_output.setPlainText(f"查询失败：{exc}")
            self._set_frozen(f"查询失败：{exc}", color=T.DANGER)
            return

        try:
            frozen, reason = gov.is_frozen(self.context.root_dir, strategy, symbol)
        except Exception as exc:  # noqa: BLE001
            self._set_frozen(f"冻结查询失败：{exc}", color=T.WARN)
            return

        if frozen:
            self._set_frozen(f"冻结中：{reason}", color=T.DANGER)
        else:
            self._set_frozen(reason or "未冻结", color=T.OK)
        self.context.emit_log(
            f"研究治理：追踪链 {strategy}/{symbol} 冻结={'是' if frozen else '否'}"
        )

    def _set_frozen(self, text: str, *, color: str | None = None) -> None:
        self.frozen_label.setText(text)
        self.frozen_label.setStyleSheet(f"color: {color};" if color else "")

    def _run_certification(self, *, write: bool = True) -> None:
        try:
            from src.review.certification import (
                format_certification_lines,
                run_certification,
            )

            report = run_certification(
                self._clone_cfg(), root=self.context.root_dir, write=write
            )
            lines = format_certification_lines(report)
        except Exception as exc:  # noqa: BLE001
            self.cert_output.setPlainText(f"再认证失败：{exc}")
            self._set_status(self.cert_status, f"再认证失败：{exc}", warn=True)
            return

        self.cert_output.setPlainText("\n".join(lines))
        state = str(report.get("status") or "已体检")
        errors = int(report.get("errors") or 0)
        self._set_status(
            self.cert_status,
            f"{state} · {errors} 项错误，先补参数" if errors else state,
            warn=bool(errors),
        )
        self.context.emit_log(
            f"研究治理：再认证 {state}，错误 {errors} 项，"
            f"指纹 {report.get('fingerprint') or MISSING}"
        )

    # ------------------------------ 容量估算 ------------------------------

    @wrap_slot
    def _run_capacity(self) -> None:
        """按启用合约取最近 K 线成交量估算容量。取数在后台线程，界面只显示结果。"""
        if self._cap_running:
            return
        participation = float(self.cap_participation.value()) / 100.0
        lookback = int(self.cap_lookback.value())

        cfg = self._clone_cfg()
        try:
            from src.review.certification import watch_symbols

            symbols = watch_symbols(cfg) or list(_symbols_from_cfg(cfg))
        except Exception:  # noqa: BLE001
            symbols = list(_symbols_from_cfg(cfg))
        symbols = [str(item).strip() for item in symbols if str(item).strip()]
        if not symbols:
            self.cap_output.setPlainText("关注列表为空，先在配置页加合约。")
            self._set_status(self.cap_status, "没有启用合约", warn=True)
            return

        self._cap_running = True
        self.cap_btn.setEnabled(False)
        self.cap_status.setText("正在取 K 线…")
        self.cap_output.setPlainText(f"正在按 {len(symbols)} 个启用合约取最近 K 线估算容量…")
        self.context.emit_log(f"研究治理：开始容量估算 {len(symbols)} 个品种")
        period = self._default_period()

        def _work() -> None:
            try:
                lines, ok, total = self._collect_capacity(
                    cfg, symbols, participation, lookback, period
                )
            except Exception as exc:  # noqa: BLE001
                message = str(exc)
                self.context.post_to_main(lambda m=message: self._capacity_failed(m))
                return
            self.context.post_to_main(lambda: self._capacity_done(lines, ok, total))

        threading.Thread(target=_work, name="QtGovernanceCapacity", daemon=True).start()

    def _collect_capacity(
        self,
        cfg: dict[str, Any],
        symbols: list[str],
        participation: float,
        lookback: int,
        period: str,
    ) -> tuple[list[str], int, int]:
        """逐个启用合约取 K 线并估算容量。阻塞调用，只在后台线程里用。"""
        from src.backtest.capacity import estimate_capacity, format_capacity_lines
        from src.data.kline import KlineProvider
        from src.domain.contracts import MARGIN_RATE
        from src.risk.universe_table import product_key

        contracts = (cfg.get("risk") or {}).get("contracts") if isinstance(cfg, dict) else None
        contracts = contracts if isinstance(contracts, dict) else {}
        provider = KlineProvider(cfg)
        lines: list[str] = []
        ok = 0
        for symbol in symbols:
            box = contracts.get(product_key(symbol)) or {}
            rate = float(box.get("margin_rate_pct") or 0) / 100.0
            try:
                frame = provider.fetch(symbol, period=period, keep_history=True)
            except Exception as exc:  # noqa: BLE001 - 单个品种失败不影响其它品种
                lines.append(f"{symbol} 容量     取 K 线失败：{exc}")
                continue
            estimate = estimate_capacity(
                frame,
                participation=participation,
                lookback=lookback,
                multiplier=float(box.get("multiplier") or 10.0),
                margin_rate=rate if rate > 0 else MARGIN_RATE,
            )
            lines.extend(format_capacity_lines(symbol, estimate))
            ok += 1
        return lines, ok, len(symbols)

    def _capacity_done(self, lines: list[str], ok: int, total: int) -> None:
        self._cap_running = False
        self.cap_btn.setEnabled(True)
        self.cap_output.setPlainText("\n".join(lines) if lines else "没有可估算的品种。")
        if ok > 0:
            self._set_status(self.cap_status, f"{ok}/{total} 个品种已估算")
        else:
            self._set_status(self.cap_status, "全部取数失败", warn=True)
        self.context.emit_log(f"研究治理：容量估算 {ok}/{total} 个品种完成")

    def _capacity_failed(self, message: str) -> None:
        self._cap_running = False
        self.cap_btn.setEnabled(True)
        self.cap_output.setPlainText(f"容量估算失败：{message}")
        self._set_status(self.cap_status, f"容量估算失败：{message}", warn=True)
        self.context.emit_log(f"研究治理：容量估算失败 {message}")
