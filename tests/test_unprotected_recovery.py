"""退出保护：上次退出还有持仓时，重启先对账再恢复报单；有仓退出要留标记。

休市中的隔夜仓（例如生猪没有夜盘）不暂停报单。
正在交易时段的仓，或还有未完成委托，仍先对账再报单。
"""

import json
from datetime import datetime

from src.domain.position import PositionState
from src.scheduler.runner import TradingBot


def _cfg(root) -> dict:
    """一套最小的配置，构造 bot 时会自动读状态并跟账本对一次。"""
    return {
        "dry_run": True,
        "trade": {"symbol": "bu2612", "executor": "sim", "volume": 1},
        "strategy": {
            "engine": "daily_body",
            "timeframe": "5",
            "trail_timeframe": "5",
            "symbols": ["bu2612"],
        },
        "schedule": {"scan_interval_sec": 30, "trading_sessions": [["09:00", "15:00"]]},
        "risk": {"sizing_mode": "fixed", "capital": 10000, "max_daily_loss": 1000},
        "data": {},
        "_project_root": str(root),
    }


def _flag_path(root):
    return root / "data" / "unprotected_positions.json"


def _write_marker(root, *, reason: str = "clean_exit", working_orders: bool = False, symbol: str = "bu2612") -> None:
    """铺一份「上次退出还有仓」的标记。"""
    path = _flag_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "reason": reason,
                "positions": {symbol: {"side": "short", "volume": 1}},
                "working_orders": working_orders,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _write_overnight_state(root, symbol: str = "lh2703") -> None:
    """磁盘上留一笔日盘品种的持仓，启动时会灌回策略。"""
    path = root / "data" / "bot_state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "positions": {
                    symbol: {
                        "side": "short",
                        "volume": 1,
                        "entry_price": 8885,
                        "symbol": symbol,
                    }
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _cfg_day_only(root, symbol: str = "lh2703") -> dict:
    """日盘 09:00–15:00，没有夜盘。用来代表生猪这种品种。"""
    cfg = _cfg(root)
    cfg["trade"]["symbol"] = symbol
    cfg["strategy"]["symbols"] = [symbol]
    return cfg


def _freeze_clock(monkeypatch, moment: datetime) -> None:
    """把退出保护用的钟固定住，白天和夜里的判断不跟电脑时间走。"""
    monkeypatch.setattr("src.scheduler.exit_protect._now", lambda: moment)


def _ready_bot(tmp_path, monkeypatch, *, queried: bool) -> TradingBot:
    """构造 bot 并把扫描里会碰网络/行情的部分换掉。"""
    bot = TradingBot(_cfg(tmp_path))
    bot.logged_in = True
    bot._running = True
    monkeypatch.setattr(bot, "_reconcile_ctp", lambda **kw: bot.__setattr__("_reconcile_state", {"queried": queried}))
    monkeypatch.setattr(bot, "scan_symbol", lambda *a, **k: None)
    monkeypatch.setattr(bot, "_maybe_check_health", lambda *a, **k: None)
    return bot


def test_marker_pauses_orders_at_startup(tmp_path) -> None:
    """有标记时启动就暂停报单，等对账完成再恢复。"""
    _write_marker(tmp_path)
    bot = TradingBot(_cfg(tmp_path))

    assert bot._unprotected_resume is True
    assert bot._orders_paused is True


def test_scan_once_recovers_after_reconcile(tmp_path, monkeypatch) -> None:
    """柜台对账成功的一轮扫描结束后恢复报单并清掉标记。"""
    _write_marker(tmp_path)
    bot = _ready_bot(tmp_path, monkeypatch, queried=True)

    bot.scan_once(force=True)

    assert bot._unprotected_resume is False
    assert bot._orders_paused is False
    assert _flag_path(tmp_path).exists() is False


def test_scan_once_keeps_paused_when_reconcile_fails(tmp_path, monkeypatch) -> None:
    """柜台对账没成功就继续暂停，标记留到下一轮。"""
    _write_marker(tmp_path)
    bot = _ready_bot(tmp_path, monkeypatch, queried=False)

    bot.scan_once(force=True)

    assert bot._unprotected_resume is True
    assert bot._orders_paused is True
    assert _flag_path(tmp_path).exists() is True


def test_exit_flag_written_only_with_open_risk(tmp_path) -> None:
    """有仓退出写标记；清仓后再写就把标记删掉。"""
    bot = TradingBot(_cfg(tmp_path))
    bot.strategy.positions["bu2612"] = PositionState(side="long", volume=1, symbol="bu2612")

    bot._write_unprotected_flag("clean_exit")

    path = _flag_path(tmp_path)
    assert path.exists() is True
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert "bu2612" in saved["positions"]
    assert saved["reason"] == "clean_exit"

    bot.strategy.positions["bu2612"] = PositionState(symbol="bu2612")
    bot._write_unprotected_flag("clean_exit")

    assert path.exists() is False
    assert bot._has_open_risk() is False


def test_overnight_hold_does_not_pause_at_startup(tmp_path, monkeypatch) -> None:
    """夜里拿着没有夜盘的仓，启动不暂停报单，标记也清掉。"""
    _write_overnight_state(tmp_path)
    _write_marker(tmp_path, symbol="lh2703")
    _freeze_clock(monkeypatch, datetime(2026, 12, 10, 21, 30))

    bot = TradingBot(_cfg_day_only(tmp_path))

    assert bot._unprotected_resume is False
    assert bot._orders_paused is False
    assert _flag_path(tmp_path).exists() is False
    assert "lh2703" in bot._open_position_symbols()


def test_in_session_hold_still_pauses_at_startup(tmp_path, monkeypatch) -> None:
    """同一笔仓若正在交易时段，启动仍先暂停，等扫描对完账。"""
    _write_overnight_state(tmp_path)
    _write_marker(tmp_path, symbol="lh2703")
    _freeze_clock(monkeypatch, datetime(2026, 12, 10, 10, 0))

    bot = TradingBot(_cfg_day_only(tmp_path))

    assert bot._unprotected_resume is True
    assert bot._orders_paused is True
    assert _flag_path(tmp_path).exists() is True


def test_overnight_working_order_still_pauses(tmp_path, monkeypatch) -> None:
    """休市但上次退出还有未完成委托，仍然暂停报单。"""
    _write_overnight_state(tmp_path)
    _write_marker(tmp_path, symbol="lh2703", working_orders=True)
    _freeze_clock(monkeypatch, datetime(2026, 12, 10, 21, 30))

    bot = TradingBot(_cfg_day_only(tmp_path))

    assert bot._unprotected_resume is True
    assert bot._orders_paused is True


def test_scan_once_releases_overnight_hold_when_session_closed(tmp_path, monkeypatch) -> None:
    """白天启动先暂停；休市后这一轮扫不了，正常隔夜仓要放开报单。"""
    _write_overnight_state(tmp_path)
    _write_marker(tmp_path, symbol="lh2703")
    _freeze_clock(monkeypatch, datetime(2026, 12, 10, 10, 0))
    bot = TradingBot(_cfg_day_only(tmp_path))
    assert bot._orders_paused is True

    _freeze_clock(monkeypatch, datetime(2026, 12, 10, 21, 30))
    monkeypatch.setattr(bot, "_scan_session_active", lambda: False)
    monkeypatch.setattr(bot, "_maybe_broker_heartbeat", lambda: None)

    bot.scan_once()

    assert bot._unprotected_resume is False
    assert bot._orders_paused is False
    assert _flag_path(tmp_path).exists() is False


def test_scan_once_keeps_pause_when_working_order_outside_session(tmp_path, monkeypatch) -> None:
    """休市了但柜台还有未完成委托，扫描跳过时继续暂停。"""
    _write_overnight_state(tmp_path)
    _write_marker(tmp_path, symbol="lh2703")
    _freeze_clock(monkeypatch, datetime(2026, 12, 10, 10, 0))
    bot = TradingBot(_cfg_day_only(tmp_path))
    monkeypatch.setattr(bot.trader, "has_working_order", lambda symbol=None: True)
    _freeze_clock(monkeypatch, datetime(2026, 12, 10, 21, 30))
    monkeypatch.setattr(bot, "_scan_session_active", lambda: False)
    monkeypatch.setattr(bot, "_maybe_broker_heartbeat", lambda: None)

    bot.scan_once()

    assert bot._unprotected_resume is True
    assert bot._orders_paused is True
    assert _flag_path(tmp_path).exists() is True
