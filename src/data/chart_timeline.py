"""K线图时间轴与缺口模型。

时间轴由合约交易时段、节假日、夜盘和休息时段独立生成，不依赖已有 K 线。
缺数据的槽位保留为 NaN，图表按槽位序号绘制，不能把缺口前后的 K 线挤在一起。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

from src.data.periods import canonical_period, canonicalize_ohlc, session_close_times
from src.utils.holidays import calendar_from_config
from src.utils.session_clock import sessions_for_symbol, split_tea_break
from src.utils.trading_day import (
    EXCHANGE_HOLIDAYS,
    is_trading_day,
    parse_closed_days,
)

BAR_COLUMNS: tuple[str, ...] = ("open", "high", "low", "close", "volume", "oi")


@dataclass(frozen=True, slots=True)
class GapRange:
    """一段连续缺失的时间槽。start/end 都是槽位时间，不是实际有数据的 K 线时间。"""

    start: pd.Timestamp
    end: pd.Timestamp
    count: int
    start_index: int
    end_index: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "start": self.start.strftime("%Y-%m-%d %H:%M"),
            "end": self.end.strftime("%Y-%m-%d %H:%M"),
            "count": int(self.count),
            "start_index": int(self.start_index),
            "end_index": int(self.end_index),
        }


@dataclass(slots=True)
class ChartSeries:
    """按完整时间槽对齐的图表数据。bars 每个槽位一行，缺数据的槽位 close 为空。"""

    symbol: str
    period: str
    start: pd.Timestamp
    end: pd.Timestamp
    slots: pd.DatetimeIndex
    bars: pd.DataFrame
    present: pd.Series
    missing_slots: pd.DatetimeIndex
    gaps: tuple[GapRange, ...]
    off_grid_n: int = 0
    forming_slot: pd.Timestamp | None = None

    @property
    def expected_n(self) -> int:
        return int(len(self.slots))

    @property
    def have_n(self) -> int:
        return int(self.present.sum()) if len(self.present) else 0

    @property
    def missing_n(self) -> int:
        return int(len(self.missing_slots))

    @property
    def complete(self) -> bool:
        return self.missing_n == 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "period": self.period,
            "start": self.start.strftime("%Y-%m-%d %H:%M"),
            "end": self.end.strftime("%Y-%m-%d %H:%M"),
            "expected_n": self.expected_n,
            "have_n": self.have_n,
            "missing_n": self.missing_n,
            "complete": self.complete,
            "off_grid_n": int(self.off_grid_n),
            "gaps": [gap.as_dict() for gap in self.gaps],
            "forming": (
                self.forming_slot.strftime("%Y-%m-%d %H:%M")
                if self.forming_slot is not None
                else None
            ),
        }


def _naive_ts(value: Any) -> pd.Timestamp:
    stamp = pd.Timestamp(value)
    if stamp.tz is not None:
        stamp = stamp.tz_convert("Asia/Shanghai").tz_localize(None)
    return stamp.floor("s")


def _calendar_and_closed(cfg: dict[str, Any] | None) -> tuple[Any, set[date]]:
    calendar = None
    if cfg:
        try:
            calendar = calendar_from_config(cfg)
        except Exception:  # noqa: BLE001 - 假期文件坏了仍回落到内置表
            calendar = None
    schedule = (cfg or {}).get("schedule") or {}
    extra = parse_closed_days(schedule.get("closed_days"))
    return calendar, extra


def _holiday_closed(
    day: date,
    calendar: Any,
    extra_closed: set[date],
) -> bool:
    """只看节假日和额外休市，不把周末算进来（判断周五夜盘要用）。"""
    if calendar is not None:
        if calendar.is_closed(day):
            return True
    elif day in EXCHANGE_HOLIDAYS:
        return True
    return day in extra_closed


def _night_allowed(day: date, calendar: Any, extra_closed: set[date]) -> bool:
    """交易日晚间是否有夜盘：下一个工作日如果休市（节前）就不生成夜盘。"""
    nxt = day + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    return not _holiday_closed(nxt, calendar, extra_closed)


def _intraday_slots(
    symbol: str,
    step: int,
    first: pd.Timestamp,
    last: pd.Timestamp,
    cfg: dict[str, Any] | None,
    *,
    include_night: bool,
) -> pd.DatetimeIndex:
    calendar, extra_closed = _calendar_and_closed(cfg)
    sessions = split_tea_break(sessions_for_symbol(cfg, symbol), symbol=symbol)
    segments = [(str(a), str(b)) for a, b in sessions]
    stamps: list[datetime] = []
    # 从前一天开始：夜盘跨零点的凌晨段属于前一天的夜盘。
    day = first.date() - timedelta(days=1)
    last_day = last.date()
    while day <= last_day:
        if is_trading_day(day, extra_closed=extra_closed, calendar=calendar):
            night_ok = bool(include_night and _night_allowed(day, calendar, extra_closed))
            for stamp in session_close_times(
                day,
                step,
                segments=segments,
                include_night=night_ok,
            ):
                ts = pd.Timestamp(stamp)
                if first <= ts <= last:
                    stamps.append(stamp)
        day += timedelta(days=1)
    if not stamps:
        return pd.DatetimeIndex([], name="datetime")
    return pd.DatetimeIndex(sorted(set(stamps)), name="datetime")


def _day_slots(
    code: str,
    first: pd.Timestamp,
    last: pd.Timestamp,
    cfg: dict[str, Any] | None,
) -> pd.DatetimeIndex:
    calendar, extra_closed = _calendar_and_closed(cfg)
    stamps: list[pd.Timestamp] = []
    day = first.date()
    end_day = last.date()
    if code == "W":
        week_has_trading: set[date] = set()
        while day <= end_day:
            if is_trading_day(day, extra_closed=extra_closed, calendar=calendar):
                week_has_trading.add(day - timedelta(days=day.weekday()))
            day += timedelta(days=1)
        for monday in sorted(week_has_trading):
            stamp = pd.Timestamp(datetime.combine(monday + timedelta(days=4), datetime.min.time()))
            if first <= stamp <= last:
                stamps.append(stamp)
    else:
        while day <= end_day:
            if is_trading_day(day, extra_closed=extra_closed, calendar=calendar):
                stamp = pd.Timestamp(datetime.combine(day, datetime.min.time()))
                if first <= stamp <= last:
                    stamps.append(stamp)
            day += timedelta(days=1)
    if not stamps:
        return pd.DatetimeIndex([], name="datetime")
    return pd.DatetimeIndex(stamps, name="datetime")


def expected_chart_slots(
    symbol: str,
    period: str,
    start: Any,
    end: Any,
    cfg: dict[str, Any] | None = None,
    *,
    include_night: bool = True,
) -> pd.DatetimeIndex:
    """生成 [start, end] 内该合约按交易时段应有的全部 K 线槽位（右标签）。"""
    code = canonical_period(period)
    first = _naive_ts(start)
    last = _naive_ts(end)
    if first > last:
        return pd.DatetimeIndex([], name="datetime")
    if code in ("D", "W"):
        return _day_slots(code, first, last, cfg)
    step = int(code) if str(code).isdigit() and int(code) > 0 else 15
    return _intraday_slots(
        str(symbol or ""),
        step,
        first,
        last,
        cfg,
        include_night=include_night,
    )


def _empty_bars(slots: pd.DatetimeIndex) -> pd.DataFrame:
    frame = pd.DataFrame(
        np.full((len(slots), len(BAR_COLUMNS)), np.nan, dtype=float),
        index=slots,
        columns=list(BAR_COLUMNS),
    )
    frame.index.name = "datetime"
    return frame


def normalize_chart_bars(
    bars: pd.DataFrame | None,
    *,
    period: str = "",
) -> pd.DataFrame | None:
    """统一列和索引；保留 OHLCV 与 OI，缺列补空，成交量缺省 0。"""
    if bars is None or len(bars) == 0:
        return None
    clean = canonicalize_ohlc(bars, period=period or None)
    if clean is None or len(clean) == 0:
        return None
    out = clean.copy()
    for column in BAR_COLUMNS:
        if column not in out.columns:
            out[column] = np.nan
    out = out.reindex(columns=list(BAR_COLUMNS))
    out["volume"] = pd.to_numeric(out["volume"], errors="coerce").fillna(0.0)
    out.index = pd.DatetimeIndex(pd.to_datetime(out.index)).floor("s")
    out.index.name = "datetime"
    return out[~out.index.duplicated(keep="last")].sort_index()


def align_bars_to_slots(
    slots: pd.DatetimeIndex,
    bars: pd.DataFrame | None,
    *,
    period: str = "",
) -> tuple[pd.DataFrame, int]:
    """把 K 线按精确时间戳放进时间槽；返回 (对齐后的表, 不在槽位里的根数)。"""
    aligned = _empty_bars(slots)
    clean = normalize_chart_bars(bars, period=period)
    if clean is None:
        return aligned, 0
    off_grid = int((~clean.index.isin(slots)).sum())
    if off_grid:
        clean = clean.loc[clean.index.isin(slots)]
    if len(clean):
        for column in BAR_COLUMNS:
            aligned.loc[clean.index, column] = clean[column].astype(float)
    return aligned, off_grid


def _gap_ranges(slots: pd.DatetimeIndex, present: pd.Series) -> tuple[GapRange, ...]:
    gaps: list[GapRange] = []
    start_pos: int | None = None
    for pos, has_bar in enumerate(present.to_numpy(dtype=bool)):
        if not has_bar:
            if start_pos is None:
                start_pos = pos
            continue
        if start_pos is not None:
            gaps.append(
                GapRange(
                    start=slots[start_pos],
                    end=slots[pos - 1],
                    count=pos - start_pos,
                    start_index=start_pos,
                    end_index=pos - 1,
                )
            )
            start_pos = None
    if start_pos is not None:
        end_pos = len(slots) - 1
        gaps.append(
            GapRange(
                start=slots[start_pos],
                end=slots[end_pos],
                count=end_pos - start_pos + 1,
                start_index=start_pos,
                end_index=end_pos,
            )
        )
    return tuple(gaps)


def _assemble(
    symbol: str,
    period: str,
    start: pd.Timestamp,
    end: pd.Timestamp,
    slots: pd.DatetimeIndex,
    bars: pd.DataFrame,
    *,
    off_grid_n: int = 0,
    forming_slot: pd.Timestamp | None = None,
) -> ChartSeries:
    present = pd.Series(
        bars["close"].notna().to_numpy(dtype=bool),
        index=slots,
        dtype=bool,
    )
    missing = slots[~present.to_numpy(dtype=bool)]
    return ChartSeries(
        symbol=symbol,
        period=str(period),
        start=start,
        end=end,
        slots=slots,
        bars=bars,
        present=present,
        missing_slots=missing,
        gaps=_gap_ranges(slots, present),
        off_grid_n=int(off_grid_n),
        forming_slot=forming_slot,
    )


def build_chart_series(
    symbol: str,
    period: str,
    start: Any,
    end: Any,
    bars: pd.DataFrame | None,
    *,
    cfg: dict[str, Any] | None = None,
    include_night: bool = True,
) -> ChartSeries:
    """把一批历史 K 线放到完整时间槽上，缺口保留为空。"""
    code = canonical_period(period)
    first = _naive_ts(start)
    last = _naive_ts(end)
    slots = expected_chart_slots(
        symbol,
        code,
        first,
        last,
        cfg,
        include_night=include_night,
    )
    aligned, off_grid = align_bars_to_slots(slots, bars, period=code)
    return _assemble(
        symbol,
        code,
        first,
        last,
        slots,
        aligned,
        off_grid_n=off_grid,
    )


def merge_chart_series(
    series: ChartSeries,
    incoming: pd.DataFrame | None,
    *,
    overwrite: bool = False,
) -> ChartSeries:
    """把补全数据合并进已有时间槽序列。

    默认只填空缺槽位，不覆盖已有 K 线；overwrite=True 时同一时间戳以新数据为准。
    新数据里不在时间槽上的时间戳不会画进图里，只累加到 off_grid_n。
    """
    aligned = series.bars.copy()
    clean = normalize_chart_bars(incoming, period=series.period)
    if clean is None:
        return _assemble(
            series.symbol,
            series.period,
            series.start,
            series.end,
            series.slots,
            aligned,
            off_grid_n=series.off_grid_n,
            forming_slot=series.forming_slot,
        )
    mask = clean.index.isin(series.slots)
    off_grid_add = int((~mask).sum())
    on_grid = clean.loc[mask]
    if len(on_grid):
        existing_close = aligned.loc[on_grid.index, "close"]
        if overwrite:
            targets = on_grid.index
        else:
            targets = on_grid.index[existing_close.isna().to_numpy(dtype=bool)]
        if len(targets):
            aligned.loc[targets, list(BAR_COLUMNS)] = on_grid.loc[
                targets, list(BAR_COLUMNS)
            ].to_numpy(dtype=float)
    return _assemble(
        series.symbol,
        series.period,
        series.start,
        series.end,
        series.slots,
        aligned,
        off_grid_n=series.off_grid_n + off_grid_add,
        forming_slot=series.forming_slot,
    )


def apply_forming_bar(
    series: ChartSeries,
    slot: Any,
    bar: dict[str, Any],
    *,
    cfg: dict[str, Any] | None = None,
    include_night: bool = True,
) -> ChartSeries:
    """把实时形成中的 K 线叠到时间槽序列上。

    若当前形成槽位还没进入序列（页面加载后又过了新周期），按完整时间槽向后延长，
    不改变原有历史和缺口位置；形成槽位用 forming_slot 标记供图表区分样式。
    """
    slot_ts = _naive_ts(slot)
    data = series
    if len(data.slots) == 0 or slot_ts < data.slots[0]:
        return data
    if slot_ts not in data.slots:
        history = data.bars.loc[data.present]
        new_end = max(data.end, slot_ts)
        data = build_chart_series(
            data.symbol,
            data.period,
            data.start,
            new_end,
            history,
            cfg=cfg,
            include_night=include_night,
        )
        if slot_ts not in data.slots:
            return data
    aligned = data.bars.copy()
    for column in BAR_COLUMNS:
        value = bar.get(column)
        if value is None or (isinstance(value, float) and value != value):
            aligned.at[slot_ts, column] = 0.0 if column == "volume" else np.nan
            continue
        try:
            aligned.at[slot_ts, column] = float(value)
        except (TypeError, ValueError):
            aligned.at[slot_ts, column] = 0.0 if column == "volume" else np.nan
    return _assemble(
        data.symbol,
        data.period,
        data.start,
        data.end,
        data.slots,
        aligned,
        off_grid_n=data.off_grid_n,
        forming_slot=slot_ts,
    )


def finalize_forming_bar(series: ChartSeries) -> ChartSeries:
    """行情已收线后去掉「形成中」标记，已计入的 K 线继续保留。"""
    if series.forming_slot is None:
        return series
    return _assemble(
        series.symbol,
        series.period,
        series.start,
        series.end,
        series.slots,
        series.bars,
        off_grid_n=series.off_grid_n,
        forming_slot=None,
    )
