"""Qt 外壳冒烟：offscreen 下建窗口、切页、配置页腿与模块。"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest


MIN_CFG = {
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


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    from src.qt_ui.theme.qss import apply_theme

    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    yield app


def test_main_window_shell_and_config_page(qapp, tmp_path) -> None:
    from src.qt_ui.app import MainWindow
    from src.qt_ui.context import AppContext

    context = AppContext(root=tmp_path, cfg=MIN_CFG)
    window = MainWindow(context)
    window.resize(1200, 800)
    window.show()
    qapp.processEvents()

    # 定时刷新会重复输出同样的日志；内容没变时只保留第一条。
    dedupe_seen: list[str] = []
    context.bridge.log_line.connect(dedupe_seen.append)
    context.emit_log("重复测试：柜台没有变化")
    context.emit_log("重复测试：柜台没有变化")
    assert dedupe_seen.count("重复测试：柜台没有变化") == 1
    context.emit_log("重复测试：柜台有变化")
    assert dedupe_seen.count("重复测试：柜台有变化") == 1

    assert set(window._pages) == {
        "run",
        "account_analysis",
        "desk",
        "accounts",
        "config",
        "rule_editor",
        "research_backtest",
        "research_cross",
        "research_optimize",
        "research_review",
        "research_factor",
        "research_governance",
        "data",
    }
    assert window.sidebar.keys() == [
        "run",
        "account_analysis",
        "desk",
        "accounts",
        "config",
        "rule_editor",
        "research_backtest",
        "research_cross",
        "research_optimize",
        "research_review",
        "research_factor",
        "research_governance",
        "data",
    ]

    # 策略研究拆成六个独立页，不能退回占位页或混排页签。
    assert [
        type(window._pages[key]).__name__
        for key in (
            "research_backtest",
            "research_cross",
            "research_optimize",
            "research_review",
            "research_factor",
            "research_governance",
        )
    ] == [
        "ResearchBacktestPage",
        "CrossTestPage",
        "ResearchOptimizePage",
        "ReviewPage",
        "FactorMiningPage",
        "GovernancePage",
    ]
    for key in (
        "research_backtest",
        "research_cross",
        "research_optimize",
        "research_review",
        "research_factor",
        "research_governance",
    ):
        window.navigate(key)
        qapp.processEvents()

    cross = window._pages["research_cross"]
    assert cross.symbol_list.count() >= 1
    assert cross.engine_list.count() >= 1
    assert cross.period_list.count() >= 1
    assert cross._date_range() == ("", "")

    review = window._pages["research_review"]
    values = review._read_form()
    assert values is not None and values["symbol"] == "fu2701"

    factor = window._pages["research_factor"]
    assert factor._target_symbols() == ["fu2701"]

    governance = window._pages["research_governance"]
    governance.hyp_title.setText("冒烟假设")
    governance.hyp_statement.setText("验证治理页能登记")
    governance._register_hypothesis()
    assert "已登记" in governance.hyp_status.text()
    assert "冒烟假设" in governance.hyp_output.toPlainText()

    # 左侧是可折叠的树：收起分组后子项隐藏，从菜单导航过去会自动展开。
    assert window.sidebar.group_names() == ["监控", "交易", "策略研究", "数据"]
    window.sidebar.set_group_open("交易", False)
    qapp.processEvents()
    assert not window.sidebar.is_group_open("交易")
    assert not window.sidebar.button("config").isVisible()
    window.navigate("config")
    qapp.processEvents()
    assert window.sidebar.is_group_open("交易")
    assert window.sidebar.button("config").isVisible()
    assert window.sidebar.button("config").isChecked()
    assert not window.sidebar.button("run").isChecked()

    window.navigate("config")
    qapp.processEvents()
    page = window._pages["config"]
    assert len(page._cards) == 1
    assert page._cards[0].symbol_text() == "fu2701"
    assert page._cards[0].engine_code() == "ema_swing"
    assert page.param_panel.form.section == "ema_swing"

    card = page._cards[0]
    card.add_module("risk")
    card.add_module("stop")
    card.add_module("flatten")
    qapp.processEvents()
    modules = card.module_values()
    assert set(modules) == {"risk", "stop", "flatten"}
    assert modules["risk"]["sizing_mode"] == "risk_pct"
    assert modules["flatten"]["flatten_at_close"] is False

    data = card.collect()
    assert data["params"]["ema_swing"]["stop_atr_mult"] == 3.0
    assert set(data["modules"]) == {"risk", "stop", "flatten"}

    # 运行页：待命时是「启动常驻」，运行态由 refresh 切成「停止常驻」。
    run_page = window._pages["run"]
    assert run_page.toggle_btn.text() == "启动常驻"
    assert run_page.toggle_btn.objectName() == "Primary"

    # 状态卡颜色：运行中/已连接绿色，未连接红色；持仓多红空绿。
    run_page._refresh_run_card({}, True)
    assert "#30D158" in run_page._cards["run"][0].styleSheet()
    run_page._refresh_channel_card(
        {"trade": {"executor": "ctp"}},
        {"ctp_ready": True, "ctp_user": "10001", "dry_run": False},
        True,
    )
    assert "#30D158" in run_page._cards["channel"][0].styleSheet()
    run_page._refresh_channel_card(
        {"trade": {"executor": "ctp"}},
        {"ctp_ready": False, "ctp_error": "登录失败", "dry_run": False},
        True,
    )
    assert "#FF453A" in run_page._cards["channel"][0].styleSheet()
    long_html = run_page._position_detail(
        [{"symbol": "fu2701", "side": "long", "volume": 1, "entry_price": 2500}]
    )
    short_html = run_page._position_detail(
        [{"symbol": "fu2701", "side": "short", "volume": 1, "entry_price": 2500}]
    )
    assert "#FF453A" in long_html and "多" in long_html
    assert "#30D158" in short_html and "空" in short_html

    # 腿周期改完切页会自动落盘，运行页按新周期显示。
    card.timeframe.setCurrentText("5分钟")
    assert page._dirty
    window.navigate("run")
    qapp.processEvents()
    assert not page._dirty
    assert run_page._cards["cycle"][0].text() == "5分"

    # 其余页面都应已迁移成真实页面（占位页只在初始化失败时兜底）。
    from src.qt_ui.pages.desk_page import DeskPage
    from src.qt_ui.pages.placeholder import PlaceholderPage

    for key in window._pages:
        window.navigate(key)
        qapp.processEvents()
        assert not isinstance(window._pages[key], PlaceholderPage), key
        assert window.stack.currentWidget() is window._pages[key]

    window.navigate("account_analysis")
    qapp.processEvents()
    accounts = window._pages["account_analysis"]
    assert accounts.counter_positions.columnCount() == 11
    assert accounts.counter_positions.horizontalHeaderItem(10).text() == "操作"
    combo = accounts._position_action_widget("fu2701", "")
    assert combo.placeholderText() == "选择"
    assert [combo.itemText(i) for i in range(combo.count())] == ["接管", "不接管"]

    window.navigate("accounts")
    qapp.processEvents()
    credentials = window._pages["accounts"]
    assert credentials.table.columnCount() == 7
    assert credentials.current_label.text().startswith("当前使用")
    assert credentials.set_current_btn.text() == "设为当前账号"
    assert credentials.new_account_btn.text() == "新增账号"
    assert credentials.edit_connection_btn.text() == "编辑连接"

    window.navigate("desk")
    qapp.processEvents()
    assert isinstance(window.current_page(), DeskPage)
    desk = window._pages["desk"]
    assert "常驻未启动" in desk.hint.text()
    # 旧版交易台上半区：5 行盘口、操作账含自测选项、连接与全部操作按钮。
    assert desk.quote_table.rowCount() == 5
    assert desk.quote_table.columnCount() == 9
    assert desk.connect_btn.text() == "连接登录"
    options = [desk.kind_combo.itemText(i) for i in range(desk.kind_combo.count())]
    assert "程序自测仿真柜台" in options
    for name in (
        "连接登录",
        "刷新持仓",
        "刷新委托",
        "刷新成交",
        "买开",
        "卖开",
        "买平",
        "卖平",
        "平仓",
        "反手",
        "撤选中委托",
        "全撤未成交",
        "暂停报单",
        "恢复报单",
        "错误合约",
        "错误价位",
        "超过手数",
    ):
        assert name in desk._action_buttons

    window.close()
    qapp.processEvents()


def test_click_second_leg_header_selects_it(qapp, tmp_path) -> None:
    """点第二条腿的标题即可选中并展开，右侧参数面板跟着切到该腿。"""
    import copy

    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.config_page import ConfigPage

    cfg = copy.deepcopy(MIN_CFG)
    second = copy.deepcopy(cfg["strategy"]["legs"][0])
    second["symbol"] = "fu2703"
    second["timeframe"] = "30"
    second["trail_timeframe"] = "30"
    second["params"] = {"ema_swing": {"stop_atr_mult": 2.0}}
    cfg["strategy"]["legs"].append(second)
    cfg["strategy"]["symbols"] = ["fu2701", "fu2703"]

    page = ConfigPage(AppContext(root=tmp_path, cfg=cfg))
    page.resize(900, 700)
    page.show()
    qapp.processEvents()
    assert len(page._cards) == 2
    first, second_card = page._cards
    assert page.active is first

    QTest.mouseClick(second_card.title_label, Qt.LeftButton)
    qapp.processEvents()
    assert page.active is second_card
    assert second_card.active_tag.isVisible()
    assert not first.active_tag.isVisible()
    assert second_card.content.isVisible()
    assert "fu2703" in page.param_panel.title.text()
    assert page.param_panel.form.values()["stop_atr_mult"] == 2.0
    page.close()
    qapp.processEvents()


def test_wheel_guard_scrolls_page_not_setting(qapp) -> None:
    """设置项上的滚轮不改变选中/数值，只滚外层页面。"""
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import (
        QApplication,
        QComboBox,
        QLabel,
        QScrollArea,
        QSpinBox,
        QVBoxLayout,
        QWidget,
    )

    from src.qt_ui.widgets.wheel_guard import install_wheel_guard

    install_wheel_guard()
    area = QScrollArea()
    area.resize(260, 140)
    content = QWidget()
    layout = QVBoxLayout(content)
    combo = QComboBox()
    combo.addItems(["a", "b", "c"])
    layout.addWidget(combo)
    spin = QSpinBox()
    spin.setRange(0, 100)
    spin.setValue(5)
    layout.addWidget(spin)
    for _ in range(20):
        layout.addWidget(QLabel("行"))
    area.setWidget(content)
    area.show()
    qapp.processEvents()

    bar = area.verticalScrollBar()

    def wheel_over(widget) -> None:
        event = QWheelEvent(
            QPointF(5, 5),
            QPointF(5, 5),
            QPoint(0, 0),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(widget, event)
        qapp.processEvents()

    bar.setValue(0)
    wheel_over(combo)
    assert combo.currentIndex() == 0
    assert bar.value() > 0

    bar.setValue(0)
    wheel_over(spin)
    assert spin.value() == 5
    assert bar.value() > 0
    area.close()
    qapp.processEvents()
