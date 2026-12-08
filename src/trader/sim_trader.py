"""
模拟交易执行器
功能：不连接任何真实软件，只在内存里记录「假装成交」。
原理：适合先跑通策略与风控；所有动作写入 data/sim_orders.jsonl。
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from loguru import logger

from .base import DEFAULT_CAPABILITIES, Capabilities, OrderRequest, OrderResult, TraderBase
from .order_timeline import now_iso


class SimTrader(TraderBase):
    """纯模拟成交。"""

    def __init__(self, data_dir: str | Path = "data") -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.record_file = self.data_dir / "sim_orders.jsonl"
        self.orders: list[dict[str, Any]] = []

    @property
    def capabilities(self) -> Capabilities:
        return DEFAULT_CAPABILITIES["sim"]

    def place_order(self, req: OrderRequest) -> OrderResult:
        order_id = f"SIM-{uuid.uuid4().hex[:8]}"
        simulated_at = now_iso()
        payload = {
            "order_id": order_id,
            "trace_id": req.trace_id,
            "bar_id": req.bar_id,
            "symbol": req.symbol,
            "side": req.side,
            "volume": req.volume,
            "filled_volume": int(req.volume),
            "price": req.price,
            "remark": req.remark,
            "simulated_fill": True,
            "simulated_at": simulated_at,
            "channel_result_at": simulated_at,
            "broker_confirmed": False,
        }
        self.orders.append(payload)

        # 旁路通知：常驻记账在 order_executor._send_and_book，这里只打 order_filled 供对账旗。
        # 有总线订阅者时不调 fill_handler，避免与 executor 重复入账。
        self._notify_fill(payload)

        # 追加写入文件，方便你用记事本查看历史
        with self.record_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")

        logger.info(
            "[模拟成交] {} {} {}手 order_id={}",
            req.side,
            req.symbol,
            req.volume,
            order_id,
        )
        return OrderResult(ok=True, message="模拟成交成功", order_id=order_id, raw=payload)

    # ── 生命周期 ────────────────────────────────────────────

    def connect(self) -> tuple[bool, str]:
        return True, "sim 已就绪"

    def shutdown(self) -> None:
        pass

    # ── 回报注册 ────────────────────────────────────────────

    def set_fill_handler(self, handler) -> None:
        # sim 所有订单立即成交，直接调用 handler（如果有）
        self._fill_handler = handler

    # ── 撤单 ────────────────────────────────────────────────
    # sim 立即成交，无挂单概念。撤单返回 ok=True 但提示无意义。

    def cancel_ref(self, order_ref: str) -> OrderResult:
        return OrderResult(
            ok=True,
            message=f"sim 立即成交，order_ref={order_ref} 无需撤单",
            order_id=order_ref,
        )

    def cancel_all_working(self, symbol: str = "") -> OrderResult:
        return OrderResult(
            ok=True,
            message=f"sim 立即成交，{symbol or '全部'} 无需撤单",
        )

    def cancel_latest(self, symbol: str = "") -> OrderResult:
        return OrderResult(
            ok=True,
            message=f"sim 立即成交，{symbol or ''} 无需撤单",
        )

    # ── 查询 ────────────────────────────────────────────────

    def fetch_account_snapshot(self) -> tuple[bool, str]:
        return True, json.dumps({"sim_orders": len(self.orders)}, ensure_ascii=False)

    def fetch_contracts(self, keyword: str = "") -> tuple[bool, str]:
        # sim 无柜台合约表，返回空；keyword 不生效
        return True, json.dumps([], ensure_ascii=False)

    def fetch_contract_costs(self, symbol: str) -> tuple[bool, dict[str, Any]]:
        return True, {
            "symbol": symbol,
            "margin_rate": 0.10,
            "multiplier": 10.0,
            "commission": 0.0002,
            "price_tick": 1.0,
            "name": f"SIM-{symbol}",
        }

    def fetch_working_orders(self) -> tuple[bool, str]:
        return True, json.dumps([], ensure_ascii=False)  # sim 无挂单

    def fetch_trades(self) -> tuple[bool, str]:
        return True, json.dumps(self.orders, ensure_ascii=False)

    # ── 状态 ────────────────────────────────────────────────

    def has_working_order(self, symbol: str | None = None) -> bool:
        return False  # sim 立即成交，永远无挂单

    def blocks_new_opens(self) -> bool:
        return False

    # ── 对账 ────────────────────────────────────────────────

    def reconcile(self, **kwargs) -> tuple[bool, str]:
        return True, "sim 无需对账"
