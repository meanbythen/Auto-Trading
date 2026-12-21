"""ctp_display 单元：金额/费率格式化、合约与持仓附加列、委托状态对照。

都是纯函数，不读配置、不连柜台。
"""

from __future__ import annotations

from types import SimpleNamespace

from src.trader.ctp_display import (
    _account_num,
    _rate_only,
    _sum_cell,
    _tick_text,
    account_headline,
    cancelled_volume,
    contract_search_key,
    ctp_row_to_universe_costs,
    describe_contract,
    fee_text,
    fee_yuan_per_lot,
    merge_contract,
    money_text,
    order_matches_filter,
    order_status_caption,
    pct_from_ratio,
    position_extra,
    remaining_volume,
    same_contract,
)
from src.trader.ctp_logic import PositionView


def test_money_text_blank_and_digits() -> None:
    assert money_text(None) == "—"
    assert money_text(12.345) == "12.35"
    assert money_text(12.345, digits=1) == "12.3"


def test_pct_from_ratio_hides_zero() -> None:
    assert pct_from_ratio(0) == ""
    assert pct_from_ratio(1e-15) == ""
    assert pct_from_ratio(0.13) == "13%"
    assert pct_from_ratio(0.0005) == "0.0500%"


def test_fee_yuan_per_lot_money_rate_needs_price_and_multiplier() -> None:
    assert fee_yuan_per_lot(0, 0.0002, last_price=0, multiplier=10) is None
    assert fee_yuan_per_lot(0, 0.0002, last_price=4000, multiplier=0) is None
    assert fee_yuan_per_lot(0, 0.0002, last_price=4000, multiplier=10) == 8.0
    assert fee_yuan_per_lot(1.5, 0.0002, last_price=4000, multiplier=10) == 9.5


def test_fee_yuan_per_lot_volume_only() -> None:
    assert fee_yuan_per_lot(2.5, 0, last_price=0, multiplier=0) == 2.5


def test_fee_yuan_per_lot_all_zero_returns_zero() -> None:
    assert fee_yuan_per_lot(0, 0, last_price=0, multiplier=0) == 0.0


def test_fee_text_four_combinations() -> None:
    assert fee_text(0, 0) == ""
    assert fee_text(2.5, 0) == "2.5"
    assert fee_text(0, 0.00012) == "0.01200000%"
    assert fee_text(2.5, 0.00012) == "2.5 / 0.01200000%"


def test_ctp_row_to_universe_costs_without_row() -> None:
    fields, note = ctp_row_to_universe_costs(None, 0)
    assert fields == {}
    assert "合约资料" in note


def test_ctp_row_to_universe_costs_future_row() -> None:
    row = {
        "symbol": "bu2612",
        "name": "沥青2612",
        "volume_multiple": 10,
        "price_tick": 1,
        "long_margin_money": 0.12,
        "short_margin_money": 0.13,
        "open_volume": 2.0,
        "open_money": 0.0,
        "close_volume": 2.0,
        "close_money": 0.0,
        "close_today_volume": 2.0,
        "close_today_money": 0.0,
    }
    fields, note = ctp_row_to_universe_costs(row, 4000)
    assert fields["multiplier"] == 10.0
    assert fields["price_tick"] == 1.0
    assert fields["margin_rate_pct"] == 13.0
    assert fields["commission"] == 2.0
    assert "开仓约2元/手" in note


def test_ctp_row_to_universe_costs_option_row() -> None:
    row = {
        "symbol": "SR605C6000",
        "name": "白糖期权",
        "product_class": "2",
        "volume_multiple": 10,
        "price_tick": 0.5,
        "long_margin_money": 0.1,
        "short_margin_money": 0.1,
        "underlying_instr_id": "SR605",
        "expire_date": "20260515",
        "strike_price": 6000,
        "options_type": "1",
        "open_volume": 1.0,
        "open_money": 0.0,
        "close_volume": 1.0,
        "close_money": 0.0,
        "close_today_volume": 1.0,
        "close_today_money": 0.0,
    }
    fields, _note = ctp_row_to_universe_costs(row, 100)
    assert fields["instrument_type"] == "期权"
    assert fields["underlying"] == "SR605"
    assert fields["expiry"] == "20260515"
    assert fields["strike"] == 6000.0
    assert fields["option_type"] == "C"


def test_ctp_row_to_universe_costs_option_without_strike_or_underlying() -> None:
    row = {
        "symbol": "SR605P6000",
        "product_class": "期权",
        "options_type": "2",
        "volume_multiple": 10,
    }
    fields, _note = ctp_row_to_universe_costs(row, 0)
    assert fields["instrument_type"] == "期权"
    assert "underlying" not in fields
    assert "strike" not in fields
    assert fields["option_type"] == "P"


def test_ctp_row_to_universe_costs_ratio_only_without_price() -> None:
    """只有成交额比例、没有最新价时，不写手续费，只提示先订阅行情。"""
    row = {
        "symbol": "bu2612",
        "volume_multiple": 10,
        "open_volume": 0.0,
        "open_money": 0.0002,
        "close_volume": 0.0,
        "close_money": 0.0002,
        "close_today_volume": 0.0,
        "close_today_money": 0.0002,
    }
    fields, note = ctp_row_to_universe_costs(row, 0)
    assert "commission" not in fields
    assert "请先订阅行情" in note


def test_account_num_and_missing_key() -> None:
    assert _account_num({"balance": "12.5"}, "balance") == 12.5
    assert _account_num({"balance": "坏数字"}, "balance") == 0.0
    assert _account_num({}, "balance") == 0.0


def test_account_headline_without_funds() -> None:
    assert "还没查到" in account_headline(None)
    assert "还没查到" in account_headline({"balance": 0, "available": 0})


def test_account_headline_with_funds() -> None:
    text = account_headline({"balance": 100000, "available": 80000, "margin": 20000})
    assert "动态权益 100000.00" in text
    assert "资金使用率 20.00%" in text


def _view(**kwargs: object) -> PositionView:
    base = dict(
        long_today=0,
        long_yesterday=0,
        short_today=0,
        short_yesterday=0,
        long_open_cost=0.0,
        short_open_cost=0.0,
        long_margin=0.0,
        short_margin=0.0,
        hedge="1",
    )
    base.update(kwargs)
    return PositionView(**base)  # type: ignore[arg-type]


def test_position_extra_long_side_hits_limit_profit() -> None:
    view = _view(long_today=2, long_open_cost=4000 * 10 * 2, long_margin=8000.0)
    extra = position_extra(view, multiplier=10, last=4100, upper=4400, balance=100000, side="long")
    assert extra["spread"] == "100"
    assert extra["ratio"] == "2.50%"
    assert extra["limit_pnl"] == "8000.00"
    assert extra["share"] == "8.00%"
    assert extra["value"] == "82000.00"


def test_position_extra_long_side_without_limit_price() -> None:
    view = _view(long_today=1, long_open_cost=4000 * 10, long_margin=4000.0)
    extra = position_extra(view, multiplier=10, last=4100, side="long")
    assert extra["limit_pnl"] == ""
    assert extra["share"] == ""


def test_position_extra_short_side_uses_lower_limit() -> None:
    view = _view(short_today=2, short_open_cost=4000 * 10 * 2, short_margin=8000.0)
    extra = position_extra(view, multiplier=10, last=3900, lower=3600, side="short")
    assert extra["spread"] == "100"
    assert extra["ratio"] == "2.56%"
    assert extra["limit_pnl"] == "8000.00"


def test_position_extra_short_side_falls_back_to_upper_limit() -> None:
    view = _view(short_today=1, short_open_cost=4000 * 10, short_margin=4000.0)
    extra = position_extra(view, multiplier=10, last=3900, upper=4400, side="short")
    assert extra["limit_pnl"] == "-4000.00"


def test_position_extra_no_side_with_both_legs() -> None:
    view = _view(
        long_today=1,
        short_today=1,
        long_open_cost=4000 * 10,
        short_open_cost=4000 * 10,
        long_margin=4000.0,
        short_margin=4000.0,
    )
    extra = position_extra(view, multiplier=10, last=4100, upper=4400, balance=100000)
    assert extra["margin"] == "8000.00"
    assert extra["limit_pnl"] == "8000.00"
    assert extra["share"] == "8.00%"


def test_position_extra_no_side_short_only() -> None:
    view = _view(short_today=1, short_open_cost=4000 * 10, short_margin=4000.0)
    extra = position_extra(view, multiplier=10, last=3900)
    assert extra["spread"] == "100"
    assert extra["ratio"] == "2.56%"


def test_position_extra_without_quote_leaves_cells_empty() -> None:
    view = _view(long_today=1, long_open_cost=4000 * 10, long_margin=4000.0)
    extra = position_extra(view, multiplier=10)
    assert extra["value"] == ""
    assert extra["spread"] == ""
    assert extra["ratio"] == ""
    assert extra["limit_pnl"] == ""


def test_sum_cell_parses_text_and_ignores_placeholders() -> None:
    assert _sum_cell("1,234.5") == 1234.5
    assert _sum_cell("+5") == 5.0
    assert _sum_cell("3%") == 3.0
    assert _sum_cell("—") == 0.0
    assert _sum_cell("合计") == 0.0
    assert _sum_cell("") == 0.0
    assert _sum_cell("坏数字") == 0.0


def test_order_status_caption_pending_uses_new() -> None:
    assert order_status_caption("pending") == "待报（New）"


def test_order_status_caption_known_states() -> None:
    assert order_status_caption("filled") == "全部成交（Filled）"
    assert order_status_caption("cancelled") == "撤单（Cancelled）"


def test_order_status_caption_unknown_keeps_raw_text() -> None:
    text = order_status_caption("something_new")
    assert "something_new" in text


def test_remaining_volume_prefers_counter_value() -> None:
    assert remaining_volume(SimpleNamespace(remaining=3, volume=5, filled=1)) == 3
    assert remaining_volume(SimpleNamespace(remaining=0, volume=5, filled=2)) == 3


def test_cancelled_volume_only_for_cancelled() -> None:
    assert cancelled_volume(SimpleNamespace(status="filled", remaining=2)) == 0
    assert cancelled_volume(SimpleNamespace(status="cancelled", remaining=2)) == 2


def test_order_matches_filter_each_kind() -> None:
    assert order_matches_filter(SimpleNamespace(status="submitted"), "可撤") is True
    assert order_matches_filter(SimpleNamespace(status="filled"), "可撤") is False
    assert order_matches_filter(SimpleNamespace(status="cancelled"), "已撤") is True
    assert order_matches_filter(SimpleNamespace(status="filled"), "成交") is True
    assert order_matches_filter(SimpleNamespace(status="rejected"), "全部") is True


def test_contract_search_key_prefers_typed_text() -> None:
    assert contract_search_key("bu", "rb2705") == "bu"
    assert contract_search_key("", "bu2612") == "bu"


def test_tick_text_variants() -> None:
    assert _tick_text("坏") == ""
    assert _tick_text(0) == ""
    assert _tick_text(0.5) == "0.5"


def test_rate_only_variants() -> None:
    assert _rate_only(0) == ""
    assert _rate_only(0.00012) == "0.01200000%"


def test_describe_contract_without_row() -> None:
    assert describe_contract(None) == "没有合约资料。"


def test_describe_contract_full_row() -> None:
    row = {
        "symbol": "bu2612",
        "name": "沥青2612",
        "exchange": "SHFE",
        "volume_multiple": 10,
        "price_tick": 1,
        "long_margin_money": 0.12,
        "short_margin_money": 0.13,
        "open_volume": 2.0,
        "open_money": 0.0,
        "close_volume": 2.0,
        "close_money": 0.0,
        "close_today_volume": 2.0,
        "close_today_money": 0.0,
        "open_date": "20251201",
    }
    text = describe_contract(row)
    assert "沥青2612" in text
    assert "多头保证金 12%" in text
    assert "空头保证金 13%" in text
    assert "开仓手续费 2" in text
    assert "平今 2" in text
    assert "上市 20251201" in text


def test_merge_contract_skips_empty_values() -> None:
    merged = merge_contract({"symbol": "bu2612", "margin": 0.1}, {"margin": 0, "fee": 2.0})
    assert merged["margin"] == 0.1
    assert merged["fee"] == 2.0


def test_same_contract_compares_by_symbol_key() -> None:
    assert same_contract("SH703", "SH2703") is True
    assert same_contract("bu2612", "rb2705") is False
