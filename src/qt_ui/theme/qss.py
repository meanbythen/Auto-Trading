"""QSS 模板加载与令牌替换。"""

from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtGui import QColor, QPalette

from . import tokens as T
from .tokens import qss_vars

_TOKEN_RE = re.compile(r"\{\{(\w+)\}\}")


def load_qss() -> str:
    """读取 style.qss 并替换 {{token}}；缺令牌保留原样，方便发现漏配。"""
    path = Path(__file__).with_name("style.qss")
    text = path.read_text(encoding="utf-8")
    values = qss_vars()

    def _sub(match: re.Match[str]) -> str:
        return values.get(match.group(1), match.group(0))

    return _TOKEN_RE.sub(_sub, text)


def _dark_palette() -> QPalette:
    """Fusion 原生控件（含 QMessageBox）也走深色，避免浅底浅字。"""
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(T.SURFACE_1))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(T.TEXT))
    palette.setColor(QPalette.ColorRole.Base, QColor(T.SURFACE_2))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(T.SURFACE_1))
    palette.setColor(QPalette.ColorRole.Text, QColor(T.TEXT))
    palette.setColor(QPalette.ColorRole.Button, QColor(T.SURFACE_1))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(T.TEXT))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(T.SURFACE_3))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(T.TEXT))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(T.ACCENT))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(T.ACCENT_TEXT))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(T.TEXT_MUTED))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor(T.TEXT_MUTED))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor(T.TEXT_MUTED))
    return palette


def apply_theme(app) -> None:
    """Fusion + 深色调色板 + QSS，避免 Windows 浅色系统主题污染。"""
    app.setStyle("Fusion")
    app.setPalette(_dark_palette())
    app.setStyleSheet(load_qss())
