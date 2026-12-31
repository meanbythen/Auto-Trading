"""顺大逆小：只做方向选择器给的方向，等短期三线逆过来 + 回踩到止损均线附近再进。

覆盖：
1. 开仓门槛四条（方向站稳 / 逆小趋势 / 跌破止损均线 / 回踩没到位）
2. 止损口径三选一（均线外扩 / 倍数ATR / SAR，SAR 站错边退回均线）
3. 端到端：上涨趋势里回调到止损均线附近才开多，止损距离明显小于均线波段允许的 2.5×ATR
4. 方向没翻之前不出现反向单；方向反交叉后按逻辑止损平仓
5. 引擎注册、中文名、小节默认值
"""

from datetime import datetime

import pandas as pd

from src.strategy.entry_filters import filters_for_leg, sync_ema_params
from src.strategy.factory import create_strategy, engine_label, sanitize_strategy_config
from src.strategy.indicators import average_true_range
from src.strategy.params import ENGINE_SECTION_DEFAULTS
from src.strategy.pullback_trend import (
    PullbackTrendStrategy,
    parse_pullback_rule,
    parse_stop_source,
)
from src.strategy.types import PositionState, StrategyAction


def _cfg(**box) -> dict:
    inner = {"flatten_at_close": False, "no_open_before_close_min": 0, **box}
    cfg = {
        "strategy": {
            "engine": "pullback_trend",
            "timeframe": "15",
            "symbols": ["bu2612"],
            "flatten_times": [],
            "flatten_at_close": False,
            "stop_mode": "close",
            "pullback_trend": inner,
        },
        "trade": {"symbol": "bu2612", "volume": 1},
        "schedule": {"trading_sessions": [["00:00", "23:59"]]},
        "dry_run": True,
    }
    # 和真实加载一样先补出厂默认（本节的 use_sig_filter/use_sar 等开关都靠这一步）。
    sanitize_strategy_config(cfg)
    return cfg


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


def _ramp(n: int = 380, step: float = 0.12, start: float = 80.0) -> list[float]:
    """缓涨趋势：EMA60/120 稳定多头，短期三线之间只差零点几个点。"""
    return [start + i * step for i in range(n)]


def _atr20(frame: pd.DataFrame) -> float:
    series = average_true_range(frame["high"], frame["low"], frame["close"], 20)
    return float(pd.to_numeric(series, errors="coerce").iloc[-1])


def _gate(strategy: PullbackTrendStrategy, **kwargs):
    """只调开仓门槛，不跑整段行情。"""
    args = {
        "side": "long",
        "close": 100.4,
        "va": 99.0,
        "vb": 100.0,
        "vc": 101.0,
        "e_fast": 102.0,
        "e_slow": 100.0,
        "e_stop": 100.0,
        "e_side": 100.0,
        "atr": 1.0,
        "sar_now": None,
        "symbol": "bu2612",
        "bar_id": "bar-1",
        "bars": _frame([100.0] * 10),
    }
    args.update(kwargs)
    return strategy._entry_extra_gate(args.pop("side"), args.pop("close"), **args)


def test_pullback_single_line_direction_uses_close_vs_line() -> None:
    """顺大逆小用单线方向：看收盘在线哪侧，不加双线差值缓冲。"""
    s = PullbackTrendStrategy(_cfg(dir_ema_pair="120", cross_buffer_atr=50.0))
    assert s.dir_single is True
    stage, reason, stop = _gate(s, e_fast=100.0, e_slow=100.0, close=100.4)
    assert reason == "" and stage == "" and stop > 0
    # 收盘跑到线下面，和大方向多不一致，不做逆势单。
    stage, reason, stop = _gate(s, side="long", e_fast=100.0, e_slow=100.0, close=99.6)
    assert stage == "pullback" and "单线 EMA120" in reason and stop == 0.0


def test_gate_blocks_while_short_triple_still_with_trend() -> None:
    """短期三线还顺着大方向（没有回调）就不开。"""
    s = PullbackTrendStrategy(_cfg())
    stage, reason, stop = _gate(s, va=103.0, vb=102.0, vc=101.5)
    assert stage == "pullback"
    assert stop == 0.0
    assert "回调" in reason


def test_gate_blocks_when_pullback_not_deep_enough() -> None:
    """三线已经逆过来，但收盘离止损均线还有 2 倍ATR，没回到位。"""
    s = PullbackTrendStrategy(_cfg())
    stage, reason, stop = _gate(s, close=102.0, va=99.0, vb=100.0, vc=101.0)
    assert stage == "pullback"
    assert stop == 0.0
    assert "没回到位" in reason


def test_gate_blocks_when_price_broke_stop_ma() -> None:
    """收盘穿到止损均线另一侧算结构破，不接。"""
    s = PullbackTrendStrategy(_cfg())
    stage, reason, stop = _gate(s, close=99.5)
    assert stage == "pullback"
    assert stop == 0.0
    assert "结构破了" in reason


def test_gate_blocks_when_dir_buffer_not_reached() -> None:
    """快慢线差值没超过缓冲，方向还没站稳就不开。"""
    s = PullbackTrendStrategy(_cfg())
    stage, reason, stop = _gate(s, e_fast=100.05, e_slow=100.0)
    assert stage == "pullback"
    assert stop == 0.0
    assert "方向还没站稳" in reason


def test_gate_blocks_reverse_side() -> None:
    """方向选择器给多，但 EMA60 已经在 EMA120 下方：不做逆势单。"""
    s = PullbackTrendStrategy(_cfg())
    stage, reason, stop = _gate(s, e_fast=99.0, e_slow=100.0)
    assert stage == "pullback"
    assert stop == 0.0
    assert "逆势" in reason


def test_gate_passes_and_stop_sits_below_stop_ma() -> None:
    """三线逆过来 + 收盘离止损均线 0.4×ATR：放行，止损挂在均线外侧 0.3×ATR。"""
    s = PullbackTrendStrategy(_cfg())
    stage, reason, stop = _gate(s, close=100.4, e_stop=100.0, atr=1.0)
    assert stage == "" and reason == ""
    assert abs(stop - 99.7) < 1e-9
    assert s._stop_label() == "EMA120±0.3×ATR"
    assert "逆小趋势回调" in s._pull_note


def test_stop_source_atr_uses_entry_price() -> None:
    """止损口径=atr：止损 = 进场价 − 倍数×ATR，和均线位置无关。"""
    s = PullbackTrendStrategy(_cfg(stop_source="atr", stop_atr_mult=1.0))
    _stage, _reason, stop = _gate(s, close=100.4, atr=2.0)
    assert abs(stop - 98.4) < 1e-9
    assert s._stop_label() == "1×ATR20"


def test_stop_source_sar_falls_back_when_sar_on_wrong_side() -> None:
    """止损口径=sar：SAR 在保护一侧就用 SAR；站错边退回止损均线外扩。"""
    s = PullbackTrendStrategy(_cfg(stop_source="sar"))
    _stage, _reason, stop = _gate(s, close=100.4, sar_now=98.0, atr=1.0)
    assert abs(stop - 98.0) < 1e-9
    _stage, _reason, stop = _gate(s, close=100.4, sar_now=101.5, atr=1.0)
    assert abs(stop - 99.7) < 1e-9


def test_pullback_rule_loose_accepts_partial_pullback() -> None:
    """loose：三线不再顺势排列就认回调；opposite 要完全反向排列。"""
    tight = PullbackTrendStrategy(_cfg(pullback_rule="opposite"))
    loose = PullbackTrendStrategy(_cfg(pullback_rule="loose"))
    # va>vb 但 vc 最高：既不是多头排列也不是空头排列。
    kwargs = {"va": 100.4, "vb": 100.0, "vc": 101.0, "close": 100.4}
    assert _gate(tight, **kwargs)[1] != ""
    stage, reason, _stop = _gate(loose, **kwargs)
    assert stage == "" and reason == ""


def test_enters_long_only_after_pullback_to_stop_ma() -> None:
    """缓涨趋势里回调到止损均线附近才开多，止损距离远小于均线波段的 2.5×ATR 允许值。"""
    closes = _ramp()
    base = _frame(closes)
    atr = _atr20(base)
    last = closes[-1]
    s = PullbackTrendStrategy(_cfg())
    opened = None
    # 缓慢回调：每根跌 0.6（约 0.6×ATR），最多 14 根，看哪一根回踩到位。
    for _ in range(14):
        last -= 0.6
        closes = closes + [last]
        bars = _frame(closes)
        decision = s.evaluate("bu2612", bars, now=bars.index[-1].to_pydatetime())
        assert decision.action != StrategyAction.SELL_OPEN, decision.reason
        if decision.action == StrategyAction.BUY_OPEN:
            opened = decision
            break
    assert opened is not None
    stop = float(opened.stop_price)
    entry = float(opened.entry_price)
    assert stop < entry
    # 回调进场：止损距离就是「回踩深度 + 均线外扩」，出厂 0.6+0.3=0.9×ATR，远小于 2.5×ATR。
    assert (entry - stop) <= 1.2 * atr
    assert "顺大逆小" in opened.reason


def test_reverse_cross_closes_long() -> None:
    """方向均线反交叉（带缓冲）时平多，不顺带开反向单。"""
    s = PullbackTrendStrategy(_cfg())
    pos = PositionState(symbol="bu2612", side="long", volume=1, entry_price=100.0)
    pos.initial_stop = 90.0
    pos.trail_stop = 90.0
    s.positions["bu2612"] = pos
    decision = s._manage(
        "bu2612",
        pos,
        datetime(2026, 10, 20, 10, 0),
        "bar-1",
        100.0,
        high=100.5,
        low=99.5,
        stop_line=90.0,
        side_ma=99.0,
        cross_up=False,
        cross_down=True,
        dir_gap=-1.0,
        dir_buffer=0.5,
        stacked=False,
        sar_now=None,
        sar_bull=None,
    )
    assert decision.action is StrategyAction.CLOSE
    assert "死叉" in decision.reason


def test_gate_short_side_mirrors_long() -> None:
    """空头方向同理：三线向上回调、收盘离止损均线 0.6×ATR 以内才放空。"""
    s = PullbackTrendStrategy(_cfg())
    stage, reason, stop = _gate(
        s,
        side="short",
        close=99.4,
        va=101.0,
        vb=100.0,
        vc=99.0,
        e_fast=98.0,
        e_slow=100.0,
        e_stop=100.0,
        atr=1.0,
    )
    assert stage == "" and reason == ""
    assert abs(stop - 100.3) < 1e-9


def test_exit_on_sig_cannot_close_immediately() -> None:
    """三线排列破坏不当离场：进场时三线本来就是逆的，这条打开会一开就平。"""
    s = PullbackTrendStrategy(_cfg())
    assert s.exit_on_sig is False
    pos = PositionState(symbol="bu2612", side="long", volume=1, entry_price=100.0)
    pos.initial_stop = 99.0
    pos.trail_stop = 99.0
    decision = s._manage(
        "bu2612",
        pos,
        datetime(2026, 10, 20, 10, 0),
        "bar-1",
        100.2,
        high=100.7,
        low=99.8,
        stop_line=99.0,
        side_ma=99.5,
        cross_up=False,
        cross_down=False,
        dir_gap=1.0,
        dir_buffer=0.5,
        stacked=False,
        sar_now=None,
        sar_bull=None,
    )
    assert decision.action is StrategyAction.HOLD


def test_engine_registered_and_defaults_present() -> None:
    """注册到策略工厂：中文名、配置节默认值都对得上。"""
    s = create_strategy(_cfg())
    assert isinstance(s, PullbackTrendStrategy)
    assert s.SECTION == "pullback_trend"
    assert s.DISPLAY_NAME == "顺大逆小"
    assert engine_label("pullback_trend") == "顺大逆小"

    defaults = ENGINE_SECTION_DEFAULTS["pullback_trend"]
    assert defaults["stop_source"] == "ema"
    assert defaults["pullback_rule"] == "opposite"
    # 三线排列破坏不能拿来当离场：进场时三线本来就是逆的。
    assert defaults["exit_on_sig"] is False
    assert defaults["use_sig_filter"] is False


def test_sanitize_fills_new_section() -> None:
    """旧配置里没有这一节时，保存/加载会补齐出厂值。"""
    cfg = {"strategy": {"engine": "pullback_trend"}, "trade": {"symbol": "bu2612"}}
    sanitize_strategy_config(cfg)
    box = cfg["strategy"]["pullback_trend"]
    assert box["dir_ema_pair"] == "60/120"
    assert box["pullback_touch_atr"] == 0.6
    assert box["stop_buffer_atr"] == 0.3
    assert box["exit_on_dir"] is True
    # 68.8.0：三线发散六键补进本节，旧配置补默认（关），引擎才能读到自己那一份。
    assert box["use_ema_divergence_filter"] is False
    assert box["divergence_mode"] == "slope_segments"


def test_engine_reads_divergence_from_own_section() -> None:
    """发散开关写在 pullback_trend 小节时，引擎真的会打开它。"""
    s = PullbackTrendStrategy(
        _cfg(use_ema_divergence_filter=True, divergence_mode="delta", divergence_lookback=3)
    )
    assert s.use_ema_divergence_filter is True
    assert s.divergence_mode == "delta"
    assert s.divergence_lookback == 3


def test_divergence_filter_round_trips_in_pullback_section() -> None:
    """过滤器面板的发散设置写回 pullback_trend，不新建也不改 ema_swing。"""
    leg = {
        "engine": "pullback_trend",
        "params": {"pullback_trend": dict(ENGINE_SECTION_DEFAULTS["pullback_trend"])},
        "modules": {},
    }
    filters = filters_for_leg(leg)
    assert filters["divergence"]["enabled"] is False
    # 三线就用顺大逆小自己的信号三线，不再另存一组。
    assert (filters["divergence"]["a"], filters["divergence"]["b"], filters["divergence"]["c"]) == (5, 10, 30)

    filters["divergence"].update({"enabled": True, "mode": "slope", "lookback": 7})
    synced = sync_ema_params(leg["params"], filters, "pullback_trend")
    assert synced["pullback_trend"]["use_ema_divergence_filter"] is True
    assert synced["pullback_trend"]["divergence_mode"] == "slope"
    assert synced["pullback_trend"]["divergence_lookback"] == 7
    assert "ema_swing" not in synced
    # 方向选择器与信号三线根数不动。
    assert synced["pullback_trend"]["sig_ema_a"] == 5
    assert synced["pullback_trend"]["sig_ema_c"] == 30


def test_parsers_fall_back_on_bad_input() -> None:
    assert parse_pullback_rule("loose") == "loose"
    assert parse_pullback_rule("瞎写") == "opposite"
    assert parse_stop_source("sar") == "sar"
    assert parse_stop_source("ATR") == "atr"
    assert parse_stop_source("") == "ema"
