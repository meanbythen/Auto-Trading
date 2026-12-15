"""均线波段的 ADX 可以单独选一档 K 线。不选时仍用信号周期。"""

from datetime import datetime

import pandas as pd

from src.qt_ui.models.param_form import ParamForm
from src.strategy.ema_swing import EmaSwingStrategy, _align_adx_to_signal


def _strategy(**box) -> EmaSwingStrategy:
    """关停别的开仓条件，只留 ADX，方便看它拦不拦。"""
    ema = {
        "dir_ema_pair": "3/5",
        "sig_ema_triple": "2/3/4",
        "stop_ema": 5,
        "side_ema": 5,
        "use_sar": False,
        "use_dir_filter": False,
        "use_sig_filter": False,
        "use_bias_filter": False,
        "max_entry_bias_atr": 0,
        "use_slope_filter": False,
        "use_dir_gap_filter": False,
        "use_ema_spread_filter": False,
        "use_adx_filter": True,
        "adx_period": 5,
        "adx_flat": 99,
        "no_open_before_close_min": 0,
    }
    ema.update(box)
    return EmaSwingStrategy(
        {
            "strategy": {
                "timeframe": "15",
                "symbols": ["bu2612"],
                "ema_swing": ema,
            },
            "schedule": {"trading_sessions": [["09:00", "15:00"]]},
            "trade": {"symbol": "bu2612", "volume": 1},
        }
    )


def _rising_bars() -> pd.DataFrame:
    """一段稳步上涨的 15 分钟，用来走出金叉。"""
    index = pd.date_range("2026-12-10 09:15", periods=40, freq="15min")
    close = pd.Series([100.0 + i for i in range(40)], index=index)
    return pd.DataFrame(
        {"open": close - 0.2, "high": close + 1.0, "low": close - 1.0, "close": close},
        index=index,
    )


def test_saved_bias_limit_turns_the_check_on() -> None:
    """旧勾选关着、上限仍是 3.5 时，收盘这一步也按 3.5 查。上限 0 才关掉。"""
    on = _strategy(use_bias_filter=False, max_entry_bias_atr=3.5)
    assert on.use_bias_filter is True
    assert on.max_entry_bias_atr == 3.5
    off = _strategy(use_bias_filter=True, max_entry_bias_atr=0)
    assert off.use_bias_filter is False


def test_blank_timeframe_keeps_signal_bars() -> None:
    """没填、或填成和信号一样，不另拉 K 线。"""
    blank = _strategy()
    same = _strategy(adx_timeframe="15")
    assert blank.adx_bar_period() == ""
    assert blank.uses_trend_bars is False
    assert same.adx_bar_period() == ""
    assert same.uses_trend_bars is False


def test_daily_setting_asks_for_daily_bars() -> None:
    """选了日线，调度才会去拉日线。过滤关着时不去拉。"""
    daily = _strategy(adx_timeframe="D")
    assert daily.adx_bar_period() == "D"
    assert daily.trend_timeframe == "D"
    assert daily.uses_trend_bars is True
    off = _strategy(adx_timeframe="D", use_adx_filter=False)
    assert off.uses_trend_bars is False


def test_day_session_does_not_see_todays_daily_bar() -> None:
    """上午的信号不能用当天还在走的日线；夜盘 21:00 之后才能看见这根。"""
    index = pd.to_datetime(["2026-12-09 10:00", "2026-12-10 10:00", "2026-12-10 21:30"])
    adx = pd.Series([10.0, 30.0, 80.0], index=pd.to_datetime(["2026-12-08", "2026-12-09", "2026-12-10"]))
    seen = _align_adx_to_signal(index, adx, "D")
    # 9 日上午只看见 8 日；10 日上午看见 9 日；10 日夜盘才看见 10 日这根。
    assert seen == [10.0, 30.0, 80.0]


def test_daily_adx_blocks_without_using_signal_bars() -> None:
    """日线 ADX 低于门槛就不开。理由里写明日线，避免和 15 分钟的数混在一起。"""
    # 门槛放到 ADX 上限以上，只要算出了日线数字就一定会拦。
    bot = _strategy(adx_timeframe="日线", adx_period=5, adx_flat=101)
    index = pd.bdate_range("2026-10-01", periods=40)
    close = pd.Series([100.0 + i * 0.5 for i in range(40)], index=index)
    daily = pd.DataFrame(
        {"open": close, "high": close + 2.0, "low": close - 2.0, "close": close},
        index=index,
    )
    decision = bot.evaluate(
        "bu2612",
        _rising_bars(),
        now=datetime(2026, 12, 10, 10, 0),
        trend_bars=daily,
    )
    assert "日线 ADX=" in decision.reason
    assert "不开" in decision.reason


def test_missing_daily_bars_blocks_new_open() -> None:
    """选了日线但这串 K 线没拿到，先不开，不能偷偷改用 15 分钟。"""
    bot = _strategy(adx_timeframe="D")
    decision = bot.evaluate(
        "bu2612",
        _rising_bars(),
        now=datetime(2026, 12, 10, 10, 0),
    )
    assert "日线还没拿到" in decision.reason


def test_form_reuses_period_menu(qapp) -> None:
    """下拉里有现成的周期，默认是跟信号周期，选日线存成 D。"""
    _ = qapp
    form = ParamForm()
    form.load("ema_swing", {})
    widget = form._widgets[("adx_timeframe",)]
    texts = [widget.itemText(i) for i in range(widget.count())]
    assert texts[0] == "跟信号周期"
    assert "15分钟" in texts
    assert "日线" in texts
    assert "周线" in texts
    assert form.values()["adx_timeframe"] == ""
    widget.setCurrentText("日线")
    assert form.values()["adx_timeframe"] == "D"
