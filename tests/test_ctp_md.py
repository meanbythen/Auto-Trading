"""柜台报价的数字格式。不连接柜台。"""

from src.trader.ctp_logic import ctp_depth_row, ctp_field_symbol
from src.trader.ctp_md import (
    CtpMdClient,
    describe_quote,
    market_front,
    merge_quote,
    quote_book_key,
    quote_channel_word,
    quote_line,
    quote_text,
)


def test_market_front_comes_from_config_only() -> None:
    """行情前置只认 md_front，不再按交易端口推断。"""
    assert market_front("") == ""
    assert market_front("tcp://1.2.3.4:27236") == "tcp://1.2.3.4:27236"
    client = CtpMdClient(_settings())
    assert client.front == ""
    ok, text = client.start()
    assert ok is False
    assert "md_front" in text


def test_quote_line_ignores_missing_text_fields() -> None:
    """有没有 last_text，写成的那一行都要一样，避免日志来回刷。"""
    raw = {"symbol": "fu2701", "last": 4035, "bid": 4034, "ask": 0, "upper": 4440, "lower": 4017}
    pretty = describe_quote(raw)
    assert quote_line(raw) == quote_line(pretty)
    assert "卖一 —" in quote_line(raw)


def test_quote_text_hides_empty_prices() -> None:
    """柜台用一个特别大的数表示没有买价或卖价，窗口上显示横线。"""
    assert quote_text(4097) == "4097"
    assert quote_text(4100.5) == "4100.50"
    assert quote_text(0) == "—"
    assert quote_text(1.797e308) == "—"

    raw = {"symbol": "fu2701", "last": 4035, "bid": 4034, "ask": 0, "upper": 4440, "lower": 4017}
    assert "柜台报价" in quote_line(raw)
    assert "仿真报价" not in quote_line(raw, channel="真实")
    assert "真实报价" in quote_line(raw, channel="真实")


def test_quote_book_key_ignores_last_price_flicker() -> None:
    """最新价 9350/9355 来回跳时，买一卖一没变就不该再写日志。"""
    a = {"symbol": "lh2701", "last": 9355, "bid": 9350, "ask": 9355, "upper": 10175, "lower": 9025}
    b = {"symbol": "lh2701", "last": 9350, "bid": 9350, "ask": 9355, "upper": 10175, "lower": 9025}
    assert quote_book_key(a) == quote_book_key(b)
    live = type("S", (), {"account_kind": "live"})()
    sim = type("S", (), {"account_kind": "sim"})()
    assert quote_channel_word(live) == "真实"
    assert quote_channel_word(sim) == "仿真"

def test_quote_reads_old_instrument_field() -> None:
    """6.7 行情常把合约写在 reserve1，只读 InstrumentID 会丢跳动。"""

    class _Tick:
        InstrumentID = ""
        reserve1 = "fu2701"
        LastPrice = 4035
        BidPrice1 = 4035
        AskPrice1 = 1.797e308
        BidVolume1 = 2
        AskVolume1 = 0
        UpperLimitPrice = 4440
        LowerLimitPrice = 4017
        UpdateTime = "14:18:12"
        UpdateMillisec = 250

    assert ctp_field_symbol(_Tick()) == "fu2701"
    row = ctp_depth_row(_Tick())
    assert row is not None
    assert row["symbol"] == "fu2701"
    assert row["time"] == "14:18:12.250"
    assert quote_text(row["ask"]) == "—"
    client = CtpMdClient(_settings())
    client.wanted = "fu2701"
    assert client.apply_tick(row)
    assert client.latest is not None
    assert client.latest["bid_text"] == "4035"
    assert client.latest["ask_text"] == "—"


def test_snapshot_does_not_erase_live_ask() -> None:
    """柜台快照没有卖一时，不能把已经收到的卖一擦掉。"""
    live = describe_quote({"symbol": "fu2701", "last": 4036, "bid": 4035, "ask": 4037, "time": "14:20:01"})
    snapshot = {"symbol": "fu2701", "last": 4035, "bid": 4035, "ask": 1.797e308, "time": "14:18:12"}
    merged = merge_quote(live, snapshot, replace_empty=False)
    assert merged["ask_text"] == "4037"
    assert merged["last_text"] == "4035"
    wiped = merge_quote(live, snapshot, replace_empty=True)
    assert wiped["ask_text"] == "—"


def test_only_the_watched_contract_updates_the_quote() -> None:
    """期权代码更长，不能把期货的报价盖掉。"""
    client = CtpMdClient(_settings())
    client.wanted = "bu2612"
    assert client.apply_tick({"symbol": "bu2612C4200", "last": 10, "bid": 9, "ask": 11, "upper": 20, "lower": 1}) is False
    assert client.latest is None
    assert client.apply_tick(
        {"symbol": "bu2612", "last": 4090, "bid": 4089, "ask": 4091, "upper": 4097, "lower": 3782, "time": "14:59:00"}
    )
    assert client.latest is not None
    assert "最新 4090" in quote_line(client.latest)
    assert "涨停 4097" in quote_line(describe_quote(client.latest))


class _MdApi:
    """只记订阅请求，不连柜台。"""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], int]] = []

    def SubscribeMarketData(self, codes, count):  # noqa: N802
        self.calls.append(([str(code) for code in codes], int(count)))
        return 0


def test_multi_subscribe_keeps_each_contract_quote() -> None:
    """一次订阅多个合约，各自保存行情，互不覆盖。"""
    client = CtpMdClient(_settings())
    client.ready = True
    api = _MdApi()
    client._api = api
    ok, message = client.subscribe_many(["fu2701", "bu2612"])
    assert ok, message
    assert api.calls == [(["b'fu2701'", "b'bu2612'"], 2)]
    assert client.wanted_symbols == {"fu2701", "bu2612"}
    assert client.apply_tick({"symbol": "fu2701", "last": 4035, "bid": 4034, "ask": 4036})
    assert client.apply_tick({"symbol": "bu2612", "last": 4090, "bid": 4089, "ask": 4091})
    assert client.latest_for("fu2701")["last"] == 4035
    assert client.latest_for("bu2612")["last"] == 4090
    assert client.apply_tick({"symbol": "rb2705", "last": 3000}) is False


def test_single_subscribe_still_replaces_the_set() -> None:
    """原来的单合约订阅语义不变：再订阅一个，就只认这一个。"""
    client = CtpMdClient(_settings())
    client.ready = True
    client._api = _MdApi()
    assert client.subscribe_many(["fu2701", "bu2612"])[0]
    assert client.subscribe("fu2701")[0]
    assert client.wanted_symbols == {"fu2701"}
    assert client.apply_tick({"symbol": "bu2612", "last": 4090}) is False
    assert client.apply_tick({"symbol": "fu2701", "last": 4035})
    assert client.latest_for("bu2612") is None


def test_login_success_resubscribes_wanted_symbols() -> None:
    """断线重连登录成功后，要把之前盯着的合约再 Subscribe 一遍。"""
    client = CtpMdClient(_settings())
    client.ready = False
    api = _MdApi()
    client._api = api
    client.wanted_symbols = {"fu2701", "lh2701"}
    client.wanted = "fu2701"
    # 模拟：断开后 ready=False，再登录成功
    client.on_login(True, "")
    assert client.ready is True
    assert len(api.calls) == 1
    codes, count = api.calls[0]
    assert count == 2
    # _subscribe 可能传 bytes；统一成大写字符串比对
    normalized = {str(c).replace("b'", "").replace("'", "").upper() for c in codes}
    assert normalized == {"FU2701", "LH2701"}


def test_czce_subscribe_sends_three_digits_and_stores_four() -> None:
    """郑商所订阅发给柜台的是三位，行情回来后按四位对上交易台。"""
    client = CtpMdClient(_settings())
    client.ready = True
    api = _MdApi()
    client._api = api
    ok, message = client.subscribe_many(["SH2703", "fu2703"])
    assert ok, message
    sent = [str(code).replace("b'", "").replace("'", "") for code in api.calls[0][0]]
    assert sent == ["SH703", "fu2703"]
    assert "SH2703" in message
    assert "SH703" in message
    assert client.wanted_symbols == {"SH2703", "fu2703"}
    assert client.apply_tick({"symbol": "SH703", "last": 1489, "bid": 1487, "ask": 1489})
    assert client.latest_for("SH2703")["last"] == 1489
    assert client.latest_for("SH703")["last"] == 1489
    assert client.latest_for("SH2703")["symbol"] == "SH2703"


def test_login_success_without_wanted_does_not_subscribe() -> None:
    """首次登录时尚无订阅集合时，不要空调 Subscribe。"""
    client = CtpMdClient(_settings())
    api = _MdApi()
    client._api = api
    client.on_login(True, "")
    assert client.ready is True
    assert api.calls == []


class _settings:
    td_front = "tcp://59.36.3.115:27226"
    md_front = ""
    flow_dir = "data/ctp_flow"
    broker_id = "8080"
    user_id = "12430"
    password = ""
    project_root = ""
    login_timeout_sec = 1
