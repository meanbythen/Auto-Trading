"""单次回测延迟与指标性能 profiling."""

from __future__ import annotations

import statistics
import sys
import time
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.backtest.engine import run_backtest  # noqa: E402
from src.indicators.basic import rsi  # noqa: E402
from src.indicators.channel import bollinger_bands, donchian_channel, keltner_channel  # noqa: E402
from src.indicators.trend import adx, plus_di, minus_di  # noqa: E402


def _load_local_bars(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, parse_dates=["datetime"])
    df = df.rename(columns={"datetime": "open_time"}).set_index("open_time")
    # 确保列顺序
    return df[["open", "high", "low", "close", "volume"]]


def _minimal_cfg() -> dict:
    """足以跑 run_backtest 的最小配置。"""
    return {
        "_project_root": str(ROOT),
        "strategy": {
            "engine": "dual_ma",
            "timeframe": "15",
            "trail_timeframe": "15",
            "symbols": ["bu2612"],
            "dual_ma": {
                "short_period": 20,
                "long_period": 60,
                "atr_period": 14,
                "atr_stop_mult": 2.0,
                "reverse_on_cross": True,
                "filter_enabled": False,
            },
            "flatten_at_close": True,
            "stop_mode": "close",
            "generic_stop": {"kind": "off"},
        },
        "trade": {
            "symbol": "bu2612",
            "executor": "sim",
        },
        "backtest": {
            "max_bars": 2000,
            "warmup": 60,
            "fill_on_next_open": True,
            "slippage_ticks": 1.0,
            "liquidity": {
                "block_limit_locked": False,
                "max_volume_pct": 0,
                "entry_timeout_bars": 3,
            },
        },
        "risk": {
            "capital": 1_000_000,
            "sizing_mode": "fixed",
            "fixed_volume": 1,
            "contracts": {"bu": {"multiplier": 10, "name": "沥青", "margin": 0}},
        },
        "evaluation": {"enabled": False},
        "data": {"source": "tq", "cache_dir": "data/klines", "min_bars": 80},
    }


def profile_indicators(df: pd.DataFrame, n_loop: int = 500) -> None:
    """单独测一遍 indicator 耗时（23000 bar 级别的序列）。"""

    print(f"\n=== Indicator benchmark ({len(df)} bars, {n_loop} loops per call) ===")
    h, l, c, v = df["high"], df["low"], df["close"], df["volume"]

    # 单次 23000 bar 的指标：先 warmup 100 次再计时
    def bench(name: str, fn, args, loops=n_loop):
        # warmup
        for _ in range(100):
            fn(*args)
        t0 = time.perf_counter()
        for _ in range(loops):
            fn(*args)
        dt_ms = (time.perf_counter() - t0) / loops * 1000
        print(f"  {name:28s} {dt_ms:7.3f} ms / call")

    bench("rsi(14)", lambda h_: rsi(c, 14), (c,))
    bench("bollinger_bands(20)", lambda _: bollinger_bands(c, 20), (None,))
    bench("donchian_channel(20)", lambda _: donchian_channel(h, l, 20), (None,))
    bench("keltner_channel(20,10)", lambda _: keltner_channel(h, l, c, 20, 10), (None,))
    bench("adx(14)", lambda _: adx(h, l, c, 14), (None,))
    bench("plus_di / minus_di", lambda _: (plus_di(h, l, c, 14), minus_di(h, l, c, 14)), (None,))


def main() -> None:
    # 合并所有本地 bu*15m CSV（主力连续跨段拼接）
    klines_dir = ROOT / "data" / "klines"
    bu_15m = sorted(klines_dir.glob("bu*15m*.csv"))
    if not bu_15m:
        print("No local bu*15m klines found; abort.")
        sys.exit(1)
    frames = []
    for p in bu_15m:
        try:
            frames.append(_load_local_bars(p))
        except Exception as e:  # noqa: BLE001
            print(f"  skip {p.name}: {e}")
    bars_df = pd.concat(frames).sort_index()
    bars_df = bars_df[~bars_df.index.duplicated(keep="last")]

    print(f"Total signal bars: {len(bars_df)}")
    print(f"Warmup 60 → 实际循环约 {max(0, len(bars_df) - 60)} 根")

    # 指标单独 benchmark（TA-Lib 向量化很快，小 loops 足够）
    profile_indicators(bars_df, n_loop=30)

    # ── 单次 run_backtest timing（100 次，取 p50/p95） ──
    print("\n=== run_backtest latency (warmup 3 + measure 100) ===")
    cfg = _minimal_cfg()

    # warmup 两次，让所有模块、缓存都就绪
    run_backtest(cfg, symbol="bu2612", bars_signal=bars_df)
    run_backtest(cfg, symbol="bu2612", bars_signal=bars_df)

    # 降低 INFO 日志噪声
    from loguru import logger
    logger.remove()
    logger.add(sys.stderr, level="ERROR")

    samples: list[float] = []
    total_bars_used = 0
    n_loops = 10
    for i in range(n_loops):
        t0 = time.perf_counter()
        result = run_backtest(cfg, symbol="bu2612", bars_signal=bars_df)
        dt = time.perf_counter() - t0
        samples.append(dt)
        total_bars_used = result.bars
        print(f"  run {i+1:2d}/{n_loops}: {dt*1000:7.0f} ms", flush=True)

    samples.sort()
    n = len(samples)
    p50 = samples[int(n * 0.50)]
    p90 = samples[int(n * 0.90)]
    p95 = samples[int(n * 0.95)]
    p99 = samples[int(n * 0.99)]

    print(f"  bars={total_bars_used} loops={n_loops}")
    print(f"  p50 = {p50*1000:.1f} ms")
    print(f"  p90 = {p90*1000:.1f} ms")
    print(f"  p95 = {p95*1000:.1f} ms")
    print(f"  p99 = {p99*1000:.1f} ms")
    print(f"  mean = {statistics.mean(samples)*1000:.1f} ms  min={min(samples)*1000:.1f}  max={max(samples)*1000:.1f}")

    # ── 估算 30min / 1hr 组合数 ──
    # max_workers = min(os.cpu_count(), 8)；保守取 6
    import os
    cpu = os.cpu_count() or 4
    workers = min(cpu, 8)
    per_sec_single = 1.0 / p50 if p50 > 0 else 0
    per_sec_parallel = per_sec_single * workers * 0.85  # Pool 调度开销 15%
    for label, minutes in [("30min", 30), ("1hr", 60)]:
        total = per_sec_parallel * minutes * 60
        print(f"  → 估算 {label} (workers={workers}, p50={p50*1000:.0f} ms): {total:,.0f} 组合")


if __name__ == "__main__":
    main()
