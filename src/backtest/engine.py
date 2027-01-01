"""
历史回测引擎
功能：用历史分钟K线，按与实盘相同的策略逻辑模拟开平仓，输出成交与绩效。
原理：按时间一根根推进；每根已收盘 K 上调用 strategy.evaluate。
成交时刻由 backtest.fill_on_next_open 决定，默认 true：信号在当根收盘确认，
下一根可交易 K 线的开盘价成交（午休整点会跳过）。关掉才退回当根收盘。
止损仍可按当根高低判断是否打穿。这不是「用当根收盘假装已经成交」。
"""

from __future__ import annotations

import copy
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd
from loguru import logger

from src.account.slippage_log import resolve_backtest_slippage
from src.backtest.bar_cursor import BarCursor, _ts_to_dt
from src.backtest.bar_cursor import _trend_frame_for_signal  # noqa: F401  旧调用方仍从 engine 取这个名字
from src.backtest.evaluation import EvaluationThresholds, evaluate_backtest
from src.backtest.experiment import archive_report, new_experiment, research_dataset_reference, snapshot_bars
from src.backtest.exit_policy import (
    carry_stop_price as _carry_stop_price,
    exit_fill_price as _exit_fill_price,
    exit_reference_price as _exit_reference_price,
    is_stop_exit_reason as _is_stop_exit_reason,
    next_open_price as _next_open_price,  # noqa: F401  旧调用方和测试仍从 engine 取这个名字
    next_tradable_bar_index as _next_tradable_bar_index,  # noqa: F401
    position_stop as _position_stop,
    stop_breached as _stop_breached,  # noqa: F401  旧调用方和测试仍从 engine 取这个名字
)
from src.backtest.fill import FillModel
from src.backtest.liquidity import LiquidityModel
from src.backtest.limits import (
    BacktestLimits,
    apply_size_scale as _apply_size_scale,
    cap_open_volume as _cap_open_volume,
    skip_reason_key,
)
from src.backtest.metrics import TradeRecord, calc_performance, peak_margin, resolve_margin_rate
from src.backtest.models import BacktestResult, RejectedSignal
from src.backtest.stop_tags import StopTag, classify_exit
from src.domain.contracts import MARGIN_RATE
from src.strategy.cta_factors import factor_fields_for_trade
from src.strategy.market_state import adx_series
from src.data.kline import KlineProvider, clear_fetch_cache
from src.data.sessions import session_bar_times as session_bar_times
from src.data.periods import canonical_period, drop_forming_bar, period_label, unique_ohlc_columns
from src.risk.commission import fee_close, fee_open, is_close_today
from src.strategy import StrategyAction, StrategyDecision, create_strategy
from src.strategy.decision_guard import (
    apply_delivery_gate,
    apply_generic_stop,
    apply_partial_tail_gate,
)
from src.strategy.generic_stop import GenericStopOverlay, generic_stop_snapshot
from src.strategy.session_scope import session_kind
from src.strategy.types import ENTRY_MODE_TRIGGER, PositionState, entry_mode_from_cfg
from src.utils.trading_day import futures_trading_day
from src.utils.session_clock import FlattenClocks

if TYPE_CHECKING:
    from src.utils.holidays import HolidayCalendar

# 同一进程内同一 (来源, 合约, 周期, 起止) 的 K 线只读一次。缓存本体在 KlineProvider：
# 读库、拼分钟线都在那一层，引擎这里不再另存一份，免得两套缓存各占内存。
# stress 评估 / 参数扰动 / 多次回测同区间会反复用，读一次就能一直拷。
def clear_bars_cache() -> None:
    """测试或换数据源排查时清空内存K线，避免上一把的表留在进程里。"""
    clear_fetch_cache()


def _fetch_bars_cached(
    provider: Any,
    symbol: str,
    period: str,
    *,
    max_bars: int,
    start: str | None,
    end: str | None,
) -> pd.DataFrame:
    """取回测用的 K 线。重复区间由 KlineProvider 的解析缓存直接返回。"""
    return provider.fetch(
        symbol,
        period=period,
        max_bars=max_bars,
        keep_history=True,
        start=start,
        end=end,
    )


def _net_pnl_after_fees(
    contracts: dict[str, Any],
    symbol: str,
    *,
    gross: float,
    volume: int,
    held: int,
    open_meta: dict[str, Any],
    exit_time: str,
) -> tuple[float, float]:
    """
    价差盈亏扣掉本笔分摊的开仓费 + 平仓费。

    返回 (净盈亏, 本笔手续费合计)。部分平仓时按手数分摊开仓费。
    平仓费按每笔开仓（lot）分别判断平今/平昨：加仓不更新最早 entry_time 时，
    跨日加仓的部分不会整笔被误当成平昨。消耗顺序为最新 lot 优先（平今优先，费用更保守）。
    """
    open_fee_left = float(open_meta.get("open_fee") or 0)
    held_lots = max(1, int(held or volume or 1))
    cut = max(0, min(int(volume or 0), held_lots))
    open_share = round(open_fee_left * cut / held_lots, 2) if open_fee_left else 0.0

    # 老结果或手工构造的 open_meta 没有 lots：按单一开仓时间回退，行为与旧版一致。
    raw_lots = open_meta.get("lots")
    lots: list[dict[str, Any]] = []
    if isinstance(raw_lots, list):
        for item in raw_lots:
            if not isinstance(item, dict):
                continue
            try:
                lot_volume = int(item.get("volume") or 0)
            except (TypeError, ValueError):
                lot_volume = 0
            if lot_volume > 0:
                lots.append({"time": str(item.get("time") or ""), "volume": lot_volume})
    if not lots:
        lots = [
            {
                "time": str(open_meta.get("entry_time") or ""),
                "volume": max(0, int(open_meta.get("open_volume") or held_lots)),
            }
        ]

    left = cut
    close_fee = 0.0
    for lot in reversed(lots):
        if left <= 0:
            break
        take = min(left, int(lot["volume"]))
        if take <= 0:
            continue
        close_fee += fee_close(
            contracts,
            symbol,
            take,
            close_today=is_close_today(lot["time"], exit_time),
        )
        lot["volume"] = int(lot["volume"]) - take
        left -= take
    if left > 0:
        # lots 合计少于持仓（理论上不该发生）：剩余部分按最早开仓时间兜底，不静默免掉手续费。
        close_fee += fee_close(
            contracts,
            symbol,
            left,
            close_today=is_close_today(str(open_meta.get("entry_time") or ""), exit_time),
        )

    remaining = [lot for lot in lots if int(lot["volume"]) > 0]
    open_meta["lots"] = remaining
    if remaining:
        open_meta["entry_time"] = str(remaining[0].get("time") or open_meta.get("entry_time") or "")
    total_fee = round(open_share + close_fee, 2)
    open_meta["open_fee"] = round(max(0.0, open_fee_left - open_share), 2)
    if "open_volume" in open_meta:
        open_meta["open_volume"] = max(0, int(open_meta.get("open_volume") or 0) - cut)
    return round(float(gross) - total_fee, 2), total_fee


def _deepcopy_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    return copy.deepcopy(cfg)


def _adx_for_eval(bars: pd.DataFrame | None, period: int) -> list[float | None]:
    """按信号K线算一条 ADX，给评估分趋势/震荡用。算不出来返回空列表。"""
    if bars is None or len(bars) == 0:
        return []
    try:
        adx, _plus, _minus = adx_series(
            bars["high"],
            bars["low"],
            bars["close"],
            period=max(2, int(period)),
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("评估用 ADX 没算出来: {}", exc)
        return []
    values: list[float | None] = []
    for raw in adx.tolist():
        try:
            number = float(raw)
        except (TypeError, ValueError):
            values.append(None)
            continue
        values.append(None if pd.isna(number) else number)
    return values


def _adx_at(values: list[float | None], index: int) -> float | None:
    """取第 index 根K线的 ADX；没有就返回 None。"""
    if not values or index < 0 or index >= len(values):
        return None
    return values[index]


def _optional_price(value: Any) -> float | None:
    """把配置或记录里的价格收成正数。空的、写错的、不是正数的都当成没有。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number <= 0:
        return None
    return number


def _volume_compare(run: _BacktestRun, ref: float, is_buy: bool, lots: int, bar: Any) -> float | None:
    """按这根成交量估一个对照价。没有成交量时返回空，真正的跳数成交价不动。"""
    from src.backtest.volume_slippage import compare_price, read_bar_volume, settings

    impact, share = settings(run.cfg)
    return compare_price(
        ref,
        is_buy=is_buy,
        lots=lots,
        bar_volume=read_bar_volume(bar),
        impact=impact,
        max_share=share,
    )


def _exit_volume_bar(
    run: _BacktestRun,
    ctx: _BarContext,
    *,
    stop_on_this_bar: bool,
    bar: Any,
    next_open: float | None,
) -> Any:
    """平仓对照用哪根的成交量：打在当根止损上就用当根，否则用下一根开盘那根。"""
    if stop_on_this_bar or next_open is None:
        return bar
    idx = ctx.next_index if ctx.next_index is not None else ctx.i + 1
    if 0 <= int(idx) < len(run.bars_signal):
        return run.bars_signal.iloc[int(idx)]
    return bar


def _make_trade_record(
    *,
    symbol: str,
    side: str,
    entry_time: str,
    exit_time: str,
    entry_price: float,
    exit_price: float,
    volume: int,
    pnl: float,
    reason_entry: str,
    reason_exit: str,
    commission: float,
    open_meta: dict[str, Any],
    multiplier: float,
    adx_at_entry: float | None = None,
    volume_slip_exit: float | None = None,
    stop_tag: StopTag | None = None,
    stop_price: float | None = None,
) -> TradeRecord:
    """记一笔已平仓交易；多因子会附上四因子得分和分摊盈亏。

    volume_slip_entry / volume_slip_exit 只是「按成交量滑点会差多少」的对照，
    不参与上面已经算好的 entry_price、exit_price 和 pnl。
    stop_tag / stop_price 是结构化止损标签，只写记录，不影响成交价。
    """
    extra = factor_fields_for_trade(open_meta, pnl)
    try:
        risk_per_lot = float(open_meta.get("risk_per_lot") or 0.0)
    except (TypeError, ValueError):
        risk_per_lot = 0.0
    risk = risk_per_lot * float(volume) if risk_per_lot > 0 and volume > 0 else None
    return TradeRecord(
        symbol=symbol,
        side=side,
        entry_time=entry_time,
        exit_time=exit_time,
        entry_price=entry_price,
        exit_price=exit_price,
        volume=volume,
        pnl=pnl,
        reason_entry=reason_entry,
        reason_exit=reason_exit,
        commission=commission,
        multiplier=float(multiplier or 0.0) or None,
        adx_at_entry=adx_at_entry,
        risk=risk,
        volume_slip_entry=_optional_price(open_meta.get("volume_slip_entry")),
        volume_slip_exit=_optional_price(volume_slip_exit),
        stop_kind=stop_tag.kind if stop_tag is not None else "",
        stop_subtype=stop_tag.subtype if stop_tag is not None else "",
        exit_is_stop=bool(stop_tag.is_stop) if stop_tag is not None else False,
        stop_price=_optional_price(stop_price),
        initial_stop=_optional_price(open_meta.get("initial_stop")),
        **extra,
    )


# 交易所休市的工作日由交易日历统一给出（src.utils.trading_day），这里不再单独维护一份。
def describe_bar_gaps(
    df: pd.DataFrame | None,
    period: str,
    *,
    calendar: HolidayCalendar | None = None,
) -> str:
    """
    说明回测用的K线中间有没有断开。

    正常的休盘不提。交易时段里缺了至少半小时的行情才写出来，
    免得一根对不齐的K线也让结果看起来像数据坏了。
    有断开时仍会接着算，但结果里写明空档，避免把两段行情当成连续走势。
    """
    if df is None or len(df) < 2:
        return ""
    code = canonical_period(period)
    if code in ("D", "W") or (code.isdigit() and int(code) > 60):
        return _describe_wide_gaps(df, 21 if code == "W" else 10)
    if not code.isdigit():
        return ""
    step = int(code)
    stamps = _naive_stamps(df)
    if len(stamps) < 2:
        return ""
    include_night = any(stamp.hour >= 21 for stamp in stamps)
    present = set(stamps)
    first, last = stamps[0], stamps[-1]
    missing: list[datetime] = []
    day = first.date()
    while day <= last.date():
        for close_ts in session_bar_times(
            day, step, include_night=include_night, calendar=calendar
        ):
            if first < close_ts < last and close_ts not in present:
                missing.append(close_ts)
        day += timedelta(days=1)
    min_missing = max(2, 30 // step)
    groups = _group_missing(missing, stamps)
    groups = [group for group in groups if len(group) >= min_missing]
    return _format_gaps(groups)


def _naive_stamps(df: pd.DataFrame) -> list[datetime]:
    """索引收成不带时区、秒数为 0 的时间，方便和交易时段对齐。"""
    stamps: list[datetime] = []
    for raw in df.index:
        stamp = pd.Timestamp(raw).to_pydatetime()
        if stamp.tzinfo is not None:
            stamp = stamp.replace(tzinfo=None)
        stamps.append(stamp.replace(second=0, microsecond=0))
    return sorted(set(stamps))


def _group_missing(missing: list[datetime], present: list[datetime]) -> list[list[datetime]]:
    """中间如果还有一根真实K线，就分成两处断开。"""
    if not missing:
        return []
    present_sorted = sorted(present)
    pointer = 0
    groups = [[missing[0]]]
    for stamp in missing[1:]:
        while pointer < len(present_sorted) and present_sorted[pointer] <= groups[-1][-1]:
            pointer += 1
        if pointer < len(present_sorted) and present_sorted[pointer] < stamp:
            groups.append([stamp])
        else:
            groups[-1].append(stamp)
    return groups


def _format_gaps(groups: list[list[datetime]]) -> str:
    """把断开的起止时间写成结果区能直接看的一句话。"""
    if not groups:
        return ""
    shown = groups[:3]
    parts = [
        f"{group[0].strftime('%Y-%m-%d %H:%M')} 到 {group[-1].strftime('%Y-%m-%d %H:%M')}"
        for group in shown
    ]
    body = "；".join(parts)
    if len(groups) > 3:
        body += f" 等共 {len(groups)} 处"
    title = "中间断了" if len(groups) == 1 else f"中间断了 {len(groups)} 处"
    return (
        f"{title}：{body} 没有K线。"
        "回测仍把前后连着计算，空档里的涨跌没有算进去。"
    )


def _describe_wide_gaps(df: pd.DataFrame, max_days: int) -> str:
    """日线、周线不套分钟时段。两根之间隔得太久，才说明中间没有行情。"""
    stamps = _naive_stamps(df)
    groups: list[list[datetime]] = []
    for prev, nxt in zip(stamps, stamps[1:]):
        if (nxt.date() - prev.date()).days > max_days:
            groups.append([prev, nxt])
    return _format_gaps(groups)


def coverage_note(
    requested_start: str | None,
    requested_end: str | None,
    available_from: str,
    available_to: str,
    used_from: str,
    used_to: str,
    period: str = "",
) -> str:
    """
    用人话说明「你填的日期」和「实际用到的K线」为什么可能不一样。

    公开分钟线通常只有最近大约一个月。开始日期填得再早，也只能从行情里最早的那根算起。
    """
    avail_day = str(available_from)[:10]
    avail_end = str(available_to)[:10]
    used_day = str(used_from)[:10]
    used_end = str(used_to)[:10]
    req_s = str(requested_start or "").strip()[:10]
    req_e = str(requested_end or "").strip()[:10]
    if not avail_day:
        return ""
    if not req_s and not req_e:
        code = canonical_period(period) if period else ""
        if code in ("D", "W"):
            hint = f"这次用的是{period_label(code)}，历史通常比分钟线长。"
        else:
            hint = "网上分钟线一般只有最近一段。电脑里存过的更早K线会接上；两边都没有的日子仍然用不了。"
        return (
            f"这次没有用开始/结束日期，回测用的是行情里全部K线：{avail_day} 到 {avail_end}。"
            f"{hint}"
            "想只测其中几天，直接改开始日期和结束日期后再点回测。"
        )
    notes: list[str] = []
    if req_s and avail_day and req_s < avail_day:
        kind = period_label(period) if period else "分钟"
        notes.append(
            f"你填的开始日期是 {req_s}，{kind}最早只有 {avail_day}，"
            f"再早没有K线，所以实际从 {used_day} 开始。"
        )
    if req_e and avail_end and req_e > avail_end and used_end == avail_end:
        notes.append(f"结束日期 {req_e} 晚于最新一根K线 {avail_end}，实际停在 {used_end}。")
    if req_s and req_s >= avail_day and used_day >= req_s:
        notes.append(f"已按你填的日期截取，实际是 {used_day} 到 {used_end}。")
    if not notes and used_day:
        notes.append(f"已按你填的日期截取，实际是 {used_day} 到 {used_end}。")
    return "".join(notes)


def _as_mask(flag: Any):
    """比较日期时，有的是 Series，有的已经是 numpy 数组。"""
    if hasattr(flag, "to_numpy"):
        return flag.to_numpy()
    return flag


def _trading_day_index(index: pd.Index) -> pd.DatetimeIndex:
    """
    每根K线属于哪个期货交易日，统一表示成那一天的 00:00。

    夜盘 21:00 及以后算下一交易日；周六、周日顺延到周一。
    这样开始日能带上前一晚的夜盘，结束日晚上 21:00 之后的K线会归到下一日、不混进来。
    """
    stamps = pd.DatetimeIndex(index)
    days = stamps.normalize()
    days = days + pd.to_timedelta((stamps.hour >= 21).astype(int), unit="D")
    weekend = pd.Series(days.weekday).map({5: 2, 6: 1}).fillna(0).astype(int)
    return days + pd.to_timedelta(weekend.to_numpy(), unit="D")


def filter_bars_by_range(
    df: pd.DataFrame | None,
    start: str | datetime | None = None,
    end: str | datetime | None = None,
    keep_before: int = 0,
) -> pd.DataFrame | None:
    """
    按期货交易日截取K线（含起止当天）。

    开始日 T 从 T-1 晚上 21:00 的夜盘算起，结束日 T 一直算到 T 20:59；
    T 晚上 21:00 之后的K线属于下一个交易日，不计入。周末的夜盘顺延到周一。

    keep_before：开始日之前再留几根，只给均线预热，不当作这段要测的行情。
    换月后新主力必须用它自己更早的K线把 EMA120 算热，否则和同花顺打开这张合约对不上。
    """
    if df is None or len(df) == 0:
        return df
    out = df
    keep_before = max(0, int(keep_before or 0))
    days = _trading_day_index(out.index)
    if start not in (None, ""):
        start_day = pd.Timestamp(futures_trading_day(pd.Timestamp(start).to_pydatetime()))
        in_range = _as_mask(days >= start_day)
        if keep_before > 0 and bool(in_range.any()):
            first = int(in_range.nonzero()[0][0])
            out = out.iloc[max(0, first - keep_before) :]
        else:
            out = out.iloc[in_range]
        days = _trading_day_index(out.index)
    if end not in (None, "") and len(out) > 0:
        end_day = pd.Timestamp(futures_trading_day(pd.Timestamp(end).to_pydatetime()))
        out = out.iloc[_as_mask(days <= end_day)]
    return out


def _range_start_index(df: pd.DataFrame | None, start: str | datetime | None) -> int:
    """截完之后，真正开始交易的第一根下标。前面留下的是均线预热。"""
    if df is None or len(df) == 0 or start in (None, ""):
        return 0
    days = _trading_day_index(df.index)
    start_day = pd.Timestamp(futures_trading_day(pd.Timestamp(start).to_pydatetime()))
    hits = _as_mask(days >= start_day)
    if not bool(hits.any()):
        return 0
    return int(hits.nonzero()[0][0])


def _calendar_warning(
    calendar: HolidayCalendar | None,
    bars_signal: pd.DataFrame | None,
) -> str:
    """回测区间里有没有年份没配节假日表。缺了就提示结果可能偏差。"""
    if calendar is None or bars_signal is None or len(bars_signal) == 0:
        return ""
    try:
        first_year = int(pd.Timestamp(bars_signal.index[0]).year)
        last_year = int(pd.Timestamp(bars_signal.index[-1]).year)
    except (TypeError, ValueError):
        return ""
    missing = [year for year in range(first_year, last_year + 1) if not calendar.covers(date(year, 1, 1))]
    if not missing:
        return ""
    years = "、".join(str(year) for year in missing)
    return f"{years} 年节假日表缺失，结果可能偏差"


def _coverage_with_gaps(
    note: str,
    bars_signal: pd.DataFrame | None,
    signal_period: str,
    bars_trail: pd.DataFrame | None,
    trail_period: str,
    calendar: HolidayCalendar | None = None,
) -> str:
    """日期说明后面补上断开说明。信号和止损周期断在同一处时只写一遍。"""
    signal_gap = describe_bar_gaps(bars_signal, signal_period, calendar=calendar)
    trail_gap = ""
    if bars_trail is not None and canonical_period(trail_period) != canonical_period(signal_period):
        trail_gap = describe_bar_gaps(bars_trail, trail_period, calendar=calendar)
    pieces = [note.strip()] if note.strip() else []
    warning = _calendar_warning(calendar, bars_signal)
    if warning:
        pieces.append(warning)
    if signal_gap:
        pieces.append(signal_gap if not trail_gap or trail_gap == signal_gap else f"信号{period_label(signal_period)}{signal_gap}")
    if trail_gap and trail_gap != signal_gap:
        pieces.append(f"止损{period_label(trail_period)}{trail_gap}")
    return "".join(pieces)


@dataclass
class _BacktestSetup:
    """一次回测的只读准备结果：配置、策略、K线和循环起点。"""

    cfg: dict[str, Any]
    st: dict[str, Any]
    trade: dict[str, Any]
    risk: dict[str, Any]
    symbol: str
    capital0: float
    mult: float
    strategy: Any
    tf: str
    trail_tf: str
    trend_tf: str
    max_bars: int
    warmup: int
    fill: FillModel
    slippage_calibration: dict[str, Any]
    liquidity: LiquidityModel
    bars_signal: pd.DataFrame
    bars_trail: pd.DataFrame | None
    bars_trend: pd.DataFrame | None
    available_from: str
    available_to: str
    start_date: str | None
    end_date: str | None
    trade_from: int
    loop_start: int
    carry: dict[str, Any] | None
    margin_rate: float = MARGIN_RATE
    calendar: Any = None


@dataclass
class _BacktestRun:
    """逐根循环期间不断变化的状态。"""

    cfg: dict[str, Any]
    st: dict[str, Any]
    trade: dict[str, Any]
    risk: dict[str, Any]
    symbol: str
    mult: float
    strategy: Any
    tf: str
    fill: FillModel
    generic_stop: GenericStopOverlay
    contracts: dict[str, Any]
    bars_signal: pd.DataFrame
    adx_values: list[Any]
    limits: BacktestLimits
    liquidity: LiquidityModel
    cash: float
    carry: dict[str, Any] | None = None
    carry_pending: bool = False
    # 段末仍持仓时记在这里，下一段按映射开回去。策略自己平掉的不记。
    carry_out: dict[str, Any] | None = None
    # 上一根涨跌停没平掉，这一根接着试。
    pending_exit: StrategyDecision | None = None
    trades: list[TradeRecord] = field(default_factory=list)
    equity: list[float] = field(default_factory=list)
    equity_times: list[str] = field(default_factory=list)
    open_meta: dict[str, Any] = field(default_factory=dict)
    rejected: list[RejectedSignal] = field(default_factory=list)
    ambiguities: list[dict[str, Any]] = field(default_factory=list)
    # 打开「实盘镜像」时记下因过期或追价放弃的开仓，默认回测为空。
    gate_hits: list[dict[str, Any]] = field(default_factory=list)
    # 被策略过滤器拦住的开仓信号快照（供事后"过滤器贡献度"分析）。
    filter_blocks: list[dict[str, Any]] = field(default_factory=list)
    # 同一交易时段里，同一层、同方向、同一类原因只留第一条。
    seen_rejects: set[tuple[str, str, str, str, str]] = field(default_factory=set)

    def note_reject(
        self,
        stage: str,
        reason: str,
        side: str,
        *,
        at: datetime,
        price: float | None,
        stop: float | None,
        key: str = "",
    ) -> None:
        """记录「有信号但没开成」。同一时段同一原因只留一条。"""
        session = f"{futures_trading_day(at)}|{session_kind(at)}"
        template = (key or "").strip() or (reason or "未开仓").strip()
        dedupe = (session, stage, side, template)
        if dedupe in self.seen_rejects:
            return
        self.seen_rejects.add(dedupe)
        self.rejected.append(
            RejectedSignal(
                symbol=self.symbol,
                time=at.isoformat(timespec="seconds"),
                side=side,
                price=float(price) if price is not None and float(price) > 0 else None,
                stop=float(stop) if stop is not None and float(stop) > 0 else None,
                stage=stage,
                reason=(reason or "未开仓").strip(),
            )
        )


@dataclass
class _BarContext:
    """一根K线的决策结果，开/平仓函数只依赖这一份。"""

    i: int
    signal_df: pd.DataFrame
    now: datetime
    px: float
    trail_df: pd.DataFrame | None
    trend_df: pd.DataFrame | None
    next_open: float | None
    next_index: int | None
    stop_before: float
    decision: StrategyDecision
    meta: dict[str, Any]
    scale: str
    gs_bar: Any = None


def _prepare_backtest(
    cfg: dict[str, Any],
    *,
    symbol: str | None,
    bars_signal: pd.DataFrame | None,
    bars_trail: pd.DataFrame | None,
    initial_capital: float | None,
    volume: int | None,
    warmup: int,
    start_date: str | None,
    end_date: str | None,
    engine: str | None,
    timeframe: str | None = None,
    trail_timeframe: str | None = None,
    chain_capital: bool | None,
    inherit_position: dict[str, Any] | None,
) -> _BacktestSetup:
    """深拷贝配置、定品种/周期/手数口径，拉齐信号/止损/大周期K线并截取时间段。"""
    cfg = _deepcopy_cfg(cfg)
    # PER-SYMBOL 参数覆盖层：strategy.per_symbol.{symbol} 里的键深合并到 strategy 同名键下。
    # 这样同一个 config.yaml 里可以按品种写不同的策略参数（趋势品种开 slope+adx、
    # 噪音品种保持 baseline），不需要多个 yaml。
    from src.utils.config_loader import merge_symbol_override
    cfg = merge_symbol_override(cfg, symbol)

    st = cfg.setdefault("strategy", {})
    trade = cfg.setdefault("trade", {})
    risk = cfg.setdefault("risk", {})
    bt = cfg.setdefault("backtest", {})
    # 调用方传入时盖过配置；换月分段和单合约共用这一个开关，不再另设「手数按起始资金」。
    if chain_capital is not None:
        bt["chain_capital"] = bool(chain_capital)

    if engine:
        st["engine"] = str(engine)
    # 逐腿回测：同一份配置里不同腿可以用不同周期。只改本次深拷贝，不写回磁盘配置。
    if timeframe:
        st["timeframe"] = str(timeframe)
    if trail_timeframe:
        st["trail_timeframe"] = str(trail_timeframe)

    symbol = symbol or (st.get("symbols") or [trade.get("symbol", "bu2612")])[0]
    st["symbols"] = [symbol]
    trade["symbol"] = symbol

    # 显式传入 volume 是回测对照用的强制手数，不再改 sizing_mode；
    # 配置里的 fixed 只作为风险算仓的策略上限，不能拿来绕过风险。
    if volume is not None:
        trade["volume"] = int(volume)
        # 固定手数对照时不要再走凯利，否则 1 手测试会被凯利改掉。
        box = dict(risk.get("kelly") or {}) if isinstance(risk.get("kelly"), dict) else {}
        box["enabled"] = False
        risk["kelly"] = box
    capital0 = float(initial_capital if initial_capital is not None else risk.get("capital", 1_000_000))
    risk["capital"] = capital0
    # 从品种字母取乘数
    from src.risk.sizing import PositionSizer

    mult = PositionSizer(cfg).multiplier_for(symbol)

    provider = KlineProvider(cfg)
    # 先建策略，才能知道它固定用什么周期（长线策略自带 60 分钟 + 日线）。
    strategy = create_strategy(cfg)
    tf = str(getattr(strategy, "timeframe", None) or st.get("timeframe", "15"))
    trail_tf = str(getattr(strategy, "trail_timeframe", None) or st.get("trail_timeframe", tf))
    trend_tf = ""
    if getattr(strategy, "uses_trend_bars", False):
        trend_tf = str(getattr(strategy, "trend_timeframe", "") or "")
    # 回测需要足够长的历史；旧逻辑只留约100根 → 经常只有1笔成交、胜率失真
    bt_cfg = cfg.get("backtest") or {}
    max_bars = int(bt_cfg.get("max_bars", 1200))
    # 收益率分母的保证金比例：优先品种与合约表该品种的真实比例；
    # 表里没填再退回 backtest.margin_rate 全局估算；都没有才用 MARGIN_RATE 兜底。
    margin_rate = resolve_margin_rate(cfg, symbol, bt_cfg)
    warmup = int(bt_cfg.get("warmup", warmup))
    # 策略自带的最少 K 线（含行情过滤回看窗口）比默认预热更长时，把前面那些根直接跳过，
    # 不参加回测循环。不这么做也能跑，只是会重复回放一堆「K线不足」的空决策。
    need = getattr(strategy, "required_bars", None)
    if need is not None:
        try:
            warmup = max(warmup, int(need))
        except (TypeError, ValueError):
            pass
    # 仅显式开启且校准记录达标时覆盖本次副本；默认仍按原配置构造成交模型。
    slippage_calibration = resolve_backtest_slippage(cfg.get("_project_root") or ".", cfg)
    if slippage_calibration["calibrated"]:
        bt["slippage_ticks"] = float(slippage_calibration["value"])
    # 成交近似：下一根开盘、破止损按止损价、按跳滑点。
    fill = FillModel.from_cfg(cfg, symbol)
    # 涨跌停/部分成交/挂单超时：默认开启，让成交笔数和净盈亏更贴近实盘。
    liquidity = LiquidityModel.from_cfg(cfg)

    if bars_signal is None:
        bars_signal = _fetch_bars_cached(
            provider, symbol, tf, max_bars=max_bars, start=start_date, end=end_date
        )
    if bars_trail is None and trail_tf != tf:
        try:
            bars_trail = _fetch_bars_cached(
                provider, symbol, trail_tf, max_bars=max_bars, start=start_date, end=end_date
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("拉取止损周期失败，回测改用信号周期: {}", e)
            bars_trail = None
    bars_trend = None
    if trend_tf and trend_tf != canonical_period(tf):
        try:
            bars_trend = _fetch_bars_cached(
                provider, symbol, trend_tf, max_bars=max_bars, start=start_date, end=end_date
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("拉取大周期K线失败，这次回测看不清方向，不开新仓: {}", e)
            bars_trend = None
    # 最后一根可能还没走完（行情源会给正在走的那根）。回测只用收盘价，先去掉；
    # 各行情源口径统一，不用每家自己删一次。
    bars_signal = unique_ohlc_columns(drop_forming_bar(bars_signal, period=tf))
    bars_trail = unique_ohlc_columns(drop_forming_bar(bars_trail, period=trail_tf))
    if bars_trend is not None:
        bars_trend = unique_ohlc_columns(drop_forming_bar(bars_trend, period=trend_tf))
    # 先记下行情实际能给的头尾，再按用户日期截。截完后的区间可能比填写的短。
    available_from = str(bars_signal.index[0]) if bars_signal is not None and len(bars_signal) else ""
    available_to = str(bars_signal.index[-1]) if bars_signal is not None and len(bars_signal) else ""
    before = 0 if bars_signal is None else len(bars_signal)
    # 开始日之前留下 warmup 根，只给均线预热。换月后新主力才对得上同花顺图。
    bars_signal = filter_bars_by_range(bars_signal, start_date, end_date, keep_before=warmup)
    bars_trail = filter_bars_by_range(bars_trail, start_date, end_date, keep_before=warmup)
    # 大周期均线要往前看：开始日期只截信号 K 线，日线仍保留更早的收盘。
    if bars_trend is not None:
        bars_trend = filter_bars_by_range(bars_trend, None, end_date)
    after = 0 if bars_signal is None else len(bars_signal)
    if before and after < before:
        logger.info("按时间段截取K线: {} → {} 根 ({} ~ {})", before, after, start_date or "起", end_date or "止")

    trade_from = _range_start_index(bars_signal, start_date)
    loop_start = max(int(trade_from), int(warmup))
    if bars_signal is None or len(bars_signal) <= loop_start:
        raise RuntimeError(
            f"K线不足，无法回测 symbol={symbol} bars={0 if bars_signal is None else len(bars_signal)}。"
            "可把时间段改成「全部可用」，或检查网络后重试。"
        )
    carry = None
    if isinstance(inherit_position, dict):
        side = str(inherit_position.get("side") or "").strip().lower()
        if side in {"long", "short"}:
            try:
                lots = max(1, int(inherit_position.get("volume") or 1))
            except (TypeError, ValueError):
                lots = 1
            carry = {
                "side": side,
                "volume": lots,
                "mark_price": inherit_position.get("mark_price") or 0,
                "stop": inherit_position.get("stop") or 0,
                "opened_at": inherit_position.get("opened_at") or "",
                "map_mode": inherit_position.get("map_mode") or "notional",
                "old_atr": inherit_position.get("old_atr") or 0,
                "new_atr": inherit_position.get("new_atr") or 0,
            }
            logger.info(
                "换月移仓 {} 沿用上一段{} {}手，到新合约再按{}映射",
                symbol,
                "多" if side == "long" else "空",
                lots,
                carry["map_mode"],
            )

    logger.info(
        "回测数据就绪 symbol={} engine={} 信号K={}根 止损K={}根 大周期K={}根 warmup={} max_bars={}",
        symbol,
        st.get("engine"),
        len(bars_signal),
        0 if bars_trail is None else len(bars_trail),
        0 if bars_trend is None else len(bars_trend),
        warmup,
        max_bars,
    )
    from src.utils.holidays import calendar_from_config

    calendar = calendar_from_config(cfg, cfg.get("_project_root"))
    # 只在周末/长假前清仓时，要按节假日表认「节前最后一段收盘」；
    # 把回测这份外置日历交给策略，口径才和实盘一致。
    clocks = getattr(strategy, "flatten_times", None)
    if isinstance(clocks, FlattenClocks):
        clocks.calendar = calendar
    return _BacktestSetup(
        cfg=cfg,
        st=st,
        trade=trade,
        risk=risk,
        symbol=symbol,
        capital0=capital0,
        mult=mult,
        strategy=strategy,
        tf=tf,
        trail_tf=trail_tf,
        trend_tf=trend_tf,
        max_bars=max_bars,
        warmup=warmup,
        fill=fill,
        slippage_calibration=slippage_calibration,
        liquidity=liquidity,
        bars_signal=bars_signal,
        bars_trail=bars_trail,
        bars_trend=bars_trend,
        available_from=available_from,
        available_to=available_to,
        start_date=start_date,
        end_date=end_date,
        trade_from=trade_from,
        loop_start=loop_start,
        carry=carry,
        margin_rate=margin_rate,
        calendar=calendar,
    )


def _accepts_kwarg(target: Any, name: str) -> bool:
    """
    策略的 evaluate 是否接受这个关键字参数。

    结果记在策略实例上，回测逐根调用时不重复反射；
    不支持就直接不传，策略自然走原来的收盘口径。
    """
    cache_key = f"_bt_accepts_{name}"
    cached = getattr(target, cache_key, None)
    if cached is not None:
        return bool(cached)
    import inspect

    try:
        params = inspect.signature(target.evaluate).parameters
        ok = name in params or any(
            param.kind is inspect.Parameter.VAR_KEYWORD for param in params.values()
        )
    except (TypeError, ValueError):
        ok = False
    setattr(target, cache_key, ok)
    return bool(ok)


def _trigger_entry_price(trigger: float, bar: Any) -> float:
    """trigger 成交价：在当根 high/low 内就按触发价；跳空穿过时按开盘价。"""
    low = float(bar["low"])
    high = float(bar["high"])
    if low <= trigger <= high:
        return float(trigger)
    return float(bar["open"])


def _remember_roll_carry(run: _BacktestRun, pos: Any, mark_price: float) -> None:
    """段末或交割月把仓平掉之前，记下要映射到下一张合约的旧仓。"""
    from src.backtest.rollover_map import rollover_map_mode

    side = str(getattr(pos, "side", "") or "")
    if side not in {"long", "short"}:
        return
    try:
        volume = int(getattr(pos, "volume", 0) or 0)
    except (TypeError, ValueError):
        return
    if volume <= 0:
        return
    stop = float(getattr(pos, "initial_stop", 0) or getattr(pos, "trail_stop", 0) or 0)
    run.carry_out = {
        "side": side,
        "volume": volume,
        "mark_price": float(mark_price or 0),
        "stop": stop,
        "opened_at": str(getattr(pos, "opened_at", "") or ""),
        "map_mode": rollover_map_mode(run.cfg),
    }


def _rollover_carry_decision(
    run: _BacktestRun,
    symbol: str,
    bars: Any,
    px: float,
    next_open: float | None,
    box: dict[str, Any],
    now: datetime,
) -> StrategyDecision | None:
    """
    新段第一根：按映射开回旧方向。

    手数默认按名义市值四舍五入。止损优先用旧止损加价差；
    平移后已经站到价格错误一侧时，才退回 2 倍 ATR，避免一开就被打掉。
    四舍五入不足 1 手时这根不开，交给后面的普通空仓规则等待。
    """
    from src.backtest.rollover_map import map_lots, shift_stop

    side = str(box.get("side") or "long")
    if side not in {"long", "short"}:
        side = "long"
    try:
        old_volume = max(1, int(box.get("volume") or 1))
    except (TypeError, ValueError):
        old_volume = 1
    try:
        mark = float(box.get("mark_price") or 0)
    except (TypeError, ValueError):
        mark = 0.0
    ref = float(next_open) if next_open else float(px)
    mode = str(box.get("map_mode") or "notional")
    lots = map_lots(
        old_volume,
        mark,
        ref,
        mode=mode,
        old_atr=float(box.get("old_atr") or 0),
        new_atr=float(box.get("new_atr") or 0),
    )
    if lots <= 0:
        run.note_reject(
            "换月映射",
            "等名义市值四舍五入不足 1 手，新合约先空着，等策略自己的信号",
            "多" if side == "long" else "空",
            at=now,
            price=ref,
            stop=None,
            key="换月映射不足1手",
        )
        return None
    try:
        old_stop = float(box.get("stop") or 0)
    except (TypeError, ValueError):
        old_stop = 0.0
    moved = shift_stop(old_stop, mark, ref, side) if mark > 0 else None
    if moved is not None:
        stop = moved
        stop_note = f"止损按价差平移到 {stop:.2f}"
    else:
        stop = _carry_stop_price(bars, ref, side)
        stop_note = f"止损改按 2 倍 ATR {stop:.2f}"
    mode_name = {"lots": "等手数", "risk": "等风险"}.get(mode, "等名义市值")
    spread = (ref - mark) if mark > 0 else 0.0
    spread_note = (
        f"，价差 {spread:+.2f}（旧收盘 {mark:.2f} → 新合约 {ref:.2f}）" if mark > 0 else ""
    )
    reason = (
        f"换月移仓：沿用上一段{'多' if side == 'long' else '空'}，"
        f"按{mode_name}映射 {lots} 手{spread_note}，{stop_note}。"
        "旧合约的手续费和滑点记在上一笔，这一笔另计开仓成本"
    )
    meta: dict[str, Any] = {"rollover_carry": True, "volume": lots}
    opened = str(box.get("opened_at") or "").strip()
    if opened:
        meta["product_opened_at"] = opened
    return StrategyDecision(
        StrategyAction.BUY_OPEN if side == "long" else StrategyAction.SELL_OPEN,
        symbol,
        reason,
        stop_price=stop,
        entry_price=ref,
        meta=meta,
    )


def _decide_bar(run: _BacktestRun, i: int, view: Any) -> _BarContext:
    """这一根做什么：换月接仓 / 策略评估 / 通用止损 / 交割闸门 / 开仓过滤。"""
    strategy = run.strategy
    symbol = run.symbol
    # 只用第 i 根（含）已收盘的数据做决策；开仓按下一根开盘成交（可配置关闭）。
    # trigger 模式例外：把这根自己当 forming 传给策略，碰到触发价就在这根成交。
    signal_df, now, px = view.signal, view.now, view.px
    trail_df, trend_df, next_open = view.trail, view.trend, view.next_open
    next_index = getattr(view, "next_index", None)
    forming = (
        signal_df.iloc[-1:]
        if entry_mode_from_cfg(run.cfg) == ENTRY_MODE_TRIGGER
        and signal_df is not None
        and len(signal_df)
        else None
    )
    if (
        forming is None
        and getattr(strategy, "uses_forming_for_entry_filter", False)
        and signal_df is not None
        and len(signal_df)
    ):
        if run.fill.on_next_open and next_open is not None:
            idx = next_index if next_index is not None else i + 1
            if 0 <= idx < len(run.bars_signal):
                # 次根开盘只构造开盘瞬间：四价同为 next_open，不能让过滤器偷看
                # 该根后续最高、最低或收盘。这与实盘开仓即时 EMA 的比较口径一致。
                forming = pd.DataFrame(
                    {
                        "open": [next_open],
                        "high": [next_open],
                        "low": [next_open],
                        "close": [next_open],
                        "volume": [0.0],
                    },
                    index=[run.bars_signal.index[idx]],
                )
        else:
            # 当根收盘成交时，本根收盘就是开仓即时价，参照前一根已收K线。
            forming = signal_df.iloc[-1:]
    # evaluate 会更新尾随止损。止损判定和成交都用这根之前已知的止损，
    # 这根新算出来的止损只对下一根生效，避免用当根K线自己算出的线平自己。
    pos_before = strategy.positions.get(symbol)
    stop_before = 0.0
    if pos_before is not None and pos_before.side != "flat":
        try:
            stop_before = float(pos_before.trail_stop or pos_before.initial_stop or 0)
        except (TypeError, ValueError):
            stop_before = 0.0
    decision = None
    if run.carry_pending:
        # 换月是执行层映射：方向接着旧仓，不把这根交给信号重新决定。
        # 这一根如果是一字板没成交，意图留到下一根再试，避免敞口在换月点断掉。
        # 已经持仓说明映射成交过了，后面的 K 线交回策略自己的止损。
        held_now = strategy.positions.get(symbol)
        if held_now is not None and held_now.side != "flat":
            run.carry_pending = False
            run.carry = None
        else:
            box = dict(run.carry or {})
            decision = _rollover_carry_decision(
                run, symbol, signal_df, px, next_open, box, now
            )
            if decision is None:
                run.carry_pending = False
                run.carry = None
    if decision is None:
        extra: dict[str, Any] = {}
        if forming is not None and _accepts_kwarg(strategy, "forming"):
            extra["forming"] = forming
        if getattr(strategy, "uses_trend_bars", False):
            decision = strategy.evaluate(
                symbol, signal_df, now=now, trail_bars=trail_df, trend_bars=trend_df, **extra
            )
        else:
            decision = strategy.evaluate(
                symbol, signal_df, now=now, trail_bars=trail_df, **extra
            )
    # 先记方向，并按需把止损收到成本价。开仓过滤要等手数和风险通过之后，在真正下单前再拦。
    _st = run.cfg.get("strategy") if isinstance(run.cfg.get("strategy"), dict) else {}
    from src.strategy.entry_filters import apply_after_signal, bar_high_low

    _hi, _lo = bar_high_low(signal_df)
    decision = apply_after_signal(
        decision,
        signal_df,
        engine=str(_st.get("engine") or ""),
        filters=None,
        pos=strategy.positions.get(symbol),
        high=_hi,
        low=_lo,
        breakeven=bool(_st.get("breakeven_enabled")),
        breakeven_r=float(_st.get("breakeven_r") or 1.0),
    )
    # 先按现金+浮动权益更新峰值，再决定这一根能不能开，回撤才跟得上浮亏。
    _pos_eq = strategy.positions.get(symbol)
    _upnl = 0.0
    if _pos_eq and _pos_eq.side == "long" and _pos_eq.volume:
        _upnl = (px - float(_pos_eq.entry_price or 0)) * int(_pos_eq.volume) * run.mult
    elif _pos_eq and _pos_eq.side == "short" and _pos_eq.volume:
        _upnl = (float(_pos_eq.entry_price or 0) - px) * int(_pos_eq.volume) * run.mult
    run.limits.note_equity(run.cash + _upnl)
    # 通用止损：策略自身止损之外的公共止损，策略没让平仓时由它补一刀。
    # 策略声明 skip_generic_stop 时只用它自己的两层止损。
    held_pos = strategy.positions.get(symbol)
    stop_bars = trail_df if trail_df is not None and len(trail_df) > 0 else signal_df
    if getattr(strategy, "skip_generic_stop", False):
        gs_hit = None
    else:
        decision, gs_hit = apply_generic_stop(
            run.generic_stop,
            symbol,
            decision,
            held_pos,
            stop_bars,
            mode=getattr(strategy, "stop_mode", "touch"),
            # 标一下：这是通用止损打掉的，不是策略自己让平。
            # 成交价要按止损线算，不能退回下一根开盘。
            meta={"generic_stop": True},
        )
    # 记住触发的那根止损周期K线，成交按它判跳空，而不是按信号K线。
    gs_bar = gs_hit.bar if gs_hit is not None else None
    # 交割月不再交易这一手：日盘收盘后若夜盘已算交割月，当根收盘平掉，也不再开。
    held_for_roll = strategy.positions.get(symbol)
    flat_now = held_for_roll is None or held_for_roll.side == "flat"
    outcome = apply_delivery_gate(
        symbol,
        now,
        decision,
        flat=flat_now,
        flatten_meta={"delivery_flatten": True},
    )
    if outcome.rejected is not None:
        rejected = outcome.rejected
        run.note_reject(
            "交割换月",
            outcome.gate.reason,
            "多" if rejected.action == StrategyAction.BUY_OPEN else "空",
            at=now,
            price=px,
            stop=rejected.stop_price,
            key="交割月不开仓",
        )
    decision = outcome.decision
    # 30/60 分钟尾盘那根不足整周期的半根：保留给指标，不拿它开新仓；
    # 换月移仓是延续旧仓，放行。
    open_side = decision.action
    decision, partial_blocked = apply_partial_tail_gate(
        decision,
        signal_df,
        run.tf,
        symbol=symbol,
        allow=bool((decision.meta or {}).get("rollover_carry")),
    )
    if partial_blocked:
        run.note_reject(
            "尾盘半根",
            "尾盘不足整周期，不触发新开仓",
            "多" if open_side == StrategyAction.BUY_OPEN else "空",
            at=now,
            price=px,
            stop=decision.stop_price,
            key="尾盘半根不开仓",
        )
    run.limits.on_bar(now)
    meta = decision.meta or {}
    scale = str(meta.get("scale") or "")

    if decision.action == StrategyAction.HOLD and meta.get("blocked"):
        # 策略已经看到开仓信号，但被自己的一条过滤规则挡回去了
        # （箱体太宽、开盘跳空太大、急破不追、SAR 红绿点、乖离率等）。
        # 同时记进 note_reject（风控链用）和 filter_blocks（后验贡献度分析用）。
        stage = str(meta.get("block_stage") or "策略过滤")
        side = str(meta.get("side") or "")
        run.note_reject(
            stage,
            decision.reason,
            "多" if side == "long" else ("空" if side == "short" else ""),
            at=now,
            price=px,
            stop=decision.stop_price,
            key=str(meta.get("block_key") or stage),
        )
        run.filter_blocks.append(
            {
                "time": now.isoformat(timespec="seconds"),
                "bar_id": str(meta.get("bar_id") or ""),
                "stage": stage,
                "side": side,
                "entry_price": float(meta.get("entry_price") or px),
                "stop_price": float(meta.get("stop_price") or decision.stop_price or 0),
                "atr": meta.get("atr"),
                "sar_bull": meta.get("sar_bull"),
                "slope_deg": meta.get("slope_deg"),
                "adx_now": meta.get("adx_now"),
                "reason": decision.reason,
            }
        )
    return _BarContext(
        i=i,
        signal_df=signal_df,
        now=now,
        px=px,
        trail_df=trail_df,
        trend_df=trend_df,
        next_open=next_open,
        next_index=next_index,
        stop_before=stop_before,
        decision=decision,
        meta=meta,
        scale=scale,
        gs_bar=gs_bar,
    )


def _fill_bar_index(ctx: _BarContext) -> int | None:
    """下一根开盘成交时实际用的那根；午休整点会往后跳。"""
    if ctx.next_index is not None:
        return int(ctx.next_index)
    return ctx.i + 1


def _execution_bar(run: _BacktestRun, ctx: _BarContext) -> Any:
    """这次成交用的是哪根K线：开了「下一根开盘」就取下一根，否则取信号这根。"""
    if run.fill.on_next_open and ctx.next_open is not None:
        idx = _fill_bar_index(ctx)
        if idx is not None and 0 <= idx < len(run.bars_signal):
            return run.bars_signal.iloc[idx]
    if ctx.signal_df is not None and len(ctx.signal_df):
        return ctx.signal_df.iloc[-1]
    return None


def _exit_fill_time(
    run: _BacktestRun,
    ctx: _BarContext,
    *,
    stop_filled: bool,
    next_open: float | None,
) -> datetime:
    """成交时间跟实际采用的价格走：根内止损用当根，下一根开盘用下一根时间。"""
    idx = _fill_bar_index(ctx)
    if not stop_filled and next_open is not None and idx is not None and 0 <= idx < len(run.bars_signal):
        return _ts_to_dt(run.bars_signal.index[idx])
    return ctx.now


def _open_position(run: _BacktestRun, ctx: _BarContext) -> bool | None:
    """执行开仓/反手/加仓。True=已开仓，False=处理完没开，None=这根直接跳过。"""
    strategy = run.strategy
    symbol = run.symbol
    mult = run.mult
    decision = ctx.decision
    meta, scale = ctx.meta, ctx.scale
    now, px, signal_df, next_open, stop_before = (
        ctx.now,
        ctx.px,
        ctx.signal_df,
        ctx.next_open,
        ctx.stop_before,
    )
    pos = strategy.positions.get(symbol)
    want = "long" if decision.action == StrategyAction.BUY_OPEN else "short"
    trigger_price = float(decision.trigger_price or 0)
    # trigger 模式：策略在当根 high/low 碰到触发价时开仓，按触发根成交，不等下一根开盘。
    triggered = bool(meta.get("intraday_entry")) and trigger_price > 0
    # 涨跌停一字板：成交那根没有价格，开仓和反手都不做。
    # 下一根开盘成交时，挂单最多等 entry_timeout_bars 根；等到超时就当撤单。
    exec_idx = _fill_bar_index(ctx) if run.fill.on_next_open else ctx.i
    exec_bar = _execution_bar(run, ctx)
    if triggered:
        exec_idx = ctx.i
        exec_bar = signal_df.iloc[-1]
    elif run.fill.on_next_open and next_open is not None:
        wait_idx = run.liquidity.wait_fill_index(run.bars_signal, exec_idx)
        if wait_idx is None:
            run.note_reject(
                "超时撤单",
                f"挂单等满 {run.liquidity.entry_timeout_bars} 根仍是一字板，开仓撤单",
                "多" if want == "long" else "空",
                at=now,
                price=px,
                stop=stop_before or decision.stop_price,
                key="涨跌停超时撤单",
            )
            return None
        exec_idx = wait_idx
        exec_bar = run.bars_signal.iloc[exec_idx]
    elif run.liquidity.locked(exec_bar):
        run.note_reject(
            "涨跌停",
            "成交这根最高=最低（一字板近似，不是查涨跌停价），开仓不成交",
            "多" if want == "long" else "空",
            at=now,
            price=px,
            stop=stop_before or decision.stop_price,
            key="涨跌停不开仓",
        )
        return None
    # 同一根先平掉相反仓，再开新方向。没有 reverse 标记的策略行为不变。
    if pos and pos.side not in ("flat", want) and meta.get("reverse"):
        held = pos.side
        # 用这根之前已知的止损判定和成交；本根新算的止损下一根才生效。
        pos_stop = stop_before or _position_stop(pos, decision.stop_price)
        touch_stop = bool(getattr(strategy, "stop_on_touch", True))
        stop_filled = touch_stop and _stop_breached(held, pos_stop, signal_df)
        exit_px = _exit_fill_price(
            side=held,
            stop=pos_stop,
            bar=signal_df,
            next_open=next_open,
            close_px=px,
            fill=run.fill,
            touch_stop=touch_stop,
        )
        # 对照价用同一根参考价，不叠在已经加过跳数的成交价上，也不写回 exit_px。
        exit_ref = _exit_reference_price(
            side=held,
            stop=pos_stop,
            bar=signal_df,
            next_open=next_open,
            close_px=px,
            touch_stop=touch_stop,
        )
        exit_volume_bar = _exit_volume_bar(
            run,
            ctx,
            stop_on_this_bar=bool(stop_filled),
            bar=signal_df,
            next_open=None if stop_filled else next_open,
        )
        exit_dt = _exit_fill_time(run, ctx, stop_filled=stop_filled, next_open=next_open)
        exit_time = exit_dt.isoformat(timespec="seconds")
        entry_px = float(pos.entry_price or run.open_meta.get("entry_price") or exit_px)
        vol_now = int(pos.volume or 0)
        gross = (
            (exit_px - entry_px) * vol_now * mult
            if held == "long"
            else (entry_px - exit_px) * vol_now * mult
        )
        pnl, fee = _net_pnl_after_fees(
            run.contracts,
            symbol,
            gross=gross,
            volume=vol_now,
            held=vol_now,
            open_meta=run.open_meta,
            exit_time=exit_time,
        )
        run.cash += pnl
        run.trades.append(
            _make_trade_record(
                symbol=symbol,
                side=held,
                entry_time=str(run.open_meta.get("entry_time", "")),
                exit_time=exit_time,
                entry_price=entry_px,
                exit_price=exit_px,
                volume=vol_now,
                pnl=pnl,
                reason_entry=str(run.open_meta.get("reason", "")),
                reason_exit=decision.reason,
                commission=fee,
                open_meta=run.open_meta,
                multiplier=mult,
                adx_at_entry=run.open_meta.get("adx_at_entry"),
                volume_slip_exit=_volume_compare(
                    run, exit_ref, held == "short", vol_now, exit_volume_bar
                ),
                stop_tag=classify_exit(decision.reason, override="reverse"),
                stop_price=None,
            )
        )
        strategy.on_filled(symbol, StrategyAction.CLOSE, exit_px, vol_now)
        if hasattr(strategy, "on_trade_closed"):
            try:
                strategy.on_trade_closed(
                    symbol,
                    float(pnl),
                    volume=int(vol_now),
                    side=str(held or ""),
                    entry_price=float(entry_px or 0),
                    exit_price=float(exit_px or 0),
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("{} 平仓后进化没跑完: {}", symbol, exc)
        run.limits.on_close(pnl, vol_now, symbol, at=exit_dt)
        run.limits.note_equity(run.cash)
        run.open_meta = {}
        pos = strategy.positions.get(symbol)
    # 同向加仓：已有仓且 meta.scale=add 时允许继续开；其它情况有仓就跳过。
    is_add = bool(pos and pos.side == want and scale == "add")
    if pos and pos.side != "flat" and not is_add:
        held = "多" if pos.side == "long" else "空"
        run.note_reject(
            "已有持仓",
            f"手里还拿着{held}单，这根的同向开仓不再重复做",
            "多" if want == "long" else "空",
            at=now,
            price=px,
            stop=decision.stop_price,
            key="已有持仓",
        )
        return None
    # 成交口径统一：开了「下一根开盘」就按下一根开盘（跨休市也一样），
    # 只有最后一根没有下一根时才按当根收盘成交。
    # 不能再用策略内部价顶替，否则跳空时会报出当天根本没成交过的开仓价。
    if triggered:
        entry_ref = _trigger_entry_price(trigger_price, signal_df.iloc[-1])
        entry_ts = run.bars_signal.index[ctx.i]
    elif run.fill.on_next_open and next_open is not None:
        # 涨跌停锁住导致挂单顺延到后面几根时，按真正成交那根的开盘价成交。
        if exec_idx is not None and exec_idx != _fill_bar_index(ctx):
            entry_ref = float(run.bars_signal["open"].iloc[int(exec_idx)])
            entry_ts = run.bars_signal.index[int(exec_idx)]
        else:
            entry_ref = next_open
            fill_i = _fill_bar_index(ctx)
            entry_ts = run.bars_signal.index[fill_i if fill_i is not None else ctx.i + 1]
        # 下一根已经是收盘清仓时点：按开盘成交再按同一根收盘强平，
        # 实盘不会这样下单。换月移仓不算新开仓，照旧放行。
        flatten = getattr(strategy, "is_flatten_time", None)
        moving = bool(meta.get("rollover_carry") or (run.carry and want == run.carry.get("side")))
        if not moving and callable(flatten):
            try:
                at_close = bool(flatten(_ts_to_dt(entry_ts)))
            except Exception:  # noqa: BLE001
                at_close = False
            if at_close:
                run.note_reject(
                    "开仓限制",
                    "下一根已是收盘清仓时点，不再开新仓",
                    "多" if want == "long" else "空",
                    at=now,
                    price=entry_ref,
                    stop=decision.stop_price,
                    key="收盘时点",
                )
                return None
    else:
        entry_ref = px
        entry_ts = run.bars_signal.index[ctx.i]
    moving = bool(meta.get("rollover_carry") or (run.carry and want == run.carry.get("side")))
    if not moving:
        from src.scheduler.session_open_gates import (
            format_open_gate_reject,
            inspect_session_open_gates,
        )

        # 按「真正成交时刻」判开盘闸门：收盘确认 + 下一根开盘成交时，
        # 不能用信号那根的昨天收盘去判今天开盘后有没有等够 K 线。
        gate_now = _ts_to_dt(entry_ts)
        fill_i = exec_idx if exec_idx is not None else _fill_bar_index(ctx)
        if fill_i is None:
            fill_i = ctx.i
        try:
            # 成交那根若按开盘成交、当时尚未收盘：只把更早的已收盘 K 算进去。
            hist_end = int(fill_i) if run.fill.on_next_open else int(fill_i) + 1
            hist = run.bars_signal.iloc[: max(0, hist_end)]
        except Exception:  # noqa: BLE001
            hist = run.bars_signal.iloc[: int(ctx.i) + 1]
        open_hit = inspect_session_open_gates(
            cfg=run.cfg,
            symbol=str(symbol),
            period=str(
                getattr(run.strategy, "timeframe", "")
                or (run.cfg.get("strategy") or {}).get("timeframe")
                or "15"
            ),
            now=gate_now,
            closed_bars=hist,
            open_price_hint=float(entry_ref or 0) or None,
        )
        if open_hit is not None:
            tip = format_open_gate_reject(open_hit)
            run.note_reject(
                "开盘闸门",
                tip,
                "多" if want == "long" else "空",
                at=gate_now,
                price=float(entry_ref or 0),
                stop=decision.stop_price,
                key=str(open_hit.get("kind") or "session_open"),
            )
            return None
    if run.fill.mirror_live_gates and not moving:
        from src.backtest.live_gates import inspect_live_open_gate, live_gate_settings

        limit_atr, limit_points, stale_min = live_gate_settings(run.cfg)
        try:
            atr = float(meta.get("atr") or 0)
        except (TypeError, ValueError):
            atr = 0.0
        # 对照价不能只用下一根开盘：今早信号收 9495、下一根也开 9495，追价=0，
        # 但挂机在收线后几十秒已看到 9480/9450 并放弃。没有分笔时，用成交那根的
        # 开盘与收盘里更不利的一边近似「等开盘这段时间的现价」。
        live_proxy = float(entry_ref or 0)
        if run.fill.on_next_open:
            try:
                fill_i = exec_idx
                if fill_i is not None and 0 <= int(fill_i) < len(run.bars_signal):
                    next_close = float(run.bars_signal["close"].iloc[int(fill_i)])
                    if next_close > 0 and live_proxy > 0:
                        if want == "long":
                            live_proxy = max(live_proxy, next_close)
                        else:
                            live_proxy = min(live_proxy, next_close)
            except Exception:  # noqa: BLE001
                pass
        hit = inspect_live_open_gate(
            enabled=True,
            is_long=want == "long",
            signal_price=float(decision.entry_price or px or 0),
            fill_price=float(live_proxy or 0),
            signal_time=now,
            fill_time=_ts_to_dt(entry_ts),
            atr=atr,
            period=str(getattr(run.strategy, "timeframe", "") or run.cfg.get("strategy", {}).get("timeframe") or "15"),
            max_stale_minutes=stale_min,
            limit_atr=limit_atr,
            limit_points=limit_points,
        )
        if hit is not None:
            hit = {
                **hit,
                "bar_id": str(meta.get("bar_id") or now.isoformat(timespec="seconds")),
                "time": now.isoformat(timespec="seconds"),
                "side": "多" if want == "long" else "空",
            }
            run.gate_hits.append(hit)
            run.note_reject(
                "实盘镜像",
                f"{hit.get('label')} 信号价 {hit.get('signal_price')} 对照价 {hit.get('live_price')} "
                f"偏移 {hit.get('chase')} > {hit.get('limit')}",
                "多" if want == "long" else "空",
                at=now,
                price=float(entry_ref or 0),
                stop=decision.stop_price,
                key=str(hit.get("kind") or "mirror_gate"),
            )
            return None
    # 开多=买入，开空=卖出，都要让滑点。
    entry = (
        run.fill.buy(float(entry_ref))
        if decision.action == StrategyAction.BUY_OPEN
        else run.fill.sell(float(entry_ref))
    )
    # 滑点之后的成交价才是真正要报的价。默认不查涨跌停价；
    # 只有打开开关、并且这根 K 线自己带了价，打穿才不成交。方向仍是原来的多或空。
    if run.liquidity.open_pierces_limit(exec_bar, want, entry):
        run.note_reject(
            "涨跌停",
            "开仓价打穿这根K线自带的涨跌停价，不成交",
            "多" if want == "long" else "空",
            at=_ts_to_dt(entry_ts),
            price=float(entry),
            stop=decision.stop_price,
            key="涨跌停价不开仓",
        )
        return None
    stop = decision.stop_price
    # 先按权益/风险算出允许手数；策略指定的单元手数只能往下压，不能绕过。
    allowed_vol, allowed_reason = run.limits.size_open(symbol, entry, stop, bars=signal_df)
    open_vol, cap_note = _cap_open_volume(
        allowed_vol, meta.get("volume"), limits_apply=bool(run.limits.apply)
    )
    open_vol, scale_note = _apply_size_scale(open_vol, meta.get("size_scale"))
    from src.risk.dynamic import apply_dynamic_open

    open_vol, dyn_note = apply_dynamic_open(
        run.limits.cfg,
        open_vol,
        signal_df,
        equity=run.limits.equity,
        peak=run.limits.peak_equity,
    )
    notes = [item for item in (cap_note, scale_note, dyn_note) if item]
    if notes:
        joined = "；".join(notes)
        size_reason = f"{joined}（{allowed_reason}）" if allowed_reason else joined
    else:
        size_reason = allowed_reason
    if meta.get("rollover_carry"):
        # 换月移仓：你本来就拿着仓，不是新开冒险。止损跟着新主力均线，
        # 距离可能宽过每笔风险%，仍按上一段手数移过去。
        # carry 只在段首这一根生效，用后清空，之后的开仓照常走手数限制。
        try:
            want_vol = max(1, int(meta.get("volume") or 1))
        except (TypeError, ValueError):
            want_vol = 1
        open_vol = want_vol
        cap_note = f"换月接仓{open_vol}手"
        size_reason = (
            f"换月移仓：止损宽于每笔风险%，仍按{open_vol}手把仓移到新主力"
            + (f"（{allowed_reason}）" if allowed_reason else "")
        )
    # 流动性/部分成交：单根新开仓手数不能超过这根成交量的约定比例，余量当根撤单。
    # 换月是把已有敞口搬过去，不是新的冒险。不因这根本身成交量小就把映射手数砍成 0。
    if open_vol > 0 and run.liquidity.max_volume_pct > 0 and not meta.get("rollover_carry"):
        capped = run.liquidity.cap_open_volume(open_vol, exec_bar)
        if capped <= 0:
            reason = "这根成交量太小，开仓部分成交 0 手，余量撤单"
            run.limits.note_skip(reason)
            run.note_reject(
                "流动性",
                reason,
                "多" if want == "long" else "空",
                at=now,
                price=entry,
                stop=stop,
                key=reason,
            )
            return None
        if capped < open_vol:
            note = f"部分成交 {capped}/{open_vol} 手，余量当根撤单"
            size_reason = f"{note}（{size_reason}）" if size_reason else note
            open_vol = capped
    # 手数定下来之后才估对照价。参考价是加跳数之前的那一个，不替换 entry。
    volume_entry = _volume_compare(
        run,
        float(entry_ref),
        decision.action == StrategyAction.BUY_OPEN,
        open_vol,
        exec_bar,
    )
    if open_vol <= 0:
        run.limits.note_skip(size_reason)
        run.note_reject(
            "风控手数",
            size_reason,
            "多" if want == "long" else "空",
            at=now,
            price=entry,
            stop=stop,
            key=skip_reason_key(size_reason),
        )
        return None
    if meta.get("rollover_carry"):
        # 每日开仓次数、日亏损熔断拦的是新信号。换月保持原来的敞口，不在这里被清成空仓。
        allowed, block_reason = True, ""
    else:
        allowed, block_reason = run.limits.allow_open(
            now,
            open_vol,
            side="buy_open" if decision.action == StrategyAction.BUY_OPEN else "sell_open",
            symbol=symbol,
        )
    if not allowed:
        run.limits.note_skip(block_reason)
        run.note_reject(
            "开仓限制",
            block_reason,
            "多" if want == "long" else "空",
            at=now,
            price=entry,
            stop=stop,
            key=skip_reason_key(block_reason),
        )
        return None
    # 手数和开仓限制都过了，才用信号过滤器决定这根还开不开。换月接仓不是新信号。
    if not meta.get("rollover_carry"):
        from src.strategy.entry_filters import apply_entry_filters

        _st = run.cfg.get("strategy") if isinstance(run.cfg.get("strategy"), dict) else {}
        filtered = apply_entry_filters(
            decision,
            signal_df,
            _st.get("entry_filters"),
            engine=str(_st.get("engine") or ""),
            cfg=run.cfg,
            when=now,
            timeframe=str(_st.get("timeframe") or ""),
        )
        if filtered.action not in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN):
            # 过滤器自己会说清是哪条闸门拦的；没有就说统称，回报表仍能归到「信号过滤」。
            stage = str((filtered.meta or {}).get("filter_stage") or "信号过滤")
            run.note_reject(
                stage,
                filtered.reason,
                "多" if want == "long" else "空",
                at=now,
                price=entry,
                stop=stop,
                key=stage,
            )
            return None
        decision = filtered
    strategy.on_filled(
        symbol,
        decision.action,
        entry,
        open_vol,
        initial_stop=stop,
    )
    if meta.get("rollover_carry"):
        run.carry_pending = False
        run.carry = None
    entry_time = _ts_to_dt(entry_ts)
    run.limits.on_open(entry_time, decision.action.value, open_vol, symbol)
    pos_after = strategy.positions.get(symbol)
    # 有些策略（日内实体）开仓时用真实时钟记 opened_at；
    # 回测里必须改成实际成交根的模拟时间，否则通用止损会把这些历史K线
    # 全当成「开仓之前」，整段回测都不会生效。
    if pos_after is not None and pos_after.side != "flat" and not is_add:
        pos_after.opened_at = entry_time.isoformat(timespec="seconds")
    open_fee = fee_open(run.contracts, symbol, open_vol)
    if is_add and run.open_meta:
        # 加仓后按真实成交价重算均价；不再用策略内部的信号价。
        prev_vol = int(run.open_meta.get("open_volume") or 0)
        prev_avg = float(run.open_meta.get("entry_price") or entry)
        total_vol = prev_vol + open_vol
        run.open_meta["entry_price"] = (
            (prev_avg * prev_vol + entry * open_vol) / total_vol if total_vol else entry
        )
        run.open_meta["reason"] = decision.reason
        run.open_meta["open_fee"] = float(run.open_meta.get("open_fee") or 0) + open_fee
        run.open_meta["open_volume"] = total_vol
        entry_text = entry_time.isoformat(timespec="seconds")
        lots = run.open_meta.get("lots")
        if not isinstance(lots, list):
            lots = [
                {
                    "time": str(run.open_meta.get("entry_time") or entry_text),
                    "volume": prev_vol,
                }
            ]
        # entry_time 保持最早一笔，供成交明细展示；平今/平昨按各 lot 自己的时间判断。
        lots.append({"time": entry_text, "volume": open_vol})
        run.open_meta["lots"] = lots
        from src.backtest.volume_slippage import blend_entry

        # 加仓的对照均价按手数加权。其中一笔没有成交量，整笔对照留空，均价本身不变。
        run.open_meta["volume_slip_entry"] = blend_entry(
            _optional_price(run.open_meta.get("volume_slip_entry")),
            prev_vol,
            volume_entry,
            open_vol,
        )
    else:
        run.open_meta = {
            "side": "long" if decision.action == StrategyAction.BUY_OPEN else "short",
            "entry_time": _ts_to_dt(entry_ts).isoformat(timespec="seconds"),
            "entry_price": float(entry),
            "volume_slip_entry": volume_entry,
            "reason": decision.reason,
            "open_fee": open_fee,
            "open_volume": open_vol,
            "risk_per_lot": abs(float(entry) - float(stop)) * float(mult) if float(stop or 0) > 0 else 0.0,
            "initial_stop": float(stop) if float(stop or 0) > 0 else None,
            "lots": [
                {
                    "time": _ts_to_dt(entry_ts).isoformat(timespec="seconds"),
                    "volume": open_vol,
                }
            ],
            "score": meta.get("score"),
            "score_ma": meta.get("score_ma"),
            "score_turtle": meta.get("score_turtle"),
            "score_boll": meta.get("score_boll"),
            "score_sar": meta.get("score_sar"),
            "atr": meta.get("atr"),
            "adx_at_entry": _adx_at(run.adx_values, ctx.i),
        }
        # 品种从哪天拿着的，记在这笔上供对照。持仓对象的开仓时间仍是本合约成交时间，
        # 通用止损才能对准这张合约的 K 线，不会把换月前的时间套到新合约的预热段上。
        if meta.get("product_opened_at"):
            run.open_meta["product_opened_at"] = str(meta.get("product_opened_at") or "")
    bar_id = str(meta.get("bar_id", ""))
    if bar_id:
        strategy.set_last_entry_bar(symbol, bar_id)
    return True


def _close_position(run: _BacktestRun, ctx: _BarContext) -> bool:
    """
    执行策略/通用止损平仓。False=没有仓可平，这根直接跳过。

    口径：touch 模式下止损在触发根就成交（当根 high/low 打穿 → 按止损价或更差的开盘价 + 滑点），
    不推到下一根；只有 close 确认模式、主动离场和收盘清仓才用下一根开盘/当根收盘。
    实盘盘中用还在走的那根判触及，触发根与这里一致。
    """
    strategy = run.strategy
    symbol = run.symbol
    mult = run.mult
    decision = ctx.decision
    meta, now, px, signal_df, next_open, stop_before = (
        ctx.meta,
        ctx.now,
        ctx.px,
        ctx.signal_df,
        ctx.next_open,
        ctx.stop_before,
    )
    pos = strategy.positions.get(symbol)
    if not pos or pos.side == "flat":
        return False
    side = pos.side
    pos_stop = stop_before or _position_stop(pos, decision.stop_price)
    # 通用止损有明确的止损线，按这条线成交；策略自己平仓才用持仓的尾随止损。
    if meta.get("generic_stop") and decision.stop_price:
        pos_stop = float(decision.stop_price)
    # 收盘清仓是到点主动走，按当根收盘成交；拖到下一根开盘（可能是夜盘）
    # 就不是收盘清仓了。之前这里按下一根开盘算，等于让策略多持有一整段。
    # 只看策略给的原因，避免清仓窗口内的止损单也被按收盘价成交。
    flatten_close = "收盘清仓" in str(decision.reason)
    # 触发它的那根止损周期K线（比如 15 分钟）决定跳空多少，不能用信号K线代判。
    fill_bar = signal_df if ctx.gs_bar is None else ctx.gs_bar.to_frame().T
    # 交割月换月必须当根收盘走，不能拖到夜盘开盘（那根已经算交割月）；
    # 收盘清仓同样当根收盘走。
    exit_next_open = None if (meta.get("delivery_flatten") or flatten_close) else next_open
    # 一字板近似：成交那根最高=最低才顺延。收盘清仓用当根，其它用下一根开盘那根。
    # 必须传「单根」或窗口的最后一根；整段窗口若误看第一根，会把很早的一字板当成现在锁死。
    if exit_next_open is not None:
        exit_bar = _execution_bar(run, ctx)
    elif ctx.gs_bar is not None:
        exit_bar = ctx.gs_bar
    elif signal_df is not None and len(signal_df):
        exit_bar = signal_df.iloc[-1]
    else:
        exit_bar = fill_bar
    if run.liquidity.locked(exit_bar):
        run.pending_exit = decision
        run.note_reject(
            "涨跌停",
            "成交这根最高=最低（一字板近似，不是查涨跌停价），平仓顺延到下一根",
            "多" if side == "long" else "空",
            at=now,
            price=px,
            stop=pos_stop,
            key="涨跌停不平仓",
        )
        return False
    touch_stop = bool(getattr(strategy, "stop_on_touch", True))
    stop_filled = touch_stop and _stop_breached(side, pos_stop, fill_bar)
    stop_px = _exit_fill_price(
        side=side,
        stop=pos_stop,
        bar=fill_bar,
        next_open=exit_next_open,
        close_px=px,
        fill=run.fill,
        touch_stop=True,
    )
    signal_px = _exit_fill_price(
        side=side,
        stop=pos_stop,
        bar=fill_bar,
        next_open=exit_next_open,
        close_px=px,
        fill=run.fill,
        touch_stop=False,
    )
    signal_dt = _exit_fill_time(run, ctx, stop_filled=False, next_open=exit_next_open)
    use_stop = stop_filled and not flatten_close
    exit_px = stop_px if use_stop else signal_px
    exit_dt = now if use_stop else signal_dt
    ambiguity: dict[str, Any] | None = None
    optimistic_px = signal_px
    optimistic_dt = signal_dt
    explicit_stop = _is_stop_exit_reason(decision.reason, meta)
    if stop_filled and not explicit_stop and abs(stop_px - signal_px) > 1e-9:
        # 主动离场和止损落在同一根时，OHLC 不能证明根内路径。
        # 不挑对收益更有利的解释：两种候选里取对持仓更差的价格及其对应时间。
        use_stop = (side == "long" and stop_px < signal_px) or (
            side == "short" and stop_px > signal_px
        )
        exit_px = stop_px if use_stop else signal_px
        exit_dt = now if use_stop else signal_dt
        optimistic_px = signal_px if use_stop else stop_px
        optimistic_dt = signal_dt if use_stop else now
        entry_same_bar = str(run.open_meta.get("entry_time") or "") == now.isoformat(
            timespec="seconds"
        )
        ambiguity = {
            "symbol": symbol,
            "time": exit_dt.isoformat(timespec="seconds"),
            "signal_time": now.isoformat(timespec="seconds"),
            "kind": "entry_stop_and_exit_same_bar" if entry_same_bar else "stop_and_exit_same_bar",
            "side": side,
            "stop": float(pos_stop),
            "selected_exit_price": float(exit_px),
            "selected_exit_time": exit_dt.isoformat(timespec="seconds"),
            "optimistic_exit_price": float(optimistic_px),
            "optimistic_exit_time": optimistic_dt.isoformat(timespec="seconds"),
            "reason": str(decision.reason),
            "resolution": "conservative_worst_of_stop_and_signal",
            "needs_fine_review": True,
        }
    entry = float(pos.entry_price or run.open_meta.get("entry_price") or exit_px)
    held = int(pos.volume or 0)
    # 减仓：meta.volume / close_volume 指定平多少；否则全平。
    raw_cut = meta.get("close_volume", meta.get("volume"))
    if raw_cut is not None:
        try:
            vol = max(1, min(held, int(raw_cut)))
        except (TypeError, ValueError):
            vol = held
    else:
        vol = held
    # 交割月把整仓平掉时，这仓还要映射到下一手，不能当成策略自己想空仓。
    if meta.get("delivery_flatten") and vol >= held:
        _remember_roll_carry(run, pos, float(px))
    gross = (exit_px - entry) * vol * mult if side == "long" else (entry - exit_px) * vol * mult
    exit_time = exit_dt.isoformat(timespec="seconds")
    optimistic_meta = copy.deepcopy(run.open_meta) if ambiguity is not None else None
    pnl, fee = _net_pnl_after_fees(
        run.contracts,
        symbol,
        gross=gross,
        volume=vol,
        held=held,
        open_meta=run.open_meta,
        exit_time=exit_time,
    )
    if ambiguity is not None and optimistic_meta is not None:
        optimistic_gross = (
            (optimistic_px - entry) * vol * mult
            if side == "long"
            else (entry - optimistic_px) * vol * mult
        )
        optimistic_pnl, _optimistic_fee = _net_pnl_after_fees(
            run.contracts,
            symbol,
            gross=optimistic_gross,
            volume=vol,
            held=held,
            open_meta=optimistic_meta,
            exit_time=optimistic_dt.isoformat(timespec="seconds"),
        )
        ambiguity["volume"] = vol
        ambiguity["pnl_impact_vs_optimistic"] = round(pnl - optimistic_pnl, 2)
        run.ambiguities.append(ambiguity)
    run.cash += pnl
    stop_tag = classify_exit(
        decision.reason,
        meta=meta,
        generic_kind=str(getattr(run.generic_stop.cfg, "kind", "") or ""),
        strategy=strategy,
        used_stop=use_stop,
    )
    trade_stop_price = float(pos_stop) if stop_tag.is_stop and pos_stop > 0 else None
    run.trades.append(
        _make_trade_record(
            symbol=symbol,
            side=side,
            entry_time=str(run.open_meta.get("entry_time", "")),
            exit_time=exit_time,
            entry_price=entry,
            exit_price=exit_px,
            volume=vol,
            pnl=pnl,
            reason_entry=str(run.open_meta.get("reason", "")),
            reason_exit=decision.reason,
            commission=fee,
            open_meta=run.open_meta,
            multiplier=mult,
            adx_at_entry=run.open_meta.get("adx_at_entry"),
            volume_slip_exit=_volume_compare(
                run,
                _exit_reference_price(
                    side=side,
                    stop=pos_stop,
                    bar=fill_bar,
                    next_open=exit_next_open,
                    close_px=px,
                    touch_stop=use_stop,
                ),
                side == "short",
                vol,
                _exit_volume_bar(
                    run,
                    ctx,
                    stop_on_this_bar=use_stop,
                    bar=fill_bar,
                    next_open=exit_next_open,
                ),
            ),
            stop_tag=stop_tag,
            stop_price=trade_stop_price,
        )
    )
    strategy.on_filled(symbol, StrategyAction.CLOSE, exit_px, vol)
    if hasattr(strategy, "on_trade_closed"):
        try:
            strategy.on_trade_closed(
                symbol,
                float(pnl),
                volume=int(vol),
                side=str(side or ""),
                entry_price=float(entry or 0),
                exit_price=float(exit_px or 0),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("{} 平仓后进化没跑完: {}", symbol, exc)
    run.limits.on_close(pnl, vol, symbol, at=exit_dt)
    run.limits.note_equity(run.cash)
    pos_left = strategy.positions.get(symbol)
    if not pos_left or pos_left.side == "flat" or int(pos_left.volume or 0) <= 0:
        run.open_meta = {}
        run.pending_exit = None
    else:
        # 部分减仓后，剩余仓仍用均价记账。
        run.open_meta["entry_price"] = float(pos_left.entry_price or entry)
    return True


def _step_backtest_bar(run: _BacktestRun, i: int, view: Any) -> None:
    """处理一根K线：决策 → 开/平仓 → 记资金曲线。"""
    ctx = _decide_bar(run, i, view)
    # 上一根涨跌停没平掉，这一根先接着平，不等策略再发一次信号。
    if run.pending_exit is not None:
        held_now = run.strategy.positions.get(run.symbol)
        if held_now is not None and held_now.side != "flat":
            ctx.decision = run.pending_exit
        else:
            run.pending_exit = None
    trades_before = len(run.trades)
    pos_before = run.strategy.positions.get(run.symbol)
    upnl_before = 0.0
    if pos_before and pos_before.side == "long" and pos_before.volume:
        upnl_before = (ctx.px - pos_before.entry_price) * pos_before.volume * run.mult
    elif pos_before and pos_before.side == "short" and pos_before.volume:
        upnl_before = (pos_before.entry_price - ctx.px) * pos_before.volume * run.mult
    equity_before = run.cash + upnl_before
    opened_this_bar = False
    if ctx.decision.action in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN):
        opened = _open_position(run, ctx)
        if opened is None:
            return
        opened_this_bar = opened
    elif ctx.decision.action == StrategyAction.CLOSE:
        if not _close_position(run, ctx) and run.pending_exit is None:
            return
    # 下一根才成交的盈亏不能提前记进信号根；信号根仍按当时持仓和收盘价估值。
    future_open = bool(opened_this_bar and run.fill.on_next_open and ctx.next_open is not None)
    future_exit = len(run.trades) > trades_before and pd.Timestamp(
        run.trades[-1].exit_time
    ) > pd.Timestamp(ctx.now)
    if future_open or future_exit:
        run.equity.append(equity_before)
        run.equity_times.append(ctx.now.isoformat(timespec="seconds"))
        return
    # 浮动权益：现金 + 未实现盈亏。刚开的仓按下一根开盘成交，当根还不持有，不算浮盈。
    pos = run.strategy.positions.get(run.symbol)
    upnl = 0.0
    if opened_this_bar:
        upnl = 0.0
    elif pos and pos.side == "long" and pos.volume:
        upnl = (ctx.px - pos.entry_price) * pos.volume * run.mult
    elif pos and pos.side == "short" and pos.volume:
        upnl = (pos.entry_price - ctx.px) * pos.volume * run.mult
    run.equity.append(run.cash + upnl)
    run.equity_times.append(ctx.now.isoformat(timespec="seconds"))


def _force_close_at_end(run: _BacktestRun) -> None:
    """回测结束仍持仓，按最后一根收盘强平，便于统计完整。"""
    strategy = run.strategy
    symbol = run.symbol
    pos = strategy.positions.get(symbol)
    if not pos or pos.side == "flat" or not pos.volume:
        return
    px = float(run.bars_signal["close"].iloc[-1])
    # 先记下映射用的收盘价。后面的强平成交会再加滑点，价差不要把滑点算进去。
    _remember_roll_carry(run, pos, px)
    now = _ts_to_dt(run.bars_signal.index[-1])
    # 用实际成交价算盈亏；策略里的 entry_price 可能是信号价，和真实成交不一致。
    entry = float(run.open_meta.get("entry_price") or pos.entry_price)
    side = pos.side
    vol = int(pos.volume)
    # 强平同样按卖出/买入方向让滑点，避免把最后一笔算得过于理想。
    exit_px = run.fill.sell(px) if side == "long" else run.fill.buy(px)
    gross = (
        (exit_px - entry) * vol * run.mult
        if side == "long"
        else (entry - exit_px) * vol * run.mult
    )
    exit_time = now.isoformat(timespec="seconds")
    pnl, fee = _net_pnl_after_fees(
        run.contracts,
        symbol,
        gross=gross,
        volume=vol,
        held=vol,
        open_meta=run.open_meta,
        exit_time=exit_time,
    )
    run.cash += pnl
    run.trades.append(
        _make_trade_record(
            symbol=symbol,
            side=side,
            entry_time=str(run.open_meta.get("entry_time", "")),
            exit_time=exit_time,
            entry_price=entry,
            exit_price=exit_px,
            volume=vol,
            pnl=pnl,
            reason_entry=str(run.open_meta.get("reason", "")),
            reason_exit="回测结束强平",
            commission=fee,
            open_meta=run.open_meta,
            multiplier=run.mult,
            adx_at_entry=run.open_meta.get("adx_at_entry"),
            volume_slip_exit=_volume_compare(
                run, px, side == "short", vol, run.bars_signal.iloc[-1]
            ),
            stop_tag=classify_exit("回测结束强平", override="end_of_backtest"),
            stop_price=None,
        )
    )
    run.equity.append(run.cash)
    run.equity_times.append(exit_time)


def _params_snapshot(setup: _BacktestSetup, run: _BacktestRun) -> dict[str, Any]:
    """回测参数快照：结果区据此说明这次用了哪些口径。"""
    from src.risk.limits_view import RiskLimitsView

    cfg, st, strategy = run.cfg, run.st, run.strategy
    trade, risk = run.trade, run.risk
    limits, fill = run.limits, run.fill
    bars_signal, bars_trail = run.bars_signal, setup.bars_trail
    trade_from = setup.trade_from
    risk_limits = RiskLimitsView.from_risk(risk)
    return {
        "engine": st.get("engine"),
        # 参数来源：leg=按策略腿快照跑，template=全局模板。
        "param_source": cfg.get("_leg_param_source") or "template",
        # 记下这一次用的行情来源。送到交叉测试时，下拉框可以跟着变成同一家。
        "data_source": (cfg.get("data") or {}).get("source") or "akshare",
        "flatten_at_close": bool(getattr(strategy, "flatten_at_close", True)),
        "timeframe": setup.tf,
        "trail_timeframe": setup.trail_tf,
        "max_bars": setup.max_bars,
        "warmup": setup.warmup,
        "start_date": setup.start_date or "",
        "end_date": setup.end_date or "",
        "available_from": setup.available_from,
        "available_to": setup.available_to,
        # 单合约回测也要把实际参与交易的K线数写进快照，评审单不再只认结果对象。
        "bars": max(0, len(bars_signal) - int(trade_from)),
        "data_from": str(bars_signal.index[trade_from]) if len(bars_signal) else "",
        "data_to": str(bars_signal.index[-1]) if len(bars_signal) else "",
        "lookback_bars": int(trade_from),
        "coverage_note": _coverage_with_gaps(
            coverage_note(
                setup.start_date,
                setup.end_date,
                setup.available_from,
                setup.available_to,
                str(bars_signal.index[trade_from]) if len(bars_signal) else "",
                str(bars_signal.index[-1]) if len(bars_signal) else "",
                setup.tf,
            ),
            bars_signal,
            setup.tf,
            bars_trail,
            setup.trail_tf,
            setup.calendar,
        ),
        # 日内实体相关：ETH 观察分钟、箱沿让跳（写在 daily_body 小节）。
        "eth_minutes": (st.get("daily_body") or {}).get("eth_minutes"),
        "stop_extra_ticks": (st.get("daily_body") or {}).get("stop_extra_ticks"),
        # 止损触发方式（全策略共用）：touch=触及即止损，close=收盘价确认。
        "stop_mode": getattr(strategy, "stop_mode", None),
        # 开仓触发方式（全策略共用）：trigger=触到即进，close=收盘确认（默认保守）。
        "entry_mode": getattr(strategy, "entry_mode", None),
        # 通用止损（独立于策略自身止损）：记下这次用的是哪一种，结果能对齐。
        "generic_stop": generic_stop_snapshot(cfg),
        "apply_limits": bool(limits.apply),
        # 成交近似参数，结果区会原样说明，避免历史结果和新规则混在一起看不出原因。
        "fill_on_next_open": fill.on_next_open,
        "slippage_ticks": fill.slippage_ticks,
        "slippage_source": setup.slippage_calibration.get("source", "配置默认"),
        "slippage_calibrated": bool(setup.slippage_calibration.get("calibrated", False)),
        "slippage_diff": setup.slippage_calibration.get("diff", 0.0),
        "slippage_live_suggested": setup.slippage_calibration.get("live_suggested", 0.0),
        "slippage_backtest_assumed": setup.slippage_calibration.get("backtest_assumed", fill.slippage_ticks),
        "slippage_effective_date": setup.slippage_calibration.get("effective_date", ""),
        "slippage_sample_n": setup.slippage_calibration.get("sample_n", 0),
        "slippage_calibration_reason": setup.slippage_calibration.get("reason", ""),
        "price_tick": fill.price_tick,
        "fill_note": fill.describe() + "\n" + run.liquidity.describe(
            limits_on_bars=(
                run.liquidity.frame_has_limits(bars_signal)
                if run.liquidity.use_exchange_limits
                else None
            )
        ),
        # 回测没有模拟的实盘环节，集中写清楚，避免拿回测净盈亏直接对上实盘。
        "live_gap_note": (
            "硬差（很难对齐）：实盘可看形成中影线/Tick，回测主要看已收盘 K；"
            "手数环境 回测起始权益 vs 柜台权益+保证金也不可能完全一样——"
            "目标是说清差在哪，不是两根曲线重合。"
            "未模拟：组合敞口限额、行情健康/过期拒单、信号去重、账本/发单暂停、排队拒单、网络延迟、部分成交分布；"
            f"保证金按 {float(setup.margin_rate):.0%} 估算；"
            f"手数口径 {'随剩余权益' if limits.chain_capital else '固定起始资金'}；"
            f"K线长度 实盘扫描默认 {int((cfg.get('data') or {}).get('live_max_bars', 200))} 根、"
            f"回测默认 {int(setup.max_bars)} 根；"
            "清仓时点 5分钟周期与实盘 14:55/22:55 一致，15分钟以上按该根收盘（如 15:00）成交；"
            "启动回溯补开仓（strategy.catch_up_on_start）只在实盘启动时补单，回测从区间起点连续运行、没有离线缺口，故不模拟。"
        ),
        "mirror_live_gates": bool(fill.mirror_live_gates),
        "mirror_gate_hits": list(run.gate_hits),
        # 涨跌停/部分成交/挂单超时口径，原样写进快照，便于和历史结果对照。
        "liquidity": run.liquidity.snapshot(),
        "sizing_mode": str(risk.get("sizing_mode", "risk_pct")),
        "kelly_in_backtest": bool(
            isinstance(risk.get("kelly"), dict) and risk["kelly"].get("enabled")
        ),
        "capital": setup.capital0,
        "chain_capital": bool(limits.chain_capital),
        "risk_per_trade_pct": float(risk.get("risk_per_trade_pct", 0.5)),
        "margin_usage_pct": float(risk.get("margin_usage_pct", 80) or 0),
        "fixed_volume": int(trade.get("volume", 1)),
        "min_volume": int(risk.get("min_volume", 1)),
        "max_daily_loss": float(risk_limits.max_daily_loss or 1000),
        "min_order_interval_sec": int(risk_limits.min_order_interval_sec or 60),
        "max_orders_per_day": int(risk_limits.max_orders_per_day or 20),
        # 这一笔仓最多要交多少保证金。收益率用它做分母，不拿来改手数。
        "margin_used": peak_margin(run.trades, run.mult, setup.margin_rate),
        "margin_rate": setup.margin_rate,
        "skipped_opens": dict(limits.skipped),
        "ambiguity_count": len(run.ambiguities),
        "ambiguity_pnl_impact": round(
            sum(float(row.get("pnl_impact_vs_optimistic") or 0) for row in run.ambiguities), 2
        ),
        "ambiguity_note": (
            "同根止损与离场先后不明时取更差候选；影响是相对乐观口径的净盈亏差，需细粒度复核。"
            if run.ambiguities
            else ""
        ),
    }


def run_backtest(
    cfg: dict[str, Any],
    *,
    symbol: str | None = None,
    bars_signal: pd.DataFrame | None = None,
    bars_trail: pd.DataFrame | None = None,
    initial_capital: float | None = None,
    volume: int | None = None,
    warmup: int = 40,
    start_date: str | None = None,
    end_date: str | None = None,
    engine: str | None = None,
    timeframe: str | None = None,
    trail_timeframe: str | None = None,
    chain_capital: bool | None = None,
    inherit_position: dict[str, Any] | None = None,
    source: str = "backtest",
    run_id: str | None = None,
    kelly_seed: list[dict[str, Any]] | None = None,
) -> BacktestResult:
    """
    对单个品种跑完整回测。

    参数:
        cfg: 与实盘相同的配置（会深拷贝，不污染原配置）
        symbol: 合约，默认取 strategy.symbols[0]
        bars_signal / bars_trail: 可直接传入K线；否则自动拉取
        initial_capital: 初始资金（默认用 risk.capital）
        volume: 若传入，则这次回测改成固定手数，不再按风险算仓
        start_date / end_date: 可选，格式 YYYY-MM-DD；空则用全部已拉到的K线
        engine: 可选，临时指定策略引擎（不改磁盘配置）
        chain_capital: 真实账户口径。None=读 backtest.chain_capital（默认关）。
            开=手数跟着剩余权益走；关=每一笔都按本段起始资金。
        inherit_position: 换月映射。上一段结束还拿着仓时带上
            side、volume、mark_price（旧收盘）、stop。新主力第一根按同方向开，
            手数默认按名义市值换算，止损按价差平移。不是让信号重新决定。
        source: 研究来源，backtest/cross_test/optimizer，写进统一运行清单。
        run_id: 外部指定的运行号；不传则本次生成一个。
    """
    started_perf = time.perf_counter()
    started_at = datetime.now().astimezone().isoformat(timespec="seconds")
    setup = _prepare_backtest(
        cfg,
        symbol=symbol,
        bars_signal=bars_signal,
        bars_trail=bars_trail,
        initial_capital=initial_capital,
        volume=volume,
        warmup=warmup,
        start_date=start_date,
        end_date=end_date,
        engine=engine,
        timeframe=timeframe,
        trail_timeframe=trail_timeframe,
        chain_capital=chain_capital,
        inherit_position=inherit_position,
    )
    cfg, st, trade, risk = setup.cfg, setup.st, setup.trade, setup.risk
    symbol, capital0, mult = setup.symbol, setup.capital0, setup.mult
    strategy, tf, trail_tf = setup.strategy, setup.tf, setup.trail_tf
    trend_tf = setup.trend_tf
    fill, bars_signal, bars_trail = setup.fill, setup.bars_signal, setup.bars_trail
    bars_trend = setup.bars_trend
    trade_from, loop_start = setup.trade_from, setup.loop_start
    # 确保空仓起点
    strategy.positions[symbol] = PositionState(symbol=symbol)
    strategy.set_last_entry_bar(symbol, "")
    # 通用止损：和策略自身止损相互独立，谁先触发就按谁平。
    generic_stop = GenericStopOverlay(cfg)
    limits = BacktestLimits(cfg, kelly_seed=kelly_seed)
    limits.force_volume = int(volume) if volume is not None else None
    limits.note_equity(capital0)
    n = len(bars_signal)
    # 评估用的开仓 ADX。算不出来就留空，不影响回测本身。
    eval_thresholds = EvaluationThresholds.from_cfg(cfg)
    adx_values = _adx_for_eval(bars_signal, eval_thresholds.adx_period)
    run = _BacktestRun(
        cfg=cfg,
        st=st,
        trade=trade,
        risk=risk,
        symbol=symbol,
        mult=mult,
        strategy=strategy,
        tf=setup.tf,
        fill=fill,
        generic_stop=generic_stop,
        contracts=(cfg.get("risk") or {}).get("contracts") or {},
        bars_signal=bars_signal,
        adx_values=adx_values,
        limits=limits,
        liquidity=setup.liquidity,
        cash=capital0,
        carry=setup.carry,
        carry_pending=setup.carry is not None,
        equity=[capital0],
        equity_times=[str(bars_signal.index[min(max(loop_start, 0), n - 1)])],
    )
    # 回测循环里策略会狂打 info，先关掉这几个模块日志，结束再打开
    _quiet_backtest_logs = (
        "src.strategy.trend_base",
        "src.strategy.archive.trend_follow",
        "src.strategy.archive.supertrend",
        "src.strategy.dual_ma",
        "src.strategy.ema_swing",
        "src.strategy.bollinger_break",
        "src.strategy.sar_trend",
        "src.strategy.multi_factor",
        "src.strategy.daily_body",
        "src.strategy.archive.swing_trend",
        "src.strategy.swing_box",
        "src.strategy.dual_donchian",
        "src.strategy.dual_fractal",
        "src.risk.sizing",
        "src.risk.guardian",
        "src.risk.dynamic",
    )
    for _mod in _quiet_backtest_logs:
        logger.disable(_mod)

    try:
        # 逐根游标：当前K、下一根开盘价、止损/大周期对齐都在这里算，主循环只管「这一根做什么」。
        cursor = BarCursor(
            bars_signal,
            trail=bars_trail,
            trend=bars_trend,
            timeframe=tf,
            trend_timeframe=trend_tf,
            start=loop_start,
            fill_next_open=fill.on_next_open,
            symbol=symbol,
            cfg=cfg,
        )
        binder = getattr(strategy, "bind_history", None)
        if callable(binder):
            try:
                binder(bars_signal, bars_trend)
            except Exception as exc:  # noqa: BLE001
                logger.warning("回测预计算失败，改回逐根计算: {}", exc)
        for i in cursor.indices():
            view = cursor.at(i)
            if view is None:
                continue
            _step_backtest_bar(run, i, view)
    finally:
        for _mod in _quiet_backtest_logs:
            logger.enable(_mod)
        clearer = getattr(strategy, "bind_history", None)
        if callable(clearer):
            clearer(None, None)

    _force_close_at_end(run)
    trades, equity, equity_times = run.trades, run.equity, run.equity_times

    # 样本过少时胜率没有统计意义；门槛随实际成交略放宽
    min_trades = 3 if len(trades) >= 3 else 2
    # 传时间轴给绩效：Sharpe/Sortino 据此年化，并算换手率与持仓暴露。
    perf = calc_performance(trades, equity, min_trades=min_trades, times=equity_times)
    snap = _params_snapshot(setup, run)
    # 收益率与交叉测试同口径：净盈亏 ÷ 峰值占用保证金
    # 再补回撤天数 / 年化收益（单笔极值已在 calc_performance 里算好）
    from src.backtest.metrics import attach_span_metrics, compute_return_rate

    perf.return_rate = compute_return_rate(
        perf.net_pnl, float(snap.get("margin_used") or 0)
    )
    capital = float(snap.get("capital") or 0) or float(snap.get("margin_used") or 0)
    attach_span_metrics(
        perf,
        capital=capital,
        equity=equity,
        times=equity_times,
        start=snap.get("data_from"),
        end=snap.get("data_to"),
    )
    logger.info(
        "回测结束 {} | bars={} 成交{}笔 胜率{:.0%} 盈亏比{:.2f} 净盈亏{:.0f}",
        symbol,
        n,
        perf.trades,
        perf.win_rate,
        perf.payoff,
        perf.net_pnl,
    )
    from src.data.catalog import catalog_reference
    from src.research.kernel import build_run_manifest
    from src.strategy.factory import strategy_identity

    project_root = str(cfg.get("_project_root") or ".")
    strategy_info = strategy_identity(cfg)
    data_catalog = catalog_reference(project_root, cfg)
    details = {
        "symbol": symbol,
        "engine": snap.get("engine", ""),
        # P3 留痕：策略版本 + 数据版本，配合 experiment manifest 可完整追溯。
        "strategy": strategy_info,
        "data_catalog": data_catalog,
        "timeframe": tf,
        "trail_timeframe": trail_tf,
        "data_source": snap.get("data_source", ""),
        "start_date": snap.get("start_date", ""),
        "end_date": snap.get("end_date", ""),
        "data_from": snap.get("data_from", ""),
        "data_to": snap.get("data_to", ""),
        "random_seed": (cfg.get("backtest") or {}).get("seed", "not_used"),
        "research_dataset": research_dataset_reference(cfg),
        "execution_ambiguity": {
            "count": len(run.ambiguities),
            "pnl_impact_vs_optimistic": snap["ambiguity_pnl_impact"],
        },
        "costs": {
            "slippage_ticks": snap.get("slippage_ticks"),
            "price_tick": snap.get("price_tick"),
            "fill_note": snap.get("fill_note", ""),
        },
    }
    ran_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # P4 留痕：记录本次实际使用 K 线的内容哈希，便于判断两次研究是否同一份数据。
    data_sha256 = ""
    try:
        from src.backtest.experiment import fingerprint_bars

        data_sha256 = str(fingerprint_bars(bars_signal).get("sha256") or "")
    except Exception as exc:  # noqa: BLE001
        logger.debug("K 线内容哈希计算失败（不影响回测）: {}", exc)
    manifest = build_run_manifest(
        source,
        cfg,
        symbols=[symbol],
        period=tf,
        started_at=started_at,
        duration_ms=(time.perf_counter() - started_perf) * 1000.0,
        run_id=run_id,
        strategy=strategy_info,
        data_catalog=data_catalog,
        data_sha256=data_sha256,
        metrics={
            "bars": max(0, n - int(trade_from)),
            "trades": int(perf.trades),
            "net_pnl": float(perf.net_pnl),
        },
        extra={"data_source": details.get("data_source"), "ran_at": ran_at},
    )
    result = BacktestResult(
        symbol=symbol,
        timeframe=tf,
        trail_timeframe=trail_tf,
        bars=max(0, n - int(trade_from)),
        performance=perf,
        trades=trades,
        equity=equity,
        equity_times=equity_times,
        params_snapshot=snap,
        rejected=run.rejected,
        filter_blocks=run.filter_blocks,
        ambiguities=run.ambiguities,
        # 记到秒。同一次回测的摘要和每一笔成交共用这个时间，再导出也不会变。
        ran_at=ran_at,
        experiment=new_experiment("backtest", cfg, details=details),
        run=manifest,
        _experiment_data=snapshot_bars(signal=bars_signal, trail=bars_trail, trend=bars_trend),
        carry_out=run.carry_out,
    )
    if eval_thresholds.enabled:
        result.evaluation = evaluate_backtest(result, thresholds=eval_thresholds)
    # 事后止损评估：只读成交和出场后 K 线做回看，不参与上面的开平仓决策。
    try:
        from src.backtest.stop_eval import evaluate_stops

        result.stop_evaluation = evaluate_stops(trades, bars_signal, cfg=cfg)
    except Exception as exc:  # noqa: BLE001
        logger.debug("止损事后评估失败（不影响回测结果）: {}", exc)
        result.stop_evaluation = {}
    return result


def save_backtest_report(result: BacktestResult, out_path: Path | str) -> Path:
    path = Path(out_path)
    details = {
        "symbol": result.symbol,
        "timeframe": result.timeframe,
        "trail_timeframe": result.trail_timeframe,
        "run": result.run,
        "execution_ambiguity": {
            "count": len(result.ambiguities),
            "pnl_impact_vs_optimistic": result.params_snapshot.get("ambiguity_pnl_impact", 0),
        },
        "costs": {
            "slippage_ticks": result.params_snapshot.get("slippage_ticks"),
            "price_tick": result.params_snapshot.get("price_tick"),
        },
    }
    archive_report(result, path, result.to_dict(), kind="backtest", details=details)
    return path
