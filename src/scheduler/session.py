"""P4 拆分：session 调度 + 多品种时段 + 清仓时刻 + 扫描清单。

从 runner.py 迁出（方法体原样）：
  - _refresh_sessions, _symbol_sessions_for, _symbol_flatten_clocks,
    _symbol_flatten_due, _any_flatten_due, _any_symbol_in_session,
    _scan_session_active
  - _pick_scan_symbols, _refresh_scan_symbols

所有方法体保持原样，self.cfg / self.strategy / self.sessions / self.scan_symbols
等属性由 Runner __init__ 初始化，Mixin 之间通过 self 共享状态。
"""

from __future__ import annotations

from datetime import datetime

from loguru import logger

from src.utils.session_clock import in_trading_sessions

_SESSION_END_GRACE_SEC = 3.0


def in_trading_session(
    sessions: list[list[str]],
    now: datetime | None = None,
    *,
    grace_sec: float = _SESSION_END_GRACE_SEC,
) -> bool:
    """判断当前是否在配置的交易时段内（含收线后很短的宽限，夜盘可跨零点）。"""
    return in_trading_sessions(sessions, now, grace_sec=grace_sec)


class SessionMixin:
    """交易时段/清仓时刻/多品种扫描清单的统一入口。"""

    # ── 清仓时刻管理 ──────────────────────────────────────

    def _refresh_sessions(self) -> None:
        """每轮按当前扫描清单读各品种的时段和清仓时刻。"""
        from src.utils.session_clock import (
            flatten_clocks_for_symbol,
            flatten_times_for_symbol,
            format_session_text,
            parse_hhmm,
            sessions_for_symbol,
        )

        symbols = list(getattr(self, "scan_symbols", None) or []) or [self.default_symbol]
        symbol_sessions: dict[str, list[list[str]]] = {}
        symbol_flats: dict[str, list[str]] = {}
        symbol_modes: dict[str, str] = {}
        for name in symbols:
            symbol_sessions[name] = sessions_for_symbol(self.cfg, name)
            leg_cfg = self._leg_cfg_for(name) or self.cfg
            symbol_flats[name] = flatten_times_for_symbol(leg_cfg, name)
            if self._leg_flatten_on_friday(name):
                symbol_modes[name] = "仅周末/长假前"
        self._symbol_sessions = symbol_sessions
        self._symbol_flatten_times = symbol_flats

        symbol = self._primary_symbol() or (symbols[0] if symbols else "")
        self.sessions = symbol_sessions.get(symbol) or sessions_for_symbol(self.cfg, symbol)
        primary_cfg = self._leg_cfg_for(symbol) or self.cfg
        flats = symbol_flats.get(symbol) or flatten_times_for_symbol(primary_cfg, symbol)
        if hasattr(self.strategy, "entry_sessions"):
            self.strategy.entry_sessions = [
                (parse_hhmm(a), parse_hhmm(b)) for a, b in self.sessions
            ]
        if hasattr(self.strategy, "flatten_times"):
            # 用带清仓方式的列表（周内隔夜 / 只在周末前平）刷新，引擎判断才跟配置一致。
            clocks = flatten_clocks_for_symbol(primary_cfg, symbol)
            clocks.calendar = getattr(self, "holiday_calendar", None)
            self.strategy.flatten_times = clocks
        if hasattr(self.strategy, "bind_symbol_sessions"):
            self.strategy.bind_symbol_sessions(symbol)
        key = "|".join(
            f"{name}:{symbol_sessions.get(name)}:{symbol_flats.get(name)}:{symbol_modes.get(name)}"
            for name in symbols
        )
        if key != self._live_session_key:
            if self._multi_symbol_enabled():
                for name in symbols:
                    logger.info(
                        "{} 交易时段 {} ，清仓 {}{}",
                        name,
                        format_session_text(symbol_sessions.get(name)) or "未写",
                        ",".join(symbol_flats.get(name) or []) or "未写",
                        f"（{symbol_modes[name]}）" if symbol_modes.get(name) else "",
                    )
            else:
                logger.info(
                    "{} 交易时段 {} ，清仓 {}{}",
                    symbol,
                    format_session_text(self.sessions) or "未写",
                    ",".join(flats) or "未写",
                    f"（{symbol_modes[symbol]}）" if symbol_modes.get(symbol) else "",
                )
            self._live_session_key = key

    def _symbol_sessions_for(self, symbol: str) -> list[list[str]]:
        """某个品种自己的交易时段。多品种关闭或没缓存时按品种表重算。"""
        if self._multi_symbol_enabled():
            cached = getattr(self, "_symbol_sessions", None) or {}
            if symbol in cached:
                return cached[symbol]
            from src.utils.session_clock import sessions_for_symbol

            return sessions_for_symbol(self.cfg, symbol)
        return list(getattr(self, "sessions", None) or [])

    def _symbol_flatten_clocks(self, symbol: str) -> list[str]:
        """某个品种自己的清仓钟点。"""
        if self._multi_symbol_enabled():
            cached = getattr(self, "_symbol_flatten_times", None) or {}
            if symbol in cached:
                return list(cached[symbol])
        from src.utils.session_clock import flatten_times_for_symbol

        return list(flatten_times_for_symbol(self._leg_cfg_for(symbol) or self.cfg, symbol))

    def _symbol_flatten_due(self, symbol: str, now: datetime | None = None) -> bool:
        """这个品种现在是不是到自己的收盘清仓钟点了。"""
        from src.utils.session_clock import flatten_times_for_symbol, in_flatten_window

        if not self._leg_flatten_at_close(symbol):
            return False
        clocks = self._symbol_flatten_clocks(symbol)
        if not clocks:
            clocks = list(flatten_times_for_symbol(self._leg_cfg_for(symbol) or self.cfg, symbol))
        # 夜日连续策略只在日盘收盘清仓；这里跟 daily_body.is_flatten_time 保持同一口径。
        try:
            linked = getattr(self._strategy_for(symbol), "_linked", None)
        except Exception:  # noqa: BLE001
            linked = None
        if callable(linked) and linked():
            from src.utils.session_clock import SCOPE_NIGHT, session_kind

            clocks = [clock for clock in clocks if session_kind(clock) != SCOPE_NIGHT]
        return in_flatten_window(
            clocks,
            now or datetime.now(),
            weekend_only=self._leg_flatten_on_friday(symbol),
            closed_days=self._closed_days(),
            calendar=getattr(self, "holiday_calendar", None),
        )

    def _any_flatten_due(self, now: datetime | None = None) -> bool:
        """任一扫描品种到清仓钟点就算。多品种关闭时仍问策略自己。"""
        if self._multi_symbol_enabled():
            symbols = list(getattr(self, "scan_symbols", None) or [])
            return any(self._symbol_flatten_due(name, now) for name in symbols)
        try:
            return bool(self.strategy.is_flatten_time(now))
        except TypeError:
            return bool(self.strategy.is_flatten_time())

    def _any_symbol_in_session(self, symbols: list[str], now: datetime | None = None) -> bool:
        """这些品种里是否至少有一个在自己的交易时段内。"""
        for name in symbols:
            sessions = self._symbol_sessions_for(name)
            if not sessions or in_trading_session(sessions, now):
                return True
        return False

    def _scan_session_active(self, now: datetime | None = None) -> bool:
        """本轮扫描是否还有意义：多品种看各自时段，单品种保持原口径。"""
        if self._multi_symbol_enabled():
            names = list(getattr(self, "scan_symbols", None) or [])
            return self._any_symbol_in_session(names, now) or self._any_flatten_due(now)
        sessions = getattr(self, "sessions", None)
        if not sessions:
            return True
        if in_trading_session(sessions, now):
            return True
        try:
            return bool(self.strategy.is_flatten_time(now))
        except TypeError:
            return bool(self.strategy.is_flatten_time())

    # ── 扫描清单 ────────────────────────────────────────

    def _pick_scan_symbols(self) -> list[str]:
        """
        常驻扫描清单。

        单品种（默认）：当前选中品种 + 程序账上所有非空持仓。
        多品种开关打开：白名单内的空仓品种也扫，选中品种仍排第一。
        只扫当前品种会让「已移出关注列表的旧仓」裸奔，没人止损/收盘清仓。
        """
        out: list[str] = []
        symbols = list(getattr(self, "symbols", None) or [])
        if self._multi_symbol_enabled() and symbols:
            known = {name.lower(): name for name in symbols}
            primary = self._primary_symbol()
            if primary:
                out.append(known.get(primary.lower(), primary))
            wanted = list(getattr(self, "_multi_symbols", None) or symbols)
            warned = getattr(self, "_multi_warned", None)
            if warned is None:
                warned = set()
                self._multi_warned = warned
            for item in wanted:
                symbol = known.get(str(item).strip().lower())
                if symbol is None:
                    key = str(item).strip().lower()
                    if key and key not in warned:
                        warned.add(key)
                        logger.warning(
                            "live.multi_symbol 里的 {} 不在 strategy.symbols，已跳过", item
                        )
                    continue
                if symbol.lower() not in {name.lower() for name in out}:
                    out.append(symbol)
        elif symbols:
            wanted_name = str(self.default_symbol or "").strip().lower()
            current = next(
                (symbol for symbol in symbols if symbol.lower() == wanted_name),
                symbols[0],
            )
            out.append(current)
        seen = {symbol.lower() for symbol in out}
        positions = getattr(self.strategy, "positions", None) or {}
        for name, pos in positions.items():
            side = str(getattr(pos, "side", "flat") or "flat")
            volume = int(getattr(pos, "volume", 0) or 0)
            if side not in ("long", "short") or volume <= 0:
                continue
            symbol = str(name)
            if symbol.lower() in seen:
                continue
            out.append(symbol)
            seen.add(symbol.lower())
        return out

    def _refresh_scan_symbols(self) -> None:
        """重新计算扫描清单；启动恢复、每轮扫描、手工开仓后都可安全调用。"""
        picked = self._pick_scan_symbols()
        if picked != self.scan_symbols:
            logger.info("扫描清单更新: {} → {}", self.scan_symbols, picked)
            self.scan_symbols = picked
