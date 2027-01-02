"""数据类页面共用的小控件与文案助手。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger
from PySide6.QtCore import QDate, QTime
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QTimeEdit, QWidget

from src.qt_ui.pages.backtest_page import date_edit, date_text
from src.qt_ui.theme import tokens as T
from src.qt_ui.widgets.dialogs import wrap_slot

PLACEHOLDER_SYMBOL = "（还没有）"


class OptionalDateTime(QWidget):
    """可空的时间段一端：勾「不限」就返回空字符串。"""

    def __init__(self, *, default: QDate | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.any_check = QCheckBox("不限")
        self.any_check.setChecked(True)
        row.addWidget(self.any_check)
        self.date_edit = date_edit(default or QDate.currentDate())
        row.addWidget(self.date_edit)
        self.time_edit = QTimeEdit()
        self.time_edit.setDisplayFormat("HH:mm")
        self.time_edit.setTime(QTime.currentTime())
        row.addWidget(self.time_edit)
        row.addStretch(1)
        self.any_check.toggled.connect(self._on_toggle)
        self._on_toggle(True)

    @wrap_slot
    def _on_toggle(self, checked: bool) -> None:
        self.date_edit.setEnabled(not checked)
        self.time_edit.setEnabled(not checked)

    def value(self) -> str:
        if self.any_check.isChecked():
            return ""
        return f"{date_text(self.date_edit)} {self.time_edit.time().toString('HH:mm')}:00"


def _time_edit(default: QTime) -> QTimeEdit:
    edit = QTimeEdit()
    edit.setDisplayFormat("HH:mm")
    edit.setTime(default)
    return edit


def _dim(text: str) -> QLabel:
    label = QLabel(text)
    label.setStyleSheet(f"color: {T.TEXT_SECONDARY};")
    return label


def _note(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("CardNote")
    label.setWordWrap(True)
    return label


def open_local_file(path: Path | str) -> bool:
    """用系统默认程序打开本地文件；失败只记日志，不抛给界面。"""
    try:
        import os

        os.startfile(str(path))  # type: ignore[attr-defined]  # noqa: S606
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("打开本地文件失败 {}: {}", path, exc)
        return False


def write_activity_log(
    box: Any,
    context: Any,
    text: str,
    *,
    closing: bool = False,
) -> None:
    """把一行结果追加到页面右侧账本，并转一份到全局日志。"""
    if closing:
        return
    box.appendPlainText(f"{datetime.now():%H:%M:%S}  {text}")
    bar = box.verticalScrollBar()
    bar.setValue(bar.maximum())
    try:
        context.emit_log(text)
    except Exception:  # noqa: BLE001 - 日志桥已断开时只留页面账本
        logger.info(text)
