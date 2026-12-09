"""
系统界面偏好：开机自启、最小化到托盘。

偏好写在 data/system_ui_prefs.json（整文件覆盖，不会追加膨胀）。
开机自启只写入当前用户 HKCU Run，启动后只开界面、不自动常驻。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from loguru import logger

# 注册表启动项名称（当前用户）
AUTOSTART_VALUE_NAME = "AutoTrading"
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

DEFAULT_PREFS: dict[str, Any] = {
    "launch_at_startup": False,
    "minimize_to_tray": False,
}


def system_ui_prefs_path(root: Path | str) -> Path:
    """系统界面偏好文件路径。"""
    return Path(root) / "data" / "system_ui_prefs.json"


def load_system_ui_prefs(root: Path | str) -> dict[str, Any]:
    """读系统偏好；缺文件或损坏时返回默认（两项都关）。"""
    path = system_ui_prefs_path(root)
    out = dict(DEFAULT_PREFS)
    if not path.is_file():
        return out
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("读系统界面偏好失败 {}: {}", path, exc)
        return out
    if not isinstance(raw, dict):
        return out
    out["launch_at_startup"] = bool(raw.get("launch_at_startup", False))
    out["minimize_to_tray"] = bool(raw.get("minimize_to_tray", False))
    return out


def save_system_ui_prefs(root: Path | str, prefs: dict[str, Any]) -> Path:
    """覆盖写入系统偏好；只保留已知字段。"""
    path = system_ui_prefs_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "launch_at_startup": bool(prefs.get("launch_at_startup", False)),
        "minimize_to_tray": bool(prefs.get("minimize_to_tray", False)),
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def project_root_from_package() -> Path:
    """源码包所在项目根（src/qt_ui → 上两级）。"""
    return Path(__file__).resolve().parents[2]


def build_autostart_command(
    *,
    frozen: bool | None = None,
    executable: str | None = None,
    entry_script: Path | str | None = None,
) -> str:
    """拼开机启动命令行（带引号，可写入注册表）。

    - 打包 exe：直接跑 sys.executable
    - 源码：python.exe + 项目根下的 app_entry.py
    """
    is_frozen = bool(getattr(sys, "frozen", False) if frozen is None else frozen)
    exe = str(executable if executable is not None else sys.executable)
    if is_frozen:
        return f'"{exe}"'
    entry = Path(entry_script) if entry_script is not None else (project_root_from_package() / "app_entry.py")
    return f'"{exe}" "{entry.resolve()}"'


def autostart_supported() -> bool:
    """本机是否支持写入开机启动项（仅 Windows）。"""
    return sys.platform.startswith("win")


def set_launch_at_startup(enabled: bool, *, command: str | None = None) -> None:
    """启用/关闭当前用户开机启动项。非 Windows 或不支持时抛 OSError。"""
    if not autostart_supported():
        raise OSError("开机自动启动仅支持 Windows")
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - 非 Windows
        raise OSError("当前环境没有 winreg，无法写开机启动") from exc

    key = winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        _RUN_KEY,
        0,
        winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE,
    )
    try:
        if enabled:
            cmd = command if command is not None else build_autostart_command()
            winreg.SetValueEx(key, AUTOSTART_VALUE_NAME, 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(key, AUTOSTART_VALUE_NAME)
            except FileNotFoundError:
                pass
    finally:
        winreg.CloseKey(key)


def is_launch_at_startup_enabled() -> bool:
    """注册表里是否已有本程序的开机启动项。"""
    if not autostart_supported():
        return False
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return False
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_QUERY_VALUE)
    except OSError:
        return False
    try:
        winreg.QueryValueEx(key, AUTOSTART_VALUE_NAME)
        return True
    except FileNotFoundError:
        return False
    finally:
        winreg.CloseKey(key)
