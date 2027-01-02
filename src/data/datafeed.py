"""
数据馈送抽象层。

所有行情获取通道（天勤 / 新浪 / Tick 合成 / 同花顺图 / CSV / 演示）都继承 ``BaseDatafeed``。
上层调用方（策略、回测引擎、runner）只依赖 ``fetch()`` / ``latest_price()``，不关心底层是哪家。

当前 ``KlineProvider`` 是完整实现（含缓存、存储、多源回退链）。以后接 Tushare Pro、Akshare、Wind、
Ricequant 新数据源时，新建一个 ``XxxDatafeed(BaseDatafeed)`` 即可，不用改 ``KlineProvider``。

DatafeedRouter 负责多源按顺序回退，替代以前 KlineProvider._try_fallback() 里的递归构造。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import pandas as pd


@dataclass(frozen=True)
class DatafeedResult:
    """统一的取数返回载体（内部路由用，上层调用方不直接依赖）。"""

    frame: pd.DataFrame | None
    source: str
    from_cache: bool = False
    fallback_from: str = ""
    fallback_reason: str = ""
    allow_entry: bool = True
    error: str = ""
    attrs: dict[str, Any] = field(default_factory=dict)


class BaseDatafeed(ABC):
    """统一的 K 线获取抽象层。"""

    @abstractmethod
    def fetch(
        self,
        symbol: str,
        period: str | None = None,
        *,
        max_bars: int | None = None,
        keep_history: bool = False,
        start: str | None = None,
        end: str | None = None,
        force_download: bool = False,
    ) -> pd.DataFrame:
        """取 OHLCV K 线表。

        返回 DataFrame：open/high/low/close/volume/(oi) 列，索引为 datetime。
        失败时抛 ``RuntimeError``（由调用方决定是否回退到 Router 的下一个源）。
        """
        ...

    def latest_price(self, symbol: str) -> float:
        """最近成交价；取不到返回 0.0。默认实现返回 0。"""
        return 0.0


class DatafeedRouter:
    """按顺序尝试多个数据源，第一个成功的取数返回。

    替代 ``KlineProvider._try_fallback()`` 里递归构造 KlineProvider 的写法。
    主源挂了自动跳下一个，返回的 DataFrame 挂上 ``fallback_from`` / ``fallback_reason``
    attrs，上层可以追溯实际使用了哪家。
    """

    def __init__(self, sources: list[tuple[BaseDatafeed, str, bool]]) -> None:
        """
        Args:
            sources: [(datafeed, source_name, allow_entry), ...] 顺序列表。
                     第一个是主源，后面是备源。allow_entry=False 表示备源不允许开新仓。
        """
        self._sources = list(sources)
        assert self._sources, "DatafeedRouter 至少要有一个源"

    def fetch(
        self,
        symbol: str,
        period: str | None = None,
        *,
        max_bars: int | None = None,
        keep_history: bool = False,
        start: str | None = None,
        end: str | None = None,
        force_download: bool = False,
        fallback_from: str = "",
        fallback_reason: str = "",
    ) -> pd.DataFrame | None:
        """按顺序试，第一个成功的返回。全部失败返回 None（不是抛异常）。

        fallback_from / fallback_reason: 当 Router 被用作上层的 fallback 通道时，
        由上层明确传进「主源是谁、为什么要回退」。这样即使只配了一个 fallback 候选源，
        返回的 DataFrame 也能挂上完整的追溯 attrs。
        """
        from loguru import logger

        last_error = ""
        for idx, (datafeed, name, allow_entry) in enumerate(self._sources):
            try:
                frame = datafeed.fetch(
                    symbol,
                    period,
                    max_bars=max_bars,
                    keep_history=keep_history,
                    start=start,
                    end=end,
                    force_download=force_download,
                )
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)
                logger.debug("DatafeedRouter 跳过 {}: {}", name, exc)
                continue

            if frame is None or len(frame) == 0:
                last_error = f"{name} 返回空表"
                continue

            if idx == 0 and not fallback_from:
                return frame  # 主源成功，直接返回（Router 只是路由，不挂额外 attrs）

            # 备源成功，或 Router 被上层以 fallback_from 调用
            out = frame.copy()
            out.attrs["fallback_from"] = fallback_from or self._sources[0][1]
            # fallback_reason 优先级：上层明确传的 > Router 内部最后一个源的异常
            out.attrs["fallback_reason"] = fallback_reason or (last_error if idx > 0 else "")
            out.attrs["allow_entry"] = allow_entry
            out.attrs["source"] = name
            if idx > 0 or fallback_from:
                logger.warning(
                    "主源 {} 失败（{}），DatafeedRouter 回退 {}：{} 根，允许开仓={}",
                    fallback_from or self._sources[0][1],
                    fallback_reason or last_error,
                    name,
                    len(out),
                    allow_entry,
                )
            return out

        logger.warning("DatafeedRouter 所有 {} 个源都没连上: {}", len(self._sources), last_error)
        return None
