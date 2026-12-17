"""策略腿当日日志回溯。

功能：复盘选的合约和信号周期，跟某一条策略腿一致时，
把这个交易日里这条腿自己写下的运行日志收成一段对照。
原理：扫描日志同一根 K 线会每隔几秒重写一次，每根只留最后一次结论。
下单、拦截、止损按事件日志归到同一根 K 线，避免把重复扫描当成很多笔。
成交对照读滑点表里的理论价和实际成交价。
这一段只写进复盘报告，不改开仓、止损和已有的前十四节。
"""

from __future__ import annotations

import csv
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from src.review.session import SessionWindow
from src.review.technical import as_naive_datetime

# 扫描解说里，先认「不符合」，否则「符合」会把它误认成开仓。
_VERDICT_MARKERS = (
    ("不符合开仓条件", "watch"),
    ("符合开仓条件", "open"),
    ("持仓平仓信号", "close"),
    ("已有持仓，继续持有", "hold"),
)

# 下单层事件。对账、记账心跳不进这段，避免把正常轮询说成故障。
_ORDER_EVENTS = {
    "order": "发出委托",
    "order_sent_unconfirmed": "点过下单，没有确认成交",
    "order_fail": "下单失败",
    "order_rejected": "委托被拒",
    "bias_block_open": "下单前乖离过大，放弃开仓",
    "slip_block_open": "开仓滑点过大，放弃开仓",
    "risk_block": "风控拦住",
    "stale_block_open": "行情过期，不开仓",
    "size_skip": "手数没有通过",
    "symbol_frozen": "品种冻结",
    "session_open_block_open": "开盘时段拦住",
    "partial_bar_block_open": "尾盘半根不开仓",
    "intraday_stop": "盘中止损",
    "catch_up_open": "启动时补过开仓",
    "manual_close": "手工平仓",
}

_SCAN_RE = re.compile(
    r"(?P<sym>\S+)\s+扫描解说\s+\|\s+信号(?P<tf>[0-9A-Za-z]+)m\s+"
    r"最新已收盘\s+(?P<bar>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+\|\s+(?P<rest>.+)$"
)
_LOG_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")


def build_leg_trace_lines(
    root: Path | str,
    cfg: dict[str, Any] | None,
    *,
    symbol: str,
    engine: str | None,
    timeframe: str,
    windows: list[SessionWindow],
    replay_opens: int = 0,
) -> list[str]:
    """拼出第十五节。对不上策略腿时只写原因，不去翻日志。"""
    leg = _matching_leg(cfg, symbol, timeframe)
    if leg is None:
        return _mismatch_lines(cfg, symbol, timeframe)
    return _trace_matched(
        Path(root),
        leg,
        symbol=symbol,
        form_engine=engine,
        timeframe=timeframe,
        windows=windows,
        replay_opens=replay_opens,
    )


def _mismatch_lines(cfg: dict[str, Any] | None, symbol: str, timeframe: str) -> list[str]:
    """周期或合约对不上时，说明为什么不拿当天扫描日志来比。"""
    from src.data.periods import canonical_period, period_label
    from src.strategy.leg_config import parse_legs

    want = str(symbol or "").strip().lower()
    same = [
        leg
        for leg in parse_legs(cfg)
        if str(leg.get("symbol") or "").strip().lower() == want
    ]
    lines = ["十五、策略腿当日日志回溯"]
    if not same:
        lines.append(
            f"  {symbol or '这个品种'} 不在策略腿里。这篇只做原来的盘面和重放，"
            "不拿某一条腿的当天运行日志来对照。"
        )
        return lines
    shown = "、".join(
        period_label(str(leg.get("timeframe") or "")) for leg in same if leg.get("timeframe")
    )
    picked = period_label(canonical_period(timeframe)) if str(timeframe or "").strip() else "未选周期"
    lines.append(
        f"  策略腿 {symbol} 的信号周期是 {shown or '未写'}，这次复盘选的是 {picked}。"
        "周期不一致，不把当天这条腿的扫描日志算进这篇。"
    )
    return lines


def _matching_leg(cfg: dict[str, Any] | None, symbol: str, timeframe: str) -> dict[str, Any] | None:
    """合约和信号周期都相同的那条腿。同一合约只保留配置里的第一条。"""
    from src.data.periods import canonical_period
    from src.strategy.leg_config import parse_legs

    want_symbol = str(symbol or "").strip().lower()
    if not want_symbol or not str(timeframe or "").strip():
        return None
    want_tf = canonical_period(timeframe)
    for leg in parse_legs(cfg):
        if str(leg.get("symbol") or "").strip().lower() != want_symbol:
            continue
        if canonical_period(str(leg.get("timeframe") or "")) == want_tf:
            return leg
    return None


def _trace_matched(
    root: Path,
    leg: dict[str, Any],
    *,
    symbol: str,
    form_engine: str | None,
    timeframe: str,
    windows: list[SessionWindow],
    replay_opens: int,
) -> list[str]:
    from src.data.periods import period_label
    from src.strategy.engine_labels import label_for_engine
    from src.strategy.leg_config import leg_is_enabled

    leg_engine = str(leg.get("engine") or "")
    enabled = leg_is_enabled(leg)
    state = "当前启用" if enabled else "当前停用"
    lines = [
        "十五、策略腿当日日志回溯",
        (
            f"  复盘的合约和信号周期对上了策略腿 {symbol}"
            f"（{label_for_engine(leg_engine) if leg_engine else '未写策略'}，"
            f"{period_label(timeframe)}，{state}）。"
        ),
        "  下面按这个交易日的运行日志归纳。同一根 K 线反复扫描，只留最后一次结论。",
    ]
    if form_engine and leg_engine and form_engine != leg_engine:
        lines.append(
            f"  复盘页选的策略是 {label_for_engine(form_engine)}，"
            f"这条腿是 {label_for_engine(leg_engine)}。"
            "日志按这条腿实际写下的记录归纳，和上面用所选策略做的重放不是同一套规则。"
        )
    elif not enabled:
        lines.append("  这条腿现在是停用的。若当天曾经跑过，日志仍按当时写下的记录归纳。")

    scans = _read_scans(root, symbol, timeframe, windows)
    events = _read_events(root, symbol, timeframe, windows)
    fills = _read_fills(root, symbol, windows)
    if not scans and not events and not fills:
        lines.append(
            "  覆盖这个交易日的运行日志里，没有这条腿的扫描、下单或成交。"
            "常见原因是当天没启动，或日志已按保留天数删掉。"
        )
        return lines

    lines.extend(_scan_lines(scans, windows))
    lines.extend(_event_lines(events))
    lines.extend(_fill_lines(fills))
    lines.extend(_stop_lines(scans, events, fills))
    lines.extend(_replay_gap_lines(scans, replay_opens))
    lines.extend(_hint_lines(scans, events, fills))
    return lines


def _scan_lines(scans: dict[str, dict[str, str]], windows: list[SessionWindow]) -> list[str]:
    """每根 K 线的最终结论：开仓、观望原因、平仓和继续持有。"""
    if not scans:
        return ["  扫描：这段没有留下扫描解说。"]
    ordered = sorted(scans)
    opens = [bar for bar, row in scans.items() if row["kind"] == "open"]
    watches = [row for row in scans.values() if row["kind"] == "watch"]
    closes = [row for row in scans.values() if row["kind"] == "close"]
    holds = [row for row in scans.values() if row["kind"] == "hold"]
    longs = sum(1 for bar in opens if "做多" in scans[bar]["text"])
    shorts = sum(1 for bar in opens if "做空" in scans[bar]["text"])
    lines = [
        (
            f"  扫描：记下 {len(scans)} 根已收盘 K 线，"
            f"从 {ordered[0]} 到 {ordered[-1]}。"
        ),
        f"  开仓信号：{len(opens)} 根（做多 {longs}，做空 {shorts}）。",
    ]
    for bar in opens[:6]:
        lines.append(f"    · {bar[5:16]}  {scans[bar]['text']}")
    if len(opens) > 6:
        lines.append(f"    · 其余 {len(opens) - 6} 根不逐条展开。")
    if watches:
        reasons = Counter(_reason_bucket(row["text"]) for row in watches)
        parts = "，".join(f"{name} {count} 根" for name, count in reasons.most_common(4))
        lines.append(f"  观望：{len(watches)} 根。主要卡在 {parts}。")
    if closes or holds:
        lines.append(f"  持仓：平仓信号 {len(closes)} 根，继续持有 {len(holds)} 根。")
    night = [name for name in (w.name for w in windows) if "夜" in name]
    if night:
        night_bars = [bar for bar in ordered if _is_night_clock(bar)]
        if len(night_bars) < 2:
            lines.append("  夜盘几乎没有逐根扫描。这段回溯主要看日盘，或程序是日盘才启动的。")
    return lines


def _event_lines(events: list[dict[str, str]]) -> list[str]:
    """下单和拦截。同一种事件落在同一根 K 线上只算一次。"""
    if not events:
        return ["  下单层：这段没有留下委托或拦截。"]
    counts = Counter(row["label"] for row in events)
    parts = "，".join(f"{name} {count} 根" for name, count in counts.most_common(6))
    lines = [f"  下单层：按 K 线合并后，{parts}。"]
    blocked = [row for row in events if row["event"] in {
        "bias_block_open", "slip_block_open", "risk_block", "stale_block_open",
        "size_skip", "symbol_frozen", "order_fail", "order_rejected",
    }]
    opens = [row for row in events if row["event"] == "order"]
    if blocked and not opens:
        lines.append("  有拦截，没有发出委托。策略若写了符合开仓，也停在下单前。")
    elif opens and blocked:
        lines.append("  既有委托，也有拦截。要看是不同 K 线，还是同一根先给信号再被放弃。")
    return lines


def _fill_lines(fills: list[dict[str, str]]) -> list[str]:
    """实际成交和程序当时记下的理论价。"""
    if not fills:
        return ["  成交：滑点记录里没有这个交易日的成交。"]
    lines = [f"  成交：{len(fills)} 笔。理论价是程序当时用来对照的价格，成交价是实际价。"]
    slips: list[float] = []
    for row in fills[:8]:
        action = _action_text(row.get("action") or "")
        theory = row.get("theory") or "无"
        fill = row.get("fill") or "无"
        slip = row.get("slip")
        extra = f"，不利 {slip} 跳" if slip else ""
        lines.append(f"    · {row.get('when', '')}  {action}  理论 {theory}  成交 {fill}{extra}")
        if slip:
            try:
                slips.append(float(slip))
            except ValueError:
                pass
    if len(fills) > 8:
        lines.append(f"    · 其余 {len(fills) - 8} 笔不逐条展开。")
    if slips:
        slips.sort()
        mid = slips[len(slips) // 2]
        lines.append(f"  这些笔里，不利滑点的中位数是 {mid:g} 跳。正数表示成交比理论价更差。")
    return lines


def _stop_lines(
    scans: dict[str, dict[str, str]],
    events: list[dict[str, str]],
    fills: list[dict[str, str]],
) -> list[str]:
    """止损信号、盘中止损事件、带理论价的平仓成交，三处对一下。"""
    signal_stops = [
        bar for bar, row in scans.items()
        if row["kind"] == "close" and "止损" in row["text"]
    ]
    stop_events = [row for row in events if row["event"] == "intraday_stop"]
    stop_fills = [row for row in fills if row.get("action") == "close" and row.get("theory")]
    if not signal_stops and not stop_events and not stop_fills:
        return ["  止损：这段没有止损信号，也没有止损成交。"]
    lines = [
        (
            f"  止损：平仓信号里写到止损 {len(signal_stops)} 根，"
            f"盘中止损事件 {len(stop_events)} 根，"
            f"带理论止损价的平仓成交 {len(stop_fills)} 笔。"
        )
    ]
    if (signal_stops or stop_events) and not stop_fills:
        lines.append("  程序想到了止损，这段没有对应的止损成交回报。")
    elif stop_fills and not signal_stops and not stop_events:
        lines.append("  有按理论价对照的平仓成交，扫描日志里没有单独写下止损信号。")
    else:
        lines.append("  止损信号和成交回报都有。价差看上面每一笔的不利跳数。")
    return lines


def _replay_gap_lines(scans: dict[str, dict[str, str]], replay_opens: int) -> list[str]:
    """第四节重放的开仓笔数，和当天日志里最后一次写成符合开仓的 K 线数。"""
    live_opens = sum(1 for row in scans.values() if row["kind"] == "open")
    if live_opens == replay_opens:
        return [
            f"  和第四节重放：当天日志 {live_opens} 根符合开仓，重放也是 {replay_opens} 笔。"
        ]
    return [
        (
            f"  和第四节重放：当天日志 {live_opens} 根符合开仓，重放是 {replay_opens} 笔。"
            "对不上时，先分清是后来改了参数，还是下单层把信号拦住了。"
            "第四节用的是当前这份策略参数重放，不是把当天每一句日志再演一遍。"
        )
    ]


def _hint_lines(
    scans: dict[str, dict[str, str]],
    events: list[dict[str, str]],
    fills: list[dict[str, str]],
) -> list[str]:
    """从这一天的分布里抽几句能带回策略优化的话。一天不能改死参数。"""
    hints: list[str] = []
    watches = [row for row in scans.values() if row["kind"] == "watch"]
    opens = [row for row in scans.values() if row["kind"] == "open"]
    if watches:
        name, count = Counter(_reason_bucket(row["text"]) for row in watches).most_common(1)[0]
        if count >= max(3, int(len(watches) * 0.6)):
            hints.append(
                f"今天观望的 K 线里，多数卡在「{name}」。"
                "这是规则在起作用。要不要放宽，用策略优化的检验段看，不要凭这一天改死。"
            )
    blocked = {
        row["event"] for row in events
        if row["event"] in {"bias_block_open", "slip_block_open", "risk_block", "size_skip"}
    }
    if opens and blocked and not any(row["event"] == "order" for row in events):
        hints.append("策略已经写出符合开仓，下单前又被拦住，所以没有委托。执行和信号不是同一步。")
    if not opens and watches and not fills:
        hints.append("全天没有开仓信号，也没有成交。要看是行情没走到规则上，还是过滤把交易日都挡住了。")
    if not hints:
        return []
    return ["  可以留意：", *[f"    · {text}" for text in hints[:3]]]


def _read_scans(
    root: Path,
    symbol: str,
    timeframe: str,
    windows: list[SessionWindow],
) -> dict[str, dict[str, str]]:
    """读 run_日期.log。键是已收盘 K 线时间，值是这根最后一次结论。"""
    from src.data.periods import canonical_period

    want_tf = canonical_period(timeframe)
    want_symbol = symbol.strip().lower()
    found: dict[str, dict[str, str]] = {}
    for path in _run_logs(root, windows):
        try:
            handle = path.open(encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for line in handle:
                if "扫描解说" not in line or want_symbol not in line.lower():
                    continue
                message = line.split(" - ", 1)[-1].strip()
                match = _SCAN_RE.search(message)
                if match is None:
                    continue
                if match.group("sym").strip().lower() != want_symbol:
                    continue
                if canonical_period(match.group("tf")) != want_tf:
                    continue
                bar = match.group("bar")
                try:
                    bar_dt = datetime.strptime(bar, "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    continue
                if not any(window.contains(bar_dt) for window in windows):
                    continue
                kind, text = _verdict(match.group("rest"))
                found[bar] = {"kind": kind, "text": text}
    return found


def _read_events(
    root: Path,
    symbol: str,
    timeframe: str,
    windows: list[SessionWindow],
) -> list[dict[str, str]]:
    """事件日志按 K 线时间桶合并。同一种事件在同一根上只留一条。"""
    path = root / "data" / "events.jsonl"
    if not path.exists():
        return []
    minutes = _period_minutes(timeframe)
    want = symbol.strip().lower()
    seen: set[tuple[str, str]] = set()
    rows: list[dict[str, str]] = []
    try:
        handle = path.open(encoding="utf-8", errors="replace")
    except OSError:
        return []
    with handle:
        for line in handle:
            if want not in line.lower():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            event = str(item.get("event") or "")
            if event not in _ORDER_EVENTS:
                continue
            if str(item.get("symbol") or "").strip().lower() != want:
                continue
            when = _parse_ts(item.get("ts"))
            if when is None or not any(window.contains(when) for window in windows):
                continue
            bucket = _floor_bar(when, minutes).strftime("%Y-%m-%d %H:%M")
            key = (event, bucket)
            if key in seen:
                continue
            seen.add(key)
            rows.append({"event": event, "label": _ORDER_EVENTS[event], "bar": bucket})
    return rows


def _read_fills(
    root: Path,
    symbol: str,
    windows: list[SessionWindow],
) -> list[dict[str, str]]:
    """滑点表：理论价对实际成交价。不利滑点为正。"""
    path = root / "data" / "slippage_log.csv"
    if not path.exists():
        return []
    want = symbol.strip().lower()
    rows: list[dict[str, str]] = []
    try:
        handle = path.open(encoding="utf-8", newline="")
    except OSError:
        return []
    with handle:
        for item in csv.DictReader(handle):
            if str(item.get("symbol") or "").strip().lower() != want:
                continue
            when = _parse_ts(item.get("ts"))
            if when is None or not any(window.contains(when) for window in windows):
                continue
            theory = str(item.get("theory_price") or "").strip()
            fill = str(item.get("fill_price") or "").strip()
            slip = str(item.get("slip_ticks") or "").strip()
            if not slip:
                slip = _slip_ticks(item.get("action") or "", theory, fill, item.get("tick") or "")
            rows.append(
                {
                    "when": when.strftime("%m-%d %H:%M"),
                    "action": str(item.get("action") or ""),
                    "theory": theory,
                    "fill": fill,
                    "slip": slip,
                }
            )
    return rows


def _run_logs(root: Path, windows: list[SessionWindow]) -> list[Path]:
    """夜盘会落在前一个日历日的日志文件里，两天都要读。"""
    days: set[datetime] = set()
    for window in windows:
        days.add(window.start.replace(hour=0, minute=0, second=0, microsecond=0))
        days.add(window.end.replace(hour=0, minute=0, second=0, microsecond=0))
    paths: list[Path] = []
    for day in sorted(days):
        path = root / "logs" / f"run_{day.date().isoformat()}.log"
        if path.exists():
            paths.append(path)
    return paths


def _verdict(rest: str) -> tuple[str, str]:
    """从解说尾部认出开仓、观望、平仓或继续持有。"""
    for marker, kind in _VERDICT_MARKERS:
        index = rest.find(marker)
        if index < 0:
            continue
        text = rest[index:].replace("|", " ").strip()
        text = re.sub(r"\s+", " ", text)
        if len(text) > 120:
            text = text[:120] + "…"
        return kind, text
    compact = re.sub(r"\s+", " ", rest).strip()
    return "other", compact[-80:]


def _reason_bucket(text: str) -> str:
    """把观望原因收成几类，方便看今天主要卡在哪。"""
    if "乖离" in text:
        return "乖离过大"
    if "ADX" in text:
        return "ADX 不够"
    if "收盘前" in text:
        return "收盘前停开"
    if "排列" in text:
        return "信号均线还没排好"
    if "SAR" in text:
        return "SAR 还没转向"
    if "非交易" in text:
        return "非交易时段"
    if "滑点" in text:
        return "滑点过大"
    return "其他原因"


def _period_minutes(timeframe: str) -> int:
    from src.data.periods import canonical_period

    code = canonical_period(timeframe)
    if code == "D":
        return 24 * 60
    if code == "W":
        return 7 * 24 * 60
    try:
        return max(1, int(code))
    except ValueError:
        return 15


def _floor_bar(when: datetime, minutes: int) -> datetime:
    """把事件时间收进它所在的那根 K 线。日线、周线按天收。"""
    if minutes >= 24 * 60:
        return when.replace(hour=0, minute=0, second=0, microsecond=0)
    total = when.hour * 60 + when.minute
    floored = (total // minutes) * minutes
    return when.replace(hour=floored // 60, minute=floored % 60, second=0, microsecond=0)


def _is_night_clock(bar: str) -> bool:
    try:
        clock = datetime.strptime(bar, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    return clock.hour >= 21 or clock.hour < 3


def _parse_ts(value: object) -> datetime | None:
    if not value:
        return None
    try:
        return as_naive_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _slip_ticks(action: str, theory: str, fill: str, tick: str) -> str:
    """滑点格空着时，按买入更贵、卖出更便宜算不利跳数。"""
    try:
        theory_px = float(theory)
        fill_px = float(fill)
        tick_size = float(tick)
    except (TypeError, ValueError):
        return ""
    if tick_size <= 0:
        return ""
    key = action.strip().lower()
    if key in {"buy_open", "buy"}:
        ticks = (fill_px - theory_px) / tick_size
    elif key in {"sell_open", "sell"}:
        ticks = (theory_px - fill_px) / tick_size
    else:
        return ""
    return f"{ticks:.2f}".rstrip("0").rstrip(".")


def _action_text(action: str) -> str:
    names = {
        "buy_open": "开多",
        "sell_open": "开空",
        "close": "平仓",
        "buy": "买入",
        "sell": "卖出",
    }
    return names.get(action.strip().lower(), action or "成交")
