"""
开盘公共闸门：等信号 K 收线、跳空过大不开新仓。

只拦 BUY_OPEN / SELL_OPEN；止损、平仓、反手里的平仓段不受影响。
日盘用上午开盘（09:00/09:30），午休后的 13:30 不算新开盘；
夜盘用夜盘开盘。尺子与日内实体跳空同一思路：开盘前 ATR。
"""

from __future__ import annotations

from datetime import datetime, time as dtime
from typing import Any

import pandas as pd

from src.data.periods import canonical_period
from src.strategy.indicators import average_true_range
from src.utils.session_clock import last_open_at, parse_hhmm, sessions_for_symbol


def _naive(now: datetime) -> datetime:
    if getattr(now, "tzinfo", None) is not None:
        return now.replace(tzinfo=None)
    return now


def _as_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(default)


def open_gate_settings(cfg: dict[str, Any] | None) -> tuple[int, float, int]:
    """
    读配置：硬性等几根信号 K、跳空 ATR 倍数、ATR 周期。

    默认：不等（0）、跳空 2.0 倍、ATR 14。
    正常连续行情靠策略信号连续做；只有跳空过大才在开盘第一根信号K内暂停。
    硬性等待一般保持 0；写成正数才强制晚 N 根。
    """
    trade = (cfg or {}).get("trade") if isinstance((cfg or {}).get("trade"), dict) else {}
    wait_bars = max(0, _as_int((trade or {}).get("open_wait_signal_bars", 0), 0))
    gap_mult = max(0.0, _as_float((trade or {}).get("skip_open_gap_atr_mult", 2.0), 2.0))
    atr_period = max(2, _as_int((trade or {}).get("open_gap_atr_period", 14), 14))
    return wait_bars, gap_mult, atr_period


def day_night_opens(sessions: list[list[str]] | None) -> tuple[dtime, dtime | None]:
    """
    从时段表抽出日盘开盘、夜盘开盘。

    日盘取上午时段最早开盘（09:00 或 09:30），不要把 13:30 当成开盘。
    没有夜盘时第二项为 None。
    """
    day_starts: list[dtime] = []
    night_starts: list[dtime] = []
    for row in sessions or []:
        if not row or len(row) < 1:
            continue
        start = parse_hhmm(row[0])
        if start.hour >= 20 or start.hour < 6:
            night_starts.append(start)
        elif start.hour < 12:
            day_starts.append(start)
    day_open = min(day_starts) if day_starts else dtime(9, 0)
    night_open = min(night_starts) if night_starts else None
    return day_open, night_open


def major_session_anchor(
    now: datetime,
    sessions: list[list[str]] | None,
) -> dtime | None:
    """
    当前属于日盘还是夜盘大段，返回这段的开盘钟点。

    下午仍算日盘大段（锚在上午开盘），避免午休后再等一根、再量一次跳空。
    """
    now = _naive(now)
    day_open, night_open = day_night_opens(sessions)
    clock = now.time()
    if night_open is None:
        # 无夜盘：开盘后到收盘前都挂日盘锚。
        if clock >= day_open:
            return day_open
        return None
    if day_open <= clock < night_open:
        return day_open
    if clock >= night_open:
        return night_open
    # 凌晨仍在夜盘（如 01:00）：挂昨夜开盘。
    return night_open


def major_session_open_at(
    now: datetime,
    sessions: list[list[str]] | None,
) -> datetime | None:
    """这段大开盘的墙上时间；不在盘里或还没开返回 None。"""
    anchor = major_session_anchor(now, sessions)
    if anchor is None:
        return None
    return last_open_at(_naive(now), anchor)


def period_minutes(period: str | None) -> int:
    """信号周期换成分钟；日线/周线没有「开盘后等一根」这套，返回 0。"""
    code = canonical_period(period or "15")
    if code in {"D", "W"}:
        return 0
    try:
        return max(1, int(code))
    except (TypeError, ValueError):
        return 0


def _bar_index(bars: Any) -> pd.DatetimeIndex | None:
    if bars is None or len(bars) == 0:
        return None
    try:
        idx = pd.DatetimeIndex(pd.to_datetime(bars.index))
    except (TypeError, ValueError):
        return None
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_localize(None)
    return idx


def closed_bars_since_open(bars: Any, open_at: datetime) -> int:
    """开盘之后已经收完的信号 K 根数（K 线时间戳按收盘右标签）。"""
    idx = _bar_index(bars)
    if idx is None:
        return 0
    opened = pd.Timestamp(_naive(open_at))
    return int((idx > opened).sum())


def session_gap_and_atr(
    bars: Any,
    open_at: datetime,
    *,
    atr_period: int = 14,
    open_price_hint: float | None = None,
) -> tuple[float, float, float, float] | None:
    """
    开盘价相对上一段收盘的跳空点数，以及开盘前 ATR。

    返回 (gap, open_px, prev_close, atr)；数据不够返回 None（本轮不拦）。
    开盘后第一根信号K尚未收盘时，可用 open_price_hint（现价/开盘价）代替。
    """
    idx = _bar_index(bars)
    if idx is None:
        return None
    opened = pd.Timestamp(_naive(open_at))
    before_mask = idx <= opened
    after_mask = idx > opened
    if not before_mask.any():
        return None
    before = bars.loc[before_mask]
    try:
        prev_close = float(pd.to_numeric(before["close"], errors="coerce").dropna().iloc[-1])
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    open_px: float | None = None
    if after_mask.any():
        after = bars.loc[after_mask]
        try:
            open_px = float(pd.to_numeric(after["open"], errors="coerce").dropna().iloc[0])
        except (KeyError, IndexError, TypeError, ValueError):
            open_px = None
    if open_px is None or open_px <= 0:
        try:
            hint = float(open_price_hint or 0)
        except (TypeError, ValueError):
            hint = 0.0
        open_px = hint if hint > 0 else None
    if prev_close <= 0 or open_px is None or open_px <= 0:
        return None
    need = max(2, int(atr_period)) + 1
    if len(before) < need:
        return None
    try:
        series = average_true_range(
            before["high"], before["low"], before["close"], int(atr_period)
        )
        atr = float(series.dropna().iloc[-1])
    except (TypeError, ValueError, IndexError, KeyError):
        return None
    if atr != atr or atr <= 1e-12:
        return None
    return open_px - prev_close, open_px, prev_close, atr


def inspect_session_open_gates(
    *,
    cfg: dict[str, Any] | None,
    symbol: str,
    period: str,
    now: datetime,
    closed_bars: Any,
    open_price_hint: float | None = None,
) -> dict[str, Any] | None:
    """
    若应拦新开仓，返回说明字典；否则 None。

    kind:
      - open_wait：开盘后还没凑够 N 根已收盘信号 K
      - open_gap：跳空超过倍数 × 开盘前 ATR（只在开盘后第一根信号K收完前生效）
    """
    wait_bars, gap_mult, atr_period = open_gate_settings(cfg)
    if wait_bars <= 0 and gap_mult <= 0:
        return None
    minutes = period_minutes(period)
    if minutes <= 0:
        return None
    sessions = sessions_for_symbol(cfg, symbol)
    open_at = major_session_open_at(now, sessions)
    if open_at is None:
        return None
    # 还没到开盘钟点（理论上少见）：不拦，交给时段闸门。
    if _naive(now) < open_at:
        return None

    ready = closed_bars_since_open(closed_bars, open_at)

    if wait_bars > 0:
        if ready < wait_bars:
            return {
                "kind": "open_wait",
                "reason": "open_wait",
                "label": "开盘后等待信号K",
                "open_at": open_at.isoformat(timespec="seconds"),
                "ready_bars": ready,
                "need_bars": wait_bars,
                "period": str(period),
                "message": (
                    f"开盘后需等 {wait_bars} 根已收盘信号K（{minutes}分钟）再开新仓；"
                    f"当前已收盘 {ready} 根"
                ),
            }

    # 跳空只拦「开盘后第一根信号K还没收完」这段；收完后重新算信号即可开。
    if gap_mult > 0 and ready < 1:
        packed = session_gap_and_atr(
            closed_bars,
            open_at,
            atr_period=atr_period,
            open_price_hint=open_price_hint,
        )
        if packed is None:
            return None
        gap, open_px, prev_close, atr = packed
        limit = gap_mult * atr
        if abs(gap) > limit + 1e-12:
            return {
                "kind": "open_gap",
                "reason": "open_gap",
                "label": "开盘跳空过大",
                "open_at": open_at.isoformat(timespec="seconds"),
                "gap": round(gap, 4),
                "open_price": round(open_px, 4),
                "prev_close": round(prev_close, 4),
                "atr": round(atr, 4),
                "limit": round(limit, 4),
                "mult": gap_mult,
                "message": (
                    f"开盘相对上一段收盘跳空 {gap:+.2f} 点"
                    f"（{abs(gap) / atr:.2f} 倍ATR，上限 {gap_mult:.1f} 倍 = {limit:.2f} 点），"
                    f"开盘第一根信号K内暂停，收完后重新算再判"
                ),
            }
    return None


def format_open_gate_reject(hit: dict[str, Any] | None) -> str:
    """给人看的拒单短句。"""
    if not hit:
        return ""
    return str(hit.get("message") or hit.get("label") or hit.get("kind") or "开盘闸门")
