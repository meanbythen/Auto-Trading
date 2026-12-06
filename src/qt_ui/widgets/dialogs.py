"""统一对话框 + 小工具：显式中文按钮、避免 Qt 翻译；safe_join / wrap_slot 等小工具放这里。"""

from __future__ import annotations

import traceback
from functools import wraps

from PySide6.QtWidgets import QMessageBox, QWidget


def _box(parent: QWidget | None, icon: QMessageBox.Icon, title: str, text: str) -> QMessageBox:
    box = QMessageBox(parent)
    box.setIcon(icon)
    box.setWindowTitle(title)
    box.setText(text)
    return box


def confirm(
    parent: QWidget | None,
    title: str,
    text: str,
    *,
    ok_text: str = "确认",
    cancel_text: str = "取消",
) -> bool:
    """二次确认；只有点确认才返回 True。"""
    box = _box(parent, QMessageBox.Icon.Question, title, text)
    ok = box.addButton(ok_text, QMessageBox.ButtonRole.AcceptRole)
    box.addButton(cancel_text, QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(ok)
    box.exec()
    return box.clickedButton() is ok


def warn(parent: QWidget | None, title: str, text: str) -> None:
    box = _box(parent, QMessageBox.Icon.Warning, title, text)
    box.addButton("知道了", QMessageBox.ButtonRole.AcceptRole)
    box.exec()


def error(parent: QWidget | None, title: str, text: str) -> None:
    box = _box(parent, QMessageBox.Icon.Critical, title, text)
    box.addButton("知道了", QMessageBox.ButtonRole.AcceptRole)
    box.exec()


def info(parent: QWidget | None, title: str, text: str) -> None:
    box = _box(parent, QMessageBox.Icon.Information, title, text)
    box.addButton("知道了", QMessageBox.ButtonRole.AcceptRole)
    box.exec()


# ==============================================================================
# 小工具
# ==============================================================================


def safe_join(items: object, sep: str = ", ") -> str:
    """把任意 iterable（包括 tuple/list/dict 甚至字符串）安全拼成字符串。

    - list/tuple 的每项取第一个元素（常见场景：合约 tuple (code, name, mult, thin)）
      或转成 str，不会像 `", ".join(items)` 那样遇到 tuple 就炸。
    - 空序列返回 "(空)"。
    - 直接传单个 str 就原样返回。

    用法：
        safe_join(["ta", "hc", "au"])          → "ta, hc, au"
        safe_join([("ta", "TA0", 10.0, False),  → "ta, hc"
                   ("hc", "HC0", 10.0, False)])
        safe_join([])                          → "(空)"
        safe_join(None)                        → "(空)"
    """
    if items is None:
        return "(空)"
    if isinstance(items, str):
        return items
    if not hasattr(items, "__iter__"):
        return str(items)
    parts: list[str] = []
    for item in items:
        if item is None:
            continue
        if isinstance(item, str):
            parts.append(item)
        elif isinstance(item, (tuple, list)) and item:
            # (code, name, mult, thin) → 取 code；单元素 tuple 也取那个元素
            parts.append(str(item[0]))
        else:
            parts.append(str(item))
    return sep.join(parts) if parts else "(空)"


def wrap_slot(method):
    """给 Qt 槽函数加 try/except 兜底：异常打 traceback 到日志 + 弹 error 框。

    Qt 槽函数抛异常时 PySide6 会**静默吞掉**——进程不挂、console 没 traceback，
    用户侧只看到"按钮点了没反应"。用这个 decorator 包一层：

        class FooPage(QWidget):
            @wrap_slot
            def start(self):
                ...

    需要方法所在对象有 `context` 属性（AppContext）用于 emit_log；
    没有的话 fallback 到 loguru 全局 logger。
    """

    @wraps(method)
    def _wrapped(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            tb = traceback.format_exc()
            # 有 context 就 emit_log，没有就 fallback 到 loguru
            context = getattr(self, "context", None)
            if context is not None and hasattr(context, "emit_log"):
                try:
                    context.emit_log(f"[槽异常] {method.__qualname__}: {exc}\n{tb}")
                except Exception:  # noqa: BLE001
                    from loguru import logger

                    logger.error("槽异常 {}: {}\n{}", method.__qualname__, exc, tb)
            else:
                from loguru import logger

                logger.error("槽异常 {}: {}\n{}", method.__qualname__, exc, tb)
            # 再弹 error 框给用户看
            try:
                error(self, "操作失败", f"{method.__name__} 执行时出错：\n{exc}")
            except Exception:  # noqa: BLE001
                pass

    return _wrapped
