"""均线波段：60/120 定方向，5/10/30 排好 + SAR 红绿点 + 乖离率过滤就开，止损跟止损均线。"""

from datetime import datetime
from unittest.mock import patch

import pandas as pd
from loguru import logger

import src.strategy.ema_swing as ema_mod
from src.strategy.ema_swing import (
    EmaSwingStrategy,
    _broke_ema120,
    _fast_stacked,
    parse_dir_pair,
    parse_ema_len,
    parse_sig_triple,
)
from src.strategy.types import PositionState, StrategyAction


def _cfg(**box) -> dict:
    inner = {
        "flatten_at_close": False,
        # 基线关掉 SAR 和乖离率，保持既有开仓用例稳定；新条件另写用例。
        "use_sar": False,
        "max_entry_bias_atr": 0,
        # 基线用 SAR 固定止损，保持既有用例不变；ATR/EMA 口径另写用例。
        "price_stop": "sar",
        **box,
    }
    return {
        "strategy": {
            "engine": "ema_swing",
            "timeframe": "15",
            "symbols": ["bu2612"],
            "flatten_times": ["14:55", "22:55"],
            # 基线不开收盘清仓，免得开仓用例在 14:55 被强平；开关本身另写用例。
            "flatten_at_close": False,
            "stop_mode": "close",
            "ema_swing": inner,
        },
        "trade": {"symbol": "bu2612", "volume": 1},
        "schedule": {"trading_sessions": [["00:00", "23:59"]]},
    }


def _frame(closes: list[float]) -> pd.DataFrame:
    index = pd.date_range("2026-10-20 09:00", periods=len(closes), freq="15min")
    return pd.DataFrame(
        {
            "open": closes,
            "high": [c + 0.5 for c in closes],
            "low": [c - 0.5 for c in closes],
            "close": closes,
            "volume": [100.0] * len(closes),
        },
        index=index,
    )


def _steady_up() -> list[float]:
    """一路上涨，让 60 上穿 120，同时 5/10/20 自然排成多头。

    根数要盖住 required_bars（慢线×3≈360），否则 evaluate 会一直「K线不足」。
    """
    return [80 + i * 0.6 for i in range(420)]


def test_trail_timeframe_follows_public_stop_period() -> None:
    """止损周期跟左边公共项，不再抄成信号周期。"""
    cfg = _cfg()
    cfg["strategy"]["timeframe"] = "15"
    cfg["strategy"]["trail_timeframe"] = "5"
    s = EmaSwingStrategy(cfg)
    assert s.timeframe == "15"
    assert s.trail_timeframe == "5"


def test_entry_side_respects_checked_filters() -> None:
    """勾选才生效：方向器关了，就由信号排列或 SAR 决定方向。"""
    s = EmaSwingStrategy(_cfg(use_sar=False, use_dir_filter=False, use_sig_filter=True))
    side, _msg = s._entry_side("long", 8, 9, 10, None, e_fast=1, e_slow=2)
    assert side == "short"
    # 信号排列也没排好时不开。
    side, msg = s._entry_side("long", 9, 10, 8, None, e_fast=1, e_slow=2)
    assert side == "" and "排列" in msg
    # 全关时退回最近一次交叉方向。
    s2 = EmaSwingStrategy(_cfg(use_sar=False, use_dir_filter=False, use_sig_filter=False))
    side, _ = s2._entry_side("long", 10, 9, 8, None, e_fast=1, e_slow=2)
    assert side == "long"


def test_logic_exit_switches_can_be_turned_off() -> None:
    """逻辑止损三项都取消勾选时，反向交叉不再平仓，只等价格止损。"""
    s = EmaSwingStrategy(
        _cfg(use_sar=False, exit_on_dir=False, exit_on_sig=False, exit_on_sar=False)
    )
    pos = PositionState(symbol="bu2612", side="long", volume=1, entry_price=100.0)
    pos.initial_stop = 90.0
    pos.trail_stop = 90.0
    decision = s._manage(
        "bu2612",
        pos,
        datetime(2026, 10, 20, 10, 0),
        "bar-1",
        100.0,
        high=100.5,
        low=99.5,
        stop_line=90.0,
        side_ma=95.0,
        cross_up=False,
        cross_down=True,
        stacked=True,
        sar_now=None,
        sar_bull=None,
    )
    assert decision.action is StrategyAction.HOLD
    s.exit_on_dir = True
    decision = s._manage(
        "bu2612",
        pos,
        datetime(2026, 10, 20, 10, 0),
        "bar-1",
        100.0,
        high=100.5,
        low=99.5,
        stop_line=90.0,
        side_ma=95.0,
        cross_up=False,
        cross_down=True,
        stacked=True,
        sar_now=None,
        sar_bull=None,
    )
    assert decision.action is StrategyAction.CLOSE


def test_daily_timeframe_skips_intraday_session_checks() -> None:
    """回测传 1d 时也要按日线处理，不能因为 00:00 被当成非交易时段。"""
    for timeframe in ("1d", "D", "1D"):
        cfg = _cfg()
        cfg["strategy"]["timeframe"] = timeframe
        s = EmaSwingStrategy(cfg)
        now = datetime(2026, 10, 20, 0, 0)
        assert s.in_entry_session(now, "bu2612") is True
        assert s._too_close_to_session_close(now, "bu2612") is False


def test_parse_sig_triple() -> None:
    assert parse_sig_triple("EMA5 / 10 / 30") == (5, 10, 30)
    assert parse_sig_triple("5/10/20") == (5, 10, 20)
    assert parse_sig_triple("") == (5, 10, 30)
    # 前面比后面大时自动排成从快到慢，计算仍用排好后的根数。
    assert parse_sig_triple(None, 30, 10, 5) == (5, 10, 30)
    assert parse_sig_triple("EMA(8)/EMA(21)/EMA(55)") == (8, 21, 55)


def test_parse_free_ema_numbers() -> None:
    """配置页填 EMA(21) 这种数字时，真的按 21 根去算。"""
    assert parse_ema_len("EMA(21)") == 21
    assert parse_ema_len("21") == 21
    assert parse_ema_len("EMA122") == 122
    assert parse_dir_pair("EMA(21) / EMA(122)", 60, 120) == (21, 122)
    assert parse_dir_pair(None, 122, 21) == (21, 122)
    s = EmaSwingStrategy(_cfg(dir_ema_fast=21, dir_ema_slow=122, dir_ema_pair="", sig_ema_a=8, sig_ema_b=21, sig_ema_c=55))
    assert (s.fast_ma, s.slow_ma) == (21, 122)
    assert (s.sig_a, s.sig_b, s.sig_c) == (8, 21, 55)


def test_sar_and_bias_defaults() -> None:
    """出厂默认：SAR 开、加速 0.02/0.02/0.2，乖离率 2.5 倍 ATR、ATR 用 20 根。"""
    cfg = _cfg()
    box = cfg["strategy"]["ema_swing"]
    box.pop("use_sar")
    box.pop("max_entry_bias_atr")
    box.pop("price_stop")
    s = EmaSwingStrategy(cfg)
    assert s.use_sar is True
    assert s.max_entry_bias_atr == 2.5
    assert s.bias_atr_period == 20
    assert s.bias_mode == "fixed"
    assert abs(s.bias_quantile - 0.90) < 1e-12
    assert s.bias_quantile_window == 500
    assert s.price_stop == "atr"
    assert abs(s.stop_atr_mult - 2.5) < 1e-12
    assert abs(s.sar_af_start - 0.02) < 1e-12
    assert abs(s.sar_af_step - 0.02) < 1e-12
    assert abs(s.sar_af_max - 0.2) < 1e-12


def test_fast_stack_and_break() -> None:
    assert _fast_stacked("long", 12.0, 11.0, 10.0) is True
    assert _fast_stacked("long", 11.0, 12.0, 10.0) is False
    assert _fast_stacked("short", 10.0, 11.0, 12.0) is True
    assert _fast_stacked("short", 12.0, 11.0, 10.0) is False
    assert _broke_ema120("long", 99.0, 100.0) is True
    assert _broke_ema120("long", 100.0, 100.0) is True
    assert _broke_ema120("long", 101.0, 100.0) is False
    assert _broke_ema120("short", 101.0, 100.0) is True
    assert _broke_ema120("short", 100.0, 100.0) is True
    assert _broke_ema120("short", 99.0, 100.0) is False


def test_opens_long_when_fast_lines_stacked_after_golden_cross() -> None:
    closes = _steady_up()
    s = EmaSwingStrategy(_cfg())
    opened = None
    for i in range(122, len(closes)):
        bars = _frame(closes[: i + 1])
        now = bars.index[-1].to_pydatetime()
        decision = s.evaluate("bu2612", bars, now=now)
        if decision.action == StrategyAction.BUY_OPEN:
            opened = decision
            break
    assert opened is not None
    assert opened.stop_price is not None
    assert "多" in opened.reason


def test_opens_after_gap_even_if_cross_bar_skipped() -> None:
    """
    跳空把交叉那根吃掉：前一根还没排好，下一根直接空头排列。
    不要求抓住交叉发生的那一根，只要现在已经 5<10<20 且在分界线下面就能开空。
    """
    # 先跌出死叉和空头排列，再反弹打乱快线，再一根大阴跳空排好。
    # 前缀拉长，满足 required_bars（慢线×3）预热。
    down = [200 - i * 0.8 for i in range(400)]
    bounce = [down[-1] + i * 1.2 for i in range(8)]
    gap = [bounce[-1] - 25]
    closes = down + bounce + gap
    s = EmaSwingStrategy(_cfg())
    opened = None
    start_i = max(122, s.required_bars)
    for i in range(start_i, len(closes)):
        bars = _frame(closes[: i + 1])
        now = bars.index[-1].to_pydatetime()
        decision = s.evaluate("bu2612", bars, now=now)
        if decision.action == StrategyAction.SELL_OPEN:
            opened = decision
            s.on_filled("bu2612", decision.action, float(closes[i]), 1, decision.stop_price)
            break
    assert opened is not None
    assert "空" in opened.reason


def test_stop_is_stop_ma_and_then_follows() -> None:
    closes = _steady_up()
    s = EmaSwingStrategy(_cfg())
    opened = None
    cut = 0
    for i in range(122, len(closes)):
        bars = _frame(closes[: i + 1])
        now = bars.index[-1].to_pydatetime()
        decision = s.evaluate("bu2612", bars, now=now)
        if decision.action == StrategyAction.BUY_OPEN:
            opened = decision
            cut = i
            break
    assert opened is not None
    s.on_filled("bu2612", StrategyAction.BUY_OPEN, float(closes[cut]), 1, opened.stop_price)
    later = _frame(closes[: cut + 3])
    held = s.evaluate("bu2612", later, now=later.index[-1].to_pydatetime())
    assert held.action == StrategyAction.HOLD
    assert held.stop_price is not None
    assert abs(held.stop_price - s.positions["bu2612"].trail_stop) < 1e-9


def test_keeps_short_bias_when_price_pokes_above_side_ma() -> None:
    """死叉后大方向仍是空：价格冲上分界线也不做多。"""
    down = [200 - i * 0.7 for i in range(160)]
    bounce = [down[-1] + i * 0.4 for i in range(20)]
    closes = down + bounce
    s = EmaSwingStrategy(_cfg())
    for i in range(122, len(closes)):
        bars = _frame(closes[: i + 1])
        now = bars.index[-1].to_pydatetime()
        decision = s.evaluate("bu2612", bars, now=now)
        assert decision.action != StrategyAction.BUY_OPEN, decision.reason


def test_sar_green_blocks_long() -> None:
    """大方向多、快线排好，但 SAR 是绿点（价在线下方）时不开多。"""
    closes = _steady_up()
    s = EmaSwingStrategy(_cfg(use_sar=True))
    bars = _frame(closes)
    now = bars.index[-1].to_pydatetime()
    green = (closes[-1] + 10.0, False)
    with patch.object(ema_mod, "parabolic_sar_last", return_value=green):
        decision = s.evaluate("bu2612", bars, now=now)
    assert decision.action == StrategyAction.HOLD
    assert "SAR" in decision.reason


def test_sar_red_allows_long() -> None:
    """SAR 红点（价在线下方）时，方向多 + 快线排好就按基线条件开多。"""
    closes = _steady_up()
    s = EmaSwingStrategy(_cfg(use_sar=True))
    bars = _frame(closes)
    now = bars.index[-1].to_pydatetime()
    red = (closes[-1] - 10.0, True)
    with patch.object(ema_mod, "parabolic_sar_last", return_value=red):
        decision = s.evaluate("bu2612", bars, now=now)
    assert decision.action == StrategyAction.BUY_OPEN
    # 初始止损直接用 SAR，而不是止损均线。
    assert abs((decision.stop_price or 0.0) - (closes[-1] - 10.0)) < 1e-9


def test_sar_is_fixed_stop() -> None:
    """SAR 只在开仓时定一次止损，之后不再跟着 SAR 移动。"""
    closes = _steady_up()
    s = EmaSwingStrategy(_cfg(use_sar=True))
    bars = _frame(closes)
    now = bars.index[-1].to_pydatetime()
    red = (closes[-1] - 10.0, True)
    with patch.object(ema_mod, "parabolic_sar_last", return_value=red):
        opened = s.evaluate("bu2612", bars, now=now)
    assert opened.action == StrategyAction.BUY_OPEN
    s.on_filled("bu2612", opened.action, float(closes[-1]), 1, opened.stop_price)
    fixed = closes[-1] - 10.0
    assert abs(s.positions["bu2612"].initial_stop - fixed) < 1e-9
    assert abs(s.positions["bu2612"].trail_stop - fixed) < 1e-9

    later = _frame(closes + [closes[-1] + 0.6])
    red2 = (closes[-1] - 5.0, True)
    with patch.object(ema_mod, "parabolic_sar_last", return_value=red2):
        held = s.evaluate("bu2612", later, now=later.index[-1].to_pydatetime())
    assert held.action == StrategyAction.HOLD
    assert abs(s.positions["bu2612"].trail_stop - fixed) < 1e-9
    assert abs((held.stop_price or 0.0) - fixed) < 1e-9


def test_price_stop_atr_sets_fixed_stop() -> None:
    """固定止损取 ATR 时，开仓价下方 stop_atr_mult 倍 ATR 定死。"""
    closes = _steady_up()
    s = EmaSwingStrategy(_cfg(price_stop="atr", stop_atr_mult=2.0))
    bars = _frame(closes)
    decision = s.evaluate("bu2612", bars, now=bars.index[-1].to_pydatetime())
    assert decision.action == StrategyAction.BUY_OPEN
    atr = float(ema_mod.average_true_range(bars["high"], bars["low"], bars["close"], 20).iloc[-1])
    assert abs((decision.stop_price or 0.0) - (closes[-1] - 2.0 * atr)) < 1e-9


def test_fixed_stop_triggers_without_sar_flip() -> None:
    """价格碰到开仓固定止损就平，不要求 SAR 同时翻向。"""
    s = EmaSwingStrategy(_cfg())
    pos = PositionState(
        symbol="bu2612", side="long", volume=1, entry_price=150.0, initial_stop=140.0,
        trail_stop=140.0,
    )
    s.positions["bu2612"] = pos
    decision = s._manage(
        "bu2612", pos, datetime(2026, 10, 21, 10, 0), "bar",
        139.0, high=139.5, low=139.0, stop_line=145.0, side_ma=130.0,
        cross_up=False, cross_down=False,
    )
    assert decision.action == StrategyAction.CLOSE
    assert "固定" in decision.reason
    assert abs((decision.stop_price or 0.0) - 140.0) < 1e-9


def test_sar_flip_is_logical_exit() -> None:
    """SAR 翻到持仓反方向，开仓三条件之一失效，直接平；不等固定止损。"""
    s = EmaSwingStrategy(_cfg(use_sar=True))
    pos = PositionState(
        symbol="bu2612", side="long", volume=1, entry_price=150.0, initial_stop=100.0,
        trail_stop=100.0,
    )
    s.positions["bu2612"] = pos
    decision = s._manage(
        "bu2612", pos, datetime(2026, 10, 21, 10, 0), "bar",
        120.0, high=125.0, low=119.0, stop_line=130.0, side_ma=100.0,
        cross_up=False, cross_down=False, stacked=True,
        sar_now=125.0, sar_bull=False,
    )
    assert decision.action == StrategyAction.CLOSE
    assert "SAR 翻绿" in decision.reason


def test_sar_flip_ignored_when_sar_off() -> None:
    """SAR 没启用时，SAR 翻向不参与逻辑止损。"""
    s = EmaSwingStrategy(_cfg(use_sar=False))
    pos = PositionState(
        symbol="bu2612", side="long", volume=1, entry_price=150.0, initial_stop=100.0,
        trail_stop=100.0,
    )
    s.positions["bu2612"] = pos
    decision = s._manage(
        "bu2612", pos, datetime(2026, 10, 21, 10, 0), "bar",
        120.0, high=125.0, low=119.0, stop_line=130.0, side_ma=100.0,
        cross_up=False, cross_down=False, stacked=True,
        sar_now=125.0, sar_bull=False,
    )
    assert decision.action == StrategyAction.HOLD


def test_logical_stop_on_signal_stack_break() -> None:
    """短期三线排列破坏，开仓逻辑不成立，平仓。"""
    s = EmaSwingStrategy(_cfg())
    pos = PositionState(
        symbol="bu2612", side="long", volume=1, entry_price=150.0, initial_stop=80.0,
        trail_stop=80.0,
    )
    s.positions["bu2612"] = pos
    decision = s._manage(
        "bu2612", pos, datetime(2026, 10, 21, 10, 0), "bar",
        120.0, high=121.0, low=119.0, stop_line=80.0, side_ma=80.0,
        cross_up=False, cross_down=False, stacked=False,
    )
    assert decision.action == StrategyAction.CLOSE
    assert "排列破坏" in decision.reason


def test_logical_stop_holds_when_three_conditions_intact() -> None:
    """交叉没反、三线仍排好、SAR 仍是红点，就继续持有。"""
    s = EmaSwingStrategy(_cfg(use_sar=True))
    pos = PositionState(
        symbol="bu2612", side="long", volume=1, entry_price=150.0, initial_stop=100.0,
        trail_stop=100.0,
    )
    s.positions["bu2612"] = pos
    decision = s._manage(
        "bu2612", pos, datetime(2026, 10, 21, 10, 0), "bar",
        120.0, high=125.0, low=119.0, stop_line=130.0, side_ma=100.0,
        cross_up=False, cross_down=False, stacked=True,
        sar_now=110.0, sar_bull=True,
    )
    assert decision.action == StrategyAction.HOLD
    assert abs((decision.stop_price or 0.0) - 100.0) < 1e-9


def test_logical_stop_on_boundary_break() -> None:
    """打开可选分界线止损后，收盘跌破多空分界线就先走；不等固定止损。"""
    s = EmaSwingStrategy(_cfg(logical_exit_boundary=True))
    pos = PositionState(
        symbol="bu2612", side="long", volume=1, entry_price=150.0, initial_stop=80.0,
        trail_stop=80.0,
    )
    s.positions["bu2612"] = pos
    decision = s._manage(
        "bu2612", pos, datetime(2026, 10, 21, 10, 0), "bar",
        95.0, high=96.0, low=94.0, stop_line=80.0, side_ma=100.0,
        cross_up=False, cross_down=False,
    )
    assert decision.action == StrategyAction.CLOSE
    assert "分界线" in decision.reason


def test_logical_stop_boundary_can_be_disabled() -> None:
    """默认只认开仓三条件，收盘破分界线不单独平仓。"""
    s = EmaSwingStrategy(_cfg(logical_exit_boundary=False))
    pos = PositionState(
        symbol="bu2612", side="long", volume=1, entry_price=150.0, initial_stop=80.0,
        trail_stop=80.0,
    )
    s.positions["bu2612"] = pos
    decision = s._manage(
        "bu2612", pos, datetime(2026, 10, 21, 10, 0), "bar",
        95.0, high=96.0, low=94.0, stop_line=80.0, side_ma=100.0,
        cross_up=False, cross_down=False,
    )
    assert decision.action == StrategyAction.HOLD


def test_logical_stop_on_direction_cross() -> None:
    """方向均线死叉，大方向反了，平多。"""
    s = EmaSwingStrategy(_cfg())
    pos = PositionState(
        symbol="bu2612", side="long", volume=1, entry_price=150.0, initial_stop=80.0,
        trail_stop=80.0,
    )
    s.positions["bu2612"] = pos
    decision = s._manage(
        "bu2612", pos, datetime(2026, 10, 21, 10, 0), "bar",
        120.0, high=121.0, low=119.0, stop_line=80.0, side_ma=80.0,
        cross_up=False, cross_down=True,
    )
    assert decision.action == StrategyAction.CLOSE
    assert "死叉" in decision.reason


def test_bias_blocks_when_far_from_stop_ma() -> None:
    """价格离止损均线超过阈值时，不追，等回调。"""
    closes = _steady_up()
    s = EmaSwingStrategy(_cfg(max_entry_bias_atr=2.5))
    bars = _frame(closes)
    decision = s.evaluate("bu2612", bars, now=bars.index[-1].to_pydatetime())
    assert decision.action == StrategyAction.HOLD
    assert "乖离率" in decision.reason


def test_bias_off_does_not_block() -> None:
    """乖离率填 0 等于关掉，同样的图可以开多。"""
    closes = _steady_up()
    s = EmaSwingStrategy(_cfg(max_entry_bias_atr=0))
    bars = _frame(closes)
    decision = s.evaluate("bu2612", bars, now=bars.index[-1].to_pydatetime())
    assert decision.action == StrategyAction.BUY_OPEN


def test_bias_quantile_can_be_stricter_than_fixed() -> None:
    """历史乖离率大多在 1 倍附近时，90 分位阈值会比固定 2.5 更早拦。"""
    closes = [100.0] * 80
    bars = _frame(closes)
    close_s = bars["close"]
    ema_stop = pd.Series([99.0] * 79 + [98.0], index=bars.index)
    s = EmaSwingStrategy(
        _cfg(
            max_entry_bias_atr=2.5,
            bias_mode="quantile",
            bias_quantile=0.90,
            bias_quantile_window=60,
        )
    )
    blocked, reason = s._bias_blocks(100.0, 98.0, bars, close_s, ema_stop)
    assert blocked is True
    assert "分位" in reason


def test_bias_quantile_falls_back_with_too_few_samples() -> None:
    """分位样本不足 50 根时，退回固定倍数，不拦 2.0 倍 ATR。"""
    closes = [100.0] * 10
    bars = _frame(closes)
    close_s = bars["close"]
    ema_stop = pd.Series([99.0] * 9 + [98.0], index=bars.index)
    s = EmaSwingStrategy(
        _cfg(
            max_entry_bias_atr=2.5,
            bias_mode="quantile",
            bias_quantile=0.90,
            bias_quantile_window=60,
        )
    )
    blocked, _ = s._bias_blocks(100.0, 98.0, bars, close_s, ema_stop)
    assert blocked is False


def test_bias_quantile_clamps_to_base_range() -> None:
    """历史乖离率很极端时，分位阈值最多放大到基准的 1.3 倍。"""
    closes = [100.0] * 80
    bars = _frame(closes)
    close_s = bars["close"]
    ema_stop = pd.Series([95.0] * 79 + [96.8], index=bars.index)
    s = EmaSwingStrategy(
        _cfg(
            max_entry_bias_atr=2.5,
            bias_mode="quantile",
            bias_quantile=0.90,
            bias_quantile_window=60,
        )
    )
    # 历史 bias=5，90 分位也是 5；夹到 2.5*1.3=3.25，当前 3.2 不应拦。
    blocked, _ = s._bias_blocks(100.0, 96.8, bars, close_s, ema_stop)
    assert blocked is False


def test_bias_skips_when_atr_is_zero() -> None:
    """一字板 ATR=0 时算不出乖离率，不能因此拦住开仓。"""
    closes = [100.0] * 60
    bars = _frame(closes)
    bars["high"] = 100.0
    bars["low"] = 100.0
    close_s = bars["close"]
    ema_stop = pd.Series([90.0] * 60, index=bars.index)
    s = EmaSwingStrategy(_cfg(max_entry_bias_atr=2.5))
    blocked, _ = s._bias_blocks(100.0, 90.0, bars, close_s, ema_stop)
    assert blocked is False


def _commodity_sessions() -> list[list[str]]:
    return [["09:00", "11:30"], ["13:30", "15:00"], ["21:00", "23:00"]]


def test_flat_blocks_open_last_30_minutes_before_close() -> None:
    """空仓时，日盘 15:00 前 30 分钟不再开；同一根图下午 14:20 仍可以开。"""
    cfg = _cfg()
    cfg["schedule"]["trading_sessions"] = _commodity_sessions()
    closes = _steady_up()
    opened_i = None
    probe = EmaSwingStrategy(cfg)
    for i in range(122, len(closes)):
        bars = _frame(closes[: i + 1])
        decision = probe.evaluate(
            "bu2612", bars, now=datetime(2026, 10, 21, 14, 20)
        )
        if decision.action == StrategyAction.BUY_OPEN:
            opened_i = i
            break
    assert opened_i is not None
    blocked = EmaSwingStrategy(cfg)
    late = blocked.evaluate(
        "bu2612",
        _frame(closes[: opened_i + 1]),
        now=datetime(2026, 10, 21, 14, 35),
    )
    assert late.action == StrategyAction.HOLD
    assert "收盘前" in late.reason


def test_close_guard_minutes_from_config() -> None:
    """尾盘不开仓分钟数写在配置里：10 分钟时 14:40 还能开，14:51 拦；填 0 关掉。"""
    cfg = _cfg(no_open_before_close_min=10)
    cfg["schedule"]["trading_sessions"] = _commodity_sessions()
    closes = _steady_up()
    opened_i = None
    probe = EmaSwingStrategy(cfg)
    for i in range(122, len(closes)):
        bars = _frame(closes[: i + 1])
        decision = probe.evaluate(
            "bu2612", bars, now=datetime(2026, 10, 21, 14, 40)
        )
        if decision.action == StrategyAction.BUY_OPEN:
            opened_i = i
            break
    assert opened_i is not None
    late = EmaSwingStrategy(cfg).evaluate(
        "bu2612",
        _frame(closes[: opened_i + 1]),
        now=datetime(2026, 10, 21, 14, 51),
    )
    assert late.action == StrategyAction.HOLD
    assert "收盘前" in late.reason

    off_cfg = _cfg(no_open_before_close_min=0)
    off_cfg["schedule"]["trading_sessions"] = _commodity_sessions()
    still = EmaSwingStrategy(off_cfg).evaluate(
        "bu2612",
        _frame(closes[: opened_i + 1]),
        now=datetime(2026, 10, 21, 14, 51),
    )
    assert "收盘前" not in still.reason


def test_existing_position_still_managed_before_close() -> None:
    """收盘前 30 分钟只拦空仓新开，手里的单继续跟止损。"""
    cfg = _cfg()
    cfg["schedule"]["trading_sessions"] = _commodity_sessions()
    closes = _steady_up()
    s = EmaSwingStrategy(cfg)
    s.positions["bu2612"] = PositionState(
        symbol="bu2612",
        side="long",
        volume=1,
        entry_price=150,
        initial_stop=140,
        trail_stop=140,
    )
    bars = _frame(closes)
    held = s.evaluate("bu2612", bars, now=datetime(2026, 10, 21, 14, 51))
    assert held.action != StrategyAction.BUY_OPEN
    assert held.action != StrategyAction.SELL_OPEN
    assert "收盘前" not in held.reason


def test_lunch_break_is_not_session_close() -> None:
    """11:25 是午休前，不是收盘，空仓仍允许开。"""
    cfg = _cfg()
    cfg["schedule"]["trading_sessions"] = _commodity_sessions()
    closes = _steady_up()
    s = EmaSwingStrategy(cfg)
    opened = None
    for i in range(122, len(closes)):
        bars = _frame(closes[: i + 1])
        decision = s.evaluate(
            "bu2612", bars, now=datetime(2026, 10, 21, 11, 25)
        )
        if decision.action == StrategyAction.BUY_OPEN:
            opened = decision
            break
    assert opened is not None


def test_side_and_stop_can_be_different_lines() -> None:
    """多空分界线、止损可以不是同一根均线。"""
    s = EmaSwingStrategy(_cfg(side_ema=60, stop_ema=120))
    assert s.side_ema == 60
    assert s.stop_ema == 120


def test_old_stop_ema_only_config_keeps_side_synced() -> None:
    """旧配置只写了止损均线时，多空分界线先跟它，行为跟拆开前一样。"""
    from src.strategy.factory import create_strategy, sanitize_strategy_config

    cfg = _cfg()
    cfg["strategy"]["ema_swing"] = {
        "stop_ema": 60,
        "flatten_at_close": False,
        "use_sar": False,
        "max_entry_bias_atr": 0,
    }
    sanitize_strategy_config(cfg)
    box = cfg["strategy"]["ema_swing"]
    assert box["side_ema"] == 60
    # 斜率门已恢复（59.7.0 重写时丢失）：旧配置没写这些键时按默认补上，开关默认关。
    assert box["use_slope_filter"] is False
    assert box["slope_ema"] == 0  # 0=跟止损均线
    s = create_strategy(cfg)
    assert s.side_ema == 60
    assert s.stop_ema == 60


def test_slope_gate_switch() -> None:
    """斜率门：打开才拦开仓，角度不够就 HOLD；关掉时完全不看倾角。"""
    on = EmaSwingStrategy(
        _cfg(use_slope_filter=True, slope_min_deg=5.0, slope_ema=20, slope_lookback=20)
    )
    assert on.slope_gate_on is True
    assert on._slope_blocks("long", 1.0, 5.0, 0.0)[0] is True
    assert on._slope_blocks("long", 6.0, 5.0, 0.0)[0] is False
    assert on._slope_blocks("short", -6.0, 5.0, 0.0)[0] is False
    assert on._slope_blocks("short", 6.0, 5.0, 0.0)[0] is True

    off = EmaSwingStrategy(_cfg(use_slope_filter=False, slope_min_deg=5.0))
    assert off.slope_gate_on is False


def test_flatten_switch_follows_root() -> None:
    """收盘清仓以 strategy.flatten_at_close 总开关为准，不再看本节旧值。"""
    cfg = _cfg()
    cfg["strategy"]["flatten_at_close"] = True
    s = EmaSwingStrategy(cfg)
    assert s.flatten_at_close is True
    assert s.is_flatten_time(datetime(2026, 10, 23, 14, 55)) is True


def test_flatten_switch_falls_back_to_section() -> None:
    """总开关没写过时，才回头用本节旧值，避免老配置突然改行为。"""
    cfg = _cfg(flatten_at_close=True)
    del cfg["strategy"]["flatten_at_close"]
    assert EmaSwingStrategy(cfg).flatten_at_close is True


def test_create_via_factory() -> None:
    from src.strategy.factory import create_strategy

    s = create_strategy(_cfg())
    assert isinstance(s, EmaSwingStrategy)
    assert not hasattr(s, "cluster_width")


def test_rollover_carry_opens_when_conditions_hold() -> None:
    """换月移仓仍要三线排列和方向、分界线一致；满足就开。"""
    closes = _steady_up()
    s = EmaSwingStrategy(_cfg())
    bars = _frame(closes)
    now = bars.index[-1].to_pydatetime()
    s.set_rollover_carry("long", 1)
    opened = s.evaluate("bu2612", bars, now=now)
    assert opened.action == StrategyAction.BUY_OPEN
    assert "换月移仓" in opened.reason
    assert opened.meta.get("rollover_carry") is True


def test_rollover_carry_keeps_side_when_stack_breaks() -> None:
    """新合约排列坏了也按旧多单映射开多，不改开空，也不空等新信号。"""
    closes = _steady_up() + [185.0 - 2.0 * i for i in range(1, 11)]
    s = EmaSwingStrategy(_cfg())
    bars = _frame(closes)
    now = bars.index[-1].to_pydatetime()
    s.set_rollover_carry("long", 1)
    decision = s.evaluate("bu2612", bars, now=now)
    assert s._carry_side is None
    assert decision.action == StrategyAction.BUY_OPEN
    assert "换月移仓" in decision.reason
    assert decision.meta.get("rollover_carry") is True


def test_old_macd_engine_still_falls_back() -> None:
    from src.strategy.daily_body import DailyBodyStrategy
    from src.strategy.factory import create_strategy

    cfg = _cfg()
    cfg["strategy"]["engine"] = "macd"
    assert isinstance(create_strategy(cfg), DailyBodyStrategy)


def test_death_cross_flattens_long() -> None:
    """拿着多单时 60/120 死叉，平掉。"""
    # 慢线 120 至少要 360 根才算得热。根数不够时策略只会说 K 线不足，看不出平仓。
    closes = [180 - i * 0.8 for i in range(420)]
    bars = _frame(closes)
    s = EmaSwingStrategy(_cfg())
    s.positions["bu2612"] = PositionState(
        symbol="bu2612",
        side="long",
        volume=1,
        entry_price=150,
        initial_stop=140,
        trail_stop=140,
    )
    now = bars.index[-1].to_pydatetime()
    decision = s.evaluate("bu2612", bars, now=now)
    assert decision.action == StrategyAction.CLOSE


def test_optimizer_accepts_free_ema_numbers() -> None:
    """策略优化表里写 21/122 这种任意根数，会写进配置并用来算均线。"""
    from src.backtest.optimizer import _apply_params

    cfg = _cfg()
    out = _apply_params(
        cfg,
        {
            "dir_ema_pair": "EMA(21)/EMA(122)",
            "sig_ema_triple": "8/21/55",
            "side_ema": "EMA(60)",
            "stop_ema": 90,
            "use_sar": False,
            "max_entry_bias_atr": 3.5,
            "bias_atr_period": 20,
        },
        "ema_swing",
    )
    box = out["strategy"]["ema_swing"]
    assert box["dir_ema_fast"] == 21
    assert box["dir_ema_slow"] == 122
    assert box["sig_ema_a"] == 8
    assert box["sig_ema_b"] == 21
    assert box["sig_ema_c"] == 55
    assert box["side_ema"] == 60
    assert box["stop_ema"] == 90
    assert box["use_sar"] is False
    assert box["max_entry_bias_atr"] == 3.5
    s = EmaSwingStrategy(out)
    assert (s.fast_ma, s.slow_ma) == (21, 122)
    assert (s.sig_a, s.sig_b, s.sig_c) == (8, 21, 55)
    assert s.side_ema == 60
    assert s.use_sar is False


def test_blocked_short_does_not_warn_stop_conflict() -> None:
    """死叉还在、价格站错边时：观望没错，但不要报「开空止损方向冲突」。

    燃油 2026-12-08 夜盘：60/120 仍空，价格在分界线上方。旧日志每 5 秒刷
    一次开空止损冲突，看起来像已经认定要开空。开仓门槛没变，只是被拦住时
    不再把假设止损当成告警喊出来。
    """
    down = [400 - i * 1.2 for i in range(400)]
    px = down[-1]
    rally = [px + 3.0 * (i + 1) for i in range(50)]
    closes = down + rally
    found = None
    # 从指标算得热之后再逐根看，避免前面全是「K线不足」。
    for i in range(360, len(closes)):
        s = EmaSwingStrategy(
            _cfg(
                use_sar=False,
                price_stop="sar",
                stop_ema=60,
                side_ema=120,
                sig_ema_triple="5/10/20",
                dir_ema_pair="60/120",
                use_sig_filter=True,
                use_dir_filter=True,
                use_slope_filter=False,
            )
        )
        warnings: list[str] = []
        sink = logger.add(lambda msg: warnings.append(str(msg)), level="WARNING")
        try:
            bars = _frame(closes[: i + 1])
            decision = s.evaluate("fu2703", bars, now=bars.index[-1].to_pydatetime())
        finally:
            logger.remove(sink)
        if decision.action != StrategyAction.HOLD:
            continue
        if "站错边" in decision.reason and "开空" in decision.reason:
            assert not any("止损方向冲突" in item for item in warnings)
            assert decision.meta.get("block_stage") == "dir_filter"
            found = decision
            break
    assert found is not None
