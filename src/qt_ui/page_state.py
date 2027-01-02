"""功能页界面设置的轻量持久化。

每个页面把用户可改的设置项写到 ``data/<页面名>_page_state.json``，
下次启动自动恢复；改完控件后延迟落盘，切页或关闭窗口时立即落盘。
只存设置项，不存结果输出；按当前时间自动滚动的默认值用 ``rolling_today`` 标记。
"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

from loguru import logger
from PySide6.QtCore import QDate, QTime, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDoubleSpinBox,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QTextEdit,
    QTimeEdit,
    QWidget,
)

from src.utils.jsonio import atomic_write_json

_SAVE_DELAY_MS = 400


def page_state_path(root: Path | str, name: str) -> Path:
    return Path(root) / "data" / f"{name}_page_state.json"


def load_page_state(root: Path | str, name: str) -> dict[str, Any]:
    path = page_state_path(root, name)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - 状态文件坏了不该挡住页面打开
        logger.warning("读取页面配置失败 {}: {}", path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def _widget_kind(widget: QWidget) -> str:
    if isinstance(widget, QCheckBox):
        return "bool"
    if isinstance(widget, QComboBox):
        return "combo"
    if isinstance(widget, (QSpinBox, QDoubleSpinBox)):
        return "number"
    if isinstance(widget, QDateEdit):
        return "date"
    if isinstance(widget, QTimeEdit):
        return "time"
    if isinstance(widget, QPlainTextEdit):
        return "plaintext"
    if isinstance(widget, QTextEdit):
        return "plaintext"
    if isinstance(widget, QLineEdit):
        return "text"
    return "text"


def _read_widget(widget: QWidget, kind: str) -> Any:
    if kind == "bool":
        return bool(widget.isChecked())  # type: ignore[attr-defined]
    if kind == "number":
        return widget.value()  # type: ignore[attr-defined]
    if kind == "date":
        return widget.date().toString("yyyy-MM-dd")  # type: ignore[attr-defined]
    if kind == "time":
        return widget.time().toString("HH:mm")  # type: ignore[attr-defined]
    if kind == "combo":
        return str(widget.currentText()).strip()  # type: ignore[attr-defined]
    if kind == "plaintext":
        return str(widget.toPlainText())  # type: ignore[attr-defined]
    return str(widget.text())  # type: ignore[attr-defined]


def _write_widget(widget: QWidget, kind: str, value: Any) -> bool:
    try:
        if kind == "bool":
            widget.setChecked(bool(value))  # type: ignore[attr-defined]
            return True
        if kind == "number":
            widget.setValue(float(value) if isinstance(widget, QDoubleSpinBox) else int(value))  # type: ignore[attr-defined]
            return True
        if kind == "date":
            parsed = QDate.fromString(str(value), "yyyy-MM-dd")
            if not parsed.isValid():
                return False
            widget.setDate(parsed)  # type: ignore[attr-defined]
            return True
        if kind == "time":
            parsed_t = QTime.fromString(str(value), "HH:mm")
            if not parsed_t.isValid():
                return False
            widget.setTime(parsed_t)  # type: ignore[attr-defined]
            return True
        if kind == "combo":
            text = str(value)
            combo: QComboBox = widget  # type: ignore[assignment]
            idx = combo.findText(text)
            if idx >= 0:
                combo.setCurrentIndex(idx)
            elif combo.isEditable():
                combo.setCurrentText(text)
            else:
                return False
            return True
        if kind == "plaintext":
            widget.setPlainText(str(value))  # type: ignore[attr-defined]
            return True
        widget.setText(str(value))  # type: ignore[attr-defined]
        return True
    except Exception as exc:  # noqa: BLE001 - 单个控件恢复失败不影响其他设置
        logger.warning("恢复页面设置失败（{}）: {}", kind, exc)
        return False


def _change_signal(widget: QWidget, kind: str):
    if kind == "bool":
        return widget.toggled  # type: ignore[attr-defined]
    if kind == "number":
        return widget.valueChanged  # type: ignore[attr-defined]
    if kind == "date":
        return widget.dateChanged  # type: ignore[attr-defined]
    if kind == "time":
        return widget.timeChanged  # type: ignore[attr-defined]
    if kind == "combo":
        return widget.currentTextChanged  # type: ignore[attr-defined]
    if kind == "plaintext":
        return widget.textChanged  # type: ignore[attr-defined]
    return widget.textChanged  # type: ignore[attr-defined]


class PageState:
    """绑定页面控件 → 自动保存 / 启动恢复。"""

    def __init__(
        self,
        context: Any,
        name: str,
        *,
        extra: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.context = context
        self.name = name
        self.extra = extra
        self._bindings: dict[str, tuple[QWidget, str, dict[str, Any]]] = {}
        self._applying = False
        self._loaded: dict[str, Any] = {}
        self._timer = QTimer()
        self._timer.setSingleShot(True)
        self._timer.setInterval(_SAVE_DELAY_MS)
        self._timer.timeout.connect(self.save)

    # ---------- 绑定 ----------
    def bind(
        self,
        key: str,
        widget: QWidget,
        *,
        kind: str = "auto",
        rolling_today: bool = False,
        restore: bool = True,
    ) -> None:
        """绑定控件：变化时保存；``restore=False`` 只保存不恢复（值由页面自己决定）。"""
        real_kind = _widget_kind(widget) if kind == "auto" else kind
        self._bindings[key] = (
            widget,
            real_kind,
            {"rolling_today": bool(rolling_today), "restore": bool(restore)},
        )
        _change_signal(widget, real_kind).connect(lambda *_: self._on_changed())

    def bind_checked(self, key: str, boxes: list[tuple[str, QCheckBox]]) -> None:
        """把一组按名字勾选的复选框存成 "<key>.<name>": bool。"""
        for name, box in boxes:
            self.bind(f"{key}.{name}", box)

    # ---------- 读写 ----------
    @property
    def data(self) -> dict[str, Any]:
        return self._loaded

    def restore(self) -> dict[str, Any]:
        self._loaded = load_page_state(self.context.root_dir, self.name)
        self._apply(self._loaded)
        return self._loaded

    def apply_values(self, state: dict[str, Any] | None = None) -> None:
        """在控件选项（下拉项）填好之后再套用一次已保存的值。"""
        self._apply(self._loaded if state is None else state)

    def _apply(self, state: dict[str, Any]) -> None:
        if not state:
            return
        saved_day = str(state.get("saved_at") or "")[:10]
        self._applying = True
        try:
            for key, (widget, kind, opt) in self._bindings.items():
                if key not in state or not opt.get("restore", True):
                    continue
                value = state[key]
                if kind == "date" and opt.get("rolling_today") and str(value) == saved_day:
                    value = date.today().isoformat()
                widget.blockSignals(True)
                try:
                    _write_widget(widget, kind, value)
                finally:
                    widget.blockSignals(False)
        finally:
            self._applying = False

    def _read_values(self) -> dict[str, Any]:
        state: dict[str, Any] = {}
        for key, (widget, kind, _opt) in self._bindings.items():
            state[key] = _read_widget(widget, kind)
        if self.extra is not None:
            try:
                state.update(self.extra())
            except Exception as exc:  # noqa: BLE001 - 额外字段收集失败不该丢主设置
                logger.warning("收集页面附加设置失败 {}: {}", self.name, exc)
        return state

    # ---------- 保存 ----------
    def _on_changed(self) -> None:
        if self._applying:
            return
        self._timer.start()

    def touch(self) -> None:
        """手动登记的动态控件（如可增删的腿）改了就排一次保存。"""
        self._on_changed()

    def save(self) -> None:
        self._timer.stop()
        if self._applying:
            return
        state = self._read_values()
        state["version"] = 1
        state["saved_at"] = datetime.now().isoformat(timespec="seconds")
        try:
            atomic_write_json(page_state_path(self.context.root_dir, self.name), state)
        except Exception as exc:  # noqa: BLE001 - 写配置失败不打断操作
            logger.warning("写页面配置失败 {}: {}", self.name, exc)
            return
        self._loaded = state

    def flush(self) -> None:
        self.save()
