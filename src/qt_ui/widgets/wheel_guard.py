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


class WheelGuard(QObject):
    """应用级过滤器：设置项吞掉滚轮，再把滚轮转给页面滚动条。"""

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        # Ctrl+C / 关进程时，解释器可能正在执行本过滤器；异常若冒出 C++ 层，
        # 会刷「Error calling Python override…」并被当成未捕获崩溃。这里吞掉退出类异常。
        try:
            return self._filter_wheel(obj, event)
        except (KeyboardInterrupt, SystemExit):
            return False
        except Exception:  # noqa: BLE001 - 滚轮保护绝不能拖垮主界面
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


def install_wheel_guard() -> None:
    """挂一次即可；重复调用不会叠加过滤器。"""
    app = QApplication.instance()
    if app is None or not isinstance(app, QApplication):
        return
    global _GUARD
    if _GUARD is not None and _GUARD.parent() is app:
        return
    _GUARD = WheelGuard(app)
    app.installEventFilter(_GUARD)
