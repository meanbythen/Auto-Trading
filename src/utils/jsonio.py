"""JSON 原子写：临时文件写完再 os.replace，回测/研究归档共用一套。

os.replace 在 Windows 上撞到杀软/索引器或别的进程正在读目标文件时会报
WinError 5（拒绝访问）。这类锁通常几十毫秒内释放，重试几次基本能吃掉；
仍失败才向上抛，不能静默改走直接覆盖（会留下半截文件）。
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

_REPLACE_ATTEMPTS = 5
_REPLACE_BACKOFF_SEC = 0.02


def _file_busy(exc: BaseException) -> bool:
    """文件正被占用：权限不足、共享冲突、锁定（杀软/索引器/别的进程在读）。"""
    if isinstance(exc, PermissionError):
        return True
    if isinstance(exc, OSError):
        if getattr(exc, "winerror", None) in (5, 32, 33):
            return True
        if exc.errno in (11, 13, 16):
            return True
    return False


def replace_with_retry(
    src: str | Path,
    dst: Path,
    *,
    attempts: int = _REPLACE_ATTEMPTS,
    backoff_sec: float = _REPLACE_BACKOFF_SEC,
) -> None:
    """重试受瞬时文件锁影响的 os.replace，非「文件忙」错误立即抛出。"""
    attempts = max(1, int(attempts))
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            if not _file_busy(exc) or attempt + 1 >= attempts:
                raise
            time.sleep(backoff_sec * (attempt + 1))


def atomic_write_json(path: Path | str, payload: Any) -> None:
    """原子写 JSON：同目录临时文件写完后替换，失败不留半截文件。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_name = ""
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as handle:
            temp_name = handle.name
            json.dump(payload, handle, ensure_ascii=False, indent=2, allow_nan=False)
        replace_with_retry(temp_name, path)
    finally:
        if temp_name and os.path.exists(temp_name):
            try:
                os.unlink(temp_name)
            except OSError:
                pass
