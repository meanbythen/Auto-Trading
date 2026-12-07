"""仿真柜台进程管理。

柜台是独立本机进程；这里只负责进程管理和查看柜台原始状态，不参与报单状态迁移。
关闭本窗口会保留柜台，退出主程序时只回收由本程序启动的进程。
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from src.trader.sim_counter import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    PROTOCOL_VERSION,
    SERVICE_NAME,
    request_once,
)
from src.utils.paths import project_root

# 跟随天勤：柜台进程自己不登录天勤（同账号会顶掉挂机/实盘的行情连接），
# 由启动它的程序进程拉 TQ 实时盘口再推给柜台。和挂机在同一进程时共用一条连接。
FOLLOW_INTERVAL_SEC = 2.0


class SimCounterController:
    """管理一个回环地址柜台；process 非空表示进程由本控制器启动。"""

    def __init__(self, root: str | Path, *, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> None:
        self.root = Path(root).resolve()
        self.host = host
        self.port = int(port)
        self.process: subprocess.Popen[str] | None = None

    def _checked(self, data: Any) -> dict[str, Any]:
        row = dict(data or {})
        if row.get("service") != SERVICE_NAME or row.get("protocol") != PROTOCOL_VERSION:
            raise RuntimeError(f"{self.host}:{self.port} 上不是本程序的仿真柜台")
        return row

    def status(self) -> dict[str, Any]:
        return self._checked(
            request_once("status", host=self.host, port=self.port, timeout=1.0)
        )

    def start(self) -> dict[str, Any]:
        if self.process is not None and self.process.poll() is None:
            return self.status()
        self.process = None
        try:
            # 已经运行时直接复用，但不把它标记成本程序拥有的子进程。
            return self.status()
        except OSError:
            pass
        except (RuntimeError, ValueError) as exc:
            raise RuntimeError(f"{self.host}:{self.port} 上的服务不是本程序的仿真柜台：{exc}") from exc

        source_root = Path(__file__).resolve().parents[3]  # qt_ui/widgets → qt_ui → src → project root
        if getattr(sys, "frozen", False):
            # 打包后 sys.executable 是主程序本身；由 app_entry 识别 --sim-counter。
            command = [sys.executable, "--sim-counter"]
        else:
            command = [sys.executable, "-m", "src.trader.sim_counter"]
        command.extend(
            [
                "--root",
                str(self.root),
                "--host",
                self.host,
                "--port",
                str(self.port),
            ]
        )
        self.root.mkdir(parents=True, exist_ok=True)
        self.process = subprocess.Popen(
            command,
            cwd=source_root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        # 首次启动可能被杀毒软件扫描拖慢，等久一点，别把慢当成失败。
        deadline = time.monotonic() + 20.0
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                output = self._read_output()
                self.process = None
                raise RuntimeError(f"仿真柜台启动失败：{output or '子进程已退出'}")
            try:
                return self.status()
            except (OSError, RuntimeError, ValueError) as exc:
                last_error = exc
                time.sleep(0.1)
        output = self._stop_and_read_output()
        raise RuntimeError(
            f"仿真柜台启动超时：{last_error or '没有收到就绪应答'}"
            + (f"。进程输出：{output}" if output else "")
        )

    def _read_output(self) -> str:
        process = self.process
        if process is None or process.stdout is None:
            return ""
        try:
            if process.poll() is None:
                return ""
            return (process.stdout.read() or "").strip()
        except (OSError, ValueError):
            return ""

    def _stop_and_read_output(self) -> str:
        process = self.process
        self.process = None
        if process is None:
            return ""
        try:
            if process.poll() is None:
                process.terminate()
            output, _ = process.communicate(timeout=2)
            return (output or "").strip()
        except (OSError, subprocess.TimeoutExpired):
            try:
                if process.poll() is None:
                    process.kill()
                output, _ = process.communicate(timeout=1)
                return (output or "").strip()
            except (OSError, subprocess.TimeoutExpired):
                return ""

    def stop(self) -> None:
        self.status()
        request_once("stop", host=self.host, port=self.port, timeout=1.0)
        process = self.process
        if process is not None:
            try:
                process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=4)
        self.process = None

    def close_owned(self) -> None:
        """主程序退出时调用；检测到但未由本程序启动的实例不在此回收。"""
        process = self.process
        self.process = None
        if process is None or process.poll() is not None:
            return
        try:
            request_once("stop", host=self.host, port=self.port, timeout=1.0)
            process.wait(timeout=4)
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=4)


def counter_for(master: Any) -> SimCounterController:
    """返回 master 对象持有的 SimCounterController；没有就新建一个。

    master 可以是任何带 ``root_dir`` 属性和 ``__dict__`` 的对象（Qt context 或测试替身都行）。
    """
    controller = getattr(master, "_sim_counter_controller", None)
    if controller is None:
        root = getattr(master, "root_dir", None) or project_root()
        controller = SimCounterController(root)
        master._sim_counter_controller = controller  # type: ignore[attr-defined]
    return controller


def shutdown_owned_counter(master: Any) -> None:
    """关闭 master 启动的仿真柜台；主程序退出时调用。"""
    controller = getattr(master, "_sim_counter_controller", None)
    if controller is not None:
        controller.close_owned()
