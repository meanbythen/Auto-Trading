"""手工下单价格口径的纯逻辑测试。"""

from __future__ import annotations

from src.trader.manual_orders import quote_price, resolve_manual_price


def _quote() -> dict[str, object]:
    return {
        "last": 3600.0,
        "bids": [{"price": 3599.0, "volume": 10}],
        "asks": [{"price": 3601.0, "volume": 20}],
    }


def test_resolve_manual_price_modes_and_sides() -> None:
    quote = _quote()
    price, text = resolve_manual_price("对手价", "", quote, "buy_open", None)
    assert price == 3601.0 and text == "3601"
    price, _ = resolve_manual_price("对手价", "", quote, "sell_open", None)
    assert price == 3599.0
    # 买平是平空仓，吃卖一；卖平是平多仓，吃买一。
    price, _ = resolve_manual_price("对手价", "", quote, "close", "short")
    assert price == 3601.0
    price, _ = resolve_manual_price("对手价", "", quote, "close", "long")
    assert price == 3599.0
    price, _ = resolve_manual_price("最新价", "", quote, "buy_open", None)
    assert price == 3600.0
    price, text = resolve_manual_price("手动", " 3,605.5 ", quote, "buy_open", None)
    assert price == 3605.5 and text == "3605.5"
    price, _ = resolve_manual_price("手动", "3605", None, "buy_open", None)
    assert price == 3605.0


def test_resolve_manual_price_rejects_bad_or_stale_quotes() -> None:
    quote = _quote()
    price, reason = resolve_manual_price("手动", "0", quote, "buy_open", None)
    assert price is None and "大于 0" in reason
    price, reason = resolve_manual_price("对手价", "", quote, "buy_open", None, stale_seconds=12)
    assert price is None and "过期" in reason
    price, reason = resolve_manual_price("最新价", "", None, "buy_open", None)
    assert price is None and "报价" in reason
    price, reason = resolve_manual_price(
        "对手价",
        "",
        {"last": 3600.0, "asks": []},
        "buy_open",
        None,
    )
    assert price is None and "卖一" in reason


def test_quote_price_accepts_direct_fields_and_rejects_empty() -> None:
    row = {"last": 3600.0, "bid": 3598.0, "ask": 3602.0, "upper": 3900.0}
    assert quote_price(row, "last") == 3600.0
    assert quote_price(row, "bid") == 3598.0
    assert quote_price(row, "ask") == 3602.0
    assert quote_price(row, "upper") == 3900.0
    assert quote_price({"last": 0}, "last") is None
    assert quote_price(None, "last") is None
