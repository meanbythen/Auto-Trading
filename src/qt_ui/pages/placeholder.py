"""页面占位 / 异常回退。旧版 Tkinter 界面已移除，占位页只做说明。"""

from __future__ import annotations

from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from src.qt_ui.widgets.card import Card


class PlaceholderPage(QWidget):
    """尚未迁移或初始化失败的页面：显示说明，不再提供旧版入口。"""

    def __init__(self, title: str, note: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        card = Card(title, "暂不可用")
        text = QLabel(
            note or "该页面尚未迁移到 Qt 或初始化失败。旧版 Tkinter 界面已移除，"
            "请回到其他可用页面继续操作，或重启程序重试。"
        )
        text.setWordWrap(True)
        text.setStyleSheet("color: #8A94A6;")
        card.body().addWidget(text)
        layout.addWidget(card)
        layout.addStretch(1)
