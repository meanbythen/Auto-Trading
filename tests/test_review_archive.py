"""复盘按日期、品种、信号周期归档，旧文件仍能查到。"""

from __future__ import annotations

from datetime import date

from src.review.archive import list_review_reports, parse_review_stem, review_stem


def test_stem_keeps_old_name_when_period_missing() -> None:
    assert review_stem(date(2026, 12, 16), "lh2703") == "2026-12-16_lh2703"
    assert review_stem(date(2026, 12, 16), "lh2703", "15") == "2026-12-16_lh2703_15"


def test_parse_old_and_new_filenames() -> None:
    assert parse_review_stem("2026-12-16_lh2703") == ("2026-12-16", "lh2703", "")
    assert parse_review_stem("2026-12-16_lh2703_15") == ("2026-12-16", "lh2703", "15")
    assert parse_review_stem("2026-12-16_lh2703_D") == ("2026-12-16", "lh2703", "D")


def test_old_report_period_is_read_from_bar_spacing(tmp_path) -> None:
    """旧报告没写周期时，按盘面「共几根」还原信号周期。"""
    folder = tmp_path / "data" / "reviews"
    folder.mkdir(parents=True)
    (folder / "2026-12-16_lh2703.txt").write_text(
        "【收盘复盘】lh2703    2026-12-16    前夜盘+日盘\n"
        "  09:15–15:00 共 15 根。开 8955 高 8980 低 8800 收 8805。\n",
        encoding="utf-8",
    )
    (folder / "2026-11-13_fu2701.txt").write_text(
        "【收盘复盘】fu2701    2026-11-13    前夜盘+日盘\n"
        "  21:05–23:00 共 24 根。\n"
        "  09:05–15:00 共 45 根。\n",
        encoding="utf-8",
    )
    rows = {row["symbol"]: row["timeframe"] for row in list_review_reports(tmp_path)}
    assert rows["lh2703"] == "15"
    assert rows["fu2701"] == "5"


def test_written_period_line_is_preferred() -> None:
    from src.review.archive import periods_from_report_text

    signal, trail = periods_from_report_text(
        "【收盘复盘】lh2703\n信号周期 60分钟    止损周期 15分钟\n  09:15–15:00 共 15 根。\n"
    )
    assert signal == "60"
    assert trail == "15"


def test_list_filters_by_date_symbol_and_period(tmp_path) -> None:
    folder = tmp_path / "data" / "reviews"
    folder.mkdir(parents=True)
    (folder / "2026-12-15_lh2703.txt").write_text("旧报告没有周期", encoding="utf-8")
    (folder / "2026-12-16_lh2703_15.txt").write_text("15分钟", encoding="utf-8")
    (folder / "2026-12-16_lh2703_15.json").write_text(
        '{"date":"2026-12-16","symbol":"lh2703","timeframe":"15","trail_timeframe":"15","engine":"ema_swing"}',
        encoding="utf-8",
    )
    (folder / "2026-12-16_fu2703_60.txt").write_text("60分钟", encoding="utf-8")

    all_rows = list_review_reports(tmp_path)
    assert [row["symbol"] for row in all_rows] == ["lh2703", "fu2703", "lh2703"]

    only = list_review_reports(
        tmp_path,
        date_from=date(2026, 12, 16),
        date_to=date(2026, 12, 16),
        symbol="lh2703",
        timeframe="15",
    )
    assert len(only) == 1
    assert only[0]["timeframe"] == "15"
    assert only[0]["trail_timeframe"] == "15"
    assert only[0]["path"].read_text(encoding="utf-8") == "15分钟"
