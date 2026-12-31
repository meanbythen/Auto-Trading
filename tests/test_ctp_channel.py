"""
CTP 报单、今昨仓、回报和对账。

不连接真实柜台，也不加载动态库。用一个假的客户端把回调按柜台的顺序送进来。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from src.trader.base import DEFAULT_CAPABILITIES, OrderRequest
from src.trader.ctp_gateway import CtpGateway, CtpSettings
from src.trader.ctp_display import (
    account_headline,
    account_pairs,
    parse_account,
    contract_search_key,
    ctp_row_to_universe_costs,
    describe_contract,
    fee_yuan_per_lot,
    format_contract_row,
    order_matches_filter,
    pct_from_ratio,
    position_footer,
    split_position_rows,
    trade_footer,
)
from src.trader.ctp_logic import (
    OFFSET_CLOSE,
    OFFSET_CLOSE_TODAY,
    OFFSET_CLOSE_YESTERDAY,
    OrderTable,
    PositionView,
    keep_order_sys_id,
    close_sides_for_view,
    direction_cn,
    offset_cn,
    reverse_open_side,
    SessionTracker,
    TrackedOrder,
    absorb_position_row,
    apply_order_report,
    format_position_marks,
    position_avg_price,
    apply_trade,
    book_differences,
    describe_positions,
    plan_close,
    product_code,
)
from src.trader.ctp_trader import CtpTrader
from src.trader.order_timeline import load_rows


def test_ctp_missing_dry_run_never_reaches_counter() -> None:
    """配置缺 dry_run 键时必须按模拟处理，不能自行连柜台发单。"""
    trader = CtpTrader({})
    ok, message = trader.connect()
    assert ok is False
    assert "模拟" in message

    ok, message = trader.reconcile({})
    assert ok is False
    assert "模拟" in message

    result = trader.place_order(
        OrderRequest(symbol="bu2612", side="buy_open", volume=1, price=4000)
    )
    assert result.ok is False
    assert "模拟" in result.message


def test_load_config_defaults_dry_run_true(tmp_path, monkeypatch) -> None:
    import src.utils.config_loader as config_loader

    monkeypatch.setattr(config_loader, "ensure_runtime_layout", lambda: tmp_path)
    monkeypatch.setattr(config_loader, "load_secrets", lambda: {})
    path = tmp_path / "config.yaml"
    path.write_text("trade:\n  symbol: bu2612\n", encoding="utf-8")

    cfg = config_loader.load_config(path)

    assert cfg["dry_run"] is True


def _settings() -> CtpSettings:
    return CtpSettings(
        td_front="tcp://127.0.0.1:1234",
        broker_id="0000",
        user_id="10001",
        password="secret",
        app_id="client_AutoTrading_1.0",
        auth_code="auth",
        flow_dir="data/ctp_flow",
        project_root="",
        order_wait_sec=0.3,
        query_interval_sec=30,
        login_timeout_sec=2,
    )


class FakeClient:
    """按脚本回应。测试可以改 on_insert，决定这笔是成交还是拒单。"""

    def __init__(self) -> None:
        self.listener = None
        self.inserts: list[dict] = []
        self.on_insert = None

    def start(self, _settings, listener) -> None:
        self.listener = listener
        listener.on_connected()

    def authenticate(self, _settings) -> None:
        self.listener.on_auth(True, "")

    def login(self, _settings) -> None:
        self.listener.on_login(True, 7, 8, "20261020", "")

    def confirm(self, _settings) -> None:
        self.listener.on_confirm(True, "")

    def query_orders(self, _settings) -> None:
        self.listener.on_query_order("", "", 0, "", True)

    def query_positions(self, _settings) -> None:
        self.listener.on_position_row(None, True)

    def query_account(self, _settings) -> None:
        self.listener.on_account(88000.5, True)

    def query_trades(self, _settings) -> None:
        self.listener.on_query_trade(None, True)

    def cancel(self, _settings, order: dict) -> None:
        self.listener.on_order_status(order["order_ref"], "5", 0, "已撤")

    def insert(self, _settings, order: dict) -> None:
        self.inserts.append(dict(order))
        if self.on_insert is not None:
            self.on_insert(self.listener, order)
            return
        self.listener.on_order_status(order["order_ref"], "3", 0, "已报")
        self.listener.on_trade(order["order_ref"], order["price"], order["volume"])

    def release(self) -> None:
        return None


def test_direction_and_offset_words() -> None:
    """买卖、开平要写成中文，方便对照无限易。"""
    assert direction_cn("0") == "买"
    assert direction_cn("1") == "卖"
    assert offset_cn("0") == "开仓"
    assert offset_cn("3") == "平今"
    assert offset_cn("4") == "平昨"


def test_keep_order_sys_id_keeps_shfe_padding() -> None:
    """上期所柜台号去掉空格就对不上，撤单会报找不到报单。"""
    assert keep_order_sys_id("13094") == "13094".rjust(12)
    assert keep_order_sys_id("     13094") == "     13094"
    assert keep_order_sys_id("  ") == ""


def test_order_table_matches_padded_order_ref() -> None:
    """柜台回报把编号补空格或前导零时，仍要找回这一笔。"""
    table = OrderTable()
    order = TrackedOrder("1", "bu2612", "0", "0", 1, 4400)
    table.add(order)
    assert table.get("1") is order
    assert table.get("           1") is order
    assert table.get("000000000001") is order
    assert table.get("2") is None


def test_product_code_does_not_treat_copper_as_corn() -> None:
    """沪铜 cu 不能因为首字母是 c 就被当成玉米。"""
    assert product_code("bu2612") == "bu"
    assert product_code("c2511") == "c"
    assert product_code("CU2601") == "cu"


def test_asphalt_and_corn_split_yesterday_then_today() -> None:
    """上期所、大商所先平昨再平今；郑商所用普通平仓。"""
    asphalt = plan_close("bu2612", 3, today=1, yesterday=2)
    assert [(item.offset, item.volume) for item in asphalt] == [
        (OFFSET_CLOSE_YESTERDAY, 2),
        (OFFSET_CLOSE_TODAY, 1),
    ]
    corn = plan_close("c2511", 1, today=0, yesterday=1)
    assert [(item.offset, item.volume) for item in corn] == [(OFFSET_CLOSE_YESTERDAY, 1)]
    copper = plan_close("cu2601", 2, today=2, yesterday=0)
    assert [(item.offset, item.volume) for item in copper] == [(OFFSET_CLOSE_TODAY, 2)]
    fuel = plan_close("fu2701", 1, today=1, yesterday=0)
    assert [(item.offset, item.volume) for item in fuel] == [(OFFSET_CLOSE_TODAY, 1)]
    sugar = plan_close("SA2701", 1, today=1, yesterday=0)
    assert [(item.offset, item.volume) for item in sugar] == [(OFFSET_CLOSE, 1)]


def test_reports_cover_accept_reject_partial_fill_and_cancel() -> None:
    """五种回报都要能认出来。"""
    order = TrackedOrder("1", "bu2612", "0", "0", 2, 4500)
    assert apply_order_report(order, status_code="3", filled=0) == "submitted"
    assert apply_trade(order, 4501, 1) == "partial"
    assert apply_trade(order, 4502, 1) == "filled"
    assert order.avg_price == 4501.5

    rejected = TrackedOrder("2", "bu2612", "0", "0", 1, 4500)
    assert apply_order_report(rejected, status_code="rejected", message="资金不足") == "rejected"

    cancelled = TrackedOrder("3", "bu2612", "1", "3", 1, 4500)
    assert apply_order_report(cancelled, status_code="5", filled=0) == "cancelled"


def test_position_rows_for_shfe_and_dce() -> None:
    """沥青按上期所拆成两行；玉米按一行里的今仓和昨仓。"""
    asphalt = PositionView()
    absorb_position_row(
        asphalt,
        {"symbol": "bu2612", "exchange": "SHFE", "direction": "2", "position": 2, "today": 0, "yesterday": 2},
    )
    absorb_position_row(
        asphalt,
        {"symbol": "bu2612", "exchange": "SHFE", "direction": "2", "position": 1, "today": 1, "yesterday": 0},
    )
    assert asphalt.long_yesterday == 2
    assert asphalt.long_today == 1
    assert asphalt.net == 3

    corn = PositionView()
    absorb_position_row(
        corn,
        {"symbol": "c2511", "exchange": "DCE", "direction": "3", "position": 4, "today": 1, "yesterday": 3},
    )
    assert corn.short_today == 1
    assert corn.short_yesterday == 3
    assert corn.net == -4


def test_dce_flat_after_close_ignores_leftover_yesterday() -> None:
    """平掉隔夜仓后，大商所昨仓数字经常还不归零，总持仓已经是 0 就算空仓。"""
    closed = PositionView()
    absorb_position_row(
        closed,
        {
            "symbol": "lh2703",
            "exchange": "DCE",
            "direction": "3",
            "position": 0,
            "today": 0,
            "yesterday": 1,
            "open_cost": 144560.0,
        },
    )
    assert closed.short_lots == 0
    assert closed.short_yesterday == 0
    assert closed.net == 0
    # 空仓行上残留的开仓成本不能再被拿去算均价。
    assert closed.short_open_cost == 0.0


def test_shfe_flat_after_close_ignores_leftover_yesterday_and_cost() -> None:
    """上期所平掉昨仓后 Position 已是 0，但 YdPosition、开仓成本可能还残留旧值。"""
    closed = PositionView()
    absorb_position_row(
        closed,
        {
            "symbol": "fu2703",
            "exchange": "SHFE",
            "direction": "3",
            "position": 0,
            "today": 0,
            "yesterday": 1,
            "open_cost": 37520.0,
            "position_profit": 0.0,
        },
    )
    assert closed.short_lots == 0
    assert closed.short_yesterday == 0
    assert closed.net == 0
    assert closed.short_open_cost == 0.0
    # 同一轮里另一行真正还持有的今仓仍照常收进来。
    absorb_position_row(
        closed,
        {
            "symbol": "fu2703",
            "exchange": "SHFE",
            "direction": "3",
            "position": 1,
            "today": 1,
            "yesterday": 0,
            "open_cost": 37000.0,
        },
    )
    assert closed.short_lots == 1
    assert closed.short_today == 1
    assert closed.short_yesterday == 0


def test_dce_yesterday_left_is_position_minus_today() -> None:
    """昨仓字段是昨收时的数。平掉一部分后它不减少，剩余昨仓用总持仓减今仓。"""
    view = PositionView()
    # 昨收空 3 手，今天平掉 2 手，又新开 1 手。现在还剩 2 手，今仓 1，昨仓字段仍是 3。
    absorb_position_row(
        view,
        {"symbol": "c2511", "exchange": "DCE", "direction": "3", "position": 2, "today": 1, "yesterday": 3},
    )
    assert view.short_today == 1
    assert view.short_yesterday == 1
    assert view.net == -2


def test_position_avg_and_profit_come_from_counter() -> None:
    """均价用开仓成本反推，浮盈直接用柜台持仓盈亏，不必自己记成交。"""
    assert position_avg_price(40310.0, 1, 10.0) == 4031.0
    assert position_avg_price(0.0, 1, 10.0) is None
    view = PositionView()
    absorb_position_row(
        view,
        {
            "symbol": "fu2701",
            "exchange": "SHFE",
            "direction": "2",
            "position": 1,
            "today": 1,
            "yesterday": 0,
            "open_cost": 40310.0,
            "position_profit": -140.0,
        },
    )
    avg, pnl = format_position_marks(view, 10.0)
    assert avg == "4031"
    assert pnl == "-140.00"


def test_locked_position_splits_into_two_rows() -> None:
    """同一合约买开和卖开要分成两行，不能挤在一起。"""
    view = PositionView(
        long_today=1,
        short_today=1,
        long_open_cost=23280.0,
        short_open_cost=22250.0,
        long_profit=-1030.0,
        short_profit=50.0,
        long_margin=5463.6,
        short_margin=5000.0,
    )
    rows = split_position_rows("c2701", view, multiplier=10.0)
    assert [item["side"] for item in rows] == ["买", "卖"]
    assert rows[0]["lots"] == "1"
    assert rows[1]["lots"] == "1"
    assert rows[0]["avg"] == "2328"
    assert rows[1]["avg"] == "2225"
    assert rows[0]["pnl"] == "-1030.00"
    assert rows[1]["pnl"] == "+50.00"
    foot = position_footer(rows)
    assert foot[0] == "合计"
    assert foot[2] == "2"
    assert foot[6] == "-980.00"
    assert foot[5] == "—"


def test_orders_newest_time_first() -> None:
    """委托按时间从新到旧，同一秒编号大的在上。

    旧版 Tk 探针模块已删；这里只锁死排序规则本身，界面实现各自复用同一约定。
    """

    def _order_row_sort_key(row: tuple[str, ...]) -> tuple[str, int]:
        # (时间, 报单号数字)——reverse=True 时新时间在上，同秒大号在上
        try:
            order_no = int(str(row[2]))
        except (TypeError, ValueError):
            order_no = 0
        return (str(row[0]), order_no)

    rows = [
        ("10:38:44", "bu2612", "1"),
        ("14:48:42", "c2701", "22"),
        ("14:48:42", "c2701", "21"),
    ]
    rows.sort(key=_order_row_sort_key, reverse=True)
    assert [row[2] for row in rows] == ["22", "21", "1"]


def test_trade_footer_sums_volume_and_money() -> None:
    """成交底栏把当天成交量、平仓盈亏、手续费加起来。"""
    rows = [
        ("10:00", "fu2701", "买", "开仓", "4035", "1", "—", "12.50", "", "投机", "13"),
        ("10:01", "c2701", "卖", "平仓", "2225", "2", "-30.00", "8.00", "", "投机", "14"),
    ]
    foot = trade_footer(rows)
    assert foot[0] == "合计"
    assert foot[1] == "2笔"
    assert foot[5] == "3"
    assert foot[6] == "-30.00"
    assert foot[7] == "20.50"
    assert foot[4] == "—"


def test_account_page_uses_counter_fields() -> None:
    """资金页要把期初、动态权益、可用、保证金都展示出来。"""
    row = {
        "pre_balance": 30000,
        "balance": 30139.28,
        "available": 30139.28,
        "margin": 0,
        "close_profit": 0,
        "position_profit": 0,
        "currency": "CNY",
    }
    text = account_headline(row)
    assert "30139.28" in text
    assert "资金使用率" in text
    pairs = dict(account_pairs({**row, "account_id": "28077"}))
    assert pairs["资金账号"] == "28077"
    assert pairs["期初权益"] == "30000.00"
    assert pairs["动态权益"] == "30139.28"
    assert pairs["市种"] == "人民币"


def test_account_pairs_does_not_treat_withdraw_quota_as_cash_out() -> None:
    """可取资金不能再减成「出入金」。翻译过的快照再显示一遍也必须还是 0。"""
    raw = {
        "pre_balance": 32743.76,
        "balance": 32743.76,
        "available": 32743.76,
        "withdraw_quota": 32743.76,
        "withdraw": 0.0,
        "deposit": 0.0,
        "account_id": "20318052",
    }
    first = dict(account_pairs(raw))
    assert first["出入金"] == "0.00"
    assert first["可取资金"] == "32743.76"
    parsed = parse_account(raw)
    second = dict(account_pairs(parsed))
    assert second["出入金"] == "0.00"
    assert second["可取资金"] == "32743.76"
    # 账本里旧快照：withdraw 已经是可取，withdraw_amt 才是出金
    old_book = {
        "pre_balance": 32743.76,
        "balance": 32743.76,
        "withdraw": 32743.76,
        "withdraw_amt": 0.0,
        "deposit": 0.0,
    }
    assert dict(account_pairs(old_book))["出入金"] == "0.00"


def test_contract_row_click_text() -> None:
    """点合约一行，要用中文把乘数、保证金、手续费念出来。"""
    assert contract_search_key("", "fu2701") == "fu"
    assert pct_from_ratio(0.13) == "13%"
    row = {
        "symbol": "ad2701",
        "name": "铝合2701",
        "exchange": "SHFE",
        "product_class": "1",
        "volume_multiple": 10,
        "price_tick": 5,
        "long_margin_money": 0.13,
        "short_margin_money": 0.13,
        "open_volume": 0.01,
        "close_volume": 0.01,
        "close_today_volume": 0,
        "open_date": "20250915",
    }
    cells = format_contract_row(row)
    assert cells[0] == "ad2701"
    assert "上期所" in cells
    assert "13%" in cells
    spoken = describe_contract(row)
    assert "ad2701" in spoken
    assert "每手 10" in spoken
    assert "13%" in spoken


def test_lh_money_rate_becomes_yuan_per_lot() -> None:
    """生猪手续费是成交额比例，不能把 0.0002 写进品种表当每手元。"""
    assert fee_yuan_per_lot(0.0002, 0.0002, last_price=9350, multiplier=16) == 29.92
    assert fee_yuan_per_lot(0.0002, 0.0002, last_price=0, multiplier=16) is None
    row = {
        "symbol": "lh2701",
        "name": "生猪",
        "volume_multiple": 16,
        "price_tick": 5,
        "long_margin_money": 0.13,
        "short_margin_money": 0.13,
        "open_volume": 0.0002,
        "open_money": 0.0002,
        "close_volume": 0.0001,
        "close_money": 0.0001,
        "close_today_volume": 0,
        "close_today_money": 0,
    }
    fields, note = ctp_row_to_universe_costs(row, 9350)
    assert fields["multiplier"] == 16
    assert fields["price_tick"] == 5
    assert fields["margin_rate_pct"] == 13
    assert fields["commission"] == 29.92
    assert fields["commission_close"] == 14.96
    assert fields["commission_close_today"] == 0.0
    assert "29.92" in note


def test_order_filter_keeps_working_orders() -> None:
    live = TrackedOrder("1", "fu2701", "0", "0", 1, 4000, status="submitted")
    done = TrackedOrder("2", "fu2701", "0", "0", 1, 4000, status="filled")
    assert order_matches_filter(live, "可撤")
    assert not order_matches_filter(done, "可撤")
    assert order_matches_filter(done, "成交")


def test_describe_positions_matches_what_user_sees() -> None:
    """柜台持仓要写成买几手、卖几手，没有仓时也要说清楚。"""
    empty = describe_positions({}, 1000.5)
    assert "没有持仓" in empty
    assert "1000.50" in empty
    text = describe_positions(
        {
            "bu2612": PositionView(long_today=2),
            "fu2701": PositionView(long_today=1),
        },
        969948.55,
    )
    assert "bu2612 买 2 手" in text
    assert "fu2701 买 1 手" in text
    assert "969948.55" in text


def test_book_mismatch_lists_the_symbol() -> None:
    remote = {"bu2612": PositionView(long_today=1)}
    assert book_differences({"bu2612": 1}, remote) == []
    notes = book_differences({"bu2612": 2}, remote)
    assert "bu2612" in notes[0]
    assert "2" in notes[0] and "1" in notes[0]


def test_reconnect_checks_orders_before_ready() -> None:
    """断线后不能直接发单，要等重新登录并查完报单。"""
    session = SessionTracker()
    assert session.on_connected() == "authenticate"
    assert session.on_authenticated(True) == "login"
    assert session.on_logged_in(True, 1, 2, "20261020") == "confirm"
    assert session.on_settlement_confirmed(True) == "query_orders"
    assert session.need_order_check is True
    session.on_orders_checked()
    assert session.ready
    assert session.on_disconnected("网络断开") == "reconnect"
    assert session.ready is False
    assert session.need_order_check is True


def test_order_query_error_keeps_reconnect_protection(monkeypatch) -> None:
    """今日委托查询失败必须连接失败并保持报单保护，成功重查后才恢复。"""
    from types import SimpleNamespace

    from src.trader.ctp_td import OpenctpClient, build_spi

    client = OpenctpClient()
    gateway = CtpGateway(_settings(), client)

    def start(_settings, listener) -> None:
        client.listener = listener
        listener.on_connected()

    monkeypatch.setattr(client, "start", start)
    monkeypatch.setattr(client, "authenticate", lambda _settings: client.listener.on_auth(True, ""))
    monkeypatch.setattr(
        client,
        "login",
        lambda _settings: client.listener.on_login(True, 7, 8, "20261020", ""),
    )
    monkeypatch.setattr(client, "confirm", lambda _settings: client.listener.on_confirm(True, ""))
    tdapi = SimpleNamespace(CThostFtdcTraderSpi=type("TraderSpi", (), {}))
    spi = build_spi(tdapi, client)
    error = SimpleNamespace(ErrorID=2, ErrorMsg="query rejected")
    monkeypatch.setattr(
        client,
        "query_orders",
        lambda _settings: spi.OnRspQryOrder(None, error, 1, True),
    )

    ok, message = gateway.connect()
    assert ok is False
    assert "今日委托查询失败" in message
    assert gateway.session.need_order_check is True

    gateway.client = client
    monkeypatch.setattr(
        client,
        "query_orders",
        lambda _settings: spi.OnRspQryOrder(None, None, 1, True),
    )
    ok, message = gateway.connect()
    assert ok, message
    assert gateway.session.need_order_check is False


def test_login_chain_then_buy_open_is_a_real_fill() -> None:
    """认证、登录、确认结算单之后，买开收到成交回报才算全部成交。"""
    client = FakeClient()
    gateway = CtpGateway(_settings(), client)
    trader = CtpTrader({"dry_run": False, "trade": {"ctp": {}}}, gateway)
    ok, message = trader.connect()
    assert ok, message
    assert "结算单" in message
    result = trader.place_order(OrderRequest("bu2612", "buy_open", 1, 4569))
    assert result.raw["filled"] is True
    assert result.raw["fill_price"] == 4569
    assert client.inserts[0]["direction"] == "0"
    assert client.inserts[0]["offset"] == "0"


def test_order_timeline_keeps_real_broker_fields(tmp_path) -> None:
    """假柜台也只走真实回报字段：本地关联号不能替代柜台编号和成交号。"""
    client = FakeClient()

    def accept_and_fill(listener, order):
        listener.on_order_status(
            order["order_ref"], "3", 0, "已报",
            exchange_id="SHFE", order_sys_id="     13094",
            detail={"insert_time": "10:00:00"},
        )
        listener.on_trade(
            order["order_ref"], order["price"], order["volume"],
            {"trade_id": "TRADE-1", "time": "10:00:01", "order_sys_id": "     13094"},
        )

    client.on_insert = accept_and_fill
    settings = _settings()
    settings.project_root = str(tmp_path)
    gateway = CtpGateway(settings, client)
    trader = CtpTrader({"dry_run": False, "trade": {"ctp": {}}}, gateway)
    reports: list[dict] = []
    trader.set_fill_handler(lambda report: reports.append(report))
    trader.connect()

    result = trader.place_order(
        OrderRequest(
            "bu2612", "buy_open", 1, 4569,
            bar_id="bar-1", trace_id="OT-CTP-1",
            meta={"theory_price": 4560, "latest_price": 4565},
        )
    )

    assert result.ok is True
    rows = load_rows(tmp_path, "OT-CTP-1")
    stages = [row["stage"] for row in rows]
    assert stages == ["preflight", "order_sent", "broker_report", "trade", "channel_result"]
    trade = next(row for row in rows if row["stage"] == "trade")
    assert trade["trade_id"] == "TRADE-1"
    assert trade["trade_time"] == "10:00:01"
    assert trade["order_sys_id"] == "     13094"
    assert trade["broker_confirmed"] is True
    assert reports[0]["trace_id"] == "OT-CTP-1"
    assert reports[0]["meta"]["theory_price"] == 4560
    assert reports[0]["trade_id"] == "TRADE-1"
    assert reports[0]["trade_received_at"]


def test_connect_timeout_releases_client_so_retry_can_restart() -> None:
    """柜台一直不回调时，超时后要释放接口，第二次连接才能重新 start。"""

    class SilentClient:
        def __init__(self) -> None:
            self.starts = 0
            self.releases = 0

        def start(self, _settings, _listener) -> None:
            self.starts += 1

        def release(self) -> None:
            self.releases += 1

    settings = _settings()
    settings.login_timeout_sec = 0.2
    settings.td_front = "not-a-front"
    first = SilentClient()
    gateway = CtpGateway(settings, first)
    ok, message = gateway.connect()
    assert ok is False
    assert "超时" in message
    assert first.releases == 1
    assert gateway.client is None
    assert gateway._started is False

    second = SilentClient()
    gateway.client = second
    ok, message = gateway.connect()
    assert ok is False
    assert second.starts == 1
    assert second.releases == 1


def test_asphalt_close_sends_yesterday_then_today() -> None:
    client = FakeClient()
    gateway = CtpGateway(_settings(), client)
    trader = CtpTrader({"dry_run": False}, gateway)
    trader.connect()
    gateway.positions["bu2612"] = PositionView(long_today=1, long_yesterday=1)
    gateway.positions_ready = True
    result = trader.place_order(
        OrderRequest("bu2612", "close", 2, 4570, position_side="long")
    )
    assert result.raw["filled"] is True
    assert [item["offset"] for item in client.inserts] == [
        OFFSET_CLOSE_YESTERDAY,
        OFFSET_CLOSE_TODAY,
    ]
    assert [item["direction"] for item in client.inserts] == ["1", "1"]


def test_corn_close_short_buys_yesterday() -> None:
    client = FakeClient()
    gateway = CtpGateway(_settings(), client)
    trader = CtpTrader({"dry_run": False}, gateway)
    trader.connect()
    gateway.positions["c2511"] = PositionView(short_yesterday=2)
    gateway.positions_ready = True
    trader.place_order(OrderRequest("c2511", "close", 2, 2300, position_side="short"))
    assert client.inserts[0]["offset"] == OFFSET_CLOSE_YESTERDAY
    assert client.inserts[0]["direction"] == "0"


def test_resting_close_must_be_cancelled_before_repricing() -> None:
    """挂着的平今没撤掉时，改价再平会报平今不足。本机先拦住。"""
    client = FakeClient()

    def rest(listener, order):
        listener.on_order_status(order["order_ref"], "3", 0, "未成交", "SHFE", "     13094")

    client.on_insert = rest
    gateway = CtpGateway(_settings(), client)
    gateway.settings.auto_cancel_on_timeout = False
    gateway.settings.order_wait_sec = 0.05
    trader = CtpTrader({"dry_run": False}, gateway)
    trader.connect()
    gateway.positions["fu2701"] = PositionView(long_today=1)
    gateway.positions_ready = True
    first = trader.place_order(OrderRequest("fu2701", "close", 1, 4029, position_side="long"))
    assert first.raw["working"] is True
    second = trader.place_order(OrderRequest("fu2701", "close", 1, 4024, position_side="long"))
    assert second.ok is False
    assert "未成交委托" in second.message


def test_fuel_oil_close_sends_close_today() -> None:
    """燃油和沥青一样在上期所，平仓必须报平今，不能报普通平仓。"""
    client = FakeClient()
    gateway = CtpGateway(_settings(), client)
    trader = CtpTrader({"dry_run": False}, gateway)
    trader.connect()
    gateway.positions["fu2701"] = PositionView(long_today=1)
    gateway.positions_ready = True
    result = trader.place_order(OrderRequest("fu2701", "close", 1, 4029, position_side="long"))
    assert result.raw["filled"] is True
    assert client.inserts[0]["offset"] == OFFSET_CLOSE_TODAY
    assert client.inserts[0]["direction"] == "1"


def test_reject_is_not_a_fill() -> None:
    client = FakeClient()

    def reject(listener, order):
        listener.on_reject(order["order_ref"], "不在交易时间")

    client.on_insert = reject
    gateway = CtpGateway(_settings(), client)
    trader = CtpTrader({"dry_run": False}, gateway)
    trader.connect()
    result = trader.place_order(OrderRequest("bu2612", "sell_open", 1, 4500))
    assert result.raw["filled"] is False
    assert "拒单" in result.message


def _gateway_on_temp_book(tmp_path, client: FakeClient) -> CtpGateway:
    """对账会把柜台资金写进账本。测试必须写临时目录，不能写正在用的账号账。"""
    settings = _settings()
    settings.project_root = str(tmp_path)
    return CtpGateway(settings, client)


def test_broker_funds_do_not_block_when_positions_match(tmp_path) -> None:
    """资金数字和本地不一样时，按柜台改本地权益，持仓一致仍允许开仓。"""
    client = FakeClient()
    gateway = _gateway_on_temp_book(tmp_path, client)
    trader = CtpTrader({"dry_run": False}, gateway)
    trader.connect()
    gateway.positions = {"bu2612": PositionView(long_today=1)}
    gateway.positions_ready = True
    # 快照标成刚查过，对账就用上面放进去的持仓，不再向假客户端重查把仓清掉。
    gateway._positions_refreshed_at = time.time()
    gateway.available = 88000
    gateway.account = {"balance": 123456.78, "available": 88000}
    trader._last_query = time.time()
    ok, note = trader.reconcile({"bu2612": 1})
    assert ok is True
    assert trader.blocks_new_opens() is False
    assert trader.last_broker_equity == 123456.78
    assert trader.last_broker_snapshot is not None
    assert trader.last_broker_snapshot["user_id"]
    assert abs(float(trader.last_broker_snapshot["balance"]) - 123456.78) < 0.01
    assert abs(float(trader.last_broker_snapshot["available"]) - 88000) < 0.01
    assert "停止开新仓" not in note


def test_mismatch_stops_new_opens_until_books_match(tmp_path) -> None:
    client = FakeClient()
    gateway = _gateway_on_temp_book(tmp_path, client)
    trader = CtpTrader({"dry_run": False}, gateway)
    trader.connect()
    gateway.positions = {"bu2612": PositionView(long_today=1)}
    gateway.positions_ready = True
    gateway._positions_refreshed_at = time.time()
    gateway.available = 1000
    trader._last_query = time.time()
    ok, note = trader.reconcile({"bu2612": 2})
    assert ok is False
    assert trader.blocks_new_opens()
    assert "停止开新仓" in note
    assert "1000.00" in note
    ok, _note = trader.reconcile({"bu2612": 1})
    assert ok is True
    assert trader.blocks_new_opens() is False


def test_query_errors_never_become_successful_reconcile_snapshot(monkeypatch) -> None:
    """持仓/资金查询报错不能变成空快照，更不能进入自动对账修复。"""
    from types import SimpleNamespace

    from src.trader.ctp_td import OpenctpClient, build_spi

    monkeypatch.setattr("src.trader.ctp_gateway.time.sleep", lambda _seconds: None)
    client = OpenctpClient()
    gateway = CtpGateway(_settings(), client)
    client.listener = gateway
    tdapi = SimpleNamespace(CThostFtdcTraderSpi=type("TraderSpi", (), {}))
    spi = build_spi(tdapi, client)
    error = SimpleNamespace(ErrorID=2, ErrorMsg="query rejected")
    monkeypatch.setattr(
        client,
        "query_positions",
        lambda _settings: spi.OnRspQryInvestorPosition(None, error, 1, True),
    )
    monkeypatch.setattr(
        client,
        "query_account",
        lambda _settings: spi.OnRspQryTradingAccount(None, error, 2, True),
    )
    gateway.session.phase = "ready"
    gateway.positions = {"bu2612": PositionView(long_today=1)}
    gateway.positions_ready = True
    gateway.account = {"balance": 100000.0, "available": 90000.0}
    gateway.available = 90000.0

    assert gateway.refresh() is False
    assert gateway.positions["bu2612"].net == 1
    assert gateway.positions_ready is False

    # 持仓查成、资金查失败也同样不能让整轮 refresh 成功。
    monkeypatch.setattr(
        client,
        "query_positions",
        lambda _settings: spi.OnRspQryInvestorPosition(None, None, 1, True),
    )
    assert gateway.refresh() is False
    assert gateway.account == {"balance": 100000.0, "available": 90000.0}

    trader = CtpTrader({"dry_run": False}, gateway)
    ok, _note = trader.reconcile({"bu2612": 1}, {"bu2612": 1})
    assert ok is False
    assert trader.last_report is not None
    assert trader.last_report.queried is False


def test_disconnect_then_reconnect_queries_orders_before_new_order() -> None:
    client = FakeClient()
    gateway = CtpGateway(_settings(), client)
    trader = CtpTrader({"dry_run": False}, gateway)
    trader.connect()
    queried = {"count": 0}
    original = client.query_orders

    def counting(settings):
        queried["count"] += 1
        original(settings)

    client.query_orders = counting
    client.listener.on_disconnected("测试断开")
    assert gateway.session.ready is False
    # 柜台自动重连后会再次认证。假的客户端在 on_connected 里把登录和查询走完。
    client.listener.on_connected()
    assert gateway.session.ready is True
    assert queried["count"] == 1
    result = trader.place_order(OrderRequest("bu2612", "buy_open", 1, 4500))
    assert result.raw["filled"] is True


def test_working_order_blocks_another_open() -> None:
    """限价还挂着、没有全部成交时，不能当成已经成交，也不能再开一笔。"""
    client = FakeClient()

    def accept_only(listener, order):
        listener.on_order_status(order["order_ref"], "3", 0, "已报")

    client.on_insert = accept_only
    settings = _settings()
    settings.order_wait_sec = 0.05
    settings.auto_cancel_on_timeout = False
    gateway = CtpGateway(settings, client)
    trader = CtpTrader({"dry_run": False}, gateway)
    trader.connect()
    result = trader.place_order(OrderRequest("bu2612", "buy_open", 1, 4569))
    assert result.raw["filled"] is False
    assert "已报" in result.message
    assert trader.has_working_order("bu2612") is True
    assert trader.blocks_new_opens() is True


def test_reconnect_query_blocks_when_broker_still_has_a_working_order() -> None:
    """查回报时，柜台还有一笔程序不认识的未完成报单，就先不开新仓。"""
    client = FakeClient()

    def query(_settings):
        client.listener.on_query_order("99", "3", 0, "bu2612", True)

    client.query_orders = query
    gateway = CtpGateway(_settings(), client)
    trader = CtpTrader({"dry_run": False}, gateway)
    trader.connect()
    assert trader.blocks_new_opens() is True
    assert "99" in gateway.unknown_working


def test_reconnect_keeps_today_filled_orders() -> None:
    """退出再登录，今天已经成交的委托也要出现在委托表。"""
    client = FakeClient()

    def query(_settings):
        client.listener.on_query_order(
            "13",
            "0",
            1,
            "fu2701",
            True,
            price=4035.0,
            volume=1,
            direction="1",
            offset="0",
            insert_time="14:18:10",
        )

    client.query_orders = query
    gateway = CtpGateway(_settings(), client)
    trader = CtpTrader({"dry_run": False}, gateway)
    trader.connect()
    order = gateway.table.get("13")
    assert order is not None
    assert order.status == "filled"
    assert order.symbol == "fu2701"
    assert gateway.unknown_working == []
    assert trader.has_working_order() is False


def test_desk_session_allows_two_working_orders() -> None:
    """交易台可同时挂两笔，方便华泰手撤和批量撤。常驻仍拦第二笔。"""

    def rest(listener, order):
        listener.on_order_status(order["order_ref"], "3", 0, "未成交", "SHFE", "     13094")

    client = FakeClient()
    client.on_insert = rest
    gateway = CtpGateway(_settings(), client)
    gateway.settings.desk_session = True
    gateway.settings.auto_cancel_on_timeout = True
    trader = CtpTrader({"dry_run": False}, gateway)
    trader.connect()
    first = trader.place_order(OrderRequest("fu2701", "buy_open", 1, 1000))
    second = trader.place_order(OrderRequest("fu2701", "buy_open", 1, 1001))
    assert first.ok is True
    assert second.ok is True
    assert "未成交委托" not in second.message


def test_empty_close_is_sent_so_counter_can_reject() -> None:
    """交易台空仓平仓要发给柜台，华泰第 8 项看柜台退回。"""
    client = FakeClient()
    gateway = CtpGateway(_settings(), client)
    gateway.settings.desk_session = True
    trader = CtpTrader({"dry_run": False}, gateway)
    trader.connect()
    gateway.positions_ready = True
    result = trader.place_order(OrderRequest("fu2701", "close", 1, 4029, position_side="long"))
    assert client.inserts
    assert client.inserts[0]["offset"] == OFFSET_CLOSE_TODAY
    assert "柜台没有" not in (result.message or "")


def test_resident_skips_empty_close() -> None:
    """常驻空仓不发平仓，避免挂机空打柜台。"""
    client = FakeClient()
    gateway = CtpGateway(_settings(), client)
    trader = CtpTrader({"dry_run": False}, gateway)
    trader.connect()
    gateway.positions_ready = True
    result = trader.place_order(OrderRequest("fu2701", "close", 1, 4029, position_side="long"))
    assert result.ok is False
    assert "未向柜台报平仓" in result.message
    assert client.inserts == []


def test_bad_orders_are_stopped_before_the_counter() -> None:
    """合约、价位、手数不对时，本机直接拒绝，测试用的假柜台也收不到。"""
    from src.trader.ctp_logic import check_order_instruction

    assert "合约代码" in check_order_instruction("ABC", 4600, 1, price_tick=1, max_volume=2)
    assert "最小变动价位" in check_order_instruction("bu2612", 0.5, 1, price_tick=1, max_volume=2)
    assert "单笔最大" in check_order_instruction("bu2612", 4600, 3, price_tick=1, max_volume=2)
    assert check_order_instruction("bu2612", 4600, 1, price_tick=1, max_volume=2) == ""
    # 期权代码不能按「字母+数字」的期货规则误拦。
    assert check_order_instruction("rb2703C3000", 65.5, 1, price_tick=0.5, max_volume=2) == ""
    assert check_order_instruction("m2601-C-3000", 120.5, 1, price_tick=0.5, max_volume=2) == ""
    assert check_order_instruction("IO2512-C-4000", 88.2, 1, price_tick=0.2, max_volume=2) == ""
    assert "最小变动价位" in check_order_instruction(
        "rb2703C3000", 65.3, 1, price_tick=0.5, max_volume=2
    )

    client = FakeClient()
    gateway = CtpGateway(_settings(), client)
    trader = CtpTrader({"dry_run": False}, gateway)
    trader.connect()
    result = trader.place_order(OrderRequest("ABC", "buy_open", 1, 4600))
    assert result.ok is False
    assert client.inserts == []


def test_option_price_tick_comes_from_contract_table() -> None:
    """期权按合约表自己的最小变动价位；期货仍用连接档案的设置。"""
    cfg = {
        "dry_run": False,
        "risk": {"contracts": {"rb2703C3000": {"multiplier": 10, "price_tick": 0.5}}},
    }
    trader = CtpTrader(cfg, CtpGateway(_settings(), FakeClient()))
    assert trader._instruction_tick("rb2703C3000") == 0.5
    assert trader._instruction_tick("rb2703") == 1.0
    # 合约表里没配的期权不套用期货 tick，跳过本机价位检查，交给柜台。
    assert trader._instruction_tick("rb2703P2500") == 0.0


def test_order_and_cancel_counts_warn_at_the_threshold() -> None:
    """报单、撤单按笔数计，到了阈值要写出警示。"""
    from src.trader.ctp_logic import OrderActivity

    activity = OrderActivity(order_warn=2, cancel_warn=2)
    assert "阈值" not in activity.note_order()
    assert "阈值" in activity.note_order()
    assert activity.orders == 2
    first_cancel = activity.note_cancel()
    assert activity.cancels == 1
    assert "阈值" not in first_cancel
    assert "阈值" in activity.note_cancel()
    assert activity.cancels == 2


def test_activity_syncs_up_to_broker_day_count() -> None:
    """重启后本机是 0，要用柜台今天的委托笔数补上，刷新时不能把新报的单冲掉。"""
    from src.trader.ctp_logic import OrderActivity

    activity = OrderActivity()
    activity.sync_from_broker_count(12)
    assert activity.orders == 12
    activity.note_order()
    assert activity.orders == 13
    activity.sync_from_broker_count(12)
    assert activity.orders == 13


def test_sim_profile_refuses_the_live_account() -> None:
    """
    仿真档案不能拿实盘资金账号登录。
    新逻辑：profile.user_id 留空时才挡（提醒用户去 profile 补仿真账号）；
    profile.user_id 显式填了的，信任它，哪怕和 account.user_id 恰好相等。
    """
    from src.trader.ctp_logic import test_front_blocks_live_account

    # sim profile 没填 user_id，但 account.user_id 有值 → 挡
    text = test_front_blocks_live_account("sim", "", "20318052")
    assert "仿真" in text

    # sim profile 显式填了（哪怕和 account 一样）→ 信任，不挡
    assert test_front_blocks_live_account("sim", "10001", "10001") == ""

    # sim profile 填了仿真账号，account 是实盘号 → 不挡
    assert test_front_blocks_live_account("sim", "10001437", "20318052") == ""

    # live 档案 → 完全不挡
    assert test_front_blocks_live_account("live", "20318052", "20318052") == ""


def test_seat_not_connected_explains_sim_account() -> None:
    """仿真夜里席位没挂上交易所时，要写明现在连的是 28077 不是资金账号。"""
    from src.trader.ctp_logic import explain_ctp_reject

    text = explain_ctp_reject(
        "CTP:该交易席位未连接到交易所",
        account_kind="sim",
        user_id="28077",
    )
    assert "28077" in text
    assert "真实账号" in text


def test_cancel_uses_the_counter_id() -> None:
    """没有柜台号也能用 Front+Session 撤；有柜台号时要带上补齐空格的编号。"""
    from src.trader.ctp_logic import TrackedOrder, keep_order_sys_id

    client = FakeClient()
    sent = []
    client.cancel = lambda _settings, order: sent.append(dict(order))
    gateway = CtpGateway(_settings(), client)
    trader = CtpTrader({"dry_run": False}, gateway)
    order = TrackedOrder("7", "bu2612", "0", "0", 1, 4500.0, status="submitted")
    gateway.table.add(order)
    first = trader.cancel_latest("bu2612")
    assert first.ok is True
    assert sent[0]["exchange_id"] == "SHFE"
    order.order_sys_id = "1001"
    second = trader.cancel_latest("bu2612")
    assert second.ok is True
    assert sent[1]["order_sys_id"] == keep_order_sys_id("1001")
    assert gateway.activity.cancels == 2


def test_missing_front_does_not_crash() -> None:
    """明天技术还没给前置时，下单要说明缺什么，而不是抛异常。"""
    trader = CtpTrader({"dry_run": False, "account": {}, "trade": {"ctp": {}}})
    result = trader.place_order(OrderRequest("bu2612", "buy_open", 1, 4500))
    assert result.ok is False
    assert "交易前置" in result.message


def test_shfe_contract_is_sent_in_lowercase() -> None:
    """上期所沥青必须小写。写成 BU2612，柜台会回找不到合约。"""
    from src.trader.ctp_logic import ctp_exchange_id, ctp_instrument_id

    assert ctp_instrument_id("bu2612") == "bu2612"
    assert ctp_instrument_id("BU2612") == "bu2612"
    assert ctp_exchange_id("bu2612") == "SHFE"
    assert ctp_instrument_id("SA2701") == "SA701"
    assert ctp_exchange_id("c2511") == "DCE"


def test_place_order_connects_before_checking_working_orders() -> None:
    """断线时本地委托表可能是空的：先重连并查回未成交单，再判断有没有挂单。"""
    from src.trader.ctp_logic import TrackedOrder

    client = FakeClient()
    gateway = CtpGateway(_settings(), client)
    trader = CtpTrader({"dry_run": False}, gateway)
    gateway.session.phase = "disconnected"
    gateway.session.need_order_check = False
    calls: list[str] = []

    def fake_connect() -> tuple[bool, str]:
        calls.append("connect")
        gateway.session.phase = "ready"
        gateway.session.need_order_check = False
        gateway.table.add(TrackedOrder("9", "bu2612", "0", "0", 1, 4500.0, status="submitted"))
        return True, "已连接"

    trader.connect = fake_connect  # type: ignore[method-assign]
    result = trader.place_order(OrderRequest("bu2612", "buy_open", 1, 4500))

    assert calls == ["connect"]
    assert result.ok is False
    assert "未成交委托" in result.message


def test_other_accounts_orders_are_not_our_errors() -> None:
    """本程序没发过的成交/拒单：on_trade 会创建 TrackedOrder foreign=True 以保持柜台一致，
    on_reject/on_cancel_error 继续跳过（没有对应的 order_ref）。"""
    gateway = CtpGateway(_settings(), FakeClient())
    gateway.on_trade("别人的单", 2746.0, 1)
    gateway.on_reject("另一笔", "CTP:资金不足")
    gateway.on_cancel_error("29202", "不能撤销强平单")
    assert gateway.foreign_reports == 3
    # on_trade 现在会创建 foreign TrackedOrder，保持账本与柜台一致
    order = gateway.table.get("别人的单")
    assert order is not None
    assert order.foreign is True
    # on_reject/on_cancel_error 无对应 order_ref，还是跳过


def test_foreign_report_notice_live_is_not_shared_sim() -> None:
    """实盘说其他终端/CTP条件单；仿真才说公用账号。"""
    from src.trader.ctp_logic import foreign_report_notice

    live = foreign_report_notice("live")
    sim = foreign_report_notice("sim")
    assert "同花顺" in live
    assert "CTP 条件止损" in live
    assert "仿真公用" not in live
    assert "别人的单" in sim
    assert "CTP 条件止损" not in sim


def test_live_foreign_order_log_does_not_say_sim_shared() -> None:
    """真实账号收到其他终端/CTP条件单回报时，日志不能写成仿真公用账号。"""
    from loguru import logger

    settings = _settings()
    settings.account_kind = "live"
    gateway = CtpGateway(settings, FakeClient())
    seen: list[str] = []
    hid = logger.add(lambda message: seen.append(str(message)), format="{message}")
    try:
        gateway.on_order_status("1", "a", 0, "报单已提交")
        gateway.on_order_status("1", "3", 0, "未成交")
        gateway.on_order_status("1", "5", 0, "已撤单")
    finally:
        logger.remove(hid)
    blob = "".join(seen)
    assert "仿真公用账号" not in blob
    assert "同花顺" in blob
    # 同一个 order 的多次状态变化只触发一次 foreign_report
    assert gateway.foreign_reports == 1


def test_order_status_log_does_not_stack_filled_and_unfilled() -> None:
    """本机已记全部成交时，柜台再推「未成交」不要写成「全部成交 未成交」。"""
    from loguru import logger

    gateway = CtpGateway(_settings(), FakeClient())
    order = TrackedOrder("3", "lh2701", "1", "1", 1, 9395.0, status="filled")
    gateway.table.add(order)
    seen: list[str] = []
    hid = logger.add(lambda message: seen.append(str(message)), format="{message}")
    try:
        gateway.on_order_status("3", "3", 0, "未成交")
    finally:
        logger.remove(hid)
    blob = "".join(seen)
    assert "全部成交 未成交" not in blob
    assert "柜台原文" in blob


def test_unknown_order_status_with_contract_is_still_foreign() -> None:
    """未知报单带合约代码也会收编成 foreign TrackedOrder，
    让后续 on_trade 能走通保持柜台一致。"""
    gateway = CtpGateway(_settings(), FakeClient())
    booked: list[dict[str, object]] = []
    gateway.fill_handler = lambda report: booked.append(report)

    gateway.on_order_status(
        "888",
        "1",
        1,
        "部分成交",
        detail={"symbol": "bu2612", "direction": "0", "offset": "0"},
    )
    gateway.on_trade("888", 4569.0, 1, {"symbol": "bu2612"})

    order = gateway.table.get("888")
    assert order is not None
    # 61.5.11：成交回报进来后 foreign 改成 False，按程序管理仓处理止损。
    assert order.foreign is False
    # 同一个 order 的 on_order_status + on_trade 只触发一次 foreign_report
    assert gateway.foreign_reports == 1
    # fill_handler 应该收到了成交 report（foreign 也会走记账链路）
    assert len(booked) >= 1


def test_query_discovered_order_fill_is_booked_to_match_broker() -> None:
    """重启后查询到的外部终端报单，成交也会入账；成交后按非 foreign 管理。"""
    client = FakeClient()

    def query(_settings):
        client.listener.on_query_order("77", "3", 0, "bu2612", True)

    client.query_orders = query
    gateway = CtpGateway(_settings(), client)
    booked: list[dict[str, object]] = []
    gateway.fill_handler = lambda report: booked.append(report)
    trader = CtpTrader({"dry_run": False}, gateway)
    trader.connect()

    gateway.on_trade("77", 4569.0, 1, {"symbol": "bu2612"})

    # foreign 的 order 也会生成 report 让 fill_handler 处理
    assert len(booked) >= 1
    order = gateway.table.get("77")
    assert order is not None
    assert order.foreign is False


def test_price_band_comes_from_the_instrument_query() -> None:
    """涨停价和跌停价用柜台合约资料，不拿同花顺的现价来猜。"""
    client = FakeClient()

    def query_depth(_settings, symbol: str) -> None:
        client.listener.on_instrument(
            {"symbol": symbol, "upper": 4500, "lower": 4100.5},
            True,
            "",
        )

    client.query_depth = query_depth
    gateway = CtpGateway(_settings(), client)
    client.listener = gateway
    gateway.session.on_connected()
    gateway.session.on_authenticated(True)
    gateway.session.on_logged_in(True, 1, 2, "20261022")
    gateway.session.on_settlement_confirmed(True)
    gateway.session.on_orders_checked()
    from loguru import logger

    seen: list[str] = []
    hid = logger.add(lambda message: seen.append(str(message)), format="{message}")
    try:
        ok, text = gateway.query_price_band("bu2612")
    finally:
        logger.remove(hid)
    assert ok
    assert "涨停 4500" in text
    assert "跌停 4100.50" in text
    assert all("柜台快照" not in line for line in seen)


# ---------------------------------------------------------------- 报单终态与部分成交


def test_part_traded_not_queueing_ends_the_order_with_a_partial_fill() -> None:
    """部分成交后剩余被撤：报单要结束，成交的那一手只记一次账。"""
    client = FakeClient()
    seen: list[tuple[int, str]] = []

    def partial_then_gone(listener, order):
        listener.on_order_status(order["order_ref"], "1", 1, "部分成交", order_sys_id="1001")
        listener.on_order_status(order["order_ref"], "2", 1, "部分成交剩余已撤")

    client.on_insert = partial_then_gone
    gateway = CtpGateway(_settings(), client)
    trader = CtpTrader({"dry_run": False}, gateway)
    trader.set_fill_handler(lambda report: seen.append((int(report["filled"]), report["status"])))
    trader.connect()
    result = trader.place_order(OrderRequest("bu2612", "buy_open", 2, 4569))
    assert result.ok is True
    assert result.raw["filled"] is False
    assert result.raw["filled_volume"] == 1
    assert result.raw["accounted"] is True
    assert "成交1手后撤单" in result.message
    assert seen == [(1, "cancelled")]
    # 报单已经结束，不能一直挡住后续开平。
    assert trader.has_working_order("bu2612") is False


def test_no_trade_not_queueing_is_terminal() -> None:
    """未成交且已经不在队列（状态 4）也要算结束，不能一直显示「已报」。"""
    from src.trader.ctp_logic import is_terminal

    order = TrackedOrder("1", "bu2612", "0", "0", 1, 4500, status="submitted")
    assert apply_order_report(order, status_code="4", filled=0) == "cancelled"
    order.status = "submitted"
    assert apply_order_report(order, status_code="5", filled=0) == "cancelled"
    assert is_terminal("cancelled")


def test_cancelled_partial_order_is_accounted_once_by_the_gateway() -> None:
    """撤单回报如果带着成交手数，网关也要补记账，避免内部持仓永远少一截。"""
    seen: list[int] = []
    gateway = CtpGateway(_settings(), FakeClient())
    gateway.fill_handler = lambda report: seen.append(int(report["filled"]))
    order = TrackedOrder("1", "bu2612", "0", "0", 2, 4500, status="submitted")
    gateway.table.add(order)
    gateway.on_order_status("1", "5", 1, "已撤，部分成交")
    assert order.status == "cancelled"
    assert seen == [1]
    # 再来一条迟到的成交回报，不能重复记账。
    gateway.on_trade("1", 4501, 1)
    assert seen == [1]


def test_fill_accounting_runs_outside_the_gateway_lock() -> None:
    """记账要写账本、改配置、读 Excel，不能占着网关锁，否则报单回调被卡住、submit 超时撤单。"""
    acquired: list[bool] = []
    gateway = CtpGateway(_settings(), FakeClient())
    order = TrackedOrder("1", "bu2612", "0", "0", 1, 4500, status="submitted")
    gateway.table.add(order)

    def _handler(report: dict[str, object]) -> bool:
        got = gateway._lock.acquire(blocking=False)  # noqa: SLF001 - 测试锁是否已释放
        acquired.append(got)
        if got:
            gateway._lock.release()  # noqa: SLF001
        return True

    gateway.fill_handler = _handler
    gateway.on_trade("1", 4500.0, 1, {"symbol": "bu2612"})

    assert acquired == [True]


# ---------------------------------------------------------------- 超时自动撤单


def _auto_cancel_trader(client: FakeClient, *, cancel_wait_sec: float = 0.3, on: bool = True):
    settings = _settings()
    settings.order_wait_sec = 0.05
    settings.cancel_wait_sec = cancel_wait_sec
    settings.auto_cancel_on_timeout = on
    gateway = CtpGateway(settings, client)
    trader = CtpTrader({"dry_run": False}, gateway)
    trader.connect()
    return gateway, trader


def test_timeout_auto_cancels_the_resting_order() -> None:
    """等待回报超时后单子还挂着：自动撤单，不再留在柜台等行情反向时成交。"""
    client = FakeClient()
    cancels: list[dict] = []

    def accept(listener, order):
        listener.on_order_status(order["order_ref"], "3", 0, "已报", order_sys_id="1001")

    def cancel(_settings, payload):
        cancels.append(dict(payload))
        client.listener.on_order_status(payload["order_ref"], "5", 0, "已撤")

    client.on_insert = accept
    client.cancel = cancel
    gateway, trader = _auto_cancel_trader(client)
    result = trader.place_order(OrderRequest("bu2612", "buy_open", 1, 4569))
    assert len(cancels) == 1
    assert result.raw["working"] is False
    assert result.raw["filled_volume"] == 0
    assert result.ok is False
    assert "未成交" in result.message
    assert trader.has_working_order("bu2612") is False


def test_timeout_without_counter_id_keeps_blocking_new_orders() -> None:
    """没有柜台编号时仍会用 Front+Session 去撤；柜台若没回撤单，单子还算挂着。"""
    client = FakeClient()
    cancels: list[dict] = []

    def accept(listener, order):
        listener.on_order_status(order["order_ref"], "3", 0, "已报")

    client.on_insert = accept
    client.cancel = lambda _settings, payload: cancels.append(dict(payload))
    gateway, trader = _auto_cancel_trader(client)
    result = trader.place_order(OrderRequest("bu2612", "buy_open", 1, 4569))
    assert len(cancels) == 1
    assert result.raw["working"] is True
    assert gateway.table.get("1").status == "submitted"
    assert trader.has_working_order("bu2612") is True


def test_auto_cancel_can_be_switched_off() -> None:
    """配置关掉自动撤单时，超时后保持原来的挂单行为。"""
    client = FakeClient()
    cancels: list[dict] = []

    def accept(listener, order):
        listener.on_order_status(order["order_ref"], "3", 0, "已报", order_sys_id="1001")

    client.on_insert = accept
    client.cancel = lambda _settings, payload: cancels.append(dict(payload))
    gateway, trader = _auto_cancel_trader(client, on=False)
    trader.place_order(OrderRequest("bu2612", "buy_open", 1, 4569))
    assert cancels == []
    assert gateway.table.get("1").status == "submitted"


def test_settings_read_the_auto_cancel_switches() -> None:
    """两个新开关从 config.yaml 的 trade.ctp 段读入。"""
    settings = CtpSettings.from_cfg(
        {"trade": {"ctp": {"auto_cancel_on_timeout": "false", "cancel_wait_sec": 1.5}}}
    )
    assert settings.auto_cancel_on_timeout is False
    assert settings.cancel_wait_sec == 1.5


def test_order_report_and_trade_event_do_not_double_count() -> None:
    """委托回报带累计量、成交回报带增量，同一笔成交不能被算两遍。"""
    from src.trader.ctp_logic import TrackedOrder

    order = TrackedOrder("1", "bu2612", "0", "0", 2, 4500)
    assert apply_order_report(order, status_code="1", filled=1) == "partial"
    assert order.filled == 1
    # 同一笔成交的增量回报再来一次：累计值仍是 1，不能变成 2。
    assert apply_trade(order, 4501, 1) == "partial"
    assert order.filled == 1
    assert order.traded == 1
    # 下一手：委托累计 2 → 全部成交。
    assert apply_order_report(order, status_code="1", filled=2) == "filled"
    assert order.filled == 2
    assert apply_trade(order, 4502, 1) == "filled"
    assert order.filled == 2
    assert order.traded == 2


def test_finish_locked_waits_for_trade_price() -> None:
    """全部成交但还没有成交价时，不能按限价记账，但要立刻叫醒等报单的线程。

    67.14.21：原先这里既不记账也不唤醒，submit 会白等满 order_wait_sec
    再去撤一张已经成交的单。现在只保证「不记账」，等待器照常唤醒。
    """
    import threading

    gateway = CtpGateway(_settings(), FakeClient())
    gateway.fill_handler = lambda _report: True
    order = TrackedOrder("3", "fu2701", "1", "0", 1, 3880.0, status="filled", filled=1, avg_price=0.0)
    event = threading.Event()
    gateway._waiters["3"] = event
    report, waiter = gateway._finish_locked(order)
    assert report is None
    assert waiter is event
    order.avg_price = 3892.0
    report, waiter = gateway._finish_locked(order)
    assert waiter is event
    assert report is not None


def test_runner_rolls_over_daytime_counters_when_date_changes(tmp_path) -> None:
    """挂机跨日后，昨日盈亏、开仓次数和日亏熔断必须清零；持仓不动。"""
    from src.scheduler.runner import TradingBot

    cfg = {
        "dry_run": False,
        "trade": {"symbol": "bu2612", "executor": "sim", "volume": 1},
        "strategy": {
            "engine": "daily_body",
            "timeframe": "5",
            "trail_timeframe": "5",
            "symbols": ["bu2612"],
        },
        "schedule": {"scan_interval_sec": 30, "trading_sessions": [["09:00", "15:00"]]},
        "risk": {"sizing_mode": "fixed", "capital": 10000, "max_daily_loss": 1000},
        "data": {},
        "_project_root": str(tmp_path),
    }
    bot = TradingBot(cfg)
    from src.strategy.types import PositionState

    # 隔夜持仓：换日只清日内计数，这一手要留着，并写进事件记录。
    bot.strategy.positions["bu2612"] = PositionState(
        symbol="bu2612",
        side="long",
        volume=1,
        entry_price=4500.0,
        initial_stop=4400.0,
        trail_stop=4450.0,
    )
    bot.trading_day = "2000-01-01"
    bot.risk.daily_pnl = -500.0
    bot.risk.orders_today = 3
    bot.risk.open_orders_today = 3
    bot.risk.halted = True
    bot.risk.halt_reason = "旧熔断"
    bot.risk.halt_kind = "daily_loss"

    assert bot._rollover_trading_day() is True
    assert bot.risk.daily_pnl == 0.0
    assert bot.risk.orders_today == 0
    assert bot.risk.open_orders_today == 0
    assert bot.risk.halted is False
    assert bot.risk.halt_reason == ""
    # 跨日持仓还在，开仓价/止损都没被清掉。
    held = bot.strategy.positions["bu2612"]
    assert held.side == "long" and held.volume == 1
    assert held.entry_price == 4500.0 and held.trail_stop == 4450.0

    rows = [
        json.loads(line)
        for line in (tmp_path / "data" / "events.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    rollover = [row for row in rows if row.get("event") == "day_rollover"][-1]
    assert rollover["daily_pnl_before"] == -500.0
    assert rollover["positions"]["bu2612"]["volume"] == 1
    assert rollover["positions"]["bu2612"]["trail_stop"] == 4450.0
    # 同一天再调用不重复清零。
    assert bot._rollover_trading_day() is False


def test_strategy_volume_cannot_exceed_risk_sized_lots(tmp_path: Path) -> None:
    """策略写 meta.volume 时只能往下压，不能超过资金管理算出的手数。"""
    from types import SimpleNamespace

    from src.scheduler.runner import TradingBot
    from src.strategy.types import StrategyAction, StrategyDecision

    class FakeSizer:
        @staticmethod
        def calc_open(*_args, **_kwargs):
            return SimpleNamespace(volume=1, reason="风控只允许1手")

    class FakeRisk:
        positions: dict[str, int] = {}

        @staticmethod
        def total_abs_position() -> int:
            return 0

    stub = SimpleNamespace(sizer=FakeSizer(), risk=FakeRisk(), root=tmp_path)
    decision = StrategyDecision(
        StrategyAction.BUY_OPEN,
        "jm2701",
        "测试",
        entry_price=1000.0,
        stop_price=970.0,
        meta={"volume": 3},
    )
    vol, note = TradingBot._size_open(stub, decision)
    assert vol == 1
    assert "取小1手" in note

    # 填 0 手时仍然跳过，不会被当成「没指定」。
    decision.meta = {"volume": 0}
    vol, _note = TradingBot._size_open(stub, decision)
    assert vol == 0


def test_live_size_open_uses_current_books_net_kelly_samples(tmp_path: Path, monkeypatch) -> None:
    """实盘和回测走同一个 plan_from_config，账本净样本足够但负期望时回退固定风险。"""
    from types import SimpleNamespace

    from src.risk.sizing import PositionSizer
    from src.scheduler.runner import TradingBot
    from src.strategy.types import StrategyAction, StrategyDecision

    book = {
        "trades": [
            row
            for day in (1, 2)
            for row in (
                {
                    "time": f"2026-11-{day:02d} 09:00:00",
                    "symbol": "bu2701",
                    "offset": "开仓",
                    "direction": "多",
                    "price": 100,
                    "volume": 1,
                    "multiplier": 10,
                    "commission": 1,
                },
                {
                    "time": f"2026-11-{day:02d} 10:00:00",
                    "symbol": "bu2701",
                    "offset": "平仓",
                    "direction": "多",
                    "price": 90,
                    "volume": 1,
                    "multiplier": 10,
                    "commission": 1,
                },
            )
        ]
    }
    monkeypatch.setattr("src.account.signal_book.load_book", lambda _root: book)
    cfg = {
        "trade": {"volume": 1},
        "backtest": {"slippage_ticks": 0},
        "risk": {
            "sizing_mode": "risk_pct",
            "capital": 100_000,
            "risk_per_trade_pct": 1,
            "min_volume": 1,
            "ignore_margin_cap": True,
            "contracts": {"bu": {"multiplier": 10}},
            "dynamic": {"enabled": False},
            "kelly": {"enabled": True, "auto_from_ledger": True, "min_samples": 2},
        },
    }

    class FakeRisk:
        positions: dict[str, int] = {}

        @staticmethod
        def total_abs_position() -> int:
            return 0

    stub = SimpleNamespace(
        sizer=PositionSizer(cfg), risk=FakeRisk(), root=tmp_path, cfg=cfg, trader=None
    )
    decision = StrategyDecision(
        StrategyAction.BUY_OPEN, "bu2701", "测试", entry_price=100, stop_price=99
    )
    volume, reason = TradingBot._size_open(stub, decision)
    assert volume > 0
    assert "最近2笔净平仓" in reason
    assert "回退固定风险" in reason


def test_order_volume_cap_reads_the_ctp_settings() -> None:
    """算仓前先读交易对象的单笔上限；GUI 没有 settings 时不压手数。"""
    from types import SimpleNamespace

    from src.scheduler.order_executor import order_volume_cap

    ctp = SimpleNamespace(settings=SimpleNamespace(max_order_volume=2))
    assert order_volume_cap(ctp) == 2

    gui = SimpleNamespace()
    assert order_volume_cap(gui) is None


def test_runner_accounts_the_partial_fill_left_over_by_the_broker() -> None:
    """柜台回调没记账时，调度层要按成交手数补记，而不是整笔当没成交。"""
    from src.scheduler.runner import TradingBot
    from src.strategy.types import StrategyAction, StrategyDecision
    from src.trader.base import OrderResult

    applied: list[tuple[int, float]] = []

    class Stub:
        def _apply_fill_accounting(self, symbol, decision, vol, entry, fill, **_kwargs):
            applied.append((vol, fill))

        def _record_event(self, event, **_kwargs):
            return None

    decision = StrategyDecision(StrategyAction.BUY_OPEN, "bu2612", "测试", entry_price=4569)
    result = OrderResult(
        ok=True,
        message="成交1手后撤单（共成交 1 手）",
        raw={
            "filled": False,
            "accounted": False,
            "fill_price": 4569.0,
            "filled_volume": 1,
            "accounted_volume": 0,
            "working": False,
            "statuses": ["成交1手后撤单"],
        },
    )
    TradingBot._finish_ctp_order(Stub(), decision, 2, result, "buy_open", "")
    assert applied == [(1, 4569.0)]


def test_ctp_fill_passes_fill_key_and_stop_price() -> None:
    """柜台回报要带上报单号加手数的去重键，以及止损价。"""
    from src.scheduler.runner import TradingBot

    seen: dict = {}

    class Stub:
        def _apply_fill_accounting(self, symbol, decision, vol, entry, fill, **kwargs):
            seen.update(
                symbol=symbol,
                action=decision.action.value,
                vol=vol,
                entry=entry,
                fill=fill,
                **kwargs,
            )

        def _record_event(self, *args, **kwargs):
            return None

    report = {
        "order_ref": "7",
        "symbol": "bu2612",
        "direction": "0",
        "offset": "0",
        "avg_price": 4569,
        "filled": 1,
        "bar_id": "2026-11-01 10:00",
        "stop_price": 4500,
    }
    TradingBot._on_ctp_fill(Stub(), report)
    assert seen["fill_key"] == "ctp:7:1"
    assert seen["stop_price"] == 4500.0


def test_duplicate_ctp_fill_report_is_not_booked_twice(tmp_path, monkeypatch) -> None:
    """同一份柜台回报再来一次，账本只记一笔，持仓也不能加两次。"""
    from src.account.signal_book import load_book
    from src.scheduler.runner import TradingBot

    # 记账成功后会把余额写进真实配置文件，测试里必须挡住。
    monkeypatch.setattr(
        "src.account.signal_book.write_capital_to_config", lambda balance, **kwargs: None
    )
    cfg = {
        "dry_run": False,
        "trade": {"symbol": "bu2612", "executor": "sim", "volume": 1},
        "strategy": {
            "engine": "daily_body",
            "timeframe": "5",
            "trail_timeframe": "5",
            "symbols": ["bu2612"],
        },
        "schedule": {"scan_interval_sec": 30, "trading_sessions": [["09:00", "15:00"]]},
        "risk": {"sizing_mode": "fixed", "capital": 10000, "max_daily_loss": 1000},
        "data": {},
        "_project_root": str(tmp_path),
    }
    bot = TradingBot(cfg)
    report = {
        "order_ref": "9",
        "symbol": "bu2612",
        "direction": "0",
        "offset": "0",
        "avg_price": 4569,
        "filled": 2,
        "bar_id": "2026-11-01 10:00",
        "stop_price": 4500,
    }
    bot._on_ctp_fill(report)
    bot._on_ctp_fill(report)

    book = load_book(tmp_path)
    rows = [row for row in book["trades"] if str(row.get("fill_key") or "") == "ctp:9:2"]
    assert len(rows) == 1
    assert bot.strategy.positions["bu2612"].volume == 2


def test_ctp_finish_skips_fill_already_booked_by_callback() -> None:
    """回调已经把成交记进账本时，返回结果上的补记不能再记一遍（否则仓位翻倍）。"""
    from types import SimpleNamespace

    from src.scheduler.runner import TradingBot
    from src.strategy.types import StrategyAction, StrategyDecision

    applied: list[tuple[object, ...]] = []

    class Stub:
        def _apply_fill_accounting(self, *args, **_kwargs):
            applied.append(args)

        def _record_event(self, event, **_kwargs):
            return None

    decision = StrategyDecision(StrategyAction.BUY_OPEN, "bu2612", "多", entry_price=4569)
    result = SimpleNamespace(
        ok=True,
        message="成交",
        order_id="9",
        raw={"filled_volume": 2, "accounted_volume": 2, "fill_price": 4569.0},
    )

    TradingBot._finish_ctp_order(Stub(), decision, 2, result, "buy_open", "固定1手")

    assert applied == []


def test_reconcile_error_fails_closed(tmp_path) -> None:
    """对账过程抛异常时不能沿用上一轮的「一致」，必须停止开新仓。"""
    from src.scheduler.runner import TradingBot

    class _Trader:
        capabilities = DEFAULT_CAPABILITIES["ctp"]

        def __init__(self) -> None:
            self._books_match = True
            self.note = ""

        def reconcile(self, internal):
            raise RuntimeError("柜台查询超时")

        def mark_reconcile_unknown(self, reason: str) -> None:
            self._books_match = False
            self.note = reason

        def blocks_new_opens(self) -> bool:
            return not self._books_match

    bot = TradingBot.__new__(TradingBot)
    bot.cfg = {"trade": {"executor": "ctp"}, "dry_run": False}
    bot.trader = _Trader()
    bot._internal_nets = lambda: {}  # type: ignore[assignment]
    bot._apply_broker_equity = lambda: None  # type: ignore[assignment]
    bot._record_event = lambda *args, **kwargs: None  # type: ignore[assignment]

    bot._reconcile_ctp()

    assert bot.trader.blocks_new_opens() is True
    assert "对账异常" in bot.trader.note


def test_ctp_connect_failure_is_retried_after_interval(tmp_path, monkeypatch) -> None:
    """启动连不上柜台不能当作已登录：置 False，并在间隔后重试，而不是整晚不再登录。"""
    from src.scheduler.runner import TradingBot

    calls: list[int] = []

    class _Trader:
        capabilities = DEFAULT_CAPABILITIES["ctp"]

        def connect(self):
            calls.append(1)
            return False, "前置连不上"

    bot = TradingBot.__new__(TradingBot)
    bot.cfg = {"trade": {"executor": "ctp"}, "dry_run": False}
    bot.trader = _Trader()
    bot.root = tmp_path
    bot.logged_in = True
    bot._ctp_retry_at = None
    bot._record_event = lambda *args, **kwargs: None  # type: ignore[assignment]
    monkeypatch.setattr("src.trader.go_live.strategy_order_block_reason", lambda cfg: "")
    monkeypatch.setattr("src.account.ctp_sync.resident_book_guard", lambda root, cfg: "")

    assert bot._arm_ctp() is False
    assert bot.logged_in is False
    assert bot._ctp_retry_at is not None

    # 重试间隔内不再反复连柜台（扫描每 30 秒一轮，不能每轮都撞一次）
    assert bot._arm_ctp() is False
    assert calls == [1]


def test_sim_profile_does_not_use_ths_account() -> None:
    """仿真档案用自己的账号，不会拿配置页的真实资金号去登录。"""
    settings = CtpSettings.from_cfg(
        {
            "account": {"user_id": "20318052"},
            "trade": {
                "ctp": {
                    "account_kind": "sim",
                    "ctp_profile": "huatai_sim",
                    "ctp_profiles": {
                        "huatai_sim": {
                            "kind": "sim",
                            "td_front": "tcp://59.36.3.115:27226",
                            "md_front": "tcp://59.36.3.115:27236",
                            "user_id": "28077",
                            "broker_id": "8080",
                            "resolved_password": "sim-pw",
                        },
                        "huatai_live": {
                            "kind": "live",
                            "td_front": "tcp://1.2.3.4:10130",
                            "resolved_password": "live-pw",
                        },
                    },
                }
            },
        }
    )
    assert settings.account_kind == "sim"
    assert settings.user_id == "28077"
    assert settings.td_front.endswith("27226")
    assert settings.password == "sim-pw"
    assert str(settings.flow_dir).replace("\\", "/").endswith("ctp_flow_sim")


def test_live_account_kind_ignores_stale_sim_profile_name() -> None:
    """操作账是真实时，即使配置里还写着 huatai_sim，也要连实盘前置和资金账号。"""
    settings = CtpSettings.from_cfg(
        {
            "account": {"user_id": "20318052"},
            "trade": {
                "ctp": {
                    "account_kind": "live",
                    "ctp_profile": "huatai_sim",
                    "ctp_profiles": {
                        "huatai_sim": {
                            "kind": "sim",
                            "td_front": "tcp://59.36.3.115:27226",
                            "md_front": "tcp://59.36.3.115:27236",
                            "user_id": "28077",
                            "broker_id": "8080",
                            "resolved_password": "sim-pw",
                        },
                        "huatai_live": {
                            "kind": "live",
                            "td_front": "tcp://220.196.208.129:41206",
                            "md_front": "tcp://220.196.208.129:41214",
                            "broker_id": "8080",
                            "resolved_password": "live-pw",
                        },
                    },
                }
            },
        }
    )
    assert settings.account_kind == "live"
    assert settings.user_id == "20318052"
    assert "220.196.208.129" in settings.td_front
    assert settings.password == "live-pw"
    assert str(settings.flow_dir).replace("\\", "/").endswith("ctp_flow_live")


def test_live_profile_does_not_reuse_sim_front() -> None:
    """真实档案用资金账号和实盘前置，仿真前置和仿真密码都不会跟过去。"""
    settings = CtpSettings.from_cfg(
        {
            "account": {"user_id": "20318052"},
            "trade": {
                "ctp": {
                    "account_kind": "live",
                    "ctp_profile": "huatai_live",
                    "ctp_profiles": {
                        "huatai_sim": {
                            "kind": "sim",
                            "td_front": "tcp://59.36.3.115:27226",
                            "user_id": "28077",
                            "resolved_password": "sim-pw",
                        },
                        "huatai_live": {
                            "kind": "live",
                            "td_front": "tcp://1.2.3.4:10130",
                            "md_front": "tcp://1.2.3.4:10131",
                            "broker_id": "8080",
                            "resolved_password": "live-pw",
                        },
                    },
                }
            },
        }
    )
    assert settings.account_kind == "live"
    assert settings.user_id == "20318052"
    assert "1.2.3.4" in settings.td_front
    assert settings.md_front.endswith("10131")
    assert settings.password == "live-pw"


def test_live_profile_uses_fund_account_but_not_sim_front() -> None:
    """真实档案缺前置时登不上；资金账号跟配置页同一号，不会去用仿真前置。"""
    settings = CtpSettings.from_cfg(
        {
            "account": {"user_id": "20318052", "resolved_password": "ths-pw"},
            "trade": {
                "ctp": {
                    "account_kind": "live",
                    "ctp_profile": "huatai_live",
                    "ctp_profiles": {
                        "huatai_live": {
                            "kind": "live",
                            "td_front": "",
                            "md_front": "",
                        }
                    },
                }
            },
        }
    )
    assert settings.user_id == "20318052"
    assert settings.td_front == ""
    assert settings.md_front == ""
    assert settings.password == "ths-pw"
    missing = settings.missing()
    assert "资金账号" not in missing
    assert "交易前置" in missing


def test_strategy_factory_uses_same_ctp_trader() -> None:
    """常驻执行通道选 ctp 时，策略拿到的就是测试窗口那一类柜台对象。"""
    from src.trader.factory import create_trader

    trader = create_trader(
        {
            "dry_run": True,
            "trade": {
                "executor": "ctp",
                "ctp": {
                    "account_kind": "sim",
                    "ctp_profile": "huatai_sim",
                    "ctp_profiles": {
                        "huatai_sim": {
                            "kind": "sim",
                            "user_id": "28077",
                            "td_front": "tcp://59.36.3.115:27226",
                        }
                    },
                },
            },
        }
    )
    assert isinstance(trader, CtpTrader)
    assert trader.settings.account_kind == "sim"
    assert trader.settings.user_id == "28077"


def test_desk_flatten_covers_locked_and_reverse_matches_strategy() -> None:
    """交易台平仓要能平锁仓两边；反手方向和策略先平再反向开一致。"""
    locked = PositionView(long_today=1, short_yesterday=2)
    assert close_sides_for_view(locked) == ["long", "short"]
    assert close_sides_for_view(PositionView()) == []
    assert close_sides_for_view(None) == []
    assert reverse_open_side("long") == "sell_open"
    assert reverse_open_side("short") == "buy_open"


# ---------------------------------------------------------------- P1 券商档案


def test_legacy_connection_keys_are_ignored() -> None:
    """旧写法已删除：残留的 trade.ctp.sim / live / 顶层前置不再参与连接。"""
    from src.trader.ctp_profile import profile_validation_notes

    ctp = {
        "account_kind": "sim",
        "td_front": "tcp://old:1",
        "md_front": "tcp://old:2",
        "broker_id": "8080",
        "user_id": "top",
        "sim": {
            "td_front": "tcp://sim:1",
            "md_front": "tcp://sim:2",
            "user_id": "28077",
            "broker_id": "9999",
        },
        "live": {"td_front": "tcp://live:1", "md_front": "tcp://live:2"},
        "resolved_sim_password": "sim-pw",
    }
    settings = CtpSettings.from_cfg({"trade": {"ctp": ctp}})
    assert settings.profile == ""
    assert settings.td_front == ""
    assert settings.md_front == ""
    assert settings.broker_id == ""
    assert settings.user_id == ""
    notes = profile_validation_notes(ctp)
    assert any("ctp_profiles" in note for note in notes)


def test_named_profile_overrides_public_defaults() -> None:
    """有 ctp_profiles 时按 ctp_profile 选档案，档案覆盖 trade.ctp 公共默认值。"""
    settings = CtpSettings.from_cfg(
        {
            "account": {"user_id": "20318052"},
            "trade": {
                "ctp": {
                    "app_id": "public-app",
                    "max_order_volume": 5,
                    "ctp_profile": "simnow",
                    "ctp_profiles": {
                        "huatai_sim": {
                            "kind": "sim",
                            "td_front": "tcp://huatai:1",
                            "md_front": "tcp://huatai:2",
                            "user_id": "28077",
                        },
                        "simnow": {
                            "label": "SimNow 仿真",
                            "kind": "sim",
                            "td_front": "tcp://simnow:10130",
                            "md_front": "tcp://simnow:10131",
                            "broker_id": "9999",
                            "user_id": "123456",
                            "auth_code_env": "",
                            "resolved_auth_code": "",
                            "resolved_password": "simnow-pw",
                        },
                    },
                }
            },
        }
    )
    assert settings.profile == "simnow"
    assert settings.profile_label == "SimNow 仿真"
    assert settings.td_front == "tcp://simnow:10130"
    assert settings.md_front == "tcp://simnow:10131"
    assert settings.broker_id == "9999"
    assert settings.user_id == "123456"
    assert settings.app_id == "public-app"
    assert settings.max_order_volume == 5
    assert settings.password == "simnow-pw"
    # 该柜台不需要认证码：auth_code_env 为空时不再把「认证码」算成缺失项。
    assert settings.auth_code_env == ""
    assert "认证码" not in settings.missing()


def test_live_profile_without_user_id_uses_the_fund_account() -> None:
    """真实档案 user_id 留空时沿用配置页资金账号；前置仍来自档案。"""
    settings = CtpSettings.from_cfg(
        {
            "account": {"user_id": "20318052", "resolved_password": "ths-pw"},
            "trade": {
                "ctp": {
                    "ctp_profile": "huatai_live",
                    "ctp_profiles": {
                        "huatai_live": {
                            "kind": "live",
                            "td_front": "tcp://live:1",
                            "md_front": "tcp://live:2",
                            "broker_id": "8080",
                        }
                    },
                }
            },
        }
    )
    assert settings.account_kind == "live"
    assert settings.user_id == "20318052"
    assert settings.td_front == "tcp://live:1"
    assert settings.md_front == "tcp://live:2"
    assert settings.password == "ths-pw"


def test_unknown_profile_name_does_not_guess_another_broker() -> None:
    """档案名写错时不猜别的券商，也不回退旧写法，直接留空等人工修正。"""
    from src.trader.ctp_profile import profile_validation_notes

    ctp = {
        "ctp_profile": "typo",
        "account_kind": "sim",
        "user_id": "28077",
        "td_front": "tcp://old:1",
        "ctp_profiles": {"simnow": {"kind": "sim", "td_front": "tcp://simnow:1"}},
    }
    settings = CtpSettings.from_cfg({"trade": {"ctp": ctp}})
    assert settings.profile == ""
    assert settings.td_front == ""
    notes = profile_validation_notes(ctp)
    assert any("typo" in note for note in notes)


def test_config_loader_reads_password_env_per_profile(tmp_path, monkeypatch) -> None:
    """档案各自按 password_env / auth_code_env 取密码，默认变量名不变。"""
    import src.utils.config_loader as config_loader

    monkeypatch.setattr(config_loader, "ensure_runtime_layout", lambda: tmp_path)
    monkeypatch.setattr(
        config_loader,
        "load_secrets",
        lambda: {"ctp_simnow_password": "simnow-secret"},
    )
    monkeypatch.setenv("CTP_PASSWORD", "huatai-secret")
    monkeypatch.setenv("CTP_AUTH_CODE", "huatai-auth")
    monkeypatch.delenv("CTP_SIMNOW_PASSWORD", raising=False)
    path = tmp_path / "config.yaml"
    path.write_text(
        "trade:\n"
        "  ctp:\n"
        "    auth_code_env: CTP_AUTH_CODE\n"
        "    ctp_profile: simnow\n"
        "    ctp_profiles:\n"
        "      huatai_sim:\n"
        "        kind: sim\n"
        "      simnow:\n"
        "        kind: sim\n"
        "        password_env: CTP_SIMNOW_PASSWORD\n"
        "        auth_code_env: ''\n",
        encoding="utf-8",
    )

    from src.utils.config_assemble import load_runtime_config

    cfg = load_runtime_config(path, apply_universe=False)
    profiles = cfg["trade"]["ctp"]["ctp_profiles"]

    assert profiles["huatai_sim"]["resolved_password"] == "huatai-secret"
    assert profiles["huatai_sim"]["resolved_auth_code"] == "huatai-auth"
    assert profiles["simnow"]["resolved_password"] == "simnow-secret"
    assert profiles["simnow"]["resolved_auth_code"] == ""

def test_effective_max_order_volume_takes_the_smaller_cap() -> None:
    """本机上限的实际生效值：公共值与档案值都有效时取小。"""
    from src.trader.ctp_profile import effective_max_order_volume

    assert effective_max_order_volume(3, 20) == 3
    assert effective_max_order_volume(20, 5) == 5
    assert effective_max_order_volume(20, 0) == 20
    assert effective_max_order_volume(0, 5) == 5
    assert effective_max_order_volume(0, 0) == 20
    assert effective_max_order_volume(None, "") == 20


def test_runtime_limits_use_public_cap_not_profile_default() -> None:
    """公共 3 / 档案 20 时，交易对象拿到的实际上限必须是 3。"""
    settings = CtpSettings.from_cfg(
        {
            "trade": {
                "ctp": {
                    "max_order_volume": 3,
                    "ctp_profile": "program_selftest",
                    "ctp_profiles": {
                        "program_selftest": {
                            "kind": "sim",
                            "td_front": "local://program-selftest",
                            "md_front": "local://program-selftest",
                            "broker_id": "9999",
                            "user_id": "selftest",
                            "max_order_volume": 20,
                        }
                    },
                }
            }
        }
    )
    assert settings.max_order_volume == 3
