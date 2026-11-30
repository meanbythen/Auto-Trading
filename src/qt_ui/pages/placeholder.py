"""页面占位与旧界面回退入口。"""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QProcess
from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget

from src.qt_ui.widgets.card import Card


class PlaceholderPage(QWidget):
    """尚未迁移的页面：说明现状，并可打开旧 Tk 界面。"""

    def __init__(self, title: str, note: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        card = Card(title, "该页正在从旧界面迁移到 Qt")
        text = QLabel(note or "当前版本先交付外壳与交易配置页。其余页面暂可打开旧界面继续使用。")
        text.setWordWrap(True)
        text.setStyleSheet("color: #8A94A6;")
        card.body().addWidget(text)
        button = QPushButton("打开旧版界面")
        button.setObjectName("Ghost")
        button.clicked.connect(self._open_legacy)
        card.body().addWidget(button, 0)
        layout.addWidget(card)
        layout.addStretch(1)

    def _open_legacy(self) -> None:
        root = Path(__file__).resolve().parents[3]
        QProcess.startDetached(sys.executable, ["-m", "src.ui"], str(root))
