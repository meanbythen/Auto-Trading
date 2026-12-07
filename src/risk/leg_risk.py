"""Layer 1: 腿级风控（Per-Leg Risk）.

每条策略实例一条腿（leg），有独立的风控参数和状态。
每条腿的日亏、回撤、熔断**和其他腿隔离**——这是单品种风控遗留体系的核心缺陷之一。

设计原则：
1. Policy / State / evaluate() / apply_fill() 四件套，和 rules.py 同风格。
2. evaluate() 是纯函数：相同 Policy + State + 相同请求 → 相同结果。
3. apply_fill() 返回新 State，不修改传入对象，便于状态回放。
4. 腿的身份由 leg_name（比如 "sar_trend_lh2703"）标识。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class LegRiskPolicy:
    """单腿风控配置。0 / None / False 表示该维度不限。"""

    leg_name: str = "_default"

    # --- 腿级熔断 ---
    max_daily_loss: float = 0.0          # 该腿当日最大亏损（毛盈亏，不含手续费）
    max_drawdown_pct: float = 0.0        # 该腿权益从历史 peak 的最大回撤 %

    # --- 腿级节奏 ---
    min_order_interval_sec: int = 0       # 该腿下单间隔
    max_orders_per_day: int = 0          # 该腿日开仓次数

    # --- 腿级冷却期 ---
    cool_down_after_consecutive_losses: int = 0  # 连续亏 N 笔后冷却
    cool_down_duration_sec: int = 600            # 冷却时长

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None, leg_name: str = "_default") -> "LegRiskPolicy":
        """从 config.yaml 片段构建，缺省全 0（不限）。"""
        r = raw or {}
        return cls(
            leg_name=leg_name,
            max_daily_loss=float(r.get("max_daily_loss") or 0),
            max_drawdown_pct=float(r.get("max_drawdown_pct") or 0),
            min_order_interval_sec=int(r.get("min_order_interval_sec") or 0),
            max_orders_per_day=int(r.get("max_orders_per_day") or 0),
            cool_down_after_consecutive_losses=int(r.get("cool_down_after_consecutive_losses") or 0),
            cool_down_duration_sec=int(r.get("cool_down_duration_sec") or 0),
        )


@dataclass
class LegRiskState:
    """单腿运行时状态。"""

    # 腿标识
    leg_name: str = "_default"

    # 当日盈亏、回撤
    daily_pnl: float = 0.0           # 该腿今日已实现盈亏
    equity_peak: float = 0.0         # 该腿权益历史峰值（用于算 max_drawdown）
    current_equity: float = 0.0       # 当前权益（peak 只升不降）

    # 今日下单节奏
    open_orders_today: int = 0
    last_order_ts: float = 0.0

    # 熔断 / 冷却
    halted: bool = False
    halt_reason: str = ""
    halt_kind: str = ""               # daily_loss / drawdown / cool_down / manual
    cool_down_until_ts: float = 0.0

    # 冷却计数
    consecutive_losses: int = 0

    def drawdown_pct(self) -> float:
        """当前回撤比例（%）。peak=0 或 current >= peak 时返回 0。"""
        if self.equity_peak <= 0 or self.current_equity >= self.equity_peak:
            return 0.0
        return (self.equity_peak - self.current_equity) / self.equity_peak * 100.0


# ─── 纯函数 ───────────────────────────────────────────────────────────────

def _check_daily_loss(policy: LegRiskPolicy, state: LegRiskState) -> str:
    limit = abs(float(policy.max_daily_loss or 0))
    if limit <= 0:
        return ""
    if state.daily_pnl <= -limit:
        return f"腿[{policy.leg_name}]当日亏损 {state.daily_pnl:.2f} 已超限额 {limit:.2f}"
    return ""


def _check_drawdown(policy: LegRiskPolicy, state: LegRiskState) -> str:
    limit = float(policy.max_drawdown_pct or 0)
    if limit <= 0:
        return ""
    dd = state.drawdown_pct()
    if dd >= limit:
        return f"腿[{policy.leg_name}]回撤 {dd:.1f}% 已超限额 {limit:.1f}%"
    return ""


def _check_cool_down(state: LegRiskState, now: float) -> str:
    if not state.halted:
        return ""
    if state.halt_kind != "cool_down":
        return ""
    if now < state.cool_down_until_ts:
        remain = int(state.cool_down_until_ts - now)
        return f"腿[{state.leg_name}]冷却中，剩余 {remain}s"
    return ""


def _check_order_interval(policy: LegRiskPolicy, state: LegRiskState, now: float) -> str:
    need = int(policy.min_order_interval_sec or 0)
    if need <= 0:
        return ""
    last = float(state.last_order_ts or 0)
    if last and (now - last) < need:
        wait = max(1, int(need - (now - last)))
        return f"腿[{policy.leg_name}]距上一笔下单不足 {need}s，再等 {wait}s"
    return ""


def _check_daily_orders(policy: LegRiskPolicy, state: LegRiskState) -> str:
    limit = int(policy.max_orders_per_day or 0)
    if limit <= 0:
        return ""
    if state.open_orders_today >= limit:
        return f"腿[{policy.leg_name}]今日开仓 {state.open_orders_today} 笔已达上限 {limit}"
    return ""


def evaluate_open(
    policy: LegRiskPolicy,
    state: LegRiskState,
    *,
    now: float,
) -> tuple[bool, str]:
    """评估该腿此刻能不能开仓。纯函数，不改状态。"""
    reason = _check_cool_down(state, now) \
        or _check_daily_loss(policy, state) \
        or _check_drawdown(policy, state) \
        or _check_order_interval(policy, state, now) \
        or _check_daily_orders(policy, state)
    if reason:
        return False, reason
    return True, "通过"


def evaluate_close(
    policy: LegRiskPolicy,
    state: LegRiskState,
    *,
    now: float,
) -> tuple[bool, str]:
    """平仓始终放行——即使腿已经熔断，也要允许平仓减仓。"""
    return True, "通过"


# ─── 状态更新 ─────────────────────────────────────────────────────────────

def record_open(state: LegRiskState, *, now: float) -> LegRiskState:
    """开仓调用：更新下单节奏计数。"""
    return LegRiskState(
        leg_name=state.leg_name,
        daily_pnl=state.daily_pnl,
        equity_peak=state.equity_peak,
        current_equity=state.current_equity,
        open_orders_today=state.open_orders_today + 1,
        last_order_ts=now,
        halted=state.halted,
        halt_reason=state.halt_reason,
        halt_kind=state.halt_kind,
        cool_down_until_ts=state.cool_down_until_ts,
        consecutive_losses=state.consecutive_losses,
    )


def record_fill(
    state: LegRiskState,
    pnl: float,
    *,
    equity_after_fill: float | None = None,
) -> LegRiskState:
    """成交后更新盈亏和权益。"""
    new_daily = state.daily_pnl + pnl
    new_consec = (state.consecutive_losses + 1) if pnl < 0 else 0
    new_equity = equity_after_fill if equity_after_fill is not None else state.current_equity + pnl
    new_peak = max(state.equity_peak, new_equity)
    return LegRiskState(
        leg_name=state.leg_name,
        daily_pnl=new_daily,
        equity_peak=new_peak,
        current_equity=new_equity,
        open_orders_today=state.open_orders_today,
        last_order_ts=state.last_order_ts,
        halted=state.halted,
        halt_reason=state.halt_reason,
        halt_kind=state.halt_kind,
        cool_down_until_ts=state.cool_down_until_ts,
        consecutive_losses=new_consec,
    )


def trigger_cool_down(
    state: LegRiskState,
    policy: LegRiskPolicy,
    *,
    now: float,
) -> LegRiskState:
    """连续亏损触发冷却。"""
    limit = int(policy.cool_down_after_consecutive_losses or 0)
    duration = int(policy.cool_down_duration_sec or 0)
    if limit <= 0 or duration <= 0:
        return state
    if state.consecutive_losses < limit:
        return state
    return LegRiskState(
        leg_name=state.leg_name,
        daily_pnl=state.daily_pnl,
        equity_peak=state.equity_peak,
        current_equity=state.current_equity,
        open_orders_today=state.open_orders_today,
        last_order_ts=state.last_order_ts,
        halted=True,
        halt_reason=f"连续亏损 {state.consecutive_losses} 笔，冷却 {duration}s",
        halt_kind="cool_down",
        cool_down_until_ts=now + duration,
        consecutive_losses=state.consecutive_losses,
    )


def clear_cool_down(state: LegRiskState, *, now: float) -> LegRiskState:
    """冷却到期解除。"""
    if not state.halted or state.halt_kind != "cool_down" or now < state.cool_down_until_ts:
        return state
    return LegRiskState(
        leg_name=state.leg_name,
        daily_pnl=state.daily_pnl,
        equity_peak=state.equity_peak,
        current_equity=state.current_equity,
        open_orders_today=state.open_orders_today,
        last_order_ts=state.last_order_ts,
        halted=False,
        halt_reason="",
        halt_kind="",
        cool_down_until_ts=0.0,
        consecutive_losses=state.consecutive_losses,
    )


def reset_daily(state: LegRiskState) -> LegRiskState:
    """日切：把日相关的计数清零。熔断只有 daily_loss 自动解除，其他手动。"""
    halted = state.halted and state.halt_kind != "daily_loss"
    return LegRiskState(
        leg_name=state.leg_name,
        daily_pnl=0.0,
        equity_peak=state.equity_peak,
        current_equity=state.current_equity,
        open_orders_today=0,
        last_order_ts=0.0,
        halted=halted,
        halt_reason=state.halt_reason if halted else "",
        halt_kind=state.halt_kind if halted else "",
        cool_down_until_ts=state.cool_down_until_ts,
        consecutive_losses=0,
    )
