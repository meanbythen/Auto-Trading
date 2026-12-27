"""信号账户统计：胜率、盈利因子、回撤、资金使用率和每日盈亏。不打开界面。"""

from datetime import date

from src.account.signal_book import append_trade, matched_closes, new_book
from src.account.signal_stats import analyze_book, format_factor, format_win_rate, span_bounds


def _trade(book, offset, direction, price, when, symbol="bu2612"):
    append_trade(
        book,
        symbol=symbol,
        offset=offset,
        direction=direction,
        price=price,
        volume=1,
        multiplier=10,
        bar_id=when,
        when=when,
    )


def test_full_span_equity_matches_the_balance() -> None:
    """只有一笔初始资金时，权益线的最后一个点就是这笔钱，不能再加一遍。"""
    book = new_book(20340, version="1.10.1", started_at="2026-10-22 20:56:57")
    report = analyze_book(book, start=None, end=date(2026, 10, 22))
    assert report.equity[-1][1] == 20340
    assert report.account.max_drawdown == 0


def test_span_week_includes_today() -> None:
    """近1周含今天，一共 7 天。"""
    start, end = span_bounds("近1周", date(2026, 10, 22))
    assert end == date(2026, 10, 22)
    assert start == date(2026, 10, 16)
    assert span_bounds("全部", date(2026, 10, 22)) == (None, date(2026, 10, 22))


def test_account_and_symbol_stats_follow_the_selected_span() -> None:
    """赚亏放在一起算盈利因子。时间段外面的平仓不进这段数字，但仍留在日历里。"""
    book = new_book(10000, version="1.9.1", started_at="2026-10-01 09:00:00")
    _trade(book, "开仓", "多", 100, "2026-10-08 09:00:00")
    _trade(book, "平仓", "多", 110, "2026-10-08 15:00:00")
    _trade(book, "开仓", "多", 100, "2026-10-20 09:00:00")
    _trade(book, "平仓", "多", 90, "2026-10-20 15:00:00")
    report = analyze_book(
        book,
        start=date(2026, 10, 16),
        end=date(2026, 10, 22),
        margin_rates={"bu": 100.0},
    )
    assert report.account.closed == 1
    assert report.account.net_pnl == -100
    assert report.account.win_rate == 0
    assert format_win_rate(report.account.win_rate) == "0.00%"
    assert report.daily_pnl[date(2026, 10, 8)] == 100
    assert report.daily_pnl[date(2026, 10, 20)] == -100
    assert report.symbols[0].symbol == "bu2612"
    assert report.account.utilization is not None
    assert abs(report.account.utilization - (1000 / 10100)) < 0.001


def test_profit_factor_is_gains_over_losses() -> None:
    """盈利因子用总盈利除以总亏损。没有亏损时不假装算出一个倍数。"""
    book = new_book(10000, version="1.9.1", started_at="2026-10-01 09:00:00")
    _trade(book, "开仓", "多", 100, "2026-10-02 09:00:00", symbol="bu2612")
    _trade(book, "平仓", "多", 130, "2026-10-02 15:00:00", symbol="bu2612")
    _trade(book, "开仓", "空", 100, "2026-10-08 09:00:00", symbol="c2611")
    _trade(book, "平仓", "空", 110, "2026-10-08 15:00:00", symbol="c2611")
    # 平仓盈亏的变动时间必须跟成交同一天，按结束日筛权益线时才不会漏掉。
    pnl_times = [row["time"][:10] for row in book["changes"] if row.get("kind") == "pnl"]
    assert pnl_times == ["2026-10-02", "2026-10-08"]
    report = analyze_book(book, start=None, end=date(2026, 10, 22))
    # 全部时段从 0 加起：本金 10000，只加一次，再加减平仓盈亏，不能变成 20000 出头。
    assert report.equity[-1][1] == 10200
    assert report.account.closed == 2
    assert report.account.win_rate == 0.5
    assert abs((report.account.profit_factor or 0) - 3) < 0.001
    assert format_factor(report.account.profit_factor) == "3.00"
    names = [item.symbol for item in report.symbols]
    assert names == ["bu2612", "c2611"]

    only_win = new_book(10000, version="1.9.1", started_at="2026-10-01 09:00:00")
    _trade(only_win, "开仓", "多", 100, "2026-10-02 09:00:00")
    _trade(only_win, "平仓", "多", 110, "2026-10-02 15:00:00")
    won = analyze_book(only_win, start=None, end=date(2026, 10, 22))
    assert format_factor(won.account.profit_factor) == "没有亏损"


def test_payoff_ratio_is_average_win_over_average_loss() -> None:
    """盈亏比是平均盈利除以平均亏损，和盈利因子不是一个数。"""
    book = new_book(10000, version="test", started_at="2026-10-01 09:00:00")
    _trade(book, "开仓", "多", 100, "2026-10-02 09:00:00")
    _trade(book, "平仓", "多", 115, "2026-10-02 15:00:00")
    _trade(book, "开仓", "多", 100, "2026-10-08 09:00:00")
    _trade(book, "平仓", "多", 115, "2026-10-08 15:00:00")
    _trade(book, "开仓", "空", 100, "2026-10-09 09:00:00")
    _trade(book, "平仓", "空", 110, "2026-10-09 15:00:00")
    report = analyze_book(book, start=None, end=date(2026, 10, 22))
    # 两笔各赚 150，一笔亏 100：盈亏比 1.5，盈利因子 300/100=3。
    assert abs((report.account.payoff_ratio or 0) - 1.5) < 0.001
    assert abs((report.account.profit_factor or 0) - 3) < 0.001


def test_summary_and_daily_return_exclude_cash_movements() -> None:
    """整体情况和日收益率把入金剔掉，不能把本金变动算成赚的钱。"""
    book = new_book(10000, version="test", started_at="2026-10-01 09:00:00")
    _trade(book, "开仓", "多", 100, "2026-10-02 09:00:00")
    _trade(book, "平仓", "多", 110, "2026-10-02 15:00:00")
    book["changes"].append(
        {"time": "2026-10-05 09:00:00", "kind": "deposit", "amount": 5000, "note": "测试入金"}
    )
    report = analyze_book(book, start=None, end=date(2026, 10, 22))
    summary = report.summary
    assert summary.start_equity == 10000
    assert summary.end_equity == 15100
    assert summary.deposit == 5000
    assert summary.pnl == 100
    assert summary.return_rate is not None
    assert abs(summary.return_rate - 0.01) < 1e-6
    assert abs(report.daily_returns[date(2026, 10, 2)] - 0.01) < 1e-6
    assert report.turnover["bu2612"] == 2100


def test_night_close_goes_to_next_trading_day() -> None:
    """周一 21:30 开的仓已经是周二这个交易日，盈亏也记在周二，不记周一。"""
    book = new_book(10000, version="1.9.1", started_at="2026-10-05 09:00:00")
    _trade(book, "开仓", "多", 100, "2026-10-06 21:30:00")
    _trade(book, "平仓", "多", 110, "2026-10-06 22:00:00", symbol="bu2612")
    assert analyze_book(book, start=date(2026, 10, 6), end=date(2026, 10, 6)).account.closed == 0
    report = analyze_book(book, start=date(2026, 10, 7), end=date(2026, 10, 7))
    assert report.account.closed == 1
    assert report.account.net_pnl == 100
    assert report.daily_pnl == {date(2026, 10, 7): 100}


def test_ctp_calendar_records_realized_close_pnl_including_fees() -> None:
    """华泰账日历按真实平仓落账（含开平手续费）；隔夜持仓的当日浮盈不落账。"""
    book = new_book(10000, version="68.16.6", started_at="2026-11-18 09:00:00")
    book["funding"] = "ctp"
    append_trade(
        book,
        symbol="fu2701",
        offset="开仓",
        direction="空",
        price=3890,
        volume=1,
        multiplier=10,
        commission=2,
        bar_id="open",
        when="2026-11-18 09:00:00",
    )
    append_trade(
        book,
        symbol="fu2701",
        offset="平仓",
        direction="空",
        price=3880,
        volume=1,
        multiplier=10,
        commission=2,
        bar_id="close",
        when="2026-11-18 10:00:00",
    )
    # 11-19 开的仓到统计截止还拿着：柜台「当日盈亏」里有它的浮盈，但日历不落账。
    append_trade(
        book,
        symbol="fu2701",
        offset="开仓",
        direction="空",
        price=3800,
        volume=1,
        multiplier=10,
        commission=2,
        bar_id="open-held",
        when="2026-11-19 09:00:00",
    )
    book["ctp_daily"] = {"2026-11-18": -44.0, "2026-11-19": 300.0}
    report = analyze_book(book, start=date(2026, 11, 18), end=date(2026, 11, 20))
    # 毛盈亏 (3890-3880)×10=100，扣开平手续费 2+2=4，落账 96；11-19 的浮盈 300 不落账。
    assert report.daily_pnl == {date(2026, 11, 18): 96.0}
    assert report.account.net_pnl == 100.0
    assert report.symbols[0].stat.net_pnl == 100.0


def test_ctp_calendar_night_close_lands_on_next_trading_day() -> None:
    """华泰账夜盘平仓按期货交易日归到次日，不记在自然日。"""
    book = new_book(10000, version="68.16.6", started_at="2026-11-18 09:00:00")
    book["funding"] = "ctp"
    for offset, price, when in (
        ("开仓", 3800, "2026-11-19 21:30:00"),
        ("平仓", 3790, "2026-11-19 22:00:00"),
    ):
        append_trade(
            book,
            symbol="fu2701",
            offset=offset,
            direction="空",
            price=price,
            volume=1,
            multiplier=10,
            commission=1.5,
            bar_id=offset + when,
            when=when,
        )
    report = analyze_book(book, start=date(2026, 11, 19), end=date(2026, 11, 21))
    assert date(2026, 11, 19) not in report.daily_pnl
    assert report.daily_pnl[date(2026, 11, 20)] == 97.0


def test_matched_closes_allocate_open_and_close_commission_to_net_pnl() -> None:
    """部分平仓按手数分摊两侧手续费；毛盈亏口径不变，同笔开平由凯利再合并。"""
    book = new_book(10000, version="test", started_at="2026-10-01 09:00:00")
    append_trade(
        book,
        symbol="bu2612",
        offset="开仓",
        direction="多",
        price=100,
        volume=2,
        multiplier=10,
        commission=2,
        bar_id="open",
        when="2026-10-02 09:00:00",
    )
    for bar_id in ("close-a", "close-b"):
        append_trade(
            book,
            symbol="bu2612",
            offset="平仓",
            direction="多",
            price=110,
            volume=1,
            multiplier=10,
            commission=1,
            bar_id=bar_id,
            when="2026-10-02 15:00:00",
        )
    rows = matched_closes(book)
    assert [row["pnl"] for row in rows] == [100, 100]
    assert [row["commission"] for row in rows] == [2, 2]
    assert [row["net_pnl"] for row in rows] == [98, 98]
    assert sum(row["commission"] for row in rows) == 4
    from src.risk.kelly import summarize_closed_rows

    stats = summarize_closed_rows(rows, "bu2612")
    assert stats["sample_count"] == 1
    assert stats["win_rate"] == 1.0


def test_mtm_daily_marks_overnight_position_at_settlement() -> None:
    """逐日盯市：隔夜持仓按每天结算价重估，浮盈记到当天；平仓日按实际平仓价结算。"""
    book = new_book(10000, version="68.16.7", started_at="2026-11-02 09:00:00")
    for offset, price, when in (
        ("开仓", 3890, "2026-11-02 09:00:00"),
        ("平仓", 3860, "2026-11-03 10:00:00"),
    ):
        append_trade(
            book,
            symbol="fu2701",
            offset=offset,
            direction="空",
            price=price,
            volume=1,
            multiplier=10,
            commission=2,
            bar_id=offset + when,
            when=when,
        )
    settlements = {"fu2701": {"2026-11-02": 3880.0, "2026-11-03": 3855.0}}
    report = analyze_book(
        book,
        start=date(2026, 11, 2),
        end=date(2026, 11, 3),
        settlements=settlements,
    )
    # 11-02：开仓 3890 → 结算 3880，赚 10×10=100，扣开仓费 2 = 98。
    # 11-03：上一估值 3880 → 平仓 3860，赚 20×10=200，扣平仓费 2 = 198。
    assert report.daily_pnl_mtm == {date(2026, 11, 2): 98.0, date(2026, 11, 3): 198.0}
    # 平仓落账：11-02 持仓不落账，11-03 才记整笔 300−4=296。
    assert report.daily_pnl == {date(2026, 11, 3): 296.0}
    assert report.daily_returns_mtm != {}


def test_mtm_daily_without_settlement_prices_is_empty() -> None:
    """没有结算价就不硬凑逐日盯市，日历退回平仓落账。"""
    book = new_book(10000, version="68.16.7", started_at="2026-11-02 09:00:00")
    _trade(book, "开仓", "多", 100, "2026-11-02 09:00:00")
    _trade(book, "平仓", "多", 110, "2026-11-03 10:00:00")
    report = analyze_book(book, start=date(2026, 11, 2), end=date(2026, 11, 3))
    assert report.daily_pnl_mtm == {}
    assert report.daily_pnl == {date(2026, 11, 3): 100.0}


def test_settlements_for_book_fetches_once_then_uses_cache(tmp_path) -> None:
    """结算价缓存：缺合约/缺最新交易日抓一次；缓存够新或断网时不再抓，直接读本地。"""
    from src.account.settlement import cache_path, settlements_for_book

    book = new_book(10000, version="68.16.7", started_at="2026-11-02 09:00:00")
    _trade(book, "开仓", "多", 100, "2026-11-02 09:00:00", symbol="fu2701")
    _trade(book, "平仓", "多", 110, "2026-11-03 10:00:00", symbol="fu2701")
    calls: list[str] = []

    def fake_fetch(symbol: str) -> dict[str, float]:
        calls.append(symbol)
        return {"2026-11-02": 105.0, "2026-11-03": 108.0}

    got = settlements_for_book(book, tmp_path, fetch=fake_fetch)
    assert calls == ["fu2701"]
    assert got == {"fu2701": {"2026-11-02": 105.0, "2026-11-03": 108.0}}
    assert cache_path(tmp_path).exists()

    def boom(_symbol: str) -> dict[str, float]:
        raise RuntimeError("offline")

    calls.clear()
    cached = settlements_for_book(book, tmp_path, fetch=boom)
    assert calls == []  # 缓存已覆盖最后一笔成交日，不再联网
    assert cached == got


def test_settlements_for_book_returns_empty_without_root_or_trades(tmp_path) -> None:
    from src.account.settlement import settlements_for_book

    book = new_book(10000, version="68.16.7", started_at="2026-11-02 09:00:00")
    assert settlements_for_book(book, None) == {}
    assert settlements_for_book(book, tmp_path) == {}
    assert not (tmp_path / "data" / "settlement_prices.json").exists()
