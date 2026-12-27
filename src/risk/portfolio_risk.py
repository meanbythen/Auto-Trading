"""Layer 3: 组合级风控（Portfolio Risk）.

跨腿跨品种的全局风控，看的是**整个组合**的汇总风险。
依赖 Layer 2 的 symbol_state（已聚合好各品种的多空手数）和历史收益序列（算 VaR/CVaR）。

三层分工：
  Layer 1 腿级：这条腿自己有没有炸
  Layer 2 品种级：同一品种多腿合计有没有超
  Layer 3 组合级：整个组合的净敞口、VaR、对冲比、风险预算

设计风格和 leg_risk.py / symbol_risk.py 一致：Policy / State / evaluate_* / record_*。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from src.risk.symbol_risk import SymbolRiskState


# ─── 数据模型 ─────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class PortfolioRiskPolicy:
    """组合级风控配置。"""

    # 敞口限额（% 总权益）
    max_net_exposure_pct: float = 0.0   # 组合净敞口占权益上限（0=不限）
    max_gross_exposure_pct: float = 0.0  # 组合毛敞口占权益上限（0=不限）

    # VaR / CVaR（% 总权益）
    max_var_95_pct: float = 0.0     # 日 95% VaR 上限
    max_cvar_95_pct: float = 0.0    # 日 95% CVaR 上限
    var_lookback_days: int = 60     # VaR 滚动窗口
    var_min_samples: int = 20       # 历史日盈亏至少这么多天才启用 VaR/CVaR 限额

    # 多空对冲比
    hedge_ratio_min: float = 0.0    # 多头/空头 下限（空头不能太轻）
    hedge_ratio_max: float = 0.0    # 多头/空头 上限（多头不能太轻）
    # 当毛敞口较小时跳过对冲比检查（避免"几乎空仓"时也被拦）
    hedge_ratio_min_gross_pct: float = 5.0

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "PortfolioRiskPolicy":
        r = raw or {}
        return cls(
            max_net_exposure_pct=float(r.get("max_net_exposure_pct") or 0),
            max_gross_exposure_pct=float(r.get("max_gross_exposure_pct") or 0),
            max_var_95_pct=float(r.get("max_var_95_pct") or 0),
            max_cvar_95_pct=float(r.get("max_cvar_95_pct") or 0),
            var_lookback_days=int(r.get("var_lookback_days") or 60),
            var_min_samples=int(r.get("var_min_samples") or 20),
            hedge_ratio_min=float(r.get("hedge_ratio_min") or 0),
            hedge_ratio_max=float(r.get("hedge_ratio_max") or 0),
            hedge_ratio_min_gross_pct=float(r.get("hedge_ratio_min_gross_pct") or 5),
        )


@dataclass
class PortfolioRiskState:
    """组合级运行时状态。"""

    # 当前权益（敞口计算的分母）
    equity: float = 0.0

    # 历史日盈亏序列（元组列表: (date_str, daily_pnl)）
    # 按日期升序，最新在最后
    daily_pnl_history: list[tuple[str, float]] = field(default_factory=list)

    # 当前组合总敞口（由 Layer 2 合并后刷新）
    net_lots: int = 0
    gross_lots: int = 0
    long_total_lots: int = 0
    short_total_lots: int = 0

    # 价值 proxy：Σ(lots_i × multiplier_i)，敞口计算的分子
    net_value_proxy: float = 0.0
    gross_value_proxy: float = 0.0


# ─── VaR / CVaR 计算 ──────────────────────────────────────────────────────

def historical_var_cvar(
    daily_pnls: list[float],
    *,
    confidence: float = 0.95,
) -> tuple[float, float]:
    """历史模拟法算 VaR 和 CVaR。

    daily_pnls: 日盈亏序列（盈利为正，亏损为负）。
    VaR: 左尾 (1-confidence) 分位数的绝对值（亏损额）。
    CVaR: 低于 VaR 的那部分的均值绝对值。
    返回 (VaR, CVaR)，都是正数。

    例子：过去 60 天日盈亏序列，95% VaR = 500 表示最差的 5% 日子里日亏超 500。
    """
    if len(daily_pnls) < 5:
        return 0.0, 0.0
    arr = np.array(daily_pnls, dtype=float)
    # VaR: (1-confidence) 分位数——左侧 tail 的起点
    var = float(np.percentile(arr, (1 - confidence) * 100))
    # CVaR: 低于 var 的那些的均值
    tail = arr[arr <= var]
    cvar = float(np.mean(tail)) if len(tail) > 0 else var
    # 转成正数表示亏损额
    return abs(var), abs(cvar)


# ─── 快照刷新（Layer 2 → Layer 3） ─────────────────────────────────────────

def refresh_portfolio_state(
    state: PortfolioRiskState,
    symbol_state: SymbolRiskState,
    *,
    multiplier: dict[str, float] | None = None,
    var_lookback_days: int = 60,
) -> PortfolioRiskState:
    """从 Layer 2 的 symbol_state 汇总出组合级敞口。"""
    multiplier = multiplier or {}
    net = 0
    gross = 0
    long_total = 0
    short_total = 0
    gross_value = 0.0
    net_value = 0.0
    for sym, snap in symbol_state.positions.items():
        net += snap.net
        gross += snap.gross
        long_total += snap.long_lots
        short_total += snap.short_lots
        mult = float(multiplier.get(sym, 10.0) or 10.0)
        gross_value += snap.gross * mult
        net_value += abs(snap.net) * mult
    # 截断历史日盈亏序列到 lookback
    history = state.daily_pnl_history[-var_lookback_days:]
    return PortfolioRiskState(
        equity=state.equity,
        daily_pnl_history=history,
        net_lots=net,
        gross_lots=gross,
        long_total_lots=long_total,
        short_total_lots=short_total,
        net_value_proxy=net_value,
        gross_value_proxy=gross_value,
    )


# ─── 纯函数评估 ───────────────────────────────────────────────────────────

def _check_net_exposure_pct(policy: PortfolioRiskPolicy, state: PortfolioRiskState) -> str:
    limit = float(policy.max_net_exposure_pct or 0)
    if limit <= 0:
        return ""
    if state.equity <= 0:
        return ""
    pct = state.net_value_proxy / state.equity * 100.0
    if pct > limit:
        return f"组合净敞口 {pct:.1f}% 已超限额 {limit:.1f}%"
    return ""


def _check_gross_exposure_pct(policy: PortfolioRiskPolicy, state: PortfolioRiskState) -> str:
    limit = float(policy.max_gross_exposure_pct or 0)
    if limit <= 0:
        return ""
    if state.equity <= 0:
        return ""
    gross_pct = state.gross_value_proxy / state.equity * 100.0
    if gross_pct > limit:
        return f"组合毛敞口 {gross_pct:.1f}% 已超限额 {limit:.1f}%"
    return ""


def _check_var(policy: PortfolioRiskPolicy, state: PortfolioRiskState) -> str:
    """用历史法 VaR 与限额比较。注意：historical_var_cvar 返回 (VaR, CVaR)，不能解包反了。"""
    limit_var = float(policy.max_var_95_pct or 0)
    if limit_var <= 0:
        return ""
    need = max(5, min(int(policy.var_min_samples or 20), int(policy.var_lookback_days or 60)))
    if state.equity <= 0 or len(state.daily_pnl_history) < need:
        return ""
    var, _cvar = _var_from_pnl(state, policy.var_lookback_days)
    pct = var / state.equity * 100.0
    if pct > limit_var:
        return f"组合 VaR(95%) {pct:.1f}% 已超限额 {limit_var:.1f}%"
    return ""


def _check_cvar(policy: PortfolioRiskPolicy, state: PortfolioRiskState) -> str:
    limit_cvar = float(policy.max_cvar_95_pct or 0)
    if limit_cvar <= 0:
        return ""
    need = max(5, min(int(policy.var_min_samples or 20), int(policy.var_lookback_days or 60)))
    if state.equity <= 0 or len(state.daily_pnl_history) < need:
        return ""
    cvar = _cvar_from_pnl(state, policy.var_lookback_days)
    pct = cvar / state.equity * 100.0
    if pct > limit_cvar:
        return f"组合 CVaR(95%) {pct:.1f}% 已超限额 {limit_cvar:.1f}%"
    return ""


def _var_from_pnl(state: PortfolioRiskState, lookback: int) -> tuple[float, float]:
    pnls = [p for _, p in state.daily_pnl_history[-lookback:]]
    return historical_var_cvar(pnls)


def _cvar_from_pnl(state: PortfolioRiskState, lookback: int) -> float:
    _, cvar = _var_from_pnl(state, lookback)
    return cvar


def _check_hedge_ratio(policy: PortfolioRiskPolicy, state: PortfolioRiskState) -> str:
    min_r = float(policy.hedge_ratio_min or 0)
    max_r = float(policy.hedge_ratio_max or 0)
    if min_r <= 0 and max_r <= 0:
        return ""
    if state.long_total_lots == 0 or state.short_total_lots == 0:
        # 只有空头或只有多头，跳过（除非只允许完全对冲）
        return ""
    gross_pct = state.gross_value_proxy / state.equity * 100.0 if state.equity > 0 else 0
    if gross_pct < policy.hedge_ratio_min_gross_pct:
        return ""  # 毛敞口太小，跳过对冲比
    ratio = state.long_total_lots / state.short_total_lots
    if min_r > 0 and ratio < min_r:
        return f"多空比 {ratio:.2f} 低于下限 {min_r}（空头过轻）"
    if max_r > 0 and ratio > max_r:
        return f"多空比 {ratio:.2f} 高于上限 {max_r}（多头过轻）"
    return ""


def evaluate_open(
    policy: PortfolioRiskPolicy,
    state: PortfolioRiskState,
    *,
    symbol: str | None = None,
    side: str | None = None,
    volume: int = 1,
) -> tuple[bool, str]:
    """评估组合此刻能不能开仓。纯函数。

    把本次下单的 volume 叠加到 state 上再评估——和 symbol_risk.py 同风格。
    net_value_proxy / gross_value_proxy 的 delta 用 state 里推的平均 multiplier proxy。
    """
    new_state = state
    if symbol and side:
        if side in ("buy_open", "long", "buy"):
            delta_long = volume
            delta_short = 0
        elif side in ("sell_open", "short", "sell"):
            delta_long = 0
            delta_short = volume
        else:
            delta_long = 0
            delta_short = 0
        # 用 state 推的平均 multiplier proxy（gross_value_proxy / gross_lots），兜底 10
        if state.gross_lots > 0:
            avg_mult = state.gross_value_proxy / state.gross_lots
        else:
            avg_mult = 10.0
        delta_net = abs(state.net_lots + delta_long - delta_short) - abs(state.net_lots)
        delta_net_value = delta_net * avg_mult
        delta_gross_value = (delta_long + delta_short) * avg_mult
        new_state = PortfolioRiskState(
            equity=state.equity,
            daily_pnl_history=state.daily_pnl_history,
            net_lots=state.net_lots + delta_long - delta_short,
            gross_lots=state.gross_lots + delta_long + delta_short,
            long_total_lots=state.long_total_lots + delta_long,
            short_total_lots=state.short_total_lots + delta_short,
            net_value_proxy=state.net_value_proxy + delta_net_value,
            gross_value_proxy=state.gross_value_proxy + delta_gross_value,
        )

    reason = _check_net_exposure_pct(policy, new_state) \
        or _check_gross_exposure_pct(policy, new_state) \
        or _check_var(policy, state) \
        or _check_cvar(policy, state) \
        or _check_hedge_ratio(policy, new_state)
    if reason:
        return False, reason
    return True, "通过"


def evaluate_close(
    policy: PortfolioRiskPolicy,
    state: PortfolioRiskState,
    *,
    symbol: str | None = None,
) -> tuple[bool, str]:
    """平仓始终放行——即使组合级超了也要允许减仓。"""
    return True, "通过"


# ─── 状态更新接口 ─────────────────────────────────────────────────────────

def record_equity(state: PortfolioRiskState, equity: float) -> PortfolioRiskState:
    return PortfolioRiskState(
        equity=float(equity),
        daily_pnl_history=state.daily_pnl_history,
        net_lots=state.net_lots,
        gross_lots=state.gross_lots,
        long_total_lots=state.long_total_lots,
        short_total_lots=state.short_total_lots,
        net_value_proxy=state.net_value_proxy,
        gross_value_proxy=state.gross_value_proxy,
    )


def record_daily_pnl(state: PortfolioRiskState, date_str: str, daily_pnl: float) -> PortfolioRiskState:
    """每天收盘后调一次，把今日净盈亏加进历史序列（VaR 用）。"""
    history = list(state.daily_pnl_history)
    # 同一天覆盖之前的记录
    for i, (d, _) in enumerate(history):
        if d == date_str:
            history[i] = (date_str, float(daily_pnl))
            break
    else:
        history.append((date_str, float(daily_pnl)))
    return PortfolioRiskState(
        equity=state.equity,
        daily_pnl_history=history,
        net_lots=state.net_lots,
        gross_lots=state.gross_lots,
        long_total_lots=state.long_total_lots,
        short_total_lots=state.short_total_lots,
        net_value_proxy=state.net_value_proxy,
        gross_value_proxy=state.gross_value_proxy,
    )


# ─── 风险预算分配（vn.py 风格） ────────────────────────────────────────────

def allocate_risk_budget(
    total_risk_budget_pct: float,
    legs: list[tuple[str, float]],  # (leg_name, kelly_weight)
    *,
    equity: float,
) -> dict[str, float]:
    """按 Kelly 权重把组合风险预算分配到各腿。

    total_risk_budget_pct: 组合总风险预算占权益的 %（如 2.0）
    legs: [(leg_name, kelly_weight), ...]
    返回 {leg_name: 风险预算金额}

    示例:
        allocate_risk_budget(2.0, [("sar_lh", 0.35), ("ema_fu", 0.25), ("dual_c", 0.15)])
        → {"sar_lh": 0.7% of equity, "ema_fu": 0.5%, "dual_c": 0.3%}
    """
    total_weight = sum(w for _, w in legs)
    if total_weight <= 0:
        return {name: 0.0 for name, _ in legs}
    total_budget_value = equity * total_risk_budget_pct / 100.0
    return {name: total_budget_value * (w / total_weight) for name, w in legs}
