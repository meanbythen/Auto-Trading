"""K线图页布局精简回归：单行工具栏、无说明标题、图表与盘口占主体。"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    from src.qt_ui.theme.qss import apply_theme

    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    yield app


def _cfg(tmp_path: Path) -> dict:
    return {
        "_project_root": str(tmp_path),
        "data": {"source": "tq", "cache_dir": "klines"},
        "trade": {"symbol": "fu2703", "volume": 1},
        "risk": {"capital": 100_000, "sizing_mode": "fixed"},
        "strategy": {"engine": "ema_swing", "timeframe": "15", "symbols": ["fu2703"]},
    }


def test_chart_page_compact_single_row_toolbar(qapp, tmp_path: Path) -> None:
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QLabel

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

    page = ChartPage(AppContext(root=tmp_path, cfg=_cfg(tmp_path)))
    try:
        page.resize(1024, 720)
        page.show()
        for _ in range(5):
            qapp.processEvents()

        controls = (
            page.symbol_box,
            page.period_box,
            page.strategy_box,
            page.range_box,
            page.load_btn,
            page.backfill_btn,
            page.indicator_btn,
            page.signal_check,
            page.popout_btn,
            page.trade_desk_btn,
        )
        assert {widget.parentWidget() for widget in controls} == {page.toolbar_row_host}
        centers = [
            widget.mapTo(page, QPoint(0, widget.height() // 2)).y()
            for widget in controls
        ]
        assert max(centers) - min(centers) <= 2
        assert page.indicator_btn.text().startswith("指标设置")
        assert page.popout_btn.text() == "弹出"
        assert page.trade_desk_btn.geometry().right() <= page.toolbar_row_host.width()
        assert page.signal_check.geometry().right() <= page.toolbar_row_host.width()
        assert page.toolbar_card.height() <= 70
        assert page.chart.height() > page.toolbar_card.height() * 6
        assert page.chart.width() > 600

        for card in (
            page.toolbar_card,
            page.chart_card,
            page.quote_card,
            page.trade_card,
        ):
            assert card.title_label.text() == ""
            assert card.note_label.text() == ""
        # K线图页只保留当前合约盘口，全策略腿行情表已迁到「行情总览」。
        assert not hasattr(page, "watch_card")
        assert not hasattr(page, "quote_table")
        for hidden in (page.signal_label, page.status_label, page.hover_label):
            assert hidden.isHidden()

        visible_text = " ".join(
            label.text() for label in page.findChildren(QLabel) if label.isVisible()
        )
        for removed in (
            "行情图表",
            "时间轴按交易时段",
            "滚轮缩放",
            "空白槽位表示缺数据",
            "来自共享行情源",
            "最多关注 5 个合约",
            "来自策略腿里的合约",
            "配置关注共",
            "未占行",
            "常驻已登录时自动接管",
            "点击最新价或五档价格",
        ):
            assert removed not in visible_text
    finally:
        page.shutdown()


def test_candle_body_width_matches_compact_ratio() -> None:
    from src.qt_ui.widgets.kline_chart import _candle_body_width

    # 同花顺参照：60 根左右步距约 15px，实体约 11px、间距约 4px。
    assert _candle_body_width(15.5) == pytest.approx(11.16)
    assert 15.5 - _candle_body_width(15.5) < _candle_body_width(15.5) / 2
    # 24 根时步距约 36px，实体不再被 18px 上限卡住，间距小于实体一半。
    assert _candle_body_width(36.7) == pytest.approx(26.0)
    assert 36.7 - _candle_body_width(36.7) < _candle_body_width(36.7) / 2
    # 极窄步距至少留 1px 实体；极宽步距由 26px 上限兜底。
    assert _candle_body_width(0.5) == 1.0
    assert _candle_body_width(200.0) == 26.0


def test_chart_page_body_splitter_allows_resizing_chart_and_sidebar(
    qapp, tmp_path: Path
) -> None:
    from PySide6.QtCore import Qt

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

    page = ChartPage(AppContext(root=tmp_path, cfg=_cfg(tmp_path)))
    try:
        page.resize(1180, 760)
        page.show()
        for _ in range(5):
            qapp.processEvents()
        splitter = page.body_splitter
        assert splitter.orientation() == Qt.Orientation.Horizontal
        assert splitter.count() == 2
        assert splitter.widget(0) is page.chart_card
        assert splitter.widget(1) is page.right_scroll
        assert not splitter.childrenCollapsible()
        assert splitter.handleWidth() > 0
        assert page.right_scroll.minimumWidth() < page.right_scroll.width()
        assert page.right_scroll.maximumWidth() > page.right_scroll.width()

        before_chart = page.chart_card.width()
        before_right = page.right_scroll.width()
        splitter.setSizes([before_chart - 80, before_right + 80])
        for _ in range(3):
            qapp.processEvents()
        assert page.chart_card.width() < before_chart
        assert page.right_scroll.width() > before_right
    finally:
        page.shutdown()


def test_chart_page_trade_desk_opens_as_independent_window(
    qapp, tmp_path: Path
) -> None:
    from PySide6.QtCore import Qt

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

    page = ChartPage(AppContext(root=tmp_path, cfg=_cfg(tmp_path)))
    try:
        page.resize(1180, 760)
        page.show()
        for _ in range(5):
            qapp.processEvents()
        assert page.trade_desk_btn.text() == "操作台"
        assert not page.trade_desk.isVisible()
        assert page.trade_card.parentWidget() is page.trade_desk
        assert page.trade_panel.parentWidget() is page.trade_card
        right_scroll = page.right_scroll
        assert not right_scroll.isAncestorOf(page.trade_panel)

        page.trade_desk_btn.click()
        for _ in range(5):
            qapp.processEvents()
        desk = page.trade_desk
        assert desk.isVisible()
        assert desk.isWindow()
        assert desk.parentWidget() is page
        assert desk.windowTitle() == "操作台"
        assert desk.isSizeGripEnabled()
        flags = desk.windowFlags()
        assert flags & Qt.WindowType.WindowTitleHint
        assert flags & Qt.WindowType.WindowCloseButtonHint
        assert desk.maximumWidth() > desk.minimumWidth()
        assert desk.maximumHeight() > desk.minimumHeight()
        assert desk.width() == page.width()
        assert 180 <= desk.height() <= 250
        assert desk.height() < page.height()
        assert desk.card is page.trade_card
        assert abs(desk.frameGeometry().bottom() - page.frameGeometry().bottom()) <= 4
        for button in page.trade_panel._buttons:
            assert button.isVisible()
            assert button.width() >= button.sizeHint().width()
        assert page.connect_btn.isVisible()

        page.trade_desk_btn.click()
        for _ in range(3):
            qapp.processEvents()
        assert not desk.isVisible()
    finally:
        page.shutdown()


def test_trade_desk_is_freely_movable_resizable_and_keeps_geometry(
    qapp, tmp_path: Path
) -> None:
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

    page = ChartPage(AppContext(root=tmp_path, cfg=_cfg(tmp_path)))
    try:
        page.resize(1180, 760)
        page.show()
        for _ in range(5):
            qapp.processEvents()
        page.trade_desk_btn.click()
        for _ in range(5):
            qapp.processEvents()
        desk = page.trade_desk
        assert desk.width() == page.width()

        # 宽度不再锁死，位置和尺寸都可改，主窗口缩放后也不强制回写。
        desk.resize(1120, 200)
        qapp.processEvents()
        assert desk.width() == 1120
        assert desk.height() == 200
        desk.resize(1240, 230)
        desk.move(40, 60)
        qapp.processEvents()
        assert desk.width() == 1240
        assert desk.height() == 230
        assert desk.pos().x() == 40
        assert desk.pos().y() == 60

        page.resize(1260, 820)
        qapp.processEvents()
        assert desk.width() == 1240
        assert desk.height() == 230
        assert desk.pos().x() == 40
        assert desk.pos().y() == 60

        # 收起重开保留用户拖出来的位置和大小。
        page.trade_desk_btn.click()
        for _ in range(3):
            qapp.processEvents()
        assert not desk.isVisible()
        page.trade_desk_btn.click()
        for _ in range(3):
            qapp.processEvents()
        assert desk.isVisible()
        assert desk.width() == 1240
        assert desk.height() == 230
        assert desk.pos().x() == 40
        assert desk.pos().y() == 60

        # 切走 K 线页隐藏，回来恢复显示。
        page.hide()
        qapp.processEvents()
        assert not desk.isVisible()
        page.show()
        for _ in range(3):
            qapp.processEvents()
        assert desk.isVisible()
    finally:
        page.shutdown()


def test_chart_page_persists_controls_across_restart(qapp, tmp_path: Path) -> None:
    from src.data.periods import period_label
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

    page1 = ChartPage(AppContext(root=tmp_path, cfg=_cfg(tmp_path)))
    try:
        page1.symbol_box.setCurrentText("lh2703")
        page1.period_box.setCurrentText(period_label("5"))
        page1.range_box.blockSignals(True)
        page1.range_box.setCurrentIndex(3)  # 60 天
        page1.range_box.blockSignals(False)
        page1.set_indicators(["EMA5", "EMA120", "BOLL"])
        page1.signal_check.setChecked(True)
        page1.strategy_box.setCurrentIndex(page1.strategy_box.findData("dual_ma"))
    finally:
        page1.shutdown()

    state_path = tmp_path / "data" / "chart_page_state.json"
    assert state_path.exists()
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["symbol"] == "lh2703"
    assert state["period"] == "5"
    assert state["range_days"] == 60
    assert state["indicators"] == ["EMA5", "EMA120", "BOLL"]
    assert state["strategy_signals"] is True
    assert state["strategy"] == "dual_ma"

    page2 = ChartPage(AppContext(root=tmp_path, cfg=_cfg(tmp_path)))
    try:
        assert page2._current_symbol() == "lh2703"
        assert page2._current_period() == "5"
        assert page2._range_days() == 60
        assert page2.selected_indicators() == ("EMA5", "EMA120", "BOLL")
        assert page2.signal_check.isChecked()
        assert page2._selected_strategy_override() == "dual_ma"
    finally:
        page2.shutdown()


def test_chart_page_auto_saves_after_control_change(qapp, tmp_path: Path) -> None:
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

    page = ChartPage(AppContext(root=tmp_path, cfg=_cfg(tmp_path)))
    try:
        page.set_indicators(["EMA20"])
        state_path = tmp_path / "data" / "chart_page_state.json"
        deadline = time.time() + 2.0
        while time.time() < deadline:
            qapp.processEvents()
            if state_path.exists():
                break
            time.sleep(0.02)
        assert state_path.exists()
        state = json.loads(state_path.read_text(encoding="utf-8"))
        assert state["indicators"] == ["EMA20"]
    finally:
        page.shutdown()


def test_chart_page_restores_empty_selection_and_ignores_corrupt_state(
    qapp, tmp_path: Path
) -> None:
    from src.data.chart_indicators import DEFAULT_INDICATORS
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    state_path = data_dir / "chart_page_state.json"
    state_path.write_text(
        json.dumps({"indicators": [], "strategy_signals": False}), encoding="utf-8"
    )
    page = ChartPage(AppContext(root=tmp_path, cfg=_cfg(tmp_path)))
    try:
        assert page.selected_indicators() == ()
        assert not page.signal_check.isChecked()
    finally:
        page.shutdown()

    state_path.write_text("{broken json", encoding="utf-8")
    page2 = ChartPage(AppContext(root=tmp_path, cfg=_cfg(tmp_path)))
    try:
        assert page2.selected_indicators() == DEFAULT_INDICATORS
        assert page2._current_symbol() == "fu2703"
    finally:
        page2.shutdown()


def test_chart_page_popout_multiple_independent_windows(qapp, tmp_path: Path) -> None:
    from PySide6.QtCore import Qt

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

    page = ChartPage(AppContext(root=tmp_path, cfg=_cfg(tmp_path)))
    try:
        page.resize(1200, 800)
        page.show()
        for _ in range(5):
            qapp.processEvents()
        page.strategy_box.setCurrentIndex(page.strategy_box.findData("dual_ma"))
        qapp.processEvents()
        assert page._selected_strategy_override() == "dual_ma"

        page.popout_btn.click()
        qapp.processEvents()
        page.popout_btn.click()
        qapp.processEvents()
        assert len(page._float_windows) == 2
        w1, w2 = page._float_windows
        assert w1 is not w2 and w1.page is not w2.page and w1.page is not page
        for win in (w1, w2):
            assert win.isVisible()
            assert win.windowFlags() & Qt.WindowType.WindowMaximizeButtonHint
            assert win.windowFlags() & Qt.WindowType.WindowMinimizeButtonHint
            assert win.page._persist_state is False
            assert win.page._current_symbol() == "fu2703"
            assert win.page._selected_strategy_override() == "dual_ma"
            assert win.windowTitle().startswith("K线图 - fu2703")
            # 独立窗口同样保留右侧当前合约盘口，不再带全策略腿行情表。
            assert win.page.right_scroll.isVisible()
            assert win.page.quote_card.isVisible()
            assert not hasattr(win.page, "watch_card")
            assert win.page.popout_btn.isHidden()
            assert win.page.trade_desk_btn.isHidden()
        owners = {page._quote_owner, w1.page._quote_owner, w2.page._quote_owner}
        assert len(owners) == 3

        # 第一个独立窗口改合约/周期/策略，不影响主页面和第二个窗口。
        w1.page.symbol_box.setCurrentText("lh2703")
        w1.page.load_chart(symbol="lh2703", period="5", reset_view=True)
        w1.page.strategy_box.setCurrentIndex(w1.page.strategy_box.findData("ema_swing"))
        qapp.processEvents()
        assert w1.page._current_symbol() == "lh2703"
        assert w1.page._current_period() == "5"
        assert w1.page._selected_strategy_override() == "ema_swing"
        assert "lh2703" in w1.windowTitle() and "均线波段" in w1.windowTitle()
        assert page._current_symbol() == "fu2703"
        assert page._selected_strategy_override() == "dual_ma"
        assert w2.page._current_symbol() == "fu2703"
        assert w2.page._selected_strategy_override() == "dual_ma"

        # 关掉其中一个，另一个继续独立存在。
        w1.close()
        qapp.processEvents()
        assert len(page._float_windows) == 1
        assert w2.isVisible()
    finally:
        page.shutdown()
    assert page._float_windows == []


def test_chart_trade_desk_minimize_collapses_to_toolbar_restore(qapp, tmp_path: Path) -> None:
    from PySide6.QtTest import QTest

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

    page = ChartPage(AppContext(root=tmp_path, cfg=_cfg(tmp_path)))
    try:
        page.resize(1100, 720)
        page.show()
        qapp.processEvents()
        page.trade_desk_btn.click()
        qapp.processEvents()
        desk = page.trade_desk
        assert desk.isVisible()
        assert page.trade_desk_btn.text() == "操作台"

        # 原系统最小化改为收起：不再进入任务栏缩略图，工具栏按钮变为高亮「恢复」。
        desk.showMinimized()
        QTest.qWait(40)
        qapp.processEvents()
        assert desk.collapsed
        assert not desk.isVisible()
        assert not desk.isMinimized()
        assert page.trade_desk_btn.text() == "恢复"
        assert bool(page.trade_desk_btn.property("restore")) is True

        # 切走再切回 K 线页，仍保持收起状态并显示恢复按钮，不会自动弹出。
        page.hide()
        qapp.processEvents()
        page.show()
        qapp.processEvents()
        assert not desk.isVisible()
        assert page.trade_desk_btn.text() == "恢复"

        page.trade_desk_btn.click()
        qapp.processEvents()
        assert desk.isVisible()
        assert not desk.collapsed
        assert not desk.isMinimized()
        assert page.trade_desk_btn.text() == "操作台"
        assert bool(page.trade_desk_btn.property("restore")) is False
    finally:
        page.shutdown()


def test_chart_page_hides_top_title_bar(qapp, tmp_path: Path) -> None:
    from src.qt_ui.app import MainWindow
    from src.qt_ui.context import AppContext

    window = MainWindow(AppContext(root=tmp_path, cfg=_cfg(tmp_path)))
    try:
        window.resize(1024, 720)
        window.show()
        window.navigate("chart")
        for _ in range(5):
            qapp.processEvents()
        assert window.stack.currentWidget() is window._pages["chart"]
        assert not window._top_bar.isVisible()
        assert window.page_subtitle.text() == ""

        window.navigate("run")
        for _ in range(5):
            qapp.processEvents()
        assert window._top_bar.isVisible()
        assert window.page_title.text() == "运行"
    finally:
        window.close()
