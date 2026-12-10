"""WorkspacePaths / HousekeepingPort / 页禁内核 import。"""

from __future__ import annotations

from pathlib import Path

from src.utils.workspace_paths import WorkspacePaths
from src.utils.workspace_ports import HousekeepingPolicy, HousekeepingPort


def test_workspace_paths_layout(tmp_path: Path) -> None:
    paths = WorkspacePaths.from_root(tmp_path)
    assert paths.data == tmp_path / "data"
    assert paths.logs == tmp_path / "logs"
    assert paths.klines == tmp_path / "data" / "klines"
    assert paths.bot_state().name == "bot_state.json"
    assert paths.active_account == tmp_path / "data" / "active_account.json"
    assert paths.trading_db == tmp_path / "data" / "trading.db"
    assert paths.intent_dir("ctp_sim") == tmp_path / "data" / "intents" / "ctp_sim"
    assert paths.workbook_export().name.endswith(".xlsx")
    assert paths.events == tmp_path / "data" / "events.jsonl"
    assert paths.market_health == tmp_path / "data" / "market_health.jsonl"
    assert paths.unprotected_positions == tmp_path / "data" / "unprotected_positions.json"
    assert paths.guardian_actions == tmp_path / "data" / "guardian_actions.jsonl"
    assert paths.order_timeline == tmp_path / "data" / "order_timeline.jsonl"
    assert paths.legacy_archive == tmp_path / "data" / "archive" / "legacy_books"
    assert paths.alerts == tmp_path / "data" / "alerts.jsonl"


def test_domain_account_files_use_workspace(tmp_path: Path) -> None:
    from src.domain.accounts import LIVE, active_file, book_file, intent_dir, state_file
    from src.account.trading_db import storage_settings
    from src.ops.alerts import alerts_path
    from src.trader.order_timeline import OrderTimeline

    paths = WorkspacePaths.from_root(tmp_path)
    assert active_file(tmp_path) == paths.active_account
    assert book_file(tmp_path, LIVE).parent == paths.data
    assert state_file(tmp_path, LIVE).parent == paths.data
    assert intent_dir(tmp_path, LIVE) == paths.intent_dir(LIVE)
    assert storage_settings(tmp_path).db_path == paths.trading_db
    assert alerts_path(tmp_path) == paths.alerts
    assert OrderTimeline(tmp_path).path == paths.order_timeline


def test_housekeeping_dry_run(tmp_path: Path) -> None:
    paths = WorkspacePaths.from_root(tmp_path)
    (paths.data).mkdir(parents=True)
    (paths.logs).mkdir(parents=True)
    out = HousekeepingPort(paths).run(HousekeepingPolicy(dry_run=True))
    assert out.get("dry_run") is True


def test_pages_do_not_import_risk_kernels() -> None:
    """P6：页面禁止直接 import guardian / global_manager / order_executor。"""
    root = Path(__file__).resolve().parents[1] / "src" / "qt_ui" / "pages"
    banned = (
        "src.risk.guardian",
        "src.risk.global_manager",
        "src.scheduler.order_executor",
    )
    offenders: list[str] = []
    for path in root.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for name in banned:
            if f"import {name}" in text or f"from {name}" in text:
                offenders.append(f"{path.name}:{name}")
    assert not offenders, f"页面直连内核: {offenders}"
