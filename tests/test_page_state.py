"""功能页设置项持久化：改过的设置重启后不丢，按当前时间滚动的项仍自动更新。"""

from __future__ import annotations

import copy
from types import SimpleNamespace
from typing import Any

from PySide6.QtCore import QDate, QTime

MIN_CFG: dict[str, Any] = {
    "data": {"source": "akshare"},
    "schedule": {"scan_interval_sec": 30, "trading_sessions": [["09:00", "15:00"]]},
    "trade": {"symbol": "fu2701", "volume": 1},
    "risk": {
        "capital": 100_000,
        "max_daily_loss": 5_000,
        "sizing_mode": "risk_pct",
        "risk_per_trade_pct": 0.8,
        "margin_usage_pct": 80,
        "min_volume": 1,
    },
    "live": {"multi_symbol": {"allow_live": False}},
    "strategy": {
        "engine": "ema_swing",
        "timeframe": "15",
        "trail_timeframe": "15",
        "symbols": ["fu2701"],
        "ema_swing": {"stop_atr_mult": 2.5},
        "legs": [
            {
                "symbol": "fu2701",
                "engine": "ema_swing",
                "timeframe": "15",
                "trail_timeframe": "15",
                "params": {"ema_swing": {"stop_atr_mult": 3.0}},
                "params_version": 1,
                "modules": {},
            }
        ],
    },
}


def _cfg(tmp_path: Any) -> dict[str, Any]:
    cfg = copy.deepcopy(MIN_CFG)
    cfg["data"] = {"source": "akshare", "tick": {}, "_project_root": str(tmp_path)}
    cfg["_project_root"] = str(tmp_path)
    return cfg


def test_kline_manage_page_remembers_settings_and_end_time_modes(qapp, tmp_path) -> None:
    """K线管理页：合约/周期/开始时间/固定结束时间要记住；结束时间=现在时重启仍跟当前时间。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.kline_manage_page import KlineManagePage

    context = AppContext(root=tmp_path, cfg=_cfg(tmp_path))
    page = KlineManagePage(context)
    page.symbol_combo.setCurrentText("lh2703")
    page.period_combo.setCurrentText("自定义")
    page.period_custom.setText("30")
    page.start_date.setDate(QDate(2026, 11, 30))
    page.start_time.setTime(QTime(21, 0))
    page.end_date.setDate(QDate(2026, 12, 31))
    page.end_time.setTime(QTime(15, 0))
    page._page_state.flush()

    again = KlineManagePage(context)
    assert again.symbol_combo.currentText() == "lh2703"
    assert again.period_combo.currentText() == "自定义"
    assert again.period_custom.text() == "30"
    assert again.start_date.date() == QDate(2026, 11, 30)
    assert again.start_time.time().toString("HH:mm") == "21:00"
    assert again.end_date.date() == QDate(2026, 12, 31)
    assert again.end_time.time().toString("HH:mm") == "15:00"
    assert again._extra_page_state()["end_mode"] == "fixed"

    # 结束时间改回「现在」后再重启，结束时间要跟当前日期走，不能停在旧日期。
    again.end_date.setDate(QDate.currentDate())
    again.end_time.setTime(QTime.currentTime())
    again._page_state.flush()
    third = KlineManagePage(context)
    assert third.end_date.date() == QDate.currentDate()
    assert third._extra_page_state()["end_mode"] == "latest"
    assert third.start_date.date() == QDate(2026, 11, 30)
    again.shutdown()
    third.shutdown()


def test_kline_validate_page_remembers_symbol_and_period(qapp, tmp_path) -> None:
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.kline_validate_page import KlineValidatePage

    context = AppContext(root=tmp_path, cfg=_cfg(tmp_path))
    page = KlineValidatePage(context)
    page.symbol_combo.setCurrentText("au2702")
    page.period_combo.setCurrentText("60")
    page._page_state.flush()

    again = KlineValidatePage(context)
    assert again.symbol_combo.currentText() == "au2702"
    assert again.period_combo.currentText() == "60"
    page.shutdown()
    again.shutdown()


def test_review_and_order_simulator_pages_remember_settings(qapp, tmp_path) -> None:
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.order_simulator_page import OrderSimulatorPage
    from src.qt_ui.pages.research_review_page import ReviewPage

    context = AppContext(root=tmp_path, cfg=_cfg(tmp_path))
    review = ReviewPage(context)
    review.symbol.setCurrentText("au2702")
    review.tf.setCurrentText("60")
    review.date_edit.setDate(QDate(2026, 12, 20))
    review._page_state.flush()
    review_again = ReviewPage(context)
    assert review_again.symbol.currentText() == "au2702"
    assert review_again.tf.currentText() == "60"
    assert review_again.date_edit.date() == QDate(2026, 12, 20)

    order = OrderSimulatorPage(context)
    order.volume_edit.setText("3")
    order.price_edit.setText("2500")
    order.side_combo.setCurrentText("卖空")
    order._page_state.flush()
    order_again = OrderSimulatorPage(context)
    assert order_again.volume_edit.text() == "3"
    assert order_again.price_edit.text() == "2500"
    assert order_again.side_combo.currentText() == "卖空"


def test_factor_ai_governance_pages_remember_settings(qapp, tmp_path) -> None:
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.ai_analysis_page import AiAnalysisPage
    from src.qt_ui.pages.research_factor_page import FactorMiningPage
    from src.qt_ui.pages.research_governance_page import GovernancePage

    context = AppContext(root=tmp_path, cfg=_cfg(tmp_path))
    factor = FactorMiningPage(context)
    factor.goal.setCurrentText(factor.goal.itemText(1))
    factor.symbol.setCurrentText("au0")
    factor.require_oi.setChecked(False)
    factor.start.setDate(QDate(2026, 3, 1))
    factor.expr_edit.setPlainText("RSI 偏离50 | RSI 偏离中性值 | rsi(close, 14) - 50")
    factor._page_state.flush()
    factor_again = FactorMiningPage(context)
    assert factor_again.goal.currentText() == factor.goal.itemText(1)
    assert factor_again.symbol.currentText() == "au0"
    assert factor_again.require_oi.isChecked() is False
    assert factor_again.start.date() == QDate(2026, 3, 1)
    assert "rsi(close, 14)" in factor_again.expr_edit.toPlainText()

    ai = AiAnalysisPage(context)
    ai.date_from.setDate(QDate(2026, 1, 1))
    ai._page_state.flush()
    ai_again = AiAnalysisPage(context)
    assert ai_again.date_from.date() == QDate(2026, 1, 1)
    assert ai_again.date_to.date() == QDate.currentDate()

    gov = GovernancePage(context)
    gov.hyp_title.setText("库存去化与基差回归")
    gov.cap_lookback.setValue(90)
    gov._page_state.flush()
    gov_again = GovernancePage(context)
    assert gov_again.hyp_title.text() == "库存去化与基差回归"
    assert gov_again.cap_lookback.value() == 90


def test_portfolio_sim_counter_market_overview_remember_settings(qapp, tmp_path) -> None:
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.market_overview_page import MarketOverviewPage
    from src.qt_ui.pages.research_portfolio_page import PortfolioBacktestPage
    from src.qt_ui.pages.sim_counter_page import SimCounterPage

    context = AppContext(root=tmp_path, cfg=_cfg(tmp_path))
    portfolio = PortfolioBacktestPage(context)
    tab = portfolio.portfolio_tab
    tab.capital.setText("2000000")
    tab.margin_cap.setValue(70)
    tab._legs[0].weight_pct.setValue(60.0)
    factor_tab = portfolio.factor_tab
    factor_tab.symbol.setCurrentText("au0")
    factor_tab.train_ratio.setValue(0.7)
    first_box = factor_tab.fact_checks[0][1]
    first_box.setChecked(not first_box.isChecked())
    want_checked = first_box.isChecked()
    tab._page_state.flush()
    factor_tab._page_state.flush()

    again = PortfolioBacktestPage(context)
    assert again.portfolio_tab.capital.text() == "2000000"
    assert again.portfolio_tab.margin_cap.value() == 70
    assert again.portfolio_tab._legs[0].weight_pct.value() == 60.0
    assert again.factor_tab.symbol.currentText() == "au0"
    assert again.factor_tab.train_ratio.value() == 0.7
    assert again.factor_tab.fact_checks[0][1].isChecked() == want_checked

    counter = SimCounterPage(context)
    counter.symbol_edit.setText("au2702")
    counter.last_edit.setText("2600")
    counter._page_state.flush()
    counter_again = SimCounterPage(context)
    assert counter_again.symbol_edit.text() == "au2702"
    assert counter_again.last_edit.text() == "2600"

    feed_stub = SimpleNamespace()
    overview = MarketOverviewPage(context, quote_feed=feed_stub)
    overview.watch_panel.table.item(0, 0).setText("au2702")
    overview._page_state.flush()
    overview_again = MarketOverviewPage(context, quote_feed=feed_stub)
    assert overview_again.watch_panel.symbols()[0] == "au2702"
