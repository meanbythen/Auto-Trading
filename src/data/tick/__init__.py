"""天勤 tick 数据层：采集、清洗、入库、合成 K 线、历史下载。"""

from __future__ import annotations

from .bar_generator import BarGenerator

__all__ = ["BarGenerator"]
