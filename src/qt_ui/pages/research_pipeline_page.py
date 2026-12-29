"""全流程优化页：策略研究项下的流程图式页面，8 步编排自动跑完。"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from loguru import logger
from PySide6.QtCore import Qt, QUrl, Signal, QSize
from PySide6.QtGui import QDesktopServices, QIcon, QColor, QPixmap, QPainter, QBrush, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.models.catalog import engine_choices, universe_products
from src.research.pipeline import (
    OptimizationPipeline,
    PipelineConfig,
    PipelineStepSpec,
    get_pipeline_steps,
)
from src.strategy.filter_specs import FilterSwitchSpec, filter_switch_specs


STEP_STYLE_DONE = (
    "border: 2px solid #22c55e; border-radius: 10px; "
    "background: #064e3b; color: #a7f3d0;"
)
STEP_STYLE_RUNNING = (
    "border: 2px solid #f59e0b; border-radius: 10px; "
    "background: #78350f; color: #fde68a;"
)
STEP_STYLE_BLOCKED = (
    "border: 2px solid #ef4444; border-radius: 10px; "
    "background: #7f1d1d; color: #fecaca;"
)
STEP_STYLE_SKIPPED = (
    "border: 2px dashed #6b7280; border-radius: 10px; "
    "background: #1f2937; color: #9ca3af;"
)
STEP_STYLE_CANCELLED = (
    "border: 2px solid #94a3b8; border-radius: 10px; "
    "background: #1e293b; color: #cbd5e1;"
)
STEP_STYLE_PENDING = (
    "border: 2px solid #374151; border-radius: 10px; "
    "background: #111827; color: #6b7280;"
)
STEP_STYLE_STATUS = {
    "pending": STEP_STYLE_PENDING,
    "running": STEP_STYLE_RUNNING,
    "done": STEP_STYLE_DONE,
    "blocked": STEP_STYLE_BLOCKED,
    "skipped": STEP_STYLE_SKIPPED,
    "cancelled": STEP_STYLE_CANCELLED,
}
STEP_LABEL_STATUS = {
    "pending": "⏳ 待运行",
    "running": "🔄 运行中...",
    "done": "✅ 完成",
    "blocked": "❌ 拦截",
    "skipped": "⏭️ 跳过",
    "cancelled": "⏹ 已停止",
}


def _make_close_icon(bg_color: str = "#374151", fg_color: str = "#9ca3af",
                     size: int = 26) -> QIcon:
    """用 QPainter 画一个圆形底 + × 图标的删除按钮，完全不依赖 QSS border-radius。"""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    # 圆形底色（严格正圆）
    painter.setBrush(QBrush(QColor(bg_color)))
    painter.setPen(Qt.NoPen)
    painter.drawEllipse(0, 0, size - 1, size - 1)
    # × 两条交叉线
    pen = QPen(QColor(fg_color))
    pen.setWidth(2.5)
    pen.setCapStyle(Qt.RoundCap)
    painter.setPen(pen)
    m = 7  # 边距
    painter.drawLine(m, m, size - m - 1, size - m - 1)
    painter.drawLine(size - m - 1, m, m, size - m - 1)
    painter.end()
    return QIcon(pixmap)


class PerSymbolFilterRow(QWidget):
    """单品种过滤器覆盖行。

    列由当前策略引擎的过滤器注册表动态生成（不再写死 7 个过滤器）；
    每个下拉三态: 默认(跟随全局) / 强制开启 / 强制关闭。
    """

    # 下拉条目: (显示名, data值)
    _TRI_STATE = [
        ("默认", None),
        ("强开", True),
        ("强关", False),
    ]

    def __init__(
        self,
        symbol: str,
        *,
        engine: str = "ema_swing",
        switches: list[FilterSwitchSpec] | None = None,
        values: dict[str, Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.symbol = symbol
        self.engine = engine
        self.switches: list[FilterSwitchSpec] = (
            list(switches) if switches is not None else filter_switch_specs(engine)
        )
        initial_values = values if isinstance(values, dict) else {}

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(3)

        sym_label = QLabel(symbol)
        sym_label.setFixedWidth(72)
        sym_label.setStyleSheet("font-weight: 600; color: #93c5fd;")
        row.addWidget(sym_label)

        self._combos: dict[str, QComboBox] = {}
        for spec in self.switches:
            value = initial_values.get(spec.key)
            cm = self._make_tri_combo(value if isinstance(value, bool) else None)
            cm.setToolTip(
                f"{spec.label}（{spec.key}，出厂默认 {'开' if spec.default else '关'}）"
            )
            self._combos[spec.key] = cm
            row.addWidget(cm)
        if not self.switches:
            hint = QLabel("该策略没有可覆盖的过滤器开关")
            hint.setStyleSheet("color: #6b7280; font-size: 10px;")
            row.addWidget(hint)

        row.addStretch(1)

        # 圆形底色 + × 图标全部由 QPainter 画进 icon，按钮自身不画任何背景
        # 这样彻底绕开 QSS border-radius 在 Windows 上的椭圆渲染问题
        self.remove_btn = QPushButton()
        self.remove_btn.setFixedSize(26, 26)
        self.remove_btn.setCursor(Qt.PointingHandCursor)
        self.remove_btn.setToolTip("删除此品种的过滤器覆盖")
        self.remove_btn.setIcon(_make_close_icon(bg_color="#374151", fg_color="#9ca3af"))
        self.remove_btn.setIconSize(QSize(26, 26))
        self.remove_btn.setStyleSheet(
            "QPushButton { background: transparent; border: none; }"
        )
        self.remove_btn.enterEvent = lambda e: self.remove_btn.setIcon(
            _make_close_icon(bg_color="#dc2626", fg_color="#ffffff"))
        self.remove_btn.leaveEvent = lambda e: self.remove_btn.setIcon(
            _make_close_icon(bg_color="#374151", fg_color="#9ca3af"))
        row.addWidget(self.remove_btn)

    def _make_tri_combo(self, value: bool | None) -> QComboBox:
        cm = QComboBox()
        for label, data in self._TRI_STATE:
            cm.addItem(label, data)
        for i, (_, data) in enumerate(self._TRI_STATE):
            if data is value:
                cm.setCurrentIndex(i)
                break
        cm.setFixedWidth(52)
        cm.setStyleSheet(
            "QComboBox { background: #1f2937; color: #e5e7eb; "
            "border: 1px solid #374151; border-radius: 3px; padding: 2px 3px; "
            "font-size: 10px; }"
            "QComboBox:hover { border-color: #6b7280; }"
            "QComboBox::drop-down { border: none; width: 10px; }"
            "QComboBox QAbstractItemView { background: #1f2937; color: #e5e7eb; "
            "selection-background-color: #2563eb; selection-color: white; }"
        )
        return cm

    def get_overrides(self) -> dict[str, Any] | None:
        """返回这个品种的过滤器覆盖 dict；全部默认时返回 None。"""
        ov: dict[str, Any] = {}
        for key, cm in self._combos.items():
            val = cm.currentData()
            if val is not None:
                ov[key] = bool(val)
        return ov if ov else None


class PipelinePage(QWidget):
    """全流程优化独立页（左右分栏可调整布局）。"""

    sig_step = Signal(int, str, str)  # idx, status, name
    sig_done = Signal(dict)

    def __init__(
        self,
        context: AppContext,
        window: QWidget | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.context = context
        self.window = window
        self._running = False
        self._step_cards: list[dict[str, Any]] = []
        self._step_specs: list[PipelineStepSpec] = []
        self._filter_rows: list[PerSymbolFilterRow] = []
        self._pipeline: OptimizationPipeline | None = None

        self.sig_step.connect(self._on_step_update)
        self.sig_done.connect(self._on_pipeline_done)

        self._build_ui()
        self._load_page_state(show_message=False)

    # ─── 持久化 ───────────────────────────────────

    def _page_state_path(self) -> Path:
        return self.context.root_dir / "data" / "pipeline_page_state.json"

    def _collect_page_state(self) -> dict[str, Any]:
        rows_state: list[dict[str, Any]] = []
        for row in self._filter_rows:
            ov = row.get_overrides() or {}
            rows_state.append({"symbol": row.symbol, **ov})
        return {
            "version": 1,
            "engine": self.engine_combo.currentData(),
            "symbols": self.symbols_edit.text().strip(),
            "timeframe": self.period_combo.currentData(),
            "rollover": self.rollover_cb.isChecked(),
            "reset_factory": self.reset_factory_cb.isChecked(),
            "trials": self.trials_spin.value(),
            "pbo_soft": self.pbo_soft_cb.isChecked(),
            "skip_factor": self.skip_factor_cb.isChecked(),
            "portfolio_margin_limit": self.margin_limit_edit.text().strip(),
            "portfolio_heat_limit": self.heat_limit_edit.text().strip(),
            "portfolio_daily_loss": self.daily_loss_edit.text().strip(),
            "filter_rows": rows_state,
        }

    def _apply_page_state(self, state: dict[str, Any]) -> None:
        s = state
        try:
            if s.get("engine"):
                idx = self.engine_combo.findData(str(s["engine"]))
                if idx >= 0:
                    self.engine_combo.setCurrentIndex(idx)
            if s.get("symbols"):
                self.symbols_edit.setText(str(s["symbols"]))
            if s.get("timeframe"):
                idx = self.period_combo.findData(str(s["timeframe"]))
                if idx >= 0:
                    self.period_combo.setCurrentIndex(idx)
            for key, cb in [
                ("rollover", self.rollover_cb),
                ("reset_factory", self.reset_factory_cb),
                ("pbo_soft", self.pbo_soft_cb),
                ("skip_factor", self.skip_factor_cb),
            ]:
                if key in s:
                    cb.setChecked(bool(s[key]))
            if "trials" in s:
                self.trials_spin.setValue(int(s["trials"]))
            if "portfolio_margin_limit" in s:
                self.margin_limit_edit.setText(str(s.get("portfolio_margin_limit") or ""))
            if "portfolio_heat_limit" in s:
                self.heat_limit_edit.setText(str(s.get("portfolio_heat_limit") or ""))
            if "portfolio_daily_loss" in s:
                self.daily_loss_edit.setText(str(s.get("portfolio_daily_loss") or ""))

            # 重建 per_symbol 过滤器行（列跟随当前引擎注册表）
            self._rebuild_filter_header()
            self._clear_filter_rows()
            for r in s.get("filter_rows", []):
                sym = r.get("symbol")
                if not sym:
                    continue
                self._add_filter_row(sym, values=r)
        except Exception:  # noqa: BLE001
            logger.exception("加载 PipelinePage 配置失败")

    def _save_page_state(self) -> None:
        import json
        from datetime import datetime as _dt

        state = self._collect_page_state()
        state["saved_at"] = _dt.now().isoformat(timespec="seconds")
        path = self._page_state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        self.context.emit_log(f"已保存 PipelinePage 配置到 {path}")

    def _load_page_state(self, show_message: bool = False) -> None:
        import json

        path = self._page_state_path()
        if not path.exists():
            # 首次启动，根据品种预填一行默认
            self._add_filter_row("fu0")
            return
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            self._apply_page_state(state)
            if show_message:
                self.context.emit_log(f"已恢复 PipelinePage 配置（{path}）")
        except Exception:  # noqa: BLE001
            logger.exception("加载 PipelinePage 配置失败")

    # ─── per_symbol 过滤器行管理 ──────────────────

    def _clear_filter_rows(self) -> None:
        for row in self._filter_rows:
            row.setParent(None)
            row.deleteLater()
        self._filter_rows.clear()
        # 找到 container
        if hasattr(self, "_filter_container"):
            while self._filter_container.count():
                item = self._filter_container.takeAt(0)
                w = item.widget()
                if w:
                    w.setParent(None)
                    w.deleteLater()
            self._filter_container.addStretch(1)

    def _current_engine(self) -> str:
        data = self.engine_combo.currentData() if hasattr(self, "engine_combo") else None
        return str(data or "ema_swing")

    def _add_filter_row(
        self,
        symbol: str,
        *,
        values: dict[str, Any] | None = None,
    ) -> None:
        if not hasattr(self, "_filter_container"):
            return
        row = PerSymbolFilterRow(
            symbol,
            engine=self._current_engine(),
            values=values,
            parent=self._filter_container.widget(),
        )
        row.remove_btn.clicked.connect(lambda _=False, r=row: self._remove_filter_row(r))
        self._filter_rows.append(row)
        # 末尾始终保留一个 stretch，把新行插在它前面
        if self._filter_container.count() > 0:
            self._filter_container.insertWidget(self._filter_container.count() - 1, row)
        else:
            self._filter_container.addWidget(row)

    def _rebuild_filter_header(self) -> None:
        """表头列跟随当前策略引擎的过滤器注册表动态生成。"""
        layout = getattr(self, "_filter_header_layout", None)
        if layout is None:
            return
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        sym_label = QLabel("品种")
        sym_label.setFixedWidth(72)
        layout.addWidget(sym_label)
        for spec in filter_switch_specs(self._current_engine()):
            label = QLabel(spec.label)
            label.setFixedWidth(52)
            label.setAlignment(Qt.AlignCenter)
            label.setStyleSheet("color: #9ca3af; font-size: 10px;")
            label.setToolTip(
                f"{spec.key}（出厂默认 {'开' if spec.default else '关'}）"
            )
            layout.addWidget(label)
        layout.addStretch(1)
        tail = QLabel("")
        tail.setFixedWidth(26)
        layout.addWidget(tail)

    def _on_engine_changed(self, *_args: Any) -> None:
        """切换策略时重建过滤器表头；已有品种行换成新引擎的开关列。"""
        if not hasattr(self, "_filter_header_layout"):
            return
        symbols = [row.symbol for row in self._filter_rows]
        self._rebuild_filter_header()
        self._clear_filter_rows()
        for sym in symbols:
            self._add_filter_row(sym)

    def _remove_filter_row(self, row: PerSymbolFilterRow) -> None:
        if row in self._filter_rows:
            self._filter_rows.remove(row)
        row.setParent(None)
        row.deleteLater()

    def _on_add_filter_row(self) -> None:
        """添加一行 per_symbol 过滤器覆盖。

        优先级：
        1) 上方「品种」输入框里第一个还没配置过滤器的品种
        2) 下方手动指定品种 combo 里的值
        3) 品种 picker 的当前值
        """
        existing = {r.symbol for r in self._filter_rows}

        # 先看上方品种列表
        top_symbols = [
            s.strip()
            for s in self.symbols_edit.text().strip().split(",")
            if s.strip()
        ]
        sym = next((s for s in top_symbols if s not in existing), "")

        if not sym:
            # 回退到手动指定的品种
            sym = self.filter_sym_combo.currentText().strip()
            if sym in existing:
                # 手动指定的也已覆盖 → 找手动指定列表里第一个未覆盖的
                all_items = [
                    self.filter_sym_combo.itemText(i)
                    for i in range(self.filter_sym_combo.count())
                ]
                sym = next((s for s in all_items if s not in existing), "")

        if not sym:
            QMessageBox.information(
                self,
                "提示",
                "上方品种列表里的所有品种都已配置过滤器覆盖。\n"
                "如需新增品种，请在上方「品种」输入框添加后再点此处。",
            )
            return
        self._add_filter_row(sym)

    def _filter_overrides_from_ui(self) -> dict[str, dict[str, Any]]:
        """收集 per_symbol 过滤器覆盖，按当前选中的策略引擎写入。"""
        engine = self._current_engine()
        result: dict[str, dict[str, Any]] = {}
        for row in self._filter_rows:
            ov = row.get_overrides()
            if ov:
                result[row.symbol] = {engine: ov}
        return result

    # ─── UI 构建 ──────────────────────────────────

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 8, 14, 8)
        root.setSpacing(4)

        # 顶部标题 + 持久化按钮
        header = QHBoxLayout()
        header.setSpacing(12)
        title = QLabel("🔄 全流程优化")
        title.setStyleSheet("font-size: 15px; font-weight: 700;")
        header.addWidget(title)

        subtitle = QLabel("自动编排 · 每步拦截给出应对方案")
        subtitle.setStyleSheet("color: #6b7280; font-size: 11px;")
        self._subtitle_label = subtitle
        header.addWidget(subtitle, 1)

        self.save_btn = QPushButton("💾 保存当前页配置")
        self.save_btn.setStyleSheet(
            "QPushButton { background: #4b5563; color: #f3f4f6; border-radius: 4px; "
            "font-size: 11px; padding: 4px 12px; }"
            "QPushButton:hover { background: #6b7280; }"
        )
        self.save_btn.clicked.connect(self._save_page_state)
        header.addWidget(self.save_btn)

        self.load_btn = QPushButton("加载已保存")
        self.load_btn.setStyleSheet(
            "QPushButton { background: #374151; color: #9ca3af; border-radius: 4px; "
            "font-size: 11px; padding: 4px 12px; }"
            "QPushButton:hover { background: #4b5563; color: #f3f4f6; }"
        )
        self.load_btn.clicked.connect(lambda: self._load_page_state(show_message=True))
        header.addWidget(self.load_btn)

        root.addLayout(header)

        # ── 主分栏（水平 splitter）──
        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)

        # ── 左栏：设置（上）+ per_symbol 过滤器（中）+ 流程步骤（下）──
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(4)

        # ─ 左栏上：入口配置 & 运行选项 ─
        settings_box = QGroupBox("入口配置 & 运行选项")
        settings_layout = QVBoxLayout(settings_box)
        settings_layout.setContentsMargins(8, 12, 8, 8)
        settings_layout.setSpacing(6)

        # 第一行：策略 / 品种 / 周期
        row1 = QHBoxLayout()
        row1.setSpacing(6)

        row1.addWidget(QLabel("策略:"))
        self.engine_combo = QComboBox()
        self.engine_combo.setMinimumWidth(110)
        for label, code in engine_choices():
            self.engine_combo.addItem(label, code)
        idx = self.engine_combo.findData("ema_swing")
        if idx >= 0:
            self.engine_combo.setCurrentIndex(idx)
        self.engine_combo.currentIndexChanged.connect(self._on_engine_changed)
        row1.addWidget(self.engine_combo, 1)

        row1.addWidget(QLabel("品种:"))
        self.symbols_edit = QLineEdit("fu0")
        self.symbols_edit.setPlaceholderText("fu0 或 fu0,lh0,au0")
        self.symbols_edit.setMinimumWidth(140)
        row1.addWidget(self.symbols_edit, 2)

        self.symbols_picker = QComboBox()
        self.symbols_picker.setEditable(True)
        self.symbols_picker.setMinimumWidth(90)
        for p in universe_products({"_project_root": str(Path(__file__).resolve().parents[2])}):
            self.symbols_picker.addItem(p)
        row1.addWidget(self.symbols_picker, 1)

        picker_btn = QPushButton("填入")
        picker_btn.setMinimumWidth(56)
        picker_btn.clicked.connect(self._on_fill_symbol)
        row1.addWidget(picker_btn)

        row1.addWidget(QLabel("周期:"))
        self.period_combo = QComboBox()
        self.period_combo.setMinimumWidth(70)
        for label, code in [
            ("5m", "5"), ("15m", "15"), ("30m", "30"),
            ("60m", "60"), ("日", "240"), ("周", "1440"),
        ]:
            self.period_combo.addItem(label, code)
        idx = self.period_combo.findData("15")
        if idx >= 0:
            self.period_combo.setCurrentIndex(idx)
        row1.addWidget(self.period_combo, 1)

        settings_layout.addLayout(row1)

        # 第二行：运行选项
        row2 = QHBoxLayout()
        row2.setSpacing(8)

        self.rollover_cb = QCheckBox("主力换月")
        self.rollover_cb.setChecked(True)
        row2.addWidget(self.rollover_cb)

        self.reset_factory_cb = QCheckBox("恢复出厂")
        self.reset_factory_cb.setChecked(True)
        row2.addWidget(self.reset_factory_cb)

        self.pbo_soft_cb = QCheckBox("PBO软过DSR")
        self.pbo_soft_cb.setChecked(True)
        self.pbo_soft_cb.setToolTip("PBO ≤ 0.35 时 DSR 不再硬拦")
        row2.addWidget(self.pbo_soft_cb)

        self.skip_factor_cb = QCheckBox("跳因子挖掘")
        self.skip_factor_cb.setChecked(True)
        row2.addWidget(self.skip_factor_cb)

        row2.addWidget(QLabel("trials:"))
        self.trials_spin = QSpinBox()
        self.trials_spin.setRange(5, 1000)
        self.trials_spin.setValue(50)
        self.trials_spin.setSingleStep(10)
        self.trials_spin.setFixedWidth(65)
        row2.addWidget(self.trials_spin)

        row2.addStretch(1)
        settings_layout.addLayout(row2)

        # 组合敞口限额：留空=跟随 config.yaml，0=不限，>0=本次覆盖
        limits_row = QHBoxLayout()
        limits_row.setSpacing(6)
        limits_row.addWidget(QLabel("组合敞口:"))
        limits_row.addWidget(QLabel("保证金≤%"))
        self.margin_limit_edit = QLineEdit()
        self.margin_limit_edit.setPlaceholderText("跟随配置")
        self.margin_limit_edit.setFixedWidth(72)
        self.margin_limit_edit.setToolTip(
            "组合保证金占用上限（risk.margin_usage_pct）；留空跟随配置，0=不限"
        )
        limits_row.addWidget(self.margin_limit_edit)
        limits_row.addWidget(QLabel("热度≤%"))
        self.heat_limit_edit = QLineEdit()
        self.heat_limit_edit.setPlaceholderText("跟随配置")
        self.heat_limit_edit.setFixedWidth(72)
        self.heat_limit_edit.setToolTip(
            "组合风险热度上限（risk.portfolio.max_heat_pct）；留空跟随配置，0=不限"
        )
        limits_row.addWidget(self.heat_limit_edit)
        limits_row.addWidget(QLabel("日亏≤"))
        self.daily_loss_edit = QLineEdit()
        self.daily_loss_edit.setPlaceholderText("跟随配置")
        self.daily_loss_edit.setFixedWidth(82)
        self.daily_loss_edit.setToolTip(
            "组合日亏熔断上限（risk.max_daily_loss）；留空跟随配置，0=不限"
        )
        limits_row.addWidget(self.daily_loss_edit)
        hint = QLabel("留空=跟随配置，0=不限")
        hint.setStyleSheet("color: #6b7280; font-size: 10px;")
        limits_row.addWidget(hint)
        limits_row.addStretch(1)
        settings_layout.addLayout(limits_row)

        # 第三行：按钮 + 进度条
        row3 = QHBoxLayout()
        row3.setSpacing(6)

        self.run_btn = QPushButton("🚀 一键跑完整流程")
        self.run_btn.setMinimumHeight(30)
        self.run_btn.setStyleSheet(
            "QPushButton { background: #2563eb; color: white; border-radius: 5px; "
            "font-size: 12px; font-weight: 600; padding: 5px 14px; }"
            "QPushButton:hover { background: #1d4ed8; }"
            "QPushButton:disabled { background: #374151; color: #6b7280; }"
        )
        self.run_btn.clicked.connect(self._on_run)
        row3.addWidget(self.run_btn)

        self.stop_btn = QPushButton("⏹ 停止")
        self.stop_btn.setEnabled(False)
        self.stop_btn.setMinimumHeight(30)
        self.stop_btn.setStyleSheet(
            "QPushButton { background: #dc2626; color: white; border-radius: 5px; "
            "font-size: 12px; font-weight: 600; padding: 5px 14px; }"
            "QPushButton:hover { background: #b91c1c; }"
            "QPushButton:disabled { background: #374151; color: #6b7280; }"
        )
        self.stop_btn.clicked.connect(self._on_stop)
        row3.addWidget(self.stop_btn)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFixedWidth(220)
        row3.addWidget(self.progress_bar, 1)

        settings_layout.addLayout(row3)

        left_layout.addWidget(settings_box)

        # ─ 左栏中：per_symbol 过滤器覆盖 ─
        filter_box = QGroupBox("🔧 per_symbol 过滤器覆盖（可选）")
        filter_box.setToolTip(
            "为特定品种覆盖全局过滤器开关。\n"
            "用途：FU0 这类强趋势品种关 SAR + 加 slope/adx 可降低回撤；\n"
            "LH0 这类噪音品种保持全局默认不写即可。\n"
            "三态复选框：默认(全局) / 打勾(强制 True) / 不勾(强制 False)"
        )
        filter_layout = QVBoxLayout(filter_box)
        filter_layout.setContentsMargins(8, 12, 8, 8)
        filter_layout.setSpacing(4)

        # 表头（列由当前策略引擎的过滤器注册表动态生成）
        self._filter_header_layout = QHBoxLayout()
        self._filter_header_layout.setSpacing(3)
        filter_layout.addLayout(self._filter_header_layout)
        self._rebuild_filter_header()

        # 可滚动的过滤器行区域
        filter_scroll = QScrollArea()
        filter_scroll.setWidgetResizable(True)
        filter_scroll.setFixedHeight(100)
        filter_scroll.setStyleSheet(
            "QScrollArea { border: 1px solid #374151; border-radius: 4px; background: #0f172a; }"
        )
        filter_widget = QWidget()
        self._filter_container = QVBoxLayout(filter_widget)
        self._filter_container.setContentsMargins(4, 4, 4, 4)
        self._filter_container.setSpacing(3)
        self._filter_container.addStretch(1)
        filter_scroll.setWidget(filter_widget)
        filter_layout.addWidget(filter_scroll, 1)

        # 添加按钮
        add_row = QHBoxLayout()
        add_row.addWidget(QLabel("或手动指定品种:"))
        self.filter_sym_combo = QComboBox()
        self.filter_sym_combo.setEditable(True)
        self.filter_sym_combo.setMinimumWidth(100)
        for p in universe_products({"_project_root": str(Path(__file__).resolve().parents[2])}):
            self.filter_sym_combo.addItem(p)
        add_row.addWidget(self.filter_sym_combo, 1)

        add_filter_btn = QPushButton("➕ 添加过滤器覆盖")
        add_filter_btn.setToolTip(
            "点击自动取上方「品种」输入框中第一个未配置过滤器的品种；\n"
            "上方为空或全部已配置时，使用左侧手动指定品种"
        )
        add_filter_btn.setStyleSheet(
            "QPushButton { background: #4b5563; color: #f3f4f6; border-radius: 4px; "
            "font-size: 11px; padding: 3px 10px; }"
            "QPushButton:hover { background: #6b7280; }"
        )
        add_filter_btn.clicked.connect(self._on_add_filter_row)
        add_row.addWidget(add_filter_btn)
        add_row.addStretch(1)

        filter_layout.addLayout(add_row)

        left_layout.addWidget(filter_box)

        # ─ 左栏下：流程步骤（可滚动） ─
        steps_box = QGroupBox("📋 流程步骤")
        steps_inner = QVBoxLayout(steps_box)
        steps_inner.setContentsMargins(6, 12, 6, 6)
        steps_inner.setSpacing(2)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        flow_widget = QWidget()
        flow_layout = QVBoxLayout(flow_widget)
        flow_layout.setContentsMargins(4, 4, 4, 4)
        flow_layout.setSpacing(3)
        self._flow_layout = flow_layout
        self._rebuild_step_cards()

        scroll.setWidget(flow_widget)
        steps_inner.addWidget(scroll)

        left_layout.addWidget(steps_box, 1)

        splitter.addWidget(left)

        # ── 右栏：诊断 + 报告（全高）──
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(6)

        diag_box = QGroupBox("🔍 拦截诊断 & 应对方案")
        diag_layout = QVBoxLayout(diag_box)
        diag_layout.setContentsMargins(8, 14, 8, 8)

        self.diagnosis_text = QTextEdit()
        self.diagnosis_text.setReadOnly(True)
        self.diagnosis_text.setPlaceholderText(
            "运行完成后，拦截诊断和应对方案会显示在这里...\n\n"
            "每个拦截项包含：\n"
            "  🔴 严重拦截（block） — 必须修正后才能继续\n"
            "  🟡 警告（warn）     — 建议修正，不硬拦\n"
            "  🔵 信息（info）     — 正常通过的指标"
        )
        self.diagnosis_text.setStyleSheet(
            "QTextEdit { background: #0f172a; color: #e2e8f0; border: 1px solid #334155; "
            "border-radius: 6px; padding: 8px; font-family: Consolas, monospace; font-size: 12px; }"
        )
        diag_layout.addWidget(self.diagnosis_text, 1)

        # 报告行
        report_row = QHBoxLayout()
        self.report_label = QLabel("")
        self.report_label.setStyleSheet("color: #9ca3af; font-size: 11px;")
        self.report_label.setWordWrap(True)
        report_row.addWidget(self.report_label, 1)

        self.open_report_btn = QPushButton("📄 打开报告")
        self.open_report_btn.setEnabled(False)
        self.open_report_btn.setStyleSheet(
            "QPushButton { background: #4b5563; color: #f3f4f6; border-radius: 4px; "
            "font-size: 12px; padding: 4px 12px; }"
            "QPushButton:hover { background: #6b7280; }"
            "QPushButton:disabled { background: #374151; color: #6b7280; }"
        )
        self.open_report_btn.clicked.connect(self._on_open_report)
        report_row.addWidget(self.open_report_btn)

        diag_layout.addLayout(report_row)

        right_layout.addWidget(diag_box, 1)
        splitter.addWidget(right)

        # splitter 初始比例 60:40（左:右）
        splitter.setSizes([720, 480])
        splitter.setStretchFactor(0, 6)
        splitter.setStretchFactor(1, 4)

        root.addWidget(splitter, 1)

    def _build_step_card(
        self, idx: int, name: str, description: str = ""
    ) -> QFrame:
        card = QFrame()
        card.setObjectName(f"step_card_{idx}")
        card.setStyleSheet(STEP_STYLE_PENDING)
        if description:
            card.setToolTip(description)

        layout = QHBoxLayout(card)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(10)

        # 步骤编号徽章
        badge = QLabel(f"{idx}")
        badge.setFixedSize(28, 28)
        badge.setAlignment(Qt.AlignCenter)
        badge.setStyleSheet(
            "background: #374151; border-radius: 14px; color: #f3f4f6; "
            "font-weight: 700; font-size: 12px;"
        )
        layout.addWidget(badge)

        # 步骤名 + 状态（竖排）
        text_col = QVBoxLayout()
        text_col.setSpacing(0)
        title = QLabel(name)
        title.setStyleSheet("font-weight: 600; font-size: 13px;")
        if description:
            title.setToolTip(description)
        text_col.addWidget(title)

        status_label = QLabel("⏳ 待运行")
        status_label.setObjectName(f"step_status_{idx}")
        status_label.setStyleSheet("color: #6b7280; font-size: 11px;")
        text_col.addWidget(status_label)

        layout.addLayout(text_col, 1)

        self._step_cards.append(
            {
                "frame": card,
                "title": title,
                "status": status_label,
                "key": getattr(self, "_building_step_key", ""),
            }
        )
        return card

    def _rebuild_step_cards(self, specs: list[PipelineStepSpec] | None = None) -> None:
        """按步骤注册表重建卡片；插件式新增/删除步骤后界面自动跟随。"""
        layout = getattr(self, "_flow_layout", None)
        if layout is None:
            return
        current = list(specs) if specs is not None else get_pipeline_steps()
        self._step_specs = current
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._step_cards = []
        for i, spec in enumerate(current):
            self._building_step_key = spec.key
            card = self._build_step_card(i, spec.name, spec.description)
            layout.addWidget(card)
            if i < len(current) - 1:
                arrow = QLabel(" ↓")
                arrow.setAlignment(Qt.AlignCenter)
                arrow.setStyleSheet("color: #4b5563; font-size: 11px;")
                layout.addWidget(arrow)
        layout.addStretch(1)
        self._building_step_key = ""
        if hasattr(self, "progress_bar"):
            self.progress_bar.setRange(0, max(1, len(current) - 1))
            self.progress_bar.setValue(0)
        if hasattr(self, "_subtitle_label"):
            self._subtitle_label.setText(
                f"{len(current)} 步自动编排 · 每步拦截给出应对方案"
            )

    def _sync_step_specs(self) -> bool:
        """注册表与界面不一致时重建卡片；返回是否重建。"""
        specs = get_pipeline_steps()
        current = [spec for spec in self._step_specs]
        if specs == current:
            return False
        self._rebuild_step_cards(specs)
        return True

    def _parse_limit(
        self, text: str, label: str
    ) -> float | None:
        raw = str(text or "").strip()
        if not raw:
            return None
        try:
            value = float(raw)
        except ValueError as exc:
            raise ValueError(f"{label} 不是数字：{raw}") from exc
        if value < 0:
            raise ValueError(f"{label} 不能为负数：{raw}")
        return value

    # ─── 按钮回调 ──────────────────────────────────

    def _on_fill_symbol(self) -> None:
        sym = self.symbols_picker.currentText().strip()
        if sym:
            current = self.symbols_edit.text().strip()
            if current:
                self.symbols_edit.setText(f"{current},{sym}")
            else:
                self.symbols_edit.setText(sym)

    def _on_run(self) -> None:
        if self._running:
            return

        symbols_str = self.symbols_edit.text().strip()
        if not symbols_str:
            QMessageBox.warning(self, "参数缺失", "请至少填写一个品种（如 fu0）")
            return

        symbols = [s.strip() for s in symbols_str.split(",") if s.strip()]
        try:
            margin_limit = self._parse_limit(
                self.margin_limit_edit.text(), "组合保证金上限"
            )
            heat_limit = self._parse_limit(
                self.heat_limit_edit.text(), "组合热度上限"
            )
            daily_limit = self._parse_limit(
                self.daily_loss_edit.text(), "组合日亏上限"
            )
        except ValueError as exc:
            QMessageBox.warning(self, "参数错误", str(exc))
            return

        cfg = PipelineConfig(
            engine=self.engine_combo.currentData(),
            symbols=symbols,
            timeframe=self.period_combo.currentData(),
            rollover=self.rollover_cb.isChecked(),
            reset_factory=self.reset_factory_cb.isChecked(),
            max_trials=self.trials_spin.value(),
            pbo_soft_passes_dsr=self.pbo_soft_cb.isChecked(),
            skip_factor_mining=self.skip_factor_cb.isChecked(),
            per_symbol_overrides=self._filter_overrides_from_ui(),
            portfolio_margin_limit_pct=margin_limit,
            portfolio_heat_limit_pct=heat_limit,
            portfolio_daily_loss_limit=daily_limit,
        )

        # 插件式步骤可能在页面创建后才注册：运行前同步卡片
        self._sync_step_specs()
        self._reset_step_cards()
        self.diagnosis_text.clear()
        self.report_label.setText("")
        self.open_report_btn.setEnabled(False)
        self.progress_bar.setValue(0)
        self._running = True
        self.run_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.stop_btn.setText("⏹ 停止")

        pipe = OptimizationPipeline(cfg)
        self._pipeline = pipe

        def _work() -> None:
            try:
                def on_progress(idx: int, status: str, msg: str) -> None:
                    name = (
                        pipe.step_specs[idx].name
                        if 0 <= idx < len(pipe.step_specs)
                        else msg
                    )
                    self.sig_step.emit(idx, status, name)

                report = pipe.run(progress=on_progress)
                self.sig_done.emit(report)
            except Exception as exc:  # noqa: BLE001
                logger.exception("Pipeline 运行失败")
                self.sig_step.emit(0, "blocked", f"异常: {exc}")
                self.sig_done.emit(
                    {
                        "steps": [],
                        "cancelled": False,
                        "diagnosis": [
                            {
                                "item": "Pipeline 运行异常",
                                "current": str(exc),
                                "threshold": "—",
                                "severity": "block",
                                "suggestion": "查看日志定位异常；已完成的步骤文件保留",
                            }
                        ],
                        "final": {},
                    }
                )

        threading.Thread(target=_work, name="QtPipeline", daemon=True).start()

    def _on_stop(self) -> None:
        pipe = self._pipeline
        if not self._running or pipe is None:
            self.context.emit_log("当前没有正在运行的全流程")
            return
        pipe.request_cancel()
        self.stop_btn.setEnabled(False)
        self.stop_btn.setText("⏹ 正在停止...")
        self.context.emit_log("已请求停止全流程，等待当前计算安全退出...")

    # ─── 信号槽 ─────────────────────────────────────

    def _on_step_update(self, idx: int, status: str, name: str) -> None:
        if idx < 0 or idx >= len(self._step_cards):
            return
        card = self._step_cards[idx]
        frame = card["frame"]
        status_label = card["status"]

        frame.setStyleSheet(STEP_STYLE_STATUS.get(status, STEP_STYLE_PENDING))
        status_label.setText(STEP_LABEL_STATUS.get(status, status))
        self.progress_bar.setValue(idx)

    def _on_pipeline_done(self, report: dict) -> None:
        self._running = False
        self._pipeline = None
        self.run_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.stop_btn.setText("⏹ 停止")

        steps = report.get("steps") or []
        last_completed = 0
        for s in steps:
            idx = int(s.get("idx", 0))
            if idx >= len(self._step_cards):
                continue
            card = self._step_cards[idx]
            frame = card["frame"]
            status_label = card["status"]
            status = str(s.get("status", "pending"))

            frame.setStyleSheet(STEP_STYLE_STATUS.get(status, STEP_STYLE_PENDING))
            if status == "blocked":
                status_label.setText(f"❌ {str(s.get('error', ''))[:50]}")
            elif status == "running":
                status_label.setText("🔄 运行中")
            else:
                status_label.setText(STEP_LABEL_STATUS.get(status, status))
            if status in ("done", "blocked", "skipped"):
                last_completed = max(last_completed, idx)
        self.progress_bar.setValue(last_completed)

        diagnosis = report.get("diagnosis") or []
        self._fill_diagnosis(diagnosis)

        final = report.get("final") or {}
        report_path = final.get("report_path", "")
        if report_path:
            self.report_label.setText(f"📄 报告: {report_path}")
            self.open_report_btn.setEnabled(True)
            self._last_report_path = report_path

        applied = final.get("per_symbol_applied", {})
        if applied:
            lines = []
            for sym, verdict in applied.items():
                icon = "✅" if not str(verdict).startswith("keep") else "⏸"
                lines.append(f"{icon} {sym}: {verdict}")
            self.context.emit_log("per_symbol 应用结果: " + ", ".join(lines))

    def _fill_diagnosis(self, diagnosis: list[dict]) -> None:
        if not diagnosis:
            self.diagnosis_text.setPlainText("（无诊断信息）")
            return

        lines = []
        for d in diagnosis:
            sev = d.get("severity", "")
            icon = {"block": "🔴", "warn": "🟡", "info": "🔵"}.get(sev, "⚪")
            item = d.get("item", "")
            current = d.get("current", "")
            threshold = d.get("threshold", "")
            suggestion = d.get("suggestion", "")

            lines.append(f"{icon} {item}: {current}")
            if threshold and threshold != "—":
                lines.append(f"   门槛: {threshold}")
            if suggestion:
                lines.append(f"   💡 {suggestion}")
            lines.append("")

        self.diagnosis_text.setPlainText("\n".join(lines))

    def _on_open_report(self) -> None:
        path = getattr(self, "_last_report_path", "")
        if path and Path(path).exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).resolve())))
        else:
            QMessageBox.warning(self, "报告不存在", "报告文件未找到。")

    def _reset_step_cards(self) -> None:
        for card in self._step_cards:
            card["frame"].setStyleSheet(STEP_STYLE_PENDING)
            card["status"].setText("⏳ 待运行")
