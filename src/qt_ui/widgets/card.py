"""通用卡片、表单行与折叠模块。"""

from __future__ import annotations


from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


class Card(QFrame):
    """1px 细边卡片；不做阴影，层级靠 surface 明度差。"""

    def __init__(self, title: str = "", note: str = "", *, inner: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("CardInner" if inner else "Card")
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(14, 12, 14, 12)
        self._layout.setSpacing(8)
        self.header = QHBoxLayout()
        self.header.setSpacing(8)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("CardTitle")
        self.note_label = QLabel(note)
        self.note_label.setObjectName("CardNote")
        self.note_label.setWordWrap(True)
        self.header.addWidget(self.title_label)
        self.header.addWidget(self.note_label, 1)
        if title:
            self._layout.addLayout(self.header)

    def body(self) -> QVBoxLayout:
        return self._layout

    def add_row(self, widget: QWidget) -> None:
        self._layout.addWidget(widget)

    def add_header_widget(self, widget: QWidget) -> None:
        self.header.addWidget(widget, 0, Qt.AlignRight)


class FormGrid(QWidget):
    """两列表单：左标签、右控件。长文本自动换行。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        columns: int = 1,
        hint_stretch: bool = False,
    ) -> None:
        super().__init__(parent)
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(10)
        self.grid.setVerticalSpacing(8)
        self.grid.setColumnStretch(1, 1)
        self._row = 0
        self._columns = max(1, columns)
        self._hint_stretch = hint_stretch

    def add(self, label: str, widget: QWidget, hint: str = "") -> None:
        col = self._row % self._columns
        if self._columns == 1:
            self.grid.addWidget(self._label(label), self._row, 0)
            self.grid.addWidget(widget, self._row, 1)
            if hint:
                note = QLabel(hint)
                note.setObjectName("CardNote")
                note.setWordWrap(True)
                self.grid.addWidget(note, self._row, 2)
                if self._hint_stretch:
                    # 需要说明占剩余宽度的页面：控件保持自然宽度，说明不被挤成窄条。
                    self.grid.setColumnStretch(1, 0)
                    self.grid.setColumnStretch(2, 1)
                else:
                    note.setMinimumWidth(180)
        else:
            base = col * 2
            self.grid.addWidget(self._label(label), self._row, base)
            self.grid.addWidget(widget, self._row, base + 1)
            self.grid.setColumnStretch(base + 1, 1)
        self._row += 1

    def add_full(self, widget: QWidget) -> None:
        self.grid.addWidget(widget, self._row, 0, 1, self._columns * 2 + 1)
        self._row += 1

    @staticmethod
    def _label(text: str) -> QLabel:
        label = QLabel(text)
        label.setStyleSheet("color: #8A94A6;")
        label.setMinimumWidth(76)
        return label


class CollapsibleCard(QFrame):
    """可折叠卡片；标题行始终显示，内容区按需展开。"""

    # 点标题行空白处/标题文字时发出，供策略腿做「选中」用；标题行上的按钮不触发。
    header_clicked = Signal()

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(6)
        self.header_host = QWidget()
        self.header_host.setCursor(Qt.PointingHandCursor)
        self.header_host.installEventFilter(self)
        # 标题行里可以点出「选中」的区域；按钮不在此列，避免误触。
        self._click_targets: list[QWidget] = [self.header_host]
        self.header = QHBoxLayout(self.header_host)
        self.header.setContentsMargins(0, 0, 0, 0)
        self.header.setSpacing(8)
        self.toggle = QPushButton()
        self.toggle.setObjectName("Ghost")
        self.toggle.setCheckable(True)
        self.toggle.setChecked(True)
        self.toggle.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.toggle.setText("▾")
        self.toggle.setFixedWidth(28)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("CardTitle")
        self.title_label.setCursor(Qt.PointingHandCursor)
        self.title_label.installEventFilter(self)
        self._click_targets.append(self.title_label)
        self.header.addWidget(self.toggle)
        self.header.addWidget(self.title_label)
        self.header.addStretch(1)
        outer.addWidget(self.header_host)
        self.content = QWidget()
        self.content_layout = QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(0, 2, 0, 0)
        self.content_layout.setSpacing(8)
        outer.addWidget(self.content)
        self.toggle.toggled.connect(self._on_toggle)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt 命名
        if (
            watched in self._click_targets
            and event.type() == QEvent.MouseButtonRelease
            and event.button() == Qt.LeftButton  # type: ignore[attr-defined]
        ):
            self.header_clicked.emit()
        return super().eventFilter(watched, event)

    def _on_toggle(self, checked: bool) -> None:
        self.content.setVisible(checked)
        self.toggle.setText("▾" if checked else "▸")

    def add_header_widget(self, widget: QWidget) -> None:
        self.header.addWidget(widget, 0, Qt.AlignRight)


def hline() -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.HLine)
    line.setStyleSheet("color: #202635; background: #202635; max-height: 1px;")
    return line
