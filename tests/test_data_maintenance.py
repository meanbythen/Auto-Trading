"""数据维护：统一入库时区、本地库存概览、按保留期清理。"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from src.data.bar_store import BarStore, RawBarStore
from src.data.inventory import (
    kline_storage_overview,
    preview_retention_purge,
    purge_before,
    retention_cutoff,
)
from src.timeutil import to_db_index, to_db_time, to_db_timestamp


def _frame(times: list[object], close: float = 100.0) -> pd.DataFrame:
    index = pd.DatetimeIndex(times)
    n = len(index)
    return pd.DataFrame(
        {
            "open": [close] * n,
            "high": [close + 1] * n,
            "low": [close - 1] * n,
            "close": [close] * n,
            "volume": [10.0] * n,
        },
        index=index,
    )


def _seed(root: Path) -> tuple[BarStore, RawBarStore]:
    cache = root / "data" / "klines"
    clean = BarStore(cache / "market.sqlite")
    raw = RawBarStore(cache / "raw.sqlite")
    frame = _frame(["2026-01-01 09:00:00", "2026-01-01 09:05:00", "2026-01-01 09:10:00"])
    clean.upsert("fu2701", "5", frame)
    raw.upsert("fu2701@tq", "5", "tq", frame)
    return clean, raw


def test_to_db_time_converts_aware_and_keeps_naive() -> None:
    assert to_db_time(datetime(2026, 1, 1, 9, 5)) == datetime(2026, 1, 1, 9, 5)

    aware = datetime(2026, 1, 1, 1, 0, tzinfo=timezone.utc)
    assert to_db_time(aware) == datetime(2026, 1, 1, 9, 0)


def test_to_db_index_and_timestamp_convert_aware_values() -> None:
    index = pd.DatetimeIndex([pd.Timestamp("2026-01-01 01:00", tz="UTC")])
    out = to_db_index(index)
    assert out.tz is None
    assert out[0] == pd.Timestamp("2026-01-01 09:00")

    stamp = pd.Timestamp("2026-01-01 01:00", tz="UTC")
    assert to_db_timestamp(stamp) == pd.Timestamp("2026-01-01 09:00")


def test_bar_store_normalizes_aware_index_on_write(tmp_path) -> None:
    store = BarStore(tmp_path / "market.sqlite")
    frame = _frame([pd.Timestamp("2026-01-01 01:00", tz="UTC")])

    store.upsert("fu2701", "5", frame)

    rows = store.load("fu2701", "5")
    assert rows is not None
    assert str(rows.index[0]) == "2026-01-01 09:00:00"


def test_overview_reports_groups_bars_and_size(tmp_path) -> None:
    _seed(tmp_path)

    book = kline_storage_overview(tmp_path)

    assert book["clean"]["groups"] == 1
    assert book["clean"]["bars"] == 3
    assert book["raw"]["groups"] == 1
    assert book["raw"]["bars"] == 3
    assert book["groups"] == 2
    assert book["bars"] == 6
    assert book["total_bytes"] > 0


def test_retention_cutoff_and_invalid_days() -> None:
    now = datetime(2026, 1, 10, 12, 0)
    assert retention_cutoff(2, now=now) == "2026-01-08 12:00:00"
    with pytest.raises(ValueError, match="不能为负"):
        retention_cutoff(-1, now=now)


def test_preview_does_not_delete_and_apply_purges_old_rows(tmp_path) -> None:
    clean, raw = _seed(tmp_path)
    cutoff = "2026-01-01 09:05:00"

    preview = preview_retention_purge(tmp_path, cutoff)
    assert preview["clean_n"] == 2
    assert preview["raw_n"] == 2

    dry = purge_before(tmp_path, cutoff)
    assert dry["applied"] is False
    assert dry["deleted"] == 0
    assert clean.count("fu2701", "5") == 3

    done = purge_before(tmp_path, cutoff, apply=True)
    assert done["applied"] is True
    assert done["deleted"] == 4
    assert clean.count("fu2701", "5") == 1
    assert raw.count("fu2701@tq", "5", "tq") == 1
    left = clean.load("fu2701", "5")
    assert left is not None
    assert str(left.index[0]) == "2026-01-01 09:10:00"


def test_retention_layers_can_target_one_store(tmp_path) -> None:
    _seed(tmp_path)

    preview = preview_retention_purge(tmp_path, "2026-01-01 09:05:00", layers="raw")

    assert preview["clean_n"] == 0
    assert preview["raw_n"] == 2


def test_future_cutoff_is_rejected(tmp_path) -> None:
    _seed(tmp_path)
    with pytest.raises(ValueError, match="不能晚于现在"):
        preview_retention_purge(tmp_path, "2999-01-01 00:00:00")
