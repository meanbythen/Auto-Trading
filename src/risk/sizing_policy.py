"""仓位策略稳定端口：风控页默认 + 策略腿「仓位覆盖」合并。

功能：算出本腿实际用的 sizing_mode / 风险% / 手数等，供 PositionSizer 使用。
原理：腿 modules.risk 只覆盖 LEG_RISK_KEYS；capital 永远取组合级。
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

from src.risk.sizing import DEFAULT_MARGIN_USAGE_PCT
from src.strategy.leg_config import LEG_RISK_KEYS, prune_leg_modules


def _box(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


@dataclass
class SizingPolicy:
    """合并后的仓位口径（不含日亏闸门）。"""

    sizing_mode: str = "risk_pct"
    risk_per_trade_pct: float = 0.5
    # 单笔止损金额占权益的硬上限%（含开平费与滑点）；超过就整笔不开。0=不限。
    max_trade_risk_pct: float = 0.0
    margin_usage_pct: float = DEFAULT_MARGIN_USAGE_PCT
    min_volume: int = 1
    fixed_volume: int = 1
    ignore_margin_cap: bool = False
    capital: float = 100_000.0
    kelly: dict[str, Any] | None = None
    # 记录是否来自腿覆盖，便于日志/调试
    from_leg_override: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_cfg(
        cls,
        cfg: dict[str, Any] | None,
        leg: dict[str, Any] | None = None,
    ) -> "SizingPolicy":
        """
        从配置取仓位口径。

        leg 若带 modules.risk，则按白名单盖掉全局 risk 中的对应项；
        若 cfg 已是 cfg_for_leg 合并结果，可不传 leg。
        """
        cfg = cfg if isinstance(cfg, dict) else {}
        risk = _box(cfg.get("risk"))
        trade = _box(cfg.get("trade"))
        mode = str(risk.get("sizing_mode") or "risk_pct").lower()
        try:
            risk_pct = float(risk.get("risk_per_trade_pct", 0.5))
        except (TypeError, ValueError):
            risk_pct = 0.5
        try:
            margin_pct = float(risk.get("margin_usage_pct", DEFAULT_MARGIN_USAGE_PCT))
        except (TypeError, ValueError):
            margin_pct = DEFAULT_MARGIN_USAGE_PCT
        try:
            max_trade_risk = float(risk.get("max_trade_risk_pct", 0.0))
        except (TypeError, ValueError):
            max_trade_risk = 0.0
        try:
            min_vol = int(risk.get("min_volume", 1))
        except (TypeError, ValueError):
            min_vol = 1
        try:
            fixed = int(trade.get("volume", 1))
        except (TypeError, ValueError):
            fixed = 1
        ignore = bool(risk.get("ignore_margin_cap", False))
        try:
            capital = float(risk.get("capital", 100_000))
        except (TypeError, ValueError):
            capital = 100_000.0
        kelly_raw = risk.get("kelly")
        kelly = copy.deepcopy(kelly_raw) if isinstance(kelly_raw, dict) else None
        from_leg = False

        if leg is not None:
            modules = prune_leg_modules(_box(leg.get("modules")))
            risk_mod = modules.get("risk")
            if risk_mod:
                from_leg = True
                if "sizing_mode" in risk_mod:
                    mode = str(risk_mod.get("sizing_mode") or mode).lower()
                if "risk_per_trade_pct" in risk_mod:
                    try:
                        risk_pct = float(risk_mod.get("risk_per_trade_pct") or 0)
                    except (TypeError, ValueError):
                        pass
                if "margin_usage_pct" in risk_mod:
                    try:
                        margin_pct = float(risk_mod.get("margin_usage_pct") or 0)
                    except (TypeError, ValueError):
                        pass
                if "min_volume" in risk_mod:
                    try:
                        min_vol = int(risk_mod.get("min_volume") or 0)
                    except (TypeError, ValueError):
                        pass
                if "ignore_margin_cap" in risk_mod:
                    ignore = bool(risk_mod.get("ignore_margin_cap"))
                if "kelly" in risk_mod and isinstance(risk_mod.get("kelly"), dict):
                    kelly = copy.deepcopy(risk_mod["kelly"])
                if "fixed_volume" in risk_mod:
                    try:
                        fv = int(risk_mod.get("fixed_volume") or 0)
                    except (TypeError, ValueError):
                        fv = 0
                    if fv > 0:
                        fixed = fv

        return cls(
            sizing_mode=mode,
            risk_per_trade_pct=risk_pct,
            max_trade_risk_pct=max(0.0, max_trade_risk),
            margin_usage_pct=margin_pct,
            min_volume=max(0, min_vol),
            fixed_volume=max(1, fixed),
            ignore_margin_cap=ignore,
            capital=capital,
            kelly=kelly,
            from_leg_override=from_leg,
        )

    def apply_to_cfg(self, cfg: dict[str, Any]) -> None:
        """把本策略写进 cfg 的 risk/trade（研究页「本次任务」用）。"""
        risk = cfg.setdefault("risk", {})
        trade = cfg.setdefault("trade", {})
        if not isinstance(risk, dict):
            risk = {}
            cfg["risk"] = risk
        if not isinstance(trade, dict):
            trade = {}
            cfg["trade"] = trade
        risk["sizing_mode"] = self.sizing_mode
        risk["risk_per_trade_pct"] = float(self.risk_per_trade_pct)
        risk["max_trade_risk_pct"] = float(self.max_trade_risk_pct)
        risk["margin_usage_pct"] = float(self.margin_usage_pct)
        risk["min_volume"] = int(self.min_volume)
        risk["ignore_margin_cap"] = bool(self.ignore_margin_cap)
        risk["capital"] = float(self.capital)
        if self.kelly is not None:
            risk["kelly"] = copy.deepcopy(self.kelly)
        trade["volume"] = int(self.fixed_volume)

    def overlay_into_risk_trade(
        self, risk: dict[str, Any], trade: dict[str, Any]
    ) -> None:
        """覆盖已有 risk/trade 字典中的仓位字段（不含日亏）。"""
        for key in LEG_RISK_KEYS:
            if key == "fixed_volume":
                continue
            if key == "kelly" and self.kelly is None:
                continue
            if key == "sizing_mode":
                risk["sizing_mode"] = self.sizing_mode
            elif key == "risk_per_trade_pct":
                risk["risk_per_trade_pct"] = self.risk_per_trade_pct
            elif key == "margin_usage_pct":
                risk["margin_usage_pct"] = self.margin_usage_pct
            elif key == "min_volume":
                risk["min_volume"] = self.min_volume
            elif key == "ignore_margin_cap":
                risk["ignore_margin_cap"] = self.ignore_margin_cap
            elif key == "kelly" and self.kelly is not None:
                risk["kelly"] = copy.deepcopy(self.kelly)
        trade["volume"] = int(self.fixed_volume)
