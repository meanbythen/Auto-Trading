"""接管柜台仓：策略止损、managed_only 和腿路由。"""

from __future__ import annotations

import pandas as pd

from src.domain.position import PositionState
from src.strategy.leg_router import LegStrategyRouter
from src.strategy.archive.swing_trend import SwingTrendStrategy


def _bars(n: int = 30, price: float = 100.0) -> pd.DataFrame:
    idx = pd.date_range("2026-11-01", periods=n, freq="15min")
    return pd.DataFrame(
        {
            "open": [price] * n,
            "high": [price + 2] * n,
            "low": [price - 2] * n,
            "close": [price] * n,
            "volume": [100] * n,
        },
        index=idx,
    )


def test_position_state_managed_only_roundtrip() -> None:
    pos = PositionState(side="long", volume=1, entry_price=100, managed_only=True)
    raw = pos.to_dict()
    assert raw["managed_only"] is True
    assert PositionState.from_dict("lh2703", raw).managed_only is True


def test_safe_adopt_stop_moves_wrong_side() -> None:
    # 多单止损已经在现价上方：外扩到现价下方 0.5ATR。
    assert SwingTrendStrategy._safe_adopt_stop("long", 101, 100, 2) == 99
    # 空单止损已经在现价下方：外扩到现价上方 0.5ATR。
    assert SwingTrendStrategy._safe_adopt_stop("short", 99, 100, 2) == 101
    # 正常方向不动。
    assert SwingTrendStrategy._safe_adopt_stop("long", 95, 100, 2) == 95


def test_swing_trend_adopt_sets_stop_and_locks_adds() -> None:
    cfg = {
        "strategy": {
            "engine": "swing_trend",
            "timeframe": "15",
            "symbols": ["lh2703"],
            "swing_trend": {"stop_atr": 2.0, "atr_period": 14, "max_adds": 2},
        },
        "trade": {"symbol": "lh2703", "volume": 1},
    }
    strategy = SwingTrendStrategy(cfg)
    stop = strategy.adopt_position(
        "lh2703", "long", 1, 100.0, bars=_bars(), current_price=100.0
    )
    pos = strategy.positions["lh2703"]
    assert stop > 0
    assert stop < 100
    assert pos.managed_only is True
    assert pos.initial_stop == stop
    assert pos.trail_stop == stop
    assert pos.origin == "manual"
    assert strategy._adds_done["lh2703"] == strategy.max_adds


def test_leg_router_delegates_adopt_position() -> None:
    class Fake:
        def adopt_position(self, symbol, *args, **kwargs):
            return 42.0

    router = LegStrategyRouter(
        {"fu2701": Fake(), "lh2703": Fake()},
        ["fu2701", "lh2703"],
    )
    assert router.adopt_position("lh2703", "long", 1, 100.0) == 42.0


def test_adopt_broker_position_attaches_strategy_stop() -> None:
    from src.scheduler.order_executor import OrderExecutorMixin

    class FakeStrategy:
        def __init__(self) -> None:
            self.positions = {
                "lh2703": PositionState(side="long", volume=1, entry_price=9585.0)
            }

        def adopt_position(self, symbol, side, volume, entry, **kwargs):
            pos = self.positions[symbol]
            pos.managed_only = True
            pos.initial_stop = 9450.0
            pos.trail_stop = 9450.0
            pos.trail_armed = True
            return 9450.0

    class FakeKline:
        def latest_price(self, symbol):
            return 9550.0

    class FakeBot:
        _trade_lock = None
        cfg = {"dry_run": True}
        _last_bars = {"lh2703": (None, None, None)}

        def __init__(self) -> None:
            self.strategy = FakeStrategy()
            self.kline = FakeKline()
            self.events = []
            self._manual_holdings = {"lh2703": {"side": "long", "volume": 1}}

        def _position_for(self, symbol):
            return self.strategy.positions.get(symbol)

        def _record_signal_account(self, symbol, decision, volume, price, side, fee=0.0):
            # 认领柜台仓时会把开仓手续费一并记上；假账本收下这个数，不改余额。
            del fee
            return 100000.0

        def _release_frozen_symbol(self, symbol):
            return None

        def _persist_state(self):
            return None

        def _record_event(self, name, **payload):
            self.events.append((name, payload))

        def _rebuild_risk_positions(self):
            return None

    bot = FakeBot()
    ok, msg = OrderExecutorMixin.adopt_broker_position(bot, "lh2703")

    assert ok is True
    assert "9450" in msg
    assert "lh2703" not in bot._manual_holdings
    pos = bot.strategy.positions["lh2703"]
    assert pos.managed_only is True
    assert pos.initial_stop == 9450.0
    assert pos.trail_stop == 9450.0
    assert bot.events[-1][0] == "position_adopted"


def test_public_adopt_position_installs_from_broker() -> None:
    from src.scheduler.order_executor import OrderExecutorMixin

    class FakeStrategy:
        def __init__(self) -> None:
            self.positions = {}

    class FakeBot:
        _trade_lock = None
        _reconcile_state = {"broker": {"lh2703": 1}}

        def __init__(self) -> None:
            self.strategy = FakeStrategy()
            self.installed = None

        def _position_key(self, symbol):
            return symbol

        def _position_for(self, symbol):
            return self.strategy.positions.get(symbol)

        def _reconcile_price(self, symbol, net):
            return 9585.0

        def _install_position(self, symbol, net, price, origin):
            self.installed = (symbol, net, price, origin)
            self.strategy.positions[symbol] = PositionState(
                side="long" if net > 0 else "short",
                volume=abs(net),
                entry_price=price,
            )

        def adopt_broker_position(self, symbol):
            return True, f"已认领 {symbol}"

    bot = FakeBot()
    ok, msg = OrderExecutorMixin.adopt_position(bot, "lh2703")

    assert ok is True
    assert "已认领" in msg
    assert bot.installed == ("lh2703", 1, 9585.0, "broker")


def test_hold_broker_position_records_without_managing() -> None:
    from src.scheduler.order_executor import OrderExecutorMixin

    class FakeStrategy:
        def __init__(self) -> None:
            self.positions = {
                "lh2703": PositionState(
                    side="long", volume=1, entry_price=9585.0, initial_stop=9450.0
                )
            }

    class FakeBot:
        _trade_lock = None
        cfg = {"dry_run": True}
        _reconcile_state = {"broker": {"lh2703": 1}}

        def __init__(self) -> None:
            self.strategy = FakeStrategy()
            self.events = []
            self.persisted = 0
            self._frozen_symbols: set[str] = set()
            self._manual_holdings: dict = {}

        def _position_for(self, symbol):
            return self.strategy.positions.get(symbol)

        def _position_key(self, symbol):
            return symbol

        def _reconcile_price(self, symbol, net):
            return 9585.0

        def _drop_reconcile_pending(self, symbol):
            return None

        def _persist_state(self):
            self.persisted += 1

        def _record_event(self, name, **payload):
            self.events.append((name, payload))

        def _rebuild_risk_positions(self):
            return None

    bot = FakeBot()
    ok, msg = OrderExecutorMixin.hold_broker_position(bot, "lh2703")

    assert ok is True
    assert "不接管" in msg
    assert bot._manual_holdings["lh2703"]["volume"] == 1
    assert bot._manual_holdings["lh2703"]["entry_price"] == 9585.0
    # 策略仓被清空，止损不再由程序管理。
    assert bot.strategy.positions["lh2703"].side == "flat"
    assert "lh2703" in bot._frozen_symbols
    assert bot.events[-1][0] == "position_not_adopted"
    assert bot.persisted == 1


