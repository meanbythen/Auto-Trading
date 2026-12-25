"""交易时段判断测试。"""

from datetime import datetime, time as dtime

from src.scheduler.runner import in_trading_session
from src.utils.session_clock import cutoff_passed, last_open_at


def test_in_morning_session() -> None:
    sessions = [["09:00", "11:30"], ["13:30", "15:00"]]
    now = datetime(2026, 10, 13, 10, 0, 0)
    assert in_trading_session(sessions, now) is True


def test_out_of_session() -> None:
    sessions = [["09:00", "11:30"]]
    now = datetime(2026, 10, 13, 12, 0, 0)
    assert in_trading_session(sessions, now) is False


def test_grace_keeps_last_bar_after_session_end() -> None:
    """11:30 收线后几十秒仍算在时段里，否则最后一根永远扫不到。"""
    sessions = [["09:00", "11:30"]]
    assert in_trading_session(sessions, datetime(2026, 10, 13, 11, 30, 30)) is True
    assert in_trading_session(sessions, datetime(2026, 10, 13, 11, 32, 0)) is False


def test_old_2300_config_is_not_overnight() -> None:
    """沥青这类写到 23:00 的品种，凌晨不算在盘里。"""
    sessions = [["09:00", "11:30"], ["13:30", "15:00"], ["21:00", "23:00"]]
    assert in_trading_session(sessions, datetime(2026, 11, 10, 0, 37)) is False
    assert in_trading_session(sessions, datetime(2026, 11, 10, 22, 10)) is True


def test_lh_default_sessions_have_no_night() -> None:
    """生猪没有夜盘，默认时段不应出现 21:00。"""
    from src.utils.session_clock import default_sessions_for_product, sessions_for_symbol

    sessions = default_sessions_for_product("lh")
    assert sessions == [["09:00", "11:30"], ["13:30", "15:00"]]
    assert sessions_for_symbol({}, "lh2701") == sessions


def test_ag_uses_late_night_even_without_table_row() -> None:
    """品种表没填时，白银默认收到 02:30，燃油默认到 23:00。"""
    from src.utils.session_clock import in_trading_sessions, sessions_for_symbol

    cfg = {"schedule": {"trading_sessions": [["09:00", "11:30"], ["13:30", "15:00"], ["21:00", "23:00"]]}}
    ag = sessions_for_symbol(cfg, "ag2702")
    fu = sessions_for_symbol(cfg, "fu2701")
    now = datetime(2026, 11, 10, 0, 37)
    assert in_trading_sessions(ag, now) is True
    assert in_trading_sessions(fu, now) is False


def test_overnight_session_covers_evening_and_early_morning() -> None:
    """白银夜盘 21:00～次日 02:30：晚上和凌晨都算在盘里，中间休市不算。"""
    sessions = [["09:00", "11:30"], ["13:30", "15:00"], ["21:00", "02:30"]]
    assert in_trading_session(sessions, datetime(2026, 11, 9, 22, 10)) is True
    assert in_trading_session(sessions, datetime(2026, 11, 10, 0, 27)) is True
    assert in_trading_session(sessions, datetime(2026, 11, 10, 2, 30)) is True
    assert in_trading_session(sessions, datetime(2026, 11, 10, 2, 32)) is False
    assert in_trading_session(sessions, datetime(2026, 11, 9, 20, 50)) is False
    assert in_trading_session(sessions, datetime(2026, 11, 10, 3, 0)) is False


def test_flatten_times_follow_the_session_table() -> None:
    """清仓时刻由品种时段推出来：日盘 15:00 → 14:55，夜盘收到几点就提前 5 分钟。"""
    from src.utils.session_clock import flatten_times_for_symbol

    assert flatten_times_for_symbol({}, "lh2701") == ["14:55"]
    assert flatten_times_for_symbol({}, "jd2612") == ["14:55"]
    assert flatten_times_for_symbol({}, "fu2701") == ["14:55", "22:55"]
    assert flatten_times_for_symbol({}, "ag2702") == ["14:55", "02:25"]
    assert flatten_times_for_symbol({}, "sc2701") == ["14:55", "02:25"]
    assert flatten_times_for_symbol({}, "IF2612") == ["14:55"]
    # 低硫燃料油夜盘只到 23:00，不能跟着原油算成 02:25。
    assert flatten_times_for_symbol({}, "lu2701") == ["14:55", "22:55"]


def test_flatten_times_prefer_the_contract_row() -> None:
    """品种表写了清仓时刻就以表为准，回测和实盘读同一处。"""
    from src.utils.session_clock import flatten_times_for_symbol

    cfg = {
        "risk": {"contracts": {"lh": {"flatten_times": "14:50"}}},
        "strategy": {"flatten_times": ["14:55", "23:55"]},
    }
    assert flatten_times_for_symbol(cfg, "lh2701") == ["14:50"]


def test_last_open_at_uses_yesterday_after_midnight() -> None:
    """凌晨看夜盘开盘，应该是昨天 21:00。"""
    now = datetime(2026, 11, 10, 1, 5)
    assert last_open_at(now, dtime(21, 0)) == datetime(2026, 11, 9, 21, 0)
    assert last_open_at(datetime(2026, 11, 9, 21, 40), dtime(21, 0)) == datetime(2026, 11, 9, 21, 0)


def test_night_cutoff_same_evening_also_blocks_after_midnight() -> None:
    """截止写 22:30 时，当天晚上过了和次日凌晨都算过了，不会凌晨又去追。"""
    open_at = dtime(21, 0)
    cutoff = dtime(22, 30)
    assert cutoff_passed(datetime(2026, 11, 9, 22, 10), open_at, cutoff) is False
    assert cutoff_passed(datetime(2026, 11, 9, 22, 31), open_at, cutoff) is True
    assert cutoff_passed(datetime(2026, 11, 10, 1, 0), open_at, cutoff) is True


def test_session_bounds_follow_the_table() -> None:
    """燃油夜盘收到 23:00，白银收到 02:30，日盘开盘都跟表走。"""
    from src.utils.session_clock import bounds_for_symbol, in_flatten_window

    cfg = {
        "risk": {
            "contracts": {
                "fu": {
                    "trading_sessions": "09:00-11:30,13:30-15:00,21:00-23:00",
                    "flatten_times": "14:55,22:55",
                },
                "ag": {
                    "trading_sessions": "09:00-11:30,13:30-15:00,21:00-02:30",
                    "flatten_times": "14:55,02:25",
                },
            }
        }
    }
    fu = bounds_for_symbol(cfg, "fu2701")
    ag = bounds_for_symbol(cfg, "ag2702")
    assert fu["day_open"] == dtime(9, 0)
    assert fu["night_close"] == dtime(23, 0)
    assert ag["night_close"] == dtime(2, 30)
    assert in_flatten_window([dtime(2, 25)], datetime(2026, 11, 10, 2, 26)) is True
    assert in_flatten_window([dtime(22, 55)], datetime(2026, 11, 10, 0, 1)) is False


def test_near_session_close_uses_real_close_not_lunch() -> None:
    """日盘收盘 15:00、夜盘 23:00；上午 11:30 午休还可以开。"""
    from src.utils.session_clock import near_session_close

    sessions = [["09:00", "11:30"], ["13:30", "15:00"], ["21:00", "23:00"]]
    assert near_session_close(datetime(2026, 11, 13, 14, 50), sessions, minutes=10) is True
    assert near_session_close(datetime(2026, 11, 13, 14, 40), sessions, minutes=10) is False
    assert near_session_close(datetime(2026, 11, 13, 11, 25), sessions, minutes=10) is False
    assert near_session_close(datetime(2026, 11, 13, 22, 51), sessions, minutes=10) is True
    assert near_session_close(datetime(2026, 11, 13, 22, 40), sessions, minutes=10) is False


def test_bar_stamp_skips_lunch_and_tea_break() -> None:
    """生猪午休 12:00 不能成交；11:30 收盘那根可以；10:20 上午休息不能。"""
    from src.utils.session_clock import bar_stamp_tradable

    assert bar_stamp_tradable(datetime(2026, 1, 5, 11, 0), symbol="lh2701") is True
    assert bar_stamp_tradable(datetime(2026, 1, 5, 11, 30), symbol="lh2701") is True
    assert bar_stamp_tradable(datetime(2026, 1, 5, 12, 0), symbol="lh2701") is False
    assert bar_stamp_tradable(datetime(2026, 1, 5, 13, 0), symbol="lh2701") is False
    assert bar_stamp_tradable(datetime(2026, 1, 5, 14, 0), symbol="lh2701") is True
    assert bar_stamp_tradable(datetime(2026, 1, 5, 10, 15), symbol="lh2701") is True
    assert bar_stamp_tradable(datetime(2026, 1, 5, 10, 20), symbol="lh2701") is False
    assert bar_stamp_tradable(datetime(2026, 1, 5, 10, 20), symbol="ic0") is True
    from src.utils.session_clock import bar_stamp_fillable

    assert bar_stamp_fillable(datetime(2026, 1, 5, 12, 0), symbol="lh2701") is False
    assert bar_stamp_fillable(datetime(2026, 1, 5, 13, 30), symbol="lh2701") is True
    assert bar_stamp_fillable(datetime(2026, 1, 5, 21, 0), symbol="lh2701") is False
    assert bar_stamp_fillable(datetime(2026, 1, 5, 21, 0), symbol="fu2701") is True


def test_near_session_close_overnight_uses_next_morning() -> None:
    """白银夜盘收到 02:30：晚上 22 点还早，凌晨 02:22 才算收盘前。"""
    from src.utils.session_clock import near_session_close

    sessions = [["09:00", "11:30"], ["13:30", "15:00"], ["21:00", "02:30"]]
    assert near_session_close(datetime(2026, 11, 13, 22, 55), sessions, minutes=10) is False
    assert near_session_close(datetime(2026, 11, 14, 2, 20), sessions, minutes=10) is True
    assert near_session_close(datetime(2026, 11, 14, 2, 10), sessions, minutes=10) is False


def test_weekend_only_flatten_leaves_weekdays_overnight() -> None:
    """只在周末/长假前清仓：没有夜盘的生猪，周一到周四 14:55 不平，周五 14:55 才平。"""
    from src.utils.session_clock import FlattenClocks, in_flatten_window

    lh = FlattenClocks([dtime(14, 55)], weekend_only=True)
    # 2026-11-02 周一 … 11-06 周五
    for day in (2, 3, 4, 5):
        assert in_flatten_window(lh, datetime(2026, 11, day, 14, 55)) is False
    assert in_flatten_window(lh, datetime(2026, 11, 6, 14, 55)) is True
    # 周六下午不是交易时段，也不该认成清仓点。
    assert in_flatten_window(lh, datetime(2026, 11, 7, 14, 55)) is False


def test_weekend_only_keeps_friday_night_session() -> None:
    """有夜盘的燃油：周五日盘先不平，等周五夜盘 22:55 再平。"""
    from src.utils.session_clock import FlattenClocks, in_flatten_window

    fu = FlattenClocks([dtime(14, 55), dtime(22, 55)], weekend_only=True)
    assert in_flatten_window(fu, datetime(2026, 11, 6, 14, 55)) is False
    assert in_flatten_window(fu, datetime(2026, 11, 6, 22, 55)) is True
    # 平时周二夜盘照常隔夜。
    assert in_flatten_window(fu, datetime(2026, 11, 3, 22, 55)) is False
    assert in_flatten_window(fu, datetime(2026, 11, 3, 14, 55)) is False


def test_weekend_only_uses_early_morning_clock_for_late_night_products() -> None:
    """黄金白银夜盘收到次日 02:30：周五那一段的清仓钟点落在周六 02:25。"""
    from src.utils.session_clock import FlattenClocks, in_flatten_window

    au = FlattenClocks([dtime(14, 55), dtime(2, 25)], weekend_only=True)
    assert in_flatten_window(au, datetime(2026, 11, 7, 2, 25)) is True  # 周五夜盘
    assert in_flatten_window(au, datetime(2026, 11, 4, 2, 25)) is False  # 周二夜盘
    assert in_flatten_window(au, datetime(2026, 11, 6, 14, 55)) is False  # 周五日盘


def test_weekend_only_flattens_before_a_long_holiday() -> None:
    """国庆连休前的最后一个交易日：日盘收盘就平；那晚交易所停夜盘，22:55 不算。"""
    from src.utils.session_clock import FlattenClocks, in_flatten_window

    lh = FlattenClocks([dtime(14, 55)], weekend_only=True)
    fu = FlattenClocks([dtime(14, 55), dtime(22, 55)], weekend_only=True)
    # 2026-09-30 周三，10-01 起连休到 10-07，10-08 才开市。
    assert in_flatten_window(lh, datetime(2026, 9, 30, 14, 55)) is True
    assert in_flatten_window(fu, datetime(2026, 9, 30, 14, 55)) is True
    assert in_flatten_window(fu, datetime(2026, 9, 30, 22, 55)) is False


def test_weekend_only_flattens_before_a_one_day_closure() -> None:
    """临时休市一天也算长休市：休市前一节收盘平掉。"""
    from datetime import date

    from src.utils.session_clock import FlattenClocks, in_flatten_window

    lh = FlattenClocks([dtime(14, 55)], weekend_only=True, closed_days=[date(2026, 11, 3)])
    assert in_flatten_window(lh, datetime(2026, 11, 2, 14, 55)) is True
    # 11-03 休市，11-04 开盘后下一个交易日就是 11-05，不算长休市。
    assert in_flatten_window(lh, datetime(2026, 11, 4, 14, 55)) is False


def test_flatten_clocks_carry_the_friday_only_switch() -> None:
    """腿里勾了「周五/长假前才平」，引擎拿到的清仓钟点列表要带上这个意图。"""
    from src.utils.session_clock import flatten_clocks_for_symbol

    plain = flatten_clocks_for_symbol({}, "fu2701")
    assert list(plain) == [dtime(14, 55), dtime(22, 55)]
    assert plain.weekend_only is False

    friday = flatten_clocks_for_symbol({"strategy": {"flatten_on_friday": True}}, "fu2701")
    assert friday.weekend_only is True
    assert list(friday) == [dtime(14, 55), dtime(22, 55)]
