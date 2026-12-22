"""EMA 方向交叉的抗抖缓冲测试。

对应问题：fu2701 在 2026-12-22 14:30 因 EMA60/120「死叉」平多，
但当时两条线只差 0.44 点（ATR 约 17），属于贴线噪声。
"""

from __future__ import annotations

from datetime import datetime

from src.strategy.ema_swing import EmaSwingStrategy
from src.strategy.types import PositionState, StrategyAction


def _cfg(**box) -> dict:
    inner = {
        "flatten_at_close": False,
        "use_sar": False,
        "max_entry_bias_atr": 0,
        "price_stop": "sar",
        **box,
    }
    return {
        "strategy": {
            "engine": "ema_swing",
            "timeframe": "15",
            "symbols": ["fu2701"],
            "flatten_times": ["14:55", "22:55"],
            "flatten_at_close": False,
            "stop_mode": "close",
            "ema_swing": inner,
        },
        "trade": {"symbol": "fu2701", "volume": 1},
        "schedule": {"trading_sessions": [["00:00", "23:59"]]},
    }


def _pos(side: str = "long") -> PositionState:
    """多单止损在下方、空单止损在上方，避免固定价格止损先触发。"""
    stop = 3650.0 if side == "long" else 3800.0
    pos = PositionState(
        symbol="fu2701", side=side, volume=1, entry_price=3732.0,
        initial_stop=stop, trail_stop=stop,
    )
    pos.initial_stop = stop
    return pos


def _manage(**kw):
    s = EmaSwingStrategy(_cfg())
    pos = _pos(kw.pop("side", "long"))
    s.positions["fu2701"] = pos
    stop = float(pos.initial_stop or 0.0)
    base = dict(
        cross_up=False,
        cross_down=False,
        side_ma=3700.0,
        stop_line=stop,
        high=3700.0,
        low=3690.0,
    )
    base.update(kw)
    return s._manage(
        "fu2701", pos, datetime(2026, 12, 22, 14, 30), "bar", 3699.0, **base
    )


def test_tiny_cross_inside_buffer_keeps_position() -> None:
    """差值只越过零轴 0.44 点、缓冲 1.72 点：不算死叉，继续持多。"""
    decision = _manage(cross_down=True, dir_gap=-0.44, dir_buffer=1.72)
    assert decision.action == StrategyAction.HOLD


def test_without_buffer_tiny_cross_closes() -> None:
    """缓冲填 0 时回到原始判定：跌破就平，和改之前一致。"""
    decision = _manage(cross_down=True, dir_gap=-0.44, dir_buffer=0.0)
    assert decision.action == StrategyAction.CLOSE
    assert "死叉" in decision.reason


def test_gap_beyond_buffer_closes_long() -> None:
    """差值越过缓冲（-3.0 对 1.72）时，死叉照常平多，原因里带上差值。"""
    decision = _manage(dir_gap=-3.0, dir_buffer=1.72)
    assert decision.action == StrategyAction.CLOSE
    assert "死叉" in decision.reason
    assert "1.72" in decision.reason


def test_short_side_uses_positive_gap() -> None:
    """空头对称：差值 +0.3 不到缓冲继续拿，+3.0 越过缓冲按金叉平空。"""
    assert _manage(side="short", dir_gap=0.3, dir_buffer=1.72).action == StrategyAction.HOLD
    decision = _manage(side="short", dir_gap=3.0, dir_buffer=1.72)
    assert decision.action == StrategyAction.CLOSE
    assert "金叉" in decision.reason


def test_missing_gap_falls_back_to_cross_event() -> None:
    """拿不到差值（老调用/数据不足）时按当根交叉事件判，不至于漏平。"""
    decision = _manage(cross_down=True, dir_gap=None, dir_buffer=1.72)
    assert decision.action == StrategyAction.CLOSE


def test_no_cross_and_no_gap_holds() -> None:
    """既没有交叉事件、差值也没越过缓冲：持有多单。"""
    assert _manage(dir_gap=0.8, dir_buffer=1.72).action == StrategyAction.HOLD
