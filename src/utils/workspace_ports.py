"""日志和磁盘清理的入口。

功能：按工作区路径去初始化日志，或按保留天数清理旧文件。
原理：这两件事会用到日志模块和清理模块。它们不写在「文件夹在哪」那个文件里，
避免问路径时，检查器认为账本认识了清理和日志。
"""

from __future__ import annotations

from dataclasses import dataclass

from src.utils.workspace_paths import WorkspacePaths


class LogPort:
    """日志端口：初始化与读最近（委托现有 logger / log_center）。"""

    def __init__(self, paths: WorkspacePaths) -> None:
        self.paths = paths

    def setup(self, *, level: str = "INFO") -> None:
        """按这份路径里的 logs 目录建日志。level 是日志级别，例如 INFO。"""
        from src.utils.logger import setup_logger

        setup_logger(log_dir=str(self.paths.logs), level=level)

    def read_recent(self, limit: int = 500) -> list:
        """读最近若干条日志。limit 是最多返回多少条。"""
        from src.utils.log_center import read_recent

        return read_recent(self.paths.logs, limit=limit)


@dataclass
class HousekeepingPolicy:
    """清理政策：保留天数；禁删清单由 housekeeping 实现侧遵守。"""

    log_retention_days: int = 14
    dry_run: bool = False


class HousekeepingPort:
    """磁盘清理端口：包装 run_housekeeping。"""

    def __init__(self, paths: WorkspacePaths) -> None:
        self.paths = paths

    def run(
        self,
        policy: HousekeepingPolicy | None = None,
        *,
        keep_symbols: list[str] | None = None,
    ) -> dict:
        """按政策清理旧日志和缓存。dry_run 为真时只报告将检查的目录，不删文件。"""
        from src.ops.housekeeping import run_housekeeping

        pol = policy or HousekeepingPolicy()
        if pol.dry_run:
            # 干跑：只返回将检查的目录，不删文件
            return {
                "dry_run": True,
                "logs": str(self.paths.logs),
                "data": str(self.paths.data),
                "log_retention_days": pol.log_retention_days,
            }
        return run_housekeeping(
            self.paths.data,
            self.paths.logs,
            keep_symbols=keep_symbols,
            log_retention_days=pol.log_retention_days,
        )
