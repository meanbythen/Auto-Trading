"""
允许用下面两种方式启动图形界面：

  1) 推荐（在项目根目录）:
       python -m src.ui

  2) 在 Cursor 里直接点运行本文件也可以
"""

from __future__ import annotations

import sys
from pathlib import Path


def _ensure_project_root_on_path() -> None:
    """把项目根目录加入 sys.path，这样直接运行本文件时也能 import src。"""
    # 本文件在 src/ui/ 下，向上两级 = Auto-Trading/
    root = Path(__file__).resolve().parents[2]
    root_str = str(root)
    if root_str not in sys.path:
        sys.path.insert(0, root_str)


_ensure_project_root_on_path()


def _refuse_second_instance() -> None:
    """已有实例在跑：不加载界面，直接提示并退出。"""
    message = "程序已在运行：同一时间只能有一个实例操作交易账户，请先关闭另一个窗口。"
    print(message, file=sys.stderr)
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("Auto-Trading", message)
        root.destroy()
    except Exception:  # noqa: BLE001
        pass


if __name__ == "__main__":
    from src.utils.view_only import enable as _enable_view_only, enabled as _view_only

    if "--view-only" in sys.argv[1:]:
        _enable_view_only()

    # 旧版入口和 exe 入口共用同一把锁；只读预览不开交易，允许和新版并存。
    if not _view_only():
        from src.utils.single_instance import acquire

        if not acquire(argv=sys.argv[1:]):
            _refuse_second_instance()
            sys.exit(2)

    # 直接运行时没有包上下文，不能用相对导入 from .app
    from src.ui.app import main  # noqa: E402

    main()
