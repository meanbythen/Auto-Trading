"""RiskGate 统一入口单测。"""

from __future__ import annotations

from src.risk.gate import RiskGate
from src.risk.global_manager import GlobalRiskManager


class _FakeRisk:
    def __init__(self) -> None:
        self.max_daily_loss = 1000.0
        self.min_order_interval_sec = 60
        self.max_orders_per_day = 20
        self.filled: list[tuple] = []

    def set_max_daily_loss(self, value: float) -> None:
        self.max_daily_loss = float(value)

    def set_order_limits(self, interval: int, orders: int) -> None:
        self.min_order_interval_sec = int(interval)
        self.max_orders_per_day = int(orders)

    def allow(self, side: str, volume: int, *, symbol=None, force=False, now=None):
        return True, "ok"

    def on_order_filled(self, side: str, volume: int, symbol=None, *, now=None) -> None:
        self.filled.append((side, volume, symbol))


def test_gate_reload_updates_guardian_and_grm() -> None:
    risk = _FakeRisk()
    mgr = GlobalRiskManager.from_config(
        {"risk": {"leg": {"default": {"max_daily_loss": 1000.0}}}}
    )
    mgr.register_leg("fu")
    _p, state = mgr._legs["fu"]
    state.daily_pnl = -50.0
    gate = RiskGate(risk, global_risk=mgr)
    gate.reload(
        {"risk": {"leg": {"default": {"max_daily_loss": 3000.0, "max_orders_per_day": 4}}}}
    )
    assert risk.max_daily_loss == 3000.0
    assert mgr._legs["fu"][0].max_daily_loss == 3000.0
    assert mgr._legs["fu"][1].daily_pnl == -50.0


def test_gate_on_fill_without_grm_uses_guardian() -> None:
    risk = _FakeRisk()
    gate = RiskGate(risk, global_risk=None)
    gate.on_fill(side="buy_open", volume=1, symbol="fu2703", pnl=0.0)
    assert risk.filled == [("buy_open", 1, "fu2703")]


def test_gate_attach() -> None:
    class Owner:
        pass

    owner = Owner()
    owner.risk = _FakeRisk()
    owner.global_risk = None
    gate = RiskGate.attach(owner)
    assert owner.risk_gate is gate
