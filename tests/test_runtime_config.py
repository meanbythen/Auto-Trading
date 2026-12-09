"""命令层与只读快照：配置页改参数、界面读持仓都只走 TradingBot 的公开接口。"""

from __future__ import annotations

from types import SimpleNamespace

from src.scheduler.runner import TradingBot


class _RecorderLock:
    def __init__(self) -> None:
        self.entered = 0

    def __enter__(self) -> "_RecorderLock":
        self.entered += 1
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


def _bot() -> TradingBot:
    bot = TradingBot.__new__(TradingBot)
    bot.cfg = {}
    bot.scan_interval = 30
    bot.strategy = SimpleNamespace(positions={})
    bot._trade_lock = _RecorderLock()
    return bot


def test_apply_runtime_config_updates_running_parameters() -> None:
    bot = _bot()
    calls: list[object] = []
    bot._refresh_sessions = lambda: calls.append("refresh")  # type: ignore[method-assign]
    bot.sync_risk_limits = lambda *args: calls.append(("limit", *args))  # type: ignore[method-assign]

    bot.apply_runtime_config(
        {
            "schedule": {"scan_interval_sec": 12, "trading_sessions": ["09:00-10:15"]},
            "risk": {"contracts": {"fu": {"multiplier": 10}}, "max_daily_loss": 800},
        }
    )

    assert bot.scan_interval == 12
    assert bot.cfg["schedule"]["trading_sessions"] == ["09:00-10:15"]
    assert bot.cfg["risk"]["contracts"] == {"fu": {"multiplier": 10}}
    # sync_risk_limits(日亏, 开仓间隔秒, 每天次数)；缺省键时端口读成 0。
    assert calls == ["refresh", ("limit", 800.0, 0, 0)]
    assert bot._trade_lock.entered == 1  # type: ignore[attr-defined]


def test_apply_runtime_config_falls_back_to_defaults() -> None:
    bot = _bot()
    bot._refresh_sessions = lambda: None  # type: ignore[method-assign]
    bot.sync_risk_limits = lambda *args: None  # type: ignore[method-assign]

    bot.apply_runtime_config({})

    assert bot.scan_interval == 30
    assert bot.cfg["schedule"]["trading_sessions"] == []


def test_apply_runtime_config_updates_max_order_volume() -> None:
    """配置页改了单笔最大手数，运行中的交易对象要马上用新上限，不用等重连。"""
    bot = _bot()
    bot._refresh_sessions = lambda: None  # type: ignore[method-assign]
    bot.sync_risk_limits = lambda *args: None  # type: ignore[method-assign]
    bot.trader = SimpleNamespace(settings=SimpleNamespace(max_order_volume=2))  # type: ignore[attr-defined]

    bot.apply_runtime_config({"trade": {"ctp": {"max_order_volume": 5}}})

    assert bot.trader.settings.max_order_volume == 5


def test_apply_runtime_config_keeps_broker_profile_volume_cap() -> None:
    """公共上限 20、当前档案上限 5 时，热更新不能把运行上限放大到 20。"""
    bot = _bot()
    bot._refresh_sessions = lambda: None  # type: ignore[method-assign]
    bot.sync_risk_limits = lambda *args: None  # type: ignore[method-assign]
    bot.trader = SimpleNamespace(settings=SimpleNamespace(max_order_volume=2))  # type: ignore[attr-defined]

    bot.apply_runtime_config(
        {
            "trade": {
                "ctp": {
                    "max_order_volume": 20,
                    "ctp_profile": "huatai_sim",
                    "account_kind": "sim",
                    "ctp_profiles": {
                        "huatai_sim": {"kind": "sim", "max_order_volume": 5},
                    },
                }
            }
        }
    )

    assert bot.trader.settings.max_order_volume == 5


def test_sync_risk_limits_updates_frequency_while_running() -> None:
    from src.risk.guardian import RiskGuardian

    bot = _bot()
    bot.risk = RiskGuardian(min_order_interval_sec=60, max_orders_per_day=20)
    bot.sync_risk_limits(800, 15, 5)
    assert bot.risk.max_daily_loss == 800
    assert bot.risk.min_order_interval_sec == 15
    assert bot.risk.max_orders_per_day == 5
    assert bot.cfg["risk"]["max_daily_loss"] == 800


def test_positions_snapshot_is_a_copy() -> None:
    bot = _bot()
    position = SimpleNamespace(
        side="long",
        volume=2,
        entry_price=3000.0,
        trail_stop=2950.0,
        initial_stop=2900.0,
        opened_at="2026-11-20T09:00",
    )
    bot.strategy.positions = {"fu2701": position}

    snapshot = bot.positions_snapshot()

    assert snapshot == {
        "fu2701": {
            "side": "long",
            "volume": 2,
            "entry_price": 3000.0,
            # 有移动止损时取移动止损，没有才退回开仓止损。
            "stop_price": 2950.0,
            "opened_at": "2026-11-20T09:00",
        }
    }
    snapshot["fu2701"]["volume"] = 99
    assert bot.strategy.positions["fu2701"].volume == 2
