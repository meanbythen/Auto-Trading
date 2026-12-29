from __future__ import annotations

from collections.abc import Callable


class PipelineCancelled(Exception):
    """用户主动停止长时间研究任务（协作式取消）。"""


def check_cancel(cancel: Callable[[], bool] | None) -> None:
    """取消回调返回 True 时抛出 PipelineCancelled，供各计算模块复用。"""
    if cancel is not None and cancel():
        raise PipelineCancelled()
