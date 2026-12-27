"""
主调度与交易循环
功能：协调登录、K线扫描、策略评估、风控下单和收盘清仓。
原理：schedule 负责定时；登录、订单执行和清仓分模块，TradingBot 只协调主流程。
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pandas as pd
import schedule
from loguru import logger

from src.data import KlineProvider
from src.data.kline import bars_age_minutes, is_bar_gap, is_bars_stale
from src.data.periods import (
    canonical_period,
    drop_forming_bar,
    period_label,
    stale_after_minutes,
)
from src.kernel.commands import Command, CommandBus, EXECUTE, FLATTEN, SCAN, STOP
from src.kernel.events import (
    BAR_CLOSED,
    EventBus,
    SIGNAL,
    TICK_UPDATE,
)
from src.kernel.trace import new_trace_id, set_trace_id
from src.login import AppLoginManager
from src.ops import journal
from src.risk import PositionSizer, RiskService
from src.risk.global_manager import GlobalRiskManager
from src.scheduler.exit_protect import ExitProtectMixin
from src.scheduler.flatten_manager import FlattenManagerMixin
from src.scheduler.login_flow import LoginFlowMixin
from src.scheduler.order_executor import OrderExecutorMixin
from src.scheduler.session import SessionMixin
from src.scheduler.strategy_dispatcher import StrategyDispatcherMixin
from src.scheduler.risk_orchestrator import RiskOrchestratorMixin
from src.scheduler.order_pricing import entry_slip_blocked as entry_slip_blocked
from src.scheduler.order_pricing import entry_stop_already_hit as entry_stop_already_hit
from src.scheduler.session_open_gates import (
    format_open_gate_reject,
    inspect_session_open_gates,
)
from src.strategy import StrategyAction, StrategyDecision, create_strategy
from src.strategy.decision_guard import (
    apply_delivery_gate,
    apply_generic_stop,
    apply_partial_tail_gate,
)
from src.strategy.generic_stop import GenericStopOverlay
from src.strategy.types import (
    ENTRY_MODE_TRIGGER,
    STOP_MODE_TOUCH,
    entry_mode_from_cfg,
    normalize_stop_mode,
    stop_triggered,
)
from src.trader import create_trader
from src.trader.ctp_logic import position_avg_price
from src.trader.order_timeline import OrderTimeline, now_iso
from src.utils.state_store import (
    default_state_path,
    format_position_text,
    load_state,
    restore_positions,
    save_state,
    snapshot_positions,
)
from src.utils.trading_day import calendar_coverage_ok, futures_trading_day

# events.jsonl 超过这个大小就轮转成 .1，避免长期挂机把单文件撑到几百 MB。
EVENT_LOG_MAX_BYTES = 20 * 1024 * 1024


def _safe_last_alert(
    max_daily_loss: float | None = None,
    root: Any = None,
    run_id: str | None = None,
) -> dict[str, Any] | None:
    """读最近一条告警；文件坏了也不要拖垮运行台刷新。限额对不上现在配置的熔断行会删掉。"""
    try:
        from src.ops.alerts import last_alert

        return last_alert(root, max_daily_loss=max_daily_loss, run_id=run_id)
    except Exception:  # noqa: BLE001
        return None


def _parse_hhmm(value: str) -> dtime:
    """把 '09:30' 转成 time 对象。"""
    hour, minute = value.split(":")
    return dtime(int(hour), int(minute))


# 时段结束时刻常等于最后一根 K 线收线时刻。刚过这一秒再留 90 秒，避免漏掉这根。
_SESSION_END_GRACE_SEC = 90.0


def in_trading_session(
    sessions: list[list[str]],
    now: datetime | None = None,
    *,
    grace_sec: float = _SESSION_END_GRACE_SEC,
) -> bool:
    """判断当前是否在配置的交易时段内（含收线后很短的宽限，夜盘可跨零点）。"""
    from src.utils.session_clock import in_trading_sessions

    return in_trading_sessions(sessions, now, grace_sec=grace_sec)


def _bar_now_from_prefix(bars: Any) -> datetime | None:
    """回溯补开仓时，把策略的「现在」定在信号那根 K 线的时间上。"""
    if bars is None or len(bars) == 0:
        return None
    try:
        import pandas as pd

        ts = pd.Timestamp(bars.index[-1])
        if pd.isna(ts):
            return None
        return ts.to_pydatetime()
    except Exception:  # noqa: BLE001
        return None




def _last_close(bars: Any) -> float:
    """最后一根K线的收盘价。取不到返回 0。"""
    try:
        if bars is None or len(bars) == 0:
            return 0.0
        return float(bars["close"].iloc[-1])
    except Exception:  # noqa: BLE001
        return 0.0


def _latest_atr(bars: Any, strategy: Any) -> float:
    """按策略自己的 ATR 周期算最新一根的 ATR。取不到返回 0（闸门放行）。"""
    try:
        from src.strategy.indicators import average_true_range

        period = int(getattr(strategy, "atr_period", 14) or 14)
        value = float(
            average_true_range(bars["high"], bars["low"], bars["close"], period=period).iloc[-1]
        )
        return value if value > 0 else 0.0  # NaN 也在这里变成 0
    except Exception:  # noqa: BLE001
        return 0.0


def _eval_now(eval_bars: Any, closed: Any, *, catch_up: bool) -> datetime | None:
    """
    这一次评估该把什么当成「现在」。

    实盘一律用墙上时钟：K线最多比现在晚一个周期，但周末、节假日、午休之后，
    最后一根已收盘K线可能停在上一段的收盘时刻（例如周五 23:00），
    拿它当现在会让 22:55–23:05 的清仓窗口在周一早上被误命中，报「已经到收盘时间」。
    回溯补开仓是另一回事：那时「现在」就是补开那根的时间。
    """
    if catch_up:
        return _bar_now_from_prefix(eval_bars)
    del eval_bars, closed
    return datetime.now()


# 盘中止损同一根 K 线内的重发间隔；平仓单没成交时才会用到。
_INTRADAY_STOP_RETRY_SEC = 120.0
# 开仓就在这根开盘后几十秒内（正常是收线后下一轮扫描成交）时，仍允许判这根；
# 超出这个宽限说明这根里有较长一段是开仓前的行情，整根跳过，避免被进场前的针扫掉。
_ENTRY_BAR_GRACE_SEC = 60.0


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


# ── Phase 2：安全版事件驱动工具 ──────────────────────────────────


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


class TradingBot(
    LoginFlowMixin,
    OrderExecutorMixin,
    FlattenManagerMixin,
    SessionMixin,
    StrategyDispatcherMixin,
    RiskOrchestratorMixin,
    ExitProtectMixin,
):
    """协调登录、行情扫描、策略评估、订单执行、清仓和运行状态。"""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        root = Path(cfg.get("_project_root", "."))
        self.root = root
        # 本次运行标识：事件、告警、状态文件都带它，多次运行的数据不会混在一起。
        # 同进程同秒内建两个实例（测试、脚本）也不会撞号，末尾加 4 位随机。
        self.run_id = f"{datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}-{uuid4().hex[:4]}"
        self.started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        from src.ops.alerts import set_default_root, set_run_id

        set_run_id(self.run_id)
        # 告警默认写进本实例的数据目录：脚本/测试各跑各的，不能把别的进程的
        # 「CTP 没连上」「退出时仍有持仓」写进正在使用的实盘 alerts.jsonl。
        set_default_root(root)
        from src.version import __version__

        logger.info(
            "程序启动 run_id={} 版本={} 根目录={} 启动时间={}",
            self.run_id,
            __version__,
            root,
            self.started_at,
        )
        self.login_mgr = AppLoginManager(cfg)
        self.risk = RiskService.from_config(cfg, root=root)
        self.sizer = PositionSizer(cfg)
        self.trader = create_trader(cfg)
        self.kline = KlineProvider(cfg)
        from src.strategy.leg_config import cfg_for_leg, live_legs, parse_legs

        # 全量腿：建策略/手数实例（未启用腿若仍有持仓，扫清单里仍可能带上以平仓/止损）
        legs = parse_legs(cfg)
        # 启用腿：常驻拉行情、开仓信号、多品种白名单只认这些
        active_legs = live_legs(cfg)
        if not active_legs:
            raise ValueError("没有启用的策略腿：请到「策略腿」页勾选至少一条后再启动常驻")
        # ── 三层组合风控（61.4 新体系）──────────────────────────
        self.global_risk = GlobalRiskManager.from_config(cfg)
        for leg in legs:
            leg_sym = str(leg.get("symbol") or "").strip()
            if leg_sym and leg_sym not in self.global_risk._legs:
                self.global_risk.register_leg(leg_sym)
            else:
                # config 里 legs_by_name 有，但没覆盖 symbol 名 → 也注册一份
                name_key = str(leg.get("leg_name") or leg_sym)
                if name_key not in self.global_risk._legs:
                    self.global_risk.register_leg(name_key)
        # 挂到旧 RiskService 上，让 risk_chain._global_risk gate 能取到
        self.risk.global_mgr = self.global_risk
        # 用本地 K 线最新收盘价初始化每手价值 proxy（Layer 2/3 统一按合约价值算敞口）
        self._seed_global_risk_prices()
        try:
            _grm_cfg = self.global_risk.config
            _sym_pol = _grm_cfg.symbol_policy
            _port_pol = _grm_cfg.portfolio_policy
            _risk_cfg = self.cfg.get("risk") or {}
            _budget_on = bool((_risk_cfg.get("budget") or {}).get("enabled", False))
            _kelly_on = bool((_risk_cfg.get("kelly") or {}).get("enabled", False))
            _leg_sectors = ", ".join(
                f"{leg.get('symbol')}→{_sym_pol.sector_of(str(leg.get('symbol') or ''))}"
                for leg in active_legs
            )
            logger.info(
                "风控配置已加载 | Layer2 单品种净/毛={}/{}手 板块限额={}% | "
                "Layer3 VaR/CVaR={}%/{}% 样本门槛={} | 板块映射={}个品种 | "
                "启用腿板块: {} | 风险预算={} | 凯利={}",
                _sym_pol.max_net_exposure_per_symbol,
                _sym_pol.max_gross_exposure_per_symbol,
                _sym_pol.max_sector_concentration_pct,
                _port_pol.max_var_95_pct,
                _port_pol.max_cvar_95_pct,
                _port_pol.var_min_samples,
                len(_grm_cfg.symbol_policy.sector_overrides),
                _leg_sectors or "无",
                _budget_on,
                _kelly_on,
            )
        except Exception as exc:  # noqa: BLE001 - 仅启动日志，失败不影响运行
            logger.debug("风控配置启动摘要失败（忽略）: {}", exc)
        try:
            init_equity = float(
                getattr(self.sizer, "capital", 0)
                or (cfg.get("risk") or {}).get("capital")
                or 0
            )
            if init_equity > 0:
                self.global_risk.update_equity(init_equity)
        except Exception as exc:  # noqa: BLE001 - 权益同步失败不拦启动
            logger.warning("[GlobalRiskManager] 初始权益同步失败（不阻断）: {}", exc)
        self.risk.primary_leg = next(
            (
                str(leg.get("symbol") or "")
                for leg in active_legs
                if str(leg.get("symbol") or "").strip()
            ),
            "",
        )
        logger.info(
            "[GlobalRiskManager] 已初始化，注册腿: {}；实盘启用: {}",
            list(self.global_risk._legs.keys()),
            [str(leg.get("symbol") or "") for leg in active_legs],
        )
        from src.risk.gate import RiskGate

        RiskGate.attach(self)

        trade = cfg.get("trade", {}) or {}
        primary_symbol = str(trade.get("symbol", "") or "").strip().lower()
        primary = next(
            (
                leg
                for leg in active_legs
                if str(leg.get("symbol") or "").lower() == primary_symbol
            ),
            active_legs[0] if active_legs else None,
        )
        # 单腿也按这条腿的策略/周期/参数建实例；没有腿才退回全局模板。
        strategy_cfg = cfg_for_leg(cfg, primary) if primary else cfg
        self.strategy = create_strategy(strategy_cfg)
        # 每条腿各自一套 cfg / 手数 / 通用止损；组合级资本、日亏、合约表仍共用。
        self._leg_cfgs: dict[str, dict[str, Any]] = {}
        self._sizers: dict[str, PositionSizer] = {}
        self._sizers_lower: dict[str, PositionSizer] = {}
        self._generic_stops: dict[str, GenericStopOverlay] = {}
        self._generic_stops_lower: dict[str, GenericStopOverlay] = {}
        for leg in legs:
            name = str(leg.get("symbol") or "").strip()
            if not name:
                continue
            leg_cfg = cfg_for_leg(cfg, leg, symbol=name)
            self._leg_cfgs[name] = leg_cfg
            sizer = PositionSizer(leg_cfg)
            self._sizers[name] = sizer
            self._sizers_lower[name.lower()] = sizer
            overlay = GenericStopOverlay(leg_cfg)
            self._generic_stops[name] = overlay
            self._generic_stops_lower[name.lower()] = overlay
        primary_name = str(primary.get("symbol") or "") if primary else ""
        # 主腿别名：旧代码只认 self.sizer / self.generic_stop。
        self.sizer = self._sizer_for(primary_name) or PositionSizer(cfg)
        self.generic_stop = self._generic_stop_for(primary_name) or GenericStopOverlay(cfg)

        self.default_symbol = primary_name or str(trade.get("symbol", "bu2505"))
        self.volume = int(trade.get("volume", 1))  # 固定手数模式 / 缺止损价时的后备
        self.symbols = [str(leg["symbol"]) for leg in active_legs] or list(self.strategy.symbols)
        # 真实账户退回单品种时，其余腿不进扫描，但接管旧仓仍要能按合约取到持仓对象。
        positions = getattr(self.strategy, "positions", None)
        if isinstance(positions, dict):
            from src.strategy.types import PositionState

            for sym in {str(leg["symbol"]) for leg in legs}:
                positions.setdefault(sym, PositionState(symbol=sym))
        # 开仓白名单按「启用腿」；策略路由在配置≥2 条腿时仍建立，便于未启用腿上的旧仓按本腿策略离场。
        self._multi_cfg = self._read_multi_cfg()
        build_router = len(legs) >= 2 and not self.trader_capabilities.window_driven
        if len(legs) >= 2 and self.trader_capabilities.window_driven:
            logger.warning("GUI 通道不支持多品种开仓，live.multi_symbol.enabled 已忽略")
        if build_router and self._is_live_account() and not bool(self._multi_cfg.get("allow_live", False)):
            # 方案门 3/4：真实账户必须单独放行；仿真阶段先跑通再谈实盘。
            logger.warning(
                "真实账户未放行多品种（live.multi_symbol.allow_live=false），已按单品种运行"
            )
            build_router = False
        self._multi_enabled = build_router and len(active_legs) >= 2
        self._multi_symbols = [str(leg["symbol"]) for leg in active_legs] if active_legs else []
        if build_router:
            if self._multi_enabled:
                self._validate_multi_symbol_config()
            from src.strategy.leg_router import create_leg_router

            self.strategy = create_leg_router(cfg, self.strategy)
        # ── L2：on_init（策略创建完成后，不管单腿/多腿都遍历所有腿） ─────
        try:
            hook = getattr(self.strategy, "on_init", None)
            if callable(hook):
                hook()
                logger.info("策略 on_init 完成：{}", getattr(self.strategy, "__class__", type(self.strategy)).__name__)
        except Exception as exc:  # noqa: BLE001 - on_init 失败不能把 Runner 带崩
            logger.exception("策略 on_init 失败，继续启动: {}", exc)
        # 常驻只扫「当前选中」这一个品种：其余关注品种保留在 self.symbols 里，
        # 只给交叉测试等需要多品种的功能用。多品种开关打开时，白名单内的空仓品种也扫。
        self.scan_symbols = self._pick_scan_symbols()
        self.scan_interval = int(cfg.get("schedule", {}).get("scan_interval_sec", 30))
        self._symbol_sessions: dict[str, list[list[str]]] = {}
        self._symbol_flatten_times: dict[str, list[str]] = {}
        from src.utils.session_clock import sessions_for_symbol

        # 交易时段跟当前盯的合约走（品种表优先；白银黄金默认收到 02:30）。
        live_symbol = (self.scan_symbols[0] if getattr(self, "scan_symbols", None) else "") or self.default_symbol
        self.sessions = sessions_for_symbol(cfg, live_symbol)
        self._session_skip_active: bool = False
        self._live_session_key = ""
        self.logged_in = False
        # CTP 登录失败后的下次重试时刻；None 表示可以立即尝试。
        self._ctp_retry_at: datetime | None = None
        # 最近一次 CTP 连接/登录失败原因，供状态卡在未就绪时显示。
        self._ctp_last_error = ""
        # CTP 行情订阅客户端（实盘/仿真柜台 tick 推送）。None 表示未启用。
        # 初始化时先占位，run_forever 里根据 trader 是否有 md_front 再创建。
        self._md_client: Any | None = None
        # CTP tick 累积成 forming bar：每个 symbol 维护 {bar_id, open, high, low, close}
        # bar_id = YYYY-MM-DD HH:MM 按策略 timeframe 取整。K 线时间变了就重置。
        self._md_bar_cache: dict[str, dict[str, Any]] = {}
        # CTP tick 触发的「最新行情时间」，供诊断用。
        self._md_tick_at: dict[str, float] = {}
        self._running = False  # GUI / 外部可调用 stop() 结束循环
        self._stopped = threading.Event()
        self._stop_requested_at: float | None = None
        # P2：命令/事件总线。命令由运行页或脚本投递，主循环按 FIFO 处理；
        # 事件只做旁路通知，账本落库仍在同步链路里完成，顺序不变。
        self.commands = CommandBus()
        self.events = EventBus()
        # 让 CTP gateway 在柜台主动推送委托/成交变化时 publish event_bus 事件
        # accounts_page 订阅 counter_update → 收到后立即刷新柜台数据
        if hasattr(self.trader, "gateway") and getattr(self.trader.gateway, "event_bus", None) is None:
            self.trader.gateway.event_bus = self.events
        # ── 组合层风控占位（vn.py PortfolioManager 最小切片） ────
        # 60.22.5 引入：Runner.__init__ 里解析 risk.portfolio 配置，
        # 开仓前做「多腿合计单一品种敞口上限」检查。未来可扩展到：
        #   - 资金预算（Risk Budgeting：按波动率/相关性分配资金）
        #   - 相关性约束（Correlation Constraint：避免高相关品种同时重仓）
        #   - 仓位再平衡（Rebalance：定期按权重调整各腿敞口）
        # 占位实现：只有单一品种敞口上限，按 symbol 汇总所有腿的持仓，
        # 超限则把新开仓量夹到上限内。默认值 0 表示不限制。
        self.portfolio_risk: dict[str, Any] = dict(
            (cfg.get("risk") or {}).get("portfolio") or {}
        )
        self._max_per_symbol_vol: float = float(
            self.portfolio_risk.get("max_position_volume", 0) or 0
        )
        # ── Phase 2：安全版事件驱动 ──────────────────────────────
        # forming K 线实时推送节流：每个 symbol 上次 publish 的 monotonic 时间
        # 收盘前 10 分钟（14:50-15:00 / 22:50-23:00）每轮 scan 都推送，
        # 其余时间 30 秒最多推一次，防止 tick 密集时事件风暴。
        self._tick_throttle: dict[str, float] = {}
        self._tick_throttle_sec: float = 30.0
        # ── L3：BAR_CLOSED 防重记录 ────────────────────────────
        # scan_once 开头清空；BAR_CLOSED handler 执行 StrategyDecision 后标记；
        # scan_symbol evaluate 前检查，已标记则跳过开仓评估（止损/清仓仍走）。
        # key = (symbol_lower, bar_label)，值不重要，只用 set 查。
        self._bar_closed_this_scan: set[tuple[str, str]] = set()
        # 这根 K 线为什么没开成。键是 (合约, K线时间)。下一轮若只剩「已经处理过」，把原因接回去。
        self._why_not_open: dict[tuple[str, str], str] = {}
        self._why_not_open_warned: set[tuple[str, str, str]] = set()
        # 实时 forming 止损是否开启：默认 True，可用 cfg 关掉（data.realtime_stop_enabled=false）
        self._realtime_stop_enabled: bool = bool(
            (cfg.get("data") or {}).get("realtime_stop_enabled", True)
        )
        # 注册 Phase 2 事件 handler — publish_safe 同步调用，单线程内立即执行
        # TICK_UPDATE：forming K 线触线止损（不等下一轮 scan）
        self.events.subscribe(TICK_UPDATE, self._on_tick_update_handler)
        # BAR_CLOSED：K 线收盘立即触发策略（Phase 3 预留，handler 空实现）
        self.events.subscribe(BAR_CLOSED, self._on_bar_closed_handler)
        # ORDER_FILLED：成交回报驱动柜台对账（事件驱动，成交后主动 reconcile）
        self.events.subscribe("order_filled", self._on_order_filled_for_reconcile)
        # 成交/委托变化（counter_update）也会触发 reconcile——覆盖柜台手动平仓、其他通道等场景
        self.events.subscribe("counter_update", self._on_order_filled_for_reconcile)
        # 界面总线桥：AppContext.events 与常驻总线分离，启动后由 attach_ui_event_bus 挂上
        self._ui_events: EventBus | None = None
        self._ui_bridge_handlers: list[tuple[str, Any]] = []
        # ── 事件驱动对账状态 ─────────────────────────────────
        # 成交/柜台更新 → 置 True → 下一轮 scan 里立即 reconcile
        self._pending_reconcile: bool = False
        # 兜底：即使没成交，每隔多久也强制 reconcile 一次（秒）。避免长时间不查柜台。
        self._reconcile_bypass_sec: float = float((cfg.get("runtime") or {}).get("reconcile_bypass_sec", 300) or 300)
        # 最近一次 reconcile 的 monotonic 时间；None 表示还没 reconcile 过（启动后必查一次）
        self._last_reconcile_at: float | None = None
        # 暂停报单：扫描还在跑，开平仓、止损、清仓都不发出去。和交易台「暂停报单」同一标志。
        self._orders_paused = False
        # 窗口点击真下单前，必须先把价格改成对手价。没改成就不允许点买卖。
        self._gui_price_ready = not (
            self.trader_capabilities.window_driven and not bool(cfg.get("dry_run", True))
        )
        self.heartbeat_at: str = ""
        self.last_scan_at: str = ""
        self.last_error: str = ""
        self._health_report: dict[str, Any] | None = None
        # 只有 runtime.health_block_entry 打开且连续偏离达标时为真，只停开新仓。
        self._health_blocked = False
        self._health_block_reason = ""
        # 行情健康按「合约|周期」保留；完整延迟逐轮写独立日志，异常事件/告警限流。
        self._market_health: dict[str, dict[str, Any]] = {}
        self._market_scan_at: dict[str, float] = {}
        self._throttled_event_at: dict[str, float] = {}
        # 动态减仓：最近一次说明、各品种已收盘 K 线、已经减过的标记（避免每轮重复减）。
        self._dynamic_note: str = ""
        self._last_signal_bars: dict[str, Any] = {}
        self._dyn_cut_key: str = ""
        self._dyn_cut_pending: str = ""
        # 盘中止损：同一根正在走的 K 线只发一次平仓单（symbol -> (bar_id, monotonic)）。
        self._intraday_stop_sent: dict[str, tuple[str, float]] = {}
        # GUI：点击成功后是否立刻当作成交记账（默认 True 可挂机；False=只记「已发单」不改持仓，更安全）
        gui_cfg = (trade.get("gui") or {}) if isinstance(trade, dict) else {}
        self.gui_assume_fill = bool(gui_cfg.get("assume_fill", True))
        # 收盘后关机：每天最多预约一次
        self._shutdown_armed_date: str = ""
        # 自动复盘最多每分钟看一次，避免每轮扫描都开后台线程。
        self._auto_review_checked_at: float = 0.0
        self.max_stale_minutes = float((cfg.get("data") or {}).get("max_stale_minutes", 90))
        # 天勤失败回退备用源时，是否允许用回退行情开新仓。false 时只保护持仓、不加新仓。
        self.fallback_allow_entry = bool((cfg.get("data") or {}).get("fallback_allow_entry", True))
        # 启动常驻后的第一轮扫描才做回溯补开仓；做完就关掉，避免每轮重复补单。
        self._catch_up_pending = False
        # 收盘清仓：按时钟直接平，不等新K线。每个品种隔多少秒重试一次。
        self._flatten_retry_sec = 10.0
        self._flatten_try: dict[str, float] = {}
        # 到点但还没平掉：这个待办一直保持，直到持仓为空（不再受 10 分钟窗口限制）。
        self._flatten_pending: bool = False
        # 每个品种已经试过几次，只用来降低日志频率，不影响重试。
        self._flatten_attempts: dict[str, int] = {}
        # GUI 点击成功但 assume_fill=false 时，内部持仓不会变。记下已经发过单的品种，
        # 避免清仓阶段每 10 秒重复点一次平仓。
        self._flatten_sent: set[str] = set()
        # 同一根信号 K 线只发一次开仓单（内存记录，不落盘）。
        self._sent_bar: dict[str, str] = {}
        # 已经进入「真正点单」这一步。异常处理靠它判断：还没点单才允许撤销信号标记重试，
        # 点出去之后再撤销会有重复下单的风险。
        self._order_dispatch_started = False
        # 信号账户写失败时置真：还能平仓，但不再开新仓，避免账本和真实仓位越差越远。
        self._ledger_failed = False
        # 手工录入与后台扫描共用一把交易锁，避免同时改同一份策略仓位。
        self._trade_lock = threading.RLock()

        from src.utils.workspace_paths import WorkspacePaths

        # 账户与运行时落盘路径一律经 WorkspacePaths，避免各处手写 data/
        self.paths = WorkspacePaths.from_root(root)
        self.event_log = self.paths.events
        self.market_health_log = self.paths.market_health
        self._order_timeline = OrderTimeline(root)
        self.event_log.parent.mkdir(parents=True, exist_ok=True)
        # 休市日历外置：读不到就用内置 2026 表（老行为）。实盘启动再检查覆盖范围。
        from src.utils.holidays import calendar_from_config

        self.holiday_calendar = calendar_from_config(cfg, root)
        # 退出保护标记：上次退出还有持仓/挂单时留下，下次启动先对账。
        # 路径要在读盘之前定好：_load_persisted_state 里会顺带落一次状态。
        self._unprotected_path = self.paths.unprotected_positions
        self.state_path = default_state_path(root)
        # 下单意图写前日志：点击前先落盘，成功后清除。若程序在点击与记账之间崩溃，
        # 下次启动会看到这个文件，提示人工核对交易软件持仓，避免重复开仓/漏平仓。
        from src.account.workspace import intent_dir, intent_file

        # 点单意图跟当前账走：模拟盘崩溃核对时，不会误用实盘那份意图文件。
        # 新委托一笔一个文件；旧版单文件路径只用于读取升级前的遗留记录。
        self.intent_dir = intent_dir(root)
        self.intent_path = intent_file(root)
        self._pending_intent: dict[str, Any] | None = None
        # 先记下当前交易日（夜盘 21:00 起算下一个）。读到磁盘后如果文件里已有交易日，再用文件里的。
        self.trading_day = str(futures_trading_day())
        # 三方对账：最近一次结果、冻结自动交易的品种、幽灵仓连续确认轮数。
        self._frozen_symbols: set[str] = set()
        self._frozen_noted: set[str] = set()
        self._reconcile_state: dict[str, Any] = {}
        # 最近一轮各品种已收盘K线，接管仓位时用来给策略算止损。
        self._last_bars: dict[str, tuple[Any, Any, Any]] = {}
        # 不接管的手工/柜台仓：只记账，不进策略，不挂止损。
        self._manual_holdings: dict[str, dict[str, Any]] = {}
        # 是否因为对账异常写过告警；恢复正常时补一条恢复记录，别让旧告警一直挂着。
        self._reconcile_alerted = False
        self._phantom_rounds: dict[str, int] = {}
        self._startup_reconcile_pending = False
        self._load_persisted_state()
        # 退出保护：上次退出时还有持仓/挂单，重启后先对账、评估止损，再恢复报单。
        self._unprotected_resume = False
        self._watchdog: Any = None
        self._protective_state = "none"
        marker = self._load_unprotected_flag()
        if marker is not None and self._closed_market_hold_is_normal(
            working_orders=bool(marker.get("working_orders"))
        ):
            # 生猪这类没有夜盘的品种，收盘后还拿着仓是正常隔夜。
            # 以前会因此暂停全部报单，又因为休市扫不了，这句提示就一直留着。
            held = "、".join(self._open_position_symbols())
            logger.warning(
                "持仓 {} 正在休市，这是正常隔夜，不暂停报单。回到交易时段再评估止损",
                held,
            )
            self._clear_unprotected_flag()
        elif marker is not None:
            self._unprotected_resume = True
            self.set_orders_paused(True)
            self._record_event(
                "unprotected_resume",
                reason=marker.get("reason"),
                positions=marker.get("positions"),
            )
            logger.error(
                "上次退出时仍有持仓/挂单（{}），本轮先对账并评估止损，恢复前不报单",
                marker.get("reason"),
            )
        self._check_pending_intent()
        self._warn_gui_safety()
        # 成交回报可能比 place_order 返回更早。先挂上记账函数，避免全部成交后没人改持仓。
        if self.trader_capabilities.orders_via_broker and hasattr(self.trader, "set_fill_handler"):
            self.trader.set_fill_handler(self._on_ctp_fill)

        # 事件化（60.22.24）：给 trader 注入 EventBus，让 CtpGateway 在成交回报时可以
        # publish_safe("order_filled", report)。Runner 自己的记账走上面的 set_fill_handler
        # （fill_handler 是 Gateway 的热备：EventBus 没订阅者或 publish 异常时自动 fallback）。
        # UI / 风控层如果要实时推送自己 subscribe order_filled 即可，不用 runner 转发。
        if hasattr(self.trader, "set_event_bus"):
            self.trader.set_event_bus(self.events)

    def _watchdog_threshold(self) -> float:
        """心跳停滞阈值：三个扫描周期，最少 180 秒。"""
        return max(3.0 * float(self.scan_interval), 180.0)

    def _holiday_min_cover_days(self) -> int:
        """节假日表至少要覆盖未来多少天；配置写坏时按 60 天。"""
        try:
            return max(int((self.cfg.get("schedule") or {}).get("holiday_min_cover_days", 60)), 0)
        except (TypeError, ValueError):
            return 60

    def _check_holiday_calendar(self) -> bool:
        """
        实盘启动检查休市日历覆盖范围，缺年份时只禁止开仓。

        用 risk.halt 而不是暂停报单：熔断不拦平仓，止损和收盘清仓还能正常执行，
        只是不再开新仓。补上日历年重启后会自动解除这条限制。
        """
        if str((self.cfg.get("trade") or {}).get("executor", "sim")) != "ctp":
            return True
        if bool(self.cfg.get("dry_run", True)):
            return True
        calendar = getattr(self, "holiday_calendar", None)
        if calendar is None:
            # 没配外置日历：沿用内置表，保持旧行为。
            return True
        min_days = self._holiday_min_cover_days()
        if calendar_coverage_ok(calendar, min_days=min_days):
            if self.risk.halted and self.risk.halt_kind == "holiday_calendar_missing":
                self.risk.clear_halt("holiday_calendar_missing")
                logger.info("节假日表已覆盖到 {}，解除开仓限制", calendar.covered_until())
            return True
        horizon = (datetime.now() + timedelta(days=min_days)).date()
        covered = calendar.covered_until()
        message = f"节假日表只配到 {covered}，未覆盖 {horizon}，已禁止开仓；请补 config/holidays.yaml"
        if self.risk.halted and self.risk.halt_kind == "holiday_calendar_missing":
            # 已经在同一条限制里：只刷新原因，不重复写事件和告警。
            self.risk.halt_reason = message
            return False
        self.risk.set_halt("holiday_calendar_missing", message)
        self._record_event(
            "holiday_calendar_missing",
            covered_until=str(covered),
            required=str(horizon),
        )
        try:
            from src.ops.alerts import emit_alert

            emit_alert("holiday_calendar_missing", message, level="error")
        except Exception:  # noqa: BLE001
            logger.exception("写节假日表缺失告警失败")
        return False

    def _already_took_recent_entry(self, symbol: str, closed: Any, lookback: int) -> bool:
        """
        最近几根信号 K 线里，是不是已经按信号开过仓。

        重启后若磁盘还记着 last_entry_bars，即使持仓字段异常，也不再回溯补同一根。
        """
        last_map = self.strategy.get_last_entry_bars()
        last_id = self.strategy.get_last_entry_bar(symbol)
        if not last_id:
            key = next(
                (name for name in last_map if str(name).lower() == str(symbol).lower()),
                None,
            )
            last_id = self.strategy.get_last_entry_bar(str(key)) if key is not None else ""
        if not last_id or closed is None or len(closed) == 0:
            return False
        n = max(1, int(lookback))
        recent = closed.iloc[-n:]
        for label in recent.index:
            if str(label) == last_id:
                return True
        return False

    def _record_event(self, event: str, **kwargs: Any) -> None:
        """把关键事件追加写入 data/events.jsonl；文件过大时先轮转。"""
        row = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "run_id": self.run_id,
            "event": event,
            **kwargs,
        }
        try:
            if self.event_log.exists() and self.event_log.stat().st_size >= EVENT_LOG_MAX_BYTES:
                backup = self.event_log.with_name(self.event_log.name + ".1")
                backup.unlink(missing_ok=True)
                self.event_log.replace(backup)
                logger.info("事件日志已轮转: {} -> {}", self.event_log.name, backup.name)
        except OSError as exc:  # noqa: BLE001
            logger.warning("事件日志轮转失败，继续写当前文件: {}", exc)
        with self.event_log.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def _read_multi_cfg(self) -> dict[str, Any]:
        """读 live.multi_symbol。没写或写错都当成关闭，不影响单品种老行为。"""
        live = self.cfg.get("live") if isinstance(self.cfg, dict) else None
        box = (live or {}).get("multi_symbol") if isinstance(live, dict) else None
        return box if isinstance(box, dict) else {}

    def _multi_symbol_enabled(self) -> bool:
        """多品种开仓开关。用 __new__ 建的轻量测试对象没这个属性时按关闭处理。"""
        return bool(getattr(self, "_multi_enabled", False))

    def _is_live_account(self) -> bool:
        """当前执行通道是不是真实账户。仿真/自测都返回 False。"""
        trade = self.cfg.get("trade") if isinstance(self.cfg, dict) else None
        ctp = (trade or {}).get("ctp") if isinstance(trade, dict) else None
        box = ctp if isinstance(ctp, dict) else {}
        return str(box.get("account_kind") or "").strip().lower() == "live"

    def _validate_multi_symbol_config(self) -> None:
        """多品种启动前体检：白名单不能为空，同一合约不能配两条腿。"""
        if not self._multi_symbols:
            logger.warning("live.multi_symbol 没有配置品种白名单，按关注列表全部品种扫描")
        strategy_box = self.cfg.get("strategy") if isinstance(self.cfg, dict) else None
        legs = (strategy_box or {}).get("legs") if isinstance(strategy_box, dict) else None
        seen: set[str] = set()
        duplicated: set[str] = set()
        for item in legs or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("symbol") or "").strip().lower()
            if not name:
                continue
            if name in seen:
                duplicated.add(name)
            seen.add(name)
        if duplicated:
            raise ValueError(
                "strategy.legs 同一合约只能有一条腿，重复："
                + "、".join(sorted(duplicated))
            )

    def _seed_var_history(self) -> None:
        """补齐 Layer 3 的 VaR/CVaR 历史样本：优先用账本 CTP 日盈亏，缺失时退回已实现平仓。"""
        mgr = getattr(self, "global_risk", None)
        seeder = getattr(mgr, "seed_daily_pnl_history", None)
        if not callable(seeder):
            return
        try:
            from src.account.signal_book import load_book, matched_closes
            from src.utils.trading_day import futures_trading_day

            book = load_book(self.root)
            if not book:
                return
            # 账本里的 CTP 日盈亏（结算口径）优先，按日期覆盖旧样本，避免与已实现平仓口径混用
            ctp_daily = book.get("ctp_daily")
            daily: dict[str, float] = {}
            source = ""
            if isinstance(ctp_daily, dict):
                for day, value in ctp_daily.items():
                    key = str(day or "")[:10]
                    try:
                        daily[key] = float(value)
                    except (TypeError, ValueError):
                        continue
                if daily:
                    source = "ctp_daily"
            if not daily:
                for row in matched_closes(book):
                    day = futures_trading_day(row.get("exit_time"))
                    value = row.get("net_pnl")
                    if value is None:
                        value = float(row.get("pnl") or 0) - float(row.get("commission") or 0)
                    key = day.isoformat()
                    daily[key] = round(daily.get(key, 0.0) + float(value), 2)
                source = "matched_closes"
            if not daily:
                return
            try:
                added = seeder(daily, overwrite=(source == "ctp_daily"))
            except TypeError:
                added = seeder(daily)
            if added:
                logger.info(
                    "[GlobalRiskManager] 从账本 {} 补齐 {} 天历史日盈亏，用于 VaR/CVaR 样本",
                    source,
                    added,
                )
        except Exception as exc:  # noqa: BLE001 - 样本补齐失败不阻断启动
            logger.warning("[GlobalRiskManager] 账本历史日盈亏补齐失败（不阻断）: {}", exc)

    def _primary_symbol(self) -> str:
        """当前选中品种：界面/配置指定的那个；找不到就用关注列表第一个。"""
        symbols = list(getattr(self, "symbols", None) or [])
        if not symbols:
            return str(getattr(self, "default_symbol", "") or "")
        wanted = str(getattr(self, "default_symbol", "") or "").strip().lower()
        return next((name for name in symbols if name.lower() == wanted), symbols[0])

    def _load_persisted_state(self) -> None:
        """启动时恢复持仓/当日盈亏/开仓计数（主流程序标配）。"""
        st = load_state(self.state_path)
        self.trading_day = str(st.get("trading_day") or futures_trading_day())
        # 只恢复当前 strategy.legs 里有的 symbol。
        # 旧配置留下来的、已不在 legs 里的 legacy symbol 会被跳过。
        restore_positions(
            self.strategy,
            st.get("positions") or {},
            allowed_symbols={s.lower() for s in getattr(self, "symbols", None) or []},
        )
        manual = st.get("manual_holdings") or {}
        self._manual_holdings = {
            str(key).lower(): dict(value)
            for key, value in manual.items()
            if isinstance(value, dict)
        }
        restore_risk = getattr(self.risk, "restore", None)
        if callable(restore_risk):
            self.trading_day = str(restore_risk(st) or self.trading_day)
        else:
            # 兼容旧测试和外部嵌入的轻量风控对象。
            self.risk.daily_pnl = float(st.get("daily_pnl", 0) or 0)
            self.risk.orders_today = int(st.get("orders_today", 0) or 0)
            self.risk.open_orders_today = int(st.get("open_orders_today", self.risk.orders_today) or 0)
            self.risk.halted = bool(st.get("halted", False))
            self.risk.halt_reason = str(st.get("halt_reason", "") or "")
            self.risk.halt_kind = str(st.get("halt_kind", "") or "")
        # 从策略持仓重建风控净仓
        self._rebuild_risk_positions()
        last_bars = st.get("last_entry_bars") or {}
        if isinstance(last_bars, dict) and last_bars:
            # 重启后通过公共接口恢复「哪根已经开过」。
            self.strategy.restore_last_entry_bars(last_bars)
        # 日内实体等：把「这一段已经开过」灌回去，避免重启后又开第二次。
        self._restore_used_sessions(st)
        # 以信号账户为准对一次账：持仓、风控净仓、当日盈亏都和账本对齐。
        self._reconcile_books()
        # 用账本已实现日盈亏补齐 Layer 3 VaR/CVaR 历史样本（不覆盖已有日期）。
        self._seed_var_history()
        # 再和柜台对一次：柜台有、账本没有的仓要冻结，等人工认领。
        self._reconcile_broker_at_startup()
        # 恢复出来的隔夜仓也要纳入扫描，否则没人管它的止损和收盘清仓。
        self._refresh_scan_symbols()
        # 对账可能改了净仓、日亏或熔断，启动收尾再保存一次最终状态。
        save_risk = getattr(self.risk, "save_state", None)
        if callable(save_risk):
            try:
                save_risk(self.trading_day)
            except Exception as exc:  # noqa: BLE001
                logger.warning("启动对账后的风控状态保存失败: {}", exc)
        logger.info(
            "状态已加载 | 持仓={} | 当日盈亏={:.2f} | 熔断={}",
            snapshot_positions(self.strategy),
            self.risk.daily_pnl,
            self.risk.halted,
        )
        scanned = {s.lower() for s in self.scan_symbols}
        idle_with_position = [
            s for s in self.symbols if s.lower() not in scanned and not self._symbol_is_flat(s)
        ]
        if idle_with_position:
            logger.warning(
                "这些关注品种有持仓但不在常驻扫描里，程序不会自动止损/清仓，请手工处理：{}",
                idle_with_position,
            )

    def _restore_used_sessions(self, st: dict[str, Any]) -> None:
        """
        恢复「日盘/夜盘已用名额」。

        优先读磁盘里的 used_sessions；没有时，用持仓开仓时间或 last_entry_bars 推一段，
        避免旧状态文件升级后同一段再开一枪。
        """
        if not hasattr(self.strategy, "_used_session"):
            return
        used = getattr(self.strategy, "_used_session", None)
        used_bar = getattr(self.strategy, "_used_bar", None)
        if not isinstance(used, dict):
            self.strategy._used_session = {}
            used = self.strategy._used_session
        if not isinstance(used_bar, dict):
            self.strategy._used_bar = {}
            used_bar = self.strategy._used_bar

        raw_used = st.get("used_sessions") or {}
        raw_bars = st.get("used_bars") or {}
        if isinstance(raw_used, dict):
            used.update({str(k): str(v) for k, v in raw_used.items() if v})
        if isinstance(raw_bars, dict):
            used_bar.update({str(k): str(v) for k, v in raw_bars.items() if v})

        # 正在拿着的仓：按开仓时间占掉那一段。
        for sym, pos in (getattr(self.strategy, "positions", {}) or {}).items():
            if str(used.get(sym) or ""):
                continue
            side = getattr(pos, "side", "flat")
            if side not in ("long", "short"):
                continue
            opened = str(getattr(pos, "opened_at", "") or "")
            key = self._session_key_from_timestamp(opened)
            if key:
                used[str(sym)] = key
                used_bar[str(sym)] = used_bar.get(str(sym)) or "restored"

        # 已平仓但磁盘还记着开仓 K 线：同样占名额。
        last_bars = st.get("last_entry_bars") or {}
        if isinstance(last_bars, dict):
            for sym, bar_id in last_bars.items():
                if str(used.get(str(sym)) or ""):
                    continue
                key = self._session_key_from_timestamp(str(bar_id or ""))
                if key:
                    used[str(sym)] = key
                    used_bar[str(sym)] = str(bar_id)

    def _session_key_from_timestamp(self, raw: str) -> str:
        """从开仓时间或 K 线时间推日盘/夜盘名额键，格式与日内实体一致。

        名额键的日期用期货交易日 futures_trading_day：21:00 之后归入下一交易日，
        这样 21:00 与次日 00:30 的夜盘共用同一个键，重启后名额保持。
        """
        text = str(raw or "").strip()
        if not text:
            return ""
        try:
            stamp = pd.Timestamp(text)
        except Exception:  # noqa: BLE001
            return ""
        if stamp is None or pd.isna(stamp):
            return ""
        if stamp.tzinfo is not None:
            stamp = stamp.tz_localize(None)
        dt = stamp.to_pydatetime()
        clock = dt.time()
        day_open = dtime(9, 0)
        night_open = dtime(21, 0)
        if day_open <= clock < night_open:
            anchor = day_open
        else:
            # 包含 >=21:00 和 <09:00（跨零点的夜盘），都算夜盘。
            anchor = night_open
        fday = futures_trading_day(dt)
        return f"{fday.isoformat()} {anchor.strftime('%H:%M')}"

    def attach_ui_event_bus(self, bus: EventBus | None) -> None:
        """把常驻 order_filled / counter_update 转发到界面 EventBus（薄桥，不合并总线）。"""
        for name, handler in list(self._ui_bridge_handlers):
            try:
                self.events.unsubscribe(name, handler)
            except Exception:  # noqa: BLE001
                pass
        self._ui_bridge_handlers.clear()
        self._ui_events = bus
        if bus is None:
            return

        def _forward(event: Any) -> None:
            target = self._ui_events
            if target is None:
                return
            try:
                target.publish_safe(
                    str(getattr(event, "name", "") or ""),
                    dict(getattr(event, "data", None) or {}),
                    suppress_log=True,
                )
            except Exception:  # noqa: BLE001
                pass

        for name in ("order_filled", "counter_update"):
            self.events.subscribe(name, _forward)
            self._ui_bridge_handlers.append((name, _forward))

    def _reconcile_books(self) -> None:
        """
        启动时以信号账户为准对一次账（authority=book）。

        账本还没有成交记录（例如刚开新账期）时跳过，避免把磁盘里的真实持仓清掉。
        运行中以柜台为准，见 _apply_reconcile（authority=broker）。
        状态机说明：docs/系统评估升级/持仓权威状态机.md
        """
        from src.account.signal_book import load_book, open_position_rows
        from src.strategy.types import PositionState

        book = load_book(self.root)
        if book is None or not (book.get("trades") or []):
            logger.info("启动对账跳过：信号账户还没有成交记录 | authority=book")
            return

        derived = {row["symbol"]: row for row in open_position_rows(book)}
        positions = getattr(self.strategy, "positions", None)
        if positions is None:
            return

        before = snapshot_positions(self.strategy)
        changed = False
        for sym in sorted(set(positions) | set(derived)):
            current = positions.get(sym)
            cur_side = str(getattr(current, "side", "flat") or "flat") if current else "flat"
            cur_vol = int(getattr(current, "volume", 0) or 0) if current else 0
            want = derived.get(sym)
            if want is None:
                if cur_side in ("long", "short") and cur_vol > 0:
                    positions[sym] = PositionState(symbol=sym)
                    changed = True
                    logger.warning(
                        "启动对账：账本已无 {} 持仓，清掉程序里的 {} {} 手 | authority=book",
                        sym,
                        cur_side,
                        cur_vol,
                    )
                continue
            want_side = str(want["side"])
            want_vol = int(want["volume"])
            if cur_side == want_side and cur_vol == want_vol:
                continue
            stop = float(want.get("stop_price") or 0)
            if stop <= 0 and current is not None and cur_side == want_side:
                stop = float(
                    getattr(current, "trail_stop", 0)
                    or getattr(current, "initial_stop", 0)
                    or 0
                )
            if stop <= 0:
                logger.warning("启动对账：{} 账本开仓没有止损价，重建时先不设止损", sym)
            positions[sym] = PositionState(
                side=cast(Any, want_side),
                volume=want_vol,
                entry_price=float(want.get("entry_price") or 0),
                initial_stop=stop,
                trail_stop=stop,
                trail_armed=bool(stop > 0),
                symbol=sym,
                opened_at=str(want.get("opened_at") or ""),
            )
            changed = True
            logger.warning(
                "启动对账：{} 按账本校准为 {} {} 手 @{}",
                sym,
                want_side,
                want_vol,
                want.get("entry_price"),
            )

        # 风控净仓按策略持仓重建，避免两处再各记一套。
        self._rebuild_risk_positions()

        old_daily = self.risk.daily_pnl
        # 华泰熔断只认柜台；非华泰用账本已实现。统一走 DailyPnlAuthority。
        from src.account.daily_pnl_authority import apply_fuse, fuse_pnl

        if str(book.get("funding") or "") == "ctp":
            logger.info("柜台账当日盈亏跟柜台，不对账本改日亏（当前 {:.2f}）", old_daily)
        else:
            apply_fuse(self.risk, fuse_pnl(book), log=True)
        # 三层风控的 Layer 2/3 敞口%与 VaR 需要权益分母，对账后同步一次。
        mgr = getattr(self, "global_risk", None)
        if mgr is not None:
            try:
                sizer = getattr(self, "sizer", None)
                equity = float(
                    getattr(sizer, "capital", 0)
                    or (self.cfg.get("risk") or {}).get("capital")
                    or 0
                )
                if equity > 0:
                    mgr.update_equity(equity)
            except Exception as exc:  # noqa: BLE001 - 同步失败不阻断对账
                logger.warning("[GlobalRiskManager] 对账后权益同步失败（不阻断）: {}", exc)
        if changed:
            self._record_event(
                "ledger_reconcile",
                before=before,
                after=snapshot_positions(self.strategy),
            )
            try:
                from src.ops.alerts import emit_alert

                emit_alert(
                    "reconcile",
                    "启动对账发现程序持仓和账本不一致，已按账本校准",
                    level="warning",
                )
            except Exception:  # noqa: BLE001
                pass
        if changed or abs(self.risk.daily_pnl - old_daily) > 0.009:
            self._persist_state()


    def _ledger_rows(self) -> dict[str, dict[str, Any]]:
        """信号账户里还没平的仓，按小写品种做键。"""
        from src.account.signal_book import load_book, open_position_rows

        book = load_book(self.root)
        if book is None:
            return {}
        return {
            str(row.get("symbol") or "").strip().lower(): row
            for row in open_position_rows(book)
        }

    def _ledger_nets(self) -> dict[str, int]:
        """信号账户净持仓：多仓为正，空仓为负。"""
        nets: dict[str, int] = {}
        for key, row in self._ledger_rows().items():
            volume = int(row.get("volume") or 0)
            if volume <= 0:
                continue
            nets[key] = volume if str(row.get("side") or "") == "long" else -volume
        return nets

    def _reconcile_repair_enabled(self) -> bool:
        """配置里允许按对账结果自动修复持仓。默认允许。"""
        trade = self.cfg.get("trade") or {}
        ctp = (trade.get("ctp") or {}) if isinstance(trade, dict) else {}
        return bool((ctp or {}).get("reconcile_repair", True))

    def _call_reconcile(self, *, gateway_timeout: float | None = None) -> Any:
        """向柜台对一次账并取回最近报告。旧通道不支持 ledger 参数时退回单参调用。

        gateway_timeout 传给 ctp_trader.reconcile，控制柜台查询的等待上限（秒）。
        登录恢复场景不传（默认 20 秒）；scan 上下文传 5 秒，避免柜台慢时卡主循环。
        """
        try:
            try:
                self.trader.reconcile(
                    self._internal_nets(),
                    ledger=self._ledger_nets(),
                    gateway_timeout=gateway_timeout,
                )
            except TypeError:
                self.trader.reconcile(self._internal_nets(), gateway_timeout=gateway_timeout)
        except TypeError:
            self.trader.reconcile(self._internal_nets())
        return getattr(self.trader, "last_report", None)

    def _position_key(self, symbol: str) -> str:
        """策略持仓字典里和这个品种对应的键（大小写不敏感）。"""
        positions = getattr(self.strategy, "positions", {}) or {}
        return next(
            (name for name in positions if str(name).lower() == str(symbol).lower()),
            str(symbol),
        )

    def _install_position(
        self,
        symbol: str,
        net: int,
        entry_price: float,
        origin: str,
        *,
        stop_price: float = 0.0,
    ) -> None:
        """按净仓重建一个持仓。同方向旧仓的止损保留，方向变了就丢掉旧止损。"""
        from src.strategy.types import PositionState

        positions = getattr(self.strategy, "positions", None)
        if positions is None:
            return
        key = self._position_key(symbol)
        current = positions.get(key)
        lots = abs(int(net))
        if lots <= 0:
            positions[key] = PositionState(symbol=key)
            return
        side = "long" if int(net) > 0 else "short"
        initial = 0.0
        trail = 0.0
        opened_at = ""
        booked_symbol = key
        managed_only = False
        if current is not None:
            opened_at = str(getattr(current, "opened_at", "") or "")
            booked_symbol = str(getattr(current, "symbol", "") or key)
            same_side = str(getattr(current, "side", "flat") or "flat") == side
            if same_side:
                initial = float(getattr(current, "initial_stop", 0) or 0)
                trail = float(getattr(current, "trail_stop", 0) or 0)
                managed_only = bool(getattr(current, "managed_only", False))
            # 手数、方向、价格没变就不要再写一遍「对账校准」，也不换对象。
            if (
                same_side
                and int(getattr(current, "volume", 0) or 0) == lots
                and abs(float(getattr(current, "entry_price", 0) or 0) - float(entry_price or 0)) < 1e-9
                and str(getattr(current, "origin", "") or "") == str(origin or "")
            ):
                return
        if float(stop_price or 0) > 0:
            initial = float(stop_price)
            trail = float(stop_price)
        if trail <= 0:
            trail = initial
        if initial <= 0:
            initial = trail
        positions[key] = PositionState(
            side=cast(Any, side),
            volume=lots,
            entry_price=float(entry_price or 0),
            initial_stop=initial,
            trail_stop=trail,
            trail_armed=bool(trail > 0),
            symbol=booked_symbol,
            opened_at=opened_at,
            origin=origin,
            managed_only=managed_only,
        )
        logger.warning(
            "对账校准 {} 为 {} {} 手 @{}（来源 {}）", key, side, lots, entry_price, origin
        )

    def _reconcile_price(self, symbol: str, net: int) -> float:
        """重建仓位的均价：柜台开仓成本 → 旧仓开仓价 → 最新价。"""
        price = 0.0
        gateway = getattr(self.trader, "gateway", None)
        views = getattr(gateway, "positions", None) if gateway is not None else None
        view = None
        if isinstance(views, dict):
            view = views.get(symbol)
            if view is None:
                view = next(
                    (item for name, item in views.items() if str(name).lower() == symbol),
                    None,
                )
        if view is not None:
            multiplier = float(self.sizer.multiplier_for(symbol))
            if int(net) > 0:
                price = (
                    position_avg_price(view.long_open_cost, view.long_lots, multiplier) or 0.0
                )
            else:
                price = (
                    position_avg_price(view.short_open_cost, view.short_lots, multiplier) or 0.0
                )
        if price <= 0:
            pos = self._position_for(symbol)
            if pos is not None:
                price = float(getattr(pos, "entry_price", 0) or 0)
        if price <= 0:
            try:
                price = float(self.kline.latest_price(symbol) or 0)
            except Exception:  # noqa: BLE001
                price = 0.0
        return price

    def _rebuild_risk_positions(self) -> None:
        """风控净仓按策略持仓重建，避免两处各记一套。"""
        positions = getattr(self.strategy, "positions", {}) or {}
        self.risk.positions = {}
        self.risk.current_position = 0
        for sym, pos in positions.items():
            side = getattr(pos, "side", "flat")
            vol = int(getattr(pos, "volume", 0) or 0)
            if side == "long":
                self.risk.positions[str(sym)] = vol
                self.risk.current_position += vol
            elif side == "short":
                self.risk.positions[str(sym)] = -vol
                self.risk.current_position -= vol

    def _safe_event(self, event: str, **kwargs: Any) -> None:
        """写事件日志失败也不能拖垮对账流程。"""
        try:
            self._record_event(event, **kwargs)
        except Exception as exc:  # noqa: BLE001
            logger.warning("事件 {} 写入失败: {}", event, exc)

    def _reconcile_alert(self, kind: str, message: str, level: str = "warning") -> None:
        """对账告警；告警通道异常时只写日志。"""
        self._reconcile_alerted = True
        try:
            from src.ops.alerts import emit_alert

            emit_alert(kind, message, level=level, root=self.root)
        except Exception as exc:  # noqa: BLE001
            logger.warning("对账告警 {} 发送失败: {}", kind, exc)

    def _apply_reconcile(self, report: Any, phase: str) -> None:
        """
        按一次三方对账结果修复程序内存（authority=broker）。

        phase: startup（启动/刚连上柜台）或 runtime（每轮扫描）。
        柜台没查成就只告警、不动内存；幽灵仓在 runtime 要连续两轮确认才补记平仓；
        启动阶段一出即纠。补记优先用 CTP 成交价，避免永久停开新仓。
        状态机说明：docs/系统评估升级/持仓权威状态机.md
        """
        if report is None:
            return
        ctx = getattr(self, "_own_fill_context", None)

        def _fill_ctx(name: str) -> tuple[bool, str]:
            if not callable(ctx):
                return False, "open"
            try:
                return ctx(name)
            except Exception:  # noqa: BLE001
                return False, "open"

        state = report.to_dict()
        state["phase"] = phase
        state["authority"] = "broker" if report.queried else "unavailable"
        self._reconcile_state = state
        if not report.queried:
            if phase != "startup" and bool(getattr(self, "logged_in", False)):
                # 已连上柜台却查不到持仓，才是真异常；启动阶段还没登录完成
                # 属于正常过程，只记日志，别在重启后留一条吓人的告警。
                self._reconcile_alert("reconcile_unavailable", "柜台对账未完成，本轮不修复持仓")
            else:
                logger.info(
                    "柜台对账暂不可用（{}），本轮不修复持仓 | authority=unavailable",
                    phase,
                )
            self._safe_event("reconcile_unavailable", phase=phase, diffs=list(report.diffs))
            return

        manual = getattr(self, "_manual_holdings", None) or {}
        real_unclaimed: list[str] = []
        for name in report.unclaimed:
            if str(name).strip().lower() in manual:
                continue
            fresh, kind = _fill_ctx(name)
            if fresh:
                continue
            real_unclaimed.append(name)
        real_phantom: list[str] = []
        for name in report.phantom:
            if str(name).strip().lower() in manual:
                continue
            fresh, _kind = _fill_ctx(name)
            if fresh:
                continue
            real_phantom.append(name)
        stale_names = {
            str(name).strip().lower()
            for name in list(report.unclaimed) + list(report.phantom)
            if _fill_ctx(name)[0]
        }
        state["unclaimed"] = list(real_unclaimed)
        state["phantom"] = list(real_phantom)
        if stale_names:
            state["diffs"] = [
                str(item)
                for item in (state.get("diffs") or [])
                if not any(token in str(item).lower() for token in stale_names)
            ]
        if not real_unclaimed and not real_phantom and not state.get("diffs"):
            state["ok"] = True
        self._reconcile_state = state
        if real_unclaimed:
            self._reconcile_alert(
                "position_unclaimed", "柜台有未认领持仓：" + "、".join(real_unclaimed)
            )
        if real_phantom:
            self._reconcile_alert(
                "position_phantom", "账本有、柜台无的持仓：" + "、".join(real_phantom)
            )
        if report.diffs:
            noisy = False
            for name in report.unclaimed + list(report.phantom):
                fresh, _kind = _fill_ctx(name)
                if fresh:
                    noisy = True
                    break
            if not noisy:
                self._reconcile_alert("reconcile_mismatch", "；".join(report.diffs))

        ok_now = (
            bool(report.queried)
            and not real_unclaimed
            and not real_phantom
            and not state.get("diffs")
        )
        if ok_now and getattr(self, "_reconcile_alerted", False):
            # 之前报过对账异常，现在已经完全对上：补一条恢复记录，
            # 别让「缺持仓/未完成」一直挂在最近告警里。
            self._reconcile_alerted = False
            try:
                from src.ops.alerts import emit_recovery

                emit_recovery("reconcile_ok", "柜台对账已恢复：持仓与资金一致", root=self.root)
            except Exception as exc:  # noqa: BLE001
                logger.debug("对账恢复记录写入失败: {}", exc)

        # 幽灵仓确认：启动阶段一出即纠；运行中连续两轮才补记，避免柜台查询抖动误平。
        # 启动阶段(phase=startup)查询未完成时不进入这里。
        phantom_now = {str(name).strip().lower() for name in real_phantom}
        for name in list(self._phantom_rounds):
            if name not in phantom_now:
                self._phantom_rounds.pop(name, None)
        confirmed: set[str] = set()
        for name in phantom_now:
            if phase == "startup":
                self._phantom_rounds[name] = 2
                confirmed.add(name)
                continue
            rounds = int(self._phantom_rounds.get(name, 0) or 0) + 1
            self._phantom_rounds[name] = rounds
            if rounds >= 2:
                confirmed.add(name)

        if not self._reconcile_repair_enabled():
            self._persist_state()
            return

        broker = {str(k).lower(): int(v or 0) for k, v in (report.broker or {}).items()}
        ledger = {str(k).lower(): int(v or 0) for k, v in (report.ledger or {}).items()}
        memory = {str(k).lower(): int(v or 0) for k, v in (report.memory or {}).items()}
        rows = self._ledger_rows()
        from src.strategy.types import PositionState

        positions = getattr(self.strategy, "positions", None)
        manual = getattr(self, "_manual_holdings", None) or {}
        repaired_phantoms: list[str] = []
        for key in sorted(set(broker) | set(ledger) | set(memory)):
            if key in manual:
                # 不接管的仓只记账：不安装策略仓、不自动补平，等用户自己处理。
                if int(broker.get(key, 0)) == 0 and int(ledger.get(key, 0)) == 0:
                    manual.pop(key, None)
                    self._frozen_symbols.discard(key)
                continue
            at_broker = int(broker.get(key, 0))
            at_ledger = int(ledger.get(key, 0))
            at_memory = int(memory.get(key, 0))
            if at_broker != 0 and at_ledger == 0:
                fresh, kind = _fill_ctx(key)
                if fresh and kind == "close":
                    # 刚平仓：账本已是 0，柜台查询还停在旧仓。不能当成未认领再开回来。
                    logger.info("{} 刚平仓，柜台持仓可能还没刷新，本轮不认领、不冻结", key)
                    continue
                if fresh:
                    # 刚开仓：柜台已有仓、账本还是 0。按柜台补进账本，不要冻结等人。
                    self._install_position(
                        key, at_broker, self._reconcile_price(key, at_broker), "broker"
                    )
                    adopt = getattr(self, "adopt_broker_position", None)
                    if callable(adopt):
                        try:
                            ok, msg = adopt(key)
                            logger.info("{} 刚开仓，已按柜台持仓自动认领：{}", key, msg)
                        except Exception as exc:  # noqa: BLE001
                            logger.warning("{} 自动认领失败：{}", key, exc)
                    self._frozen_symbols.discard(key)
                    continue
                # 柜台有、账本没有：补进内存并冻结，等人工认领。
                self._install_position(key, at_broker, self._reconcile_price(key, at_broker), "broker")
                self._frozen_symbols.add(key)
            elif at_broker == 0 and at_ledger != 0 and key in confirmed:
                # 账本有、柜台没有：柜台为空才是真相。优先吃 CTP 成交回报；
                # 回报迟迟不来时必须自愈——补记平仓对齐账本，否则会永久停开新仓。
                # 价格优先级在 _book_external_close：CTP 成交价 → 行情 → 开仓价。
                if at_memory == 0:
                    row = rows.get(key) or {}
                    side = str(row.get("side") or ("long" if at_ledger > 0 else "short"))
                    volume = int(row.get("volume") or abs(at_ledger))
                    net = volume if side == "long" else -volume
                    price = float(row.get("entry_price") or 0) or self._reconcile_price(key, net)
                    if price > 0 and net != 0:
                        self._install_position(
                            key,
                            net,
                            price,
                            "ledger",
                            stop_price=float(row.get("stop_price") or 0),
                        )
                book_close = getattr(self, "_book_external_close", None)
                booked_ok = False
                if callable(book_close):
                    try:
                        booked_ok = bool(
                            book_close(key, "对账确认柜台无持仓，补记平仓")
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("{} 幽灵仓补记平仓失败: {}", key, exc)
                        booked_ok = False
                if booked_ok:
                    logger.warning(
                        "{} 幽灵仓已自愈：账本曾有 {} 手、柜台空，已补记平仓并对齐",
                        key,
                        at_ledger,
                    )
                    repaired_phantoms.append(key)
                    self._frozen_symbols.discard(key)
                    self._phantom_rounds.pop(key, None)
                    self._safe_event(
                        "reconcile_phantom_booked",
                        symbol=key,
                        ledger=at_ledger,
                        note="柜台空仓，已补记平仓",
                    )
                else:
                    logger.warning(
                        "{} 幽灵仓: 账本有 {} 手、柜台空；暂无平仓价，本轮不改账本",
                        key,
                        at_ledger,
                    )
                    self._safe_event(
                        "reconcile_phantom_no_price",
                        symbol=key,
                        ledger=at_ledger,
                    )
            elif at_broker != 0 and at_ledger != 0 and at_broker != at_ledger:
                # 柜台和账本各说各话：内存对齐柜台，不冻结（等人工核对账本）。
                self._install_position(key, at_broker, self._reconcile_price(key, at_broker), "broker")
            elif at_broker == 0 and at_ledger == 0:
                if at_memory != 0 and positions is not None:
                    booked = self._position_key(key)
                    positions[booked] = PositionState(symbol=booked)
                self._frozen_symbols.discard(key)
            elif at_broker == at_ledger and at_broker != 0 and at_memory != at_ledger:
                # 柜台和账本一致，只是内存不同：按账本行重建。
                row = rows.get(key) or {}
                side = str(row.get("side") or ("long" if at_ledger > 0 else "short"))
                volume = int(row.get("volume") or abs(at_ledger))
                net = volume if side == "long" else -volume
                price = float(row.get("entry_price") or 0) or self._reconcile_price(key, net)
                self._install_position(
                    key, net, price, "ledger", stop_price=float(row.get("stop_price") or 0)
                )

        self._rebuild_risk_positions()
        self._persist_state()
        # 幽灵仓补记成功后，本轮 reconcile() 里记下的「持仓对不上」要立刻放开，
        # 否则同一轮扫描仍会 blocks_new_opens，要等到下一轮对账才恢复。
        remaining_phantom = {
            name for name in phantom_now if name not in repaired_phantoms
        }
        if repaired_phantoms and not real_unclaimed and not remaining_phantom:
            trader = getattr(self, "trader", None)
            if trader is not None and hasattr(trader, "_books_match"):
                trader._books_match = True
                trader._last_note = (
                    "持仓一致（幽灵仓已补记平仓："
                    + "、".join(repaired_phantoms)
                    + "）"
                )
            state["ok"] = True
            state["phantom"] = []
            state["diffs"] = [
                item
                for item in (state.get("diffs") or [])
                if not any(token in str(item).lower() for token in repaired_phantoms)
            ]
            self._reconcile_state = state
            if getattr(self, "_reconcile_alerted", False):
                self._reconcile_alerted = False
                try:
                    from src.ops.alerts import emit_recovery

                    emit_recovery(
                        "reconcile_ok",
                        "柜台对账已恢复：幽灵仓已补记平仓",
                        root=self.root,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("对账恢复记录写入失败: {}", exc)
        self._safe_event("reconcile_applied", phase=phase, ok=bool(report.ok))

    def _reconcile_broker_at_startup(self) -> None:
        """启动时先和柜台对一次账；柜台还没登录就推迟到登录完成后再做。"""
        if not self.trader_capabilities.can_query_positions or self.cfg.get("dry_run", True):
            return
        if not hasattr(self.trader, "reconcile"):
            return
        session = getattr(getattr(self.trader, "gateway", None), "session", None)
        if session is not None and not getattr(session, "ready", False):
            self._startup_reconcile_pending = True
            logger.info("柜台还没登录，启动对账推迟到登录完成后再做")
            return
        # 先拉今天成交（含夜盘、登录前外部终端单），真实回报优先入账；
        # 再对账。仍有幽灵仓时才补记平仓，避免虚构成交盖住真实平仓价。
        self._pull_trade_history()
        self._apply_reconcile(self._call_reconcile(), phase="startup")
        # CTP 有时要几秒才把回调收齐：延迟再拉一次，并再对一次账自愈。
        self._schedule_delayed_trade_pull(delay=8.0)
        self._startup_reconcile_pending = False

    def _schedule_delayed_trade_pull(self, delay: float = 8.0) -> None:
        """延迟再拉一次成交历史，兜底 CTP 回调慢的情况。"""
        try:
            import threading

            def _pull() -> None:
                try:
                    import time
                    time.sleep(delay)
                    self._pull_trade_history()
                    # 延迟拉成交后再对一次：真实回报已入账的幽灵仓会消失；
                    # 仍对不上的走补记平仓自愈，放开停开新仓。
                    if hasattr(self, "_call_reconcile") and hasattr(self, "_apply_reconcile"):
                        self._apply_reconcile(
                            self._call_reconcile(gateway_timeout=5.0),
                            phase="startup",
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("延迟拉成交历史异常: {}", exc)

            threading.Thread(target=_pull, daemon=True, name="delayed-trade-pull").start()
            logger.info("{} 秒后延迟再拉一次成交历史", delay)
        except Exception as exc:  # noqa: BLE001
            logger.warning("启动延迟拉取线程失败: {}", exc)

    def _pull_trade_history(self) -> None:
        """启动对账后拉一遍今日全部成交（含夜盘），确保外部终端的单也进账本。"""
        gateway = getattr(getattr(self, "trader", None), "gateway", None)
        if gateway is None or not hasattr(gateway, "query_trade_history"):
            return
        try:
            before = len(getattr(gateway, "trades", []) or [])
            ok, rows = gateway.query_trade_history()
            after = len(rows)
            if ok:
                # query_trade_history 内部会对每条 trade 调 on_trade → 完整记账链路
                # 已记过的靠 outbox + fill_key 去重跳过，不会重复写账本
                logger.info(
                    "拉成交历史: 查询前 gateway.trades={}, 查询后={}, "
                    "已通过 on_trade 入账",
                    before, after,
                )
            else:
                logger.warning("拉成交历史超时或失败")
        except Exception as exc:  # noqa: BLE001
            logger.warning("拉成交历史异常: {}", exc)

    def _perf_snapshot(self) -> dict[str, Any]:
        """长稳采样用的轻量内存指标；取不到时留空，不影响运行态落盘。"""
        try:
            from src.data.kline import fetch_cache_info

            cache = fetch_cache_info()
        except Exception:  # noqa: BLE001 - 采样辅助信息不能影响主流程
            cache = {}
        positions = snapshot_positions(getattr(self, "strategy", None))
        return {
            "fetch_cache_entries": cache.get("entries"),
            "fetch_cache_mb": round(float(cache.get("bytes") or 0) / (1024 * 1024), 2),
            "positions_count": len(positions),
        }

    def _persist_state(self) -> None:
        """把关键运行态写盘。"""
        save_risk = getattr(self.risk, "save_state", None)
        if callable(save_risk):
            try:
                save_risk(self.trading_day)
            except Exception as exc:  # noqa: BLE001
                # 新状态端口故障时仍保留旧 bot_state，升级/回退都有恢复依据。
                logger.warning("风控状态保存失败，继续写旧运行状态: {}", exc)
        save_state(
            self.state_path,
            {
                "run_id": self.run_id,
                "started_at": self.started_at,
                "pid": os.getpid(),
                "trading_day": self.trading_day,
                "daily_pnl": self.risk.daily_pnl,
                "orders_today": self.risk.orders_today,
                "open_orders_today": self.risk.open_orders_today,
                "halted": self.risk.halted,
                "halt_reason": self.risk.halt_reason,
                "halt_kind": self.risk.halt_kind,
                "positions": snapshot_positions(self.strategy),
                "last_entry_bars": self.strategy.get_last_entry_bars(),
                "used_sessions": dict(getattr(self.strategy, "_used_session", {}) or {}),
                "used_bars": dict(getattr(self.strategy, "_used_bar", {}) or {}),
                "heartbeat_at": self.heartbeat_at,
                "last_scan_at": self.last_scan_at,
                "last_error": self.last_error,
                "symbols": self.symbols,
                "dry_run": bool(self.cfg.get("dry_run", True)),
                "executor": str((self.cfg.get("trade") or {}).get("executor", "")),
                "reconcile": dict(self._reconcile_state or {}),
                "frozen_symbols": sorted(self._frozen_symbols),
                "manual_holdings": dict(self._manual_holdings or {}),
                "protective": str(getattr(self, "_protective_state", "none")),
                "unprotected": self._unprotected_flag_path().exists(),
                "perf": self._perf_snapshot(),
            },
        )

    def _rollover_trading_day(self) -> bool:
        """
        常驻运行跨交易日时清零日内计数。

        夜盘 21:00 就是下一个交易日的开始，不是等到零点。挂机过夜时 daily_pnl、
        开仓次数、熔断会一直沿用上一个交易日，第二天可能一开盘就拒绝开仓。
        持仓和账本不动：跨日夜的单子、开仓价、止损都保留。
        只往前推进：周末顺延后候选日期可能没有变化，或系统时间被往回拨，都不重复清零。
        """
        candidate = futures_trading_day()
        try:
            current = date.fromisoformat(str(self.trading_day)[:10])
        except ValueError:
            current = None
        if current is not None and candidate <= current:
            return False
        today = str(candidate)
        old = self.trading_day
        old_pnl = float(self.risk.daily_pnl or 0)
        self.trading_day = today

        # ── 三层风控（61.4）日切 ────────────────────────────
        # GRM 清腿计数 / VaR；bot.risk（RiskService/Guardian）仍要清零。
        # 以前有 GRM 就跳过 bot.risk，结果日切日志写了「已清零」，
        # 界面和落盘里的 daily_pnl 还留着昨天的数，第二天一开盘像已亏过。
        mgr = getattr(self, "global_risk", None)
        if mgr is not None:
            try:
                mgr.reset_daily()
                mgr.record_daily_pnl(str(old)[:10], old_pnl)
                logger.info(
                    "[GlobalRiskManager] 日切完成，昨日盈亏 {:+.2f} 已计入 VaR 样本",
                    old_pnl,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("[GlobalRiskManager] 日切失败（不阻断）: {}", exc)
        self.risk.daily_pnl = 0.0
        self.risk.orders_today = 0
        self.risk.open_orders_today = 0
        # 只解除「日亏」熔断；崩溃、遗留委托、对账不符必须人工核对。
        self.risk.clear_halt("daily_loss")
        self.risk.last_order_ts = 0.0
        self.risk.last_open_ts = 0.0
        # 隔夜持仓不归零，只把切换时的仓位留一份记录，方便第二天对账。
        carried = snapshot_positions(self.strategy)
        held_text = format_position_text(carried)
        logger.info(
            "交易日切换 {} → {}，已清零当日盈亏、下单次数；"
            "昨日盈亏 {:+.2f}，隔夜持仓保留: {}",
            old,
            today,
            old_pnl,
            held_text,
        )
        self._record_event(
            "day_rollover",
            old_day=old,
            new_day=today,
            daily_pnl_before=old_pnl,
            positions=carried,
        )
        # 新交易日先复查上次点击后是否留下未完成委托，有就继续熔断。
        self._check_pending_intent()
        self._persist_state()
        return True


    def _dynamic_status_text(self) -> str:
        """运行台动态减仓一行。算不出波动时只看连亏。"""
        from src.risk.dynamic import (
            DynamicExposure,
            atr_ratio,
            describe_status,
            live_equity_and_peak_or_error,
        )

        dyn = DynamicExposure.from_config(self.cfg)
        bars = next(iter(self._last_signal_bars.values()), None) if self._last_signal_bars else None
        ratio = atr_ratio(bars, period=dyn.atr_period, lookback=dyn.atr_lookback) if bars is not None else None
        equity, peak, _ = live_equity_and_peak_or_error(self.root)
        return describe_status(
            self.cfg,
            ratio=ratio,
            last_note=str(getattr(self, "_dynamic_note", "") or ""),
            equity=equity,
            peak=peak,
        )

    def _record_event_throttled(
        self, event: str, key: str, *, cooldown_sec: float = 600.0, **kwargs: Any
    ) -> None:
        """持续异常只按间隔写关键事件，完整行情延迟另走 market_health.jsonl。"""
        now = time.monotonic()
        stamps = getattr(self, "_throttled_event_at", None)
        if stamps is None:
            stamps = {}
            self._throttled_event_at = stamps
        if now - float(stamps.get(key, float("-inf"))) < cooldown_sec:
            return
        stamps[key] = now
        self._record_event(event, **kwargs)

    def _capture_market_health(
        self,
        symbol: str,
        period: str,
        bars: Any = None,
        *,
        error: str = "",
    ) -> dict[str, Any]:
        """从 K 线 attrs 或 Provider 取健康记录；测试替身没有 attrs 时也保留基本年龄。"""
        raw = getattr(bars, "attrs", {}).get("market_health", {}) if bars is not None else {}
        health = dict(raw) if isinstance(raw, dict) else {}
        if not health:
            getter = getattr(self.kline, "get_market_health", None)
            if callable(getter):
                try:
                    stored = getter(symbol, str(period))
                    if isinstance(stored, dict):
                        health = dict(stored)
                except Exception:  # noqa: BLE001
                    pass
        age = bars_age_minutes(bars, symbol=symbol, period=str(period))
        stale_limit = stale_after_minutes(str(period), self.max_stale_minutes)
        health.setdefault("symbol", symbol)
        health.setdefault("period", str(period))
        health.setdefault("source", str(getattr(self.kline, "source", "") or ""))
        health.setdefault("fetch_started_at", "")
        health.setdefault(
            "received_at", datetime.now().astimezone().isoformat(timespec="milliseconds")
        )
        health.setdefault("download_ms", None)
        health.setdefault("latest_bar_time", str(bars.index[-1]) if bars is not None and len(bars) else "")
        health.setdefault("latest_bar_age_minutes", None if age is None else round(age, 3))
        health.setdefault("stale_limit_minutes", stale_limit)
        health.setdefault("from_cache", False)
        health.setdefault("synthetic", health.get("source") == "demo")
        health.setdefault("error", "")
        health.setdefault(
            "stale", bool(age is None or age > stale_limit) if bars is not None else True
        )
        health.setdefault("status", "stale" if health["stale"] else "ok")
        if error:
            health.update({"status": "error", "error": str(error), "stale": True})
        return health

    def _store_market_health(
        self, health: dict[str, Any], *, persist: bool = True
    ) -> None:
        """
        更新内存里的行情健康表；默认再写 jsonl，异常时节流记事件/告警。

        persist=False：只给界面立刻看到状态（拉到 K 线后马上调），
        等评估结束再 persist=True 写完整证据，避免同一轮重复告警。
        """
        symbol = str(health.get("symbol") or "")
        period = str(health.get("period") or "")
        key = f"{symbol.strip().lower()}|{period}"
        rows = getattr(self, "_market_health", None)
        if rows is None:
            rows = {}
            self._market_health = rows
        rows[key] = dict(health)
        if not persist:
            return
        try:
            path = getattr(self, "market_health_log", None)
            if path is None:
                from src.utils.workspace_paths import WorkspacePaths

                paths = getattr(self, "paths", None) or WorkspacePaths.from_root(self.root)
                path = paths.market_health
                self.market_health_log = path
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size >= EVENT_LOG_MAX_BYTES:
                backup = path.with_name(path.name + ".1")
                backup.unlink(missing_ok=True)
                path.replace(backup)
            row = {
                "ts": datetime.now().isoformat(timespec="milliseconds"),
                "run_id": self.run_id,
                **health,
            }
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
        except OSError as exc:
            logger.warning("写行情健康日志失败（不影响平仓保护）: {}", exc)

        issue = str(health.get("issue") or "")
        status = str(health.get("status") or "")
        if not issue and status == "ok" and not health.get("synthetic"):
            return
        event_key = f"market_health|{key}|{issue or status}"
        age = health.get("signal_bar_age_minutes", health.get("latest_bar_age_minutes"))
        age_text = "未知" if age is None else f"{float(age):.1f}分钟"
        message = (
            f"{symbol} {period} 行情异常：{issue or status}；来源 {health.get('source') or '未知'}；"
            f"K线 {health.get('signal_bar_time') or health.get('latest_bar_time') or '未知'}；"
            f"年龄 {age_text}；下载 {health.get('download_ms') or 0}ms"
        )
        if health.get("error"):
            message += f"；{health['error']}"
        before = dict(getattr(self, "_throttled_event_at", {}) or {})
        self._record_event_throttled(
            "market_health_warning", event_key, market_health=dict(health), message=message
        )
        after = getattr(self, "_throttled_event_at", {})
        if after.get(event_key) == before.get(event_key):
            return
        try:
            from src.ops.alerts import emit_alert

            emit_alert("market_health", message, level="warning", root=self.root)
        except Exception as exc:  # noqa: BLE001
            logger.debug("行情告警写入失败: {}", exc)

    def _ctp_card_fields(self) -> dict[str, Any]:
        """
        顶部「执行通道」卡片要用的柜台状态。

        交易台和常驻看同一套：session 已就绪，并且本轮 logged_in 为真，才算连上。
        午休也可以已登录；卡片不能因为本轮没扫描就写成未连接。
        """
        # 不是柜台通道时卡片不走 CTP 文案，这里仍给空字段，避免界面缺键。
        if not self.trader_capabilities.orders_via_broker:
            return {
                "ctp_ready": False,
                "ctp_user": "",
                "ctp_kind": "",
                "ctp_error": "",
            }
        gateway = getattr(self.trader, "gateway", None)
        session = getattr(gateway, "session", None)
        settings = getattr(gateway, "settings", None) or getattr(self.trader, "settings", None)
        ready = bool(getattr(session, "ready", False)) and bool(self.logged_in)
        return {
            "ctp_ready": ready,
            "ctp_user": str(getattr(settings, "user_id", "") or ""),
            "ctp_kind": str(getattr(settings, "account_kind", "") or ""),
            "ctp_error": str(
                getattr(session, "last_error", "")
                or getattr(self, "_ctp_last_error", "")
                or ""
            ),
        }

    def _journal_signal(self, decision: StrategyDecision, bar_time: str) -> str:
        """非 HOLD 决策落 signals + 审计，并让后续报单/成交复用同一个 trace_id。"""
        trace_id = str((decision.meta or {}).get("trace_id") or "") or new_trace_id()
        set_trace_id(trace_id)
        decision.meta = {**(decision.meta or {}), "trace_id": trace_id}
        strategy_id = str(
            getattr(self.strategy, "name", "") or type(self.strategy).__name__
        )
        account_id = str(getattr(self, "account_id", "") or "")
        price = float(decision.entry_price or 0)
        try:
            score = float((decision.meta or {}).get("score") or 0)
        except (TypeError, ValueError):
            score = 0.0
        journal.record_signal(
            trace_id=trace_id,
            account_id=account_id,
            strategy_id=strategy_id,
            symbol=decision.symbol,
            bar_time=str(bar_time or ""),
            action=decision.action.value,
            price=price,
            score=score,
            reason=str(decision.reason or ""),
            payload={"stop_price": decision.stop_price},
            root=self.cfg.get("_project_root"),
        )
        journal.record_audit(
            "signal_generated",
            trace_id=trace_id,
            account_id=account_id,
            strategy_id=strategy_id,
            symbol=decision.symbol,
            message=str(decision.reason or ""),
            payload={"bar_time": str(bar_time or ""), "price": price},
            root=self.cfg.get("_project_root"),
        )
        # P2：类型化信号事件。账本/审计已经同步写完，这里只通知旁路订阅者，
        # 订阅者出问题不能反过来影响交易决定。
        try:
            self.events.publish(
                SIGNAL,
                {
                    "trace_id": trace_id,
                    "account_id": account_id,
                    "strategy_id": strategy_id,
                    "symbol": decision.symbol,
                    "bar_time": str(bar_time or ""),
                    "action": decision.action.value,
                    "price": price,
                    "score": score,
                    "reason": str(decision.reason or ""),
                    "stop_price": decision.stop_price,
                },
            )
        except Exception as exc:  # noqa: BLE001 - 旁路订阅失败不能改交易结果
            logger.warning("SIGNAL 事件订阅者异常，已忽略: {}", exc)
        return trace_id

    def _leg_cfg_for(self, symbol: str | None) -> dict[str, Any]:
        """这条腿自己的配置。没有就退回全账户配置。

        参数允许空：和风控那一层的同名方法对齐，空合约也退回全账户，不返回空。
        """
        name = str(symbol or "").strip()
        boxes = getattr(self, "_leg_cfgs", {}) or {}
        leg_cfg = None
        if name:
            leg_cfg = boxes.get(name) or boxes.get(name.lower())
            if leg_cfg is None:
                for key, value in boxes.items():
                    if str(key).lower() == name.lower():
                        leg_cfg = value
                        break
        if not isinstance(leg_cfg, dict):
            leg_cfg = self.cfg if isinstance(getattr(self, "cfg", None), dict) else {}
        return leg_cfg

    @staticmethod
    def _strategy_box(leg_cfg: dict[str, Any]) -> dict[str, Any]:
        """取出这条腿的 strategy 小节。不是字典时当成空，避免后面取键报错。"""
        raw = leg_cfg.get("strategy")
        return raw if isinstance(raw, dict) else {}

    def _apply_leg_overlays(
        self,
        symbol: str,
        decision: StrategyDecision,
        bars: Any,
        forming: Any,
        pos: Any,
    ) -> StrategyDecision:
        """只补方向记录，并按需把止损收到成本价。开仓过滤不在这里做。

        过滤要等手数和风控算完再拦，否则会在还不知道能不能开的时候先把信号掐掉，
        或者收盘快速下单那条路根本走不到这里，等于过滤器被放行。
        """
        from src.strategy.entry_filters import apply_after_signal, bar_high_low

        leg_cfg = self._leg_cfg_for(symbol)
        st = self._strategy_box(leg_cfg)
        extreme = forming if forming is not None and len(forming) else bars
        high, low = bar_high_low(extreme)
        return apply_after_signal(
            decision,
            bars,
            engine=str(st.get("engine") or ""),
            filters=None,
            pos=pos,
            high=high,
            low=low,
            breakeven=bool(st.get("breakeven_enabled")),
            breakeven_r=float(st.get("breakeven_r") or 1.0),
        )

    def _screen_open(self, decision: StrategyDecision, bars: Any = None) -> StrategyDecision:
        """开仓闸门：先按头寸和账户风险算出手数，通过之后才用信号过滤器拦。

        手数为 0 或过滤器不让开，都改成观望，也不会在这里平掉旧仓。
        日亏、未完成委托仍在真正发单前检查一次。
        均线波段自己已经做过的那些闸门，这里不再做第二次。
        """
        if decision.action not in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN):
            return decision
        if (decision.meta or {}).get("open_screened"):
            return decision
        from src.strategy.entry_filters import apply_entry_filters

        symbol = decision.symbol
        pos = self._position_for(symbol) if hasattr(self, "_position_for") else None
        want = "long" if decision.action == StrategyAction.BUY_OPEN else "short"
        release = ""
        if (
            (decision.meta or {}).get("reverse")
            and pos is not None
            and str(getattr(pos, "side", "flat") or "flat") not in {"flat", want}
        ):
            release = symbol
        vol, note = self._size_open(decision, release_symbol=release)
        meta = dict(decision.meta or {})
        meta.setdefault("side", want)
        if int(vol or 0) <= 0:
            meta["open_screened"] = True
            meta["size_block"] = True
            logger.info("{} 手数没有通过，不开仓：{}", symbol, note)
            self._remember_open_refusal(
                symbol,
                note or "手数为 0，不开仓",
                str((decision.meta or {}).get("bar_id") or ""),
            )
            blocked = StrategyDecision(
                StrategyAction.HOLD,
                symbol,
                note or "手数为 0，不开仓",
                stop_price=decision.stop_price,
                entry_price=decision.entry_price,
                meta=meta,
            )
            releaser = getattr(self, "_release_signal_mark", None)
            if callable(releaser):
                releaser(blocked)
            return blocked
        # 日亏、未完成委托这些发单检查留在真正下单前做一次。
        # 放在这里会在反手平仓之前先记账，同一笔风险可能被记两次，或者平仓单还在路上就放行新开仓。
        leg_cfg = self._leg_cfg_for(symbol)
        st = self._strategy_box(leg_cfg)
        screened = apply_entry_filters(
            decision,
            bars,
            st.get("entry_filters"),
            engine=str(st.get("engine") or ""),
            cfg=leg_cfg,
            when=datetime.now().astimezone(),
            timeframe=str(st.get("timeframe") or ""),
        )
        if screened.action != decision.action:
            kept = dict(screened.meta or {})
            kept["open_screened"] = True
            screened.meta = kept
            logger.info("{} 信号过滤器拦住开仓：{}", symbol, screened.reason)
            self._remember_open_refusal(
                symbol,
                str(screened.reason or "信号过滤器拦住开仓"),
                str((decision.meta or {}).get("bar_id") or ""),
            )
            releaser = getattr(self, "_release_signal_mark", None)
            if callable(releaser):
                releaser(screened)
            return screened
        kept = dict(screened.meta or {})
        kept["open_screened"] = True
        kept["screened_volume"] = int(vol)
        kept["screened_note"] = note
        kept.setdefault("side", want)
        screened.meta = kept
        return screened

    def _remember_open_refusal(self, symbol: str, reason: str, *bar_ids: str) -> None:
        """记下这根 K 线没开成的原因。

        策略在打出开仓时就会把这根记成「已经处理过」，用来防止同一根每 5 秒下一单。
        后面的跳空、滑点、乖离若把单子退回，这个记号还在，再扫就只剩那句话。
        这里把真正的原因按合约和 K 线时间存下来，下一轮解说可以接上。
        """
        text = " ".join(str(reason or "").split())
        key = str(symbol or "").strip().lower()
        if not text or not key:
            return
        book = getattr(self, "_why_not_open", None)
        if not isinstance(book, dict):
            book = {}
            self._why_not_open = book
        ids = [str(item or "").strip() for item in bar_ids]
        ids = [item for item in ids if item]
        if not ids:
            ids = [""]
        for bar_id in ids:
            book[(key, bar_id)] = text

    def _why_not_open_text(self, symbol: str, *bar_ids: str) -> str:
        """取出这根 K 线上次没开成的原因。对不上这根的时间就当没有。"""
        book = getattr(self, "_why_not_open", None)
        if not isinstance(book, dict):
            return ""
        key = str(symbol or "").strip().lower()
        for bar_id in bar_ids:
            found = book.get((key, str(bar_id or "").strip()))
            if found:
                return str(found)
        return ""

    def _explain_if_already_processed(
        self,
        symbol: str,
        decision: StrategyDecision,
        bar_label: str,
    ) -> StrategyDecision:
        """「已经处理过」本身不是拒绝理由。有上次的原因就写进这轮结论。"""
        reason = str(getattr(decision, "reason", "") or "")
        if "已经处理过" not in reason:
            return decision
        meta_bar = str((getattr(decision, "meta", None) or {}).get("bar_id") or "")
        why = self._why_not_open_text(symbol, bar_label, meta_bar)
        if not why or why in reason:
            return decision
        seen = getattr(self, "_why_not_open_warned", None)
        if not isinstance(seen, set):
            seen = set()
            self._why_not_open_warned = seen
        token = (str(symbol).strip().lower(), str(bar_label or meta_bar), why)
        if token not in seen:
            seen.add(token)
            logger.warning("{} 这根不再重复开仓 | {}", symbol, why)
        return StrategyDecision(
            decision.action,
            symbol,
            f"{reason}｜不开仓原因：{why}",
            stop_price=decision.stop_price,
            entry_price=decision.entry_price,
            trigger_price=decision.trigger_price,
            meta=dict(decision.meta or {}),
        )

    def scan_symbol(self, symbol: str, force: bool = False) -> None:
        """对单个品种：拉信号周期 + 止损周期K线 → 策略评估 → 执行。"""
        key = symbol.strip().lower()
        if key in getattr(self, "_frozen_symbols", set()):
            if key not in self._frozen_noted:
                self._frozen_noted.add(key)
                logger.warning("{} 有未认领柜台持仓，已冻结自动交易，等待人工处理", symbol)
                self._record_event("symbol_frozen", symbol=symbol)
            return

        # 多品种：每个品种按自己的时段跑。燃油有夜盘、生猪没有，不能拿选中品种的时段套。
        if (
            not force
            and self._multi_symbol_enabled()
            and symbol.strip().lower() != self._primary_symbol().strip().lower()
            and not in_trading_session(self._symbol_sessions_for(symbol))
            and not self._symbol_flatten_due(symbol)
        ):
            self._record_event_throttled(
                "multi_symbol_outside_session",
                f"multi_symbol_outside_session|{key}",
                symbol=symbol,
            )
            return

        scan_started = time.perf_counter()
        previous_scan = getattr(self, "_market_scan_at", {}).get(key)
        scan_gap_sec = None if previous_scan is None else scan_started - previous_scan
        self._market_scan_at[key] = scan_started
        leg = self._strategy_for(symbol)
        entry_mode = entry_mode_from_cfg(self.cfg)
        signal_tf = getattr(leg, "timeframe", "15")
        trail_tf = getattr(leg, "trail_timeframe", signal_tf)

        try:
            bars = self.kline.fetch(symbol, period=str(signal_tf))
        except Exception as exc:
            health = self._capture_market_health(
                symbol, str(signal_tf), error=str(exc)
            )
            health["issue"] = "download_error"
            self._store_market_health(health)
            raise
        health = self._capture_market_health(symbol, str(signal_tf), bars)
        # 一拉到 K 线就先更新内存健康表，界面立刻能读到真实状态；
        # 评估结束再 persist 写 jsonl / 告警，避免同一轮重复刷异常。
        self._store_market_health(health, persist=False)
        # 只去掉「墙上时钟还没到结束时刻」的最后一根。
        # 午休后第一根已收盘若被盲删，会一直以为最新还是上午那根，止损会晚好几分钟。
        closed = drop_forming_bar(bars, period=str(signal_tf))
        if closed is None or len(closed) == 0:
            closed = bars
        forming = None
        if bars is not None and closed is not None and len(bars) > len(closed):
            forming = bars.iloc[len(closed) :]

        # ── Phase 2/3：事件驱动实时推送 ──────────────────────
        # 先判断上一轮 forming 和这一轮 forming 是不是同一根——不一样说明 K 线刚收盘
        prev_form_id = getattr(self, "_last_form_bar_id", {}).get(str(symbol).lower(), "")
        curr_form_id = str(forming.index[-1]) if forming is not None and len(forming) > 0 else ""
        # BAR_CLOSED：forming bar 变了且之前有 forming → K 线刚收盘
        if (
            prev_form_id
            and curr_form_id
            and prev_form_id != curr_form_id
            and closed is not None
            and len(closed) > 0
            and self.events.has_handlers(BAR_CLOSED)
        ):
            last_closed_label = str(closed.index[-1])
            self.events.publish_safe(
                BAR_CLOSED,
                {
                    "symbol": symbol,
                    "bar_label": last_closed_label,
                    "bar_start": last_closed_label,
                    # 扫描自己马上会评估并走完跳空、滑点、乖离。这里只通知，不再抢先开仓。
                    "source": "scan",
                    "closed": closed,
                },
                suppress_log=True,
            )
        self._last_form_bar_id = getattr(self, "_last_form_bar_id", {})
        self._last_form_bar_id[str(symbol).lower()] = curr_form_id

        # TICK_UPDATE：forming bar 每轮 scan 都推送（节流控制频率）
        if (
            forming is not None
            and len(forming) > 0
            and self._realtime_stop_enabled
            and self._should_publish_tick(symbol)
            and self.events.has_handlers(TICK_UPDATE)
        ):
            try:
                last_row = forming.iloc[-1]
                self.events.publish_safe(
                    TICK_UPDATE,
                    {
                        "symbol": symbol,
                        "bar_id": curr_form_id,
                        "close_price": float(last_row["close"]),
                        "high": float(last_row["high"]),
                        "low": float(last_row["low"]),
                        "open": float(last_row["open"]),
                        "volume": float(last_row.get("volume", 0) or 0),
                    },
                    suppress_log=True,
                )
                self._mark_tick_published(symbol)
            except Exception as exc:  # noqa: BLE001
                logger.debug("TICK_UPDATE publish 跳过（forming bar 列缺失）: {}", exc)

        trail_closed = None
        if str(trail_tf) != str(signal_tf):
            trail_bars = self.kline.fetch(symbol, period=str(trail_tf))
            trail_closed = drop_forming_bar(trail_bars, period=str(trail_tf))

        # 有的策略会另外要日线或 ADX 那档 K 线。拉不到就不开新仓，不用分钟线自己拼。
        trend_closed = self._closed_trend_bars(symbol, leg)

        self._last_bars[str(symbol).lower()] = (closed, trail_closed, trend_closed)
        # 同步最新价给三层风控，Layer 2 板块集中度与 Layer 3 组合敞口统一按合约价值计算。
        mgr = getattr(self, "global_risk", None)
        if mgr is not None and hasattr(mgr, "update_price"):
            try:
                px = 0.0
                if forming is not None and len(forming) > 0:
                    px = float(forming["close"].iloc[-1])
                elif closed is not None and len(closed) > 0:
                    px = float(closed["close"].iloc[-1])
                if px > 0:
                    mgr.update_price(symbol, px)
            except Exception as exc:  # noqa: BLE001 - 价格同步失败不拦扫描
                logger.debug("同步全局风控最新价失败（忽略）: {}", exc)

        # 启动后第一轮才考虑回溯。已有持仓、或最近信号 K 线已经开过，都不再补。
        from src.scheduler.catch_up import CatchUpSettings, find_catch_up_open

        catch_cfg = CatchUpSettings.from_cfg(self.cfg)
        try_catch_up = bool(self._catch_up_pending)
        if self._catch_up_pending:
            self._catch_up_pending = False
        if try_catch_up and not self._symbol_is_flat(symbol):
            pos = self._position_for(symbol)
            logger.info(
                "{} 程序已有持仓（{} {} 手），跳过启动回溯补开仓",
                symbol,
                getattr(pos, "side", "?"),
                int(getattr(pos, "volume", 0) or 0),
            )
            self._record_event("catch_up_skip", symbol=symbol, reason="已有持仓")
            try_catch_up = False
        elif try_catch_up and self._already_took_recent_entry(
            symbol, closed, catch_cfg.lookback_bars
        ):
            logger.info("{} 最近信号 K 线已经开过仓，跳过启动回溯补开仓", symbol)
            self._record_event("catch_up_skip", symbol=symbol, reason="信号K线已开过")
            try_catch_up = False
        elif try_catch_up and not catch_cfg.enabled:
            try_catch_up = False

        decision: StrategyDecision
        eval_bars = closed
        eval_trail = trail_closed
        eval_trend = trend_closed
        catch_up_used = False
        # 策略评估默认只用已收线 K 线：信号、开仓都以收盘为准。
        # entry_mode=trigger 时把正在走的 forming 也交给策略，由策略按自己的触发价判「碰到就开」；
        # close 模式不传 forming。止损仍只用已收盘 K 线算，forming 只负责碰线。
        if try_catch_up:
            hit = find_catch_up_open(
                cfg=self.cfg,
                symbol=symbol,
                closed=closed,
                trail_closed=trail_closed,
                trend_closed=trend_closed,
                forming=forming,
                settings=catch_cfg,
                strategy_cfg=self._strategy_cfg_for(symbol),
            )
            if hit is not None:
                eval_bars = hit.prefix
                eval_trail = hit.trail_prefix
                eval_trend = hit.trend_prefix
                catch_up_used = True
                self._record_event(
                    "catch_up_open",
                    symbol=symbol,
                    reason=hit.decision.reason,
                    bar_time=hit.bar_time.isoformat(timespec="seconds"),
                    atr=hit.atr,
                    price_gap=hit.price_gap,
                )

        evaluation_started_at = datetime.now().astimezone()
        evaluation_started = time.perf_counter()
        # ── L3：BAR_CLOSED 防重 ──────────────────────────────
        # 同一根已收盘 K 线如果刚刚在 BAR_CLOSED handler 里被策略 on_bar_closed()
        # 评估并执行了开仓动作，这里的 evaluate() 跳过开仓判断，让通用止损继续走。
        _eval_bar_label = str(closed.index[-1]) if closed is not None and len(closed) > 0 else ""
        _eval_bar_key = (symbol.lower(), _eval_bar_label) if _eval_bar_label else None
        try:
            if _eval_bar_key and _eval_bar_key in self._bar_closed_this_scan:
                # BAR_CLOSED handler 已处理这根 K 线 → 给 HOLD，让通用止损继续走
                decision = StrategyDecision(
                    StrategyAction.HOLD, symbol, f"BAR_CLOSED handler 已处理 {_eval_bar_label}"
                )
            else:
                decision = self._evaluate_symbol(
                    symbol,
                    eval_bars,
                    trail_bars=eval_trail,
                    trend_bars=eval_trend,
                    now=_eval_now(eval_bars, closed, catch_up=catch_up_used),
                    forming=None
                    if catch_up_used
                    or (
                        entry_mode != ENTRY_MODE_TRIGGER
                        and not getattr(leg, "uses_forming_for_entry_filter", False)
                    )
                    else forming,
                )
            decision = self._explain_if_already_processed(symbol, decision, _eval_bar_label)
        except Exception as exc:
            health.update(
                {
                    "issue": "compute_error",
                    "compute_error": str(exc),
                    "evaluation_started_at": evaluation_started_at.isoformat(timespec="milliseconds"),
                    "evaluation_ms": round((time.perf_counter() - evaluation_started) * 1000.0, 3),
                    "scan_gap_sec": scan_gap_sec,
                }
            )
            self._store_market_health(health)
            raise
        evaluation_ms = (time.perf_counter() - evaluation_started) * 1000.0

        # 柜台对账补进来的仓：不让策略加仓、反手，只保留通用止损。
        pos_now = self._position_for(symbol)
        # 先记下方向，并按需把止损收到成本价。开仓过滤要等手数和风控之后。
        decision = self._apply_leg_overlays(symbol, decision, eval_bars, forming, pos_now)
        if (
            str(getattr(pos_now, "origin", "") or "") == "broker"
            and decision.action != StrategyAction.HOLD
        ):
            self._record_event(
                "broker_origin_block_strategy",
                symbol=symbol,
                action=decision.action.value,
                reason=decision.reason,
            )
            logger.warning(
                "{} 持仓来自柜台对账，暂停策略动作（{}），"
                "策略不接管，保留通用止损",
                symbol,
                decision.action.value,
            )
            decision = StrategyDecision(
                StrategyAction.HOLD, symbol, "柜台对账持仓，策略不接管，保留通用止损"
            )

        # 方向和信号已经在策略里定完。这里先算手数和风险，通过了才用过滤器拦。
        # 拦住之后动作变成观望，后面的止损仍会看这张仓。
        if decision.action in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN):
            self._last_signal_bars[symbol] = eval_bars
            decision = self._screen_open(decision, eval_bars)

        # 通用止损：和策略自身止损相互独立，策略没让平仓时由公共止损补一刀。
        # 策略要反手/开仓时不抢，它本身也会先平掉旧仓；谁先触发都算平仓。
        # 策略声明 skip_generic_stop 时只用它自己的两层止损；柜台接管仓仍保留通用止损。
        broker_origin = str(getattr(pos_now, "origin", "") or "") == "broker"
        skip_gs = bool(getattr(leg, "skip_generic_stop", False)) and not broker_origin
        if (
            decision.action == StrategyAction.HOLD
            and not self._symbol_is_flat(symbol)
            and not skip_gs
        ):
            gs_bars = trail_closed if trail_closed is not None else closed
            decision, gs_hit = apply_generic_stop(
                self._generic_stop_for(symbol) or self.generic_stop,
                symbol,
                decision,
                pos_now,
                gs_bars,
                flat=False,
                # 盘中那根也拿去判触及；回溯补开仓是历史场景，不掺今天的盘中数据。
                forming=None if catch_up_used else forming,
                mode=getattr(leg, "stop_mode", "touch"),
                # 平仓未成交时别每轮都重复发单，和策略自身止损的等待口径一致。
                cooldown_sec=120.0,
            )
            if gs_hit is not None:
                self._record_event(
                    "generic_stop",
                    symbol=symbol,
                    kind=gs_hit.kind,
                    stop=gs_hit.stop,
                )

        # 盘中触及止损：touch 模式下不等这根收线，用 forming 的最高/最低对照已记录的止损价。
        # 通用止损先判；已经让平仓就不再重复。暂停报单时不生成，恢复后下一轮再判。
        if (
            decision.action == StrategyAction.HOLD
            and not catch_up_used
            and not self._orders_paused
            and not self._symbol_is_flat(symbol)
        ):
            intraday = _intraday_stop_decision(
                leg,
                symbol,
                self._position_for(symbol),
                forming,
                period=str(signal_tf),
            )
            if intraday is not None:
                bar_id = str((intraday.meta or {}).get("bar_id") or "")
                last = self._intraday_stop_sent.get(symbol)
                too_soon = (
                    last is not None
                    and last[0] == bar_id
                    and time.monotonic() - last[1] < _INTRADAY_STOP_RETRY_SEC
                )
                if not too_soon:
                    decision = intraday
                    self._record_event(
                        "intraday_stop",
                        symbol=symbol,
                        stop=intraday.stop_price,
                        bar_id=bar_id,
                    )

        # 交割月不再交易这一手：日盘收完、下一交易日已进交割月时平仓，也不开新仓。
        gate_outcome = apply_delivery_gate(
            symbol,
            _eval_now(eval_bars, closed, catch_up=catch_up_used),
            decision,
            flat=self._symbol_is_flat(symbol),
        )
        if gate_outcome.flattened:
            self._record_event(
                "delivery_flatten", symbol=symbol, reason=gate_outcome.gate.reason
            )
        elif gate_outcome.rejected is not None:
            self._reject_gate(decision, "delivery_month", gate_outcome.gate.reason, "")
        decision = gate_outcome.decision

        # 30/60 分钟尾盘不足整周期的半根：保留给指标，但不拿它开新仓；平仓、止损照常。
        # 启动回溯补开仓（catch_up_used）是补历史信号，不加这道闸门。
        decision, partial_blocked = apply_partial_tail_gate(
            decision,
            closed,
            str(signal_tf),
            symbol=symbol,
            allow=catch_up_used,
        )
        if partial_blocked:
            partial_bar_time = str(closed.index[-1]) if closed is not None and len(closed) else ""
            self._remember_open_refusal(
                symbol,
                str(decision.reason or "尾盘半根不开新仓"),
                partial_bar_time,
            )
            logger.info("{} 尾盘半根不开新仓 | {}", symbol, decision.reason)
            self._record_event(
                "partial_bar_block_open",
                symbol=symbol,
                reason=decision.reason,
                bar_id=partial_bar_time,
            )
            journal.record_audit(
                "signal_blocked",
                trace_id=str((decision.meta or {}).get("trace_id") or ""),
                symbol=symbol,
                message=str(decision.reason or ""),
                payload={"gate": "partial_bar", "bar_time": partial_bar_time},
                root=self.cfg.get("_project_root"),
            )

        # 给人看：最新K线长什么样 + 本轮是否符合开仓（不影响下单逻辑）
        try:
            from src.strategy.explain import log_scan_brief

            log_scan_brief(
                symbol,
                closed,
                decision,
                leg,
                signal_tf=str(signal_tf),
            )
        except Exception as e:  # noqa: BLE001
            logger.debug("扫描解说失败（可忽略）: {}", e)

        # 过期缓存：禁止新开仓，仍允许平仓（防断网用旧K线乱开）
        # 日线、周线不能沿用「90 分钟就算过期」，否则昨天的日线永远开不了仓。
        stale_limit = stale_after_minutes(str(signal_tf), self.max_stale_minutes)
        stale = is_bars_stale(closed, stale_limit, symbol=symbol, period=str(signal_tf))
        gap = is_bar_gap(
            closed,
            str(signal_tf),
            symbol=symbol,
            max_stale_minutes=self.max_stale_minutes,
        )
        stale = stale or gap
        signal_age = bars_age_minutes(closed, symbol=symbol, period=str(signal_tf))
        signal_bar_time = str(closed.index[-1]) if closed is not None and len(closed) else ""
        download_ms = float(health.get("download_ms") or 0.0)
        evaluation_ms = (time.perf_counter() - evaluation_started) * 1000.0
        issues: list[str] = []
        if health.get("error"):
            issues.append("download_fallback" if health.get("from_cache") else "download_error")
        if health.get("fallback_from"):
            issues.append("fallback_source")
        if health.get("synthetic"):
            issues.append("synthetic")
        if stale:
            if forming is not None and len(forming) > 0:
                issues.append("bar_forming")
            if gap:
                issues.append("bar_gap")
            issues.append("cache_stale" if health.get("from_cache") else "source_stale")
        slow_ms = max(5.0, float(getattr(self, "scan_interval", 30))) * 1000.0
        if download_ms > slow_ms:
            issues.append("download_slow")
        if evaluation_ms > slow_ms:
            issues.append("compute_slow")
        if stale:
            market_status = "stale"
        elif health.get("synthetic"):
            market_status = "synthetic"
        elif health.get("fallback_from"):
            market_status = "fallback"
        elif issues:
            market_status = "slow" if any(x.endswith("_slow") for x in issues) else "cache"
        else:
            market_status = "ok"
        health.update(
            {
                "status": market_status,
                "stale": stale,
                "signal_bar_time": signal_bar_time,
                "signal_bar_age_minutes": None if signal_age is None else round(signal_age, 3),
                "forming_bar": bool(forming is not None and len(forming) > 0),
                "evaluation_started_at": evaluation_started_at.isoformat(timespec="milliseconds"),
                "evaluated_at": datetime.now().astimezone().isoformat(timespec="milliseconds"),
                "evaluation_ms": round(evaluation_ms, 3),
                "scan_gap_sec": None if scan_gap_sec is None else round(scan_gap_sec, 3),
                "issue": "+".join(issues),
                "issues": issues,
                "decision_action": decision.action.value,
                "bar_id": str((decision.meta or {}).get("bar_id", "") or signal_bar_time),
            }
        )
        self._last_signal_bars[symbol] = closed
        if decision.action == StrategyAction.HOLD:
            cut = self._maybe_dynamic_cut(symbol)
            if cut is not None:
                decision = cut
        health["decision_action"] = decision.action.value
        health["bar_id"] = str((decision.meta or {}).get("bar_id", "") or signal_bar_time)
        decision.meta = {**(decision.meta or {}), "market_health": dict(health)}
        self._store_market_health(health)

        if decision.action != StrategyAction.HOLD:
            self._journal_signal(
                decision,
                str((decision.meta or {}).get("bar_id") or signal_bar_time),
            )

        if stale and decision.action in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN):
            logger.error(
                "{} 的{}K线过期，拒绝开仓 | {}",
                symbol,
                period_label(str(signal_tf)),
                decision.reason,
            )
            self._record_event(
                "stale_block_open",
                symbol=symbol,
                reason=decision.reason,
                bar_id=health.get("bar_id", ""),
                signal_bar_age_minutes=health.get("signal_bar_age_minutes"),
                market_health=dict(health),
            )
            journal.record_audit(
                "signal_blocked",
                trace_id=str((decision.meta or {}).get("trace_id") or ""),
                symbol=symbol,
                message=str(decision.reason or ""),
                payload={"gate": "stale", "bar_time": signal_bar_time},
                root=self.cfg.get("_project_root"),
            )
            self._remember_open_refusal(
                symbol,
                f"{period_label(str(signal_tf))}K线过期，拒绝开仓",
                signal_bar_time,
                str((decision.meta or {}).get("bar_id") or ""),
            )
            return

        # 回退行情：是不是允许开新仓由配置决定。不允许时仍保留持仓、止损和平仓信号。
        if (
            health.get("fallback_from")
            and not self.fallback_allow_entry
            and decision.action in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN)
        ):
            logger.error(
                "{} 行情已回退到备用源 {}（天勤失败：{}），按配置拒绝开仓 | {}",
                symbol,
                health.get("source"),
                health.get("fallback_reason"),
                decision.reason,
            )
            self._record_event(
                "fallback_block_open",
                symbol=symbol,
                fallback_from=health.get("fallback_from"),
                fallback_reason=health.get("fallback_reason"),
                reason=decision.reason,
                bar_id=health.get("bar_id", ""),
                market_health=dict(health),
            )
            journal.record_audit(
                "signal_blocked",
                trace_id=str((decision.meta or {}).get("trace_id") or ""),
                symbol=symbol,
                message=str(decision.reason or ""),
                payload={"gate": "fallback", "bar_time": signal_bar_time},
                root=self.cfg.get("_project_root"),
            )
            self._remember_open_refusal(
                symbol,
                "行情已回退到备用源，按配置拒绝开仓",
                signal_bar_time,
                str((decision.meta or {}).get("bar_id") or ""),
            )
            return

        # 开盘公共闸门：等 N 根信号 K 收线；跳空过大只拦开盘后第一根信号K收完前。
        # 止损/平仓不受影响。补历史信号也要过（避免 09:00 拿昨收信号立刻开）。
        if decision.action in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN):
            gap_hint = _last_close(forming)
            if gap_hint <= 0:
                gap_hint = self.kline.latest_price(symbol)
            if gap_hint <= 0:
                gap_hint = float(decision.entry_price or 0)
            gate_now = _eval_now(eval_bars, closed, catch_up=catch_up_used) or datetime.now()
            open_hit = inspect_session_open_gates(
                cfg=self.cfg,
                symbol=symbol,
                period=str(signal_tf),
                now=gate_now,
                closed_bars=closed,
                open_price_hint=gap_hint if gap_hint > 0 else None,
            )
            if open_hit is not None:
                tip = format_open_gate_reject(open_hit)
                logger.warning("{} {}，放弃开仓 | {}", symbol, tip, decision.reason)
                self._record_event(
                    "session_open_block_open",
                    symbol=symbol,
                    reason=decision.reason,
                    gate=str(open_hit.get("kind") or ""),
                    message=tip,
                    bar_id=health.get("bar_id", ""),
                )
                journal.record_audit(
                    "signal_blocked",
                    trace_id=str((decision.meta or {}).get("trace_id") or ""),
                    symbol=symbol,
                    message=str(decision.reason or ""),
                    payload={
                        "gate": str(open_hit.get("kind") or "session_open"),
                        "bar_time": signal_bar_time,
                        **{
                            key: open_hit[key]
                            for key in (
                                "ready_bars",
                                "need_bars",
                                "gap",
                                "atr",
                                "limit",
                                "open_at",
                            )
                            if key in open_hit
                        },
                    },
                    root=self.cfg.get("_project_root"),
                )
                self._remember_open_refusal(
                    symbol,
                    tip,
                    signal_bar_time,
                    str(health.get("bar_id") or ""),
                    str((decision.meta or {}).get("bar_id") or ""),
                )
                return

        # 滑点闸门：信号价是那根 K 的收盘，真正点出去还要几秒。
        # 急拉急跌时现价已经跑远，追进去等于买在最高点，宁可放弃这一根等下一根。
        if (
            decision.action in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN)
            and not catch_up_used
            and not (decision.meta or {}).get("reverse")
        ):
            # 现价优先用未收线那根（就是当前价）；数据只到收盘那根时，去要一次最新的 1 分钟价。
            live_price = _last_close(forming)
            latest_price_source = "forming_bar_close"
            if live_price <= 0:
                live_price = self.kline.latest_price(symbol)
                latest_price_source = "latest_price_api"
            if live_price <= 0:
                live_price = _last_close(closed)
                latest_price_source = "signal_bar_close"
            decision.meta = {
                **(decision.meta or {}),
                "latest_price": live_price,
                "latest_price_at": now_iso(),
                "latest_price_source": latest_price_source if live_price > 0 else "unavailable",
            }
            is_long_open = decision.action == StrategyAction.BUY_OPEN
            # 夜盘跳空等：现价已越过计划止损，信号作废。滑点闸门拦不住「做空后大涨」。
            stop_px = float(decision.stop_price or 0)
            if entry_stop_already_hit(live_price, stop_px, is_long=is_long_open):
                logger.warning(
                    "{} 现价已越过计划止损，放弃开仓 | 方向 {} 现价 {:.2f} 止损 {:.2f} | {}",
                    symbol,
                    "多" if is_long_open else "空",
                    live_price,
                    stop_px,
                    decision.reason,
                )
                self._record_event(
                    "stop_past_block_open",
                    symbol=symbol,
                    reason=decision.reason,
                    live_price=live_price,
                    stop_price=stop_px,
                )
                journal.record_audit(
                    "signal_blocked",
                    trace_id=str((decision.meta or {}).get("trace_id") or ""),
                    symbol=symbol,
                    message=str(decision.reason or ""),
                    payload={
                        "gate": "stop_past",
                        "bar_time": signal_bar_time,
                        "live_price": live_price,
                        "stop_price": stop_px,
                    },
                    root=self.cfg.get("_project_root"),
                )
                self._remember_open_refusal(
                    symbol,
                    f"现价已越过计划止损，放弃开仓 | 现价 {live_price:.2f} 止损 {stop_px:.2f}",
                    signal_bar_time,
                    str((decision.meta or {}).get("bar_id") or ""),
                )
                return
            atr = _latest_atr(closed, leg)
            limit_atr = float((self.cfg.get("trade") or {}).get("max_entry_slip_atr", 0.5) or 0)
            limit_points = float((self.cfg.get("trade") or {}).get("max_entry_slip_points", 0) or 0)
            blocked, chase, limit = entry_slip_blocked(
                float(decision.entry_price or 0),
                live_price,
                atr,
                is_long=is_long_open,
                limit_atr=limit_atr,
                limit_points=limit_points,
            )
            if blocked:
                logger.warning(
                    "{} 开仓滑点过大，放弃这一根 | 信号价 {:.2f} 现价 {:.2f} 偏移 {:.2f} 点 > 上限 {:.2f} 点"
                    "（ATR 系数 {}，点数上限 {}）",
                    symbol,
                    float(decision.entry_price or 0),
                    live_price,
                    chase,
                    limit,
                    limit_atr,
                    limit_points,
                )
                self._record_event("slip_block_open", symbol=symbol, reason=decision.reason)
                journal.record_audit(
                    "signal_blocked",
                    trace_id=str((decision.meta or {}).get("trace_id") or ""),
                    symbol=symbol,
                    message=str(decision.reason or ""),
                    payload={"gate": "slippage", "bar_time": signal_bar_time, "chase": chase},
                    root=self.cfg.get("_project_root"),
                )
                self._remember_open_refusal(
                    symbol,
                    (
                        f"开仓滑点过大，放弃这一根 | 信号价 {float(decision.entry_price or 0):.2f} "
                        f"现价 {live_price:.2f} 偏移 {chase:.2f} 点 > 上限 {limit:.2f} 点"
                    ),
                    signal_bar_time,
                    str((decision.meta or {}).get("bar_id") or ""),
                )
                return

        # ── 组合层风控（vn.py PortfolioManager 最小切片） ──────────────
        # 多腿合计单一品种敞口上限检查。默认关闭（max_position_volume=0）。
        capped = self._portfolio_cap_position(symbol, decision)
        if capped is not None:
            if (
                decision.action in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN)
                and capped.action == StrategyAction.HOLD
            ):
                self._remember_open_refusal(
                    symbol,
                    str(capped.reason or "组合风控拒绝开仓"),
                    signal_bar_time,
                    str((decision.meta or {}).get("bar_id") or ""),
                )
            decision = capped

        sent = False
        try:
            sent = bool(self._execute(decision))
        except Exception as exc:
            dispatch_started = bool(getattr(self, "_order_dispatch_started", False))
            # 还没进到点单就出异常（比如下单前拼参数写错），把信号标记放开，下一轮还能重试；
            # 已经点出去了就不放开，避免重复下单。
            if (
                decision.action in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN)
                and not dispatch_started
            ):
                self._release_signal_mark(decision)
            self._dyn_cut_pending = ""
            # 发单阶段异常且可能已报单：委托结果未知，停开新仓 + 告警，等人工确认。
            # 保护性平仓（close）不受影响，沿用现有 set_orders_paused / set_halt 语义。
            if dispatch_started:
                self._halt_on_unknown_dispatch(exc)
            raise
        if sent and decision.action in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN):
            self._remember_open_refusal(
                symbol,
                "这根信号已经报过单，同一根不再重复开仓",
                signal_bar_time,
                str((decision.meta or {}).get("bar_id") or ""),
            )
        if sent and (decision.meta or {}).get("intraday_stop"):
            bar_id = str((decision.meta or {}).get("bar_id") or "")
            self._intraday_stop_sent[symbol] = (bar_id, time.monotonic())
            note = getattr(leg, "note_flat_wait_next_bar", None)
            if callable(note) and bar_id:
                # 这根收线后不再让策略按同一根再发一次止损，也不在同一根立刻补仓。
                note(symbol, bar_id)
        if sent and (decision.meta or {}).get("intraday_entry"):
            self._record_event(
                "intraday_entry",
                symbol=symbol,
                price=decision.trigger_price,
                bar_id=str((decision.meta or {}).get("bar_id") or ""),
            )
        pending_cut = str(getattr(self, "_dyn_cut_pending", "") or "")
        if pending_cut:
            if sent:
                self._dyn_cut_key = pending_cut
            self._dyn_cut_pending = ""

        # ── Layer 2/3 持仓同步（61.4）──────────────────────
        mgr = getattr(self, "global_risk", None)
        if mgr is not None:
            try:
                from src.risk.symbol_risk import PositionSnapshot
                from src.risk.state_store import snapshot_positions

                snap = snapshot_positions(self.strategy)
                per_symbol: dict[str, PositionSnapshot] = {}
                for sym, pos in (snap or {}).items():
                    side = str(getattr(pos, "side", "flat") or "flat")
                    vol = int(getattr(pos, "volume", 0) or 0)
                    long_lots = vol if side == "long" else 0
                    short_lots = vol if side == "short" else 0
                    per_symbol[str(sym).lower()] = PositionSnapshot(
                        symbol=str(sym).lower(),
                        long_lots=long_lots,
                        short_lots=short_lots,
                    )
                # leg_name 用 strategy 的 primary_symbol 或当前 symbol
                leg_name = str(symbol).strip()
                if leg_name not in mgr._legs:
                    mgr.register_leg(leg_name)
                mgr.update_leg_positions(leg_name, per_symbol)
            except Exception as exc:  # noqa: BLE001 - 新风控不阻断主链路
                logger.debug("[GlobalRiskManager] update_leg_positions 失败（忽略）: {}", exc)

    def _halt_on_unknown_dispatch(self, exc: Exception) -> None:
        """发单阶段异常且委托结果未知：停开新仓 + 持久化 + 告警，等人工确认。

        只停新开仓，保护性平仓继续；人工在持仓核对页确认后由 confirm_positions_reviewed 解除。
        """
        message = f"发单阶段异常，委托结果未知，已停止开新仓，请人工核对：{exc}"
        try:
            self.set_orders_paused(True)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.risk.set_halt("order_dispatch_unknown", message)
            save = getattr(self.risk, "save_state", None)
            if callable(save):
                save()
        except Exception:  # noqa: BLE001
            pass
        try:
            from src.ops.alerts import emit_alert

            emit_alert("order_dispatch_unknown", message, level="error")
        except Exception:  # noqa: BLE001
            pass
        logger.error(message)

    # 非交易时段轻量刷新柜台权益（只查资金快照，不做持仓对账）。
    # 节流：scan_interval 主循环里的 reconcile_ctp 在活跃时段已经全覆盖，
    # 非活跃时段可以拉大到 5 分钟，避免柜台 query_interval_sec 节流后白跑一遭。
    # 交易时段外的权益变化（浮盈亏、保证金）对风控影响不大，5 分钟足够。
    _broker_heartbeat_gap_sec = 300.0

    def scan_once(self, force: bool = False) -> None:
        """
        执行一轮扫描（全部关注品种）。

        参数:
            force: True 时忽略交易时段限制（给 --once 调试用）
        """
        # ── L3：清空本轮 BAR_CLOSED 防重记录 ─────────────────
        # 上一轮 scan_symbol 里 publish BAR_CLOSED 时可能处理过同一根 K 线，
        # 本轮是新的 scan_interval 周期，K 线已经换了，清掉重来。
        self._bar_closed_this_scan.clear()
        self._refresh_scan_symbols()
        self._rollover_trading_day()
        self._refresh_sessions()

        if not force and not self._scan_session_active():
            # 非交易时段也要刷新柜台权益快照和当日盈亏（心跳已由独立线程每秒刷）。
            self._maybe_broker_heartbeat()
            # 休市期间扫不了止损。若只是正常隔夜仓，别把报单一直暂停到下一交易时段。
            self._release_closed_market_hold()
            # 同一段连续暂停只记一次，避免每分钟刷屏；重新进入交易时段后才再记。
            if not self._session_skip_active:
                if self._multi_symbol_enabled():
                    logger.info(
                        "扫描清单 {} 都不在各自交易时段，本轮不拉K线、不扫描",
                        ",".join(self.scan_symbols),
                    )
                else:
                    night = next((row for row in self.sessions if str(row[0]).startswith("21")), None)
                    night_txt = f"{night[0]}～{night[1]}" if night else "未写夜盘"
                    logger.info(
                        "现在不在交易时段，本轮不拉K线、不扫描（夜盘按 {}）",
                        night_txt,
                    )
                self._session_skip_active = True
            return
        # 到达这里说明本轮真正进入扫描：重置标志，下一段暂停时再记一次。
        self._session_skip_active = False

        # 有仓无保护就补挂：部分平仓后的剩余仓位、上次挂单失败都靠这一次检查。
        # 没有缺口时只遍历内存记录，不发任何请求。
        self._ensure_protection()

        if not self.logged_in:
            if self.trader_capabilities.orders_via_broker:
                self._gui_price_ready = True
                # 连不上就停手，按间隔在下一轮重试；不能拿「已登录」硬着头皮开仓。
                if not self._arm_ctp():
                    return
            else:
                self.do_login()
                if not self.logged_in:
                    return

        # 每轮复检窗口，避免「已登录」标志过期后仍瞎点
        if not self._ensure_runtime_ready():
            self._persist_state()
            return

        now_s = datetime.now().isoformat(timespec="seconds")
        # heartbeat_at 和 last_scan_at 合并：每次 scan_once 进入时一起写同一个值。
        # 看门狗只看 last_scan_at，heartbeat_at 只给 UI 展示。
        # scan_once 被 reconcile_ctp 阻塞时两者一起停——这是预期行为，
        # 看门狗会在超过阈值后触发熔断阻止开仓。
        self.last_scan_at = now_s
        self.heartbeat_at = now_s
        self._dynamic_note = ""

        # ── 事件驱动对账：成交/柜台变化后立即 reconcile；否则低频兜底 ──
        # 优化前：每轮 scan 都 reconcile_ctp（30s 一次），scan 主循环被柜台查询阻塞。
        # 优化后：
        #   - 成交/柜台更新事件 → 立即 reconcile（下一轮 scan 必查）
        #   - 无成交时每隔 reconcile_bypass_sec（默认 5 分钟）兜底 reconcile 一次
        #   - 启动后第一次 scan 必 reconcile（_last_reconcile_at is None）
        # 好处：大多数 scan 轮次（无成交的常态）不再被柜台查询阻塞，scan 速度提升。
        self._maybe_reconcile_event_driven(gateway_timeout=5.0)
        # 账户级风险预算：每轮扫描前按权益/峰值/本地波动刷新一次，
        # 更新各腿 sizer 的 risk_pct，并把回撤阶梯状态交给风控链闸门。
        self._refresh_risk_budget()
        for symbol in self.scan_symbols:
            try:
                self.scan_symbol(symbol, force=force)
            except RuntimeError as exc:
                # 行情没拿到时只写一句原因。整段英文报错会占满运行日志，看起来像程序崩了。
                self.last_error = str(exc)
                logger.warning("扫描 {} 这一轮没有做成: {}", symbol, exc)
                self._record_event_throttled(
                    "scan_error",
                    f"scan_error|{symbol.strip().lower()}|runtime",
                    symbol=symbol,
                    error=str(exc),
                )
            except Exception as e:  # noqa: BLE001
                # 含行情拉取失败：跳过本品种，不中断其它品种
                self.last_error = str(e)
                logger.exception("扫描 {} 失败: {}", symbol, e)
                self._record_event_throttled(
                    "scan_error",
                    f"scan_error|{symbol.strip().lower()}|exception",
                    symbol=symbol,
                    error=str(e),
                )
            if not self._running:
                return
        if getattr(self, "_unprotected_resume", False):
            queried = (self._reconcile_state or {}).get("queried", True)
            if queried is False:
                logger.warning("退出保护恢复未完成：柜台对账未成功，继续保持暂停报单")
            else:
                self._unprotected_resume = False
                self.set_orders_paused(False)
                self._clear_unprotected_flag()
                self._record_event("unprotected_recovered")
                logger.warning("启动保护恢复：已完成对账与止损评估，恢复报单")
                try:
                    from src.ops.alerts import active_alert, emit_recovery

                    pending = active_alert(
                        self.root, codes=("exit_with_positions",), run_id=self.run_id
                    )
                    if pending:
                        emit_recovery(
                            "reconcile_ok",
                            "启动对账完成，已确认没有持仓或挂单",
                            root=self.root,
                        )
                except Exception:  # noqa: BLE001
                    logger.debug("退出保护告警的恢复记录写入失败")
        self._protective_state = self._protective_status()
        self._maybe_check_health()
        self._persist_state()

    # ── 事件驱动对账：成交/柜台变化后主动 reconcile，无成交时低频兜底 ──

    def _on_order_filled_for_reconcile(self, event) -> None:
        """成交/柜台更新事件 handler。标记下一轮 scan 必 reconcile。

        publish_safe 同步调用 → handler 在 publish 栈里立即执行 → 零额外延迟。
        这里只置标志，不直接调 reconcile_ctp：reconcile 会查询柜台（可能阻塞几秒），
        应该在主循环 scan_once 里串行执行，避免在柜台回调线程里卡太久。

        event.name 可能是 "order_filled"（成交）或 "counter_update"（柜台任何变化）。
        """
        self._pending_reconcile = True

    def _maybe_reconcile_event_driven(self, *, gateway_timeout: float | None = None) -> None:
        """事件驱动 reconcile：pending 或兜底过期或首次 scan 都必查。

        决策优先级：
          1. _pending_reconcile=True → 成交/柜台更新刚进来，必 reconcile
          2. _last_reconcile_at is None → 启动后第一次 scan，必 reconcile
          3. 距上次 reconcile >= _reconcile_bypass_sec → 兜底超时，必 reconcile
          4. 否则跳过（scan 主循环不被柜台查询阻塞）
        """
        import time as _time

        now = _time.monotonic()
        # 条件 1：成交/柜台更新刚进来
        if self._pending_reconcile:
            self._pending_reconcile = False
            logger.info("事件驱动：成交/柜台更新触发 reconcile_ctp")
            self._reconcile_ctp(gateway_timeout=gateway_timeout)
            self._last_reconcile_at = now
            return
        # 条件 2：还没 reconcile 过（启动后第一次）
        if self._last_reconcile_at is None:
            self._reconcile_ctp(gateway_timeout=gateway_timeout)
            self._last_reconcile_at = now
            return
        # 条件 3：兜底超时——超过 reconcile_bypass_sec 没 reconcile 过了
        gap = now - self._last_reconcile_at
        if gap >= self._reconcile_bypass_sec:
            logger.info(
                "事件驱动兜底：距上次 reconcile {:.0f}s 已超过 {}s，主动 reconcile",
                gap, self._reconcile_bypass_sec,
            )
            self._reconcile_ctp(gateway_timeout=gateway_timeout)
            self._last_reconcile_at = now
            return
        # 条件 4：跳过——无成交且没到兜底时间
        # logger.debug("事件驱动跳过 reconcile_ctp（距上次 {:.0f}s）", gap)

    # ── CTP 行情订阅（柜台 tick 推送，盘中止损真实时） ──────────────

    def _try_start_ctp_md(self) -> None:
        """尝试连接 CTP 行情前置并订阅所有交易品种的 tick。

        失败不拦截启动——CTP 连不上时，盘中止损和 K 线闭合检测仍靠 scan_interval 轮询。
        """
        if self._md_client is not None:
            return  # 已启动或启动过

        # 从 trader.settings 拿行情配置（trader 是 CtpTrader 才有 settings）
        settings = getattr(self.trader, "settings", None)
        if settings is None:
            logger.info("trader 没有 settings，跳过 CTP 行情订阅")
            self._md_client = None
            return
        md_front = str(getattr(settings, "md_front", "") or "").strip()
        if not md_front:
            logger.info("券商档案没填 md_front（行情前置），跳过 CTP 行情订阅。"
                        "想启用实时候选：在券商档案里补上行情前置地址。")
            self._md_client = None
            return

        try:
            from src.trader.ctp_md import CtpMdClient
        except Exception as exc:  # noqa: BLE001
            logger.warning("openctp_ctp 没装好，跳过 CTP 行情订阅: {}", exc)
            self._md_client = None
            return

        # tick_callback 在柜台线程里被调用，publish_safe 同步 → handler 在同一个线程里跑，
        # 不会卡主循环。handler 里有 _tick_throttle 做节流。
        self._md_client = CtpMdClient(settings, tick_callback=self._on_ctp_tick)
        ok, msg = self._md_client.start()
        if not ok:
            logger.warning("CTP 行情登录失败（继续用 scan_interval 轮询）: {}", msg)
            self._md_client = None
            return

        # 订阅所有 scan_symbols
        wanted = list(getattr(self, "scan_symbols", []) or [])
        if not wanted:
            logger.info("没有要订阅的合约，CTP 行情 client 启动成功但未订阅任何 tick")
            return
        sub_ok, sub_msg = self._md_client.subscribe_many(wanted, replace=True)
        if sub_ok:
            logger.info("CTP 行情已订阅 {} 个合约: {} | 盘中止损真实时", len(wanted), sub_msg)
        else:
            logger.warning("CTP 行情订阅部分失败: {}。已订阅的仍会推送 tick", sub_msg)

    def _on_ctp_tick(self, symbol: str, row: dict[str, Any]) -> None:
        """柜台每推一笔 tick 就过来。累积成 forming bar → publish TICK_UPDATE → 盘中止损即时触发。

        柜台 tick 里只有最新价，没有当根 K 线的 high/low。这一层自己按策略 timeframe
        把 tick 聚成 forming bar——K 线时间变了就开新 bar，同 bar 内维护 high/low/close。
        这样 handler 里就能拿到完整 bar 数据做盘中止损。

        新 bar 开始瞬间 publish BAR_CLOSED（旧 bar 闭合）→ handler 自己拉历史 K 线
        → evaluate → 开仓决策，绕过 scan_interval，实现真实时开仓。
        """
        try:
            key = str(symbol).strip().lower()
            self._md_tick_at[key] = time.monotonic()
            last_price = float(row.get("last") or 0)
            if last_price <= 0:
                return

            # 算 bar_id：把 tick 时间按策略 timeframe 取整到 bar 起点
            bar_id = self._tick_to_bar_id(symbol, str(row.get("time") or ""))
            if not bar_id:
                return

            # 查缓存；拆开 None 判断，方便类型收窄（同 bar 分支里 cache 必有值）
            cache = self._md_bar_cache.get(key)
            if cache is None or cache.get("bar_id") != bar_id:
                # 新 bar 或第一次来
                prev_bar_id = cache.get("bar_id") if cache else ""
                self._md_bar_cache[key] = {
                    "bar_id": bar_id,
                    "open": last_price,
                    "high": last_price,
                    "low": last_price,
                    "close": last_price,
                    "_last_log_at": 0.0,
                }
                logger.info(
                    "CTP 行情 | {} 新 bar 起点={} 开盘={:.2f} 时间={}",
                    symbol, bar_id, last_price, row.get("time", ""),
                )
                # 新 bar 开始 → 说明上一根 bar 闭合 → publish BAR_CLOSED
                if prev_bar_id:
                    self.events.publish_safe(
                        BAR_CLOSED,
                        {
                            "symbol": symbol,
                            "bar_label": prev_bar_id,
                            "bar_start": prev_bar_id,
                            "source": "ctp_md",
                            # closed 缺失：handler 会自己 kline.fetch() 拉历史
                        },
                        suppress_log=True,
                    )
            else:
                cache["high"] = max(cache["high"], last_price)
                cache["low"] = min(cache["low"], last_price)
                cache["close"] = last_price
                # open 保持第一次 tick 的价格不动
                # 诊断日志节流：每秒 1 条
                now = time.monotonic()
                if now - cache.get("_last_log_at", 0) >= 1.0:
                    cache["_last_log_at"] = now
                    logger.debug(
                        "CTP tick | {} 价={:.2f} forming[O={:.2f} H={:.2f} L={:.2f} C={:.2f}]",
                        symbol, last_price,
                        cache["open"], cache["high"], cache["low"], cache["close"],
                    )

            bar = self._md_bar_cache[key]
            # publish_safe 会 catch handler 异常，旁路订阅失败不影响本线程
            self.events.publish_safe(
                TICK_UPDATE,
                {
                    "symbol": symbol,
                    "bar_id": bar_id,
                    "open": bar["open"],
                    "high": bar["high"],
                    "low": bar["low"],
                    "close_price": bar["close"],
                    "volume": float(row.get("ask_volume") or row.get("bid_volume") or 0),
                    "source": "ctp_md",
                    "stale_seconds": self._md_client.stale_seconds_for(symbol) if self._md_client else 999.0,
                },
                suppress_log=True,
            )
        except Exception as exc:  # noqa: BLE001 — tick 回调里任何异常都不能崩 CTP
            logger.debug("CTP tick 回调异常（忽略）: {} sym={}", exc, symbol)

    def _tick_to_bar_id(self, symbol: str, tick_time: str) -> str:
        """把 tick 的时间字符串按策略 timeframe 取整到 bar 起点（YYYY-MM-DD HH:MM）。"""
        leg = self._strategy_for(symbol)
        tf = str(getattr(leg, "timeframe", "15") or "15")
        try:
            # tick_time 形如 "2024-01-15 09:30:45.123" 或 " 09:30:45"（交易时段不带日期）
            clock = str(tick_time or "").strip()
            if not clock:
                return ""
            # 取 HH:MM 部分
            if len(clock) >= 16 and ":" in clock:
                # 有日期前缀
                datetime.strptime(clock[:16], "%Y-%m-%d %H:%M")
                # 按 timeframe 取整分钟
                import math
                base_minute = int(clock[11:13]) * 60 + int(clock[14:16])
                bar_minute = math.floor(base_minute / max(1, int(tf))) * max(1, int(tf))
                bar_hour = bar_minute // 60
                bar_minute_s = bar_minute % 60
                return f"{clock[:10]} {bar_hour:02d}:{bar_minute_s:02d}"
            # 只有时间
            return ""
        except Exception:
            # 任何解析失败返回空——handler 会因为 bar_id 空而跳过
            return ""

    def _stop_ctp_md(self) -> None:
        """释放 CTP 行情 client。stop() 和主循环退出时都调一下，别留下后台线程。"""
        client = self._md_client
        self._md_client = None
        if client is None:
            return
        try:
            client.close()
            logger.info("CTP 行情 client 已释放")
        except Exception as exc:  # noqa: BLE001
            logger.warning("释放 CTP 行情 client 出错（忽略）: {}", exc)

    def stop(self) -> None:
        """请求停止主循环（供图形界面使用）。"""
        if self._stop_requested_at is None:
            self._stop_requested_at = time.monotonic()
        self._running = False
        logger.info("已请求停止机器人主循环")

    def post_command(self, name: str, **data: Any) -> bool:
        """界面/脚本下发命令；常驻主循环按 FIFO 处理。返回 False 表示队列已满。"""
        return self.commands.post(name, data)

    def _handle_command(self, command: Command) -> None:
        """执行一条命令。命令在调度线程里同步执行，不改变风控与报单顺序。"""
        if command.name == STOP:
            self.stop()
            return
        if command.name == FLATTEN:
            self._flatten_pending = True
            self.flatten_if_due(force=True)
            return
        if command.name == SCAN:
            # 主循环拿到 SCAN 会把下一拍提前到立即执行，这里不重复扫描。
            logger.info("收到立即扫描命令")
            return
        if command.name == EXECUTE:
            # 行情/事件线程只排队；真正报单只在调度线程走风控链。
            decision = command.data.get("decision")
            reason = str(command.data.get("reason") or "")
            if decision is None:
                logger.warning("EXECUTE 命令缺少 decision，已忽略（{}）", reason)
                return
            try:
                self._execute(decision)
            except Exception as exc:  # noqa: BLE001
                # 和扫描路径同一套兜底：还没点出去就放开信号标记、下一根还能重试；
                # 已经点出去就按「委托结果未知」熔断，等人工核对。
                dispatch_started = bool(getattr(self, "_order_dispatch_started", False))
                if not dispatch_started:
                    releaser = getattr(self, "_release_signal_mark", None)
                    if callable(releaser) and decision is not None:
                        try:
                            releaser(decision)
                        except Exception:  # noqa: BLE001
                            pass
                else:
                    try:
                        self._halt_on_unknown_dispatch(exc)
                    except Exception:  # noqa: BLE001
                        pass
                logger.warning("EXECUTE 命令执行失败（{}）: {}", reason or "未注明", exc)
            return
        logger.warning("未知命令 {}，已忽略", command.name)

    def wait_stopped(self, timeout: float = 15.0) -> bool:
        """等待主循环真正结束并完成落盘。"""
        return self._stopped.wait(timeout)

    @property
    def is_running(self) -> bool:
        """是否仍在主循环中。"""
        return self._running

    def run_forever(self) -> None:
        """阻塞运行：定时登录 + 周期扫描。Ctrl+C 或 stop() 退出。"""
        # 启动时先跑一次磁盘 housekeeping（成熟系统惯例）：
        # 清旧日志、CTP 连接残留、state .bak 轮转、过期 K 线缓存。
        # 幂等安全，删不掉就跳过，不会影响交易。
        try:
            from src.utils.workspace_paths import WorkspacePaths
            from src.utils.workspace_ports import HousekeepingPort

            paths = getattr(self, "paths", None) or WorkspacePaths.from_root(Path(self.root))
            # 兼容旧字段 logs_dir；重构后统一走 WorkspacePaths.logs
            custom_logs = getattr(self, "logs_dir", None)
            if custom_logs:
                logs = Path(custom_logs)
                if logs != paths.logs:
                    paths = paths.with_logs(logs)
            HousekeepingPort(paths).run(
                keep_symbols=list(getattr(self, "symbols", None) or []),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("磁盘清理跳过（不影响交易）: {}", exc)

        caps = self.trader_capabilities
        # GUI 通道只交易「当前选中」这一个品种，关注列表留多少都不影响启动。
        # 扫描清单可能多于 1 个（选中品种 + 已有持仓），那是为了给旧仓止损/清仓，不参与开仓。

        # 告警外发（默认关）。配置写错只降级成本地告警，不影响扫描。
        from src.ops.notify import configure as configure_notify

        configure_notify(self.cfg)
        self._check_guardian_actions()
        # 实盘先看休市日历够不够用：缺年份就禁止开仓，但不影响止损与清仓。
        self._check_holiday_calendar()
        self.setup_schedule()
        self._stopped.clear()
        # P2 发件箱：先把上次没入账的成交补进账本，再启动异步消费线程。
        # 失败只记日志，不拦住交易；下次启动会继续补。
        try:
            from src.account.outbox import enqueue_order_stage, recover_pending, start_dispatcher
            from src.account.signal_book import apply_outbox_event
            from src.trader.order_timeline import set_record_listener

            def _record_order(row: dict[str, Any]) -> None:
                enqueue_order_stage(self.root, row)

            set_record_listener(_record_order)
            recover_pending(self.root, lambda event: apply_outbox_event(self.root, event))
            start_dispatcher(self.root, lambda event: apply_outbox_event(self.root, event))
        except Exception as exc:  # noqa: BLE001
            logger.exception("发件箱启动失败，继续直接记账: {}", exc)
        self._running = True
        # ── L2：on_start（进入主循环前，通知策略开始运行） ────────
        try:
            hook = getattr(self.strategy, "on_start", None)
            if callable(hook):
                hook()
                logger.info("策略 on_start 完成")
        except Exception as exc:  # noqa: BLE001 - on_start 失败不拦启动
            logger.exception("策略 on_start 失败，继续运行: {}", exc)
        # 第一轮扫描才允许回溯补开仓；上次退出留下持仓时先不补，等对账恢复后再按需开。
        self._catch_up_pending = not bool(getattr(self, "_unprotected_resume", False))
        logger.info(
            "机器人启动 | dry_run={} | 扫描={} | 关注={} | 周期={} | 扫描间隔={}s | 模式={}",
            self.cfg.get("dry_run"),
            self.scan_symbols,
            self.symbols,
            period_label(str(self.strategy.timeframe)),
            self.scan_interval,
            getattr(self.strategy, "__class__", type(self.strategy)).__name__,
        )
        logger.info(
            "执行通道: {} | 查持仓={} 查委托={} 确认成交={} 窗口点击={}",
            type(self.trader).__name__,
            caps.can_query_positions,
            caps.can_query_orders,
            caps.confirms_fill,
            caps.window_driven,
        )

        # 挂机防休眠：否则电脑一睡，扫描与 GUI 点击都会停
        from src.utils.keepalive import KeepAwake

        keep_display = bool((self.cfg.get("runtime") or {}).get("keep_display_awake", True))
        keepalive = KeepAwake(keep_display=keep_display)
        keepalive.start()

        # 心跳看门狗：界面关掉、扫描卡住时也能自己留证据并暂停报单。
        self._start_watchdog()

        from src.login.prepare import startup_should_login

        # 准备按钮刚刚登录过，这里再登录会把交易菜单再点开一次。
        if caps.orders_via_broker:
            # 柜台通道自己登录 CTP，不再点交易软件。连不上时 logged_in 保持 False，下一轮重试。
            self._gui_price_ready = True
            self._arm_ctp()
        elif startup_should_login(self.cfg):
            self.do_login()
            self._arm_ctp()
        else:
            logger.info("启动前刚刚登录过，常驻不再登录第二次。只核对对手价。")
            self.logged_in = True
            self._arm_order_price()
            self._arm_ctp()

        # CTP 行情订阅：trader 是 CTP 通道且有 md_front 时启用，tick 一来就 publish TICK_UPDATE。
        # 模拟盘（dry_run=True）或 md_front 没填时跳过——scan_interval 继续跑形成轮询。
        if not caps.orders_via_broker:
            self._md_client = None
        elif self.cfg.get("dry_run", True):
            self._md_client = None
            logger.info("模拟开关开着，CTP 行情不订阅；盘中止损仍靠 scan_interval 轮询")
        else:
            self._try_start_ctp_md()

        # 清仓改成定时触发：先算好下一次钟点，平时每秒只比一次时间，不重复跑策略。
        # 启动时已经在清仓窗口里，就把定时器设成现在，先平一次再说。
        try:
            in_window = self._any_flatten_due()
        except Exception:  # noqa: BLE001
            in_window = False
        flatten_at = datetime.now() if in_window else self._next_flatten_at()

        try:
            # P2：第一拍立即扫描；之后由命令队列的超时等待驱动，不再每秒 sleep。
            next_scan_at = time.monotonic()
            _loop_tick = 0
            while self._running:
                try:
                    schedule.run_pending()
                    wait = max(0.0, min(1.0, next_scan_at - time.monotonic()))
                    command = self.commands.get(timeout=wait)
                    flatten_from_command = False
                    if command is not None:
                        self._handle_command(command)
                        if command.name == SCAN:
                            next_scan_at = 0.0
                        elif command.name == FLATTEN:
                            flatten_from_command = True
                    if not flatten_from_command and flatten_at is not None and datetime.now() >= flatten_at:
                        if not self._flatten_pending:
                            # 刚到清仓钟点：开一轮新的清仓待办（允许重新尝试）。
                            self._flatten_pending = True
                            self.flatten_if_due(force=True)
                        else:
                            # 上一轮没平掉：继续重试，不受 10 分钟窗口限制。
                            self.flatten_if_due()
                        if self._flatten_pending:
                            flatten_at = datetime.now() + timedelta(seconds=self._flatten_retry_sec)
                        else:
                            flatten_at = self._next_flatten_at()
                    if self._running and time.monotonic() >= next_scan_at:
                        self.scan_once()
                        # 可选：日盘收完后自动复盘并推送。放到后台，不挡下一轮扫描。
                        self._maybe_auto_review()
                        # 可选：当日最后收盘后预约关机（有夜盘不会在下午就关）
                        self._maybe_shutdown_after_close()
                        # 固定节拍：不是 time.monotonic() + interval（那会把 reconcile_ctp 耗时加进去），
                        # 而是 next_scan_at += interval，让调度节奏稳定在 scan_interval 间隔上。
                        # 万一某轮 scan 花了超过 interval，立即补进下一轮，不积压。
                        interval = max(self.scan_interval, 1)
                        next_scan_at += interval
                        if time.monotonic() >= next_scan_at:
                            next_scan_at = time.monotonic() + interval
                except Exception as exc:  # noqa: BLE001
                    # 单轮异常不能让常驻线程整体退出（磁盘、登录、日志都可能偶发失败）。
                    self.last_error = str(exc)
                    logger.exception("主循环这一轮异常，5 秒后继续: {}", exc)
                    try:
                        self._record_event("loop_error", error=str(exc))
                    except Exception:  # noqa: BLE001
                        pass
                    time.sleep(5)
        except KeyboardInterrupt:
            logger.info("收到键盘退出信号")
        finally:
            self._running = False
            self._stop_ctp_md()
            try:
                keepalive.stop()
            except Exception:
                logger.exception("停止防休眠失败")
            # 先停看门狗、再写退出标记，最后才关交易通道。
            try:
                self._stop_watchdog()
            except Exception:  # noqa: BLE001
                logger.exception("停止看门狗失败")
            try:
                self._write_unprotected_flag("clean_exit")
            except Exception:  # noqa: BLE001
                logger.exception("写退出保护标记失败")
            try:
                from src.account.outbox import stop_dispatcher
                from src.trader.order_timeline import set_record_listener

                stop_dispatcher(self.root)
                set_record_listener(None)
            except Exception:  # noqa: BLE001
                logger.exception("停止发件箱消费线程失败")
            try:
                if hasattr(self.trader, "shutdown"):
                    self.trader.shutdown()
            except Exception:
                logger.exception("关闭交易通道失败")
            # ── L2：on_stop（交易通道关闭后，通知策略清理资源） ────────
            try:
                hook = getattr(self.strategy, "on_stop", None)
                if callable(hook):
                    hook()
                    logger.info("策略 on_stop 完成")
            except Exception:  # noqa: BLE001 - on_stop 失败不影响退出
                logger.exception("策略 on_stop 失败")
            try:
                self._persist_state()
            finally:
                self._stopped.set()
                logger.info("机器人已停止")
                self._record_event("shutdown")


    def _maybe_auto_review(self) -> None:
        """开关打开时，收盘后在后台生成复盘并推送。失败不影响扫描。"""
        now = time.monotonic()
        if now - self._auto_review_checked_at < 60:
            return
        self._auto_review_checked_at = now
        try:
            from src.review.auto_push import start_background

            start_background(self.cfg, self.root)
        except Exception as exc:  # noqa: BLE001
            logger.warning("收盘后自动复盘没有启动: {}", exc)

    def _maybe_shutdown_after_close(self) -> None:
        """
        若配置开启，则在「当日最后一节收盘」后预约 Windows 关机，并停止机器人循环。
        """
        rt = self.cfg.get("runtime") or {}
        if not bool(rt.get("auto_shutdown_after_close", False)):
            return
        today = datetime.now().strftime("%Y-%m-%d")
        if self._shutdown_armed_date == today:
            return

        from src.utils.shutdown import ready_for_shutdown, schedule_windows_shutdown

        # flatten_times 来源（LegRouter.__getattr__ 已收窄，flatten_times 这类不再委托 primary 腿）：
        # 单品种：策略实例自身 flatten_times → 再 fallback 到组合全局 cfg
        # 多品种：从 _symbol_flatten_clocks 取所有品种的清仓时间并集
        raw_flatten: list[Any] = []
        if self._multi_symbol_enabled():
            seen_flat: set[str] = set()
            for name in self.scan_symbols:
                for text in self._symbol_flatten_clocks(name):
                    key = str(text)[:5]
                    if key and key not in seen_flat:
                        seen_flat.add(key)
                        raw_flatten.append(key)
            sessions_for_check: Any = []
            for name in self.scan_symbols:
                sessions_for_check.extend(self._symbol_sessions_for(name) or [])
        else:
            # 单品种：先试策略实例（非 LegRouter 时能拿到；LegRouter 上返回 None）
            raw_flatten = list(getattr(self.strategy, "flatten_times", None) or [])
            # fallback 到组合全局
            if not raw_flatten:
                raw_flatten = list((self.cfg.get("strategy") or {}).get("flatten_times") or [])
            sessions_for_check = getattr(self, "sessions", None)
        flat_s: list[str] = []
        for x in raw_flatten:
            if hasattr(x, "strftime"):
                flat_s.append(x.strftime("%H:%M"))
            else:
                flat_s.append(str(x))
        ok, why = ready_for_shutdown(
            sessions=sessions_for_check,
            flatten_times=flat_s or list((self.cfg.get("strategy") or {}).get("flatten_times") or []),
            grace_minutes=int(rt.get("shutdown_grace_minutes", 5)),
            has_position=self._has_any_position(),
        )
        if not ok:
            if "未平仓位" in why:
                logger.info("{}，继续持仓运行", why)
            return

        delay = int(rt.get("shutdown_delay_sec", 180))
        self._shutdown_armed_date = today
        logger.warning("收盘后关机条件满足：{} → 开始预约关机", why)
        success, msg = schedule_windows_shutdown(delay)
        if success:
            logger.warning("{}", msg)
            self._record_event("auto_shutdown_scheduled", delay_sec=delay, reason=why)
            # 先停机器人，再等系统倒计时关机（防休眠也会在 finally 里释放）
            self._running = False
        else:
            logger.error("收盘后关机失败: {}", msg)
            self._shutdown_armed_date = ""  # 允许下一轮重试
            self.last_error = msg
