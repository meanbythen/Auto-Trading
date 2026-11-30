"""策略研究页：历史回测与策略优化。后台线程只通过 QtBridge 回主线程。"""

from __future__ import annotations

import threading
from typing import Any

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.models.catalog import engine_choices, period_combo, read_period
from src.qt_ui.widgets.card import Card, FormGrid


def _symbols_from_cfg(cfg: dict[str, Any]) -> list[str]:
    strategy = cfg.get("strategy") or {}
    legs = strategy.get("legs") or []
    symbols = [str(item.get("symbol") or "") for item in legs if isinstance(item, dict)]
    symbols = [item for item in symbols if item]
    return symbols or [str(item) for item in (strategy.get("symbols") or [])]


class BacktestPanel(QWidget):
    """单品种/换月历史回测，结果写 data/backtest_last.json。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._running = False
        self._build_ui()
        self.context.bridge.task_done.connect(self._on_task_done)

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        form_card = Card("回测条件", "按策略腿参数跑；没匹配到腿时用组合默认模板")
        form = FormGrid()
        self.symbol = QComboBox()
        self.symbol.setEditable(True)
        self.symbol.setMinimumWidth(160)
        form.add("合约", self.symbol)
        self.engine = QComboBox()
        for label, code in engine_choices():
            self.engine.addItem(label, code)
        form.add("策略", self.engine)
        self.timeframe = period_combo("15")
        form.add("信号周期", self.timeframe)
        self.trail = period_combo("15")
        form.add("止损周期", self.trail)
        self.start = QLineEdit()
        self.start.setPlaceholderText("2024-01-01，留空=最早")
        form.add("开始日期", self.start)
        self.end = QLineEdit()
        self.end.setPlaceholderText("2025-12-31，留空=最新")
        form.add("结束日期", self.end)
        self.rollover = QCheckBox("按主力合约换月连续")
        form.add("换月", self.rollover)
        self.chain = QCheckBox("口径按真实账户资金链")
        form.add("资金口径", self.chain)
        form_card.body().addWidget(form)

        row = QHBoxLayout()
        self.run_btn = QPushButton("开始回测")
        self.run_btn.setObjectName("Primary")
        self.run_btn.clicked.connect(self.run)
        row.addWidget(self.run_btn)
        row.addStretch(1)
        form_card.body().addLayout(row)
        self.status = QLabel("")
        self.status.setObjectName("CardNote")
        self.status.setWordWrap(True)
        form_card.body().addWidget(self.status)
        form_card.body().addStretch(1)
        root.addWidget(form_card, 2)

        result_card = Card("回测结果", "最近一次报告保存在 data/backtest_last.json")
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setPlaceholderText("点「开始回测」后在这里显示绩效与成交明细")
        result_card.body().addWidget(self.output, 1)
        root.addWidget(result_card, 3)

    def on_show(self) -> None:
        symbols = _symbols_from_cfg(self.context.cfg)
        current = self.symbol.currentText()
        self.symbol.clear()
        self.symbol.addItems(symbols)
        if current:
            self.symbol.setCurrentText(current)
        elif symbols:
            self.symbol.setCurrentIndex(0)
        if not self.engine.count():
            for label, code in engine_choices():
                self.engine.addItem(label, code)
        engine = str((self.context.cfg.get("strategy") or {}).get("engine") or "")
        index = self.engine.findData(engine)
        if index >= 0:
            self.engine.setCurrentIndex(index)

    def run(self) -> None:
        if self._running:
            return
        if self.context.running:
            self.status.setText("常驻扫描正在运行，请先停止再做回测。")
            return
        symbol = self.symbol.currentText().strip()
        if not symbol:
            self.status.setText("请先填写要回测的合约。")
            return
        engine = str(self.engine.currentData() or "")
        cfg = self.context.clone_cfg()
        strategy = cfg.setdefault("strategy", {})
        if engine:
            strategy["engine"] = engine
        strategy["timeframe"] = read_period(self.timeframe)
        strategy["trail_timeframe"] = read_period(self.trail)
        strategy["symbols"] = [symbol]
        start = self.start.text().strip() or None
        end = self.end.text().strip() or None
        use_rollover = self.rollover.isChecked()
        chain = self.chain.isChecked()

        self._running = True
        self.run_btn.setEnabled(False)
        self.status.setText("回测进行中，请稍候…")
        self.output.setPlainText("正在准备行情并回测…")
        self.context.emit_log(f"开始回测 {symbol} engine={engine or strategy.get('engine')}")

        def _work() -> None:
            try:
                from src.backtest.engine import run_backtest, save_backtest_report
                from src.backtest.rollover import run_backtest_rollover
                from src.research.kernel import record_run

                if use_rollover:
                    result = run_backtest_rollover(
                        cfg, symbol=symbol, start_date=start, end_date=end, engine=engine or None,
                        chain_capital=chain,
                    )
                else:
                    result = run_backtest(
                        cfg, symbol=symbol, start_date=start, end_date=end, engine=engine or None,
                        chain_capital=chain, source="backtest",
                    )
                try:
                    record_run(result.run, root=cfg.get("_project_root"))
                except Exception:  # noqa: BLE001 - 研究记录失败不影响报告
                    pass
                path = self.context.root_dir / "data" / "backtest_last.json"
                save_backtest_report(result, path)
                text = self._summary(result, path, engine)
                self.context.bridge.task_done.emit("backtest", text)
            except Exception as exc:  # noqa: BLE001
                self.context.bridge.task_done.emit("backtest_error", str(exc))

        threading.Thread(target=_work, name="QtBacktest", daemon=True).start()

    @staticmethod
    def _summary(result: Any, path: Any, engine: str = "") -> str:
        from src.data.periods import period_label
        from src.research.kernel import result_summary

        perf = result.performance
        summary = result_summary(result)
        engine_name = str((result.params_snapshot or {}).get("engine") or engine or "-")
        lines = [
            f"历史回测完成  {result.symbol}",
            f"策略      {engine_name}",
            f"周期      信号{period_label(result.timeframe)} / 止损{period_label(result.trail_timeframe)}",
            f"K线根数   {result.bars}",
            f"成交      {summary['trades']} 笔（赢{perf.wins} / 亏{perf.losses}）",
            f"胜率      {summary['win_rate']:.0%}",
            f"净盈亏    {summary['net_pnl']:.0f} 元",
            f"盈利因子  {summary['profit_factor']:.2f}",
            f"最大回撤  {summary['max_drawdown']:.0f} 元（{perf.max_drawdown_pct:.2%}）",
            f"没开成    {len(result.rejected)} 条开仓信号",
            f"报告      {path}",
            "",
            "—— 最近成交（最多 20 笔）——",
        ]
        for trade in result.trades[-20:]:
            lines.append(
                f"{trade.symbol} {trade.entry_time[:16]}→{trade.exit_time[:16]} "
                f"{trade.side}{trade.volume}手 {trade.entry_price:.1f}->{trade.exit_price:.1f} "
                f"pnl={trade.pnl:.0f}"
            )
        return "\n".join(lines)

    def _on_task_done(self, name: str, payload: object) -> None:
        if name == "backtest":
            self.output.setPlainText(str(payload))
            self.status.setText("回测完成")
        elif name == "backtest_error":
            self.output.setPlainText(f"回测失败：\n{payload}")
            self.status.setText("回测失败")
        else:
            return
        self._running = False
        self.run_btn.setEnabled(True)


class OptimizePanel(QWidget):
    """网格优化：训练段打分、检验段验收，只出报告不自动写配置。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._running = False
        self._build_ui()
        self.context.bridge.task_done.connect(self._on_task_done)

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        form_card = Card("优化条件", "只生成报告，最优参数需人工确认后再写入配置")
        form = FormGrid()
        self.symbol = QComboBox()
        self.symbol.setEditable(True)
        self.symbol.setMinimumWidth(160)
        form.add("合约", self.symbol)
        self.engine = QComboBox()
        for label, code in engine_choices():
            self.engine.addItem(label, code)
        form.add("策略", self.engine)
        self.depth = QComboBox()
        for item in ("快速", "标准", "深度"):
            self.depth.addItem(item, item)
        self.depth.setCurrentText("标准")
        form.add("搜索深度", self.depth)
        self.mode = QComboBox()
        for item in ("一次切断", "滚动前进"):
            self.mode.addItem(item, item)
        form.add("验证方式", self.mode)
        self.holdout = QDoubleSpinBox()
        self.holdout.setRange(10.0, 60.0)
        self.holdout.setDecimals(0)
        self.holdout.setSuffix(" %")
        self.holdout.setValue(30.0)
        form.add("检验比例", self.holdout)
        self.trials = QSpinBox()
        self.trials.setRange(5, 500)
        self.trials.setValue(80)
        form.add("最多组数", self.trials)
        self.start = QLineEdit()
        self.start.setPlaceholderText("2024-01-01，留空=最早")
        form.add("开始日期", self.start)
        self.end = QLineEdit()
        self.end.setPlaceholderText("2025-12-31，留空=最新")
        form.add("结束日期", self.end)
        form_card.body().addWidget(form)

        row = QHBoxLayout()
        self.run_btn = QPushButton("开始优化")
        self.run_btn.setObjectName("Primary")
        self.run_btn.clicked.connect(self.run)
        row.addWidget(self.run_btn)
        row.addStretch(1)
        form_card.body().addLayout(row)
        self.status = QLabel("")
        self.status.setObjectName("CardNote")
        self.status.setWordWrap(True)
        form_card.body().addWidget(self.status)
        form_card.body().addStretch(1)
        root.addWidget(form_card, 2)

        result_card = Card("优化结果", "报告保存在 data/optimize_last.json")
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setPlaceholderText("点「开始优化」后在这里显示进度与最优参数")
        result_card.body().addWidget(self.output, 1)
        root.addWidget(result_card, 3)

    def on_show(self) -> None:
        symbols = _symbols_from_cfg(self.context.cfg)
        current = self.symbol.currentText()
        self.symbol.clear()
        self.symbol.addItems(symbols)
        if current:
            self.symbol.setCurrentText(current)
        elif symbols:
            self.symbol.setCurrentIndex(0)

    def run(self) -> None:
        if self._running:
            return
        if self.context.running:
            self.status.setText("常驻扫描正在运行，请先停止再优化。")
            return
        symbol = self.symbol.currentText().strip()
        if not symbol:
            self.status.setText("请先填写要优化的合约。")
            return
        engine = str(self.engine.currentData() or "")
        cfg = self.context.clone_cfg()
        cfg.setdefault("strategy", {})["engine"] = engine
        self._running = True
        self.run_btn.setEnabled(False)
        self.status.setText("优化进行中…")
        self.output.setPlainText("正在准备行情与参数网格…")

        def _progress(done: int, total: int, phase: str) -> None:
            self.context.post_to_main(
                lambda: self._show_progress(done, total, phase)
            )

        def _work() -> None:
            try:
                from src.backtest.optimizer import optimize_strategy, save_optimization_report

                result = optimize_strategy(
                    cfg,
                    symbol=symbol,
                    max_trials=int(self.trials.value()),
                    start_date=self.start.text().strip() or None,
                    end_date=self.end.text().strip() or None,
                    engine=engine or None,
                    depth=str(self.depth.currentData() or "标准"),
                    holdout_pct=float(self.holdout.value()),
                    mode=str(self.mode.currentData() or "一次切断"),
                    progress=_progress,
                )
                path = self.context.root_dir / "data" / "optimize_last.json"
                save_optimization_report(result, path)
                text = self._summary(result, path)
                self.context.bridge.task_done.emit("optimize", text)
            except Exception as exc:  # noqa: BLE001
                self.context.bridge.task_done.emit("optimize_error", str(exc))

        threading.Thread(target=_work, name="QtOptimize", daemon=True).start()

    def _show_progress(self, done: int, total: int, phase: str) -> None:
        self.status.setText(f"{phase} {done}/{total}")

    @staticmethod
    def _summary(result: Any, path: Any) -> str:
        from src.backtest.optimizer import describe_params, format_perf_block

        lines = [
            f"策略优化完成  {result.symbol}",
            f"策略      {result.engine}",
            f"结论      {'通过检验' if result.accepted else '未通过'}：{result.accept_reason}",
            f"最优参数  {describe_params(result.best_params)}",
            "",
            *format_perf_block("训练段", result.train_performance),
            "",
            *format_perf_block("检验段", result.holdout_performance),
            "",
            f"报告      {path}",
        ]
        return "\n".join(lines)

    def _on_task_done(self, name: str, payload: object) -> None:
        if name == "optimize":
            self.output.setPlainText(str(payload))
            self.status.setText("优化完成")
        elif name == "optimize_error":
            self.output.setPlainText(f"优化失败：\n{payload}")
            self.status.setText("优化失败")
        else:
            return
        self._running = False
        self.run_btn.setEnabled(True)


class ResearchPage(QWidget):
    """研究页：回测与优化。复盘、因子与治理仍在旧界面。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 14, 22, 14)
        layout.setSpacing(10)
        self.tabs = QTabWidget()
        self.backtest = BacktestPanel(context)
        self.optimize = OptimizePanel(context)
        self.tabs.addTab(self.backtest, "历史回测")
        self.tabs.addTab(self.optimize, "策略优化")
        self.tabs.addTab(self._legacy_tab(), "复盘 / 因子 / 治理")
        layout.addWidget(self.tabs, 1)

    def _legacy_tab(self) -> QWidget:
        from src.qt_ui.pages.placeholder import PlaceholderPage

        return PlaceholderPage(
            "复盘 / 因子 / 治理",
            "交叉测试、收盘复盘、因子挖掘和研究治理仍可先用旧界面；回测与优化已可在 Qt 页完成。",
        )

    def on_show(self) -> None:
        self.backtest.on_show()
        self.optimize.on_show()
