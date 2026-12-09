"""开盘公共闸门：等信号K、跳空×ATR。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pandas as pd

from src.scheduler.session_open_gates import (
    closed_bars_since_open,
    day_night_opens,
    inspect_session_open_gates,
    major_session_open_at,
    open_gate_settings,
    session_gap_and_atr,
)


def _bars(end: datetime, n: int = 40, step_min: int = 15, last_open: float | None = None) -> pd.DataFrame:
    """造一段收盘右标签的分钟K；可指定最后一根开盘价方便测跳空。"""
    index = pd.DatetimeIndex(
        [end - timedelta(minutes=step_min * (n - 1 - i)) for i in range(n)]
    )
    close = pd.Series(
        [100.0 + (i * 0.1) for i in range(n)], index=index, dtype=float
    )
    high = close + 1.0
    low = close - 1.0
    open_ = close.copy()
    open_.iloc[0] = float(close.iloc[0])
    if last_open is not None:
        open_.iloc[-1] = float(last_open)
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": 10},
        index=index,
    )


def test_open_gate_settings_defaults() -> None:
    wait, mult, period = open_gate_settings({})
    assert wait == 0
    assert mult == 2.0
    assert period == 14
    wait, mult, _ = open_gate_settings(
        {"trade": {"open_wait_signal_bars": 2, "skip_open_gap_atr_mult": 0}}
    )
    assert wait == 2 and mult == 0.0


def test_day_night_opens_skips_afternoon() -> None:
    day, night = day_night_opens(
        [["09:00", "11:30"], ["13:30", "15:00"], ["21:00", "23:00"]]
    )
    assert day.hour == 9 and day.minute == 0
    assert night is not None and night.hour == 21


def test_wait_blocks_before_first_signal_bar() -> None:
    """09:00 刚开盘，已收盘K还停在昨收 → 应等待。"""
    open_morning = datetime(2026, 12, 9, 9, 0, 0)
    # 最后一根是昨收 15:00
    bars = _bars(datetime(2026, 12, 8, 15, 0, 0), n=40, step_min=15)
    cfg = {
        "trade": {"open_wait_signal_bars": 1, "skip_open_gap_atr_mult": 0},
        "schedule": {
            "trading_sessions": [["09:00", "11:30"], ["13:30", "15:00"]],
        },
    }
    hit = inspect_session_open_gates(
        cfg=cfg,
        symbol="lh2703",
        period="15",
        now=datetime(2026, 12, 9, 9, 0, 12),
        closed_bars=bars,
    )
    assert hit is not None
    assert hit["kind"] == "open_wait"
    assert hit["ready_bars"] == 0
    assert closed_bars_since_open(bars, open_morning) == 0


def test_wait_passes_after_first_closed_bar() -> None:
    """09:15 已收盘后，等待闸门放行。"""
    bars = _bars(datetime(2026, 12, 9, 9, 15, 0), n=40, step_min=15)
    cfg = {
        "trade": {"open_wait_signal_bars": 1, "skip_open_gap_atr_mult": 0},
        "schedule": {
            "trading_sessions": [["09:00", "11:30"], ["13:30", "15:00"]],
        },
    }
    hit = inspect_session_open_gates(
        cfg=cfg,
        symbol="lh2703",
        period="15",
        now=datetime(2026, 12, 9, 9, 15, 5),
        closed_bars=bars,
    )
    assert hit is None


def test_afternoon_uses_morning_open_not_1330() -> None:
    """午盘仍锚在 09:00，13:30 后不必再等一根。"""
    bars = _bars(datetime(2026, 12, 9, 13, 45, 0), n=40, step_min=15)
    open_at = major_session_open_at(
        datetime(2026, 12, 9, 13, 35, 0),
        [["09:00", "11:30"], ["13:30", "15:00"]],
    )
    assert open_at == datetime(2026, 12, 9, 9, 0, 0)
    cfg = {
        "trade": {"open_wait_signal_bars": 1, "skip_open_gap_atr_mult": 0},
        "schedule": {
            "trading_sessions": [["09:00", "11:30"], ["13:30", "15:00"]],
        },
    }
    hit = inspect_session_open_gates(
        cfg=cfg,
        symbol="lh2703",
        period="15",
        now=datetime(2026, 12, 9, 13, 35, 0),
        closed_bars=bars,
    )
    assert hit is None


def test_gap_blocks_only_before_first_signal_bar() -> None:
    """第一根信号K还没收完、跳空过大 → 拦；收完后不再拦。"""
    # 开盘前K：波动小；09:00 刚开盘，closed 还停在昨收
    pre = _bars(datetime(2026, 12, 8, 15, 0, 0), n=40, step_min=15)
    close = pre["close"].copy()
    close[:] = 100.0
    pre = pd.DataFrame(
        {
            "open": close,
            "high": close + 1.0,
            "low": close - 1.0,
            "close": close,
            "volume": 10,
        },
        index=pre.index,
    )
    open_at = datetime(2026, 12, 9, 9, 0, 0)
    packed = session_gap_and_atr(
        pre, open_at, atr_period=14, open_price_hint=120.0
    )
    assert packed is not None
    gap, open_px, prev_close, atr = packed
    assert abs(gap - 20.0) < 1e-6
    assert open_px == 120.0 and prev_close == 100.0
    assert atr > 0
    cfg = {
        "trade": {
            "open_wait_signal_bars": 0,
            "skip_open_gap_atr_mult": 2.0,
            "open_gap_atr_period": 14,
        },
        "schedule": {"trading_sessions": [["09:00", "11:30"], ["13:30", "15:00"]]},
    }
    hit = inspect_session_open_gates(
        cfg=cfg,
        symbol="fu2703",
        period="15",
        now=datetime(2026, 12, 9, 9, 5, 0),
        closed_bars=pre,
        open_price_hint=120.0,
    )
    assert hit is not None
    assert hit["kind"] == "open_gap"

    # 09:15 已收盘：即使第一根开盘价跳空很大，也不再拦
    after = _bars(datetime(2026, 12, 9, 9, 15, 0), n=40, step_min=15, last_open=120.0)
    hit2 = inspect_session_open_gates(
        cfg=cfg,
        symbol="fu2703",
        period="15",
        now=datetime(2026, 12, 9, 9, 16, 0),
        closed_bars=after,
        open_price_hint=120.0,
    )
    assert hit2 is None


def test_mild_gap_like_today_does_not_block() -> None:
    """今天这种约 25 点、ATR 较大时的温和跳空，开盘第一根内也不该拦。"""
    pre = _bars(datetime(2026, 12, 8, 15, 0, 0), n=40, step_min=15)
    base = [9000.0 + (i % 5) * 8.0 for i in range(40)]
    close = pd.Series(base, index=pre.index, dtype=float)
    bars = pd.DataFrame(
        {
            "open": close,
            "high": close + 20.0,
            "low": close - 20.0,
            "close": close,
            "volume": 10,
        },
        index=pre.index,
    )
    cfg = {
        "trade": {
            "open_wait_signal_bars": 0,
            "skip_open_gap_atr_mult": 2.0,
            "open_gap_atr_period": 14,
        },
        "schedule": {"trading_sessions": [["09:00", "11:30"], ["13:30", "15:00"]]},
    }
    hit = inspect_session_open_gates(
        cfg=cfg,
        symbol="lh2703",
        period="15",
        now=datetime(2026, 12, 9, 9, 5, 0),
        closed_bars=bars,
        open_price_hint=9080.0,
    )
    assert hit is None
