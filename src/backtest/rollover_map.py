"""
换月映射：执行层把旧仓搬到新合约，不再让信号层重新决定开不开。

功能：
    手数三选一（默认等名义市值）、止损按新旧价差平移、读出用哪一种映射。
原理：
    策略的仓位挂在品种上（例如「生猪多头」），合约只是载体。
    换月只换载体。旧合约平仓、新合约开仓是两条订单，方向和风险接着旧仓，
    不因为新合约的均线暂时没排好就改成空仓或反手。
    同一品种各月份的合约乘数通常相同，所以等名义市值时乘数上下约掉，
    手数 = 四舍五入(旧手数 × 旧价 ÷ 新价)。
    价格型止损要加（新价 − 旧价），否则远月跳空会在开仓瞬间打掉止损。
"""

from __future__ import annotations

import math
from typing import Any

# 界面和配置里都能写的名字，收成内部三种。
_LOTS = {"lots", "equal", "等手数"}
_RISK = {"risk", "atr", "等风险"}
_SIGNAL = {"signal", "flat", "重新信号", "等信号"}


def _round_half_up(value: float) -> int:
    """四舍五入到整数。0.5 进 1，不用银行家舍入法。"""
    if value >= 0:
        return int(math.floor(value + 0.5))
    return int(math.ceil(value - 0.5))


def rollover_map_mode(cfg: dict[str, Any] | None) -> str:
    """读换月映射方式。没写时用等名义市值。写成「重新信号」才退回平掉后等新信号。"""
    raw = str(((cfg or {}).get("backtest") or {}).get("rollover_map") or "").strip().lower()
    if raw in _SIGNAL:
        return "signal"
    if raw in _LOTS:
        return "lots"
    if raw in _RISK:
        return "risk"
    return "notional"


def map_lots(
    old_volume: int,
    old_price: float,
    new_price: float,
    *,
    mode: str = "notional",
    old_atr: float = 0.0,
    new_atr: float = 0.0,
) -> int:
    """
    旧仓换成新合约该开几手。

    等手数：原样搬。名义价值会随月份价格漂。
    等名义市值：旧手数 × 旧价 ÷ 新价，四舍五入。不足 1 手就返回 0，不硬凑 1 手把风险放大。
    等风险：按 ATR 折算。两边 ATR 都没有时退回等名义市值。
    """
    try:
        lots = int(old_volume or 0)
    except (TypeError, ValueError):
        return 0
    if lots <= 0:
        return 0
    kind = str(mode or "notional").strip().lower()
    if kind in _LOTS or kind == "lots":
        return lots
    if kind in _RISK or kind == "risk":
        if float(old_atr or 0) > 0 and float(new_atr or 0) > 0:
            return max(0, _round_half_up(lots * float(old_atr) / float(new_atr)))
    old = float(old_price or 0)
    new = float(new_price or 0)
    if old <= 0 or new <= 0:
        return lots
    return max(0, _round_half_up(lots * old / new))


def shift_stop(stop: float, old_price: float, new_price: float, side: str) -> float | None:
    """
    把止损按价差平移到新合约。

    平移后如果已经在新价格的错误一侧（多单止损不低于现价，空单不高于现价），
    返回 None，调用方改用新合约自己的保护止损，避免一开就被打掉。
    """
    try:
        base = float(stop or 0)
        old = float(old_price or 0)
        new = float(new_price or 0)
    except (TypeError, ValueError):
        return None
    if base <= 0 or old <= 0 or new <= 0:
        return None
    moved = base + (new - old)
    if str(side) == "long" and moved >= new:
        return None
    if str(side) == "short" and moved <= new:
        return None
    if moved <= 0:
        return None
    return float(moved)
