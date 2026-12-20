"""信号账户：按开平仓价格算盈亏，出入金和结算只改余额。"""

from src.account.signal_book import (
    add_cash,
    append_trade,
    balance_of,
    book_path,
    cashflow_records,
    dedupe_identical_fills,
    describe,
    new_book,
    open_position_rows,
    record_program_trade,
    set_initial_capital,
    settle_to,
    today_realized_pnl,
    trade_records,
)


def _open(book, symbol, direction, price, volume=1, multiplier=10, bar_id=""):
    """记一笔开仓。乘数写在这笔上，测试不必读配置。"""
    assert append_trade(
        book,
        symbol=symbol,
        offset="开仓",
        direction=direction,
        price=price,
        volume=volume,
        multiplier=multiplier,
        bar_id=bar_id,
    )


def _close(book, symbol, direction, price, volume=1, bar_id=""):
    """记一笔平仓。盈亏用开仓时记下的乘数。"""
    assert append_trade(
        book,
        symbol=symbol,
        offset="平仓",
        direction=direction,
        price=price,
        volume=volume,
        multiplier=10,
        bar_id=bar_id,
    )


def test_long_and_short_pnl_ignore_commission():
    """多单、空单都只按价差乘乘数乘手数。不扣手续费。"""
    book = new_book(10000, version="1.8.0", started_at="2026-10-22 18:00:00")
    _open(book, "bu2612", "多", 3500)
    _close(book, "bu2612", "多", 3520)
    _open(book, "bu2612", "空", 3500)
    _close(book, "bu2612", "空", 3480)
    # (20 + 20) × 10 × 1 = 400
    assert balance_of(book) == 10400


def test_open_position_does_not_change_balance():
    """没平的仓只挂着，浮动盈亏不进余额。"""
    book = new_book(10000, version="1.8.0")
    _open(book, "bu2612", "多", 3500, volume=2)
    assert balance_of(book) == 10000
    _close(book, "bu2612", "多", 3510, volume=1)
    assert balance_of(book) == 10100
    text = describe(book)
    assert "1 手" in text
    assert "还没平的仓" in text


def test_deposit_withdraw_and_settlement():
    """入金加余额，出金减余额，结算把余额改成指定的数。"""
    book = new_book(10000, version="1.8.0")
    add_cash(book, "deposit", 1000)
    add_cash(book, "withdraw", 500)
    assert balance_of(book) == 10500
    delta = settle_to(book, 10000)
    assert delta == -500
    assert balance_of(book) == 10000
    assert settle_to(book, 10000) == 0


def test_begin_period_clears_history_and_keeps_the_start_time():
    """记下初始资金是新账期：旧成交和资金变动清掉，起点时间留下来。"""
    from src.account.signal_book import begin_period

    book = new_book(10000, version="1.8.0", started_at="2026-10-22 18:00:00")
    _open(book, "bu2612", "多", 3500)
    _close(book, "bu2612", "多", 3600)
    add_cash(book, "deposit", 1000)
    fresh = begin_period(8000, version="1.9.0", when="2026-10-22 21:08:00")
    assert fresh["trades"] == []
    assert fresh["cashflows"] == []
    assert fresh["started_at"] == "2026-10-22 21:08:00"
    assert fresh["period_started_at"] == "2026-10-22 21:08:00"
    assert [row["kind"] for row in fresh["changes"]] == ["initial"]
    assert balance_of(fresh) == 8000
    # 旧账对象还在，新账期是另一本。
    assert book["trades"]
    text = describe(fresh)
    assert "本账期从 2026-10-22 21:08:00 开始" in text
    assert "新账期开始" in text


def test_new_period_keeps_the_old_book_in_its_own_file(tmp_path):
    """新账期开始前，旧账整份存档；新账期写进另一个文件。"""
    import json

    from src.account.signal_book import book_path, load_book, save_book, start_new_period

    book = new_book(10000, version="1.9.0", started_at="2026-10-22 18:00:00")
    _open(book, "bu2612", "多", 3500)
    _close(book, "bu2612", "多", 3600)
    save_book(tmp_path, book)
    fresh, archived = start_new_period(tmp_path, 8000, version="1.9.1", when="2026-10-22 21:11:00")
    assert archived is not None and archived.exists()
    saved_old = json.loads(archived.read_text(encoding="utf-8"))
    assert saved_old["trades"]
    assert saved_old["closed_at"] == "2026-10-22 21:11:00"
    assert saved_old["initial_capital"] == 10000
    live = load_book(tmp_path)
    assert live is not None
    assert live["trades"] == []
    assert live["initial_capital"] == 8000
    assert live["previous_archive"] == archived.name
    assert book_path(tmp_path).name == "signal_account.json"
    period = tmp_path / "data" / "signal_periods" / str(fresh["period_file"])
    assert period.exists()
    assert period.name != archived.name
    assert json.loads(period.read_text(encoding="utf-8"))["initial_capital"] == 8000
    # 当前账继续记账时，新存档跟着更新，旧存档不再被改。
    _open(live, "bu2612", "多", 3700)
    save_book(tmp_path, live)
    assert json.loads(period.read_text(encoding="utf-8"))["trades"]
    assert json.loads(archived.read_text(encoding="utf-8"))["initial_capital"] == 10000


def test_change_initial_capital_keeps_pnl():
    """改初始资金会重算余额，已经赚到的盈亏还在。"""
    book = new_book(10000, version="1.8.0")
    _open(book, "c2611", "多", 2200)
    _close(book, "c2611", "多", 2210)
    set_initial_capital(book, 5000)
    assert balance_of(book) == 5100


def test_close_without_open_does_not_invent_pnl():
    """这一版之前开的仓，平仓时对不上，就不编造盈亏。"""
    book = new_book(10000, version="1.8.0")
    _close(book, "bu2612", "多", 3600)
    assert balance_of(book) == 10000
    assert "没有算进盈亏" in describe(book)


def test_each_balance_change_uses_one_of_five_methods():
    """每一笔让余额变化的钱，都标明五种方式之一。开仓和平局不记资金变动。"""
    book = new_book(10000, version="1.8.0", started_at="2026-10-22 18:00:00")
    _open(book, "bu2612", "多", 3500)
    _close(book, "bu2612", "多", 3500)
    _open(book, "bu2612", "多", 3500)
    _close(book, "bu2612", "多", 3520)
    add_cash(book, "deposit", 1000)
    add_cash(book, "withdraw", 500)
    settle_to(book, 10000)
    set_initial_capital(book, 9000)
    text = describe(book)
    kinds = [row["kind"] for row in book["changes"]]
    assert set(kinds) <= {"initial", "deposit", "withdraw", "settlement", "pnl"}
    assert "初始资金" in text
    assert "交易盈亏" in text
    assert "每日结算差额" in text
    assert "入金" in text
    assert "出金" in text
    # 开仓和平局没有资金变动。结算把余额调回 10000 后，初始资金再减 1000，余额是 9000。
    assert kinds.count("pnl") == 1
    assert kinds.count("initial") == 2
    assert balance_of(book) == 9000


def test_legacy_book_gets_change_rows_without_changing_balance():
    """1.8.0 已经记下的本金和盈亏，补上变动方式后余额不变。"""
    book = {
        "version_started": "1.8.0",
        "started_at": "2026-10-22 18:00:00",
        "initial_capital": 10000,
        "cashflows": [{"time": "2026-10-22 18:01:00", "kind": "deposit", "amount": 1000, "note": ""}],
        "trades": [
            {"time": "2026-10-22 18:02:00", "symbol": "bu2612", "offset": "开仓", "direction": "多", "price": 3500, "volume": 1, "multiplier": 10},
            {"time": "2026-10-22 18:03:00", "symbol": "bu2612", "offset": "平仓", "direction": "多", "price": 3510, "volume": 1, "multiplier": 10},
        ],
    }
    assert balance_of(book) == 11100
    assert [row["kind"] for row in book["changes"]] == ["initial", "deposit", "pnl"]


def test_unreadable_book_is_not_overwritten(tmp_path):
    """文件在但读不出来时，不新建账本把原文件盖掉。"""
    path = book_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    original = "{坏了"
    path.write_text(original, encoding="utf-8")
    result = record_program_trade(
        tmp_path,
        initial_capital=20387,
        symbol="bu2612",
        offset="开仓",
        direction="多",
        price=4600,
        volume=1,
        multiplier=10,
        bar_id="2026-10-22 21:05",
    )
    assert result is None
    assert path.read_text(encoding="utf-8") == original


def test_same_bar_is_not_recorded_twice(tmp_path):
    """同一根 K 线的同一方向只记一次。"""
    first = record_program_trade(
        tmp_path,
        initial_capital=20387,
        symbol="bu2612",
        offset="开仓",
        direction="多",
        price=4600,
        volume=1,
        multiplier=10,
        bar_id="2026-10-22 21:05",
    )
    second = record_program_trade(
        tmp_path,
        initial_capital=20387,
        symbol="bu2612",
        offset="开仓",
        direction="多",
        price=4600,
        volume=1,
        multiplier=10,
        bar_id="2026-10-22 21:05",
    )
    assert first == 20387
    assert second is None


def test_actual_close_price_books_the_loss(tmp_path):
    """按实际成交价平仓后，开着的那一手对上，余额按价差增减。"""
    from src.account.signal_book import _pair

    opened = record_program_trade(
        tmp_path,
        initial_capital=20148,
        symbol="bu2612",
        offset="开仓",
        direction="多",
        price=4832,
        volume=1,
        multiplier=10,
        bar_id="open-1",
    )
    closed = record_program_trade(
        tmp_path,
        initial_capital=20148,
        symbol="bu2612",
        offset="平仓",
        direction="多",
        price=4800,
        volume=1,
        multiplier=10,
        reason="按实际成交价平账",
        bar_id="manual-1",
    )
    assert opened == 20148
    assert closed == 20148 - 320
    book = __import__("src.account.signal_book", fromlist=["load_book"]).load_book(tmp_path)
    _pnl, still, wins, unmatched = _pair(book)
    assert still == []
    assert unmatched == []
    assert wins == [-320.0]


def test_same_bar_different_fill_keys_are_both_recorded():
    """同一根 K 线上两笔不同的成交回报，各自都要记一笔。"""
    book = new_book(10000, version="1.8.0")
    first = append_trade(
        book,
        symbol="bu2612",
        offset="开仓",
        direction="多",
        price=3500,
        volume=1,
        multiplier=10,
        bar_id="2026-11-01 10:00",
        fill_key="1|buy_open|1",
    )
    second = append_trade(
        book,
        symbol="bu2612",
        offset="开仓",
        direction="多",
        price=3510,
        volume=1,
        multiplier=10,
        bar_id="2026-11-01 10:00",
        fill_key="1|buy_open|2",
    )
    assert first is True
    assert second is True
    assert len(book["trades"]) == 2


def test_duplicate_fill_key_is_recorded_once():
    """同一个 fill_key 的回报来两次，只记第一笔。"""
    book = new_book(10000, version="1.8.0")
    first = append_trade(
        book,
        symbol="bu2612",
        offset="开仓",
        direction="多",
        price=3500,
        volume=1,
        multiplier=10,
        bar_id="2026-11-01 10:00",
        fill_key="9|buy_open|1",
    )
    second = append_trade(
        book,
        symbol="bu2612",
        offset="开仓",
        direction="多",
        price=3500,
        volume=1,
        multiplier=10,
        bar_id="2026-11-01 10:00",
        fill_key="9|buy_open|1",
    )
    assert first is True
    assert second is False
    assert len(book["trades"]) == 1


def test_open_position_rows_merges_lots_and_keeps_earliest_stop():
    """同方向的多笔开仓合成一行，开仓均价和最早的止损都要留住。"""
    book = new_book(10000, version="1.8.0")
    append_trade(
        book,
        symbol="bu2612",
        offset="开仓",
        direction="多",
        price=3500,
        volume=2,
        multiplier=10,
        fill_key="1|buy_open|1",
        stop_price=3480,
        when="2026-11-01 09:10:00",
    )
    append_trade(
        book,
        symbol="bu2612",
        offset="开仓",
        direction="多",
        price=3530,
        volume=1,
        multiplier=10,
        fill_key="2|buy_open|1",
        stop_price=3460,
        when="2026-11-01 09:20:00",
    )
    rows = open_position_rows(book)
    assert len(rows) == 1
    row = rows[0]
    assert row["volume"] == 3
    assert row["entry_price"] == round((3500 * 2 + 3530) / 3, 4)
    assert row["opened_at"] == "2026-11-01 09:10:00"
    assert row["stop_price"] == 3480

    # 同一品种多空同时在账上时，只返回净仓，不拆成两行。
    mixed = new_book(10000, version="1.8.0")
    append_trade(
        mixed,
        symbol="bu2612",
        offset="开仓",
        direction="多",
        price=3500,
        volume=2,
        multiplier=10,
        fill_key="3|buy_open|2",
    )
    append_trade(
        mixed,
        symbol="bu2612",
        offset="开仓",
        direction="空",
        price=3520,
        volume=1,
        multiplier=10,
        fill_key="4|sell_open|1",
    )
    net = open_position_rows(mixed)
    assert len(net) == 1
    assert net[0]["side"] == "long"
    assert net[0]["volume"] == 1


def test_today_realized_pnl_only_counts_pnl_and_commission():
    """当日盈亏只算交易盈亏和手续费，入金和前一天的钱都不算。"""
    book = new_book(10000, version="1.8.0")
    add_cash(book, "deposit", 5000)
    append_trade(
        book,
        symbol="bu2612",
        offset="开仓",
        direction="多",
        price=3480,
        volume=1,
        multiplier=10,
        fill_key="prev-open",
        when="2026-10-30 10:00:00",
    )
    append_trade(
        book,
        symbol="bu2612",
        offset="平仓",
        direction="多",
        price=3500,
        volume=1,
        multiplier=10,
        fill_key="prev-close",
        when="2026-10-31 10:00:00",
    )
    append_trade(
        book,
        symbol="bu2612",
        offset="开仓",
        direction="多",
        price=3500,
        volume=2,
        multiplier=10,
        fill_key="today-open",
        when="2026-11-01 10:00:00",
    )
    append_trade(
        book,
        symbol="bu2612",
        offset="平仓",
        direction="多",
        price=3520,
        volume=2,
        multiplier=10,
        fill_key="today-close",
        commission=3,
        when="2026-11-01 10:00:00",
    )
    # (3520-3500) × 2 手 × 乘数 10 = 400，再减当天手续费 3 元。
    assert today_realized_pnl(book, "2026-11-01") == 397
    # 前一天自己那笔平仓的盈亏仍归前一天（(3500-3480) × 1 × 10 = 200）。
    assert today_realized_pnl(book, "2026-10-31") == 200


def test_ctp_buy_sell_trades_pair_by_position_side():
    """CTP 账记买/卖时，卖开+买平仍按空单配对，盈亏符号正确。"""
    book = new_book(10000, version="61.6.1", started_at="2026-12-08 09:00:00")
    assert append_trade(
        book,
        symbol="fu2703",
        offset="开仓",
        direction="卖",
        price=3739,
        volume=1,
        multiplier=10,
        commission=2,
        when="2026-12-07 21:05:01",
        fill_key="ctp:tid:night-open",
    )
    assert append_trade(
        book,
        symbol="fu2703",
        offset="平仓",
        direction="买",
        price=3781,
        volume=1,
        multiplier=10,
        commission=2,
        when="2026-12-07 22:10:00",
        fill_key="ctp:tid:night-close",
    )
    rows = trade_records(book)
    assert [row["direction"] for row in rows] == ["卖", "买"]
    assert rows[1]["pnl"] == -420.0


def test_trade_records_sorted_by_time_ascending():
    """交易记录按成交时间从早到晚；写入顺序乱了也能配上开平盈亏。"""
    book = new_book(10000, version="1.9.0", started_at="2026-12-08 08:00:00")
    # 故意先写较晚的平仓，再写较早的开仓（模拟柜台查询回放顺序）。
    assert append_trade(
        book,
        symbol="lh2703",
        offset="平仓",
        direction="买",
        price=9055,
        volume=1,
        multiplier=16,
        when="2026-12-08 09:35:09",
        fill_key="ctp:tid:c",
    )
    assert append_trade(
        book,
        symbol="fu2703",
        offset="开仓",
        direction="卖",
        price=3709,
        volume=1,
        multiplier=10,
        when="2026-12-08 11:17:41",
        fill_key="ctp:tid:b",
    )
    assert append_trade(
        book,
        symbol="lh2703",
        offset="开仓",
        direction="卖",
        price=8995,
        volume=1,
        multiplier=16,
        when="2026-12-08 09:14:47",
        fill_key="ctp:tid:a",
    )
    rows = trade_records(book)
    assert [row["time"] for row in rows] == [
        "2026-12-08 09:14:47",
        "2026-12-08 09:35:09",
        "2026-12-08 11:17:41",
    ]
    close_row = next(row for row in rows if row["offset"] == "平仓")
    assert close_row["price"] == 9055
    assert close_row["pnl"] == -960.0


def test_append_trade_dedupes_tid_and_order_ref_keys():
    """同一笔成交：先 tid 键再报单号键，只留一行。"""
    book = new_book(10000, version="1.9.0", started_at="2026-12-08 08:00:00")
    assert append_trade(
        book,
        symbol="fu2703",
        offset="开仓",
        direction="卖",
        price=3709,
        volume=1,
        multiplier=10,
        when="2026-12-08 11:17:41",
        fill_key="ctp:tid:4965634",
        commission=1.94,
    )
    assert not append_trade(
        book,
        symbol="fu2703",
        offset="开仓",
        direction="卖",
        price=3709,
        volume=1,
        multiplier=10,
        when="2026-12-08 11:17:41",
        fill_key="ctp:20261208:14215:1",
        commission=1.94,
    )
    assert len(book["trades"]) == 1
    assert book["trades"][0]["fill_key"] == "ctp:tid:4965634"


def test_append_trade_repairs_wrong_offset_from_ctp():
    """错记成开仓时，柜台再推同一笔平仓：就地改开平，不算新成交。"""
    book = new_book(10000, version="1.9.0", started_at="2026-12-08 08:00:00")
    assert append_trade(
        book,
        symbol="lh2703",
        offset="开仓",
        direction="卖",
        price=8995,
        volume=1,
        multiplier=16,
        when="2026-12-08 09:14:47",
        fill_key="ctp:tid:open",
        commission=30.28,
    )
    assert append_trade(
        book,
        symbol="lh2703",
        offset="开仓",  # 错记
        direction="买",
        price=9055,
        volume=1,
        multiplier=16,
        when="2026-12-08 09:35:09",
        fill_key="ctp:20261208:1:1",
        commission=30.28,
    )
    assert not append_trade(
        book,
        symbol="lh2703",
        offset="平仓",  # 柜台权威
        direction="买",
        price=9055,
        volume=1,
        multiplier=16,
        when="2026-12-08 09:35:09",
        fill_key="ctp:tid:103320103",
        commission=30.28,
    )
    assert len(book["trades"]) == 2
    close = book["trades"][1]
    assert close["offset"] == "平仓"
    assert close["fill_key"] == "ctp:tid:103320103"
    assert book.get("_trades_dirty") is True
    rows = trade_records(book)
    close_row = next(row for row in rows if row["offset"] == "平仓")
    assert close_row["pnl"] == -960.0
    assert close_row["fee"] == 60.56
    assert close_row["net_pnl"] == -1020.56


def test_dedupe_identical_fills_keeps_tid_key():
    """账本里已有两条内容相同的成交时，删掉报单号键那条，留下 tid。"""
    book = new_book(10000, version="1.9.0", started_at="2026-12-08 08:00:00")
    book["trades"] = [
        {
            "time": "2026-12-08 11:17:41",
            "symbol": "fu2703",
            "offset": "开仓",
            "direction": "卖",
            "price": 3709.0,
            "volume": 1,
            "multiplier": 10.0,
            "commission": 1.94,
            "fill_key": "ctp:20261208:14215:1",
            "reason": "CTP成交回报",
            "bar_id": "",
            "stop_price": 0.0,
        },
        {
            "time": "2026-12-08 11:17:41",
            "symbol": "fu2703",
            "offset": "开仓",
            "direction": "卖",
            "price": 3709.0,
            "volume": 1,
            "multiplier": 10.0,
            "commission": 1.94,
            "fill_key": "ctp:tid:4965634",
            "reason": "CTP成交回报",
            "bar_id": "",
            "stop_price": 0.0,
        },
    ]
    assert dedupe_identical_fills(book) == 1
    assert len(book["trades"]) == 1
    assert book["trades"][0]["fill_key"] == "ctp:tid:4965634"


def test_dedupe_collapses_order_ref_and_tid_when_clock_differs():
    """先用报单号、本机时间入账，十几秒后柜台成交号再到，只能留一行。"""
    book = new_book(10000, version="1.9.0", started_at="2026-12-11 09:00:00")
    assert append_trade(
        book,
        symbol="fu2703",
        offset="开仓",
        direction="卖",
        price=3656,
        volume=1,
        multiplier=10,
        when="2026-12-11 11:15:18",
        fill_key="ctp:6:1",
        commission=1.94,
    )
    assert not append_trade(
        book,
        symbol="fu2703",
        offset="开仓",
        direction="卖",
        price=3656,
        volume=1,
        multiplier=10,
        when="2026-12-11 11:15:08",
        fill_key="ctp:tid:6575764",
        commission=1.94,
    )
    assert len(book["trades"]) == 1
    assert book["trades"][0]["fill_key"] == "ctp:tid:6575764"
    assert book["trades"][0]["time"] == "2026-12-11 11:15:08"


def test_dedupe_existing_rows_with_clock_skew():
    """账本里已经躺着这两行时，读入去重会删掉报单号那一行。"""
    book = new_book(10000, version="1.9.0", started_at="2026-12-11 09:00:00")
    book["trades"] = [
        {
            "time": "2026-12-11 11:15:18",
            "symbol": "fu2703",
            "offset": "开仓",
            "direction": "卖",
            "price": 3656.0,
            "volume": 1,
            "multiplier": 10.0,
            "commission": 1.94,
            "fill_key": "ctp:6:1",
            "reason": "策略",
            "bar_id": "2026-12-11 11:15:00",
            "stop_price": 3776.92,
        },
        {
            "time": "2026-12-11 11:15:08",
            "symbol": "fu2703",
            "offset": "开仓",
            "direction": "卖",
            "price": 3656.0,
            "volume": 1,
            "multiplier": 10.0,
            "commission": 1.94,
            "fill_key": "ctp:tid:6575764",
            "reason": "CTP成交回报",
            "bar_id": "2026-12-11 11:15:00",
            "stop_price": 3776.92,
        },
        {
            "time": "2026-12-11 11:25:37",
            "symbol": "fu2703",
            "offset": "平今",
            "direction": "买",
            "price": 3653.0,
            "volume": 1,
            "multiplier": 10.0,
            "commission": 0.0,
            "fill_key": "ctp:tid:6690928",
            "reason": "CTP成交回报",
            "bar_id": "",
            "stop_price": 0.0,
        },
    ]
    assert dedupe_identical_fills(book) == 1
    assert len(book["trades"]) == 2
    assert book["trades"][0]["fill_key"] == "ctp:tid:6575764"
    assert open_position_rows(book) == []


def test_dedupe_keeps_separate_fills_without_ctp_keys():
    """没有柜台键的两笔开仓，即使价格相同、只隔一分钟，也是两笔，不能并成一笔。"""
    book = new_book(10000, version="1.9.0", started_at="2026-10-01 08:00:00")
    book["trades"] = [
        {
            "time": "2026-10-01 09:00:00",
            "symbol": "fu2701",
            "offset": "开仓",
            "direction": "多",
            "price": 3000.0,
            "volume": 1,
        },
        {
            "time": "2026-10-01 09:01:00",
            "symbol": "fu2701",
            "offset": "开仓",
            "direction": "多",
            "price": 3000.0,
            "volume": 1,
        },
    ]
    assert dedupe_identical_fills(book) == 0
    assert len(book["trades"]) == 2


def test_trade_records_carry_actual_pnl_and_fee_on_close():
    """交易记录里每笔平仓都带实际盈亏，手续费按先开先平分摊。"""
    book = new_book(10000, version="1.9.0", started_at="2026-10-22 18:00:00")
    assert append_trade(
        book,
        symbol="bu2612",
        offset="开仓",
        direction="多",
        price=3500,
        volume=2,
        multiplier=10,
        commission=6,
        when="2026-10-23 09:00:00",
    )
    assert append_trade(
        book,
        symbol="bu2612",
        offset="平仓",
        direction="多",
        price=3520,
        volume=1,
        multiplier=10,
        commission=4,
        when="2026-10-23 10:00:00",
    )
    assert append_trade(
        book,
        symbol="bu2612",
        offset="平仓",
        direction="多",
        price=3540,
        volume=1,
        multiplier=10,
        commission=5,
        when="2026-10-23 11:00:00",
    )
    rows = trade_records(book)
    assert [row["offset"] for row in rows] == ["开仓", "平仓", "平仓"]
    assert rows[0]["pnl"] is None
    assert rows[0]["fee"] == 6
    assert rows[1]["pnl"] == 200
    # 开仓费 6 元按 2 手分摊，这一笔占 3 元；平仓费 4 元 → 这一行手续费 7，净 193。
    assert rows[1]["commission"] == 4
    assert rows[1]["fee"] == 7
    assert rows[1]["net_pnl"] == 193
    assert rows[2]["pnl"] == 400
    # 第二笔分摊开仓费 3 元 + 自己的 5 元 → 净 392。
    assert rows[2]["fee"] == 8
    assert rows[2]["net_pnl"] == 392
    assert rows[1]["matched_volume"] == 1

    flows = cashflow_records(book)
    names = [row["name"] for row in flows]
    assert names[0] == "初始资金"
    assert names[1:] == ["手续费", "交易盈亏", "手续费", "交易盈亏", "手续费"]
    assert [row["amount"] for row in flows[1:]] == [-6, 200, -4, 400, -5]


def test_add_cash_can_backfill_old_time():
    """补记以前的出入金时，账本时间要按填的日期记。"""
    book = new_book(10000, version="1.9.0", started_at="2026-10-22 18:00:00")
    row = add_cash(book, "deposit", 500, note="补记入金", when="2026-10-05 09:00:00")
    assert row["time"] == "2026-10-05 09:00:00"
    changes = [item for item in book["changes"] if item["kind"] == "deposit"]
    assert changes and changes[-1]["time"] == "2026-10-05 09:00:00"
    assert changes[-1]["amount"] == 500
