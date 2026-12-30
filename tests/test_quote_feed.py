"""CTP 五档盘口字段、报价合并与共享行情源协调。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from src.trader.ctp_logic import ctp_depth_row
from src.trader.ctp_md import CtpMdClient, describe_quote, merge_quote
from src.trader.quote_feed import QuoteFeed


class DepthStub:
    """模拟 CTP DepthMarketData 的字段。"""

    InstrumentID = "fu2703"
    ExchangeID = "SHFE"
    TradingDay = "20261230"
    ActionDay = "20261230"
    UpdateTime = "14:30:00"
    UpdateMillisec = 500
    LastPrice = 3600.0
    BidPrice1 = 3599.0
    BidPrice2 = 3598.0
    BidPrice3 = 3597.0
    BidPrice4 = 3596.0
    BidPrice5 = 3595.0
    AskPrice1 = 3601.0
    AskPrice2 = 3602.0
    AskPrice3 = 3603.0
    AskPrice4 = 3604.0
    AskPrice5 = 3605.0
    BidVolume1 = 10
    BidVolume2 = 11
    BidVolume3 = 12
    BidVolume4 = 13
    BidVolume5 = 14
    AskVolume1 = 21
    AskVolume2 = 22
    AskVolume3 = 23
    AskVolume4 = 24
    AskVolume5 = 25
    UpperLimitPrice = 4000.0
    LowerLimitPrice = 3200.0
    OpenPrice = 3590.0
    HighestPrice = 3610.0
    LowestPrice = 3580.0
    PreClosePrice = 3595.0
    PreSettlementPrice = 3590.0
    AveragePrice = 3598.0
    SettlementPrice = 0.0
    Volume = 1000
    Turnover = 36000000.0
    OpenInterest = 5000
    PreOpenInterest = 4800


def test_ctp_depth_row_extracts_five_levels_and_snapshot_stats() -> None:
    row = ctp_depth_row(DepthStub())
    assert row is not None
    assert row["symbol"] == "fu2703"
    assert row["last"] == 3600.0
    assert row["exchange_id"] == "SHFE"
    assert row["trading_day"] == "20261230"
    assert row["time"].startswith("14:30:00")
    assert row["open"] == 3590.0
    assert row["high"] == 3610.0
    assert row["low"] == 3580.0
    assert row["pre_close"] == 3595.0
    assert row["pre_settlement"] == 3590.0
    assert row["volume"] == 1000
    assert row["turnover"] == 36000000.0
    assert row["open_interest"] == 5000
    assert row["oi_change"] == 200
    assert len(row["bids"]) == 5
    assert len(row["asks"]) == 5
    assert [item["price"] for item in row["bids"]] == [3599.0, 3598.0, 3597.0, 3596.0, 3595.0]
    assert [item["volume"] for item in row["bids"]] == [10, 11, 12, 13, 14]
    assert [item["price"] for item in row["asks"]] == [3601.0, 3602.0, 3603.0, 3604.0, 3605.0]
    assert [item["volume"] for item in row["asks"]] == [21, 22, 23, 24, 25]

    view = describe_quote(row)
    assert view["last_text"] == "3600"
    assert view["change_text"] == "+10.00"
    assert view["change_pct_text"] == "+0.28%"
    assert view["volume_text"] == "1,000"
    assert view["open_interest_text"] == "5,000"
    assert view["oi_change_text"] == "+200"
    assert view["open_text"] == "3590"
    assert view["pre_settlement_text"] == "3590"
    assert view["turnover_text"] == "36,000,000.00"


def test_merge_quote_keeps_five_levels_and_can_replace_them() -> None:
    live = ctp_depth_row(DepthStub())
    assert live is not None
    old = describe_quote(live)

    snapshot = {
        "symbol": "fu2703",
        "bid": 0.0,
        "ask": 0.0,
        "bid_volume": 0,
        "ask_volume": 0,
        "upper": 4001.0,
        "lower": 3199.0,
        "time": "14:30:01",
    }
    kept = merge_quote(old, snapshot, replace_empty=False)
    assert kept["bid_text"] == "3599"
    assert kept["ask_text"] == "3601"
    assert len(kept["bids"]) == 5
    assert kept["bids"][0]["price"] == 3599.0
    assert kept["asks"][4]["volume"] == 25
    assert kept["open"] == 3590.0
    assert kept["volume"] == 1000
    assert kept["upper_text"] == "4001"
    assert kept["time_text"] == "14:30:01"

    wiped = merge_quote(old, snapshot, replace_empty=True)
    assert wiped["bid_text"] == "—"
    assert wiped["ask_text"] == "—"
    assert wiped["volume"] == 1000

    with_levels = merge_quote(
        old,
        {
            "symbol": "fu2703",
            "bids": [{"price": 3500.0, "volume": 1}] * 5,
            "asks": [{"price": 3501.0, "volume": 2}] * 5,
        },
        replace_empty=False,
    )
    assert with_levels["bids"][0]["price"] == 3500.0
    assert with_levels["asks"][4]["volume"] == 2


class _FakeMd:
    def __init__(self, row: dict[str, Any] | None, stale: float = 1.0) -> None:
        self.row = row
        self.stale = stale
        self.ensured: list[list[str]] = []

    def latest_for(self, symbol: str) -> dict[str, Any] | None:
        if self.row is None:
            return None
        return dict(self.row)

    def stale_seconds_for(self, symbol: str) -> float:
        return self.stale

    def ensure_subscribed(self, symbols: list[str]) -> tuple[bool, str]:
        self.ensured.append(list(symbols))
        return True, "ok"


def test_quote_feed_picks_freshest_source_and_unions_symbols() -> None:
    feed = QuoteFeed()
    old_row = {"symbol": "fu2703", "last": 3600.0, "bids": [], "asks": []}
    new_row = {"symbol": "fu2703", "last": 3601.0, "bids": [], "asks": []}
    desk = _FakeMd(old_row, stale=5.0)
    resident = _FakeMd(new_row, stale=0.5)
    assert feed.register_source("desk", desk)
    assert feed.register_source("resident", resident)
    assert feed.latest_for("FU2703")["last"] == 3601.0
    assert feed.source_name_for("fu2703") == "resident"
    assert feed.stale_seconds_for("fu2703") == 0.5

    requested = feed.request_symbols("chart", ["fu2703"])
    assert requested == ["fu2703"]
    assert desk.ensured[-1] == ["fu2703"]
    assert resident.ensured[-1] == ["fu2703"]

    union = feed.update_symbols("desk", ["lh2703", "fu2703"])
    assert union == ["lh2703", "fu2703"]
    assert feed.desired_symbols("desk") == ["lh2703", "fu2703"]
    assert feed.desired_symbols("chart") == ["fu2703"]
    assert feed.clear_owner("desk") == ["fu2703"]
    assert feed.unregister_source("resident", resident)
    assert feed.latest_for("fu2703")["last"] == 3600.0
    assert feed.source_name_for("fu2703") == "desk"


def test_quote_feed_discovers_and_unregisters_resident_source() -> None:
    feed = QuoteFeed()
    md = _FakeMd({"symbol": "fu2703", "last": 3600.0}, stale=1.0)
    feed.request_symbols("chart", ["fu2703"])

    running_ctx = SimpleNamespace(
        running=True,
        worker=SimpleNamespace(bot=SimpleNamespace(_md_client=md)),
    )
    assert feed.discover(running_ctx)
    assert set(feed.sources()) == {"resident"}
    assert md.ensured and md.ensured[-1] == ["fu2703"]

    stopped_ctx = SimpleNamespace(
        running=False,
        worker=SimpleNamespace(bot=SimpleNamespace(_md_client=md)),
    )
    assert feed.discover(stopped_ctx)
    assert feed.sources() == {}


def test_ensure_subscribed_adds_missing_without_clearing_existing() -> None:
    client = object.__new__(CtpMdClient)
    client.ready = False
    client._api = None
    client.wanted_symbols = set()
    client.wanted = ""
    client._md_name = lambda: "CTP行情"  # type: ignore[method-assign]

    ok, message = client.ensure_subscribed(["fu2703"])
    assert not ok
    assert "还没登录" in message
    assert "fu2703" in client.wanted_symbols
    assert client.wanted == "fu2703"

    sent: list[list[str]] = []
    client.ready = True
    client._api = object()
    client._subscribe = lambda codes: (sent.append(list(codes)) or 0)  # type: ignore[method-assign]

    ok, _message = client.ensure_subscribed(["fu2703", "lh2703"])
    assert ok
    assert "lh2703" in client.wanted_symbols
    assert "fu2703" in client.wanted_symbols
    assert sent == [["lh2703"]]

    ok, message = client.ensure_subscribed(["fu2703"])
    assert ok
    assert "已在订阅列表" in message
    assert sent == [["lh2703"]]
