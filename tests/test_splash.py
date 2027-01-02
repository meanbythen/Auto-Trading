"""启动画面：双击后最早显示、可刷新状态、主窗口出来就关；接口接线检查。"""

from __future__ import annotations

import inspect
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_splash_lifecycle(qapp) -> None:
    from splash_screen import show_splash

    handle = show_splash()
    assert handle is not None
    assert handle.is_visible()
    handle.set_status("正在加载页面：运行…")
    assert "运行" in handle.status_text
    handle.finish()
    assert not handle.is_visible()
    handle.close()  # 再关一次也不报错


def test_splash_handle_swallows_ui_errors() -> None:
    from splash_screen import SplashHandle

    class Broken:
        status_text = "坏了"

        def set_status(self, _text: str) -> None:
            raise RuntimeError("boom")

        def close(self) -> None:
            raise RuntimeError("boom")

        def isVisible(self) -> bool:  # noqa: N802 - Qt 命名
            raise RuntimeError("boom")

    handle = SplashHandle(Broken())
    assert handle.status_text == "坏了"
    assert handle.is_visible() is False
    handle.set_status("x")
    handle.close()
    handle.finish()


def test_entry_and_app_accept_splash_wiring() -> None:
    import app_entry
    from src.qt_ui import run_app
    from src.qt_ui.app import MainWindow
    from src.qt_ui.app import main as app_main

    assert app_entry._want_gui([]) is True
    assert app_entry._want_gui(["--once"]) is False
    assert app_entry._want_gui(["--tick-status"]) is False
    assert app_entry._want_gui(["--gui"]) is True
    assert "splash" in inspect.signature(run_app).parameters
    assert "splash" in inspect.signature(app_main).parameters
    assert "progress" in inspect.signature(MainWindow.__init__).parameters
