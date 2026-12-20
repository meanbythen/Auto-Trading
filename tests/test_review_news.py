"""复盘品种资讯：只按品种词和时间窗口收集，不参与下单。不访问外网。"""

from __future__ import annotations

from datetime import date, datetime

from src.domain.products import product_of
from src.review.fundamental import collect_fundamentals
from src.review.news import news_report_lines, review_news_window
from src.review.sources import sources_for


def test_hog_and_fuel_keywords() -> None:
    """生猪、燃料油要能对上品种名和关键词。"""
    assert product_of("lh2703") == ("lh", "生猪", ("生猪", "仔猪", "能繁母猪", "猪价"))
    assert product_of("fu2701")[1] == "燃料油"
    assert "船燃" in product_of("fu2701")[2]
    assert "生猪" in sources_for("lh2703")["name"]


def test_window_covers_previous_night_not_next_night() -> None:
    """周一的前一夜从上周五 21:00 算起，到周一晚上下一夜盘之前结束。"""
    start, end = review_news_window(date(2026, 10, 12))
    assert start == datetime(2026, 10, 9, 21, 0)
    assert end == datetime(2026, 10, 12, 20, 59, 59)


def test_news_keeps_matching_titles_inside_window() -> None:
    def _rows(_keyword: str) -> list[dict]:
        return [
            {
                "when": "2026-10-09 22:10:00",
                "title": "夜盘生猪价格走弱",
                "summary": "",
                "source": "期货日报",
                "channel": "东方财富",
            },
            {
                "when": "2026-10-12 09:05:00",
                "title": "仔猪补栏放缓",
                "summary": "",
                "source": "经济日报",
                "channel": "东方财富",
            },
            {
                "when": "2026-10-12 21:30:00",
                "title": "生猪夜盘开盘",
                "summary": "",
                "source": "期货日报",
                "channel": "东方财富",
            },
            {
                "when": "2026-10-12 10:00:00",
                "title": "原油库存增加",
                "summary": "炼厂开工回升",
                "source": "新华社",
                "channel": "东方财富",
            },
        ]

    lines = news_report_lines(
        "生猪",
        ("生猪", "仔猪", "能繁母猪", "猪价"),
        date(2026, 10, 12),
        fetchers=(_rows,),
    )
    text = "\n".join(lines)
    assert "夜盘生猪价格走弱" in text
    assert "仔猪补栏放缓" in text
    assert "生猪夜盘开盘" not in text
    assert "原油库存增加" not in text
    assert "不参与下单" in text


def test_empty_news_is_explicit() -> None:
    lines = news_report_lines(
        "燃料油",
        ("燃料油", "船燃", "原油"),
        date(2026, 10, 12),
        fetchers=(lambda _keyword: [],),
    )
    text = "\n".join(lines)
    assert "没有搜到" in text
    assert "燃料油、船燃、原油" in text


def test_failed_source_does_not_block_the_other() -> None:
    def _boom(_keyword: str) -> list[dict]:
        raise RuntimeError("网站超时")

    def _ok(_keyword: str) -> list[dict]:
        return [
            {
                "when": "2026-10-12 11:00:00",
                "title": "燃料油库存回升",
                "summary": "",
                "source": "上海金属网",
                "channel": "上海金属网",
            }
        ]

    text = "\n".join(
        news_report_lines(
            "燃料油",
            ("燃料油",),
            date(2026, 10, 12),
            fetchers=(_boom, _ok),
        )
    )
    assert "燃料油库存回升" in text
    assert "暂时拉不到" in text


def test_offline_review_does_not_fetch_news_or_change_bias() -> None:
    view = collect_fundamentals("lh2703", date(2026, 10, 12), fetch_remote=False)
    text = "\n".join(view.lines)
    assert "没有去网上拉库存、基差和品种资讯" in text
    assert view.bias == "unknown"
    assert "生猪" in text
