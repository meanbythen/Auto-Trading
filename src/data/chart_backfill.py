"""K线图后台补全服务。

按「本地缓存 → 本地 tick 合成 → 网络历史源」的顺序补时间槽缺口。
服务本身不依赖 Qt：在后台线程执行，结果通过回调或 wait 返回；
调用方拿到 ChartSeries 后自行排回界面线程。加载失败或取消都不抛到主线程。
"""

from __future__ import annotations

import queue
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import pandas as pd
from loguru import logger

from src.data.bar_store import BarStore
from src.data.chart_timeline import (
    ChartSeries,
    _assemble,
    _empty_bars,
    _naive_ts,
    build_chart_series,
    merge_chart_series,
    normalize_chart_bars,
)
from src.data.periods import canonical_period
from src.data.quote_check import DEFAULT_SOURCE, normalize_source, storage_symbol

HistoryLoader = Callable[[str, str, pd.Timestamp, pd.Timestamp], pd.DataFrame | None]


@dataclass(frozen=True, slots=True)
class HistorySource:
    """一个历史数据来源。loader 接收 (symbol, period, start, end)。"""

    name: str
    loader: HistoryLoader


@dataclass(frozen=True, slots=True)
class BackfillRequest:
    symbol: str
    period: str
    start: pd.Timestamp
    end: pd.Timestamp
    include_night: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "symbol", str(self.symbol or "").strip())
        object.__setattr__(self, "period", canonical_period(self.period))
        object.__setattr__(self, "start", _naive_ts(self.start))
        object.__setattr__(self, "end", _naive_ts(self.end))


@dataclass(frozen=True, slots=True)
class BackfillAttempt:
    source: str
    read_n: int = 0
    added_n: int = 0
    error: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "read_n": int(self.read_n),
            "added_n": int(self.added_n),
            "error": self.error,
        }


@dataclass(slots=True)
class BackfillResult:
    job_id: str
    request: BackfillRequest
    series: ChartSeries
    attempts: tuple[BackfillAttempt, ...] = ()
    added_n: int = 0
    cancelled: bool = False
    error: str = ""
    elapsed_ms: float = 0.0

    @property
    def ok(self) -> bool:
        return not self.error and not self.cancelled

    def as_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "ok": self.ok,
            "cancelled": bool(self.cancelled),
            "error": self.error,
            "elapsed_ms": round(float(self.elapsed_ms), 2),
            "added_n": int(self.added_n),
            "series": self.series.as_dict(),
            "attempts": [attempt.as_dict() for attempt in self.attempts],
        }


@dataclass(slots=True)
class _Job:
    request: BackfillRequest
    cancel: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)
    result: BackfillResult | None = None
    on_done: Callable[[BackfillResult], None] | None = None
    on_error: Callable[[str, str], None] | None = None


def _root(cfg: dict[str, Any]) -> Path:
    return Path(cfg.get("_project_root", "."))


def _local_loader(cfg: dict[str, Any]) -> HistoryLoader:
    data_cfg = cfg.get("data") or {}
    cache_dir = _root(cfg) / str(data_cfg.get("cache_dir", "data/klines"))
    source = normalize_source(data_cfg.get("source", DEFAULT_SOURCE))
    path = cache_dir / "market.sqlite"

    holder: dict[str, Any] = {}

    def load(symbol: str, period: str, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame | None:
        if not path.is_file():
            return None
        code = canonical_period(period)
        # 优先走 KlineProvider 的本地读取：天勤 60 分钟墙上整点可以就地用本地
        # 15/5/1 分钟重拼成右标签，不联网，避免首次加载就看到大量缺槽。
        try:
            provider = holder.get("provider")
            if provider is None:
                from src.data.kline import KlineProvider

                provider = KlineProvider(cfg)
                holder["provider"] = provider
            frame = provider.local_history(symbol, code)
            if frame is not None and len(frame) > 0:
                return frame
        except Exception as exc:  # noqa: BLE001 - 重拼失败就退回直接读库存
            logger.debug("本地K线重拼失败 {} {}: {}", symbol, code, exc)
        frame = BarStore(path).load(storage_symbol(symbol, source), code)
        if frame is None or len(frame) == 0:
            return None
        return frame

    return load


def _tick_loader(cfg: dict[str, Any]) -> HistoryLoader:
    tick_cfg = (cfg.get("data") or {}).get("tick") or {}
    path = _root(cfg) / str(tick_cfg.get("bar_store", "data/klines/tick_bars.sqlite"))
    source = "tick"

    def load(symbol: str, period: str, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame | None:
        if not path.is_file():
            return None
        frame = BarStore(path).load(storage_symbol(symbol, source), canonical_period(period))
        if frame is None or len(frame) == 0:
            return None
        return frame

    return load


def _remote_loader(cfg: dict[str, Any]) -> HistoryLoader:
    holder: dict[str, Any] = {}

    def load(symbol: str, period: str, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame | None:
        provider = holder.get("provider")
        if provider is None:
            from src.data.kline import KlineProvider

            provider = KlineProvider(cfg)
            holder["provider"] = provider
        # demo/ths/tick 不用于后台网络补全：ths 会抢窗口，demo 是伪造数据。
        if provider.source not in {"tq", "akshare"}:
            return None
        code = canonical_period(period)
        start_text = start.strftime("%Y-%m-%d %H:%M:%S")
        end_text = end.strftime("%Y-%m-%d %H:%M:%S")
        # 天勤 30/60/240 分钟是墙上整点，单拉 60 分钟会落在槽外。补全时顺手把
        # 同一家的 15 分钟也拉到本地，KlineProvider 才能用短周期按连续交易时间重拼。
        if provider.source == "tq":
            try:
                if int(code) >= 30:
                    provider.fetch(
                        symbol,
                        "15",
                        keep_history=True,
                        start=start_text,
                        end=end_text,
                        force_download=True,
                    )
            except Exception as exc:  # noqa: BLE001 - 低周期拉不到仍尝试原周期
                logger.debug("网络补全先拉 15 分钟失败 {} {}: {}", symbol, code, exc)
        return provider.fetch(
            symbol,
            code,
            keep_history=True,
            start=start_text,
            end=end_text,
            force_download=True,
        )

    return load


def default_history_sources(
    cfg: dict[str, Any] | None = None,
    *,
    include_tick: bool = True,
    include_remote: bool = True,
) -> tuple[HistorySource, ...]:
    """默认补全顺序：本地K线库 → 本地tick合成K线库 → 网络历史源。"""
    box = cfg or {}
    sources: list[HistorySource] = [HistorySource("local", _local_loader(box))]
    if include_tick:
        sources.append(HistorySource("tick", _tick_loader(box)))
    if include_remote:
        sources.append(HistorySource("remote", _remote_loader(box)))
    return tuple(sources)


class ChartBackfillService:
    """后台构建完整时间槽 K 线并补缺。

    用法：
        service = ChartBackfillService(cfg)
        job_id = service.submit(symbol, period, start, end, on_done=callback)
        # 界面线程收到 callback(result) 后使用 result.series
        service.shutdown()

    也可以同步调用 build(...)，适合单元测试或不能开线程的场景。
    """

    def __init__(
        self,
        cfg: dict[str, Any] | None = None,
        *,
        sources: tuple[HistorySource, ...] | list[HistorySource] | None = None,
    ) -> None:
        self.cfg = dict(cfg or {})
        self.sources = tuple(sources) if sources is not None else default_history_sources(self.cfg)
        self._queue: queue.Queue[tuple[str, BackfillRequest, threading.Event] | None] = queue.Queue()
        self._jobs: dict[str, _Job] = {}
        self._jobs_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._worker,
            name="ChartBackfill",
            daemon=True,
        )
        self._thread.start()

    # ---------- 同步 / 异步入口 ----------
    def build(
        self,
        symbol: str,
        period: str,
        start: Any,
        end: Any,
        *,
        include_night: bool = True,
    ) -> BackfillResult:
        """同步构建并返回补全结果。"""
        request = BackfillRequest(symbol, period, start, end, include_night=include_night)
        return self._execute("", request, threading.Event())

    def submit(
        self,
        symbol: str,
        period: str,
        start: Any,
        end: Any,
        *,
        include_night: bool = True,
        on_done: Callable[[BackfillResult], None] | None = None,
        on_error: Callable[[str, str], None] | None = None,
    ) -> str:
        """把任务排到后台线程，立刻返回 job_id，不阻塞界面。"""
        request = BackfillRequest(symbol, period, start, end, include_night=include_night)
        job_id = uuid.uuid4().hex[:12]
        job = _Job(request=request, on_done=on_done, on_error=on_error)
        with self._jobs_lock:
            self._jobs[job_id] = job
        self._queue.put((job_id, request, job.cancel))
        return job_id

    def cancel(self, job_id: str) -> bool:
        """请求取消一个任务；正在执行的数据源返回后会停止继续补全。"""
        with self._jobs_lock:
            job = self._jobs.get(job_id)
        if job is None or job.done.is_set():
            return False
        job.cancel.set()
        return True

    def cancel_all(self) -> int:
        count = 0
        with self._jobs_lock:
            jobs = list(self._jobs.values())
        for job in jobs:
            if not job.done.is_set():
                job.cancel.set()
                count += 1
        return count

    def wait(self, job_id: str, timeout: float | None = None) -> BackfillResult | None:
        """等待任务结束；超时返回 None。"""
        with self._jobs_lock:
            job = self._jobs.get(job_id)
        if job is None:
            return None
        if not job.done.wait(timeout):
            return None
        return job.result

    def shutdown(self, timeout: float = 2.0) -> None:
        """停止后台线程；未开始的任务全部按取消处理。"""
        self._stop.set()
        self.cancel_all()
        self._queue.put(None)
        self._thread.join(timeout)

    # ---------- 执行 ----------
    def _worker(self) -> None:
        while not self._stop.is_set():
            item = self._queue.get()
            if item is None:
                break
            job_id, request, cancel = item
            with self._jobs_lock:
                job = self._jobs.get(job_id)
            if job is None:
                continue
            result = self._execute(job_id, request, cancel)
            job.result = result
            job.done.set()
            self._notify(job, job_id, result)

    def _notify(self, job: _Job, job_id: str, result: BackfillResult) -> None:
        if result.error and job.on_error is not None:
            try:
                job.on_error(job_id, result.error)
            except Exception as exc:  # noqa: BLE001 - 回调异常不能拖垮后台线程
                logger.warning("K线补全 on_error 回调异常: {}", exc)
        if job.on_done is not None:
            try:
                job.on_done(result)
            except Exception as exc:  # noqa: BLE001
                logger.warning("K线补全 on_done 回调异常: {}", exc)

    def _empty_series(self, request: BackfillRequest) -> ChartSeries:
        slots = pd.DatetimeIndex([], name="datetime")
        bars = _empty_bars(slots)
        return _assemble(
            request.symbol,
            request.period,
            request.start,
            request.end,
            slots,
            bars,
        )

    def _execute(
        self,
        job_id: str,
        request: BackfillRequest,
        cancel: threading.Event,
    ) -> BackfillResult:
        started = time.perf_counter()
        try:
            series = build_chart_series(
                request.symbol,
                request.period,
                request.start,
                request.end,
                None,
                cfg=self.cfg,
                include_night=request.include_night,
            )
        except Exception as exc:  # noqa: BLE001 - 时间轴自身失败也不抛给界面线程
            logger.warning("构建K线时间轴失败 {} {}: {}", request.symbol, request.period, exc)
            return BackfillResult(
                job_id=job_id,
                request=request,
                series=self._empty_series(request),
                error=str(exc),
                elapsed_ms=(time.perf_counter() - started) * 1000.0,
            )

        attempts: list[BackfillAttempt] = []
        added_total = 0
        cancelled = False

        if cancel.is_set():
            cancelled = True
        elif series.expected_n > 0:
            for source in self.sources:
                if series.complete:
                    break
                if cancel.is_set():
                    cancelled = True
                    break
                try:
                    raw = source.loader(
                        request.symbol,
                        request.period,
                        request.start,
                        request.end,
                    )
                except Exception as exc:  # noqa: BLE001 - 单个源失败继续下一个
                    attempts.append(
                        BackfillAttempt(source=source.name, error=str(exc))
                    )
                    continue
                if raw is None or len(raw) == 0:
                    attempts.append(BackfillAttempt(source=source.name))
                    continue
                clean = normalize_chart_bars(raw, period=request.period)
                read_n = int(len(clean)) if clean is not None else 0
                before_missing = series.missing_n
                series = merge_chart_series(series, clean)
                added = int(before_missing - series.missing_n)
                added_total += added
                attempts.append(
                    BackfillAttempt(
                        source=source.name,
                        read_n=read_n,
                        added_n=added,
                    )
                )
                if cancel.is_set():
                    cancelled = True
                    break

        return BackfillResult(
            job_id=job_id,
            request=request,
            series=series,
            attempts=tuple(attempts),
            added_n=added_total,
            cancelled=cancelled,
            elapsed_ms=(time.perf_counter() - started) * 1000.0,
        )
