"""Qt 界面：PySide6 + Qt Widgets，视觉对齐 RetQuant 深色研究台。"""

from __future__ import annotations

from typing import Any

__all__ = ["run_app"]


def run_app(splash: Any = None) -> None:
    """启动 Qt 界面（延迟导入，避免无 GUI 环境误加载）。"""
    from .app import main

    main(splash=splash)
