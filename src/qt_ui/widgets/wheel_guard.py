"""全局滚轮保护：设置项不响应滚轮，滚轮交给外层页面滚动。

下拉框、数字框、滑块在鼠标悬停时滚动滚轮会直接改值，很容易误选。
这里在应用级事件过滤器里截住这类滚轮，转给最近的滚动区域，
让滚轮只滚页面。下拉框弹出后的列表不在此列，列表仍可正常滚。
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QSlider,
    QWidget,
)

_SETTING_TYPES = (QComboBox, QAbstractSpinBox, QSlider)
_GUARD: "WheelGuard | None" = None
# 正在退出时不再进滚轮逻辑，避免关进程瞬间还去碰 Qt 控件
_QUITTING = False


class WheelGuard(QObject):
    """应用级过滤器：设置项吞掉滚轮，再把滚轮转给页面滚动条。"""

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        # Ctrl+C / 关进程时，中断可能在进入本函数体之前就抛出；能拦的在这里拦，
        # 冒到 C++ 层会刷「Error calling Python override…」。退出标志见 mark_quitting。
        if _QUITTING:
            return False
        try:
            return self._filter_wheel(obj, event)
        except BaseException:  # noqa: BLE001 - 含 KeyboardInterrupt；滚轮保护绝不能拖垮主界面
            return False

    def _filter_wheel(self, obj: QObject, event: QEvent) -> bool:
        """真正的滚轮处理；与 eventFilter 分开方便单独测、单独吃异常。"""
        if event.type() != QEvent.Type.Wheel or not isinstance(obj, QWidget):
            return False
        if _setting_host(obj) is None:
            return False
        area = _scroll_area(obj)
        if area is not None and isinstance(event, QWheelEvent):
            viewport = area.viewport()
            clone = QWheelEvent(
                event.position(),
                event.globalPosition(),
                event.pixelDelta(),
                event.angleDelta(),
                event.buttons(),
                event.modifiers(),
                event.phase(),
                event.inverted(),
            )
            QApplication.sendEvent(viewport, clone)
        return True


def _setting_host(obj: QWidget) -> QWidget | None:
    """找到滚轮下的设置项；只向上看几层，避免把滚动区里的文本框也拦掉。"""
    node: QWidget | None = obj
    for _ in range(4):
        if node is None:
            return None
        if isinstance(node, _SETTING_TYPES):
            return node
        parent = node.parent()
        if not isinstance(parent, QWidget) or isinstance(parent, QAbstractScrollArea):
            return None
        node = parent
    return None


def _scroll_area(obj: QWidget) -> QAbstractScrollArea | None:
    """最近的滚动区域：QScrollArea、表格、文本区都算。"""
    parent = obj.parent()
    while isinstance(parent, QWidget):
        if isinstance(parent, QAbstractScrollArea):
            return parent
        parent = parent.parent()
    return None


def mark_quitting() -> None:
    """主窗口/进程开始退出时调用：后续滚轮过滤直接放行，少碰一遍控件。"""
    global _QUITTING
    _QUITTING = True


def uninstall_wheel_guard() -> None:
    """卸掉应用级过滤器；关窗/Ctrl+C 退出前调用，避免退出瞬间还进 Python 回调。"""
    global _GUARD
    mark_quitting()
    app = QApplication.instance()
    guard = _GUARD
    _GUARD = None
    if app is None or guard is None:
        return
    try:
        app.removeEventFilter(guard)
    except RuntimeError:
        # Qt 对象可能已在析构，忽略即可
        pass


def install_wheel_guard() -> None:
    """挂一次即可；重复调用不会叠加过滤器。"""
    app = QApplication.instance()
    if app is None or not isinstance(app, QApplication):
        return
    global _GUARD, _QUITTING
    _QUITTING = False
    if _GUARD is not None and _GUARD.parent() is app:
        return
    _GUARD = WheelGuard(app)
    app.installEventFilter(_GUARD)
