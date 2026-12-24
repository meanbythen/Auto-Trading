"""P4 拆分：策略 dispatcher + tick/bar 事件 handler + 盘中止损工具函数。

从 runner.py 迁出的模块级常量/函数 + Mixin 方法：

模块级函数（scan_symbol 和事件 handler 都在用）：
  _INTRADAY_STOP_RETRY_SEC, _ENTRY_BAR_GRACE_SEC
  _entry_dt, _bar_start, _intraday_stop_decision, _is_near_close_window

StrategyDispatcherMixin 方法（8 个）：
  _strategy_for, _strategy_cfg_for, _evaluate_symbol
  _should_publish_tick, _mark_tick_published
  setup_schedule
  _on_tick_update_handler, _on_bar_closed_handler

所有方法体保持原样。self.cfg / self.strategy / self.events / self.trader_capabilities
等属性由 Runner __init__ 初始化。
"""

from __future__ import annotations

import schedule
import time
from datetime import datetime, timedelta
from typing import Any

import pandas as pd
from loguru import logger

from src.data.periods import canonical_period, period_label
from src.kernel.commands import EXECUTE
from src.kernel.events import INTRADAY_STOP
from src.strategy import StrategyAction, StrategyDecision
from src.strategy.types import (
    STOP_MODE_TOUCH,
    normalize_stop_mode,
    stop_triggered,
)

# ── 模块级常量 ────────────────────────────────────────

_INTRADAY_STOP_RETRY_SEC = 120.0
# 开仓就在这根开盘后几十秒内（正常是收线后下一轮扫描成交）时，仍允许判这根；
# 超出这个宽限说明这根里有较长一段是开仓前的行情，整根跳过，避免被进场前的针扫掉。
_ENTRY_BAR_GRACE_SEC = 60.0


# ── 模块级函数 ────────────────────────────────────────


def _entry_dt(pos: Any) -> datetime | None:
    """程序账的开仓时刻；没有或解析不了返回 None（盘中判定按保守跳过处理）。"""
    raw = getattr(pos, "opened_at", None)
    if not raw:
        return None
    try:
        stamp = pd.Timestamp(raw)
    except (TypeError, ValueError):
        return None
    if pd.isna(stamp):
        return None
    if getattr(stamp, "tzinfo", None) is not None:
        stamp = stamp.tz_localize(None)
    return stamp.to_pydatetime()


def _bar_start(bar_label: Any, period: str) -> datetime | None:
    """右标签 K 线的开始时刻。日线/周线或解析失败返回 None。"""
    code = canonical_period(period)
    if not code.isdigit():
        return None
    try:
        stamp = pd.Timestamp(bar_label)
    except (TypeError, ValueError):
        return None
    if pd.isna(stamp):
        return None
    if getattr(stamp, "tzinfo", None) is not None:
        stamp = stamp.tz_localize(None)
    return stamp.to_pydatetime() - timedelta(minutes=int(code))


def _intraday_stop_decision(
    leg: Any,
    symbol: str,
    pos: Any,
    forming: Any,
    *,
    period: str,
) -> StrategyDecision | None:
    """
    持仓期间用还在走的那根 K 线判一次「触及止损」。

    止损线仍只由已收盘 K 线算出（存在持仓的 trail_stop / initial_stop 上），
    forming 只负责碰线：最高/最低越过止损位就平，不再等这根收线。
    开仓那根若含较长一段开仓前行情（超过宽限 60 秒），整根跳过，避免刚进场就被进场前的针扫掉；
    正常「收线后下一轮扫描成交」只差几秒，这根照判，和回测的成交根一致。
    """
    if pos is None:
        return None
    side = str(getattr(pos, "side", "flat") or "flat")
    if side not in {"long", "short"}:
        return None
    if normalize_stop_mode(getattr(leg, "stop_mode", "touch")) != STOP_MODE_TOUCH:
        return None
    if forming is None or len(forming) == 0:
        return None
    stop = float(getattr(pos, "trail_stop", 0) or getattr(pos, "initial_stop", 0) or 0)
    if stop <= 0:
        return None
    bar_start = _bar_start(forming.index[-1], period)
    if bar_start is None:
        return None
    entry = _entry_dt(pos)
    if entry is None or entry > bar_start + timedelta(seconds=_ENTRY_BAR_GRACE_SEC):
        return None
    row = forming.iloc[-1]
    try:
        high = float(row["high"])
        low = float(row["low"])
        close = float(row["close"])
    except (TypeError, ValueError, KeyError):
        return None
    if pd.isna(high) or pd.isna(low) or pd.isna(close):
        return None
    if not stop_triggered(
        side=side, stop=stop, close=close, high=high, low=low, mode=STOP_MODE_TOUCH
    ):
        return None
    label = str(getattr(leg, "label", "") or getattr(leg, "engine", "") or "策略")
    return StrategyDecision(
        StrategyAction.CLOSE,
        symbol,
        f"{label}止损 {stop:.2f} 盘中触及离场",
        stop_price=stop,
        entry_price=float(getattr(pos, "entry_price", 0) or 0),
        meta={"intraday_stop": True, "bar_id": str(forming.index[-1])},
    )


def _is_near_close_window(now: datetime | None = None) -> bool:
    """现在是否在某个品种的收盘前 10 分钟窗口里。

    用来决定 forming K 线推送是否高频。DCE 日盘 15:00 收 → 14:50-15:00；
    燃油夜盘 23:00 收 → 22:50-23:00。取两个窗口的并集。
    """
    now = now or datetime.now()
    t = now.time()
    # 日盘收盘前 10 分钟（14:50 - 15:00）
    if t.hour == 14 and t.minute >= 50:
        return True
    # 夜盘收盘前 10 分钟（22:50 - 23:00）
    if t.hour == 22 and t.minute >= 50:
        return True
    # 日盘中间休市不做；夜盘中间休息段是 02:30-09:00，不在任何收盘前窗口
    return False


# ── StrategyDispatcherMixin ──────────────────────────────


class StrategyDispatcherMixin:
    """策略 dispatcher + tick/bar 事件 handler + 盘中止损。"""

    # ── 策略定位 ──────────────────────────────────────

    def _strategy_for(self, symbol: str) -> Any:
        """这个品种该用哪条策略腿。单策略时就是原来的全局策略。"""
        picker = getattr(self.strategy, "strategy_for", None)
        if callable(picker):
            return picker(symbol)
        return self.strategy

    def _strategy_cfg_for(self, symbol: str) -> dict[str, Any] | None:
        """这个品种的腿配置；没有腿路由时返回 None，回溯仍用全局配置。"""
        getter = getattr(self.strategy, "cfg_for", None)
        return getter(symbol) if callable(getter) else None

    def _evaluate_symbol(
        self,
        symbol: str,
        bars: Any,
        *,
        trail_bars: Any = None,
        trend_bars: Any = None,
        now: datetime | None = None,
        forming: Any = None,
    ) -> StrategyDecision:
        """调用正式策略（P3：统一走 StrategyBase.dispatch_evaluate，自动过滤 kwargs）。

        以前这里用 uses_trend_bars 反射 + _evaluate_accepts 签名探测 + 手工拼 kwargs，
        现在 dispatch_evaluate 自动根据 strategy.evaluate 签名过滤，一行搞定。
        """
        target = self._strategy_for(symbol)
        return target.dispatch_evaluate(
            symbol,
            bars,
            now=now,
            trail_bars=trail_bars,
            trend_bars=trend_bars,
            forming=forming,
        )

    # ── tick 推送节流 ──────────────────────────────────

    def _should_publish_tick(self, symbol: str) -> bool:
        """节流判断：收盘前 10 分钟每轮 scan 都推送，其余 30 秒最多一次。"""
        if _is_near_close_window():
            return True
        last = self._tick_throttle.get(str(symbol).lower(), 0.0)
        return time.monotonic() - last >= self._tick_throttle_sec

    def _mark_tick_published(self, symbol: str) -> None:
        self._tick_throttle[str(symbol).lower()] = time.monotonic()

    # ── 定时登录 ──────────────────────────────────────

    def setup_schedule(self) -> None:
        """注册每日登录时间点。柜台通道不点交易软件，所以不注册这些钟点。"""
        if self.trader_capabilities.orders_via_broker:
            logger.info("执行通道直接连柜台，跳过 GUI 定时登录")
            return
        times = self.cfg.get("schedule", {}).get("login_times", [])
        for t in times:
            schedule.every().day.at(t).do(self.do_login)
            logger.info("已注册每日登录时间: {}", t)

    # ── 事件驱动 handler ─────────────────────────────────

    def _queue_execute(self, decision: Any, *, reason: str = "") -> bool:
        """把策略决策丢进命令队列，由调度线程再 _execute。

        原理：CTP 行情回调线程里若直接下单，会与扫描线程抢共享状态；
        评估仍可在旁路同步做，真正报单只走 CommandBus，与回测「收盘后下一拍」对齐。
        """
        ok = bool(self.commands.post(EXECUTE, {"decision": decision, "reason": reason}))
        if not ok:
            logger.warning("命令队列已满，丢弃待执行决策（{}）", reason or "未注明")
        return ok

    def _on_tick_update_handler(self, event) -> None:
        """
        TICK_UPDATE handler：forming K 线实时止损 + 实时盯市更新当日盈亏。

        publish_safe 同步调用 → handler 在 publish 栈里立即执行 → 零额外延迟。
        不跑完整 scan_once，只调 _intraday_stop_decision 判触线。
        """
        # ── 始终更新：本地 MTM 算当日盈亏（不等柜台轮询） ──
        self._update_daily_pnl_mtm()

        if not self._realtime_stop_enabled:
            return
        if self._orders_paused:
            return
        symbol = str(event.data.get("symbol") or "")
        if not symbol or self._symbol_is_flat(symbol):
            return
        leg = self._strategy_for(symbol)
        pos = self._position_for(symbol)
        if pos is None or str(getattr(pos, "side", "flat")) == "flat":
            return
        # event.data 里已经带了 forming bar 的 high/low/close
        forming_high = float(event.data.get("high") or 0)
        forming_low = float(event.data.get("low") or 0)
        forming_close = float(event.data.get("close_price") or 0)
        if forming_high <= 0 or forming_low <= 0:
            return
        period = str(getattr(leg, "timeframe", "15") or "15")
        # 构造一个极简 forming bar（只有 high/low/close + index[-1]）
        # _intraday_stop_decision 需要 forming.index[-1] 和 forming.iloc[-1]
        try:
            bar_id = str(event.data.get("bar_id") or datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            forming_df = pd.DataFrame(
                {"open": [0], "high": [forming_high], "low": [forming_low], "close": [forming_close]},
                index=pd.DatetimeIndex([pd.Timestamp(bar_id)]),
            )
            # ── on_tick_update 前置钩子（先让策略自己决定要不要做盘中动作） ──
            # 返回 StrategyDecision 就立即 _execute；返回 None 时走下面的硬编码止损兜底
            _hook_decision = None
            try:
                hook = getattr(leg, "on_tick_update", None)
                if callable(hook):
                    _hook_decision = hook(symbol, forming_df)
            except Exception as _exc:  # noqa: BLE001 - 钩子异常不影响硬编码止损
                logger.debug("TICK_UPDATE on_tick_update 钩子异常（继续硬编码止损）: {}", _exc)
            if _hook_decision is not None:
                # 钩子自己发信号：排队到调度线程再走完整风控链
                self._queue_execute(_hook_decision, reason=f"tick_hook:{symbol}")
                return  # 钩子已处理，不走下面的硬编码止损兜底
            # ── 兜底：硬编码 forming 触线止损（不覆盖策略钩子返回） ──
            decision = _intraday_stop_decision(
                leg, symbol, pos, forming_df, period=period
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("TICK_UPDATE handler 评估 forming 止损失败: {}", exc)
            return
        if decision is None:
            return
        bar_id = str((decision.meta or {}).get("bar_id") or "")
        last = self._intraday_stop_sent.get(symbol)
        too_soon = (
            last is not None
            and last[0] == bar_id
            and time.monotonic() - last[1] < _INTRADAY_STOP_RETRY_SEC
        )
        if too_soon:
            return
        # 平仓决策排队；真正报单在调度线程（禁止 MD 回调线程直接 _execute）
        self._queue_execute(decision, reason=f"intraday_stop:{symbol}")
        self._record_event(
            "intraday_stop_event",
            symbol=symbol,
            stop=decision.stop_price,
            bar_id=bar_id,
            reason="tick_update_handler",
        )
        self.events.publish_safe(
            INTRADAY_STOP,
            {"symbol": symbol, "stop": decision.stop_price, "bar_id": bar_id},
            suppress_log=True,
        )

    # ── 实时盯市（本地 MTM） ──────────────────────────────

    def _update_daily_pnl_mtm(self) -> None:
        """
        用 tick + 本地持仓估算「今日盯市」展示值，**不写日亏熔断**。

        华泰熔断只认柜台 broker_day_pnl（见 daily_pnl_authority / ctp_sync）。
        这里只把本地 MTM 挂到 bot.local_mark_pnl，给界面兜底，避免 5 秒覆盖熔断。
        """
        now = time.monotonic()
        last = getattr(self, "_last_mtm_pnl_update", 0.0)
        if now - last < 5.0:
            return
        try:
            positions = getattr(self.strategy, "positions", {}) or {}
            if not positions:
                return
            from src.account.daily_pnl_authority import realized_pnl
            from src.account.signal_book import load_book

            book = load_book(self.root) if hasattr(self, "root") else None
            if book is None:
                return
            realized = realized_pnl(book)
            unrealized = 0.0
            for sym, pos in positions.items():
                side = str(getattr(pos, "side", "flat") or "flat")
                if side == "flat":
                    continue
                volume = float(getattr(pos, "volume", 0) or 0)
                if volume <= 0:
                    continue
                entry = float(getattr(pos, "entry_price", 0) or 0)
                if entry <= 0:
                    continue
                try:
                    current = float(self.kline.latest_price(str(sym)) or 0)
                except Exception:  # noqa: BLE001
                    current = 0.0
                if current <= 0:
                    continue
                try:
                    mult = float(self.sizer.multiplier_for(str(sym)) or 1.0)
                except Exception:  # noqa: BLE001
                    mult = 1.0
                direction = 1.0 if side == "long" else -1.0
                unrealized += round((current - entry) * volume * mult * direction, 2)
            # 仅展示：不调用 set_daily_pnl / apply_fuse。
            self.local_mark_pnl = round(realized + unrealized, 2)
            self._last_mtm_pnl_update = now
        except Exception as exc:  # noqa: BLE001 - MTM 失败不影响主流程
            logger.debug("本地 MTM 展示盈亏失败（熔断仍跟柜台/账本）: {}", exc)

    def _closed_trend_bars(self, symbol: str, leg: Any) -> Any:
        """策略另外要的那档 K 线。最后一根还在走的去掉；拉不到就返回空。"""
        trend_tf = getattr(leg, "trend_timeframe", None)
        signal_tf = getattr(leg, "timeframe", "")
        if not (
            getattr(leg, "uses_trend_bars", False)
            and trend_tf
            and str(trend_tf) != str(signal_tf)
        ):
            return None
        try:
            from src.data.periods import drop_forming_bar

            trend_bars = self.kline.fetch(symbol, period=str(trend_tf))
            return drop_forming_bar(trend_bars, period=str(trend_tf))
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "{} 的{}没拿到，这一轮看不清方向，不开新仓: {}",
                symbol,
                period_label(str(trend_tf)),
                exc,
            )
            return None

    def _on_bar_closed_handler(self, event) -> None:
        """K 线收盘。扫描自己会评估；只有柜台行情通知的收盘才在这里提前评估。"""
        source = str(event.data.get("source") or "")
        # 扫描线程发布的收盘，如果在这里先跑一遍策略，策略会立刻把这根记成已处理。
        # 同一轮扫描再看这根，就只剩「已经处理过」，跳空、滑点、乖离都来不及写下来。
        # 柜台逐笔行情不等下一轮扫描，仍走下面的提前评估。
        if source != "ctp_md":
            return
        try:
            self._on_ctp_bar_closed(event)
        except Exception as exc:  # noqa: BLE001 - 出错也要把原因留下，不能只剩「已经处理过」
            symbol = str(event.data.get("symbol") or "")
            bar_label = str(event.data.get("bar_label") or "")
            logger.warning(
                "{} 收盘后检查开仓时出错，原因：{}",
                symbol or "未知合约",
                exc,
            )
            note = getattr(self, "_remember_open_refusal", None)
            if callable(note):
                note(symbol, f"收盘后检查开仓时出错：{exc}", bar_label)
            clearer = getattr(getattr(self, "strategy", None), "clear_signaled_bar", None)
            if callable(clearer) and symbol and bar_label:
                clearer(symbol, expected_bar_id=bar_label)

    def _on_ctp_bar_closed(self, event) -> None:
        """
        柜台行情通知这根 K 线已经收盘：马上评估，开仓放进队列。

        调度线程再跑下单前的检查（手数、乖离、滑点）。这里不直接报单。
        同一根在本轮扫描里只评估一次，避免和扫描线程各下一单。
        """
        if self._orders_paused:
            return
        symbol = str(event.data.get("symbol") or "")
        if not symbol:
            return
        bar_label = str(event.data.get("bar_label") or "")
        bar_key = (symbol.lower(), bar_label)
        # 防重：这根 K 线之前处理过（tick 触发后 scan_interval 又触发同一根）
        if bar_key in self._bar_closed_this_scan:
            return

        closed = event.data.get("closed")
        # tick 触发 BAR_CLOSED 时 closed 缺失——自己拉
        if closed is None or len(closed) == 0:
            leg = self._strategy_for(symbol)
            signal_tf = str(getattr(leg, "timeframe", "15") or "15")
            try:
                bars = self.kline.fetch(symbol, period=signal_tf)
                from src.data.periods import drop_forming_bar
                closed = drop_forming_bar(bars, period=signal_tf)
                if closed is None or len(closed) == 0:
                    return
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "BAR_CLOSED handler (tick 触发) 拉历史 K 线失败 {}: {}",
                    symbol, exc,
                )
                return
        else:
            leg = self._strategy_for(symbol)

        # 先调可选钩子 on_bar_closed（子类策略覆盖才有意义）
        hook = getattr(leg, "on_bar_closed", None)
        decision = None
        if callable(hook):
            try:
                decision = hook(symbol, closed)
            except Exception as exc:  # noqa: BLE001
                logger.warning("BAR_CLOSED handler 调 on_bar_closed 异常: {}", exc)
                decision = None

        # 钩子没给信号 → 走通用 evaluate（绝大多数策略的路径）
        if decision is None:
            decision = self._evaluate_symbol(
                symbol,
                closed,
                trend_bars=self._closed_trend_bars(symbol, leg),
            )
        # 让后面的开仓筛选用上这根已收盘 K 线。过滤在算出手数和风控之后才拦。
        if closed is not None:
            book = getattr(self, "_last_signal_bars", None)
            if isinstance(book, dict):
                book[symbol] = closed

        if decision is None:
            self._bar_closed_this_scan.add(bar_key)
            return

        # HOLD/FLATTEN 也算有效返回，标记防重但不立即执行（清仓走 scan_symbol 自己的清仓逻辑）
        if getattr(decision, "action", None) in (StrategyAction.HOLD, StrategyAction.FLATTEN):
            # 发散判断缺开仓即时价时，让紧接的定时扫描补 forming 快照；收敛本身
            # 不带这个标记，仍按「本根已处理」结束，避免同根反复等待。
            if not (getattr(decision, "meta", None) or {}).get("retry_same_bar"):
                self._bar_closed_this_scan.add(bar_key)
            return
        # 先标记防重，再排队发单：避免扫描线程与调度线程对同一根重复开仓。
        self._bar_closed_this_scan.add(bar_key)
        queued = self._queue_execute(
            decision,
            reason=f"bar_closed:{symbol}:{bar_label}",
        )
        if not queued:
            logger.warning(
                "BAR_CLOSED | {} [{}] 决策未能入队，本根已标记防重",
                symbol,
                bar_label,
            )
            return
        logger.info(
            "BAR_CLOSED | {} [{}] → {} | 来源={} | bar={} | 已排队待调度线程执行",
            symbol,
            bar_label,
            decision.action.value if hasattr(decision.action, "value") else decision.action,
            event.data.get("source", "scan"),
            bar_label,
        )
