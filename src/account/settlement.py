"""每日结算价：逐日盯市盈亏日历要用的结算价缓存。

功能：按合约取每个交易日的结算价（交易所口径），优先读本地缓存
`data/settlement_prices.json`，缺最新日期时向新浪日线补一次（日线里带结算价 s 字段）。

用法：账户统计刷新前调用 `settlements_for_book(book, root)`，把返回的
`{合约: {"2026-12-25": 8575.0, ...}}` 传给 `analyze_book(..., settlements=...)`。
本模块只提供结算价，盈亏怎么算在 `signal_stats._mtm_daily` 里，方便离线测试。
"""

from __future__ import annotations

import json
import time
from datetime import date
from pathlib import Path
from typing import Any, Callable

CACHE_NAME = "settlement_prices.json"
# 同一缓存文件 10 分钟内不重复联网刷新（避免页面每次刷新都等网络；新结算价晚点到会再补）。
_REFRESH_INTERVAL_SEC = 600.0
_SINA_DAILY_URL = (
    "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/=/"
    "InnerFuturesNewService.getDailyKLine"
)


def cache_path(root: str | Path) -> Path:
    """结算价缓存文件：<root>/data/settlement_prices.json。"""
    return Path(root) / "data" / CACHE_NAME


def fetch_sina_daily_settlement(symbol: str, *, timeout: float = 3.0) -> dict[str, float]:
    """向新浪日线取某合约的每日结算价：{交易日: 结算价}。失败抛异常，由调用方决定是否忽略。"""
    import requests

    response = requests.get(_SINA_DAILY_URL, params={"symbol": str(symbol)}, timeout=timeout)
    response.raise_for_status()
    text = response.text
    start = text.find("=(")
    end = text.rfind(");")
    if start < 0 or end <= start:
        raise RuntimeError("新浪日线返回格式不对，取不到结算价")
    rows = json.loads(text[start + 2 : end])
    out: dict[str, float] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        day = str(row.get("d") or "")[:10]
        raw_settle = row.get("s")
        if not isinstance(raw_settle, (int, float, str)):
            continue
        try:
            settle = float(raw_settle)
        except (TypeError, ValueError):
            continue
        if len(day) == 10 and settle > 0:
            out[day] = settle
    return out


def load_cache(path: Path) -> dict[str, dict[str, float]]:
    """读结算价缓存；文件坏了/没有就当作空。"""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, float]] = {}
    for symbol, days in raw.items():
        if not isinstance(days, dict):
            continue
        clean: dict[str, float] = {}
        for key, value in days.items():
            try:
                clean[str(key)[:10]] = float(value)
            except (TypeError, ValueError):
                continue
        if clean:
            out[str(symbol)] = clean
    return out


def save_cache(path: Path, table: dict[str, dict[str, float]]) -> None:
    """写结算价缓存（先写临时文件再替换，避免写一半坏掉）。"""
    target = Path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(table, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        tmp.replace(target)
    except OSError:
        return


def _symbol_last_days(book: dict[str, Any]) -> dict[str, str]:
    """每个合约要补到的结算日：最后一笔成交的期货交易日；还持仓的补到当前交易日。"""
    from src.utils.trading_day import futures_trading_day

    out: dict[str, str] = {}
    for row in book.get("trades") or []:
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("symbol") or "").strip()
        text = str(row.get("time") or "")
        if not symbol or not text:
            continue
        try:
            day = futures_trading_day(text)
        except Exception:  # noqa: BLE001
            continue
        key = day.isoformat() if isinstance(day, date) else str(day)[:10]
        if key > out.get(symbol, ""):
            out[symbol] = key
    # 还有持仓没平的：今天的结算价也要（持仓每天盯市）。
    try:
        from src.account.signal_book import _walk_matches

        still = _walk_matches(book)[1]
        today = futures_trading_day()
        today_key = today.isoformat() if isinstance(today, date) else str(today)[:10]
        for lot in still or []:
            if not isinstance(lot, dict):
                continue
            symbol = str(lot.get("symbol") or "").strip()
            if symbol and today_key > out.get(symbol, ""):
                out[symbol] = today_key
    except Exception:  # noqa: BLE001
        pass
    return out


def settlements_for_book(
    book: dict[str, Any] | None,
    root: str | Path | None,
    *,
    fetch: Callable[[str], dict[str, float]] | None = None,
) -> dict[str, dict[str, float]]:
    """
    账本里用到各合约的每日结算价。

    缓存没有这个合约、或缓存最新一天早于账本最后一笔成交日时，补抓一次新浪日线；
    抓不到就沿用缓存里已有的部分（不报错、不阻塞页面）。root 为空或没成交时返回空。
    """
    if not isinstance(book, dict) or root is None:
        return {}
    wanted = _symbol_last_days(book)
    if not wanted:
        return {}
    path = cache_path(root)
    cache = load_cache(path)
    fetch_one = fetch or fetch_sina_daily_settlement
    fresh_cache = False
    try:
        fresh_cache = path.exists() and (time.time() - path.stat().st_mtime) < _REFRESH_INTERVAL_SEC
    except OSError:
        fresh_cache = False
    changed = False
    for symbol, need in wanted.items():
        have = cache.get(symbol) or {}
        if have and max(have) >= need:
            continue
        if have and fresh_cache:
            continue
        try:
            fresh = fetch_one(symbol)
        except Exception:  # noqa: BLE001
            fresh = {}
        if fresh:
            merged = dict(have)
            merged.update({str(k)[:10]: float(v) for k, v in fresh.items()})
            cache[symbol] = merged
            changed = True
    if changed:
        save_cache(path, cache)
    return {symbol: cache.get(symbol) or {} for symbol in wanted}
