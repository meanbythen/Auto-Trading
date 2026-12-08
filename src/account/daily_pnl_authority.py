"""
当日盈亏权威口径（熔断 / 展示分开）。

功能：
  - 已实现：账本开平配对 + 手续费（today_realized_pnl）
  - 盯市：华泰优先柜台 broker_day_pnl；没有快照时可用本地 MTM 仅作展示
  - 熔断：华泰只认柜台盯市；非华泰认已实现。本地 tick MTM 不得写入熔断。

原理：以前柜台同步和 tick MTM 都会 set_daily_pnl，数字来回跳。
现在调度侧写熔断必须走 apply_fuse，避免第三处再偷偷覆盖。
"""

from __future__ import annotations

from typing import Any

from src.account.broker_pnl import broker_day_pnl
from src.account.signal_book import today_realized_pnl


def is_ctp_funding(book: dict[str, Any] | None) -> bool:
    """这本账是否华泰资金口径（funding=ctp）。"""
    return isinstance(book, dict) and str(book.get("funding") or "") == "ctp"


def realized_pnl(
    book: dict[str, Any] | None,
    multipliers: dict[str, float] | None = None,
    day: Any = None,
) -> float:
    """今日已实现净盈亏（账本）。没有账本时返回 0。可传 day 指定自然日。"""
    if not isinstance(book, dict):
        return 0.0
    if day is not None:
        return float(today_realized_pnl(book, multipliers, day))
    return float(today_realized_pnl(book, multipliers))


def mark_pnl(
    book: dict[str, Any] | None,
    *,
    broker_snap: dict[str, Any] | None = None,
    local_mtm: float | None = None,
) -> float | None:
    """
    今日盯市（展示用）。

    华泰：柜台快照算得出就用柜台；否则用 local_mtm（若有）。
    非华泰：与已实现同口径（没有独立柜台盯市）。
    都没有时返回 None。
    """
    if is_ctp_funding(book):
        snap = broker_snap
        if snap is None and isinstance(book, dict):
            raw = book.get("ctp_snapshot")
            snap = raw if isinstance(raw, dict) else None
        day = broker_day_pnl(snap)
        if day is not None:
            return float(day)
        if local_mtm is not None:
            return round(float(local_mtm), 2)
        return None
    if not isinstance(book, dict):
        return None
    return realized_pnl(book)


def fuse_pnl(
    book: dict[str, Any] | None,
    *,
    broker_snap: dict[str, Any] | None = None,
    current_fuse: float | None = None,
) -> float | None:
    """
    日亏熔断应采用的数字。

    华泰：有柜台结果才更新；算不出则返回 None（调用方保持 current_fuse，不瞎改）。
    非华泰：账本已实现。
    """
    if is_ctp_funding(book):
        snap = broker_snap
        if snap is None and isinstance(book, dict):
            raw = book.get("ctp_snapshot")
            snap = raw if isinstance(raw, dict) else None
        day = broker_day_pnl(snap)
        if day is None:
            return None
        return float(day)
    if not isinstance(book, dict):
        return current_fuse
    return realized_pnl(book)


def apply_fuse(
    risk: Any,
    value: float | None,
    *,
    log: bool = False,
) -> bool:
    """
    唯一建议的熔断写入入口：value 为 None 时不改。

    返回是否真的写进了 risk。
    """
    if value is None or risk is None:
        return False
    if not hasattr(risk, "set_daily_pnl"):
        return False
    try:
        current = float(getattr(risk, "daily_pnl", 0) or 0)
    except (TypeError, ValueError):
        current = 0.0
    try:
        target = round(float(value), 2)
    except (TypeError, ValueError):
        return False
    if abs(current - target) < 0.01:
        return False
    risk.set_daily_pnl(target, log=log)
    return True
