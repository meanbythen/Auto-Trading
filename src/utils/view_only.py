"""
只读预览模式。

功能：启动时加 --view-only（或环境变量 AUTO_TRADING_VIEW_ONLY=1）只显示界面与本地数据，
     不登录柜台、不启动常驻、不下单；也不申请单实例锁，可与正在运行的实例并存查看。
原理：进程内设环境变量，所有会登录或发单的入口先看这个开关。

60.22.12: enable() 被调时会打印调用栈到 stderr，方便追踪谁开了只读模式。
"""

from __future__ import annotations

import os
import sys
import traceback

_ENV = "AUTO_TRADING_VIEW_ONLY"
_CHECKED = False  # enabled() 每次进程只 warn 一次


def enable() -> None:
    """打开只读预览（进程内有效）。

    60.22.12: 打印调用栈到 stderr，方便追踪是谁开的。
    """
    caller = traceback.extract_stack(limit=3)[-2]  # 调用 enable() 的那一行
    print(
        f"[view_only] ⚠️ enabled() called by "
        f"{caller.filename}:{caller.lineno} ({caller.name})",
        file=sys.stderr,
        flush=True,
    )
    os.environ[_ENV] = "1"


def enabled() -> bool:
    """当前进程是否是只读预览模式。

    60.22.12: 如果环境变量是 True，第一次调用时打印来源（argv / env / 未知）。
    """
    global _CHECKED
    is_on = str(os.environ.get(_ENV) or "").strip().lower() in {"1", "true", "yes", "on"}
    if is_on and not _CHECKED:
        _CHECKED = True
        source = "env.AUTO_TRADING_VIEW_ONLY=1"
        # 检查 argv 来源
        try:
            if "--view-only" in sys.argv:
                source = f"argv 包含 --view-only (sys.argv={sys.argv!r})"
        except Exception:  # noqa: BLE001
            pass
        print(
            f"[view_only] 当前进程处于只读预览模式 — 来源：{source}",
            file=sys.stderr,
            flush=True,
        )
        print(
            "[view_only] 启动常驻会被禁用。要启动常驻请关闭当前进程，"
            "去掉 --view-only 参数或 AUTO_TRADING_VIEW_ONLY 环境变量后重开。",
            file=sys.stderr,
            flush=True,
        )
    return is_on
