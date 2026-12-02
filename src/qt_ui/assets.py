"""应用图标定位：源码运行与 PyInstaller 打包后都能找到同一份资源。"""

from __future__ import annotations

import sys
from pathlib import Path


def app_icon_path(name: str = "app.png") -> Path | None:
    """返回 assets/icon 下的图标文件；找不到返回 None（界面照常启动）。"""
    roots: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(Path(meipass))
    roots.append(Path(__file__).resolve().parents[2])
    for root in roots:
        path = root / "assets" / "icon" / name
        if path.exists():
            return path
    return None
