"""实时 tick / 行情快照 → 形成中的 K 线。

按完整时间槽把最新行情归入当前周期桶，通知/收盘时切换桶；
不依赖 Qt，也不自己登录柜台，只消费 QuoteFeed 的快照字典。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, time, timedelta
from typing import Any

import pandas as pd

from src.data.chart_timeline import expected_chart_slots
from src.data.periods import canonical_period
from src.utils.session_clock import parse_hhmm, sessions_for_symbol, split_tea_break
from src.utils.trading_day import futures_trading_day

TICK_TIME_KEYS = ("timestamp", "tick_at", "ts", "datetime", "time")


@dataclass(slots=True)
class LiveBarState:
    """某周期当前正在形成的一根 K 线。"""

    symbol: str
    period: str
    slot: pd.Timestamp
    open: float
    high: float
    low: float
    close: float
    volume: float
    oi: float | None
    ticks: int = 1
    last_time: pd.Timestamp | None = None

    def to_bar(self) -> dict[str, float]:
        return {
            "open": float(self.open),
            "high": float(self.high),
            "low": float(self.low),
            "close": float(self.close),
            "volume": float(self.volume),
            "oi": float(self.oi) if self.oi is not None else float("nan"),
        }


def _naive_ts(value: Any) -> pd.Timestamp:
    stamp = pd.Timestamp(value)
    if stamp.tz is not None:
        stamp = stamp.tz_convert("Asia/Shanghai").tz_localize(None)
    return stamp


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return number


class LiveBarBuilder:
    """单合约单周期的实时形成 K 线构建器。"""

    def __init__(
        self,
        symbol: str,
        period: str,
        cfg: dict[str, Any] | None = None,
        *,
        include_night: bool = True,
        max_stale_seconds: float = 30.0,
        finalize_grace_seconds: float = 8.0,
    ) -> None:
        self.symbol = str(symbol or "").strip()
        self.period = canonical_period(period)
        self.cfg = cfg or {}
        self.include_night = include_night
        self.max_stale_seconds = float(max_stale_seconds)
        self.finalize_grace_seconds = float(finalize_grace_seconds)
        sessions = split_tea_break(sessions_for_symbol(self.cfg, self.symbol), symbol=self.symbol)
        self._segments: list[tuple[time, time]] = [
            (parse_hhmm(start), parse_hhmm(end)) for start, end in sessions
        ]
        self._slots_cache: dict[date, pd.DatetimeIndex] = {}
        self._bar: LiveBarState | None = None
        self._prev_total_volume: float | None = None

    @property
    def current(self) -> LiveBarState | None:
        return self._bar

    def reset(self) -> None:
        self._bar = None
        self._prev_total_volume = None
        self._slots_cache.clear()

    def reconfigure(self, symbol: str, period: str, cfg: dict[str, Any] | None = None) -> None:
        self.symbol = str(symbol or "").strip()
        self.period = canonical_period(period)
        if cfg is not None:
            self.cfg = cfg
        sessions = split_tea_break(sessions_for_symbol(self.cfg, self.symbol), symbol=self.symbol)
        self._segments = [(parse_hhmm(start), parse_hhmm(end)) for start, end in sessions]
        self.reset()

    # ---------- 交易时段与时间槽 ----------
    def _in_session(self, ts: pd.Timestamp) -> bool:
        clock = ts.time()
        today = ts.date()
        for start, end in self._segments:
            night = start > end or start.hour >= 18
            if night and not self.include_night:
                continue
            if start <= end:
                if start <= clock <= end:
                    return True
            else:
                # 夜盘跨零点：当天晚上属于当天，凌晨属于前一天晚上。
                if start <= clock:
                    return True
        if self.include_night:
            for start, end in self._segments:
                if start > end and clock <= end:
                    # 凌晨段只在昨天确实是交易日时才算（正常行情源不会在休市日推送）。
                    prev = today - timedelta(days=1)
                    if prev.weekday() < 5:
                        return True
        return False

    def _slots_for_day(self, day: date) -> pd.DatetimeIndex:
        cached = self._slots_cache.get(day)
        if cached is not None:
            return cached
        first = pd.Timestamp(day - timedelta(days=1))
        last = pd.Timestamp(day + timedelta(days=1)) + pd.Timedelta(hours=23, minutes=59, seconds=59)
        slots = expected_chart_slots(
            self.symbol,
            self.period,
            first,
            last,
            self.cfg,
            include_night=self.include_night,
        )
        self._slots_cache[day] = slots
        return slots

    def slot_for_time(self, ts: pd.Timestamp) -> pd.Timestamp | None:
        """把行情时间映射到右标签时间槽；不在交易时段返回 None。"""
        code = self.period
        if code in {"D", "W"}:
            try:
                trading_day = futures_trading_day(ts.to_pydatetime())
            except Exception:  # noqa: BLE001
                trading_day = ts.date()
            base = pd.Timestamp(trading_day).normalize()
            if code == "D":
                return base
            monday = base - pd.Timedelta(days=base.weekday())
            return monday + pd.Timedelta(days=4)
        if not self._in_session(ts):
            return None
        slots = self._slots_for_day(ts.date())
        if len(slots) == 0:
            return None
        pos = int(slots.searchsorted(ts, side="left"))
        if pos >= len(slots):
            return None
        return slots[pos]

    # ---------- 行情时间与字段 ----------
    def _tick_time(self, row: dict[str, Any], now: pd.Timestamp) -> tuple[pd.Timestamp | None, bool]:
        """解析快照时间；返回 (时间, 是否仅价格时钟)。"""
        for key in TICK_TIME_KEYS:
            raw = row.get(key)
            if raw is None or raw == "":
                continue
            if key in {"timestamp", "tick_at"} and isinstance(raw, (int, float)):
                try:
                    stamp = pd.Timestamp(float(raw), unit="s", tz="UTC")
                    return stamp.tz_convert("Asia/Shanghai").tz_localize(None), False
                except (TypeError, ValueError, OverflowError):
                    continue
            if key == "time":
                text = str(raw).strip()
                if not text:
                    continue
                # 行情时钟可能带毫秒，但不带日期；用当前本地日期补全。
                try:
                    stamp = pd.to_datetime(f"{now.strftime('%Y-%m-%d')} {text}", errors="coerce")
                except Exception:  # noqa: BLE001
                    stamp = pd.NaT
                if pd.isna(stamp):
                    continue
                stamp = pd.Timestamp(stamp)
                if stamp > now + pd.Timedelta(minutes=1):
                    stamp -= pd.Timedelta(days=1)
                return stamp, True
            try:
                stamp = _naive_ts(raw)
            except Exception:  # noqa: BLE001
                continue
            if not pd.isna(stamp):
                return stamp, False
        return None, False

    # ---------- 更新 ----------
    def update_quote(
        self,
        row: dict[str, Any] | None,
        *,
        now: Any = None,
        stale_seconds: float | None = None,
    ) -> LiveBarState | None:
        """喂一条最新行情快照，返回更新后的形成中 K 线；无效/过期行情返回当前状态或 None。"""
        if not isinstance(row, dict) or not row:
            return self._bar
        if stale_seconds is not None and float(stale_seconds) > self.max_stale_seconds:
            return self._bar
        now_ts = _naive_ts(now) if now is not None else pd.Timestamp.now()
        tick_time, _clock_only = self._tick_time(row, now_ts)
        if tick_time is None:
            return self._bar
        price = _number(row.get("last"))
        if price is None or price <= 0 or price > 1e8:
            return self._bar
        slot = self.slot_for_time(tick_time)
        if slot is None:
            return self._bar

        total_volume = _number(row.get("volume"))
        delta_volume = 0.0
        if total_volume is not None:
            if self._prev_total_volume is None:
                delta_volume = 0.0
            elif total_volume >= self._prev_total_volume:
                delta_volume = total_volume - self._prev_total_volume
            else:
                # 新交易日累计量重置：从 0 起算本次快照已成交量。
                delta_volume = total_volume
        oi = _number(row.get("open_interest", row.get("oi")))

        if self._bar is not None:
            if slot < self._bar.slot:
                # 迟到的旧快照，不回头改已经推进的 K 线。
                return self._bar
            if slot == self._bar.slot:
                unchanged = (
                    tick_time == self._bar.last_time
                    and total_volume is not None
                    and self._prev_total_volume is not None
                    and total_volume == self._prev_total_volume
                    and price == self._bar.close
                    and (oi is None or oi == self._bar.oi)
                )
                if unchanged:
                    return self._bar
                self._bar.high = max(self._bar.high, price)
                self._bar.low = min(self._bar.low, price)
                self._bar.close = price
                self._bar.volume += max(0.0, delta_volume)
                if oi is not None:
                    self._bar.oi = oi
                self._bar.ticks += 1
                self._bar.last_time = tick_time
                if total_volume is not None:
                    self._prev_total_volume = total_volume
                return self._bar

        self._bar = LiveBarState(
            symbol=self.symbol,
            period=self.period,
            slot=slot,
            open=price,
            high=price,
            low=price,
            close=price,
            volume=max(0.0, delta_volume),
            oi=oi,
            ticks=1,
            last_time=tick_time,
        )
        if total_volume is not None:
            self._prev_total_volume = total_volume
        return self._bar

    def finalize_if_overdue(self, now: Any = None) -> LiveBarState | None:
        """分钟周期的形成 K 线超过右标签收线时间后，返回已完成的旧 K 线并清空 forming。

        日线/周线槽位是交易日标签不是收线时刻，等下一交易日新 tick 时自然换桶。
        """
        if self._bar is None or self.period in {"D", "W"}:
            return None
        now_ts = _naive_ts(now) if now is not None else pd.Timestamp.now()
        deadline = self._bar.slot + pd.Timedelta(seconds=self.finalize_grace_seconds)
        if now_ts > deadline:
            finished = self._bar
            self._bar = None
            return finished
        return None
