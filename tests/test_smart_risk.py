"""智能风控方案：画像、蒙特卡洛生存评估、腿风险估算、方案补丁与回测对比指标。"""

from __future__ import annotations

import copy
import math
from datetime import datetime, timedelta

import pandas as pd
import pytest

from src.risk import smart_risk as sr

CFG = {
    "strategy": {
        "engine": "ema_swing",
        "timeframe": "15",
        "symbols": ["fu2701", "lh2703"],
        "legs": [
            {
                "symbol": "fu2701",
                "engine": "ema_swing",
                "timeframe": "15",
                "trail_timeframe": "15",
                "enabled": True,
                "params": {"ema_swing": {"stop_atr_mult": 2.5}},
                "modules": {},
            },
            {
                "symbol": "lh2703",
                "engine": "ema_swing",
                "timeframe": "15",
                "trail_timeframe": "15",
                "enabled": True,
                "params": {"ema_swing": {"stop_atr_mult": 2.5}},
                "modules": {},
            },
            {
                "symbol": "cu2701",
                "engine": "ema_swing",
                "timeframe": "15",
                "trail_timeframe": "15",
                "enabled": False,
                "params": {},
                "modules": {},
            },
        ],
    },
    "trade": {
        "symbol": "fu2701",
        "volume": 1,
        "ctp": {
            "max_order_volume": 20,
            "ctp_profile": "huatai",
            "ctp_profiles": {"huatai": {"max_order_volume": 20}},
        },
    },
    "risk": {
        "capital": 100_000,
        "risk_per_trade_pct": 5.0,
        "margin_usage_pct": 80.0,
        "sizing_mode": "fixed",
        "min_volume": 1,
        "contracts": {
            "fu": {"multiplier": 10, "margin_rate_pct": 12.0},
            "lh": {"multiplier": 16, "margin_rate_pct": 15.0},
            "cu": {"multiplier": 5, "margin_rate_pct": 10.0},
        },
    },
}


def _bars(base: float, *, amp: float = 4.0, n: int = 90, days: int = 90) -> pd.DataFrame:
    """构造日线：收盘围绕 base 小幅波动，ATR≈amp，日收益足够算相关性。"""
    idx = [datetime(2026, 1, 1) + timedelta(days=i) for i in range(n)]
    close = [base + amp * math.sin(i / 5.0) + i * 0.05 for i in range(n)]
    return pd.DataFrame(
        {
            "open": close,
            "high": [value + amp * 0.2 for value in close],
            "low": [value - amp * 0.2 for value in close],
            "close": close,
            "volume": [100] * n,
        },
        index=pd.DatetimeIndex(idx, name="datetime"),
    )


def _bars_for(scale: float = 1.0, amp: float = 4.0):
    prices = {"fu2701": 3000.0, "lh2703": 15000.0, "cu2701": 70000.0}
    return lambda symbol, _tf: (
        _bars(prices.get(symbol, 1000.0) * scale, amp=amp * scale),
        "",
    )


def _trades() -> list[dict]:
    """20 笔样本：8 胜 12 负，平均盈利 300、平均亏损 100 → 胜率 40%、盈亏比 3。"""
    rows = []
    for index in range(20):
        win = index % 5 in (0, 1)
        pnl = 300.0 if win else -100.0
        rows.append(
            {
                "symbol": "fu2701",
                "net_pnl": pnl,
                "entry_time": f"2026-01-{index + 1:02d} 09:00",
                "exit_time": f"2026-01-{index + 1:02d} 15:00",
                "direction": "long",
            }
        )
    return rows


# ---------- 画像 / 模拟 ----------


def test_profiles_order_and_fallback() -> None:
    profiles = sr.list_profiles()
    assert [p.key for p in profiles] == ["conservative", "balanced", "aggressive"]
    assert sr.get_profile("balanced").label == "平衡"
    assert sr.get_profile("不存在").key == "balanced"
    assert sr.get_profile(None).key == "balanced"
    dd = [p.target_dd_pct for p in profiles]
    assert dd == sorted(dd)
    for prof in profiles:
        assert prof.dd_half_pct < prof.dd_pause_pct < prof.target_dd_pct
        assert prof.soft_risk_pct < prof.hard_risk_pct


def test_simulation_zero_risk_and_reproducible() -> None:
    dd_zero, final_zero = sr.simulate_risk_paths(0.4, 1.8, 0.0, n_paths=50, n_trades=20)
    assert dd_zero.max() == 0.0
    assert final_zero.min() == 1.0
    a = sr.simulate_risk_paths(0.4, 1.8, 0.01, n_paths=100, n_trades=30, seed=7)
    b = sr.simulate_risk_paths(0.4, 1.8, 0.01, n_paths=100, n_trades=30, seed=7)
    assert (a[0] == b[0]).all() and (a[1] == b[1]).all()
    # 风险越大，最大回撤不会更小（同一条随机序列下）。
    dd_small, _ = sr.simulate_risk_paths(0.4, 1.8, 0.005, n_paths=100, n_trades=30, seed=7)
    dd_big, _ = sr.simulate_risk_paths(0.4, 1.8, 0.02, n_paths=100, n_trades=30, seed=7)
    assert dd_big.max() >= dd_small.max()


def test_survival_constraints_hold_for_balanced() -> None:
    prof = sr.get_profile("balanced")
    report = sr.choose_survival_risk_pct(
        prof, 0.40, 1.80, n_paths=500, n_trades=250, seed=42
    )
    assert report.feasible is True
    assert report.max_dd_prob <= prof.max_dd_prob + 1e-12
    assert report.ruin_prob <= prof.max_ruin_prob + 1e-12
    assert 0.05 <= report.risk_pct <= prof.soft_risk_pct
    assert report.expected_log_growth > 0
    assert report.kelly_full_pct > 0
    assert report.kelly_fraction_pct <= prof.hard_risk_pct


def test_negative_edge_has_no_kelly() -> None:
    prof = sr.get_profile("conservative")
    report = sr.evaluate_survival(0.30, 1.0, 0.5, prof, n_paths=300, n_trades=250)
    assert report.kelly_full_pct == 0.0
    assert report.kelly_fraction_pct == 0.0
    assert report.expected_log_growth < 0


# ---------- 腿采集 / 统计 ----------


def test_collect_legs_estimates_risk_and_margin() -> None:
    cfg = copy.deepcopy(CFG)
    legs, returns, notes = sr.collect_legs(
        cfg, equity=100_000, bars_for=_bars_for()
    )
    assert [leg.symbol for leg in legs] == ["fu2701", "lh2703"]  # 停用的 cu2701 不算
    assert notes == []
    assert set(returns) == {"fu2701", "lh2703"}
    for leg in legs:
        assert leg.price > 0
        assert leg.stop_distance > 0
        assert leg.risk_per_lot > 0
        assert leg.margin_per_lot > 0
        assert leg.risk_pct_1lot == pytest.approx(leg.risk_per_lot / 100_000 * 100)
        assert leg.margin_pct_1lot == pytest.approx(leg.margin_per_lot / 100_000 * 100)
        assert leg.bars == 90
    # 生猪乘数/价格更高，1 手风险应大于燃油。
    by_symbol = {leg.symbol: leg for leg in legs}
    assert by_symbol["lh2703"].risk_per_lot > by_symbol["fu2701"].risk_per_lot


def test_collect_legs_marks_missing_bars_without_inventing() -> None:
    cfg = copy.deepcopy(CFG)
    legs, returns, _notes = sr.collect_legs(
        cfg, equity=100_000, bars_for=lambda _s, _tf: (None, "没有缓存")
    )
    assert len(legs) == 2
    assert returns == {}
    for leg in legs:
        assert leg.risk_per_lot == 0
        assert leg.risk_pct_1lot == 0
        assert "没有缓存" in leg.note


def test_stats_from_rows_and_fallback() -> None:
    stats = sr.stats_from_rows(_trades(), "测试回测")
    assert stats is not None
    assert stats.sample_count == 20
    assert stats.win_rate == pytest.approx(0.4)
    assert stats.payoff == pytest.approx(3.0)
    assert stats.assumed is False

    payload = {"trades": _trades(), "performance": {"profit_factor": 99}}
    from_payload = sr.stats_from_backtest_payload(payload)
    assert from_payload is not None and from_payload.payoff == pytest.approx(3.0)

    fallback = sr.resolve_trade_stats(copy.deepcopy(CFG), None)
    assert fallback.assumed is True
    assert fallback.win_rate == sr.FALLBACK_WIN_RATE
    assert fallback.payoff == sr.FALLBACK_PAYOFF

    explicit = sr.resolve_trade_stats(
        copy.deepcopy(CFG), None, backtest_payload=payload
    )
    assert explicit.assumed is False
    assert explicit.sample_count == 20
    assert explicit.source == "本次回测校准"


def test_risk_weights_multi_leg() -> None:
    frame = _bars(3000.0)
    close = frame["close"]
    ret_a = close.pct_change().dropna()
    ret_b = (close * 2).pct_change().dropna()
    weights, note, _notes = sr.risk_weights({"a": ret_a, "b": ret_b})
    assert set(weights) == {"a", "b"}
    assert sum(weights.values()) == pytest.approx(1.0)
    assert "风险平价" in note
    single, note_single, _ = sr.risk_weights({"a": ret_a})
    assert single["a"] == 1.0
    assert "单腿" in note_single


# ---------- 方案 / 补丁 ----------


def test_build_plan_patch_stress_and_apply() -> None:
    cfg = copy.deepcopy(CFG)
    original = copy.deepcopy(cfg)
    plan = sr.build_plan(
        cfg,
        None,
        profile_key="balanced",
        use_ledger=False,
        bars_for=_bars_for(),
        backtest_payload={"trades": _trades()},
        n_paths=400,
        n_trades=250,
    )
    assert cfg == original  # 只读，不改传入配置
    assert plan.profile_label == "平衡"
    assert plan.equity == pytest.approx(100_000)
    assert plan.stats.sample_count == 20
    patch = plan.risk_patch
    assert patch["risk_per_trade_pct"] <= plan.profile.soft_risk_pct
    assert patch["max_trade_risk_pct"] == plan.profile.hard_risk_pct
    assert patch["leg"]["default"]["max_daily_loss"] == pytest.approx(2_000.0)
    assert patch["leg"]["default"]["max_drawdown_pct"] == plan.profile.target_dd_pct
    assert patch["dynamic"]["enabled"] is True
    assert patch["dynamic"]["dd_half_pct"] == plan.profile.dd_half_pct
    assert patch["portfolio"]["mode"] == "enforce"
    assert patch["portfolio"]["max_heat_pct"] >= plan.stress["max_1lot_risk_pct"]
    assert plan.stress["priced_legs"] == 2
    assert plan.stress["one_lot_total_risk"] == pytest.approx(
        round(sum(leg.risk_per_lot for leg in plan.legs), 2), abs=0.01
    )
    assert plan.max_order_volume == 2
    assert any("全腿各 1 手同时止损" in line for line in plan.rationale)

    applied = sr.apply_plan(cfg, plan)
    assert cfg == original  # apply 也返回深拷贝
    assert applied["risk"]["contracts"] == original["risk"]["contracts"]  # 保留合约表
    assert applied["risk"]["risk_per_trade_pct"] == patch["risk_per_trade_pct"]
    assert applied["risk"]["portfolio"]["max_heat_pct"] == patch["portfolio"]["max_heat_pct"]
    assert applied["trade"]["ctp"]["max_order_volume"] == 2
    assert applied["trade"]["ctp"]["ctp_profiles"]["huatai"]["max_order_volume"] == 2


def test_build_plan_raises_risk_for_one_lot() -> None:
    cfg = copy.deepcopy(CFG)
    cfg["risk"]["capital"] = 10_000
    plan = sr.build_plan(
        cfg,
        None,
        profile_key="conservative",
        use_ledger=False,
        bars_for=_bars_for(),
        backtest_payload={"trades": _trades()},
        n_paths=300,
        n_trades=250,
    )
    max_1lot = max(leg.risk_pct_1lot for leg in plan.legs)
    assert max_1lot > plan.profile.soft_risk_pct  # 小账户 1 手就超过软上限
    assert plan.risk_patch["risk_per_trade_pct"] >= max_1lot - 1e-9
    assert plan.risk_patch["risk_per_trade_pct"] <= plan.profile.hard_risk_pct + 1e-9
    assert any("至少能开 1 手" in line for line in plan.rationale)


def test_build_plan_warns_when_one_lot_exceeds_hard_cap() -> None:
    cfg = copy.deepcopy(CFG)
    cfg["risk"]["capital"] = 2_000
    plan = sr.build_plan(
        cfg,
        None,
        profile_key="conservative",
        use_ledger=False,
        bars_for=_bars_for(),
        backtest_payload={"trades": _trades()},
        n_paths=300,
        n_trades=250,
    )
    assert plan.risk_patch["risk_per_trade_pct"] == pytest.approx(plan.profile.hard_risk_pct)
    assert any("硬上限" in item and "开不出来" in item for item in plan.warnings)


def test_build_plan_requires_positive_equity() -> None:
    cfg = copy.deepcopy(CFG)
    cfg["risk"]["capital"] = 0
    with pytest.raises(ValueError):
        sr.build_plan(cfg, None, use_ledger=False, bars_for=_bars_for())


def test_build_plan_assumed_stats_warns() -> None:
    cfg = copy.deepcopy(CFG)
    plan = sr.build_plan(
        cfg,
        None,
        profile_key="balanced",
        use_ledger=False,
        bars_for=_bars_for(),
        n_paths=200,
        n_trades=100,
    )
    assert plan.stats.assumed is True
    assert any("占位" in item for item in plan.warnings)
    text = sr.summary_text(plan)
    assert "智能风控·平衡" in text
    assert "无样本" in text


def test_compare_metrics_and_text() -> None:
    from types import SimpleNamespace

    from src.backtest.smart_compare import comparison_text, extract_metrics

    base = SimpleNamespace(
        performance=SimpleNamespace(
            trades=10,
            net_pnl=1000.0,
            max_drawdown=500.0,
            max_drawdown_pct=0.05,
            win_rate=0.4,
            payoff=1.8,
            profit_factor=1.2,
        ),
        equity=[100_000.0, 101_000.0],
        rejected=[1, 2],
    )
    smart = SimpleNamespace(
        performance=SimpleNamespace(
            trades=8,
            net_pnl=800.0,
            max_drawdown=200.0,
            max_drawdown_pct=0.02,
            win_rate=0.5,
            payoff=2.0,
            profit_factor=1.6,
        ),
        equity=[100_000.0, 100_800.0],
        rejected=[1],
    )
    base_m = extract_metrics(base)
    smart_m = extract_metrics(smart)
    assert base_m["trades"] == 10
    assert base_m["calmar"] == pytest.approx(2.0)
    assert base_m["final_equity"] == 101_000.0
    assert smart_m["rejected"] == 1

    cfg = copy.deepcopy(CFG)
    plan = sr.build_plan(
        cfg,
        None,
        use_ledger=False,
        bars_for=_bars_for(),
        backtest_payload={"trades": _trades()},
        n_paths=200,
        n_trades=100,
    )
    text = comparison_text(
        {
            "symbol": "fu2701",
            "start_date": "2026-01-01",
            "end_date": "2026-06-01",
            "engine": "ema_swing",
            "profile_label": plan.profile_label,
            "plan": plan,
            "baseline": base_m,
            "smart": smart_m,
        }
    )
    assert "智能风控回测对比（平衡档）" in text
    assert "最大回撤%" in text
    assert "智能方案：每笔风险" in text


def test_compare_smart_runs_baseline_then_smart(monkeypatch, tmp_path) -> None:
    from types import SimpleNamespace

    from src.backtest import rollover, smart_compare

    captured: list[dict] = []

    def fake_dispatch(cfg, **_kwargs):
        captured.append(copy.deepcopy(cfg))
        perf = SimpleNamespace(
            trades=3,
            net_pnl=120.0,
            max_drawdown=40.0,
            max_drawdown_pct=0.02,
            win_rate=0.5,
            payoff=1.5,
            profit_factor=1.3,
        )
        return SimpleNamespace(
            performance=perf, equity=[100_000.0, 100_120.0], rejected=[]
        )

    monkeypatch.setattr(rollover, "dispatch_backtest", fake_dispatch)
    cfg = copy.deepcopy(CFG)
    result = smart_compare.compare_smart(
        cfg,
        symbol="fu2701",
        start_date="2026-01-01",
        end_date="2026-02-01",
        engine="ema_swing",
        profile_key="conservative",
        root=tmp_path,
        n_paths=200,
        n_trades=100,
    )
    assert (tmp_path / "data" / "smart_compare_last.json").exists()
    assert len(captured) == 2
    assert captured[0]["risk"]["risk_per_trade_pct"] == pytest.approx(5.0)
    plan = result["plan"]
    assert captured[1]["risk"]["risk_per_trade_pct"] == pytest.approx(
        plan.risk_patch["risk_per_trade_pct"]
    )
    assert captured[1]["risk"]["portfolio"]["mode"] == "enforce"
    assert result["baseline"]["net_pnl"] == 120.0
    assert result["smart"]["trades"] == 3
    assert cfg["risk"]["risk_per_trade_pct"] == pytest.approx(5.0)  # 原 cfg 不被改


def test_plan_patch_integrates_budget_sector_and_var() -> None:
    cfg = copy.deepcopy(CFG)
    cfg["risk"]["symbol"] = {"max_sector_concentration_pct": 320.0}
    plan = sr.build_plan(
        cfg,
        None,
        profile_key="balanced",
        use_ledger=False,
        bars_for=_bars_for(),
        backtest_payload={"trades": _trades()},
        n_paths=300,
        n_trades=250,
    )
    patch = plan.risk_patch
    assert patch["symbol"]["max_sector_concentration_pct"] == pytest.approx(320.0)
    assert patch["portfolio"]["max_var_95_pct"] == pytest.approx(plan.profile.var_95_pct)
    assert patch["portfolio"]["max_cvar_95_pct"] == pytest.approx(plan.profile.cvar_95_pct)
    assert patch["budget"]["enabled"] is True
    assert patch["budget"]["target_vol_pct"] == pytest.approx(plan.profile.target_vol_pct)
    assert patch["budget"]["review_dd_pct"] == pytest.approx(plan.profile.target_dd_pct)
    applied = sr.apply_plan(cfg, plan)
    assert applied["risk"]["budget"]["enabled"] is True
    assert applied["risk"]["symbol"]["max_sector_concentration_pct"] == pytest.approx(320.0)
