"""K线图阶段7：离线、缺数据、断线、夜盘与节假日页面级回归。"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pandas as pd
import pytest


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


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    from src.qt_ui.theme.qss import apply_theme

    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    yield app


def _wait_loaded(qapp: Any, page: Any, timeout: float = 5.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if page._series is not None and not page._loading:
            return
        time.sleep(0.01)
    raise AssertionError(f"K线页未在 {timeout}s 内完成加载")


def _wait_until(qapp: Any, predicate: Any, timeout: float = 5.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError(f"等待条件未在 {timeout}s 内满足")


def test_offline_empty_cache_shows_missing_slots_and_failed_backfill(
    qapp, tmp_path: Path
) -> None:
    from src.data.chart_backfill import ChartBackfillService, HistorySource
    from src.data.chart_timeline import expected_chart_slots
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

    cfg = {
        "_project_root": str(tmp_path),
        "data": {"source": "tq", "cache_dir": "klines"},
        "trade": {"symbol": "fu2703"},
    }
    context = AppContext(root=tmp_path, cfg=cfg)
    page = ChartPage(context)
    try:
        page.load_chart(
            "fu2703", "15", "2026-12-30 09:00", "2026-12-30 10:00", reset_view=True
        )
        _wait_loaded(qapp, page)
        series = page._series
        assert series is not None
        expected = expected_chart_slots(
            "fu2703", "15", "2026-12-30 09:00", "2026-12-30 10:00"
        )
        assert series.expected_n == len(expected)
        assert series.have_n == 0
        assert series.missing_n == len(expected)
        assert series.complete is False
        assert page.backfill_btn.isEnabled() is True
        assert f"缺 {len(expected)}" in page.status_label.text()
        info = page.chart.view_info()
        assert info["visible_missing"] == len(expected)
        assert info["overlay_count"] == 0
        assert not page.chart.grab().isNull()

        page.chart._hover_index = 1
        page.chart._emit_hover()
        assert "该槽位无K线" in page.hover_label.text()

        def broken(_symbol: str, _period: str, _start: Any, _end: Any) -> pd.DataFrame:
            raise ConnectionError("离线，无网络")

        page._remote_service = ChartBackfillService(
            {}, sources=[HistorySource("remote", broken)]
        )
        page._on_backfill()
        _wait_until(
            qapp, lambda: page._last_result is not None and not page._loading
        )
        result = page._last_result
        assert result is not None
        assert result.added_n == 0
        assert result.attempts and "离线，无网络" in result.attempts[0].error
        assert page._series is not None
        assert page._series.missing_n == len(expected)
        assert "来源 remote失败" in page.status_label.text()
        assert page.backfill_btn.isEnabled() is True
    finally:
        page.shutdown()


def test_partial_missing_slots_keep_gaps_and_indicators_skip_them(qapp, tmp_path: Path) -> None:
    from src.data.chart_indicators import compute_indicator_lines
    from src.data.chart_signals import replay_signals
    from src.data.chart_timeline import build_chart_series
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

    cfg = {
        "_project_root": str(tmp_path),
        "data": {"source": "tq", "cache_dir": "klines"},
        "trade": {"symbol": "lh2703"},
    }
    context = AppContext(root=tmp_path, cfg=cfg)
    page = ChartPage(context)
    try:
        series = build_chart_series(
            "lh2703",
            "5",
            "2026-12-30 09:00",
            "2026-12-30 09:30",
            _bars(
                [
                    ("2026-12-30 09:05", 10.0),
                    ("2026-12-30 09:10", 11.0),
                    ("2026-12-30 09:25", 12.0),
                    ("2026-12-30 09:30", 13.0),
                ]
            ),
        )
        page.set_indicators(["EMA12", "BOLL"])
        page.show_series(series)
        assert page._series is series
        assert series.missing_n == 2
        assert len(series.gaps) == 1
        assert page.chart.view_info()["visible_missing"] == 2
        assert page.backfill_btn.isEnabled() is True
        ema = {line.key: line for line in compute_indicator_lines(series, ["EMA12"])}
        values = ema["EMA12"].values
        assert pd.isna(values.iloc[2])  # 09:15 缺数据
        assert pd.isna(values.iloc[3])  # 09:20 缺数据
        assert pd.notna(values.iloc[0]) and pd.notna(values.iloc[4])
        assert not page.chart.grab().isNull()

        page.chart._hover_index = 2
        page.chart._emit_hover()
        assert "缺口 2 根" in page.hover_label.text()

        # 信号回放只吃已有 K 线，缺槽不参与窗口也不崩。
        cfg_signal = {
            "strategy": {
                "engine": "dual_ma",
                "flatten_at_close": False,
                "legs": [
                    {
                        "symbol": "lh2703",
                        "engine": "dual_ma",
                        "timeframe": "5",
                        "params": {"dual_ma": {"short_period": 2, "long_period": 3}},
                    }
                ],
            },
            "trade": {"symbol": "lh2703"},
        }
        closed = series.bars.loc[series.present]
        result = replay_signals(cfg_signal, "lh2703", "5", closed, cancel=lambda: False)
        assert result.error == ""
        assert result.period_mismatch is False
        assert result.bars_n == 4
    finally:
        page.shutdown()


def test_quote_disconnect_and_stale_do_not_corrupt_live_bar(qapp, tmp_path: Path) -> None:
    from src.data.chart_timeline import build_chart_series
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

    quote = {
        "symbol": "fu2703",
        "last": 3615.0,
        "volume": 1010,
        "open_interest": 5020,
    }

    class ToggleFeed:
        def __init__(self) -> None:
            self.offline = False
            self.quote: dict[str, Any] = dict(quote)

        def discover(self, _context: Any) -> bool:
            return False

        def request_symbols(self, _owner: str, symbols: list[str]) -> list[str]:
            return list(symbols)

        def ensure_symbols(self, _owner: str | None = None) -> None:
            return None

        def latest_for(self, symbol: str) -> dict[str, Any] | None:
            if self.offline:
                raise ConnectionError("行情源断线")
            return dict(self.quote) if symbol.lower() == "fu2703" else None

        def stale_seconds_for(self, _symbol: str) -> float:
            return 1.0

        def source_name_for(self, _symbol: str) -> str:
            return "desk"

    cfg = {
        "_project_root": str(tmp_path),
        "data": {"source": "tq", "cache_dir": "klines"},
        "trade": {"symbol": "fu2703"},
    }
    context = AppContext(root=tmp_path, cfg=cfg)
    feed = ToggleFeed()
    page = ChartPage(context, quote_feed=feed)
    try:
        series = build_chart_series(
            "fu2703",
            "15",
            "2026-12-30 09:00",
            "2026-12-30 09:30",
            _bars([("2026-12-30 09:15", 3600.0), ("2026-12-30 09:30", 3610.0)]),
        )
        page.show_series(series)

        # 断线时刷新行情不能抛异常，图表仍保持可渲染。
        feed.offline = True
        page._refresh_quote()
        _wait_until(qapp, lambda: page.quote_panel.symbol_label.text() == "fu2703")
        assert page._series is not None
        assert not page.chart.grab().isNull()

        # 断线恢复后收到实时快照，形成 09:45 新柱。
        feed.offline = False
        live_row = {**quote, "time": "09:45:00"}
        page._process_live_quote(
            live_row, 0.5, pd.Timestamp("2026-12-30 09:45:01")
        )
        assert page._series is not None
        assert page._series.forming_slot == pd.Timestamp("2026-12-30 09:45")
        assert page._series.bars.loc[pd.Timestamp("2026-12-30 09:45"), "close"] == 3615.0
        assert page.chart.view_info()["forming_visible"] is True

        # 断线期间的过期快照和非法价格不覆盖正在形成的 K 线。
        feed.offline = True
        page._refresh_quote()
        stale_row = dict(live_row)
        stale_row["last"] = 3999.0
        page._process_live_quote(stale_row, 120.0, pd.Timestamp("2026-12-30 09:45:20"))
        assert page._series.bars.loc[pd.Timestamp("2026-12-30 09:45"), "close"] == 3615.0
        bad_row = dict(live_row)
        bad_row["last"] = -1.0
        page._process_live_quote(bad_row, 0.5, pd.Timestamp("2026-12-30 09:45:20"))
        assert page._series.bars.loc[pd.Timestamp("2026-12-30 09:45"), "close"] == 3615.0

        # 重连后新快照继续更新同一根形成线。
        feed.offline = False
        page._process_live_quote(
            {**quote, "last": 3620.0, "volume": 1015, "time": "09:44:59"},
            0.5,
            pd.Timestamp("2026-12-30 09:45:31"),
        )
        assert page._series.bars.loc[pd.Timestamp("2026-12-30 09:45"), "close"] == 3620.0

        # 超过收线宽限期后形成线转成普通已收线柱。
        page._check_live_finalize(pd.Timestamp("2026-12-30 09:45:40"))
        assert page._series.forming_slot is None
        assert page._series.have_n == 3
        assert not page.chart.grab().isNull()
    finally:
        page.shutdown()


def test_night_session_page_load_and_cross_midnight_live_bar(qapp, tmp_path: Path) -> None:
    from src.data.bar_store import BarStore
    from src.data.chart_timeline import expected_chart_slots
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

    cache_dir = tmp_path / "klines"
    BarStore(cache_dir / "market.sqlite").upsert(
        "ag2701@tq",
        "15",
        _bars(
            [
                ("2026-11-27 21:30", 3800.0),
                ("2026-11-27 22:00", 3810.0),
                ("2026-11-28 01:00", 3820.0),
                ("2026-11-28 02:15", 3830.0),
            ]
        ),
    )
    cfg = {
        "_project_root": str(tmp_path),
        "data": {"source": "tq", "cache_dir": "klines"},
        "trade": {"symbol": "ag2701"},
    }
    context = AppContext(root=tmp_path, cfg=cfg)
    page = ChartPage(context)
    try:
        page.load_chart(
            "ag2701", "15", "2026-11-27 21:00", "2026-11-28 02:30", reset_view=True
        )
        _wait_loaded(qapp, page)
        series = page._series
        assert series is not None
        assert series.slots[0] == pd.Timestamp("2026-11-27 21:15")
        assert series.slots[-1] == pd.Timestamp("2026-11-28 02:30")
        assert series.have_n == 4
        assert series.missing_n == len(
            expected_chart_slots(
                "ag2701", "15", "2026-11-27 21:00", "2026-11-28 02:30"
            )
        ) - 4
        assert series.bars.loc[pd.Timestamp("2026-11-28 01:00"), "close"] == 3820.0
        assert "ag2701" in page.status_label.text()
        assert not page.chart.grab().isNull()

        # 夜盘跨零点的实时快照应落到次日的凌晨槽位。
        page._process_live_quote(
            {
                "symbol": "ag2701",
                "last": 3840.0,
                "volume": 200,
                "open_interest": 900,
                "time": "02:15:00",
            },
            0.5,
            pd.Timestamp("2026-11-28 02:15:05"),
        )
        assert page._series is not None
        assert page._series.forming_slot == pd.Timestamp("2026-11-28 02:15")
        assert page._series.bars.loc[pd.Timestamp("2026-11-28 02:15"), "close"] == 3840.0
        assert "形成中 1 根" in page.status_label.text()
        assert not page.chart.grab().isNull()
    finally:
        page.shutdown()


def test_holiday_slots_and_page_load_skip_closed_days(qapp, tmp_path: Path) -> None:
    from src.data.bar_store import BarStore
    from src.data.chart_timeline import expected_chart_slots
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

    slots = expected_chart_slots(
        "fu2703", "15", "2026-09-30 09:00", "2026-10-09 15:00"
    )
    dates = {stamp.date().isoformat() for stamp in slots}
    assert dates == {"2026-09-30", "2026-10-08", "2026-10-09"}
    assert not any(
        stamp.date().isoformat() == "2026-09-30" and stamp.hour >= 18
        for stamp in slots
    )
    daily = expected_chart_slots("fu2703", "D", "2026-09-28", "2026-10-12 23:59")
    assert [stamp.strftime("%Y-%m-%d") for stamp in daily] == [
        "2026-09-28",
        "2026-09-29",
        "2026-09-30",
        "2026-10-08",
        "2026-10-09",
        "2026-10-12",
    ]

    cache_dir = tmp_path / "klines"
    BarStore(cache_dir / "market.sqlite").upsert(
        "fu2703@tq",
        "15",
        _bars(
            [
                ("2026-09-30 09:15", 3600.0),
                ("2026-10-08 09:15", 3620.0),
            ]
        ),
    )
    cfg = {
        "_project_root": str(tmp_path),
        "data": {"source": "tq", "cache_dir": "klines"},
        "trade": {"symbol": "fu2703"},
    }
    context = AppContext(root=tmp_path, cfg=cfg)
    page = ChartPage(context)
    try:
        page.load_chart(
            "fu2703", "15", "2026-09-30 09:00", "2026-10-09 15:00", reset_view=True
        )
        _wait_loaded(qapp, page)
        series = page._series
        assert series is not None
        assert series.have_n == 2
        series_dates = {stamp.date().isoformat() for stamp in series.slots}
        assert series_dates == {"2026-09-30", "2026-10-08", "2026-10-09"}
        assert not any(
            stamp.date().isoformat() in {"2026-10-01", "2026-10-02", "2026-10-05", "2026-10-06", "2026-10-07"}
            for stamp in series.slots
        )
        assert series.missing_n == series.expected_n - 2
        assert page.backfill_btn.isEnabled() is True
        assert "缺 " in page.status_label.text()
        assert not page.chart.grab().isNull()
    finally:
        page.shutdown()
