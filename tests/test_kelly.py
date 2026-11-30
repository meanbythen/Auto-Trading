"""凯利仓位：手填胜率/盈亏比后算手数。"""

from src.risk.kelly import (
    full_kelly_f,
    plan_from_config,
    plan_from_stats,
    read_manual_factors,
    status_text,
    summarize_closed_rows,
)
from src.risk.sizing import PositionSizer


def test_full_kelly_even_money_fair_game_is_zero() -> None:
    """胜率 50%、盈亏比 1：没有优势，仓位是 0。"""
    assert full_kelly_f(0.5, 1.0) == 0.0


def test_full_kelly_classic_example() -> None:
    """胜率 60%、盈亏比 1：全凯利是 20%。"""
    assert abs(full_kelly_f(0.6, 1.0) - 0.2) < 1e-9


def test_half_kelly_is_capped_by_max_f() -> None:
    """一半凯利 10%，再被每笔最多 2% 封顶。"""
    plan = plan_from_stats(win_rate=0.6, payoff=1.0, fraction=0.5, max_f_pct=2.0)
    assert plan.ok
    assert abs(plan.f_full - 0.2) < 1e-9
    assert abs(plan.risk_pct - 2.0) < 1e-9


def test_no_edge_refuses() -> None:
    plan = plan_from_stats(win_rate=0.4, payoff=1.0)
    assert not plan.ok
    assert "正期望" in plan.reason


def _live_cfg(kelly: dict) -> dict:
    return {
        "trade": {"volume": 3},
        "strategy": {
            "engine": "daily_body",
            "timeframe": "5",
            "trail_timeframe": "15",
            "symbols": ["bu2701"],
            "daily_body": {"eth_minutes": 15},
        },
        "risk": {
            "sizing_mode": "fixed",
            "capital": 100_000,
            "risk_per_trade_pct": 0.5,
            "min_volume": 1,
            "ignore_margin_cap": True,
            "kelly": kelly,
        },
    }


def test_switch_off_keeps_fixed_lots() -> None:
    cfg = _live_cfg({"enabled": False, "win_rate_pct": 60, "payoff": 1})
    sized = PositionSizer(cfg).calc_open("bu2701", 3000, 2990)
    assert sized.volume == 3


def test_switch_on_without_factors_opens_zero() -> None:
    cfg = _live_cfg({"enabled": True})
    sized = PositionSizer(cfg).calc_open("bu2701", 3000, 2990)
    assert sized.volume == 0
    assert "填写" in sized.reason


def test_win_rate_percent_or_fraction() -> None:
    rate, payoff = read_manual_factors({"win_rate_pct": 60, "payoff": 1.5})
    assert rate == 0.6
    assert payoff == 1.5
    rate2, _ = read_manual_factors({"win_rate": 0.55, "payoff": 1.2})
    assert rate2 == 0.55


def test_legacy_snapshot_still_reads() -> None:
    rate, payoff = read_manual_factors(
        {"snapshot": {"win_rate": 0.55, "avg_win": 150, "avg_loss": 100}}
    )
    assert rate == 0.55
    assert abs((payoff or 0) - 1.5) < 1e-9


def test_valid_kelly_lifts_risk_but_fixed_still_caps() -> None:
    cfg = _live_cfg(
        {
            "enabled": True,
            "fraction": 0.25,
            "max_f_pct": 2.0,
            "win_rate_pct": 55,
            "payoff": 1.5,
        }
    )
    plan = plan_from_config(cfg)
    assert plan.ok
    sized = PositionSizer(cfg).calc_open("bu2701", 3000, 2990)
    assert sized.volume == 3
    assert "凯利" in sized.reason
    assert "固定手数上限3手" in sized.reason
    # fixed 只是上限：把上限放宽后，凯利算出的风险手数才能体现出来。
    cfg["trade"]["volume"] = 10
    lifted = PositionSizer(cfg).calc_open("bu2701", 3000, 2990)
    assert lifted.volume == 4
    assert "凯利" in lifted.reason


def test_zero_samples_use_fixed_risk_not_manual_factors() -> None:
    """自动模式的空列表是真实零样本，不能偷用手工胜率放大仓位。"""
    cfg = _live_cfg(
        {
            "enabled": True,
            "auto_from_ledger": True,
            "min_samples": 30,
            "win_rate_pct": 100,
            "payoff": 5,
        }
    )
    plan = plan_from_config(cfg, symbol="bu2701", closed_rows=[])
    assert plan.ok
    assert plan.source == "fixed_fallback"
    assert plan.sample_count == 0
    assert plan.risk_pct == 0.5
    assert "0/30" in plan.reason


def test_dynamic_kelly_is_always_capped_by_fixed_risk() -> None:
    cfg = _live_cfg(
        {
            "enabled": True,
            "auto_from_ledger": True,
            "min_samples": 3,
            "fraction": 1.0,
            "max_f_pct": 20,
        }
    )
    rows = [{"symbol": "bu2701", "net_pnl": 100}] * 3
    plan = plan_from_config(cfg, symbol="bu2701", closed_rows=rows)
    assert plan.ok
    assert plan.source == "leg"
    assert plan.risk_pct == 0.5
    assert "固定风险再封顶0.5%" in plan.reason


def test_sufficient_negative_expectation_falls_back_to_fixed_risk() -> None:
    cfg = _live_cfg({"enabled": True, "auto_from_ledger": True, "min_samples": 3})
    rows = [{"symbol": "bu2701", "net_pnl": -100}] * 3
    plan = plan_from_config(cfg, symbol="bu2701", closed_rows=rows)
    assert plan.ok
    assert plan.source == "fixed_fallback"
    assert plan.sample_count == 3
    assert abs(plan.risk_pct - 0.5) < 1e-12
    assert "回退固定风险0.5%" in plan.reason
    sized = PositionSizer(cfg).calc_open("bu2701", 3000, 2990, kelly_rows=rows)
    assert sized.volume > 0


def test_dynamic_negative_reason_says_computed_not_filled() -> None:
    """动态模式：负期望回退固定风险，说明要写清是最近净平仓算的，不能写成「填的」。"""
    cfg = _live_cfg({"enabled": True, "auto_from_ledger": True, "min_samples": 3})
    rows = [{"symbol": "bu2701", "net_pnl": -100}] * 2 + [{"symbol": "bu2701", "net_pnl": 100}]
    plan = plan_from_config(cfg, symbol="bu2701", closed_rows=rows)
    assert plan.ok
    assert plan.source == "fixed_fallback"
    assert "bu2701最近3笔净平仓" in plan.reason
    assert "胜率33%" in plan.reason
    assert "回退固定风险" in plan.reason
    assert "填的" not in plan.reason


def test_manual_negative_reason_still_says_filled() -> None:
    """手工模式：负期望也回退固定风险，说明里保留「填的」并写清回退。"""
    cfg = _live_cfg({"enabled": True, "auto_from_ledger": False, "win_rate_pct": 40, "payoff": 1})
    plan = plan_from_config(cfg)
    assert plan.ok
    assert plan.source == "fixed_fallback"
    assert "手填胜率40%" in plan.reason
    assert "回退固定风险" in plan.reason


def test_status_text_says_manual_fields_do_not_apply_in_auto_mode() -> None:
    cfg = _live_cfg({"enabled": True, "auto_from_ledger": True})
    assert "手填的两项不参与" in status_text(cfg)


class _Var:
    """替身：配置页的输入框变量只用到 get()。"""

    def __init__(self, value: object) -> None:
        self.value = value

    def get(self) -> object:
        return self.value


def _kelly_app(source: str) -> object:
    from src.ui.config_collect import ConfigCollectMixin

    app = ConfigCollectMixin.__new__(ConfigCollectMixin)
    app.cfg = {"risk": {"kelly": {"enabled": True, "auto_from_ledger": True}}}
    app.kelly_enabled_var = _Var(True)
    app.kelly_frac_var = _Var("一半")
    app.kelly_max_var = _Var("10")
    app.kelly_win_var = _Var("66")
    app.kelly_payoff_var = _Var("3.98")
    app.kelly_source_var = _Var(source)
    return app


def test_kelly_source_switch_writes_auto_from_ledger() -> None:
    """参数来源选自动就写 true，选手填才写 false；手填值始终保留。"""
    from src.risk.kelly import SOURCE_AUTO, SOURCE_MANUAL

    auto = _kelly_app(SOURCE_AUTO)._kelly_cfg_from_ui()
    assert auto["auto_from_ledger"] is True
    assert auto["win_rate_pct"] == 66.0

    manual = _kelly_app(SOURCE_MANUAL)._kelly_cfg_from_ui()
    assert manual["auto_from_ledger"] is False
    assert manual["payoff"] == 3.98


def test_kelly_live_text_reports_the_leg_stats(monkeypatch, tmp_path) -> None:
    """自动模式的状态行直接写出这条腿最近样本、胜率和盈亏比。"""
    import src.account.signal_book as sb

    app = _kelly_app("自动（每条腿最近净平仓）")
    app.cfg["strategy"] = {"legs": [{"symbol": "fu2611"}]}
    app.cfg["risk"]["kelly"].update({"min_samples": 3, "window": 50})
    app.root_dir = tmp_path
    rows = [{"symbol": "fu2611", "net_pnl": -100}] * 2 + [{"symbol": "fu2611", "net_pnl": 100}]
    monkeypatch.setattr(sb, "load_book", lambda root: {"service": "signal-book"})
    monkeypatch.setattr(sb, "matched_closes", lambda book: rows)

    text = app._kelly_live_text_now()
    assert "当前 fu2611" in text
    assert "胜率 33%" in text
    assert "负期望，回退固定风险" in text


def test_symbol_statistics_and_rolling_window_are_isolated() -> None:
    rows = [
        {"symbol": "bu2701", "net_pnl": -100},
        {"symbol": "c2701", "net_pnl": 100},
        {"symbol": "bu2701", "net_pnl": 100},
        {"symbol": "bu2701", "net_pnl": 100},
    ]
    stats = summarize_closed_rows(rows, "bu2701", window=2)
    assert stats == {"sample_count": 2, "win_rate": 1.0, "payoff": 5.0, "flat_count": 0}
    corn = summarize_closed_rows(rows, "c2701", window=2)
    assert corn["sample_count"] == 1


def test_product_match_merges_contracts_after_rollover() -> None:
    """换月后仍按品种累计：fu2603 和 fu2701 的样本一起算。"""
    rows = [
        {"symbol": "fu2603", "net_pnl": 100.0},
        {"symbol": "fu2701", "net_pnl": -50.0},
    ]
    merged = summarize_closed_rows(rows, "fu2701", match="product")
    assert merged["sample_count"] == 2
    assert merged["win_rate"] == 0.5
    exact = summarize_closed_rows(rows, "fu2701", match="symbol")
    assert exact["sample_count"] == 1


def test_segments_of_one_close_count_as_one_sample() -> None:
    """一次平仓吃掉多笔开仓：开仓时间不同、平仓时刻相同，只算一笔样本。"""
    rows = [
        {
            "symbol": "fu2701",
            "entry_time": "2026-11-18 22:50:34",
            "exit_time": "2026-11-18 23:02:45",
            "direction": "空",
            "net_pnl": 100.0,
        },
        {
            "symbol": "fu2701",
            "entry_time": "2026-11-18 22:57:04",
            "exit_time": "2026-11-18 23:02:45",
            "direction": "空",
            "net_pnl": -30.0,
        },
        {
            "symbol": "fu2701",
            "entry_time": "2026-11-18 22:57:23",
            "exit_time": "2026-11-18 23:02:45",
            "direction": "空",
            "net_pnl": -20.0,
        },
    ]
    stats = summarize_closed_rows(rows, "fu2701")
    assert stats["sample_count"] == 1
    assert stats["flat_count"] == 0
    assert stats["win_rate"] == 1.0


def test_flat_trades_are_reported_separately() -> None:
    """盈亏恰好为 0 的打平单不进胜率分母，单独计数。"""
    rows = [
        {"symbol": "fu2701", "exit_time": "t1", "direction": "空", "net_pnl": 100.0},
        {"symbol": "fu2701", "exit_time": "t2", "direction": "空", "net_pnl": -50.0},
        {"symbol": "fu2701", "exit_time": "t3", "direction": "空", "net_pnl": 0.0},
        {"symbol": "fu2701", "exit_time": "t4", "direction": "空", "net_pnl": -0.0},
    ]
    stats = summarize_closed_rows(rows, "fu2701")
    assert stats["sample_count"] == 2
    assert stats["flat_count"] == 2
    assert stats["win_rate"] == 0.5
    assert stats["payoff"] == 2.0


def test_fixed_fallback_is_capped_by_max_f_pct() -> None:
    """样本不足时固定风险也要受「每笔最多%」约束。"""
    cfg = _live_cfg(
        {"enabled": True, "auto_from_ledger": True, "min_samples": 30, "max_f_pct": 10}
    )
    cfg["risk"]["risk_per_trade_pct"] = 20.0
    plan = plan_from_config(cfg, symbol="bu2701", closed_rows=[])
    assert plan.ok
    assert plan.source == "fixed_fallback"
    assert plan.risk_pct == 10.0
    assert "每笔最多10%" in plan.reason


def test_all_flat_samples_fall_back_to_fixed_risk() -> None:
    """只有打平单等于没有胜负样本，不能当成满额样本去算凯利。"""
    cfg = _live_cfg({"enabled": True, "auto_from_ledger": True, "min_samples": 3})
    rows = [{"symbol": "bu2701", "exit_time": f"t{i}", "net_pnl": 0.0} for i in range(5)]
    plan = plan_from_config(cfg, symbol="bu2701", closed_rows=rows)
    assert plan.source == "fixed_fallback"
    assert plan.sample_count == 0
    assert "5笔打平未计" in plan.reason


def test_kelly_live_text_shows_the_capped_fixed_risk(monkeypatch, tmp_path) -> None:
    """状态行在回退时要把真正生效的百分比写出来，而不是只写「固定风险」。"""
    import src.account.signal_book as sb

    app = _kelly_app("自动（每条腿最近净平仓）")
    app.cfg["strategy"] = {"legs": [{"symbol": "fu2611"}]}
    app.cfg["risk"]["kelly"].update({"min_samples": 30, "max_f_pct": 10})
    app.cfg["risk"]["risk_per_trade_pct"] = 20.0
    app.root_dir = tmp_path
    monkeypatch.setattr(sb, "load_book", lambda root: {"service": "signal-book"})
    monkeypatch.setattr(sb, "matched_closes", lambda book: [])

    text = app._kelly_live_text_now()
    assert "0/30" in text
    assert "固定风险 10%" in text


def test_one_low_kelly_leg_does_not_pollute_the_next_leg() -> None:
    """固定风险是配置常量；前一腿较低的凯利结果不能写进下一腿。"""
    cfg = _live_cfg(
        {
            "enabled": True,
            "auto_from_ledger": True,
            "min_samples": 3,
            "fraction": 0.025,
            "max_f_pct": 10,
        }
    )
    cfg["risk"]["risk_per_trade_pct"] = 1.0
    cfg["backtest"] = {"slippage_ticks": 0}
    rows = [
        *([{"symbol": "bu2701", "net_pnl": value} for value in (100, -100, 100)]),
        *([{"symbol": "c2701", "net_pnl": 100}] * 3),
    ]
    sizer = PositionSizer(cfg)
    low = sizer.calc_open("bu2701", 3000, 2990, kelly_rows=rows)
    high = sizer.calc_open("c2701", 3000, 2990, kelly_rows=rows)
    assert abs(low.risk_cash - (100_000 * (1 / 120))) < 0.01
    assert high.risk_cash == 1000
    assert sizer.risk_pct == 1.0
