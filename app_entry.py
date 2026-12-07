"""
打包入口（PyInstaller）
功能：双击 exe 打开图形界面；也可带参数走命令行（--once 等）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _want_legacy_ui(argv: list[str]) -> bool:
    """旧 Tk 界面回退：--legacy-ui、--view-only 或 AUTO_TRADING_UI=tk。"""
    if "--legacy-ui" in argv or "--view-only" in argv:
        return True
    return str(os.environ.get("AUTO_TRADING_UI", "")).strip().lower() == "tk"


def _want_gui(argv: list[str]) -> bool:
    """无参数或显式 --gui → 开界面；--once / --sim-test / tick 命令 → 命令行。"""
    gui_flags = ("--gui", "--legacy-ui", "--view-only", "--no-single-instance")
    if any(f in argv for f in gui_flags):
        return True
    cli_flags = (
        "--once",
        "--sim-test",
        "--sim-counter",
        "-h",
        "--help",
        "--tick-record",
        "--tick-status",
        "--tick-bars",
        "--tick-download",
    )
    if any(a in argv for a in cli_flags):
        return False
    # 打包 exe 默认 GUI；源码直接跑本文件也默认 GUI
    return len(argv) == 0


def main() -> int:
    from src.utils.config_loader import ensure_runtime_layout

    ensure_runtime_layout()
    argv = sys.argv[1:]

    # 调试/测试模式 flag：跳过单实例锁。从 argv 剔掉不让后面 argparse 看到，
    # 但显式把意图传给 acquire 的 allow_multi 参数。
    allow_multi = False
    if "--no-single-instance" in argv:
        argv = [a for a in argv if a != "--no-single-instance"]
        allow_multi = True

    if "--sim-counter" in argv:
        # 程序自测柜台由交易台在独立进程里启动；不能走单实例拦截，否则会被主界面挡住。
        from src.trader.sim_counter import main as counter_main

        counter_main([arg for arg in argv if arg != "--sim-counter"])
        return 0

    if "--pick-coords" in argv:
        # 主界面点「标定下单坐标」时会再开一个自己。这里只弹标定窗口，不再打开主界面。
        from src.qt_ui.widgets.coord_picker import main as pick_main

        pick_main()
        return 0

    # 真正会操作交易账户的入口才拦：同一时间只能有一个进程。
    from src.utils.view_only import enable as enable_view_only, enabled as view_only

    # 60.22.12: 启动时打印 view_only 状态，方便诊断启动常驻为什么置灰
    print(
        f"[启动] view_only={view_only()}  argv={argv!r}  "
        f"AUTO_TRADING_VIEW_ONLY={os.environ.get('AUTO_TRADING_VIEW_ONLY', '(not set)')!r}",
        file=sys.stderr,
        flush=True,
    )

    # 旧版只读预览不碰交易，允许和正在运行的新版并存，也就不占单实例锁。
    if "--view-only" in argv:
        enable_view_only()

    from src.utils.single_instance import acquire

    if not view_only() and not acquire(allow_multi=allow_multi, argv=argv):
        message = "程序已在运行：同一时间只能有一个实例操作交易账户，请先关闭另一个窗口。"
        print(message, file=sys.stderr)
        if _want_gui(argv):
            try:
                import tkinter as tk
                from tkinter import messagebox

                root = tk.Tk()
                root.withdraw()
                messagebox.showerror("Auto-Trading", message)
                root.destroy()
            except Exception:  # noqa: BLE001
                pass
        return 2

    if _want_gui(argv):
        if _want_legacy_ui(argv):
            try:
                from src.qt_ui.widgets.coord_picker import _legacy_unavailable_hint
                # 旧版 Tk UI 已删除，提示并回退到新版
                print("旧版 CustomTkinter 界面已废弃，自动回退到新版 Qt 界面。", file=sys.stderr)
            except ImportError:
                pass
        try:
            from src.qt_ui import run_app as qt_run_app

            qt_run_app()
        except ImportError as exc:
            print(f"PySide6 界面不可用（{exc}），且旧版 Tk 界面已废弃。", file=sys.stderr)
            return 1
        return 0

    from src.main import main as cli_main

    cli_main()
    return 0


if __name__ == "__main__":
    # Windows 打包后交叉测试用 spawn 起子进程，必须先接管
    # --multiprocessing-fork，否则子进程会再开一次主界面。
    import multiprocessing

    multiprocessing.freeze_support()
    raise SystemExit(main())
