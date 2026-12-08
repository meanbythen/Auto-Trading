"""风控限额稳定端口：日亏 / 开仓间隔 / 每天次数。

功能：业务只经本 View 读写 Layer1 限额，不直读 risk 根键或 leg.default。
原理：内部仍用 leg_defaults 的 resolve + 双写；换存储形状时调用方零改动。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from src.risk.leg_defaults import resolve_leg_limit, write_leg_and_root


@dataclass(frozen=True)
class RiskLimitsView:
    """只读快照；写回用 apply_to。"""

    max_daily_loss: float
    min_order_interval_sec: int
    max_orders_per_day: int

    @classmethod
    def from_risk(cls, risk: dict[str, Any] | None) -> "RiskLimitsView":
        """从 risk 字典解析（优先腿默认）。"""
        return cls(
            max_daily_loss=float(
                resolve_leg_limit(risk, "max_daily_loss", fallback=0) or 0
            ),
            min_order_interval_sec=int(
                resolve_leg_limit(risk, "min_order_interval_sec", fallback=0) or 0
            ),
            max_orders_per_day=int(
                resolve_leg_limit(risk, "max_orders_per_day", fallback=0) or 0
            ),
        )

    @classmethod
    def from_cfg(cls, cfg: dict[str, Any] | None) -> "RiskLimitsView":
        """从完整配置解析。"""
        risk = (cfg or {}).get("risk") if isinstance(cfg, dict) else None
        return cls.from_risk(risk if isinstance(risk, dict) else {})

    def apply_to_risk(self, risk: dict[str, Any]) -> None:
        """双写腿默认与根键。"""
        write_leg_and_root(
            risk,
            max_daily_loss=float(self.max_daily_loss),
            min_order_interval_sec=int(self.min_order_interval_sec),
            max_orders_per_day=int(self.max_orders_per_day),
        )

    def apply_to(self, cfg: dict[str, Any]) -> None:
        """写入 cfg.risk（腿默认 + 根键）。"""
        risk = cfg.setdefault("risk", {})
        if not isinstance(risk, dict):
            risk = {}
            cfg["risk"] = risk
        self.apply_to_risk(risk)

    @classmethod
    def from_values(
        cls,
        *,
        max_daily_loss: float,
        min_order_interval_sec: int,
        max_orders_per_day: int,
    ) -> "RiskLimitsView":
        """用界面/本次任务的数构造，再 apply_to。"""
        return cls(
            max_daily_loss=float(max_daily_loss),
            min_order_interval_sec=int(min_order_interval_sec),
            max_orders_per_day=int(max_orders_per_day),
        )
