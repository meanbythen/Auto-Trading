"""慢跌放行：ADX 不到门槛时，方向连续站稳且 DI 同向仍可开。默认关。"""

from datetime import datetime

import pandas as pd

from src.strategy.ema_swing import EmaSwingStrategy
from src.strategy.entry_filters import filters_from_ema, sync_ema_params
from src.strategy.types import StrategyAction


def _strategy(**box) -> EmaSwingStrategy:
    """方向和信号都开着，只把 ADX 门槛抬到不可能越过，用来看放行开不开。"""
    ema = {
        "dir_ema_pair": "3/5",
        "sig_ema_triple": "2/3/4",
        "stop_ema": 5,
        "side_ema": 5,
        "use_sar": False,
        "use_dir_filter": True,
        "use_sig_filter": True,
        "use_bias_filter": False,
        "max_entry_bias_atr": 0,
        "use_slope_filter": False,
        "use_dir_gap_filter": False,
        "use_ema_spread_filter": False,
        "use_adx_filter": True,
        "adx_period": 5,
        "adx_flat": 200,
        "no_open_before_close_min": 0,
        "slow_trend_release": False,
        "slow_trend_bars": 8,
    }
    ema.update(box)
    return EmaSwingStrategy(
        {
            "strategy": {
                "timeframe": "15",
                "symbols": ["lh2703"],
                "ema_swing": ema,
            },
            "schedule": {"trading_sessions": [["09:00", "15:00"]]},
            "trade": {"symbol": "lh2703", "volume": 1},
        }
    )


def _turn_down() -> pd.DataFrame:
    """先涨再跌，走出死叉，后面一段是连续空头。"""
    up = [100.0 + i for i in range(30)]
    down = [up[-1] - i * 1.5 for i in range(1, 45)]
    close = pd.Series(up + down)
    index = pd.date_range("2026-12-01 09:15", periods=len(close), freq="15min")
    close.index = index
    return pd.DataFrame(
        {
            "open": close + 0.2,
            "high": close + 1.0,
            "low": close - 1.0,
            "close": close,
        },
        index=index,
    )


def _decide(bot: EmaSwingStrategy, bars: pd.DataFrame):
    return bot.evaluate("lh2703", bars, now=datetime(2026, 12, 10, 10, 0))


def test_release_off_still_blocks_when_adx_is_low() -> None:
    """开关关着时，力度不够仍不开，说明里也不提慢跌。"""
    decision = _decide(_strategy(), _turn_down())
    assert decision.action == StrategyAction.HOLD
    assert "ADX=" in decision.reason
    assert "不开" in decision.reason
    assert "慢跌" not in decision.reason


def test_release_on_allows_a_persistent_decline() -> None:
    """方向和排列已经连续站稳、DI 同向时，ADX 不到门槛也可以开空。"""
    decision = _decide(_strategy(slow_trend_release=True, slow_trend_bars=8), _turn_down())
    assert decision.action == StrategyAction.SELL_OPEN, decision.reason
    assert "慢跌放行" in decision.reason


def test_release_waits_until_the_stack_lasts_long_enough() -> None:
    """刚转空、连续根数不够时仍然不开，并写明还差多少根。"""
    up = [100.0 + i for i in range(40)]
    down = [up[-1] - i * 2.0 for i in range(1, 6)]
    close = pd.Series(up + down)
    index = pd.date_range("2026-12-01 09:15", periods=len(close), freq="15min")
    close.index = index
    bars = pd.DataFrame(
        {"open": close, "high": close + 1.0, "low": close - 1.0, "close": close},
        index=index,
    )
    decision = _decide(_strategy(slow_trend_release=True, slow_trend_bars=8), bars)
    assert decision.action == StrategyAction.HOLD
    assert "慢跌放行未满足" in decision.reason
    assert "连续" in decision.reason


def test_saved_switch_round_trips_into_ema_params() -> None:
    """界面上的慢跌开关写回均线波段参数；没填时保持关闭。"""
    copied = filters_from_ema({})
    assert copied["adx"]["slow_release"] is False
    assert copied["adx"]["slow_bars"] == 8
    synced = sync_ema_params(
        {"ema_swing": {}},
        {"adx": {"mode": "low", "period": 14, "threshold": 25, "slow_release": True, "slow_bars": 8}},
    )
    assert synced["ema_swing"]["slow_trend_release"] is True
    assert synced["ema_swing"]["slow_trend_bars"] == 8
    assert synced["ema_swing"]["use_adx_filter"] is True
    assert synced["ema_swing"]["adx_flat"] == 25
