"""GUI/CTP 登录、运行窗口检查和柜台启动对账。"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from pathlib import Path

from loguru import logger


class LoginFlowMixin:
    """登录流程方法；共享运行状态仍保存在 TradingBot 实例上。"""

    # 与 runner 一致：None 表示启动后还没做过周期对账
    _last_reconcile_at: float | None

    _ctp_retry_at: datetime | None

    def _warn_gui_safety(self) -> None:
        """启动时打印窗口点击路径的关键安全提醒。"""
        if not self.trader_capabilities.window_driven:
            return
        if len(self.scan_symbols) > 1:
            logger.error(
                "GUI 模式会同时扫描多个品种 {}：不会自动切合约，极易点错。"
                "请只保留一个扫描品种。",
                self.scan_symbols,
            )
        gui = (self.cfg.get("trade") or {}).get("gui") or {}
        if not gui.get("symbol_input"):
            logger.warning(
                "未标定 trade.gui.symbol_input：程序不会改合约框，"
                "请确认交易软件盘面合约与策略品种一致。"
            )
        if self.gui_assume_fill and not self.cfg.get("dry_run", True):
            logger.warning(
                "gui.assume_fill=true：点击成功后会立刻改内部持仓"
                "（点击≠交易所成交）。建议定期核对交易软件真实持仓；"
                "也可改为 assume_fill=false，只记发单不自动改仓。"
            )

    def do_login(self) -> None:
        """登录。只打开软件和登录框，不点买开、卖开、平仓。点菜单前会先看下单窗口。"""
        logger.info("=== 登录前先看下单窗口 ===")
        ok = self.login_mgr.login()
        self.logged_in = ok
        self._record_event("login", ok=ok)
        # 同一条线程里，登录返回之后才会进入下一轮扫描，所以登录过程中不会同时去点下单。
        self._arm_order_price()

    def _arm_order_price(self) -> None:
        """
        启动常驻后把交易软件价格设成对手价。

        模拟模式只看信号、不点鼠标，所以这里也不去点价格框。
        设失败只写警告，扫描照常开始。后面的开仓和平仓都不会再改价格。
        """
        if not self.trader_capabilities.window_driven:
            self._gui_price_ready = True
            return
        if self.cfg.get("dry_run", True):
            self._gui_price_ready = True
            logger.info("模拟模式不点击交易软件。真下单前请确认价格框是「对手价」。")
            return
        try:
            from src.trader.price_mode import ensure_opponent_price

            ok, msg = ensure_opponent_price(self.cfg)
        except Exception as exc:  # noqa: BLE001
            logger.exception("设置对手价失败")
            ok, msg = False, str(exc)
        self._gui_price_ready = bool(ok)
        if ok:
            logger.info(msg)
        else:
            logger.warning("启动时对手价没有设好。出现信号时还会再看一次价格框。{}", msg)

    def _ensure_runtime_ready(self) -> bool:
        """
        运行期健康检查：交易软件窗口是否还在。
        原理：登录成功后若窗口被关掉，不能继续当「已登录」去点鼠标。
        """
        if not self.trader_capabilities.window_driven or self.cfg.get("dry_run", True):
            return True
        if self.login_mgr.window_exists():
            if getattr(self, "_window_lost_alerted", False):
                self._window_lost_alerted = False
                try:
                    from src.ops.alerts import emit_recovery

                    emit_recovery("window_up", "交易软件窗口已恢复")
                except Exception:  # noqa: BLE001
                    pass
            return True
        logger.error("未找到交易软件窗口，本轮跳过扫描。请重新打开并登录后再挂机。")
        self.logged_in = False
        self.last_error = "交易软件窗口丢失"
        self._window_lost_alerted = True
        self._record_event("window_lost")
        try:
            from src.ops.alerts import emit_alert

            emit_alert("window_lost", "交易软件窗口丢失，本轮跳过扫描", level="error", root=getattr(self, "root", None))
        except Exception:  # noqa: BLE001
            pass
        return False

    def _note_own_fill(self, symbol: str, kind: str = "open") -> None:
        """记下本程序刚成交的品种，后面几分钟对账要手下留情。"""
        key = str(symbol or "").strip().lower()
        fills = getattr(self, "_own_fills_at", None)
        if fills is None:
            self._own_fills_at: dict[str, float] = {}
            fills = self._own_fills_at
        fills[key] = time.monotonic()
        kinds = getattr(self, "_own_fill_kinds", None)
        if kinds is None:
            self._own_fill_kinds: dict[str, str] = {}
            kinds = self._own_fill_kinds
        # 开仓：柜台可能比账本快，要自动认领。平仓：柜台可能比账本慢，不能当成未认领再开回来。
        kinds[key] = "close" if str(kind or "").strip().lower() in {"close", "flat", "平仓"} else "open"

    def _own_fill_kind(self, symbol: str) -> str:
        """最近一次本程序成交是开仓还是平仓。没有记录时按开仓，兼容旧测试。"""
        kinds = getattr(self, "_own_fill_kinds", None) or {}
        return str(kinds.get(str(symbol or "").strip().lower()) or "open")

    def _own_fill_too_fresh(self, symbol: str, *, within: float = 90.0) -> bool:
        """这一品种是不是刚被本程序成交过。"""
        stamp = float(
            (getattr(self, "_own_fills_at", {}) or {}).get(str(symbol or "").strip().lower()) or 0
        )
        if stamp <= 0:
            return False
        return (time.monotonic() - stamp) < max(0.0, float(within))

    def _own_fill_context(self, symbol: str) -> tuple[bool, str]:
        """对账用：刚成交过没有、以及是开还是平。缺方法时当没成交过。"""
        fn = getattr(self, "_own_fill_too_fresh", None)
        if not callable(fn):
            return False, "open"
        try:
            fresh = bool(fn(symbol))
        except Exception:  # noqa: BLE001
            return False, "open"
        kind_fn = getattr(self, "_own_fill_kind", None)
        kind = "open"
        if callable(kind_fn):
            try:
                kind = str(kind_fn(symbol) or "open")
            except Exception:  # noqa: BLE001
                kind = "open"
        return fresh, kind

    def _internal_nets(self) -> dict[str, int]:
        """程序自己记的净持仓。多仓为正，空仓为负，用来和柜台对比。"""
        nets: dict[str, int] = {}
        for sym, pos in (getattr(self.strategy, "positions", {}) or {}).items():
            volume = int(getattr(pos, "volume", 0) or 0)
            held = getattr(pos, "side", "flat")
            if held == "long":
                nets[str(sym)] = volume
            elif held == "short":
                nets[str(sym)] = -volume
            else:
                nets[str(sym)] = 0
        return nets

    def _maybe_broker_heartbeat(self) -> None:
        """非交易时段轻量刷新柜台权益：只查资金快照，不做持仓对账。

        活跃交易时段由 scan_once 里的 _reconcile_ctp() 全量覆盖；
        这里是为了让「当日盈亏」「算手数资金」在盘前/午休/盘后也能跟心跳更新，
        不至于冻结在最后一次交易时段的快照上。
        """
        import time as _time

        gap = getattr(self, "_broker_heartbeat_gap_sec", 30.0) or 30.0
        last = getattr(self, "_broker_heartbeat_at", 0.0) or 0.0
        now = _time.time()
        if now - last < gap:
            return  # 节流：和 gateway.query_interval_sec 协同，不重复查柜台
        if not self.trader_capabilities.can_query_positions or not hasattr(self.trader, "gateway"):
            return
        trader = self.trader
        gateway = getattr(trader, "gateway", None)
        if gateway is None or not bool(getattr(gateway, "session", None) and gateway.session.ready):
            return
        # 让 gateway.refresh() 自己管 query_interval_sec 节流；
        # 已经在 throttle 窗口内就不真查柜台，只做本地 sync。
        refresh_ok = True
        try:
            _settings = getattr(gateway, "settings", None)
            interval = float(getattr(_settings, "query_interval_sec", 30.0) or 30.0)
            last_query = float(getattr(trader, "_last_query", 0.0) or 0.0)
            if now - last_query >= interval:
                refresh_ok = bool(gateway.refresh())
        except Exception:  # noqa: BLE001 - 心跳不阻断任何流程
            refresh_ok = False
        try:
            trader._capture_broker_equity()
        except Exception:  # noqa: BLE001
            pass
        if refresh_ok:
            self._broker_heartbeat_at = now
            # 把刚查到的权益同步到 sizer / risk（即 broker_day_pnl 那条链）
            try:
                self._apply_broker_equity()
            except Exception:  # noqa: BLE001
                pass

    def _reconcile_ctp(self, *, gateway_timeout: float | None = None) -> None:
        """扫描前向柜台对一次账。持仓对不上才拦开仓；资金按期货公司数字改本地。

        gateway_timeout 控制柜台查询的等待上限（秒）。scan 上下文传 5 秒，
        登录恢复不传（默认 20 秒），避免柜台慢时卡主循环太长。
        """
        if not self.trader_capabilities.can_query_positions or not hasattr(self.trader, "reconcile"):
            return
        try:
            report = self._call_reconcile(gateway_timeout=gateway_timeout)
            self._apply_reconcile(report, phase="runtime")
        except Exception as exc:  # noqa: BLE001
            logger.exception("柜台对账修复出错: {}", exc)
            self._record_event("reconcile_error", error=str(exc))
            # 热更新缺了认领相关方法时不要熔断开仓；别的对账失败仍拦开仓。
            msg = str(exc)
            skip_halt = "has no attribute" in msg and any(
                name in msg
                for name in ("_own_fill_too_fresh", "_note_own_fill", "_book_external_close")
            )
            if not skip_halt:
                mark = getattr(self.trader, "mark_reconcile_unknown", None)
                if callable(mark):
                    mark(f"对账异常：{exc}")
        try:
            self._apply_broker_equity()
        except Exception as exc:  # noqa: BLE001
            logger.warning("同步期货公司资金失败: {}", exc)

    def _uses_ctp_broker_funds(self) -> bool:
        """当前是不是已经连上 CTP、并且有期货公司资金数字可以跟。"""
        if not self.trader_capabilities.can_query_positions:
            return False
        if getattr(self.trader, "last_broker_snapshot", None):
            return True
        return getattr(self.trader, "last_broker_equity", None) is not None

    def _apply_broker_equity(self) -> None:
        """常驻算手数、风控、配置权益都改成期货公司刚查到的数字。"""
        if not hasattr(self.trader, "gateway"):
            return
        try:
            from src.account.ctp_sync import apply_broker_runtime

            apply_broker_runtime(
                self.root,
                cfg=self.cfg,
                sizer=self.sizer,
                risk=self.risk,
                trader=self.trader,
            )
            # 多腿各有一套 sizer，权益和可用资金要一起对齐。
            from src.scheduler.sizers import all_sizers

            primary = getattr(self, "sizer", None)
            for item in all_sizers(self):
                if item is primary:
                    continue
                item.capital = primary.capital if primary is not None else item.capital
                item.cash_available = getattr(primary, "cash_available", None)
            self._sync_capital_once()
        except Exception as exc:  # noqa: BLE001
            logger.warning("按柜台资金改本地账失败，开平仓规则不变: {}", exc)

    def _sync_capital_once(self) -> None:
        """登录后第一次拿到柜台权益，把账户权益写回配置文件。

        风控页那行写着「实盘对账后会按柜台余额自动改写这里」；不写盘的话，
        交易配置页重启后还停在开户本金，和「账户分析」的当前余额对不上。
        只写一次，之后靠成交入账再写，避免盯市每跳刷盘。
        """
        if getattr(self, "_capital_written", False):
            return
        try:
            equity = float(getattr(self.sizer, "capital", 0) or 0)
        except (TypeError, ValueError):
            return
        if equity <= 0:
            return
        root = getattr(self, "root", None)
        path = Path(root) / "config" / "config.yaml" if root else None
        if path is not None and not path.exists():
            return
        try:
            from src.account.signal_book import write_capital_to_config

            write_capital_to_config(equity, config_path=path)
            self._capital_written = True
        except Exception as exc:  # noqa: BLE001 - 写盘失败不影响开平仓
            logger.warning("账户权益写回配置失败: {}", exc)

    _ctp_retry_sec = 60.0

    def _arm_ctp(self) -> bool:
        """
        执行通道是柜台 API 时，启动就完成认证、登录、结算单确认，并按柜台资金改本地账。

        返回是否已经连上柜台。连不上时置 logged_in=False，隔一段时间再重试，
        不能让「启动时连不上」变成整晚都不再登录。
        """
        if not self.trader_capabilities.orders_via_broker:
            return True
        if self.cfg.get("dry_run", True):
            logger.warning("模拟开关开着，CTP 不会连接柜台，也不会发单")
            self.logged_in = True
            self._ctp_last_error = ""
            return True
        if not hasattr(self.trader, "connect"):
            self.logged_in = True
            self._ctp_last_error = ""
            return True

        now = datetime.now()
        retry_at = getattr(self, "_ctp_retry_at", None)
        if retry_at is not None and now < retry_at:
            return False

        from src.trader.go_live import strategy_order_block_reason

        blocked_stage = strategy_order_block_reason(self.cfg)
        if blocked_stage:
            # 上线阶段只作提示：策略开仓不再被阶段拦截，平仓和清仓照常。
            logger.info("上线提示：{}（仅提示，不拦截）", blocked_stage)

        from src.account.ctp_sync import resident_book_guard

        book_block = resident_book_guard(self.root, self.cfg)
        if book_block:
            self.logged_in = False
            self._ctp_last_error = book_block
            self._ctp_retry_at = now + timedelta(seconds=self._ctp_retry_sec)
            logger.error("CTP 常驻未连接：{}", book_block)
            try:
                from src.ops.alerts import emit_alert

                emit_alert("ctp_book_mismatch", book_block, level="error", root=getattr(self, "root", None))
            except Exception:  # noqa: BLE001
                pass
            return False

        ok, message = self.trader.connect()
        if ok:
            self.logged_in = True
            self._ctp_last_error = ""
            self._ctp_retry_at = None
            logger.info("CTP {}", message)
            try:
                # 连上了就把「CTP 没有连上」这类过期告警撤掉，别让面板一直挂着旧状态。
                from src.ops.alerts import emit_recovery

                emit_recovery("ctp_up", f"CTP 已连上：{message}")
            except Exception:  # noqa: BLE001
                pass
            self._startup_equity_sync()
            self._reprotect_positions(self._cancel_protective_orphans())
            return True

        self.logged_in = False
        self._ctp_last_error = message
        self._ctp_retry_at = now + timedelta(seconds=self._ctp_retry_sec)
        logger.error(
            "CTP 没有连上：{}。扫描会继续，但开新仓会停，{} 秒后重试登录和对账。",
            message,
            int(self._ctp_retry_sec),
        )
        try:
            from src.ops.alerts import emit_alert

            emit_alert("ctp_down", f"CTP 没有连上：{message}", level="error", root=getattr(self, "root", None))
        except Exception:  # noqa: BLE001
            pass
        return False

    def _cancel_protective_orphans(self) -> set[str]:
        """启动时撤掉上一次进程留下的条件止损单。

        返回撤不掉的合约集合，补挂时跳过这些品种（避免两张单抢同一手仓）。
        优先按落盘记录逐张撤（重启后程序没发过这些单，只能靠记录认 ref）；
        另外柜台委托查询会把条件单也带回来，那些「没有对应持仓」的遗留条件单
        留着只会占着委托、触发时被柜台拒，这里一并撤掉。
        撤不掉的会在日志和告警里点名，需要去券商客户端手撤。
        """
        if getattr(self, "_protective_orphans_done", False):
            return set()
        self._protective_orphans_done = True
        trader = getattr(self, "trader", None)
        if trader is None or not hasattr(trader, "gateway"):
            return set()
        try:
            from src.trader.protective import create_protective_adapter

            adapter = getattr(trader, "_protective_adapter", None)
            if adapter is None:
                adapter = create_protective_adapter(trader)
                trader._protective_adapter = adapter
            cancel_orphans = getattr(adapter, "cancel_orphans", None)
            if not callable(cancel_orphans):
                return set()
            results = cancel_orphans()
            failed_symbols = set(getattr(adapter, "_failed_orphan_symbols", set()) or set())
        except Exception as exc:  # noqa: BLE001
            logger.warning("启动清理遗留条件止损异常: {}", exc)
            # 没走完就把标志复位，下一次连上柜台会再试，别让遗留单一直挂着。
            self._protective_orphans_done = False
            return set()
        # 柜台委托查询带回来的条件单：本进程没发过（foreign），合约又已经没持仓的，
        # 撤掉。留着它们既占委托，又会在触发时被柜台按「可平不足」拒掉。
        failed_symbols |= self._cancel_stale_conditionals(trader)
        if not results:
            self._clear_orphan_alert()
            return failed_symbols
        failed = [item for item in results if not item[1]]
        if failed:
            text = "、".join(f"{ref}（{msg}）" for ref, _ok, msg in failed)
            logger.error("有 {} 张遗留条件止损没撤掉：{}", len(failed), text)
            try:
                from src.ops.alerts import emit_alert

                emit_alert(
                    "protective_orphan",
                    f"重启清理条件止损失败：{text}。请到券商客户端手动撤单，"
                    "否则它占着可平仓位，平仓可能被拒。",
                    level="error",
                    root=getattr(self, "root", None),
                )
            except Exception:  # noqa: BLE001
                pass
        else:
            logger.info("启动清理遗留条件止损：已撤 {} 张", len(results))
            self._clear_orphan_alert()
        return failed_symbols

    def _clear_orphan_alert(self) -> None:
        """这次没有遗留单、或全部清理完：补一条恢复行，把上次的红色告警撤掉。

        只在确实还挂着 related 告警时才写，避免每次启动都往告警文件里塞一行。
        """
        root = getattr(self, "root", None)
        if root is None:
            return
        try:
            from src.ops.alerts import active_alert, emit_recovery

            active = active_alert(
                root,
                codes=("protective_orphan",),
                run_id=getattr(self, "run_id", None),
            )
            if not isinstance(active, dict):
                return
            emit_recovery(
                "protective_orphans_ok",
                "重启清理遗留条件止损：没有遗留单，或已全部撤掉/柜台已查不到",
                root=root,
            )
        except Exception as exc:  # noqa: BLE001 - 恢复记录是旁路，不影响开平仓
            logger.debug("运行页遗留条件止损告警恢复写入失败: {}", exc)

    def _cancel_stale_conditionals(self, trader: object) -> set[str]:
        """撤掉柜台里「本进程没发过、合约又没有持仓」的条件止损/平仓单。

        这类单是上一个进程挂的，落盘记录丢了就没人认领；只要还挂着，
        柜台每轮委托查询都会把它当成「还有未完成委托」。条件单又不会自己结束，
        不撤就会一直挡着同合约开新仓。有持仓的不动——它正保护着仓位。

        判断条件单优先看 StopPrice；老柜台不带这个字段时退回「平仓方向」，
        反正没有持仓的平仓单留着也没用（触发只会被按可平不足拒掉）。
        """
        from src.trader.ctp_logic import OFFSET_OPEN, is_terminal, symbol_key

        gateway = getattr(trader, "gateway", None)
        table = getattr(gateway, "table", None)
        orders = getattr(table, "orders", None)
        cancel = getattr(gateway, "cancel", None)
        if not isinstance(orders, dict) or not callable(cancel):
            return set()
        if not bool(getattr(gateway, "positions_ready", False)):
            # 还没查到持仓时不动手：分不清是遗留单还是在保护持仓。
            return set()
        positions = getattr(gateway, "positions", {}) or {}
        failed: set[str] = set()
        for ref, order in list(orders.items()):
            if not getattr(order, "foreign", False) or is_terminal(str(getattr(order, "status", ""))):
                continue
            offset = str(getattr(order, "offset", "") or "").strip()
            if offset in {"", OFFSET_OPEN}:
                continue
            symbol = str(getattr(order, "symbol", "") or "")
            view = positions.get(symbol_key(symbol)) if symbol else None
            if view is not None and (view.long_lots > 0 or view.short_lots > 0):
                logger.info("柜台条件止损 {} {} 还有持仓在保护，保留不撤", ref, symbol)
                continue
            try:
                ok, message = cancel(ref)
            except Exception as exc:  # noqa: BLE001
                ok, message = False, str(exc)
            if ok:
                logger.info("启动清理：撤掉没有持仓的遗留平仓单（含条件止损）{} {}", ref, symbol)
            else:
                failed.add(symbol)
                logger.warning(
                    "启动清理：遗留条件止损 {} {} 撤不掉：{}。请到券商客户端手撤。",
                    ref, symbol, message,
                )
        return failed

    def _reprotect_positions(self, skip_symbols: set[str] | None = None) -> None:
        """重启清理遗留单后，给已有持仓按当前止损价补挂条件止损。

        只跑一次（进程内）。价格用策略当前的止损：移动止损优先，其次初始止损。
        没有止损价的持仓无法补挂，会点名告警，提醒这部分仓位只有本地止损。
        """
        if getattr(self, "_protective_reprotect_done", False):
            return
        self._protective_reprotect_done = True
        self._ensure_protection(skip_symbols, verbose=True)

    def _ensure_protection(
        self, skip_symbols: set[str] | None = None, *, verbose: bool = False
    ) -> None:
        """有仓无保护就补挂：缺多少手补多少手，剩余仓位被部分平掉后也靠它恢复。"""
        trader = getattr(self, "trader", None)
        fn = getattr(trader, "ensure_protection", None)
        if not callable(fn):
            return
        positions = getattr(getattr(self, "strategy", None), "positions", None) or {}
        skip = set(skip_symbols or set())
        items: list[tuple[str, str, int, float]] = []
        skipped: list[str] = []
        for key, pos in list(positions.items()):
            side = str(getattr(pos, "side", "flat") or "flat")
            volume = int(getattr(pos, "volume", 0) or 0)
            if side not in {"long", "short"} or volume <= 0:
                continue
            stop = float(getattr(pos, "trail_stop", 0) or 0)
            if stop <= 0:
                stop = float(getattr(pos, "initial_stop", 0) or 0)
            symbol = str(getattr(pos, "symbol", "") or key)
            if symbol in skip:
                # 遗留条件单没撤掉，再挂一张会两张单抢同一手仓。
                skipped.append(f"{symbol}(遗留条件单未撤)")
                continue
            if stop <= 0:
                skipped.append(f"{symbol}(无止损价)")
                continue
            items.append((symbol, side, volume, stop))
        placed = 0
        if items:
            try:
                placed = int(fn(items))
            except Exception as exc:  # noqa: BLE001
                logger.warning("检查/补挂条件止损异常: {}", exc)
                return
        if verbose:
            logger.info(
                "检查条件保护：补挂 {} 笔；未挂 {}", placed, "、".join(skipped) or "无",
            )
        elif placed:
            logger.info("补挂条件止损 {} 笔", placed)
        if verbose and skipped:
            try:
                from src.ops.alerts import emit_alert

                emit_alert(
                    "protective_reprotect",
                    f"重启后这些持仓没有补上柜台条件止损：{'、'.join(skipped)}。"
                    "它们目前只有本地止损保护。",
                    level="warning",
                    root=getattr(self, "root", None),
                )
            except Exception:  # noqa: BLE001
                pass

    def _startup_equity_sync(self) -> None:
        """连上柜台后先查权益，按期货公司数字改本地账，再进入扫描。"""
        if not hasattr(self.trader, "reconcile"):
            return
        try:
            report = self._call_reconcile()
            self._apply_reconcile(report, phase="startup")
            self._apply_broker_equity()
            ok = bool(getattr(report, "ok", False))
            diffs = "；".join(getattr(report, "diffs", None) or [])
            if ok:
                logger.info("启动权益核对完成：{}", diffs or "持仓一致")
            else:
                logger.warning(
                    "启动权益已按柜台改本地账，但持仓还对不上：{}", diffs or "柜台查询未完成"
                )
            self._startup_reconcile_pending = False
            # 启动 reconcile 成功：记录时间戳，避免启动后第一次 scan 再 reconcile 一次
            if hasattr(self, "_last_reconcile_at"):
                import time as _time
                self._last_reconcile_at = _time.monotonic()
        except Exception as exc:  # noqa: BLE001
            logger.exception("启动时向柜台核对资金失败: {}", exc)
            mark = getattr(self.trader, "mark_reconcile_unknown", None)
            if callable(mark):
                mark(f"启动对账异常：{exc}")
