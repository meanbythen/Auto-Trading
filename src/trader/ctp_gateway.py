"""
CTP 交易网关。

功能：
  连接交易前置，按顺序做认证、登录、确认结算单。
  报单后等回报：已报、拒单、部分成交、全部成交、撤单。
  断线后由柜台自动重连；重连成功先查未完成报单，再允许发新单。
  定时查询真实持仓和可用资金，交给上层和程序自己的账比较。

原理：这里不判断买卖点。它只记住柜台走到哪一步，以及每一笔报单现在是什么状态。
测试时可以换一个假的客户端，不需要真的动态库和网络。
"""

from __future__ import annotations

import socket
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from loguru import logger

from src.trader.ctp_display import order_status_caption
from src.trader.order_timeline import elapsed_ms, new_trace_id, now_iso
from src.trader.ctp_logic import (
    CTP_KIND_LIVE,
    CTP_KIND_SIM,
    normalize_ctp_kind,
    OrderTable,
    PositionView,
    SessionTracker,
    TrackedOrder,
    absorb_position_row,
    OrderActivity,
    apply_order_report,
    apply_trade,
    foreign_report_notice,
    ctp_exchange_id,
    program_symbol,
    is_terminal,
    keep_order_sys_id,
    looks_protective_order,
    symbol_key,
    test_front_blocks_live_account,
)


# 五个短状态对应的中文。界面和日志展示用 order_status_caption，会在中文旁加对照名。
# 不要把对照名写进这个字典，对账和未完成单仍只认短名。
STATUS_TEXT = {
    "pending": "待报",
    "submitted": "已报",
    "rejected": "拒单",
    "partial": "部分成交",
    "filled": "全部成交",
    "cancelled": "撤单",
}


def _flag(value: Any, default: bool = True) -> bool:
    """配置里的开关可能是 true/false，也可能是字符串。认不出来就用默认值。"""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return default


def _int_or_zero(value: Any) -> int:
    """正整数上限；空值或写错的文字按 0（不设限）处理，由调用方决定默认。"""
    try:
        return max(0, int(float(str(value))))
    except (TypeError, ValueError):
        return 0


def probe_front_tcp(td_front: str, timeout_sec: float = 3.0) -> bool | None:
    """
    只测交易前置的 IP 端口能不能连上。

    返回 True/False；地址写得不像 tcp://主机:端口 时返回 None。
    端口通不等于柜台握手完成，但能区分「网络拦了」和「柜台没回应」。
    """
    text = str(td_front or "").strip()
    if not text:
        return None
    parsed = urlparse(text if "://" in text else f"tcp://{text}")
    host = parsed.hostname
    port = parsed.port
    if not host or not port:
        return None
    try:
        with socket.create_connection((host, int(port)), timeout=float(timeout_sec)):
            return True
    except OSError:
        return False


def _flow_dir_for_kind(base: str, kind: Any) -> str:
    """仿真和真实各用一个流文件目录，避免两个账号抢同一份柜台缓存。"""
    text = str(base or "data/ctp_flow").replace("\\", "/").rstrip("/")
    if text.endswith("_sim") or text.endswith("_live"):
        return str(base)
    flag = "_live" if normalize_ctp_kind(kind) == CTP_KIND_LIVE else "_sim"
    if text.endswith("ctp_flow"):
        return f"{text}{flag}"
    return str(base)


@dataclass
class CtpSettings:
    """连接柜台需要的参数。密码和认证码只留在内存里。"""

    td_front: str
    broker_id: str
    user_id: str
    password: str
    app_id: str
    auth_code: str
    flow_dir: str
    project_root: str
    order_wait_sec: float = 8.0
    query_interval_sec: float = 30.0
    login_timeout_sec: float = 20.0
    close_split: tuple[str, ...] = ("bu", "c")
    price_tick: float = 1.0
    max_order_volume: int = 20
    order_count_warn: int = 8
    cancel_count_warn: int = 8
    # 等待回报超时、单子还挂在柜台时，先撤掉再返回，避免过时委托继续成交。
    auto_cancel_on_timeout: bool = True
    cancel_wait_sec: float = 3.0
    account_user_id: str = ""
    # 行情前置只认配置（券商档案或 trade.ctp.md_front），不按交易端口推断。
    md_front: str = ""
    # 多台备用。连接时全部 RegisterFront，断线由柜台在列表里换。
    td_fronts: tuple[str, ...] = ()
    md_fronts: tuple[str, ...] = ()
    # sim=仿真账号，live=真实账号。窗口和策略共用这一项。
    account_kind: str = CTP_KIND_SIM
    # 交易台会话：报单代码与常驻相同，但不因「已有挂单」拒单，也不超时自动撤。
    desk_session: bool = False
    # 开仓成交后是否挂柜台原生条件止损单。常驻和条件单抢仓位时可关掉，只留本地止损。
    protective_stop: bool = True
    # 认证码环境变量名。为空表示该柜台不需要认证码。
    auth_code_env: str = "CTP_AUTH_CODE"
    # 当前券商档案名与显示名，日志和界面对照用。
    profile: str = ""
    profile_label: str = ""
    # 注册表物化时带上账号身份。本地柜台只接受内置账号 + 专用前置 + 仿真环境。
    account_id: str = ""

    @property
    def is_self_test(self) -> bool:
        from src.domain import trading_account as ta

        return (
            self.account_id == ta.SELF_TEST_ACCOUNT_ID
            and ta.is_self_test_front(self.td_front)
            and normalize_ctp_kind(self.account_kind) == CTP_KIND_SIM
        )

    @classmethod
    def from_cfg(cls, cfg: dict[str, Any]) -> "CtpSettings":
        from src.trader.ctp_profile import profile_validation_notes, resolve_ctp_profile

        trade = cfg.get("trade") or {}
        account = cfg.get("account") or {}
        # 保存配置会从磁盘副本拿掉密钥；连柜台前再从密钥文件补进内存。
        try:
            from src.utils.config_assemble import inject_ctp_secrets

            inject_ctp_secrets(cfg)
            trade = cfg.get("trade") or trade
            account = cfg.get("account") or account
        except Exception as exc:  # noqa: BLE001
            logger.warning("补读 CTP 密钥失败，仍按当前内存配置连接: {}", exc)
        # 公共默认 + 券商档案覆盖；没有档案或档案名写错时连接字段留空，登录会明确报错。
        raw_ctp = trade.get("ctp") or {}
        configured_max = _int_or_zero(raw_ctp.get("max_order_volume")) if isinstance(raw_ctp, dict) else 0
        ctp = resolve_ctp_profile(
            raw_ctp,
            account=account,
            kind=(raw_ctp.get("account_kind") if isinstance(raw_ctp, dict) else None),
        )
        # 配置页的「单笔最大手数」是本机硬上限：档案只能再往下压，
        # 不能让档案默认的 20 把页面上填的 2 盖回去。
        if configured_max > 0:
            from src.trader.ctp_limits import effective_max_order_volume

            ctp["max_order_volume"] = effective_max_order_volume(
                configured_max, ctp.get("max_order_volume")
            )
        for note in profile_validation_notes(trade.get("ctp") or {}, account=account):
            logger.debug("CTP 档案提示：{}", note)
        root = str(cfg.get("_project_root") or "")
        flow = _flow_dir_for_kind(
            str(ctp.get("flow_dir") or "data/ctp_flow"),
            str(ctp.get("account_kind") or CTP_KIND_SIM),
        )
        flow_path = Path(flow)
        if root and not flow_path.is_absolute():
            flow_path = Path(root) / flow_path
        products = ctp.get("close_split_products") or ["bu", "c"]
        from src.trader.ctp_fronts import collect_fronts

        td_list = collect_fronts(ctp.get("td_front"), ctp.get("td_fronts"))
        md_list = collect_fronts(ctp.get("md_front"), ctp.get("md_fronts"))
        return cls(
            td_front=td_list[0] if td_list else "",
            td_fronts=tuple(td_list),
            broker_id=str(ctp.get("broker_id") or "").strip(),
            user_id=str(ctp.get("user_id") or "").strip(),
            password=str(ctp.get("resolved_password") or ""),
            app_id=str(ctp.get("app_id") or "client_AutoTrading_1.0").strip(),
            auth_code=str(ctp.get("resolved_auth_code") or ""),
            flow_dir=str(flow_path),
            project_root=root,
            order_wait_sec=float(ctp.get("order_wait_sec") or 8),
            query_interval_sec=float(ctp.get("query_interval_sec") or 30),
            login_timeout_sec=float(ctp.get("login_timeout_sec") or 20),
            close_split=tuple(str(item).lower() for item in products),
            price_tick=float(ctp.get("price_tick") or 1),
            max_order_volume=int(ctp.get("max_order_volume") or 20),
            order_count_warn=int(ctp.get("order_count_warn") or 8),
            cancel_count_warn=int(ctp.get("cancel_count_warn") or 8),
            auto_cancel_on_timeout=_flag(ctp.get("auto_cancel_on_timeout"), True),
            cancel_wait_sec=float(ctp.get("cancel_wait_sec") or 3),
            account_user_id=str(account.get("user_id") or "").strip(),
            md_front=md_list[0] if md_list else "",
            md_fronts=tuple(md_list),
            account_kind=str(ctp.get("account_kind") or CTP_KIND_SIM),
            desk_session=_flag(ctp.get("desk_session"), False),
            protective_stop=_flag(ctp.get("protective_stop"), True),
            auth_code_env=(
                str(ctp.get("auth_code_env")).strip()
                if ctp.get("auth_code_env") is not None
                else "CTP_AUTH_CODE"
            ),
            profile=str(ctp.get("profile") or ""),
            profile_label=str(ctp.get("profile_label") or ""),
            account_id=str(ctp.get("account_id") or "").strip().lower(),
        )

    def submit_wait_sec(self) -> float:
        """常驻等到成交或超时；交易台只等回报进门，好让人接着点撤单。"""
        wait = float(self.order_wait_sec)
        if self.desk_session:
            return min(wait, 1.5)
        return wait

    def submit_auto_cancel(self) -> bool:
        """超时自动撤只给常驻。交易台挂单要留给华泰手撤和截图。"""
        if self.desk_session:
            return False
        return bool(self.auto_cancel_on_timeout)

    def missing(self) -> list[str]:
        """还没填的必填项。不把密码和认证码本身算进说明文字。"""
        names: list[str] = []
        if not self.td_front:
            names.append("交易前置")
        if not self.broker_id:
            names.append("BrokerID")
        if not self.user_id:
            names.append("资金账号")
        if not self.password and not self.is_self_test:
            names.append("交易密码")
        if not self.app_id:
            names.append("AppID")
        if self.auth_code_env and not self.auth_code:
            names.append("认证码（密钥没读到）")
        return names


class CtpGateway:
    """登录状态机 + 报单表。客户端负责真的发报文。"""

    def __init__(self, settings: CtpSettings, client: Any | None = None) -> None:
        self.settings = settings
        self.client = client
        self.session = SessionTracker()
        self.table = OrderTable()
        self.positions: dict[str, PositionView] = {}
        self.positions_ready = False
        # 重连后查到、但程序自己没有记住的未完成报单。有这种单就先不开新仓。
        self.unknown_working: list[str] = []
        self.available: float | None = None
        self.account: dict[str, Any] = {}
        self.contracts: list[dict[str, Any]] = []
        self.fill_handler: Callable[[dict[str, Any]], None] | None = None
        # 事件化（60.22.24）：优先 publish 到 EventBus，没有时 fallback 到 fill_handler。
        self.event_bus: Any | None = None
        # 只读时间线监听器，和真实成交入账 handler 分开；记录异常不能影响报单。
        self.order_event_handler: Callable[[str, dict[str, Any]], None] | None = None
        self._last_quote_book: tuple[str, ...] | None = None
        self._lock = threading.RLock()
        self._ready_event = threading.Event()
        self._pos_event = threading.Event()
        self._account_event = threading.Event()
        # 查涨跌停时等柜台把合约资料回完。和报单等待分开，避免两件事互相叫醒。
        self._instrument_event = threading.Event()
        self._order_query_event = threading.Event()
        self._trade_event = threading.Event()
        self._contract_event = threading.Event()
        self._margin_event = threading.Event()
        self._commission_event = threading.Event()
        self.trades: list[dict[str, Any]] = []
        self._pending_contracts: list[dict[str, Any]] = []
        self._margin_row: dict[str, Any] | None = None
        self._commission_row: dict[str, Any] | None = None
        self._trade_ids: set[str] = set()
        # 已经累加进 TrackedOrder.traded 的成交键。查询回放同一笔时不再 apply_trade。
        self._applied_trade_ids: set[str] = set()
        self._instrument: dict[str, Any] | None = None
        self._instrument_error = ""
        self._waiters: dict[str, threading.Event] = {}
        self._pending_positions: dict[str, PositionView] = {}
        self._position_query_error = ""
        self._account_query_error = ""
        self._order_query_error = ""
        self._started = False
        self._querying_positions = False
        # 登录超时 abandon 时加一，旧连接回调看到 epoch 对不上就丢弃，避免和自动重连抢同一条死连接。
        self._connect_epoch = 0
        # 最近一次持仓查询成功时刻；对账复用快照时若过期则强制重查或拒绝对账修复。
        self._positions_refreshed_at = 0.0
        self.activity = OrderActivity(
            order_warn=self.settings.order_count_warn,
            cancel_warn=self.settings.cancel_count_warn,
        )
        # 测试时可以手动暂停。暂停后新报单留在本机，不发到柜台。
        self.trading_paused = False
        # 本程序没发过的回报（实盘：其他终端/手机；仿真：公用账号别人的单）。只记次数，不逐条当错误。
        self.foreign_reports = 0

    def connect(self) -> tuple[bool, str]:
        """
        连上并完成认证、登录、结算单确认，然后先查一遍报单。

        已经就绪就直接返回。缺参数或动态库时返回失败原因，不抛给界面。
        """
        from src.domain import trading_account as ta

        local_front = ta.is_self_test_front(self.settings.td_front)
        if local_front and not self.settings.is_self_test:
            text = "本地自测前置只能用于内置程序自测账号，真实及普通账号禁止使用"
            self.session.last_error = text
            return False, text
        blocked = test_front_blocks_live_account(
            self.settings.account_kind,
            self.settings.user_id,
            self.settings.account_user_id,
        )
        if blocked:
            self.session.last_error = blocked
            logger.error(blocked)
            return False, blocked
        missing = self.settings.missing()
        if missing:
            text = "还不能连接柜台，缺少：" + "、".join(missing)
            self.session.last_error = text
            return False, text
        if self.session.ready and not self.session.need_order_check:
            return True, "交易前置已登录，结算单已确认"
        if self.client is None:
            try:
                if self.settings.is_self_test:
                    from src.trader.sim_counter_client import SimCounterClient

                    self.client = SimCounterClient()
                else:
                    from src.trader.ctp_td import OpenctpClient

                    self.client = OpenctpClient()
            except Exception as exc:  # noqa: BLE001
                text = f"CTP 动态库没有加载成功：{exc}"
                self.session.last_error = text
                logger.error(text)
                return False, text
        # 本轮 connect 的世代号：超时 abandon 后旧回调全部作废。
        epoch = int(self._connect_epoch)
        self._ready_event.clear()
        if not self._started:
            try:
                self.client.start(self.settings, self)
                self._started = True
            except Exception as exc:  # noqa: BLE001
                text = f"连接交易前置失败：{exc}"
                self.session.last_error = text
                logger.exception(text)
                self._abandon_connect()
                return False, text
        if not self._ready_event.wait(self.settings.login_timeout_sec):
            text = self.session.last_error or self._timeout_hint()
            self.session.last_error = text
            # 超时后丢掉旧连接，否则再点「连接登录」只会干等同一条死连接。
            self._abandon_connect()
            return False, text
        if epoch != int(self._connect_epoch):
            # 等待期间已被 abandon（或别处释放），不要把半截会话当成登录成功。
            text = self.session.last_error or "登录过程中连接已放弃，请再连一次"
            return False, text
        if not self.session.ready or self.session.need_order_check:
            text = self.session.last_error or "认证、登录或结算单确认没有完成"
            self._abandon_connect()
            return False, text
        return True, "认证、登录、结算单确认完成，并已查询未完成报单"

    def _abandon_connect(self) -> None:
        """连接、认证或登录没走完时释放接口，下次可以重新 RegisterFront。"""
        self._connect_epoch = int(self._connect_epoch) + 1
        client = self.client
        self._started = False
        self.client = None
        self.positions_ready = False
        self._positions_refreshed_at = 0.0
        if self.session.phase != "ready":
            self.session.phase = "idle"
        if client is not None and hasattr(client, "release"):
            try:
                client.release()
            except Exception as exc:  # noqa: BLE001
                logger.warning("放弃连接时释放 CTP 接口出错: {}", exc)

    def _timeout_hint(self) -> str:
        """根据端口能不能通，写出用户能看懂的超时原因。"""
        from src.trader.ctp_fronts import collect_fronts, probe_front_list

        fronts = collect_fronts(
            self.settings.td_front,
            getattr(self.settings, "td_fronts", ()),
        )
        wait = int(self.settings.login_timeout_sec)
        rows = probe_front_list(fronts)
        ok_count = sum(1 for _front, ok in rows if ok is True)
        front = fronts[0] if fronts else self.settings.td_front
        provider = self._provider_label()
        if rows and ok_count == 0 and all(ok is False for _front, ok in rows):
            return (
                f"连不上交易前置（已试 {len(rows)} 台，网络或防火墙拦截）。"
                f"第一台 {front}。请检查网络，或向 {provider} 确认最新前置地址。"
            )
        if ok_count:
            return (
                f"交易前置有 {ok_count}/{len(rows)} 台端口能通，但 {wait} 秒内柜台没有完成握手。"
                "这通常是前置暂时无响应，不是账号或密码错误。"
                f"请过几分钟再点「连接登录」，或联系 {provider} 确认环境是否可用。"
            )
        return f"连接交易前置超时（已等 {wait} 秒）"

    def _provider_label(self) -> str:
        """柜台名字，用于超时提示文案。先看 account_kind，再看前置地址辅助判断。"""
        import re

        front = str(self.settings.td_front or "").lower()
        fronts = [str(f).lower() for f in getattr(self.settings, "td_fronts", ())]
        joined = (front + " ".join(fronts)).lower()
        kind = str(getattr(self.settings, "account_kind", "sim") or "sim").lower()

        # 1. 前置 URL 显式带 simnow
        if "simnow" in joined or "simnow.com" in joined:
            return "SimNow"

        # 2. 明确是 live，没命中 simnow → 当前期货公司
        if kind == "live":
            if re.search(r"182\.254\.243\.\d+", joined):
                return "华泰期货"
            return "当前期货公司"

        # 3. kind=sim 且前置里有华泰 IP（SimNow 仿真档案常同时挂 SimNow + 华泰仿真的 IP）
        #    但用户选的是 sim 档案，就按 SimNow 说，别说是华泰
        if kind == "sim":
            return "SimNow 仿真"

        # 4. 兜底
        return "当前柜台"

    def submit(
        self,
        *,
        symbol: str,
        direction: str,
        offset: str,
        volume: int,
        price: float,
        stop_price: float | None = None,
        bar_id: str = "",
        trace_id: str = "",
        meta: dict[str, Any] | None = None,
    ) -> TrackedOrder:
        """发一笔限价单，等到全部成交、拒单、撤单，或等待超时。"""
        local_trace = str(trace_id or "") or new_trace_id()
        context = dict(meta or {})
        context.setdefault("trace_id", local_trace)
        with self._lock:
            if not self.session.ready or self.session.need_order_check:
                order = TrackedOrder(
                    order_ref="",
                    symbol=symbol,
                    direction=direction,
                    offset=offset,
                    volume=volume,
                    price=price,
                    status="rejected",
                    message=self.session.last_error or "还没完成登录和报单核对",
                    trace_id=local_trace,
                    meta=context,
                )
                return order
            ref = self.table.new_ref()
            order = TrackedOrder(
                order_ref=ref,
                symbol=symbol,
                direction=direction,
                offset=offset,
                volume=int(volume),
                price=float(price),
                stop_price=stop_price,
                bar_id=bar_id,
                trace_id=local_trace,
                meta=context,
            )
            self.table.add(order)
            waiter = threading.Event()
            self._waiters[ref] = waiter
        # 本地发送时刻紧挨 insert；柜台自己的 InsertTime 另行保存，绝不混用。
        order.sent_at = now_iso()
        self._emit_order_event(
            "order_sent",
            self._order_event_payload(
                order,
                sent_at=order.sent_at,
                stage_ms=elapsed_ms(context.get("decided_at"), order.sent_at),
                decision_to_send_ms=elapsed_ms(context.get("decided_at"), order.sent_at),
                risk_to_send_ms=elapsed_ms(context.get("risk_at"), order.sent_at),
            ),
        )
        try:
            insert_payload: dict[str, Any] = {
                "symbol": symbol,
                "order_ref": ref,
                "direction": direction,
                "offset": offset,
                "volume": int(volume),
                "price": float(price),
            }
            if stop_price is not None and float(stop_price) > 0:
                insert_payload["stop_price"] = float(stop_price)
            self.client.insert(
                self.settings,
                insert_payload,
            )
        except Exception as exc:  # noqa: BLE001
            order.status = "rejected"
            order.message = f"报单发送失败：{exc}"
            logger.exception(order.message)
            return order
        note = self.activity.note_order()
        if "阈值" in note:
            logger.warning(note)
        else:
            logger.info(note)
        waiter.wait(self.settings.submit_wait_sec())
        # 等完了就把 Event 清掉：后面的回报还会进 _finish_locked，不该再引用这个等待器。
        with self._lock:
            self._waiters.pop(ref, None)
        # 条件止损单（平仓方向 + stop_price > 0）是柜台挂着等触发的，
        # 永远不会在 submit_wait_sec 内变成 terminal，所以不能 auto_cancel。
        # 开仓单即使请求里带着计划止损价，发到柜台仍是立即限价，超时必须撤，
        # 否则挂着会挡住同合约新开仓。条件单生命周期由 protective 管。
        offset_text = str(offset or "").strip()
        is_open_offset = offset_text in {"", "0", "open", "Open"}
        is_protective = (
            (not is_open_offset)
            and stop_price is not None
            and float(stop_price) > 0
        )
        if is_protective:
            # pending 是本地刚插入、柜台回报还没到的中间态；条件单等回报期间很常见，
            # 不算异常，只有真的 rejected/cancelled/filled 才值得告警。
            if order.status not in {"pending", "submitted", "partial", "b", "c"}:
                # 条件单非预期终态（rejected/cancelled/filled），记一条
                logger.warning(
                    "CTP 条件止损单 {} 非预期终态 {}：{}",
                    order.order_ref, order.status, order.message,
                )
            else:
                logger.info(
                    "CTP 条件止损单已挂入柜台 symbol={} ref={} stop={}（跳过自动撤单）",
                    symbol, order.order_ref, stop_price,
                )
        elif not is_terminal(order.status) and self.settings.submit_auto_cancel():
            # 普通限价单：等不到终态就撤，避免过时委托继续成交。
            self._cancel_stale(order)
        return order

    def _order_event_payload(self, order: TrackedOrder, **fields: Any) -> dict[str, Any]:
        """快照报单字段，避免回调锁外写日志时又被下一条回报改掉。"""
        payload = order.to_dict()
        meta = dict(order.meta or {})
        payload.update(
            {
                "order_price": float(order.price or 0),
                "theory_price": meta.get("theory_price"),
                "latest_price": meta.get("latest_price"),
                "latest_price_at": meta.get("latest_price_at") or "",
            }
        )
        payload.update(fields)
        return payload

    def _emit_order_event(self, stage: str, payload: dict[str, Any]) -> None:
        """时间线只旁路观测；监听器坏了也不能拖死报单或真实成交入账。"""
        handler = self.order_event_handler
        if handler is None:
            return
        try:
            handler(stage, payload)
        except Exception as exc:  # noqa: BLE001
            logger.warning("订单时间线事件记录失败 {}: {}", stage, exc)

    def _cancel_stale(self, order: TrackedOrder) -> None:
        """撤掉等待超时还没结束的报单，并等柜台把终态回报送回来。"""
        ok, message = self.cancel(order.order_ref)
        if not ok:
            # 撤单前刚巧成交或撤掉时，这里会报「已经结束」，不用当成故障。
            if not is_terminal(order.status):
                logger.warning("超时没有撤掉报单 {}：{}", order.order_ref, message)
            return
        deadline = time.time() + max(0.0, float(self.settings.cancel_wait_sec))
        while not is_terminal(order.status) and time.time() < deadline:
            time.sleep(0.05)
        if is_terminal(order.status):
            logger.warning(
                "报单 {} 超时撤单后结束：{}，成交 {} 手",
                order.order_ref,
                order_status_caption(order.status),
                order.filled,
            )
        else:
            logger.warning(
                "报单 {} 已发撤单，但 {:.1f} 秒内没有等到撤单回报",
                order.order_ref,
                self.settings.cancel_wait_sec,
            )

    def cancel(self, order_ref: str) -> tuple[bool, str]:
        """撤销还没完结的一笔。没有柜台编号时不发送。"""
        with self._lock:
            order = self.table.get(order_ref)
            if order is None:
                return False, "没有这一笔报单"
            if is_terminal(order.status):
                return False, f"报单 {order_ref} 已经结束，不用撤"
            payload = {
                "symbol": order.symbol,
                "order_ref": order.order_ref,
                "front_id": order.front_id or self.session.front_id,
                "session_id": order.session_id or self.session.session_id,
                "exchange_id": order.exchange_id or ctp_exchange_id(order.symbol),
                "order_sys_id": keep_order_sys_id(order.order_sys_id),
            }
        try:
            self.client.cancel(self.settings, payload)
        except Exception as exc:  # noqa: BLE001
            text = f"撤单发送失败：{exc}"
            logger.exception(text)
            return False, text
        note = self.activity.note_cancel()
        if "阈值" in note:
            logger.warning("已发送撤单 {}。{}", order_ref, note)
        else:
            logger.info("已发送撤单 {}。{}", order_ref, note)
        return True, f"已发送撤单 {order_ref}"

    def query_working_orders(self) -> tuple[bool, list[TrackedOrder]]:
        """向柜台查今天的报单，返回还没完结的那些。"""
        if not self.session.ready or self.client is None:
            return False, []
        if not hasattr(self.client, "query_orders"):
            return False, []
        self._order_query_event.clear()
        try:
            self.client.query_orders(self.settings)
        except Exception as exc:  # noqa: BLE001
            logger.warning("查询委托失败: {}", exc)
            return False, []
        if not self._order_query_event.wait(self.settings.login_timeout_sec):
            return False, []
        with self._lock:
            live = [row for row in self.table.orders.values() if not is_terminal(row.status)]
        return True, live

    def refresh(self, *, timeout: float | None = None) -> bool:
        """向柜台查一次持仓和可用资金。查持仓完成后再查资金，避免两次查询挤在一起被拒绝。

        timeout 可单独覆盖本次查询的等待上限（秒）。默认用 settings.login_timeout_sec（登录/恢复场景 20 秒够）；
        常驻 scan 上下文传更短的（5 秒），避免柜台慢时卡主循环 41 秒。
        """
        if not self.session.ready or self.client is None:
            return False
        wait_sec = float(timeout or self.settings.login_timeout_sec)
        self._pos_event.clear()
        self._begin_position_query()
        try:
            self.client.query_positions(self.settings)
        except Exception as exc:  # noqa: BLE001
            logger.warning("查询持仓失败: {}", exc)
            return False
        if not self._pos_event.wait(wait_sec):
            return False
        if self._position_query_error:
            return False
        # 柜台要求两次查询隔开一点，否则会把查资金挡掉。
        time.sleep(1.05)
        self._account_event.clear()
        self._account_query_error = ""
        try:
            self.client.query_account(self.settings)
        except Exception as exc:  # noqa: BLE001
            logger.warning("查询资金失败: {}", exc)
            return False
        if not self._account_event.wait(wait_sec):
            return False
        if not self._account_query_error and self.positions_ready:
            self._positions_refreshed_at = time.time()
        return not self._account_query_error

    def positions_age_sec(self) -> float | None:
        """持仓快照年龄（秒）。从未成功查过或已标记不可用时返回 None。"""
        if not self.positions_ready or float(self._positions_refreshed_at or 0) <= 0:
            return None
        return max(0.0, time.time() - float(self._positions_refreshed_at))

    def close(self) -> None:
        """程序退出时释放接口。"""
        client = self.client
        if client is not None and hasattr(client, "release"):
            logger.info(
                "CTP 登出。账号 {} AppID {}",
                self.settings.user_id,
                self.settings.app_id,
            )
            client.release()

    def on_connected(self) -> None:
        """前置连上了。无论是第一次还是断线重连，都重新认证。"""
        if self.client is None:
            # 登录超时已经 abandon：旧连接的迟到回调直接丢掉，别和下一轮 connect 掐架。
            logger.warning("收到交易前置连上回调，但本机已放弃连接，忽略（避免与自动重连抢死连接）")
            return
        again = self.session.disconnects > 0
        action = self.session.on_connected()
        who = f"账号 {self.settings.user_id} AppID {self.settings.app_id}"
        if again:
            logger.warning("交易前置重连成功。{}。下一步：{}", who, action)
        else:
            logger.info("交易前置连接成功。{}。下一步：{}", who, action)
        self._ready_event.clear()
        try:
            self.client.authenticate(self.settings)
        except Exception as exc:  # noqa: BLE001
            self.session.last_error = f"认证请求失败：{exc}"
            logger.exception(self.session.last_error)
            self._ready_event.set()

    def on_disconnected(self, reason: str) -> None:
        """断线。接口会自己再连，连上后 on_connected 会重新登录并先查报单。"""
        if self.client is None and not self._started:
            # 本机已经 abandon：不要把迟到的断线回调当成「还要自动重连」。
            logger.info("连接已放弃，忽略迟到的断线回调：{}", reason)
            return
        action = self.session.on_disconnected(reason)
        self.positions_ready = False
        self._positions_refreshed_at = 0.0
        logger.warning("交易前置连接断开：{}。下一步：{}", reason, action)
        self._ready_event.clear()

    def on_auth(self, ok: bool, message: str) -> None:
        step = self.session.on_authenticated(ok, message)
        if step != "login":
            logger.error("CTP 认证失败: {}", message)
            self._ready_event.set()
            return
        logger.info(
            "CTP 认证成功。账号 {} AppID {}",
            self.settings.user_id,
            self.settings.app_id,
        )
        try:
            self.client.login(self.settings)
        except Exception as exc:  # noqa: BLE001
            self.session.last_error = f"登录请求失败：{exc}"
            logger.exception(self.session.last_error)
            self._ready_event.set()

    def on_login(
        self,
        ok: bool,
        front_id: int,
        session_id: int,
        trading_day: str,
        message: str,
        max_order_ref: str = "",
    ) -> None:
        step = self.session.on_logged_in(ok, front_id, session_id, trading_day, message)
        if step != "confirm":
            logger.error("CTP 登录失败: {}", message)
            self._ready_event.set()
            return
        if max_order_ref:
            self._note_ref(max_order_ref)
        logger.info(
            "CTP 登录成功。账号 {} AppID {} 交易日 {}",
            self.settings.user_id,
            self.settings.app_id,
            trading_day,
        )
        try:
            self.client.confirm(self.settings)
        except Exception as exc:  # noqa: BLE001
            self.session.last_error = f"结算单确认请求失败：{exc}"
            logger.exception(self.session.last_error)
            self._ready_event.set()

    def on_confirm(self, ok: bool, message: str) -> None:
        step = self.session.on_settlement_confirmed(ok, message)
        if step != "query_orders":
            logger.error("结算单确认失败: {}", message)
            self._ready_event.set()
            return
        logger.info("结算单已确认，先查询今日委托")
        self.unknown_working = []
        self._order_query_error = ""
        self.session.last_error = ""
        try:
            self.client.query_orders(self.settings)
        except Exception as exc:  # noqa: BLE001
            self.session.last_error = f"查询报单失败：{exc}"
            logger.exception(self.session.last_error)
            self._ready_event.set()

    def on_reject(self, order_ref: str, message: str) -> None:
        received_at = now_iso()
        report = None
        waiter = None
        event = None
        with self._lock:
            order = self.table.get(order_ref)
            if order is None:
                self._note_foreign_report()
                # 障碍 1 修复：foreign order 的拒单也要记错误。
                # 常见场景：CTP 条件止损单触发后，柜台自动发的限价单被交易所拒，
                # OrderRef 是柜台编号，本地 table 里查不到。
                # 之前直接 return，用户在日志里看不到任何错误提示，以为止损已执行。
                logger.error(
                    "柜台拒单（非本程序编号，可能是条件止损触发后的限价单）ref={}：{}",
                    order_ref,
                    message,
                )
                return
            order.last_report_received_at = received_at
            from src.trader.ctp_logic import explain_ctp_reject

            hinted = explain_ctp_reject(
                message or "拒单",
                account_kind=str(self.settings.account_kind or ""),
                user_id=str(self.settings.user_id or ""),
            )
            apply_order_report(order, status_code="rejected", message=hinted)
            logger.error("柜台返回错误，报单 {}：{}", order_ref, order.message)
            report, waiter = self._finish_locked(order)
            event = self._order_event_payload(
                order,
                received_at=received_at,
                stage_ms=elapsed_ms(order.sent_at, received_at),
                send_to_report_ms=elapsed_ms(order.sent_at, received_at),
                broker_time=order.insert_time,
            )
        # 先唤醒等报单结果的线程，再去记账：记账要抢交易锁，主线程可能正持锁等这里。
        if waiter is not None:
            waiter.set()
        if event is not None:
            self._emit_order_event("broker_report", event)
        self._account_fill(report)

    def on_order_status(
        self,
        order_ref: str,
        status_code: str,
        filled: int,
        message: str,
        exchange_id: str = "",
        order_sys_id: str = "",
        front_id: int = 0,
        session_id: int = 0,
        detail: dict[str, Any] | None = None,
    ) -> None:
        received_at = now_iso()
        report = None
        waiter = None
        event = None
        with self._lock:
            order = self.table.get(order_ref)
            extra = detail or {}
            if order is None:
                # 不是这次登录由本程序发出的报单（手机同花顺、其他终端）。
                # 但同一个柜台账号的成交是真实持仓变化，必须入账才能保持账本与柜台一致。
                self._note_foreign_report()
                try:
                    from src.trader.ctp_logic import TrackedOrder

                    order = TrackedOrder(
                        order_ref=str(order_ref or ""),
                        symbol=str(extra.get("symbol") or ""),
                        direction=str(extra.get("direction") or ""),
                        offset=str(extra.get("offset") or ""),
                        volume=max(int(extra.get("volume") or filled or 0), 1),
                        price=float(extra.get("price") or 0),
                        foreign=True,
                    )
                    self.table.add(order)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("创建外部终端报单记录失败：{}", exc)
                    return
            # 用 CTP detail 覆盖已有字段（CTP 是权威来源）。
            # 61.5.6 修复：之前只在 order.symbol 为空时才更新，
            # 但 OnRtnOrder 先到创建 foreign order 时 symbol 可能是空/错的，
            # OnRtnTrade/query_trade_history 后到不会再覆盖 → 锁死错误 symbol。
            # 现在：只要 CTP detail 给了值，就无条件覆盖（CTP 是权威来源）。
            ctp_sym = str(extra.get("symbol") or "")
            ctp_dir = str(extra.get("direction") or "")
            ctp_off = str(extra.get("offset") or "")
            ctp_price = float(extra.get("price") or 0)
            if ctp_sym and (not order.symbol or order.symbol != ctp_sym):
                if order.symbol and order.symbol != ctp_sym:
                    logger.warning(
                        "CTP OnRtnOrder symbol 覆盖 | ref={} old={} new={}",
                        order_ref, order.symbol, ctp_sym,
                    )
                order.symbol = ctp_sym
            if ctp_dir and (not order.direction or order.direction != ctp_dir):
                order.direction = ctp_dir
            if ctp_off and (not order.offset or order.offset != ctp_off):
                order.offset = ctp_off
            if ctp_price and (not order.price or abs(order.price - ctp_price) > 0.001):
                order.price = ctp_price
            if exchange_id:
                order.exchange_id = exchange_id
            if order_sys_id and str(order_sys_id).strip():
                order.order_sys_id = keep_order_sys_id(order_sys_id)
            if front_id:
                order.front_id = int(front_id)
            if session_id:
                order.session_id = int(session_id)
            order.last_report_received_at = received_at
            self._stamp_order_meta(order, extra)
            apply_order_report(order, status_code=status_code, filled=filled, message=message)
            mapped = order_status_caption(order.status)
            raw = str(message or "").strip()
            # 障碍 1 修复：foreign order（常见于条件止损触发后柜台自动发的限价单）
            # 被拒时用 error 级别，避免用户以为止损已执行。
            if getattr(order, "foreign", False) and order.status == "rejected":
                logger.error(
                    "柜台拒绝非本程序编号的报单（可能是条件止损触发后的限价单）"
                    "ref={} symbol={}：{}",
                    order_ref,
                    order.symbol,
                    raw or mapped,
                )
            # 本机状态已经是「全部成交」时，柜台仍可能再推「已提交/未成交」。
            # 不要把两句并成「全部成交 未成交」，以免看起来像判断错了。
            elif raw and raw != mapped:
                logger.info("报单 {} {}（柜台原文：{}）", order_ref, mapped, raw)
            else:
                logger.info("报单 {} {}", order_ref, mapped)
            report, waiter = self._finish_locked(order)
            event = self._order_event_payload(
                order,
                received_at=received_at,
                stage_ms=elapsed_ms(order.sent_at, received_at),
                send_to_report_ms=elapsed_ms(order.sent_at, received_at),
                broker_time=order.insert_time,
            )
        # 先唤醒等报单结果的线程，再去记账：记账要抢交易锁，主线程可能正持锁等这里。
        if waiter is not None:
            waiter.set()
        if event is not None:
            self._emit_order_event("broker_report", event)
        self._account_fill(report)
        # 柜台主动推送委托状态变化 → UI 刷新
        self._publish_counter_update("order_status")

    # 撤单被柜台拒绝但实际上该单已结束的关键词。
    # CTP 柜台对已成交/已撤销/不存在的报单发撤单时返回这些错误。
    _CANCEL_ALREADY_DONE_HINTS: tuple[str, ...] = (
        "已全成交",
        "已撤销",
        "已经撤",
        "已撤单",
        "不存在",
        "非法",
        "不在此会话",
        "not found",
        "already",
        "no such",
    )

    def on_cancel_error(self, order_ref: str, message: str) -> None:
        """撤单被柜台拒绝。若柜台说"已撤/已成交/不存在"，主动把本地标记为 terminal。"""
        with self._lock:
            order = self.table.get(str(order_ref or ""))
            if order is None:
                self._note_foreign_report()
                return
            msg = str(message or "")
            already_done = any(hint in msg.lower() for hint in self._CANCEL_ALREADY_DONE_HINTS)
            if already_done:
                # 柜台侧这张单已经结束了（已撤/已成交/不存在），
                # 之前可能因为 query_orders 没返回它（条件止损单常见），
                # 导致本地 status 一直停在 submitted。这里承认柜台权威，
                # 直接标记 terminal，避免后续 cancel_all_working 反复找着它发撤单。
                if not is_terminal(order.status):
                    order.status = "cancelled"
                    order.message = msg or "柜台侧已结束"
                    logger.info(
                        "撤单被柜台拒绝但报单已完结，本地标记 terminal：ref={} msg={}",
                        order_ref, msg,
                    )
                    report, _waiter = self._finish_locked(order)
                    self._account_fill(report)
                else:
                    logger.info(
                        "撤单被柜台拒绝但本地已是 terminal：ref={} status={} msg={}",
                        order_ref, order.status, msg,
                    )
                return
            logger.error("柜台返回撤单错误，报单 {}：{}", order_ref, message)

    def _note_foreign_report(self) -> None:
        """
        本程序这次登录没发过的回报。

        登录后柜台会把今天这个账号上的委托、成交一起推过来。
        实盘多半是手机同花顺或其他终端下的；仿真才可能是公用账号上别人的。
        第一笔说明一次，后面不再逐条写成错误。
        """
        self.foreign_reports += 1
        if self.foreign_reports == 1:
            logger.info(foreign_report_notice(self.settings.account_kind))

    def on_trade(self, order_ref: str, price: float, volume: int, detail: dict[str, Any] | None = None) -> None:
        received_at = now_iso()
        extra = detail or {}
        report = None
        waiter = None
        event = None
        with self._lock:
            self._remember_fill(order_ref, price, volume, extra)
            # 委托表里这一笔的键。多数时候就是柜台报单号；撞号时才加后缀（见下方）。
            table_key = str(order_ref or "")
            order = self.table.get(order_ref)
            # 同一个 OrderRef 只在一次登录里唯一：昨晚开仓单和今早平仓单都可能叫 ref 2，
            # 柜台按交易日把两笔成交一起推回来时，后到的会把前一张单的方向/开平来回覆盖。
            # 柜台单号（OrderSysID）在全场唯一，撞上不同单号就按它另起一张，各记各的。
            ctp_sys = keep_order_sys_id(str(extra.get("order_sys_id") or ""))
            sys_key = ctp_sys.strip()
            if order is not None and sys_key:
                own_sys = keep_order_sys_id(str(getattr(order, "order_sys_id", "") or "")).strip()
                if own_sys and own_sys != sys_key:
                    table_key = f"{table_key}@{sys_key}"
                    order = self.table.get(table_key)
            if order is None:
                # 不是这次登录由本程序发出的成交（手机同花顺、其他终端）。
                # 但同一个柜台账号的成交是真实持仓变化，必须入账才能保持账本与柜台一致。
                self._note_foreign_report()
                # 🔍 诊断：打印 CTP 原始字段，确认 symbol/direction/offset/price 全对
                logger.info(
                    "🔍 CTP foreign 成交 raw | ref={} symbol={} direction={} offset={} "
                    "price={} vol={} trade_id={} time={}",
                    order_ref,
                    extra.get("symbol"),
                    extra.get("direction"),
                    extra.get("offset"),
                    price,
                    volume,
                    extra.get("trade_id"),
                    extra.get("time"),
                )
                try:
                    from src.trader.ctp_logic import TrackedOrder

                    order = TrackedOrder(
                        order_ref=str(order_ref or ""),
                        symbol=str(extra.get("symbol") or ""),
                        direction=str(extra.get("direction") or ""),
                        offset=str(extra.get("offset") or ""),
                        volume=max(int(volume or 0), 1),
                        price=float(price or 0),
                        foreign=True,
                    )
                    # 61.5.7：把 CTP 原始 trade_date/time/commission 塞进 meta，
                    # 下游 fill_reconcile._record_signal_account 要用来写账本真实成交时间。
                    order.meta = dict(order.meta or {})
                    order.meta["_ctp_trade_date"] = str(extra.get("trade_date") or "")
                    order.meta["_ctp_time"] = str(extra.get("time") or "")
                    order.meta["_ctp_commission"] = float(extra.get("commission") or 0)
                    if extra.get("trade_id"):
                        order.meta["trade_id"] = str(extra.get("trade_id"))
                        order.meta["_ctp_trade_id"] = str(extra.get("trade_id"))
                    if ctp_sys:
                        order.order_sys_id = ctp_sys
                    # 撞号另起的那张存到「报单号@柜台单号」这个键下，
                    # order.order_ref 仍留柜台原报单号：撤单报文只认原值。
                    self.table.add(order, key=table_key)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("创建外部终端成交记录失败：{}", exc)
                    return
            else:
                # 已有 order —— 验证 symbol 是否跟 CTP 一致，不一致就用 CTP 的（权威来源）
                ctp_symbol = str(extra.get("symbol") or "")
                if ctp_symbol and order.symbol and ctp_symbol != symbol_key(order.symbol):
                    logger.warning(
                        "CTP 成交 symbol 与 table 不一致 → 用 CTP 覆盖 | ref={} "
                        "old_symbol={} new_symbol={} price={} vol={}",
                        order_ref, order.symbol, ctp_symbol, price, volume,
                    )
                    order.symbol = ctp_symbol
                elif ctp_symbol and not order.symbol:
                    order.symbol = ctp_symbol
                # 61.5.11：重启后 query_order_history 创建的 TrackedOrder 全设了 foreign=True，
                # 即使其中一部分是程序自己之前发的单。CTP 回调进来说明这笔单已经是真实成交了，
                # 把 foreign 改成 False，让 fill_reconcile 当成程序管理的持仓处理。
                # 真正的外部终端单也一样——我们也要管理止损，foreign=False 是正确的默认。
                if order.foreign:
                    logger.info(
                        "foreign 成交修正为非 foreign | ref={} symbol={} price={}",
                        order_ref, order.symbol, price,
                    )
                    order.foreign = False
                # 记下柜台单号，下一笔成交来的时候靠它区分是不是同一张单。
                if ctp_sys and not str(getattr(order, "order_sys_id", "") or "").strip():
                    order.order_sys_id = ctp_sys
                # 61.5.7：也把 CTP 原始时间/手续费塞进已有 order 的 meta（后到的 OnRtnTrade 可能带完整信息）
                order.meta = dict(order.meta or {})
                if extra.get("trade_date"):
                    order.meta["_ctp_trade_date"] = str(extra.get("trade_date"))
                if extra.get("time"):
                    order.meta["_ctp_time"] = str(extra.get("time"))
                if extra.get("commission"):
                    order.meta["_ctp_commission"] = float(extra.get("commission") or 0)
                if extra.get("trade_id"):
                    order.meta["trade_id"] = str(extra.get("trade_id"))
                    order.meta["_ctp_trade_id"] = str(extra.get("trade_id"))
            # 61.6.2：成交回报的买卖/开平是唯一权威。
            # OrderRef 只在同一会话内唯一，查询/止损触发单常撞到旧 TrackedOrder（例如都是 "1"），
            # 若沿用旧单的 offset=开仓，会把买平错记成买开。成交页用 trades 列表是对的，账本却错。
            ctp_dir = str(extra.get("direction") or "").strip()
            ctp_off = str(extra.get("offset") or "").strip()
            if ctp_dir and order.direction != ctp_dir:
                if order.direction:
                    logger.warning(
                        "CTP 成交 direction 覆盖 | ref={} old={} new={} symbol={}",
                        order_ref, order.direction, ctp_dir, order.symbol,
                    )
                order.direction = ctp_dir
            if ctp_off and order.offset != ctp_off:
                if order.offset:
                    logger.warning(
                        "CTP 成交 offset 覆盖 | ref={} old={} new={} symbol={}",
                        order_ref, order.offset, ctp_off, order.symbol,
                    )
                order.offset = ctp_off
            order.last_trade_received_at = received_at
            # 61.6.5：同一笔成交（TradeID 或 报单号+价+量+时间）只累加一次手数。
            # query_trade_history 会对 trades 里已有行再调 on_trade；若不挡，部分成交会被加两次。
            apply_key = str(extra.get("trade_id") or "").strip() or (
                f"{order_ref}|{float(price or 0)}|{int(volume or 0)}|{extra.get('time') or ''}"
            )
            # 既用于挡重复累加手数，也用于挡重复写时间线：
            # query_trade_history 每轮都会把当日成交再推一次，若不管，
            # 同一笔成交会在 order_timeline/orders 里反复出现（账本本身有唯一键，不受影响）。
            is_first_apply = apply_key not in self._applied_trade_ids
            if is_first_apply:
                apply_trade(order, price, volume)
                self._applied_trade_ids.add(apply_key)
                if len(self._applied_trade_ids) > 5000:
                    # 简单裁剪：丢掉任意一半，极端长跑才碰到。
                    self._applied_trade_ids = set(list(self._applied_trade_ids)[2500:])
            logger.info(
                "报单 {} {} 价 {} 手数 {}",
                order_ref,
                order_status_caption(order.status),
                price,
                volume,
            )
            report, waiter = self._finish_locked(order)
            if report is not None:
                # 记账报告也强制带上本笔成交的买卖/开平，避免 to_dict 仍残留旧值。
                report.update(
                    {
                        "trade_id": str(extra.get("trade_id") or ""),
                        "trade_time": str(extra.get("time") or ""),
                        "trade_date": str(extra.get("trade_date") or ""),
                        "trade_received_at": received_at,
                        "direction": ctp_dir or str(order.direction or ""),
                        "offset": ctp_off or str(order.offset or ""),
                    }
                )
            event = self._order_event_payload(
                order,
                received_at=received_at,
                trade_received_at=received_at,
                stage_ms=elapsed_ms(order.sent_at, received_at),
                send_to_trade_ms=elapsed_ms(order.sent_at, received_at),
                trade_id=str(extra.get("trade_id") or ""),
                trade_time=str(extra.get("time") or ""),
                broker_time=str(extra.get("time") or ""),
                order_sys_id=str(extra.get("order_sys_id") or order.order_sys_id or ""),
                fill_price=float(price or 0),
                fill_volume=int(volume or 0),
                broker_confirmed=True,
            )
        # 先唤醒等报单结果的线程，再去记账：记账要抢交易锁，主线程可能正持锁等这里。
        if waiter is not None:
            waiter.set()
        if event is not None and is_first_apply:
            self._emit_order_event("trade", event)
        self._account_fill(report)
        # 柜台主动推送成交 → 账户/持仓已变 → 通知 UI 刷新
        self._publish_counter_update("trade")

    def on_query_trade(self, row: dict[str, Any] | None, is_last: bool) -> None:
        with self._lock:
            if row:
                self._remember_fill(
                    str(row.get("order_ref") or ""),
                    float(row.get("price") or 0),
                    int(row.get("volume") or 0),
                    row,
                )
            if is_last:
                self._trade_event.set()

    def _remember_fill(self, order_ref: str, price: float, volume: int, extra: dict[str, Any]) -> None:
        """同一笔成交号只记一次，推送和查询不会写成两行。"""
        trade_id = str(extra.get("trade_id") or "").strip()
        key = trade_id or f"{order_ref}|{price}|{volume}|{extra.get('time') or ''}"
        if key in self._trade_ids:
            return
        self._trade_ids.add(key)
        from src.trader.ctp_logic import format_ctp_trade_datetime

        trade_date = str(extra.get("trade_date") or "").strip()
        trade_time = str(extra.get("time") or "").strip()
        self.trades.append(
            {
                "order_ref": str(order_ref or "").strip(),
                "trade_id": trade_id,
                "symbol": symbol_key(str(extra.get("symbol") or "")),
                "direction": str(extra.get("direction") or ""),
                "offset": str(extra.get("offset") or ""),
                "price": float(price or 0),
                "volume": int(volume or 0),
                # 柜台 TradeTime 只有时分秒；TradeDate 是交易日。两份都留着，界面拼「成交时间」。
                "time": trade_time,
                "trade_date": trade_date,
                "trade_datetime": format_ctp_trade_datetime(trade_date, trade_time),
                "exchange": str(extra.get("exchange") or ""),
                "hedge": str(extra.get("hedge") or ""),
                "order_sys_id": str(extra.get("order_sys_id") or "").strip(),
                "commission": float(extra.get("commission") or 0),
                "close_profit": float(extra.get("close_profit") or 0),
            }
        )
        if len(self.trades) > 300:
            dropped = self.trades[:-200]
            self.trades = self.trades[-200:]
            for old in dropped:
                self._trade_ids.discard(str(old.get("trade_id") or "") or "")

    def query_trade_history(self) -> tuple[bool, list[dict[str, Any]]]:
        """向柜台查今天的成交；拉回来的每条都走 on_trade 记账链路（让程序内存账本跟上柜台）。"""
        if not self.session.ready or self.client is None:
            return False, []
        if not hasattr(self.client, "query_trades"):
            return True, list(self.trades)
        self._trade_event.clear()
        try:
            self.client.query_trades(self.settings)
        except Exception as exc:  # noqa: BLE001
            logger.warning("查询成交失败: {}", exc)
            return False, []
        if not self._trade_event.wait(self.settings.login_timeout_sec):
            return False, list(self.trades)
        # 把查询回来的每条也走完整记账链路（和 OnRtnTrade 完全同路径）。
        # 已记过的成交靠 outbox + fill_key 二次去重兜底，不会重复写账本。
        with self._lock:
            rows_to_account = list(self.trades)
        for trade in rows_to_account:
            try:
                self.on_trade(
                    str(trade.get("order_ref") or ""),
                    float(trade.get("price") or 0),
                    int(trade.get("volume") or 0),
                    trade,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("查询成交后置记账失败 {}: {}", trade.get("order_ref"), exc)
        with self._lock:
            return True, list(self.trades)

    def on_query_order(
        self,
        order_ref: str,
        status_code: str,
        filled: int,
        symbol: str,
        is_last: bool,
        exchange_id: str = "",
        order_sys_id: str = "",
        front_id: int = 0,
        session_id: int = 0,
        price: float = 0.0,
        volume: int = 0,
        direction: str = "",
        offset: str = "",
        message: str = "",
        insert_time: str = "",
        hedge: str = "",
        remaining: int = 0,
        stop_price: float = 0.0,
        *,
        ok: bool = True,
    ) -> None:
        """
        重连或再登录后的报单查询。

        今天已成交、已撤的也放进委托表，方便和成交页对照。
        还没完结的另外记一笔，避免程序以为仓是空的又去开仓。
        """
        report = None
        with self._lock:
            if not ok:
                self._order_query_error = message or "柜台返回今日委托查询错误"
                self.session.last_error = (
                    f"今日委托查询失败：{self._order_query_error}，为保护持仓未允许报单"
                )
            if order_ref:
                self._note_ref(order_ref)
                order = self.table.get(order_ref)
                if order is None:
                    order = TrackedOrder(
                        order_ref,
                        symbol or "",
                        direction,
                        offset,
                        max(int(volume or 0), int(filled or 0), 1),
                        float(price or 0),
                        # 查询到的、这次进程没发过的单：只用来显示和挡住重复开仓，
                        # 它们的成交不入本程序账本（账本以信号账户为准）。
                        stop_price=float(stop_price or 0) or None,
                        foreign=True,
                    )
                    apply_order_report(order, status_code=status_code, filled=filled, message=message)
                    self.table.add(order)
                    if not is_terminal(order.status):
                        # 条件止损单按设计一直挂着等触发，不能算「不明的未完成单」，
                        # 否则重启后它会让同合约永远开不出新仓。
                        if looks_protective_order(order):
                            logger.info(
                                "柜台还挂着条件止损 {} {}（重启前挂的），已记入委托表。",
                                str(order_ref).strip(),
                                symbol,
                            )
                        else:
                            self.unknown_working.append(order_ref)
                            logger.warning(
                                "柜台还有未完成报单 {} {}，已记入委托表，可点撤单。",
                                str(order_ref).strip(),
                                symbol,
                            )
                else:
                    apply_order_report(order, status_code=status_code, filled=filled, message=message)
                    report, _waiter = self._finish_locked(order)
                if exchange_id:
                    order.exchange_id = exchange_id
                if order_sys_id and str(order_sys_id).strip():
                    order.order_sys_id = keep_order_sys_id(order_sys_id)
                if front_id:
                    order.front_id = int(front_id)
                if session_id:
                    order.session_id = int(session_id)
                self._stamp_order_meta(
                    order,
                    {"insert_time": insert_time, "hedge": hedge, "remaining": remaining},
                )
            if is_last:
                if self._order_query_error:
                    # 查询失败不代表柜台没有挂单；保持 need_order_check，继续禁止报单。
                    logger.error(self.session.last_error)
                else:
                    self.session.on_orders_checked()
                    counted = len(self.table.orders)
                    logger.info("今日委托已核对，共 {} 笔", counted)
                    # 顶栏「今日报单笔数」跟柜台今天的委托对齐，重启后不再显示 0。
                    self.activity.sync_from_broker_count(counted)
                self._ready_event.set()
                self._order_query_event.set()
        self._account_fill(report)

    def on_position_row(
        self,
        row: dict[str, Any] | None,
        is_last: bool,
        *,
        ok: bool = True,
        message: str = "",
    ) -> None:
        if not ok:
            self._position_query_error = message or "柜台返回持仓查询错误"
            self.positions_ready = False
        if not self._position_query_error and row:
            name = symbol_key(str(row.get("symbol") or ""))
            if name:
                view = self._pending_positions.setdefault(name, PositionView())
                absorb_position_row(view, row)
        if is_last:
            if self._position_query_error:
                # 错误响应不是一份空持仓；保留旧快照供展示，但不能拿去做对账修复。
                self._pending_positions = {}
            else:
                self.positions = self._pending_positions
                self._pending_positions = {}
                self.positions_ready = True
                self._positions_refreshed_at = time.time()
            self._querying_positions = False
            self._pos_event.set()

    def query_price_band(self, symbol: str) -> tuple[bool, str]:
        """
        向已经登录的柜台查这个合约的涨停价和跌停价。

        仿真撮合用的是柜台自己的涨跌停，不是同花顺上的实盘价。
        还没登录、或柜台没回这个合约，就返回失败原因，不发报单。
        """
        if not self.session.ready or self.client is None:
            return False, "还没登录，不能查涨跌停"
        if not hasattr(self.client, "query_depth"):
            return False, "这条连接不能查涨跌停"
        self._instrument_event.clear()
        self._instrument = None
        self._instrument_error = ""
        # 行情查询会把同名前缀的期权也带回。只认和窗口里完全一样的合约。
        # 回报进程序时已经补成四位，这里用同一套名字来对，不能拿柜台的三位去比。
        self._instrument_symbol = program_symbol(symbol)
        try:
            self.client.query_depth(self.settings, symbol)
        except Exception as exc:  # noqa: BLE001
            text = f"查询涨跌停失败：{exc}"
            logger.warning(text)
            return False, text
        if not self._instrument_event.wait(self.settings.login_timeout_sec):
            return False, "查询涨跌停超时，柜台没有返回"
        band = self._instrument
        if not band:
            return False, self._instrument_error or "柜台没有这个合约的涨跌停"
        from src.trader.ctp_md import describe_quote, quote_channel_word, quote_line

        view = describe_quote(band)
        band.update(view)
        name = str(band.get("symbol") or symbol)
        text = quote_line(band, channel=quote_channel_word(self.settings))
        # 涨跌停给窗口用。盘口跳动不要写「柜台快照」，否则交易台补刷时日志会刷满。
        if band.get("upper_text") == "—" and band.get("lower_text") == "—":
            return True, f"{name} 柜台这次没有给出涨停价和跌停价"
        return True, text

    def on_instrument(self, row: dict[str, Any] | None, is_last: bool, message: str = "") -> None:
        """记下合约资料里的涨停价和跌停价。最后一条到达后叫醒等待的查询。"""
        # 只收和要查的合约完全相同的一条。期权代码更长，不能拿来覆盖期货本身。
        wanted = str(getattr(self, "_instrument_symbol", "") or "")
        got = str((row or {}).get("symbol") or "").strip()
        if row and got and (not wanted or got.lower() == wanted.lower()):
            self._instrument = row
        if message:
            self._instrument_error = message
            logger.warning("查询涨跌停: {}", message)
        if is_last:
            self._instrument_event.set()

    def on_account(
        self,
        available: float | dict[str, Any] | None,
        is_last: bool,
        *,
        ok: bool = True,
        message: str = "",
    ) -> None:
        """资金查询。新接口给一整行；旧测试只给可用金额，两种都认。"""
        if not ok:
            self._account_query_error = message or "柜台返回资金查询错误"
        if not self._account_query_error:
            if isinstance(available, dict):
                self.account = dict(available)
                self.available = float(available.get("available") or 0)
                balance = float(available.get("balance") or 0)
                stamp = (round(self.available, 2), round(balance, 2))
                # 查询每几十秒一次。数字没变、或只是几十元盯市跳动，不要刷屏。
                last = getattr(self, "_last_logged_account", None)
                last_at = float(getattr(self, "_last_account_log_at", 0) or 0)
                now = time.monotonic()
                jump = True
                if isinstance(last, tuple) and len(last) >= 2:
                    jump = abs(stamp[1] - float(last[1])) >= 200.0 or abs(stamp[0] - float(last[0])) >= 200.0
                if last is None or jump or now - last_at >= 180.0:
                    logger.info("柜台可用资金 {:.2f}，动态权益 {:.2f}", self.available, balance)
                    self._last_logged_account = stamp
                    self._last_account_log_at = now
            elif available is not None:
                self.available = float(available)
                self.account["available"] = self.available
                stamp = (round(self.available, 2),)
                last = getattr(self, "_last_logged_account", None)
                last_at = float(getattr(self, "_last_account_log_at", 0) or 0)
                now = time.monotonic()
                jump = True
                if isinstance(last, tuple) and len(last) >= 1:
                    jump = abs(stamp[0] - float(last[0])) >= 200.0
                if last is None or jump or now - last_at >= 180.0:
                    logger.info("柜台可用资金 {:.2f}", self.available)
                    self._last_logged_account = stamp
                    self._last_account_log_at = now
        if is_last:
            self._account_event.set()

    def on_contract_row(self, row: dict[str, Any] | None, is_last: bool) -> None:
        if row and str(row.get("symbol") or "").strip():
            if len(self._pending_contracts) < 250:
                self._pending_contracts.append(row)
        if is_last:
            self.contracts = list(self._pending_contracts)
            self._contract_event.set()

    def on_margin_row(self, row: dict[str, Any] | None, is_last: bool) -> None:
        if row:
            self._margin_row = row
        if is_last:
            self._margin_event.set()

    def on_commission_row(self, row: dict[str, Any] | None, is_last: bool) -> None:
        if row:
            self._commission_row = row
        if is_last:
            self._commission_event.set()

    def query_contracts(self, keyword: str) -> tuple[bool, str]:
        """按代码或前缀拉合约列表。一次最多留 250 行。"""
        if not self.session.ready or self.client is None:
            return False, "还没登录，不能查合约"
        if not hasattr(self.client, "query_instruments"):
            return False, "这条连接不能查合约"
        self._pending_contracts = []
        self._contract_event.clear()
        try:
            self.client.query_instruments(self.settings, keyword)
        except Exception as exc:  # noqa: BLE001
            logger.warning("查询合约失败: {}", exc)
            return False, f"查询合约失败：{exc}"
        if not self._contract_event.wait(self.settings.login_timeout_sec):
            return False, "查询合约超时，请过一两秒再搜"
        count = len(self.contracts)
        if count <= 0:
            return True, f"没有找到 {keyword or '合约'}。试完整代码，例如 ad2701。"
        extra = "（已截断到 250 行，请把搜索写得更具体）" if count >= 250 else ""
        return True, f"查到 {count} 个合约{extra}。点一行可看保证金和手续费，并填进上方合约框。"

    def query_contract_costs(self, symbol: str) -> tuple[bool, dict[str, Any]]:
        """点中一行后再查保证金和手续费，叠到同一条合约上。"""
        name = symbol_key(symbol)
        found = next((item for item in self.contracts if symbol_key(str(item.get("symbol") or "")) == name), {})
        if not self.session.ready or self.client is None:
            return False, dict(found)
        merged = dict(found)
        if hasattr(self.client, "query_margin_rate"):
            self._margin_row = None
            self._margin_event.clear()
            try:
                self.client.query_margin_rate(self.settings, symbol)
                if self._margin_event.wait(self.settings.login_timeout_sec) and self._margin_row:
                    merged.update({k: v for k, v in self._margin_row.items() if k != "symbol" or v})
            except Exception as exc:  # noqa: BLE001
                logger.warning("查询保证金失败: {}", exc)
        time.sleep(1.05)
        if hasattr(self.client, "query_commission_rate"):
            self._commission_row = None
            self._commission_event.clear()
            try:
                self.client.query_commission_rate(self.settings, symbol)
                if self._commission_event.wait(self.settings.login_timeout_sec) and self._commission_row:
                    merged.update({k: v for k, v in self._commission_row.items() if k != "symbol" or v})
            except Exception as exc:  # noqa: BLE001
                logger.warning("查询手续费失败: {}", exc)
        for index, item in enumerate(self.contracts):
            if symbol_key(str(item.get("symbol") or "")) == name:
                self.contracts[index] = merged
                break
        else:
            if merged:
                self.contracts.append(merged)
        return True, merged

    def _stamp_order_meta(self, order: TrackedOrder, extra: dict[str, Any] | None = None) -> None:
        """把委托时间、投保、剩余手数记到表上，给交易台显示。"""
        payload = extra or {}
        insert_time = str(payload.get("insert_time") or "")
        if insert_time:
            order.insert_time = insert_time
        hedge = str(payload.get("hedge") or "")
        if hedge:
            order.hedge = hedge
        remaining = payload.get("remaining")
        if remaining:
            order.remaining = int(remaining)

    def _begin_position_query(self) -> None:
        self._pending_positions = {}
        self._position_query_error = ""
        self._querying_positions = True

    def _note_ref(self, order_ref: str) -> None:
        try:
            number = int(str(order_ref).strip() or "0")
        except ValueError:
            return
        if number >= self.table.next_ref:
            self.table.next_ref = number + 1

    def _forget_unknown_working(self, order_ref: str) -> None:
        """这张单在柜台已经结束，别再用它挡新开仓。

        以前 unknown_working 只在下一次登录确认结算单时清空，
        单子成交/撤单后还留在列表里，会把整个会话的新开仓一直挡住。
        """
        refs = getattr(self, "unknown_working", None)
        if not refs:
            return
        key = str(order_ref or "").strip()
        kept = [ref for ref in refs if str(ref or "").strip() != key]
        if len(kept) != len(refs):
            self.unknown_working = kept

    def _finish_locked(self, order: TrackedOrder) -> tuple[dict[str, Any] | None, Any]:
        """
        已经持有锁。终态时把「要记的成交」交给调用方，在锁外记账。

        返回 (成交回报, 等待报单完成的 Event)。记账要写账本、改配置、读 Excel，
        放在锁里会把报单/撤单回调卡住，submit 就会超时撤单。
        """
        if not is_terminal(order.status):
            return None, None
        # 单子已经结束：把它从「重连时发现的未完成单」里拿掉，别继续挡开仓。
        self._forget_unknown_working(order.order_ref)
        leftover = max(0, int(order.filled) - int(order.accounted_volume))
        # 委托回报已经「全部成交」，成交回报还没带价格：先不叫醒 submit 去记账。
        # 否则会按限价记账，下一轮对账又说柜台还没仓，把程序账误平。
        # 但必须把等待线程唤醒：单子已经终态，再等满 order_wait_sec 只会白占交易门。
        if leftover > 0 and float(order.avg_price or 0) <= 0 and order.status == "filled":
            return None, self._waiters.get(order.order_ref)
        waiter = self._waiters.get(order.order_ref)
        # 撤单或部分成交后剩余作废时，已经成交的手数同样要入账；
        # 否则内部持仓会一直比柜台少一截，对账永远不通过。
        # 只记「还没记过的那部分」：回调可能在部分成交时就记过一次。
        report: dict[str, Any] | None = None
        if leftover > 0 and (self.fill_handler is not None or self.event_bus is not None):
            report = order.to_dict()
        return report, waiter

    def _publish_counter_update(self, source: str = "broker") -> None:
        """柜台主动推送了委托/成交/持仓变化 → 通知 UI 刷新账户分析页。

        只通过 EventBus publish_safe（handler 级异常隔离），旁路故障不影响 CTP 回调。
        EventBus 没有订阅者时 publish_safe 是空操作，零成本。
        """
        bus = getattr(self, "event_bus", None)
        if bus is None:
            return
        bus.publish_safe("counter_update", {"source": source, "at": now_iso()}, suppress_log=True)

    def _account_fill(self, report: dict[str, Any] | None) -> None:
        """在锁外记账。出错只记日志，下一轮回调或对账还会再补。

        柜台语义（与 TraderBase.notify_fill_book_then_bus 同序）：
        ① fill_handler 记账主路 —— 必须先调
        ② EventBus order_filled 旁路通知对账/UI —— 再发

        禁止改成「有总线就不调 handler」（61.5.2 曾因此漏记账）。
        """
        if not report or (self.fill_handler is None and self.event_bus is None):
            return
        ref = str(report.get("order_ref") or "")

        # ① 先记账（fill_handler 是记账主路，必须走）
        handler_ok: bool | None = None
        if self.fill_handler is not None:
            try:
                handler_ok = self.fill_handler(report)
            except Exception:  # noqa: BLE001
                logger.exception("成交记账失败，报单 {}", ref)
                return  # 记账异常就不更新 accounted_volume，下一轮回调再补

        # ② 再通知 EventBus（旁路，runner reconcile + UI 刷新）
        if self.event_bus is not None and self.event_bus.has_handlers("order_filled"):
            try:
                self.event_bus.publish_safe("order_filled", report, suppress_log=True)
            except Exception:  # noqa: BLE001
                logger.exception("EventBus order_filled publish 异常，报单 {}", ref)

        if handler_ok is False:
            return  # handler 显式返回 False 表示不记账

        with self._lock:
            order = self.table.get(ref)
            if order is not None:
                order.accounted_volume = max(
                    int(order.accounted_volume), int(report.get("filled") or 0)
                )
                order.accounted = True
