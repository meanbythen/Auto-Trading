"""
信号账户的统计。

功能：按时间段、按品种，算出胜率、盈亏比、盈利因子、最大回撤、资金使用率和每日盈亏。
原理：平仓仍按先开先平配对。盈利因子是赚到的钱除以亏掉的钱的绝对值，和历史回测用的是同一个名字。
盈亏比是平均盈利除以平均亏损，和凯利里用的是同一个口径，不是盈利因子。
资金使用率是这段时间里保证金占用的最高值，除以这段开始时的余额。
日历上的每日盈亏有两套口径（账户分析页可切换）：
- 逐日盯市（默认，对齐同花顺/期货公司结算单）：每天按当日结算价重估持仓，隔夜仓位的
  浮盈浮亏也记到当天；平仓日按实际平仓价结算，手续费记在成交当天。需要每日结算价
  （见 src/account/settlement.py），没有结算价就不硬凑。
- 平仓落账：只记当天（期货交易日）平仓成交的真实盈亏——实际开仓、平仓点位算毛盈亏，
  再扣这笔分摊的开仓+平仓手续费；未平仓的浮动盈亏不落账。华泰「当日盈亏」旧口径
  （快照动态权益−昨结）不再使用，日亏熔断的权威口径仍走 daily_pnl_authority。
日历按期货交易日分：夜盘 21:00 起算下一个交易日，归到次日那格。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from src.account.signal_book import (
    _is_close_offset,
    _is_open_offset,
    ctp_history_equity,
    equity_points,
    matched_closes,
    position_side_of_trade,
    trade_records,
)
from src.domain.contracts import DEFAULT_MULTIPLIER, MARGIN_RATE
from src.domain.pnl_stats import summarize_pnl
from src.utils.trading_day import futures_trading_day

# 界面上的时间段。天数含今天。全部表示不截断。
SPAN_DAYS = {
    "近1周": 7,
    "近1月": 30,
    "近3月": 90,
    "近6月": 180,
    "全部": None,
}


@dataclass
class SliceStat:
    """一段时间、或一个品种上的几个汇总数字。"""

    closed: int = 0
    win_rate: float | None = None
    profit_factor: float | None = None
    payoff_ratio: float | None = None
    max_drawdown: float = 0.0
    utilization: float | None = None
    net_pnl: float = 0.0


@dataclass
class SymbolStat:
    """一个品种在所选时间段里的成绩。"""

    symbol: str
    stat: SliceStat


@dataclass
class AccountSummary:
    """所选区间最上面那块整体情况：权益怎么变、赚亏多少、做到什么程度。"""

    range_start: date | None = None
    range_end: date | None = None
    start_equity: float = 0.0
    end_equity: float = 0.0
    deposit: float = 0.0
    withdraw: float = 0.0
    close_pnl: float = 0.0
    commission: float = 0.0
    margin: float = 0.0
    available: float = 0.0
    pnl: float = 0.0
    other: float = 0.0
    return_rate: float | None = None
    win_days: int = 0
    loss_days: int = 0


@dataclass
class SignalReport:
    """给界面画图和填数字用的一份统计结果。"""

    account: SliceStat
    symbols: list[SymbolStat] = field(default_factory=list)
    equity: list[tuple[datetime, float]] = field(default_factory=list)
    daily_pnl: dict[date, float] = field(default_factory=dict)
    # 逐日盯市（默认日历口径）：每天按结算价重估持仓，平仓日按实际平仓价结算；未平仓的浮盈浮亏也记到当天。
    daily_pnl_mtm: dict[date, float] = field(default_factory=dict)
    # 权益图的另外两条线：静态权益不含浮盈，市值权益是柜台动态权益。
    static_equity: list[tuple[datetime, float]] = field(default_factory=list)
    market_equity: list[tuple[datetime, float]] = field(default_factory=list)
    returns: list[tuple[datetime, float]] = field(default_factory=list)
    max_principal_returns: list[tuple[datetime, float]] = field(default_factory=list)
    usage: list[tuple[datetime, float]] = field(default_factory=list)
    daily_returns: dict[date, float] = field(default_factory=dict)
    daily_returns_mtm: dict[date, float] = field(default_factory=dict)
    turnover: dict[str, float] = field(default_factory=dict)
    summary: AccountSummary = field(default_factory=AccountSummary)


def span_bounds(name: str, today: date) -> tuple[date | None, date]:
    """
    把「近1周」这类选项换成起止日期。

    结束日是传入的今天。全部没有开始日。近1周含今天在内共 7 天。
    调用方一般传期货交易日，这样夜盘也算在今天里。
    """
    days = SPAN_DAYS.get(name)
    if days is None:
        return None, today
    return today - timedelta(days=int(days) - 1), today


def lot_margin(
    symbol: str,
    price: float,
    volume: int,
    multiplier: float,
    *,
    rate: float = MARGIN_RATE,
    margin_rates: dict[str, float] | None = None,
) -> float:
    """
    这一手占用多少保证金。

    只用保证金比例：开仓价 × 每手数量 × 比例% × 手数。
    没填比例时按默认 10% 估算（仅统计展示，不参与实盘开仓）。
    """
    product = "".join(ch for ch in str(symbol) if ch.isalpha()).lower()
    lots = max(0, int(volume))
    rate_pct = float((margin_rates or {}).get(product) or 0)
    if rate_pct > 0 and float(price) > 0 and float(multiplier) > 0:
        return float(price) * float(multiplier) * lots * (rate_pct / 100.0)
    return float(price) * float(multiplier) * lots * float(rate)


def analyze_book(
    book: dict[str, Any],
    *,
    start: date | None,
    end: date | None,
    margin_rate: float = MARGIN_RATE,
    margin_rates: dict[str, float] | None = None,
    settlements: dict[str, dict[str, float]] | None = None,
) -> SignalReport:
    """
    统计一本信号账户。

    start 为空表示从账期第一天算起。end 为空表示不设结束日。
    settlements 为各合约每日结算价（合约 → {交易日ISO: 结算价}）；给了才算逐日盯市
    `daily_pnl_mtm`，没给时该字段为空，日历自动只显示平仓落账口径。
    """
    closes = matched_closes(book)
    chosen = [row for row in closes if _in_span(_as_date(row.get("exit_time")), start, end)]
    daily = _realized_daily(closes)
    mtm = _mtm_daily(book, settlements)

    equity = _equity_in_span(book, start, end)
    base = _equity_before(book, start)
    max_margin, by_symbol_margin = _margin_peaks(
        book,
        start,
        end,
        margin_rate=margin_rate,
        margin_rates=margin_rates,
    )
    account = _slice_from_closes(chosen, [point for _moment, point in equity])
    account.utilization = _ratio(max_margin, base)

    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in chosen:
        grouped.setdefault(str(row.get("symbol") or "未填品种"), []).append(row)
    symbols: list[SymbolStat] = []
    for symbol, rows in grouped.items():
        curve = _pnl_curve(rows)
        stat = _slice_from_closes(rows, curve)
        stat.utilization = _ratio(by_symbol_margin.get(symbol, 0.0), base)
        symbols.append(SymbolStat(symbol=symbol, stat=stat))
    symbols.sort(key=lambda item: abs(item.stat.net_pnl), reverse=True)
    report = SignalReport(
        account=account,
        symbols=symbols,
        equity=equity,
        daily_pnl=daily,
        daily_pnl_mtm=mtm,
    )
    refresh_derived(
        report,
        book,
        start,
        end,
        margin_rate=margin_rate,
        margin_rates=margin_rates,
    )
    return report


def refresh_derived(
    report: SignalReport,
    book: dict[str, Any],
    start: date | None,
    end: date | None,
    *,
    margin_rate: float = MARGIN_RATE,
    margin_rates: dict[str, float] | None = None,
) -> None:
    """
    按 report.equity（可能已被柜台历史替换）重算收益走势、占用曲线和顶部整体情况。

    权益图、收益率、盈亏、品种成交额和日历都从这里取数，界面不再自己算一遍。
    """
    equity = report.equity
    report.static_equity, report.market_equity = _static_market_equity(
        book, equity, start, end
    )
    margin_curve = _margin_curve(book, margin_rate, margin_rates)
    report.usage = _usage_curve(equity, margin_curve, start, end)
    report.daily_returns = _daily_returns(book, report.daily_pnl)
    report.daily_returns_mtm = (
        _daily_returns(book, report.daily_pnl_mtm) if report.daily_pnl_mtm else {}
    )
    report.turnover = _turnover(book, start, end, margin_rates)
    report.returns, report.max_principal_returns = _return_curves(book, equity, start, end)
    report.summary = _summary(
        book,
        equity,
        report.daily_pnl,
        margin_curve,
        start,
        end,
        trade_records(book),
    )


def _realized_daily(closes: list[dict[str, Any]]) -> dict[date, float]:
    """
    盈亏日历落账：只记平仓那一笔的真实盈亏，未平仓的浮动盈亏不落账。

    按平仓成交的期货交易日归集（夜盘归次日）。金额用真实开平点位算出的
    毛盈亏再扣分摊到这笔的开仓+平仓手续费（net_pnl），已含手续费。
    """
    daily: dict[date, float] = {}
    for row in closes:
        day = _as_date(row.get("exit_time"))
        if day is None:
            continue
        value = row.get("net_pnl")
        if value is None:
            value = float(row.get("pnl") or 0) - float(row.get("commission") or 0)
        daily[day] = round(daily.get(day, 0.0) + float(value), 2)
    return daily


def _mtm_daily(
    book: dict[str, Any],
    settlements: dict[str, dict[str, float]] | None,
) -> dict[date, float]:
    """
    逐日盯市：每天按结算价重估持仓，和期货公司结算单/同花顺同一口径。

    每个交易日：平仓按实际平仓价对上一估值（昨结算或开仓价）结算，剩余持仓按当日结算价
    重估，差价记到当天；手续费记在成交当天。结算价缺失时沿用该合约上一个已知结算价
    （都没有就用开仓价，等同于这笔暂不盯市），不拿旧快照动态权益差硬凑。
    没有传结算价（或没有成交）返回空，日历就只给平仓落账口径。
    """
    table: dict[str, dict[str, float]] = {}
    for symbol, days in (settlements or {}).items():
        if not isinstance(days, dict):
            continue
        clean: dict[str, float] = {}
        for key, value in days.items():
            try:
                clean[str(key)[:10]] = float(value)
            except (TypeError, ValueError):
                continue
        if clean:
            table[str(symbol)] = clean
    if not table:
        return {}
    ordered = sorted(
        enumerate(book.get("trades") or []),
        key=lambda item: (str(item[1].get("time") or ""), item[0]),
    )
    by_day: dict[date, list[dict[str, Any]]] = {}
    for _index, row in ordered:
        if not isinstance(row, dict):
            continue
        day = _as_date(row.get("time"))
        if day is None:
            continue
        by_day.setdefault(day, []).append(row)
    if not by_day:
        return {}

    opens: list[dict[str, Any]] = []
    last_settle: dict[str, float] = {}
    out: dict[date, float] = {}
    for day in sorted(by_day):
        rows = by_day[day]
        pnl = 0.0
        fees = 0.0
        for row in rows:
            fees += max(0.0, float(row.get("commission") or 0))
            symbol = str(row.get("symbol") or "")
            side = position_side_of_trade(row.get("direction"), row.get("offset"))
            if _is_open_offset(row.get("offset")):
                opens.append(
                    {
                        "symbol": symbol,
                        "side": side,
                        "left": int(row.get("volume") or 0),
                        "mark": float(row.get("price") or 0),
                        "mult": float(row.get("multiplier") or DEFAULT_MULTIPLIER),
                    }
                )
            elif _is_close_offset(row.get("offset")):
                need = int(row.get("volume") or 0)
                price = float(row.get("price") or 0)
                for held in opens:
                    if need <= 0:
                        break
                    if held["symbol"] != symbol or held["side"] != side or held["left"] <= 0:
                        continue
                    take = min(int(held["left"]), need)
                    diff = price - float(held["mark"])
                    if side == "short":
                        diff = -diff
                    pnl += diff * take * float(held["mult"])
                    held["left"] = int(held["left"]) - take
                    need -= take
        key = day.isoformat()
        for held in opens:
            if int(held["left"]) <= 0:
                continue
            symbol = str(held["symbol"])
            settle = table.get(symbol, {}).get(key)
            if settle is None:
                settle = last_settle.get(symbol)
            if settle is None:
                settle = float(held["mark"])
            diff = float(settle) - float(held["mark"])
            if held["side"] == "short":
                diff = -diff
            pnl += diff * int(held["left"]) * float(held["mult"])
            held["mark"] = float(settle)
            last_settle[symbol] = float(settle)
        out[day] = round(pnl - fees, 2)
    return out


def format_win_rate(rate: float | None) -> str:
    """胜率写成百分数。还没有平仓就写横线。"""
    if rate is None:
        return "—"
    return f"{rate * 100:.2f}%"


def format_factor(factor: float | None) -> str:
    """盈利因子保留两位。只有赚钱、没有亏钱时不除零，直接写没有亏损。"""
    if factor is None:
        return "—"
    if math.isinf(factor):
        return "没有亏损"
    return f"{factor:.2f}"


def format_utilization(rate: float | None) -> str:
    """资金使用率写成百分数。这段开始时余额是 0，就算不出。"""
    if rate is None:
        return "—"
    return f"{rate * 100:.2f}%"


def _slice_from_closes(rows: list[dict[str, Any]], equity_points: list[float]) -> SliceStat:
    """用已经平掉的几段，算出胜率、盈亏比、盈利因子、净盈亏和回撤。"""
    stats = summarize_pnl(
        [float(row.get("pnl") or 0) for row in rows],
        zero_as_loss=False,
    )
    decided = stats.wins + stats.losses
    avg_win = stats.gross_profit / stats.wins if stats.wins else 0.0
    avg_loss = stats.gross_loss / stats.losses if stats.losses else 0.0
    if avg_loss > 1e-9:
        payoff = avg_win / avg_loss
    elif avg_win > 0:
        payoff = math.inf
    else:
        payoff = None
    return SliceStat(
        closed=len(rows),
        win_rate=(stats.wins / decided) if decided else None,
        profit_factor=stats.profit_factor,
        payoff_ratio=payoff,
        max_drawdown=_drawdown(equity_points),
        net_pnl=round(sum(float(row.get("pnl") or 0) for row in rows), 2),
    )


def _pnl_curve(rows: list[dict[str, Any]]) -> list[float]:
    """一个品种自己的累计盈亏。回撤只看这条线，不把别的品种混进来。"""
    total = 0.0
    curve = [0.0]
    for row in rows:
        total = round(total + float(row.get("pnl") or 0), 2)
        curve.append(total)
    return curve


def _drawdown(points: list[float]) -> float:
    """从曾经到过的最高点往下量，取最大的那一段。"""
    if not points:
        return 0.0
    peak = points[0]
    worst = 0.0
    for point in points:
        peak = max(peak, point)
        worst = max(worst, peak - point)
    return round(worst, 2)


def _ratio(used: float, base: float) -> float | None:
    """占用除以本金。本金不是正数时不算。"""
    if base <= 0:
        return None
    return used / base


def _equity_before(book: dict[str, Any], start: date | None) -> float:
    """这段开始之前的余额。选全部时，用初始资金那一笔。"""
    total = 0.0
    seen_initial = False
    for row in book.get("changes") or []:
        day = _as_date(row.get("time"))
        amount = float(row.get("amount") or 0)
        if start is None:
            if not seen_initial and str(row.get("kind") or "") == "initial":
                return round(amount, 2)
            seen_initial = True
            continue
        if day is not None and day < start:
            total = round(total + amount, 2)
    if start is None:
        return round(total, 2)
    return total


def _equity_in_span(
    book: dict[str, Any],
    start: date | None,
    end: date | None,
) -> list[tuple[datetime, float]]:
    """
    这段里每一笔资金变动之后的余额。图上的权益线用它。

    选「全部」时从 0 开始加。初始资金已经是第一笔变动，不能再拿它当起点，
    否则 20340 会先放上去，循环里再加一次，图上就变成 40680。
    选近1周这类时段时，起点才是这段开始之前已经形成的余额，时段内的变动只加一遍。
    """
    balance = 0.0 if start is None else _equity_before(book, start)
    points: list[tuple[datetime, float]] = []
    if start is not None:
        points.append((datetime.combine(start, datetime.min.time()), balance))
    for row in book.get("changes") or []:
        moment = _as_datetime(row.get("time"))
        day = futures_trading_day(moment) if moment else None
        if not _in_span(day, start, end):
            continue
        balance = round(balance + float(row.get("amount") or 0), 2)
        if moment is not None:
            points.append((moment, balance))
    return points


def _margin_peaks(
    book: dict[str, Any],
    start: date | None,
    end: date | None,
    *,
    margin_rate: float,
    margin_rates: dict[str, float] | None = None,
) -> tuple[float, dict[str, float]]:
    """
    按开平仓重放，记下这段时间里保证金最高占到多少。

    先开的先减。平仓减掉的是当时开仓算出来的保证金，不是按平仓价重算。
    与 _margin_curve 同一套：时间序 + 买/卖开平持仓方向。
    """
    held: list[dict[str, Any]] = []
    total = 0.0
    per_symbol: dict[str, float] = {}
    peak = 0.0
    peak_symbol: dict[str, float] = {}
    trades = list(book.get("trades") or [])
    ordered = sorted(
        trades,
        key=lambda row: (str(row.get("time") or ""), str(row.get("symbol") or "")),
    )
    for row in ordered:
        moment = _as_datetime(row.get("time"))
        day = futures_trading_day(moment) if moment else None
        symbol = str(row.get("symbol") or "")
        if _is_open_offset(row.get("offset")):
            margin = lot_margin(
                symbol,
                float(row.get("price") or 0),
                int(row.get("volume") or 0),
                float(row.get("multiplier") or DEFAULT_MULTIPLIER),
                rate=margin_rate,
                margin_rates=margin_rates,
            )
            held.append(
                {
                    **row,
                    "left": int(row.get("volume") or 0),
                    "margin_left": margin,
                    "_side": position_side_of_trade(row.get("direction"), row.get("offset")),
                }
            )
            total = round(total + margin, 2)
            per_symbol[symbol] = round(per_symbol.get(symbol, 0.0) + margin, 2)
        elif _is_close_offset(row.get("offset")):
            need = int(row.get("volume") or 0)
            close_side = position_side_of_trade(row.get("direction"), row.get("offset"))
            for item in held:
                if need <= 0:
                    break
                if item.get("symbol") != symbol or item.get("_side") != close_side:
                    continue
                left = int(item.get("left") or 0)
                if left <= 0:
                    continue
                take = min(left, need)
                part_margin = float(item.get("margin_left") or 0) * take / left if left else 0.0
                item["left"] = left - take
                item["margin_left"] = round(float(item.get("margin_left") or 0) - part_margin, 2)
                total = round(total - part_margin, 2)
                per_symbol[symbol] = round(per_symbol.get(symbol, 0.0) - part_margin, 2)
                need -= take
        if _in_span(day, start, end):
            peak = max(peak, total)
            for name, used in per_symbol.items():
                peak_symbol[name] = max(peak_symbol.get(name, 0.0), used)
    return round(peak, 2), {key: round(value, 2) for key, value in peak_symbol.items()}


def apply_ctp_override(
    report: SignalReport,
    book: dict[str, Any],
    start: date | None,
    end: date | None,
    *,
    margin_rates: dict[str, float] | None = None,
) -> bool:
    """CTP 账的权益和占用以柜台历史为准；没有历史就保留本地账本结果。

    如果 ctp_history 的时间范围比本地 equity_points 窄（比如程序后来才连上实盘），
    就把 equity_points 里 ctp_history 之前的那段补上，这样收益走势不会出现
    「前面一大块空白」的视觉缺口。
    """
    if str(book.get("funding") or "") != "ctp":
        return False
    series: list[tuple[datetime, float]] = []
    for stamp, value in ctp_history_equity(book):
        moment = _as_datetime(stamp)
        if moment is None:
            continue
        if not _in_span(futures_trading_day(moment), start, end):
            continue
        series.append((moment, float(value)))

    # 用本地账本 equity_points 填补 ctp_history 覆盖不到的早期缺口
    # 只有 local 有足够密集的数据（≥ 10 点）时才 prepend，否则跳过——
    # 避免只有一个 initial 散点 prepend 后在中间拉出一条穿越 16 天的斜线。
    local: list[tuple[datetime, float]] = []
    for stamp, value in equity_points(book):
        moment = _as_datetime(stamp)
        if moment is None:
            continue
        if not _in_span(futures_trading_day(moment), start, end):
            continue
        local.append((moment, float(value)))

    if series and len(local) >= 10:
        ctp_first = series[0][0]
        prefix = [p for p in local if p[0] < ctp_first]
        if prefix:
            series = prefix + series
    elif not series and local:
        series = local

    # 关键：sort by datetime。changes 数组的追加顺序不一定等于时间顺序
    # （用户后来补记的入金虽然时间早，但 append 在数组末尾），
    # 不 sort 会导致 prefix + series 拼接后出现 12-03 → 11-26 这样的逆序。
    if series:
        series.sort(key=lambda x: x[0])

    if not series:
        return False

    report.equity = series
    peak = series[0][1]
    drawdown = 0.0
    for _moment, point in series:
        peak = max(peak, point)
        drawdown = max(drawdown, peak - point)
    report.account.max_drawdown = drawdown
    snapshot = book.get("ctp_snapshot") or {}
    if not isinstance(snapshot, dict):
        snapshot = {}
    try:
        usage = float(snapshot.get("usage") or 0)
    except (TypeError, ValueError):
        usage = 0.0
    if usage > 0:
        report.account.utilization = usage
    refresh_derived(report, book, start, end, margin_rates=margin_rates)
    return True


def _static_market_equity(
    book: dict[str, Any],
    equity: list[tuple[datetime, float]],
    start: date | None,
    end: date | None,
) -> tuple[list[tuple[datetime, float]], list[tuple[datetime, float]]]:
    """
    权益图的两条线。

    华泰账：市值权益是柜台动态权益，静态权益是柜台权益扣掉持仓浮盈。
    同花顺账没有盘中浮盈，两条线相同。

    如果 ctp_history 只覆盖后半段时间（比如程序后来才连上实盘），
    就用 equity 里 ctp_history 之前的那段（来自本地账本 changes）当
    静态权益的前缀。market 权益还是只显示 ctp_history 有值的那段。
    """
    if str(book.get("funding") or "") != "ctp":
        return list(equity), list(equity)

    market: list[tuple[datetime, float]] = []
    for row in book.get("ctp_history") or []:
        if not isinstance(row, dict):
            continue
        moment = _as_datetime(row.get("time"))
        if moment is None or not _in_span(futures_trading_day(moment), start, end):
            continue
        try:
            balance = float(row.get("balance") or 0)
        except (TypeError, ValueError):
            continue
        if balance <= 0:
            continue
        market.append((moment, balance))

    if not market:
        return list(equity), list(equity)

    # static = market - position_profit（从 ctp_history 算）
    static_from_ctp: list[tuple[datetime, float]] = []
    for row in book.get("ctp_history") or []:
        if not isinstance(row, dict):
            continue
        moment = _as_datetime(row.get("time"))
        if moment is None or not _in_span(futures_trading_day(moment), start, end):
            continue
        try:
            balance = float(row.get("balance") or 0)
            floating = float(row.get("position_profit") or 0)
        except (TypeError, ValueError):
            continue
        if balance <= 0:
            continue
        static_from_ctp.append((moment, round(balance - floating, 2)))

    # equity 的前缀（ctp_history 之前那段）→ static 前缀
    ctp_first = market[0][0]
    prefix = [(m, v) for m, v in equity if m < ctp_first]
    static = prefix + static_from_ctp
    market = prefix + market
    # 关键：sort by datetime。equity 来自 equity_points，它依赖 changes 追加顺序
    # 不一定等于时间顺序（用户后来补记的入金 append 在末尾），拼接后必须排序。
    static.sort(key=lambda x: x[0])
    market.sort(key=lambda x: x[0])

    return static, market


def _margin_curve(
    book: dict[str, Any],
    margin_rate: float,
    margin_rates: dict[str, float] | None,
) -> list[tuple[datetime, float]]:
    """按开平仓重放，给出每一笔成交之后的保证金占用。

    61.6.5：与交易记录配对一致——按成交时间走；开平认开仓/平仓/平今/平昨；
    持仓方向用 position_side_of_trade（买开→多、卖平→多），不再要求 direction 字符串相同。
    """
    held: list[dict[str, Any]] = []
    total = 0.0
    points: list[tuple[datetime, float]] = []
    trades = list(book.get("trades") or [])
    ordered = sorted(
        trades,
        key=lambda row: (str(row.get("time") or ""), str(row.get("symbol") or "")),
    )
    for row in ordered:
        moment = _as_datetime(row.get("time"))
        if moment is None:
            continue
        symbol = str(row.get("symbol") or "")
        if _is_open_offset(row.get("offset")):
            margin = lot_margin(
                symbol,
                float(row.get("price") or 0),
                int(row.get("volume") or 0),
                float(row.get("multiplier") or DEFAULT_MULTIPLIER),
                rate=margin_rate,
                margin_rates=margin_rates,
            )
            held.append(
                {
                    **row,
                    "left": int(row.get("volume") or 0),
                    "margin_left": margin,
                    "_side": position_side_of_trade(row.get("direction"), row.get("offset")),
                }
            )
            total = round(total + margin, 2)
        elif _is_close_offset(row.get("offset")):
            need = int(row.get("volume") or 0)
            close_side = position_side_of_trade(row.get("direction"), row.get("offset"))
            for item in held:
                if need <= 0:
                    break
                if item.get("symbol") != symbol or item.get("_side") != close_side:
                    continue
                left = int(item.get("left") or 0)
                if left <= 0:
                    continue
                take = min(left, need)
                part_margin = float(item.get("margin_left") or 0) * take / left if left else 0.0
                item["left"] = left - take
                item["margin_left"] = round(float(item.get("margin_left") or 0) - part_margin, 2)
                total = round(total - part_margin, 2)
                need -= take
        points.append((moment, total))
    return points


def _value_at(points: list[tuple[datetime, float]], moment: datetime, default: float = 0.0) -> float:
    """取 moment 时点上最后一次出现的数值。"""
    value = None
    for stamp, point in points:
        if stamp <= moment:
            value = point
        else:
            break
    if value is None:
        return default
    return float(value)


def _usage_curve(
    equity: list[tuple[datetime, float]],
    margin_curve: list[tuple[datetime, float]],
    start: date | None,
    end: date | None,
) -> list[tuple[datetime, float]]:
    """保证金占权益的比例，给权益卡里的资金使用率线用。"""
    points: list[tuple[datetime, float]] = []
    for moment, margin in margin_curve:
        if not _in_span(futures_trading_day(moment), start, end):
            continue
        base = _value_at(equity, moment, 0.0)
        if base > 0:
            points.append((moment, margin / base * 100.0))
    return points


def _funding_curve(
    book: dict[str, Any], start: date | None, end: date | None
) -> list[tuple[datetime, float]]:
    """区间内累计净入金：入金减出金。收益率要把这部分剔掉。"""
    total = 0.0
    points: list[tuple[datetime, float]] = []
    for row in book.get("changes") or []:
        moment = _as_datetime(row.get("time"))
        if moment is None or not _in_span(futures_trading_day(moment), start, end):
            continue
        if str(row.get("kind") or "") in {"deposit", "withdraw"}:
            total = round(total + float(row.get("amount") or 0), 2)
            points.append((moment, total))
    return points


def _return_curves(
    book: dict[str, Any],
    equity: list[tuple[datetime, float]],
    start: date | None,
    end: date | None,
) -> tuple[list[tuple[datetime, float]], list[tuple[datetime, float]]]:
    """累计收益率和最大本金收益率。入金、出金不算收益。"""
    if not equity:
        return [], []
    base = next((float(value) for _moment, value in equity if float(value) > 0), 0.0)
    if base <= 0:
        return [], []
    funding = _funding_curve(book, start, end)
    pnl_points: list[tuple[datetime, float]] = []
    for moment, value in equity:
        deposit = _value_at(funding, moment, 0.0)
        pnl_points.append((moment, float(value) - base - deposit))
    max_principal = max([base] + [base + value for _moment, value in funding])
    returns = [(moment, pnl / base * 100.0) for moment, pnl in pnl_points]
    max_returns = [
        (moment, pnl / max_principal * 100.0) for moment, pnl in pnl_points
    ]
    return returns, max_returns


def _daily_equity(
    book: dict[str, Any],
    daily_pnl: dict[date, float] | None = None,
) -> tuple[dict[date, float], dict[date, float]]:
    """每个交易日开始和结束时的权益，给日历的日收益率当分母。

    ctp_history 只覆盖最近那段时间时，用 daily_pnl 反推其他交易日的
    start/end 权益，避免日收益率因为分母缺失而大片空白。
    """
    raw = (
        ctp_history_equity(book)
        if str(book.get("funding") or "") == "ctp"
        else equity_points(book)
    )
    parsed: list[tuple[datetime, float]] = []
    for stamp, value in raw:
        moment = _as_datetime(stamp)
        if moment is None:
            continue
        parsed.append((moment, float(value)))
    parsed.sort(key=lambda item: item[0])
    starts: dict[date, float] = {}
    ends: dict[date, float] = {}
    last = 0.0
    for moment, value in parsed:
        day = futures_trading_day(moment)
        starts.setdefault(day, last)
        ends[day] = value
        last = value

    # 用 daily_pnl 反推 ctp_history 没覆盖到的那些天
    if daily_pnl:
        initial = float(book.get("initial_capital") or 0)
        # 遍历所有有 daily_pnl 的交易日
        all_days = sorted(set(daily_pnl.keys()) | set(starts.keys()) | set(ends.keys()))
        running = initial
        for day in all_days:
            if day in starts:
                running = starts[day]
            elif running > 0:
                starts[day] = running
            if day not in ends and day in daily_pnl:
                ends[day] = running + daily_pnl[day]
            if day in ends:
                running = ends[day]

    return starts, ends


def _daily_returns(
    book: dict[str, Any], daily_pnl: dict[date, float]
) -> dict[date, float]:
    """每个交易日的盈亏除以当天开始时的权益。"""
    starts, ends = _daily_equity(book, daily_pnl)
    known = sorted(ends)
    out: dict[date, float] = {}
    for day, pnl in daily_pnl.items():
        base = starts.get(day)
        if base is None or base <= 0:
            earlier = [item for item in known if item < day]
            base = ends[earlier[-1]] if earlier else 0.0
        if base > 0:
            out[day] = pnl / base
    return out


def _turnover(
    book: dict[str, Any],
    start: date | None,
    end: date | None,
    margin_rates: dict[str, float] | None,
) -> dict[str, float]:
    """按成交额（价格 × 手数 × 乘数）汇总每个品种，给品种结构饼图用。"""
    del margin_rates
    out: dict[str, float] = {}
    for row in book.get("trades") or []:
        moment = _as_datetime(row.get("time"))
        day = futures_trading_day(moment) if moment else None
        if not _in_span(day, start, end):
            continue
        symbol = str(row.get("symbol") or "未填品种")
        amount = (
            float(row.get("price") or 0)
            * int(row.get("volume") or 0)
            * float(row.get("multiplier") or DEFAULT_MULTIPLIER)
        )
        if amount > 0:
            out[symbol] = round(out.get(symbol, 0.0) + amount, 2)
    return out


def _summary(
    book: dict[str, Any],
    equity: list[tuple[datetime, float]],
    daily_pnl: dict[date, float],
    margin_curve: list[tuple[datetime, float]],
    start: date | None,
    end: date | None,
    records: list[dict[str, Any]],
) -> AccountSummary:
    """
    顶部整体情况。

    交易盈亏从逐笔成交配对里取，不拿期初、期末权益相减；这样中间入金不会
    被算成赚的钱。剩下的权益变化（浮盈、没补记的出入金、结算差）单列「其他差额」。
    """
    summary = AccountSummary(range_start=start, range_end=end)
    if equity:
        # 账期在区间内才开户时，权益线前面会先放一个 0 起点；期初权益要取第一笔真钱。
        positives = [float(value) for _moment, value in equity if float(value) > 0]
        summary.start_equity = round(
            positives[0] if positives else float(equity[0][1]), 2
        )
        summary.end_equity = round(float(equity[-1][1]), 2)
        if summary.range_start is None:
            summary.range_start = futures_trading_day(equity[0][0])
    deposit = withdraw = 0.0
    for row in book.get("changes") or []:
        moment = _as_datetime(row.get("time"))
        day = futures_trading_day(moment) if moment else None
        if not _in_span(day, start, end):
            continue
        amount = float(row.get("amount") or 0)
        kind = str(row.get("kind") or "")
        if kind == "deposit":
            deposit += amount
        elif kind == "withdraw":
            withdraw += -amount
    close_pnl = commission = 0.0
    for item in records:
        moment = _as_datetime(item.get("time"))
        day = futures_trading_day(moment) if moment else None
        if not _in_span(day, start, end):
            continue
        pnl = item.get("pnl")
        if isinstance(pnl, (int, float)):
            close_pnl += float(pnl)
        commission += float(item.get("commission") or 0)
    summary.deposit = round(deposit, 2)
    summary.withdraw = round(withdraw, 2)
    summary.close_pnl = round(close_pnl, 2)
    summary.commission = round(commission, 2)
    for moment, margin in margin_curve:
        if _in_span(futures_trading_day(moment), start, end):
            summary.margin = round(margin, 2)
    summary.available = round(summary.end_equity - summary.margin, 2)
    summary.pnl = round(summary.close_pnl - summary.commission, 2)
    summary.other = round(
        summary.end_equity
        - summary.start_equity
        - summary.deposit
        + summary.withdraw
        - summary.pnl,
        2,
    )
    if summary.start_equity > 0:
        summary.return_rate = summary.pnl / summary.start_equity
    for day, value in daily_pnl.items():
        if not _in_span(day, start, end):
            continue
        if value > 0:
            summary.win_days += 1
        elif value < 0:
            summary.loss_days += 1
    return summary


def _in_span(day: date | None, start: date | None, end: date | None) -> bool:
    """这一天落在所选时间段里。没有日期的记录不参加这段统计。"""
    if day is None:
        return False
    if start is not None and day < start:
        return False
    if end is not None and day > end:
        return False
    return True


def _as_datetime(value: Any) -> datetime | None:
    """账本里的时间是「年-月-日 时:分:秒」。读不出来就当没有。"""
    raw = str(value or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return None


def _as_date(value: Any) -> date | None:
    """只取期货交易日。日历和按天汇总都用它，夜盘归到次日。"""
    moment = _as_datetime(value)
    if moment is None:
        return None
    return futures_trading_day(moment)
