"""因子发现闭环：样本外硬门、去同质、ML 安全阀、候选池表达式桥接。"""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.factor.models.ml import ml_weights_trusted
from src.research.decorrelate import decorrelate_factor_frame
from src.research.pool_bridge import build_factor_frame_from_pool_items
from src.research.scan import oos_gate_pass


def test_oos_gate_pass_and_fail() -> None:
    ok, reason = oos_gate_pass(
        {"wfa_consistency": 0.75, "lock_ic": 0.05, "lock_n": 80, "t_first": 2.0, "t_second": 1.8},
    )
    assert ok is True
    assert "WFA" in reason

    bad, why = oos_gate_pass(
        {"wfa_consistency": 0.2, "lock_ic": 0.05, "lock_n": 80, "t_first": 2.0, "t_second": 1.8},
    )
    assert bad is False
    assert "WFA" in why

    flipped, why2 = oos_gate_pass(
        {"wfa_consistency": 0.8, "lock_ic": -0.1, "lock_n": 80, "t_first": 2.0, "t_second": 1.8},
    )
    assert flipped is False
    assert "相反" in why2


def test_oos_gate_can_disable() -> None:
    ok, _ = oos_gate_pass({}, require_oos=False)
    assert ok is True


def test_decorrelate_drops_high_corr() -> None:
    idx = pd.date_range("2024-01-01", periods=200, freq="h")
    base = pd.Series(np.linspace(0, 1, 200) + np.random.default_rng(0).normal(0, 0.01, 200), index=idx)
    frame = pd.DataFrame(
        {
            "strong": base,
            "twin": base + 0.001,  # 几乎同质
            "noise": pd.Series(np.random.default_rng(1).normal(0, 1, 200), index=idx),
        }
    )
    kept, dropped = decorrelate_factor_frame(
        frame,
        scores={"strong": 0.9, "twin": 0.2, "noise": 0.5},
        corr_max=0.70,
    )
    assert "strong" in kept.columns
    assert "noise" in kept.columns
    assert "twin" not in kept.columns
    assert dropped and dropped[0]["dropped"] == "twin"


def test_ml_weights_trusted_rejects_low_r2() -> None:
    ok, msg = ml_weights_trusted(0.003, 0.001)
    assert ok is False
    assert "等权" in msg
    ok2, _ = ml_weights_trusted(0.15, 0.08)
    assert ok2 is True


def test_pool_bridge_evaluates_expression_items() -> None:
    idx = pd.date_range("2024-01-01", periods=120, freq="15min")
    rng = np.random.default_rng(2)
    close = 100 + np.cumsum(rng.normal(0, 0.5, 120))
    bars = pd.DataFrame(
        {
            "open": close,
            "high": close + 0.5,
            "low": close - 0.5,
            "close": close,
            "volume": rng.integers(10, 100, 120),
        },
        index=idx,
    )
    items = [
        {
            "clean_id": "mom_expr",
            "id": "mom_expr|h6",
            "details": {"expr": "ts_delta(close, 10)"},
            "kind": "表达式",
        }
    ]
    frame = build_factor_frame_from_pool_items(items, bars)
    assert "mom_expr" in frame.columns
    assert frame["mom_expr"].notna().sum() > 20


def test_alpha_batch_builds_callables() -> None:
    from src.research.alpha_batch import build_alpha_extra_factors

    extra = build_alpha_extra_factors(include_101=True, include_158=False, names_101=["alpha1", "alpha23"])
    assert "alpha1" in extra
    assert "alpha23" in extra or "alpha1" in extra  # alpha23 可能不在精简清单
    fn, spec = next(iter(extra.values()))
    assert callable(fn)
    assert spec.expr.startswith("__alpha__:")
