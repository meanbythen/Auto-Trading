"""回测里的涨跌停/流动性近似。"""

from __future__ import annotations

from typing import Any

import pandas as pd

from src.backtest.engine import run_backtest
from src.backtest.liquidity import LiquidityModel


def _bar(high: float, low: float, volume: float = 100.0) -> pd.Series:
    return pd.Series({"open": high, "high": high, "low": low, "close": low, "volume": volume})


def test_defaults_are_on() -> None:
    """没配这三项时默认就拦一字板、按成交量限手数、锁板超时撤单。"""
    model = LiquidityModel.from_cfg({})
    assert model.block_limit_locked is True
    assert model.max_volume_pct == 0.1
    assert model.entry_timeout_bars == 1
    assert model.use_exchange_limits is False
    assert model.locked(_bar(100.0, 100.0)) is True
    assert model.cap_open_volume(5, _bar(100.0, 100.0, volume=10)) == 1


def test_defaults_can_be_turned_off() -> None:
    """要复现旧成绩时可以整组关掉。"""
    model = LiquidityModel.from_cfg(
        {
            "backtest": {
                "liquidity": {
                    "block_limit_locked": False,
                    "max_volume_pct": 0,
                }
            }
        }
    )
    assert model.locked(_bar(100.0, 100.0)) is False
    assert model.cap_open_volume(5, _bar(100.0, 100.0, volume=1)) == 5


def test_limit_locked_detects_one_price_bar() -> None:
    model = LiquidityModel.from_cfg(
        {"backtest": {"liquidity": {"block_limit_locked": True}}}
    )
    assert model.locked(_bar(100.0, 100.0)) is True
    assert model.locked(_bar(101.0, 99.0)) is False
    # 没有K线时不能拦，否则整段回测都开不了仓。
    assert model.locked(None) is False


def test_limit_locked_uses_last_row_of_window() -> None:
    """
    整段信号窗口传进 locked 时，只看最后一根（当前根）。

    以前误看第一根：窗口开头若是历史一字板，收盘清仓会永远「平仓顺延」，
    仓位拖到回测结束才强平——和真有没有涨跌停无关。
    """
    model = LiquidityModel.from_cfg(
        {"backtest": {"liquidity": {"block_limit_locked": True}}}
    )
    window = pd.DataFrame(
        [
            {"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": 0.0},
            {"open": 101.0, "high": 103.0, "low": 99.0, "close": 102.0, "volume": 50.0},
        ]
    )
    assert model.locked(window) is False
    assert model.locked(window.iloc[-1]) is False
    # 当前根才是一字板时才该拦。
    locked_now = pd.DataFrame(
        [
            {"open": 101.0, "high": 103.0, "low": 99.0, "close": 102.0, "volume": 50.0},
            {"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": 0.0},
        ]
    )
    assert model.locked(locked_now) is True


def test_volume_cap_uses_bar_volume() -> None:
    model = LiquidityModel.from_cfg(
        {"backtest": {"liquidity": {"max_volume_pct": 0.1}}}
    )
    # 这根成交 40 手，10% 就是 4 手。
    assert model.cap_open_volume(10, _bar(101.0, 99.0, volume=40)) == 4
    # 想开的比上限少，就按想开的来。
    assert model.cap_open_volume(2, _bar(101.0, 99.0, volume=40)) == 2
    # 一根没成交，一手也开不了。
    assert model.cap_open_volume(3, _bar(101.0, 99.0, volume=0)) == 0


def test_wait_fill_index_skips_locked_bars_until_timeout() -> None:
    """挂单遇到一字板顺延，等满 entry_timeout_bars 根还锁着就撤单。"""
    bars = pd.DataFrame(
        [
            {"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": 10.0},
            {"open": 101.0, "high": 101.0, "low": 101.0, "close": 101.0, "volume": 10.0},
            {"open": 102.0, "high": 103.0, "low": 101.0, "close": 102.0, "volume": 10.0},
        ]
    )
    model = LiquidityModel.from_cfg({"backtest": {"liquidity": {"entry_timeout_bars": 3}}})
    assert model.wait_fill_index(bars, 0) == 2
    # 只等一根时，下一根还锁着就撤单。
    strict = LiquidityModel.from_cfg({"backtest": {"liquidity": {"entry_timeout_bars": 1}}})
    assert strict.wait_fill_index(bars, 0) is None
    # 关掉锁板检查时直接在第一根成交。
    off = LiquidityModel.from_cfg({"backtest": {"liquidity": {"block_limit_locked": False}}})
    assert off.wait_fill_index(bars, 0) == 0


def test_backtest_snapshot_records_liquidity_settings() -> None:
    """口径要写进结果快照，历史结果和新规则才能对上。"""
    idx = pd.date_range("2026-10-23 09:00", periods=90, freq="5min")
    closes = [100.0 + 0.1 * i for i in range(len(idx))]
    bars = pd.DataFrame(
        {
            "open": closes,
            "high": [c + 0.5 for c in closes],
            "low": [c - 0.5 for c in closes],
            "close": closes,
            "volume": [100.0] * len(closes),
        },
        index=idx,
    )
    cfg = {
        "dry_run": True,
        "strategy": {
            "engine": "dual_ma",
            "timeframe": "5",
            "symbols": ["bu"],
            "flatten_at_close": False,
            "market_filter": {"enabled": False},
        },
        "trade": {"volume": 1, "symbol": "bu", "ctp": {"price_tick": 1}},
        "schedule": {"trading_sessions": [["09:00", "15:00"]]},
        "risk": {"capital": 14000, "contracts": {"bu": {"multiplier": 10}}},
        "backtest": {
            "slippage_ticks": 0,
            "liquidity": {"block_limit_locked": True, "max_volume_pct": 0.2},
        },
    }
    result = run_backtest(cfg, symbol="bu", bars_signal=bars, warmup=20, volume=1)
    assert result.params_snapshot["liquidity"] == {
        "block_limit_locked": True,
        "max_volume_pct": 0.2,
        "entry_timeout_bars": 1,
        "use_exchange_limits": False,
    }


def _trade_key(trade: Any) -> tuple[Any, ...]:
    """用来对照两次回测是不是同一笔：方向、时间、价格、手数。"""
    return (
        trade.side,
        trade.entry_time,
        trade.exit_time,
        trade.entry_price,
        trade.exit_price,
        trade.volume,
    )


def _sample_cfg(**liquidity: Any) -> dict[str, Any]:
    box = {"block_limit_locked": True, "max_volume_pct": 0, "entry_timeout_bars": 1}
    box.update(liquidity)
    return {
        "dry_run": True,
        "strategy": {
            "engine": "dual_ma",
            "timeframe": "5",
            "symbols": ["bu"],
            "flatten_at_close": False,
            "market_filter": {"enabled": False},
            "dual_ma": {"short_period": 3, "long_period": 8, "reverse_on_cross": True},
        },
        "trade": {"volume": 1, "symbol": "bu", "ctp": {"price_tick": 1}},
        "schedule": {"trading_sessions": [["09:00", "15:00"]]},
        "risk": {"capital": 14000, "contracts": {"bu": {"multiplier": 10}}},
        "backtest": {"slippage_ticks": 0, "liquidity": box},
    }


def _sample_bars(with_limits: bool, *, limit_up: float = 1000.0, limit_down: float = 1.0) -> pd.DataFrame:
    idx = pd.date_range("2026-10-23 09:00", periods=80, freq="5min")
    closes = [100.0] * 20 + [100.0 + i for i in range(60)]
    bars = pd.DataFrame(
        {
            "open": closes,
            "high": [c + 0.4 for c in closes],
            "low": [c - 0.4 for c in closes],
            "close": closes,
            "volume": [100.0] * len(closes),
        },
        index=idx,
    )
    if with_limits:
        bars["limit_up"] = limit_up
        bars["limit_down"] = limit_down
    return bars


def test_exchange_limits_default_off_does_not_change_trades() -> None:
    """关掉开关时，哪怕 K 线写了涨跌停价，开平仓也和没写这个开关一样。"""
    bars = _sample_bars(True, limit_up=101.0, limit_down=99.0)
    off = run_backtest(_sample_cfg(), symbol="bu", bars_signal=bars, warmup=10, volume=1)
    bare = run_backtest(
        _sample_cfg(use_exchange_limits=False),
        symbol="bu",
        bars_signal=bars.drop(columns=["limit_up", "limit_down"]),
        warmup=10,
        volume=1,
    )
    assert [_trade_key(item) for item in off.trades] == [_trade_key(item) for item in bare.trades]
    assert "没有涨跌停价" not in str(off.params_snapshot.get("fill_note") or "")


def test_missing_limit_columns_keep_one_price_rule() -> None:
    """打开开关但 K 线没有涨跌停价时，仍用一字板，并且说明里写出来。"""
    bars = _sample_bars(False)
    off = run_backtest(_sample_cfg(), symbol="bu", bars_signal=bars, warmup=10, volume=1)
    on = run_backtest(
        _sample_cfg(use_exchange_limits=True),
        symbol="bu",
        bars_signal=bars,
        warmup=10,
        volume=1,
    )
    assert [_trade_key(item) for item in on.trades] == [_trade_key(item) for item in off.trades]
    assert "没有涨跌停价，仍用一字板" in str(on.params_snapshot.get("fill_note") or "")


def test_pierce_blocks_open_without_flipping_side() -> None:
    """买开高于涨停、卖开低于跌停时不成交。拦下的方向仍是原来的多或空。"""
    model = LiquidityModel.from_cfg(
        {"backtest": {"liquidity": {"use_exchange_limits": True}}}
    )
    bar = pd.Series(
        {
            "open": 110.0,
            "high": 111.0,
            "low": 109.0,
            "close": 110.0,
            "limit_up": 105.0,
            "limit_down": 95.0,
        }
    )
    assert model.locked(bar) is False
    assert model.open_pierces_limit(bar, "long", 105.0) is False
    assert model.open_pierces_limit(bar, "long", 105.1) is True
    assert model.open_pierces_limit(bar, "short", 95.0) is False
    assert model.open_pierces_limit(bar, "short", 94.9) is True
    # 开关关闭时，同一根价打穿也不拦。
    closed = LiquidityModel.from_cfg({})
    assert closed.open_pierces_limit(bar, "long", 200.0) is False

    wide = run_backtest(
        _sample_cfg(use_exchange_limits=True),
        symbol="bu",
        bars_signal=_sample_bars(True, limit_up=1000.0, limit_down=1.0),
        warmup=10,
        volume=1,
    )
    blocked = run_backtest(
        _sample_cfg(use_exchange_limits=True),
        symbol="bu",
        bars_signal=_sample_bars(True, limit_up=50.0, limit_down=200.0),
        warmup=10,
        volume=1,
    )
    assert wide.trades
    assert blocked.trades == []
    for item in wide.trades:
        assert item.side in {"long", "short"}
        assert item.entry_time >= str(wide.trades[0].entry_time)[:10]
    for item in blocked.rejected:
        if "涨跌停价" in item.reason:
            assert item.side in {"多", "空"}


def test_backtest_page_switch_only_changes_the_run_copy() -> None:
    """界面勾选只写入这一次回测副本，原来的一字板和成交量上限还在。"""
    from src.qt_ui.pages.backtest_page import apply_run_switches, exchange_limits_enabled

    cfg = {
        "strategy": {},
        "backtest": {
            "liquidity": {
                "block_limit_locked": True,
                "max_volume_pct": 0.1,
                "use_exchange_limits": False,
            }
        },
    }
    assert exchange_limits_enabled(cfg["backtest"]) is False
    apply_run_switches(cfg, flatten_at_close=True, use_exchange_limits=True)
    assert cfg["backtest"]["liquidity"]["use_exchange_limits"] is True
    assert cfg["backtest"]["liquidity"]["max_volume_pct"] == 0.1
    assert cfg["backtest"]["liquidity"]["block_limit_locked"] is True
    # 不传这个参数时，不把已经打开的开关关掉，也不清掉别的成交约束。
    apply_run_switches(cfg, flatten_at_close=True)
    assert cfg["backtest"]["liquidity"]["use_exchange_limits"] is True
