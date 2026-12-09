"""K 线进程内缓存上限：默认、配置套用与挤出。"""

from __future__ import annotations

import pandas as pd

from src.data.kline import (
    clear_fetch_cache,
    configure_fetch_cache,
    apply_fetch_cache_from_cfg,
    fetch_cache_info,
    _fetch_cache_put,
)


def setup_function() -> None:
    clear_fetch_cache()
    configure_fetch_cache(max_entries=32, max_mb=256)


def teardown_function() -> None:
    clear_fetch_cache()
    configure_fetch_cache(max_entries=32, max_mb=256)


def test_default_limits_are_32_and_256() -> None:
    info = fetch_cache_info()
    assert info["max_entries"] == 32
    assert info["max_bytes"] == 256 * 1024 * 1024


def test_apply_from_cfg_and_evict_by_entries() -> None:
    apply_fetch_cache_from_cfg(
        {"runtime": {"fetch_cache_max_entries": 2, "fetch_cache_max_mb": 256}}
    )
    info = fetch_cache_info()
    assert info["max_entries"] == 2

    for i in range(3):
        frame = pd.DataFrame({"close": [float(i), float(i) + 1.0]})
        _fetch_cache_put(("k", i), frame)
    info2 = fetch_cache_info()
    assert info2["entries"] == 2


def test_configure_rejects_oversized_single_frame() -> None:
    configure_fetch_cache(max_entries=8, max_mb=1)  # 1MB 上限
    # 造一张明显超过 1MB 的表（deep 字符串列）
    frame = pd.DataFrame({"x": ["x" * 2000] * 800})
    _fetch_cache_put(("big",), frame)
    assert fetch_cache_info()["entries"] == 0
