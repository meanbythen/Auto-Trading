"""dispatch_backtest 路由：固定合约不换月，主力代号默认换月（不连外网）。"""

from __future__ import annotations

from src.backtest import rollover
from src.backtest.engine import BacktestResult
from src.backtest.metrics import TradeRecord, calc_performance


def _empty_result(*, note: str) -> BacktestResult:
    trade = TradeRecord(
        symbol="x",
        side="long",
        entry_time="2026-01-05 09:00:00",
        exit_time="2026-01-05 10:00:00",
        entry_price=100.0,
        exit_price=101.0,
        volume=1,
        pnl=100.0,
    )
    equity = [1_000_000.0, 1_000_100.0]
    perf = calc_performance([trade], equity, min_trades=1)
    return BacktestResult(
        symbol="x",
        timeframe="15",
        trail_timeframe="15",
        bars=5,
        performance=perf,
        trades=[trade],
        equity=equity,
        params_snapshot={"route": note},
    )


def test_dispatch_fixed_contract_skips_rollover(monkeypatch) -> None:
    calls: list[str] = []

    def fake_roll(cfg, **kwargs):
        calls.append("roll")
        return _empty_result(note="roll")

    def fake_plain(cfg, **kwargs):
        calls.append("plain")
        return _empty_result(note="plain")

    monkeypatch.setattr(rollover, "run_backtest_rollover", fake_roll)
    monkeypatch.setattr(rollover, "run_backtest", fake_plain)

    out = rollover.dispatch_backtest({"backtest": {}}, symbol="fu2703")
    assert calls == ["plain"]
    assert (out.params_snapshot or {}).get("rollover", {}).get("enabled") is False


def test_dispatch_main_symbol_auto_rollover(monkeypatch) -> None:
    calls: list[str] = []

    def fake_roll(cfg, **kwargs):
        calls.append("roll")
        return _empty_result(note="roll")

    def fake_plain(cfg, **kwargs):
        calls.append("plain")
        return _empty_result(note="plain")

    monkeypatch.setattr(rollover, "run_backtest_rollover", fake_roll)
    monkeypatch.setattr(rollover, "run_backtest", fake_plain)

    rollover.dispatch_backtest({"backtest": {}}, symbol="fu0")
    assert calls == ["roll"]


def test_dispatch_force_off_even_for_main_symbol(monkeypatch) -> None:
    calls: list[str] = []

    def fake_roll(cfg, **kwargs):
        calls.append("roll")
        return _empty_result(note="roll")

    def fake_plain(cfg, **kwargs):
        calls.append("plain")
        return _empty_result(note="plain")

    monkeypatch.setattr(rollover, "run_backtest_rollover", fake_roll)
    monkeypatch.setattr(rollover, "run_backtest", fake_plain)

    rollover.dispatch_backtest({"backtest": {"rollover_main": False}}, symbol="fu0")
    assert calls == ["plain"]


def test_dispatch_force_on_for_fixed_contract(monkeypatch) -> None:
    calls: list[str] = []

    def fake_roll(cfg, **kwargs):
        calls.append("roll")
        return _empty_result(note="roll")

    def fake_plain(cfg, **kwargs):
        calls.append("plain")
        return _empty_result(note="plain")

    monkeypatch.setattr(rollover, "run_backtest_rollover", fake_roll)
    monkeypatch.setattr(rollover, "run_backtest", fake_plain)

    rollover.dispatch_backtest({"backtest": {"rollover_main": True}}, symbol="fu2703")
    assert calls == ["roll"]
