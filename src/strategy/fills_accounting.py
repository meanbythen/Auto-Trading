"""
兼容别名：历史代码写成 fills_accounting，实现在 fill_accounting。

功能：让各引擎的 `from src.strategy.fills_accounting import …` 能找到模块。
原理：真正逻辑只维护一份；这里原样再导出，避免改漏某一处导入后成交记账静默失败。
"""

from __future__ import annotations

from src.strategy.fill_accounting import (  # noqa: F401 — 兼容再导出
    Side,
    apply_open_lots,
    atr_from_bars,
    book_open_fill,
    resolve_stop_after_fill,
    stop_direction_violated,
)

__all__ = [
    "Side",
    "apply_open_lots",
    "atr_from_bars",
    "book_open_fill",
    "resolve_stop_after_fill",
    "stop_direction_violated",
]
