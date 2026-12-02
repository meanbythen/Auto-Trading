"""
只读预览模式（旧版界面用）。

功能：给旧版加 --view-only 时只显示界面，不登录柜台、不启动常驻、不下单；
     也不申请单实例锁，因此可以和正在运行的新版同时开着做界面对比。
原理：启动时设置环境变量，所有会登录或发单的入口先看这个开关。
"""

from __future__ import annotations

import os

_ENV = "AUTO_TRADING_VIEW_ONLY"


def enable() -> None:
    """打开只读预览（进程内有效）。"""
    os.environ[_ENV] = "1"


def enabled() -> bool:
    """当前进程是否是只读预览模式。"""
    return str(os.environ.get(_ENV) or "").strip().lower() in {"1", "true", "yes", "on"}
