"""
发单前的风控链。

功能：只回答「要不要做」，不真正下单。执行器只负责「怎么做」。
原理：责任链按固定顺序逐条检查，任一不通过就停。规则顺序和常驻原来的判断一致，
避免重构后开仓机会对不上。
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any, Callable

from loguru import logger


@dataclass(frozen=True)
class TradeIntent:
    """准备发单时的只读意图。不把整个机器人对象传来传去。"""

    symbol: str
    side: str
    volume: int
    # 组合风险热度按「入场价到止损价」算这一笔的最大亏损；平仓不看这两个值。
    entry_price: float = 0.0
    stop_price: float = 0.0
    bar_id: str = ""
    orders_paused: bool = False
    ledger_failed: bool = False
    already_sent_this_bar: bool = False
    # 本根已平过仓（人工/策略）。所有引擎共用：等下一根已收盘K线，禁止立刻补仓。
    bar_consumed: bool = False
    # 通道能力：柜台能查持仓/委托，才需要未完成委托和对账这几道闸门。
    can_query_positions: bool = False
    can_query_orders: bool = False
    confirms_fill: bool = False
    has_working_order: bool = False
    blocks_new_opens: bool = False
    books_note: str = ""
    detail: str = ""
    force: bool = False
    # 策略连续多日偏离回测。只在配置打开停开闸时由调度器置真，只拦开新仓。
    health_blocked: bool = False
    health_block_reason: str = ""
    # 三层风控（61.4）：腿名。runner 构建 TradeIntent 时填入。
    leg_name: str = ""


@dataclass(frozen=True)
class GateResult:
    """风控链的结论。ok=True 才能交给执行器。"""

    ok: bool
    code: str
    reason: str = ""


def _is_open(side: str) -> bool:
    return str(side or "") in {"buy_open", "sell_open"}


def _paused(intent: TradeIntent, _risk: Any) -> GateResult | None:
    # 暂停只拦开新仓。止损、反手平仓、收盘清仓仍要能发。
    if intent.orders_paused and _is_open(intent.side):
        return GateResult(False, "order_paused", "已暂停报单，本笔没有发出")
    return None


def _health(intent: TradeIntent, _risk: Any) -> GateResult | None:
    # 策略健康只停开新仓。已有仓的止损、反手和收盘清仓必须照常发出去。
    if intent.health_blocked and _is_open(intent.side):
        return GateResult(
            False,
            "strategy_health",
            intent.health_block_reason or "策略连续偏离最近回测，按配置停开新仓",
        )
    return None


def _ledger(intent: TradeIntent, _risk: Any) -> GateResult | None:
    if intent.ledger_failed and _is_open(intent.side):
        return GateResult(
            False,
            "ledger_error_block",
            "信号账户上一次写入失败，暂不允许开新仓；平仓不受影响。请检查磁盘空间和 data 目录权限。",
        )
    return None


def _dedup(intent: TradeIntent, _risk: Any) -> GateResult | None:
    if not _is_open(intent.side) or not intent.bar_id:
        return None
    if intent.bar_consumed:
        return GateResult(
            False,
            "order_wait_next_bar",
            "本根信号已经平过仓，等下一根已收盘K线再评估，不会立刻补仓",
        )
    if intent.already_sent_this_bar:
        return GateResult(False, "order_dedup", "这根K线已经发过开仓单，跳过重复发单")
    return None


def _volume(intent: TradeIntent, _risk: Any) -> GateResult | None:
    if int(intent.volume or 0) <= 0:
        if _is_open(intent.side):
            return GateResult(False, "size_skip", intent.detail or "仓位为0，跳过开仓")
        return GateResult(
            False,
            "close_skip_no_position",
            intent.detail or "策略要求平仓，但程序账上无持仓，跳过",
        )
    return None


def _working(intent: TradeIntent, _risk: Any) -> GateResult | None:
    """有未完成委托时的闸门。

    拦开新仓 + 同方向加仓，不拦平仓/止损/收盘清仓。
    平仓/止损必须能发出去，哪怕上一笔还没最终回报——
    那上一笔自然会被柜台拒掉（已有反向持仓），
    或被后来的成交回报覆盖。拦截只会让止损/清仓越拖越危险。
    """
    if intent.can_query_orders and intent.has_working_order and _is_open(intent.side):
        return GateResult(False, "order_working", "上一笔还没有最终回报，先不报新单")
    return None


def _books(intent: TradeIntent, _risk: Any) -> GateResult | None:
    if intent.can_query_positions and _is_open(intent.side) and intent.blocks_new_opens:
        return GateResult(
            False,
            "risk_block",
            intent.books_note or "柜台对账未通过",
        )
    return None


def _guardian(intent: TradeIntent, risk: Any) -> GateResult | None:
    """RiskGuardian / RiskService 兼容闸（发单前）。

    常驻已挂 GlobalRiskManager 时（risk.global_mgr 非空）：
      - Guardian 的**任何熔断**都要拦开仓：账户级日亏由 Guardian 按柜台/账本
        日盈亏判定，GRM Layer 1 只是逐腿成交盈亏，不能替代账户级日亏；
        系统级熔断（意图写失败、心跳过期等）也只有这里管。
      - 未熔断时，开仓间隔/每日次数/冷却/逐腿日亏交给后面的 _global_risk。
      - 回测未挂 GRM：仍走完整 evaluate/allow。
    """
    guardian = getattr(risk, "guardian", risk)
    halted = bool(getattr(guardian, "halted", False))

    # 1) 任何熔断都拦开仓；平仓/止损永远放行。
    if halted and _is_open(intent.side):
        reason = str(getattr(guardian, "halt_reason", "") or "系统熔断")
        return GateResult(False, "risk_block", reason)

    # 2) 常驻已挂 GRM → 节奏/逐腿检查交给 _global_risk，这里不重复
    if getattr(risk, "global_mgr", None) is not None:
        return None

    # 3) 回测 / 旧路径：完整 Guardian
    evaluate = getattr(risk, "evaluate", None)
    if callable(evaluate):
        ok, reason = evaluate(intent)
    else:
        allow = getattr(risk, "allow", None)
        if allow is None:
            return None
        kwargs: dict[str, Any] = {"symbol": intent.symbol}
        try:
            params = inspect.signature(allow).parameters
            if "force" in params:
                kwargs["force"] = bool(intent.force)
        except (TypeError, ValueError):
            pass
        ok, reason = allow(intent.side, int(intent.volume), **kwargs)
    if not ok:
        return GateResult(False, "risk_block", str(reason or "风控拒绝"))
    return None


def _portfolio(intent: TradeIntent, risk: Any) -> GateResult | None:
    # 组合闸门排在单账号闸门之后：先看本账号，再看跨品种/跨账号敞口。
    check = getattr(risk, "evaluate_portfolio", None)
    if not callable(check):
        return None
    ok, code, reason = check(intent)
    if not ok:
        return GateResult(False, str(code or "portfolio_block"), str(reason or "组合敞口超限"))
    return None


def _global_risk(intent: TradeIntent, risk: Any) -> GateResult | None:
    """常驻主风控：GlobalRiskManager 三层（腿日亏/热度/组合）。

    排在 _guardian 之后。有 GRM 时开仓拦截以本闸为准；无 GRM（回测）则跳过。
    """
    mgr = getattr(risk, "global_mgr", None)
    if mgr is None:
        return None
    leg_name = getattr(intent, "leg_name", "") or getattr(risk, "primary_leg", "")
    if not leg_name:
        # 旧 TradeIntent 没有 leg_name，先按 symbol 兜底，实际 runner 接入时会补
        leg_name = intent.symbol
    side = intent.side
    is_open = _is_open(side)
    # force 开仓跳过所有层
    if intent.force and is_open:
        return None
    try:
        ok, reason = mgr.can_open(
            leg_name=leg_name,
            symbol=intent.symbol,
            side=side,
            volume=int(intent.volume or 0),
            force=intent.force,
        )
    except Exception as exc:  # noqa: BLE001 - 风控异常按开仓失败关闭
        logger.warning("[GlobalRiskManager] can_open 抛异常，按开仓失败关闭: {}", exc)
        if is_open:
            return GateResult(
                False,
                "global_risk_error",
                f"三层风控异常，按开仓失败关闭：{exc}",
            )
        return None
    if not ok:
        return GateResult(
            False,
            "global_risk_block",
            f"三层风控拦截: {reason}",
        )
    # 开仓放行即记一次下单节奏（间隔/每日次数），否则 Layer 1 的这两个限制
    # 在实盘（旧 Guardian 节奏检查被跳过）永远不会触发。
    if is_open and not intent.force:
        try:
            mgr.record_order_submitted(leg_name=leg_name)
        except Exception as exc:  # noqa: BLE001 - 计数失败不拦已放行的单
            logger.warning("[GlobalRiskManager] record_order_submitted 失败: {}", exc)
        saver = getattr(risk, "save_state", None)
        if callable(saver):
            try:
                saver()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[GlobalRiskManager] 下单节奏状态保存失败: {}", exc)
    return None


def _budget(intent: TradeIntent, risk: Any) -> GateResult | None:
    """账户级风险预算闸：回撤阶梯暂停 / 1 手账户单腿模式。平仓永远放行。"""
    if not _is_open(intent.side):
        return None
    state = getattr(risk, "risk_budget", None)
    if not isinstance(state, dict) or not state.get("enabled", True):
        return None
    if state.get("paused"):
        reason = str(state.get("pause_reason") or "账户回撤阶梯暂停开新仓")
        return GateResult(False, "risk_budget", reason)
    cap = state.get("max_concurrent_legs")
    if cap is None:
        return None
    try:
        cap_int = int(cap)
    except (TypeError, ValueError):
        return None
    positions = getattr(risk, "positions", None) or {}
    symbol_key = str(intent.symbol or "").strip().lower()
    held_other = 0
    same_held = False
    for key, value in positions.items():
        try:
            lots = abs(int(value or 0))
        except (TypeError, ValueError):
            lots = 0
        if lots <= 0:
            continue
        if str(key).strip().lower() == symbol_key:
            same_held = True
        else:
            held_other += 1
    if not same_held and held_other >= cap_int:
        return GateResult(
            False,
            "risk_budget",
            f"回撤阶梯限制同时持有{cap_int}条腿（当前已持{held_other}条），暂停开新腿",
        )
    return None


# 发单前两段：先拦暂停/记账/重复信号，执行器可能还要先平反向仓，再拦手数和柜台。
# 顺序必须和常驻原来的判断一致，不能对调。
EARLY_RULES: tuple[Callable[[TradeIntent, Any], GateResult | None], ...] = (
    _paused,
    _health,
    _ledger,
    _dedup,
)
SEND_RULES: tuple[Callable[[TradeIntent, Any], GateResult | None], ...] = (
    _volume,
    _working,
    _books,
    _guardian,
    _portfolio,
    _global_risk,
    _budget,
)


def _run(intent: TradeIntent, risk: Any, rules: tuple[Callable[..., GateResult | None], ...]) -> GateResult:
    for rule in rules:
        hit = rule(intent, risk)
        if hit is not None and not hit.ok:
            return hit
    return GateResult(True, "pass", "通过")


def _audit(risk: Any, gate: str, intent: TradeIntent, result: GateResult) -> None:
    recorder = getattr(risk, "record_decision", None)
    if not callable(recorder):
        return
    try:
        recorder(gate, intent, result)
    except Exception as exc:  # noqa: BLE001
        # 决策留痕是同步旁路，写坏也不能把原本的放行/拒绝结果反过来。
        logger.warning("风控决策留痕失败: {}", exc)


def run_early_gates(intent: TradeIntent, risk: Any) -> GateResult:
    """暂停开新仓、记账失败、同一根 K 线重复开仓。平仓不看暂停。还没算手数、也还没反手。"""
    result = _run(intent, risk, EARLY_RULES)
    if not result.ok:
        _audit(risk, "early", intent, result)
    return result


def run_send_gates(intent: TradeIntent, risk: Any) -> GateResult:
    """手数、上线阶段、未完成委托、持仓对账、日亏损与频率、组合敞口。通过后才允许真正发单。"""
    result = _run(intent, risk, SEND_RULES)
    _audit(risk, "send", intent, result)
    return result


def run_pretrade_gates(intent: TradeIntent, risk: Any) -> GateResult:
    """
    整条链（测试和没有反手步骤时用）。

    执行器看到 ok 之后才组报单，不再自己判断「今天还能不能开」。
    """
    early = run_early_gates(intent, risk)
    if not early.ok:
        return early
    return run_send_gates(intent, risk)
