"""
下单模拟器。

功能：按你填的品种、手数、价格和买多、卖空、平仓，调用 GuiTrader.place_order 去下单。
这一笔不记入账户。价格请离现价远一些，让同花顺只生成委托，不要马上成交。
"""

from __future__ import annotations

import copy
from typing import Any

from src.trader.base import OrderRequest, OrderResult
from src.trader.gui_trader import GuiTrader

SIDE_BY_LABEL = {"买多": "buy_open", "卖空": "sell_open", "平仓": "close"}


def parse_simulator_order(symbol: str, volume: str, price: str, side_label: str) -> OrderRequest | str:
    """把表单字收成一笔下单请求；填错时返回说明文字。"""
    code = "".join(ch for ch in str(symbol or "") if ch.isalnum())
    if len(code) < 2:
        return "请填写品种，例如 bu2612。"
    try:
        lots = int(str(volume).strip())
    except ValueError:
        return "手数要填整数。"
    if lots <= 0:
        return "手数要大于 0。"
    try:
        limit = float(str(price).strip())
    except ValueError:
        return "价格要填数字。"
    if limit <= 0:
        return "价格要大于 0。"
    side = SIDE_BY_LABEL.get(str(side_label or "").strip())
    if side is None:
        return "请选择买多、卖空或平仓。"
    return OrderRequest(code, side, lots, limit, gui_price="limit")


def run_simulator_order(cfg: dict[str, Any], request: OrderRequest) -> OrderResult:
    """用启动常驻的同一套点击去下这一笔；关 dry_run 让鼠标真点下去。"""
    live = copy.deepcopy(cfg)
    live["dry_run"] = False
    trader = GuiTrader(live)
    return trader.place_order(request)
