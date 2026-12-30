"""实时 tick / 快照形成 K 线的单元测试。"""

from __future__ import annotations

import pandas as pd

from src.data.chart_timeline import (
    apply_forming_bar,
    build_chart_series,
    expected_chart_slots,
    finalize_forming_bar,
    merge_chart_series,
)
from src.data.live_bar import LiveBarBuilder


def _quote(time_text: str, last: float, volume: float, oi: float = 100.0) -> dict[str, object]:
    return {
        "symbol": "lh2703",
        "last": last,
        "volume": volume,
        "open_interest": oi,
        "time": time_text,
    }


def _bars(rows: list[tuple[str, float]]) -> pd.DataFrame:
    stamps = pd.DatetimeIndex(pd.to_datetime([item[0] for item in rows]))
    closes = [item[1] for item in rows]
    return pd.DataFrame(
        {
            "open": closes,
            "high": [value + 0.1 for value in closes],
            "low": [value - 0.1 for value in closes],
            "close": closes,
            "volume": [10.0] * len(rows),
            "oi": [100.0] * len(rows),
        },
        index=stamps,
    )


def test_live_bar_accumulates_ohlcv_and_switches_slot() -> None:
    builder = LiveBarBuilder("lh2703", "5", max_stale_seconds=30)
    now1 = pd.Timestamp("2026-12-30 09:01:01")
    state = builder.update_quote(_quote("09:01:00", 100.0, 1000.0, 50.0), now=now1, stale_seconds=1)
    assert state is not None
    assert state.slot == pd.Timestamp("2026-12-30 09:05")
    assert (state.open, state.high, state.low, state.close) == (100.0, 100.0, 100.0, 100.0)
    assert state.volume == 0.0
    assert state.oi == 50.0
    assert state.ticks == 1

    state = builder.update_quote(
        _quote("09:02:00", 102.0, 1004.0, 51.0),
        now=pd.Timestamp("2026-12-30 09:02:01"),
        stale_seconds=1,
    )
    assert state is not None
    assert state.slot == pd.Timestamp("2026-12-30 09:05")
    assert (state.open, state.high, state.low, state.close) == (100.0, 102.0, 100.0, 102.0)
    assert state.volume == 4.0
    assert state.oi == 51.0
    assert state.ticks == 2

    state = builder.update_quote(
        _quote("09:03:00", 99.0, 1006.0, 51.0),
        now=pd.Timestamp("2026-12-30 09:03:01"),
        stale_seconds=1,
    )
    assert state is not None
    assert (state.high, state.low, state.close) == (102.0, 99.0, 99.0)
    assert state.volume == 6.0
    assert state.ticks == 3

    # 进入下一交易分钟槽：成交量按累计量差值从新槽重新累计。
    state = builder.update_quote(
        _quote("09:05:01", 101.0, 1010.0, 52.0),
        now=pd.Timestamp("2026-12-30 09:05:02"),
        stale_seconds=1,
    )
    assert state is not None
    assert state.slot == pd.Timestamp("2026-12-30 09:10")
    assert (state.open, state.high, state.low, state.close) == (101.0, 101.0, 101.0, 101.0)
    assert state.volume == 4.0
    assert state.oi == 52.0
    assert state.ticks == 1


def test_live_bar_maps_session_breaks_and_night_slots() -> None:
    builder = LiveBarBuilder("lh2703", "15")
    assert builder.slot_for_time(pd.Timestamp("2026-12-30 09:01")) == pd.Timestamp(
        "2026-12-30 09:15"
    )
    # 上午休市 / 午休 / 收盘后都不推进 K 线。
    assert builder.slot_for_time(pd.Timestamp("2026-12-30 10:20")) is None
    assert builder.slot_for_time(pd.Timestamp("2026-12-30 12:00")) is None
    assert builder.slot_for_time(pd.Timestamp("2026-12-30 15:01")) is None
    assert builder.slot_for_time(pd.Timestamp("2026-12-30 10:31")) == pd.Timestamp(
        "2026-12-30 10:45"
    )
    assert builder.slot_for_time(pd.Timestamp("2026-12-30 10:05")) == pd.Timestamp(
        "2026-12-30 10:15"
    )
    custom = LiveBarBuilder(
        "lh2703",
        "15",
        {"risk": {"contracts": {"lh": {"trading_sessions": "09:00-10:00,10:15-11:30"}}}},
    )
    assert custom.slot_for_time(pd.Timestamp("2026-12-30 10:05")) is None
    # 节假日不生成槽位。
    assert builder.slot_for_time(pd.Timestamp("2026-10-01 09:05")) is None

    night = LiveBarBuilder("fu2703", "15")
    assert night.slot_for_time(pd.Timestamp("2026-12-30 21:05")) == pd.Timestamp(
        "2026-12-30 21:15"
    )
    assert night.slot_for_time(pd.Timestamp("2026-12-30 23:05")) is None

    early = LiveBarBuilder("ag2701", "15")
    assert early.slot_for_time(pd.Timestamp("2026-12-31 01:05")) == pd.Timestamp(
        "2026-12-31 01:15"
    )
    assert early.slot_for_time(pd.Timestamp("2026-12-31 03:05")) is None
    day_only = LiveBarBuilder("fu2703", "15", include_night=False)
    assert day_only.slot_for_time(pd.Timestamp("2026-12-30 21:05")) is None


def test_live_bar_30_and_60_minutes_follow_chart_slots_not_wall_clock() -> None:
    for period in ("30", "60"):
        builder = LiveBarBuilder("lh2703", period)
        slots = expected_chart_slots(
            "lh2703",
            period,
            "2026-12-30 09:00",
            "2026-12-30 15:00",
        )
        first = builder.slot_for_time(pd.Timestamp("2026-12-30 09:05"))
        assert first == slots[0]
        assert builder.slot_for_time(pd.Timestamp("2026-12-30 10:20")) is None
        afternoon = pd.Timestamp("2026-12-30 10:31")
        expected = slots[int(slots.searchsorted(afternoon, side="left"))]
        assert builder.slot_for_time(afternoon) == expected


def test_live_bar_day_and_week_slots() -> None:
    daily = LiveBarBuilder("lh2703", "D")
    assert daily.slot_for_time(pd.Timestamp("2026-11-27 09:00")) == pd.Timestamp("2026-11-27")
    # 周五夜盘归属下一交易日周一。
    assert daily.slot_for_time(pd.Timestamp("2026-11-27 21:00")) == pd.Timestamp("2026-11-30")

    weekly = LiveBarBuilder("lh2703", "W")
    assert weekly.slot_for_time(pd.Timestamp("2026-11-25 10:00")) == pd.Timestamp("2026-11-27")

    state = daily.update_quote(
        _quote("09:01:00", 100.0, 1000.0),
        now=pd.Timestamp("2026-12-30 09:01:01"),
        stale_seconds=1,
    )
    assert state is not None
    assert state.slot == pd.Timestamp("2026-12-30")
    # 日线不会因为过了槽位零点就被自动收线。
    assert daily.finalize_if_overdue(now=pd.Timestamp("2026-12-31 09:00")) is None
    assert daily.current is state


def test_live_bar_ignores_stale_invalid_late_and_duplicate_quotes() -> None:
    builder = LiveBarBuilder("lh2703", "5", max_stale_seconds=30)
    now = pd.Timestamp("2026-12-30 09:01:01")
    assert builder.update_quote(_quote("09:01:00", 100.0, 1000.0), now=now, stale_seconds=31) is None
    assert builder.update_quote(_quote("09:01:00", 0.0, 1000.0), now=now, stale_seconds=1) is None
    assert builder.update_quote({"last": 100.0}, now=now, stale_seconds=1) is None
    assert builder.update_quote(_quote("10:20:00", 100.0, 1000.0), now=now, stale_seconds=1) is None

    first = builder.update_quote(_quote("09:01:00", 100.0, 1000.0, 50.0), now=now, stale_seconds=1)
    assert first is not None and first.ticks == 1
    duplicate = builder.update_quote(
        _quote("09:01:00", 100.0, 1000.0, 50.0),
        now=now,
        stale_seconds=1,
    )
    assert duplicate is first
    assert duplicate.ticks == 1

    # 推进到 09:10 槽后，迟到的 09:02 快照不能回改旧 K 线或新 K 线。
    newer = builder.update_quote(
        _quote("09:06:00", 101.0, 1005.0, 51.0),
        now=pd.Timestamp("2026-12-30 09:06:01"),
        stale_seconds=1,
    )
    assert newer is not None
    assert newer.slot == pd.Timestamp("2026-12-30 09:10")
    late = builder.update_quote(
        _quote("09:01:30", 88.0, 1001.0, 49.0),
        now=pd.Timestamp("2026-12-30 09:06:02"),
        stale_seconds=1,
    )
    assert late is newer
    assert newer.low == 101.0
    assert newer.close == 101.0
    assert builder.update_quote(None, now=now) is newer


def test_live_bar_volume_resets_on_new_trading_day_and_finalizes_overdue() -> None:
    builder = LiveBarBuilder("lh2703", "5", finalize_grace_seconds=3)
    first = builder.update_quote(
        _quote("09:01:00", 100.0, 5000.0),
        now=pd.Timestamp("2026-12-30 09:01:01"),
        stale_seconds=1,
    )
    assert first is not None and first.volume == 0.0
    reset = builder.update_quote(
        _quote("09:02:00", 100.5, 8.0),
        now=pd.Timestamp("2026-12-30 09:02:01"),
        stale_seconds=1,
    )
    assert reset is not None and reset.volume == 8.0

    assert builder.finalize_if_overdue(now=pd.Timestamp("2026-12-30 09:05:02")) is None
    finished = builder.finalize_if_overdue(now=pd.Timestamp("2026-12-30 09:05:10"))
    assert finished is not None
    assert finished.slot == pd.Timestamp("2026-12-30 09:05")
    assert builder.current is None
    assert builder.finalize_if_overdue(now=pd.Timestamp("2026-12-30 09:05:20")) is None


def test_apply_forming_bar_extends_timeline_and_keeps_gaps() -> None:
    series = build_chart_series(
        "lh2703",
        "5",
        "2026-12-30 09:00",
        "2026-12-30 09:05",
        _bars([("2026-12-30 09:05", 10.0)]),
    )
    assert series.expected_n == 1
    bar = {
        "open": 11.0,
        "high": 12.0,
        "low": 10.5,
        "close": 11.5,
        "volume": 3.0,
        "oi": 99.0,
    }
    formed = apply_forming_bar(series, "2026-12-30 09:10", bar)
    assert formed.expected_n == 2
    assert formed.forming_slot == pd.Timestamp("2026-12-30 09:10")
    assert formed.present.tolist() == [True, True]
    assert formed.as_dict()["forming"] == "2026-12-30 09:10"
    assert formed.bars.loc[pd.Timestamp("2026-12-30 09:10"), "close"] == 11.5

    # 新形成槽位跳过 09:15 时仍保留缺口位置，不压缩时间轴。
    gap_formed = apply_forming_bar(
        formed,
        "2026-12-30 09:20",
        {**bar, "close": 13.0, "volume": float("nan")},
    )
    assert gap_formed.expected_n == 4
    assert gap_formed.forming_slot == pd.Timestamp("2026-12-30 09:20")
    assert gap_formed.missing_slots.tolist() == [pd.Timestamp("2026-12-30 09:15")]
    assert gap_formed.gaps[0].start == pd.Timestamp("2026-12-30 09:15")
    assert gap_formed.bars.loc[pd.Timestamp("2026-12-30 09:20"), "volume"] == 0.0
    assert gap_formed.bars.loc[pd.Timestamp("2026-12-30 09:10"), "close"] == 11.5

    # 补全缺口时保留形成中标记。
    filled = merge_chart_series(
        gap_formed,
        _bars([("2026-12-30 09:15", 12.5)]),
    )
    assert filled.complete is True
    assert filled.forming_slot == pd.Timestamp("2026-12-30 09:20")

    closed = finalize_forming_bar(filled)
    assert closed.forming_slot is None
    assert closed.present.all()
    assert finalize_forming_bar(closed) is closed
    assert apply_forming_bar(formed, "2026-12-30 08:55", bar) is formed
