"""CTP 成交去重、成交入账与报单收尾。

方法挂在 FillReconcileMixin 上，共享状态由 TradingBot 提供；本模块不持有运行状态。
"""

from __future__ import annotations

import time
from collections import OrderedDict
from datetime import datetime
from typing import Any

from loguru import logger

from src.ops import journal
from src.strategy import StrategyAction, StrategyDecision
from src.trader.order_timeline import elapsed_ms, now_iso


def ctp_fill_key(
    order_ref: object,
    filled_total: int,
    *,
    trade_id: object = "",
    trade_date: object = "",
    price: float = 0.0,
    volume: int = 0,
) -> str:
    """
    CTP 成交去重键。

    优先用柜台 TradeID（全局唯一）。没有 TradeID 时带上交易日，避免报单号隔天复用
    把夜盘新成交误判成「已经记过」。price/volume 仅保留参数兼容，不参与键。
    """
    del price, volume
    tid = str(trade_id or "").strip()
    if tid:
        return f"ctp:tid:{tid}"
    ref = str(order_ref or "").strip()
    if not ref:
        return ""
    td = str(trade_date or "").strip()
    if td:
        return f"ctp:{td}:{ref}:{int(filled_total)}"
    return f"ctp:{ref}:{int(filled_total)}"


class FillReconcileMixin:
    """柜台回报入账：同一笔只记一次，落账失败不改持仓。"""

    FILL_LOCK_TIMEOUT = 10.0
    _RECENT_FILL_LIMIT = 5000
    # 长跑时旧键可以挤掉，但最近 30 分钟的键永远保留，避免「删半」把刚记过的 TradeID 挤掉后双记。
    _RECENT_FILL_TTL_SEC = 6 * 3600
    _RECENT_FILL_KEEP_SEC = 30 * 60
    # 锁内二级去重：本次运行已经入账的成交键。惰性初始化，避免可变类属性共享。
    _recent_fill_keys: OrderedDict[str, float] | None = None

    def _trim_recent_fill_keys(self, recent: OrderedDict[str, float]) -> None:
        """按时间淘汰去重键：先丢超过 TTL 的，再在超限时只挤掉足够老的。"""
        now = time.monotonic()
        ttl = float(self._RECENT_FILL_TTL_SEC)
        keep = float(self._RECENT_FILL_KEEP_SEC)
        limit = int(self._RECENT_FILL_LIMIT)
        expired = [key for key, stamp in list(recent.items()) if now - float(stamp) > ttl]
        for key in expired:
            recent.pop(key, None)
        while len(recent) > limit:
            oldest_key, oldest_at = next(iter(recent.items()))
            if now - float(oldest_at) < keep:
                # 最近窗口内的键宁可超限，也不为腾位子误删。
                break
            recent.popitem(last=False)

    def _sync_risk_after_fill(
        self,
        decision: StrategyDecision,
        *,
        symbol: str,
        volume: int,
        gross: float,
        fee: float,
    ) -> None:
        """成交后更新风控：统一经 RiskGate（有 GRM 走 on_fill，否则 Guardian）。"""
        from src.risk.gate import RiskGate

        gate = getattr(self, "risk_gate", None)
        if gate is None:
            gate = RiskGate.attach(self)
        pnl = float(
            gross - fee if decision.action == StrategyAction.CLOSE else -fee
        )
        try:
            gate.on_fill(
                side=decision.action.value,
                volume=volume,
                symbol=symbol,
                pnl=pnl,
                leg_name=str(getattr(decision, "leg_name", "") or symbol),
            )
        except Exception as exc:  # noqa: BLE001
            if gate.uses_global():
                logger.debug("[RiskGate] on_fill 失败（忽略）: {}", exc)
                return
            logger.exception("风控净仓同步失败: {}", exc)
            message = f"风控净仓同步失败，已停止开新仓，请人工核对：{exc}"
            try:
                self.risk.set_halt("risk_sync_failed", message)
                save = getattr(self.risk, "save_state", None)
                if callable(save):
                    save()
            except Exception:  # noqa: BLE001
                pass
            trader = getattr(self, "trader", None)
            mark = getattr(trader, "mark_reconcile_unknown", None)
            if callable(mark):
                try:
                    mark(f"risk sync failed: {exc}")
                except Exception:  # noqa: BLE001
                    pass
            try:
                from src.ops.alerts import emit_alert

                emit_alert("risk_sync_failed", message, level="error")
            except Exception:  # noqa: BLE001
                pass

    def _apply_fill_accounting(
        self,
        symbol: str,
        decision: StrategyDecision,
        vol: int,
        entry_price: float,
        fill_price: float,
        *,
        fill_key: str = "",
        stop_price: float | None = None,
        fill_evidence: dict[str, Any] | None = None,
    ) -> bool:
        """更新策略仓位、风控、信号账户，并且只落盘一次。返回这一笔是否已经入账。"""
        note = getattr(self, "_note_own_fill", None)
        if callable(note):
            kind = "close" if decision.action == StrategyAction.CLOSE else "open"
            try:
                note(symbol, kind=kind)
            except TypeError:
                note(symbol)
        # 同一份回报再来一次时，账本会跳过。这里也直接返回，避免把仓位再改一遍。
        # 61.6.3：除 fill_key 外，还按成交指纹识别「tid 键」与「报单号键」实为同一笔。
        if not self.cfg.get("dry_run", True):
            from src.account.signal_book import (
                find_recorded_fill,
                load_book,
                merge_ctp_trade_fields,
                save_book,
            )
            from src.trader.ctp_logic import direction_cn, format_ctp_trade_datetime, offset_cn

            book = load_book(self.root)
            meta_now = decision.meta or {}
            when_now = format_ctp_trade_datetime(
                meta_now.get("_ctp_trade_date"),
                meta_now.get("_ctp_time"),
            )
            dir_now = direction_cn(str(meta_now.get("_ctp_direction") or ""))
            off_now = offset_cn(str(meta_now.get("_ctp_offset") or ""))
            existing = find_recorded_fill(
                book,
                fill_key=fill_key,
                symbol=symbol,
                direction=dir_now or str(meta_now.get("_ctp_direction") or ""),
                offset=off_now or str(meta_now.get("_ctp_offset") or ""),
                price=fill_price,
                volume=vol,
                when=when_now,
            )
            if existing is not None:
                changed = merge_ctp_trade_fields(
                    existing,
                    offset=off_now,
                    direction=dir_now,
                    when=when_now,
                    fill_key=fill_key,
                    commission=meta_now.get("_ctp_commission"),
                )
                if changed and book is not None:
                    save_book(self.root, book)
                logger.info(
                    "同一笔成交回报已记过，跳过{} | {} {}",
                    "（已按柜台字段修正）" if changed else "",
                    symbol,
                    fill_key or when_now,
                )
                self._record_event(
                    "ledger_skip",
                    symbol=symbol,
                    side=decision.action.value,
                    volume=vol,
                    fill_key=fill_key,
                )
                return True

        journal.record_audit(
            "order_filled",
            trace_id=str((decision.meta or {}).get("trace_id") or ""),
            strategy_id=str(getattr(self.strategy, "name", "") or type(self.strategy).__name__),
            symbol=symbol,
            order_id=str((fill_evidence or {}).get("order_id") or ""),
            message=str(decision.reason or ""),
            payload={
                "volume": int(vol),
                "fill_price": float(fill_price or 0),
                "fill_key": fill_key,
                "action": decision.action.value,
            },
            root=self.cfg.get("_project_root"),
        )

        pos_before = self._position_for(symbol)
        side_before = getattr(pos_before, "side", "flat") if pos_before else "flat"
        entry_before = float(getattr(pos_before, "entry_price", 0) or 0) if pos_before else entry_price

        from src.risk.commission import fee_close, fee_open, is_close_today

        contracts = (self.cfg.get("risk") or {}).get("contracts") or {}
        fee = 0.0
        gross = 0.0
        # 61.6.5：手续费优先用柜台回报 Commission；没有或为 0 时再退回品种表估算。
        try:
            ctp_fee = float((decision.meta or {}).get("_ctp_commission") or 0)
        except (TypeError, ValueError):
            ctp_fee = 0.0
        if ctp_fee > 0.009:
            fee = round(ctp_fee, 2)
        elif decision.action in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN):
            fee = fee_open(contracts, symbol, vol)
        elif decision.action == StrategyAction.CLOSE and entry_before > 0 and fill_price > 0:
            opened_at = str(getattr(pos_before, "opened_at", "") or "") if pos_before else ""
            today = is_close_today(opened_at, datetime.now())
            fee = fee_close(contracts, symbol, vol, close_today=today)
        if decision.action == StrategyAction.CLOSE and entry_before > 0 and fill_price > 0:
            mult = self._contract_multiplier(symbol)
            if side_before == "long":
                gross = (fill_price - entry_before) * vol * mult
            elif side_before == "short":
                gross = (entry_before - fill_price) * vol * mult

        # 1) 先写发件箱：成交事实先落库，账本写成功后再置 ready。
        # 这样程序在「柜台已成交、账本还没写」之间崩溃时，下次启动能补记。
        fill_event_id = ""
        book_id = ""
        if not self.cfg.get("dry_run", True):
            # ── 推断交易方向 ──
            # 平仓方向依赖"平仓前持仓方向"；foreign 成交（程序内存无仓）
            # 时 side_before=flat，需要从 CTP 原始 direction+offset 反推：
            #   平仓+买 → 平空 → direction="空"
            #   平仓+卖 → 平多 → direction="多"
            ctp_dir = str((decision.meta or {}).get("_ctp_direction") or "")
            ctp_off = str((decision.meta or {}).get("_ctp_offset") or "")
            if decision.action == StrategyAction.CLOSE:
                if side_before == "long":
                    direction = "多"
                elif side_before == "short":
                    direction = "空"
                else:
                    # side_before=flat，从 CTP 原始码反推
                    if ctp_off in ("1", "3", "4"):  # 平仓/平今/平昨
                        direction = "空" if ctp_dir == "0" else "多" if ctp_dir == "1" else ""
                    else:
                        direction = ""
                offset = "平仓"
            elif decision.action == StrategyAction.BUY_OPEN:
                direction, offset = "多", "开仓"
            elif decision.action == StrategyAction.SELL_OPEN:
                direction, offset = "空", "开仓"
            else:
                direction, offset = "", ""
            if direction and fill_key:
                from src.account.outbox import ORDER_FILLED, enqueue
                from src.domain.accounts import load_active_id

                book_id = str(load_active_id(self.root) or "")
                fill_event_id = f"fill:{book_id}:{fill_key}" if fill_key else ""
                payload = {
                    "symbol": symbol,
                    "offset": offset,
                    "direction": direction,
                    "price": float(fill_price),
                    "volume": int(vol),
                    "multiplier": float(self._contract_multiplier(symbol)),
                    "commission": float(fee),
                    "reason": str(decision.reason or ""),
                    "bar_id": str((decision.meta or {}).get("bar_id") or ""),
                    "fill_key": str(fill_key or ""),
                    "side_before": str(side_before or ""),
                    "account_id": book_id,
                    "book_id": book_id,
                }
                enqueue(
                    self.root,
                    ORDER_FILLED,
                    payload,
                    event_id=fill_event_id,
                    account_id=book_id,
                    book_id=book_id,
                    status="pending",
                )

        # 2) 再写信号账户。实盘以这本账为准；dry_run 只看信号，不写账。
        balance = None
        if not self.cfg.get("dry_run", True):
            balance = self._record_signal_account(
                symbol,
                decision,
                vol,
                fill_price,
                side_before,
                fee=fee,
                fill_key=fill_key,
                stop_price=stop_price,
            )
            if fill_event_id and balance is not None:
                from src.account.outbox import mark_ready

                mark_ready(self.root, fill_event_id)

        # 账本没记上时不能改策略/风控仓位：否则真实仓还在，程序却以为已平，
        # 重启后按账本恢复会得到「幽灵仓」。先停止开新仓，等人工处理。
        if not self.cfg.get("dry_run", True) and balance is None:
            self._ledger_failed = True
            logger.error(
                "账本拒记，保留策略/风控仓位不动 | {} {} vol={} price={}",
                symbol,
                decision.action.value,
                vol,
                fill_price,
            )
            self._record_event(
                "ledger_block_position_update",
                symbol=symbol,
                side=decision.action.value,
                volume=vol,
                price=fill_price,
            )
            return False

        # 2) 再同步策略持仓和风控净仓。
        ok = True
        try:
            # bars 参数：给支持集合竞价跳空方向修正的策略传 ATR 计算所需 K 线。
            # 不支持的策略（DailyBodyStrategy 等）用 **kwargs 兜底忽略。
            cached = getattr(self, "_last_bars", {}).get(str(symbol).lower()) if hasattr(self, "_last_bars") else None
            signal_bars = cached[0] if cached and isinstance(cached, tuple) else None
            try:
                self.strategy.on_filled(
                    symbol,
                    decision.action,
                    fill_price,
                    vol,
                    initial_stop=decision.stop_price,
                    bars=signal_bars,
                )
            except TypeError:
                # 旧策略 on_filled 不接受 bars 参数（DailyBodyStrategy 等）
                self.strategy.on_filled(
                    symbol,
                    decision.action,
                    fill_price,
                    vol,
                    initial_stop=decision.stop_price,
                )
        except Exception as exc:  # noqa: BLE001
            # 账本已写、策略没写：置暂停开仓，避免账实继续分叉。
            ok = False
            self._ledger_failed = True
            logger.exception("策略持仓同步失败，已暂停新开仓: {}", exc)
            self._record_event(
                "fill_apply_error",
                symbol=symbol,
                side=decision.action.value,
                volume=vol,
                error=str(exc),
            )
        if decision.action == StrategyAction.CLOSE and hasattr(self.strategy, "on_trade_closed"):
            try:
                self.strategy.on_trade_closed(
                    symbol,
                    float(gross) - float(fee),
                    volume=int(vol),
                    side=str(side_before or ""),
                    entry_price=float(entry_before or 0),
                    exit_price=float(fill_price or 0),
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("{} 平仓后进化没跑完: {}", symbol, exc)
        if decision.action == StrategyAction.CLOSE and hasattr(self.strategy, "note_factor_pnl"):
            try:
                self.strategy.note_factor_pnl(
                    symbol,
                    float(gross) - float(fee),
                    volume=int(vol),
                    multiplier=float(self._contract_multiplier(symbol) or 0),
                    side=str(side_before or ""),
                    entry_time=str(getattr(pos_before, "opened_at", "") or "") if pos_before else "",
                    exit_time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    entry_price=float(entry_before or 0),
                    exit_price=float(fill_price or 0),
                    reason_exit=str(decision.reason or ""),
                    commission=float(fee or 0),
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("{} 因子盈亏分摊没记下: {}", symbol, exc)
        bar_id = str((decision.meta or {}).get("bar_id", ""))
        if bar_id:
            # 通过公共接口记录，重启后才能认出「这根已经开过」。
            self.strategy.set_last_entry_bar(symbol, bar_id)

        if decision.action == StrategyAction.CLOSE:
            self._consume_signal_bar_after_flat(
                symbol, str((decision.meta or {}).get("bar_id", "") or "")
            )

        # ── 风控成交后更新（RiskGate 单一入口）────────────────
        self._sync_risk_after_fill(
            decision,
            symbol=symbol,
            volume=vol,
            gross=gross,
            fee=fee,
        )

        if fill_event_id and direction:
            from src.account.outbox import POSITION_CHANGED, enqueue

            enqueue(
                self.root,
                POSITION_CHANGED,
                {
                    "symbol": symbol,
                    "direction": direction,
                    "offset": offset,
                    "volume": int(vol),
                    "fill_key": str(fill_key or ""),
                    "book_id": book_id,
                },
                event_id=f"position:{book_id}:{fill_key}:{symbol}",
                account_id=book_id,
                book_id=book_id,
                status="ready",
            )

        # 滑点记录：优先用发单时保存的理论价，避免 CTP 回报里的成交价覆盖信号价。
        # 只记录，不参与任何决策；出错不能影响记账。
        theory: float | None = None
        slip: float | None = None
        try:
            from src.account.slippage_log import record_fill
            from src.domain.contracts import price_tick_for

            meta = decision.meta or {}
            raw_theory = meta.get("theory_price")
            if raw_theory not in (None, ""):
                theory = float(raw_theory)
            elif decision.action in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN):
                theory = float(decision.entry_price or 0) or None
            elif decision.action == StrategyAction.CLOSE and decision.stop_price:
                theory = float(decision.stop_price)
            tick = price_tick_for(self.cfg, symbol)
            trade_cfg = self.cfg.get("trade") if isinstance(self.cfg.get("trade"), dict) else {}
            raw_ctp = trade_cfg.get("ctp")
            ctp_cfg = raw_ctp if isinstance(raw_ctp, dict) else {}
            slip = record_fill(
                self.root,
                symbol=symbol,
                action=decision.action.value,
                volume=vol,
                theory_price=theory,
                fill_price=fill_price,
                tick=tick,
                side_before=side_before,
                executor=str(trade_cfg.get("executor", "")),
                dry_run=bool(self.cfg.get("dry_run", True)),
                assumed_fill=str((fill_evidence or {}).get("fill_kind") or "") == "assumed_fill",
                account=str(ctp_cfg.get("account_kind") or ""),
            )
            if slip is not None:
                logger.info("滑点记录 | {} {} 理论 {} 成交 {} | {:+.2f} 跳", symbol, decision.action.value, theory, fill_price, slip)
        except Exception:  # noqa: BLE001
            logger.debug("滑点记录失败，已忽略", exc_info=True)

        # 3) 当日盈亏：CTP 跟柜台（下一轮扫描对账时刷新，成交回调里不再查一次，以免拖住报单）。
        # 其它通道跟账本。账本没记上时退回原算法。
        # 有 GRM（经 RiskGate）时 Layer1 on_fill 已记账，跳过下方 update_pnl。
        _gate = getattr(self, "risk_gate", None)
        _gm = _gate.global_risk if _gate is not None else getattr(self, "global_risk", None)
        if self._uses_ctp_broker_funds():
            self._apply_broker_equity()
        elif balance is not None:
            from src.account.daily_pnl_authority import apply_fuse, fuse_pnl
            from src.account.signal_book import load_book

            book = load_book(self.root)
            if book is not None:
                # 非华泰：熔断跟已实现；华泰走上面 _apply_broker_equity，不在这里用账本盖。
                apply_fuse(self.risk, fuse_pnl(book))
        elif decision.action in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN):
            if fee > 0:
                if _gm is None:
                    self.risk.update_pnl(-fee)
                self._record_event(
                    "commission",
                    symbol=symbol,
                    fee=fee,
                    offset="开仓",
                    daily_pnl=self.risk.daily_pnl,
                )
        elif decision.action == StrategyAction.CLOSE and entry_before > 0 and fill_price > 0:
            pnl = gross - fee
            if _gm is None:
                self.risk.update_pnl(pnl)
            self._record_event(
                "pnl",
                symbol=symbol,
                pnl=pnl,
                fee=fee,
                daily_pnl=self.risk.daily_pnl,
            )

        # 真实盘先按原逻辑落一次状态，再补最后的「程序入账」节点。
        if not self.cfg.get("dry_run", True):
            self._persist_state()
        evidence = dict(fill_evidence or {})
        accounted_at = now_iso()
        fill_received_at = str(
            evidence.get("fill_received_at")
            or evidence.get("trade_received_at")
            or evidence.get("channel_result_at")
            or ""
        )
        self._record_order_timeline(
            "accounted",
            decision,
            volume=int(vol),
            ok=bool(ok),
            fill_kind=str(evidence.get("fill_kind") or "channel_fill"),
            price_kind=str(evidence.get("price_kind") or ""),
            broker_confirmed=bool(evidence.get("broker_confirmed", False)),
            order_id=str(evidence.get("order_id") or ""),
            order_ref=str(evidence.get("order_ref") or ""),
            order_sys_id=str(evidence.get("order_sys_id") or ""),
            trade_id=str(evidence.get("trade_id") or ""),
            trade_time=str(evidence.get("trade_time") or ""),
            fill_price=float(fill_price),
            theory_price=theory,
            slip_ticks=slip,
            fill_received_at=fill_received_at,
            accounted_at=accounted_at,
            stage_ms=elapsed_ms(fill_received_at, accounted_at),
            fill_to_account_ms=elapsed_ms(fill_received_at, accounted_at),
        )
        # 模拟测试只更新内存，不能把假成交写进正在用的账，也不能盖掉真实持仓文件。
        return True if self.cfg.get("dry_run", True) else ok

    def _record_signal_account(
        self,
        symbol: str,
        decision: StrategyDecision,
        vol: int,
        fill_price: float,
        side_before: str,
        *,
        fee: float = 0.0,
        fill_key: str = "",
        stop_price: float | None = None,
    ) -> float | None:
        """
        把这一笔写进信号账户，返回记完后的余额。

        CTP 常驻模式下，买卖/开平直接用柜台原始字段（唯一权威源）：
          OffsetFlag:  "0"=开仓 "1"=平仓 "2"=平昨 "3"=平今 "4"=平今平昨
          DirectionFlag: "0"=买  "1"=卖
        账本记「买/卖」+「开仓/平仓/平今/平昨」，与成交页一致，不再改成多/空。

        不再依赖 StrategyAction 中间层，也不再依赖策略内存态 side_before。
        只有 CTP 原始码缺失时才 fallback 到旧逻辑（极低概率）。
        """
        from src.trader.ctp_logic import direction_cn, format_ctp_trade_datetime, offset_cn

        meta = decision.meta or {}
        ctp_off = str(meta.get("_ctp_offset") or "").strip()
        ctp_dir = str(meta.get("_ctp_direction") or "").strip()

        if ctp_off and ctp_dir in ("0", "1"):
            # ── 主路径：柜台原文直记 ──
            offset = offset_cn(ctp_off)
            direction = direction_cn(ctp_dir)
            if offset not in {"开仓", "平仓", "平今", "平昨"} or direction not in {"买", "卖"}:
                logger.error(
                    "CTP 原始码异常，无法推断账本字段 | symbol={} ctp_off={} ctp_dir={}",
                    symbol, ctp_off, ctp_dir,
                )
                return None
            logger.info(
                "📐 CTP 原始码 → 账本({},{}) | symbol={} ctp_off={} ctp_dir={}",
                offset, direction, symbol, ctp_off, ctp_dir,
            )
        else:
            # ── Fallback：没有 CTP 原始码时才走旧逻辑（GUI/模拟或极低概率） ──
            logger.warning(
                "CTP 原始码缺失，Fallback 到 StrategyAction 推断 | symbol={} ctp_off={} ctp_dir={}",
                symbol, ctp_off, ctp_dir,
            )
            if decision.action == StrategyAction.CLOSE:
                if side_before == "long":
                    direction = "卖"  # 平多 = 卖平
                elif side_before == "short":
                    direction = "买"  # 平空 = 买平
                else:
                    logger.error(
                        "Fallback 也无法推断方向（side_before=flat, ctp_off={}, ctp_dir={}）→ 拒记 | {}",
                        ctp_off, ctp_dir, symbol,
                    )
                    return None
                offset = "平仓"
            elif decision.action == StrategyAction.BUY_OPEN:
                direction, offset = "买", "开仓"
            elif decision.action == StrategyAction.SELL_OPEN:
                direction, offset = "卖", "开仓"
            else:
                logger.error(
                    "Fallback：不认识的 action={} → return None | {}",
                    decision.action, symbol,
                )
                return None
        if self.cfg.get("dry_run", True):
            return None
        try:
            from src.account.signal_book import record_program_trade, write_capital_to_config

            meta_local = decision.meta or {}
            # ── 从 CTP meta 拿真实成交时间 ──────────────
            # detail 里有 trade_date(YYYYMMDD) + time(HH:mm:ss)，
            # 组合成 YYYY-MM-DD HH:MM:SS 格式传给账本，不要用 now_iso()。
            td = str(meta_local.get("_ctp_trade_date") or "")
            tm = str(meta_local.get("_ctp_time") or "")
            when: str | None = format_ctp_trade_datetime(td, tm)
            # 手工平仓对话框可填成交时间；没有 CTP 时间时用人工填写的。
            if not when:
                manual_when = str(meta_local.get("_manual_when") or "").strip()
                when = manual_when or None
            logger.info(
                "📒 入账 | symbol={} offset={} direction={} price={} vol={} "
                "fill_key={} ctp_time={} when={}",
                symbol, offset, direction, fill_price, vol, fill_key,
                f"{td} {tm}", when or "(fallback to now)",
            )

            before = float(self.sizer.capital)
            balance = record_program_trade(
                self.root,
                initial_capital=before,
                symbol=symbol,
                offset=offset,
                direction=direction,
                price=fill_price,
                volume=vol,
                multiplier=self._contract_multiplier(symbol),
                reason=str(decision.reason or ""),
                bar_id=str(meta_local.get("bar_id") or ""),
                commission=float(fee or 0),
                fill_key=fill_key,
                stop_price=stop_price,
                when=when or None,  # ✅ 传 CTP 真实成交时间，不要用 now
            )
            if balance is None:
                self._record_event(
                    "ledger_skip",
                    symbol=symbol,
                    side=decision.action.value,
                    volume=vol,
                    fill_key=str(fill_key or ""),
                )
                return None
            # CTP 常驻时，手数和配置权益跟期货公司动态权益，不把程序估的成交盈亏写进去。
            # 成交记录仍记下，方便账户分析看开平仓；权益等柜台查询回来再对齐。
            if self._uses_ctp_broker_funds():
                self._ledger_failed = False
                # 成交后把柜台权益写回配置：账户权益、风控页、回测默认资金用同一个数。
                try:
                    from pathlib import Path

                    equity = float(getattr(self.sizer, "capital", 0) or 0)
                    root = getattr(self, "root", None)
                    path = Path(root) / "config" / "config.yaml" if root else None
                    if equity > 0:
                        write_capital_to_config(equity, config_path=path)
                except Exception as exc:  # noqa: BLE001 - 写配置失败不影响记账
                    logger.debug("账户权益写回配置失败: {}", exc)
                return balance
            if abs(balance - before) > 0.009:
                from src.scheduler.sizers import all_sizers

                for item in all_sizers(self):
                    item.capital = balance
            self.cfg.setdefault("risk", {})["capital"] = balance
            write_capital_to_config(balance)
            self._ledger_failed = False
            return balance
        except Exception as exc:  # noqa: BLE001
            self._ledger_failed = True
            self.last_error = "信号账户写入失败"
            logger.exception("信号账户记账失败，已暂停新开仓（仍可平仓）: {}", exc)
            self._record_event(
                "ledger_error",
                symbol=symbol,
                side=decision.action.value,
                volume=vol,
                error=str(exc),
            )
            return None


    def _on_ctp_fill(self, report: dict[str, Any]) -> bool:
        """CTP 回调线程入口：拿交易锁后入账，超时返回 False 交回补记路径。"""
        lock = getattr(self, "_trade_lock", None)
        if lock is None:
            return FillReconcileMixin._on_ctp_fill_locked(self, report)
        if not lock.acquire(timeout=self.FILL_LOCK_TIMEOUT):
            logger.error("成交入账等待交易锁超时，交回补记/对账 | {}", report.get("order_ref"))
            self._record_event("fill_lock_timeout", order_ref=str(report.get("order_ref") or ""))
            return False
        try:
            return self._on_ctp_fill_locked(report)
        finally:
            lock.release()

    def _on_ctp_fill_locked(self, report: dict[str, Any]) -> bool:
        """
        柜台确认成交后改内部持仓。

        回报可能比报单函数返回更早，所以真实成交只在这里记一次账。
        回报里的 filled 是累计值，已经记过的部分要从这次入账里扣掉。
        """
        offset = str(report.get("offset") or "")
        direction = str(report.get("direction") or "")
        if offset == "0":
            action = StrategyAction.BUY_OPEN if direction == "0" else StrategyAction.SELL_OPEN
        else:
            action = StrategyAction.CLOSE
        price = float(report.get("avg_price") or report.get("price") or 0)
        filled_total = int(report.get("filled") or report.get("volume") or 0)
        booked_volume = int(report.get("accounted_volume") or 0)
        volume = max(0, filled_total - booked_volume)
        if volume <= 0:
            # 这一部分已经由补记路径记过账，不重复入账。
            logger.debug("CTP 成交已入账，跳过 | {}", report.get("order_ref"))
            return True
        if price <= 0:
            logger.error("CTP 成交回报缺少价格，不记账")
            return False
        # 外部终端成交（手机/交易台/其他程序终端）不再跳过：不管内存是否有持仓都必须进账本。
        # 注释保留原动机："程序已无对应持仓"其实正是需要入账的信号——说明柜台仓位变了但程序还不知道。
        # 账本自己的 outbox + fill_key 去重会兜底，重复入账不会发生。
        raw_meta = report.get("meta")
        meta = dict(raw_meta) if isinstance(raw_meta, dict) else {}
        meta["bar_id"] = str(report.get("bar_id") or meta.get("bar_id") or "")
        meta["trace_id"] = str(report.get("trace_id") or meta.get("trace_id") or "")
        # 61.5.4 修复：把 CTP 原始 direction/offset 放进 meta，
        # 下游 _apply_fill_accounting / _record_signal_account 需要用它们在
        # side_before="flat"（foreign 成交、程序内存无持仓）时反推交易方向。
        meta["_ctp_direction"] = direction  # "0"=买 "1"=卖
        meta["_ctp_offset"] = offset        # "0"=开仓 "1"=平仓 "3"=平今 "4"=平昨
        # 61.5.7 / 61.6.5：CTP 原始成交时间/手续费。
        # on_trade 已写入 meta；查询回放也可能把 commission 放在 report 顶层。
        if not meta.get("_ctp_trade_date") and report.get("trade_date"):
            meta["_ctp_trade_date"] = str(report.get("trade_date") or "")
        if not meta.get("_ctp_time") and report.get("trade_time"):
            meta["_ctp_time"] = str(report.get("trade_time") or "")
        if not meta.get("_ctp_commission"):
            try:
                top_fee = float(report.get("commission") or 0)
            except (TypeError, ValueError):
                top_fee = 0.0
            if top_fee > 0.009:
                meta["_ctp_commission"] = top_fee
        # ❌ 之前错误地用了 extra.get(...)，但 extra 在本函数未定义 → NameError。
        decision = StrategyDecision(
            action=action,
            symbol=str(report.get("symbol") or ""),
            reason="CTP成交回报",
            stop_price=report.get("stop_price"),
            entry_price=price,
            meta=meta,
        )
        ref = str(report.get("order_ref") or "").strip()
        fill_key = ctp_fill_key(
            ref,
            filled_total,
            trade_id=str(report.get("trade_id") or meta.get("trade_id") or ""),
            trade_date=str(meta.get("_ctp_trade_date") or report.get("trade_date") or ""),
            price=price,
            volume=volume,
        )
        recent = getattr(self, "_recent_fill_keys", None)
        if fill_key and recent is not None and fill_key in recent:
            logger.info("同一笔成交回报已在本次运行入账，跳过 | {} {}", decision.symbol, fill_key)
            return True
        stop = report.get("stop_price")
        ok = self._apply_fill_accounting(
            decision.symbol,
            decision,
            volume,
            price,
            price,
            fill_key=fill_key,
            stop_price=float(stop) if stop else None,
            fill_evidence={
                **report,
                "fill_kind": "broker_fill",
                "price_kind": "broker_reported",
                "broker_confirmed": True,
                "order_id": ref,
                "fill_received_at": str(
                    report.get("trade_received_at") or report.get("last_trade_received_at") or ""
                ),
            },
        )
        if not ok:
            return False
        chased = getattr(self, "_close_chase_ticks", None)
        if isinstance(chased, dict):
            chased.pop(str(decision.symbol or "").strip().lower(), None)
        if fill_key:
            if recent is None:
                recent = OrderedDict()
                self._recent_fill_keys = recent
            now_m = time.monotonic()
            recent[fill_key] = now_m
            # 同一笔既可能用 TradeID 键，也可能用「报单号+累计手数」键；
            # 两种都记上，回调与补记交叉时不会重复入账。
            alias = ctp_fill_key(
                ref,
                filled_total,
                trade_date=str(meta.get("_ctp_trade_date") or report.get("trade_date") or ""),
            )
            if alias and alias != fill_key:
                recent[alias] = now_m
            self._trim_recent_fill_keys(recent)
        self._record_event(
            "order",
            symbol=decision.symbol,
            side=action.value,
            volume=volume,
            price=price,
            order_id=ref,
            reason=decision.reason,
        )
        return True

    def _book_ctp_leftover(
        self,
        decision: StrategyDecision,
        raw: dict[str, Any],
        fill_price: float,
        side: str,
    ) -> bool:
        """回报回调没记账时，按报单逐笔补记还没入账的成交手数。"""
        rows = raw.get("orders")
        if not isinstance(rows, list):
            return False
        booked = False
        for row in rows:
            if not isinstance(row, dict):
                continue
            ref = str(row.get("order_ref") or "").strip()
            filled_row = int(row.get("filled") or 0)
            delta = filled_row - int(row.get("accounted_volume") or 0)
            price = float(row.get("avg_price") or 0) or fill_price
            if delta <= 0:
                continue
            if price <= 0 or not ref:
                logger.error(
                    "CTP 有成交但没有成交价或报单号，不记账 | {} {} | {} 手",
                    decision.symbol,
                    side,
                    delta,
                )
                self._record_event(
                    "order_no_price", symbol=decision.symbol, side=side, volume=delta
                )
                continue
            self._apply_fill_accounting(
                decision.symbol,
                decision,
                delta,
                price,
                price,
                fill_key=ctp_fill_key(
                    ref,
                    filled_row,
                    trade_id=str(row.get("trade_id") or ""),
                    trade_date=str(row.get("trade_date") or ""),
                    price=price,
                    volume=delta,
                ),
                stop_price=decision.stop_price,
                fill_evidence={
                    **row,
                    "fill_kind": "broker_fill",
                    "price_kind": "broker_reported",
                    "broker_confirmed": True,
                    "order_id": ref,
                    "channel_result_at": str(raw.get("channel_result_at") or ""),
                    "fill_received_at": str(row.get("last_trade_received_at") or ""),
                },
            )
            self._record_event(
                "order",
                symbol=decision.symbol,
                side=side,
                volume=delta,
                price=price,
                order_id=ref,
                reason=decision.reason,
            )
            booked = True
        return booked

    def _finish_ctp_order(
        self,
        decision: StrategyDecision,
        vol: int,
        result: Any,
        side: str,
        size_note: str,
    ) -> None:
        """根据 CTP 回报决定记账还是继续等。部分成交按实际成交手数记账。"""
        if not result.ok:
            message = str(getattr(result, "message", "") or "")
            already_flat = "没有可平仓位" in message or "平仓量超过持仓量" in message
            if decision.action == StrategyAction.CLOSE and already_flat:
                # 柜台那边已经空了（可能用户在外部终端已平）。
                # 若 CTP 成交回报已入账，_book_external_close 会因内存无仓而跳过；
                # 若回报还没来，这里补记平仓，避免账本幽灵仓永久停开新仓。
                logger.warning(
                    "{} 柜台拒绝平仓（已无仓: {}），改为补记程序账",
                    decision.symbol,
                    message,
                )
                book_close = getattr(self, "_book_external_close", None)
                if callable(book_close):
                    book_close(
                        decision.symbol,
                        "柜台拒绝平仓（已无仓），补记平仓",
                    )
                return
            if decision.action == StrategyAction.CLOSE and "未成交" in message:
                key = str(decision.symbol or "").strip().lower()
                chased = getattr(self, "_close_chase_ticks", None)
                if chased is None:
                    self._close_chase_ticks: dict[str, int] = {}
                    chased = self._close_chase_ticks
                chased[key] = min(8, int(chased.get(key, 0) or 0) + 2)
                logger.warning(
                    "{} 平仓未成交，下次对手价再多让 {} 跳",
                    decision.symbol,
                    chased[key],
                )
            logger.warning("CTP 报单没有成功 | {} {} | {}", decision.symbol, side, result.message)
            self._record_event(
                "order_rejected",
                symbol=decision.symbol,
                side=side,
                volume=vol,
                reason=result.message,
            )
            try:
                from src.ops.alerts import emit_alert

                emit_alert(
                    "ctp_reject",
                    f"{decision.symbol} {side}：{result.message}",
                    level="error",
                    root=self.root,
                )
            except Exception:  # noqa: BLE001
                pass
            return
        raw = result.raw or {}
        filled = int(raw.get("filled_volume") or 0)
        accounted = int(raw.get("accounted_volume") or 0)
        if "accounted_volume" not in raw and raw.get("accounted"):
            # 旧回报没有分项字段时，记过账就当作全部入账。
            accounted = filled
        leftover = max(0, filled - accounted)
        fill_price = float(raw.get("fill_price") or 0)
        booked = leftover <= 0
        if filled > 0:
            note = getattr(self, "_note_own_fill", None)
            if callable(note):
                kind = "close" if "close" in str(side) or decision.action == StrategyAction.CLOSE else "open"
                try:
                    note(decision.symbol, kind=kind)
                except TypeError:
                    note(decision.symbol)
        if leftover > 0:
            # 回报回调没记账（例如没挂记账函数），这里补记实际成交的部分。
            if isinstance(raw.get("orders"), list) and raw.get("orders"):
                # 按报单逐笔补，拆分平今/平昨时手数不会算错。
                booked = self._book_ctp_leftover(decision, raw, fill_price, side)
            else:
                ref = str(getattr(result, "order_id", "") or "").strip()
                if "," in ref:
                    # 拆成多笔报单却没有分笔信息：不猜，交给对账。
                    logger.warning(
                        "CTP 成交未入账，回报里没有可分笔的报单号，交给对账处理 | {} {} {} 手",
                        decision.symbol,
                        side,
                        leftover,
                    )
                    self._record_event(
                        "ctp_fill_unbooked",
                        symbol=decision.symbol,
                        side=side,
                        volume=leftover,
                    )
                elif fill_price <= 0:
                    logger.error(
                        "CTP 有成交但没有成交价，不记账 | {} {} | {} 手",
                        decision.symbol,
                        side,
                        leftover,
                    )
                    self._record_event(
                        "order_no_price", symbol=decision.symbol, side=side, volume=leftover
                    )
                else:
                    self._apply_fill_accounting(
                        decision.symbol,
                        decision,
                        leftover,
                        fill_price,
                        fill_price,
                        fill_key=ctp_fill_key(
                            ref,
                            filled,
                            trade_id=str(raw.get("trade_id") or ""),
                            trade_date=str(raw.get("trade_date") or ""),
                            price=fill_price,
                            volume=leftover,
                        ),
                        stop_price=decision.stop_price,
                        fill_evidence={
                            **raw,
                            "fill_kind": "broker_fill",
                            "price_kind": "broker_reported",
                            "broker_confirmed": True,
                            "order_id": ref,
                            "order_ref": ref,
                            "fill_received_at": str(raw.get("last_trade_received_at") or ""),
                        },
                    )
                    self._record_event(
                        "order",
                        symbol=decision.symbol,
                        side=side,
                        volume=leftover,
                        price=fill_price,
                        order_id=ref,
                        reason=decision.reason,
                    )
                    booked = True
        if raw.get("filled"):
            if leftover <= 0:
                logger.info("CTP 成交已记账 | {} {} | {}", decision.symbol, side, result.message)
            if booked:
                logger.info(
                    "已执行 {} {} vol={} | {} | stop={} | {}",
                    decision.action.value,
                    decision.symbol,
                    vol,
                    decision.reason,
                    decision.stop_price,
                    size_note or "平仓",
                )
            return
        if filled > 0:
            logger.warning(
                "CTP 只成交 {} / {} 手，剩余没有成交，先按成交部分记账 | {} {} | {}",
                filled,
                vol,
                decision.symbol,
                side,
                result.message,
            )
            self._record_event(
                "order_partial",
                symbol=decision.symbol,
                side=side,
                volume=filled,
                target=vol,
                message=result.message,
            )
            return
        if raw.get("working"):
            logger.warning(
                "CTP 回报还不是全部成交，先不改内部持仓 | {} {} | {}",
                decision.symbol,
                side,
                result.message,
            )
            self._record_event(
                "order_working",
                symbol=decision.symbol,
                side=side,
                volume=vol,
                order_id=result.order_id,
                reason=result.message,
            )
            return
        logger.warning("CTP 报单没有成交 | {} {} | {}", decision.symbol, side, result.message)
        self._record_event(
            "order_unfilled",
            symbol=decision.symbol,
            side=side,
            volume=vol,
            order_id=result.order_id,
            reason=result.message,
        )
