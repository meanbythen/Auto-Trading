"""天勤 60 分钟墙上整点修复：用本地 15 分钟重拼，且网络补全能强制下载。"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pandas as pd

from src.data.kline import KlineProvider
from src.data.periods import bars_from_lower_bars
from src.data.bar_store import BarStore


def _bars(stamps: list[str], closes: list[float] | None = None) -> pd.DataFrame:
    idx = pd.DatetimeIndex([pd.Timestamp(s) for s in stamps])
    if closes is None:
        closes = [100.0 + i for i in range(len(idx))]
    return pd.DataFrame(
        {
            "open": closes,
            "high": [c + 1.0 for c in closes],
            "low": [c - 1.0 for c in closes],
            "close": closes,
            "volume": [10.0] * len(idx),
            "oi": [100.0] * len(idx),
        },
        index=idx,
    )


def _day_15min_stamps(day: str = "2026-12-30") -> list[str]:
    stamps: list[str] = []
    segments = [
        ("09:00", "10:15"),
        ("10:30", "11:30"),
        ("13:30", "15:00"),
    ]
    for start_s, end_s in segments:
        start = pd.Timestamp(f"{day} {start_s}")
        end = pd.Timestamp(f"{day} {end_s}")
        current = start + timedelta(minutes=15)
        while current <= end:
            stamps.append(current.strftime("%Y-%m-%d %H:%M"))
            current += timedelta(minutes=15)
    return stamps


def test_bars_from_lower_15min_builds_continuous_60min_day() -> None:
    """15 分钟按连续交易分钟拼 60 分钟：10:00、11:15、14:15、15:00。"""
    stamps = _day_15min_stamps()
    lower = _bars(stamps)
    built = bars_from_lower_bars(lower, "60", 15, symbol="lh2701")
    assert built is not None
    assert list(built.index.strftime("%H:%M")) == ["10:00", "11:15", "14:15", "15:00"]
    assert [int(v) for v in built["minute_count"]] == [60, 60, 60, 45]
    assert float(built["volume"].iloc[0]) == 40.0
    # 09:15、09:30、09:45、10:00 四根 15 分钟的合并结果
    first = lower.loc[pd.Timestamp("2026-12-30 09:15") : pd.Timestamp("2026-12-30 10:00")]
    assert float(built["open"].iloc[0]) == float(first["open"].iloc[0])
    assert float(built["high"].iloc[0]) == float(first["high"].max())
    assert float(built["low"].iloc[0]) == float(first["low"].min())
    assert float(built["close"].iloc[0]) == float(first["close"].iloc[-1])


def test_bars_from_lower_15min_builds_silver_night_tail() -> None:
    """夜盘 15 分钟拼 60 分钟：00:00、01:00、02:00 后仍有 02:30 尾桶。"""
    night_stamps = pd.date_range("2026-11-20 21:00", "2026-11-21 02:30", freq="15min")[1:]
    lower = _bars([s.strftime("%Y-%m-%d %H:%M") for s in night_stamps])
    built = bars_from_lower_bars(lower, "60", 15, symbol="ag2702")
    assert built is not None
    assert list(built.index.strftime("%H:%M")) == [
        "22:00",
        "23:00",
        "00:00",
        "01:00",
        "02:00",
        "02:30",
    ]
    assert [int(v) for v in built["minute_count"]] == [60, 60, 60, 60, 60, 30]


def test_local_history_repairs_tq_60min_from_local_15min(tmp_path: Path) -> None:
    """本地 60 分钟是墙上整点、本地 15 分钟完整时，60 分钟应重拼成右标签。"""
    cache_dir = tmp_path / "klines"
    store = BarStore(cache_dir / "market.sqlite")
    lower = _bars(_day_15min_stamps())
    store.upsert("au2702@tq", "15", lower)
    # 天勤原生 60 分钟墙上整点：保留 10:00/15:00，其余是和连续交易时间对不上的错位戳。
    native = _bars(
        [
            "2026-12-30 10:00",
            "2026-12-30 11:00",
            "2026-12-30 12:00",
            "2026-12-30 14:00",
            "2026-12-30 15:00",
        ]
    )
    store.upsert("au2702@tq", "60", native)
    cfg = {
        "_project_root": str(tmp_path),
        "data": {"source": "tq", "cache_dir": "klines"},
    }
    provider = KlineProvider(cfg)
    repaired = provider.local_history("au2702", "60")
    assert repaired is not None
    assert list(repaired.index.strftime("%H:%M")) == ["10:00", "11:15", "14:15", "15:00"]
    assert float(repaired.loc[pd.Timestamp("2026-12-30 11:15"), "close"]) == float(
        lower.loc[pd.Timestamp("2026-12-30 11:15"), "close"]
    )


def test_force_download_bypasses_local_coverage_shortcut(
    tmp_path: Path, monkeypatch
) -> None:
    """网络补全要真的去网上拉，不能因为本地日期跨度覆盖就直接返回本地。"""
    cache_dir = tmp_path / "klines"
    store = BarStore(cache_dir / "market.sqlite")
    local = _bars(
        ["2026-12-29 09:00", "2026-12-29 10:00", "2026-12-30 09:00", "2026-12-30 10:00"]
    )
    store.upsert("fu2703@tq", "60", local)
    cfg = {
        "_project_root": str(tmp_path),
        "data": {"source": "tq", "cache_dir": "klines"},
    }
    provider = KlineProvider(cfg)
    calls: list[str] = []

    def fake_fetch_tq(symbol: str, period: str, *, limit: int = 200) -> pd.DataFrame:
        calls.append(symbol)
        return local.copy()

    monkeypatch.setattr(provider, "_fetch_tq", fake_fetch_tq)
    normal = provider.fetch(
        "fu2703",
        "60",
        keep_history=True,
        start="2026-12-29 09:00:00",
        end="2026-12-30 23:59:59",
    )
    assert len(normal) == 4
    assert calls == [], "本地日期覆盖且非强制时不该下载"
    forced = provider.fetch(
        "fu2703",
        "60",
        keep_history=True,
        start="2026-12-29 09:00:00",
        end="2026-12-30 23:59:59",
        force_download=True,
    )
    assert len(forced) >= 4
    assert calls == ["fu2703"]


def test_remote_backfill_for_tq_60_also_pulls_15min(
    tmp_path: Path, monkeypatch
) -> None:
    """天勤 60 分钟网络补全应先拉 15 分钟，避免直接拿墙上整点填不进槽位。"""
    from src.data.chart_backfill import default_history_sources

    cfg = {
        "_project_root": str(tmp_path),
        "data": {"source": "tq", "cache_dir": "klines"},
    }
    calls: list[tuple[str, bool]] = []

    def fake_fetch(
        self,
        symbol: str,
        period: str | None = None,
        *,
        keep_history: bool = False,
        start: str | None = None,
        end: str | None = None,
        force_download: bool = False,
        max_bars: int | None = None,
    ) -> pd.DataFrame:
        calls.append((str(period), bool(force_download)))
        return _bars(["2026-12-30 10:00", "2026-12-30 11:15"])

    monkeypatch.setattr(KlineProvider, "fetch", fake_fetch)
    sources = default_history_sources(cfg, include_tick=False, include_remote=True)
    remote = [source for source in sources if source.name == "remote"][0]
    out = remote.loader(
        "au2702",
        "60",
        pd.Timestamp("2026-12-30 09:00"),
        pd.Timestamp("2026-12-30 15:00"),
    )
    assert out is not None and len(out) == 2
    assert calls == [("15", True), ("60", True)]
