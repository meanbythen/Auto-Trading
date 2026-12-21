"""测试 src/trader/ctp_orders.py 和 src/trader/order_status.py。

诚实报告：Side 是 Literal["buy_open","sell_open","close"]，不是 enum；
PositionView 用 long_today/long_yesterday 构造，long_lots 是 property；
profile_name_for_kind 在 ctp_orders 里延迟 import ctp_profile，所以 patch 在 ctp_profile 上。
"""

from __future__ import annotations

from unittest.mock import patch


from src.trader.ctp_orders import (
    ctp_order,
    flatten_order_steps,
    prepare_live_ctp_cfg,
    prepare_self_test_cfg,
    reverse_order_steps,
)
from src.trader.ctp_logic import PositionView
from src.trader.order_status import is_closed


# ---- ctp_order ----

def test_ctp_order_basic() -> None:
    req = ctp_order("fu2703", "buy_open", 2, 1800.0)
    assert req.symbol == "fu2703"
    assert req.side == "buy_open"
    assert req.volume == 2
    assert req.price == 1800.0
    assert req.trace_id  # 自动生成
    assert req.meta == {}


def test_ctp_order_all_fields() -> None:
    req = ctp_order(
        "lh2701", "buy_open", 3, 15000.0,
        position_side="long", stop_price=14900.0, bar_id="bar-001",
        remark="策略开仓", trace_id="t-001", meta={"signal": "breakout"},
    )
    assert req.position_side == "long"
    assert req.stop_price == 14900.0
    assert req.bar_id == "bar-001"
    assert req.remark == "策略开仓"
    assert req.meta == {"signal": "breakout"}
    assert req.trace_id == "t-001"


def test_ctp_order_meta_provides_trace_id() -> None:
    """meta dict 里有 trace_id（旧调用方式），也能用上。"""
    req = ctp_order("rb2710", "sell_open", 1, 3500.0, meta={"trace_id": "xyz-999"})
    assert req.trace_id == "xyz-999"


def test_ctp_order_strips_symbol() -> None:
    req = ctp_order("  fu2703  ", "buy_open", 1, 1800.0)
    assert req.symbol == "fu2703"


# ---- flatten_order_steps ----

def test_flatten_none() -> None:
    assert flatten_order_steps(None) == []


def test_flatten_single_side() -> None:
    view = PositionView(long_today=2)
    assert flatten_order_steps(view) == [
        {"side": "close", "position_side": "long", "volume": 2},
    ]


def test_flatten_locked() -> None:
    """锁仓 → 两边各平。"""
    view = PositionView(long_today=1, short_yesterday=2)
    steps = flatten_order_steps(view)
    assert len(steps) == 2
    assert {"side": "close", "position_side": "long", "volume": 1} in steps
    assert {"side": "close", "position_side": "short", "volume": 2} in steps


# ---- reverse_order_steps ----

def test_reverse_empty() -> None:
    err, steps = reverse_order_steps(None)
    assert err and steps == []

    err2, steps2 = reverse_order_steps(PositionView())
    assert err2 and steps2 == []


def test_reverse_locked() -> None:
    err, steps = reverse_order_steps(PositionView(long_today=1, short_today=1))
    assert err and steps == []


def test_reverse_long_to_short() -> None:
    """持多 → 先平多再开空。"""
    err, steps = reverse_order_steps(PositionView(long_today=2))
    assert err == ""
    assert steps == [
        {"side": "close", "position_side": "long", "volume": 2},
        {"side": "sell_open", "volume": 2},
    ]


def test_reverse_short_to_long() -> None:
    """持空 → 先平空再开多。"""
    err, steps = reverse_order_steps(PositionView(short_today=1))
    assert err == ""
    assert steps == [
        {"side": "close", "position_side": "short", "volume": 1},
        {"side": "buy_open", "volume": 1},
    ]


# ---- prepare_live_ctp_cfg / prepare_self_test_cfg ----

def test_prepare_live_sets_dry_run_false_and_kind() -> None:
    cfg = {"trade": {}}
    # profile_name_for_kind 在 ctp_profile 模块里（ctp_orders 延迟 import 它）
    with patch("src.trader.ctp_profile.profile_name_for_kind", return_value="实盘主号"):
        out = prepare_live_ctp_cfg(cfg, "live")
    assert out is cfg
    assert cfg["dry_run"] is False
    assert cfg["trade"]["ctp"]["account_kind"] == "live"
    assert cfg["trade"]["ctp"]["ctp_profile"] == "实盘主号"
    assert cfg["trade"]["ctp"]["desk_session"] is True


def test_prepare_live_no_profile_match() -> None:
    cfg = {"trade": {}}
    with patch("src.trader.ctp_profile.profile_name_for_kind", return_value=None):
        prepare_live_ctp_cfg(cfg, "sim")
    assert "ctp_profile" not in cfg["trade"]["ctp"]


def test_prepare_self_test() -> None:
    cfg: dict = {}
    out = prepare_self_test_cfg(cfg)
    assert out is cfg
    assert cfg["dry_run"] is False
    assert cfg["trade"]["ctp"]["account_kind"] == "sim"
    assert cfg["trade"]["ctp"]["desk_session"] is True


# ---- order_status: is_closed ----

def test_is_closed_short_names() -> None:
    assert is_closed("filled")
    assert is_closed("cancelled")
    assert is_closed("rejected")
    assert not is_closed("submitted")
    assert not is_closed("partial")


def test_is_closed_canonical_names() -> None:
    assert is_closed("Filled")
    assert is_closed("Cancelled")
    assert is_closed("Rejected")
    assert is_closed("Expired")
    assert not is_closed("Submitted")
    assert not is_closed("PartiallyFilled")


def test_is_closed_american_spelling() -> None:
    """美式 canceled（单 l）→ 翻译后是 Cancelled → closed。"""
    assert is_closed("canceled")


def test_is_closed_unknown_not_closed() -> None:
    """看不懂的状态 → 翻译成 Submitted → 不算结束。"""
    assert not is_closed("weird-new-state")
    assert not is_closed("")
