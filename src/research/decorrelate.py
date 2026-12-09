"""因子去同质：相关过高时只留样本外更稳的一条。

用途：扫描进池、ML 组合回测共用，避免 mom 与 Donchian 这类高度同质腿
把权重/投票冲成「假分散」。
原理：两两算 Spearman |corr|，超过阈值时按 ICIR（或 |IC|）保留更强的一条。
不做震荡新引擎；回归风格因子若进池，仍走同一去同质规则。
"""

from __future__ import annotations

from typing import Any, Iterable

import pandas as pd
from loguru import logger

# 默认：|corr|≥0.7 视为同质（与 60.23.7 诊断 mom↔donchian≈0.77 对齐）
DEFAULT_CORR_MAX = 0.70


def _score(row: dict[str, Any]) -> float:
    """越大越优先保留。优先 ICIR，其次 |IC|，再次两半 |t| 之和。"""
    for key in ("icir", "ic_ir", "ICIR"):
        if row.get(key) is not None:
            try:
                return abs(float(row[key]))
            except (TypeError, ValueError):
                pass
    for key in ("ic_mean", "ic", "lock_ic", "wfa_test_ic"):
        if row.get(key) is not None:
            try:
                return abs(float(row[key]))
            except (TypeError, ValueError):
                pass
    try:
        return abs(float(row.get("t_first") or 0)) + abs(float(row.get("t_second") or 0))
    except (TypeError, ValueError):
        return 0.0


def decorrelate_factor_frame(
    frame: pd.DataFrame,
    *,
    scores: dict[str, float] | None = None,
    corr_max: float = DEFAULT_CORR_MAX,
) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    """对因子列两两去同质，返回保留后的 DataFrame 与踢出说明。

    scores: 列名 → 优先级分；缺省时用列与自身方差代理（无信息时按列顺序）。
    """
    if frame is None or frame.empty or frame.shape[1] <= 1:
        return frame.copy() if frame is not None else pd.DataFrame(), []

    cols = list(frame.columns)
    rank = {c: float((scores or {}).get(c, 0.0)) for c in cols}
    # 稳定排序：分高优先；同分按列名
    order = sorted(cols, key=lambda c: (-rank[c], str(c)))
    kept: list[str] = []
    dropped: list[dict[str, Any]] = []
    corr = frame[order].corr(method="spearman").abs()

    for col in order:
        clash = None
        clash_corr = 0.0
        for prev in kept:
            try:
                value = float(corr.loc[col, prev])
            except Exception:  # noqa: BLE001
                continue
            if pd.isna(value):
                continue
            if value >= float(corr_max):
                clash = prev
                clash_corr = value
                break
        if clash is not None:
            dropped.append(
                {
                    "dropped": col,
                    "kept": clash,
                    "corr": round(clash_corr, 4),
                    "score_dropped": rank.get(col, 0.0),
                    "score_kept": rank.get(clash, 0.0),
                }
            )
            logger.info(
                "去同质：丢掉 {}（与 {} |corr|={:.2f}≥{:.2f}）",
                col,
                clash,
                clash_corr,
                corr_max,
            )
            continue
        kept.append(col)

    return frame[kept].copy(), dropped


def decorrelate_regularities(
    items: Iterable[Any],
    frames_by_id: dict[str, pd.Series],
    *,
    corr_max: float = DEFAULT_CORR_MAX,
) -> tuple[list[Any], list[Any], list[dict[str, Any]]]:
    """对 Regularity / 池条目列表去同质。

    frames_by_id: 因子 id → 序列（已对齐）。
    返回 (保留列表, 因同质踢到观察的列表, 踢出说明)。
    """
    items = list(items)
    if len(items) <= 1:
        return items, [], []

    def _item_id(item: Any) -> str:
        if isinstance(item, dict):
            return str(item.get("clean_id") or item.get("id") or "")
        return str(getattr(item, "id", "") or "")

    def _details(item: Any) -> dict[str, Any]:
        if isinstance(item, dict):
            return dict(item.get("details") or item)
        return dict(getattr(item, "details", None) or {})

    usable: list[tuple[str, Any]] = []
    series_map: dict[str, pd.Series] = {}
    for item in items:
        iid = _item_id(item).split("|h")[0]
        series = frames_by_id.get(iid) or frames_by_id.get(_item_id(item))
        if series is None or len(series.dropna()) < 30:
            usable.append((_item_id(item), item))
            continue
        series_map[iid] = series
        usable.append((iid, item))

    if len(series_map) <= 1:
        return items, [], []

    frame = pd.DataFrame(series_map)
    scores = {iid: _score(_details(item)) for iid, item in usable if iid in series_map}
    kept_frame, dropped_info = decorrelate_factor_frame(frame, scores=scores, corr_max=corr_max)
    kept_ids = set(kept_frame.columns)
    dropped_ids = {row["dropped"] for row in dropped_info}

    kept_items: list[Any] = []
    observe_items: list[Any] = []
    for iid, item in usable:
        if iid in dropped_ids:
            if isinstance(item, dict):
                row = dict(item)
                row["verdict"] = "observe"
                row.setdefault("details", {})
                if isinstance(row["details"], dict):
                    row["details"] = dict(row["details"])
                    row["details"]["decorrelate_drop"] = True
                observe_items.append(row)
            else:
                details = dict(getattr(item, "details", None) or {})
                details["decorrelate_drop"] = True
                # Regularity 是 dataclass，尽量原地改 details
                try:
                    item.details = details  # type: ignore[attr-defined]
                    item.verdict = "observe"  # type: ignore[attr-defined]
                except Exception:  # noqa: BLE001
                    pass
                observe_items.append(item)
        elif iid in kept_ids or iid not in series_map:
            kept_items.append(item)
        else:
            kept_items.append(item)

    return kept_items, observe_items, dropped_info
