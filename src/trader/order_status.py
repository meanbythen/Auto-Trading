"""订单状态对照表。

功能：把本程序已经在用的短状态名，翻译成一份更细的对照名，方便和
Nautilus、AKQuant 的订单状态放在一起看。

原理：
实盘网关在 src/trader/ctp_logic.py 里仍然只写这几个字：
submitted、partial、filled、cancelled、rejected。
对账、未完成单判断、成交入账都认这几个字。这里不能把它们改掉，
否则「已报未确认」和「部分成交」会被当成另一种单，平仓和对账会错。

对照名只供研究和日志说明：
- submitted：已经进入本机或已报出，但还没有拆成「已接受」
- partial：部分成交
- filled / cancelled / rejected：已经结束
- 调用方如果自己传入 accepted、cancelpending、expired，也能翻译

未知状态翻译成 Submitted，并且不算结束。
不能把看不懂的状态当成已成交或已撤销。
本模块不被 ctp_gateway 导入，下单路径不会走到这里。
"""

from __future__ import annotations


# 左侧是本程序或调用方可能写出的名字，右侧是对照名。
_CANONICAL = {
    "new": "New",
    "submitted": "Submitted",
    "accepted": "Accepted",
    "partial": "PartiallyFilled",
    "partiallyfilled": "PartiallyFilled",
    "filled": "Filled",
    "cancelpending": "CancelPending",
    "cancelled": "Cancelled",
    "canceled": "Cancelled",
    "rejected": "Rejected",
    "expired": "Expired",
}

# 这些对照名表示单据不会再变化。Submitted、Accepted、PartiallyFilled、CancelPending 都还可能变。
_CLOSED = {"Filled", "Cancelled", "Rejected", "Expired"}


def to_canonical(status: str) -> str:
    """把现有状态翻译成对照名。空字符串和未知名字都当成尚未结束的 Submitted。"""
    key = str(status or "").strip().lower().replace("_", "").replace("-", "")
    return _CANONICAL.get(key, "Submitted")


def is_closed(status: str) -> bool:
    """对照名是否已经结束。传入本程序的短名也可以，会先翻译。"""
    name = status if status in _CLOSED or status in set(_CANONICAL.values()) else to_canonical(status)
    return name in _CLOSED
