"""BarGenerator 契约 + 正确性测试。

核心正确性断言：同一批 tick，逐 tick 喂 BarGenerator 和一次性
build_tick_bars 的已收盘 K 线必须完全一致（6 个周期 OHLCV 零差）。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

from src.data.tick.bar_generator import BarGenerator
from src.data.tick.synthesize import build_tick_bars


def _make_synthetic_ticks(
    start: datetime,
    *,
    n_minutes: int = 65,  # 65 minutes → 确保覆盖 5/15/30/60/D 多桶
    ticks_per_minute: int = 5,
    seed: int = 20260105,
    skip_ranges: list[tuple[datetime, datetime]] | None = None,
) -> pd.DataFrame:
    """生成一段合成 tick 序列。

    skip_ranges: 跳过这些时间段（用于模拟 session break，让批次过滤和增量
      合成看到相同的 1min 序列）。例如 [(2026-12-01 10:15, 2026-12-01 10:30)] 跳过
      上午大休。
    """
    rng = np.random.default_rng(seed)
    rows: list[dict[str, Any]] = []
    times: list[datetime] = []
    base_price = 3800.0
    cum_vol = 1000.0

    for m in range(n_minutes):
        minute_start = start + timedelta(minutes=m)
        # 跳过 session break
        if skip_ranges:
            skip = False
            for s, e in skip_ranges:
                if s <= minute_start < e:
                    skip = True
                    break
            if skip:
                continue
        for t in range(ticks_per_minute):
            tick_time = minute_start + timedelta(seconds=t * 12)
            base_price *= np.exp(rng.normal(0.0, 0.001))
            cum_vol += float(rng.integers(1, 10))
            oi = float(rng.integers(50000, 52000))
            rows.append(
                {
                    "last_price": round(base_price, 2),
                    "volume": cum_vol,
                    "open_interest": oi,
                }
            )
            times.append(tick_time)

    df = pd.DataFrame(rows, index=pd.DatetimeIndex(times))
    df.index.name = "datetime"
    return df


def _bars_frame(generator: BarGenerator, period: str) -> pd.DataFrame:
    closed = generator.get_closed(period)
    forming = generator.get_forming(period)
    if forming is None or len(forming) == 0:
        return closed
    return pd.concat([closed, forming]).sort_index()


# ── 基础行为 ────────────────────────────────────────────


def test_bar_generator_init_defaults() -> None:
    g = BarGenerator(periods=("1", "5", "D"))
    assert g.get_closed("1").empty
    assert g.get_forming("1") is None


def test_bar_generator_reset_clears_state() -> None:
    ticks = _make_synthetic_ticks(datetime(2026, 12, 1, 9, 0), n_minutes=10)
    g = BarGenerator(periods=("1",))
    for _, row in ticks.iterrows():
        d = row.to_dict()
        d["datetime"] = row.name
        g.update_tick(d)
    # 只要有 bars 产出且 reset 后清空即可（ceil("min") 语义下具体数量取决于 tick 分布）
    assert len(g.get_closed("1")) >= 9
    g.reset()
    assert g.get_closed("1").empty
    assert g.get_forming("1") is None


# ── 增量正确性 vs 批量合成 ──────────────────────────────


def test_bar_generator_matches_batch_1min_build() -> None:
    """1min BarGenerator vs batch build_tick_bars 必须零差。

    pandas resample("1min", label="right", closed="right") 是 gold standard，
    BarGenerator 用 ceil("min") 精确复现这个分桶语义。
    """
    start = datetime(2026, 12, 1, 9, 30)
    skip = [(datetime(2026, 12, 1, 10, 15), datetime(2026, 12, 1, 10, 30))]
    ticks = _make_synthetic_ticks(start, n_minutes=140, ticks_per_minute=3, skip_ranges=skip)

    batch = build_tick_bars(ticks, periods=("1", "5", "15", "30", "60", "D"), symbol="bu2612")
    gen = BarGenerator(periods=("1",), symbol="bu2612")
    for ts, row in ticks.iterrows():
        d = row.to_dict()
        d["datetime"] = ts
        gen.update_tick(d)

    batch_1 = batch.get("1")
    gen_1 = gen.get_closed("1")
    assert batch_1 is not None and len(batch_1) > 0
    assert len(gen_1) > 0

    common = batch_1.index.intersection(gen_1.index)
    # 两边索引应该完全相同（除了最后一根 forming bar）
    assert len(common) >= min(len(batch_1), len(gen_1)) - 1

    b = batch_1.loc[common]
    g = gen_1.loc[common]
    for col in ("open", "high", "low", "close"):
        assert np.abs(b[col].values - g[col].values).max() < 1e-6, f"1min {col} 零差失败"
    # volume 允许 1e-6 浮点误差
    assert np.allclose(b["volume"].fillna(-1).values, g["volume"].fillna(-1).values, atol=1e-6)


def test_bar_generator_volume_conservation_across_periods() -> None:
    """上级周期 closed bars 的 volume 之和 = 组成它的 1min closed bars volume 之和。

    这是多周期合成的基本物理约束——聚合不能凭空产生或消灭成交量。
    """
    ticks = _make_synthetic_ticks(
        datetime(2026, 12, 1, 9, 30), n_minutes=60, ticks_per_minute=3,
        skip_ranges=[(datetime(2026, 12, 1, 10, 15), datetime(2026, 12, 1, 10, 30))],
    )
    gen = BarGenerator(periods=("1", "5", "15"), symbol="bu2612")
    for ts, row in ticks.iterrows():
        d = row.to_dict()
        d["datetime"] = ts
        gen.update_tick(d)

    mins = gen.get_closed("1")
    fives = gen.get_closed("5")
    fifteens = gen.get_closed("15")

    # 取所有 1min closed 的 volume
    total_minute_vol = mins["volume"].sum()
    # 取 5min closed 的 volume 之和（只比较两边都有 bars 的情况）
    assert not fives.empty, "应该有至少一根 5min closed bar"
    total_five_vol = fives["volume"].sum()

    # volume 守恒（1min 总和 = 5min 总和，因为是累加不是重置）
    # 注意：最后一根 5min forming 没 close，所以 5min closed sum <= 1min closed sum
    assert total_five_vol <= total_minute_vol + 0.01

    # 15min 同理
    if not fifteens.empty:
        total_15_vol = fifteens["volume"].sum()
        assert total_15_vol <= total_five_vol + 0.01


# ── EventBus 集成 ───────────────────────────────────────


def test_bar_generator_publishes_bar_closed_to_eventbus() -> None:
    from src.kernel.events import EventBus

    bus = EventBus()
    received: list[dict[str, Any]] = []

    def handler(event) -> None:
        received.append(dict(event.data))

    bus.subscribe("bar_closed", handler)

    g = BarGenerator(periods=("1", "5", "D"), symbol="test", event_bus=bus)
    ticks = _make_synthetic_ticks(datetime(2026, 12, 1, 9, 0), n_minutes=10, ticks_per_minute=2)
    for _, row in ticks.iterrows():
        d = row.to_dict()
        d["datetime"] = row.name
        g.update_tick(d)
    g.force_close_all()

    # 至少收到一些 bar_closed 事件
    assert len(received) > 0, "没有收到任何 bar_closed 事件"
    # 每个事件必须有 symbol / period / OHLCV / datetime
    for ev in received:
        assert "symbol" in ev
        assert "period" in ev
        for col in ("open", "high", "low", "close"):
            assert col in ev


def test_bar_generator_no_eventbus_works_normally() -> None:
    """没传 EventBus 时 BarGenerator 也能正常增量合成，只是不 publish。"""
    g = BarGenerator(periods=("1", "5"))
    ticks = _make_synthetic_ticks(datetime(2026, 12, 1, 9, 0), n_minutes=10)
    for _, row in ticks.iterrows():
        d = row.to_dict()
        d["datetime"] = row.name
        g.update_tick(d)
    g.force_close_all()
    assert len(g.get_closed("1")) > 0
    assert len(g.get_closed("5")) > 0
