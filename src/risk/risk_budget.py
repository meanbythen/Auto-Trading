"""账户级风险预算（P1）：波动目标 + 逆波动分配 + 回撤阶梯。

在已有的三层风控 / 动态减仓之外，统一回答两个问题：
1. 现在每笔愿意冒多少风险%（risk_pct）？
2. 现在最多同时持有几条腿？

规则（只降不升，算不出来就不动原值）：
- 波动目标：启用腿本地日收益等权组合年化波动 > 目标 → 按 target/实际 压低 risk_pct
  （下限 vol_scale_floor 与 min_risk_pct）。
- 逆波动分配：各腿风险预算按 1/σ 归一化后 × 腿数，上限 1（只降高波动腿，不抬高
  低波动腿）；相关性过高（有效品种数 < corr_effective_n_min）时整体再打折。
- 回撤阶梯：回撤到 dd_half → 1 手账户限制同时只持 1 条腿；到 dd_pause → 暂停开新仓；
  到 review_dd_pct → 标记需人工复核（仍暂停）。多手账户的减半仍由 dynamic.py 管。
- 分数凯利：由 sizing.py 在 risk.kelly 打开时取 min(凯利, 预算) 实现，不在这里重复。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

DEFAULT_TARGET_VOL_PCT = 30.0
DEFAULT_MIN_RISK_PCT = 1.0
DEFAULT_VOL_SCALE_FLOOR = 0.25
DEFAULT_REVIEW_DD_PCT = 25.0
DEFAULT_CORR_EFFECTIVE_N_MIN = 1.5


@dataclass(frozen=True)
class BudgetPolicy:
    """risk.budget 一节。没有这一节时默认关闭，不影响旧配置。"""

    enabled: bool = False
    target_vol_pct: float = DEFAULT_TARGET_VOL_PCT
    min_risk_pct: float = DEFAULT_MIN_RISK_PCT
    vol_scale_floor: float = DEFAULT_VOL_SCALE_FLOOR
    review_dd_pct: float = DEFAULT_REVIEW_DD_PCT
    corr_effective_n_min: float = DEFAULT_CORR_EFFECTIVE_N_MIN

    @classmethod
    def from_config(cls, cfg: dict[str, Any] | None) -> "BudgetPolicy":
        risk = (cfg or {}).get("risk") if isinstance(cfg, dict) else {}
        raw = (risk or {}).get("budget") if isinstance(risk, dict) else {}
        if not isinstance(raw, dict):
            return cls(enabled=False)
        enabled = raw.get("enabled", True)
        if isinstance(enabled, str):
            enabled = enabled.strip().lower() not in {"0", "false", "no", "off", "否"}

        def _num(key: str, default: float, low: float, high: float) -> float:
            try:
                value = float(raw.get(key, default))
            except (TypeError, ValueError):
                value = default
            if value <= 0:
                value = default
            return max(low, min(high, value))

        return cls(
            enabled=bool(enabled),
            target_vol_pct=_num("target_vol_pct", DEFAULT_TARGET_VOL_PCT, 1.0, 500.0),
            min_risk_pct=_num("min_risk_pct", DEFAULT_MIN_RISK_PCT, 0.05, 100.0),
            vol_scale_floor=_num("vol_scale_floor", DEFAULT_VOL_SCALE_FLOOR, 0.05, 1.0),
            review_dd_pct=_num("review_dd_pct", DEFAULT_REVIEW_DD_PCT, 1.0, 90.0),
            corr_effective_n_min=_num(
                "corr_effective_n_min", DEFAULT_CORR_EFFECTIVE_N_MIN, 1.0, 20.0
            ),
        )


@dataclass(frozen=True)
class RiskBudget:
    """一次风险预算计算结果。state_dict 会交给风控链闸门和界面/日志。"""

    enabled: bool
    base_risk_pct: float
    min_risk_pct: float
    effective_risk_pct: float
    vol_scale: float
    corr_scale: float
    annual_vol_pct: float
    target_vol_pct: float
    effective_n: float
    drawdown_pct: float
    stage: int  # 0=正常 1=回撤减半档 2=暂停开仓 3=人工复核
    paused: bool
    manual_review: bool
    max_concurrent_legs: int | None
    single_lot_account: bool
    leg_risk_pct: dict[str, float]
    weights: dict[str, float]
    notes: list[str]
    generated_at: str
    pause_reason: str = ""

    def state_dict(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "base_risk_pct": float(self.base_risk_pct),
            "min_risk_pct": float(self.min_risk_pct),
            "effective_risk_pct": float(self.effective_risk_pct),
            "vol_scale": float(self.vol_scale),
            "corr_scale": float(self.corr_scale),
            "annual_vol_pct": float(self.annual_vol_pct),
            "target_vol_pct": float(self.target_vol_pct),
            "effective_n": float(self.effective_n),
            "drawdown_pct": float(self.drawdown_pct),
            "stage": int(self.stage),
            "paused": bool(self.paused),
            "manual_review": bool(self.manual_review),
            "max_concurrent_legs": self.max_concurrent_legs,
            "single_lot_account": bool(self.single_lot_account),
            "leg_risk_pct": {str(k): float(v) for k, v in self.leg_risk_pct.items()},
            "weights": {str(k): float(v) for k, v in self.weights.items()},
            "notes": list(self.notes),
            "pause_reason": self.pause_reason,
            "generated_at": self.generated_at,
        }


def _single_lot_account(cfg: dict[str, Any]) -> bool:
    """固定手数与柜台单笔上限都 ≤1 → 减半手数没意义，只能降腿数/暂停。"""
    from src.trader.ctp_limits import effective_max_order_volume

    raw_trade = cfg.get("trade")
    trade: dict[str, Any] = raw_trade if isinstance(raw_trade, dict) else {}
    try:
        fixed = int(trade.get("volume") or 1)
    except (TypeError, ValueError):
        fixed = 1
    raw_ctp = trade.get("ctp")
    ctp: dict[str, Any] = raw_ctp if isinstance(raw_ctp, dict) else {}
    raw_profiles = ctp.get("ctp_profiles")
    profiles: dict[str, Any] = raw_profiles if isinstance(raw_profiles, dict) else {}
    selected = str(ctp.get("ctp_profile") or "").strip()
    raw_box = profiles.get(selected) if selected else None
    profile_box: dict[str, Any] = raw_box if isinstance(raw_box, dict) else {}
    max_order = effective_max_order_volume(
        ctp.get("max_order_volume"), profile_box.get("max_order_volume")
    )
    return fixed <= 1 and max_order <= 1


def _collect_returns(
    cfg: dict[str, Any],
    root: str | Path | None,
    provided: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """启用腿的本地日收益；优先用调用方传入的（避免重复读盘）。"""
    notes: list[str] = []
    if provided is not None:
        return {str(k): v for k, v in provided.items()}, notes
    out: dict[str, Any] = {}
    if root is None:
        return out, notes
    try:
        from src.risk.risk_cash import load_cached_bars
        from src.risk.smart_risk import daily_returns_from_bars
        from src.strategy.leg_config import parse_legs

        for leg in parse_legs(cfg):
            if not leg.get("enabled", True):
                continue
            symbol = str(leg.get("symbol") or "").strip()
            if not symbol or symbol in out:
                continue
            timeframe = str(leg.get("timeframe") or "")
            frame, _why = load_cached_bars(root, symbol, timeframe)
            if frame is None:
                continue
            series = daily_returns_from_bars(frame)
            if len(series) >= 10:
                out[symbol] = series
    except Exception as exc:  # noqa: BLE001 - 读不到就不参与波动/相关分配
        notes.append(f"读取本地日收益失败，波动/相关性不参与：{exc}")
    return out, notes


def compute_budget(
    cfg: dict[str, Any] | None,
    root: str | Path | None = None,
    *,
    base_risk_pct: float | None = None,
    single_lot: bool | None = None,
    returns: dict[str, Any] | None = None,
    equity: float | None = None,
    peak: float | None = None,
    now: datetime | None = None,
) -> RiskBudget:
    """算当前风险预算。任何一步算不出来都保持原 risk_pct，不凭空缩放。"""
    from src.risk.dynamic import DynamicExposure, drawdown_frac, live_equity_and_peak_or_error

    cfg = cfg if isinstance(cfg, dict) else {}
    policy = BudgetPolicy.from_config(cfg)
    risk = cfg.get("risk") if isinstance(cfg.get("risk"), dict) else {}
    try:
        base = float(
            base_risk_pct
            if base_risk_pct is not None
            else (risk or {}).get("risk_per_trade_pct", 1.0) or 0.0
        )
    except (TypeError, ValueError):
        base = 1.0
    base = max(0.0, base)
    single = _single_lot_account(cfg) if single_lot is None else bool(single_lot)
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    if not policy.enabled or base <= 0:
        return RiskBudget(
            enabled=False,
            base_risk_pct=base,
            min_risk_pct=min(policy.min_risk_pct, base) if base > 0 else 0.0,
            effective_risk_pct=base,
            vol_scale=1.0,
            corr_scale=1.0,
            annual_vol_pct=0.0,
            target_vol_pct=policy.target_vol_pct,
            effective_n=0.0,
            drawdown_pct=0.0,
            stage=0,
            paused=False,
            manual_review=False,
            max_concurrent_legs=None,
            single_lot_account=single,
            leg_risk_pct={},
            weights={},
            notes=["risk.budget 未启用，风险预算不参与"],
            generated_at=stamp,
        )

    notes: list[str] = []
    rets, ret_notes = _collect_returns(cfg, root, returns)
    notes.extend(ret_notes)
    valid = {name: series for name, series in rets.items() if len(series) >= 10}

    # 1) 波动目标：等权组合年化波动
    annual_vol_pct = 0.0
    vol_scale = 1.0
    if valid:
        try:
            import pandas as pd

            frame = pd.concat(valid, axis=1).dropna()
            if len(frame) >= 10:
                equal_weight = frame.mean(axis=1)
                daily_std = float(equal_weight.std())
                if daily_std > 0:
                    annual_vol_pct = daily_std * math.sqrt(250.0) * 100.0
                    if annual_vol_pct > policy.target_vol_pct:
                        raw_scale = policy.target_vol_pct / annual_vol_pct
                        vol_scale = max(policy.vol_scale_floor, min(1.0, raw_scale))
                        notes.append(
                            f"组合年化波动约{annual_vol_pct:.1f}% > 目标{policy.target_vol_pct:g}%，"
                            f"风险%按 {vol_scale:.2f} 倍压低"
                        )
        except Exception as exc:  # noqa: BLE001
            notes.append(f"组合波动算不出来，波动目标不参与：{exc}")
    else:
        notes.append("启用腿本地日收益不足10天，波动目标/逆波动分配不参与")

    # 2) 逆波动分配 + 相关性集中度
    weights: dict[str, float] = {}
    effective_n = 0.0
    corr_scale = 1.0
    leg_rel: dict[str, float] = {}
    if len(valid) >= 2:
        try:
            from src.risk.correlation import calc_correlation_matrix, effective_n as calc_eff_n
            from src.risk.risk_parity import inverse_volatility_weights

            weights = inverse_volatility_weights(valid)
            n_legs = len(valid)
            for symbol, weight in weights.items():
                # 归一化后 × 腿数：等权时=1，高波动腿<1，低波动腿封顶 1（只降不升）
                leg_rel[symbol] = max(0.0, min(1.0, float(weight) * n_legs))
            corr = calc_correlation_matrix(valid)
            effective_n = float(calc_eff_n(corr))
            if effective_n < policy.corr_effective_n_min:
                corr_scale = max(0.5, effective_n / n_legs)
                notes.append(
                    f"启用腿相关性偏高（有效品种数{effective_n:.2f}/{n_legs}），"
                    f"风险%再按 {corr_scale:.2f} 倍压低"
                )
        except Exception as exc:  # noqa: BLE001
            notes.append(f"逆波动/相关性算不出来，按等权处理：{exc}")

    # 3) 回撤阶梯
    dyn = DynamicExposure.from_config(cfg)
    dd: float | None = None
    ledger_error = ""
    if equity is not None and peak is not None:
        dd = drawdown_frac(equity, peak)
    elif root is not None:
        eq, pk, err = live_equity_and_peak_or_error(root)
        if err:
            notes.append(f"{err}，暂停开新仓")
            ledger_error = err
            dd = 1.0
        elif eq is not None and pk is not None:
            dd = drawdown_frac(eq, pk)
    dd_pct = (dd or 0.0) * 100.0
    half = float(dyn.dd_half_pct)
    pause = max(half, float(dyn.dd_pause_pct))
    review = max(pause, float(policy.review_dd_pct))
    stage = 0
    paused = False
    manual_review = False
    max_concurrent: int | None = None
    pause_reason = ""
    if dd is not None:
        if dd_pct >= review:
            stage = 3
            paused = True
            manual_review = True
            max_concurrent = 0
            pause_reason = (
                f"账户回撤{dd_pct:.1f}%已达人工复核线{review:g}%，暂停开新仓，请人工复核后再恢复"
            )
        elif dd_pct >= pause:
            stage = 2
            paused = True
            max_concurrent = 0
            pause_reason = (
                f"账户回撤{dd_pct:.1f}%已达停手线{pause:g}%，暂停开新仓（回撤收回后自动恢复）"
            )
        elif dd_pct >= half:
            stage = 1
            if single:
                max_concurrent = 1
                notes.append(
                    f"账户回撤{dd_pct:.1f}%已达{half:g}%减半线；"
                    "1 手账户减半无意义，改为同时只持 1 条腿"
                )
            else:
                notes.append(
                    f"账户回撤{dd_pct:.1f}%已达{half:g}%减半线；多手账户由动态减仓压低手数"
                )
    if ledger_error:
        pause_reason = f"{ledger_error}，暂停开新仓（需人工确认权益恢复）"

    # 4) 每腿风险%
    floor = min(policy.min_risk_pct, base) if base > 0 else 0.0
    effective = max(floor, min(base, base * vol_scale * corr_scale))
    leg_risk: dict[str, float] = {}
    symbols = list(valid) if valid else []
    for symbol in symbols:
        rel = float(leg_rel.get(symbol, 1.0))
        value = base * vol_scale * corr_scale * rel
        leg_risk[symbol] = round(max(floor, min(base, value)), 4)
    if not leg_risk:
        leg_risk = {}

    return RiskBudget(
        enabled=True,
        base_risk_pct=base,
        min_risk_pct=round(floor, 4),
        effective_risk_pct=round(effective, 4),
        vol_scale=round(vol_scale, 4),
        corr_scale=round(corr_scale, 4),
        annual_vol_pct=round(annual_vol_pct, 2),
        target_vol_pct=policy.target_vol_pct,
        effective_n=round(effective_n, 3),
        drawdown_pct=round(dd_pct, 2),
        stage=stage,
        paused=paused,
        manual_review=manual_review,
        max_concurrent_legs=max_concurrent,
        single_lot_account=single,
        leg_risk_pct=leg_risk,
        weights={str(k): round(float(v), 4) for k, v in weights.items()},
        notes=notes,
        generated_at=stamp,
        pause_reason=pause_reason,
    )
