"""Layer 2 板块集中度与 Layer 3 敞口统一按合约价值（乘数 × 最新价）计算。"""

from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest

from src.risk.global_manager import GlobalRiskManager
from src.risk.symbol_risk import (
    PositionSnapshot,
    SymbolRiskPolicy,
    SymbolRiskState,
    evaluate_open,
    product_key,
    refresh_positions,
)
from src.scheduler.risk_orchestrator import RiskOrchestratorMixin


def test_product_key_and_refresh_positions_value() -> None:
    assert product_key("lh2703") == "lh"
    assert product_key("IF2601") == "if"
    assert product_key("rb2601C3500") == "rb"

    state = refresh_positions(
        SymbolRiskState(),
        {
            "lh2703": PositionSnapshot("lh2703", long_lots=2),
            "fu2703": PositionSnapshot("fu2703", long_lots=1),
        },
        equity=48_658.78,
        policy=SymbolRiskPolicy(),
        value_proxy_per_lot={"lh2703": 136_560.0, "fu2703": 36_240.0},
    )
    assert state.sector_gross == {"agri": 2, "chemical": 1}
    assert state.sector_value == {"agri": 273_120.0, "chemical": 36_240.0}


def test_sector_concentration_uses_value_proxy() -> None:
    policy = SymbolRiskPolicy(max_sector_concentration_pct=320.0)
    state = SymbolRiskState(
        positions={"lh2703": PositionSnapshot("lh2703", long_lots=1)},
        equity=48_658.78,
        sector_gross={"agri": 1},
        sector_value={"agri": 136_560.0},
    )
    proxy = {"lh2703": 136_560.0, "c2701": 25_000.0, "fu2703": 36_240.0}
    # lh 1 手 136,560 + c 1 手 25,000 = 161,560 / 48,658.78 = 332.0% > 320% → 拦
    ok, reason = evaluate_open(
        policy,
        state,
        symbol="c2701",
        side="buy_open",
        volume=1,
        multiplier={"lh": 16.0, "c": 10.0, "fu": 10.0},
        value_proxy_per_lot=proxy,
    )
    assert ok is False
    assert "板块[agri]" in reason and "332.0%" in reason
    assert "价值 161560 元" in reason

    # 化工板块只有 fu 1 手 36,240 / 48,658.78 = 74.5% < 320% → 放行
    ok2, _ = evaluate_open(
        policy,
        state,
        symbol="fu2703",
        side="buy_open",
        volume=1,
        multiplier={"lh": 16.0, "c": 10.0, "fu": 10.0},
        value_proxy_per_lot=proxy,
    )
    assert ok2 is True


def test_grm_update_price_enables_sector_limit() -> None:
    cfg = {
        "risk": {
            "capital": 48_658.78,
            "symbol": {
                "max_net_exposure_per_symbol": 1,
                "max_gross_exposure_per_symbol": 1,
                "max_sector_concentration_pct": 320.0,
            },
            "portfolio": {"mode": "off"},
            "contracts": {
                "lh": {"multiplier": 16},
                "c": {"multiplier": 10},
                "fu": {"multiplier": 10},
            },
        }
    }
    mgr = GlobalRiskManager.from_config(cfg)
    mgr.update_equity(48_658.78)
    mgr.update_prices({"lh2703": 8535.0, "c2701": 2500.0, "fu2703": 3624.0})
    # 配置按品种键 lh 写乘数，完整合约 lh2703 的最新价能算出每手价值 proxy
    assert mgr.config.multiplier["lh"] == pytest.approx(16.0)
    assert mgr.config.value_proxy_per_lot["lh2703"] == pytest.approx(136_560.0)
    assert mgr.config.value_proxy_per_lot["c2701"] == pytest.approx(25_000.0)

    mgr.update_leg_positions(
        "lh2703", {"lh2703": PositionSnapshot("lh2703", long_lots=1)}
    )
    snap = mgr.snapshot()
    assert snap["sector_gross"] == {"agri": 1}
    assert snap["sector_value"]["agri"] == pytest.approx(136_560.0)

    # 同板块（农产品）再开 c 1 手：332% > 320% → Layer2 拦
    ok_c, reason_c = mgr.can_open(
        leg_name="c2701", symbol="c2701", side="buy_open", volume=1
    )
    assert ok_c is False
    assert "[Layer2]" in reason_c and "板块[agri]" in reason_c
    # 不同板块 fu 1 手：74.5% < 320% → 放行（Layer3 关闭）
    ok_fu, reason_fu = mgr.can_open(
        leg_name="fu2703", symbol="fu2703", side="buy_open", volume=1
    )
    assert ok_fu is True, reason_fu
    # 同品种再开 lh 1 手：净敞口 2 > 1 → Layer2 单品种限额拦
    ok_lh, reason_lh = mgr.can_open(
        leg_name="lh2703", symbol="lh2703", side="buy_open", volume=1
    )
    assert ok_lh is False and "净敞口" in reason_lh


def test_runner_seed_global_risk_prices(monkeypatch, tmp_path) -> None:
    captured: dict[str, float] = {}

    class _Mgr:
        def update_prices(self, prices):
            captured.update(prices)
            return len(prices)

    host = SimpleNamespace(
        cfg={
            "strategy": {
                "engine": "ema_swing",
                "timeframe": "15",
                "legs": [
                    {"symbol": "lh2703", "engine": "ema_swing", "timeframe": "15"},
                    {"symbol": "fu2703", "engine": "ema_swing", "timeframe": "15"},
                ],
            }
        },
        root=tmp_path,
        global_risk=_Mgr(),
    )

    def _fake_bars(root, symbol, timeframe):
        return pd.DataFrame({"close": [8500.0, 8535.0] if symbol == "lh2703" else [3600.0, 3624.0]}), ""

    monkeypatch.setattr("src.risk.risk_cash.load_cached_bars", _fake_bars)
    updated = RiskOrchestratorMixin._seed_global_risk_prices(host)
    assert updated == 2
    assert captured == {"lh2703": 8535.0, "fu2703": 3624.0}


def test_sector_fallback_covers_misclassified_products() -> None:
    from src.risk.symbol_risk import infer_sector

    expected = {
        "br2601": "chemical", "bu2701": "chemical", "pf2601": "chemical",
        "pl2601": "chemical", "pr2601": "chemical", "bz2601": "chemical",
        "sp2601": "agri", "op2601": "agri", "fb2601": "agri", "bb2601": "agri",
        "lg2601": "agri", "jd2601": "agri", "jr2601": "agri", "lr2601": "agri",
        "pm2601": "agri", "ri2601": "agri", "wh2601": "agri", "sr2601": "agri",
        "rr2601": "agri", "rm2601": "agri", "sf2601": "black", "sm2601": "black",
        "fg2601": "black", "sa2601": "black", "zc2601": "black", "si2601": "nonfer",
        "lc2601": "nonfer", "ps2601": "nonfer", "pt2601": "metal", "pd2601": "metal",
        "ao2601": "nonfer", "ad2601": "nonfer", "ec2601": "shipping",
        "io2601": "equity", "ho2601": "equity", "mo2601": "equity",
    }
    for symbol, sector in expected.items():
        assert infer_sector(symbol) == sector, symbol


def test_contracts_sector_reaches_global_manager() -> None:
    cfg = {
        "risk": {
            "capital": 100_000.0,
            "contracts": {
                "lh": {"multiplier": 16, "sector": "agri"},
                "br": {"multiplier": 5, "sector": "chemical"},
            },
            "symbol": {"sector_overrides": {"lh": "custom"}},
        }
    }
    mgr = GlobalRiskManager.from_config(cfg)
    policy = mgr.config.symbol_policy
    assert policy.sector_of("br2601") == "chemical"
    # 显式 sector_overrides 优先于 contracts[*].sector
    assert policy.sector_of("lh2703") == "custom"
