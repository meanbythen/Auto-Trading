"""三层全局组合风控单元测试.

覆盖：
  Layer 1 腿级: LegRiskPolicy / LegRiskState / evaluate_open / evaluate_close /
                record_open / record_fill / trigger_cool_down / clear_cool_down / reset_daily
  Layer 2 品种级: SymbolRiskPolicy / SymbolRiskState / PositionSnapshot / infer_sector /
                  evaluate_open / refresh_positions / record_position_change / net_exposure_pct
  Layer 3 组合级: PortfolioRiskPolicy / PortfolioRiskState / historical_var_cvar /
                  evaluate_open / refresh_portfolio_state
  GlobalRiskManager: can_open 三层串联 / on_fill / snapshot

设计风格：每个函数独立测，不依赖外部配置文件，pytest fixture 提供默认 Policy。
"""

from __future__ import annotations

import time
from copy import deepcopy
from typing import Any

import pytest

# ─── Layer 1 ────────────────────────────────────────────────────────────────
from src.risk.leg_risk import (
    LegRiskPolicy,
    LegRiskState,
    clear_cool_down,
    evaluate_close as leg_evaluate_close,
    evaluate_open as leg_evaluate_open,
    record_fill,
    record_open,
    reset_daily,
    trigger_cool_down,
)
# ─── Layer 2 ────────────────────────────────────────────────────────────────
from src.risk.symbol_risk import (
    PositionSnapshot,
    SymbolRiskPolicy,
    SymbolRiskState,
    evaluate_open as sym_evaluate_open,
    evaluate_close as sym_evaluate_close,
    infer_sector,
    net_exposure_pct,
    record_position_change,
    refresh_positions,
    total_gross_exposure,
    total_net_exposure,
)
# ─── Layer 3 ────────────────────────────────────────────────────────────────
from src.risk.portfolio_risk import (
    PortfolioRiskPolicy,
    PortfolioRiskState,
    evaluate_open as port_evaluate_open,
    evaluate_close as port_evaluate_close,
    historical_var_cvar,
    refresh_portfolio_state,
)
# ─── 全局管理器 ─────────────────────────────────────────────────────────────
from src.risk.global_manager import GlobalRiskConfig, GlobalRiskManager


# ═════════════════════════════════════════════════════════════════════════════
# Layer 1 腿级风控
# ═════════════════════════════════════════════════════════════════════════════


class TestLegRiskPolicy:
    def test_defaults_are_zero(self):
        p = LegRiskPolicy(leg_name="test")
        assert p.max_daily_loss == 0
        assert p.max_drawdown_pct == 0
        assert p.min_order_interval_sec == 0
        assert p.max_orders_per_day == 0

    def test_from_dict(self):
        p = LegRiskPolicy.from_dict(
            {
                "max_daily_loss": 500,
                "max_drawdown_pct": 10.0,
                "cool_down_after_consecutive_losses": 3,
                "cool_down_duration_sec": 600,
            },
            leg_name="sar_trend_lh",
        )
        assert p.leg_name == "sar_trend_lh"
        assert p.max_daily_loss == 500.0
        assert p.cool_down_after_consecutive_losses == 3
        assert p.cool_down_duration_sec == 600

    def test_from_dict_empty(self):
        p = LegRiskPolicy.from_dict(None)
        assert p.leg_name == "_default"
        assert p.max_daily_loss == 0


class TestLegRiskState:
    def test_drawdown_zero_when_no_peak(self):
        s = LegRiskState(leg_name="a")
        assert s.drawdown_pct() == 0.0

    def test_drawdown_zero_when_current_equals_peak(self):
        s = LegRiskState(leg_name="a", equity_peak=10000, current_equity=10000)
        assert s.drawdown_pct() == 0.0

    def test_drawdown_calculation(self):
        s = LegRiskState(leg_name="a", equity_peak=10000, current_equity=9500)
        assert abs(s.drawdown_pct() - 5.0) < 1e-9


class TestLegEvaluateOpen:
    def test_pass_when_all_zero(self):
        p = LegRiskPolicy(leg_name="a")
        s = LegRiskState(leg_name="a")
        ok, reason = leg_evaluate_open(p, s, now=100.0)
        assert ok is True
        assert reason == "通过"

    def test_daily_loss_halt(self):
        p = LegRiskPolicy(leg_name="a", max_daily_loss=500)
        s = LegRiskState(leg_name="a", daily_pnl=-600)
        ok, reason = leg_evaluate_open(p, s, now=100.0)
        assert ok is False
        assert "当日亏损" in reason

    def test_daily_loss_exactly_at_limit_passes(self):
        p = LegRiskPolicy(leg_name="a", max_daily_loss=500)
        s = LegRiskState(leg_name="a", daily_pnl=-500)  # <= -500 triggers
        ok, reason = leg_evaluate_open(p, s, now=100.0)
        assert ok is False  # boundary: <= -limit means triggered

    def test_drawdown_halt(self):
        p = LegRiskPolicy(leg_name="a", max_drawdown_pct=5.0)
        s = LegRiskState(leg_name="a", equity_peak=10000, current_equity=9400)  # 6%
        ok, reason = leg_evaluate_open(p, s, now=100.0)
        assert ok is False
        assert "回撤" in reason

    def test_order_interval(self):
        p = LegRiskPolicy(leg_name="a", min_order_interval_sec=30)
        s = LegRiskState(leg_name="a", last_order_ts=1000.0)
        ok, reason = leg_evaluate_open(p, s, now=1020.0)  # 20 < 30
        assert ok is False
        assert "距上一笔下单不足" in reason

    def test_order_interval_passes_after_wait(self):
        p = LegRiskPolicy(leg_name="a", min_order_interval_sec=30)
        s = LegRiskState(leg_name="a", last_order_ts=1000.0)
        ok, reason = leg_evaluate_open(p, s, now=1040.0)  # 40 >= 30
        assert ok is True

    def test_daily_orders_limit(self):
        p = LegRiskPolicy(leg_name="a", max_orders_per_day=3)
        s = LegRiskState(leg_name="a", open_orders_today=3)
        ok, reason = leg_evaluate_open(p, s, now=100.0)
        assert ok is False
        assert "今日开仓" in reason

    def test_cool_down_blocks(self):
        p = LegRiskPolicy(leg_name="a", cool_down_after_consecutive_losses=2, cool_down_duration_sec=600)
        s = LegRiskState(
            leg_name="a",
            halted=True,
            halt_kind="cool_down",
            cool_down_until_ts=2000.0,
        )
        ok, reason = leg_evaluate_open(p, s, now=1500.0)
        assert ok is False
        assert "冷却中" in reason

    def test_cool_down_expired_passes(self):
        p = LegRiskPolicy(leg_name="a", cool_down_duration_sec=600)
        s = LegRiskState(
            leg_name="a",
            halted=True,
            halt_kind="cool_down",
            cool_down_until_ts=1000.0,
        )
        ok, reason = leg_evaluate_open(p, s, now=2000.0)
        assert ok is True

    def test_cool_down_not_kind_cool_down_passes(self):
        """如果 halt_kind 是 daily_loss 不是 cool_down，冷却检查跳过——但 daily_loss 自己会拦。"""
        p = LegRiskPolicy(leg_name="a", max_daily_loss=1000)
        s = LegRiskState(
            leg_name="a", daily_pnl=-50,
            halted=True, halt_kind="manual", cool_down_until_ts=999999.0,
        )
        ok, reason = leg_evaluate_open(p, s, now=100.0)
        assert ok is True  # 手动 halt 不拦，除非 daily_loss/回撤等触发


class TestLegEvaluateClose:
    def test_close_always_passes(self):
        p = LegRiskPolicy(leg_name="a", max_daily_loss=500)
        s = LegRiskState(leg_name="a", daily_pnl=-1000, halted=True)
        ok, _ = leg_evaluate_close(p, s, now=100.0)
        assert ok is True


class TestLegStateUpdates:
    def test_record_open_increments_count(self):
        s = LegRiskState(leg_name="a")
        s2 = record_open(s, now=42.0)
        assert s2.open_orders_today == 1
        assert s2.last_order_ts == 42.0
        assert s.open_orders_today == 0  # 原对象不变

    def test_record_fill_profit_resets_consec(self):
        s = LegRiskState(leg_name="a", consecutive_losses=3, daily_pnl=-500)
        s2 = record_fill(s, pnl=+200, equity_after_fill=10200)
        assert s2.daily_pnl == -300
        assert s2.consecutive_losses == 0
        assert s2.current_equity == 10200

    def test_record_fill_loss_increments_consec(self):
        s = LegRiskState(leg_name="a", consecutive_losses=1, equity_peak=10000, current_equity=9900)
        s2 = record_fill(s, pnl=-300)  # equity not given, use current + pnl
        assert s2.consecutive_losses == 2
        assert s2.current_equity == 9600
        assert s2.equity_peak == 10000  # peak unchanged since we went down

    def test_record_fill_updates_peak(self):
        s = LegRiskState(leg_name="a", equity_peak=10000, current_equity=10000)
        s2 = record_fill(s, pnl=+500, equity_after_fill=10500)
        assert s2.equity_peak == 10500

    def test_trigger_cool_down(self):
        p = LegRiskPolicy(leg_name="a", cool_down_after_consecutive_losses=3, cool_down_duration_sec=600)
        s = LegRiskState(leg_name="a", consecutive_losses=3)
        s2 = trigger_cool_down(s, p, now=1000.0)
        assert s2.halted is True
        assert s2.halt_kind == "cool_down"
        assert s2.cool_down_until_ts == 1600.0

    def test_trigger_cool_down_not_enough_losses(self):
        p = LegRiskPolicy(leg_name="a", cool_down_after_consecutive_losses=3, cool_down_duration_sec=600)
        s = LegRiskState(leg_name="a", consecutive_losses=2)
        s2 = trigger_cool_down(s, p, now=1000.0)
        assert s2.halted is False

    def test_trigger_cool_down_disabled(self):
        p = LegRiskPolicy(leg_name="a", cool_down_after_consecutive_losses=0, cool_down_duration_sec=0)
        s = LegRiskState(leg_name="a", consecutive_losses=5)
        s2 = trigger_cool_down(s, p, now=1000.0)
        assert s2.halted is False

    def test_clear_cool_down_after_expiry(self):
        s = LegRiskState(
            leg_name="a",
            halted=True,
            halt_kind="cool_down",
            halt_reason="连续亏损 3 笔，冷却 600s",
            cool_down_until_ts=500.0,
        )
        s2 = clear_cool_down(s, now=1000.0)
        assert s2.halted is False
        assert s2.halt_kind == ""
        assert s2.cool_down_until_ts == 0.0

    def test_clear_cool_down_before_expiry(self):
        s = LegRiskState(leg_name="a", halted=True, halt_kind="cool_down", cool_down_until_ts=10000.0)
        s2 = clear_cool_down(s, now=1000.0)
        assert s2.halted is True

    def test_reset_daily_clears_daily_loss(self):
        s = LegRiskState(leg_name="a", daily_pnl=-800, open_orders_today=5)
        s.halted = True
        s.halt_kind = "daily_loss"
        s2 = reset_daily(s)
        assert s2.daily_pnl == 0
        assert s2.open_orders_today == 0
        assert s2.halted is False  # daily_loss 自动解除

    def test_reset_daily_preserves_drawdown_halt(self):
        s = LegRiskState(leg_name="a", halted=True, halt_kind="drawdown")
        s2 = reset_daily(s)
        assert s2.halted is True
        assert s2.halt_kind == "drawdown"

    def test_reset_daily_preserves_cool_down(self):
        s = LegRiskState(leg_name="a", halted=True, halt_kind="cool_down", cool_down_until_ts=9999.0)
        s2 = reset_daily(s)
        assert s2.halted is True
        assert s2.cool_down_until_ts == 9999.0

    def test_purity_of_all_updates(self):
        """所有状态更新函数返回新对象，原对象不变。"""
        s = LegRiskState(leg_name="a", daily_pnl=-100, open_orders_today=2, consecutive_losses=1)
        original_pnl, original_cnt = s.daily_pnl, s.open_orders_today
        record_fill(s, pnl=-50)
        record_open(s, now=99.0)
        trigger_cool_down(s, LegRiskPolicy(leg_name="a", cool_down_after_consecutive_losses=1, cool_down_duration_sec=10), now=99.0)
        reset_daily(s)
        # 原对象应该完全不变
        assert s.daily_pnl == original_pnl
        assert s.open_orders_today == original_cnt


# ═════════════════════════════════════════════════════════════════════════════
# Layer 2 品种级风控
# ═════════════════════════════════════════════════════════════════════════════


class TestInferSector:
    @pytest.mark.parametrize("symbol,expected", [
        ("rb2501", "black"),
        ("fu2703", "chemical"),
        ("lh2703", "agri"),
        ("ag2702", "metal"),
        ("cu2501", "nonfer"),
        ("IF2503", "equity"),
        ("T2503", "bond"),
        ("XXXX", "unknown"),
        ("IF", "equity"),
    ])
    def test_sector_map(self, symbol, expected):
        assert infer_sector(symbol) == expected


class TestPositionSnapshot:
    def test_net(self):
        p = PositionSnapshot(symbol="fu", long_lots=3, short_lots=1)
        assert p.net == 2

    def test_net_zero(self):
        p = PositionSnapshot(symbol="fu", long_lots=2, short_lots=2)
        assert p.net == 0

    def test_net_short(self):
        p = PositionSnapshot(symbol="fu", long_lots=0, short_lots=4)
        assert p.net == -4

    def test_gross(self):
        p = PositionSnapshot(symbol="fu", long_lots=3, short_lots=1)
        assert p.gross == 4


class TestSymbolEvaluateOpen:
    def _state(self, positions=None, equity=100000):
        return SymbolRiskState(positions=positions or {}, equity=equity)

    def test_pass_when_no_limits(self):
        p = SymbolRiskPolicy()
        ok, _ = sym_evaluate_open(p, self._state(), symbol="fu", side="buy_open", volume=1)
        assert ok is True

    def test_net_exposure_limit_blocks(self):
        p = SymbolRiskPolicy(max_net_exposure_per_symbol=3)
        s = self._state({"fu": PositionSnapshot(symbol="fu", long_lots=2, short_lots=0)})
        ok, reason = sym_evaluate_open(p, s, symbol="fu", side="buy_open", volume=2)
        assert ok is False
        assert "净敞口" in reason

    def test_net_exposure_limit_allows_under(self):
        p = SymbolRiskPolicy(max_net_exposure_per_symbol=3)
        s = self._state({"fu": PositionSnapshot(symbol="fu", long_lots=1, short_lots=0)})
        ok, _ = sym_evaluate_open(p, s, symbol="fu", side="buy_open", volume=2)
        assert ok is True  # net = 3, within limit

    def test_gross_exposure_limit_blocks(self):
        p = SymbolRiskPolicy(max_gross_exposure_per_symbol=5)
        s = self._state({"fu": PositionSnapshot(symbol="fu", long_lots=3, short_lots=1)})
        ok, reason = sym_evaluate_open(p, s, symbol="fu", side="buy_open", volume=2)
        assert ok is False
        assert "毛敞口" in reason

    def test_unknown_side_rejected(self):
        p = SymbolRiskPolicy()
        ok, reason = sym_evaluate_open(p, self._state(), symbol="fu", side="weird", volume=1)
        assert ok is False
        assert "未知 side" in reason

    def test_sector_concentration_blocks(self):
        p = SymbolRiskPolicy(max_sector_concentration_pct=10.0)  # 10% 上限
        s = self._state({
            "fu": PositionSnapshot(symbol="fu", long_lots=2, short_lots=0),
        }, equity=100000)
        mult = {"fu": 10.0}
        # 当前 sector_value = 2 * 10 = 20, pct = 20/100000*100 = 0.02%
        # 再 buy_open 3 lots: new_value = 5 * 10 = 50, pct = 0.05% → 远低于 10%
        ok, _ = sym_evaluate_open(p, s, symbol="fu", side="buy_open", volume=3, multiplier=mult)
        assert ok is True

        # 但如果 equity 很小或 multiplier 很大：
        mult2 = {"fu": 10000.0}  # 每手 10000 proxy
        ok2, reason2 = sym_evaluate_open(p, s, symbol="fu", side="buy_open", volume=3, multiplier=mult2)
        assert ok2 is False
        assert "板块" in reason2


class TestSymbolEvaluateClose:
    def test_close_always_passes(self):
        p = SymbolRiskPolicy(max_net_exposure_per_symbol=1)
        s = SymbolRiskState(equity=100000, positions={"fu": PositionSnapshot(symbol="fu", long_lots=5)})
        ok, _ = sym_evaluate_close(p, s, symbol="fu", side="sell_open", volume=1)
        assert ok is True


class TestSymbolStateUpdates:
    def test_refresh_positions_aggregates_sectors(self):
        s = SymbolRiskState()
        by_sym = {
            "fu": PositionSnapshot(symbol="fu", long_lots=2, short_lots=0),
            "lh": PositionSnapshot(symbol="lh", long_lots=0, short_lots=3),
            "rb": PositionSnapshot(symbol="rb", long_lots=1, short_lots=0),
        }
        p = SymbolRiskPolicy()
        s2 = refresh_positions(s, by_sym, equity=100000, policy=p)
        # fu = chemical (2 gross), lh = agri (3 gross), rb = black (1 gross)
        assert s2.sector_gross == {"chemical": 2, "agri": 3, "black": 1}
        assert "fu" in s2.positions

    def test_record_position_change_adds(self):
        s = SymbolRiskState()
        p = SymbolRiskPolicy()
        s2 = record_position_change(s, symbol="fu", long_delta=2, policy=p)
        assert s2.positions["fu"].long_lots == 2
        assert s2.sector_gross.get("chemical") == 2

    def test_record_position_change_removes_zero(self):
        s = SymbolRiskState(
            positions={"fu": PositionSnapshot(symbol="fu", long_lots=2)},
            sector_gross={"chemical": 2},
        )
        p = SymbolRiskPolicy()
        s2 = record_position_change(s, symbol="fu", long_delta=-2, policy=p)
        assert "fu" not in s2.positions
        assert s2.sector_gross.get("chemical", 0) == 0

    def test_total_net_and_gross(self):
        s = SymbolRiskState(positions={
            "fu": PositionSnapshot(symbol="fu", long_lots=3, short_lots=1),
            "lh": PositionSnapshot(symbol="lh", long_lots=1, short_lots=4),
        })
        assert total_net_exposure(s) == (3 - 1) + (1 - 4)  # 2 + (-3) = -1
        assert total_gross_exposure(s) == (3 + 1) + (1 + 4)  # 4 + 5 = 9

    def test_net_exposure_pct(self):
        s = SymbolRiskState(equity=100000, positions={
            "fu": PositionSnapshot(symbol="fu", long_lots=3, short_lots=1),
        })
        mult = {"fu": 10.0}
        # net = 2 lots × 10 = 20; pct = 20/100000*100 = 0.02%
        assert abs(net_exposure_pct(s, mult) - 0.02) < 1e-9


# ═════════════════════════════════════════════════════════════════════════════
# Layer 3 组合级风控
# ═════════════════════════════════════════════════════════════════════════════


class TestHistoricalVaR:
    def test_insufficient_history(self):
        var, cvar = historical_var_cvar([10, -5, 3])
        assert var == 0.0 and cvar == 0.0

    def test_positive_only(self):
        var, cvar = historical_var_cvar([10, 20, 5, 15, 30])
        # 全是正 → 左尾分位数也是正 → abs 后还是正 → 但代表"没有亏损风险"
        assert var >= 0

    def test_known_distribution(self):
        """简单验证：均值 0、标准差 100 的正态序列，95% VaR ≈ 164."""
        import random
        random.seed(42)
        pnls = [random.gauss(0, 100) for _ in range(500)]
        var, cvar = historical_var_cvar(pnls)
        assert 100 < var < 250  # 粗略区间
        assert cvar >= var  # CVaR ≥ VaR


class TestPortfolioEvaluateOpen:
    def _state(self, equity=100000, net_lots=0, gross_lots=0, long_lots=0, short_lots=0, net_value=0, gross_value=0, daily_history=None):
        return PortfolioRiskState(
            equity=equity,
            net_lots=net_lots,
            gross_lots=gross_lots,
            long_total_lots=long_lots,
            short_total_lots=short_lots,
            net_value_proxy=net_value,
            gross_value_proxy=gross_value,
            daily_pnl_history=daily_history or [],
        )

    def test_pass_when_no_limits(self):
        ok, _ = port_evaluate_open(PortfolioRiskPolicy(), self._state())
        assert ok is True

    def test_net_exposure_pct_block(self):
        p = PortfolioRiskPolicy(max_net_exposure_pct=5.0)  # 5% 上限
        s = self._state(equity=100000, net_value=6000)
        # 6000 / 100000 * 100 = 6% > 5%
        ok, reason = port_evaluate_open(p, s)
        assert ok is False
        assert "净敞口" in reason

    def test_gross_exposure_pct_block(self):
        p = PortfolioRiskPolicy(max_gross_exposure_pct=10.0)
        s = self._state(equity=100000, gross_value=12000)
        ok, reason = port_evaluate_open(p, s)
        assert ok is False
        assert "毛敞口" in reason

    def test_hedge_ratio_no_short_passes(self):
        """只有多头没有空头 → 对冲比跳过（不是完全对冲模式）。"""
        p = PortfolioRiskPolicy(hedge_ratio_min=0.5, hedge_ratio_max=2.0, hedge_ratio_min_gross_pct=1.0)
        s = self._state(equity=100000, long_lots=5, short_lots=0, gross_lots=5, gross_value=50000)
        ok, _ = port_evaluate_open(p, s)
        assert ok is True  # short_total_lots=0 → 跳过

    def test_hedge_ratio_min_block(self):
        """空头过轻 → ratio = 6/1 = 6 < min=0.5? No... wait. min ratio means long/short must be >= min."""
        p = PortfolioRiskPolicy(hedge_ratio_min=0.5, hedge_ratio_max=2.0, hedge_ratio_min_gross_pct=1.0)
        # long=1, short=10 → ratio = 0.1 < 0.5 → blocked
        s = self._state(equity=100000, long_lots=1, short_lots=10, gross_lots=11, gross_value=110000)
        ok, reason = port_evaluate_open(p, s)
        assert ok is False
        assert "多空比" in reason

    def test_hedge_ratio_max_block(self):
        """多头过轻 → ratio = 10/1 = 10 > max=2.0"""
        p = PortfolioRiskPolicy(hedge_ratio_min=0.5, hedge_ratio_max=2.0, hedge_ratio_min_gross_pct=1.0)
        s = self._state(equity=100000, long_lots=10, short_lots=1, gross_lots=11, gross_value=110000)
        ok, reason = port_evaluate_open(p, s)
        assert ok is False
        assert "多空比" in reason

    def test_hedge_ratio_skip_small_exposure(self):
        """毛敞口太小（比如 0.5% < 1%）跳过对冲比检查。"""
        p = PortfolioRiskPolicy(hedge_ratio_min=0.5, hedge_ratio_max=2.0, hedge_ratio_min_gross_pct=5.0)
        # equity=100000, gross_value=3000 → 3% < 5% → 跳过
        s = self._state(equity=100000, long_lots=10, short_lots=1, gross_lots=11, gross_value=3000)
        ok, _ = port_evaluate_open(p, s)
        assert ok is True

    def test_var_block(self):
        import random
        random.seed(0)
        daily = [(f"d{i}", random.gauss(0, 100)) for i in range(60)]
        p = PortfolioRiskPolicy(max_var_95_pct=0.1)  # 0.1% 上限（非常紧）
        s = self._state(equity=100000, daily_history=daily)
        ok, reason = port_evaluate_open(p, s)
        # 这组 daily 的 95% VaR 肯定 > 0.1%
        assert ok is False
        assert "VaR" in reason

    def test_close_always_passes(self):
        p = PortfolioRiskPolicy(max_net_exposure_pct=1.0)
        s = self._state(equity=100000, net_value=50000)
        ok, _ = port_evaluate_close(p, s)
        assert ok is True


class TestRefreshPortfolioState:
    def test_aggregates_from_symbol_state(self):
        from src.risk.symbol_risk import PositionSnapshot, SymbolRiskState
        sym_state = SymbolRiskState(
            equity=100000,
            positions={
                "fu": PositionSnapshot(symbol="fu", long_lots=2, short_lots=0),
                "lh": PositionSnapshot(symbol="lh", long_lots=0, short_lots=3),
            },
        )
        p_state = refresh_portfolio_state(
            PortfolioRiskState(equity=100000),
            sym_state,
            multiplier={"fu": 10.0, "lh": 16.0},
        )
        assert p_state.net_lots == 2 - 3  # -1
        assert p_state.gross_lots == 2 + 3  # 5
        assert p_state.long_total_lots == 2
        assert p_state.short_total_lots == 3
        # net_value = |2|*10 + |-3|*16 = 20 + 48 = 68 (uses abs(net) per symbol)
        assert p_state.net_value_proxy == 2 * 10.0 + 3 * 16.0
        # gross_value = 2*10 + 3*16 = 68
        assert p_state.gross_value_proxy == 2 * 10.0 + 3 * 16.0


# ═════════════════════════════════════════════════════════════════════════════
# GlobalRiskManager 三层串联
# ═════════════════════════════════════════════════════════════════════════════


class TestGlobalRiskManager:
    @pytest.fixture
    def cfg_dict(self) -> dict[str, Any]:
        return {
            "risk": {
                "leg": {
                    "default": {
                        "max_daily_loss": 500,
                    },
                },
                "symbol": {
                    "max_net_exposure_per_symbol": 5,
                    "max_gross_exposure_per_symbol": 10,
                },
                "portfolio": {
                    "max_net_exposure_pct": 50.0,
                    "max_gross_exposure_pct": 100.0,
                },
                "contracts": {
                    "fu2703": {"multiplier": 10.0, "price_proxy": 3800.0},
                    "lh2703": {"multiplier": 16.0, "price_proxy": 9000.0},
                },
            },
        }

    def test_builds_from_dict(self, cfg_dict):
        mgr = GlobalRiskManager.from_config(cfg_dict)
        assert mgr is not None

    def test_register_leg(self, cfg_dict):
        mgr = GlobalRiskManager.from_config(cfg_dict)
        mgr.register_leg("test_leg", policy=LegRiskPolicy(leg_name="test_leg", max_daily_loss=500))
        ok, _ = mgr.can_open(leg_name="test_leg", symbol="fu2703", side="buy_open", volume=1)
        assert ok is True

    def test_layer1_daily_loss_blocks(self, cfg_dict):
        mgr = GlobalRiskManager.from_config(cfg_dict)
        mgr.register_leg("test_leg", policy=LegRiskPolicy(leg_name="test_leg", max_daily_loss=500))
        # 模拟先亏 600
        mgr.on_fill(leg_name="test_leg", pnl=-600, equity_after_fill=99400)
        ok, reason = mgr.can_open(leg_name="test_leg", symbol="fu2703", side="buy_open", volume=1)
        assert ok is False
        assert "[Layer1]" in reason

    def test_layer2_net_exposure_blocks(self, cfg_dict):
        mgr = GlobalRiskManager.from_config(cfg_dict)
        mgr.register_leg("leg1", policy=LegRiskPolicy(leg_name="leg1"))
        mgr.register_leg("leg2", policy=LegRiskPolicy(leg_name="leg2"))
        # 两条腿合计在 fu2703 上有 5 手多（刚好到 limit）
        mgr.update_leg_positions("leg1", {"fu2703": PositionSnapshot(symbol="fu2703", long_lots=3)})
        mgr.update_leg_positions("leg2", {"fu2703": PositionSnapshot(symbol="fu2703", long_lots=2)})
        mgr.update_equity(100000)
        # 再开 1 手 → net = 6 > 5
        ok, reason = mgr.can_open(leg_name="leg1", symbol="fu2703", side="buy_open", volume=1)
        assert ok is False
        assert "[Layer2]" in reason

    def test_layer3_net_exposure_pct_blocks(self, cfg_dict):
        mgr = GlobalRiskManager.from_config(cfg_dict)
        mgr.register_leg("leg1", policy=LegRiskPolicy(leg_name="leg1"))
        # 先覆盖 Layer 2 限额（让它不拦），只测 Layer 3
        mgr.config.symbol_policy = SymbolRiskPolicy(
            max_net_exposure_per_symbol=100,
            max_gross_exposure_per_symbol=200,
        )
        # 组合已有 20 手 fu2703，net_value_proxy = 20 * 38000 = 760000
        # 760000 / 100000 * 100 = 760% >> 50%
        mgr.update_leg_positions("leg1", {"fu2703": PositionSnapshot(symbol="fu2703", long_lots=20)})
        mgr.update_equity(100000)
        ok, reason = mgr.can_open(leg_name="leg1", symbol="fu2703", side="buy_open", volume=1)
        assert ok is False
        assert "[Layer3]" in reason

    def test_close_always_passes(self, cfg_dict):
        mgr = GlobalRiskManager.from_config(cfg_dict)
        mgr.register_leg("test_leg", policy=LegRiskPolicy(leg_name="test_leg", max_daily_loss=1))
        mgr.on_fill(leg_name="test_leg", pnl=-1000, equity_after_fill=99000)
        # Layer1 daily_loss should block open, but close always passes
        ok_open, _ = mgr.can_open(leg_name="test_leg", symbol="fu2703", side="buy_open", volume=1)
        ok_close, _ = mgr.can_open(leg_name="test_leg", symbol="fu2703", side="sell_close", volume=1)
        assert ok_open is False
        assert ok_close is True

    def test_snapshot(self, cfg_dict):
        mgr = GlobalRiskManager.from_config(cfg_dict)
        mgr.register_leg("leg_a", policy=LegRiskPolicy(leg_name="leg_a"))
        mgr.register_leg("leg_b", policy=LegRiskPolicy(leg_name="leg_b"))
        mgr.on_fill(leg_name="leg_a", pnl=-100, equity_after_fill=99900)
        mgr.update_equity(100000)
        snap = mgr.snapshot()
        assert "legs" in snap
        assert "symbols" in snap
        assert "portfolio" in snap
        assert "leg_a" in snap["legs"]
        assert snap["legs"]["leg_a"]["daily_pnl"] == -100.0

    def test_reset_daily_propagates_to_all_layers(self, cfg_dict):
        mgr = GlobalRiskManager.from_config(cfg_dict)
        mgr.register_leg("leg_a", policy=LegRiskPolicy(leg_name="leg_a", max_daily_loss=500))
        mgr.on_fill(leg_name="leg_a", pnl=-800, equity_after_fill=99200)
        ok_before, _ = mgr.can_open(leg_name="leg_a", symbol="fu2703", side="buy_open", volume=1)
        assert ok_before is False
        mgr.reset_daily()
        ok_after, _ = mgr.can_open(leg_name="leg_a", symbol="fu2703", side="buy_open", volume=1)
        assert ok_after is True


class TestGlobalRiskConfigBackwardCompat:
    def test_legacy_global_field_migrated(self):
        cfg = {
            "risk": {
                "global": {"max_portfolio_net_exposure_pct": 30.0},
                "portfolio": {},
            },
        }
        c = GlobalRiskConfig.from_dict(cfg)
        assert c.portfolio_policy.max_net_exposure_pct == 30.0

    def test_contracts_multiplier(self):
        cfg = {
            "risk": {
                "contracts": {
                    "fu2703": {"multiplier": 10.0, "price_proxy": 3800.0},
                },
            },
        }
        c = GlobalRiskConfig.from_dict(cfg)
        assert c.multiplier["fu2703"] == 10.0
        assert c.value_proxy_per_lot["fu2703"] == 10.0 * 3800.0
