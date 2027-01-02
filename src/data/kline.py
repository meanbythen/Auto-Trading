"""
K线数据获取
功能：拉取沥青(bu)、玉米(c) 的 5/15 分钟K线，供策略计算 Pinbar/SAR。
原理：优先用 akshare 新浪分钟线；失败则读本地 CSV / 生成演示数据，保证程序能跑通。

注意：你未开通程序化时，这里的数据只用于「算信号」；真正下单仍走同花顺 GUI 或模拟。
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import requests
from loguru import logger

from src.data.bar_store import (
    BarStore,
    RawBarStore,
    aligned_bars,
    merge_local_and_download,
    rows_needing_write,
)
from src.data.datafeed import BaseDatafeed, DatafeedRouter
from src.data.periods import (
    bars_from_lower_bars,
    bars_from_minutes,
    cache_tag,
    canonical_period,
    canonicalize_ohlc,
    csv_skip_marker,
    drop_forming_bar,
    minute_base,
    overlay_minute_bars,
    period_label,
    resample_ohlc,
    stale_after_minutes,
    trading_minutes_between,
)
from src.data.tq_source import session_open_minutes
from src.utils.config_loader import load_secrets


def _rebuildable_minute_period(period: str) -> bool:
    """5 分钟及以上的分钟周期，都可以用 1 分钟按交易时段重拼。"""
    code = canonical_period(period)
    return str(code).isdigit() and int(code) >= 5


# 实盘扫描和回测会同时来拉同一份行情。排队拉，避免两路请求缠在一起后其中一路永远不返回。
_FETCH_LOCK = threading.Lock()
# 连接最多等 5 秒，读数据最多等 20 秒。到点就失败，回测改用本地缓存，不再停在「请稍候」。
_HTTP_TIMEOUT = (5, 20)

# ---------------------------------------------------------------------------
# K线解析缓存
#
# 交叉测试、换月回测、参数扰动会反复要同一段历史：策略不同、起点终点不同，但读的
# 是同一个库、同一份K线。每读一次都要开库、查表、再把 1 分钟拼成 5/15 分钟，很贵。
# 读出来的整张表按「库目录 + 来源 + 合约 + 周期 + 起止」进程内留一份，下次直接拷走。
# 只缓存 keep_history=True（回测、优选）的结果；实盘扫描要最新一根，不能吃旧表。
# 钥匙里带库文件时间戳：别的进程补了新K线，或本地库被重写，旧表自动作废。
# ---------------------------------------------------------------------------
# 默认上限：张数偏紧时交叉测试容易挤掉；内存按当前表体积还很宽裕。
# 可经 runtime.fetch_cache_max_entries / fetch_cache_max_mb 或 configure_fetch_cache 改。
_FETCH_CACHE_MAX_ENTRIES = 32
_FETCH_CACHE_MAX_BYTES = 256 * 1024 * 1024
_FETCH_CACHE: OrderedDict[tuple, pd.DataFrame] = OrderedDict()
_FETCH_CACHE_BYTES = 0
_FETCH_CACHE_LOCK = threading.Lock()


def configure_fetch_cache(
    *,
    max_entries: int | None = None,
    max_mb: float | None = None,
) -> None:
    """调整进程内 K 线解析缓存上限；立刻按新上限挤掉最久未用的表。"""
    global _FETCH_CACHE_MAX_ENTRIES, _FETCH_CACHE_MAX_BYTES, _FETCH_CACHE_BYTES
    with _FETCH_CACHE_LOCK:
        if max_entries is not None:
            _FETCH_CACHE_MAX_ENTRIES = max(1, int(max_entries))
        if max_mb is not None:
            _FETCH_CACHE_MAX_BYTES = max(1, int(float(max_mb) * 1024 * 1024))
        while _FETCH_CACHE and (
            len(_FETCH_CACHE) > _FETCH_CACHE_MAX_ENTRIES
            or _FETCH_CACHE_BYTES > _FETCH_CACHE_MAX_BYTES
        ):
            _old_key, dropped = _FETCH_CACHE.popitem(last=False)
            _FETCH_CACHE_BYTES -= _frame_bytes(dropped)
            if _FETCH_CACHE_BYTES < 0:
                _FETCH_CACHE_BYTES = 0


def apply_fetch_cache_from_cfg(cfg: dict[str, Any] | None) -> None:
    """从配置 runtime 段套用缓存上限；缺键保持当前值。"""
    runtime = (cfg or {}).get("runtime") if isinstance(cfg, dict) else None
    if not isinstance(runtime, dict):
        return
    entries = runtime.get("fetch_cache_max_entries")
    mb = runtime.get("fetch_cache_max_mb")
    kwargs: dict[str, Any] = {}
    if entries is not None:
        try:
            kwargs["max_entries"] = int(entries)
        except (TypeError, ValueError):
            pass
    if mb is not None:
        try:
            kwargs["max_mb"] = float(mb)
        except (TypeError, ValueError):
            pass
    if kwargs:
        configure_fetch_cache(**kwargs)


def _frame_bytes(frame: pd.DataFrame) -> int:
    """一张表大概占多少内存，用来给缓存封顶。"""
    try:
        return int(frame.memory_usage(index=True, deep=True).sum())
    except Exception:  # noqa: BLE001
        return 0


def _files_stamp(paths: Iterable[Path]) -> tuple[tuple[int, int], ...]:
    """库文件的修改时间和大小。任何一个变了，缓存就作废。"""
    stamps: list[tuple[int, int]] = []
    for path in paths:
        try:
            info = os.stat(path)
            stamps.append((int(info.st_mtime_ns), int(info.st_size)))
        except OSError:
            stamps.append((0, 0))
    return tuple(stamps)


def clear_fetch_cache() -> None:
    """清空进程内的K线解析缓存。测试、换数据源排查时用。"""
    global _FETCH_CACHE_BYTES
    with _FETCH_CACHE_LOCK:
        _FETCH_CACHE.clear()
        _FETCH_CACHE_BYTES = 0


def fetch_cache_info() -> dict[str, Any]:
    """缓存概况：几张表、占多少字节。日志和排查用。"""
    with _FETCH_CACHE_LOCK:
        return {
            "entries": len(_FETCH_CACHE),
            "bytes": _FETCH_CACHE_BYTES,
            "max_entries": _FETCH_CACHE_MAX_ENTRIES,
            "max_bytes": _FETCH_CACHE_MAX_BYTES,
        }


def _fetch_cache_get(key: tuple) -> pd.DataFrame | None:
    """命中就拷一张出去。调用方后面删「正在走的那根」也不会改到缓存本体。"""
    with _FETCH_CACHE_LOCK:
        frame = _FETCH_CACHE.get(key)
        if frame is None:
            return None
        _FETCH_CACHE.move_to_end(key)
        return frame.copy()


def _fetch_cache_put(key: tuple, bars: pd.DataFrame) -> None:
    global _FETCH_CACHE_BYTES
    stored = bars.copy()
    size = _frame_bytes(stored)
    if size > _FETCH_CACHE_MAX_BYTES:
        return
    with _FETCH_CACHE_LOCK:
        old = _FETCH_CACHE.pop(key, None)
        if old is not None:
            _FETCH_CACHE_BYTES -= _frame_bytes(old)
        _FETCH_CACHE[key] = stored
        _FETCH_CACHE_BYTES += size
        # 先按张数，再按内存：任何一个超了，就从最久没用的开始丢。
        while _FETCH_CACHE and (
            len(_FETCH_CACHE) > _FETCH_CACHE_MAX_ENTRIES
            or _FETCH_CACHE_BYTES > _FETCH_CACHE_MAX_BYTES
        ):
            _old_key, dropped = _FETCH_CACHE.popitem(last=False)
            _FETCH_CACHE_BYTES -= _frame_bytes(dropped)


def bars_without_attrs(frame: pd.DataFrame | None) -> pd.DataFrame | None:
    """
    拼两张 K 线表之前，先清掉表上的备注。

    用 1 分钟拼 5 分钟时，备注里会记下「改过哪些时间」。那是一整段时间，不是一个是/否。
    pandas 拼表时会拿两段时间去比相不相等，白银夜盘这种很长的一段就会报
    「array is ambiguous」，历史回测直接失败。
    """
    if frame is None:
        return None
    out = frame
    extra = getattr(out, "attrs", None)
    if extra:
        out = out.copy()
        out.attrs = {}
    return out


def rebuilt_stamp_list(raw: Any) -> list:
    """把「1 分钟改过哪些时间」收成普通时间列表，不要留成一整段时间索引。"""
    if raw is None:
        return []
    try:
        return [pd.Timestamp(ts) for ts in raw]
    except (TypeError, ValueError):
        return []


def bars_age_minutes(
    df: pd.DataFrame | None,
    *,
    symbol: Any = "",
    period: str = "",
) -> float | None:
    """
    最后一根K线距离现在多少分钟；无法判断则返回 None。

    分钟周期传了 symbol 时按交易时段计龄，午休和收盘后不计入，
    避免 11:30 的K线在 13:30 被当成「过期 120 分钟」。日/周线仍按自然时间。
    """
    if df is None or len(df) == 0:
        return None
    try:
        last = pd.Timestamp(df.index[-1]).to_pydatetime()
        if last.tzinfo is not None:
            last = last.replace(tzinfo=None)
        now = datetime.now()
        if symbol and period and canonical_period(period) not in {"D", "W"}:
            return max(0.0, trading_minutes_between(last, now, symbol))
        return max(0.0, (now - last).total_seconds() / 60.0)
    except Exception:  # noqa: BLE001
        return None


def bar_gap_minutes(period: str, max_stale_minutes: float = 90.0) -> float:
    """连续缺几根K线算断流：默认两根，最少 10 分钟，且不超过过期阈值。"""
    canonical = canonical_period(period)
    if canonical in {"D", "W"}:
        return stale_after_minutes(canonical, max_stale_minutes)
    return max(10.0, min(stale_after_minutes(canonical, max_stale_minutes), 2.0 * int(canonical)))


def is_bar_gap(
    df: pd.DataFrame | None,
    period: str,
    *,
    symbol: Any = "",
    max_stale_minutes: float = 90.0,
) -> bool:
    """是否连续缺根：用交易年龄判断，正常休市不会误报。"""
    age = bars_age_minutes(df, symbol=symbol, period=period)
    return age is not None and age >= bar_gap_minutes(period, max_stale_minutes)


def is_bars_stale(
    df: pd.DataFrame | None,
    max_age_minutes: float,
    *,
    symbol: Any = "",
    period: str = "",
) -> bool:
    """K线是否过期（用于禁止用陈旧缓存开仓）；分钟周期按交易时段计龄。"""
    age = bars_age_minutes(df, symbol=symbol, period=period)
    if age is None:
        return True
    return age > float(max_age_minutes)


# 品种主连在新浪接口里常见写法（akshare futures_zh_minute_sina）
# 沥青=BU0，玉米=C0；也可直接填具体合约如 bu2505
DEFAULT_SYMBOL_MAP = {
    "bu": "BU0",
    "沥青": "BU0",
    "c": "C0",
    "玉米": "C0",
}


class KlineProvider(BaseDatafeed):
    """统一的 K 线提供者（BaseDatafeed 的完整实现）。"""

    def __init__(self, cfg: dict[str, Any] | None = None) -> None:
        if cfg is None:
            # 无参调用：自动从项目根加载 config.yaml。手册示例代码用 KlineProvider() 即可。
            try:
                from src.utils.config_assemble import load_runtime_config

                cfg = load_runtime_config()
            except Exception:  # noqa: BLE001
                cfg = {"_project_root": str(Path.cwd())}
        root = Path(cfg.get("_project_root", "."))
        self.root_dir = root
        data_cfg = cfg.get("data", {})
        self.cache_dir = root / data_cfg.get("cache_dir", "data/klines")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        # 历次下载都追加进这个库。新浪窗口往前滚动后，更早的K线仍留在这里。
        self.store = BarStore(self.cache_dir / "market.sqlite")
        # 接口原样另存一份，清洗后的仍在 market.sqlite。出了问题能对照网上原来长什么样。
        self.raw_store = RawBarStore(self.cache_dir / "raw.sqlite")
        from src.data.quote_check import DEFAULT_FALLBACK, DEFAULT_SOURCE, normalize_fallback, normalize_source

        # 主源天勤，备源新浪。ths 是同花顺图（只给回测）。tick 是本地 tick 合成（只给回测）。
        self.source = normalize_source(data_cfg.get("source", DEFAULT_SOURCE))
        # 天勤挂了以后只退到新浪；回退数据按新浪库存名保存，不写进 @tq。
        self.fallback_source = normalize_fallback(data_cfg.get("fallback_source", DEFAULT_FALLBACK))
        self.fallback_allow_entry = bool(data_cfg.get("fallback_allow_entry", True))
        tick_cfg = data_cfg.get("tick") or {}
        self.tick_bar_store = root / tick_cfg.get("bar_store", "data/klines/tick_bars.sqlite")
        self._cfg = cfg
        # 天勤要账号密码。账号写在配置里，密码优先环境变量，其次本地密钥文件。
        tq_cfg = data_cfg.get("tq") or {}
        secrets = load_secrets()
        self.tq_user = str(tq_cfg.get("user") or secrets.get("tq_user") or os.environ.get("TQ_USER") or "")
        self.tq_password = str(
            tq_cfg.get("password")
            or os.environ.get("TQ_PASSWORD")
            or secrets.get("tq_password")
            or ""
        )
        self.symbol_map = {**DEFAULT_SYMBOL_MAP, **(data_cfg.get("symbol_map") or {})}
        self.period = str(cfg.get("strategy", {}).get("timeframe", "5"))
        self.min_bars = int(data_cfg.get("min_bars", 80))
        # 实盘扫描默认只要较近一段；回测应另传更大的 max_bars，否则成交样本会极少
        self.live_max_bars = int(data_cfg.get("live_max_bars", 200))
        # 缓存K线过期阈值（分钟）：超时仍可平仓，但应禁止新开仓
        self.max_stale_minutes = float(data_cfg.get("max_stale_minutes", 90))
        # 同一次扫描里，5 分钟和 15 分钟都要用 1 分钟来拼，短时间只下载一次。
        self._minute_cache: tuple[str, float, pd.DataFrame] | None = None
        # 每个合约/周期保留最近一次下载或失败证据；成功时同一份也挂在 bars.attrs 上。
        self._market_health: dict[str, dict[str, Any]] = {}

    @staticmethod
    def _market_health_key(symbol: str, period: str) -> str:
        return f"{symbol.strip().lower()}|{canonical_period(period)}"

    def get_market_health(self, symbol: str, period: str) -> dict[str, Any]:
        """取最近一次行情健康记录；断流没有 K 线可挂 attrs 时也能查到。"""
        return dict(self._market_health.get(self._market_health_key(symbol, period), {}))

    def _fetch_cache_key(
        self,
        symbol: str,
        period: str,
        start: str | None,
        end: str | None,
    ) -> tuple:
        """解析缓存的钥匙。带库目录和文件时间戳，换库或补了新K线就自动失效。"""
        return (
            str(self.cache_dir.resolve()),
            self.source,
            self._stored_symbol(symbol),
            period,
            str(start or ""),
            str(end or ""),
            _files_stamp((self.store.path, self.raw_store.path, self.tick_bar_store)),
        )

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
        """获取 K 线，并记录来源、下载耗时、接收时间和最新 K 线年龄。

        force_download=True 只给「网络补全」用：即使本地日期跨度已覆盖，也要
        真的去网上拉一次，避免本地中间有缺槽时误以为已经齐了。
        """
        canonical = canonical_period(period or self.period)
        key = self._market_health_key(symbol, canonical)
        started_at = datetime.now().astimezone()
        started = time.perf_counter()
        cache_key: tuple | None = None
        try:
            # 回测、优选会反复要同一段历史，整张表读完就留在内存里。
            # 实盘扫描要的是最新一根，绝对不能吃旧表；强制补全也不吃旧表。
            bars: pd.DataFrame | None = None
            if keep_history and self.source != "demo" and not force_download:
                cache_key = self._fetch_cache_key(symbol, canonical, start, end)
                bars = _fetch_cache_get(cache_key)
            if bars is None:
                bars = self._fetch_impl(
                    symbol,
                    canonical,
                    max_bars=max_bars,
                    keep_history=keep_history,
                    start=start,
                    end=end,
                    force_download=force_download,
                )
                if cache_key is not None and bars is not None and len(bars) > 0:
                    # 读完再取一次钥匙：这次下载可能往库里补了新K线，时间戳已经变了。
                    _fetch_cache_put(
                        self._fetch_cache_key(symbol, canonical, start, end),
                        bars,
                    )
            else:
                bars.attrs["from_cache"] = True
        except Exception as exc:
            health = {
                "symbol": symbol,
                "period": canonical,
                "source": self.source,
                "status": "error",
                "fetch_started_at": started_at.isoformat(timespec="milliseconds"),
                "received_at": datetime.now().astimezone().isoformat(timespec="milliseconds"),
                "download_ms": round((time.perf_counter() - started) * 1000.0, 3),
                "latest_bar_time": "",
                "latest_bar_age_minutes": None,
                "from_cache": False,
                "stale": True,
                "synthetic": self.source == "demo",
                "error": str(exc),
            }
            self._market_health[key] = health
            raise

        age = bars_age_minutes(bars, symbol=symbol, period=str(canonical))
        stale_limit = stale_after_minutes(canonical, self.max_stale_minutes)
        from_cache = bool(bars.attrs.get("from_cache", False))
        error = str(bars.attrs.get("download_error", "") or "")
        fallback_from = str(bars.attrs.get("fallback_from", "") or "")
        actual_source = str(bars.attrs.get("source") or self.source)
        stale = bool(age is None or age > stale_limit)
        if fallback_from:
            status = "fallback"
        else:
            status = "stale" if stale else ("cache" if from_cache or error else "ok")
        health = {
            "symbol": symbol,
            "period": canonical,
            "source": actual_source,
            "configured_source": self.source,
            "fallback_from": fallback_from,
            "fallback_reason": str(bars.attrs.get("fallback_reason", "") or ""),
            "allow_entry": bool(bars.attrs.get("allow_entry", True)),
            "status": status,
            "fetch_started_at": started_at.isoformat(timespec="milliseconds"),
            "received_at": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "download_ms": round((time.perf_counter() - started) * 1000.0, 3),
            "latest_bar_time": str(bars.index[-1]) if len(bars) else "",
            "latest_bar_age_minutes": None if age is None else round(age, 3),
            "stale_limit_minutes": stale_limit,
            "from_cache": from_cache,
            "stale": stale,
            "synthetic": self.source == "demo",
            "error": error,
        }
        # 只写元数据，不换数据源、不改 K 线值。调用方可把这份证据带进信号和委托。
        bars.attrs["source"] = actual_source
        bars.attrs["bars_age_minutes"] = age
        bars.attrs["stale"] = stale
        bars.attrs["market_health"] = dict(health)
        self._market_health[key] = dict(health)
        return bars

    def _to_sina_symbol(self, symbol: str) -> str:
        """
        把配置里的品种名转成新浪分钟线代码。

        规则（重要）：
        - 写具体合约 bu2612 / BU2612 → 直接扫该合约（不再偷换成主连 BU0）
        - 只写品种 bu / c / 沥青 → 才用 symbol_map 映射到主连（如 BU0）
        - 期权没有新浪分钟线：主源是天勤时返回空串占位，主源是新浪时直接报错
        """
        from src.domain.options import is_option

        if is_option(symbol):
            if self.source == "akshare":
                raise RuntimeError(
                    "新浪没有商品/股指期权分钟线。期权请把行情主源改成天勤。"
                )
            return ""
        s = symbol.strip()
        key = s.lower()

        # 1) 完整键命中（可在 config 里写 bu2612: BU2612）
        if key in self.symbol_map:
            return str(self.symbol_map[key]).upper()
        if s in self.symbol_map:
            return str(self.symbol_map[s]).upper()

        # 2) 具体合约：字母+数字（如 bu2612、rb2510）→ 原样大写去拉行情
        alpha = "".join(ch for ch in key if ch.isalpha())
        digits = "".join(ch for ch in key if ch.isdigit())
        if alpha and digits:
            return f"{alpha.upper()}{digits}"

        # 3) 仅品种代码：bu / c → 主连
        if alpha in self.symbol_map:
            return str(self.symbol_map[alpha]).upper()

        return s.upper()

    def _stored_symbol(self, symbol: str) -> str:
        """本地库存名。天勤、新浪、同花顺图分开，避免两家写进同一根时间。"""
        from src.data.quote_check import storage_symbol

        return storage_symbol(symbol, self.source)

    def latest_price(self, symbol: str) -> float:
        """
        最新成交价（1 分钟粒度）。取不到返回 0。

        必须问当前选中的那一家：选天勤就问天勤，选新浪就问新浪。
        否则开仓滑点闸门会拿另一家的价格去比，选天勤时等于没闸门。
        """
        try:
            if self.source == "ths":
                return 0.0
            if self.source == "tick":
                frame = BarStore(self.tick_bar_store).load(self._stored_symbol(symbol), "1", limit=1)
            elif self.source == "tq":
                frame = self._fetch_tq(symbol, "1", limit=5)
            else:
                frame = self._recent_minutes(self._to_sina_symbol(symbol))
            if frame is None or len(frame) == 0:
                return 0.0
            value = float(frame["close"].iloc[-1])
            return value if value > 0 else 0.0
        except Exception:  # noqa: BLE001
            return 0.0

    def _fetch_impl(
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
        """
        获取指定合约的分钟K线。

        参数:
            max_bars: 返回时最多保留多少根（从最新往前截）。
                      None=实盘默认 live_max_bars。
                      本地库里超过这个数量的旧K线不会删，只是这次不返回。
            keep_history: 回测、优化、复盘用。返回本地库和这次下载接好的全部K线，
                      再由调用方按开始和结束日期截取。
            start / end: 回测要的开始、结束日期。本地这段已经齐，并且结束日不是今天，
                      就不再下载，直接用本地。否则先下载新K线，再和本地接上。

        返回列：open, high, low, close, volume；索引为时间。
        """
        period = canonical_period(period or self.period)
        sina_code = self._to_sina_symbol(symbol)
        limit = int(max_bars) if max_bars is not None else self.live_max_bars
        limit = max(limit, self.min_bars)
        if self.source == "ths" and not keep_history:
            raise RuntimeError(
                "同花顺图只能用于历史回测。读图要抢窗口、动键盘，实盘扫描和下单会卡住。"
                "请到历史回测页选「同花顺图」。配置页请继续用天勤或新浪。"
            )
        logger.info(
            "拉取K线 symbol={} sina={} period={} source={} max_bars={}",
            symbol,
            sina_code,
            period_label(period),
            {"tq": "天勤", "ths": "同花顺图", "tick": "tick合成"}.get(self.source, "新浪"),
            "全部库存" if keep_history else limit,
        )

        if self.source == "demo":
            return self._clip(self._demo_bars(symbol, period, n=limit), limit)

        if self.source == "tick":
            return self._fetch_tick_bars(
                symbol,
                period,
                limit=limit,
                keep_history=keep_history,
                start=start,
                end=end,
            )

        local = self._prepare_local(symbol, period, limit=None if keep_history else limit)
        if self.source == "ths":
            # 读图只由「从同花顺图读取K线」按钮触发。回测、优化只用已经存进 @ths 的库。
            # 结束日是今天也不能再去抢鼠标：否则刚读完 800 根，一跑回测又从头读一遍。
            if local is not None and len(local) > 0:
                logger.info(
                    "同花顺图用本地库存 {} 根（{} ~ {}），不再去期货通读图",
                    len(local),
                    local.index[0],
                    local.index[-1],
                )
                out = local
                out.attrs["from_cache"] = True
                return out
            raise RuntimeError(
                f"本地还没有 {symbol} 的同花顺图K线。"
                "请到历史回测页点「从同花顺图读取K线」。读完再跑回测。"
            )
        # 回测区间落在过去，而且本地从开始日到结束日都有K线：这段本地数据是齐的，优先用本地。
        # 仍要用 1 分钟把夜盘第一根等对不齐的 K 线补成同花顺时间戳。
        if (
            keep_history
            and not force_download
            and self.source != "csv"
            and self._local_covers_requested(local, start, end)
        ):
            logger.info(
                "本地K线已覆盖 {} ~ {}，优先使用本地 {} 根（{} ~ {}）",
                start or "起",
                end or "止",
                len(local),
                local.index[0],
                local.index[-1],
            )
            if self.source == "ths":
                # 同花顺图按图上的时间戳用，不再拿别家 1 分钟来重拼。
                local.attrs["from_cache"] = True
                return local
            if self.source == "tq":
                # 天勤 60 分钟常是墙上整点。本地有同一家的 1 分钟时，按连续交易时间重拼。
                rebuilt = self._rebuild_from_local_minutes(symbol, period, local)
                out = rebuilt if rebuilt is not None else local
                out.attrs["from_cache"] = True
                return out
            fixed = self._rebuild_with_minutes(symbol, sina_code, period, local)
            out = fixed if fixed is not None else local
            out.attrs["from_cache"] = True
            return out

        fresh: pd.DataFrame | None = None
        download_error = ""
        if self.source == "csv":
            fresh = self._load_csv(symbol, period)
        else:
            try:
                if self.source == "tq":
                    # 回测要长历史：往大要，天勤服务端按它的上限（免费账号实测约 10000 根）
                    # 截断，给多少存多少。这些K线会存进本地库，下次区间落在已有数据里就不再重下。
                    # 实盘仍只要最近一段。
                    fresh = self._fetch_tq(symbol, period, limit=1_000_000 if keep_history else limit)
                    self._save_vendor_raw(symbol, period, fresh)
                else:
                    fresh = self._fetch_akshare(sina_code, period, symbol_hint=symbol)
            except Exception as e:  # noqa: BLE001
                download_error = str(e)
                if local is not None and len(local) > 0:
                    logger.warning("行情下载失败，先用刚才存下的K线: {}", e)
                else:
                    logger.warning("行情下载失败: {}，改用本地K线库", e)

        if fresh is not None and len(fresh) > 0 and self.source != "csv":
            full = self._archive_bars(symbol, period, fresh, local=local, full_history=keep_history)
            full = self._replace_rebuilt_bars(symbol, period, full, fresh)
            if self.source == "tq":
                rebuilt = self._rebuild_from_local_minutes(symbol, period, full)
                if rebuilt is not None:
                    full = rebuilt
        else:
            full = local if local is not None and len(local) > 0 else self._load_history(
                symbol, period, limit=None if keep_history else limit
            )
            if full is None and fresh is not None and len(fresh) > 0:
                full = fresh
            # 下载失败时，本地库存也尽量用 1 分钟纠偏
            if full is not None and len(full) > 0 and self.source not in {"csv", "tq", "ths"}:
                rebuilt = self._rebuild_with_minutes(symbol, sina_code, period, full)
                if rebuilt is not None:
                    full = rebuilt

        if full is not None and len(full) > 0:
            if self.source == "csv" or fresh is not None and len(fresh) > 0:
                return full if keep_history else self._clip(full, limit)
            out = full if keep_history else self._clip(full, limit)
            age = bars_age_minutes(out)
            try:
                out.attrs["from_cache"] = True
                out.attrs["download_error"] = download_error
                out.attrs["bars_age_minutes"] = age
                out.attrs["stale"] = bool(age is not None and age > self.max_stale_minutes)
            except Exception:  # noqa: BLE001
                pass
            logger.warning(
                "使用本地K线库: {} 根 | 距今约 {} 分钟 | stale={}",
                len(out),
                None if age is None else round(age, 1),
                out.attrs.get("stale", False),
            )
            return out

        if self.source == "tq":
            fallback = self._try_fallback(
                symbol,
                period,
                limit=limit,
                keep_history=keep_history,
                start=start,
                end=end,
                reason=download_error or "天勤未返回K线",
            )
            if fallback is not None:
                return fallback
            raise RuntimeError(
                f"天勤这次没有拿到 {symbol} 的{period_label(period)}K线。"
                "这一轮先不判断开仓；备用源也没连上，下一轮会再试。"
            )
        if self.source == "ths":
            raise RuntimeError(
                f"同花顺图这次没有读到 {symbol} 的{period_label(period)}K线。"
                "请确认期货通主图已打开、周期和合约已点好，信息框里能看到开盘和收盘。"
            )
        raise RuntimeError(
            f"无法获取真实K线 symbol={symbol} period={period_label(period)}。"
            "请检查网络；已禁止回退演示数据，以免错误下单。"
        )

    def _try_fallback(
        self,
        symbol: str,
        period: str,
        *,
        limit: int,
        keep_history: bool,
        start: str | None,
        end: str | None,
        reason: str,
    ) -> pd.DataFrame | None:
        """
        主源失败后改拉备用源。

        回退数据按备用源自己的库存名存放，不会写进 @主源；
        返回表带上 fallback_from / fallback_reason / allow_entry，供风控和界面追溯。
        备用源也失败就返回 None，由调用方报错，不做第二轮回退。
        """
        target = self.fallback_source
        if target in {"", "tq", "tick", "ths", "demo", "csv"}:
            logger.warning("主源不可用，但备用数据源是 {}，不回退", target or "未配置")
            return None

        # 构造换源后的 KlineProvider 作为 fallback 候选
        cfg = dict(self._cfg)
        data_cfg = dict(self._cfg.get("data") or {})
        data_cfg["source"] = target
        cfg["data"] = data_cfg
        fallback_provider = KlineProvider(cfg)

        # 用 DatafeedRouter 处理异常 + 挂 attrs（替代原来手动 try/except + copy + attrs 赋值）
        router = DatafeedRouter([
            (fallback_provider, target, bool(self.fallback_allow_entry)),
        ])
        frame = router.fetch(
            symbol,
            period,
            max_bars=None if keep_history else limit,
            keep_history=keep_history,
            start=start,
            end=end,
            fallback_from=self.source,
            fallback_reason=reason,
        )
        if frame is not None and len(frame) > 0:
            logger.warning(
                "主源失败（{}），已回退 {}：{} 根，允许开仓={}",
                reason,
                target,
                len(frame),
                self.fallback_allow_entry,
            )
        return frame

    def _local_covers_requested(
        self,
        local: pd.DataFrame | None,
        start: str | None,
        end: str | None,
    ) -> bool:
        """
        本地数据是否已经盖住这次要的整段日期。

        没填开始或结束，说明还想要最新的一根，不能当成已经齐。
        结束日是今天或更晚，盘中还会走出新K线，也要先下载。
        """
        if local is None or len(local) == 0:
            return False
        if start in (None, "") or end in (None, ""):
            return False
        start_ts = pd.Timestamp(start)
        end_day = pd.Timestamp(end).normalize()
        today = pd.Timestamp.now().normalize()
        if end_day >= today:
            return False
        if pd.Timestamp(local.index.min()) > start_ts:
            return False
        # 结束日当天要至少有一根K线，才算这段本地是齐的。
        end_close = end_day + pd.Timedelta(days=1)
        on_end_day = (local.index >= end_day) & (local.index < end_close)
        return bool(on_end_day.any())

    def _save_vendor_raw(self, symbol: str, period: str, frame: pd.DataFrame | None) -> None:
        """
        接口刚下来的K线另存一份。失败不影响开平仓。

        存的是还没对齐时间、还没用 1 分钟重拼的表。开高低收保持接口原样。
        """
        if frame is None or len(frame) == 0 or self.source in {"csv", "demo"}:
            return
        try:
            stored = self._stored_symbol(symbol)
            n = self.raw_store.upsert(stored, canonical_period(period), self.source, frame)
            logger.debug("原样K线已存 {} {} {} 根", stored, period_label(period), n)
        except Exception as exc:  # noqa: BLE001
            logger.debug("原样K线没写上（不影响开仓）: {}", exc)

    @staticmethod
    def _clip(df: pd.DataFrame, max_bars: int) -> pd.DataFrame:
        """只保留最近 max_bars 根，避免实盘扫描太慢。"""
        if df is None or len(df) <= max_bars:
            return df
        return df.tail(max_bars)

    def _prepare_local(
        self, symbol: str, period: str, limit: int | None = None
    ) -> pd.DataFrame | None:
        """
        读出本地库，并把 CSV 里多出来的更早K线补进去。

        数据库里已经有的时间不改。这样手工留下的完整历史不会被一份较短的文件盖掉。
        limit 有值时只处理最近这么多根（实盘扫描）；旧K线仍留在库里，不读也不删。
        """
        stored_name = self._stored_symbol(symbol)
        opens = session_open_minutes(symbol)
        stored = aligned_bars(
            self.store.load(stored_name, period, limit=limit),
            period,
            session_opens=opens,
            symbol=symbol,
            source=self.source,
        )
        raw_count = self.store.count(stored_name, period)
        # 只有把整库都读进来时才做对齐修复；只读尾部时不能拿尾部根数去和全库比，否则会误删历史。
        if (limit is None or raw_count <= limit) and stored is not None and len(stored) < raw_count:
            self.store.replace(stored_name, period, stored)
            self._save_cache(stored_name, period, stored)
            logger.warning(
                "已去掉 {} {} 里 {} 根对不齐周期或价格带小数的K线，剩下 {} 根",
                symbol,
                period_label(period),
                raw_count - len(stored),
                len(stored),
            )
        csv_bars: pd.DataFrame | None = None
        try:
            csv_bars = aligned_bars(
                self._load_cache(stored_name, period),
                period,
                session_opens=opens,
                symbol=symbol,
                source=self.source,
            )
            if limit is not None and csv_bars is not None and len(csv_bars) > limit:
                csv_bars = csv_bars.tail(limit)
        except Exception as exc:  # noqa: BLE001
            logger.warning("读本地K线文件失败，只使用数据库: {}", exc)
        merged = merge_local_and_download(stored, csv_bars, refresh_last=False)
        if merged is None or len(merged) == 0:
            return None
        if limit is not None and len(merged) > limit:
            merged = merged.tail(limit)
        stored_len = 0 if stored is None else len(stored)
        if len(merged) > stored_len:
            # 只把 CSV 里多出来、或和库里不一样的K线写进去，不整段重写。
            pending = rows_needing_write(
                merged, stored, columns=("open", "high", "low", "close", "volume", "oi")
            )
            if pending is not None and len(pending) > 0:
                self.store.upsert(stored_name, period, pending)
                # 实盘只读尾部，不能把这段尾部当成全部历史写回 CSV，否则会把更早的K线删掉。
                if limit is None:
                    self._save_cache(stored_name, period, merged)
            logger.info(
                "本地K线文件补进数据库 {} {} {} 根，库存 {} 根",
                symbol,
                period_label(period),
                len(merged) - stored_len,
                len(merged),
            )
        return merged

    def _archive_bars(
        self,
        symbol: str,
        period: str,
        fresh: pd.DataFrame,
        local: pd.DataFrame | None = None,
        *,
        full_history: bool = True,
    ) -> pd.DataFrame:
        """
        先下载到的新K线接到本地历史上。

        本地已有的时间保持原样；下载多出来的新K线补上；本地最后一根用下载结果刷新。
        网上窗口比回测开始日期短时，更早的本地K线因此还在。
        full_history=False（实盘）时只写这次下载的这一段，旧K线留在库里，
        不再每轮把整段历史重写一遍。
        """
        if local is None:
            local = self._prepare_local(symbol, period)
        pieces = aligned_bars(
            fresh,
            period,
            session_opens=session_open_minutes(symbol),
            symbol=symbol,
            source=self.source,
        )
        before = 0 if local is None else len(local)
        merged = merge_local_and_download(local, pieces, refresh_last=True)
        if merged is None or len(merged) == 0:
            return fresh
        stored_name = self._stored_symbol(symbol)
        # 库里只放已经收盘的K线。正在走的那根只给这一轮判断用（持仓看影线），
        # 不写进去，免得下次回测把它当成收盘价。
        stored = drop_forming_bar(merged)
        if full_history:
            # 回测每轮拿到的都是同一段历史。和本地比对后只写新增/变化的那几根，
            # 不整段重写；CSV 也一样，没有新K线就不重写。
            pending = rows_needing_write(
                stored, local, columns=("open", "high", "low", "close", "volume", "oi")
            )
            if pending is not None and len(pending) > 0:
                self.store.upsert(stored_name, period, pending)
                self._save_cache(stored_name, period, stored)
        else:
            # 实盘这段下载窗口每轮都一样。库里已经有且一样的不再重写，只补新K线和变化的那根。
            pending = rows_needing_write(drop_forming_bar(pieces), local)
            if pending is not None and len(pending) > 0:
                self.store.upsert(stored_name, period, pending)
        added = len(merged) - before
        fresh_from = fresh.index.min() if len(fresh) else ""
        local_from = "" if local is None or len(local) == 0 else local.index.min()
        if local_from != "" and fresh_from != "" and pd.Timestamp(local_from) < pd.Timestamp(fresh_from):
            logger.info(
                "下载窗口从 {} 开始，更早的本地K线从 {} 保留，合并后 {} 根",
                fresh_from,
                local_from,
                len(merged),
            )
        elif added > 0:
            logger.info(
                "本地K线库 {} {} 新增 {} 根，库存 {} 根",
                symbol,
                period_label(period),
                added,
                len(merged),
            )
        else:
            logger.info(
                "本地K线库 {} {} 没有更早的新K线，库存 {} 根",
                symbol,
                period_label(period),
                len(merged),
            )
        return merged

    def _load_history(
        self, symbol: str, period: str, limit: int | None = None
    ) -> pd.DataFrame | None:
        """下载失败时用。先读数据库，没有再读 CSV。"""
        stored_name = self._stored_symbol(symbol)
        stored = self.store.load(stored_name, period, limit=limit)
        if stored is not None and len(stored) > 0:
            return stored
        return self._load_cache(stored_name, period)

    def _fetch_akshare(
        self, sina_code: str, period: str, *, symbol_hint: str | None = None
    ) -> pd.DataFrame:
        """
        拉行情。

        1、5、15、30、60 分钟走新浪分钟线。
        日线走新浪日线。周线用日线收到周五。
        自定义分钟，比如 120，先拉能整除它的那一档，再合成。
        """
        period = canonical_period(period)
        if period == "D":
            daily = self._normalize_ohlc(self._sina_daily(sina_code))
            self._save_vendor_raw(symbol_hint or sina_code, period, daily)
            return daily
        if period == "W":
            daily = self._normalize_ohlc(self._sina_daily(sina_code))
            week = resample_ohlc(daily, "W")
            self._save_vendor_raw(symbol_hint or sina_code, period, week)
            return week

        base = minute_base(period)
        raw = self._sina_minutes(sina_code, base)
        df = self._normalize_ohlc(raw)
        if base != period:
            df = resample_ohlc(df, period)
        # 先把接口原样存下来，再拿 1 分钟重拼。开仓仍看拼好的那一份。
        self._save_vendor_raw(symbol_hint or sina_code, period, df)
        # 5、15、30、60 分钟改用 1 分钟重拼。5～29 分钟按时段内时钟，休市断开；
        # 30/60 按连续交易分钟累计，休息不计入、余量结转，尾盘半根保留。
        # symbol_hint 要用配置里的合约名（如 fu2701），才能对上本地 1 分钟库存；不要用新浪大写码。
        if not _rebuildable_minute_period(period):
            return df
        rebuilt = self._rebuild_frame_with_minutes(
            sina_code, period, df, symbol_hint=symbol_hint or sina_code
        )
        return rebuilt if rebuilt is not None else df

    def _recent_minutes(self, sina_code: str) -> pd.DataFrame:
        """最近一段 1 分钟。5 秒内同一合约不重复下载（缩短缓存，减轻收盘后仍显示旧K的滞后）。"""
        import time

        now = time.monotonic()
        cached = self._minute_cache
        if cached is not None and cached[0] == sina_code and now - cached[1] < 5:
            return cached[2].copy()
        frame = self._normalize_ohlc(self._sina_minutes(sina_code, "1"))
        self._minute_cache = (sina_code, now, frame)
        return frame.copy()

    def _local_minutes(self, symbol: str, *, limit: int | None = None) -> pd.DataFrame | None:
        """本地库存里的 1 分钟。实盘只读最近一段，回测才读全。"""
        return self._local_period_bars(symbol, "1", limit=limit)

    def _local_period_bars(
        self, symbol: str, period: str, *, limit: int | None = None
    ) -> pd.DataFrame | None:
        """读本地这家来源的任意周期库存，数据库没有再退回本地 CSV。"""
        stored_name = self._stored_symbol(symbol)
        stored = self.store.load(stored_name, period, limit=limit)
        if stored is not None and len(stored) > 0:
            return self._normalize_ohlc(stored)
        if limit is not None:
            return None
        cached = self._load_cache(stored_name, period)
        if cached is not None and len(cached) > 0:
            return self._normalize_ohlc(cached)
        return None

    def local_history(self, symbol: str, period: str) -> pd.DataFrame | None:
        """只读本地库存并做能做的短周期重拼，不联网。给 K 线页首次加载/本地补全用。"""
        code = canonical_period(period)
        local = self._prepare_local(symbol, code, limit=None)
        if local is None or len(local) == 0:
            return None
        if self.source == "tq":
            rebuilt = self._rebuild_from_local_minutes(symbol, code, local)
            return rebuilt if rebuilt is not None and len(rebuilt) > 0 else local
        return local

    def _minute_load_limit(self, frame: pd.DataFrame | None, period: str) -> int | None:
        """实盘窗口大约 200 根，按周期估要多少根 1 分钟；回测长历史不截。"""
        if frame is None or len(frame) == 0 or len(frame) > 800:
            return None
        try:
            step = max(int(canonical_period(period)), 1)
        except (TypeError, ValueError):
            step = 60
        return int(len(frame) * step * 3 + 800)

    def _clip_minutes_to_frame(
        self,
        minutes: pd.DataFrame | None,
        frame: pd.DataFrame | None,
        period: str,
    ) -> pd.DataFrame | None:
        """只留下 frame 前后一小段 1 分钟。实盘 200 根不必拿全年 1 分钟来拼。"""
        if minutes is None or len(minutes) == 0 or frame is None or len(frame) == 0:
            return minutes
        try:
            step = max(int(canonical_period(period)), 1)
        except (TypeError, ValueError):
            step = 60
        pad = pd.Timedelta(minutes=max(step * 3, 180))
        lo = pd.Timestamp(frame.index.min()) - pad
        hi = pd.Timestamp(frame.index.max()) + pad
        clipped = minutes.loc[(minutes.index >= lo) & (minutes.index <= hi)]
        return clipped if clipped is not None and len(clipped) else minutes

    def _minutes_for_rebuild(
        self,
        symbol: str,
        sina_code: str,
        *,
        period: str = "60",
        frame: pd.DataFrame | None = None,
        fetch_recent: bool = True,
    ) -> pd.DataFrame | None:
        """本地 1 分钟 + 刚拉的最近 1 分钟拼在一起。"""
        pieces: list[pd.DataFrame] = []
        local = self._local_minutes(symbol, limit=self._minute_load_limit(frame, period))
        if local is not None and len(local) > 0:
            pieces.append(local)
            # 回测历史已经有 1 分钟盖住这段时，不再为拼 K 去网上拉，免得卡满超时。
            if (
                fetch_recent
                and frame is not None
                and len(frame) > 0
                and pd.Timestamp(local.index.max()) >= pd.Timestamp(frame.index.max()) - pd.Timedelta(minutes=5)
            ):
                fetch_recent = False
        if fetch_recent:
            try:
                recent = self._recent_minutes(sina_code)
                if recent is not None and len(recent) > 0:
                    pieces.append(recent)
                    try:
                        pending = rows_needing_write(recent, local)
                        if pending is not None and len(pending) > 0:
                            self.store.upsert(self._stored_symbol(symbol), "1", pending)
                        self._save_cache(self._stored_symbol(symbol), "1", recent)
                    except Exception:  # noqa: BLE001
                        pass
            except Exception as exc:  # noqa: BLE001
                logger.debug("最近1分钟暂时拉不到: {}", exc)
        if not pieces:
            return None
        pieces = [bars_without_attrs(part) for part in pieces]
        out = pd.concat(pieces).sort_index()
        out = out[~out.index.duplicated(keep="last")]
        return out

    def _rebuild_frame_with_minutes(
        self,
        sina_code: str,
        period: str,
        frame: pd.DataFrame | None,
        *,
        symbol_hint: str | None = None,
    ) -> pd.DataFrame | None:
        """把 frame 里能被 1 分钟盖住的时段，换成右标签、可含夜盘首根的版本。"""
        if frame is None or len(frame) == 0:
            return frame
        if not _rebuildable_minute_period(period):
            return frame
        symbol = symbol_hint or sina_code
        try:
            minutes = self._minutes_for_rebuild(symbol, sina_code, period=period, frame=frame)
            minutes = self._clip_minutes_to_frame(minutes, frame, period)
            if minutes is None or len(minutes) < 3:
                return frame
            built = bars_from_minutes(minutes, period, symbol=symbol)
            merged, complete = overlay_minute_bars(frame, built, int(period))
        except Exception as exc:  # noqa: BLE001
            logger.warning("1分钟没能拼成{}，这一轮仍用原K线: {}", period_label(period), exc)
            return frame
        if merged is None:
            return frame
        try:
            # 只记时间字符串。不要塞 DatetimeIndex：拼表时 pandas 会拿两段时间比相不相等，直接报错。
            merged.attrs["rebuilt_from_minutes"] = tuple(
                pd.DatetimeIndex(complete).strftime("%Y-%m-%d %H:%M:%S").tolist()
            )
        except Exception:  # noqa: BLE001
            pass
        return merged

    def _rebuild_from_local_minutes(
        self,
        symbol: str,
        period: str,
        frame: pd.DataFrame | None,
    ) -> pd.DataFrame | None:
        """只用本地这家来源的短周期重拼，不混新浪，也不联网。

        目标 30/60/240 分钟优先用覆盖范围最大的本地 1/5/15 分钟；例如天勤
        60 分钟是墙上整点而本地 15 分钟完整时，用 15 分钟按连续交易分钟拼
        出右标签 60 分钟，覆盖范围比只有最近一段的 1 分钟更完整。
        """
        if frame is None or len(frame) == 0 or not _rebuildable_minute_period(period):
            return frame
        try:
            code = canonical_period(period)
            step = int(code)
        except (TypeError, ValueError):
            return frame
        sources: list[int] = [1]
        if step >= 30 and step % 5 == 0:
            sources.append(5)
        if step >= 30 and step % 15 == 0:
            sources.append(15)
        best_built: pd.DataFrame | None = None
        best_covered = 0
        frame_start = pd.Timestamp(frame.index.min())
        frame_end = pd.Timestamp(frame.index.max())
        for src in sources:
            lower = self._clip_minutes_to_frame(
                self._local_period_bars(
                    symbol,
                    str(src),
                    limit=self._minute_load_limit(frame, code),
                ),
                frame,
                code,
            )
            if lower is None or len(lower) < (3 if src == 1 else 2):
                continue
            try:
                if src == 1:
                    built = bars_from_minutes(lower, code, symbol=symbol)
                else:
                    built = bars_from_lower_bars(lower, code, src, symbol=symbol)
            except Exception as exc:  # noqa: BLE001
                logger.debug("本地{}分钟没能拼成{}: {}", src, period_label(code), exc)
                continue
            if built is None or len(built) == 0:
                continue
            covered = int(
                (
                    (built.index >= frame_start)
                    & (built.index <= frame_end)
                ).sum()
            )
            if covered > best_covered:
                best_built = built
                best_covered = covered
        if best_built is None:
            return frame
        try:
            merged, _complete = overlay_minute_bars(frame, best_built, step)
        except Exception as exc:  # noqa: BLE001
            logger.warning("本地短周期没能拼成{}，仍用原K线: {}", period_label(code), exc)
            return frame
        return merged if merged is not None else frame

    def _rebuild_with_minutes(
        self,
        symbol: str,
        sina_code: str,
        period: str,
        frame: pd.DataFrame | None,
    ) -> pd.DataFrame | None:
        """回测/缓存路径：用本地+最近 1 分钟纠偏，并写回改过的那几根。"""
        rebuilt = self._rebuild_frame_with_minutes(
            sina_code, period, frame, symbol_hint=symbol
        )
        if rebuilt is None:
            return frame
        if frame is None:
            return rebuilt
        # rebuilt 已是覆盖时段替换后的完整表；写回库存后直接用它
        return self._replace_rebuilt_bars(symbol, period, frame, rebuilt)

    def _replace_rebuilt_bars(
        self,
        symbol: str,
        period: str,
        full: pd.DataFrame,
        fresh: pd.DataFrame,
    ) -> pd.DataFrame:
        """
        把 1 分钟拼齐的那几根写回本地。

        覆盖时段内以拼图为准（含夜盘第一根），清掉同时间错位的旧戳，避免左标签残留。
        """
        raw_span = getattr(fresh, "attrs", {}).get("rebuilt_from_minutes")
        stamps = rebuilt_stamp_list(raw_span)
        if stamps and fresh is not None and len(fresh) > 0:
            # 只认这次 fresh 里真的存在的戳。属性里可能有更早一轮留下的时间，
            # 照着删会删掉补不回来的 K 线，越取越少。
            available = pd.DatetimeIndex(fresh.index)
            stamps = [stamp for stamp in stamps if stamp in available]
        if not stamps or full is None or len(full) == 0:
            # 若 fresh 已是完整纠偏表且比 full 多出夜盘首根，仍优先返回 fresh
            if fresh is not None and len(fresh) >= len(full):
                return bars_without_attrs(
                    fresh.sort_index() if hasattr(fresh, "sort_index") else fresh
                )
            return bars_without_attrs(full)
        cols = [
            name
            for name in ("open", "high", "low", "close", "volume")
            if name in full.columns and name in fresh.columns
        ]
        if not cols:
            return bars_without_attrs(full)
        updated = bars_without_attrs(full.copy())
        before = len(updated)
        # 按时间戳逐根替换，不整段删除：缺 1 分钟数据的那天原生 K 线保留
        piece = bars_without_attrs(fresh.loc[fresh.index.isin(stamps), cols])
        updated = updated.loc[~updated.index.isin(piece.index)]
        updated = pd.concat([updated, piece]).sort_index()
        updated = updated[~updated.index.duplicated(keep="last")].sort_index()
        replaced = max(0, len(piece))
        added = int(len(updated) - before)
        if replaced <= 0 and len(updated) == len(full):
            return updated
        logger.info(
            "{} {} 有 {} 根改用 1 分钟拼出来的K线（右标签，按交易时段收线）。开仓看这一版。",
            symbol,
            period_label(period),
            replaced,
        )
        stored_name = self._stored_symbol(symbol)
        self.store.upsert(stored_name, period, piece)
        self._save_cache(stored_name, period, updated)
        _ = added
        return bars_without_attrs(updated)

    @staticmethod
    def _sina_json_table(url: str, params: dict[str, str]) -> pd.DataFrame:
        """
        自己向新浪要 K 线。

        原来交给 akshare 去下，它的下载没有等待上限。
        实盘正在每半分钟拉一次时，回测再去拉，这一路可能永远不回来，页面就停在「请稍候」。
        """
        with _FETCH_LOCK:
            response = requests.get(url, params=params, timeout=_HTTP_TIMEOUT)
        response.raise_for_status()
        text = response.text
        start = text.find("=(")
        end = text.rfind(");")
        if start < 0 or end <= start:
            raise RuntimeError("新浪返回的不是K线数据")
        table = pd.DataFrame(json.loads(text[start + 2 : end]))
        # 新浪现在用单字母列名。p 是持仓量（不是价格），直接收成 oi，别再叫 hold 被后续整理丢掉。
        short = {"d": "datetime", "o": "open", "h": "high", "l": "low", "c": "close", "v": "volume", "p": "oi", "s": "settle"}
        return table.rename(columns={key: name for key, name in short.items() if key in table.columns})

    def _fetch_ths(self, symbol: str, period: str, *, limit: int = 200) -> pd.DataFrame:
        """从期货通主图信息框读 K 线。只给历史回测。"""
        from src.data.ths_chart import scrape_ths_klines

        want = min(max(int(limit), 10), 5000)
        return scrape_ths_klines(self._cfg, symbol, period, limit=want)

    def import_ths_chart(self, symbol: str, period: str, *, limit: int = 800) -> pd.DataFrame:
        """
        按按钮「从同花顺图读取K线」时走这里。

        读失败就原样报错，不用新浪库存顶替，也不假装已经读到。
        读成功才写入 @ths 原样库和清洗库。
        """
        period = canonical_period(period or self.period)
        fresh = self._fetch_ths(symbol, period, limit=limit)
        if fresh is None or len(fresh) == 0:
            raise RuntimeError(
                f"同花顺图这次没有读到 {symbol} 的{period_label(period)}K线。"
                "请确认期货通主图已打开、周期和合约已点好，信息框里能看到开盘和收盘。"
            )
        return self._store_ths_batch(symbol, period, fresh, start=None, end=None)["frame"]

    def import_ths_chart_batch(
        self,
        symbol: str,
        period: str,
        *,
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
        progress: Callable[[int, int, str], None] | None = None,
    ) -> dict[str, Any]:
        """
        按「时段 + 周期」读一批同花顺图并入库。

        读完做三件事：算这段的覆盖/缺口，记一行读图批次，重写库存 Excel。
        旧批次和新批次按 (库存名, 周期, 时间戳) 接续，不会重复。
        progress 每读到一根回调一次（已读, 计划, 这根的时间），给界面刷进度。
        """
        from src.data.ths_chart import scrape_ths_klines_range

        period = canonical_period(period or self.period)
        ths_cfg = (self._cfg.get("data") or {}).get("ths_chart") or {}
        cap = int(limit) if limit else int(ths_cfg.get("max_bars", 5000) or 5000)
        fresh = scrape_ths_klines_range(
            self._cfg, symbol, period, start, end, max_bars=cap, progress=progress
        )
        return self._store_ths_batch(symbol, period, fresh, start=start, end=end)

    def synthesize_ths_bars(
        self,
        symbol: str,
        period: str,
        *,
        start: str | None = None,
        end: str | None = None,
    ) -> dict[str, Any]:
        """
        用本地同花顺 15 / 5 分钟 K 线，按本程序的时间切分规则合成 30 / 60 分钟。

        合成前先查这段短周期是否齐全：有缺失就报出来、不合成也不写库。
        只写清洗库，不改接口原样库（原样库只存同花顺图读到的原始周期）。
        """
        from src.data.coverage import coverage_report, expected_bar_times
        from src.data.periods import bars_from_lower_bars, period_label
        from src.data.quote_check import storage_symbol
        from src.timeutil import to_db_time

        code = canonical_period(period)
        if not (code.isdigit() and int(code) >= 30):
            raise ValueError(
                f"只能用本地 5/15 分钟合成 30 分钟及以上周期，当前选的是 {period_label(code)}。"
            )
        step = int(code)
        src = "15" if step % 15 == 0 else ("5" if step % 5 == 0 else "")
        if not src:
            raise ValueError(
                f"「{period_label(code)}」不是 5 或 15 分钟的整数倍，不能合成。"
            )
        src_label = period_label(src)
        dst_label = period_label(code)
        stored_name = storage_symbol(symbol, "ths")
        lower = self.store.load(stored_name, src)
        if lower is None or len(lower) == 0:
            raise ValueError(
                f"本地还没有同花顺 {src_label} K 线。请先用同花顺读图把 {src_label} 读进来，"
                f"再合成 {dst_label}；未执行合成。"
            )
        if start is not None and end is not None:
            low_report = coverage_report(lower, start, end, src, symbol=symbol)
            if low_report.missing_n > 0:
                first_gap = ""
                if low_report.missing_ranges:
                    a, b, _n = low_report.missing_ranges[0]
                    first_gap = f"，最近一处 {a} ~ {b}"
                raise ValueError(
                    f"本地同花顺 {src_label} 在所选时段还缺 {low_report.missing_n} 根"
                    f"{first_gap}。请先用同花顺读图把 {src_label} 补全，再合成 {dst_label}；"
                    "未执行合成。"
                )
        built = bars_from_lower_bars(lower, code, src, symbol=symbol)
        if built is None or len(built) == 0:
            raise ValueError(
                f"本地同花顺 {src_label} 没能按本程序口径拼出 {dst_label}，未执行合成。"
            )
        built = built.sort_index()
        if start is not None and end is not None:
            lo = pd.Timestamp(to_db_time(start))
            hi = pd.Timestamp(to_db_time(end))
            built = built.loc[(built.index >= lo) & (built.index <= hi)]
            expected = expected_bar_times(start, end, code, symbol=symbol)
            have = set(pd.DatetimeIndex(built.index))
            lacking = [stamp for stamp in expected if stamp not in have]
            if lacking:
                raise ValueError(
                    f"按本地 {src_label} 合成后，所选时段的 {dst_label} 仍缺 {len(lacking)} 根"
                    f"（第一根 {pd.Timestamp(lacking[0]).strftime('%Y-%m-%d %H:%M')}）。"
                    f"请先补全 {src_label}，未执行合成。"
                )
        if len(built) == 0:
            raise ValueError(f"所选时段没有可合成的 {dst_label}，未执行合成。")
        local = self.store.load(stored_name, code)
        before = 0 if local is None or len(local) == 0 else len(local)
        merged = self._archive_bars(symbol, code, built, local=local, full_history=True)
        added = max(0, len(merged) - before)
        logger.info(
            "由本地同花顺 {} 合成 {}：{} 根（{} ~ {}），新增入库 {} 根，库存 {} 根",
            src_label,
            dst_label,
            len(built),
            built.index[0],
            built.index[-1],
            added,
            len(merged),
        )
        return {
            "added": added,
            "synth_n": len(built),
            "source_period": src,
            "period": code,
            "bar_from": str(built.index[0]),
            "bar_to": str(built.index[-1]),
            "inventory_n": len(merged),
        }

    def _store_ths_batch(
        self,
        symbol: str,
        period: str,
        fresh: pd.DataFrame,
        *,
        start: str | None,
        end: str | None,
    ) -> dict[str, Any]:
        """把一批读到的图存进原样库和清洗库，再记批次、刷新库存表。"""
        from src.data.coverage import coverage_report, require_timestamps
        from src.data.inventory import write_kline_inventory
        from src.data.quote_check import storage_symbol

        require_timestamps(fresh)
        self._save_vendor_raw(symbol, period, fresh)
        local = self._prepare_local(symbol, period, limit=None)
        before = 0 if local is None else len(local)
        merged = self._archive_bars(symbol, period, fresh, local=local, full_history=True)
        added = max(0, len(merged) - before)

        stored_name = storage_symbol(symbol, "ths")
        stored = self.store.load(stored_name, period)
        report = None
        if start is not None and end is not None:
            report = coverage_report(stored, start, end, period, symbol=symbol)
        notes: list[str] = []
        if report is not None and report.missing_n > 0:
            notes.append(f"时段内仍缺 {report.missing_n} 根")
        if report is None:
            notes.append("未指定时段，按根数读")
        try:
            self.store.record_ingest(
                source="ths",
                symbol=stored_name,
                period=period,
                requested_from=start or "",
                requested_to=end or "",
                read_from=str(fresh.index[0]) if len(fresh) else "",
                read_to=str(fresh.index[-1]) if len(fresh) else "",
                read_n=len(fresh),
                added_n=added,
                expected_n=0 if report is None else report.expected_n,
                missing_n=0 if report is None else report.missing_n,
                note="；".join(notes),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("读图批次没记上（不影响K线入库）: {}", exc)
        try:
            inventory_path = str(write_kline_inventory(self.root_dir))
        except Exception as exc:  # noqa: BLE001
            logger.warning("库存 Excel 没更新（不影响K线入库）: {}", exc)
            inventory_path = ""
        return {
            "added": added,
            "read_n": len(fresh),
            "bar_from": str(fresh.index[0]) if len(fresh) else "",
            "bar_to": str(fresh.index[-1]) if len(fresh) else "",
            "coverage": {} if report is None else report.as_dict(),
            "inventory_path": inventory_path,
            "frame": merged,
        }

    def _fetch_tick_bars(
        self,
        symbol: str,
        period: str,
        *,
        limit: int,
        keep_history: bool,
        start: str | None = None,
        end: str | None = None,
    ) -> pd.DataFrame:
        """
        读本地 tick 合成 K 线，不联网。

        这是回测专用来源：库由 tick 合成脚本写入（键 <合约>@tick），
        没有库存时直接报错，不去任何行情商取数，也不改实盘数据源。
        """
        code = canonical_period(period)
        store = BarStore(self.tick_bar_store)
        frame = store.load(
            self._stored_symbol(symbol),
            code,
            limit=None if keep_history else limit,
        )
        if frame is None or len(frame) == 0:
            raise RuntimeError(
                f"本地还没有 {symbol} 的{period_label(code)}tick合成K线。"
                f"请先在天勤 tick 采集后执行「合成K线」（库：{self.tick_bar_store}）。"
            )
        if keep_history and (start or end):
            if start:
                frame = frame.loc[frame.index >= pd.Timestamp(start)]
            if end:
                finish = pd.Timestamp(end).normalize() + pd.Timedelta(days=1)
                frame = frame.loc[frame.index < finish]
            if len(frame) == 0:
                raise RuntimeError(
                    f"tick合成K线没有覆盖 {start or '起'} ~ {end or '止'} 区间：{self.tick_bar_store}"
                )
        out = frame.copy()
        out.attrs["from_cache"] = True
        return out if keep_history else self._clip(out, limit)

    def _fetch_tq(self, symbol: str, period: str, *, limit: int = 200) -> pd.DataFrame:
        """向天勤要 K 线。账号密码来自配置和本地密钥，不写进代码。"""
        from src.data import tq_source

        return tq_source.fetch_frame(
            symbol,
            period,
            limit=limit,
            user=getattr(self, "tq_user", ""),
            password=getattr(self, "tq_password", ""),
        )

    def _sina_minutes(self, sina_code: str, period: str) -> pd.DataFrame:
        """1、5、15、30、60 分钟。period 用新浪要的数字，例如 5。"""
        url = "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/=/InnerFuturesNewService.getFewMinLine"
        return self._sina_json_table(url, {"symbol": sina_code, "type": str(period)})

    def _sina_daily(self, sina_code: str) -> pd.DataFrame:
        """日线。周线再由日线合成。"""
        url = (
            "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_V21052021_4_12="
            "/InnerFuturesNewService.getDailyKLine"
        )
        return self._sina_json_table(url, {"symbol": sina_code, "type": "2021_04_12"})

    @staticmethod
    def _normalize_ohlc(raw: Any, period: str | None = None) -> pd.DataFrame:
        """日线和分钟线的列名不一样，这里收成同一张表：时间索引 + 开高低收量。"""
        df = pd.DataFrame(raw)
        if "datetime" in df.columns:
            df["datetime"] = pd.to_datetime(df["datetime"])
            df = df.set_index("datetime")
        elif "date" in df.columns:
            df["date"] = pd.to_datetime(df["date"])
            df = df.set_index("date")
        out = canonicalize_ohlc(df, period=period)
        if out is None or len(out) == 0:
            raise RuntimeError("K线整理后是空的")
        return out

    def _cache_path(self, symbol: str, period: str) -> Path:
        safe = symbol.replace("/", "_")
        return self.cache_dir / f"{safe}_{cache_tag(period)}.csv"

    def _save_cache(self, symbol: str, period: str, df: pd.DataFrame) -> None:
        path = self._cache_path(symbol, period)
        try:
            df.to_csv(path, encoding="utf-8-sig")
        except OSError as exc:
            # Excel 开着这份表时写不进去。不要在这里写 .skip：
            # 实盘新浪/天勤也会走这里，误打标记会让扫描再也读不到 CSV。
            logger.warning("写本地K线 CSV 失败（请先关掉 Excel）: {} — {}", path, exc)
            return
        marker = csv_skip_marker(path)
        try:
            marker.unlink(missing_ok=True)
        except OSError:
            pass

    def _load_cache(self, symbol: str, period: str) -> pd.DataFrame | None:
        path = self._cache_path(symbol, period)
        marker = csv_skip_marker(path)
        if marker.exists():
            logger.info("已跳过旧 CSV（刚才删库时文件被占用）: {}", path.name)
            return None
        if not path.exists():
            return None
        return self._read_ohlc_csv(path)

    def _load_csv(self, symbol: str, period: str) -> pd.DataFrame:
        path = self._cache_path(symbol, period)
        if not path.exists():
            raise FileNotFoundError(f"找不到 CSV: {path}")
        return self._read_ohlc_csv(path)

    @staticmethod
    def _read_ohlc_csv(path: Path) -> pd.DataFrame:
        df = pd.read_csv(path)
        time_col = "datetime" if "datetime" in df.columns else df.columns[0]
        df[time_col] = pd.to_datetime(df[time_col])
        df = df.set_index(time_col)
        df.columns = [c.lower() for c in df.columns]
        out = canonicalize_ohlc(df)
        return out if out is not None else df.sort_index()

    def _demo_bars(self, symbol: str, period: str, n: int | None = None) -> pd.DataFrame:
        """
        生成带「下跌后长下影 Pinbar」的演示数据，方便你马上看到买入信号。
        """
        period = canonical_period(period)
        if period == "D":
            step = timedelta(days=1)
        elif period == "W":
            step = timedelta(weeks=1)
        else:
            step = timedelta(minutes=int(period))
        n = int(n) if n is not None else max(self.min_bars, 60)
        n = max(n, self.min_bars, 60)
        end = datetime.now().replace(second=0, microsecond=0)
        idx = [end - step * (n - i) for i in range(n)]

        # 前半段下跌，末尾一根锤子线
        rng = np.random.default_rng(abs(hash(symbol)) % 10000)
        price = 3500.0 if "c" in symbol.lower() or "玉米" in symbol else 3800.0
        rows = []
        for i in range(n):
            if i < n - 1:
                drift = -1.5 if i > n // 3 else 0.3
                o = price
                c = price + drift + float(rng.normal(0, 0.8))
                h = max(o, c) + abs(float(rng.normal(0.5, 0.3)))
                low = min(o, c) - abs(float(rng.normal(0.5, 0.3)))
                price = c
            else:
                # 明显长下影 Pinbar
                o = price
                c = price + 2.0
                h = max(o, c) + 0.5
                low = min(o, c) - 12.0
            rows.append({"open": o, "high": h, "low": low, "close": c, "volume": 100 + i})

        df = pd.DataFrame(rows, index=pd.DatetimeIndex(idx, name="datetime"))
        self._save_cache(symbol, period, df)
        return df


def make_bars_provider(
    cfg: dict[str, Any],
    provider: KlineProvider | None = None,
) -> Callable[[str, str, int], pd.DataFrame | None]:
    """拉 K 线并在同一轮内缓存，避免同一品种被多套策略重复请求。

    provider 传入已有的 KlineProvider 可复用同一个库连接；
    不传时按 cfg 新建一个。
    返回的函数签名：(symbol, timeframe, need_bars) -> DataFrame | None。
    任何异常都返回 None，调用方按「K线不足」处理，不中断整轮。
    """
    if provider is None:
        provider = KlineProvider(cfg or {})
    cache: dict[tuple[str, str], pd.DataFrame | None] = {}

    def _fetch(symbol: str, timeframe: str, need_bars: int) -> pd.DataFrame | None:
        key = (str(symbol), str(timeframe))
        if key not in cache:
            try:
                cache[key] = provider.fetch(symbol, period=str(timeframe))
            except Exception:  # noqa: BLE001 - 单个品种取数失败不影响其它组合
                cache[key] = None
        df = cache[key]
        if df is None or len(df) < need_bars:
            return None
        return df

    return _fetch
