"""P0 风控修复：账户日亏熔断、三层状态持久化、下单节奏、异常关闭、权益同步。"""

from __future__ import annotations

import pytest

from src.account import ctp_sync
from src.kernel.risk_chain import TradeIntent, _global_risk, _guardian
from src.risk.gate import RiskGate
from src.risk.global_manager import GlobalRiskManager
from src.risk.guardian import RiskGuardian
from src.risk.service import RiskService


# ---------- 1) 账户级日亏熔断在 GRM 路径下也拦 ----------


def test_guardian_daily_loss_blocks_open_with_grm_attached() -> None:
    guardian = RiskGuardian(max_daily_loss=100, write_alerts=False)
    guardian.set_daily_pnl(-150)
    assert guardian.halted and guardian.halt_kind == "daily_loss"
    guardian.global_mgr = object()  # 模拟常驻已挂 GlobalRiskManager

    open_intent = TradeIntent(symbol="lh2703", side="buy_open", volume=1)
    result = _guardian(open_intent, guardian)
    assert result is not None and result.ok is False
    assert result.code == "risk_block"
    assert "当日亏损" in result.reason

    # 平仓/止损永远放行
    close_intent = TradeIntent(symbol="lh2703", side="close", volume=1, force=True)
    assert _guardian(close_intent, guardian) is None


# ---------- 2) GRM 异常按开仓失败关闭，平仓放行 ----------


class _BoomMgr:
    def can_open(self, **_kwargs):
        raise RuntimeError("grm boom")


class _BoomRisk:
    global_mgr = _BoomMgr()
    primary_leg = "lh2703"


def test_global_risk_exception_fail_closed_for_open_only() -> None:
    open_intent = TradeIntent(symbol="lh2703", side="buy_open", volume=1)
    result = _global_risk(open_intent, _BoomRisk())
    assert result is not None and result.ok is False
    assert result.code == "global_risk_error"
    assert "grm boom" in result.reason

    close_intent = TradeIntent(symbol="lh2703", side="close", volume=1)
    assert _global_risk(close_intent, _BoomRisk()) is None


# ---------- 3) 开仓放行后记录节奏，间隔/每日次数真正生效 ----------


def test_global_risk_records_submitted_and_enforces_interval() -> None:
    cfg = {
        "risk": {
            "leg": {
                "default": {
                    "min_order_interval_sec": 90,
                    "max_orders_per_day": 4,
                }
            }
        }
    }
    mgr = GlobalRiskManager.from_config(cfg)
    mgr.register_leg("fu2703")
    saves: list[int] = []

    class _Risk:
        global_mgr = mgr
        primary_leg = "fu2703"

        def save_state(self) -> None:
            saves.append(1)

    risk = _Risk()
    intent = TradeIntent(symbol="fu2703", side="buy_open", volume=1, leg_name="fu2703")
    assert _global_risk(intent, risk) is None
    state = mgr.get_leg_state("fu2703")
    assert state is not None
    assert state.open_orders_today == 1
    assert state.last_order_ts > 0
    assert saves

    # 90 秒内再开同一腿 → 被 Layer 1 间隔拦截
    blocked = _global_risk(intent, risk)
    assert blocked is not None and blocked.ok is False
    assert blocked.code == "global_risk_block"
    assert "不足 90s" in blocked.reason


def test_gate_allow_open_records_order_submitted() -> None:
    mgr = GlobalRiskManager.from_config(
        {"risk": {"leg": {"default": {"max_orders_per_day": 1}}}}
    )
    mgr.register_leg("fu2703")

    class _Risk:
        pass

    gate = RiskGate(_Risk(), global_risk=mgr)
    ok, _reason = gate.allow_open(side="buy_open", volume=1, symbol="fu2703")
    assert ok is True
    assert mgr.get_leg_state("fu2703").open_orders_today == 1
    ok2, reason2 = gate.allow_open(side="buy_open", volume=1, symbol="fu2703")
    assert ok2 is False
    assert "上限" in reason2


# ---------- 4) 三层状态落盘/恢复 ----------


def test_grm_state_roundtrip_and_cross_day_reset() -> None:
    cfg = {
        "risk": {
            "leg": {
                "default": {
                    "max_daily_loss": 1000.0,
                    "cool_down_after_consecutive_losses": 2,
                    "cool_down_duration_sec": 600,
                }
            }
        }
    }
    mgr = GlobalRiskManager.from_config(cfg)
    mgr.register_leg("lh2703")
    mgr.record_order_submitted(leg_name="lh2703", now=1000.0)
    mgr.on_fill(leg_name="lh2703", pnl=-500.0, now=1010.0)
    mgr.on_fill(leg_name="lh2703", pnl=-600.0, now=1020.0)
    state = mgr.get_leg_state("lh2703")
    assert state is not None
    assert state.daily_pnl == pytest.approx(-1100.0)
    assert state.consecutive_losses == 2
    assert state.halted and state.halt_kind == "cool_down"
    assert state.open_orders_today == 1

    snap = mgr.state_dict()
    snap["trading_day"] = "2026-12-27"

    # 同交易日恢复：日亏、连亏、冷却、当日次数都在
    mgr_same = GlobalRiskManager.from_config(cfg)
    mgr_same.register_leg("lh2703")
    mgr_same.restore_state(snap, trading_day="2026-12-27")
    same = mgr_same.get_leg_state("lh2703")
    assert same is not None
    assert same.daily_pnl == pytest.approx(-1100.0)
    assert same.consecutive_losses == 2
    assert same.halted and same.halt_kind == "cool_down"
    assert same.open_orders_today == 1

    # 跨交易日恢复：日亏/日次数清零，冷却熔断保留
    mgr_next = GlobalRiskManager.from_config(cfg)
    mgr_next.register_leg("lh2703")
    mgr_next.restore_state(snap, trading_day="2026-12-28")
    nxt = mgr_next.get_leg_state("lh2703")
    assert nxt is not None
    assert nxt.daily_pnl == 0.0
    assert nxt.open_orders_today == 0
    assert nxt.halted and nxt.halt_kind == "cool_down"


def test_grm_daily_loss_survives_restore_same_day() -> None:
    cfg = {"risk": {"leg": {"default": {"max_daily_loss": 1000.0}}}}
    mgr = GlobalRiskManager.from_config(cfg)
    mgr.register_leg("lh2703")
    mgr.on_fill(leg_name="lh2703", pnl=-1100.0, now=1000.0)
    snap = mgr.state_dict()
    snap["trading_day"] = "2026-12-27"

    restored = GlobalRiskManager.from_config(cfg)
    restored.register_leg("lh2703")
    restored.restore_state(snap, trading_day="2026-12-27")
    ok, reason = restored.can_open(leg_name="lh2703", symbol="lh2703", side="buy_open")
    assert ok is False
    assert "当日亏损" in reason

    # 跨日后日亏清零，可以重新开
    next_day = GlobalRiskManager.from_config(cfg)
    next_day.register_leg("lh2703")
    next_day.restore_state(snap, trading_day="2026-12-28")
    ok2, _ = next_day.can_open(leg_name="lh2703", symbol="lh2703", side="buy_open")
    assert ok2 is True


def test_risk_service_persists_grm_state(tmp_path) -> None:
    cfg = {
        "risk": {
            "capital": 100_000.0,
            "max_daily_loss": 1000.0,
            "leg": {
                "default": {
                    "max_daily_loss": 1000.0,
                    "min_order_interval_sec": 90,
                    "max_orders_per_day": 4,
                }
            },
        }
    }
    service = RiskService.from_config(cfg, root=tmp_path, account_id="test")
    mgr = GlobalRiskManager.from_config(cfg)
    mgr.register_leg("lh2703")
    service.global_mgr = mgr
    mgr.record_order_submitted(leg_name="lh2703", now=1000.0)
    mgr.on_fill(leg_name="lh2703", pnl=-250.0, now=1010.0)
    service.save_state("2026-12-27")

    service2 = RiskService.from_config(cfg, root=tmp_path, account_id="test")
    mgr2 = GlobalRiskManager.from_config(cfg)
    mgr2.register_leg("lh2703")
    service2.global_mgr = mgr2
    assert service2.restore() == "2026-12-27"
    restored = mgr2.get_leg_state("lh2703")
    assert restored is not None
    assert restored.daily_pnl == pytest.approx(-250.0)
    assert restored.open_orders_today == 1


# ---------- 5) 成交后 GRM 更新、释放热度预留、保存状态 ----------


def test_gate_on_fill_with_grm_updates_saves_and_releases_pending() -> None:
    mgr = GlobalRiskManager.from_config({"risk": {}})
    mgr.register_leg("fu2703")

    class _Portfolio:
        def __init__(self) -> None:
            self.released: list[tuple[str, str]] = []

        def release(self, symbol: str, side: str = "") -> None:
            self.released.append((symbol, side))

    class _Risk:
        def __init__(self) -> None:
            self.portfolio = _Portfolio()
            self.saved = 0

        def save_state(self) -> None:
            self.saved += 1

    risk = _Risk()
    gate = RiskGate(risk, global_risk=mgr)
    gate.on_fill(side="buy_open", volume=1, symbol="fu2703", pnl=-12.5)
    state = mgr.get_leg_state("fu2703")
    assert state is not None and state.daily_pnl == pytest.approx(-12.5)
    assert risk.portfolio.released == [("fu2703", "buy_open")]
    assert risk.saved == 1


# ---------- 6) 柜台权益同步给三层风控 ----------


def test_apply_broker_runtime_syncs_grm_equity(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(ctp_sync, "push_gateway_account", lambda _root, _gateway: "ok")
    equities: list[float] = []

    class _Mgr:
        def update_equity(self, value: float) -> None:
            equities.append(float(value))

    class _Risk:
        def __init__(self) -> None:
            self.daily_pnl = 0.0
            self.global_mgr = _Mgr()

        def set_daily_pnl(self, value: float, log: bool = True) -> None:
            self.daily_pnl = float(value)

    class _Gateway:
        account = {"balance": 52_000.0, "available": 30_000.0}
        available = 30_000.0

    class _Trader:
        gateway = _Gateway()
        last_broker_snapshot = {"balance": 52_000.0, "available": 30_000.0}
        last_broker_equity = 52_000.0

    class _Sizer:
        capital = 0.0
        cash_available = None

    cfg = {"risk": {"capital": 10_000.0}}
    sizer = _Sizer()
    risk = _Risk()
    ctp_sync.apply_broker_runtime(
        tmp_path, cfg=cfg, sizer=sizer, risk=risk, trader=_Trader()
    )
    assert sizer.capital == pytest.approx(52_000.0)
    assert cfg["risk"]["capital"] == pytest.approx(52_000.0)
    assert equities == [pytest.approx(52_000.0)]


def test_grm_restore_keeps_equity_and_history() -> None:
    mgr = GlobalRiskManager.from_config({"risk": {}})
    mgr.update_equity(80_000.0)
    mgr.record_daily_pnl("2026-12-24", 500.0)
    mgr.record_daily_pnl("2026-12-25", -300.0)
    snap = mgr.state_dict()
    restored = GlobalRiskManager.from_config({"risk": {}})
    restored.restore_state(snap)
    snap_out = restored.snapshot()
    assert snap_out["portfolio"]["equity"] == pytest.approx(80_000.0)
    assert snap_out["portfolio"]["history_days"] == 2
