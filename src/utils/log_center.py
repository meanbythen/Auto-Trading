"""日志中心：把日志分成系统 / 运行 / 操作 / 错误四类。

- 系统日志：程序启动退出、配置读写、路径与运行环境、界面框架。
- 运行日志：行情、策略扫描、回测、数据维护等日常运行过程。
- 操作日志：柜台登录、报单/撤单/成交、人工下单与账户操作。
- 错误日志：任何 ERROR 及以上的日志（和前三类是交叉关系，单独落一份文件）。

文件按天切割在 logs/ 下：system_YYYY-MM-DD.log、run_...、action_...、error_...；
界面日志中心打开时读取最近的文件尾巴，运行中再实时追加。
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

CHANNEL_SYSTEM = "system"
CHANNEL_RUN = "run"
CHANNEL_ACTION = "action"
CHANNEL_ERROR = "error"

CHANNEL_ORDER: tuple[str, ...] = (CHANNEL_SYSTEM, CHANNEL_RUN, CHANNEL_ACTION)

CHANNEL_LABELS: dict[str, str] = {
    CHANNEL_SYSTEM: "系统日志",
    CHANNEL_RUN: "运行日志",
    CHANNEL_ACTION: "操作日志",
    CHANNEL_ERROR: "错误日志",
}

# 这些模块每次输出都是交易/登录动作，直接归操作日志。
ALWAYS_ACTION_MODULES: tuple[str, ...] = (
    "src.scheduler.order_executor",
    "src.scheduler.fill_reconcile",
    "src.scheduler.login_flow",
    "src.trader",
    "src.login",
    "src.screen",
)

# 调度主循环既扫信号又执行动作，按消息关键字区分。
CONDITIONAL_ACTION_MODULES: tuple[str, ...] = ("src.scheduler.runner",)
ACTION_KEYWORDS: tuple[str, ...] = (
    "下单",
    "报单",
    "撤单",
    "委托",
    "成交",
    "登录",
    "登出",
    "对账",
    "暂停开",
    "恢复报单",
    "止损单",
    "移仓",
    "换月",
    "清仓",
)

SYSTEM_MODULES: tuple[str, ...] = (
    "src.main",
    "src.app_entry",
    "src.utils",
    "src.kernel",
    "src.qt_ui.app",
    "src.qt_ui.context",
    "src.qt_ui.models",
    "src.qt_ui.theme",
    "src.ui.app",
    "src.ui.bot_worker",
)

LEVEL_RANK: dict[str, int] = {
    "TRACE": 5,
    "DEBUG": 10,
    "INFO": 20,
    "SUCCESS": 25,
    "WARNING": 30,
    "ERROR": 40,
    "CRITICAL": 50,
}

_FILE_LINE_RE = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2}) (?P<time>\d{2}:\d{2}:\d{2})(?:[.,]\d+)? \| "
    r"(?P<level>[A-Z]+)\s*\| (?P<rest>.*)$"
)
_SHORT_LINE_RE = re.compile(
    r"^(?P<time>\d{2}:\d{2}:\d{2})\s*\| (?P<level>[A-Z]+)\s*\| (?P<rest>.*)$"
)


def channel_label(channel: str) -> str:
    return CHANNEL_LABELS.get(channel, "运行日志")


def level_rank(level: str) -> int:
    return LEVEL_RANK.get(str(level or "").upper(), LEVEL_RANK["INFO"])


def classify(name: str, message: str = "") -> str:
    """按模块名和消息关键字归类；错误级别不改变功能分类，错误日志由界面按级别汇总。"""
    module = str(name or "")
    text = str(message or "")
    if module.startswith(ALWAYS_ACTION_MODULES):
        return CHANNEL_ACTION
    if module.startswith(CONDITIONAL_ACTION_MODULES) and any(word in text for word in ACTION_KEYWORDS):
        return CHANNEL_ACTION
    if module.startswith(SYSTEM_MODULES):
        return CHANNEL_SYSTEM
    return CHANNEL_RUN


def classify_record(record: dict[str, Any]) -> str:
    """loguru patcher 用：显式 bind(channel=...) 优先，否则按模块/消息归类。"""
    extra = record.get("extra") or {}
    explicit = str(extra.get("channel") or "").strip()
    if explicit in CHANNEL_LABELS:
        return explicit
    return classify(str(record.get("name") or ""), str(record.get("message") or ""))


def channel_of(record: dict[str, Any]) -> str:
    extra = record.get("extra") or {}
    value = str(extra.get("channel") or "")
    return value if value in CHANNEL_LABELS else classify_record(record)


def normalize_line(line: str, channel_hint: str | None = None) -> tuple[str, str, str, str] | None:
    """把一行日志整理成 (排序键, 类别, 级别, 展示文本)；无法解析的续行返回 None。"""
    text = str(line).rstrip("\r\n")
    if not text.strip():
        return None

    match = _FILE_LINE_RE.match(text)
    if match:
        date = match.group("date")
        clock = match.group("time")
        level = match.group("level").upper()
        rest = match.group("rest")
        channel = channel_hint or CHANNEL_RUN
        message = rest
        parts = rest.split(" | ", 2)
        if parts and parts[0] in CHANNEL_LABELS:
            channel = parts[0]
            body = parts[2] if len(parts) > 2 else (parts[1] if len(parts) > 1 else "")
            message = body.split(" - ", 1)[-1]
        else:
            # 旧版合并日志：trace | 模块:函数 - 消息，按模块名反推类别。
            pieces = rest.split(" - ", 1)
            origin = pieces[0].split(" | ")[-1]
            module = origin.split(":")[0].strip()
            message = pieces[1] if len(pieces) > 1 else rest
            channel = classify(module, message)
        display = f"{date[5:]} {clock} | {level:<7} | {channel_label(channel)} | {message}"
        return f"{date} {clock}", channel, level, display

    match = _SHORT_LINE_RE.match(text)
    if match:
        clock = match.group("time")
        level = match.group("level").upper()
        channel = channel_hint or CHANNEL_RUN
        message = match.group("rest")
        display = f"{datetime.now():%m-%d} {clock} | {level:<7} | {channel_label(channel)} | {message}"
        return f"{datetime.now():%Y-%m-%d} {clock}", channel, level, display
    return None


def _tail_lines(path: Path, max_bytes: int = 384 * 1024) -> list[str]:
    """只读文件尾部，避免日志大了以后整份读进内存。"""
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            if size > max_bytes:
                handle.seek(size - max_bytes)
                handle.readline()  # 丢掉可能被截断的半行
            data = handle.read()
    except OSError:
        return []
    return data.decode("utf-8", errors="replace").splitlines()


def read_recent(
    log_dir: str | Path,
    limit: int = 500,
    channels: Iterable[str] = CHANNEL_ORDER,
) -> list[tuple[str, str, str]]:
    """读取各类日志最近的 limit 行，按时间排序，返回 (类别, 级别, 展示文本)。"""
    directory = Path(log_dir)
    entries: list[tuple[str, str, str, str]] = []
    if not directory.is_dir():
        return []
    for channel in channels:
        files = sorted(directory.glob(f"{channel}_*.log"), key=lambda item: item.stat().st_mtime)[-2:]
        for path in files:
            for raw in _tail_lines(path):
                parsed = normalize_line(raw, channel)
                if parsed is not None:
                    entries.append(parsed)
    if not entries:
        # 升级前只有合并日志：从旧文件里按模块名反推类别，保证日志中心不是空的。
        files = sorted(directory.glob("auto_trading_*.log"), key=lambda item: item.stat().st_mtime)[-1:]
        for path in files:
            for raw in _tail_lines(path):
                parsed = normalize_line(raw, None)
                if parsed is not None:
                    entries.append(parsed)
    entries.sort(key=lambda item: item[0])
    return [(channel, level, display) for _key, channel, level, display in entries[-limit:]]
