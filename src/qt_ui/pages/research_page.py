"""策略研究页：历史回测与策略优化。后台线程只通过 QtBridge 回主线程。"""

from __future__ import annotations

from PySide6.QtWidgets import QVBoxLayout, QWidget

from src.qt_ui.context import AppContext
from src.qt_ui.pages.backtest_page import (
    BacktestPanel,
    symbols_from_cfg as _symbols_from_cfg,
)
from src.qt_ui.pages.optimize_page import OptimizePanel

__all__ = ["OptimizePanel", "ResearchBacktestPage", "ResearchOptimizePage", "_symbols_from_cfg"]


class ResearchBacktestPage(QWidget):
    """历史回测独立页；原「策略研究」二级页签拆开。"""

    def __init__(
        self,
        context: AppContext,
        window: QWidget | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 14, 22, 14)
        layout.setSpacing(10)
        self.panel = BacktestPanel(context, window)
        layout.addWidget(self.panel, 1)

    def on_show(self) -> None:
        self.panel.on_show()


class ResearchOptimizePage(QWidget):
    """策略优化独立页。"""

    def __init__(
        self,
        context: AppContext,
        window: QWidget | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 14, 22, 14)
        layout.setSpacing(10)
        self.panel = OptimizePanel(context, window)
        layout.addWidget(self.panel, 1)

    def on_show(self) -> None:
        self.panel.on_show()
