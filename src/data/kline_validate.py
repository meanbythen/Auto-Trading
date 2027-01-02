"""多源 K 线校验：覆盖、时间口径、同刻 OHLC、同口径 15 分钟复核与 EMA60/120 交叉。

只读本地库存，不联网、不下单、不改任何 K 线。
复用 quality.inspect_quote_book 的并排结果，再加同参数同预热的 EMA 对照与 15 分钟降级复核。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from src.data.bar_store import BarStore
from src.data.periods import bars_from_lower_bars, canonical_period, period_label
from src.data.quality import (
    COMPARE_SOURCES,
    QuoteQualityBook,
    bar_table_columns,
    inspect_quote_book,
    resolve_tick_mult,
    write_table_sheet,
)
from src.data.quote_check import source_label, storage_symbol


LATEST_NAME = "K线校验.xlsx"
EMA_COLUMNS = [
    "来源",
    "根数",
    "首根",
    "末根",
    "EMA60",
    "EMA120",
    "EMA60-EMA120",
    "多空状态",
    "最新交叉",
    "交叉时间",
    "交叉收盘价",
    "提示",
]
EMA_PAIR_COLUMNS = [
    "对照",
    "共同根数",
    "同起点区间",
    "来源A多空",
    "来源B多空",
    "来源A最新交叉",
    "来源B最新交叉",
    "全历史一致",
    "同起点一致",
    "最新交叉相差分钟",
    "说明",
]
REBUILT_COLUMNS = [
    "来源",
    "15分钟根数",
    "重拼根数",
    "本地目标根数",
    "同刻重叠",
    "收盘差≥1跳%",
    "收盘最大差跳",
    "说明",
]
REBUILT_PAIR_COLUMNS = [
    "对照",
    "重拼同刻根数",
    "收盘差≥1跳%",
    "收盘最大差跳",
    "EMA多空一致",
    "最新交叉一致",
    "说明",
]


@dataclass
class EmaSummary:
    """一家 K 线按固定参数算出的 EMA60/120 摘要。"""

    source: str
    label: str
    bars: int = 0
    first: str = ""
    last: str = ""
    ema60: float | None = None
    ema120: float | None = None
    spread: float | None = None
    relation: str = "—"
    last_cross: dict[str, Any] | None = None
    crosses: list[dict[str, Any]] = field(default_factory=list)
    note: str = ""

    def as_row(self) -> dict[str, Any]:
        cross = self.last_cross or {}
        return {
            "来源": self.label,
            "根数": self.bars,
            "首根": self.first,
            "末根": self.last,
            "EMA60": round(self.ema60, 4) if self.ema60 is not None else None,
            "EMA120": round(self.ema120, 4) if self.ema120 is not None else None,
            "EMA60-EMA120": round(self.spread, 4) if self.spread is not None else None,
            "多空状态": self.relation,
            "最新交叉": cross.get("类型", "—"),
            "交叉时间": cross.get("时间", ""),
            "交叉收盘价": cross.get("收盘价"),
            "提示": self.note,
        }


@dataclass
class EmaPairCheck:
    """两家在同一起点、同一预热长度下的 EMA 对照。"""

    pair: str
    left: str
    right: str
    aligned_n: int = 0
    warmup: int = 0
    aligned_from: str = ""
    aligned_to: str = ""
    left_relation: str = "—"
    right_relation: str = "—"
    left_last_cross: dict[str, Any] | None = None
    right_last_cross: dict[str, Any] | None = None
    full_same: bool = True
    aligned_same: bool = True
    cross_time_diff_minutes: float | None = None
    note: str = ""

    def as_row(self) -> dict[str, Any]:
        def _cross_text(cross: dict[str, Any] | None) -> str:
            if not cross:
                return "—"
            return f"{cross.get('类型')} {cross.get('时间')} @{cross.get('收盘价')}"

        return {
            "对照": self.pair,
            "共同根数": self.aligned_n,
            "同起点区间": f"{self.aligned_from} ~ {self.aligned_to}" if self.aligned_n else "",
            "来源A多空": self.left_relation,
            "来源B多空": self.right_relation,
            "来源A最新交叉": _cross_text(self.left_last_cross),
            "来源B最新交叉": _cross_text(self.right_last_cross),
            "全历史一致": "是" if self.full_same else "否",
            "同起点一致": "是" if self.aligned_same else "否",
            "最新交叉相差分钟": (
                round(self.cross_time_diff_minutes, 1)
                if self.cross_time_diff_minutes is not None
                else None
            ),
            "说明": self.note,
        }


@dataclass
class SameCaliberCheck:
    """目标周期偏 30 分钟以上时，用本地 15 分钟降级复核。"""

    applicable: bool = False
    available: bool = False
    source_period: str = "15"
    target_period: str = ""
    consistent: bool | None = None
    message: str = ""
    cmp: dict[str, Any] = field(default_factory=dict)
    rebuilt: list[dict[str, Any]] = field(default_factory=list)
    rebuilt_pairs: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class KlineValidationResult:
    """一次多源 K 线校验的全部结果。"""

    symbol: str
    period: str
    tick: float
    multiplier: float
    status: str
    conclusion: str
    summary: str
    book: QuoteQualityBook
    ema_sources: list[EmaSummary] = field(default_factory=list)
    ema_pairs: list[EmaPairCheck] = field(default_factory=list)
    same_caliber: SameCaliberCheck = field(default_factory=SameCaliberCheck)
    findings: list[dict[str, Any]] = field(default_factory=list)
    checked_at: str = ""


def _clean_frames(root: Path, symbol: str, period: str) -> dict[str, pd.DataFrame | None]:
    store = BarStore(root / "data" / "klines" / "market.sqlite")
    frames: dict[str, pd.DataFrame | None] = {}
    for src in COMPARE_SOURCES:
        frames[src] = store.load(storage_symbol(symbol, src), period)
    return frames


def _prepare(frame: pd.DataFrame | None) -> pd.DataFrame | None:
    if frame is None or len(frame) == 0:
        return None
    out = frame.copy()
    out.index = pd.to_datetime(out.index)
    if getattr(out.index, "tz", None) is not None:
        out.index = out.index.tz_localize(None)
    out = out[~out.index.duplicated(keep="last")].sort_index()
    if "close" not in out.columns:
        return None
    out["close"] = pd.to_numeric(out["close"], errors="coerce")
    out = out.dropna(subset=["close"])
    return out if len(out) else None


def _relation(ema60: pd.Series, ema120: pd.Series) -> str:
    spread = float(ema60.iloc[-1] - ema120.iloc[-1])
    if spread > 1e-9:
        return "多头（EMA60>EMA120）"
    if spread < -1e-9:
        return "空头（EMA60<EMA120）"
    return "持平"


def _ema_summary(source: str, label: str, frame: pd.DataFrame | None) -> EmaSummary:
    df = _prepare(frame)
    if df is None:
        return EmaSummary(source=source, label=label, note="本地没有清洗后的K线")
    closes = df["close"].astype(float)
    ema60 = closes.ewm(span=60, adjust=False).mean()
    ema120 = closes.ewm(span=120, adjust=False).mean()
    crosses: list[dict[str, Any]] = []
    for idx in range(1, len(closes)):
        prev_diff = float(ema60.iloc[idx - 1] - ema120.iloc[idx - 1])
        cur_diff = float(ema60.iloc[idx] - ema120.iloc[idx])
        kind = ""
        if prev_diff <= 0 and cur_diff > 0:
            kind = "金叉"
        elif prev_diff >= 0 and cur_diff < 0:
            kind = "死叉"
        if kind:
            stamp = pd.Timestamp(closes.index[idx]).strftime("%Y-%m-%d %H:%M:%S")
            crosses.append(
                {
                    "类型": kind,
                    "时间": stamp,
                    "收盘价": round(float(closes.iloc[idx]), 4),
                    "根序号": idx + 1,
                }
            )
    note = ""
    if len(closes) < 120:
        note = f"仅 {len(closes)} 根，EMA120 预热不足（建议≥120根）"
    elif len(crosses) == 0:
        note = "区间内未出现 EMA60/120 交叉"
    return EmaSummary(
        source=source,
        label=label,
        bars=len(closes),
        first=pd.Timestamp(closes.index[0]).strftime("%Y-%m-%d %H:%M:%S"),
        last=pd.Timestamp(closes.index[-1]).strftime("%Y-%m-%d %H:%M:%S"),
        ema60=float(ema60.iloc[-1]),
        ema120=float(ema120.iloc[-1]),
        spread=float(ema60.iloc[-1] - ema120.iloc[-1]),
        relation=_relation(ema60, ema120),
        last_cross=crosses[-1] if crosses else None,
        crosses=crosses[-5:],
        note=note,
    )


def _cross_key(cross: dict[str, Any] | None) -> tuple[str, str] | None:
    if not cross:
        return None
    return str(cross.get("类型") or ""), str(cross.get("时间") or "")


def _ema_pair_check(
    source_left: str,
    source_right: str,
    left_frame: pd.DataFrame | None,
    right_frame: pd.DataFrame | None,
    left_full: EmaSummary,
    right_full: EmaSummary,
) -> EmaPairCheck:
    left = _prepare(left_frame)
    right = _prepare(right_frame)
    pair = f"{source_label(source_left)} vs {source_label(source_right)}"
    check = EmaPairCheck(pair=pair, left=source_label(source_left), right=source_label(source_right))
    check.full_same = (
        left_full.relation == right_full.relation
        and _cross_key(left_full.last_cross) == _cross_key(right_full.last_cross)
    )
    if left is None or right is None:
        check.note = "至少一家没有清洗后的K线，无法同起点对照。"
        check.aligned_same = False
        return check
    common = left.index.intersection(right.index).sort_values()
    check.aligned_n = len(common)
    if check.aligned_n == 0:
        check.note = "两家没有同一时刻的K线，无法同起点对照。"
        check.aligned_same = False
        return check
    check.warmup = min(120, check.aligned_n)
    check.aligned_from = str(pd.Timestamp(common[0]))[:19]
    check.aligned_to = str(pd.Timestamp(common[-1]))[:19]
    aligned_left = _ema_summary(source_left, source_label(source_left), left.loc[common])
    aligned_right = _ema_summary(source_right, source_label(source_right), right.loc[common])
    check.left_relation = aligned_left.relation
    check.right_relation = aligned_right.relation
    check.left_last_cross = aligned_left.last_cross
    check.right_last_cross = aligned_right.last_cross
    check.aligned_same = (
        aligned_left.relation == aligned_right.relation
        and _cross_key(aligned_left.last_cross) == _cross_key(aligned_right.last_cross)
    )
    if check.left_last_cross and check.right_last_cross:
        left_ts = pd.Timestamp(str(check.left_last_cross.get("时间")))
        right_ts = pd.Timestamp(str(check.right_last_cross.get("时间")))
        check.cross_time_diff_minutes = abs((left_ts - right_ts).total_seconds()) / 60.0

    notes: list[str] = []
    if check.aligned_n < 120:
        notes.append(
            f"共同区间仅 {check.aligned_n} 根，EMA120 预热不足，交叉点容易因起点不同而偏移"
        )
    if check.full_same and check.aligned_same:
        notes.append("全历史与同起点结果一致")
    elif (not check.full_same) and check.aligned_same:
        notes.append("全历史多空/最新交叉不同，但截到共同起点并同参数预热后一致，差异主要来自历史起点/EMA预热区间")
    elif not check.aligned_same:
        notes.append(
            f"同起点同预热后仍不一致：{check.left} {check.left_relation}，"
            f"{check.right} {check.right_relation}"
        )
        if check.cross_time_diff_minutes is not None:
            notes.append(f"最新交叉相差约 {check.cross_time_diff_minutes:.0f} 分钟")
        else:
            notes.append("至少一家没有交叉或交叉类型不同")
    check.note = "；".join(notes)
    return check


def _frame_diff(
    left: pd.DataFrame | None,
    right: pd.DataFrame | None,
    tick: float,
) -> dict[str, Any]:
    a = _prepare(left)
    b = _prepare(right)
    if a is None or b is None:
        return {"common_n": 0, "close_ge1_pct": 0.0, "close_max_ticks": 0.0}
    common = a.index.intersection(b.index)
    n = len(common)
    if n == 0:
        return {"common_n": 0, "close_ge1_pct": 0.0, "close_max_ticks": 0.0}
    diff = (a.loc[common, "close"] - b.loc[common, "close"]).abs() / max(tick, 1e-9)
    return {
        "common_n": n,
        "close_ge1_pct": round(100.0 * float((diff >= 0.5).mean()), 2),
        "close_max_ticks": round(float(diff.max()), 4),
    }


def _same_caliber_check(
    root: Path,
    symbol: str,
    period: str,
    cfg: dict[str, Any] | None,
    target_frames: dict[str, pd.DataFrame | None],
    tick: float,
) -> SameCaliberCheck:
    code = canonical_period(period)
    if not str(code).isdigit() or int(code) < 30 or int(code) % 15 != 0:
        return SameCaliberCheck(
            applicable=False,
            source_period="15",
            target_period=code,
            message="当前周期不需要 15 分钟降级复核。",
        )
    book15 = inspect_quote_book(root, symbol, "15", cfg=cfg)
    cmp15 = book15.clean_cmp or {}
    n15 = int(cmp15.get("n_sources") or 0)
    check = SameCaliberCheck(
        applicable=True,
        source_period="15",
        target_period=code,
        cmp={
            "n_sources": n15,
            "counts": cmp15.get("counts") or {},
            "spans": cmp15.get("spans") or {},
            "overlap_multi": int(cmp15.get("overlap_multi") or 0),
            "close_same_pct": float(cmp15.get("close_same_pct") or 0),
            "close_ge1_pct": float(cmp15.get("close_ge1_pct") or 0),
            "body_disagree_pct": float(cmp15.get("body_disagree_pct") or 0),
            "close_max_ticks": float(cmp15.get("close_max_ticks") or 0),
            "shift_notes": list(cmp15.get("shift_notes") or []),
        },
    )
    if n15 < 2:
        check.available = False
        check.message = (
            f"本地{period_label('15')}只有 {n15} 家，不能做同口径复核；"
            "请先在「K线管理」读取同花顺15分钟图，或补齐另一家15分钟。"
        )
        return check

    check.available = True
    check.consistent = (
        check.cmp["close_ge1_pct"] < 5
        and check.cmp["body_disagree_pct"] < 1
        and check.cmp["close_max_ticks"] < 5
        and not check.cmp["shift_notes"]
    )

    frames15 = _clean_frames(root, symbol, "15")
    rebuilt_frames: dict[str, pd.DataFrame | None] = {}
    for src in COMPARE_SOURCES:
        lower = _prepare(frames15.get(src))
        if lower is None:
            continue
        rebuilt = bars_from_lower_bars(lower, code, "15", symbol=symbol)
        rebuilt_frames[src] = rebuilt
        target = target_frames.get(src)
        diff = _frame_diff(rebuilt, target, tick)
        target_n = 0 if target is None else len(target)
        row = {
            "来源": source_label(src),
            "15分钟根数": len(lower),
            "重拼根数": 0 if rebuilt is None else len(rebuilt),
            "本地目标根数": target_n,
            "同刻重叠": diff["common_n"],
            "收盘差≥1跳%": diff["close_ge1_pct"],
            "收盘最大差跳": diff["close_max_ticks"],
            "说明": "",
        }
        if target_n == 0:
            row["说明"] = f"本地没有{period_label(code)}，仅按15分钟重拼"
        elif diff["common_n"] == 0:
            row["说明"] = "重拼结果与本地目标周期没有同一时刻"
        elif diff["close_ge1_pct"] >= 5 or diff["close_max_ticks"] >= 5:
            row["说明"] = "本家15分钟重拼与本地目标周期不一致，目标周期库存可能含原生桶或旧数据"
        else:
            row["说明"] = "本家15分钟重拼与本地目标周期大体一致"
        check.rebuilt.append(row)

    labels = {src: source_label(src) for src in COMPARE_SOURCES}
    for i, left_src in enumerate(COMPARE_SOURCES):
        for right_src in COMPARE_SOURCES[i + 1 :]:
            left_frame = _prepare(rebuilt_frames.get(left_src))
            right_frame = _prepare(rebuilt_frames.get(right_src))
            if left_frame is None or right_frame is None:
                continue
            pair = f"{labels[left_src]} vs {labels[right_src]}"
            diff = _frame_diff(left_frame, right_frame, tick)
            if diff["common_n"] == 0:
                check.rebuilt_pairs.append(
                    {
                        "对照": pair,
                        "重拼同刻根数": 0,
                        "收盘差≥1跳%": None,
                        "收盘最大差跳": None,
                        "EMA多空一致": "",
                        "最新交叉一致": "",
                        "说明": "两家重拼后的目标周期没有同一时刻",
                    }
                )
                continue
            left_ema = _ema_summary(left_src, labels[left_src], left_frame)
            right_ema = _ema_summary(right_src, labels[right_src], right_frame)
            pair_ema = _ema_pair_check(
                left_src, right_src, left_frame, right_frame, left_ema, right_ema
            )
            check.rebuilt_pairs.append(
                {
                    "对照": pair,
                    "重拼同刻根数": diff["common_n"],
                    "收盘差≥1跳%": diff["close_ge1_pct"],
                    "收盘最大差跳": diff["close_max_ticks"],
                    "EMA多空一致": "是" if left_ema.relation == right_ema.relation else "否",
                    "最新交叉一致": (
                        "是" if _cross_key(left_ema.last_cross) == _cross_key(right_ema.last_cross) else "否"
                    ),
                    "说明": pair_ema.note,
                }
            )

    parts = [
        f"15分钟同刻 {check.cmp['overlap_multi']} 根，收盘一致 {check.cmp['close_same_pct']:.1f}%，"
        f"差≥1跳 {check.cmp['close_ge1_pct']:.1f}%，阴阳不一致 {check.cmp['body_disagree_pct']:.1f}%",
    ]
    if check.rebuilt_pairs:
        worst = max(
            check.rebuilt_pairs,
            key=lambda item: float(item.get("收盘差≥1跳%") or 0),
        )
        parts.append(
            f"按同一15分钟重拼{period_label(code)}后，{worst['对照']} 差≥1跳占 "
            f"{worst.get('收盘差≥1跳%') if worst.get('收盘差≥1跳%') is not None else '—'}%"
        )
    check.message = "；".join(parts) + "。"
    return check


def _messy(cmp: dict[str, Any]) -> bool:
    return bool(
        float(cmp.get("close_ge1_pct") or 0) >= 5
        or float(cmp.get("body_disagree_pct") or 0) >= 1
        or float(cmp.get("close_max_ticks") or 0) >= 5
        or cmp.get("shift_notes")
    )


def _classify(
    book: QuoteQualityBook,
    ema_pairs: list[EmaPairCheck],
    same: SameCaliberCheck,
) -> tuple[str, str, str]:
    cmp = book.clean_cmp or {}
    n_sources = int(cmp.get("n_sources") or 0)
    if book.status == "empty" or n_sources == 0:
        return (
            "empty",
            "没有可比库存",
            f"本地还没有 {book.symbol} 的{period_label(book.period)}可并排K线；请先在「K线管理」读取同花顺图或补齐另一家。",
        )
    if n_sources < 2:
        return (
            "watch",
            "只有一家数据",
            f"本地只有一家有{period_label(book.period)}清洗库存；请到「K线管理」读同花顺图或补齐另一家后再校验。",
        )
    if cmp.get("shift_notes"):
        return (
            "watch",
            "时间口径可能错开",
            f"检测到整体错开一根的迹象，{period_label(book.period)}时间标签或分桶口径可能不同；详见时间口径明细。",
        )
    target_messy = _messy(cmp)
    aligned_bad = any(pair.aligned_n > 0 and not pair.aligned_same for pair in ema_pairs)
    full_bad = any(not pair.full_same for pair in ema_pairs)
    if target_messy:
        if same.applicable and same.available and same.consistent:
            return (
                "watch",
                "周期聚合/时间口径差异",
                f"15分钟底层同刻价差不大，但{period_label(book.period)}同刻价差偏大；"
                f"差异更可能来自{period_label(book.period)}分桶/右标签口径（例如同花顺原生60分钟与程序按15分钟重拼的桶不同）。",
            )
        if same.applicable and same.available and same.consistent is False:
            return (
                "watch",
                "15分钟底层数据不一致",
                f"15分钟同刻已经存在价差或阴阳不一致，{period_label(book.period)}的差异来自底层数据口径不同。",
            )
        if same.applicable and not same.available:
            return (
                "watch",
                "目标周期价格不一致（待15分钟复核）",
                f"{period_label(book.period)}同刻价差偏大；本地15分钟不足两家，"
                "请在「K线管理」读取同花顺15分钟图后再复核，以区分底层数据与分桶口径。",
            )
        return (
            "watch",
            "价格数据不一致",
            f"{period_label(book.period)}同刻 OHLC 存在明显价差或阴阳不一致；详见同刻明细与两两对照。",
        )
    if aligned_bad:
        return (
            "watch",
            "EMA60/120交叉不一致",
            "同起点、同参数、同预热后，两家 EMA60/120 多空状态或最新交叉仍不一致；价格序列差异已影响到均线交叉。",
        )
    if full_bad:
        return (
            "watch",
            "EMA交叉差异来自历史起点/预热",
            "各家用各自全部历史算出的 EMA60/120 交叉或最新多空不同，但截到共同起点并同参数预热后一致；"
            "差异主要来自历史起始位置与 EMA 预热区间，价格本身大体一致。",
        )
    return (
        "ok",
        "多源一致",
        f"{period_label(book.period)}同刻 OHLC、EMA60/120 与最新交叉大体一致。",
    )


def _build_findings(
    book: QuoteQualityBook,
    ema_sources: list[EmaSummary],
    ema_pairs: list[EmaPairCheck],
    same: SameCaliberCheck,
    status: str,
    conclusion: str,
    summary: str,
) -> list[dict[str, Any]]:
    cmp = book.clean_cmp or {}
    n_sources = int(cmp.get("n_sources") or 0)
    counts = cmp.get("counts") or {}
    spans = cmp.get("spans") or {}
    coverage_bits = []
    for src in COMPARE_SOURCES:
        lab = source_label(src)
        if counts.get(lab):
            span = spans.get(lab, ("", ""))
            coverage_bits.append(f"{lab} {counts[lab]} 根（{span[0]} ~ {span[1]}）")
    rows: list[dict[str, Any]] = []
    rows.append(
        {
            "级别": "通过" if n_sources >= 2 else "不足",
            "项目": "覆盖与数量",
            "结论": f"{n_sources} 家有数据",
            "说明": "；".join(coverage_bits) or "本地没有清洗后的目标周期K线",
        }
    )
    shift_notes = list(cmp.get("shift_notes") or [])
    rows.append(
        {
            "级别": "注意" if shift_notes else "通过",
            "项目": "时间口径",
            "结论": "可能整体错开一根" if shift_notes else "未检测到整体错开",
            "说明": "；".join(shift_notes)
            or f"同刻 {cmp.get('overlap_multi') or 0} 根；{cmp.get('day_night') or '日夜盘样本不足，未细分'}",
        }
    )
    messy = _messy(cmp)
    rows.append(
        {
            "级别": "注意" if messy else "通过",
            "项目": "同刻 OHLC 对比",
            "结论": "存在明显差异" if messy else "收盘/阴阳大体一致",
            "说明": (
                f"同刻 {cmp.get('overlap_multi') or 0} 根；收盘一致 {float(cmp.get('close_same_pct') or 0):.1f}%，"
                f"差≥1跳 {float(cmp.get('close_ge1_pct') or 0):.1f}%，"
                f"差≥5跳 {float(cmp.get('close_ge5_pct') or 0):.1f}%，"
                f"阴阳不一致 {float(cmp.get('body_disagree_pct') or 0):.1f}%，"
                f"最大差 {float(cmp.get('close_max_ticks') or 0):.2f} 跳"
            ),
        }
    )
    if not same.applicable:
        rows.append({"级别": "不适用", "项目": "同口径15分钟复核", "结论": "当前周期无需复核", "说明": same.message})
    elif not same.available:
        rows.append({"级别": "不足", "项目": "同口径15分钟复核", "结论": "缺少两家15分钟", "说明": same.message})
    else:
        rows.append(
            {
                "级别": "通过" if same.consistent else "注意",
                "项目": "同口径15分钟复核",
                "结论": "15分钟底层大体一致" if same.consistent else "15分钟底层已有差异",
                "说明": same.message,
            }
        )
    if len(ema_sources) < 2:
        rows.append(
            {
                "级别": "不足",
                "项目": "EMA60/120与交叉",
                "结论": "不足两家，无法对照",
                "说明": "至少需要两家同一周期的清洗K线才能比较 EMA60/120 与交叉点。",
            }
        )
    else:
        cross_bad = any(not pair.aligned_same for pair in ema_pairs) or any(
            not pair.full_same for pair in ema_pairs
        )
        pair_bits = [
            f"{pair.pair}：同起点 {'一致' if pair.aligned_same else '不一致'}，全历史 {'一致' if pair.full_same else '不一致'}"
            + (f"（{pair.note}）" if pair.note else "")
            for pair in ema_pairs
        ]
        rows.append(
            {
                "级别": "注意" if cross_bad else "通过",
                "项目": "EMA60/120与交叉",
                "结论": "存在交叉/多空差异" if cross_bad else "交叉与多空一致",
                "说明": "；".join(pair_bits) or "已计算各家 EMA，但没有可成对比较的组合",
            }
        )
    rows.append(
        {
            "级别": "通过" if status == "ok" else ("不足" if status == "empty" else "注意"),
            "项目": "结论分类",
            "结论": conclusion,
            "说明": summary,
        }
    )
    return rows


def validate_kline(
    root: Path | str,
    symbol: str,
    period: str,
    *,
    cfg: dict[str, Any] | None = None,
) -> KlineValidationResult:
    """对本地多源 K 线做完整校验，只读不写库。"""
    base = Path(root)
    code = canonical_period(period)
    name = str(symbol).strip()
    tick, multiplier = resolve_tick_mult(cfg, name)
    book = inspect_quote_book(base, name, code, cfg=cfg)
    frames = _clean_frames(base, name, code)
    ema_sources = [
        _ema_summary(src, source_label(src), frames.get(src)) for src in COMPARE_SOURCES
    ]
    ema_pairs: list[EmaPairCheck] = []
    for i, left_src in enumerate(COMPARE_SOURCES):
        for right_src in COMPARE_SOURCES[i + 1 :]:
            left_summary = next(item for item in ema_sources if item.source == left_src)
            right_summary = next(item for item in ema_sources if item.source == right_src)
            if left_summary.bars == 0 or right_summary.bars == 0:
                continue
            ema_pairs.append(
                _ema_pair_check(
                    left_src,
                    right_src,
                    frames.get(left_src),
                    frames.get(right_src),
                    left_summary,
                    right_summary,
                )
            )
    same = _same_caliber_check(base, name, code, cfg, frames, tick)
    status, conclusion, summary = _classify(book, ema_pairs, same)
    findings = _build_findings(book, ema_sources, ema_pairs, same, status, conclusion, summary)
    return KlineValidationResult(
        symbol=name,
        period=code,
        tick=tick,
        multiplier=multiplier,
        status=status,
        conclusion=conclusion,
        summary=summary,
        book=book,
        ema_sources=ema_sources,
        ema_pairs=ema_pairs,
        same_caliber=same,
        findings=findings,
        checked_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    )


def format_validation_text(result: KlineValidationResult) -> str:
    """给界面结论页和命令行看的一整页说明。"""
    lines = [
        f"K线校验  {result.symbol}  {period_label(result.period)}",
        f"检查时间  {result.checked_at}",
        f"结论  {result.conclusion}（{_status_cn(result.status)}）",
        "",
        result.summary,
        "",
        "======== 校验结论 ========",
    ]
    for row in result.findings:
        lines.append(f"[{row.get('级别')}] {row.get('项目')}：{row.get('结论')}")
        if row.get("说明"):
            lines.append(f"  {row.get('说明')}")
    lines.append("")
    lines.append("======== 各家 EMA60 / EMA120 ========")
    for item in result.ema_sources:
        cross = item.last_cross or {}
        lines.append(
            f"  {item.label}：{item.bars} 根 {item.first} ~ {item.last}；"
            f"EMA60={_fmt(item.ema60)} EMA120={_fmt(item.ema120)} {item.relation}；"
            f"最新交叉={cross.get('类型', '—')} {cross.get('时间', '')} @{cross.get('收盘价', '—')}"
            + (f"；{item.note}" if item.note else "")
        )
    if result.ema_pairs:
        lines.append("")
        lines.append("======== EMA 同起点同预热对照 ========")
        for pair in result.ema_pairs:
            lines.append(
                f"  {pair.pair}：共同 {pair.aligned_n} 根（{pair.aligned_from} ~ {pair.aligned_to}），"
                f"全历史 {'一致' if pair.full_same else '不一致'}，"
                f"同起点 {'一致' if pair.aligned_same else '不一致'}；{pair.note}"
            )
    lines.append("")
    lines.append("======== 同口径 15 分钟复核 ========")
    lines.append(f"  {result.same_caliber.message}")
    for row in result.same_caliber.rebuilt:
        lines.append(
            f"  {row['来源']}：15分钟 {row['15分钟根数']} 根 → 重拼 {row['重拼根数']} 根；"
            f"本地目标 {row['本地目标根数']} 根，同刻重叠 {row['同刻重叠']} 根，"
            f"差≥1跳 {row['收盘差≥1跳%']}%；{row['说明']}"
        )
    for row in result.same_caliber.rebuilt_pairs:
        lines.append(f"  {row['对照']}：{json_line(row)}")
    lines.append("")
    lines.append("这一页只读本地库存做校验，不联网、不下单、不改开平仓。")
    return "\n".join(lines) + "\n"


def _status_cn(status: str) -> str:
    return {"ok": "通过", "watch": "需关注", "empty": "无数据"}.get(status, status)


def _fmt(value: float | None) -> str:
    return "—" if value is None else f"{value:.4f}"


def json_line(row: dict[str, Any]) -> str:
    return "；".join(f"{key}={value}" for key, value in row.items() if value not in (None, ""))


def _write_kv(ws: Any, pairs: list[tuple[str, Any]]) -> None:
    from openpyxl.styles import Alignment, Font, PatternFill

    ws.append(["项目", "内容"])
    for cell in ws[1]:
        cell.fill = PatternFill("solid", fgColor="1F4E79")
        cell.font = Font(color="FFFFFF", bold=True)
    for key, value in pairs:
        ws.append([key, value])
        ws[f"B{ws.max_row}"].alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "A2"
    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["B"].width = 100


def _write_rows(ws: Any, columns: list[str], rows: list[dict[str, Any]]) -> None:
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    ws.append(columns)
    for cell in ws[1]:
        cell.fill = PatternFill("solid", fgColor="1F4E79")
        cell.font = Font(color="FFFFFF", bold=True)
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    if not rows:
        empty = {col: None for col in columns}
        empty[columns[0]] = "（这一张还没有记录）"
        rows = [empty]
    for rec in rows:
        ws.append([rec.get(col) for col in columns])
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{ws.max_row}"
    for idx, col in enumerate(columns, start=1):
        longest = max(
            (len(str(cell.value)) for cell in list(ws.columns)[idx - 1][:80] if cell.value is not None),
            default=8,
        )
        ws.column_dimensions[get_column_letter(idx)].width = max(10, min(longest + 2, 40))


def write_validation_report(root: Path | str, result: KlineValidationResult) -> Path:
    """导出校验 Excel，并尽量更新 data/K线校验.xlsx 最新一份。"""
    from openpyxl import Workbook

    def _fill(path: Path) -> None:
        wb = Workbook()
        overview = wb.active
        overview.title = "总览"
        _write_kv(
            overview,
            [
                ("合约", result.symbol),
                ("周期", period_label(result.period)),
                ("检查时间", result.checked_at),
                ("结论", result.conclusion),
                ("状态", _status_cn(result.status)),
                ("一句话", result.summary),
                ("每跳", result.tick),
                ("乘数", result.multiplier),
                ("说明", "只读本地库存，不联网、不下单、不改K线。"),
                ("旧版行情质量报告", "K线校验页仍保留「检查行情质量」按钮，可另行生成原并排报告。"),
            ],
        )
        findings = wb.create_sheet("结论明细")
        _write_rows(findings, ["级别", "项目", "结论", "说明"], result.findings)

        ema_ws = wb.create_sheet("来源与EMA")
        _write_rows(ema_ws, EMA_COLUMNS, [item.as_row() for item in result.ema_sources])

        ema_pair_ws = wb.create_sheet("EMA交叉对照")
        _write_rows(
            ema_pair_ws,
            EMA_PAIR_COLUMNS,
            [pair.as_row() for pair in result.ema_pairs],
        )

        same_ws = wb.create_sheet("15分钟复核")
        same_pairs: list[tuple[str, Any]] = [
            ("是否适用", "是" if result.same_caliber.applicable else "否"),
            ("是否可复核", "是" if result.same_caliber.available else "否"),
            ("说明", result.same_caliber.message),
        ]
        for key in (
            "n_sources",
            "overlap_multi",
            "close_same_pct",
            "close_ge1_pct",
            "body_disagree_pct",
            "close_max_ticks",
        ):
            same_pairs.append((f"15分钟.{key}", result.same_caliber.cmp.get(key)))
        _write_kv(same_ws, same_pairs)
        rebuilt_ws = wb.create_sheet("15分钟重拼")
        _write_rows(rebuilt_ws, REBUILT_COLUMNS, result.same_caliber.rebuilt)
        rebuilt_pair_ws = wb.create_sheet("15分钟重拼对照")
        _write_rows(
            rebuilt_pair_ws,
            REBUILT_PAIR_COLUMNS,
            result.same_caliber.rebuilt_pairs,
        )

        detail_ws = wb.create_sheet("同刻明细")
        write_table_sheet(
            detail_ws,
            bar_table_columns(),
            list((result.book.clean_cmp or {}).get("bar_rows") or []),
        )

        problem_ws = wb.create_sheet("问题K线")
        problems = list((result.book.clean_cmp or {}).get("problem_rows") or [])
        problems.sort(key=lambda item: float(item.get("收盘最大差跳") or 0), reverse=True)
        write_table_sheet(problem_ws, bar_table_columns(), problems)
        wb.save(path)

    folder = Path(root) / "data"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    dated = folder / f"K线校验-{result.symbol}-{period_label(result.period)}-{stamp}.xlsx"
    _fill(dated)
    latest = folder / LATEST_NAME
    try:
        _fill(latest)
    except Exception:  # noqa: BLE001 - 最新一份被 Excel 占用时，带时间那份仍可用
        pass
    return dated
