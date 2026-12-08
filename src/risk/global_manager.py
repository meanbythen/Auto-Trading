"""GlobalRiskManager — 全局组合风控管理器（三层全实现）.

Layer 1 腿级 ✅    Layer 2 品种级 ✅    Layer 3 组合级 ✅
三层串联顺序：Layer 1 → Layer 2 → Layer 3 → 放行
任意一层拒绝 = 拦截。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from loguru import logger

from src.risk.leg_risk import (
    LegRiskPolicy,
    LegRiskState,
    clear_cool_down,
    evaluate_open,
    record_fill,
    record_open,
    reset_daily,
    trigger_cool_down,
)
from src.risk.portfolio_risk import (
    PortfolioRiskPolicy,
    PortfolioRiskState,
    evaluate_open as portfolio_evaluate_open,
    record_daily_pnl,
    refresh_portfolio_state,
)
from src.risk.symbol_risk import (
    PositionSnapshot,
    SymbolRiskPolicy,
    SymbolRiskState,
    evaluate_open as symbol_evaluate_open,
    refresh_positions,
)


@dataclass
class GlobalRiskConfig:
    """全局风控配置（三层都在这里）。"""

    # --- Layer 2 品种风控 ---
    symbol_policy: SymbolRiskPolicy = field(default_factory=SymbolRiskPolicy)

    # --- Layer 3 组合风控 ---
    portfolio_policy: PortfolioRiskPolicy = field(default_factory=PortfolioRiskPolicy)

    # 腿的默认策略（未在 legs_by_name 里单独配的腿用这个）
    default_leg_policy: LegRiskPolicy = field(default_factory=LegRiskPolicy)

    # 合约乘数映射（symbol -> multiplier），敞口/VaR 计算需要
    multiplier: dict[str, float] = field(default_factory=dict)
    # 每手价值 proxy（symbol -> multiplier × price_proxy），敞口计算的分子
    # 评估阶段没有实时价格，用这个 proxy 代替真实合约价值
    value_proxy_per_lot: dict[str, float] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, cfg: dict[str, Any] | None) -> "GlobalRiskConfig":
        from src.risk.limits_view import RiskLimitsView

        r = (cfg or {}).get("risk") or {}
        global_cfg = r.get("global") or {}
        leg_cfg = r.get("leg") or {}
        sym_cfg = r.get("symbol") or {}
        port_cfg = r.get("portfolio") or {}
        # 经稳定端口灌 Layer1；旧配置只有根键时也能填上
        raw_default = dict((leg_cfg or {}).get("default") or {})
        view = RiskLimitsView.from_risk(r)
        raw_default["max_daily_loss"] = view.max_daily_loss
        raw_default["min_order_interval_sec"] = view.min_order_interval_sec
        raw_default["max_orders_per_day"] = view.max_orders_per_day
        default = LegRiskPolicy.from_dict(raw_default)
        symbol_policy = SymbolRiskPolicy.from_dict(sym_cfg if isinstance(sym_cfg, dict) else {})
        portfolio_policy = PortfolioRiskPolicy.from_dict(port_cfg if isinstance(port_cfg, dict) else {})
        # 从 config.yaml 的 contracts[*].multiplier 提取
        contracts = ((cfg or {}).get("risk") or {}).get("contracts") or {}
        if not contracts:
            contracts = (cfg or {}).get("contracts") or {}
        multiplier: dict[str, float] = {}
        value_proxy_per_lot: dict[str, float] = {}
        for sym, v in contracts.items():
            if isinstance(v, dict):
                mult = v.get("multiplier")
                price_proxy = v.get("price_proxy")
                if mult is not None:
                    multiplier[str(sym).lower()] = float(mult)
                # value_proxy = multiplier × price_proxy（每手价值 proxy，用于敞口百分比计算）
                if mult is not None and price_proxy is not None:
                    value_proxy_per_lot[str(sym).lower()] = float(mult) * float(price_proxy)
                elif mult is not None:
                    # 没配 price_proxy 就用 multiplier 本身做弱化 proxy（保守低估，会少拦）
                    value_proxy_per_lot[str(sym).lower()] = float(mult)
        # 向后兼容：把旧的 global.max_portfolio_net_exposure_pct 迁移到 portfolio_policy
        legacy_net = float(global_cfg.get("max_portfolio_net_exposure_pct") or 0)
        if legacy_net > 0 and portfolio_policy.max_net_exposure_pct == 0:
            portfolio_policy = PortfolioRiskPolicy(
                max_net_exposure_pct=legacy_net,
                max_gross_exposure_pct=portfolio_policy.max_gross_exposure_pct,
                max_var_95_pct=portfolio_policy.max_var_95_pct,
                max_cvar_95_pct=portfolio_policy.max_cvar_95_pct,
                var_lookback_days=portfolio_policy.var_lookback_days,
                hedge_ratio_min=portfolio_policy.hedge_ratio_min,
                hedge_ratio_max=portfolio_policy.hedge_ratio_max,
                hedge_ratio_min_gross_pct=portfolio_policy.hedge_ratio_min_gross_pct,
            )
        return cls(
            symbol_policy=symbol_policy,
            portfolio_policy=portfolio_policy,
            default_leg_policy=default,
            multiplier=multiplier,
            value_proxy_per_lot=value_proxy_per_lot,
        )


class GlobalRiskManager:
    """全局组合风控管理器（三层）。"""

    def __init__(
        self,
        config: GlobalRiskConfig | None = None,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config or GlobalRiskConfig()
        self.clock = clock
        # Layer 1: leg_name -> (policy, state)
        self._legs: dict[str, tuple[LegRiskPolicy, LegRiskState]] = {}
        # Layer 2: 品种风控状态（跨腿聚合）
        self._symbol_state = SymbolRiskState()
        # Layer 3: 组合风控状态
        self._portfolio_state = PortfolioRiskState()
        # Layer 2: 每条腿的持仓（leg_name -> {symbol -> PositionSnapshot}），每次评估前合并
        self._leg_positions: dict[str, dict[str, PositionSnapshot]] = {}

    # ─── 腿注册 ──────────────────────────────────────────────────────────

    def register_leg(
        self,
        leg_name: str,
        *,
        policy: LegRiskPolicy | None = None,
    ) -> None:
        """注册一条腿。同名腿重复注册会覆盖。"""
        p = policy or self.config.default_leg_policy
        p = LegRiskPolicy(
            leg_name=leg_name,
            max_daily_loss=p.max_daily_loss,
            max_drawdown_pct=p.max_drawdown_pct,
            min_order_interval_sec=p.min_order_interval_sec,
            max_orders_per_day=p.max_orders_per_day,
            cool_down_after_consecutive_losses=p.cool_down_after_consecutive_losses,
            cool_down_duration_sec=p.cool_down_duration_sec,
        )
        state = LegRiskState(leg_name=leg_name)
        self._legs[leg_name] = (p, state)
        logger.info("[GlobalRiskManager] 注册腿 {} policy={}", leg_name, p)

    def unregister_leg(self, leg_name: str) -> None:
        self._legs.pop(leg_name, None)

    def list_legs(self) -> list[str]:
        return sorted(self._legs.keys())

    def reload_policies(self, cfg: dict[str, Any] | None) -> None:
        """
        配置页/风控页保存后刷新三层策略，不重置当日盈亏与冷却状态。

        原理：register_leg 会新建空状态；这里只换 policy，state 原样留下，
        这样运行中改日亏/热度立刻生效，不必停常驻。
        """
        self.config = GlobalRiskConfig.from_dict(cfg)
        default = self.config.default_leg_policy
        for name, (_old_policy, state) in list(self._legs.items()):
            self._legs[name] = (
                LegRiskPolicy(
                    leg_name=name,
                    max_daily_loss=default.max_daily_loss,
                    max_drawdown_pct=default.max_drawdown_pct,
                    min_order_interval_sec=default.min_order_interval_sec,
                    max_orders_per_day=default.max_orders_per_day,
                    cool_down_after_consecutive_losses=default.cool_down_after_consecutive_losses,
                    cool_down_duration_sec=default.cool_down_duration_sec,
                ),
                state,
            )
        logger.info(
            "[GlobalRiskManager] 已按新配置刷新策略（保留状态），腿数={}",
            len(self._legs),
        )

    def get_leg_state(self, leg_name: str) -> LegRiskState | None:
        """只读当前腿状态（拷贝）。"""
        pair = self._legs.get(leg_name)
        return LegRiskState(**pair[1].__dict__) if pair else None

    # ─── 评估接口（下单前调） ──────────────────────────────────────────────

    def can_open(
        self,
        *,
        leg_name: str,
        symbol: str | None = None,
        side: str | None = None,
        volume: int = 1,
        force: bool = False,
        now: float | None = None,
    ) -> tuple[bool, str]:
        """评估某条腿此刻能不能开仓。三层串联：Layer 1 → Layer 2 → Layer 3.

        平仓（含 "close" / "平"）跳过 Layer 1 的熔断检查——即使腿已经熔断
        也要允许平仓减仓，这是所有风控的通用原则。
        """
        now = now if now is not None else self.clock()
        is_close = bool(side and ("close" in side.lower() or "平" in side))

        # --- Layer 1: 腿级风控（平仓跳过熔断检查） ---
        if is_close:
            pass  # Layer 1 平仓恒放行，LegRiskPolicy.evaluate_close 永远 return True
        else:
            pair = self._legs.get(leg_name)
            if pair is None:
                ok, reason = self._apply_layer_1(self.config.default_leg_policy, LegRiskState(leg_name=leg_name), now)
            else:
                policy, state = pair
                ok, reason = self._apply_layer_1(policy, state, now)
            if not ok:
                return False, f"[Layer1] {reason}"

        # --- Layer 2: 品种级风控（symbol 没传或平仓就跳过） ---
        if symbol and side and not force and "close" not in side.lower() and "平" not in side:
            self._refresh_symbol_state()
            ok2, reason2 = symbol_evaluate_open(
                self.config.symbol_policy,
                self._symbol_state,
                symbol=symbol,
                side=side,
                volume=volume,
                multiplier=self.config.multiplier,
            )
            if not ok2:
                return False, f"[Layer2] {reason2}"

        # --- Layer 3: 组合级风控 ---
        if self._has_portfolio_risk_enabled() and symbol and side and not force \
                and "close" not in side.lower() and "平" not in side:
            self._refresh_portfolio_state()
            ok3, reason3 = portfolio_evaluate_open(
                self.config.portfolio_policy,
                self._portfolio_state,
                symbol=symbol,
                side=side,
                volume=volume,
            )
            if not ok3:
                return False, f"[Layer3] {reason3}"

        return True, "通过"

    def _has_portfolio_risk_enabled(self) -> bool:
        """Layer 3 只要有任何一条规则非 0 就启用。"""
        p = self.config.portfolio_policy
        return any([
            p.max_net_exposure_pct > 0,
            p.max_gross_exposure_pct > 0,
            p.max_var_95_pct > 0,
            p.max_cvar_95_pct > 0,
            p.hedge_ratio_min > 0,
            p.hedge_ratio_max > 0,
        ])

    def can_close(
        self,
        *,
        leg_name: str,
        symbol: str | None = None,
        force: bool = False,
        now: float | None = None,
    ) -> tuple[bool, str]:
        """平仓始终放行——即使腿已熔断也要允许平仓减仓。"""
        return True, "通过"

    # ─── 状态更新接口（成交后调） ──────────────────────────────────────────

    def record_order_submitted(self, *, leg_name: str, now: float | None = None) -> None:
        """开仓请求发出时更新节奏计数（还没成交就先记）。"""
        now = now if now is not None else self.clock()
        pair = self._legs.get(leg_name)
        if pair is None:
            return
        policy, state = pair
        self._legs[leg_name] = (policy, record_open(state, now=now))

    def on_fill(
        self,
        *,
        leg_name: str,
        pnl: float,
        equity_after_fill: float | None = None,
        now: float | None = None,
    ) -> None:
        """成交后更新腿盈亏、权益、冷却等状态。"""
        now = now if now is not None else self.clock()
        pair = self._legs.get(leg_name)
        if pair is None:
            return
        policy, state = pair
        state = record_fill(state, pnl, equity_after_fill=equity_after_fill)
        # 冷却到期先解除（避免冷却 + 冷却重复叠加）
        state = clear_cool_down(state, now=now)
        # 连续亏损触发冷却
        state = trigger_cool_down(state, policy, now=now)
        self._legs[leg_name] = (policy, state)

    # ─── Layer 2 品种风控接口（runner 每轮 scan 后同步一次） ──────────────

    def update_leg_positions(
        self,
        leg_name: str,
        positions: dict[str, PositionSnapshot],
    ) -> None:
        """同步某条腿的当前持仓到 Layer 2/3。runner 每轮 scan 后调。

        positions: symbol -> PositionSnapshot（long_lots / short_lots）
        """
        self._leg_positions[leg_name] = dict(positions)
        # 触发刷新 Layer 2 + Layer 3
        self._refresh_symbol_state()
        self._refresh_portfolio_state()

    def update_equity(self, equity: float) -> None:
        """更新账户总权益（Layer 2 板块集中度 + Layer 3 VaR 分母）。每次对账后调。"""
        self._symbol_state = SymbolRiskState(
            positions=self._symbol_state.positions,
            equity=float(equity),
            sector_gross=self._symbol_state.sector_gross,
        )
        self._portfolio_state = PortfolioRiskState(
            equity=float(equity),
            daily_pnl_history=self._portfolio_state.daily_pnl_history,
            net_lots=self._portfolio_state.net_lots,
            gross_lots=self._portfolio_state.gross_lots,
            long_total_lots=self._portfolio_state.long_total_lots,
            short_total_lots=self._portfolio_state.short_total_lots,
            net_value_proxy=self._portfolio_state.net_value_proxy,
            gross_value_proxy=self._portfolio_state.gross_value_proxy,
        )

    def record_daily_pnl(self, date_str: str, daily_pnl: float) -> None:
        """每天收盘后调一次，把今日净盈亏加进 Layer 3 的历史序列（VaR/CVaR 用）。"""
        self._portfolio_state = record_daily_pnl(self._portfolio_state, date_str, daily_pnl)

    def _refresh_symbol_state(self) -> None:
        """把所有腿的持仓合并成 Layer 2 的 symbol_positions."""
        merged: dict[str, PositionSnapshot] = {}
        for leg_pos in self._leg_positions.values():
            for sym, snap in leg_pos.items():
                cur = merged.get(sym, PositionSnapshot(symbol=sym))
                merged[sym] = PositionSnapshot(
                    symbol=sym,
                    long_lots=cur.long_lots + snap.long_lots,
                    short_lots=cur.short_lots + snap.short_lots,
                )
        self._symbol_state = refresh_positions(
            self._symbol_state,
            merged,
            equity=self._symbol_state.equity,
            multiplier=self.config.multiplier,
            policy=self.config.symbol_policy,
        )

    def _refresh_portfolio_state(self) -> None:
        """从 Layer 2 的 symbol_state 汇总出 Layer 3 的组合级敞口.

        用 value_proxy_per_lot（multiplier × price_proxy）作为每手价值 proxy，
        而不是单纯的合约乘数——因为敞口百分比需要合约价值做分子。
        """
        proxy_map = self.config.value_proxy_per_lot or self.config.multiplier
        self._portfolio_state = refresh_portfolio_state(
            self._portfolio_state,
            self._symbol_state,
            multiplier=proxy_map,
            var_lookback_days=self.config.portfolio_policy.var_lookback_days,
        )

    def reset_daily(self) -> None:
        """日切：把所有腿的日计数清零。熔断只有 daily_loss 自动解除。"""
        for name, (policy, state) in list(self._legs.items()):
            self._legs[name] = (policy, reset_daily(state))
        logger.info("[GlobalRiskManager] 日切：所有腿的日计数已清零")

    # ─── 腿熔断手动解除 ──────────────────────────────────────────────────

    def manually_unhalt(self, leg_name: str) -> bool:
        """人工解除某腿熔断。其他腿不受影响。"""
        pair = self._legs.get(leg_name)
        if pair is None or not pair[1].halted:
            return False
        policy, state = pair
        self._legs[leg_name] = (
            policy,
            LegRiskState(
                leg_name=state.leg_name,
                daily_pnl=state.daily_pnl,
                equity_peak=state.equity_peak,
                current_equity=state.current_equity,
                open_orders_today=state.open_orders_today,
                last_order_ts=state.last_order_ts,
                halted=False,
                halt_reason="",
                halt_kind="manual_release",
                cool_down_until_ts=0.0,
                consecutive_losses=state.consecutive_losses,
            ),
        )
        logger.warning("[GlobalRiskManager] 手动解除腿 {} 的熔断", leg_name)
        return True

    # ─── 汇总快照（供 UI 仪表盘） ────────────────────────────────────────

    def snapshot(self) -> dict[str, Any]:
        """返回三层风控的当前状态字典。"""
        # Layer 1 腿级
        legs: dict[str, Any] = {}
        for name, (policy, state) in self._legs.items():
            legs[name] = {
                "halted": state.halted,
                "halt_reason": state.halt_reason,
                "daily_pnl": round(state.daily_pnl, 2),
                "drawdown_pct": round(state.drawdown_pct(), 2),
                "open_orders_today": state.open_orders_today,
                "consecutive_losses": state.consecutive_losses,
                "policy": {
                    "max_daily_loss": policy.max_daily_loss,
                    "max_drawdown_pct": policy.max_drawdown_pct,
                    "cool_down_after_consecutive_losses": policy.cool_down_after_consecutive_losses,
                },
            }
        # Layer 2 品种级
        symbols: dict[str, Any] = {}
        for sym, snap in self._symbol_state.positions.items():
            symbols[sym] = {
                "long_lots": snap.long_lots,
                "short_lots": snap.short_lots,
                "net": snap.net,
                "gross": snap.gross,
                "sector": self.config.symbol_policy.sector_of(sym),
            }
        # Layer 3 组合级
        port = self._portfolio_state
        portfolio: dict[str, Any] = {
            "equity": round(port.equity, 2),
            "net_lots": port.net_lots,
            "gross_lots": port.gross_lots,
            "long_total_lots": port.long_total_lots,
            "short_total_lots": port.short_total_lots,
            "gross_value_proxy": round(port.gross_value_proxy, 2),
            "history_days": len(port.daily_pnl_history),
            "policy": {
                "max_net_exposure_pct": self.config.portfolio_policy.max_net_exposure_pct,
                "max_gross_exposure_pct": self.config.portfolio_policy.max_gross_exposure_pct,
                "max_var_95_pct": self.config.portfolio_policy.max_var_95_pct,
                "hedge_ratio_min": self.config.portfolio_policy.hedge_ratio_min,
                "hedge_ratio_max": self.config.portfolio_policy.hedge_ratio_max,
            },
        }
        return {
            "legs": legs,
            "symbols": symbols,
            "portfolio": portfolio,
        }

    # ─── 内部 ─────────────────────────────────────────────────────────────

    def _apply_layer_1(
        self,
        policy: LegRiskPolicy,
        state: LegRiskState,
        now: float,
    ) -> tuple[bool, str]:
        # 冷却到期先解除（评估时也要更新状态，避免冷却过期还拦着）
        refreshed = clear_cool_down(state, now=now)
        ok, reason = evaluate_open(policy, refreshed, now=now)
        # 把状态回写（因为 clear_cool_down 可能改了 halted）
        if state != refreshed:
            # 状态有更新，回写到注册表
            pair = self._legs.get(policy.leg_name)
            if pair is not None:
                self._legs[policy.leg_name] = (pair[0], refreshed)
        return ok, reason

    # ─── 兼容接口 ─────────────────────────────────────────────────────────

    @classmethod
    def from_config(cls, cfg: dict[str, Any] | None) -> "GlobalRiskManager":
        """从 config.yaml 构建全局管理器，并按配置批量注册腿。"""
        config = GlobalRiskConfig.from_dict(cfg)
        mgr = cls(config=config)
        # 批量注册 legs_by_name
        leg_cfg = (((cfg or {}).get("risk") or {}).get("leg") or {})
        legs_by_name = leg_cfg.get("legs_by_name") or {}
        if isinstance(legs_by_name, dict):
            for name, raw in legs_by_name.items():
                mgr.register_leg(
                    str(name),
                    policy=LegRiskPolicy.from_dict(raw if isinstance(raw, dict) else {}, leg_name=str(name)),
                )
        return mgr


# ─── 向后兼容：LegacyRiskAdapter ─────────────────────────────────────────
# 让新 GlobalRiskManager 能作为 Legacy RiskGuardian 的 drop-in replacement。
# 调用方传的 "symbol" / "positions" 映射到 leg_name / per-symbol positions。
# Phase 1 只做了腿级风控，如果调用方还没注册 leg，走默认 policy（不拦截）。


class LegacyRiskAdapter:
    """把 GlobalRiskManager 包一层，暴露 RiskGuardian 的旧接口。

    调用方：RiskService / runner / desk_page 还在用 RiskGuardian.allow() / update_after_fill()。
    新代码走 GlobalRiskManager.can_open(leg_name=...)；旧代码走 adapter.allow(symbol, ...)。
    Phase 1 阶段 adapter 只是代理，Legacy 接口里 leg_name 由 symbol 推断为 "_legacy_<symbol>"。
    """

    def __init__(self, manager: GlobalRiskManager | None = None, *, cfg: dict[str, Any] | None = None) -> None:
        self.mgr = manager or GlobalRiskManager.from_config(cfg)

    def _infer_leg(self, symbol: str | None) -> str:
        if symbol:
            return f"_legacy_{symbol}"
        return "_legacy_default"

    # ─── 旧接口 ──────────────────────────────────────────────────────────

    def allow(
        self,
        *,
        side: str,
        volume: int = 1,
        symbol: str | None = None,
        force: bool = False,
    ) -> tuple[bool, str]:
        leg = self._infer_leg(symbol)
        if side in ("buy_open", "sell_open", "open"):
            self.mgr.record_order_submitted(leg_name=leg)
            return self.mgr.can_open(leg_name=leg, symbol=symbol, side=side, force=force)
        return True, "通过"

    def update_after_fill(
        self,
        *,
        symbol: str | None = None,
        side: str | None = None,
        volume: int = 0,
        pnl: float = 0.0,
        equity_after: float | None = None,
    ) -> None:
        leg = self._infer_leg(symbol)
        self.mgr.on_fill(leg_name=leg, pnl=pnl, equity_after_fill=equity_after)

    def reset_daily(self) -> None:
        self.mgr.reset_daily()
