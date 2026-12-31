"""K线图页 UI 接入冒烟：完整时间槽、缺口留白、本地加载和网络补全按钮。"""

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


def _wait_loaded(qapp, page: Any, timeout: float = 5.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if page._series is not None and not page._loading:
            return
        time.sleep(0.01)
    raise AssertionError(f"K线页未在 {timeout}s 内完成加载")


def _wait_until(qapp, predicate: Any, timeout: float = 3.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError(f"等待条件未在 {timeout}s 内满足")


def test_chart_widget_keeps_gaps_blank_and_renders(qapp) -> None:
    from src.data.chart_timeline import build_chart_series
    from src.qt_ui.widgets.kline_chart import KlineChartWidget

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
    widget = KlineChartWidget()
    widget.resize(900, 520)
    widget.set_series(series, reset_view=True)
    info = widget.view_info()
    assert info["view_count"] == 6
    assert info["visible_bars"] == 4
    assert info["visible_missing"] == 2
    assert info["visible_gaps"] == 1

    pixmap = widget.grab()
    assert not pixmap.isNull()
    assert pixmap.width() > 0 and pixmap.height() > 0

    widget.zoom(1)
    assert widget.view_info()["view_count"] >= 1
    widget.pan_by(-10)
    assert widget.view_info()["view_start"] == 0
    widget.set_series(series, reset_view=False)
    assert widget.view_info()["view_count"] == 6


def test_chart_page_reads_local_cache_into_complete_slots(qapp, tmp_path: Path) -> None:
    from src.data.bar_store import BarStore
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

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
        "trade": {"symbol": "fu2703"},
        "strategy": {"symbols": ["fu2703"], "legs": [{"symbol": "fu2703"}]},
    }
    context = AppContext(root=tmp_path, cfg=cfg)
    page = ChartPage(context)
    try:
        page.load_chart(
            "fu2703",
            "15",
            "2026-12-30 09:00",
            "2026-12-30 09:30",
            reset_view=True,
        )
        _wait_loaded(qapp, page)
        assert page.chart.series is not None
        assert page.chart.series.symbol == "fu2703"
        assert page.chart.series.expected_n == 2
        assert page.chart.series.have_n == 2
        assert page.chart.series.missing_n == 0
        assert "应有 2 根" in page.status_label.text()
        assert "已有 2" in page.status_label.text()
        assert "缺 0" in page.status_label.text()
        assert page.backfill_btn.isEnabled() is False
        assert not page.chart.grab().isNull()
    finally:
        page.shutdown()


def test_market_panel_shows_five_levels_and_snapshot_delta(qapp) -> None:
    from src.qt_ui.widgets.market_quote_panel import MarketQuotePanel

    bids = [{"price": 3600.0 - index, "volume": 10 + index} for index in range(5)]
    asks = [{"price": 3601.0 + index, "volume": 20 + index} for index in range(5)]
    row = {
        "symbol": "fu2703",
        "last": 3600.0,
        "pre_settlement": 3590.0,
        "pre_close": 3595.0,
        "open": 3590.0,
        "high": 3610.0,
        "low": 3580.0,
        "average": 3598.0,
        "volume": 1000,
        "turnover": 36000000.0,
        "open_interest": 5000,
        "oi_change": 200,
        "upper": 4000.0,
        "lower": 3200.0,
        "time": "14:30:00",
        "bids": bids,
        "asks": asks,
    }
    panel = MarketQuotePanel()
    panel.resize(300, 620)
    panel.set_symbol("fu2703")
    panel.set_quote(row, stale_seconds=1.2, source_text="desk")
    assert panel.last_label.text() == "3600"
    assert "+10.00" in panel.change_label.text()
    assert "+0.28%" in panel.change_label.text()
    assert panel.stat_labels["volume"].text() == "1,000"
    assert panel.stat_labels["open_interest"].text() == "5,000"
    assert panel.stat_labels["oi_change"].text() == "+200"
    assert panel.book_table.item(0, 0).text() == "卖5"
    assert panel.book_table.item(0, 1).text() == "3605"
    assert panel.book_table.item(0, 2).text() == "24"
    assert panel.book_table.item(4, 0).text() == "卖1"
    assert panel.book_table.item(4, 1).text() == "3601"
    assert panel.book_table.item(4, 2).text() == "20"
    assert panel.book_table.item(5, 0).text() == "买1"
    assert panel.book_table.item(5, 1).text() == "3600"
    assert panel.book_table.item(9, 0).text() == "买5"
    assert panel.book_table.item(9, 1).text() == "3596"
    assert "来源 desk" in panel.status_label.text()
    assert "快照增量" in panel.delta_label.text()

    row2 = dict(row)
    row2["volume"] = 1005
    row2["open_interest"] = 5003
    panel.set_quote(row2, stale_seconds=15.0, source_text="desk")
    assert "现手 +5" in panel.delta_label.text()
    assert "增仓 +3" in panel.delta_label.text()
    assert "行情已过期" in panel.status_label.text()
    assert not panel.grab().isNull()


def test_chart_page_right_panel_reads_shared_quote_feed(qapp, tmp_path: Path) -> None:
    from src.data.chart_timeline import build_chart_series
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

    quote = {
        "symbol": "fu2703",
        "last": 3600.0,
        "pre_settlement": 3590.0,
        "volume": 1000,
        "open_interest": 5000,
        "bids": [{"price": 3600.0 - index, "volume": 10} for index in range(5)],
        "asks": [{"price": 3601.0 + index, "volume": 20} for index in range(5)],
    }

    class FakeFeed:
        def __init__(self) -> None:
            self.owner_symbols: list[tuple[str, list[str]]] = []
            self.stale = 1.0

        def discover(self, context: Any) -> bool:
            return False

        def request_symbols(self, owner: str, symbols: list[str]) -> list[str]:
            self.owner_symbols.append((owner, list(symbols)))
            return list(symbols)

        def ensure_symbols(self, owner: str | None = None) -> None:
            return None

        def latest_for(self, symbol: str) -> dict[str, Any] | None:
            return dict(quote) if symbol == "fu2703" else None

        def stale_seconds_for(self, symbol: str) -> float:
            return self.stale

        def source_name_for(self, symbol: str) -> str:
            return "desk"

    cfg = {
        "_project_root": str(tmp_path),
        "data": {"source": "tq", "cache_dir": "klines"},
        "trade": {"symbol": "fu2703"},
    }
    context = AppContext(root=tmp_path, cfg=cfg)
    feed = FakeFeed()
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
        assert ("chart", ["fu2703"]) in feed.owner_symbols
        assert page.quote_panel.symbol_label.text() == "fu2703"
        assert page.quote_panel.last_label.text() == "3600"
        assert page.quote_panel.book_table.item(5, 1).text() == "3600"
        assert "来源 desk" in page.quote_panel.status_label.text()

        feed.stale = 20.0
        page._refresh_quote()
        assert "行情已过期" in page.quote_panel.status_label.text()
    finally:
        page.shutdown()


def test_chart_page_forms_live_bar_follows_right_edge_and_keeps_on_history_merge(
    qapp, tmp_path: Path
) -> None:
    from src.data.chart_timeline import build_chart_series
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
        series = build_chart_series(
            "fu2703",
            "15",
            "2026-12-30 09:00",
            "2026-12-30 09:30",
            _bars([("2026-12-30 09:15", 3600.0), ("2026-12-30 09:30", 3610.0)]),
        )
        page.show_series(series)
        assert page.chart.view_info()["forming_visible"] is False

        now = pd.Timestamp("2026-12-30 09:45:01")
        page._process_live_quote(
            {
                "symbol": "fu2703",
                "last": 3615.0,
                "volume": 1010,
                "open_interest": 5020,
                "time": "09:45:00",
            },
            0.5,
            now,
        )
        assert page._series is not None
        assert page._series.forming_slot == pd.Timestamp("2026-12-30 09:45")
        assert page._series.expected_n == 3
        assert page._series.have_n == 3
        assert page._series.bars.loc[pd.Timestamp("2026-12-30 09:45"), "close"] == 3615.0
        assert "形成中 1 根（实时）" in page.status_label.text()
        # 原视图停在右端，新槽位加入后自动跟随到最右端。
        assert page.chart.view_info()["forming_visible"] is True
        assert not page.chart.grab().isNull()

        page.chart._hover_index = len(page._series.slots) - 1
        page.chart._emit_hover()
        assert page.hover_label.text().startswith("形成中 · ")

        # 越过收线宽限后去掉形成中样式，但已收线的柱子保留。
        page._check_live_finalize(pd.Timestamp("2026-12-30 09:45:20"))
        assert page._series.forming_slot is None
        assert page._series.have_n == 3
        assert "形成中" not in page.status_label.text()

        # 历史/补全结果还没包含刚收线的实时柱时，合并结果不能把它弄丢。
        history = build_chart_series(
            "fu2703",
            "15",
            "2026-12-30 09:00",
            "2026-12-30 09:45",
            _bars([("2026-12-30 09:15", 3600.0), ("2026-12-30 09:30", 3610.0)]),
        )
        merged = page._overlay_live_series(history)
        assert merged.complete is True
        assert merged.bars.loc[pd.Timestamp("2026-12-30 09:45"), "close"] == 3615.0
    finally:
        page.shutdown()


def test_chart_page_trade_panel_attaches_shared_trader_and_places_orders(
    qapp, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    from src.data.chart_timeline import build_chart_series
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage
    from src.trader.base import OrderResult
    from src.trader.ctp_logic import PositionView

    quote = {
        "symbol": "fu2703",
        "last": 3600.0,
        "volume": 1000,
        "open_interest": 5000,
        "bids": [{"price": 3599.0, "volume": 10}],
        "asks": [{"price": 3601.0, "volume": 20}],
    }

    class FakeFeed:
        def discover(self, context: Any) -> bool:
            return False

        def request_symbols(self, owner: str, symbols: list[str]) -> list[str]:
            return list(symbols)

        def ensure_symbols(self, owner: str | None = None) -> None:
            return None

        def latest_for(self, symbol: str) -> dict[str, Any] | None:
            return dict(quote) if symbol == "fu2703" else None

        def stale_seconds_for(self, symbol: str) -> float:
            return 1.0

        def source_name_for(self, symbol: str) -> str:
            return "desk"

    class FakeTrader:
        def __init__(self) -> None:
            self.settings = SimpleNamespace(max_order_volume=5)
            order = SimpleNamespace(
                order_ref="7",
                symbol="fu2703",
                price=3599.0,
                volume=1,
                filled=0,
                remaining=1,
                status="submitted",
            )
            self.gateway = SimpleNamespace(
                session=SimpleNamespace(ready=True),
                positions={
                    "fu2703": PositionView(long_today=2, long_open_cost=72_000.0)
                },
                table=SimpleNamespace(orders={"7": order}),
                account={"balance": 100000.0, "available": 80000.0, "margin": 20000.0},
            )
            self.requests: list[tuple[Any, int | None]] = []
            self.cancelled: list[str] = []

        def place_order(self, request: Any, *, max_volume: int | None = None) -> OrderResult:
            self.requests.append((request, max_volume))
            return OrderResult(ok=True, message="已报")

        def cancel_ref(self, ref: str) -> OrderResult:
            self.cancelled.append(ref)
            return OrderResult(ok=True, message=f"已撤 {ref}")

        def cancel_all_working(self) -> OrderResult:
            self.cancelled.append("all")
            return OrderResult(ok=True, message="已撤销全部未成交委托。")

        def fetch_account_snapshot(self) -> tuple[bool, str]:
            return True, "柜台持仓：fu2703 买 2 手"

        def fetch_working_orders(self) -> tuple[bool, str]:
            return True, "未成交 1 笔"

    cfg = {
        "_project_root": str(tmp_path),
        "data": {"source": "tq", "cache_dir": "klines"},
        "trade": {"symbol": "fu2703"},
    }
    context = AppContext(root=tmp_path, cfg=cfg)
    feed = FakeFeed()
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
        panel = page.trade_panel
        assert "未连接柜台" in panel.conn_label.text()
        assert panel.symbol_label.text() == "fu2703"
        assert all(not button.isEnabled() for button in panel._buttons)

        # 本页柜台已登录时共用其连接，不新建账号/连接。
        trader = FakeTrader()
        context.desk_session = trader
        page._refresh_quote()
        assert "已接入K线图柜台" in panel.conn_label.text()
        assert "多 2 手" in panel.position_label.text()
        assert page.chart.position_markers == [
            {"side": "long", "lots": 2, "price": 3600.0, "stop": 0.0}
        ]
        assert "7 fu2703 3599" in panel.order_combo.itemText(0)
        assert all(button.isEnabled() for button in panel._buttons)

        # 点盘口价格回填为手动价格；改回对手价后买开吃卖一。
        page.quote_panel.price_clicked.emit("3601")
        assert panel.price_mode.currentText() == "手动"
        assert panel.price_edit.text() == "3601"
        panel.price_mode.setCurrentText("对手价")
        panel.price_edit.clear()
        panel.stop_price_edit.setText("3590")
        panel._submit("buy_open")
        _wait_until(qapp, lambda: len(trader.requests) == 1)
        request, limit = trader.requests[0]
        assert request.symbol == "fu2703"
        assert request.side == "buy_open"
        assert request.volume == 1
        assert request.price == 3601.0
        assert request.stop_price == 3590.0
        assert request.remark == "K线图手工"
        assert limit == 5
        _wait_until(qapp, lambda: not panel._busy)
        assert panel.price_edit.text() == "3601"

        # 卖平按空/多方向取买一，并带上 position_side。
        panel._submit("sell_close")
        _wait_until(qapp, lambda: len(trader.requests) == 2)
        request2, _ = trader.requests[1]
        assert request2.side == "close"
        assert request2.position_side == "long"
        assert request2.price == 3599.0
        _wait_until(qapp, lambda: not panel._busy)

        # 撤销与刷新走同一个 trader。
        panel._cancel_selected()
        _wait_until(qapp, lambda: trader.cancelled == ["7"])
        _wait_until(qapp, lambda: not panel._busy)
        panel._cancel_all()
        _wait_until(qapp, lambda: "all" in trader.cancelled)
        _wait_until(qapp, lambda: not panel._busy)
        panel._refresh_account()
        _wait_until(qapp, lambda: "柜台持仓" in panel.log_box.toPlainText())
        _wait_until(qapp, lambda: not panel._busy)
    finally:
        page.shutdown()


def test_market_overview_quote_shows_rows_and_click_switches_symbol(
    qapp, tmp_path: Path
) -> None:
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage
    from src.qt_ui.pages.market_overview_page import MarketOverviewPage

    rows = {
        "fu2703": {
            "symbol": "fu2703",
            "last": 3600.0,
            "bid": 3599.0,
            "ask": 3601.0,
            "bid_volume": 10,
            "ask_volume": 20,
            "upper": 3800.0,
            "lower": 3400.0,
            "time": "09:30:00",
        },
        "ma2701": {
            "symbol": "ma2701",
            "last": 2400.0,
            "bid": 2399.0,
            "ask": 2401.0,
            "bid_volume": 5,
            "ask_volume": 6,
            "upper": 2600.0,
            "lower": 2200.0,
            "time": "09:30:01",
        },
    }

    class FakeFeed:
        def discover(self, context: Any) -> bool:
            return False

        def request_symbols(self, owner: str, symbols: list[str]) -> list[str]:
            return list(symbols)

        def ensure_symbols(self, owner: str | None = None) -> None:
            return None

        def latest_for(self, symbol: str) -> dict[str, Any] | None:
            found = rows.get(symbol.lower())
            return dict(found) if found else None

        def stale_seconds_for(self, symbol: str) -> float:
            return 1.0

        def source_name_for(self, symbol: str) -> str:
            return "chart"

    cfg = {
        "_project_root": str(tmp_path),
        "data": {"source": "tq", "cache_dir": "klines"},
        "trade": {"symbol": "fu2703"},
        "strategy": {"symbols": ["fu2703", "MA2701"]},
    }
    context = AppContext(root=tmp_path, cfg=cfg)
    feed = FakeFeed()
    chart_page = ChartPage(context, quote_feed=feed)
    page = MarketOverviewPage(context, quote_feed=feed, chart_page=chart_page)
    try:
        assert not hasattr(chart_page, "watch_card")
        assert not hasattr(chart_page, "quote_table")
        page._refresh_quotes()
        assert page.quote_table.item(0, 0).text() == "fu2703"
        assert page.quote_table.item(1, 0).text() == "MA2701"
        assert "2400" in page.quote_table.item(1, 1).text()
        assert "2399" in page.quote_table.item(1, 2).text()
        assert page.quote_table.item(1, 8).text() == "09:30:01"
        assert page.quote_table.rowCount() >= 20

        called: list[str] = []

        def fake_load(symbol: str | None = None, **_kwargs: Any) -> None:
            called.append(str(symbol or ""))
            chart_page.trade_panel.set_symbol(str(symbol or ""))

        chart_page.load_chart = fake_load  # type: ignore[method-assign]
        page.watch_panel.price_clicked.emit("MA2701", "2400.00")
        assert called == ["MA2701"]
        assert chart_page.trade_panel.symbol_label.text() == "MA2701"
        assert chart_page.price_mode.currentText() == "手动"
        assert chart_page.price_edit.text() == "2400.00"
        assert "已切到 MA2701" in page.status_label.text()
    finally:
        page.shutdown()
        chart_page.shutdown()


def test_chart_page_backfill_button_updates_gap_series(qapp, tmp_path: Path) -> None:
    from src.data.chart_backfill import BackfillRequest, BackfillResult
    from src.data.chart_timeline import build_chart_series
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

    cfg = {
        "_project_root": str(tmp_path),
        "data": {"source": "tq", "cache_dir": "klines"},
        "trade": {"symbol": "fu2703"},
    }
    context = AppContext(root=tmp_path, cfg=cfg)

    gap_series = build_chart_series(
        "fu2703",
        "15",
        "2026-12-30 09:00",
        "2026-12-30 09:30",
        _bars([("2026-12-30 09:15", 3600.0)]),
    )
    complete_series = build_chart_series(
        "fu2703",
        "15",
        "2026-12-30 09:00",
        "2026-12-30 09:30",
        _bars(
            [
                ("2026-12-30 09:15", 3600.0),
                ("2026-12-30 09:30", 3610.0),
            ]
        ),
    )

    class FakeRemoteService:
        def __init__(self) -> None:
            self.calls: list[tuple[Any, ...]] = []
            self.on_done: Any = None

        def submit(self, symbol, period, start, end, *, include_night=True, on_done=None, on_error=None):
            self.calls.append((symbol, period, start, end, include_night))
            self.on_done = on_done
            return "fake-job"

        def cancel(self, job_id: str) -> bool:
            return True

        def shutdown(self) -> None:
            return None

    fake = FakeRemoteService()
    page = ChartPage(context, remote_service=fake)
    try:
        page.show_series(gap_series)
        assert page.backfill_btn.isEnabled() is True
        assert page.chart.view_info()["visible_missing"] == 1

        page._on_backfill()
        assert fake.calls
        assert fake.calls[0][0] == "fu2703"
        assert fake.calls[0][1] == "15"
        assert fake.on_done is not None
        result = BackfillResult(
            job_id="fake-job",
            request=BackfillRequest("fu2703", "15", gap_series.start, gap_series.end),
            series=complete_series,
            added_n=1,
        )
        fake.on_done(result)
        deadline = time.time() + 3
        while time.time() < deadline and page._series is not complete_series:
            qapp.processEvents()
            time.sleep(0.01)
        assert page._series is complete_series
        assert page.backfill_btn.isEnabled() is False
        assert "本次补入 1" in page.status_label.text()
        assert "缺 0" in page.status_label.text()
    finally:
        page.shutdown()
