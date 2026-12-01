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


def test_main_window_shell_and_config_page(qapp, tmp_path, monkeypatch) -> None:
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
        "risk_manage",
        "rule_editor",
        "research_backtest",
        "research_cross",
        "research_optimize",
        "research_review",
        "research_factor",
        "research_governance",
        "data",
        "sim_counter",
        "test_go_live",
        "test_once",
        "test_order",
        "test_full",
    }
    assert window.sidebar.keys() == [
        "run",
        "account_analysis",
        "desk",
        "accounts",
        "config",
        "risk_manage",
        "rule_editor",
        "research_backtest",
        "research_cross",
        "research_optimize",
        "research_review",
        "research_factor",
        "research_governance",
        "data",
        "test_go_live",
        "sim_counter",
        "test_once",
        "test_order",
        "test_full",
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
    assert window.sidebar.group_names() == ["监控", "交易", "策略研究", "数据", "测试工具"]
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

    # 恢复出厂设置：可编辑项回默认，账户/连接/路径/本金保留。
    from src.qt_ui.pages.config_page import factory_config

    assert page.reset_btn.text() == "恢复出厂设置"
    assert page.splitter.widget(1).minimumWidth() >= 360
    page.splitter.setSizes([820, 480])
    qapp.processEvents()
    page.save()
    qapp.processEvents()
    assert window.context.cfg["ui"]["config_splitter"] == page.splitter.sizes()

    # 全局风控统一在「风控管理」页设置，状态卡读的就是这里保存的值。
    risk_page = window._pages["risk_manage"]
    risk_page.capital.setValue(120_000)
    risk_page.max_loss.setValue(6_000)
    risk_page.risk_pct.setValue(0.6)
    risk_page.margin_pct.setValue(70)
    risk_page.kelly_enabled.setChecked(True)
    risk_page.kelly_source.setCurrentText("手填")
    risk_page.kelly_win.setText("46")
    risk_page.kelly_payoff.setText("1.2")
    risk_page.dyn_dd_half.setValue(4.5)
    risk_page.max_volume.setValue(10)
    assert risk_page._dirty
    risk_page.save()
    qapp.processEvents()
    assert not risk_page._dirty
    risk = window.context.cfg["risk"]
    assert risk["capital"] == 120_000
    assert risk["max_daily_loss"] == 6_000
    assert risk["risk_per_trade_pct"] == 0.6
    assert risk["margin_usage_pct"] == 70
    assert risk["kelly"]["enabled"] is True
    assert risk["kelly"]["auto_from_ledger"] is False
    assert risk["kelly"]["win_rate_pct"] == 46
    assert risk["dynamic"]["dd_half_pct"] == 4.5
    assert window.context.cfg["trade"]["ctp"]["max_order_volume"] == 10

    current = window.context.cfg
    example = {
        "dry_run": True,
        "strategy": {"legs": [{"symbol": "bu2701"}]},
        "risk": {
            "capital": 1_000_000,
            "risk_per_trade_pct": 0.5,
            "contracts": {"X": {"margin": 1}},
        },
        "trade": {
            "symbol": "bu",
            "executor": "sim",
            "ctp": {"max_order_volume": 1, "ctp_profiles": {"p": {"user_id": "1"}}},
        },
        "data": {"source": "tq"},
        "app": {"path": "x"},
        "account": {"dir": "z"},
    }
    merged = factory_config(current, example)
    assert merged["risk"]["risk_per_trade_pct"] == 0.5
    assert merged["risk"]["capital"] == current["risk"]["capital"]
    assert merged["trade"]["ctp"]["max_order_volume"] == 1
    assert merged["trade"]["symbol"] == "bu"
    assert merged["strategy"] == example["strategy"]
    for key in ("contracts", "data", "app", "account"):
        if key in current.get("risk", {}):
            assert merged["risk"][key] == current["risk"][key]
        elif key in current:
            assert merged[key] == current[key]
    old_profiles = (current.get("trade") or {}).get("ctp", {}).get("ctp_profiles")
    if old_profiles is not None:
        assert merged["trade"]["ctp"]["ctp_profiles"] == old_profiles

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
    # 单次扫描已整体移到「测试工具 → 试跑一轮信号」，运行页不再保留重复入口。
    assert not hasattr(run_page, "once_btn")

    # 模拟开关在运行页：取消即实盘并写回配置，勾回模拟。
    assert run_page.dry_run_check.isChecked() is True
    run_page.dry_run_check.setChecked(False)
    qapp.processEvents()
    assert window.context.cfg["dry_run"] is False
    assert "实盘" in run_page.dry_run_hint.text()
    # 模拟/实盘只是两种模式，统一用高亮蓝，不用绿/红让人误判通道状态。
    assert "#0A84FF" in run_page.dry_run_hint.styleSheet()
    assert "#30D158" not in run_page.dry_run_hint.styleSheet()
    assert "#FF453A" not in run_page.dry_run_hint.styleSheet()
    run_page.dry_run_check.setChecked(True)
    qapp.processEvents()
    assert window.context.cfg["dry_run"] is True
    assert "模拟" in run_page.dry_run_hint.text()
    assert "#0A84FF" in run_page.dry_run_hint.styleSheet()
    assert "#30D158" not in run_page.dry_run_hint.styleSheet()

    # 运行中：开关只读，提示本次按哪种模式跑；刷新不能抛异常打断状态卡。
    run_page._refresh_controls({"dry_run": True}, True)
    assert not run_page.dry_run_check.isEnabled()
    assert "运行中" in run_page.dry_run_hint.text() and "模拟" in run_page.dry_run_hint.text()
    run_page._refresh_controls({"dry_run": False}, True)
    assert "实盘" in run_page.dry_run_hint.text()
    run_page._refresh_controls({"dry_run": True}, False)
    assert run_page.dry_run_check.isEnabled()

    # 旧版「暂停报单」迁移为启动按钮旁的按钮：运行中可点，文字随暂停状态切换。
    class _FakeBot:
        is_running = True

        def __init__(self) -> None:
            self.orders_paused = False

        def set_orders_paused(self, paused: bool) -> None:
            self.orders_paused = bool(paused)

        def status_snapshot(self) -> dict:
            return {}

        def positions_snapshot(self) -> dict:
            return {}

        def stop(self) -> None:
            pass

    fake_bot = _FakeBot()
    original_bot = window.context.worker.bot
    window.context.worker.bot = fake_bot
    run_page.refresh()
    assert run_page.pause_btn.isEnabled()
    assert run_page.pause_btn.text() == "暂停报单"
    assert run_page.pause_btn.objectName() == "Danger"
    run_page.pause_btn.click()
    qapp.processEvents()
    assert fake_bot.orders_paused is True
    assert run_page.pause_btn.text() == "恢复报单"
    assert run_page.pause_btn.objectName() == "Primary"
    run_page.pause_btn.click()
    qapp.processEvents()
    assert fake_bot.orders_paused is False
    assert run_page.pause_btn.text() == "暂停报单"
    assert run_page.pause_btn.objectName() == "Danger"
    window.context.worker.bot = original_bot
    run_page.refresh()
    assert not run_page.pause_btn.isEnabled()
    assert run_page.pause_btn.objectName() == "Ghost"

    # 状态卡颜色：运行中/已连接绿色，未连接红色；持仓多红空绿。
    run_page._refresh_run_card({}, True)
    assert "#30D158" in run_page._cards["run"][0].styleSheet()
    run_page._refresh_channel_card(
        {"trade": {"executor": "ctp"}},
        {"ctp_ready": True, "ctp_user": "10001", "dry_run": False},
        True,
    )
    assert "#30D158" in run_page._cards["channel"][0].styleSheet()
    # 账号由「当前账户」卡展示，执行通道连上后不再重复「真实 10001」。
    assert run_page._cards["channel"][1].text() == ""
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

    # 腿周期改完切页会自动落盘；策略引擎卡按腿显示「合约·策略·周期」。
    card.timeframe.setCurrentText("5分钟")
    assert page._dirty
    window.navigate("run")
    qapp.processEvents()
    assert not page._dirty
    assert run_page._cards["engine"][0].text() == "1 条腿"
    assert "fu2701" in run_page.engine_legs_text()
    assert "均线波段" in run_page.engine_legs_text()
    assert "5分" in run_page.engine_legs_text()
    # 关注品种/信号周期不再单独占卡：品种去重信息随策略腿展示，周期并入策略引擎。
    assert "symbols" not in run_page._cards
    assert "cycle" not in run_page._cards
    assert "account" in run_page._cards

    # 两条腿时汇总用小字，主体逐条显示最关键信息。
    run_page._refresh_engine_card(
        {
            "strategy": {
                "legs": [
                    {"symbol": "fu2701", "engine": "ema_swing", "timeframe": "15"},
                    {"symbol": "lh2703", "engine": "multi_factor", "timeframe": "30"},
                ]
            }
        },
        {},
    )
    assert run_page._cards["engine"][0].text() == "2 条腿"
    assert "fu2701 · 均线波段 · 信号 15分 · 止损 15分" in run_page.engine_legs_text()
    assert "lh2703 · 多因子CTA（加权打分） · 信号 30分 · 止损 30分" in run_page.engine_legs_text()

    # 风控卡：待命大字写「待命」，资金与上限在小字；运行中当日盈亏升为主位大字。
    run_page._refresh_risk_card(
        {
            "risk": {
                "capital": 100_000,
                "max_daily_loss": 5_000,
                "risk_per_trade_pct": 0.8,
                "margin_usage_pct": 80,
            }
        },
        {},
        False,
    )
    assert run_page._cards["risk"][0].text() == "待命"
    risk_text = run_page._cards["risk"][1].text()
    assert "资金 10.0 万" in risk_text
    assert "单日最大亏损 5,000" in risk_text
    assert "单笔风险 0.8%" in risk_text and "保证金 80%" in risk_text
    run_page._refresh_risk_card(
        {"risk": {"capital": 100_000, "max_daily_loss": 5_000}},
        {"halted": True, "halt_reason": "当日亏损超限", "daily_pnl": -5_200},
        True,
    )
    assert "已熔断：当日亏损超限" in run_page._cards["risk"][1].text()
    # 非 CTP 账是当日已实现累计（含手续费）；CTP 账跟柜台动态权益（含浮盈）。
    assert run_page._cards["risk"][0].text() == "当日累计盈亏 -5,200"
    # 国内交易习惯：亏损绿、盈利红；通道正常/故障仍绿/红。
    assert "#30D158" in run_page._cards["risk"][0].styleSheet()
    monkeypatch.setattr(run_page, "_account_funded_by_ctp", lambda: True)
    run_page._refresh_risk_card(
        {"risk": {"capital": 100_000, "max_daily_loss": 5_000}},
        {"daily_pnl": 120},
        True,
    )
    assert run_page._cards["risk"][0].text() == "当日动态盈亏 +120"
    assert "#FF453A" in run_page._cards["risk"][0].styleSheet()
    monkeypatch.setattr(run_page, "_account_funded_by_ctp", lambda: False)
    # 10 万以下不给「万」，直接写实际金额。
    run_page._refresh_risk_card({"risk": {"capital": 40_279.11}}, {}, False)
    assert "资金 40,279.11 元" in run_page._cards["risk"][1].text()

    # 执行通道只讲通道/连接；当日盈亏只在风控卡出现，不再并入这里。
    run_page._refresh_channel_card(
        {"trade": {"executor": "ctp"}, "data": {"source": "tq"}, "dry_run": False},
        {"daily_pnl": -112},
        True,
    )
    assert run_page._cards["channel"][0].text() == "CTP 连接中"
    assert "今日" not in run_page._cards["channel"][0].text()
    assert "今日" not in run_page._cards["channel"][1].text()
    assert "数据源" not in run_page._cards["channel"][1].text()
    # 数据源健康行与 CTP 主状态同级，按 market_health 聚合成彩色状态。
    assert run_page.channel_data_label.text() == "行情数据源 天勤 检测中"

    run_page._refresh_channel_card(
        {"trade": {"executor": "ctp"}, "data": {"source": "tq"}},
        {"market_health": {"fu2701|15": {"status": "ok", "source": "tq"}}},
        True,
    )
    assert run_page.channel_data_label.text() == "行情数据源 天勤 正常"
    assert "#30D158" in run_page.channel_data_label.styleSheet()

    run_page._refresh_channel_card(
        {"trade": {"executor": "ctp"}, "data": {"source": "tq"}},
        {
            "market_health": {
                "fu2701|15": {"status": "stale", "signal_bar_age_minutes": 12.5}
            }
        },
        True,
    )
    assert run_page.channel_data_label.text() == "行情数据源 天勤 延迟"
    assert "#FF9F0A" in run_page.channel_data_label.styleSheet()

    run_page._refresh_channel_card(
        {"trade": {"executor": "ctp"}, "data": {"source": "tq"}},
        {"market_health": {"fu2701|15": {"status": "error", "error": "连接断开"}}},
        True,
    )
    assert run_page.channel_data_label.text() == "行情数据源 天勤 异常"
    assert "#FF453A" in run_page.channel_data_label.styleSheet()
    assert "连接断开" in run_page.channel_data_label.toolTip()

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


def test_sim_counter_page_renders_snapshot(qapp, tmp_path) -> None:
    """测试工具页只读渲染柜台快照；刷新不能改配置或触发报单。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.sim_counter_page import SimCounterPage

    context = AppContext(root=tmp_path, cfg=MIN_CFG)
    page = SimCounterPage(context)
    page._paint(
        {
            "service": "auto-trading-program-self-test-counter",
            "protocol": 1,
            "host": "127.0.0.1",
            "port": 47653,
            "connections": 1,
            "scenario_label": "柜台拒单",
            "follow_tq": False,
            "follow_updated": "",
            "account": {"balance": 1_020_000, "available": 990_000, "margin": 30_000},
            "orders": [
                {
                    "order_ref": "00000001",
                    "symbol": "fu2701",
                    "direction": "0",
                    "offset": "0",
                    "price": 2500,
                    "volume": 1,
                    "filled": 1,
                    "status_code": "0",
                    "message": "全部成交",
                }
            ],
            "trades": [
                {
                    "trade_id": "ST00000001",
                    "trade_time": "09:01:02",
                    "symbol": "fu2701",
                    "direction": "0",
                    "offset": "0",
                    "price": 2500,
                    "volume": 1,
                }
            ],
            "positions": [
                {
                    "symbol": "fu2701",
                    "direction": "2",
                    "today": 1,
                    "yesterday": 0,
                    "use_margin": 3000,
                }
            ],
            "instruments": [
                {
                    "symbol": "fu2701",
                    "last": 2500,
                    "bid": 2499,
                    "ask": 2501,
                    "upper": 2750,
                    "lower": 2250,
                }
            ],
            "events": [{"ts": "2026-12-01T09:01:02", "kind": "trade", "message": "测试事件"}],
        }
    )

    assert page.status_label.text().startswith("运行中")
    assert "权益 1,020,000.00" in page.account_label.text()
    assert page.scenario_combo.currentText() == "柜台拒单"
    assert page.orders_table.rowCount() == 1
    assert page.orders_table.item(0, 5).text() == "全部成交"
    assert page.trades_table.item(0, 5).text() == "ST00000001"
    assert page.positions_table.item(0, 1).text() == "多"
    assert page.quotes_table.item(0, 3).text() == "2501"
    assert page.events_table.item(0, 2).text() == "测试事件"
    assert not page.follow_check.isChecked()

    page.shutdown()
    assert not page._timer.isActive()


def test_other_test_tool_pages(qapp, tmp_path) -> None:
    """试跑一轮、点击下单、完整自检三个页：入口存在且不会自动执行危险动作。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.full_self_test_page import FullSelfTestPage
    from src.qt_ui.pages.order_simulator_page import OrderSimulatorPage
    from src.qt_ui.pages.run_once_page import RunOncePage

    context = AppContext(root=tmp_path, cfg=MIN_CFG)

    run_once = RunOncePage(context)
    run_once._refresh()
    assert run_once.run_btn.text() == "试跑一轮"
    assert run_once.run_btn.isEnabled()
    assert "模拟" in run_once.summary_label.text()
    assert "fu2701" in run_once.summary_label.text()

    order = OrderSimulatorPage(context)
    assert order.symbol_edit.text() == "fu2701"
    assert order.coord_btn.text() == "标定点击坐标"
    assert isinstance(order.read_request(), str)  # 价格为空时不发请求
    order.price_edit.setText("2400")
    request = order.read_request()
    assert not isinstance(request, str)
    assert (request.symbol, request.volume, request.price) == ("fu2701", 1, 2400.0)

    full = FullSelfTestPage(context)
    assert full.run_btn.text() == "开始完整自检"
    assert full.state_label.text() == "待命"
    assert not full.stop_btn.isEnabled()

    run_once.shutdown()
    full.shutdown()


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


def test_run_page_engine_shows_trail_period(qapp, tmp_path) -> None:
    """策略腿同时显示信号周期和止损周期。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.run_page import RunPage

    page = RunPage(AppContext(root=tmp_path, cfg=MIN_CFG))
    page._refresh_engine_card(
        {
            "strategy": {
                "legs": [
                    {
                        "symbol": "fu2701",
                        "engine": "ema_swing",
                        "timeframe": "15",
                        "trail_timeframe": "60",
                    }
                ]
            }
        },
        {},
    )
    text = page.engine_legs_text()
    assert "信号 15分" in text
    assert "止损 60分" in text


def test_run_page_notice_card(qapp, tmp_path) -> None:
    """运行提示卡：有异常才显示，空快照隐藏。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.run_page import RunPage

    page = RunPage(AppContext(root=tmp_path, cfg=MIN_CFG))
    page._refresh_notices({}, False)
    assert page.notice_card.isHidden()

    page._refresh_notices(
        {
            "halted": True,
            "halt_reason": "日亏",
            "unprotected_resume": True,
            "reconcile": {"queried": False},
            "manual_holdings": {"rb2610": {}},
            "frozen_symbols": ["fu2701"],
        },
        True,
    )
    text = page.notice_label.text()
    for keyword in ("已熔断", "恢复前不报单", "对账暂不可用", "手工持仓", "冻结品种"):
        assert keyword in text
    assert not page.notice_card.isHidden()

    page._refresh_notices({}, True)
    assert page.notice_card.isHidden()


def test_run_page_preflight_stage_is_advisory(qapp, tmp_path, monkeypatch) -> None:
    """CTP 还在①手工仿真时只提示上线流程，不拦截策略启动。"""
    import copy

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.run_page import RunPage

    cfg = copy.deepcopy(MIN_CFG)
    cfg["dry_run"] = True
    cfg.setdefault("trade", {})
    cfg["trade"]["executor"] = "ctp"
    cfg["trade"]["go_live"] = {"stage": "desk_sim"}
    context = AppContext(root=tmp_path, cfg=cfg)
    page = RunPage(context)

    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "src.qt_ui.pages.run_page.warn",
        lambda _parent, title, text: calls.append((title, text)),
    )
    monkeypatch.setattr(
        "src.qt_ui.pages.run_page.confirm",
        lambda *args, **kwargs: pytest.fail("不应弹真实下单确认"),
    )
    started: list[dict] = []
    monkeypatch.setattr(context, "start_bot", lambda cfg, **kwargs: started.append(cfg))

    page.start()
    assert started
    assert calls and calls[0][0] == "启动前提示"
    assert "不会拦截本次启动" in calls[0][1]


def test_go_live_page_card(qapp, tmp_path, monkeypatch) -> None:
    """上线检查页：四阶段、华泰 11 项、完成后可进入下一步。"""
    import copy

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.go_live_page import GoLivePage
    from src.trader import go_live

    cfg = copy.deepcopy(MIN_CFG)
    cfg.setdefault("trade", {})["go_live"] = {"stage": "desk_sim"}
    context = AppContext(root=tmp_path, cfg=cfg)
    page = GoLivePage(context)

    assert page.stage_combo.count() == 4
    assert len(page.huatai_checks) == 11

    state = go_live.load_state(tmp_path)
    for key, _title in go_live.HUATAI_REQUIRED:
        state["huatai"][key] = True
    go_live.save_state(tmp_path, state)
    page._refresh_go_live()

    monkeypatch.setattr(
        "src.qt_ui.pages.go_live_page.info", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(
        "src.qt_ui.pages.go_live_page.warn", lambda *args, **kwargs: None
    )
    page._on_stage_done()
    saved = go_live.load_state(tmp_path)
    assert saved["passed"]["desk_sim"] is True
    assert context.cfg["trade"]["go_live"]["stage"] == "desk_live"
    assert page.next_stage_btn.isEnabled()


def test_accounts_page_export_button(qapp, tmp_path) -> None:
    """账户分析页保留旧版「一键导出全部」入口。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.accounts_page import AccountsPage

    page = AccountsPage(AppContext(root=tmp_path, cfg=MIN_CFG))
    assert page.export_btn.text() == "一键导出全部"
