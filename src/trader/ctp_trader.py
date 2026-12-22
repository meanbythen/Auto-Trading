"""
CTP 执行通道。

功能：给策略用的下单接口。内部完成登录、按合约报单、区分平今和平昨、接收回报、和柜台对账。
原理：策略仍然只说买开、卖开或平仓。这一层把它翻译成柜台认的方向和开平。
上期所、能源中心、大商所先平昨再平今。郑商所、中金所用普通平仓。
和柜台净持仓不一致时，停止开新仓，平仓仍然允许。
动态权益、可用资金以期货公司柜台为准，对不上就改本地账，不因此拦开仓。
"""

from __future__ import annotations

import threading
import time
from contextlib import nullcontext
from datetime import datetime
from typing import Any, Callable, Iterable

from loguru import logger

from src.trader.base import DEFAULT_CAPABILITIES, Capabilities, OrderRequest, OrderResult, TraderBase
from src.trader.ctp_gateway import CtpGateway, CtpSettings
from src.trader.ctp_logic import (
    OFFSET_OPEN,
    CloseSlice,
    PositionView,
    ReconcileReport,
    book_differences,
    check_order_instruction,
    describe_positions,
    describe_working_orders,
    close_direction,
    is_terminal,
    needs_close_split,
    open_direction,
    plan_close,
    product_code,
    symbol_key,
    three_way_diff,
    OFFSET_CLOSE_TODAY,
    OFFSET_CLOSE_YESTERDAY,
)
from src.trader.order_timeline import OrderTimeline, elapsed_ms, now_iso


class CtpTrader(TraderBase):
    """华泰 CTP 交易通道。可以注入 gateway，测试时不连接真实柜台。"""

    def __init__(self, cfg: dict[str, Any], gateway: CtpGateway | None = None) -> None:
        self.cfg = cfg
        # 测试可以塞进一个假的网关。这时用网关自己的连接参数，避免和空配置各算各的。
        self.settings = gateway.settings if gateway is not None else CtpSettings.from_cfg(cfg)
        self.gateway = gateway or CtpGateway(self.settings)
        self._timeline = OrderTimeline(self.settings.project_root or cfg.get("_project_root"))
        self.gateway.order_event_handler = self._record_gateway_event
        self._books_match = False
        self._last_query = 0.0
        self._last_note = "还没有和柜台对过账"
        # 交易台和常驻共用这一份通道。查挂单到报单之间只放一笔过去，
        # 否则两边各自查到「没有挂单」，会对同一根 K 线各报一笔。
        self._order_gate = threading.Lock()
        self.last_broker_equity: float | None = None
        # 最近一次三方对账的完整结果，给运行台和启动修复用。
        self.last_report: ReconcileReport | None = None
        # 最近一次柜台资金查询的完整数字，给常驻同步账号、可用、保证金、当日盈亏。
        self.last_broker_snapshot: dict[str, Any] | None = None
        fronts = getattr(self.settings, "td_fronts", ()) or (self.settings.td_front,)
        logger.info(
            "CTP 通道已准备。操作账={} 账号={} 前置{}台 第一台={} AppID={}，平今平昨品种={}",
            "真实" if self.settings.account_kind == "live" else "仿真",
            self.settings.user_id,
            len([item for item in fronts if item]),
            self.settings.td_front,
            self.settings.app_id,
            ",".join(self.settings.close_split),
        )

    @property
    def capabilities(self) -> Capabilities:
        return DEFAULT_CAPABILITIES["ctp"]

    def connect(self) -> tuple[bool, str]:
        """连接交易前置，并完成认证、登录、结算单确认。"""
        if self.cfg.get("dry_run", True):
            return False, "模拟开关开着，不会连接柜台"
        return self.gateway.connect()

    def shutdown(self) -> None:
        """退出时释放动态库。"""
        self.gateway.close()

    def set_fill_handler(self, handler: Callable[[dict[str, Any]], None] | None) -> None:
        """全部成交时回调。用来把真实成交写进程序自己的账，并且只写一次。

        事件化（60.22.24）：EventBus 注入后 gateway 会优先 publish_safe("order_filled")。
        这个旧 handler 只在 EventBus 没有订阅者时 fallback 生效。
        """
        self.gateway.fill_handler = handler

    def set_event_bus(self, bus) -> None:
        """注入 EventBus。gateway 成交回报优先 publish_safe('order_filled', ...)。"""
        self._event_bus = bus
        self.gateway.event_bus = bus

    @staticmethod
    def _is_protective_order(order: Any) -> bool:
        """柜台挂着的条件止损平仓单：不是开仓，且带止损价。

        这种单按设计长期挂在柜台等触发，不代表「上一笔还没完」，
        不能拿它去挡新开仓，否则一张保护单会把整个会话的开仓锁死。
        """
        if order is None:
            return False
        try:
            stop = float(getattr(order, "stop_price", 0) or 0)
        except (TypeError, ValueError):
            return False
        if stop <= 0:
            return False
        return str(getattr(order, "offset", "") or "") != OFFSET_OPEN

    def has_working_order(
        self,
        symbol: str | None = None,
        *,
        include_protective: bool = False,
    ) -> bool:
        """这一笔还在柜台里，没有全部成交、拒单或撤单。

        默认不把保护性条件止损单算进来（include_protective=False）：
        它按设计一直挂着，只该在平仓时由保护单适配器撤掉。
        """
        for order in self.gateway.table.orders.values():
            if is_terminal(order.status):
                continue
            if not include_protective and self._is_protective_order(order):
                continue
            if symbol and symbol_key(order.symbol) != symbol_key(symbol):
                continue
            return True
        return False

    def has_working_protective(self, symbol: str | None = None) -> bool:
        """该合约柜台还挂着一张条件止损单（等触发，永远不会自己结束）。"""
        for order in self.gateway.table.orders.values():
            if is_terminal(order.status):
                continue
            if not self._is_protective_order(order):
                continue
            if symbol and symbol_key(order.symbol) != symbol_key(symbol):
                continue
            return True
        return False

    def _unknown_working(self, symbol: str | None = None) -> bool:
        """重连后柜台还有本程序没记过的未完成单。按品种判断，不牵连别的合约。"""
        refs = list(getattr(self.gateway, "unknown_working", []) or [])
        if not refs:
            return False
        if not symbol:
            return True
        target = symbol_key(symbol)
        for ref in refs:
            order = self.gateway.table.get(ref)
            if order is None:
                return True
            order_symbol = str(getattr(order, "symbol", "") or "").strip()
            # 合约查不出来的单按「可能是本品种」保守处理。
            if not order_symbol or symbol_key(order_symbol) == target:
                return True
        return False

    def blocks_new_opens(self, symbol: str | None = None) -> bool:
        """持仓对不上、或本品种上一笔还没完，不允许开新仓。资金差额不拦。

        只拦传进来的这个品种：别的品种挂着一张单（含条件止损），
        不能把整个账户的新开仓都停掉。
        """
        if self.has_working_order(symbol) or self._unknown_working(symbol):
            self._last_note = "有报单还没全部成交，先停止开新仓"
            return True
        return not self._books_match

    def mark_reconcile_unknown(self, reason: str) -> None:
        """对账过程抛异常：按「未知=不匹配」处理，停止开新仓，等下一轮再对。"""
        self._books_match = False
        self._last_note = reason

    def reconcile(
        self,
        internal: dict[str, int],
        ledger: dict[str, int] | None = None,
        *,
        gateway_timeout: float | None = None,
    ) -> tuple[bool, str]:
        """
        查询柜台真实持仓和资金。

        资金按期货公司数字改本地账，差额不拦开仓。
        净持仓对不上才记下失败，调用方停止开新仓。
        查询间隔没到时，用上一次的柜台结果再比一次，避免频繁查询被柜台拒绝。

        ledger 传入时按「柜台 / 信号账户 / 程序内存」三方比较；
        不传时保持旧行为，只比程序和柜台。

        gateway_timeout 覆盖本次查询的等待上限（秒）。登录恢复场景不传（默认 20 秒）；
        常驻 scan 上下文传短一点（5 秒），避免柜台慢时卡主循环。
        """
        memory = {symbol_key(k): int(v or 0) for k, v in (internal or {}).items()}
        ledger_nets = {symbol_key(k): int(v or 0) for k, v in (ledger or {}).items()}
        at = datetime.now().isoformat(timespec="seconds")

        def _unavailable(note: str) -> tuple[bool, str]:
            """柜台查询没做成：禁止据此修复内存，只留下原因。"""
            self._books_match = False
            self._last_note = note
            self.last_report = ReconcileReport(
                at=at,
                queried=False,
                broker={},
                ledger=dict(ledger_nets) if ledger is not None else {},
                memory=dict(memory),
                funds=None,
                ok=False,
                diffs=[note],
            )
            return False, note

        if self.cfg.get("dry_run", True):
            return _unavailable("模拟开关开着，没有柜台持仓可对")
        if not self.gateway.session.ready:
            return _unavailable("还没登录成功，先停止开新仓")
        now = time.time()
        # 复用上次查询结果时，快照不能太旧：过期持仓不能拿去「修仓」。
        max_age = max(float(self.settings.query_interval_sec or 0) * 2.0, 120.0)
        age = self.gateway.positions_age_sec()
        need_refresh = (now - self._last_query) >= self.settings.query_interval_sec
        if not need_refresh and (age is None or age > max_age or not self.gateway.positions_ready):
            need_refresh = True
        if need_refresh:
            ok = self.gateway.refresh(timeout=gateway_timeout)
            self._last_query = now
            if not ok:
                return _unavailable("查询柜台持仓或资金失败，先停止开新仓")
        elif not self.gateway.positions_ready:
            return _unavailable("柜台持仓快照未就绪，先停止开新仓")
        self._capture_broker_equity()
        extra_text = self._sync_signal_book()
        available = self.gateway.available
        money = f"{available:.2f}" if available is not None else "未知"
        broker = {symbol_key(k): int(v.net) for k, v in self.gateway.positions.items()}

        if ledger is None:
            notes = book_differences(internal, self.gateway.positions)
            self._books_match = not notes
            report_ok = not notes
            diffs = list(notes)
            unclaimed: list[str] = []
            phantom: list[str] = []
            extra: list[str] = []
        else:
            report_ok, diffs, unclaimed, phantom, extra = three_way_diff(
                broker, ledger_nets, memory
            )
            self._books_match = not diffs

        if diffs:
            self._last_note = "；".join(diffs) + f"。可用资金 {money}。持仓对不上，停止开新仓"
            if extra_text:
                self._last_note = self._last_note + "。" + extra_text
            prev = getattr(self, "last_report", None)
            same = bool(prev is not None and list(getattr(prev, "diffs", []) or []) == list(diffs))
            if same:
                logger.debug("柜台持仓仍不一致: {}", self._last_note)
            else:
                logger.warning("柜台持仓不一致: {}", self._last_note)
        else:
            self._last_note = f"持仓一致。可用资金 {money}"
            if extra_text:
                self._last_note = self._last_note + "。" + extra_text
            logger.info("柜台对账通过: {}", self._last_note)
        self.last_report = ReconcileReport(
            at=at,
            queried=True,
            broker=broker,
            ledger={} if ledger is None else dict(ledger_nets),
            memory=dict(memory),
            funds=available,
            ok=report_ok,
            diffs=diffs,
            unclaimed=unclaimed,
            phantom=phantom,
            extra=extra,
        )
        return report_ok, self._last_note

    def _capture_broker_equity(self) -> None:
        """记下柜台刚查到的资金，给常驻同步账号、权益、可用和当日盈亏。"""
        from src.trader.ctp_display import parse_account

        raw_account = dict(getattr(self.gateway, "account", None) or {})
        available = getattr(self.gateway, "available", None)
        if available is not None and "available" not in raw_account:
            raw_account["available"] = available
        if "balance" not in raw_account and available is not None:
            raw_account["balance"] = available
        parsed = parse_account(raw_account)
        settings = getattr(self.gateway, "settings", None)
        broker_id = str(parsed.get("account_id") or getattr(settings, "user_id", "") or "")
        parsed["user_id"] = broker_id
        parsed["account_id"] = broker_id
        self.last_broker_snapshot = parsed
        try:
            value = float(parsed.get("balance") or 0)
        except (TypeError, ValueError):
            value = 0.0
        if value <= 0:
            try:
                value = float(available) if available is not None else 0.0
            except (TypeError, ValueError):
                return
        if value > 0:
            self.last_broker_equity = value

    def fetch_account_snapshot(self) -> tuple[bool, str]:
        """向柜台查一遍持仓和可用资金，给交易台对照。"""
        if not self.gateway.session.ready:
            return False, "还没登录，不能查持仓"
        ok = self.gateway.refresh()
        if not ok:
            return False, "查询持仓或资金超时，请过一两秒再点「查持仓」"
        text = describe_positions(self.gateway.positions, self.gateway.available)
        extra = self._sync_signal_book()
        if extra:
            text = text + " " + extra
        logger.info("柜台持仓查询：{}", text)
        return True, text

    def _sync_signal_book(self) -> str:
        """把柜台资金写进华泰仿真或华泰真实那本账，给账户分析看。"""
        root = str(self.settings.project_root or "") or "."
        try:
            from src.account.ctp_sync import push_gateway_account

            return push_gateway_account(root, self.gateway)
        except Exception as exc:  # noqa: BLE001
            logger.warning("柜台资金没写进账户分析: {}", exc)
            return ""

    def fetch_contracts(self, keyword: str) -> tuple[bool, str]:
        """按代码或前缀查合约列表，给交易台合约页。"""
        if not self.gateway.session.ready:
            return False, "还没登录，不能查合约"
        return self.gateway.query_contracts(keyword)

    def fetch_contract_costs(self, symbol: str) -> tuple[bool, dict]:
        """点中一行后补保证金和手续费。"""
        if not self.gateway.session.ready:
            return False, {}
        return self.gateway.query_contract_costs(symbol)

    def fetch_working_orders(self) -> tuple[bool, str]:
        """向柜台查今天的委托（含已成交）。改价前先看还有没有未完成的。"""
        if not self.gateway.session.ready:
            return False, "还没登录，不能查委托"
        ok, rows = self.gateway.query_working_orders()
        if not ok:
            return False, "查询委托超时，请过一两秒再点「查委托」"
        text = describe_working_orders(rows)
        logger.info("仿真委托查询：{}", text)
        return True, text

    def fetch_trades(self) -> tuple[bool, str]:
        """向柜台查今天的成交。"""
        if not self.gateway.session.ready:
            return False, "还没登录，不能查成交"
        ok, rows = self.gateway.query_trade_history()
        if not ok:
            return False, "查询成交超时，请过一两秒再点「刷新成交」"
        if not rows:
            text = "今天还没有成交。"
        else:
            text = f"今天成交 {len(rows)} 笔（窗口成交表会列出明细）"
        logger.info("柜台成交查询：{}", text)
        return True, text

    def cancel_ref(self, order_ref: str) -> OrderResult:
        """撤销指定编号。交易台「撤选中」和常驻超时撤单都走网关同一条撤单。"""
        ref = str(order_ref or "").strip()
        if not ref:
            return OrderResult(ok=False, message="没有委托编号，不能撤", assumed_fill=False)
        ok, message = self.gateway.cancel(ref)
        return OrderResult(ok=ok, message=message, order_id=ref, assumed_fill=False)

    def cancel_all_working(self, symbol: str = "", *, ignore_threshold: bool = False) -> OrderResult:
        """撤销还没完结的委托。可只撤当前合约。

        2026-12-21 修：阈值到了（默认 8 笔撤单）就真停，不让死循环继续。
        之前 Bug：柜台说"已撤"但本地没同步 → 每轮还是找着它发撤单 → 撤单笔数涨到 39+ 还不停。
        现在有两条出路：
        - Bug 1：on_cancel_error 里收到"已撤"错误时主动标记 terminal → targets 自然消失
        - Bug 2：如果还是找着 targets 但阈值到了，直接返回让平仓流程继续

        ignore_threshold：平仓前清障时传 True。平仓是降风险，必须能把挡着的挂单撤掉；
        阈值只用来防每轮刷撤单，不能把平仓卡死到要人工点按钮。
        """
        self.fetch_working_orders()
        activity = getattr(self.gateway, "activity", None)
        cancel_warn = getattr(activity, "cancel_warn", 8) if activity else 8
        cancel_count = activity.cancels if activity else 0
        # 先看阈值。如果已经超额撤了还在跑，说明有漏网之鱼没被 Bug 1 兜住。
        # 此时柜台那边大概率没有真的挂单挡着（否则柜台会正常接受撤单，不会反复报"已撤"），
        # 停下来让平仓流程继续。
        if not ignore_threshold and cancel_count >= cancel_warn and cancel_warn > 0:
            logger.warning(
                "撤单笔数已达阈值 {}，停止继续撤单，让平仓流程继续（当前已撤 {} 笔）",
                cancel_warn, cancel_count,
            )
            return OrderResult(
                ok=True,
                message=f"撤单笔数已达阈值 {cancel_warn}，停止继续撤单",
                assumed_fill=False,
            )
        targets = []
        for order in self.gateway.table.orders.values():
            if is_terminal(order.status):
                continue
            if symbol and symbol_key(order.symbol) != symbol_key(symbol):
                continue
            targets.append(order)
        if not targets:
            return OrderResult(ok=True, message="没有未成交委托", assumed_fill=False)
        notes: list[str] = []
        for order in targets:
            # 每个 target 再检查一次阈值——如果循环里阈值触发了（最后一轮），也停下来
            if not ignore_threshold and activity and activity.cancels >= cancel_warn:
                logger.warning(
                    "撤单笔数已达阈值 {}，停止继续撤单（本轮已发 {} 笔）",
                    cancel_warn, len(notes),
                )
                break
            ok, message = self.gateway.cancel(order.order_ref)
            notes.append(message)
            time.sleep(0.2)
        return OrderResult(ok=True, message="；".join(notes) if notes else "阈值触发未发撤单", assumed_fill=False)

    def _record_gateway_event(self, stage: str, payload: dict[str, Any]) -> None:
        row = dict(payload)
        trace_id = str(row.pop("trace_id", "") or "")
        try:
            self._timeline.record(stage, trace_id=trace_id, **row)
        except Exception as exc:  # noqa: BLE001
            logger.warning("CTP 订单时间线写失败 {}: {}", stage, exc)

    def _record_preflight(
        self,
        req: OrderRequest,
        started_at: str,
        *,
        ok: bool,
        check: str,
        message: str,
    ) -> dict[str, Any]:
        finished_at = now_iso()
        try:
            return self._timeline.record(
                "preflight",
                trace_id=req.trace_id,
                symbol=req.symbol,
                side=req.side,
                volume=int(req.volume),
                theory_price=(req.meta or {}).get("theory_price"),
                latest_price=(req.meta or {}).get("latest_price"),
                latest_price_at=(req.meta or {}).get("latest_price_at") or "",
                order_price=req.price,
                bar_id=req.bar_id,
                ok=bool(ok),
                check=check,
                message=message,
                account_kind=self.settings.account_kind,
                dry_run=bool(self.cfg.get("dry_run", True)),
                broker_ready=bool(self.gateway.session.ready and not self.gateway.session.need_order_check),
                preflight_at=finished_at,
                stage_ms=elapsed_ms(started_at, finished_at),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("CTP 前置检查时间线写失败: {}", exc)
            return {"ts": finished_at}

    def _reject_order(self, req: OrderRequest, started_at: str, check: str, message: str) -> OrderResult:
        row = self._record_preflight(req, started_at, ok=False, check=check, message=message)
        finished_at = now_iso()
        try:
            self._timeline.record(
                "channel_result",
                trace_id=req.trace_id,
                symbol=req.symbol,
                side=req.side,
                volume=int(req.volume),
                order_price=req.price,
                ok=False,
                message=message,
                channel_result_at=finished_at,
                stage_ms=elapsed_ms(started_at, finished_at),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("CTP 拒绝结果时间线写失败: {}", exc)
        return OrderResult(
            ok=False,
            message=message,
            assumed_fill=False,
            raw={
                "trace_id": req.trace_id,
                "bar_id": req.bar_id,
                "meta": dict(req.meta or {}),
                "preflight_at": row.get("ts") or "",
                "channel_result_at": finished_at,
            },
        )

    def place_order(self, req: OrderRequest, *, max_volume: int | None = None) -> OrderResult:
        """
        提交报单。交易台按钮和常驻策略的唯一发单入口。

        开仓一笔。平仓在沥青、玉米上按今仓昨仓拆开，可能变成两笔。
        只有柜台确认全部成交才算 filled。点击成功不算成交。
        同一时间只放一笔单过这道门，交易台和常驻不会各查一次挂单、各报一笔。
        max_volume 只允许往下压，不能抬高登录时的本机上限。

        发单前处理出错（还没进 gateway.submit）时收成一条拒单返回：
        这时什么都没有发出去，不该让调度层按「委托结果未知」全局熔断开仓。
        已经发出去之后的异常仍然上抛，交给调度层熔断和人工核对。
        """
        gate = getattr(self, "_order_gate", None)
        with (gate if gate is not None else nullcontext()):
            self._order_sent_to_gateway = False
            try:
                return self._place_order_locked(req, max_volume=max_volume)
            except Exception as exc:  # noqa: BLE001
                if self._order_sent_to_gateway:
                    raise
                logger.exception("CTP 报单前置处理异常（还没发到柜台）: {}", exc)
                return self._reject_order(
                    req, now_iso(), "exception", f"报单前置处理异常：{exc}"
                )

    def _instruction_tick(self, symbol: str) -> float:
        """
        本机检查价格是否踩最小变动价位时用哪个 tick。

        期货和定价走同一个来源（domain.contracts.price_tick_for）：
        按「完整合约 → 品种表 → ctp.price_tick → 1」取值，保证报单价一定是
        自己所用的 tick 的整数倍。以前这里直接用 settings.price_tick（默认 1），
        au 0.02、i 0.5 这类合约会被本机误判成「不是最小变动价位的整数倍」。
        期权按「品种与合约表」里这个合约自己的 `price_tick`（例如 rb 期权 0.5
        与 rb 期货 1.0 不能混用）；表里没配就返回 0，跳过这一项，让柜台自己校验。
        """
        from src.domain.contracts import build_contracts, price_tick_for
        from src.domain.options import is_option

        if not is_option(symbol):
            tick = float(price_tick_for(self.cfg, symbol) or 0)
            return tick if tick > 0 else float(self.settings.price_tick or 0)
        row = build_contracts(self.cfg).get(str(symbol or "").strip().lower())
        try:
            tick = float((row or {}).get("price_tick") or 0)
        except (TypeError, ValueError):
            tick = 0.0
        return tick

    def _place_order_locked(self, req: OrderRequest, *, max_volume: int | None = None) -> OrderResult:
        started_at = now_iso()
        if self.cfg.get("dry_run", True):
            return self._reject_order(req, started_at, "dry_run", "模拟开关开着，不会向 CTP 发单")
        # 期权实盘隔离：开关关闭时，真实账号只允许平仓，不允许开仓。
        from src.account.option_guard import is_open_side, option_live_block_reason

        if is_open_side(req.side):
            option_block = option_live_block_reason(
                self.cfg, req.symbol, account_kind=self.settings.account_kind
            )
            if option_block:
                return self._reject_order(
                    req, started_at, "option_live_locked", option_block
                )
        missing = self.settings.missing()
        if missing:
            return self._reject_order(req, started_at, "config", "CTP 还缺：" + "、".join(missing))
        if req.price is None or float(req.price) <= 0:
            return self._reject_order(req, started_at, "price", "CTP 限价单需要价格")
        # 策略手数已经在仓位计算和风控里定好，发单层不再另按本机上限拦截；
        # 交易台手工下单仍保留本机上限，防止手滑点成超大单。
        limit = 0
        if self.settings.desk_session:
            limit = self.settings.max_order_volume
            if max_volume is not None and int(max_volume) > 0:
                current = int(max_volume)
                limit = min(limit, current) if limit > 0 else current
        blocked = check_order_instruction(
            req.symbol,
            float(req.price),
            int(req.volume),
            price_tick=self._instruction_tick(req.symbol),
            max_volume=limit,
        )
        if blocked:
            logger.error(blocked)
            return self._reject_order(req, started_at, "instruction", blocked)
        if self.gateway.trading_paused and req.side != "close":
            text = "已暂停开新仓，本笔没有发到柜台"
            logger.warning(text)
            return self._reject_order(req, started_at, "paused", text)
        if not self.gateway.session.ready or self.gateway.session.need_order_check:
            ok, message = self.connect()
            if not ok:
                return self._reject_order(req, started_at, "connection", message)
        # 连上并查回未完成报单之后再查挂单。断线时本地委托表可能是空的，
        # 先查会把「柜台其实还挂着单」当成没有，重登后又报一笔。
        # 保护性条件止损单不算「占着仓」（见 has_working_order），所以这里只看真挂单。
        if not self.settings.desk_session and self.has_working_order(req.symbol):
            text = (
                f"{req.symbol} 还有未成交委托占着仓。"
                "请先点「查委托」确认，再点「撤最近一笔」或「全撤未成交」，然后才能改价重报。"
            )
            logger.warning(text)
            return self._reject_order(req, started_at, "working_order", text)

        # 67.16.0 起一张开仓单对应一张条件止损单，加仓各自挂各自的，这里不再拦。
        volume = int(req.volume)
        if volume <= 0:
            return self._reject_order(req, started_at, "volume", "手数必须大于 0")

        if req.side == "close":
            slices, direction, error = self._close_plan(req)
            if error:
                return self._reject_order(req, started_at, "position", error)
        else:
            # 买开、卖开都是开仓，不拆今昨。
            slices = [CloseSlice(OFFSET_OPEN, volume)]
            direction = open_direction(req.side)

        preflight = self._record_preflight(
            req,
            started_at,
            ok=True,
            check="config,instruction,connection,position",
            message="CTP 前置检查通过",
        )
        orders = []
        # 平仓单真正要发之前才撤条件止损：前面还有今昨仓检查、手数检查，
        # 那些检查失败时不能先把仓位保护撤掉。撤一次通常几毫秒，柜台若已
        # 触发则由下面的撤单回报处理。
        if req.side == "close":
            self._cancel_protective_for_close(
                req.symbol, str(getattr(req, "position_side", "") or "")
            )
        for piece in slices:
            # 置位后再发：万一 submit 中途抛异常，上层能区分「还没发」和「可能已发」。
            self._order_sent_to_gateway = True
            order = self.gateway.submit(
                symbol=req.symbol,
                direction=direction,
                offset=piece.offset,
                volume=piece.volume,
                price=float(req.price),
                stop_price=req.stop_price,
                bar_id=req.bar_id,
                trace_id=req.trace_id,
                meta=req.meta,
            )
            orders.append(order)
            logger.info(
                "CTP {} {} {} {} 手 @ {} | {}",
                req.symbol,
                _direction_text(direction),
                _offset_text(piece.offset),
                piece.volume,
                req.price,
                _status_text(order),
            )

        filled_volume = sum(int(order.filled) for order in orders)
        accounted_volume = sum(int(order.accounted_volume) for order in orders)
        all_filled = filled_volume == volume and all(order.status == "filled" for order in orders)
        texts = [_status_text(order) for order in orders]
        message = "，".join(texts)
        if not all_filled and filled_volume > 0:
            message += f"（共成交 {filled_volume} 手）"
        elif filled_volume <= 0 and any(order.status == "cancelled" for order in orders):
            message += "（未成交）"
        rejected = [order.message for order in orders if order.status == "rejected" and order.message]
        if rejected:
            message = message + "：" + "；".join(rejected)
        avg = _avg_price(orders)
        # 还在柜台排队、或者已经部分成交，都说明这一笔已经发出去过。
        working = any(order.status in {"submitted", "partial"} for order in orders)
        finished_at = now_iso()
        raw = {
            "trace_id": req.trace_id,
            "meta": dict(req.meta or {}),
            "preflight_at": preflight.get("ts") or "",
            "channel_result_at": finished_at,
            "filled": all_filled,
            "accounted": filled_volume > 0 and accounted_volume >= filled_volume,
            "fill_price": avg,
            "filled_volume": filled_volume,
            "accounted_volume": accounted_volume,
            # 每笔报单的成交情况。拆平今/平昨时会不止一笔，补记要按报单逐笔算增量。
            "orders": [
                {
                    "order_ref": order.order_ref,
                    "trace_id": order.trace_id,
                    "meta": dict(order.meta or {}),
                    "filled": int(order.filled),
                    "accounted_volume": int(order.accounted_volume),
                    "avg_price": float(order.avg_price or 0),
                    "status": order.status,
                    "foreign": bool(order.foreign),
                    "sent_at": order.sent_at,
                    "last_report_received_at": order.last_report_received_at,
                    "last_trade_received_at": order.last_trade_received_at,
                    "insert_time": order.insert_time,
                    "order_sys_id": order.order_sys_id,
                }
                for order in orders
            ],
            "statuses": texts,
            "working": working,
        }
        try:
            self._timeline.record(
                "channel_result",
                trace_id=req.trace_id,
                symbol=req.symbol,
                side=req.side,
                volume=volume,
                order_id=",".join(order.order_ref for order in orders if order.order_ref),
                order_price=req.price,
                message=message or "没有收到回报",
                ok=all_filled or working or filled_volume > 0,
                filled_volume=filled_volume,
                accounted_volume=accounted_volume,
                fill_price=avg or None,
                fill_kind="broker" if filled_volume > 0 else "none",
                channel_result_at=finished_at,
                stage_ms=elapsed_ms(started_at, finished_at),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("CTP 通道结果时间线写失败: {}", exc)
        # ── 开仓成交后挂 CTP 原生条件止损平仓单 ──
        # 部分成交也挂：按已成交手数保护，避免超时撤单后仓位裸奔。
        if (
            req.side != "close"                    # 开仓（买开/卖开）
            and filled_volume > 0
            and req.stop_price is not None
            and float(req.stop_price) > 0          # 有止损价
        ):
            self._maybe_place_protective_stop(req, filled_volume, fill_price=avg)
        # ── 平仓（含全部平完）后撤掉该 symbol 挂着的条件止损单 ──
        elif (
            req.side == "close"
            and filled_volume > 0
        ):
            self._maybe_cancel_protective_stop(req, filled_volume)
        return OrderResult(
            ok=all_filled or working or filled_volume > 0,
            message=message or "没有收到回报",
            order_id=",".join(order.order_ref for order in orders if order.order_ref),
            assumed_fill=False,
            raw=raw,
        )

    def _maybe_place_protective_stop(
        self, req: OrderRequest, filled_volume: int, *, fill_price: float | None = None,
    ) -> None:
        """开仓成交后挂独立的 CTP 原生条件止损平仓单。

        失败不影响开仓结果——保护性挂单是锦上添花，不能让一次柜台拒止损
        就把已经成功的开仓变成"部分完成"。

        方向校验：如果成交价已经越过止损价（如开多但成交价 ≤ 止损价），
        条件止损挂上去会瞬间触发，这种情况跳过挂单，让 runner 的动态止损去兜。
        """
        try:
            from src.trader.protective import create_protective_adapter

            # 常驻嫌条件单和本地止损抢仓位时，可在 trade.ctp.protective_stop 关掉，
            # 只留本地守护止损；关掉后开仓不再往柜台挂条件单。
            if not bool(getattr(self.settings, "protective_stop", True)):
                logger.debug("protective_stop 已关闭，跳过挂条件止损 symbol={}", req.symbol)
                return

            if not hasattr(self, "_protective_adapter"):
                self._protective_adapter = create_protective_adapter(self)
            adapter = self._protective_adapter
            if not adapter.supported():
                logger.debug("protective adapter 未就绪（gateway 未连接或非 CTP），跳过挂条件止损")
                return
            # req.side 是 "buy_open" / "sell_open" → 映射为 protective 要的 "long" / "short"
            raw_side = str(req.side or "")
            protective_side = "long" if "buy" in raw_side.lower() else "short"
            stop_price = float(req.stop_price or 0)

            # ── 第三层：柜台条件单方向校验；冲突时按 ATR/比例重算后再挂 ──
            if fill_price is not None and fill_price > 0 and stop_price > 0:
                from src.strategy.fill_accounting import resolve_stop_after_fill

                stop_price, corrected = resolve_stop_after_fill(
                    protective_side,  # type: ignore[arg-type]
                    float(fill_price),
                    float(stop_price),
                    atr=None,
                    atr_mult=2.0,
                    pct_fallback=0.005,
                    log_ctx=f"ctp_protective symbol={req.symbol}",
                )
                if corrected:
                    logger.warning(
                        "CTP 条件止损方向冲突已重算后挂单 symbol={} side={} fill={} stop={}",
                        req.symbol, protective_side, fill_price, stop_price,
                    )
                if stop_price <= 0:
                    logger.warning(
                        "CTP 条件止损重算后仍无效，跳过挂单 symbol={}", req.symbol,
                    )
                    return

            ok = adapter.place_stop(
                symbol=str(req.symbol),
                side=protective_side,
                volume=int(filled_volume),
                stop_price=stop_price,
            )
            if ok:
                logger.info(
                    "🛡️ CTP 条件止损已挂 symbol={} side={} vol={} stop={} fill={}",
                    req.symbol, protective_side, filled_volume, stop_price, fill_price,
                )
            else:
                logger.warning("CTP 条件止损挂单失败 symbol={}（开仓已成交，建议检查柜台委托）", req.symbol)
        except Exception as exc:  # noqa: BLE001
            logger.warning("挂 CTP 条件止损异常: {}（开仓不受影响）", exc)

    def _last_price(self, symbol: str) -> float:
        """取该合约最新价；行情没订阅或还没到返回 0。"""
        md = getattr(self.gateway, "md", None)
        fn = getattr(md, "latest_for", None)
        if not callable(fn):
            return 0.0
        try:
            row = fn(symbol) or {}
            return float(row.get("last") or 0)
        except Exception:  # noqa: BLE001
            return 0.0

    def _cancel_protective_for_close(self, symbol: str, side: str = "") -> None:
        """平仓前撤掉该方向的条件止损，别让它占着可平量。"""
        adapter = getattr(self, "_protective_adapter", None)
        if adapter is None:
            return
        try:
            adapter.cancel_stop(symbol, side=(side or None))
        except Exception as exc:  # noqa: BLE001
            logger.warning("{} 平仓前撤条件止损异常: {}", symbol, exc)

    def ensure_protection(self, items: Iterable[tuple[str, str, int, float]]) -> int:
        """有仓无保护就补挂：部分平仓后的剩余仓位、挂失败的都靠它兜底。

        items 为 (symbol, side, 持仓手数, 当前止损价)。缺多少手补多少手，
        同一品种 60 秒内只重试一次，避免挂单失败时每个扫描周期都去报一次。
        """
        if not bool(getattr(self.settings, "protective_stop", True)):
            return 0
        if not getattr(getattr(self.gateway, "session", None), "ready", False):
            return 0
        try:
            from src.trader.protective import create_protective_adapter

            if not hasattr(self, "_protective_adapter"):
                self._protective_adapter = create_protective_adapter(self)
            adapter = self._protective_adapter
            if not adapter.supported():
                return 0
        except Exception as exc:  # noqa: BLE001
            logger.warning("检查条件保护异常: {}", exc)
            return 0
        retry = getattr(self, "_protect_retry_at", None)
        if retry is None:
            retry = {}
            self._protect_retry_at = retry
        now = time.monotonic()
        placed = 0
        cfg = getattr(self, "cfg", None) or {}

        def _num(key: str, default: float) -> float:
            try:
                return float(cfg.get(key, default))
            except (TypeError, ValueError):
                return default

        sync_ticks = _num("protective_stop_sync_ticks", 5.0)
        sync_sec = _num("protective_stop_sync_sec", 60.0)
        sync_cap = int(_num("protective_stop_sync_daily", 20.0))
        sync_fn = getattr(adapter, "sync_stop", None)
        for symbol, side, volume, stop in items:
            if volume <= 0 or stop <= 0:
                continue
            checker = getattr(adapter, "protected_volume", None)
            covered = int(checker(symbol, side)) if callable(checker) else 0
            need = int(volume) - covered
            if need < 0:
                # 记录比实际持仓多：多出来的那张柜台条件单已经自己触发成交、
                # 或被外部撤掉了，本地记录没清。只删记录不发撤单（撤已成交的单会被拒），
                # 否则 protected_volume 会一直虚高，补挂和跟随同步跟着失真。
                release = getattr(adapter, "release_stop", None)
                if callable(release):
                    try:
                        release(symbol, side, -need)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("清理过期条件止损记录异常 {}: {}", symbol, exc)
                covered = int(volume)
                need = 0
            if need <= 0:
                # 已经全覆盖：只检查移动止损是否已经明显好过柜台那张单。
                if callable(sync_fn):
                    try:
                        sync_fn(
                            symbol,
                            side,
                            int(volume),
                            float(stop),
                            min_ticks=sync_ticks,
                            min_interval=sync_sec,
                            daily_cap=sync_cap,
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("跟随移动止损同步条件单异常 {}: {}", symbol, exc)
                continue
            if now < float(retry.get(symbol, 0.0)):
                continue
            if self.reprotect_position(symbol, side, need, stop):
                placed += 1
            else:
                retry[symbol] = now + 60.0
        return placed

    def reprotect_position(
        self, symbol: str, side: str, volume: int, stop_price: float
    ) -> bool:
        """重启后给已有持仓补挂一张柜台条件止损，价格用当前的止损价。

        重启时遗留条件单已被撤掉，持仓在下次开仓前没有柜台侧保护。
        这里的 stop_price 取策略当前的止损（移动止损优先），不是开仓时的初始止损。
        已经挂过同方向的不重复挂；方向已经越过止损时不挂，让本地止损立刻平掉。
        """
        if not bool(getattr(self.settings, "protective_stop", True)):
            return False
        if str(side) not in {"long", "short"} or int(volume) <= 0:
            return False
        try:
            from src.trader.protective import create_protective_adapter

            if not hasattr(self, "_protective_adapter"):
                self._protective_adapter = create_protective_adapter(self)
            adapter = self._protective_adapter
            if not adapter.supported():
                return False
            stop = float(stop_price or 0)
            if stop <= 0:
                return False
            last = self._last_price(symbol)
            if last > 0:
                from src.strategy.fill_accounting import resolve_stop_after_fill

                stop, corrected = resolve_stop_after_fill(
                    str(side),  # type: ignore[arg-type]
                    float(last),
                    stop,
                    atr=None,
                    atr_mult=2.0,
                    pct_fallback=0.005,
                    log_ctx=f"restart_reprotect symbol={symbol}",
                )
                if corrected:
                    logger.warning(
                        "重启补挂止损方向冲突已重算 symbol={} side={} last={} stop={}",
                        symbol, side, last, stop,
                    )
            if stop <= 0:
                logger.warning(
                    "重启补挂止损：现价已越过止损，跳过挂单 symbol={} side={}，交给本地止损",
                    symbol, side,
                )
                return False
            ok = bool(
                adapter.place_stop(
                    symbol=str(symbol), side=side, volume=int(volume), stop_price=stop
                )
            )
            if ok:
                logger.info(
                    "🛡️ 重启补挂条件止损 symbol={} side={} vol={} stop={}",
                    symbol, side, volume, stop,
                )
            else:
                logger.warning(
                    "重启补挂条件止损失败 symbol={} side={}（持仓暂无柜台侧保护）", symbol, side,
                )
            return ok
        except Exception as exc:  # noqa: BLE001
            logger.warning("重启补挂条件止损异常 symbol={}: {}", symbol, exc)
            return False

    def _maybe_cancel_protective_stop(self, req: OrderRequest, filled_volume: int = 0) -> None:
        """平仓成交后只撤掉这部分的保护单，剩余仓位的条件单保留。"""
        try:
            adapter = getattr(self, "_protective_adapter", None)
            if adapter is None or not adapter.supported():
                return
            side = str(getattr(req, "position_side", "") or "") or None
            volume = int(filled_volume or 0) or None
            ok = adapter.cancel_stop(str(req.symbol), side=side, volume=volume)
            if ok:
                logger.info(
                    "🧹 平仓后撤掉 CTP 条件止损 symbol={} side={} vol={}",
                    req.symbol, side or "全部", volume or "全部",
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("撤 CTP 条件止损异常: {}", exc)

    def _close_plan(self, req: OrderRequest) -> tuple[list[Any], str, str]:
        """决定平仓方向，以及要不要拆成平今、平昨。返回 (拆分, 方向, 错误)。"""
        split = needs_close_split(req.symbol) or product_code(req.symbol) in set(self.settings.close_split)
        if split and not self.gateway.positions_ready:
            if not self.gateway.refresh():
                return [], "", "还没查到今仓和昨仓，先不报平仓"
        side = str(req.position_side or "").lower()
        view = self.gateway.positions.get(symbol_key(req.symbol), PositionView())
        if side not in {"long", "short"}:
            side = "short" if view.net < 0 else "long"
        if side == "short":
            today, yesterday = view.short_today, view.short_yesterday
        else:
            today, yesterday = view.long_today, view.long_yesterday
        held = int(today) + int(yesterday)
        if not self.settings.desk_session and held <= 0:
            return [], "", "没有可平仓位，未向柜台报平仓"

        # ── 冻结量：该合约已发未平的平仓单占用的今/昨仓量 ────────
        # 遍历 gateway.table.orders（TrackedOrder 列表），统计 offset=3/4 的未完成量
        frozen_td = 0
        frozen_yd = 0
        for order in self.gateway.table.orders.values():
            if not order or getattr(order, "symbol", "") != req.symbol:
                continue
            if getattr(order, "status", "") in ("cancelled", "rejected", "done"):
                continue
            if getattr(order, "offset", None) == OFFSET_CLOSE_TODAY:
                frozen_td += int(getattr(order, "volume", 0)) - int(getattr(order, "filled", 0))
            elif getattr(order, "offset", None) == OFFSET_CLOSE_YESTERDAY:
                frozen_yd += int(getattr(order, "volume", 0)) - int(getattr(order, "filled", 0))

        # 交易台空仓仍发平仓，好让华泰截到柜台「持仓不足」。
        slices = plan_close(
            req.symbol,
            int(req.volume),
            today=today,
            yesterday=yesterday,
            split_products=self.settings.close_split,
            prefer=getattr(self.settings, "close_prefer", "yd"),
            frozen_today=frozen_td,
            frozen_yesterday=frozen_yd,
        )
        return slices, close_direction(side), ""

    def cancel_latest(self, symbol: str = "") -> OrderResult:
        """撤销该合约最近一笔还没结束的报单。没有编号就先不发。"""
        chosen = None
        for order in self.gateway.table.orders.values():
            if is_terminal(order.status):
                continue
            if symbol and symbol_key(order.symbol) != symbol_key(symbol):
                continue
            chosen = order
        if chosen is None:
            return OrderResult(ok=False, message="没有可以撤销的报单", assumed_fill=False)
        ok, message = self.gateway.cancel(chosen.order_ref)
        return OrderResult(ok=ok, message=message, order_id=chosen.order_ref, assumed_fill=False)


def _direction_text(direction: str) -> str:
    return "买" if direction == "0" else "卖"


def _offset_text(offset: str) -> str:
    return {
        "0": "开仓",
        "1": "平仓",
        "3": "平今",
        "4": "平昨",
    }.get(offset, offset)


def _status_text(order: Any) -> str:
    """报单状态。撤单时如果已经成交过，要把成交手数说清楚。

    中文旁边带对照名，只给界面和日志看。order.status 仍是原来的短名。
    """
    from src.trader.ctp_display import order_status_caption

    status = str(getattr(order, "status", "") or "")
    filled = int(getattr(order, "filled", 0) or 0)
    if status == "cancelled" and filled > 0:
        return f"成交{filled}手后撤单（Cancelled）"
    return order_status_caption(status)


def _avg_price(orders: list[Any]) -> float:
    total_qty = 0
    total_money = 0.0
    for order in orders:
        qty = int(getattr(order, "filled", 0) or 0)
        if qty <= 0:
            continue
        total_qty += qty
        total_money += float(getattr(order, "avg_price", 0) or 0) * qty
    if total_qty <= 0:
        return 0.0
    return total_money / total_qty
