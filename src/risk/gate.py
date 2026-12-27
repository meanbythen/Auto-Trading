"""运行时风控闸统一端口：reload / allow_open / on_fill。

功能：调用方不分支「有没有 GlobalRiskManager」。
原理：优先委派 GRM；否则走 RiskService/Guardian；reload 保留当日状态。
"""

from __future__ import annotations

from typing import Any

from loguru import logger

from src.risk.limits_view import RiskLimitsView


class RiskGate:
    """常驻机器人上的单一风控入口。"""

    def __init__(
        self,
        risk: Any,
        *,
        global_risk: Any | None = None,
    ) -> None:
        self.risk = risk
        self.global_risk = global_risk

    @classmethod
    def attach(cls, owner: Any) -> "RiskGate":
        """从 TradingBot 式对象挂接已有 risk / global_risk。"""
        gate = cls(
            getattr(owner, "risk", None),
            global_risk=getattr(owner, "global_risk", None),
        )
        owner.risk_gate = gate
        return gate

    def reload(self, cfg: dict[str, Any] | None) -> None:
        """按新配置刷新策略；GRM 保留腿状态，Guardian 同步限额。"""
        cfg = cfg if isinstance(cfg, dict) else {}
        view = RiskLimitsView.from_cfg(cfg)
        mgr = self.global_risk
        if mgr is not None and hasattr(mgr, "reload_policies"):
            try:
                mgr.reload_policies(cfg)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[RiskGate] GRM reload_policies 失败: {}", exc)
        risk = self.risk
        if risk is None:
            return
        try:
            if hasattr(risk, "set_max_daily_loss"):
                risk.set_max_daily_loss(float(view.max_daily_loss))
            if hasattr(risk, "set_order_limits"):
                risk.set_order_limits(
                    int(view.min_order_interval_sec),
                    int(view.max_orders_per_day),
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[RiskGate] Guardian 限额同步失败: {}", exc)

    def allow_open(
        self,
        *,
        side: str,
        volume: int = 1,
        symbol: str | None = None,
        force: bool = False,
        leg_name: str | None = None,
        now: float | None = None,
    ) -> tuple[bool, str]:
        """开仓闸：有 GRM 走 can_open，否则 RiskService.allow。"""
        mgr = self.global_risk
        if mgr is not None and hasattr(mgr, "can_open"):
            name = str(leg_name or symbol or "").strip() or "_legacy_default"
            try:
                try:
                    ok, reason = mgr.can_open(
                        leg_name=name,
                        symbol=symbol,
                        side=side,
                        force=force,
                    )
                except TypeError:
                    ok, reason = mgr.can_open(leg_name=name, symbol=symbol, side=side)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[RiskGate] GRM can_open 异常，回退 Guardian: {}", exc)
            else:
                if ok and str(side) in {"buy_open", "sell_open"} and not force:
                    try:
                        mgr.record_order_submitted(leg_name=name)
                    except Exception as exc:  # noqa: BLE001 - 计数失败不拦已放行的单
                        logger.warning("[RiskGate] GRM 下单节奏记录失败: {}", exc)
                return ok, reason
        risk = self.risk
        if risk is None:
            return True, "无风控实例"
        if now is not None:
            return risk.allow(side, volume, symbol=symbol, force=force, now=now)
        return risk.allow(side, volume, symbol=symbol, force=force)

    def on_fill(
        self,
        *,
        side: str,
        volume: int,
        symbol: str | None = None,
        pnl: float = 0.0,
        leg_name: str | None = None,
        equity_after: float | None = None,
    ) -> None:
        """成交后记账：有 GRM 只走 on_fill；否则 Guardian.on_order_filled。"""
        mgr = self.global_risk
        if mgr is not None and hasattr(mgr, "on_fill"):
            name = str(leg_name or symbol or "").strip() or "_legacy_default"
            try:
                mgr.on_fill(
                    leg_name=name,
                    pnl=float(pnl),
                    equity_after_fill=equity_after,
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("[RiskGate] GRM on_fill 失败（忽略）: {}", exc)
            risk = self.risk
            # 开仓已成交，释放同品种的在途热度预留（否则只能等 TTL 到期）。
            portfolio = getattr(risk, "portfolio", None) if risk is not None else None
            if portfolio is not None and str(side) in {"buy_open", "sell_open"}:
                try:
                    portfolio.release(str(symbol or ""), str(side))
                except Exception as exc:  # noqa: BLE001
                    logger.debug("[RiskGate] 释放热度预留失败（忽略）: {}", exc)
            saver = getattr(risk, "save_state", None) if risk is not None else None
            if callable(saver):
                try:
                    saver()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("[RiskGate] GRM 成交后状态保存失败: {}", exc)
            return
        risk = self.risk
        if risk is None:
            return
        risk.on_order_filled(side, volume, symbol=symbol)

    def uses_global(self) -> bool:
        return self.global_risk is not None
