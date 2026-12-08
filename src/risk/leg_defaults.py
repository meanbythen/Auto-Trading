"""腿级默认风控（Layer 1）读写约定。

功能：风控页把日亏/间隔/次数写在 risk.leg.default；旧配置和回测 Guardian
      仍可能读 risk 根上的同名键。这里统一「优先腿默认，否则根键」。
原理：61.4 起根上 max_daily_loss 等会在保存风控页时被 pop，不读腿默认就会变成 0。
"""

from __future__ import annotations

from typing import Any


def _leg_default_box(risk: dict[str, Any] | None) -> dict[str, Any]:
    risk = risk if isinstance(risk, dict) else {}
    raw_leg = risk.get("leg")
    leg: dict[str, Any] = raw_leg if isinstance(raw_leg, dict) else {}
    raw_default = leg.get("default")
    default: dict[str, Any] = raw_default if isinstance(raw_default, dict) else {}
    return default


def resolve_leg_limit(
    risk: dict[str, Any] | None,
    key: str,
    *,
    fallback: float | int = 0,
) -> float | int:
    """
    读某一项腿级限额。

    优先 risk.leg.default[key]（键存在就用，含显式 0）；
    否则退回 risk[key]；都没有用 fallback。
    """
    risk = risk if isinstance(risk, dict) else {}
    box = _leg_default_box(risk)
    if key in box and box.get(key) is not None:
        return box.get(key)  # type: ignore[return-value]
    if key in risk and risk.get(key) is not None:
        return risk.get(key)  # type: ignore[return-value]
    return fallback


def sync_leg_limits_to_root(risk: dict[str, Any]) -> None:
    """把腿默认的日亏/间隔/次数抄到根上，供仍读旧键的 Guardian/回测摘要用。"""
    if not isinstance(risk, dict):
        return
    for key in ("max_daily_loss", "min_order_interval_sec", "max_orders_per_day"):
        box = _leg_default_box(risk)
        if key in box and box.get(key) is not None:
            risk[key] = box[key]


def write_leg_and_root(
    risk: dict[str, Any],
    *,
    max_daily_loss: float,
    min_order_interval_sec: int,
    max_orders_per_day: int,
) -> None:
    """同时写入腿默认与根键，避免两套口径再分叉。"""
    leg = risk.setdefault("leg", {})
    if not isinstance(leg, dict):
        leg = {}
        risk["leg"] = leg
    default = leg.setdefault("default", {})
    if not isinstance(default, dict):
        default = {}
        leg["default"] = default
    default["max_daily_loss"] = float(max_daily_loss)
    default["min_order_interval_sec"] = int(min_order_interval_sec)
    default["max_orders_per_day"] = int(max_orders_per_day)
    risk["max_daily_loss"] = float(max_daily_loss)
    risk["min_order_interval_sec"] = int(min_order_interval_sec)
    risk["max_orders_per_day"] = int(max_orders_per_day)
