"""P2 风控：按剩余热度缩放手数、回测接入风险预算、VaR 历史补齐与状态展示。"""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pandas as pd
import pytest

from src.backtest.engine import BacktestLimits
from src.risk.global_manager import GlobalRiskManager
from src.risk.portfolio import (
    PortfolioLimits,
    PortfolioRisk,
    PortfolioSnapshot,
    PositionRow,
    affordable_heat_volume,
)


def _snapshot() -> PortfolioSnapshot:
    return PortfolioSnapshot(
        books={"live": {"fu2703": 1}},
        rows=(
            PositionRow(
                book="live",
                symbol="fu2703",
                side="long",
                volume=1,
                entry_price=4000.0,
                stop_price=3900.0,
            ),
        ),
    )


def test_affordable_heat_volume_scales_down_and_blocks() -> None:
    limits = PortfolioLimits(mode="enforce", max_heat_pct=10.0)
    snap = _snapshot()
    # 权益 10 万，热度上限 1 万；已有 fu 1 手风险 100*10=1000，在途 500 → 剩 8500
    # 新开 lh：入场 8500 / 止损 8300，乘数 16 → 每手风险 3200 → 最多 2 手
    vol, note = affordable_heat_volume(
        snap,
        limits,
        symbol="lh2703",
        side="buy_open",
        volume=5,
        entry_price=8500.0,
        stop_price=8300.0,
        multiplier=16.0,
        equity=100_000.0,
        pending_heat=500.0,
        multiplier_of=lambda sym: 16.0 if sym.startswith("lh") else 10.0,
    )
    assert vol == 2
    assert "按热度缩放为 2 手" in note and "8500" in note

    # 想开 2 手以内不缩
    same, same_note = affordable_heat_volume(
        snap,
        limits,
        symbol="lh2703",
        side="buy_open",
        volume=2,
        entry_price=8500.0,
        stop_price=8300.0,
        multiplier=16.0,
        equity=100_000.0,
        pending_heat=500.0,
        multiplier_of=lambda sym: 16.0 if sym.startswith("lh") else 10.0,
    )
    assert same == 2 and same_note == ""

    # 剩余不足 1 手 → 0 手
    zero, zero_note = affordable_heat_volume(
        snap,
        limits,
        symbol="lh2703",
        side="buy_open",
        volume=1,
        entry_price=8500.0,
        stop_price=8300.0,
        multiplier=16.0,
        equity=100_000.0,
        pending_heat=8000.0,
        multiplier_of=lambda sym: 16.0 if sym.startswith("lh") else 10.0,
    )
    assert zero == 0
    assert "按热度缩放为 0 手" in zero_note

    # 平仓不缩放；模式关闭/未设热度上限原样返回
    assert affordable_heat_volume(
        snap, limits, symbol="fu2703", side="close", volume=9, equity=100_000.0
    )[0] == 9
    assert affordable_heat_volume(
        snap,
        PortfolioLimits(mode="off", max_heat_pct=10.0),
        symbol="lh2703",
        side="buy_open",
        volume=5,
        equity=100_000.0,
    )[0] == 5


def test_portfolio_risk_scale_open_volume_uses_pending() -> None:
    cfg = {
        "risk": {
            "capital": 100_000.0,
            "risk_per_trade_pct": 3.5,
            "portfolio": {"mode": "enforce", "max_heat_pct": 10.0, "pending_ttl_sec": 60},
            "contracts": {"fu": {"multiplier": 10}, "lh": {"multiplier": 16}},
        }
    }
    now = 1000.0
    risk = PortfolioRisk(
        PortfolioLimits(mode="enforce", max_heat_pct=10.0),
        snapshot=_snapshot(),
        cfg=cfg,
        clock=lambda: now,
    )
    vol, note = risk.scale_open_volume(
        symbol="lh2703",
        side="buy_open",
        volume=5,
        entry_price=8500.0,
        stop_price=8300.0,
        equity=100_000.0,
    )
    assert vol == 2 and "按热度缩放" in note

    # 加一笔在途 5000 → 剩 3500 → 只够 1 手
    risk._pending.append(("fu2703", "buy_open", 5000.0, now + 60))
    vol2, note2 = risk.scale_open_volume(
        symbol="lh2703",
        side="buy_open",
        volume=5,
        entry_price=8500.0,
        stop_price=8300.0,
        equity=100_000.0,
    )
    assert vol2 == 1 and "按热度缩放为 1 手" in note2

    # 在途到期后释放，回到 2 手
    now = 1100.0
    vol3, _ = risk.scale_open_volume(
        symbol="lh2703",
        side="buy_open",
        volume=5,
        entry_price=8500.0,
        stop_price=8300.0,
        equity=100_000.0,
    )
    assert vol3 == 2


def test_size_open_applies_portfolio_heat_scaling(monkeypatch) -> None:
    from src.strategy import StrategyAction
    from tests.test_scheduler_host_mixins import LightHost, _decision

    host = LightHost()
    host.sizer._volume = 5
    monkeypatch.setattr(
        "src.risk.dynamic.live_equity_and_peak_or_error",
        lambda root: (100_000.0, 100_000.0, ""),
    )
    monkeypatch.setattr(
        "src.risk.dynamic.apply_dynamic_open",
        lambda cfg, vol, bars, *, equity=None, peak=None: (vol, ""),
    )

    class _Scaler:
        def scale_open_volume(self, **kwargs):
            assert kwargs["symbol"] == "bu2612"
            assert kwargs["side"] == "buy_open"
            assert kwargs["volume"] == 5
            return 2, "组合热度剩余 5000/6000 元，5 手按热度缩放为 2 手"

    host.risk.portfolio = _Scaler()
    vol, note = host._size_open(_decision(StrategyAction.BUY_OPEN))
    assert vol == 2
    assert "按热度缩放为 2 手" in note


def _budget_cfg(**overrides) -> dict:
    risk = {
        "sizing_mode": "risk_pct",
        "capital": 100_000,
        "risk_per_trade_pct": 3.5,
        "min_volume": 1,
        "max_daily_loss": 5000,
        "min_order_interval_sec": 0,
        "max_orders_per_day": 20,
        "ignore_margin_cap": True,
        "contracts": {"bu": {"multiplier": 10}},
        "dynamic": {"enabled": False},
        "budget": {
            "enabled": True,
            "target_vol_pct": 10.0,
            "min_risk_pct": 0.1,
            "vol_scale_floor": 0.25,
            "review_dd_pct": 25.0,
            "corr_effective_n_min": 1.5,
        },
    }
    risk.update(overrides)
    return {
        "dry_run": True,
        "trade": {"volume": 1, "symbol": "bu"},
        "strategy": {"engine": "trend_follow", "timeframe": "5", "symbols": ["bu"]},
        "risk": risk,
    }


def _high_vol_bars() -> pd.DataFrame:
    """60 天高波动日线：±5% 交替，年化波动约 80%。"""
    closes = []
    price = 100.0
    for i in range(61):
        if i:
            price *= 1.05 if i % 2 else 0.95
        closes.append(price)
    idx = pd.date_range("2026-01-01", periods=len(closes), freq="D")
    return pd.DataFrame(
        {
            "open": closes,
            "high": [c * 1.01 for c in closes],
            "low": [c * 0.99 for c in closes],
            "close": closes,
            "volume": [1000] * len(closes),
        },
        index=idx,
    )


def test_backtest_limits_applies_risk_budget_pause_and_vol_scale() -> None:
    limits = BacktestLimits(_budget_cfg())
    # 峰值 10 万回撤到 8.4 万 → 16% 超过停手线 15% → 预算暂停开新仓
    limits.note_equity(100_000.0)
    limits.note_equity(84_000.0)
    vol, reason = limits.size_open("bu", 100.0, 95.0)
    assert vol == 0
    assert "暂停开新仓" in reason or "停手线" in reason
    assert limits._budget is not None and limits._budget.paused is True

    # 高波动行情：目标波动 10% 被触发，sizer 风险% 按 0.25 下限压低
    limits2 = BacktestLimits(_budget_cfg())
    limits2.note_equity(100_000.0)
    vol2, _reason2 = limits2.size_open("bu", 100.0, 95.0, bars=_high_vol_bars())
    assert limits2._budget is not None
    assert limits2._budget.vol_scale < 1.0
    assert limits2._budget.annual_vol_pct > 10.0
    assert limits2.sizer.risk_pct < 3.5
    assert limits2.sizer.risk_pct == pytest.approx(
        max(0.1, 3.5 * limits2._budget.vol_scale)
    )
    assert vol2 >= 0


def test_backtest_limits_budget_disabled_keeps_base_risk() -> None:
    cfg = _budget_cfg()
    cfg["risk"]["budget"]["enabled"] = False
    limits = BacktestLimits(cfg)
    limits.note_equity(100_000.0)
    limits.note_equity(84_000.0)
    assert limits._budget_enabled is False
    vol, _reason = limits.size_open("bu", 100.0, 95.0)
    assert vol > 0
    assert limits.sizer.risk_pct == pytest.approx(3.5)


def test_grm_seed_var_history_and_snapshot_var() -> None:
    cfg = {
        "risk": {
            "capital": 100_000.0,
            "portfolio": {
                "mode": "enforce",
                "max_heat_pct": 0,
                "max_var_95_pct": 8.0,
                "max_cvar_95_pct": 12.0,
                "var_lookback_days": 60,
                "var_min_samples": 20,
            },
            "contracts": {"fu": {"multiplier": 10}},
        }
    }
    mgr = GlobalRiskManager.from_config(cfg)
    mgr.update_equity(100_000.0)
    daily = {f"2026-11-{i:02d}": (-800.0 if i % 2 else 300.0) for i in range(1, 26)}
    added = mgr.seed_daily_pnl_history(daily)
    assert added == 25
    assert mgr.seed_daily_pnl_history(daily) == 0  # 已有日期不重复
    snap = mgr.snapshot()
    portfolio = snap["portfolio"]
    assert portfolio["history_days"] == 25
    assert portfolio["var_95_pct"] is not None and portfolio["var_95_pct"] > 0
    assert portfolio["cvar_95_pct"] is not None
    assert len(portfolio["daily_pnl_history"]) == 25
    assert portfolio["daily_pnl_history"][0][0] == "2026-11-01"

    # 超过回看窗口时裁掉最旧样本
    more = {f"2026-12-{i:02d}": 100.0 for i in range(1, 51)}
    mgr.seed_daily_pnl_history(more)
    assert len(mgr._portfolio_state.daily_pnl_history) == 60


def test_runner_seed_var_history_reads_ledger(monkeypatch, tmp_path) -> None:
    from src.scheduler.runner import TradingBot

    captured: dict[str, float] = {}

    class _Mgr:
        def seed_daily_pnl_history(self, daily):
            captured.update(daily)
            return len(daily)

    bot = TradingBot.__new__(TradingBot)
    bot.root = tmp_path
    bot.global_risk = _Mgr()
    monkeypatch.setattr("src.account.signal_book.load_book", lambda root: {"trades": [1]})
    monkeypatch.setattr(
        "src.account.signal_book.matched_closes",
        lambda book: [
            {"exit_time": "2026-12-24 14:55:00", "net_pnl": -100.0},
            {"exit_time": "2026-12-25 09:08:47", "net_pnl": 250.5},
            {"exit_time": "2026-12-25 21:30:00", "net_pnl": -50.0},
        ],
    )
    bot._seed_var_history()
    assert captured["2026-12-24"] == pytest.approx(-100.0)
    # 12-25 21:30 夜盘归下一交易日 12-28（周五夜盘/周末顺延）
    assert captured["2026-12-25"] == pytest.approx(250.5)
    assert sum(captured.values()) == pytest.approx(100.5)


def test_risk_page_status_shows_risk_budget(qapp, tmp_path) -> None:
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.risk_page import RiskPage
    from tests.test_qt_smoke import MIN_CFG

    context = AppContext(root=tmp_path, cfg=copy.deepcopy(MIN_CFG))

    class _Mgr:
        def snapshot(self):
            return {
                "legs": {},
                "symbols": {
                    "lh2703": {"long_lots": 1, "short_lots": 0, "sector": "agri"}
                },
                "sector_gross": {"agri": 1},
                "sector_value": {"agri": 136_560.0},
                "portfolio": {
                    "equity": 48_658.78,
                    "net_lots": 0,
                    "gross_lots": 0,
                    "gross_value_proxy": 0,
                    "var_95_pct": 2.5,
                    "cvar_95_pct": 3.8,
                    "daily_pnl_history": [["2026-12-24", -100.0]],
                },
            }

    runner = SimpleNamespace(
        global_risk=_Mgr(),
        risk=SimpleNamespace(
            risk_budget={
                "enabled": True,
                "base_risk_pct": 3.5,
                "effective_risk_pct": 2.16,
                "annual_vol_pct": 43.9,
                "target_vol_pct": 30.0,
                "vol_scale": 1.0,
                "corr_scale": 1.0,
                "leg_risk_pct": {"lh2703": 3.5, "fu2703": 2.16},
                "drawdown_pct": 16.0,
                "stage": 2,
                "paused": True,
                "manual_review": False,
                "max_concurrent_legs": 0,
                "pause_reason": "账户回撤16.0%已达停手线15%，暂停开新仓",
            }
        ),
    )
    context.worker = SimpleNamespace(runner=runner)
    page = RiskPage(context)
    page._refresh_layer_status()
    text = page._layer_status.text()
    assert "VaR(95%) 2.50%" in text
    assert "板块毛敞口" in text and "agri 1手/136,560元" in text
    assert "=== 账户风险预算 ===" in text
    assert "逐腿风险预算" in text and "fu2703 2.16%" in text
    assert "阶段 2" in text and "暂停开新仓" in text
    assert "暂停原因" in text and "停手线" in text
    page.close()


def test_runner_seed_var_history_prefers_ctp_daily(monkeypatch, tmp_path) -> None:
    from src.scheduler.runner import TradingBot

    captured: dict = {}

    class _Mgr:
        def seed_daily_pnl_history(self, daily, **kwargs):
            captured["daily"] = dict(daily)
            captured["overwrite"] = kwargs.get("overwrite")
            return len(daily)

    bot = TradingBot.__new__(TradingBot)
    bot.root = tmp_path
    bot.global_risk = _Mgr()
    monkeypatch.setattr(
        "src.account.signal_book.load_book",
        lambda root: {"ctp_daily": {"2026-12-24": 852.23, "2026-12-25": 785.8}},
    )
    monkeypatch.setattr(
        "src.account.signal_book.matched_closes",
        lambda book: (_ for _ in ()).throw(AssertionError("有 ctp_daily 时不应退回平仓口径")),
    )
    bot._seed_var_history()
    assert captured["daily"] == {"2026-12-24": 852.23, "2026-12-25": 785.8}
    assert captured["overwrite"] is True


def test_grm_seed_ctp_daily_enables_layer3_var_gate() -> None:
    daily = {
        "2026-11-19": 395.53, "2026-11-23": 290.51, "2026-11-24": 832.38,
        "2026-11-26": -2090.49, "2026-11-30": -1784.72, "2026-12-01": -112.03,
        "2026-12-03": 255.75, "2026-12-04": 420.91, "2026-12-07": 1381.78,
        "2026-12-08": -608.6, "2026-12-09": 1942.24, "2026-12-10": -588.46,
        "2026-12-11": -1725.31, "2026-12-17": -1387.83, "2026-12-18": 1469.61,
        "2026-12-21": 1079.22, "2026-12-22": -2084.81, "2026-12-23": -1021.2,
        "2026-12-24": 852.23, "2026-12-25": 785.8,
    }
    cfg = {
        "risk": {
            "capital": 48_658.78,
            "portfolio": {
                "mode": "enforce",
                "max_heat_pct": 0,
                "max_var_95_pct": 8.0,
                "max_cvar_95_pct": 12.0,
                "var_lookback_days": 60,
                "var_min_samples": 20,
            },
            "contracts": {"lh": {"multiplier": 16}},
        }
    }
    mgr = GlobalRiskManager.from_config(cfg)
    mgr.update_equity(48_658.78)
    added = mgr.seed_daily_pnl_history(daily, overwrite=True)
    assert added == 20
    snap = mgr.snapshot()["portfolio"]
    assert snap["history_days"] == 20
    assert snap["var_95_pct"] == pytest.approx(4.29, abs=0.02)
    assert snap["cvar_95_pct"] == pytest.approx(4.30, abs=0.02)
    # Layer3 限额正式启用（20 天样本达到门槛）且当前风险低于 8%/12% → 放行
    ok, reason = mgr.can_open(
        leg_name="lh2703", symbol="lh2703", side="buy_open", volume=1
    )
    assert ok is True, reason
    # overwrite=False 不重复写；overwrite=True 按权威源覆盖同日
    assert mgr.seed_daily_pnl_history(daily) == 0
    assert mgr.seed_daily_pnl_history({"2026-12-25": -9999.0}, overwrite=True) == 1
    assert dict(mgr._portfolio_state.daily_pnl_history)["2026-12-25"] == pytest.approx(-9999.0)
