"""工作区路径表：日志、数据、账本、清理用目录的唯一来源。

功能：业务与 UI 不手写 \"data/...\" / \"logs\" 相对路径。
原理：以 project root 为根拼绝对路径；打包与开发共用同一套名字。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from src.utils.paths import project_root


@dataclass(frozen=True)
class WorkspacePaths:
    """一次解析，到处复用。"""

    root: Path
    data: Path
    logs: Path
    klines: Path
    export: Path
    ctp_temp: Path
    alerts: Path
    active_account: Path
    intents: Path
    events: Path
    trading_db: Path
    market_health: Path
    unprotected_positions: Path
    guardian_actions: Path
    order_timeline: Path
    legacy_archive: Path

    @classmethod
    def from_root(
        cls,
        root: Path | str | None = None,
        *,
        logs_subdir: str = "logs",
    ) -> "WorkspacePaths":
        base = Path(root) if root is not None else project_root()
        data = base / "data"
        return cls(
            root=base,
            data=data,
            logs=base / logs_subdir,
            klines=data / "klines",
            export=data / "export",
            ctp_temp=data / "ctp",
            alerts=data / "alerts.jsonl",
            active_account=data / "active_account.json",
            intents=data / "intents",
            events=data / "events.jsonl",
            trading_db=data / "trading.db",
            market_health=data / "market_health.jsonl",
            unprotected_positions=data / "unprotected_positions.json",
            guardian_actions=data / "guardian_actions.jsonl",
            order_timeline=data / "order_timeline.jsonl",
            legacy_archive=data / "archive" / "legacy_books",
        )

    def under_data(self, *parts: str) -> Path:
        """data 下任意相对片段，例如 bot_state.json、signal_periods。"""
        path = self.data
        for part in parts:
            path = path / str(part)
        return path

    def bot_state(self, name: str = "bot_state.json") -> Path:
        return self.under_data(name)

    def book_file(self, book_name: str) -> Path:
        return self.under_data(book_name)

    def periods_folder(self, periods_dir: str) -> Path:
        return self.under_data(periods_dir)

    def intent_file(self, intent_name: str) -> Path:
        return self.under_data(intent_name)

    def intent_dir(self, account_id: str) -> Path:
        return self.intents / str(account_id)

    def slippage_csv(self, filename: str = "slippage_fills.csv") -> Path:
        return self.under_data(filename)

    def calibration_json(self, filename: str = "slippage_calibration.json") -> Path:
        return self.under_data(filename)

    def workbook_export(self, filename: str = "Auto-Trading导出.xlsx") -> Path:
        """账户分析默认导出位置（仍在 data/ 根下，与历史文件名一致）。"""
        return self.under_data(filename)

    def with_logs(self, logs: Path | str) -> "WorkspacePaths":
        """仅替换日志目录（配置里改过 logging.dir 时用）。"""
        return WorkspacePaths(
            root=self.root,
            data=self.data,
            logs=Path(logs),
            klines=self.klines,
            export=self.export,
            ctp_temp=self.ctp_temp,
            alerts=self.alerts,
            active_account=self.active_account,
            intents=self.intents,
            events=self.events,
            trading_db=self.trading_db,
            market_health=self.market_health,
            unprotected_positions=self.unprotected_positions,
            guardian_actions=self.guardian_actions,
            order_timeline=self.order_timeline,
            legacy_archive=self.legacy_archive,
        )


class LogPort:
    """日志端口：初始化与读最近（委托现有 logger / log_center）。"""

    def __init__(self, paths: WorkspacePaths) -> None:
        self.paths = paths

    def setup(self, *, level: str = "INFO") -> None:
        from src.utils import setup_logger

        setup_logger(log_dir=str(self.paths.logs), level=level)

    def read_recent(self, limit: int = 500) -> list:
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
