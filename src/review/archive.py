"""复盘归档：按日期、品种、信号周期各存一份，供页面查询。

旧文件名是「日期_品种」，没有周期。查询时仍能打开，周期显示为空。
新文件名是「日期_品种_信号周期」，同一天同一品种换周期不会互相覆盖。
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

# 从报告里「09:15–15:00 共 15 根」反推信号周期时，只接受这些分钟档。
_BAR_MINUTES = (1, 3, 5, 15, 30, 60, 120)
_SPAN_RE = re.compile(r"(\d{2}:\d{2})[–-](\d{2}:\d{2}) 共 (\d+) 根")
_SIGNAL_RE = re.compile(r"信号周期\s+(\S+)")
_TRAIL_RE = re.compile(r"止损周期\s+(\S+)")

_PERIOD_TOKENS = {"D", "W", "M", "H"}


def reviews_dir(root: Path | str) -> Path:
    return Path(root) / "data" / "reviews"


def safe_symbol(symbol: str) -> str:
    """文件名里只留字母数字、下划线和横线。"""
    return "".join(ch for ch in str(symbol) if ch.isalnum() or ch in ("_", "-")) or "symbol"


def safe_period(period: str) -> str:
    """周期写成文件名的一段。15 分钟是 15，日线是 D。"""
    return "".join(ch for ch in str(period) if ch.isalnum())


def review_stem(trade_date: date, symbol: str, timeframe: str = "") -> str:
    """归档文件名（不含后缀）。有信号周期时接在品种后面。"""
    base = f"{trade_date.isoformat()}_{safe_symbol(symbol)}"
    period = safe_period(timeframe)
    if period:
        return f"{base}_{period}"
    return base


def parse_review_stem(stem: str) -> tuple[str, str, str]:
    """从文件名读出日期、品种、信号周期。读不出周期时第三段是空串。"""
    if len(stem) < 11 or stem[10] != "_":
        return "", stem, ""
    day = stem[:10]
    rest = stem[11:]
    if "_" not in rest:
        return day, rest, ""
    symbol, _, tail = rest.rpartition("_")
    token = tail.upper()
    if symbol and (tail.isdigit() or token in _PERIOD_TOKENS):
        return day, symbol, tail
    return day, rest, ""


def list_review_reports(
    root: Path | str,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    symbol: str = "",
    timeframe: str = "",
) -> list[dict[str, Any]]:
    """列出归档。新的在前。品种、周期留空表示不限。"""
    folder = reviews_dir(root)
    if not folder.exists():
        return []
    want_symbol = str(symbol or "").strip().lower()
    want_tf = safe_period(timeframe)
    rows: list[dict[str, Any]] = []
    for path in folder.glob("*.txt"):
        row = _row_from_file(path)
        if row is None:
            continue
        day = row.get("date")
        if isinstance(day, date):
            if date_from is not None and day < date_from:
                continue
            if date_to is not None and day > date_to:
                continue
        if want_symbol and str(row.get("symbol") or "").strip().lower() != want_symbol:
            continue
        if want_tf and safe_period(str(row.get("timeframe") or "")) != want_tf:
            continue
        rows.append(row)
    rows.sort(
        key=lambda item: (
            str(item.get("date") or ""),
            str(item.get("symbol") or ""),
            str(item.get("timeframe") or ""),
        ),
        reverse=True,
    )
    return rows


def review_filter_choices(root: Path | str) -> dict[str, list[str]]:
    """下拉里出现过的品种和信号周期。"""
    symbols: set[str] = set()
    periods: set[str] = set()
    for row in list_review_reports(root):
        symbol = str(row.get("symbol") or "").strip()
        period = str(row.get("timeframe") or "").strip()
        if symbol:
            symbols.add(symbol)
        if period:
            periods.add(period)
    return {
        "symbols": sorted(symbols),
        "timeframes": sorted(periods, key=lambda item: (not item.isdigit(), int(item) if item.isdigit() else 0, item)),
    }


def periods_from_report_text(text: str) -> tuple[str, str]:
    """从正文读出信号周期和止损周期。

    新报告开头有「信号周期 15分钟」。旧报告没写这句话时，用盘面那一行的
    起止时间和根数反推信号周期（15 根摊在一个日盘上就是 15 分钟，45 根就是 5 分钟）。
    止损周期旧报告里没有，推不出来就留空。
    """
    from src.data.periods import canonical_period

    head = "\n".join(str(text or "").splitlines()[:12])
    signal = _labeled_period(_SIGNAL_RE, head, canonical_period)
    trail = _labeled_period(_TRAIL_RE, head, canonical_period)
    if not signal:
        signal = infer_signal_period(text)
    return signal, trail


def infer_signal_period(text: str) -> str:
    """用「开始–结束 共 N 根」估计信号周期。各段不一致时不猜。"""
    votes: list[str] = []
    for match in _SPAN_RE.finditer(str(text or "")):
        start = _clock(match.group(1))
        end = _clock(match.group(2))
        count = int(match.group(3))
        if start is None or end is None or count <= 0:
            continue
        minutes = _span_minutes(start, end)
        if minutes <= 0:
            continue
        step = minutes / count
        best = min(_BAR_MINUTES, key=lambda item: abs(item - step))
        if abs(best - step) / best <= 0.25:
            votes.append(str(best))
    if votes and len(set(votes)) == 1:
        return votes[0]
    return ""


def _labeled_period(pattern: re.Pattern[str], text: str, canonical) -> str:
    match = pattern.search(text)
    if not match:
        return ""
    raw = match.group(1).strip("，。")
    try:
        code = str(canonical(raw))
    except (TypeError, ValueError):
        return ""
    # 认不出来的写法会被收成 15，这里只收下拉里真正有的名字，避免把空话当成 15 分钟。
    from src.data.periods import period_label

    if period_label(code) != raw and raw not in {code, f"{code}分钟", f"{code}分"}:
        if raw not in {"日线", "周线", "1分钟", "5分钟", "15分钟", "30分钟", "60分钟", "240分钟(4H)"}:
            return ""
    return code


def _clock(text: str) -> datetime | None:
    try:
        return datetime.strptime(text, "%H:%M")
    except ValueError:
        return None


def _span_minutes(start: datetime, end: datetime) -> int:
    """这段钟点跨了多少分钟。跨过午休就去掉 11:30–13:30。跨过午夜就加一天。"""
    minutes = int((end - start).total_seconds() // 60)
    if minutes < 0:
        minutes += 24 * 60
    start_min = start.hour * 60 + start.minute
    end_min = end.hour * 60 + end.minute
    if end_min < start_min:
        end_min += 24 * 60
    lunch_start = 11 * 60 + 30
    lunch_end = 13 * 60 + 30
    if start_min <= lunch_start and end_min >= lunch_end:
        minutes -= 120
    return minutes


def load_review_text(path: Path | str) -> str:
    file = Path(path)
    if not file.exists():
        return ""
    return file.read_text(encoding="utf-8")


def _row_from_file(path: Path) -> dict[str, Any] | None:
    day_text, symbol, timeframe = parse_review_stem(path.stem)
    try:
        day = date.fromisoformat(day_text) if day_text else None
    except ValueError:
        day = None
    trail = ""
    engine = ""
    scope = ""
    effectiveness = stability = credibility = ""
    side = path.with_suffix(".json")
    if side.exists():
        try:
            meta = json.loads(side.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            meta = None
        if isinstance(meta, dict):
            symbol = str(meta.get("symbol") or symbol)
            timeframe = str(meta.get("timeframe") or timeframe)
            trail = str(meta.get("trail_timeframe") or "")
            engine = str(meta.get("engine") or "")
            scope = str(meta.get("scope") or "")
            effectiveness = str(meta.get("effectiveness") or "")
            stability = str(meta.get("stability") or "")
            credibility = str(meta.get("credibility") or "")
            raw_day = str(meta.get("date") or "")
            try:
                day = date.fromisoformat(raw_day) if raw_day else day
            except ValueError:
                pass
    if not timeframe or not trail:
        # 旧报告成绩单里没有周期。正文写了就用正文，没写就按K线疏密看信号周期。
        try:
            body = path.read_text(encoding="utf-8")
        except OSError:
            body = ""
        found_tf, found_trail = periods_from_report_text(body)
        timeframe = timeframe or found_tf
        trail = trail or found_trail
    if day is None and not symbol:
        return None
    return {
        "date": day,
        "symbol": symbol,
        "timeframe": timeframe,
        "trail_timeframe": trail,
        "engine": engine,
        "scope": scope,
        "effectiveness": effectiveness,
        "stability": stability,
        "credibility": credibility,
        "path": path,
    }
