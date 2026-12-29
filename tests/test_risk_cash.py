"""风险金额：百分比→金额换算、逐腿风险、本地缓存读取。"""

from __future__ import annotations

import copy
from datetime import datetime, timedelta

import pandas as pd
import pytest

from src.risk import risk_cash
from src.strategy.types import StrategyAction, StrategyDecision

CFG = {
    "strategy": {
        "engine": "ema_swing",
        "timeframe": "15",
        "symbols": ["bu2701"],
        "legs": [
            {
                "symbol": "bu2701",
                "engine": "ema_swing",
                "timeframe": "15",
                "trail_timeframe": "15",
                "enabled": True,
                "params": {},
                "modules": {},
            }
        ],
    },
    "trade": {"symbol": "bu2701", "volume": 1},
    "risk": {
        "capital": 100_000,
        "risk_per_trade_pct": 1.0,
        "max_trade_risk_pct": 0.0,
        "min_volume": 1,
        "sizing_mode": "risk_pct",
        "ignore_margin_cap": True,
        "max_daily_loss": 0,
        "contracts": {"bu": {"multiplier": 10}},
    },
}


def _bars(n: int = 5) -> pd.DataFrame:
    idx = [datetime(2026, 12, 1, 9, 0) + timedelta(minutes=15 * i) for i in range(n)]
    close = [100.0 + i for i in range(n)]
    return pd.DataFrame(
        {
            "open": close,
            "high": [value + 1 for value in close],
            "low": [value - 1 for value in close],
            "close": close,
            "volume": [100] * n,
        },
        index=pd.DatetimeIndex(idx, name="datetime"),
    )


class _FakeStrategy:
    """固定给一个决策，不跑真引擎。"""

    def __init__(self, decision: StrategyDecision) -> None:
        self._decision = decision

    def evaluate(self, symbol: str, bars: object, now: object = None, trail_bars: object = None):
        return self._decision


def _open_decision(stop: float = 90.0, entry: float = 100.0) -> StrategyDecision:
    return StrategyDecision(
        StrategyAction.BUY_OPEN,
        "bu2701",
        "突破上沿",
        stop_price=stop,
        entry_price=entry,
    )


def _build(cfg: dict, *, decision: StrategyDecision, positions: dict | None = None):
    return risk_cash.build_rows(
        cfg,
        positions=positions or {},
        bars_for=lambda _symbol, _tf: (_bars(), ""),
        make_strategy=lambda _cfg: _FakeStrategy(decision),
    )


# ---------- 百分比 → 金额 ----------


def test_limits_turn_percent_into_cash() -> None:
    cfg = copy.deepcopy(CFG)
    cfg["risk"]["max_trade_risk_pct"] = 2.0
    cfg["risk"]["portfolio"] = {"max_heat_pct": 6.0}
    limits = risk_cash.limits_from_cfg(cfg, legs_enabled=3)
    assert limits.equity == pytest.approx(100_000)
    assert limits.per_trade_cash == pytest.approx(1_000)
    assert limits.max_trade_cash == pytest.approx(2_000)
    assert limits.heat_cash == pytest.approx(6_000)
    assert limits.legs_cap_cash == pytest.approx(6_000)


def test_limits_zero_means_unlimited_not_zero_cash() -> None:
    cfg = copy.deepcopy(CFG)
    cfg["risk"]["max_trade_risk_pct"] = 0
    cfg["risk"]["portfolio"] = {}
    limits = risk_cash.limits_from_cfg(cfg, legs_enabled=2)
    assert limits.max_trade_cash == 0
    assert limits.legs_cap_cash == 0  # 没设上限 = 这一层不拦，不是「最多 0 元」
    assert limits.heat_cash == 0


def test_effective_per_trade_pct_follows_kelly_fallback_cap() -> None:
    cfg = copy.deepcopy(CFG)
    cfg["risk"]["risk_per_trade_pct"] = 4.0
    cfg["risk"]["kelly"] = {
        "enabled": True,
        "fraction": 0.25,
        "max_f_pct": 3.5,
        "min_risk_pct": 0.0,
        "auto_from_ledger": True,
        "min_samples": 30,
        "window": 50,
        "match": "product",
    }
    pct, why = risk_cash.effective_per_trade_pct(cfg, "bu2701", kelly_rows=[])
    assert pct == pytest.approx(3.5)
    assert "暂用固定风险3.5%" in why
    cfg["risk"]["kelly"]["enabled"] = False
    pct, why = risk_cash.effective_per_trade_pct(cfg, "bu2701", kelly_rows=[])
    assert pct == pytest.approx(4.0)
    assert "固定风险 4%" in why


def test_summarize_flags_both_caps() -> None:
    limits = risk_cash.RiskLimits(
        equity=100_000, max_trade_pct=1.0, heat_pct=1.5, legs_enabled=2
    )
    rows = [
        risk_cash.LegRisk("a", risk_cash=600.0),
        risk_cash.LegRisk("b", risk_cash=700.0),
        risk_cash.LegRisk("c", risk_cash=0.0),  # 无信号的不计
    ]
    summary = risk_cash.summarize(rows, limits)
    assert summary.total_cash == pytest.approx(1_300)
    assert summary.counted == 2
    assert summary.legs_cap_cash == pytest.approx(2_000)
    assert summary.over_legs_cap is False
    assert summary.heat_cash == pytest.approx(1_500)
    assert summary.over_heat is False
    assert summary.tightest_cash == pytest.approx(1_500)
    assert summary.over_cap is False

    rows[0] = risk_cash.LegRisk("a", risk_cash=1_600.0)
    over = risk_cash.summarize(rows, limits)
    assert over.total_cash == pytest.approx(2_300)
    assert over.over_heat is True
    assert over.over_legs_cap is True
    assert over.over_cap is True


# ---------- 本地缓存 K 线 ----------


def test_cached_bars_read_from_tq_cache(tmp_path) -> None:
    folder = tmp_path / "data" / "klines"
    folder.mkdir(parents=True)
    frame = _bars(3)
    frame.to_csv(folder / "bu2701@tq_15m.csv", encoding="utf-8-sig")
    path = risk_cash.cached_bars_path(tmp_path, "bu2701", "15")
    assert path is not None and path.name == "bu2701@tq_15m.csv"
    bars, note = risk_cash.load_cached_bars(tmp_path, "bu2701", "15")
    assert note == ""
    assert bars is not None and len(bars) == 3
    assert bars.index[-1] == pd.Timestamp("2026-12-01 09:30")


def test_cached_bars_missing_returns_reason(tmp_path) -> None:
    bars, note = risk_cash.load_cached_bars(tmp_path, "bu2701", "15")
    assert bars is None
    assert "没有本地的" in note


def test_cached_bars_prefers_newer_market_sqlite(tmp_path) -> None:
    import sqlite3

    folder = tmp_path / "data" / "klines"
    folder.mkdir(parents=True)
    frame = _bars(3)
    frame.to_csv(folder / "lh2703@tq_15m.csv", encoding="utf-8-sig")
    con = sqlite3.connect(folder / "market.sqlite")
    con.execute(
        "CREATE TABLE bars (symbol TEXT, period TEXT, ts TEXT, open REAL, high REAL, "
        "low REAL, close REAL, volume REAL, oi REAL, PRIMARY KEY (symbol, period, ts))"
    )
    con.executemany(
        "INSERT INTO bars VALUES (?,?,?,?,?,?,?,?,?)",
        [
            ("lh2703@tq", "15", "2026-12-29 13:45:00", 8480, 8480, 8425, 8445, 100, 1),
            ("lh2703@tq", "15", "2026-12-29 14:00:00", 8445, 8445, 8405, 8425, 100, 1),
        ],
    )
    con.commit()
    con.close()
    bars, note = risk_cash.load_cached_bars(tmp_path, "lh2703", "15")
    assert note == ""
    assert bars is not None
    assert bars.index[-1] == pd.Timestamp("2026-12-29 14:00")
    assert float(bars["close"].iloc[-1]) == 8425.0
    assert risk_cash.latest_bar_stamp(tmp_path, "lh2703", "15") == "2026-12-29 14:00:00"


# ---------- 逐腿风险 ----------


def test_planned_leg_reports_risk_cash_from_stop() -> None:
    rows, notes, bar_time = _build(CFG, decision=_open_decision())
    assert notes == []
    row = rows[0]
    assert row.status == "计划开仓"
    assert row.volume >= 5
    assert row.stop == pytest.approx(90.0)
    assert row.stop_distance == pytest.approx(10.0)
    # 每手 = 10点×乘数10 = 100 元，再加开平费与滑点，只会更多。
    assert row.risk_per_lot >= 100
    assert row.risk_cash == pytest.approx(row.risk_per_lot * row.volume)
    assert bar_time is not None and bar_time == datetime(2026, 12, 1, 10, 0)


def test_max_trade_risk_pct_blocks_plan_and_keeps_per_lot_risk() -> None:
    cfg = copy.deepcopy(CFG)
    cfg["risk"]["max_trade_risk_pct"] = 0.05  # 50 元上限，1 手就要 100 元
    rows, notes, _ = _build(cfg, decision=_open_decision())
    row = rows[0]
    assert row.status == "被拦"
    assert row.volume == 0
    assert row.risk_cash == 0
    assert row.risk_per_lot >= 100  # 仍然显示 1 手要亏多少
    assert any("开不出来" in note for note in notes)


def test_hold_signal_shows_no_money() -> None:
    decision = StrategyDecision(StrategyAction.HOLD, "bu2701", "等回调")
    rows, _notes, _ = _build(CFG, decision=decision)
    row = rows[0]
    assert row.status == "无信号"
    assert row.risk_cash == 0
    assert row.note == "等回调"


def test_disabled_leg_not_evaluated() -> None:
    cfg = copy.deepcopy(CFG)
    cfg["strategy"]["legs"][0]["enabled"] = False
    rows, _notes, _ = _build(cfg, decision=_open_decision())
    assert rows[0].status == "未启用"
    assert rows[0].risk_cash == 0


def test_held_leg_uses_real_entry_and_stop() -> None:
    positions = {
        "bu2701": {
            "symbol": "bu2701",
            "side": "long",
            "volume": 2,
            "entry_price": 100.0,
            "stop_price": 95.0,
        }
    }
    rows, notes, _ = _build(CFG, decision=_open_decision(), positions=positions)
    row = rows[0]
    assert row.status == "持仓"
    assert row.volume == 2
    assert row.stop_distance == pytest.approx(5.0)
    # 5点×10×2手 = 100 元起，含费用只会更多。
    assert row.risk_cash >= 100
    assert notes == []


def test_held_leg_without_stop_is_not_counted() -> None:
    positions = {
        "bu2701": {
            "symbol": "bu2701",
            "side": "short",
            "volume": 1,
            "entry_price": 100.0,
            "stop_price": 0.0,
        }
    }
    rows, notes, _ = _build(CFG, decision=_open_decision(), positions=positions)
    row = rows[0]
    assert row.risk_cash == 0
    assert "止损价" in row.note
    assert any("缺止损价" in note for note in notes)


def test_held_leg_invalid_stop_is_flagged_not_counted() -> None:
    positions = {
        "bu2701": {
            "symbol": "bu2701",
            "side": "short",
            "volume": 1,
            "entry_price": 100.0,
            "stop_price": 90.0,  # 空头止损在入场价下方，方向不对
        }
    }
    rows, notes, _ = _build(CFG, decision=_open_decision(), positions=positions)
    row = rows[0]
    assert row.status == "持仓"
    assert row.risk_cash == 0
    assert "错误一侧" in row.note
    assert any("止损方向异常" in note for note in notes)


def test_position_without_leg_is_still_listed() -> None:
    cfg = copy.deepcopy(CFG)
    cfg["strategy"]["legs"] = []
    cfg["strategy"]["symbols"] = []
    positions = {
        "fu2701": {
            "symbol": "fu2701",
            "side": "short",
            "volume": 1,
            "entry_price": 3000.0,
            "stop_price": 3050.0,
        }
    }
    rows, _notes, _ = _build(cfg, decision=_open_decision(), positions=positions)
    assert [row.symbol for row in rows] == ["fu2701"]
    assert rows[0].status == "持仓·无腿"
    assert rows[0].risk_cash > 0


def test_engine_failure_marks_row_instead_of_raising() -> None:
    def boom(_cfg: dict):
        raise RuntimeError("引擎坏了")

    rows, notes, _ = risk_cash.build_rows(
        CFG,
        positions={},
        bars_for=lambda _symbol, _tf: (_bars(), ""),
        make_strategy=boom,
    )
    assert rows[0].status == "引擎失败"
    assert rows[0].risk_cash == 0
    assert any("引擎评估失败" in note for note in notes)


# ---------- 与实盘算仓同源：柜台单笔上限 / 凯利样本 / 组合分配 / 波动预算 ----------


def _flat_bars(price: float = 1000.0, n: int = 5) -> pd.DataFrame:
    """价格固定的 K 线：用来把每手保证金算成整数，方便断言分配结果。"""
    idx = [datetime(2026, 12, 1, 9, 0) + timedelta(minutes=15 * i) for i in range(n)]
    return pd.DataFrame(
        {
            "open": [price] * n,
            "high": [price + 1] * n,
            "low": [price - 1] * n,
            "close": [price] * n,
            "volume": [100] * n,
        },
        index=pd.DatetimeIndex(idx, name="datetime"),
    )


def test_counter_order_cap_limits_lots() -> None:
    """柜台单笔上限也要压手数，卡里不能算得比实盘多。"""
    rows, _notes, _ = _build(CFG, decision=_open_decision())
    assert rows[0].volume >= 5
    rows, _notes, _ = risk_cash.build_rows(
        CFG,
        positions={},
        bars_for=lambda _symbol, _tf: (_bars(), ""),
        make_strategy=lambda _cfg: _FakeStrategy(_open_decision()),
        max_per_order=2,
    )
    assert rows[0].volume == 2
    assert "单笔上限2" in rows[0].note


def test_kelly_auto_needs_ledger_samples() -> None:
    """凯利自动模式：卡里不传样本会直接拒单，传了样本才和实盘一致。"""
    cfg = copy.deepcopy(CFG)
    cfg["risk"]["kelly"] = {"enabled": True, "auto_from_ledger": True, "fraction": 0.25}

    rows, _notes, _ = _build(cfg, decision=_open_decision())
    assert rows[0].status == "被拦"
    assert "凯利胜率" in rows[0].note

    rows, _notes, _ = risk_cash.build_rows(
        cfg,
        positions={},
        bars_for=lambda _symbol, _tf: (_bars(), ""),
        make_strategy=lambda _cfg: _FakeStrategy(_open_decision()),
        kelly_rows=[],
    )
    assert rows[0].status == "计划开仓"
    assert "凯利净样本" in rows[0].note


def _two_leg_cfg(*, margin_pct: float = 50.0) -> dict:
    cfg = copy.deepcopy(CFG)
    cfg["risk"].pop("ignore_margin_cap", None)
    cfg["risk"]["capital"] = 10_000
    cfg["risk"]["risk_per_trade_pct"] = 5.0
    cfg["risk"]["margin_usage_pct"] = margin_pct
    cfg["risk"]["contracts"] = {
        "bu": {"multiplier": 10, "margin_rate_pct": 10},
        "fu": {"multiplier": 10, "margin_rate_pct": 20},
    }
    cfg["strategy"]["symbols"] = ["bu2701", "fu2701"]
    cfg["strategy"]["legs"] = [
        {
            "symbol": symbol,
            "engine": "ema_swing",
            "timeframe": "15",
            "trail_timeframe": "15",
            "enabled": True,
            "params": {},
            "modules": {},
        }
        for symbol in ("bu2701", "fu2701")
    ]
    cfg["trade"]["symbol"] = "bu2701"
    return cfg


def test_multi_leg_margin_quota_limits_lots() -> None:
    """多腿时先分保证金预算：每条腿 1 手，卡里不能各按独立预算算。"""
    rows, notes, _ = risk_cash.build_rows(
        _two_leg_cfg(),
        positions={},
        bars_for=lambda _symbol, _tf: (_flat_bars(), ""),
        make_strategy=lambda _cfg: _FakeStrategy(_open_decision()),
    )
    # 预算 5,000：bu 每手 1,000、fu 每手 2,000 → 3 + 1 正好用满，
    # 两腿各自独立按 5% 预算算的话都会是 4 手，卡里必须按分配结果压下来。
    assert [row.volume for row in rows] == [3, 1]
    assert any("组合保证金分配" in note for note in notes)


def test_multi_leg_quota_skips_leg_that_does_not_fit() -> None:
    """预算连每腿一手都放不下时，按每手占用从小到大覆盖，另一腿开不出来。"""
    rows, notes, _ = risk_cash.build_rows(
        _two_leg_cfg(margin_pct=15.0),
        positions={},
        bars_for=lambda _symbol, _tf: (_flat_bars(), ""),
        make_strategy=lambda _cfg: _FakeStrategy(_open_decision()),
    )
    volumes = {row.symbol: row.volume for row in rows}
    assert volumes["bu2701"] == 1  # 便宜的腿先保一手
    assert volumes["fu2701"] == 0  # 贵的腿这轮放不下
    assert any("组合保证金分配" in note for note in notes)


def test_volatility_map_needs_every_symbol() -> None:
    frame = _bars(40)
    got = risk_cash._volatility_map(
        ["bu2701"],
        {"bu2701": "15"},
        lambda _symbol, _tf: (frame, ""),
        20,
    )
    assert got is not None and got["bu2701"] > 0
    missing = risk_cash._volatility_map(
        ["bu2701", "fu2701"],
        {"bu2701": "15", "fu2701": "15"},
        lambda symbol, _tf: (frame if symbol == "bu2701" else None, ""),
        20,
    )
    assert missing is None
