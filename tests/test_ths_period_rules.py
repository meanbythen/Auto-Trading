"""同花顺读图周期限制（只读 15 分钟及以下）、按时间停止、带品种时段预期、本地短周期合成 30/60。"""

from __future__ import annotations

import pandas as pd
import pytest


def test_ths_period_allowed_only_15_and_below() -> None:
    from src.data.ths_chart import _require_ths_period, ths_period_allowed

    for period in ("1", "5", "15"):
        assert ths_period_allowed(period) is True
    for period in ("30", "60", "120", "240", "D", "W", ""):
        assert ths_period_allowed(period) is False
    with pytest.raises(ValueError, match="15 分钟及以下"):
        _require_ths_period("60")


def test_scrape_ths_range_rejects_30_and_60_before_touching_screen() -> None:
    from src.data.ths_chart import scrape_ths_klines_range

    cfg = {"data": {"ths_chart": {"ready_sec": 0}}}
    for period in ("30", "60"):
        with pytest.raises(ValueError, match="只支持 15 分钟及以下"):
            scrape_ths_klines_range(
                cfg,
                "au2702",
                period,
                "2026-12-01 09:00:00",
                "2026-12-31 15:00:00",
            )


def test_walk_stops_at_start_time_not_by_expected_count() -> None:
    from src.data.ths_chart import walk_tooltips

    stamps = [
        "2026-12-31 15:00",
        "2026-12-31 14:45",
        "2026-12-31 13:45",
        "2026-12-31 10:45",
        "2026-12-31 09:30",
        "2026-12-30 15:00",
        "2026-12-30 14:45",
    ]
    rows = [
        {
            "datetime": pd.Timestamp(stamp),
            "open": 1.0,
            "high": 1.0,
            "low": 1.0,
            "close": 1.0,
            "volume": 1.0,
        }
        for stamp in stamps
    ]
    pos = {"i": 0}

    def read() -> dict | None:
        return rows[pos["i"]] if pos["i"] < len(rows) else None

    def press(_key: str) -> None:
        pos["i"] += 1

    got = walk_tooltips(
        read, press, limit=500, pause_sec=0, stop_before="2026-12-31 09:31"
    )
    assert [row["datetime"].strftime("%m-%d %H:%M") for row in got] == [
        stamp[5:] for stamp in stamps[:5]
    ]


def test_expected_and_coverage_include_night_after_midnight_for_symbol() -> None:
    from src.data.coverage import coverage_report, expected_bar_count, expected_bar_times

    start, end = "2026-12-14 09:00:00", "2026-12-15 02:30:00"
    generic = expected_bar_count(start, end, "60")
    au = expected_bar_count(start, end, "60", symbol="au2702")
    # 沪金夜盘到 02:30，00:00/01:00/02:00/02:30 四根要算进去，否则读取上限和缺口都会算少。
    assert au == generic + 4
    labels = {stamp.strftime("%H:%M") for stamp in expected_bar_times(start, end, "60", symbol="au2702")}
    assert {"00:00", "01:00", "02:00", "02:30"} <= labels

    stamps15 = expected_bar_times(start, end, "15", symbol="au2702")
    bars = pd.DataFrame(
        {
            "open": [1.0] * len(stamps15),
            "high": [1.0] * len(stamps15),
            "low": [1.0] * len(stamps15),
            "close": [1.0] * len(stamps15),
            "volume": [1.0] * len(stamps15),
        },
        index=stamps15,
    )
    report = coverage_report(bars, start, end, "15", symbol="au2702")
    assert report.expected_n == len(stamps15)
    assert report.missing_n == 0


def test_synthesize_ths_60_from_local_15_and_refuse_when_lower_missing(tmp_path) -> None:
    from src.data.coverage import expected_bar_times
    from src.data.kline import KlineProvider
    from src.data.quote_check import storage_symbol

    start, end = "2026-12-14 09:00:00", "2026-12-14 15:00:00"
    stamps = expected_bar_times(start, end, "15", symbol="au2702")
    lower = pd.DataFrame(
        {
            "open": [100.0] * len(stamps),
            "high": [101.0] * len(stamps),
            "low": [99.0] * len(stamps),
            "close": [100.5] * len(stamps),
            "volume": [10.0] * len(stamps),
            "oi": [1000.0] * len(stamps),
        },
        index=stamps,
    )
    name = storage_symbol("au2702", "ths")
    provider = KlineProvider({"_project_root": str(tmp_path), "data": {"source": "ths"}})
    provider.store.upsert(name, "15", lower)

    out = provider.synthesize_ths_bars("au2702", "60", start=start, end=end)
    expect60 = expected_bar_times(start, end, "60", symbol="au2702")
    assert out["synth_n"] == len(expect60) == 4
    assert out["added"] == len(expect60)
    bars = provider.store.load(name, "60")
    assert bars is not None and list(bars.index) == list(expect60)

    # 本地 15 分钟缺一根时：只提醒补全，不写库。
    bad_root = tmp_path / "missing"
    bad_provider = KlineProvider({"_project_root": str(bad_root), "data": {"source": "ths"}})
    bad_provider.store.upsert(name, "15", lower.drop(lower.index[2]))
    with pytest.raises(ValueError, match="还缺"):
        bad_provider.synthesize_ths_bars("au2702", "60", start=start, end=end)
    stored_bad = bad_provider.store.load(name, "60")
    assert stored_bad is None or len(stored_bad) == 0


def test_tooltip_year_follows_ref_not_system_year() -> None:
    """信息框不写年份：按参照时刻就近补年，开年读去年 10/11 月不能补成今年。"""
    from datetime import datetime

    from src.data.ths_chart import parse_ths_tooltip

    nov = "11-30 15:00\n开盘 769.04\n收盘 769.80\n最高 769.80\n最低 768.78\n成交量 6353"
    by_ref = parse_ths_tooltip(nov, ref="2026-11-30 15:00:00")
    assert by_ref is not None and by_ref["datetime"] == datetime(2026, 11, 30, 15, 0)
    by_now = parse_ths_tooltip(nov, now=datetime(2027, 1, 2, 17, 40))
    assert by_now is not None and by_now["datetime"].year == 2026

    # 往回跨年：上一根是 2026-01-02，下一根信息框写 12-31，应是 2025 年
    dec = "12-31 15:00\n开盘 10\n收盘 11\n最高 11\n最低 10\n成交量 5"
    cross = parse_ths_tooltip(dec, ref="2026-01-02 09:00:00")
    assert cross is not None and cross["datetime"] == datetime(2025, 12, 31, 15, 0)

    # 读更早的历史（2025 年 3 月）也按参照时刻补年
    mar = "03-15 14:00\n开盘 10\n收盘 11\n最高 11\n最低 10\n成交量 5"
    old = parse_ths_tooltip(mar, ref="2025-03-31 15:00:00")
    assert old is not None and old["datetime"] == datetime(2025, 3, 15, 14, 0)


def test_check_chart_symbol_catches_wrong_contract_early(monkeypatch) -> None:
    import src.data.ths_chart as ths

    monkeypatch.setattr(
        ths, "_window_texts", lambda _hwnd: "同花顺期货通\n燃油2703\n最新3783\n均价3679"
    )
    ths._check_chart_symbol(1, "fu2703")  # 简称「燃油」对全名「燃料油」算匹配
    with pytest.raises(RuntimeError, match="不一致"):
        ths._check_chart_symbol(1, "au2703")  # 月份对得上但品种不符
    with pytest.raises(RuntimeError, match="不一致"):
        ths._check_chart_symbol(1, "fu2702")  # 品种对得上但月份不符
    # 窗口里读不到合约名时不拦
    monkeypatch.setattr(ths, "_window_texts", lambda _hwnd: "同花顺期货通\n最新3783")
    ths._check_chart_symbol(1, "au2702")


def test_preflight_period_rejects_mismatch_after_few_bars() -> None:
    from src.data.coverage import PeriodMismatchError
    from src.data.ths_chart import _preflight_period_rows

    stamps = pd.date_range("2026-12-31 14:00", periods=10, freq="15min")
    rows = [
        {
            "datetime": stamp.to_pydatetime(),
            "open": 1.0,
            "high": 1.0,
            "low": 1.0,
            "close": 1.0,
            "volume": 1.0,
        }
        for stamp in stamps
    ]
    pos = {"i": len(rows) - 1, "reads": 0}

    def read() -> dict | None:
        pos["reads"] += 1
        return rows[pos["i"]] if 0 <= pos["i"] < len(rows) else None

    def press(_key: str) -> None:
        pos["i"] -= 1

    # 主图是 15 分钟、选的是 5 分钟：读 6 根就报错，不等整批读完。
    with pytest.raises(PeriodMismatchError, match="15分钟"):
        _preflight_period_rows(read, press, "5", pause_sec=0)
    assert pos["reads"] <= 8

    pos["i"] = len(rows) - 1
    got = _preflight_period_rows(read, press, "15", pause_sec=0)
    assert len(got) == 6
