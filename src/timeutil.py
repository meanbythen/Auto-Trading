"""统一入库时间。

库里的 K 线时间戳约定为「上海本地墙钟、不带时区」，例如 2026-01-05 09:05:00。
带时区的时间先换算到上海，再去掉时区；不带时区的按本地墙钟原样保留。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

DB_TIMEZONE = ZoneInfo("Asia/Shanghai")


def to_db_time(value: datetime | pd.Timestamp) -> datetime:
    """把单个时间收成上海墙钟、无时区的 datetime。"""
    stamp = pd.Timestamp(value)
    if pd.isna(stamp):
        raise ValueError("时间不能是 NaT")
    if stamp.tzinfo is None:
        return stamp.to_pydatetime()
    return stamp.tz_convert(DB_TIMEZONE).tz_localize(None).to_pydatetime()


def to_db_timestamp(value: datetime | pd.Timestamp) -> pd.Timestamp:
    """把单个时间收成上海墙钟、无时区的 Timestamp。"""
    return pd.Timestamp(to_db_time(value))


def to_db_index(value: Any) -> pd.DatetimeIndex:
    """把一组时间收成上海墙钟、无时区的 DatetimeIndex。"""
    index = pd.DatetimeIndex(pd.to_datetime(value))
    if index.tz is not None:
        index = index.tz_convert(DB_TIMEZONE).tz_localize(None)
    return index
