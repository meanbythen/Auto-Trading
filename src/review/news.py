"""
复盘用的品种资讯。

功能：按品种名收集复盘当天和前一夜的公开新闻标题，写进基本面段落。
原理：搜索词用「生猪」「燃料油」这种品种名，不用股票代码。
      只保留时间落在窗口里、并且标题或摘要对得上品种关键词的条目。
      新闻只给复盘看，不参与开仓、平仓，也不改仓单给出的多空描述。
      公开搜索失败时写明没拉到，不编新闻。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Any, Callable

from loguru import logger

from src.review.session import previous_trading_day

# 一次复盘最多写几条，避免把报告撑成新闻列表。
MAX_NEWS = 6
_TAG = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class NewsHit:
    """一条已经核对过时间和关键词的资讯。"""

    when: datetime
    title: str
    source: str
    channel: str


def review_news_window(trade_date: date) -> tuple[datetime, datetime]:
    """
    复盘资讯窗口：前一个交易日 21:00，到复盘日 20:59。

    这样能盖住前一夜盘，又不会把下一交易日夜盘的消息算进来。
    """
    start = datetime.combine(previous_trading_day(trade_date), time(21, 0))
    end = datetime.combine(trade_date, time(20, 59, 59))
    return start, end


def _clean(text: object) -> str:
    """去掉搜索结果里的高亮标签，并收成一行。"""
    plain = _TAG.sub("", str(text or ""))
    return " ".join(plain.replace("\n", " ").split())


def _parse_time(value: object) -> datetime | None:
    """把发布时间收成不带时区的本地时间。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        stamp = value
    else:
        try:
            import pandas as pd

            parsed = pd.Timestamp(value)
            if pd.isna(parsed):
                return None
            stamp = parsed.to_pydatetime()
        except Exception:  # noqa: BLE001 - 单条时间坏了就丢掉这一条
            return None
    if stamp.tzinfo is not None:
        stamp = stamp.replace(tzinfo=None)
    return stamp


def _matches(text: str, keys: tuple[str, ...]) -> bool:
    """标题或摘要里要出现品种关键词，避免搜索引擎塞进无关新闻。"""
    return any(key and key in text for key in keys)


def fetch_eastmoney_news(keyword: str) -> list[dict[str, Any]]:
    """
    东方财富公开新闻搜索。

    用品种中文名当关键词。返回原始行，筛选留给 collect_news。
    """
    import akshare as ak

    df = ak.stock_news_em(symbol=keyword)
    if df is None or len(df) == 0:
        return []
    rows: list[dict[str, Any]] = []
    for _, row in df.iterrows():
        rows.append(
            {
                "when": row.get("发布时间"),
                "title": row.get("新闻标题"),
                "summary": row.get("新闻内容"),
                "source": row.get("文章来源") or "东方财富",
                "channel": "东方财富",
            }
        )
    return rows


def fetch_shmet_news(_keyword: str) -> list[dict[str, Any]]:
    """上海金属网公开短讯。金属以外的品种经常筛不到，所以只当补充来源。"""
    import akshare as ak

    df = ak.futures_news_shmet(symbol="全部")
    if df is None or len(df) == 0:
        return []
    rows: list[dict[str, Any]] = []
    for _, row in df.iterrows():
        text = row.get("内容")
        rows.append(
            {
                "when": row.get("发布时间"),
                "title": text,
                "summary": text,
                "source": "上海金属网",
                "channel": "上海金属网",
            }
        )
    return rows


def collect_news(
    name: str,
    keys: tuple[str, ...],
    trade_date: date,
    *,
    fetchers: tuple[Callable[[str], list[dict[str, Any]]], ...] | None = None,
) -> tuple[list[NewsHit], list[str]]:
    """
    收集窗口内的品种资讯。

    返回（命中列表, 来源失败说明）。测试可以传入假的 fetchers，避免上网。
    """
    start, end = review_news_window(trade_date)
    jobs = fetchers or (fetch_eastmoney_news, fetch_shmet_news)
    hits: list[NewsHit] = []
    notes: list[str] = []
    seen: set[str] = set()
    for fetch in jobs:
        try:
            rows = fetch(name)
        except Exception as exc:  # noqa: BLE001 - 一个来源失败，其它来源继续
            label = getattr(fetch, "__name__", "资讯来源")
            logger.info("复盘资讯未取到 {}: {}", label, exc)
            notes.append(f"{label} 暂时拉不到")
            continue
        for row in rows or []:
            when = _parse_time(row.get("when"))
            title = _clean(row.get("title"))
            summary = _clean(row.get("summary"))
            if when is None or not title:
                continue
            if when < start or when > end:
                continue
            if not _matches(title + " " + summary, keys):
                continue
            mark = title[:40]
            if mark in seen:
                continue
            seen.add(mark)
            source = _clean(row.get("source")) or _clean(row.get("channel")) or "公开来源"
            channel = _clean(row.get("channel")) or source
            hits.append(NewsHit(when=when, title=title[:90], source=source, channel=channel))
    hits.sort(key=lambda item: item.when, reverse=True)
    return hits[:MAX_NEWS], notes


def news_report_lines(
    name: str,
    keys: tuple[str, ...],
    trade_date: date,
    *,
    fetchers: tuple[Callable[[str], list[dict[str, Any]]], ...] | None = None,
) -> list[str]:
    """写成复盘「当日基本面」里的资讯段。没有命中时明确说没有。"""
    start, end = review_news_window(trade_date)
    hits, notes = collect_news(name, keys, trade_date, fetchers=fetchers)
    window = f"{start:%m-%d %H:%M} 至 {end:%m-%d %H:%M}"
    lines = [
        f"品种资讯（只收集{name}，时间 {window}，最多 {MAX_NEWS} 条。只供复盘阅读，不参与下单）："
    ]
    if hits:
        for item in hits:
            lines.append(f"  · {item.when:%m-%d %H:%M} 〔{item.source}〕 {item.title}")
    else:
        joined = "、".join(keys)
        lines.append(f"  · 这个时间段里没有搜到和「{joined}」对得上的公开标题。")
    if notes:
        lines.append("  · 有来源没拉到：" + "；".join(notes) + "。")
    lines.append("  · 没搜到不等于当天没有消息。重要内容仍可自己核对后贴进左侧补充框。")
    return lines
