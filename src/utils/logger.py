"""
日志模块
功能：把运行过程写入控制台和 logs 目录文件，方便事后排查「为什么下了单/为什么没下单」。
原理：使用 loguru，一条配置同时输出到屏幕、按日期滚动的文本日志和结构化 JSONL。
     每条日志都带上当前 trace_id，和 signals/audit_log 里的关联号一致。

v60.29.0 起新增：
  - 全局 sys.excepthook：未捕获异常 → error 日志 + traceback，崩溃也能查栈
  - threading.excepthook：后台线程（CTP 行情/tick 采集等）里的未捕获异常不再静默丢失
  - loguru diagnose=True：异常自动附局部变量值（参数/循环变量），排查条件类问题效率翻倍
"""

from __future__ import annotations

import atexit
import sys
import threading
import traceback as _tb
from pathlib import Path
from typing import Any, Callable

from loguru import logger

from src.kernel.trace import get_trace_id
from src.utils.log_center import CHANNEL_ORDER, channel_of, classify_record

_FILE_FORMAT = (
    "{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | {extra[channel]} | "
    "{extra[trace_id]} | {name}:{function} - {message}"
)


def _inject_trace(record: Any) -> None:
    """给每条日志补 trace_id 和日志类别；显式 logger.bind(channel=...) 时以绑定值为准。"""
    extra = record.setdefault("extra", {})
    extra.setdefault("trace_id", get_trace_id() or "-")
    extra.setdefault("channel", classify_record(record))


def _channel_filter(channel: str) -> Callable[[Any], bool]:
    """每个日志文件只收本类别的记录；用闭包而不是带默认参数的 lambda，便于类型检查。"""

    def _match(record: Any) -> bool:
        return channel_of(record) == channel

    return _match


def _install_exception_hooks() -> None:
    """
    把未捕获异常统一转成 error 日志 + traceback。
    来源：主线程 (sys.excepthook)、后台线程 (threading.excepthook)、
          Qt 槽函数 (QtCore.qInstallMessageHandler / sys.excepthook 兜底)。
    """

    def _format_exc_type(exc_type: type[BaseException] | None) -> str:
        if exc_type is None:
            return "BaseException"
        return f"{exc_type.__module__}.{exc_type.__name__}"

    def _is_exit_signal(exc_type) -> bool:
        """Ctrl+C / 进程退出：不算程序崩溃，避免刷「崩溃未捕获」。"""
        try:
            return isinstance(exc_type, type) and issubclass(exc_type, (KeyboardInterrupt, SystemExit))
        except Exception:  # noqa: BLE001
            return False

    def _is_benign_cancel(exc_type) -> bool:
        """协作式取消（如飞书遥控线程退出）：CancelledError 不是 Exception，易被线程钩子当成崩溃。"""
        try:
            import asyncio

            return isinstance(exc_type, type) and issubclass(exc_type, asyncio.CancelledError)
        except Exception:  # noqa: BLE001
            return False

    def _log_crash(exc_type, exc_value, exc_tb, *, thread: str = "main") -> None:
        # 终端 Ctrl+C、关窗打断 Qt 回调时常见；记一行 info 即可，别当致命崩溃
        if _is_exit_signal(exc_type) or _is_benign_cancel(exc_type):
            logger.info(
                "[正常中断] thread={} exc={}（多半是 Ctrl+C、任务取消或正在退出，不是业务崩溃）",
                thread,
                _format_exc_type(exc_type),
            )
            return
        tb_text = "".join(_tb.format_exception(exc_type, exc_value, exc_tb)) if exc_tb else str(exc_value)
        logger.error(
            "[崩溃未捕获] thread={} exc={} msg={}\n{}",
            thread,
            _format_exc_type(exc_type),
            exc_value,
            tb_text.rstrip(),
        )

    # 主线程（含 Qt 事件循环里未捕获的异常）
    def _sys_hook(exc_type, exc_value, exc_tb):
        _log_crash(exc_type, exc_value, exc_tb, thread="main")
        # KeyboardInterrupt / SystemExit：交给默认钩子结束进程，不再当 error 刷屏
        if _is_exit_signal(exc_type):
            try:
                sys.__excepthook__(exc_type, exc_value, exc_tb)
            except Exception:
                pass
            return
        # 保留默认行为：如果用户没改过 sys.excepthook，原来的默认是打印到 stderr
        if not getattr(_install_exception_hooks, "_prev_sys", None):
            try:
                sys.__excepthook__(exc_type, exc_value, exc_tb)
            except Exception:
                pass

    # 后台线程（CTP 行情 / tick 采集 / 回测 worker 等）
    # Python 3.8+ 有 threading.excepthook，args 属性名是 exc_type / exc_value / exc_traceback
    def _thread_hook(args):
        _log_crash(
            getattr(args, "exc_type", None),
            getattr(args, "exc_value", None),
            getattr(args, "exc_traceback", None),
            thread=(getattr(args.thread, "name", None) or "worker") if hasattr(args, "thread") else "worker",
        )

    try:
        threading.excepthook = _thread_hook
    except AttributeError:
        pass  # Python 3.8 以下没有这个属性

    # 用 setattr：函数对象上挂属性，mypy 不会认成 Callable 的固定字段
    setattr(_install_exception_hooks, "_prev_sys", sys.excepthook)
    sys.excepthook = _sys_hook


def setup_logger(log_dir: str = "logs", level: str = "INFO") -> None:
    """
    初始化全局日志。

    参数:
        log_dir: 日志目录
        level: 日志级别 DEBUG/INFO/WARNING/ERROR
    """
    Path(log_dir).mkdir(parents=True, exist_ok=True)

    # 先移除默认 handler，避免重复打印
    logger.remove()
    logger.configure(patcher=_inject_trace)

    # 全局异常钩子：未捕获异常也能落 error 日志，崩溃不会丢栈
    _install_exception_hooks()
    # 程序退出时让 loguru 把缓冲区刷完（通常不需要，但防万一）
    atexit.register(logger.complete)

    # 控制台：彩色、易读
    # 注意：PyInstaller 无黑框打包（console=False）时 sys.stderr 可能是 None，
    # 不能传给 loguru，否则报 TypeError: Cannot log to objects of type 'NoneType'
    console = sys.stderr or sys.stdout
    if console is not None:
        logger.add(
            console,
            level=level,
            backtrace=True,  # 和 diagnose 配合：回溯更多栈帧
            diagnose=True,   # 异常自动附局部变量值，排查效率翻倍
            format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | "
            "<level>{level: <8}</level> | "
            "<cyan>{extra[trace_id]}</cyan> | "
            "<cyan>{name}</cyan>:<cyan>{function}</cyan> - "
            "<level>{message}</level>",
        )

    # 文件：按天切割，保留 14 天（GUI/EXE 主要看这里或界面日志框）
    logger.add(
        Path(log_dir) / "auto_trading_{time:YYYY-MM-DD}.log",
        level=level,
        backtrace=True,
        diagnose=True,
        rotation="00:00",
        retention="14 days",
        encoding="utf-8",
        enqueue=True,
    )

    # 结构化日志：一行一个 JSON，供审计/指标聚合，不替代上面的文本日志。
    logger.add(
        Path(log_dir) / "structured_{time:YYYY-MM-DD}.jsonl",
        level=level,
        diagnose=True,
        rotation="00:00",
        retention="14 days",
        encoding="utf-8",
        enqueue=True,
        serialize=True,
    )

    # 日志中心：系统 / 运行 / 操作三类分开落盘，错误日志额外再抄一份。
    for channel in CHANNEL_ORDER:
        logger.add(
            Path(log_dir) / f"{channel}_{{time:YYYY-MM-DD}}.log",
            level=level,
            filter=_channel_filter(channel),
            backtrace=True,
            diagnose=True,
            format=_FILE_FORMAT,
            rotation="00:00",
            retention="30 days",
            encoding="utf-8",
            enqueue=True,
        )
    logger.add(
        Path(log_dir) / "error_{time:YYYY-MM-DD}.log",
        level="ERROR",
        backtrace=True,
        diagnose=True,
        format=_FILE_FORMAT,
        rotation="00:00",
        retention="90 days",
        encoding="utf-8",
        enqueue=True,
    )
