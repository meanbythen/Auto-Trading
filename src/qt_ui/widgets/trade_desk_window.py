"""K 线图页的独立操作台窗口。

仿照「控制变量对照」窗口：原生标题栏可自由拖动，窗口边沿和右下角尺寸手柄
可用鼠标调整大小。首次打开宽度与主界面一致、贴在主界面底部，随后不再锁死
宽度，也不随主窗口缩放强制改尺寸；高度按内容收紧，露出上方 K 线主体。

最小化改为收起操作台并在 K 线页工具栏显示「恢复」按钮，避免 Windows 任务栏
缩略图里恢复按钮与窗口图标重叠。
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer, Signal
from PySide6.QtWidgets import QDialog, QVBoxLayout, QWidget

from src.qt_ui.widgets.card import Card


class TradeDeskWindow(QDialog):
    """独立的非模态操作台窗口，可自由拖动、从边沿调整大小。"""

    collapsedChanged = Signal(bool)
    MIN_WIDTH = 900
    MIN_HEIGHT = 180
    WINDOW_FLAGS = (
        Qt.WindowType.Dialog
        | Qt.WindowType.WindowTitleHint
        | Qt.WindowType.WindowSystemMenuHint
        | Qt.WindowType.WindowMinimizeButtonHint
        | Qt.WindowType.WindowMaximizeButtonHint
        | Qt.WindowType.WindowCloseButtonHint
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("TradeDeskWindow")
        self.setWindowTitle("操作台")
        self._geometry_ready = False
        self._collapsed = False
        self._restoring = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.card = Card()
        self.card.setObjectName("TradeDeskCard")
        self.card.body().setContentsMargins(10, 8, 10, 8)
        self.card.body().setSpacing(0)
        outer.addWidget(self.card, 1)
        self._apply_window_mode()

    def _apply_window_mode(self) -> None:
        self.setWindowFlags(self.WINDOW_FLAGS)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setSizeGripEnabled(True)
        self.setMinimumSize(self.MIN_WIDTH, self.MIN_HEIGHT)

    # ---------- 内容 ----------
    def set_content(self, widget: QWidget) -> None:
        self.card.body().addWidget(widget, 1)
        # 最小尺寸跟随内容，避免窗口缩得过小把四列交易台挤坏；上限仍可自由放大。
        margins = self.card.body().contentsMargins()
        hint = widget.minimumSizeHint()
        self.setMinimumSize(
            max(self.MIN_WIDTH, hint.width() + margins.left() + margins.right()),
            max(self.MIN_HEIGHT, hint.height() + margins.top() + margins.bottom()),
        )

    # ---------- 最小化收起 / 恢复 ----------
    @property
    def collapsed(self) -> bool:
        return self._collapsed

    def changeEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        super().changeEvent(event)
        if event.type() != QEvent.Type.WindowStateChange or self._restoring:
            return
        if self.isMinimized():
            # 不保留系统最小化状态，收起为工具栏「恢复」按钮。
            QTimer.singleShot(0, self._collapse_minimized)
        elif self._collapsed and self.isVisible():
            self._collapsed = False
            self.collapsedChanged.emit(False)

    def _collapse_minimized(self) -> None:
        if not self.isMinimized():
            return
        self._restoring = True
        try:
            self.setWindowState(Qt.WindowState.WindowNoState)
            self.hide()
        finally:
            self._restoring = False
        if not self._collapsed:
            self._collapsed = True
            self.collapsedChanged.emit(True)

    def restore_from_bar(self) -> None:
        self._restoring = True
        try:
            self.setWindowState(Qt.WindowState.WindowNoState)
            self._collapsed = False
            self.show()
            self.raise_()
            self.activateWindow()
        finally:
            self._restoring = False
        self.collapsedChanged.emit(False)

    def mark_collapsed(self) -> None:
        """仅恢复收起标记（页面重新显示时保留收起状态，不弹出窗口）。"""
        if not self._collapsed:
            self._collapsed = True
            self.collapsedChanged.emit(True)

    # ---------- 位置/尺寸 ----------
    @property
    def geometry_initialized(self) -> bool:
        return self._geometry_ready

    @staticmethod
    def default_height_for(parent: QWidget) -> int:
        """按内容收紧的初始高度，约主窗口 25%，限制在 190~230 像素。"""
        return max(190, min(230, int(max(1, parent.height()) * 0.25)))

    def attach_to(self, host: QWidget) -> None:
        """挂到主窗口下作为独立顶层窗口；重新设置被 setParent 清掉的窗口标志。"""
        if self.parentWidget() is host:
            return
        self.setParent(host)
        self._apply_window_mode()

    def show_at_bottom(self, *, reset_position: bool = True) -> None:
        host = self.parentWidget()
        if host is None:
            return
        if self._collapsed:
            self._collapsed = False
            self.collapsedChanged.emit(False)
        if reset_position or not self._geometry_ready:
            self.resize(max(1, host.width()), self.default_height_for(host))
            self._geometry_ready = True
            self.show()
            self._place_at_host_bottom(host)
        else:
            self.show()
        self.raise_()

    def _place_at_host_bottom(self, host: QWidget) -> None:
        host_frame = host.frameGeometry()
        own_frame = self.frameGeometry()
        x = host_frame.left()
        y = max(host_frame.top(), host_frame.bottom() - own_frame.height() + 1)
        self.move(QPoint(x, y))
