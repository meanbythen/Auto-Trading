"""P1 风控：账户级风险预算（波动目标/逆波动/回撤阶梯）、智能方案版本化记录。"""

from __future__ import annotations

import copy
import json

import pandas as pd
import pytest

from src.kernel.risk_chain import TradeIntent, _budget
from src.risk.kelly import plan_from_config
from src.risk.risk_budget import RiskBudget, compute_budget
from src.scheduler.risk_orchestrator import RiskOrchestratorMixin


def _base_cfg(**budget_overrides) -> dict:
    budget = {
        "enabled": True,
        "target_vol_pct": 15.0,
        "min_risk_pct": 1.0,
        "vol_scale_floor": 0.25,
        "review_dd_pct": 25.0,
        "corr_effective_n_min": 1.5,
    }
    budget.update(budget_overrides)
    return {
        "risk": {
            "risk_per_trade_pct": 3.5,
            "budget": budget,
            "dynamic": {"enabled": True, "dd_half_pct": 8.0, "dd_pause_pct": 15.0},
        },
        "trade": {
            "volume": 1,
            "ctp": {"max_order_volume": 1, "ctp_profiles": {}},
        },
        "strategy": {
            "legs": [
                {"symbol": "lh2703", "enabled": True},
                {"symbol": "fu2703", "enabled": True},
            ]
        },
    }


def _returns(low_vol: float = 0.01, high_vol: float = 0.03, corr: float = 0.0) -> dict:
    """两条零均值日收益序列：A 低波动、B 高波动，corr 控制相关性。"""
    n = 120
    a = pd.Series([low_vol if i % 2 == 0 else -low_vol for i in range(n)])
    # 与 A 的交替节奏错开（周期 11），默认近似不相关
    b_raw = pd.Series([high_vol if ((i * 7) % 11) < 5 else -high_vol for i in range(n)])
    b = corr * a * (high_vol / low_vol) + (1 - abs(corr)) * b_raw
    idx = pd.date_range("2026-01-01", periods=n, freq="D")
    return {"lh2703": pd.Series(a.to_numpy(), index=idx), "fu2703": pd.Series(b.to_numpy(), index=idx)}


def test_budget_disabled_by_default() -> None:
    cfg = {"risk": {"risk_per_trade_pct": 3.5}}
    budget = compute_budget(cfg, None, returns={})
    assert budget.enabled is False
    assert budget.effective_risk_pct == pytest.approx(3.5)
    assert budget.stage == 0 and budget.paused is False
    assert budget.max_concurrent_legs is None


def test_budget_vol_target_and_inverse_vol_allocation() -> None:
    cfg = _base_cfg()
    budget = compute_budget(
        cfg,
        None,
        returns=_returns(low_vol=0.01, high_vol=0.03, corr=0.0),
        equity=100_000.0,
        peak=100_000.0,
    )
    assert budget.enabled is True
    assert budget.annual_vol_pct > 15.0
    assert budget.vol_scale < 1.0
    assert budget.corr_scale == pytest.approx(1.0)
    # 低波动腿相对预算更高，高波动腿被压低；都只降不升
    low = budget.leg_risk_pct["lh2703"]
    high = budget.leg_risk_pct["fu2703"]
    assert 3.5 >= low > high >= 1.0
    assert budget.effective_risk_pct <= 3.5
    # 逆波动权重：低波动腿权重更高，和为 1
    assert budget.weights["lh2703"] > budget.weights["fu2703"]
    assert sum(budget.weights.values()) == pytest.approx(1.0)


def test_budget_high_correlation_scales_down() -> None:
    cfg = _base_cfg(target_vol_pct=500.0)  # 关掉波动目标，只看相关性
    independent = compute_budget(
        cfg, None, returns=_returns(corr=0.0), equity=100_000.0, peak=100_000.0
    )
    correlated = compute_budget(
        cfg, None, returns=_returns(corr=0.95), equity=100_000.0, peak=100_000.0
    )
    assert independent.corr_scale == pytest.approx(1.0)
    assert correlated.effective_n < 1.5
    assert correlated.corr_scale < 1.0
    assert correlated.effective_risk_pct < independent.effective_risk_pct


def test_budget_drawdown_ladder_single_lot_and_multi_lot() -> None:
    cfg = _base_cfg(target_vol_pct=500.0)
    # 回撤 10% → 1 手账户限制同时只持 1 条腿
    stage1 = compute_budget(
        cfg, None, returns={}, equity=90_000.0, peak=100_000.0
    )
    assert stage1.stage == 1
    assert stage1.paused is False
    assert stage1.max_concurrent_legs == 1
    assert stage1.single_lot_account is True

    # 多手账户：减半档不限制腿数（手数减半由 dynamic 管）
    multi = copy.deepcopy(cfg)
    multi["trade"]["volume"] = 3
    multi["trade"]["ctp"]["max_order_volume"] = 20
    stage1_multi = compute_budget(
        multi, None, returns={}, equity=90_000.0, peak=100_000.0
    )
    assert stage1_multi.single_lot_account is False
    assert stage1_multi.max_concurrent_legs is None

    # 回撤 16% → 暂停开新仓
    stage2 = compute_budget(
        cfg, None, returns={}, equity=84_000.0, peak=100_000.0
    )
    assert stage2.stage == 2 and stage2.paused is True
    assert stage2.max_concurrent_legs == 0
    assert "停手线" in stage2.pause_reason

    # 回撤 30% → 人工复核
    stage3 = compute_budget(
        cfg, None, returns={}, equity=70_000.0, peak=100_000.0
    )
    assert stage3.stage == 3 and stage3.paused is True
    assert stage3.manual_review is True
    assert "人工复核" in stage3.pause_reason


def test_budget_ledger_error_fail_closed(tmp_path, monkeypatch) -> None:
    import src.risk.dynamic as dynamic

    monkeypatch.setattr(
        dynamic,
        "live_equity_and_peak_or_error",
        lambda _root: (None, None, "读取账本权益失败: boom"),
    )
    budget = compute_budget(_base_cfg(), tmp_path, returns={})
    assert budget.paused is True
    assert budget.manual_review is True
    assert "读取账本权益失败" in budget.pause_reason


def test_budget_gate_blocks_paused_and_concurrent_legs() -> None:
    class _Risk:
        positions = {}

    risk = _Risk()
    open_lh = TradeIntent(symbol="lh2703", side="buy_open", volume=1)
    close_lh = TradeIntent(symbol="lh2703", side="close", volume=1)

    risk.risk_budget = {
        "enabled": True,
        "paused": True,
        "pause_reason": "账户回撤15%已达停手线，暂停开新仓",
        "max_concurrent_legs": 0,
    }
    blocked = _budget(open_lh, risk)
    assert blocked is not None and blocked.ok is False
    assert blocked.code == "risk_budget"
    assert _budget(close_lh, risk) is None  # 平仓放行

    risk.risk_budget = {
        "enabled": True,
        "paused": False,
        "max_concurrent_legs": 1,
    }
    risk.positions = {"fu2703": 1}
    blocked_other = _budget(open_lh, risk)
    assert blocked_other is not None and blocked_other.ok is False
    assert "同时持有1条腿" in blocked_other.reason
    # 同一腿加仓不算新腿；空仓时可以开第一条腿
    assert _budget(TradeIntent(symbol="fu2703", side="buy_open", volume=1), risk) is None
    risk.positions = {}
    assert _budget(open_lh, risk) is None


def test_refresh_risk_budget_updates_sizers_and_gate_state(monkeypatch) -> None:
    fake = RiskBudget(
        enabled=True,
        base_risk_pct=3.5,
        min_risk_pct=1.0,
        effective_risk_pct=2.5,
        vol_scale=0.8,
        corr_scale=1.0,
        annual_vol_pct=37.5,
        target_vol_pct=30.0,
        effective_n=2.0,
        drawdown_pct=10.0,
        stage=1,
        paused=False,
        manual_review=False,
        max_concurrent_legs=1,
        single_lot_account=True,
        leg_risk_pct={"lh2703": 3.5, "fu2703": 2.17},
        weights={"lh2703": 0.69, "fu2703": 0.31},
        notes=["测试预算"],
        generated_at="2026-12-27 18:00:00",
    )
    monkeypatch.setattr(
        "src.risk.risk_budget.compute_budget", lambda _cfg, _root: fake
    )

    class _Sizer:
        def __init__(self, risk_pct: float) -> None:
            self.risk_pct = risk_pct

    class _Risk:
        positions = {}

    class _Host:
        pass

    host = _Host()
    host.cfg = {"risk": {"risk_per_trade_pct": 3.5}}
    host.root = None
    host._sizers = {"lh2703": _Sizer(3.5), "fu2703": _Sizer(3.5)}
    host.sizer = host._sizers["lh2703"]
    host.risk = _Risk()
    events: list[tuple] = []
    host._record_event = lambda kind, **kwargs: events.append((kind, kwargs))

    RiskOrchestratorMixin._refresh_risk_budget(host)

    assert host._sizers["lh2703"].risk_pct == pytest.approx(3.5)
    assert host._sizers["fu2703"].risk_pct == pytest.approx(2.17)
    state = host.risk.risk_budget
    assert state["enabled"] is True
    assert state["max_concurrent_legs"] == 1
    assert state["effective_risk_pct"] == pytest.approx(2.5)
    assert events and events[0][0] == "risk_budget"

    # 关闭预算后恢复基准风险%
    monkeypatch.setattr(
        "src.risk.risk_budget.compute_budget",
        lambda _cfg, _root: RiskBudget(
            enabled=False,
            base_risk_pct=3.5,
            min_risk_pct=1.0,
            effective_risk_pct=3.5,
            vol_scale=1.0,
            corr_scale=1.0,
            annual_vol_pct=0.0,
            target_vol_pct=30.0,
            effective_n=0.0,
            drawdown_pct=0.0,
            stage=0,
            paused=False,
            manual_review=False,
            max_concurrent_legs=None,
            single_lot_account=True,
            leg_risk_pct={},
            weights={},
            notes=[],
            generated_at="2026-12-27 18:01:00",
        ),
    )
    RiskOrchestratorMixin._refresh_risk_budget(host)
    assert host._sizers["fu2703"].risk_pct == pytest.approx(3.5)
    assert host.risk.risk_budget["enabled"] is False


def test_kelly_enabled_without_samples_falls_back_to_fixed() -> None:
    cfg = {
        "risk": {
            "risk_per_trade_pct": 3.5,
            "kelly": {
                "enabled": True,
                "auto_from_ledger": True,
                "fraction": 0.25,
                "max_f_pct": 3.5,
                "min_samples": 30,
                "window": 50,
                "match": "product",
            },
        }
    }
    plan = plan_from_config(cfg, symbol="fu2703", closed_rows=[])
    assert plan.ok is True
    assert plan.source == "fixed_fallback"
    assert plan.risk_pct == pytest.approx(3.5)


def _low_edge_kelly_rows() -> list[dict]:
    # 50 笔：9 胜(+500)/41 负(-100)，胜率18%、盈亏比5.0
    # 全凯利1.6%，四分之一0.4%（原来会压到开不起1手）
    return [{"symbol": "lh2505", "net_pnl": 500.0} for _ in range(9)] + [
        {"symbol": "lh2505", "net_pnl": -100.0} for _ in range(41)
    ]


def test_kelly_risk_floor_prevents_tiny_budget() -> None:
    cfg = {
        "risk": {
            "risk_per_trade_pct": 3.5,
            "kelly": {
                "enabled": True,
                "auto_from_ledger": True,
                "fraction": 0.25,
                "max_f_pct": 3.5,
                "min_risk_pct": 2.0,
                "min_samples": 30,
                "window": 50,
                "match": "product",
            },
        }
    }
    plan = plan_from_config(cfg, symbol="lh2703", closed_rows=_low_edge_kelly_rows())
    assert plan.ok is True
    assert plan.risk_pct == pytest.approx(2.0)
    assert "下限2%" in plan.reason


def test_kelly_min_lot_allows_one_lot_within_max_trade_risk() -> None:
    from src.risk.sizing import PositionSizer

    cfg = {
        "trade": {"volume": 1},
        "backtest": {"slippage_ticks": 0},
        "risk": {
            "capital": 48_658.0,
            "risk_per_trade_pct": 3.5,
            "max_trade_risk_pct": 4.0,
            "min_volume": 1,
            "sizing_mode": "risk_pct",
            "ignore_margin_cap": True,
            "contracts": {"lh": {"multiplier": 16}},
            "kelly": {
                "enabled": True,
                "auto_from_ledger": True,
                "fraction": 0.25,
                "max_f_pct": 3.5,
                "min_risk_pct": 2.0,
                "min_samples": 30,
                "window": 50,
                "match": "product",
            },
        },
    }
    sizer = PositionSizer(cfg)
    rows = _low_edge_kelly_rows()
    # 止损距100点×16=1600元：2%预算只有973元，不够1手；但1600 < 4%上限1946，按最小1手开
    res = sizer.calc_open("lh2703", 8535.0, 8435.0, kelly_rows=rows)
    assert res.volume == 1
    assert "按最小1手开仓" in res.reason
    # 止损距200点×16=3200元 > 4%上限1946，仍不开
    res2 = sizer.calc_open("lh2703", 8535.0, 8335.0, kelly_rows=rows)
    assert res2.volume == 0


def test_smart_risk_weights_prefer_low_vol_leg() -> None:
    from src.risk import smart_risk as sr

    returns = _returns(low_vol=0.01, high_vol=0.03, corr=0.0)
    weights, note, _notes = sr.risk_weights(returns)
    assert weights["lh2703"] > weights["fu2703"]
    assert sum(weights.values()) == pytest.approx(1.0)
    assert "逆波动" in note


def test_smart_plan_record_roundtrip(tmp_path) -> None:
    from src.risk import smart_risk as sr
    from tests.test_smart_risk import CFG, _bars_for, _trades

    cfg = copy.deepcopy(CFG)
    plan = sr.build_plan(
        cfg,
        None,
        profile_key="conservative",
        use_ledger=False,
        bars_for=_bars_for(),
        backtest_payload={"trades": _trades()},
        n_paths=200,
        n_trades=100,
    )
    assert sr.load_plan_record(tmp_path) is None
    path = sr.save_plan_record(tmp_path, plan, applied=True)
    assert path.exists() and path.name == "smart_risk_plan.json"
    record = sr.load_plan_record(tmp_path)
    assert record is not None
    assert record["profile_key"] == "conservative"
    assert record["applied"] is True
    assert record["risk_patch"]["risk_per_trade_pct"] == pytest.approx(
        plan.risk_patch["risk_per_trade_pct"]
    )
    assert record["stats"]["sample_count"] == 20
    assert record["survival"]["risk_pct"] == pytest.approx(plan.survival.risk_pct)
    assert record["legs"] and record["legs"][0]["symbol"] == "fu2701"


def test_comparison_record_saved(tmp_path) -> None:
    from types import SimpleNamespace

    from src.backtest.smart_compare import (
        comparison_record,
        save_comparison_record,
    )

    payload = {
        "symbol": "fu2701",
        "start_date": "2026-01-01",
        "end_date": "2026-02-01",
        "engine": "ema_swing",
        "profile_key": "balanced",
        "profile_label": "平衡",
        "baseline": {"net_pnl": 100.0, "trades": 2},
        "smart": {"net_pnl": 80.0, "trades": 1},
        "plan": SimpleNamespace(
            profile_key="balanced",
            profile_label="平衡",
            generated_at="2026-12-27 18:00:00",
            risk_patch={"risk_per_trade_pct": 1.0},
            max_order_volume=2,
            survival=SimpleNamespace(
                risk_pct=1.0,
                target_dd_pct=25.0,
                max_dd_prob=0.04,
                ruin_prob=0.001,
                median_growth=1.5,
                p05_growth=0.8,
                feasible=True,
            ),
            stress={"heat_pct": 6.0},
            warnings=["w"],
        ),
    }
    record = comparison_record(payload)
    assert record["version"] == 1
    assert record["smart"]["net_pnl"] == 80.0
    assert record["plan"]["risk_patch"]["risk_per_trade_pct"] == 1.0
    path = save_comparison_record(tmp_path, payload)
    assert path.exists() and path.name == "smart_compare_last.json"
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["profile_key"] == "balanced"
    assert saved["baseline"]["trades"] == 2


def test_layer3_var_waits_for_min_samples() -> None:
    """Layer 3 VaR/CVaR 至少积累 var_min_samples 天历史才启用，避免短样本误拦。"""
    from src.risk.portfolio_risk import (
        PortfolioRiskPolicy,
        PortfolioRiskState,
        evaluate_open,
    )

    policy = PortfolioRiskPolicy(max_var_95_pct=0.1, max_cvar_95_pct=0.2)
    short = PortfolioRiskState(
        equity=100_000.0,
        daily_pnl_history=[(f"d{i}", -500.0 if i % 2 else 200.0) for i in range(10)],
    )
    ok_short, _ = evaluate_open(policy, short)
    assert ok_short is True

    enough = PortfolioRiskState(
        equity=100_000.0,
        daily_pnl_history=[(f"d{i}", -500.0 if i % 2 else 200.0) for i in range(25)],
    )
    ok_long, reason = evaluate_open(policy, enough)
    assert ok_long is False
    assert "VaR" in reason
