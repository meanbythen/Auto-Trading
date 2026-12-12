"""
保本移动：浮盈达到若干倍初始风险后，把止损收到成本价。

功能：叠在已有硬止损上面，只允许收紧，不允许放宽。
原理：初始风险 = |开仓价 - 开仓时的止损价|。多单浮盈看最高价，空单看最低价。
      默认关闭。没写这个开关的旧配置，止损价不会因为这一层而移动。
"""

from __future__ import annotations

from typing import Any


def tighten_breakeven(
    pos: Any,
    *,
    high: float,
    low: float,
    enabled: bool,
    r_mult: float = 1.0,
) -> bool:
    """达到倍数后把移动止损收到开仓价。返回有没有收紧。"""
    if not enabled or pos is None:
        return False
    side = str(getattr(pos, "side", "flat") or "flat")
    if side not in {"long", "short"}:
        return False
    try:
        entry = float(getattr(pos, "entry_price", 0) or 0)
        initial = float(getattr(pos, "initial_stop", 0) or 0)
        trail = float(getattr(pos, "trail_stop", 0) or 0)
        mult = float(r_mult or 1.0)
    except (TypeError, ValueError):
        return False
    if entry <= 0 or initial <= 0 or mult <= 0:
        return False
    risk = abs(entry - initial)
    if risk <= 0:
        return False
    current = trail if trail > 0 else initial
    if side == "long":
        if float(high) - entry < mult * risk:
            return False
        # 多单止损越高越紧。成本价还在现有止损下方时不动。
        if entry <= current:
            return False
        pos.trail_stop = entry
        return True
    if entry - float(low) < mult * risk:
        return False
    # 空单止损越低越紧。
    if entry >= current:
        return False
    pos.trail_stop = entry
    return True
