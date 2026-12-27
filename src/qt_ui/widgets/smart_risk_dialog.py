"""智能风控对话框：预览方案、切换档位、自动回测校准与一键回测对比。

只做预览和手动确认：点「应用到表单」只改风控页表单（未保存），
点「应用并保存」才写入 config/config.yaml；绝不自动改配置。
"""

from __future__ import annotations

import threading
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.widgets.dialogs import error, warn
from src.risk import smart_risk as sr


class SmartRiskDialog(QDialog):
    """智能风控方案预览/应用/回测校准对话框。"""

    _LEG_HEADERS = (
        "合约",
        "策略 · 周期",
        "价格",
        "止损距离",
        "1手风险(元)",
        "占权益%",
        "1手保证金(元)",
        "保证金%",
        "年化波动",
        "风险权重",
        "说明",
    )

    def __init__(
        self,
        context: Any,
        risk_page: Any,
        *,
        backtest_page: Any = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.context = context
        self.risk_page = risk_page
        self.backtest_page = backtest_page
        self._plan: sr.SmartRiskPlan | None = None
        self._calibration_payload: dict[str, Any] | None = None
        self._calibration_note = ""
        self._busy = False
        self._calibrating = False
        self._closed = False
        self.setWindowTitle("智能风控")
        self.resize(1080, 760)
        self._build_ui()
        self._recalc_plan()

    # ---------- 界面 ----------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(8)
        label = QLabel("档位")
        label.setStyleSheet("color: #8A94A6;")
        top.addWidget(label)
        self.profile_combo = QComboBox()
        for prof in sr.list_profiles():
            self.profile_combo.addItem(f"{prof.label}（回撤目标{prof.target_dd_pct:g}%）", prof.key)
            self.profile_combo.setItemData(
                self.profile_combo.count() - 1, prof.note, Qt.ItemDataRole.ToolTipRole
            )
        idx = self.profile_combo.findData("balanced")
        self.profile_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.profile_combo.currentIndexChanged.connect(self._on_profile_changed)
        top.addWidget(self.profile_combo)
        self.auto_calibrate = QCheckBox("重算前自动跑回测校准")
        self.auto_calibrate.setToolTip(
            "勾上后每次点「重新计算」先用回测页当前条件跑一次回测，用它的成交统计校准；"
            "耗时取决于回测页区间，跑完自动刷新方案。"
        )
        top.addWidget(self.auto_calibrate)
        self.recalc_btn = QPushButton("重新计算")
        self.recalc_btn.clicked.connect(self.recalculate)
        top.addWidget(self.recalc_btn)
        self.calibrate_btn = QPushButton("自动回测校准")
        self.calibrate_btn.setObjectName("Ghost")
        self.calibrate_btn.setToolTip(
            "用回测页当前条件（品种/区间/引擎/开关）跑一次回测，拿成交胜率与盈亏比校准方案"
        )
        self.calibrate_btn.clicked.connect(self.run_calibration)
        top.addWidget(self.calibrate_btn)
        self.compare_btn = QPushButton("一键跑回测对比")
        self.compare_btn.setObjectName("Ghost")
        self.compare_btn.setToolTip("同一条件下分别跑「当前页面风控」与「智能风控方案」，并排比较")
        self.compare_btn.clicked.connect(self.run_comparison)
        top.addWidget(self.compare_btn)
        top.addStretch(1)
        root.addLayout(top)

        self.status = QLabel("")
        self.status.setObjectName("CardNote")
        self.status.setWordWrap(True)
        root.addWidget(self.status)

        note = QLabel(
            "借鉴：分数凯利（1/4 封顶）+ 蒙特卡洛回撤/破产概率（Vince）+ 风险平价/相关性 + "
            "波动率目标 + 回撤降仓 + 日亏/热度熔断。先看预览，再手动点「应用到表单」或「应用并保存」。"
        )
        note.setObjectName("CardNote")
        note.setWordWrap(True)
        root.addWidget(note)

        self.summary_edit = QPlainTextEdit()
        self.summary_edit.setReadOnly(True)
        self.summary_edit.setMinimumHeight(190)
        self.summary_edit.setPlaceholderText("方案理由、生存概率与注意项")
        root.addWidget(self.summary_edit)

        self.leg_table = QTableWidget(0, len(self._LEG_HEADERS))
        self.leg_table.setHorizontalHeaderLabels(list(self._LEG_HEADERS))
        self.leg_table.verticalHeader().setVisible(False)
        self.leg_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.leg_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        header = self.leg_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(len(self._LEG_HEADERS) - 1, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.leg_table, 1)

        out_label = QLabel("回测校准 / 回测对比结果")
        out_label.setStyleSheet("color: #8A94A6;")
        root.addWidget(out_label)
        self.output_edit = QPlainTextEdit()
        self.output_edit.setReadOnly(True)
        self.output_edit.setMinimumHeight(120)
        self.output_edit.setPlaceholderText(
            "点「自动回测校准」或「一键跑回测对比」后，这里显示本次回测结果与并排对比"
        )
        root.addWidget(self.output_edit)

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        self.apply_btn = QPushButton("应用到表单")
        self.apply_btn.setObjectName("Ghost")
        self.apply_btn.setToolTip("只填进风控页表单（未保存），核对后再保存")
        self.apply_btn.clicked.connect(lambda: self.apply_to_form(save=False))
        bottom.addWidget(self.apply_btn)
        self.save_btn = QPushButton("应用并保存")
        self.save_btn.setObjectName("Primary")
        self.save_btn.setToolTip("填进风控页表单并写入 config/config.yaml，下一次扫描生效")
        self.save_btn.clicked.connect(lambda: self.apply_to_form(save=True))
        bottom.addWidget(self.save_btn)
        close_btn = QPushButton("关闭")
        close_btn.setObjectName("Ghost")
        close_btn.clicked.connect(self.close)
        bottom.addWidget(close_btn)
        root.addLayout(bottom)

    # ---------- 计算 ----------
    def _current_cfg(self) -> dict[str, Any]:
        """优先用风控页表单当前值（含未保存改动），不行再退回上下文配置。"""
        try:
            collect = getattr(self.risk_page, "_collect", None)
            if callable(collect):
                cfg = collect()
                if isinstance(cfg, dict):
                    return cfg
        except Exception:  # noqa: BLE001 - 表单取不出来就退回已保存配置
            pass
        clone = getattr(self.context, "clone_cfg", None)
        if callable(clone):
            return clone()
        return {}

    def _profile_key(self) -> str:
        return str(self.profile_combo.currentData() or "balanced")

    def _on_profile_changed(self, *_args: object) -> None:
        if self._busy:
            return
        self._recalc_plan()

    def recalculate(self) -> None:
        """重新计算；勾了自动校准时先跑校准。"""
        if self._busy:
            return
        if (
            self.auto_calibrate.isChecked()
            and self.backtest_page is not None
            and not self._calibrating
        ):
            self.run_calibration()
            return
        self._recalc_plan()

    def _recalc_plan(self) -> None:
        if self._busy:
            return
        cfg = self._current_cfg()
        root = getattr(self.context, "root_dir", None)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            plan = sr.build_plan(
                cfg,
                root,
                profile_key=self._profile_key(),
                backtest_payload=self._calibration_payload,
            )
        except Exception as exc:  # noqa: BLE001 - 算不出来要明说
            self.status.setText(f"智能风控算不出来：{exc}")
            self.status.setStyleSheet("color: #FF453A;")
            return
        finally:
            QApplication.restoreOverrideCursor()
        self._plan = plan
        self._render_plan(plan)

    def _render_plan(self, plan: sr.SmartRiskPlan) -> None:
        self.summary_edit.setPlainText(sr.summary_text(plan))
        table = self.leg_table
        table.setRowCount(len(plan.legs))
        for index, leg in enumerate(plan.legs):
            values = [
                leg.symbol,
                " · ".join(text for text in (leg.engine, leg.timeframe) if text),
                f"{leg.price:,.2f}" if leg.price > 0 else "—",
                f"{leg.stop_distance:,.2f}" if leg.stop_distance > 0 else "—",
                f"{leg.risk_per_lot:,.0f}" if leg.risk_per_lot > 0 else "算不出",
                f"{leg.risk_pct_1lot:.2f}" if leg.risk_pct_1lot > 0 else "—",
                f"{leg.margin_per_lot:,.0f}" if leg.margin_per_lot > 0 else "算不出",
                f"{leg.margin_pct_1lot:.2f}" if leg.margin_pct_1lot > 0 else "—",
                f"{leg.ann_vol * 100:.1f}%" if leg.ann_vol > 0 else "—",
                f"{leg.weight * 100:.1f}%" if leg.weight > 0 else "—",
                leg.note or "",
            ]
            for column, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setToolTip(leg.note or text)
                align = (
                    Qt.AlignmentFlag.AlignLeft
                    if column in (0, 1, 10)
                    else Qt.AlignmentFlag.AlignRight
                )
                item.setTextAlignment(align)
                table.setItem(index, column, item)
        calib = f"；已用{self._calibration_note}" if self._calibration_note else ""
        self.status.setText(
            f"方案生成于 {plan.generated_at}；权益 {plan.equity:,.0f} 元（{plan.equity_source}）"
            f"；统计：{plan.stats.source}（{plan.stats.sample_count} 笔）{calib}"
        )
        self.status.setStyleSheet("color: #8A94A6;")

    # ---------- 应用 ----------
    def apply_to_form(self, *, save: bool = False) -> None:
        if self._plan is None:
            warn(self, "还没有方案", "请先点「重新计算」生成方案。")
            return
        apply_fn = getattr(self.risk_page, "apply_smart_plan", None)
        if not callable(apply_fn):
            error(self, "无法应用", "风控页没有提供应用入口。")
            return
        try:
            apply_fn(self._plan)
        except Exception as exc:  # noqa: BLE001
            error(self, "应用失败", f"填入风控页表单失败：{exc}")
            return
        if not save:
            self.status.setText("已填入风控页表单（未保存）；核对后请点「保存到配置文件」")
            self.status.setStyleSheet("color: #FF9F0A;")
            return
        try:
            self.risk_page.save()
        except Exception as exc:  # noqa: BLE001
            error(self, "保存失败", f"写配置文件失败：{exc}")
            return
        if getattr(self.risk_page, "_dirty", False):
            self.status.setText("已填表但保存失败：请看风控页顶部提示")
            self.status.setStyleSheet("color: #FF453A;")
            return
        record_note = ""
        root = getattr(self.context, "root_dir", None)
        if root is not None:
            try:
                path = sr.save_plan_record(root, self._plan, applied=True)
                record_note = f"；方案记录已写入 {path.name}"
            except Exception as exc:  # noqa: BLE001 - 记录失败不影响已保存的配置
                record_note = f"；方案记录写入失败：{exc}"
        self.status.setText(f"已应用到表单并保存到 config/config.yaml{record_note}")
        self.status.setStyleSheet("color: #30D158;")

    # ---------- 回测校准 ----------
    def _backtest_prepared(self) -> tuple[Any, str, str, str, str, bool] | None:
        if self.backtest_page is None:
            warn(self, "找不到回测页", "当前窗口没有历史回测页，无法用回测校准。")
            return None
        if getattr(self.context, "running", False):
            warn(self, "常驻扫描正在运行", "请先停止常驻扫描，再跑回测校准或对比。")
            return None
        if getattr(self.backtest_page, "_running", False):
            warn(self, "回测正在运行", "请等回测页当前任务跑完，再试。")
            return None
        prepared = self.backtest_page._prepare()
        if prepared is None:
            return None
        cfg, symbol, start, end, engine = prepared
        chain = bool(self.backtest_page.chain.isChecked())
        return cfg, symbol, start, end, engine, chain

    def run_calibration(self) -> None:
        if self._busy:
            return
        prepared = self._backtest_prepared()
        if prepared is None:
            return
        cfg, symbol, start, end, engine, chain = prepared
        self._calibrating = True
        self._set_busy(True)
        self._set_status(
            f"回测校准中：{symbol} {start}~{end} engine={engine}…", "#FF9F0A"
        )

        def _work() -> None:
            try:
                from src.backtest.rollover import dispatch_backtest

                result = dispatch_backtest(
                    cfg,
                    symbol=symbol,
                    start_date=start,
                    end_date=end,
                    engine=engine,
                    chain_capital=chain,
                    source="backtest",
                )
                payload = result.to_dict()
                self._post(lambda data=payload: self._on_calibration_done(data))
            except Exception as exc:  # noqa: BLE001
                self._post(lambda msg=str(exc): self._on_calibration_error(msg))

        threading.Thread(target=_work, name="SmartRiskCalibrate", daemon=True).start()

    def _on_calibration_done(self, payload: dict[str, Any]) -> None:
        self._calibrating = False
        self._set_busy(False)
        if self._closed:
            return
        self._calibration_payload = payload
        perf = payload.get("performance") if isinstance(payload.get("performance"), dict) else {}
        trades = int(perf.get("trades") or len(payload.get("trades") or []))
        self._calibration_note = f"本次回测校准（{trades} 笔）"
        lines = [
            f"回测校准完成：{payload.get('symbol', '')} {payload.get('ran_at', '')}",
            f"交易 {trades} 笔，净盈亏 {float(perf.get('net_pnl') or 0):,.2f}，"
            f"胜率 {float(perf.get('win_rate') or 0):.1%}，"
            f"盈亏比 {float(perf.get('payoff') or 0):.2f}，"
            f"最大回撤 {float(perf.get('max_drawdown_pct') or 0):.2%}",
        ]
        self._append_output("\n".join(lines))
        self._recalc_plan()

    def _on_calibration_error(self, message: str) -> None:
        self._calibrating = False
        self._set_busy(False)
        if self._closed:
            return
        self._set_status(f"回测校准失败：{message}", "#FF453A")
        self._append_output(f"回测校准失败：{message}")
        # 校准失败仍用现有数据给一份方案，别让用户空等。
        self._recalc_plan()

    # ---------- 回测对比 ----------
    def run_comparison(self) -> None:
        if self._busy:
            return
        prepared = self._backtest_prepared()
        if prepared is None:
            return
        cfg, symbol, start, end, engine, chain = prepared
        profile_key = self._profile_key()
        root = getattr(self.context, "root_dir", None)
        self._set_busy(True)
        self._set_status(
            f"回测对比中：{symbol} {start}~{end}，先当前页面风控，再智能风控…", "#FF9F0A"
        )
        self.output_edit.setPlainText("回测对比进行中，请稍候…")

        def _progress(text: str) -> None:
            self._post(lambda msg=text: self._append_output(msg))

        def _work() -> None:
            try:
                from src.backtest.smart_compare import compare_smart

                comparison = compare_smart(
                    cfg,
                    symbol=symbol,
                    start_date=start,
                    end_date=end,
                    engine=engine,
                    chain_capital=chain,
                    profile_key=profile_key,
                    root=root,
                    on_progress=_progress,
                )
                self._post(lambda data=comparison: self._on_compare_done(data))
            except Exception as exc:  # noqa: BLE001
                self._post(lambda msg=str(exc): self._on_compare_error(msg))

        threading.Thread(target=_work, name="SmartRiskCompare", daemon=True).start()

    def _on_compare_done(self, comparison: dict[str, Any]) -> None:
        self._set_busy(False)
        if self._closed:
            return
        from src.backtest.smart_compare import comparison_text

        text = comparison_text(comparison)
        self.output_edit.setPlainText(text)
        emit = getattr(self.context, "emit_log", None)
        if callable(emit):
            emit(text)
        self._set_status("回测对比完成：结果见下方表格（未改配置文件）", "#30D158")

    def _on_compare_error(self, message: str) -> None:
        self._set_busy(False)
        if self._closed:
            return
        self._set_status(f"回测对比失败：{message}", "#FF453A")
        self.output_edit.setPlainText(f"回测对比失败：{message}")

    # ---------- 线程/状态小工具 ----------
    def _post(self, func: Any) -> None:
        post = getattr(self.context, "post_to_main", None)
        if callable(post):
            post(func)
        else:
            func()

    def _set_status(self, text: str, color: str) -> None:
        self.status.setText(text)
        self.status.setStyleSheet(f"color: {color};")

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for widget in (
            self.recalc_btn,
            self.calibrate_btn,
            self.compare_btn,
            self.apply_btn,
            self.save_btn,
        ):
            widget.setEnabled(not busy)

    def _append_output(self, text: str) -> None:
        if self._closed:
            return
        current = self.output_edit.toPlainText().strip()
        self.output_edit.setPlainText(f"{current}\n{text}".strip() if current else text)

    def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        self._closed = True
        super().closeEvent(event)

    def done(self, result: int) -> None:
        self._closed = True
        super().done(result)
