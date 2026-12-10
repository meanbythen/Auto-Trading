"""换月映射：手数和止损平移。不拉行情。"""

from src.backtest.rollover_map import map_lots, rollover_map_mode, shift_stop


def test_notional_lots_round_half_up() -> None:
    """0.5 进成 1 手；0.4 不足 1 手就不开，避免为了凑整把风险放大。"""
    assert map_lots(2, 100, 250, mode="notional") == 1
    assert map_lots(1, 100, 200, mode="notional") == 1
    assert map_lots(2, 100, 500, mode="notional") == 0
    assert map_lots(3, 200, 100, mode="notional") == 6


def test_equal_lots_ignore_price() -> None:
    assert map_lots(4, 100, 80, mode="lots") == 4


def test_risk_lots_use_atr_then_fall_back() -> None:
    """有两边 ATR 才按波动折算；缺一边就退回名义市值。"""
    assert map_lots(2, 100, 100, mode="risk", old_atr=10, new_atr=5) == 4
    assert map_lots(2, 100, 50, mode="risk") == 4


def test_shift_stop_keeps_distance() -> None:
    """旧止损距收盘 2 点，新合约贵 10 点，止损也上移 10 点。"""
    assert shift_stop(98, 100, 110, "long") == 108
    assert shift_stop(102, 100, 90, "short") == 92


def test_shift_stop_rejects_wrong_side() -> None:
    """平移后多单止损已经不低于新价格，就不要用这条线。"""
    assert shift_stop(100, 100, 110, "long") is None


def test_default_map_mode_is_notional() -> None:
    assert rollover_map_mode({}) == "notional"
    assert rollover_map_mode({"backtest": {"rollover_map": "signal"}}) == "signal"
    assert rollover_map_mode({"backtest": {"rollover_map": "等手数"}}) == "lots"
