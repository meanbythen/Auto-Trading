"""P4：scheduler 业务文件不应再直读日亏根键（端口内部除外）。"""

from __future__ import annotations

from pathlib import Path

_BANNED_SNIPPETS = (
    '.get("max_daily_loss"',
    ".get('max_daily_loss'",
    '["max_daily_loss"]',
    "['max_daily_loss']",
)


def test_scheduler_avoids_bare_max_daily_loss_reads() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "scheduler"
    # risk_orchestrator 已改走 RiskLimitsView；若再出现裸 get 则失败
    offenders: list[str] = []
    for path in root.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for snip in _BANNED_SNIPPETS:
            if snip in text:
                offenders.append(f"{path.name}:{snip}")
    assert not offenders, f"scheduler 仍有裸日亏键: {offenders}"
