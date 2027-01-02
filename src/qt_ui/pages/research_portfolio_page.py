"""组合回测独立页面：腿级 Portfolio Backtest + ML 因子组合 Walk-forward。

Tab 1 — 组合回测：多品种/多腿，跑单品种后按 portfolio.py 合成。
Tab 2 — ML 因子组合：选因子 → 算权重 → Walk-forward 训练/测试集对照。

复用模式：threading.Thread 后台线程 + bridge.task_done 回主线程；与历史回测页一致。
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.models.catalog import (
    period_combo,
    read_period,
    universe_products,
)
from src.qt_ui.widgets.dialogs import wrap_slot

__all__ = ["PortfolioBacktestPage"]


# ═══════════════════════════════════════════════════════════════════
# 公共工具：符号列表、策略引擎列表、格式化输出
# ═══════════════════════════════════════════════════════════════════

SYMBOLS = ["TA0", "HC0", "AU0", "RB0", "RU0", "M0", "Y0", "MA0", "SR0", "CF0"]
WEIGHT_MODES = [
    ("等权 equal", "equal"),
    ("波动率倒数 inverse_vol", "inverse_vol"),
    ("风险预算 risk_budget", "risk_budget"),
    ("固定上限 fixed", "fixed"),
    ("共享保证金池 vn.py 风格 shared", "shared"),
]


def _fmt_num(v: float | int, *, signed: bool = False) -> str:
    if isinstance(v, bool):
        return "是" if v else "否"
    if isinstance(v, int):
        prefix = "+" if signed and v > 0 else ""
        return f"{prefix}{v:,}"
    try:
        v = float(v)
    except (TypeError, ValueError):
        return str(v)
    if abs(v) >= 100:
        prefix = "+" if signed and v > 0 else ""
        return f"{prefix}{v:,.0f}"
    if abs(v) >= 1:
        prefix = "+" if signed and v > 0 else ""
        return f"{prefix}{v:,.2f}"
    return f"{v:.4f}"


class _HeatmapTable(QTableWidget):
    """可复用的相关性热力图组件。

    蓝-白-红发散配色（类 seaborn diverging），黑白文字自适应。
    """

    # 发散色阶：正相关 → 红，负相关 → 蓝，0 附近 → 白
    # 每格同时设置背景 + 前景文字颜色（深色背景用白字，浅色背景用深字）
    RED_HIGH   = (200,  30,  40)   # corr=+1.0 最深红
    RED_MID    = (245, 140, 140)   # corr=+0.5 正相关 中红
    WHITE      = (255, 255, 255)   # corr≈0 纯白
    BLUE_MID   = (140, 170, 230)   # corr=-0.5 负相关 中蓝
    BLUE_HIGH  = ( 40,  60, 180)   # corr=-1.0 最深蓝
    DIAG       = (235, 235, 235)   # 对角线浅灰

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setEditTriggers(QTableWidget.NoEditTriggers)
        self.setSelectionMode(QTableWidget.NoSelection)
        self.setFocusPolicy(Qt.NoFocus)
        self.horizontalHeader().setStretchLastSection(True)
        self.verticalHeader().setDefaultSectionSize(38)
        self.horizontalHeader().setDefaultSectionSize(72)
        self.verticalHeader().hide()
        self.setFont(QFont("Consolas", 9))
        # 整个表格的文字色默认深灰（浅色格的前景会被覆盖）
        self.setStyleSheet("QTableWidget { gridline-color:#ddd; }")

    @staticmethod
    def _lerp(a: tuple, b: tuple, t: float) -> QColor:
        return QColor(
            int(a[0] + (b[0] - a[0]) * t),
            int(a[1] + (b[1] - a[1]) * t),
            int(a[2] + (b[2] - a[2]) * t),
        )

    @staticmethod
    def _text_color(bg: QColor) -> QColor:
        """根据背景亮度自适应前景（深色格用白字，浅色格用深灰字）。"""
        # Perceived luminance formula
        lum = 0.299 * bg.red() + 0.587 * bg.green() + 0.114 * bg.blue()
        return QColor(255, 255, 255) if lum < 140 else QColor(40, 40, 40)

    def _color_for(self, val: float) -> QColor:
        """把 [-1, +1] 相关系数映射到发散色阶。"""
        v = max(-1.0, min(1.0, val))
        if v >= 0:
            # 0 → WHITE, +1 → RED_HIGH
            mid = 0.5
            if v <= mid:
                t = v / mid
                return self._lerp(self.WHITE, self.RED_MID, t)
            else:
                t = (v - mid) / (1.0 - mid)
                return self._lerp(self.RED_MID, self.RED_HIGH, t)
        else:
            mid = -0.5
            if v >= mid:
                t = (v - mid) / (0.0 - mid)
                return self._lerp(self.WHITE, self.BLUE_MID, t)
            else:
                t = (v - (-1.0)) / (mid - (-1.0))
                return self._lerp(self.BLUE_HIGH, self.BLUE_MID, t)

    def set_matrix(self, matrix: pd.DataFrame, title: str = "") -> None:
        labels = list(matrix.columns)
        n = len(labels)
        self.setRowCount(n)
        self.setColumnCount(n)
        self.setHorizontalHeaderLabels(labels)

        for i, label_i in enumerate(labels):
            for j, label_j in enumerate(labels):
                val = float(matrix.iloc[i, j])
                item = QTableWidgetItem(f"{val:+.2f}")
                item.setTextAlignment(Qt.AlignCenter)

                if i == j:
                    bg = QColor(*self.DIAG)
                else:
                    bg = self._color_for(val)

                item.setBackground(bg)
                item.setForeground(self._text_color(bg))

                # |corr| ≥ 0.7 加粗
                if abs(val) >= 0.7 and i != j:
                    f = item.font()
                    f.setBold(True)
                    item.setFont(f)

                self.setItem(i, j, item)

        self.resizeColumnsToContents()


def _corr_matrix_from_pairs(corr_pairs: list[dict], symbols: list[str]) -> pd.DataFrame:
    """把 portfolio.py 输出的 correlation_pairs 列表重建为 DataFrame 矩阵。"""
    n = len(symbols)
    m = pd.DataFrame(np.eye(n), index=symbols, columns=symbols)
    for cp in corr_pairs:
        a, b, v = cp["a"], cp["b"], cp["value"]
        if a in m.index and b in m.columns:
            m.at[a, b] = v
            m.at[b, a] = v
    return m


def _build_heatmap_dialog(
    parent: QWidget,
    strategy_matrix: pd.DataFrame,
    *,
    strategy_title: str,
    price_matrix: pd.DataFrame | None = None,
    price_title: str = "品种价格日收益相关",
) -> QDialog:
    """构建热力图弹窗。

    - strategy_matrix 必需：策略（腿级或因子）日收益相关矩阵
    - price_matrix 可选：品种价格日收益相关矩阵。传入则弹窗用 QTabWidget 双 tab，
      两 tab 对照看「策略层面分散化」vs「品种本身产业链联动」。
    """
    all_cols = list(strategy_matrix.columns)
    if price_matrix is not None:
        all_cols = all_cols + list(price_matrix.columns)
    n_max = max(len(set(all_cols)), 2)
    dlg = QDialog(parent)
    dlg.setWindowTitle("📊 相关性热力图")
    dlg.resize(max(520, 100 * n_max + 160),
               max(420, 70 * n_max + 200))

    layout = QVBoxLayout(dlg)

    if price_matrix is not None:
        tabs = QTabWidget()

        # Tab 1：策略收益相关
        tab1 = QWidget()
        v1 = QVBoxLayout(tab1)
        ht1 = _HeatmapTable()
        ht1.set_matrix(strategy_matrix)
        ht1.resizeColumnsToContents()
        v1.addWidget(ht1, 1)
        leg1 = QLabel(
            "🔵 -1.0 负相关  ⚪ 0  🔴 +1.0 正相关   ▫ 对角线灰色\n"
            "口径：腿策略日收益 / 因子 rank 日收益相关（组合层面分散化）"
        )
        leg1.setStyleSheet("color:#555; font-size:11px; padding:2px 6px;")
        leg1.setWordWrap(True)
        v1.addWidget(leg1)
        tabs.addTab(tab1, f"🧮 {strategy_title}")

        # Tab 2：品种价格相关
        tab2 = QWidget()
        v2 = QVBoxLayout(tab2)
        ht2 = _HeatmapTable()
        ht2.set_matrix(price_matrix)
        ht2.resizeColumnsToContents()
        v2.addWidget(ht2, 1)
        leg2 = QLabel(
            "🔵 -1.0 负相关  ⚪ 0  🔴 +1.0 正相关   ▫ 对角线灰色\n"
            "口径：品种日收盘价收益率相关（产业链联动程度）"
        )
        leg2.setStyleSheet("color:#555; font-size:11px; padding:2px 6px;")
        leg2.setWordWrap(True)
        v2.addWidget(leg2)
        tabs.addTab(tab2, f"🛢 {price_title}")

        layout.addWidget(tabs, 1)
    else:
        # 单 tab 降级（FactorComboTab 没有多品种）
        header = QLabel(strategy_title)
        header.setStyleSheet("font-size:13px; font-weight:bold; padding:6px;")
        layout.addWidget(header)
        ht = _HeatmapTable()
        ht.set_matrix(strategy_matrix)
        ht.resizeColumnsToContents()
        layout.addWidget(ht, 1)
        legend = QLabel(
            "🔵 -1.0 负相关  ⚪ 0  🔴 +1.0 正相关   ▫ 对角线灰色\n"
            "口径：因子 rank 日收益相关（因子同质度）"
        )
        legend.setStyleSheet("color:#555; font-size:11px; padding:2px 6px;")
        legend.setWordWrap(True)
        layout.addWidget(legend)

    btns = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Close)
    btns.button(QDialogButtonBox.Save).setText("💾 保存为图片")
    btns.rejected.connect(dlg.reject)

    def _save() -> None:
        default_path = str(ROOT / "data" / f"heatmap_{pd.Timestamp.now().strftime('%Y%m%d_%H%M%S')}.png")
        path, _ = QFileDialog.getSaveFileName(
            dlg, "保存热力图为图片", default_path, "PNG 文件 (*.png);;所有文件 (*)"
        )
        if not path:
            return
        pixmap = dlg.grab()
        if not pixmap.save(path, "PNG"):
            QMessageBox.critical(dlg, "保存失败", f"无法保存到:\n{path}")
        else:
            QMessageBox.information(dlg, "保存成功", f"热力图已保存:\n{path}")

    btns.button(QDialogButtonBox.Save).clicked.connect(_save)
    layout.addWidget(btns)

    return dlg


# ═══════════════════════════════════════════════════════════════════
# Tab 1：腿级组合回测
# ═══════════════════════════════════════════════════════════════════

class _LegCard(QWidget):
    """列表里的一条腿：symbol / engine / timeframe / weight，纯控件行（标题由表头提供）。"""

    COL_WIDTHS = (80, 120, 130, 80, 32)  # symbol / engine / period / weight / remove

    def __init__(self, context: AppContext, remove_cb, index: int) -> None:
        super().__init__()
        self.context = context
        self._remove = remove_cb
        self._index = index

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(8)

        self.symbol = QComboBox()
        self.symbol.addItems(SYMBOLS)
        self.symbol.setCurrentText("TA0" if index == 0 else ("HC0" if index == 1 else "AU0"))
        self.symbol.setFixedWidth(self.COL_WIDTHS[0])
        row.addWidget(self.symbol)

        self.engine = QComboBox()
        self.engine.setEditable(True)
        self.engine.addItems(
            ["dual_ma", "bollinger", "expr_rule", "multi_factor", "donchian"]
        )
        self.engine.setCurrentText("dual_ma")
        self.engine.setFixedWidth(self.COL_WIDTHS[1])
        row.addWidget(self.engine)

        self.period_combo = period_combo("15")
        self.period_combo.setFixedWidth(self.COL_WIDTHS[2])
        row.addWidget(self.period_combo)

        self.weight_pct = QDoubleSpinBox()
        self.weight_pct.setRange(0.0, 100.0)
        self.weight_pct.setValue(0.0)  # 0 表示让权重模式自动分配
        self.weight_pct.setSuffix("%")
        self.weight_pct.setFixedWidth(self.COL_WIDTHS[3])
        row.addWidget(self.weight_pct)

        self.remove_btn = QPushButton("✕")
        self.remove_btn.setFixedWidth(self.COL_WIDTHS[4])
        self.remove_btn.clicked.connect(lambda: self._remove(self))
        row.addWidget(self.remove_btn)

        row.addStretch(1)

    def data(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol.currentText().strip(),
            "engine": self.engine.currentText().strip() or "dual_ma",
            "timeframe": read_period(self.period_combo),
            "weight": self.weight_pct.value() / 100.0,
        }


class PortfolioTab(QWidget):
    """Tab 1：腿级组合回测。"""

    def __init__(self, context: AppContext, window: QWidget | None) -> None:
        super().__init__()
        self.context = context
        self.window = window
        self._legs: list[_LegCard] = []
        self._running = False
        self._corr_matrix: pd.DataFrame | None = None  # 腿策略收益相关
        self._price_corr_matrix: pd.DataFrame | None = None  # 品种价格日收益相关

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        # ── 左栏：配置项（与历史回测页对齐） ──
        left = QScrollArea()
        left.setWidgetResizable(True)
        left.setFrameShape(QFrame.NoFrame)
        left.setMinimumWidth(380)
        left_content = QWidget()
        layout = QVBoxLayout(left_content)
        layout.setContentsMargins(16, 8, 8, 8)
        layout.setSpacing(10)

        # ── 腿配置区 ──
        leg_box = QGroupBox("腿配置（可添加多条腿，各腿独立跑单品种回测后合成组合）")
        leg_layout = QVBoxLayout(leg_box)

        btn_row = QHBoxLayout()
        self.add_btn = QPushButton("+ 添加腿")
        self.add_btn.clicked.connect(self._add_leg)
        btn_row.addWidget(self.add_btn)

        self.suggest_btn = QPushButton("推荐 TA0+HC0 等权")
        self.suggest_btn.clicked.connect(self._suggest_ta0_hc0)
        btn_row.addWidget(self.suggest_btn)

        btn_row.addStretch(1)
        leg_layout.addLayout(btn_row)

        # ── 表头（与 _LegCard 控件列宽对齐） ──
        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 2, 0, 2)
        header_row.setSpacing(8)
        header_labels = ["合约", "引擎", "周期", "权重", ""]
        for label_text, width in zip(header_labels, _LegCard.COL_WIDTHS):
            lbl = QLabel(label_text)
            lbl.setFixedWidth(width)
            lbl.setStyleSheet("font-weight:bold; color:#333; padding:2px 0;")
            header_row.addWidget(lbl)
        header_row.addStretch(1)
        leg_layout.addLayout(header_row)

        self.legs_container = QWidget()
        self.legs_layout = QVBoxLayout(self.legs_container)
        self.legs_layout.setContentsMargins(0, 0, 0, 0)
        leg_layout.addWidget(self.legs_container)

        layout.addWidget(leg_box)

        # ── 全局参数（Grid 2 列布局，避免单行挤压） ──
        param_box = QGroupBox("组合参数 & 风控")
        pl = QGridLayout(param_box)
        pl.setHorizontalSpacing(10)
        pl.setVerticalSpacing(8)

        # 第一行
        pl.addWidget(QLabel("初始资金"), 0, 0)
        self.capital = QLineEdit("1000000")
        self.capital.setFixedWidth(110)
        pl.addWidget(self.capital, 0, 1)

        pl.addWidget(QLabel("权重模式"), 0, 2)
        self.weight_mode = QComboBox()
        for label, val in WEIGHT_MODES:
            self.weight_mode.addItem(label, val)
        pl.addWidget(self.weight_mode, 0, 3)

        # 第二行
        pl.addWidget(QLabel("保证金上限 %"), 1, 0)
        self.margin_cap = QSpinBox()
        self.margin_cap.setRange(10, 100)
        self.margin_cap.setValue(80)
        pl.addWidget(self.margin_cap, 1, 1)

        pl.addWidget(QLabel("日亏限额"), 1, 2)
        self.daily_loss = QLineEdit("0")
        self.daily_loss.setFixedWidth(90)
        pl.addWidget(self.daily_loss, 1, 3)

        # 第三行 — 实盘模拟开关
        self.live_sim = QCheckBox("📡 实盘模拟")
        self.live_sim.setToolTip("勾选后自动切到 shared 权重模式，用共享保证金池逐腿调仓模拟实盘")
        self.live_sim.toggled.connect(self._on_live_sim_toggled)
        pl.addWidget(self.live_sim, 2, 0, 1, 4)

        # 第四行 — 主力换月开关
        self.rollover = QCheckBox("🔄 按主力合约换月连续回测")
        self.rollover.setToolTip(
            "勾选则强制主力换月跑（跨多个主力合约分段）；"
            "不勾选则按合约符号自动判断——如 lh0/au0/主力连续 会自动换月，具体合约 lh2703 固定跑"
        )
        pl.addWidget(self.rollover, 3, 0, 1, 4)

        pl.setColumnStretch(1, 1)
        pl.setColumnStretch(3, 1)
        layout.addWidget(param_box)

        # ── 风控概览（实时根据参数更新） ──
        self.risk_summary = QLabel()
        self.risk_summary.setStyleSheet(
            "color:#666; font-size:11px; padding:2px 6px; background:#f5f5f5; border-radius:3px;"
        )
        self._refresh_risk_summary()
        self.capital.textChanged.connect(lambda _: self._refresh_risk_summary())
        self.weight_mode.currentIndexChanged.connect(lambda _: self._refresh_risk_summary())
        self.margin_cap.valueChanged.connect(lambda _: self._refresh_risk_summary())
        self.daily_loss.textChanged.connect(lambda _: self._refresh_risk_summary())
        self.live_sim.toggled.connect(lambda _: self._refresh_risk_summary())
        layout.addWidget(self.risk_summary)

        # ── 执行按钮 ──
        run_row = QHBoxLayout()
        self.run_btn = QPushButton("▶ 运行组合回测")
        self.run_btn.setStyleSheet("font-weight:bold; padding:6px 16px;")
        self.run_btn.clicked.connect(self._run)
        run_row.addWidget(self.run_btn)

        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._cancel)
        run_row.addWidget(self.cancel_btn)

        self.heatmap_btn = QPushButton("📊 热力图")
        self.heatmap_btn.setEnabled(False)
        self.heatmap_btn.setToolTip("组合回测完成后可点击查看腿权益相关性热力图")
        self.heatmap_btn.clicked.connect(self._on_show_heatmap)
        run_row.addWidget(self.heatmap_btn)

        self.save_btn = QPushButton("💾 保存策略")
        self.save_btn.clicked.connect(self._save_strategy)
        run_row.addWidget(self.save_btn)

        self.load_btn = QPushButton("📂 加载策略")
        self.load_btn.clicked.connect(self._load_strategy)
        run_row.addWidget(self.load_btn)

        run_row.addStretch(1)
        layout.addLayout(run_row)

        # ── 结果输出（仅文本，热力图通过独立弹窗查看） ──
        result_box = QGroupBox("回测结果")
        rb_layout = QVBoxLayout(result_box)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setMinimumHeight(280)
        rb_layout.addWidget(self.output, 1)

        # ── 左栏收尾 + 用 QSplitter 组合左右分栏（用户可拖动中间分隔线） ──
        layout.addStretch(1)
        left.setWidget(left_content)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(left)
        splitter.addWidget(result_box)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([480, 720])
        root.addWidget(splitter, 1)

        # 默认加两条腿
        self._add_leg()
        self._add_leg()
        self._suggest_ta0_hc0()
        self._setup_page_state()

    def _setup_page_state(self) -> None:
        """记住组合参数和每条腿的合约/引擎/周期/权重，重启不用重配。"""
        from src.qt_ui.page_state import PageState

        self._page_state = PageState(
            self.context,
            "research_portfolio_tab",
            extra=lambda: {"legs": [card.data() for card in self._legs]},
        )
        for key, widget in (
            ("capital", self.capital),
            ("weight_mode", self.weight_mode),
            ("margin_cap", self.margin_cap),
            ("daily_loss", self.daily_loss),
            ("live_sim", self.live_sim),
            ("rollover", self.rollover),
        ):
            self._page_state.bind(key, widget)
        state = self._page_state.restore()
        saved_legs = state.get("legs")
        if isinstance(saved_legs, list) and saved_legs:
            self._restore_legs(saved_legs)

    def _restore_legs(self, legs: list[dict[str, Any]]) -> None:
        for card in list(self._legs):
            self._legs.remove(card)
            card.setParent(None)
            card.deleteLater()
        for item in legs:
            if not isinstance(item, dict):
                continue
            self._add_leg()
            card = self._legs[-1]
            symbol = str(item.get("symbol") or "").strip()
            if symbol:
                card.symbol.setCurrentText(symbol)
            engine = str(item.get("engine") or "").strip()
            if engine:
                card.engine.setCurrentText(engine)
            period = str(item.get("timeframe") or "").strip()
            if period:
                card.period_combo.setCurrentText(period)
            try:
                card.weight_pct.setValue(float(item.get("weight") or 0.0) * 100.0)
            except (TypeError, ValueError):
                card.weight_pct.setValue(0.0)

    def _add_leg(self) -> None:
        idx = len(self._legs)
        card = _LegCard(self.context, self._remove_leg, idx)
        self._legs.append(card)
        self.legs_layout.addWidget(card)
        state = getattr(self, "_page_state", None)
        if state is not None:
            for signal in (
                card.symbol.currentTextChanged,
                card.engine.currentTextChanged,
                card.period_combo.currentTextChanged,
                card.weight_pct.valueChanged,
            ):
                signal.connect(lambda *_args: state.touch())

    def _remove_leg(self, card: _LegCard) -> None:
        if len(self._legs) <= 1:
            QMessageBox.information(self, "提示", "至少保留一条腿")
            return
        self._legs.remove(card)
        card.setParent(None)
        card.deleteLater()
        state = getattr(self, "_page_state", None)
        if state is not None:
            state.touch()

    def _suggest_ta0_hc0(self) -> None:
        while len(self._legs) < 2:
            self._add_leg()
        self._legs[0].symbol.setCurrentText("TA0")
        self._legs[0].engine.setCurrentText("dual_ma")
        self._legs[0].weight_pct.setValue(50.0)
        self._legs[1].symbol.setCurrentText("HC0")
        self._legs[1].engine.setCurrentText("dual_ma")
        self._legs[1].weight_pct.setValue(50.0)

    def _on_live_sim_toggled(self, checked: bool) -> None:
        """实盘模拟开关 — 自动切到 shared 权重模式。"""
        if checked:
            idx = self.weight_mode.findData("shared")
            if idx >= 0:
                self.weight_mode.setCurrentIndex(idx)
        else:
            # 切回等权
            idx = self.weight_mode.findData("equal")
            if idx >= 0:
                self.weight_mode.setCurrentIndex(idx)

    def _refresh_risk_summary(self) -> None:
        """实时更新风控概览 label。"""
        try:
            capital = float(self.capital.text().replace(",", ""))
        except ValueError:
            capital = 0.0
        mode_label = self.weight_mode.currentText()
        margin = self.margin_cap.value()
        try:
            dloss = float(self.daily_loss.text().replace(",", ""))
        except ValueError:
            dloss = 0.0
        legs = len(self._legs) if hasattr(self, "_legs") else 0
        sim = "📡 实盘模拟" if self.live_sim.isChecked() else "📜 历史回测"

        self.risk_summary.setText(
            f"🛡 风控概览  |  {sim}  |  资金 {capital:,.0f}  |  "
            f"{mode_label}  |  保证金上限 {margin}%  |  "
            f"日亏限额 {dloss:,.0f}  |  {legs} 条腿"
        )

    @wrap_slot
    def _run(self) -> None:
        if self._running:
            return
        legs_cfg = [c.data() for c in self._legs]
        symbols = [leg["symbol"] for leg in legs_cfg]
        if not symbols:
            QMessageBox.warning(self, "提示", "请先添加腿")
            return

        self._running = True
        self.run_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.output.clear()
        sim_tag = "📡 实盘模拟" if self.live_sim.isChecked() else "📜 历史回测"
        self.output.appendPlainText(f"[启动] {sim_tag} 组合回测 {symbols} ...")

        mode = self.weight_mode.currentData()
        capital = float(self.capital.text().replace(",", ""))
        margin_cap = self.margin_cap.value()
        daily_loss = float(self.daily_loss.text().replace(",", "")) if self.daily_loss.text().strip() else 0.0

        t = threading.Thread(
            target=self._work,
            args=(legs_cfg, capital, mode, margin_cap, daily_loss),
            name="PortfolioBacktest",
            daemon=True,
        )
        t.start()

    def _cancel(self) -> None:
        self.output.appendPlainText("[取消] 已请求取消，等待当前腿完成...")
        self._running = False

    def _inject_corr_heatmap(
        self,
        symbols: list[str],
        strategy_matrix: pd.DataFrame,
        price_matrix: pd.DataFrame | None = None,
    ) -> None:
        """缓存热力图数据（策略收益相关 + 品种价格相关）并启用弹窗按钮。"""
        self._corr_matrix = strategy_matrix
        self._price_corr_matrix = price_matrix
        self.heatmap_btn.setEnabled(True)
        extra = " + 品种价格相关" if price_matrix is not None else ""
        self.heatmap_btn.setToolTip(
            f"相关性热力图（{len(symbols)} 条腿{extra}）— 点击弹出独立窗口"
        )

    def _on_show_heatmap(self) -> None:
        """弹窗显示相关性热力图（双 tab：策略/品种）。"""
        if self._corr_matrix is None:
            QMessageBox.information(self, "提示", "暂无热力图数据")
            return
        dlg = _build_heatmap_dialog(
            self,
            self._corr_matrix,
            strategy_title="腿策略日收益相关",
            price_matrix=self._price_corr_matrix,
            price_title="品种价格日收益相关",
        )
        dlg.exec()

    def _collect_strategy(self) -> dict:
        """收集 Tab 1 当前配置为可序列化 dict。"""
        legs = []
        for card in self._legs:
            d = card.data()
            legs.append({
                "symbol": d["symbol"],
                "engine": d["engine"],
                "weight_pct": round(d["weight"] * 100, 2),
            })
        return {
            "kind": "portfolio_tab",
            "version": 60,
            "capital": float(self.capital.text().replace(",", "")),
            "weight_mode": self.weight_mode.currentData(),
            "margin_cap_pct": self.margin_cap.value(),
            "daily_loss_limit": float(self.daily_loss.text().replace(",", "")) if self.daily_loss.text().strip() else 0.0,
            "live_sim": self.live_sim.isChecked(),
            "legs": legs,
        }

    def _apply_strategy(self, cfg: dict) -> None:
        """把 YAML 配置反序列化到 Tab 1 控件。"""
        # 资金
        self.capital.setText(f"{int(cfg.get('capital', 1_000_000))}")
        # 权重模式
        mode_val = cfg.get("weight_mode", "equal")
        idx = self.weight_mode.findData(mode_val)
        if idx >= 0:
            self.weight_mode.setCurrentIndex(idx)
        # 实盘模拟开关
        self.live_sim.setChecked(bool(cfg.get("live_sim", False)))
        # 风控
        self.margin_cap.setValue(cfg.get("margin_cap_pct", 80))
        self.daily_loss.setText(str(int(cfg.get("daily_loss_limit", 0))))
        # 腿
        target = cfg.get("legs", [])
        while len(self._legs) > len(target):
            self._remove_leg(self._legs[-1])
        while len(self._legs) < len(target):
            self._add_leg()
        for card, lcfg in zip(self._legs, target):
            if "symbol" in lcfg:
                card.symbol.setCurrentText(lcfg["symbol"])
            if "engine" in lcfg:
                card.engine.setCurrentText(lcfg["engine"])
            if "weight_pct" in lcfg:
                card.weight_pct.setValue(float(lcfg["weight_pct"]))

    def _save_strategy(self) -> None:
        default_path = str(ROOT / "data" / "portfolio_tab.yaml")
        path, _ = QFileDialog.getSaveFileName(
            self, "保存组合策略", default_path, "YAML 文件 (*.yaml *.yml);;所有文件 (*)"
        )
        if not path:
            return
        cfg = self._collect_strategy()
        try:
            with open(path, "w", encoding="utf-8") as f:
                yaml.dump(cfg, f, allow_unicode=True, default_flow_style=False, sort_keys=False)
            QMessageBox.information(self, "保存成功", f"策略已保存到:\n{path}")
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", str(exc))

    def _load_strategy(self) -> None:
        default_dir = str(ROOT / "data")
        path, _ = QFileDialog.getOpenFileName(
            self, "加载组合策略", default_dir, "YAML 文件 (*.yaml *.yml);;所有文件 (*)"
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                cfg = yaml.safe_load(f)
        except Exception as exc:
            QMessageBox.critical(self, "加载失败", str(exc))
            return
        if not cfg or cfg.get("kind") != "portfolio_tab":
            QMessageBox.warning(self, "格式不符", "文件不是 Tab 1 组合策略格式（kind=portfolio_tab）")
            return
        try:
            self._apply_strategy(cfg)
        except Exception as exc:
            QMessageBox.critical(self, "应用失败", f"反序列化控件时出错:\n{exc}")
            return
        self.output.clear()
        self.output.appendPlainText(f"[加载] 已加载策略: {path}")
        # 清除旧热力图数据（与新配置不匹配）
        self._corr_matrix = None
        self._price_corr_matrix = None
        self.heatmap_btn.setEnabled(False)
        QMessageBox.information(self, "加载成功", f"策略已加载:\n{path}")

    def _emit(self, text: str) -> None:
        def _do() -> None:
            self.output.appendPlainText(text)
        self.context.post_to_main(_do)

    def _work(self, legs_cfg: list, capital: float, mode: str,
              margin_cap: int, daily_loss: float) -> None:
        try:
            import loguru
            loguru.logger.disable("src.backtest.engine")
            loguru.logger.disable("src.strategy")
            loguru.logger.disable("src.scheduler")

            from src.backtest.rollover import dispatch_backtest
            from src.backtest.portfolio import (
                PortfolioLeg,
                allocate_weights,
                combine_results,
            )

            force_rollover = self.rollover.isChecked()
            self._emit(f"[参数] capital={capital:,.0f}  mode={mode}  "
                       f"margin_cap={margin_cap}%  daily_loss={daily_loss:,.0f}  "
                       f"rollover={'强制' if force_rollover else '自动'}")

            # 单腿 cfg 模板：每条腿自己选自己的周期
            def _single_cfg(symbol: str, engine: str, timeframe: str) -> dict:
                product = symbol.rstrip("0123456789").lower()
                mult = {"ta": 5, "hc": 10, "au": 1000}.get(product, 10)
                bt_cfg: dict = {"chain_capital": False, "warmup": 100}
                if force_rollover:
                    bt_cfg["rollover_main"] = True
                cfg = {
                    "risk": {
                        "capital": 100_000,  # 每腿独立跑，合并时按权重缩放
                        "contracts": {product: {"multiplier": mult, "margin_rate_pct": 10.0}},
                        "position_ratio": 0.3, "max_positions": 1, "warmup_bars": 60,
                    },
                    "trade": {"commission_rate": 0.0003, "slippage_points": 1},
                    "backtest": bt_cfg,
                    "strategy": {
                        "engine": engine,
                        "timeframe": timeframe, "trail_timeframe": timeframe, "symbols": [],
                    },
                    "_project_root": str(ROOT),
                }
                return cfg

            legs: list[PortfolioLeg] = []
            for i, lc in enumerate(legs_cfg):
                if not self._running:
                    self._emit("[取消] 已停止")
                    return
                symbol = lc["symbol"]
                engine = lc["engine"]
                timeframe = lc.get("timeframe", "15")
                self._emit(f"\n[{i+1}/{len(legs_cfg)}] {symbol} @ {engine} ({timeframe}min) 单品种回测中...")
                t0 = time.time()
                cfg = _single_cfg(symbol, engine, timeframe)
                try:
                    result = dispatch_backtest(cfg, symbol=symbol)
                except Exception as exc:
                    self._emit(f"  ✗ {symbol} 回测失败: {exc}")
                    continue
                perf = result.performance
                self._emit(
                    f"  ✓ trades={perf.trades}  pnl={_fmt_num(perf.net_pnl, signed=True)}  "
                    f"PF={perf.profit_factor:.2f}  score={perf.score:.3f}  "
                    f"[{time.time()-t0:.1f}s]"
                )
                legs.append(PortfolioLeg(symbol=symbol, result=result))

            if not legs:
                self._emit("\n[错误] 没有成功的腿")
                return

            # 权重分配
            if mode in ("equal", "inverse_vol", "risk_budget"):
                weights_info = allocate_weights(legs, mode=mode)
                weights = weights_info["weights"]
            else:
                # 固定权重：从 leg 配置里读
                weights = {leg.symbol: lc["weight"] for leg, lc in zip(legs, legs_cfg)}
                total = sum(weights.values())
                if total <= 0:
                    weights = {leg.symbol: 1.0 / len(legs) for leg in legs}
                else:
                    weights = {k: v / total for k, v in weights.items()}

            for leg in legs:
                leg.weight = weights.get(leg.symbol, 0.0)

            self._emit(f"\n[权重分配] mode={mode}")
            for s, w in weights.items():
                self._emit(f"  {s}: {w:.1%}")

            # 合成组合
            self._emit(f"\n[组合合成] combine_results(mode={mode}) 中...")
            t0 = time.time()
            portfolio = combine_results(
                legs,
                initial_capital=capital,
                weights=weights,
                mode="shared" if mode == "shared" else "equal",
                max_margin_usage=margin_cap,
                daily_loss_limit=daily_loss or None,
                risk_pct=0.02,
            )
            self._emit(f"  ✓ 合成完成 [{time.time()-t0:.1f}s]")

            # ── 格式化输出 ──
            self._emit("\n" + "═" * 60)
            self._emit("  组合回测结果")
            self._emit("═" * 60)

            p = portfolio.get("performance")
            if p is not None:
                self._emit("\n  【组合绩效】")
                self._emit(f"    Sharpe        = {p.sharpe:.3f}")
                self._emit(f"    Calmar        = {portfolio.get('calmar', 0):.3f}")
                # 年化收益率从 equity 曲线算
                eq = portfolio.get("equity") or []
                if len(eq) >= 2:
                    days = len(portfolio.get("equity_times", [])) or len(eq)
                    ann_ret = ((eq[-1] / eq[0]) ** (252 / max(days, 1)) - 1) * 100 if abs(eq[0]) > 1e-9 else 0
                else:
                    ann_ret = 0
                self._emit(f"    年化收益率      = {ann_ret:.2f}%")
                self._emit(f"    最大回撤        = {p.max_drawdown_pct:.2f}%")
                self._emit(f"    Sortino        = {p.sortino:.3f}")
                self._emit(f"    Ulcer Index    = {p.ulcer:.3f}")
                self._emit(f"    总交易笔数      = {p.trades}")
                self._emit(f"    胜率           = {p.win_rate:.1%}")
                self._emit(f"    净利润         = {_fmt_num(p.net_pnl, signed=True)}")

            self._emit("\n  【资金与保证金】")
            self._emit(f"    初始资金        = {_fmt_num(capital)}")
            self._emit(f"    期末权益        = {_fmt_num(portfolio['equity'][-1]) if portfolio['equity'] else 'N/A'}")
            self._emit(f"    保证金峰值      = {_fmt_num(portfolio.get('margin_peak', 0))} "
                       f"({portfolio.get('margin_peak_pct', 0)*100:.1f}%)")
            self._emit(f"    同时持仓峰值     = {portfolio.get('max_concurrent', 0)}")
            self._emit(f"    平均同时持仓     = {portfolio.get('avg_concurrent', 0):.1f}")

            # 腿级独立绩效
            leg_perfs = portfolio.get("leg_performances") or {}
            contributions = portfolio.get("contributions") or {}
            if leg_perfs:
                self._emit("\n  【腿级独立绩效】")
                header = f"    {'symbol':8s} {'Sharpe':>8s} {'胜率':>8s} {'回撤':>10s} {'net_pnl':>14s} {'贡献':>10s} {'权重':>8s}"
                self._emit(header)
                self._emit("    " + "-" * (len(header) - 4))
                for sym, lp in leg_perfs.items():
                    if lp is None:
                        continue
                    c = contributions.get(sym, {})
                    self._emit(
                        f"    {sym:8s} {lp.sharpe:8.3f} {lp.win_rate:7.1%} "
                        f"{lp.max_drawdown_pct:9.2f}% {_fmt_num(lp.net_pnl, signed=True):>14s} "
                        f"{_fmt_num(c.get('profit', 0), signed=True):>10s} "
                        f"{c.get('weight', 0):7.1%}"
                    )

            # 分散化
            dr = portfolio.get("diversification_ratio", 0)
            rc = portfolio.get("risk_contribution", {})
            if dr > 0 or rc:
                self._emit("\n  【分散化指标】")
                self._emit(f"    分散化比率 DR  = {dr:.3f}  (>1 有效分散)")
                if rc:
                    self._emit("    风险贡献（对组合波动的边际贡献%）:")
                    for sym, val in sorted(rc.items(), key=lambda x: -abs(x[1])):
                        w = weights.get(sym, 0)
                        hint = "≈ 权重" if abs(val - w) < 0.05 else (">> 超权重" if val > w + 0.05 else "<< 被对冲")
                        self._emit(f"      {sym}: RC={val:.1%}  weight={w:.1%}  {hint}")

            # 相关性（重建矩阵 → 热力图双 tab + 文本摘要）
            corr_pairs = portfolio.get("correlation_pairs") or []
            symbols_used = [leg.symbol for leg in legs]
            if corr_pairs and len(symbols_used) >= 2:
                corr_matrix = _corr_matrix_from_pairs(corr_pairs, symbols_used)
                # 品种价格相关矩阵（直接 pd.DataFrame 从 dict of dicts 构造）
                price_corr_raw = portfolio.get("price_correlation") or {}
                price_corr_matrix = (
                    pd.DataFrame(price_corr_raw) if price_corr_raw and len(price_corr_raw) >= 2 else None
                )
                # 文本摘要（保留）
                self._emit("\n  【策略收益相关】")
                for cp in sorted(corr_pairs, key=lambda x: -abs(x["value"])):
                    self._emit(f"    {cp['a']} × {cp['b']}: {cp['value']:+.3f}  [{cp['level']}] {cp['hint']}")
                if price_corr_matrix is not None:
                    self._emit("\n  【品种价格日收益相关】")
                    for i, left in enumerate(list(price_corr_matrix.columns)):
                        for right in list(price_corr_matrix.columns)[i + 1 :]:
                            v = float(price_corr_matrix.loc[left, right])
                            self._emit(f"    {left} × {right}: {v:+.3f}")
                # 热力图（通过 post_to_main 注入）
                self.context.post_to_main(
                    lambda sm=symbols_used, cm=corr_matrix, pm=price_corr_matrix:
                        self._inject_corr_heatmap(sm, cm, pm)
                )

            # 共享保证金池撮合详情
            shared = portfolio.get("shared_capital")
            if shared and mode == "shared":
                self._emit("\n  【共享保证金池撮合（vn.py 风格）】")
                self._emit(f"    总成交        = {shared['trades_total']}")
                self._emit(f"    接受        = {shared['trades_accepted']}")
                self._emit(f"    拒开        = {shared['trades_rejected']} "
                           f"({shared['trades_rejected']/max(shared['trades_total'],1)*100:.1f}%)")
                self._emit(f"    接受 pnl      = {_fmt_num(shared['accepted_pnl'], signed=True)}")
                self._emit(f"    拒开 pnl      = {_fmt_num(shared['rejected_pnl'], signed=True)}")
                self._emit(f"    保证金预算      = {_fmt_num(shared['margin_budget'])}")
                self._emit(f"    保证金峰值      = {_fmt_num(shared['margin_peak'])} "
                           f"({shared['margin_peak_pct']*100:.1f}%)")
                self._emit(f"    撮合优先级      = {shared['priority']}")
                gap = portfolio.get("equity_gap_pct", 0)
                self._emit(f"    模拟 vs 理想 gap = {gap:+.2%}  (≈0 资金充足, <0 共享约束收紧)")
                # 按品种汇总拒开/接受
                by_sym = shared.get("by_symbol", {})
                if by_sym:
                    self._emit("    按品种:")
                    for sym, info in by_sym.items():
                        self._emit(
                            f"      {sym}: accepted={info['accepted']} "
                            f"({_fmt_num(info['accepted_pnl'], signed=True)})  "
                            f"rejected={info['rejected']} "
                            f"({_fmt_num(info['rejected_pnl'], signed=True)})"
                        )

            self._emit("\n[完成] ✓")

        except Exception as exc:  # noqa: BLE001 - 后台线程兜底
            self._emit(f"\n[错误] {exc}")
            import traceback
            self._emit(traceback.format_exc())
        finally:
            def _done() -> None:
                self._running = False
                self.run_btn.setEnabled(True)
                self.cancel_btn.setEnabled(False)
            self.context.post_to_main(_done)


# ═══════════════════════════════════════════════════════════════════
# Tab 2：ML 因子组合 Walk-forward
# ═══════════════════════════════════════════════════════════════════

class FactorComboTab(QWidget):
    """Tab 2：因子驱动的 ML 加权组合，Walk-forward 训练/测试集对照。"""

    FACTOR_POOL = [
        # (因子名, 显示名, kind, expr_or_fn)
        ("mom_10", "mom_10 动量", "expr", "ts_delta(close, 10)"),
        ("ts_std_60", "ts_std_60 波动率", "expr", "ts_std(close, 60)"),
        ("donchian_pos_20", "donchian_pos_20 通道位置", "expr", "donchian_position(high, low, close, 20)"),
        ("alpha32", "alpha32 跳空反转", "alpha101", "alpha32"),
        ("alpha23", "alpha23 量价相关", "alpha101", "alpha23"),
        ("alpha8", "alpha8", "alpha101", "alpha8"),
        ("alpha19", "alpha19", "alpha101", "alpha19"),
        ("alpha30", "alpha30", "alpha101", "alpha30"),
        ("alpha14", "alpha14", "alpha101", "alpha14"),
        ("plus_di_14", "plus_di_14 DMI", "expr", "plus_di(high, low, close, 14)"),
        ("bollinger_pos", "bollinger_pos 布林位置", "expr", "bollinger_position(close, 20)"),
        ("adx_14", "adx_14 趋势强度", "expr", "adx(high, low, close, 14)"),
    ]

    def __init__(self, context: AppContext, window: QWidget | None) -> None:
        super().__init__()
        self.context = context
        self.window = window
        self._running = False
        self._factor_corr_matrix: pd.DataFrame | None = None
        # 候选池来源的因子条目（保留 clean_id 供 bridge 层计算）
        self._pool_items: list[dict[str, Any]] = []
        # 动态因子池：先放硬编码 12 条，允许后续追加候选池因子
        self._factor_pool: list[tuple[str, str, str, str]] = list(self.FACTOR_POOL)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        # ── 左栏：配置项（与历史回测页对齐） ──
        left = QScrollArea()
        left.setWidgetResizable(True)
        left.setFrameShape(QFrame.NoFrame)
        left.setMinimumWidth(380)
        left_content = QWidget()
        layout = QVBoxLayout(left_content)
        layout.setContentsMargins(16, 8, 8, 8)
        layout.setSpacing(10)

        # ── 品种选择 ──
        sym_box = QGroupBox("品种选择")
        sl = QHBoxLayout(sym_box)
        sl.addWidget(QLabel("品种"))
        self.symbol = QComboBox()
        self.symbol.setEditable(True)  # 允许手填（如新上市品种）
        self.symbol.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        # 从「品种与合约.xlsx」提取所有品种（不局限 enabled），转成主力代号格式
        _sym_cfg = {"_project_root": str(ROOT)}
        products = universe_products(_sym_cfg)
        self.symbol.addItems(products)
        # 优先保留当前值
        current = self.symbol.currentText()
        if current not in products and products:
            self.symbol.setCurrentText(products[0])
        self.symbol.setToolTip(
            "主力代号（字母+0 格式）。下拉来自「品种与合约.xlsx」所有品种，"
            "可手填自定义品种（如新上市的主力代号）。"
        )
        sl.addWidget(self.symbol)
        sl.addStretch(1)
        layout.addWidget(sym_box)

        # ── 因子选择（每行 3 个，避免单行过挤） ──
        fact_box = QGroupBox("因子池（勾选 Top-N 因子，所有因子自动 shift_protection 防前视偏差）")
        fl = QVBoxLayout(fact_box)
        self._fact_grid_layout = fl  # 保存引用，后续动态追加候选池因子
        grid = QHBoxLayout()
        self.fact_checks: list[tuple[str, QCheckBox, str, str]] = []
        for i, (name, label, kind, val) in enumerate(self._factor_pool):
            cb = QCheckBox(label)
            self.fact_checks.append((name, cb, kind, val))
            grid.addWidget(cb)
            if (i + 1) % 3 == 0:
                fl.addLayout(grid)
                grid = QHBoxLayout()
        if grid.count():
            fl.addLayout(grid)
        # 默认勾选方案 B 的 Top-3
        for name, cb, _, _ in self.fact_checks:
            cb.setChecked(name in ("mom_10", "alpha23", "alpha32"))

        # ── 候选池桥接按钮行 ──
        self._pool_btn_row = QHBoxLayout()
        pool_load_btn = QPushButton("📥 从候选池加载已勾选因子")
        pool_load_btn.setObjectName("Ghost")
        pool_load_btn.setToolTip(
            "读取 data/因子挖掘候选池.json 中你已勾选的条目，自动追加到上面的因子池并勾选。"
            "候选池条目如果旧因子目录里能找到 compute 函数（单因子 + 双因子组合），"
            "就能直接用于 ML 加权合成；用户自定义表达式因子跳过（没有 compute 函数）。"
        )
        pool_load_btn.clicked.connect(self._load_from_pool)
        self._pool_btn_row.addWidget(pool_load_btn)

        pool_clear_btn = QPushButton("🗑 清空候选池因子")
        pool_clear_btn.setObjectName("Ghost")
        pool_clear_btn.setToolTip("移除所有来自候选池的因子（硬编码 12 条保留）")
        pool_clear_btn.clicked.connect(self._clear_pool_factors)
        self._pool_btn_row.addWidget(pool_clear_btn)

        self._pool_btn_row.addStretch(1)
        fl.addLayout(self._pool_btn_row)
        layout.addWidget(fact_box)

        # ── 权重 & Walk-forward 参数（Grid 2 列布局，避免单行挤压） ──
        param_box = QGroupBox("权重与 Walk-forward 参数")
        pl = QGridLayout(param_box)
        pl.setHorizontalSpacing(10)
        pl.setVerticalSpacing(8)

        # 第一行 — 周期（复用全局 catalog.period_combo，editable 支持手填自定义）
        pl.addWidget(QLabel("信号周期"), 0, 0)
        self.period_combo = period_combo("15")
        pl.addWidget(self.period_combo, 0, 1, 1, 3)

        # 第二行
        pl.addWidget(QLabel("权重模式"), 1, 0)
        self.weight_mode = QComboBox()
        # 默认等权：弱因子上 LightGBM importance 不可信（train_r2 常≈0）
        self.weight_mode.addItems(["等权 1/3", "LightGBM importance"])
        self.weight_mode.setCurrentIndex(0)
        self.weight_mode.setToolTip(
            "默认等权。选 LightGBM 时若 train_r2 过低会自动改回等权并提示。"
        )
        pl.addWidget(self.weight_mode, 1, 1)

        pl.addWidget(QLabel("训练集比例"), 1, 2)
        self.train_ratio = QDoubleSpinBox()
        self.train_ratio.setRange(0.5, 0.95)
        self.train_ratio.setSingleStep(0.05)
        self.train_ratio.setValue(0.8)
        pl.addWidget(self.train_ratio, 1, 3)

        # 第三行
        pl.addWidget(QLabel("信号阈值 q_long"), 2, 0)
        self.q_long = QDoubleSpinBox()
        self.q_long.setRange(0.5, 0.99)
        self.q_long.setSingleStep(0.05)
        self.q_long.setValue(0.85)
        pl.addWidget(self.q_long, 2, 1)

        pl.addWidget(QLabel("threshold_window"), 2, 2)
        self.thr_win = QSpinBox()
        self.thr_win.setRange(20, 200)
        self.thr_win.setValue(100)
        pl.addWidget(self.thr_win, 2, 3)

        # 第四行 — 主力换月开关
        self.rollover = QCheckBox("🔄 按主力合约换月连续回测")
        self.rollover.setToolTip(
            "勾选则强制主力换月跑（跨多个主力合约分段，段末平旧仓，新主力按映射开回原方向）；"
            "因子帧仍基于当前 symbol 的 K 线计算（确保连续因子值），"
            "各时段切片从预存 K 线中按换月日自动切分，因子列正确带入每段回测。"
        )
        pl.addWidget(self.rollover, 3, 0, 1, 4)

        pl.setColumnStretch(1, 1)
        pl.setColumnStretch(3, 1)
        layout.addWidget(param_box)

        # ── 执行按钮 ──
        run_row = QHBoxLayout()
        self.run_btn = QPushButton("▶ 运行 ML 因子组合回测")
        self.run_btn.setStyleSheet("font-weight:bold; padding:6px 16px;")
        self.run_btn.clicked.connect(self._run)
        run_row.addWidget(self.run_btn)

        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._cancel)
        run_row.addWidget(self.cancel_btn)

        self.heatmap_btn = QPushButton("📊 热力图")
        self.heatmap_btn.setEnabled(False)
        self.heatmap_btn.setToolTip("因子组合回测完成后可点击查看因子 rank 相关性热力图")
        self.heatmap_btn.clicked.connect(self._on_show_heatmap)
        run_row.addWidget(self.heatmap_btn)

        self.save_btn = QPushButton("💾 保存策略")
        self.save_btn.clicked.connect(self._save_strategy)
        run_row.addWidget(self.save_btn)

        self.load_btn = QPushButton("📂 加载策略")
        self.load_btn.clicked.connect(self._load_strategy)
        run_row.addWidget(self.load_btn)

        run_row.addStretch(1)
        layout.addLayout(run_row)

        # ── 结果输出（仅文本，热力图通过独立弹窗查看） ──
        result_box = QGroupBox("回测结果")
        rb_layout = QVBoxLayout(result_box)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setMinimumHeight(280)
        rb_layout.addWidget(self.output, 1)

        # ── 左栏收尾 + 用 QSplitter 组合左右分栏（用户可拖动中间分隔线） ──
        layout.addStretch(1)
        left.setWidget(left_content)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(left)
        splitter.addWidget(result_box)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([480, 720])
        root.addWidget(splitter, 1)
        self._setup_page_state()

    def _setup_page_state(self) -> None:
        """记住 ML 因子组合的品种、周期、权重参数和勾选的因子。"""
        from src.qt_ui.page_state import PageState

        self._page_state = PageState(self.context, "research_factor_combo_tab")
        for key, widget in (
            ("symbol", self.symbol),
            ("period", self.period_combo),
            ("weight_mode", self.weight_mode),
            ("train_ratio", self.train_ratio),
            ("q_long", self.q_long),
            ("thr_win", self.thr_win),
            ("rollover", self.rollover),
        ):
            self._page_state.bind(key, widget)
        self._page_state.bind_checked(
            "factors", [(name, box) for name, box, _kind, _val in self.fact_checks]
        )
        self._page_state.restore()

    @wrap_slot
    def _run(self) -> None:
        if self._running:
            return
        selected = [(n, k, v) for n, cb, k, v in self.fact_checks if cb.isChecked()]
        if len(selected) < 1:
            QMessageBox.warning(self, "提示", "至少勾选 1 个因子")
            return

        self._running = True
        self.run_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.output.clear()
        self.output.appendPlainText(f"[启动] ML 因子组合  symbol={self.symbol.currentText()}  "
                                   f"factors={[n for n, _, _ in selected]}")

        symbol = self.symbol.currentText()
        wmode = self.weight_mode.currentText()
        train_ratio = self.train_ratio.value()
        q_long = self.q_long.value()
        q_short = 1.0 - q_long
        thr_win = self.thr_win.value()
        # 读信号周期（复用全局 catalog.read_period，editable combo 自动处理手输自定义）
        _tf = read_period(self.period_combo)

        t = threading.Thread(
            target=self._work,
            args=(symbol, selected, wmode, train_ratio, q_long, q_short, thr_win, _tf),
            name="MLFactorCombo",
            daemon=True,
        )
        t.start()

    def _cancel(self) -> None:
        self.output.appendPlainText("[取消] 已请求取消，等待当前步骤完成...")
        self._running = False

    def _emit(self, text: str) -> None:
        def _do() -> None:
            self.output.appendPlainText(text)
        self.context.post_to_main(_do)

    def _work(self, symbol, selected, wmode, train_ratio, q_long, q_short, thr_win, tf) -> None:
        try:
            import loguru
            loguru.logger.disable("src.backtest.engine")
            loguru.logger.disable("src.strategy")
            loguru.logger.disable("src.scheduler")

            from src.backtest.rollover import dispatch_backtest
            from src.data.kline import KlineProvider
            from src.factor.expression import eval_factor_expr
            from src.factor.datasets.alpha_101 import compute_alphas
            from src.factor.models.ml import MLStrategySignal
            from src.indicators.timeseries import ts_rank

            # ── 拉数据（用 KlineProvider，支持用户自选周期） ──
            self._emit(f"[1/6] 拉 {symbol} {tf} 数据...")
            t0 = time.time()
            provider = KlineProvider({"_project_root": str(ROOT)})
            bars = provider.fetch(symbol, period=tf, max_bars=3000)
            if bars is None or len(bars) < 500:
                self._emit(f"  ✗ {symbol} {tf} 数据不足，仅 {0 if bars is None else len(bars)} bars")
                return
            bars = bars[["open", "high", "low", "close", "volume"]].dropna()
            self._emit(f"  ✓ {len(bars)} bars  [{time.time()-t0:.1f}s]  "
                       f"{bars.index[0]} ~ {bars.index[-1]}")

            n = len(bars)
            train_end_idx = int(n * train_ratio)
            self._emit(f"  训练集: {bars.index[0].date()} → {bars.index[train_end_idx].date()} "
                       f"({train_end_idx} bars)")
            self._emit(f"  测试集: {bars.index[train_end_idx+1].date()} → {bars.index[-1].date()} "
                       f"({n-train_end_idx-1} bars)")

            # ── 构建因子帧 ──
            self._emit("\n[2/6] 构建因子帧（全部 shift_protection=True 防泄露）...")
            factor_frame = pd.DataFrame(index=bars.index)
            # 先处理桥接因子（来自候选池的），一次性批量算
            bridge_selected = [x for x in selected if x[1] == "bridge"]
            if bridge_selected:
                from src.research.pool_bridge import build_factor_frame_from_pool_items

                bridge_clean_ids = {expr_or_fn for _, _, expr_or_fn in bridge_selected}
                # 从 self._pool_items 里挑出 clean_id 匹配的完整条目
                bridge_items = [it for it in self._pool_items if it.get("clean_id") in bridge_clean_ids]
                bridge_frame = build_factor_frame_from_pool_items(bridge_items, bars)
                # 用原始 clean_id 做列名（和 name 字段对齐）
                for fname, _, clean_id in bridge_selected:
                    if clean_id in bridge_frame.columns:
                        factor_frame[fname] = bridge_frame[clean_id]
                        self._emit(f"  ✓ 桥接 {clean_id} (候选池→因子帧)")
                    else:
                        self._emit(f"  ⚠️ 桥接 {clean_id} 计算失败，跳过")
            # 再处理硬编码的 expr / alpha101
            for fname, kind, expr_or_fn in selected:
                if kind == "expr":
                    factor_frame[fname] = eval_factor_expr(expr_or_fn, bars, shift_protection=True)
                elif kind == "alpha101":
                    alpha_df = compute_alphas(bars, names=[expr_or_fn])
                    factor_frame[fname] = alpha_df[expr_or_fn].shift(1)
                # bridge 已经在上面单独处理过了
            cov_report = "  ".join(f"{c}={factor_frame[c].notna().mean()*100:.0f}%" for c in factor_frame.columns)
            self._emit(f"  ✓ 覆盖率: {cov_report}")

            # ── 去同质：|corr| 过高只留更稳的一条 ──
            from src.research.decorrelate import decorrelate_factor_frame

            before_cols = list(factor_frame.columns)
            factor_frame, dropped_corr = decorrelate_factor_frame(factor_frame, corr_max=0.70)
            if dropped_corr:
                self._emit("\n[2.5/6] 去同质（|corr|≥0.70）:")
                for row in dropped_corr:
                    self._emit(
                        f"  丢掉 {row['dropped']}（与 {row['kept']} corr={row['corr']:.2f}）"
                    )
            elif len(before_cols) > 1:
                self._emit("\n[2.5/6] 去同质：无需踢出")

            # ── 权重 ──
            self._emit(f"\n[3/6] 计算权重 ({wmode})...")
            names = factor_frame.columns.tolist()
            if not names:
                self._emit("  ❌ 去同质后没有剩余因子")
                return
            if "LightGBM" in wmode:
                from src.factor.models import ml_weights_trusted
                from src.factor.performance import forward_return
                train_mask = bars.index.isin(bars.index[:train_end_idx])
                features = factor_frame.loc[train_mask].copy()
                labels = forward_return(bars["close"], horizon=10).loc[train_mask].shift(-10)
                both = pd.concat([features, labels.rename("__label__")], axis=1).dropna()
                if len(both) < 100:
                    self._emit(f"  ⚠️ 训练样本仅 {len(both)}，回退等权")
                    weights = {nm: 1.0 / len(names) for nm in names}
                else:
                    X = both[names]
                    y = both["__label__"]
                    ml = MLStrategySignal()
                    try:
                        result = ml.train_lightgbm(X, y, valid_ratio=0.2, n_estimators=300, max_depth=4)
                        self._emit(
                            f"  LightGBM train_r2={result.train_r2:.4f}  valid_r2={result.valid_r2:.4f}"
                        )
                        trusted, reason = ml_weights_trusted(result.train_r2, result.valid_r2)
                        if not trusted:
                            self._emit(f"  ⚠️ {reason}")
                            weights = {nm: 1.0 / len(names) for nm in names}
                        else:
                            imp = result.feature_importance
                            total = float(imp.sum()) if imp is not None else 0
                            if total > 0:
                                weights = {nm: float(imp.get(nm, 0)) / total for nm in names}
                            else:
                                weights = {nm: 1.0 / len(names) for nm in names}
                            self._emit(f"  {reason}")
                    except Exception as exc:
                        self._emit(f"  ⚠️ LightGBM 训练失败: {exc}，回退等权")
                        weights = {nm: 1.0 / len(names) for nm in names}
            else:
                weights = {nm: 1.0 / len(names) for nm in names}

            for nm in names:
                self._emit(f"  {nm}: {weights[nm]:.1%}")

            # ── 合成 combo ──
            self._emit("\n[4/6] 合成 combo 因子序列...")
            combo = pd.Series(0.0, index=factor_frame.index)
            for nm in names:
                rank = ts_rank(factor_frame[nm], window=60)
                combo = combo + rank.fillna(0.5) * weights[nm]
            combo = combo.replace(0.0, np.nan)
            bars = bars.copy()
            bars["combo"] = combo
            for nm in names:
                bars[f"f_{nm}"] = factor_frame[nm]
            self._emit(f"  ✓ combo mean={combo.mean():.3f} std={combo.std():.3f}")

            # 因子 rank 相关矩阵 → 热力图 + 文本摘要
            rank_df = pd.DataFrame({nm: ts_rank(factor_frame[nm], window=60).fillna(0.5) for nm in names})
            corr = rank_df.corr()
            self._emit("\n  因子 rank 相关矩阵:")
            header = "        " + "  ".join(f"{n:>10s}" for n in corr.columns)
            self._emit(header)
            for rn, row in corr.iterrows():
                self._emit(f"  {rn:8s}" + "  ".join(f"{v:>10.3f}" for v in row))
            # 热力图（通过 post_to_main 注入）
            self.context.post_to_main(
                lambda cm=corr: self._inject_factor_heatmap(cm)
            )

            # ── 回测 ──
            force_rollover = self.rollover.isChecked()
            self._emit(f"\n[5/6] Walk-forward 回测（训练集 + 测试集）"
                       f"{'  |  主力换月=强制' if force_rollover else ''}...")
            product = symbol.rstrip("0123456789").lower()
            mult = {"ta": 5, "hc": 10, "au": 1000}.get(product, 10)

            _tf = read_period(self.period_combo)

            def _cfg(expr: str) -> dict:
                bt_cfg: dict = {"chain_capital": False, "warmup": 100}
                if force_rollover:
                    bt_cfg["rollover_main"] = True
                return {
                    "risk": {"capital": 1_000_000, "contracts": {product: {"multiplier": mult, "margin_rate_pct": 10.0}},
                             "position_ratio": 0.3, "max_positions": 1, "warmup_bars": 60},
                    "trade": {"commission_rate": 0.0003, "slippage_points": 1},
                    "backtest": bt_cfg,
                    "strategy": {"engine": "expr_rule", "timeframe": _tf, "trail_timeframe": _tf, "symbols": [],
                                 "expr_rule": {"expr": expr, "threshold_window": thr_win,
                                               "q_long": q_long, "q_short": q_short,
                                               "atr_stop_mult": 2.5, "exit_on_reverse": True}},
                    "_project_root": str(ROOT),
                }

            # 完整 bars（含因子列）：rollover 模式下 dispatch_backtest 会按时段自动切分
            # 非 rollover 模式下按 train/test 先切好再传
            results = []
            for subset in ("train", "test"):
                if subset == "train":
                    seg = bars.iloc[:train_end_idx].copy()
                    seg_start = bars.index[0]
                    seg_end = bars.index[train_end_idx]
                else:
                    seg = bars.iloc[train_end_idx:].copy()
                    seg_start = bars.index[train_end_idx + 1] if train_end_idx + 1 < len(bars) else bars.index[-1]
                    seg_end = bars.index[-1]

                # 日期字符串（rollover 内部用 start_date/end_date 过滤时段）
                seg_start_str = str(seg_start.date())
                seg_end_str = str(seg_end.date())

                for label, expr in [
                    ("combo", "combo"),
                    *((f"single_{nm}", f"f_{nm}") for nm in names),
                ]:
                    try:
                        if force_rollover:
                            # rollover 模式：传完整 bars（含因子列），内部按时段过滤 + 切分
                            res = dispatch_backtest(
                                _cfg(expr), symbol=symbol,
                                start_date=seg_start_str, end_date=seg_end_str,
                                bars_signal=bars,
                            )
                        else:
                            res = dispatch_backtest(
                                _cfg(expr), symbol=symbol,
                                bars_signal=seg,
                            )
                    except Exception as exc:
                        self._emit(f"  ✗ {label}_{subset}: {exc}")
                        continue
                    p = res.performance
                    results.append({
                        "label": label, "subset": subset,
                        "trades": p.trades, "net_pnl": p.net_pnl, "pf": p.profit_factor,
                        "wr": p.win_rate, "score": p.score, "mdd": p.max_drawdown_pct,
                    })
                    self._emit(
                        f"  {label:20s} [{subset:5s}] trades={p.trades:3d}  "
                        f"pnl={_fmt_num(p.net_pnl, signed=True):>12s}  "
                        f"PF={p.profit_factor:.2f}  "
                        f"wr={p.win_rate:.0%}  score={p.score:.3f}"
                    )

            # ── 结果汇总 ──
            self._emit(f"\n[6/6] Walk-forward 测试集排名（后 {100*(1-train_ratio):.0f}%）")
            test_res = sorted([r for r in results if r["subset"] == "test"],
                              key=lambda x: x["score"], reverse=True)
            best = test_res[0] if test_res else None
            header = f"  {'#':3s}  {'label':20s} {'trades':>6s} {'wr':>6s} {'pnl':>12s} {'PF':>6s} {'score':>8s}"
            self._emit(header)
            self._emit("  " + "-" * (len(header) - 2))
            for i, r in enumerate(test_res, 1):
                marker = " 🏆" if best and r is best else (" ⬅️" if r["label"] == "combo" else "")
                self._emit(
                    f"  {i:3d}  {r['label']:20s} {r['trades']:6d} {r['wr']*100:5.1f}% "
                    f"{_fmt_num(r['net_pnl'], signed=True):>12s} "
                    f"{r['pf']:6.2f} {r['score']:8.3f}{marker}"
                )

            # 过拟合诊断
            self._emit("\n  过拟合诊断（train score → test score）")
            for r in test_res:
                tr = next((x for x in results if x["label"] == r["label"] and x["subset"] == "train"), None)
                if tr:
                    delta = r["score"] - tr["score"]
                    pct = delta / max(tr["score"], 1e-9) * 100 if tr["score"] != 0 else 0
                    self._emit(
                        f"    {r['label']:20s} train={tr['score']:.3f} → test={r['score']:.3f} "
                        f"Δ={delta:+.3f} ({pct:+.0f}%)"
                    )

            self._emit("\n[完成] ✓")

        except Exception as exc:
            self._emit(f"\n[错误] {exc}")
            import traceback
            self._emit(traceback.format_exc())
        finally:
            def _done() -> None:
                self._running = False
                self.run_btn.setEnabled(True)
                self.cancel_btn.setEnabled(False)
            self.context.post_to_main(_done)

    # ── 候选池桥接 UI 方法 ──

    def _load_from_pool(self) -> None:
        """读候选池 selected 条目 → 追加到因子池 + 自动勾选。"""
        from src.research.pool_bridge import (
            load_selected_from_pool,
            classify_pool_item,
        )

        items = load_selected_from_pool(ROOT)
        if not items:
            QMessageBox.information(
                self,
                "候选池为空",
                "data/因子挖掘候选池.json 里还没有勾选的条目。\n"
                "先在「因子挖掘」页扫一轮，然后勾选想要的因子。",
            )
            return

        # 过滤掉已经加过的（clean_id 不重复）
        existing_clean_ids = {
            expr_or_fn for _, cb, kind, expr_or_fn in self.fact_checks
            if kind == "bridge"
        }
        new_items: list[dict[str, Any]] = []
        for item in items:
            cid = str(item.get("clean_id") or "")
            if cid in existing_clean_ids:
                continue
            typed = classify_pool_item(cid)
            if typed is None:
                # 用户自定义表达式，没有 compute 函数，桥接不上
                continue
            new_items.append(item)

        if not new_items:
            QMessageBox.information(
                self,
                "候选池因子已全部加载",
                "候选池里勾选的因子要么已经在上面的因子池里了，\n"
                "要么在旧因子目录里找不到对应的 compute 函数。",
            )
            return

        # 动态追加到 UI（从 fact_grid_layout 尾部拿到最后一行 grid）
        # fact_grid_layout 是整个 QVBoxLayout（checkbox 行 + 按钮行），按钮行是最后一项
        btn_row_index = self._fact_grid_layout.indexOf(self._pool_btn_row)
        last_checkbox_row_index = btn_row_index - 1  # 按钮行前面就是最后一行 checkbox

        # 从最后一行 checkbox 继续追加新的 bridge checkbox
        row_item = self._fact_grid_layout.itemAt(last_checkbox_row_index)
        grid_layout = row_item.layout() if row_item else QHBoxLayout()
        added = 0
        for item in new_items:
            cid = str(item.get("clean_id") or "")
            fname = f"bridged_{cid}"
            label = f"📥 {cid}"
            cb = QCheckBox(label)
            cb.setChecked(True)
            cb.setToolTip(
                f"来源: 候选池\n"
                f"clean_id: {cid}\n"
                f"原 title: {str(item.get('title') or '')}"
            )
            self.fact_checks.append((fname, cb, "bridge", cid))
            self._factor_pool.append((fname, label, "bridge", cid))
            grid_layout.addWidget(cb)
            added += 1
            if added % 3 == 0:
                # 换行：在按钮行前面插入新行
                self._fact_grid_layout.insertLayout(btn_row_index, grid_layout)
                btn_row_index += 1  # 按钮行被推到后面了
                grid_layout = QHBoxLayout()
        if grid_layout.count():
            self._fact_grid_layout.insertLayout(btn_row_index, grid_layout)

        # 记到 self._pool_items 里，桥接层算的时候用
        self._pool_items.extend(new_items)

        skipped_custom = sum(
            1 for it in items
            if classify_pool_item(str(it.get("clean_id") or "")) is None
        )
        msg = f"✅ 追加了 {added} 条候选池因子，已自动勾选。"
        if skipped_custom:
            msg += f"\n\n⚠️ 跳过了 {skipped_custom} 条用户自定义表达式因子（没有 compute 函数）。"
        QMessageBox.information(self, "候选池因子加载完成", msg)

    def _clear_pool_factors(self) -> None:
        """移除所有 bridge 类型的因子（硬编码保留）。"""
        new_checks: list[tuple[str, QCheckBox, str, str]] = []
        for fname, cb, kind, expr_or_fn in self.fact_checks:
            if kind != "bridge":
                new_checks.append((fname, cb, kind, expr_or_fn))
            else:
                cb.setParent(None)
        self.fact_checks = new_checks
        self._factor_pool = [
            x for x in self._factor_pool if x[2] != "bridge"
        ]
        self._pool_items = []

        # 清空 checkbox 行（保留按钮行），然后按新 fact_checks 重建
        # 按钮行之前的都是 checkbox 行，按倒序清（从前往后 takeAt(0) 会让 index 自动前移）
        while self._fact_grid_layout.indexOf(self._pool_btn_row) > 0:
            item = self._fact_grid_layout.takeAt(0)
            if item.layout():
                while item.layout().count():
                    item.layout().takeAt(0)
        # 重建 checkbox 行（按 3 列布局，插入到按钮行之前）
        grid = QHBoxLayout()
        for i, (fname, cb, kind, expr_or_fn) in enumerate(self.fact_checks):
            grid.addWidget(cb)
            if (i + 1) % 3 == 0:
                self._fact_grid_layout.insertLayout(0, grid)
                grid = QHBoxLayout()
        if grid.count():
            self._fact_grid_layout.insertLayout(0, grid)

        QMessageBox.information(
            self,
            "已清空",
            f"移除了所有候选池来源的因子（硬编码 {len(self.FACTOR_POOL)} 条保留）。",
        )

    def _inject_factor_heatmap(self, matrix: pd.DataFrame) -> None:
        """缓存因子相关矩阵 + 启用热力图按钮。"""
        self._factor_corr_matrix = matrix
        self.heatmap_btn.setEnabled(True)
        self.heatmap_btn.setToolTip(
            f"因子 rank 相关性热力图（{len(matrix.columns)} 因子）— 点击弹出独立窗口"
        )

    def _on_show_heatmap(self) -> None:
        """弹窗显示因子 rank 相关性热力图（单 tab，无多品种）。"""
        if self._factor_corr_matrix is None:
            QMessageBox.information(self, "提示", "暂无热力图数据")
            return
        dlg = _build_heatmap_dialog(
            self,
            self._factor_corr_matrix,
            strategy_title="因子 rank 日收益相关",
        )
        dlg.exec()

    def _collect_strategy(self) -> dict:
        """收集 Tab 2 当前配置为可序列化 dict。"""
        selected = [(n, k, v) for n, cb, k, v in self.fact_checks if cb.isChecked()]
        return {
            "kind": "factor_combo_tab",
            "version": 60,
            "symbol": self.symbol.currentText(),
            "weight_mode": self.weight_mode.currentText(),
            "train_ratio": self.train_ratio.value(),
            "q_long": self.q_long.value(),
            "threshold_window": self.thr_win.value(),
            "factors": [{"name": n, "kind": k, "expr_or_fn": v} for n, k, v in selected],
        }

    def _apply_strategy(self, cfg: dict) -> None:
        """把 YAML 配置反序列化到 Tab 2 控件。"""
        # 品种
        sym = cfg.get("symbol", "HC0")
        idx = self.symbol.findText(sym)
        if idx >= 0:
            self.symbol.setCurrentIndex(idx)
        # 权重模式
        wm = cfg.get("weight_mode", "等权 1/3")
        idx = self.weight_mode.findText(wm)
        if idx >= 0:
            self.weight_mode.setCurrentIndex(idx)
        # Walk-forward 参数
        self.train_ratio.setValue(cfg.get("train_ratio", 0.8))
        self.q_long.setValue(cfg.get("q_long", 0.85))
        self.thr_win.setValue(cfg.get("threshold_window", 100))
        # 因子勾选
        selected_names = {f["name"] for f in cfg.get("factors", [])}
        for name, cb, _, _ in self.fact_checks:
            cb.setChecked(name in selected_names)

    def _save_strategy(self) -> None:
        default_path = str(ROOT / "data" / "factor_combo_tab.yaml")
        path, _ = QFileDialog.getSaveFileName(
            self, "保存因子组合策略", default_path, "YAML 文件 (*.yaml *.yml);;所有文件 (*)"
        )
        if not path:
            return
        cfg = self._collect_strategy()
        try:
            with open(path, "w", encoding="utf-8") as f:
                yaml.dump(cfg, f, allow_unicode=True, default_flow_style=False, sort_keys=False)
            QMessageBox.information(self, "保存成功", f"策略已保存到:\n{path}")
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", str(exc))

    def _load_strategy(self) -> None:
        default_dir = str(ROOT / "data")
        path, _ = QFileDialog.getOpenFileName(
            self, "加载因子组合策略", default_dir, "YAML 文件 (*.yaml *.yml);;所有文件 (*)"
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                cfg = yaml.safe_load(f)
        except Exception as exc:
            QMessageBox.critical(self, "加载失败", str(exc))
            return
        if not cfg or cfg.get("kind") != "factor_combo_tab":
            QMessageBox.warning(self, "格式不符", "文件不是 Tab 2 因子组合策略格式（kind=factor_combo_tab）")
            return
        try:
            self._apply_strategy(cfg)
        except Exception as exc:
            QMessageBox.critical(self, "应用失败", f"反序列化控件时出错:\n{exc}")
            return
        self.output.clear()
        self.output.appendPlainText(f"[加载] 已加载策略: {path}")
        self._factor_corr_matrix = None
        self.heatmap_btn.setEnabled(False)
        QMessageBox.information(self, "加载成功", f"策略已加载:\n{path}")


# ═══════════════════════════════════════════════════════════════════
# 主页面
# ═══════════════════════════════════════════════════════════════════

class PortfolioBacktestPage(QWidget):
    """组合回测独立页面：腿级 Portfolio + ML 因子组合，两个 Tab。"""

    def __init__(
        self,
        context: AppContext,
        window: QWidget | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        self.tabs = QTabWidget()
        self.portfolio_tab = PortfolioTab(context, window)
        self.factor_tab = FactorComboTab(context, window)
        self.tabs.addTab(self.portfolio_tab, "组合回测（腿级）")
        self.tabs.addTab(self.factor_tab, "ML 因子组合（Walk-forward）")
        layout.addWidget(self.tabs)

    def on_show(self) -> None:
        pass  # 页面切换时不需要刷新
