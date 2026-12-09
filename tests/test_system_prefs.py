"""系统界面偏好：读写与开机启动命令行拼装。"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.qt_ui.system_prefs import (
    AUTOSTART_VALUE_NAME,
    build_autostart_command,
    load_system_ui_prefs,
    save_system_ui_prefs,
    set_launch_at_startup,
)


def test_system_ui_prefs_roundtrip(tmp_path: Path) -> None:
    assert load_system_ui_prefs(tmp_path) == {
        "launch_at_startup": False,
        "minimize_to_tray": False,
    }
    path = save_system_ui_prefs(
        tmp_path,
        {"launch_at_startup": True, "minimize_to_tray": True, "junk": 1},
    )
    assert path.is_file()
    got = load_system_ui_prefs(tmp_path)
    assert got == {"launch_at_startup": True, "minimize_to_tray": True}
    # 再写一次覆盖，不追加历史
    save_system_ui_prefs(tmp_path, {"launch_at_startup": False, "minimize_to_tray": True})
    got2 = load_system_ui_prefs(tmp_path)
    assert got2["launch_at_startup"] is False
    assert got2["minimize_to_tray"] is True


def test_build_autostart_command_frozen() -> None:
    cmd = build_autostart_command(frozen=True, executable=r"C:\App\Auto-Trading.exe")
    assert cmd == r'"C:\App\Auto-Trading.exe"'


def test_build_autostart_command_source() -> None:
    entry = Path(r"D:\Auto-Trading\app_entry.py")
    cmd = build_autostart_command(
        frozen=False,
        executable=r"D:\Auto-Trading\.venv\Scripts\python.exe",
        entry_script=entry,
    )
    assert "python.exe" in cmd
    assert "app_entry.py" in cmd
    assert cmd.startswith('"')


def test_set_launch_at_startup_writes_run_key() -> None:
    """用 mock winreg 验证写/删启动项，不在 CI 真改注册表。"""
    fake_winreg = MagicMock()
    fake_key = MagicMock()
    fake_winreg.OpenKey.return_value = fake_key
    fake_winreg.HKEY_CURRENT_USER = object()
    fake_winreg.KEY_SET_VALUE = 2
    fake_winreg.KEY_QUERY_VALUE = 1
    fake_winreg.REG_SZ = 1

    with patch("src.qt_ui.system_prefs.autostart_supported", return_value=True), patch.dict(
        sys.modules, {"winreg": fake_winreg}
    ):
        set_launch_at_startup(True, command='"C:\\App\\a.exe"')
        fake_winreg.SetValueEx.assert_called()
        # SetValueEx(key, name, reserved, type, value)
        args = fake_winreg.SetValueEx.call_args[0]
        assert args[1] == AUTOSTART_VALUE_NAME
        assert args[4] == '"C:\\App\\a.exe"'
        fake_winreg.CloseKey.assert_called_with(fake_key)

        fake_winreg.DeleteValue.reset_mock()
        set_launch_at_startup(False)
        fake_winreg.DeleteValue.assert_called()


def test_set_launch_at_startup_non_windows() -> None:
    with patch("src.qt_ui.system_prefs.autostart_supported", return_value=False):
        with pytest.raises(OSError, match="Windows"):
            set_launch_at_startup(True)
