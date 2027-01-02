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


def _want_gui(argv: list[str]) -> bool:
    """无参数或显式 --gui → 开界面；--once / --sim-test / tick 命令 → 命令行。"""
    gui_flags = ("--gui", "--view-only", "--no-single-instance")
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


def _close_splash(splash: object | None) -> None:
    close = getattr(splash, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # noqa: BLE001 - 关启动画面失败不影响退出
            pass


def main() -> int:
    argv = sys.argv[1:]

    # 调试/测试模式 flag：跳过单实例锁。从 argv 剔掉不让后面 argparse 看到，
    # 但显式把意图传给 acquire 的 allow_multi 参数。
    allow_multi = False
    if "--no-single-instance" in argv:
        argv = [a for a in argv if a != "--no-single-instance"]
        allow_multi = True

    if "--sim-counter" in argv:
        # 程序自测柜台由交易台在独立进程里启动；不能走单实例拦截，否则会被主界面挡住。
        from src.utils.config_loader import ensure_runtime_layout

        ensure_runtime_layout()
        from src.trader.sim_counter import main as counter_main

        counter_main([arg for arg in argv if arg != "--sim-counter"])
        return 0

    if "--pick-coords" in argv:
        # 主界面点「标定下单坐标」时会再开一个自己。这里只弹标定窗口，不再打开主界面。
        from src.utils.config_loader import ensure_runtime_layout

        ensure_runtime_layout()
        from src.qt_ui.widgets.coord_picker import main as pick_main

        pick_main()
        return 0

    gui = _want_gui(argv)
    splash: object | None = None
    if gui:
        # 双击启动后尽量先把启动画面弹出来，再去加载配置和界面，
        # 避免用户等启动时误以为程序没启动成功。
        try:
            from splash_screen import show_splash

            splash = show_splash()
        except Exception:  # noqa: BLE001 - 启动画面只是提示，失败不影响正常启动
            splash = None

    def _boot(message: str) -> None:
        setter = getattr(splash, "set_status", None)
        if callable(setter):
            try:
                setter(message)
            except Exception:  # noqa: BLE001
                pass

    try:
        _boot("正在准备运行环境…")
        from src.utils.config_loader import ensure_runtime_layout

        ensure_runtime_layout()

        # 真正会操作交易账户的入口才拦：同一时间只能有一个进程。
        from src.utils.view_only import enable as enable_view_only, enabled as view_only

        # 60.22.12: 启动时打印 view_only 状态，方便诊断启动常驻为什么置灰
        print(
            f"[启动] view_only={view_only()}  argv={argv!r}  "
            f"AUTO_TRADING_VIEW_ONLY={os.environ.get('AUTO_TRADING_VIEW_ONLY', '(not set)')!r}",
            file=sys.stderr,
            flush=True,
        )

        # 只读预览不碰交易，允许和正在运行的实例并存，也就不占单实例锁。
        if "--view-only" in argv:
            enable_view_only()

        _boot("正在检查运行实例…")
        from src.utils.single_instance import acquire

        if not view_only() and not acquire(allow_multi=allow_multi, argv=argv):
            _close_splash(splash)
            message = "程序已在运行：同一时间只能有一个实例操作交易账户，请先关闭另一个窗口。"
            print(message, file=sys.stderr)
            if gui:
                try:
                    # 系统自带 tkinter：只弹错误框，不是旧 CustomTkinter 主界面
                    import tkinter as tk
                    from tkinter import messagebox

                    root = tk.Tk()
                    root.withdraw()
                    messagebox.showerror("Auto-Trading", message)
                    root.destroy()
                except Exception:  # noqa: BLE001
                    pass
            return 2

        if gui:
            _boot("正在加载界面模块…")
            try:
                from src.qt_ui import run_app as qt_run_app

                qt_run_app(splash=splash)
            except ImportError as exc:
                _close_splash(splash)
                print(f"PySide6 界面不可用（{exc}）。", file=sys.stderr)
                return 1
            return 0

        from src.main import main as cli_main

        cli_main()
        return 0
    except BaseException:
        _close_splash(splash)
        raise


if __name__ == "__main__":
    # Windows 打包后交叉测试用 spawn 起子进程，必须先接管
    # --multiprocessing-fork，否则子进程会再开一次主界面。
    import multiprocessing

    multiprocessing.freeze_support()
    raise SystemExit(main())
