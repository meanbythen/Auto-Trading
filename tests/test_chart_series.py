"""K线图阶段1：时间槽生成、历史合并、缺口识别与后台补全服务。"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pandas as pd

from src.data.bar_store import BarStore
from src.data.chart_backfill import (
    ChartBackfillService,
    HistorySource,
    default_history_sources,
)
from src.data.chart_timeline import (
    build_chart_series,
    expected_chart_slots,
    merge_chart_series,
)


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
        },
        index=stamps,
    )


def test_lh_day_slots_skip_tea_break_and_lunch() -> None:
    slots = expected_chart_slots(
        "lh2703",
        "15",
        "2026-12-30 09:00",
        "2026-12-30 15:00",
    )
    hits = [stamp.strftime("%H:%M") for stamp in slots]
    assert hits == [
        "09:15",
        "09:30",
        "09:45",
        "10:00",
        "10:15",
        "10:45",
        "11:00",
        "11:15",
        "11:30",
        "13:45",
        "14:00",
        "14:15",
        "14:30",
        "14:45",
        "15:00",
    ]


def test_night_session_cross_midnight_and_holiday_eve() -> None:
    fu = expected_chart_slots("fu2703", "15", "2026-11-27 21:00", "2026-11-27 23:00")
    assert len(fu) == 8
    assert fu[-1].strftime("%Y-%m-%d %H:%M") == "2026-11-27 23:00"

    ag = expected_chart_slots("ag2701", "15", "2026-11-27 21:00", "2026-11-28 02:30")
    assert len(ag) == 22
    assert ag[0].strftime("%Y-%m-%d %H:%M") == "2026-11-27 21:15"
    assert ag[-1].strftime("%Y-%m-%d %H:%M") == "2026-11-28 02:30"

    # 国庆前 9 月 30 日晚上没有夜盘，10 月 1 日也没有日盘。
    holiday = expected_chart_slots("fu2703", "15", "2026-09-30 09:00", "2026-10-01 23:00")
    assert not any(stamp.date().isoformat() == "2026-09-30" and stamp.hour >= 21 for stamp in holiday)
    assert not any(stamp.date().isoformat() == "2026-10-01" for stamp in holiday)


def test_daily_weekly_and_cffex_slots() -> None:
    daily = expected_chart_slots("lh2703", "D", "2026-11-09", "2026-11-15 23:59")
    assert len(daily) == 5
    assert all(stamp.weekday() < 5 for stamp in daily)

    weekly = expected_chart_slots("lh2703", "W", "2026-11-09", "2026-11-15 23:59")
    assert [stamp.strftime("%Y-%m-%d") for stamp in weekly] == ["2026-11-13"]

    cffex = expected_chart_slots("if2601", "60", "2026-12-30 09:00", "2026-12-30 15:00")
    assert [stamp.strftime("%H:%M") for stamp in cffex] == ["10:30", "11:30", "14:00", "15:00"]


def test_custom_sessions_from_config_are_used() -> None:
    cfg = {
        "risk": {
            "contracts": {
                "lh": {"trading_sessions": "09:00-10:00,10:15-11:30,13:30-15:00"},
            }
        }
    }
    slots = expected_chart_slots(
        "lh2703",
        "15",
        "2026-12-30 09:00",
        "2026-12-30 11:30",
        cfg,
    )
    hits = [stamp.strftime("%H:%M") for stamp in slots]
    assert "10:00" in hits
    assert "10:15" not in hits
    assert "10:30" in hits
    assert "11:30" in hits


def test_gap_is_kept_blank_not_compressed() -> None:
    bars = _bars(
        [
            ("2026-12-30 09:05", 10.0),
            ("2026-12-30 09:10", 11.0),
            ("2026-12-30 09:25", 12.0),
            ("2026-12-30 09:30", 13.0),
            ("2026-12-30 09:17", 99.0),
        ]
    )
    series = build_chart_series(
        "lh2703",
        "5",
        "2026-12-30 09:00",
        "2026-12-30 09:30",
        bars,
    )
    assert series.expected_n == 6
    assert series.have_n == 4
    assert series.missing_n == 2
    assert series.off_grid_n == 1
    assert len(series.gaps) == 1
    gap = series.gaps[0]
    assert gap.start.strftime("%H:%M") == "09:15"
    assert gap.end.strftime("%H:%M") == "09:20"
    assert gap.count == 2
    assert gap.start_index == 2
    assert gap.end_index == 3
    assert list(series.present.to_numpy()) == [True, True, False, False, True, True]
    assert [stamp.strftime("%H:%M") for stamp in series.slots] == [
        "09:05",
        "09:10",
        "09:15",
        "09:20",
        "09:25",
        "09:30",
    ]
    assert bool(series.bars.iloc[2].isna().all())
    assert bool(series.bars.iloc[3].isna().all())
    assert series.bars["close"].iloc[4] == 12.0


def test_merge_fills_only_missing_by_default_and_can_overwrite() -> None:
    base = build_chart_series(
        "lh2703",
        "5",
        "2026-12-30 09:00",
        "2026-12-30 09:30",
        _bars(
            [
                ("2026-12-30 09:05", 10.0),
                ("2026-12-30 09:25", 12.0),
            ]
        ),
    )
    incoming = _bars(
        [
            ("2026-12-30 09:05", 99.0),
            ("2026-12-30 09:15", 20.0),
            ("2026-12-30 09:16", 88.0),
        ]
    )

    filled = merge_chart_series(base, incoming)
    assert filled.missing_n == 3
    assert filled.bars.at[pd.Timestamp("2026-12-30 09:05"), "close"] == 10.0
    assert filled.bars.at[pd.Timestamp("2026-12-30 09:15"), "close"] == 20.0
    assert filled.off_grid_n == 1
    assert [gap.as_dict()["start"] for gap in filled.gaps] == [
        "2026-12-30 09:10",
        "2026-12-30 09:20",
        "2026-12-30 09:30",
    ]

    replaced = merge_chart_series(base, incoming, overwrite=True)
    assert replaced.bars.at[pd.Timestamp("2026-12-30 09:05"), "close"] == 99.0
    assert replaced.bars.at[pd.Timestamp("2026-12-30 09:15"), "close"] == 20.0


def test_backfill_service_orders_sources_and_continues_after_error() -> None:
    slots_missing = _bars(
        [
            ("2026-12-30 09:25", 25.0),
            ("2026-12-30 09:30", 30.0),
        ]
    )

    def local(_symbol: str, _period: str, _start: Any, _end: Any) -> pd.DataFrame:
        return _bars(
            [
                ("2026-12-30 09:05", 5.0),
                ("2026-12-30 09:10", 10.0),
            ]
        )

    def broken(_symbol: str, _period: str, _start: Any, _end: Any) -> pd.DataFrame:
        raise RuntimeError("网络断了")

    def tick(_symbol: str, _period: str, _start: Any, _end: Any) -> pd.DataFrame:
        return slots_missing

    service = ChartBackfillService(
        {},
        sources=[
            HistorySource("local", local),
            HistorySource("remote", broken),
            HistorySource("tick", tick),
        ],
    )
    try:
        result = service.build(
            "lh2703",
            "5",
            "2026-12-30 09:00",
            "2026-12-30 09:30",
        )
    finally:
        service.shutdown()

    assert result.ok
    assert result.added_n == 4
    assert result.series.have_n == 4
    assert result.series.missing_n == 2
    assert [item.source for item in result.attempts] == ["local", "remote", "tick"]
    assert result.attempts[0].added_n == 2
    assert "网络断了" in result.attempts[1].error
    assert result.attempts[2].added_n == 2
    assert pd.isna(result.series.bars.at[pd.Timestamp("2026-12-30 09:15"), "close"])


def test_backfill_service_can_fill_complete_from_second_source() -> None:
    def local(_symbol: str, _period: str, _start: Any, _end: Any) -> pd.DataFrame:
        return _bars(
            [
                ("2026-12-30 09:05", 5.0),
                ("2026-12-30 09:10", 10.0),
            ]
        )

    def remote(_symbol: str, _period: str, _start: Any, _end: Any) -> pd.DataFrame:
        return _bars(
            [
                ("2026-12-30 09:15", 15.0),
                ("2026-12-30 09:20", 20.0),
                ("2026-12-30 09:25", 25.0),
                ("2026-12-30 09:30", 30.0),
            ]
        )

    service = ChartBackfillService(
        {},
        sources=[HistorySource("local", local), HistorySource("remote", remote)],
    )
    try:
        result = service.build("lh2703", "5", "2026-12-30 09:00", "2026-12-30 09:30")
    finally:
        service.shutdown()

    assert result.series.complete
    assert result.series.have_n == 6
    assert result.added_n == 6
    assert [item.added_n for item in result.attempts] == [2, 4]


def test_backfill_service_runs_in_background_and_calls_callback() -> None:
    started = threading.Event()
    gate = threading.Event()

    def local(_symbol: str, _period: str, _start: Any, _end: Any) -> pd.DataFrame:
        started.set()
        gate.wait(3)
        return _bars(
            [
                ("2026-12-30 09:05", 5.0),
                ("2026-12-30 09:10", 10.0),
            ]
        )

    done = threading.Event()
    captured: list[Any] = []
    service = ChartBackfillService({}, sources=[HistorySource("local", local)])
    try:
        before = time.perf_counter()
        job_id = service.submit(
            "lh2703",
            "5",
            "2026-12-30 09:00",
            "2026-12-30 09:30",
            on_done=lambda result: (captured.append(result), done.set()),
        )
        assert time.perf_counter() - before < 0.5
        assert started.wait(1)
        assert not done.is_set()
        gate.set()
        assert done.wait(2)
        waited = service.wait(job_id, timeout=1)
    finally:
        gate.set()
        service.shutdown()

    assert waited is not None
    assert captured and captured[0] is waited
    assert waited.series.have_n == 2
    assert waited.series.expected_n == 6


def test_backfill_service_cancels_queued_job() -> None:
    started = threading.Event()
    gate = threading.Event()
    calls: list[str] = []

    def local(symbol: str, _period: str, _start: Any, _end: Any) -> pd.DataFrame:
        calls.append(symbol)
        started.set()
        gate.wait(3)
        return _bars([("2026-12-30 09:05", 5.0)])

    service = ChartBackfillService({}, sources=[HistorySource("local", local)])
    try:
        first = service.submit("lh2703", "5", "2026-12-30 09:00", "2026-12-30 09:30")
        assert started.wait(1)
        second = service.submit("lh2703", "5", "2026-12-30 09:00", "2026-12-30 09:30")
        assert service.cancel(second)
        gate.set()
        assert service.wait(first, timeout=2) is not None
        cancelled = service.wait(second, timeout=2)
    finally:
        gate.set()
        service.shutdown()

    assert cancelled is not None
    assert cancelled.cancelled
    assert calls == ["lh2703"]


def test_default_local_source_reads_project_bar_store(tmp_path: Path) -> None:
    cache_dir = tmp_path / "klines"
    BarStore(cache_dir / "market.sqlite").upsert(
        "fu2703@tq",
        "15",
        _bars(
            [
                ("2026-12-30 09:15", 3600.0),
                ("2026-12-30 09:30", 3610.0),
            ]
        ),
    )
    cfg = {
        "_project_root": str(tmp_path),
        "data": {"source": "tq", "cache_dir": "klines"},
    }
    sources = default_history_sources(cfg, include_tick=False, include_remote=False)
    service = ChartBackfillService(cfg, sources=sources)
    try:
        result = service.build("fu2703", "15", "2026-12-30 09:00", "2026-12-30 09:30")
    finally:
        service.shutdown()

    assert result.attempts[0].source == "local"
    assert result.attempts[0].read_n == 2
    assert result.attempts[0].added_n == 2
    assert result.series.complete
    assert result.series.bars.at[pd.Timestamp("2026-12-30 09:15"), "close"] == 3600.0
