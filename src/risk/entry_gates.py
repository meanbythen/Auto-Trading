"""
开仓闸门共用函数（回测镜像与实盘调度同一套）。

功能：追价过大则拦下开仓。做多只计现价高于信号价，做空只计现价低于信号价。
原理：回测 live_gates 与实盘 order_pricing 以前各抄一份，容易改丢一边；
      抽到 risk 层后两边只调这里，口径不会再分叉。
"""

from __future__ import annotations


def entry_slip_blocked(
    entry_price: float,
    live_price: float,
    atr: float,
    *,
    is_long: bool,
    limit_atr: float,
    limit_points: float = 0.0,
) -> tuple[bool, float, float]:
    """开仓滑点闸门：信号价和现价差太多就不追。

    返回 (是否拦下, 不利于方向的偏移点数, 允许的上限点数)。
    上限同时开 ATR 系数与固定点数时取更严。数据不全时放行。
    """
    if entry_price <= 0 or live_price <= 0:
        return False, 0.0, 0.0
    limit = 0.0
    if limit_atr > 0 and atr > 0:
        limit = float(limit_atr) * float(atr)
    if limit_points > 0:
        limit = min(limit, float(limit_points)) if limit > 0 else float(limit_points)
    if limit <= 0:
        return False, 0.0, 0.0
    chase = (live_price - entry_price) if is_long else (entry_price - live_price)
    return chase > limit, chase, limit
