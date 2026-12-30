"""共享行情源：多页面读取同一批 CTP 行情连接，不重复登录、不互相顶掉订阅。

- 交易台 / 常驻程序启动的 CtpMdClient 注册进来；
- 图表页只通过本对象取五档盘口并「追加订阅」当前合约，不自己登录行情；
- 多个源同时存在时，取该合约行情时间最鲜的一条；
- 每个消费者（owner）记录自己想看的合约；交易台重订时使用联合订阅集合，
  图表页临时切换到别的合约不会覆盖策略腿订阅。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Iterable

from loguru import logger

from src.trader.ctp_logic import program_symbol, symbol_key


def _dedupe(symbols: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for raw in symbols:
        program = program_symbol(str(raw or "").strip())
        key = symbol_key(program)
        if not program or not key or key in seen:
            continue
        seen.add(key)
        result.append(program)
    return result


class QuoteFeed:
    """线程安全的共享行情读取与订阅协调器。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sources: dict[str, Any] = {}
        self._desired: dict[str, list[str]] = {}

    # ---------- 数据源管理 ----------
    def register_source(self, name: str, md: Any) -> bool:
        if md is None or not name:
            return False
        with self._lock:
            if self._sources.get(name) is md:
                return False
            self._sources[name] = md
            desired = self._union_locked()
        if desired:
            self._ensure_source(md, desired)
        return True

    def unregister_source(self, name: str, md: Any | None = None) -> bool:
        with self._lock:
            current = self._sources.get(name)
            if current is None:
                return False
            if md is not None and current is not md:
                return False
            self._sources.pop(name, None)
            return True

    def sources(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._sources)

    def has_sources(self) -> bool:
        with self._lock:
            return bool(self._sources)

    def discover(self, context: Any) -> bool:
        """从运行上下文发现常驻程序的 CTP 行情 client；不新建连接。"""
        changed = False
        worker = getattr(context, "worker", None)
        running = bool(getattr(context, "running", False))
        bot = getattr(worker, "bot", None) if worker is not None else None
        md = getattr(bot, "_md_client", None) if bot is not None else None
        if running and md is not None:
            changed = self.register_source("resident", md) or changed
        else:
            changed = self.unregister_source("resident") or changed
        return changed

    # ---------- 订阅协调 ----------
    def _union_locked(self, primary: str | None = None) -> list[str]:
        merged: list[str] = []
        if primary is not None and primary in self._desired:
            merged.extend(self._desired[primary])
        for owner, symbols in self._desired.items():
            if owner == primary:
                continue
            merged.extend(symbols)
        return _dedupe(merged)

    def update_symbols(self, owner: str, symbols: Iterable[str]) -> list[str]:
        """记录某个消费者想看的合约，返回所有消费者的联合集合（owner 排前）。"""
        normalized = _dedupe(symbols)
        with self._lock:
            self._desired[owner] = normalized
            return self._union_locked(owner)

    def clear_owner(self, owner: str) -> list[str]:
        with self._lock:
            self._desired.pop(owner, None)
            return self._union_locked()

    def desired_symbols(self, owner: str | None = None) -> list[str]:
        with self._lock:
            if owner is not None:
                return list(self._desired.get(owner, []))
            return self._union_locked()

    @staticmethod
    def _ensure_source(md: Any, symbols: list[str]) -> None:
        if not symbols:
            return
        ensure = getattr(md, "ensure_subscribed", None)
        if not callable(ensure):
            return
        try:
            ensure(symbols)
        except Exception as exc:  # noqa: BLE001 - 订阅失败由各源后续重试
            logger.debug("共享行情追加订阅失败: {}", exc)

    def _ensure_all_sources(self, symbols: list[str]) -> None:
        with self._lock:
            sources = list(self._sources.values())
        for md in sources:
            self._ensure_source(md, symbols)

    def request_symbols(self, owner: str, symbols: Iterable[str]) -> list[str]:
        """更新某消费者合约并追加订阅到现有全部行情源（不替换已有订阅）。"""
        normalized = _dedupe(symbols)
        with self._lock:
            self._desired[owner] = normalized
            union = self._union_locked()
        self._ensure_all_sources(normalized)
        return union

    def ensure_symbols(self, owner: str | None = None) -> None:
        """把某个消费者（或全部）当前想要的合约补订到已注册行情源。"""
        with self._lock:
            if owner is None:
                symbols = self._union_locked()
            else:
                symbols = list(self._desired.get(owner, []))
        self._ensure_all_sources(symbols)

    # ---------- 读取行情 ----------
    def _best_source_locked(self, symbol: str) -> tuple[str, Any, dict[str, Any], float] | None:
        best: tuple[str, Any, dict[str, Any], float] | None = None
        for name, md in self._sources.items():
            getter = getattr(md, "latest_for", None)
            if not callable(getter):
                continue
            try:
                row = getter(symbol)
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(row, dict) or not row:
                continue
            stale_getter = getattr(md, "stale_seconds_for", None)
            try:
                stale = float(stale_getter(symbol)) if callable(stale_getter) else 0.0
            except Exception:  # noqa: BLE001
                stale = 9999.0
            if best is None or stale < best[3]:
                best = (name, md, row, stale)
        return best

    def _best_source(self, symbol: str) -> tuple[str, Any, dict[str, Any], float] | None:
        with self._lock:
            return self._best_source_locked(symbol)

    def latest_for(self, symbol: str) -> dict[str, Any] | None:
        chosen = self._best_source(symbol)
        return dict(chosen[2]) if chosen is not None else None

    def stale_seconds_for(self, symbol: str) -> float:
        chosen = self._best_source(symbol)
        if chosen is None:
            return 9999.0
        return chosen[3]

    def source_name_for(self, symbol: str) -> str:
        chosen = self._best_source(symbol)
        return chosen[0] if chosen is not None else ""

    def wait_for_quote(self, symbol: str, timeout: float = 0.0) -> dict[str, Any] | None:
        """测试/工具用：若指定 timeout 则短暂轮询等待行情到达。"""
        deadline = time.time() + max(0.0, float(timeout))
        while True:
            row = self.latest_for(symbol)
            if row is not None or time.time() >= deadline:
                return row
            time.sleep(0.02)
