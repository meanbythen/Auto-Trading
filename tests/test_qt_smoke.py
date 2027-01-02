"""Qt 外壳冒烟：offscreen 下建窗口、切页、配置页腿与模块。"""

from __future__ import annotations

import copy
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
        "chart",
        "market_overview",
        "accounts",
        "config",
        "strategy_legs",
        "risk_manage",
        "rule_editor",
        "research_pipeline",
        "research_backtest",
        "research_portfolio",
        "research_cross",
        "research_optimize",
        "research_review",
        "research_ai",
        "research_factor",
        "research_governance",
        "data_source",
        "kline_manage",
        "tick_collect",
        "kline_validate",
        "sim_counter",
        "test_go_live",
        "test_once",
        "test_order",
        "test_full",
    }
    assert window.sidebar.keys() == [
        "run",
        "account_analysis",
        "chart",
        "market_overview",
        "accounts",
        "config",
        "strategy_legs",
        "risk_manage",
        "research_pipeline",
        "research_backtest",
        "research_portfolio",
        "research_cross",
        "research_optimize",
        "research_review",
        "research_ai",
        "research_factor",
        "research_governance",
        "rule_editor",
        "data_source",
        "kline_manage",
        "tick_collect",
        "kline_validate",
        "test_go_live",
        "sim_counter",
        "test_once",
        "test_order",
        "test_full",
    ]
    # 策略编辑器归到「策略研究」末尾，不再挂在「交易」下。
    assert window.sidebar._groups["策略研究"].buttons.keys() == {
        "research_pipeline",
        "research_backtest",
        "research_portfolio",
        "research_cross",
        "research_optimize",
        "research_review",
        "research_ai",
        "research_factor",
        "research_governance",
        "rule_editor",
    }
    assert "rule_editor" not in window.sidebar._groups["交易"].buttons

    # 数据组拆成四个同级页面：数据源 / K线管理 / TICK采集 / K线校验。
    assert [
        type(window._pages[key]).__name__
        for key in ("data_source", "kline_manage", "tick_collect", "kline_validate")
    ] == [
        "DataSourcePage",
        "KlineManagePage",
        "TickCollectPage",
        "KlineValidatePage",
    ]
    assert list(window.sidebar._groups["数据"].buttons.keys()) == [
        "data_source",
        "kline_manage",
        "tick_collect",
        "kline_validate",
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

    # 旧版治理页的七块分区都要在：最近决策/变更/失败实验、再认证、容量估算。
    assert governance.decisions_output.isReadOnly()
    assert governance.changes_output.isReadOnly()
    assert governance.failed_output.isReadOnly()
    governance._refresh_decisions()
    governance._refresh_changes()
    governance._refresh_failed()
    assert governance.decisions_output.toPlainText() != ""
    assert governance.changes_output.toPlainText() != ""
    assert governance.failed_output.toPlainText() != ""

    # 容量估算：参与率默认 1.0(%)、回看 20 根，按钮可点。
    assert governance.cap_participation.value() == 1.0
    assert governance.cap_lookback.value() == 20
    assert governance.cap_btn.text() == "估算启用合约容量"

    # 再认证：只看不写不会落快照，结果仍要写进输出框。
    governance._run_certification(write=False)
    assert governance.cert_status.text() != ""
    assert governance.cert_output.toPlainText() != ""

    # 追踪链缺策略时冻结标签走警示色。
    governance.trace_strategy.setText("")
    governance._query_trace()
    assert governance.frozen_label.text() == "缺策略"

    # 左侧是可折叠的树：收起分组后子项隐藏，从菜单导航过去会自动展开。
    assert window.sidebar.group_names() == ["监控", "交易", "策略研究", "数据", "测试工具"]
    # 一级分组标题比二级菜单项小一号、更弱，避免两层看起来一样。
    header = window.sidebar._groups["策略研究"].header
    item = window.sidebar.button("research_governance")
    assert header.font().pointSizeF() < item.font().pointSizeF()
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

    # 顶部菜单栏整块移除，迁到左侧「系统菜单」一级入口，文件/视图/帮助/系统为二级子菜单。
    from PySide6.QtWidgets import QMenuBar

    assert not window.findChildren(QMenuBar)
    system_btn = window.sidebar.system_menu_btn
    assert "系统菜单" in system_btn.text()
    assert system_btn.menu() is window.system_menu
    assert [action.text() for action in window.system_menu.actions()] == [
        "文件",
        "视图",
        "帮助",
        "系统",
    ]

    def _submenu_actions(name: str) -> dict[str, object]:
        return {
            action.text(): action
            for action in window._system_submenus[name].actions()
            if not action.isSeparator()
        }

    file_actions = _submenu_actions("文件")
    assert list(file_actions) == ["保存配置", "重新载入配置", "退出"]
    assert file_actions["保存配置"].shortcut().toString() == "Ctrl+S"
    assert file_actions["退出"].shortcut().toString() == "Ctrl+Q"
    view_actions = _submenu_actions("视图")
    assert "K线图" in view_actions and "日志中心" in view_actions
    assert list(_submenu_actions("帮助")) == ["关于 Auto-Trading"]
    assert list(_submenu_actions("系统")) == ["系统设置…", "打开配置目录", "打开日志目录"]

    # 左侧边栏收窄，可整块隐藏/恢复：隐藏按钮《，展开按钮》。
    assert window.sidebar.collapse_btn.text() == "《"
    assert window.show_sidebar_btn.text() == "》"
    assert window.sidebar.width() <= 160
    assert window.sidebar.isVisible() and not window.sidebar_rail.isVisible()
    window.sidebar.collapse_btn.click()
    qapp.processEvents()
    assert not window.sidebar.isVisible()
    assert window.sidebar_rail.isVisible()
    assert window.show_sidebar_btn.isVisible()
    window.show_sidebar_btn.click()
    qapp.processEvents()
    assert window.sidebar.isVisible()
    assert not window.sidebar_rail.isVisible()

    window.navigate("config")
    qapp.processEvents()
    page = window._pages["config"]
    # 交易配置页只留各策略共用设置，不再承载策略腿。
    assert not hasattr(page, "_cards")
    assert page._combo_widgets["entry_mode"].currentData() == "close"
    assert page._combo_widgets["session_scope"].currentData() == "all"
    assert page._combo_widgets["sizing_mode"].currentData() == "risk_pct"

    window.navigate("strategy_legs")
    qapp.processEvents()
    legs_page = window._pages["strategy_legs"]
    assert len(legs_page.rows) == 1
    assert legs_page.rows[0].symbol_text() == "fu2701"
    assert legs_page.rows[0].engine_code() == "ema_swing"
    assert legs_page.param_form.section == "ema_swing"

    # 恢复出厂设置：可编辑项回默认，账户/连接/路径/本金保留。
    from src.qt_ui.pages.config_page import factory_config

    assert page.reset_btn.text() == "恢复出厂设置"
    assert legs_page.splitter.widget(1).minimumWidth() >= 400
    legs_page.splitter.setSizes([820, 480])
    qapp.processEvents()
    legs_page.save()
    qapp.processEvents()
    assert window.context.cfg["ui"]["legs_splitter"] == legs_page.splitter.sizes()

    # 全局风控统一在「风控管理」页设置，状态卡读的就是这里保存的值。
    risk_page = window._pages["risk_manage"]
    risk_page.capital.setValue(120_000)
    risk_page.l1_max_loss.setValue(6_000)
    risk_page.risk_pct.setValue(0.6)
    risk_page.max_trade_risk_pct.setValue(2.5)
    risk_page.margin_pct.setValue(70)
    risk_page.kelly_enabled.setChecked(True)
    risk_page.kelly_source.setCurrentText("手填")
    risk_page.kelly_win.setText("46")
    risk_page.kelly_payoff.setText("1.2")
    risk_page.dyn_dd_half.setValue(4.5)
    risk_page.max_volume.setValue(10)
    assert risk_page.l2_max_sector.maximum() == 1000.0
    risk_page.l2_max_sector.setValue(320.0)
    assert risk_page.l2_max_sector.value() == pytest.approx(320.0)
    assert risk_page._dirty
    risk_page.save()
    qapp.processEvents()
    assert not risk_page._dirty
    risk = window.context.cfg["risk"]
    assert risk["symbol"]["max_sector_concentration_pct"] == pytest.approx(320.0)
    assert risk["capital"] == 120_000
    assert risk["max_daily_loss"] == 6_000
    assert risk["risk_per_trade_pct"] == 0.6
    assert risk["max_trade_risk_pct"] == 2.5
    assert risk["margin_usage_pct"] == 70
    assert risk["kelly"]["enabled"] is True
    assert risk["kelly"]["auto_from_ledger"] is False
    assert risk["kelly"]["win_rate_pct"] == 46
    assert risk["dynamic"]["dd_half_pct"] == 4.5
    assert window.context.cfg["trade"]["ctp"]["max_order_volume"] == 10
    assert window.context.cfg["ui"]["risk_splitter"] == [
        int(x) for x in risk_page._splitter.sizes()
    ]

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

    row = legs_page.rows[0]
    row.add_field("risk")
    row.add_field("stop")
    row.add_field("flatten")
    qapp.processEvents()
    modules = row.module_values()
    # 信号过滤器每条腿都有，不能删。风险、止损、清仓是后来加上的。
    assert set(modules) == {"filters", "risk", "stop", "flatten"}
    assert modules["risk"]["sizing_mode"] == "risk_pct"
    assert modules["flatten"]["flatten_at_close"] is False

    data = row.collect()
    assert data["params"]["ema_swing"]["stop_atr_mult"] == 3.0
    assert set(data["modules"]) == {"filters", "risk", "stop", "flatten"}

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
    stop_html = run_page._position_detail(
        [
            {
                "symbol": "fu2701",
                "side": "long",
                "volume": 2,
                "entry_price": 4113,
                "stop_price": 4033.8,
            }
        ]
    )
    assert "#FF453A" in long_html and "多" in long_html
    assert "#30D158" in short_html and "空" in short_html
    # 和旧版状态卡一致：有止损位就显示出来。
    assert "止损 4033.80" in stop_html
    assert "止损" not in long_html

    # 腿周期改完切页会自动落盘；策略引擎卡按腿显示「合约·策略·周期」。
    row.timeframe.setCurrentText("5分钟")
    assert legs_page._dirty
    window.navigate("run")
    qapp.processEvents()
    assert not legs_page._dirty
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
    assert "资金 10.0 万 · 单日最大亏损 6,000" in risk_text
    assert "单日最大亏损" in risk_text.splitlines()[0]
    assert "单笔风险" in risk_text.splitlines()[1]
    assert "单笔风险 0.8%" in risk_text and "保证金 80%" in risk_text
    run_page._refresh_risk_card(
        {"risk": {"capital": 100_000, "max_daily_loss": 5_000}},
        {"halted": True, "halt_reason": "当日亏损超限", "daily_pnl": -5_200},
        True,
    )
    assert "已熔断：当日亏损超限" in run_page._cards["risk"][1].text()
    # 非 CTP 账是当日已实现累计（含手续费）；CTP 账跟柜台动态权益（含浮盈）。
    assert run_page._cards["risk"][0].text() == "今日累计盈亏 -5,200"
    # 国内交易习惯：亏损绿、盈利红；通道正常/故障仍绿/红。
    assert "#30D158" in run_page._cards["risk"][0].styleSheet()
    monkeypatch.setattr(run_page, "_account_funded_by_ctp", lambda: True)
    run_page._refresh_risk_card(
        {"risk": {"capital": 100_000, "max_daily_loss": 5_000}},
        {"daily_pnl": 120},
        True,
    )
    assert run_page._cards["risk"][0].text() == "今日累计盈亏 +120"
    assert "#FF453A" in run_page._cards["risk"][0].styleSheet()
    monkeypatch.setattr(run_page, "_account_funded_by_ctp", lambda: False)
    # 10 万以下不给「万」，直接写实际金额。
    run_page._refresh_risk_card({"risk": {"capital": 40_279.11}}, {}, False)
    assert "资金 40,279.11 元" in run_page._cards["risk"][1].text()

    # 常驻连着柜台时，资金必须显示柜台动态权益，而不是配置页里的初始本金。
    run_page._refresh_risk_card(
        {"risk": {"capital": 40_279.11, "max_daily_loss": 5_000}},
        {"daily_pnl": 0, "capital": 40_275.12},
        True,
    )
    assert "资金 40,275.12 元" in run_page._cards["risk"][1].text()
    # CTP 账还要把柜台权益写回界面这份配置，风控页不会留两套数字。
    monkeypatch.setattr(run_page, "_account_funded_by_ctp", lambda: True)
    run_page._refresh_risk_card(
        {"risk": {"capital": 40_279.11}},
        {"daily_pnl": 0, "capital": 40_275.12},
        True,
    )
    assert run_page.context.cfg["risk"]["capital"] == 40_275.12
    monkeypatch.setattr(run_page, "_account_funded_by_ctp", lambda: False)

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

    # 未挂机时所有「待命」统一用弱化色，和真正有状态的数据区分开。
    from src.qt_ui.theme import tokens

    run_page._refresh_channel_card(
        {"trade": {"executor": "ctp"}, "data": {"source": "tq"}}, {}, False
    )
    assert run_page._cards["channel"][0].text() == "CTP 柜台"
    assert run_page.channel_data_label.text() == "行情数据源 天勤 待命"
    assert tokens.TEXT_MUTED in run_page._cards["channel"][0].styleSheet()
    assert tokens.TEXT_MUTED in run_page.channel_data_label.styleSheet()
    run_page._refresh_run_card({}, False)
    assert run_page._cards["run"][0].text() == "待命"
    assert tokens.TEXT_MUTED in run_page._cards["run"][0].styleSheet()
    run_page._refresh_risk_card({"risk": {"capital": 100_000}}, {}, False)
    assert run_page._cards["risk"][0].text() == "待命"
    assert tokens.TEXT_MUTED in run_page._cards["risk"][0].styleSheet()

    # 没有 market_health 时必须仍是「检测中」：不能用最近扫描时间冒充行情源正常。
    run_page._refresh_channel_card(
        {"trade": {"executor": "ctp"}, "data": {"source": "tq"}},
        {"last_scan_at": "2026-12-09T09:00:00"},
        True,
    )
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
    from src.qt_ui.pages.chart_page import ChartPage
    from src.qt_ui.pages.placeholder import PlaceholderPage

    for key in window._pages:
        window.navigate(key)
        qapp.processEvents()
        assert not isinstance(window._pages[key], PlaceholderPage), key
        assert window.stack.currentWidget() is window._pages[key]

    # 「风险金额」卡：百分比当场换成金额；没有本地K线时只标「无K线」，不编金额。
    window.navigate("risk_manage")
    qapp.processEvents()
    assert risk_page.rc_equity.text() == "120,000"
    assert risk_page.rc_budget.text() == "720"  # 0.6% × 12 万
    assert risk_page.rc_max_trade.text() == "3,000"  # 2.5% × 12 万
    assert risk_page.rc_heat.text() == "不限"
    risk_page.refresh_risk_cash()
    assert risk_page.rc_table.rowCount() == 1
    assert risk_page.rc_table.item(0, 2).text() == "无K线"
    assert "合计" in risk_page.rc_summary.text()

    window.navigate("account_analysis")
    qapp.processEvents()
    accounts = window._pages["account_analysis"]
    headers = [
        accounts.counter_positions.horizontalHeaderItem(i).text()
        for i in range(accounts.counter_positions.columnCount())
    ]
    assert headers[-1] == "操作"
    assert "止损" in headers
    assert "资金占比" in headers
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

    assert "desk" not in window._pages
    window.navigate("chart")
    qapp.processEvents()
    assert isinstance(window.current_page(), ChartPage)
    chart_page = window._pages["chart"]
    assert "未连接柜台" in chart_page.hint.text()
    # K线页仅保留当前合约盘口；全策略腿行情表已迁到同级「行情总览」页。
    assert not hasattr(chart_page, "quote_table")
    assert not hasattr(chart_page, "watch_card")
    assert chart_page.quote_card.isVisible()
    window.navigate("market_overview")
    qapp.processEvents()
    overview = window._pages["market_overview"]
    assert overview.quote_table.rowCount() >= 5
    assert overview.quote_table.columnCount() == 9
    assert window.sidebar.keys().index("market_overview") == (
        window.sidebar.keys().index("chart") + 1
    )
    window.navigate("chart")
    qapp.processEvents()
    chart_page = window._pages["chart"]
    assert chart_page.connect_btn.text() == "连接登录"
    options = [chart_page.kind_combo.itemText(i) for i in range(chart_page.kind_combo.count())]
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
        assert name in chart_page._action_buttons

    window.close()
    qapp.processEvents()


def test_risk_budget_metric_uses_effective_kelly_pct(qapp, tmp_path) -> None:
    """顶部每笔风险预算按凯利回退/封顶后的实际百分比换算，而不是只显示配置值。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.risk_page import RiskPage

    cfg = copy.deepcopy(MIN_CFG)
    cfg["risk"]["risk_per_trade_pct"] = 4.0
    cfg["risk"]["kelly"] = {
        "enabled": True,
        "fraction": 0.25,
        "max_f_pct": 3.5,
        "min_risk_pct": 0.0,
        "auto_from_ledger": True,
        "min_samples": 30,
        "window": 50,
        "match": "product",
    }
    context = AppContext(root=tmp_path, cfg=cfg)
    page = RiskPage(context)
    assert page.rc_budget.text() == "3,500"  # 100,000 × 3.5%（凯利样本不足回退并被上限封顶）
    assert "3.5%" in page.rc_budget_title.text()
    assert "暂用固定风险3.5%" in page.rc_budget.toolTip()


def test_pipeline_filter_rows_follow_engine_registry(qapp, tmp_path) -> None:
    """全流程优化的过滤器覆盖列跟随引擎注册表，并写到当前引擎名下。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.research_pipeline_page import PipelinePage
    from src.strategy.filter_specs import filter_switch_keys

    context = AppContext(root=tmp_path, cfg=copy.deepcopy(MIN_CFG))
    page = PipelinePage(context)
    try:
        assert page._filter_rows
        row = page._filter_rows[0]
        assert tuple(row._combos.keys()) == filter_switch_keys("ema_swing")
        assert "use_ema_divergence_filter" in row._combos
        assert "use_dir_gap_filter" in row._combos

        # 强制关闭 SAR 后，覆盖应写在当前引擎名下
        row._combos["use_sar"].setCurrentIndex(2)
        overrides = page._filter_overrides_from_ui()
        assert overrides[row.symbol] == {"ema_swing": {"use_sar": False}}

        # 切到没有过滤器开关的引擎：列清空并提示，不残留旧引擎的覆盖
        no_switch_engine = next(
            (
                str(page.engine_combo.itemData(i))
                for i in range(page.engine_combo.count())
                if not filter_switch_keys(str(page.engine_combo.itemData(i)))
            ),
            "",
        )
        if no_switch_engine:
            page.engine_combo.setCurrentIndex(
                page.engine_combo.findData(no_switch_engine)
            )
            assert page._filter_rows
            assert page._filter_rows[0]._combos == {}

        # 切到顺大逆小：列变成它自己支持的开关，覆盖写到 pullback_trend
        idx = page.engine_combo.findData("pullback_trend")
        if idx >= 0:
            page.engine_combo.setCurrentIndex(idx)
            assert page._filter_rows
            row2 = page._filter_rows[0]
            assert tuple(row2._combos.keys()) == filter_switch_keys("pullback_trend")
            row2._combos["use_sar"].setCurrentIndex(2)
            ov2 = page._filter_overrides_from_ui()
            assert ov2[row2.symbol] == {"pullback_trend": {"use_sar": False}}
    finally:
        page.deleteLater()


def test_pipeline_step_cards_follow_registry_and_stop_button(qapp, tmp_path) -> None:
    """步骤卡片随注册表动态重建；停止按钮请求取消并显示 cancelled 状态。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.research_pipeline_page import PipelinePage
    from src.research.pipeline import (
        PipelineStepSpec,
        get_pipeline_steps,
        register_pipeline_step,
        unregister_pipeline_step,
    )

    page = None
    try:
        context = AppContext(root=tmp_path, cfg=copy.deepcopy(MIN_CFG))
        page = PipelinePage(context)
        register_pipeline_step(
            PipelineStepSpec(
                key="plugin_card_probe",
                name="插件卡片",
                description="测试插件步骤",
                handler=lambda _pipe: None,
            ),
            index=0,
        )
        assert page._sync_step_specs() is True
        assert len(page._step_cards) == len(get_pipeline_steps())
        assert page._step_cards[0]["title"].text() == "插件卡片"
        assert page._step_cards[0]["frame"].toolTip() == "测试插件步骤"
        assert page.progress_bar.maximum() == len(get_pipeline_steps()) - 1

        assert page._parse_limit("", "x") is None
        assert page._parse_limit("0", "x") == 0.0
        assert page._parse_limit(" 12.5 ", "x") == 12.5
        with pytest.raises(ValueError):
            page._parse_limit("-1", "x")
        with pytest.raises(ValueError):
            page._parse_limit("abc", "x")

        class _FakePipe:
            def __init__(self) -> None:
                self.cancel_requested = False

            def request_cancel(self) -> None:
                self.cancel_requested = True

        fake = _FakePipe()
        page._running = True
        page._pipeline = fake
        page.stop_btn.setEnabled(True)
        page._on_stop()
        assert fake.cancel_requested is True
        assert page.stop_btn.isEnabled() is False
        assert "正在停止" in page.stop_btn.text()

        page._on_pipeline_done(
            {
                "steps": [
                    {"idx": 0, "status": "done"},
                    {"idx": 1, "status": "cancelled"},
                    {"idx": 2, "status": "cancelled"},
                ],
                "cancelled": True,
                "diagnosis": [],
                "final": {},
            }
        )
        assert page._pipeline is None
        assert page.run_btn.isEnabled() is True
        assert page.stop_btn.text() == "⏹ 停止"
        assert "已停止" in page._step_cards[1]["status"].text()
        assert page.progress_bar.value() == 0
    finally:
        unregister_pipeline_step("plugin_card_probe")
        if page is not None:
            page.deleteLater()


def test_risk_cash_preview_actions_and_auto_skip(qapp, tmp_path, monkeypatch) -> None:
    """启动预览列出开仓/被拦动作；自动刷新在没有新K线/持仓变化时不重跑引擎。"""
    from datetime import datetime

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.risk_page import RiskPage
    from src.risk import risk_cash

    cfg = copy.deepcopy(MIN_CFG)
    context = AppContext(root=tmp_path, cfg=cfg)
    page = RiskPage(context)
    rows = [
        risk_cash.LegRisk(
            symbol="lh2703",
            strategy="ema_swing",
            timeframe="15",
            status="计划开仓",
            side="short",
            volume=1,
            entry=8425.0,
            stop=8560.0,
            stop_distance=135.0,
            risk_per_lot=2200.0,
            risk_cash=2200.0,
            note="",
        ),
        risk_cash.LegRisk(
            symbol="fu2703",
            strategy="ema_swing",
            timeframe="15",
            status="被拦",
            side="long",
            volume=0,
            entry=3683.0,
            stop=3615.0,
            stop_distance=68.0,
            risk_per_lot=800.0,
            risk_cash=0.0,
            note="按风险4%只允许约0手",
        ),
    ]
    calls = {"build": 0}
    stamp = {"v": "2026-12-29 14:00:00"}

    def fake_build(*_args, **_kwargs):
        calls["build"] += 1
        return rows, [], datetime(2026, 12, 29, 14, 0)

    monkeypatch.setattr(risk_cash, "program_positions", lambda *a, **k: {})
    monkeypatch.setattr(risk_cash, "ledger_equity", lambda *a, **k: 0.0)
    monkeypatch.setattr(risk_cash, "kelly_rows_for", lambda *a, **k: None)
    monkeypatch.setattr(risk_cash, "latest_bar_stamp", lambda *a, **k: stamp["v"])
    monkeypatch.setattr(risk_cash, "build_rows", fake_build)

    page.refresh_risk_cash()
    assert calls["build"] == 1
    assert "启动预览" in page.rc_actions.text()
    assert "lh2703 开空 1 手" in page.rc_actions.text()
    assert "fu2703 开多被拦" in page.rc_actions.text()
    assert page.rc_table.item(0, 3).text() == "空"
    assert page.rc_table.item(1, 3).text() == "多"

    page.refresh_risk_cash(auto=True)
    assert calls["build"] == 1  # 同一根K线、同样持仓/配置，不重跑引擎
    stamp["v"] = "2026-12-29 14:15:00"
    page.refresh_risk_cash(auto=True)
    assert calls["build"] == 2  # 出现新K线才重跑

    context.worker._alive = True
    page.refresh_risk_cash(auto=True)
    assert "常驻运行中" in page.rc_live.text()
    context.worker._alive = False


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
    assert order.symbol_edit.currentText() == "fu2701"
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


def test_click_second_leg_selects_it(qapp, tmp_path) -> None:
    """点第二条腿的「参数」即可选中，右侧参数面板跟着切到该腿。"""
    import copy

    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.strategy_legs_page import StrategyLegsPage

    cfg = copy.deepcopy(MIN_CFG)
    second = copy.deepcopy(cfg["strategy"]["legs"][0])
    second["symbol"] = "fu2703"
    second["timeframe"] = "30"
    second["trail_timeframe"] = "30"
    second["params"] = {"ema_swing": {"stop_atr_mult": 2.0}}
    cfg["strategy"]["legs"].append(second)
    cfg["strategy"]["symbols"] = ["fu2701", "fu2703"]

    page = StrategyLegsPage(AppContext(root=tmp_path, cfg=cfg))
    page.resize(1100, 700)
    page.show()
    qapp.processEvents()
    assert len(page.rows) == 2
    first, second_row = page.rows
    assert page.active_row is first

    QTest.mouseClick(second_row.param_btn, Qt.LeftButton)
    qapp.processEvents()
    assert page.active_row is second_row
    assert page.active_section == "params"
    assert second_row.property("selected") == "true"
    assert first.property("selected") == "false"
    assert "fu2703" in page.panel_title.text()
    assert page.param_form.values()["stop_atr_mult"] == 2.0
    page.close()
    qapp.processEvents()


def test_leg_columns_fit_button_text(qapp, tmp_path) -> None:
    """策略腿列宽按内容撑开，「策略参数」左右内边距不会把字裁掉，各行同一列对齐。"""
    import copy

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.strategy_legs_page import (
        _BUTTON_CHROME,
        StrategyLegsPage,
        _text_px,
    )

    cfg = copy.deepcopy(MIN_CFG)
    second = copy.deepcopy(cfg["strategy"]["legs"][0])
    second["symbol"] = "fu2703"
    cfg["strategy"]["legs"].append(second)
    page = StrategyLegsPage(AppContext(root=tmp_path, cfg=cfg))
    page.show()
    qapp.processEvents()
    row = page.rows[0]
    need = _text_px(row.param_btn, "策略参数", bold=True) + _BUTTON_CHROME
    assert row.param_btn.width() >= need
    assert page._header_labels[4].width() == row.param_btn.width()
    assert page.rows[1].param_btn.width() == row.param_btn.width()
    # 清仓取值比列宽下限长时，这一列跟着变宽，另一行也对齐。
    row.flatten_btn.setText("14:55、22:55、02:30")
    page._sync_column_widths()
    assert row.flatten_btn.width() >= _text_px(row.flatten_btn, row.flatten_btn.text()) + _BUTTON_CHROME
    assert page.rows[1].flatten_btn.width() == row.flatten_btn.width()
    assert page._header_labels[9].width() == row.flatten_btn.width()
    # 策略列固定六个汉字，不按最长的策略名把整列撑开。
    from src.qt_ui.pages.strategy_legs_page import _engine_column_width

    row.engine.addItem("这是一个特别特别长的策略名字", "very_long_engine")
    page._sync_column_widths()
    assert row.engine.width() == _engine_column_width(row.engine)
    assert row.engine.width() < _text_px(row.engine, "这是一个特别特别长的策略名字") + 8
    assert page._header_labels[3].width() == row.engine.width()
    assert page.rows[1].engine.width() == row.engine.width()
    page.close()
    qapp.processEvents()


def test_leg_symbol_and_timeframe_columns_trimmed_without_clipping(qapp, tmp_path) -> None:
    """合约列按内容撑开（不吃掉合约代码的宽度）；周期列比最长项窄，但当前选的周期放得下。"""
    import copy

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.strategy_legs_page import (
        _COMBO_CHROME,
        StrategyLegsPage,
        _combo_need,
        _text_px,
    )

    cfg = copy.deepcopy(MIN_CFG)
    page = StrategyLegsPage(AppContext(root=tmp_path, cfg=cfg))
    page.show()
    qapp.processEvents()
    row = page.rows[0]
    # 合约列不做收窄：早前收到 116 时合约代码左起第一个字母被裁掉，这里锁住「按内容撑开」。
    assert row.symbol.width() == _combo_need(row.symbol, extra=8)
    assert row.symbol.width() > _text_px(row.symbol, row.symbol.currentText()) + _COMBO_CHROME
    assert page._header_labels[2].width() == row.symbol.width()
    # 周期列比下拉里最长的「240分钟(4H)」窄，但当前选的周期要放得下
    longest = max(
        _text_px(row.timeframe, row.timeframe.itemText(index))
        for index in range(row.timeframe.count())
    )
    assert row.timeframe.width() < longest + _COMBO_CHROME
    assert row.timeframe.width() >= _text_px(row.timeframe, row.timeframe.currentText()) + _COMBO_CHROME
    assert page._header_labels[5].width() == row.timeframe.width()
    page.close()
    qapp.processEvents()


def test_leg_context_menu_copies_and_removes(qapp, tmp_path) -> None:
    """没有「操作」列：右键菜单里复制＝整套照抄插在下一行（合约留空），移除＝删掉这一行。"""
    import copy

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.strategy_legs_page import StrategyLegsPage

    cfg = copy.deepcopy(MIN_CFG)
    cfg["strategy"]["legs"][0]["modules"] = {
        "risk": {"sizing_mode": "fixed", "fixed_volume": 2},
        "stop": {"trail_timeframe": "30", "breakeven": True},
        "flatten": {"flatten_at_close": True, "flatten_times": ["14:55"]},
        "filters": {"sar": {"enabled": True}},
    }
    page = StrategyLegsPage(AppContext(root=tmp_path, cfg=cfg))
    page.show()
    qapp.processEvents()
    # 「操作」列已并进右键菜单，表头只剩 10 列。
    assert len(page._header_labels) == 10
    assert page._header_labels[1].text() == "序号"
    assert page._header_labels[2].text() == "合约"
    assert page._header_labels[-1].text() == "清仓"
    assert not hasattr(page.rows[0], "action_combo")

    row = page.rows[0]
    actions = [a for a in row._build_menu().actions() if not a.isSeparator()]
    assert [a.text() for a in actions] == ["上移", "下移", "置顶", "置底", "移除", "复制"]
    # 只有一行时，四个改顺序的动作都在边界，点不动。
    for action in actions[:4]:
        assert not action.isEnabled()
    assert actions[4].isEnabled() and actions[5].isEnabled()

    # 复制：插在下面一行，参数/过滤器/头寸/风险层/清仓整套照抄，合约留空
    next(a for a in row._build_menu().actions() if a.text() == "复制").trigger()
    qapp.processEvents()
    assert len(page.rows) == 2
    copy_row = page.rows[1]
    assert page.active_row is copy_row
    assert copy_row.symbol_text() != "fu2701"
    assert row.symbol_text() == "fu2701"
    assert copy_row.engine_code() == row.engine_code()
    assert copy_row.timeframe_text() == row.timeframe_text()
    copied = copy_row.collect()
    original = row.collect()
    assert copied["params"]["ema_swing"]["stop_atr_mult"] == 3.0
    assert copied["modules"]["risk"]["sizing_mode"] == "fixed"
    assert copied["modules"]["risk"]["fixed_volume"] == 2
    assert copied["modules"]["stop"]["breakeven"] is True
    assert copied["modules"]["flatten"]["flatten_times"] == ["14:55"]
    assert copied["modules"]["filters"]["sar"]["enabled"] is True
    # 除了合约，整条腿逐键一致（策略参数/过滤器/头寸/风险层/清仓都在 modules 里）
    assert {**copied, "symbol": original["symbol"]} == original
    assert [item.seq_label.text() for item in page.rows] == ["1", "2"]

    # 移除：删掉点右键的那一行，序号跟着重排
    next(a for a in row._build_menu().actions() if a.text() == "移除").trigger()
    qapp.processEvents()
    assert len(page.rows) == 1
    assert page.rows[0] is copy_row
    assert page.rows[0].seq_label.text() == "1"
    page.close()
    qapp.processEvents()


def test_leg_context_menu_reorders_and_renumbers(qapp, tmp_path, monkeypatch) -> None:
    """右键上移/下移/置顶/置底改顺序：行列表、布局、序号列、保存顺序一起变。

    跨过第一条腿（换默认腿）会弹确认，这里统一按「确认」处理。
    """
    import copy

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.strategy_legs_page import StrategyLegsPage

    monkeypatch.setattr("src.qt_ui.pages.strategy_legs_page.confirm", lambda *a, **k: True)

    cfg = copy.deepcopy(MIN_CFG)
    for symbol in ("fu2703", "lh2701"):
        extra = copy.deepcopy(cfg["strategy"]["legs"][0])
        extra["symbol"] = symbol
        cfg["strategy"]["legs"].append(extra)
    page = StrategyLegsPage(AppContext(root=tmp_path, cfg=cfg))
    page.show()
    qapp.processEvents()

    def order() -> list[str]:
        return [row.symbol_text() for row in page.rows]

    assert order() == ["fu2701", "fu2703", "lh2701"]
    assert [row.seq_label.text() for row in page.rows] == ["1", "2", "3"]

    # 首行不能上移/置顶，末行不能下移/置底，其余可点。
    first = {a.text(): a for a in page.rows[0]._build_menu().actions() if not a.isSeparator()}
    assert not first["上移"].isEnabled() and not first["置顶"].isEnabled()
    assert first["下移"].isEnabled() and first["置底"].isEnabled()
    last = {a.text(): a for a in page.rows[-1]._build_menu().actions() if not a.isSeparator()}
    assert not last["下移"].isEnabled() and not last["置底"].isEnabled()
    assert last["上移"].isEnabled() and last["置顶"].isEnabled()

    keep = page.rows[1]
    page.select(keep, "params")
    # 末行上移 → 变成第 2 条；序号按新顺序重排，选中的腿不丢。
    page.move_row(page.rows[2], -1)
    qapp.processEvents()
    assert order() == ["fu2701", "lh2701", "fu2703"]
    assert [row.seq_label.text() for row in page.rows] == ["1", "2", "3"]
    assert page.active_row is keep
    # 布局里的控件顺序必须和 rows 一致，否则界面显示的序号会和数据错位。
    assert [page.rows_layout.itemAt(i).widget() for i in range(page.rows_layout.count())] == page.rows

    # 置顶 / 置底
    page.move_to_edge(page.rows[2], True)
    qapp.processEvents()
    assert order() == ["fu2703", "fu2701", "lh2701"]
    # 换掉默认腿时状态栏要讲明白，别让人以为只是换了个显示位置。
    assert "默认腿改为" in page.status.text()
    page.move_to_edge(page.rows[0], False)
    qapp.processEvents()
    assert order() == ["fu2701", "lh2701", "fu2703"]
    assert [row.seq_label.text() for row in page.rows] == ["1", "2", "3"]

    # 已经在边界上再挪一次，顺序不动、序号不乱。
    page.move_row(page.rows[0], -1)
    page.move_to_edge(page.rows[0], True)
    page.move_row(page.rows[-1], 1)
    page.move_to_edge(page.rows[-1], False)
    qapp.processEvents()
    assert order() == ["fu2701", "lh2701", "fu2703"]
    assert [row.seq_label.text() for row in page.rows] == ["1", "2", "3"]

    # 挪完算改过，保存后配置里的 legs 顺序跟着变。
    assert page._dirty
    page.save()
    qapp.processEvents()
    assert [leg["symbol"] for leg in page.context.cfg["strategy"]["legs"]] == [
        "fu2701",
        "lh2701",
        "fu2703",
    ]
    # 第一条腿决定默认引擎/周期/合约。
    assert page.context.cfg["strategy"]["symbols"][0] == "fu2701"
    assert page.context.cfg["trade"]["symbol"] == "fu2701"
    page.close()
    qapp.processEvents()


def test_leg_move_across_first_leg_asks_and_can_be_cancelled(qapp, tmp_path, monkeypatch) -> None:
    """移动会换掉默认腿时先确认：取消就原地不动，确认才真的挪。"""
    import copy

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.strategy_legs_page import StrategyLegsPage

    cfg = copy.deepcopy(MIN_CFG)
    for symbol in ("fu2703", "lh2701"):
        extra = copy.deepcopy(cfg["strategy"]["legs"][0])
        extra["symbol"] = symbol
        cfg["strategy"]["legs"].append(extra)
    page = StrategyLegsPage(AppContext(root=tmp_path, cfg=cfg))
    page.show()
    qapp.processEvents()

    def order() -> list[str]:
        return [row.symbol_text() for row in page.rows]

    # 取消：置顶第三条腿会换默认腿，用户点取消 → 顺序、序号、脏标记都不动。
    monkeypatch.setattr("src.qt_ui.pages.strategy_legs_page.confirm", lambda *a, **k: False)
    page.move_to_edge(page.rows[2], True)
    qapp.processEvents()
    assert order() == ["fu2701", "fu2703", "lh2701"]
    assert [row.seq_label.text() for row in page.rows] == ["1", "2", "3"]
    assert not page._dirty
    assert "没有移动" in page.status.text()

    # 不换默认腿的移动（第 3 条上移到第 2 条）不问，直接生效。
    asked: list[str] = []

    def _deny(*_args, **_kwargs) -> bool:
        asked.append("asked")
        return False

    monkeypatch.setattr("src.qt_ui.pages.strategy_legs_page.confirm", _deny)
    page.move_row(page.rows[2], -1)
    qapp.processEvents()
    assert asked == []
    assert order() == ["fu2701", "lh2701", "fu2703"]

    # 确认：把第一条腿置底，默认腿换成 fu2703，状态栏写明。
    monkeypatch.setattr("src.qt_ui.pages.strategy_legs_page.confirm", lambda *a, **k: True)
    page.move_to_edge(page.rows[0], False)
    qapp.processEvents()
    assert order() == ["lh2701", "fu2703", "fu2701"]
    assert "默认腿改为「lh2701」" in page.status.text()
    page.close()
    qapp.processEvents()


def test_leg_seq_column_and_restore_leg(qapp, tmp_path) -> None:
    """序号列跟着行号走；恢复策略腿时完全一致的不重复加，只报序号。"""
    import copy

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.strategy_legs_page import StrategyLegsPage

    cfg = copy.deepcopy(MIN_CFG)
    second = copy.deepcopy(cfg["strategy"]["legs"][0])
    second["symbol"] = "fu2703"
    cfg["strategy"]["legs"].append(second)
    page = StrategyLegsPage(AppContext(root=tmp_path, cfg=cfg))
    page.show()
    qapp.processEvents()
    assert [row.seq_label.text() for row in page.rows] == ["1", "2"]

    # 一模一样的腿：不新增，返回它现在的序号
    added, seq = page.restore_leg(page.rows[0].collect())
    assert (added, seq) == (False, 1)
    assert len(page.rows) == 2

    # 换一个合约：新增到末尾，序号顺延
    other = page.rows[1].collect()
    other["symbol"] = "lh2701"
    added, seq = page.restore_leg(other)
    assert (added, seq) == (True, 3)
    assert [row.seq_label.text() for row in page.rows] == ["1", "2", "3"]
    assert page.rows[2].symbol_text() == "lh2701"

    # 删掉第一行后序号重排
    page.remove_row(page.rows[0])
    qapp.processEvents()
    assert [row.seq_label.text() for row in page.rows] == ["1", "2"]
    page.close()
    qapp.processEvents()


def test_restore_leg_from_report_uses_window_attribute(qapp, tmp_path) -> None:
    """历史回测报告里的「恢复当时策略腿」要走 self.window 属性，不能调用 QWidget.window()。

    现场崩溃：TypeError: 'MainWindow' object is not callable（本页把 window 存成了属性，
    把 QWidget.window() 这个方法遮住了）。这里用假主窗口把整条链路走一遍。
    """
    import copy

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.backtest_page import BacktestPanel
    from src.qt_ui.pages.strategy_legs_page import StrategyLegsPage

    cfg = copy.deepcopy(MIN_CFG)
    context = AppContext(root=tmp_path, cfg=cfg)
    legs_page = StrategyLegsPage(context)
    legs_page.show()
    qapp.processEvents()
    navigated: list[str] = []

    class _FakeWindow:
        """只提供恢复代码要用的两样东西：_pages 和 navigate。"""

        def __init__(self) -> None:
            self._pages = {"strategy_legs": legs_page}

        def navigate(self, key: str) -> None:
            navigated.append(key)

    page = BacktestPanel(context, window=_FakeWindow())
    snapshot = copy.deepcopy(cfg)
    snapshot["strategy"]["legs"] = [
        {
            "symbol": "lh2701",
            "engine": "ema_swing",
            "timeframe": "15",
            "trail_timeframe": "15",
            "params": {"ema_swing": {"stop_atr_mult": 3.0}},
            "enabled": True,
        }
    ]
    bundle = {
        "symbol": "lh2701",
        "engine": "ema_swing",
        "timeframe": "15",
        "config_snapshot": snapshot,
    }

    state, text = page._apply_restore_leg(bundle)
    assert state == "added", text
    assert navigated == ["strategy_legs"]
    assert legs_page.rows[-1].symbol_text() == "lh2701"
    # 再来一次：已经有一模一样的腿，不再加，提示序号
    state, text = page._apply_restore_leg(bundle)
    assert state == "duplicate", text
    assert "序号[" in text
    assert navigated == ["strategy_legs"]
    page.close()
    legs_page.close()
    qapp.processEvents()


def test_leg_independent_risk_and_stop_panels(qapp, tmp_path) -> None:
    """选中腿的风控管理 / 止损时，右侧切到该腿自己的字段编辑器并独立保存。"""
    import copy

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.strategy_legs_page import StopEditor, StrategyLegsPage

    cfg = copy.deepcopy(MIN_CFG)
    context = AppContext(root=tmp_path, cfg=cfg)
    page = StrategyLegsPage(context)
    page.resize(1100, 700)
    page.show()
    qapp.processEvents()
    row = page.rows[0]

    page.select(row, "risk")
    qapp.processEvents()
    assert page.stack.currentWidget() is row.modules["risk"]
    assert "头寸规模" in page.panel_title.text()
    row.modules["risk"].risk_pct.setValue(1.25)
    assert page._dirty

    page.select(row, "stop")
    qapp.processEvents()
    editor = row.modules["stop"]
    assert isinstance(editor, StopEditor)
    assert page.stack.currentWidget() is editor
    assert "风险层" in page.panel_title.text()
    editor.trail.setCurrentText("60分钟")
    editor.kind.setCurrentIndex(editor.kind.findData("chandelier"))
    editor.atr_mult.setValue(3.5)

    page.select(row, "params")
    assert "策略参数" in page.panel_title.text()
    page.save()
    qapp.processEvents()
    saved = context.cfg["strategy"]["legs"][0]
    assert saved["modules"]["risk"]["risk_per_trade_pct"] == 1.25
    assert saved["trail_timeframe"] == "60"
    assert saved["modules"]["stop"]["generic_stop"]["kind"] == "chandelier"
    assert saved["modules"]["stop"]["generic_stop"]["atr_mult"] == 3.5
    page.close()
    qapp.processEvents()


def test_leg_flatten_cell_shows_effective_times_and_overnight(qapp, tmp_path) -> None:
    """清仓格显示真正会生效的钟点；选「隔夜持有」就显示「隔夜」，时刻框跟着灰掉。"""
    import copy

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.strategy_legs_page import StrategyLegsPage

    cfg = copy.deepcopy(MIN_CFG)
    cfg["strategy"]["flatten_at_close"] = True
    cfg["strategy"]["flatten_times"] = ["14:55", "22:55"]
    cfg["risk"]["contracts"] = {
        "fu": {
            "name": "燃油",
            "margin_rate_pct": 10.0,
            "multiplier": 10.0,
            "flatten_times": "14:55,22:55",
        }
    }
    cfg["strategy"]["legs"][0]["modules"] = {"flatten": {"flatten_at_close": True}}
    page = StrategyLegsPage(AppContext(root=tmp_path, cfg=cfg))
    page.show()
    qapp.processEvents()
    row = page.rows[0]
    assert row.flatten_btn.text() == "14:55、22:55"
    editor = row.modules["flatten"]
    assert editor.mode() == editor.MODE_DAILY
    assert editor.times.isEnabled()
    editor.modes[editor.MODE_OVERNIGHT].setChecked(True)
    qapp.processEvents()
    assert row.flatten_btn.text() == "隔夜"
    assert not editor.times.isEnabled()
    editor.modes[editor.MODE_DAILY].setChecked(True)
    assert editor.times.isEnabled()
    page.close()
    qapp.processEvents()


def test_leg_flatten_three_modes_map_to_two_keys(qapp) -> None:
    """三档单选落到 flatten_at_close / flatten_on_friday：周末档不再需要先勾别的开关。"""
    from src.qt_ui.pages.strategy_legs_page import FlattenEditor

    editor = FlattenEditor({"flatten_at_close": True, "flatten_times": ["14:55"]}, {})
    assert editor.mode() == editor.MODE_DAILY
    assert editor.collect()["flatten_on_friday"] is False

    editor.modes[editor.MODE_WEEKEND].setChecked(True)
    values = editor.collect()
    assert values["flatten_at_close"] is True
    assert values["flatten_on_friday"] is True
    assert values["flatten_times"] == ["14:55"]

    editor.modes[editor.MODE_OVERNIGHT].setChecked(True)
    values = editor.collect()
    assert values["flatten_at_close"] is False
    assert values["flatten_on_friday"] is False
    # 隔夜不留用不上的清仓钟点。
    assert values["flatten_times"] == []

    # 旧配置「到点平仓=关 + 周末=开」是死组合，打开时按隔夜显示，保存后清掉周末键。
    legacy = FlattenEditor({"flatten_at_close": False, "flatten_on_friday": True}, {})
    assert legacy.mode() == legacy.MODE_OVERNIGHT
    assert legacy.collect()["flatten_on_friday"] is False


def test_leg_flatten_cell_shows_inherited_global_value(qapp, tmp_path) -> None:
    """没添加「清仓方式」的腿，格子里显示跟随全局后真正会执行的清仓方式。"""
    import copy

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.strategy_legs_page import StrategyLegsPage

    def _first_row(cfg):
        page = StrategyLegsPage(AppContext(root=tmp_path, cfg=cfg))
        page.show()
        qapp.processEvents()
        row = page.rows[0]
        assert "flatten" not in row.modules
        return page, row

    cfg = copy.deepcopy(MIN_CFG)
    cfg["strategy"]["flatten_at_close"] = True
    cfg["strategy"]["flatten_times"] = ["14:55", "22:55"]
    page, row = _first_row(cfg)
    assert row.flatten_btn.text() == "全局·14:55、22:55"
    page.close()

    cfg["strategy"]["flatten_at_close"] = False
    page, row = _first_row(cfg)
    assert row.flatten_btn.text() == "全局·隔夜"
    page.close()

    cfg["strategy"]["flatten_at_close"] = True
    cfg["strategy"]["flatten_on_friday"] = True
    page, row = _first_row(cfg)
    assert row.flatten_btn.text() == "全局·周末/节前"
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


def test_run_page_colors_enabled_legs(qapp, tmp_path) -> None:
    """启用的腿用运行状态同款绿色，故障红色，未启用灰色。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.run_page import RunPage
    from src.qt_ui.theme import tokens

    page = RunPage(AppContext(root=tmp_path, cfg=MIN_CFG))
    cfg = {
        "strategy": {
            "legs": [
                {"symbol": "fu2703", "engine": "ema_swing", "timeframe": "15", "enabled": True},
                {"symbol": "ag2702", "engine": "multi_factor", "timeframe": "15", "enabled": False},
                {"symbol": "lh2703", "engine": "ema_swing", "timeframe": "15", "enabled": True},
                {"symbol": "cu2703", "engine": "keltner", "timeframe": "15"},
            ]
        }
    }
    page._refresh_engine_card(
        cfg,
        {
            "frozen_symbols": ["lh2703"],
            "market_health": {
                "fu2703|15": {"symbol": "fu2703", "status": "error", "error": "天勤断开"},
                "cu2703|15": {"symbol": "cu2703", "status": "ok"},
                "ag2702|15": {"symbol": "ag2702", "status": "error", "error": "不该盖过未启用"},
            },
        },
        running=True,
    )
    paints = {
        label.text().split(" · ")[0]: label.styleSheet()
        for label in page._engine_leg_labels
    }
    tips = {
        label.text().split(" · ")[0]: label.toolTip()
        for label in page._engine_leg_labels
    }
    assert tokens.DANGER in paints["fu2703"]
    assert "天勤断开" in tips["fu2703"]
    assert tokens.TEXT_MUTED in paints["ag2702"]
    assert tokens.DANGER not in paints["ag2702"]
    assert tokens.DANGER in paints["lh2703"]
    assert "冻结" in tips["lh2703"]
    assert tokens.OK in paints["cu2703"]

    page._engine_signature = None
    page._refresh_engine_card(cfg, {}, running=False)
    parked = {
        label.text().split(" · ")[0]: label.styleSheet()
        for label in page._engine_leg_labels
    }
    assert tokens.OK in parked["fu2703"]
    assert tokens.OK in parked["lh2703"]
    assert tokens.TEXT_MUTED in parked["ag2702"]
    page.close()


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


def test_run_page_keeps_engine_legs_when_window_short(qapp, tmp_path) -> None:
    """窗口不够高时整页滚动，不能把策略引擎卡的腿文字压成半截。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.run_page import RunPage

    page = RunPage(AppContext(root=tmp_path, cfg=MIN_CFG))
    page.resize(1100, 520)
    page.show()
    qapp.processEvents()
    page.refresh()
    # 滚动区要两轮事件循环才会把内容撑到最小高度，等它稳定再断言。
    for _ in range(3):
        qapp.processEvents()

    card = page._cards["engine"][0].parentWidget()
    assert card.height() >= card.minimumSizeHint().height()
    for label in page._engine_leg_labels:
        # 高度低于折行后的需要高度时 QLabel 会把文字裁掉。
        assert label.height() >= label.heightForWidth(max(1, label.width()))
    page.close()


def test_run_page_limits_engine_legs_height(qapp, tmp_path) -> None:
    """腿多了在卡内滚动：默认只露出两条，再多也不把下面的卡挤出屏幕。"""
    import copy

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.run_page import RunPage

    page = RunPage(AppContext(root=tmp_path, cfg=MIN_CFG))
    page.resize(1440, 900)
    page.show()
    qapp.processEvents()

    def risk_detail_height() -> int:
        page._risk_detail_fit_width = -1
        page._fit_risk_detail_height()
        qapp.processEvents()
        return page._cards["risk"][1].height()

    page._refresh_risk_card(page.context.cfg, {}, False)
    qapp.processEvents()
    detail = page._cards["risk"][1]
    assert detail.text().splitlines() == [
        "资金 10.0 万 · 单日最大亏损 5,000",
        "单笔风险 0.8% · 保证金 80%",
    ]
    two_lines = risk_detail_height()
    assert two_lines <= detail.fontMetrics().lineSpacing() * 2 + 8
    detail.setText(detail.text().replace(" · 单日最大亏损", "\n单日最大亏损", 1))
    three_lines = risk_detail_height()
    assert three_lines > two_lines
    page._refresh_risk_card(page.context.cfg, {}, False)
    qapp.processEvents()
    assert risk_detail_height() == two_lines

    def show_legs(count: int) -> None:
        cfg = copy.deepcopy(MIN_CFG)
        cfg["strategy"]["legs"] = [
            {"symbol": f"fu{i:04d}", "engine": "ema_swing", "timeframe": "15"}
            for i in range(count)
        ]
        page._engine_signature = None
        page._refresh_engine_card(cfg, {})
        # 滚动区要两轮事件循环才会把内容撑到最小高度。
        for _ in range(3):
            qapp.processEvents()

    show_legs(1)
    one = page.engine_legs_scroll.height()
    assert not page.engine_legs_scroll.verticalScrollBar().isVisible()

    show_legs(2)
    two = page.engine_legs_scroll.height()
    assert two > one
    assert not page.engine_legs_scroll.verticalScrollBar().isVisible()
    # 「N 条腿」跟标题同一行，并且在腿列表上方，不再单独占一行。
    card = page._cards["engine"][0].parentWidget()
    count = page._cards["engine"][0]
    assert count.text() == "2 条腿"
    assert count.x() > card.title_label.x()
    assert count.y() < page.engine_legs_scroll.y()
    assert page._cards["engine"][1].text() == ""
    count_x = count.x()

    changed = copy.deepcopy(MIN_CFG)
    changed["strategy"]["legs"] = [
        {"symbol": "fu0000", "engine": "ema_swing", "timeframe": "5"},
        {"symbol": "fu0001", "engine": "ema_swing", "timeframe": "15"},
    ]
    page._engine_signature = None
    page._refresh_engine_card(
        changed,
        {"legs": [
            {"symbol": "fu0000", "timeframe": "15"},
            {"symbol": "fu0001", "timeframe": "15"},
        ]},
    )
    qapp.processEvents()
    hint = page._cards["engine"][1]
    assert "常驻仍用启动时的策略腿" in hint.text()
    assert hint.isVisible()
    assert hint.y() < page.engine_legs_scroll.y()
    # 提示出现时条数停在原位，提示从条数右边开始。
    assert abs(count.x() - count_x) <= 2
    assert hint.x() >= count.x() + count.width() - 2

    same = copy.deepcopy(MIN_CFG)
    same["strategy"]["legs"] = [
        {"symbol": "fu0000", "engine": "ema_swing", "timeframe": "15"},
        {"symbol": "fu0001", "engine": "ema_swing", "timeframe": "15"},
    ]
    page._engine_signature = None
    page._refresh_engine_card(same, {})
    qapp.processEvents()
    assert hint.text() == ""
    assert abs(count.x() - count_x) <= 2

    show_legs(4)
    assert page.engine_legs_scroll.height() == two
    assert page.engine_legs_scroll.verticalScrollBar().isVisible()

    show_legs(12)
    assert page.engine_legs_scroll.height() == two
    assert page.engine_legs_scroll.verticalScrollBar().isVisible()
    for label in page._engine_leg_labels:
        assert label.height() >= label.heightForWidth(max(1, label.width()))
    page.close()


def test_main_window_uses_bundled_icon(qapp, tmp_path) -> None:
    """主窗口必须带上项目自带的图标，否则任务栏会退回系统默认图标。"""
    from src.qt_ui.app import MainWindow
    from src.qt_ui.assets import app_icon_path
    from src.qt_ui.context import AppContext

    assert app_icon_path("app.ico") is not None
    assert app_icon_path("app.png") is not None

    window = MainWindow(AppContext(root=tmp_path, cfg=MIN_CFG))
    icon = window.windowIcon()
    assert not icon.isNull()
    assert not icon.pixmap(32, 32).isNull()
    window.close()


def test_log_window_filters_and_searches(qapp, tmp_path) -> None:
    """日志窗口：级别筛选、关键字搜索、traceback 续行跟随上一条日志。"""
    from src.qt_ui.app import MainWindow
    from src.qt_ui.context import AppContext

    window = MainWindow(AppContext(root=tmp_path, cfg=MIN_CFG))
    window.show()
    qapp.processEvents()

    window._append_log("21:00:00 | INFO    | 扫描完成 fu2701")
    window._append_log("21:00:01 | WARNING | 滑点偏大 fu2701")
    window._append_log("21:00:02 | ERROR   | 下单失败 lh2703")
    window._append_log("Traceback (most recent call last):")
    window._append_log("21:00:03 | INFO    | 心跳正常")

    window.log_level.setCurrentIndex(window.log_level.findData("WARNING"))
    text = window.log_view.toPlainText()
    assert "滑点偏大" in text and "下单失败" in text
    assert "Traceback (most recent call last)" in text
    assert "扫描完成" not in text and "心跳正常" not in text

    window.log_level.setCurrentIndex(window.log_level.findData("ALL"))
    window.log_filter.setText("心跳")
    lines = window.log_view.toPlainText().splitlines()
    assert lines == ["21:00:03 | INFO    | 心跳正常"]

    window.log_filter.clear()
    window.log_level.setCurrentIndex(window.log_level.findData("ALL"))
    assert len(window.log_view.toPlainText().splitlines()) == 5

    # 点「日志」按钮打开独立窗口（最大化），菜单项勾选状态跟着同步。
    window._toggle_log_window()
    for _ in range(3):
        qapp.processEvents()
    assert window.log_window.isVisible()
    assert window._log_action.isChecked()
    window._toggle_log_window()
    qapp.processEvents()
    assert not window.log_window.isVisible()
    assert not window._log_action.isChecked()

    window.close()


def test_log_center_category_filters_and_history(qapp, tmp_path) -> None:
    """日志中心：四类筛选、错误联动、清空，以及从日志文件回读历史。"""
    from datetime import datetime

    from src.qt_ui.app import MainWindow
    from src.qt_ui.context import AppContext
    from src.utils.log_center import (
        CHANNEL_ACTION,
        CHANNEL_ERROR,
        CHANNEL_RUN,
        CHANNEL_SYSTEM,
    )

    window = MainWindow(AppContext(root=tmp_path, cfg=MIN_CFG))
    window.show()
    qapp.processEvents()
    window._clear_log()

    seen: list[tuple[str, str]] = []
    window.context.bridge.log_record.connect(lambda text, channel: seen.append((text, channel)))
    window.context.emit_log("切换账户资料", CHANNEL_SYSTEM)
    assert seen and seen[-1] == ("切换账户资料", CHANNEL_SYSTEM)

    window._append_log_record("21:00:00 | INFO    | 系统就绪", CHANNEL_SYSTEM)
    window._append_log_record("21:00:01 | INFO    | 扫描完成", CHANNEL_RUN)
    window._append_log_record("21:00:02 | SUCCESS | 下单成功", CHANNEL_ACTION)
    window._append_log_record("21:00:03 | ERROR   | 扫描失败", CHANNEL_RUN)
    window._append_log_record("Traceback (most recent call last):", CHANNEL_RUN)

    def view_text() -> str:
        return window.log_view.toPlainText()

    window.log_channel.setCurrentIndex(window.log_channel.findData(CHANNEL_SYSTEM))
    assert "系统就绪" in view_text() and "切换账户资料" in view_text()
    assert "扫描完成" not in view_text() and "下单成功" not in view_text()

    window.log_channel.setCurrentIndex(window.log_channel.findData(CHANNEL_ACTION))
    assert "下单成功" in view_text()
    assert "扫描完成" not in view_text() and "系统就绪" not in view_text()

    window.log_channel.setCurrentIndex(window.log_channel.findData(CHANNEL_RUN))
    assert "扫描完成" in view_text() and "扫描失败" in view_text()
    assert "Traceback (most recent call last)" in view_text()

    window.log_channel.setCurrentIndex(window.log_channel.findData(CHANNEL_ERROR))
    assert "扫描失败" in view_text() and "Traceback (most recent call last)" in view_text()
    assert "扫描完成" not in view_text() and "系统就绪" not in view_text()

    # 类别与级别、关键字仍可叠加：全部类别 + 警告及以上只剩错误相关行。
    window.log_channel.setCurrentIndex(0)
    window.log_level.setCurrentIndex(window.log_level.findData("WARNING"))
    assert "扫描失败" in view_text() and "下单成功" not in view_text()
    window.log_level.setCurrentIndex(window.log_level.findData("ALL"))
    window.log_filter.setText("下单")
    assert view_text().strip() == "21:00:02 | SUCCESS | 下单成功"
    window.log_filter.clear()

    # 清空只清窗口缓冲，随后仍能实时追加。
    window._clear_log()
    assert window.log_view.toPlainText() == ""
    assert "0 / 0" in window.log_count.text()
    window._append_log_record("21:00:04 | INFO    | 清空后追加", CHANNEL_RUN)
    assert "清空后追加" in view_text()

    # 从文件回读历史：写入一条操作日志后刷新，应出现在视图里。
    day = datetime.now().strftime("%Y-%m-%d")
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    with (logs_dir / f"action_{day}.log").open("a", encoding="utf-8") as handle:
        handle.write(
            f"{day} 21:30:00.000 | SUCCESS  | action | - | tests.manual:run - 手动下单历史\n"
        )
    window._refresh_log()
    assert "手动下单历史" in view_text()

    window.close()


def test_run_page_notice_card(qapp, tmp_path, monkeypatch) -> None:
    """运行提示：启用的腿写出交割日；临近交割变黄。没有腿、也没有异常时整卡隐藏。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.run_page import NOTICE_MAX_HEIGHT, RunPage
    from src.qt_ui.theme import tokens

    page = RunPage(AppContext(root=tmp_path, cfg=copy.deepcopy(MIN_CFG)))
    page._refresh_notices({}, False)
    quiet = page.notice_label.text()
    assert "交割月" in quiet
    assert "最晚" in quiet
    assert not page.notice_card.isHidden()
    assert page.notice_scroll.height() <= NOTICE_MAX_HEIGHT

    def near(symbol, now=None):
        return (f"{symbol} 交割月是 2027年1月，最晚 2026-12-31 日盘收盘前换月", True)

    monkeypatch.setattr("src.risk.delivery.live_hint", near)
    page._refresh_notices({}, False)
    assert tokens.WARN in page.notice_label.text()
    assert "2026-12-31" in page.notice_label.text()

    page.context.cfg = {"strategy": {"legs": []}}
    page._refresh_notices({}, False)
    assert page.notice_card.isHidden()

    page.context.cfg = copy.deepcopy(MIN_CFG)
    monkeypatch.setattr("src.risk.delivery.live_hint", lambda symbol, now=None: ("", False))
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


def test_accounts_page_trade_records_tab(qapp, tmp_path) -> None:
    """「交易记录」是固定表头的表格，平仓行带实际盈亏。"""
    from src.account.signal_book import append_trade, new_book
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.accounts_page import AccountsPage

    book = new_book(10000, version="test", started_at="2026-10-01 09:00:00")
    append_trade(
        book,
        symbol="bu2612",
        offset="开仓",
        direction="多",
        price=100,
        volume=1,
        multiplier=10,
        commission=2,
        when="2026-10-08 09:00:00",
    )
    append_trade(
        book,
        symbol="bu2612",
        offset="平仓",
        direction="多",
        price=110,
        volume=1,
        multiplier=10,
        commission=1,
        when="2026-10-08 15:00:00",
    )
    page = AccountsPage(AppContext(root=tmp_path, cfg=MIN_CFG))
    page._render(book)
    assert page.tabs.tabText(page.tabs.indexOf(page.ledger_table)) == "交易记录"
    assert page.ledger_table.rowCount() == 2
    assert page.ledger_table.horizontalHeaderItem(8).text() == "平仓盈亏"
    assert page.ledger_table.item(0, 8).text() == "—"
    assert page.ledger_table.item(1, 8).text() == "+100.00"
    # 开仓费 2 元 + 平仓费 1 元 → 净 97。
    assert page.ledger_table.item(1, 9).text() == "+97.00"
    assert page.tabs.tabText(page.tabs.count() - 1) == "资金变动"
    assert page.cashflow_table.rowCount() == 4
    assert [
        page.cashflow_table.item(index, 1).text()
        for index in range(4)
    ] == ["初始资金", "手续费", "交易盈亏", "手续费"]
    assert page.cashflow_table.item(2, 2).text() == "+100.00"


def test_accounts_page_stats_tab(qapp, tmp_path) -> None:
    """账户分析的新「账户统计」标签能按账本算出胜率、分品种和日历。"""
    from src.account.signal_book import append_trade, new_book
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.accounts_page import AccountsPage

    book = new_book(10000, version="test", started_at="2026-10-01 09:00:00")
    append_trade(
        book,
        symbol="bu2612",
        offset="开仓",
        direction="多",
        price=100,
        volume=1,
        multiplier=10,
        bar_id="2026-10-08 09:00:00",
        when="2026-10-08 09:00:00",
    )
    append_trade(
        book,
        symbol="bu2612",
        offset="平仓",
        direction="多",
        price=110,
        volume=1,
        multiplier=10,
        bar_id="2026-10-08 15:00:00",
        when="2026-10-08 15:00:00",
    )
    page = AccountsPage(AppContext(root=tmp_path, cfg=MIN_CFG))
    panel = page.stats_panel
    panel.set_book(book, MIN_CFG)
    assert panel.stat_values["win"].text() == "100.00%"
    assert panel.symbol_table.rowCount() == 1
    assert panel.symbol_table.item(0, 0).text() == "bu2612"
    assert panel.symbol_table.item(0, 4).text() == "+100.00"
    assert panel.calendar_grid.count() >= 7
    assert panel._tab_buttons["权益"].text() == "账户权益"
    assert panel._equity_checks["权益"].text() == "账户权益"
    panel._on_chart_mode("盈亏")
    assert panel.chart._mode == "当日盈亏"
    panel._on_trend_tab("收益率")
    assert panel.chart._mode == "累计收益率"

    panel._on_trend_tab("权益")
    panel._equity_checks["市值权益"].setChecked(True)
    assert panel._equity_checks["市值权益"].isChecked()
    assert not panel._equity_checks["权益"].isChecked()
    panel._equity_checks["资金使用率"].setChecked(True)
    assert panel._equity_checks["市值权益"].isChecked()
    assert panel._equity_checks["资金使用率"].isChecked()
    panel._equity_checks["市值权益"].setChecked(False)
    # 两个都不选时自动保留当前这个。
    assert panel._equity_checks["市值权益"].isChecked()


def test_bias_limit_accepts_decimals_even_if_config_has_int(qapp) -> None:
    """乖离率上限旧版可填 3.5；现在在信号过滤器里改，0 也不能锁成整数框。"""
    from PySide6.QtWidgets import QDoubleSpinBox, QSpinBox

    from src.qt_ui.pages.strategy_legs_page import FilterEditor

    _ = qapp
    editor = FilterEditor({"bias": {"max_atr": 0, "atr_period": 20}}, engine="ema_swing")
    assert isinstance(editor.bias_max, QDoubleSpinBox)
    editor.bias_max.setValue(3.5)
    assert editor.collect()["bias"]["max_atr"] == 3.5
    # ATR 根数仍然只能是整数。
    assert isinstance(editor.bias_period, QSpinBox)


def test_setting_widgets_keep_old_free_inputs(qapp, tmp_path) -> None:
    """旧版这些设置项都是自由填写：权益和保证金占用可带小数，上限也不该比旧版紧。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.backtest_page import BacktestPanel
    from src.qt_ui.pages.config_page import ConfigPage
    from src.qt_ui.pages.optimize_page import OptimizePanel
    from src.qt_ui.pages.risk_page import RiskPage

    context = AppContext(root=tmp_path, cfg=copy.deepcopy(MIN_CFG))

    risk = RiskPage(context)
    risk.margin_pct.setValue(62.5)
    assert risk.margin_pct.value() == pytest.approx(62.5)

    backtest = BacktestPanel(context)
    backtest.capital.setValue(41857.8)
    assert backtest.capital.value() == pytest.approx(41857.8)

    optimize = OptimizePanel(context)
    optimize.capital.setValue(41857.8)
    assert optimize.capital.value() == pytest.approx(41857.8)

    config = ConfigPage(context)
    slip_atr = config._combo_widgets["max_entry_slip_atr"]
    slip_points = config._combo_widgets["max_entry_slip_points"]
    assert slip_atr.maximum() >= 100.0
    assert slip_points.maximum() >= 100_000.0


def test_config_page_equity_follows_active_book(qapp, tmp_path, monkeypatch) -> None:
    """交易配置页的账户权益显示当前账本权益，和「账户分析」的当前余额同一个数。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.config_page import ConfigPage

    monkeypatch.setattr(
        "src.risk.dynamic.live_equity_and_peak", lambda root: (47966.85, 50000.0)
    )
    context = AppContext(root=tmp_path, cfg=copy.deepcopy(MIN_CFG))
    page = ConfigPage(context)
    page.reload()
    assert page._combo_widgets["capital"].value() == pytest.approx(47966.85)

    # 账本读不到（新装的、或还没开过账）时退回配置里的数，不能显示 0。
    monkeypatch.setattr("src.risk.dynamic.live_equity_and_peak", lambda root: (None, None))
    page.reload()
    assert page._combo_widgets["capital"].value() == pytest.approx(
        float(MIN_CFG["risk"]["capital"])
    )


def test_vol_margin_checkbox_does_not_change_live_config(qapp, tmp_path) -> None:
    """研究页勾选只进这一次副本。风控页要保存才写交易配置，默认不勾。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.backtest_page import BacktestPanel
    from src.qt_ui.pages.optimize_page import OptimizePanel
    from src.qt_ui.pages.risk_page import RiskPage

    context = AppContext(root=tmp_path, cfg=copy.deepcopy(MIN_CFG))
    risk = RiskPage(context)
    backtest = BacktestPanel(context)
    optimize = OptimizePanel(context)

    assert risk.vol_margin_budget.isChecked() is False
    assert backtest.vol_margin_budget.isChecked() is False
    assert optimize.vol_margin_budget.isChecked() is False
    assert not hasattr(risk, "garch_scale")
    assert not hasattr(backtest, "garch_scale")

    # 风控页勾上后，收集结果里是开，但还没保存，正在用的配置仍没有这一项。
    risk.vol_margin_budget.setChecked(True)
    collected = risk._collect()
    assert collected["risk"]["vol_margin_budget"] is True
    assert "garch_scale" not in collected["risk"]
    assert "vol_margin_budget" not in context.cfg["risk"]

    backtest.vol_margin_budget.setChecked(True)
    run = copy.deepcopy(context.cfg)
    backtest._apply_limits(run, "fu2701")
    assert run["risk"]["vol_margin_budget"] is True
    assert "garch_scale" not in run["risk"]
    assert "vol_margin_budget" not in context.cfg["risk"]

    # 研究页取消勾选时，这一次副本也写成关，不会沿用副本里原来的开。
    run["risk"]["vol_margin_budget"] = True
    optimize.vol_margin_budget.setChecked(False)
    optimize._apply_limits(run, "fu2701")
    assert run["risk"]["vol_margin_budget"] is False
    assert "vol_margin_budget" not in context.cfg["risk"]


def test_form_grid_keeps_uniform_field_width(qapp) -> None:
    """表单值框统一初始宽度，说明跟在右边；只有长文本才按内容放宽。"""
    from PySide6.QtWidgets import QLineEdit, QSpinBox

    from src.qt_ui.widgets.card import FIELD_WIDTH, FormGrid

    form = FormGrid()
    spin = QSpinBox()
    form.add("单笔风险", spin, "止损越远开得越少")
    assert form.grid.columnStretch(1) == 0
    assert form.grid.columnStretch(2) == 1
    assert spin.minimumWidth() >= FIELD_WIDTH

    long_text = QLineEdit("config/" + "很长的路径/" * 30 + "品种与合约.xlsx")
    form.add("品种与合约表", long_text)
    assert long_text.minimumWidth() > FIELD_WIDTH
    assert long_text.minimumWidth() <= 520


def test_filter_form_hugs_value_and_hint(qapp) -> None:
    """过滤器的数字框按文字收窄，说明紧跟在这个框后面，不被更宽的下拉框顶开。"""
    from PySide6.QtWidgets import QComboBox, QLabel, QSpinBox

    from src.qt_ui.pages.strategy_legs_page import FilterEditor
    from src.qt_ui.widgets.card import FIELD_WIDTH

    editor = FilterEditor({}, engine="keltner")
    editor.resize(760, 980)
    editor.show()
    qapp.processEvents()

    spin = editor.bias_period
    note = next(item for item in editor.findChildren(QLabel) if "止损 ATR" in item.text())
    spin_right = spin.mapTo(editor, spin.rect().topRight()).x()
    note_left = note.mapTo(editor, note.rect().topLeft()).x()
    assert isinstance(spin, QSpinBox)
    assert spin.width() < FIELD_WIDTH - 40
    assert 8 <= note_left - spin_right <= 16

    combo = editor.adx_mode
    assert isinstance(combo, QComboBox)
    assert combo.width() < FIELD_WIDTH
    assert combo.view().minimumWidth() > combo.width()

    before = spin.width()
    spin.setValue(10000)
    qapp.processEvents()
    assert spin.width() > before


def test_param_hints_show_factory_defaults(qapp) -> None:
    """专业参数说明要带出厂参考值，改坏后能照原值改回来。"""
    from PySide6.QtWidgets import QLabel

    from src.qt_ui.models.param_form import ParamForm

    form = ParamForm()
    form.load("ema_swing", {"ema_swing": {}})
    texts = [item.text() for item in form.findChildren(QLabel)]
    # 斜率参数改到信号过滤器后，策略参数里仍要带出厂值，方便改坏后对照。
    assert form.values()["slope_min_t"] == 0
    assert any("0.2~10" in text and "出厂 2.5" in text for text in texts)


def test_multi_factor_params_drop_flatten_switch(qapp) -> None:
    """多因子策略参数里不再出现收盘清仓，保存时也不把旧开关写回去。"""
    from PySide6.QtWidgets import QLabel

    from src.qt_ui.models.param_form import ParamForm

    form = ParamForm()
    form.load(
        "multi_factor",
        {
            "multi_factor": {
                "threshold": 0.6,
                "flatten_at_close": True,
                "cta_filter": {"require_di_align": True, "use_adx": True},
            }
        },
    )
    texts = [item.text() for item in form.findChildren(QLabel)]
    assert not any(text.startswith("收盘清仓") for text in texts)
    assert not any("DI" in text and "同向" in text for text in texts)
    saved = form.values()
    assert "flatten_at_close" not in saved
    assert "require_di_align" not in saved.get("cta_filter", {})
    assert saved["cta_filter"]["use_adx"] is True
    assert saved["threshold"] == 0.6
    assert saved["disagree_max"] == 0.7


def test_cta_filter_groups_switch_with_its_settings(qapp) -> None:
    """行情过滤按 ADX、波动、因子分歧分段，开关紧挨自己的设置，分歧上限不留在信号区。"""
    from PySide6.QtWidgets import QLabel

    from src.qt_ui.models.param_form import ParamForm
    from src.strategy.cta_filter import default_cta_filter

    form = ParamForm()
    form.load("multi_factor", {"multi_factor": {"cta_filter": default_cta_filter("multi_factor")}})
    texts = [item.text() for item in form.findChildren(QLabel)]
    adx = texts.index("ADX")
    vol = texts.index("波动")
    disagree = texts.index("因子分歧")
    assert adx < texts.index("启用ADX") < texts.index("ADX周期") < vol
    assert vol < texts.index("启用波动") < texts.index("波动回看根数") < disagree
    assert disagree < texts.index("启用分歧") < texts.index("多因子分歧上限")
    assert texts.index("启用SAR确认（红绿点）") < texts.index("行情过滤")
    saved = form.values()
    assert saved["disagree_max"] == 0.7
    assert saved["cta_filter"]["use_atr"] is True
    assert "require_di_align" not in saved["cta_filter"]


def test_ema_swing_params_grouped_by_series(qapp) -> None:
    """方向、信号、出场分组；三线发散已搬到信号过滤器，参数页不再重复出现。"""
    from PySide6.QtWidgets import QLabel

    from src.qt_ui.models.param_form import ParamForm

    form = ParamForm()
    form.load("ema_swing", {"ema_swing": {}})
    texts = [item.text() for item in form.findChildren(QLabel)]
    for title in ("方向选择器", "信号发生器", "出场逻辑"):
        assert title in texts
    assert "乖离率过滤" not in texts
    assert not any(text.startswith("乖离率") for text in texts)
    # 发散只在过滤器里设一处；参数页仍要把值原样带回去，不能被清掉。
    assert form.values()["use_ema_divergence_filter"] is False
    assert form.values()["divergence_mode"] == "slope_segments"
    assert "开仓：三线发散" not in texts
    assert "发散判据" not in texts
    assert not any(
        path[-1] in {"use_ema_divergence_filter", "divergence_mode"} for path in form._widgets
    )
    # 离交叉根数也搬到信号过滤器；参数页只保留值、不再摆控件（68.13.0）。
    assert form.values()["max_bars_from_cross"] == 0
    assert "离交叉最远根数" not in texts
    assert not any(path[-1] == "max_bars_from_cross" for path in form._widgets)


def test_filter_editor_exposes_divergence_for_any_engine(qapp) -> None:
    """三线发散在过滤器里可开、可换口径，四个口径都能选，默认关。"""
    from src.qt_ui.pages.strategy_legs_page import FilterEditor

    editor = FilterEditor({}, engine="turtle")
    assert editor.divg_on.isChecked() is False
    labels = [editor.divg_mode.itemText(i) for i in range(editor.divg_mode.count())]
    assert labels == [
        "整体宽度一阶差分（最宽松）",
        "两段都要扩张",
        "整体斜率+显著性",
        "两段斜率+显著性（最严格）",
    ]
    assert not any("关闭" in text for text in labels)
    collected = editor.collect()["divergence"]
    assert collected["enabled"] is False
    assert collected["mode"] == "slope_segments"
    # 非均线波段引擎可以单独给三根线和 ATR 根数。
    assert editor.divg_a.value() == 5
    assert editor.divg_c.value() == 30
    assert editor.divg_atr.value() == 20


def test_symbol_combo_reads_enabled_universe_contracts(qapp, tmp_path) -> None:
    """合约下拉读「品种与合约.xlsx」启用=是的合约；未启用的不进列表。"""
    from src.qt_ui.models.catalog import symbol_combo, universe_symbols
    from src.risk.universe_table import write_universe_table

    xlsx = tmp_path / "config" / "品种与合约.xlsx"
    write_universe_table(
        xlsx,
        [
            {"symbol": "fu2701", "name": "燃油", "margin_rate_pct": 10, "multiplier": 10, "commission": 2, "enabled": True},
            {"symbol": "lh2703", "name": "生猪", "margin_rate_pct": 13, "multiplier": 16, "commission": 3, "enabled": True},
            {"symbol": "rb2601", "name": "螺纹", "margin_rate_pct": 9, "multiplier": 10, "commission": 2, "enabled": False},
        ],
    )
    cfg = {"_project_root": str(tmp_path), "risk": {"universe_table": "config/品种与合约.xlsx"}}
    assert universe_symbols(cfg) == ["fu2701", "lh2703"]
    assert universe_symbols({}) == []

    combo = symbol_combo("cu2601", cfg)
    texts = [combo.itemText(index) for index in range(combo.count())]
    assert "fu2701" in texts and "lh2703" in texts
    assert "rb2601" not in texts
    assert combo.currentText() == "cu2601"

    from src.qt_ui.pages.backtest_page import symbols_from_cfg

    merged = symbols_from_cfg({**cfg, "strategy": {"legs": [{"symbol": "cu2601"}]}})
    assert merged[0] == "cu2601"
    assert "fu2701" in merged and "lh2703" in merged


def test_slope_gate_has_inline_toggle(qapp) -> None:
    """斜率门改到信号过滤器后，策略参数里仍保留原来的开关，避免保存时被丢掉。"""
    from src.qt_ui.models.param_form import ParamForm

    form = ParamForm()
    form.load("ema_swing", {"ema_swing": {"use_slope_filter": True}})
    assert "use_slope_filter" not in form._flag_boxes
    assert form.values()["use_slope_filter"] is True


def test_ema_swing_panel_hides_legacy_param_keys(qapp) -> None:
    """均线波段面板只显示两个中文框，旧兼容键隐藏但保存时不丢。"""
    from PySide6.QtWidgets import QLabel

    from src.qt_ui.models.param_form import ParamForm

    legacy = {
        "ema_fast": 60,
        "ema_slow": 120,
        "dir_ema_fast": 60,
        "dir_ema_slow": 120,
        "sig_ema_a": 5,
        "sig_ema_b": 10,
        "sig_ema_c": 20,
    }
    form = ParamForm()
    form.load(
        "ema_swing",
        {
            "ema_swing": {
                **legacy,
                "dir_ema_pair": "60/120",
                "sig_ema_triple": "5/10/20",
            }
        },
    )
    labels = [item.text() for item in form.findChildren(QLabel)]
    for key in legacy:
        assert key.replace("_", " ") not in labels
    assert "方向选择器（单线/双线）" in labels
    assert "信号发生器（3根）" in labels

    values = form.values()
    assert values["dir_ema_pair"] == "60/120"
    assert values["sig_ema_triple"] == "5/10/20"
    for key, expected in legacy.items():
        assert values[key] == expected


def test_ema_swing_ema_editors_are_free_numbers(qapp) -> None:
    """方向/信号均线改成逐个数输入，保存时标签和旧键一起更新。"""
    from PySide6.QtWidgets import QLabel

    from src.qt_ui.models.param_form import ParamForm

    form = ParamForm()
    form.load(
        "ema_swing",
        {"ema_swing": {"dir_ema_pair": "60/120", "sig_ema_triple": "5/10/30"}},
    )
    # 旧版均线根数自由填写，别把上限锁在 500。
    assert form._ema_editors["dir_ema_pair"]._spins[0].maximum() >= 1000
    form._ema_editors["dir_ema_pair"]._spins[0].setValue(21)
    form._ema_editors["dir_ema_pair"]._spins[1].setValue(122)
    for spin, value in zip(form._ema_editors["sig_ema_triple"]._spins, (8, 21, 55)):
        spin.setValue(value)
    values = form.values()
    assert values["dir_ema_pair"] == "21/122"
    assert (values["dir_ema_fast"], values["dir_ema_slow"]) == (21, 122)
    assert (values["ema_fast"], values["ema_slow"]) == (21, 122)
    assert values["sig_ema_triple"] == "8/21/55"
    assert (values["sig_ema_a"], values["sig_ema_b"], values["sig_ema_c"]) == (8, 21, 55)
    # 开关跟参数同一行，不再单独占一行。
    assert "use_dir_filter" not in form._widgets
    assert "use_sig_filter" not in form._widgets
    assert "logical_exit_boundary" not in form._widgets
    assert "use_sar" not in form._widgets
    # 收盘清仓只在「交易配置」总开关 / 策略腿「清仓」字段里调，参数面板不再重复。
    assert ("flatten_at_close",) not in form._widgets
    # SAR 翻向止损单独一行。开仓确认改到信号过滤器，保存时开关不丢。
    labels = [item.text() for item in form.findChildren(QLabel)]
    assert "SAR翻向止损" in labels
    assert "启用SAR确认" not in labels
    assert "use_sar" not in form._flag_boxes
    assert "exit_on_sar" in form._flag_boxes
    assert form.values()["use_sar"] is True
    assert form.values()["use_dir_filter"] is True
    form._flag_boxes["use_dir_filter"].setChecked(False)
    form._flag_boxes["exit_on_sig"].setChecked(False)
    form._flag_boxes["logical_exit_boundary"].setChecked(True)
    values = form.values()
    assert values["use_dir_filter"] is False
    assert values["exit_on_sig"] is False
    assert values["logical_exit_boundary"] is True


def test_ema_swing_direction_single_line_editor(qapp) -> None:
    """方向选择器勾「单线」只填一根 EMA，保存写一个数；取消勾选仍是 a/b 双线。"""
    from src.qt_ui.models.param_form import ParamForm

    form = ParamForm()
    form.load("ema_swing", {"ema_swing": {"dir_ema_pair": "120"}})
    editor = form._ema_editors["dir_ema_pair"]
    assert editor.single_check is not None
    assert editor.is_single() is True
    assert editor._spins[0].value() == 120
    assert editor._spins[1].isHidden() is True
    values = form.values()
    assert values["dir_ema_pair"] == "120"
    assert (values["dir_ema_fast"], values["dir_ema_slow"]) == (120, 120)
    assert (values["ema_fast"], values["ema_slow"]) == (120, 120)

    # 取消单线回到双线：两根都显示，标签写回 a/b。
    editor.single_check.setChecked(False)
    assert editor._spins[1].isHidden() is False
    editor._spins[0].setValue(30)
    editor._spins[1].setValue(90)
    values = form.values()
    assert values["dir_ema_pair"] == "30/90"
    assert (values["dir_ema_fast"], values["dir_ema_slow"]) == (30, 90)
    assert (values["ema_fast"], values["ema_slow"]) == (30, 90)

    # 再勾回单线：只取第一根，旧键统一写同一根。
    editor.single_check.setChecked(True)
    editor._spins[0].setValue(123)
    values = form.values()
    assert values["dir_ema_pair"] == "123"
    assert (values["dir_ema_fast"], values["dir_ema_slow"]) == (123, 123)
    assert (values["ema_fast"], values["ema_slow"]) == (123, 123)


def test_combo_entry_slip_limits_keep_zero_and_round_trip() -> None:
    """开仓滑点上限进组合默认：0 表示关闭，不能被当成缺省值兜底掉。"""
    from src.qt_ui.models.config_model import apply_combo, read_combo

    values = read_combo(
        {"trade": {"max_entry_slip_atr": 0, "max_entry_slip_points": 3.0}}
    )
    assert values["max_entry_slip_atr"] == 0.0
    assert values["max_entry_slip_points"] == 3.0

    out: dict = {}
    apply_combo(out, values)
    assert out["trade"]["max_entry_slip_atr"] == 0.0
    assert out["trade"]["max_entry_slip_points"] == 3.0


def test_rollover_choice_round_trip() -> None:
    """换月接仓只有两项。没写时仍是旧仓映射；选不接仓会写进 backtest.rollover_map。"""
    from src.qt_ui.models.config_model import apply_combo, read_combo

    assert read_combo({})["rollover_map"] == "notional"
    assert read_combo({"backtest": {"rollover_map": "重新信号"}})["rollover_map"] == "signal"

    out: dict = {"backtest": {"rollover_main": True, "slippage_ticks": 1}}
    apply_combo(out, {"rollover_map": "signal", "flatten_at_close": False})
    assert out["backtest"]["rollover_map"] == "signal"
    assert out["backtest"]["rollover_main"] is True
    assert out["backtest"]["slippage_ticks"] == 1



def test_factor_page_keeps_old_page_features(qapp, tmp_path, monkeypatch) -> None:
    """因子挖掘页保留旧版：五盏数据灯、研究目标、日历日期、过关条目与红灯禁跑。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.research_factor_page import FactorMiningPage

    page = FactorMiningPage(AppContext(root=tmp_path))
    page.on_show()
    assert sorted(page.light_labels) == ["cross", "fresh", "kline", "lock", "oi"]
    assert [page.goal.itemText(i) for i in range(page.goal.count())] == [
        "因子筛选",
        "状态识别",
        "全流程",
    ]
    assert page.start.calendarPopup()
    assert page.end.calendarPopup()
    assert page.save_picks_btn.text() == "保存勾选（仍不下单）"

    monkeypatch.setattr(
        "src.research.data_requirements.evaluate_readiness",
        lambda *args, **kwargs: {
            "overall": "red",
            "summary": "缺 K 线",
            "lights": {},
            "missing": ["fu2701：K 线不足"],
        },
    )
    page._refresh_data_lights()
    assert not page.run_btn.isEnabled()

    monkeypatch.setattr(
        "src.research.data_requirements.evaluate_readiness",
        lambda *args, **kwargs: {"overall": "green", "summary": "数据齐", "lights": {}, "missing": []},
    )
    page._refresh_data_lights()
    assert page.run_btn.isEnabled()


def test_review_page_keeps_old_page_features(qapp, tmp_path, monkeypatch) -> None:
    """复盘页保留旧版：日历日期、推荐来源、上线评审单入口与按配置回填。"""
    from PySide6.QtWidgets import QDateEdit, QLineEdit

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.research_review_page import ReviewPage

    # 打开页面时只问「有没有密钥」，测试里不读本机真实密钥库。
    monkeypatch.setattr("src.review.llm_comment.has_saved_key", lambda **_kwargs: False)
    # 显式给空配置：AppContext 不传 cfg 会读本机 config.yaml，
    # 本机若开着 review.auto_push，「默认关闭」这条断言就会被本机配置带偏。
    page = ReviewPage(AppContext(root=tmp_path, cfg={}))
    page.on_show()
    assert isinstance(page.date_edit, QDateEdit)
    assert page.date_edit.calendarPopup()
    assert page.sources_label.text().strip()
    assert page.sheet_btn.text() == "生成上线评审单"
    assert page.interpret_btn.text() == "让大模型解读"
    assert page.interpret_btn.isEnabled() is False
    assert page.llm_key.echoMode() == QLineEdit.Password
    assert page.llm_provider.count() >= 6
    assert page.save_key_btn.text() == "保存接入设置"
    assert page.auto_push.text() == "收盘后自动出复盘并推送到飞书"
    assert page.auto_push.isChecked() is False
    assert page.ask_btn.text() == "追问 AI"
    page.fill_from_config()
    assert page.tf.currentText().strip()
    assert page.trail.currentText().strip()

    # 回填是配置驱动的：配置里打开 auto_push，页面就必须勾上。
    on_page = ReviewPage(AppContext(root=tmp_path, cfg={"review": {"auto_push": True}}))
    on_page.on_show()
    assert on_page.auto_push.isChecked() is True


def test_cross_plan_preview_counts_before_start() -> None:
    """组数在点开始之前就算好：品种 × 策略 × 周期。缺一项就是 0 组。"""
    from src.qt_ui.pages.research_cross_page import (
        cross_plan_preview,
        estimate_cross_seconds,
        preview_span_days,
    )

    empty = cross_plan_preview(
        symbols=12,
        engines=0,
        periods=["15"],
        span_days=30,
        span_note="",
        rollover=False,
        rollover_from_config=False,
        workers=4,
    )
    assert "0 组" in empty
    assert "策略" in empty

    text = cross_plan_preview(
        symbols=12,
        engines=2,
        periods=["5", "15", "30", "60", "D", "W"],
        span_days=344,
        span_note="",
        rollover=True,
        rollover_from_config=False,
        workers=4,
    )
    assert "12 个品种 × 2 套策略 × 6 档周期 = 144 组" in text
    assert "预计大约" in text
    assert "换月" in text
    assert "组数比较多" in text

    fine = estimate_cross_seconds(1, 1, ["15"], span_days=30, rollover=False, workers=4)
    coarse = estimate_cross_seconds(1, 1, ["D"], span_days=30, rollover=False, workers=4)
    rolled = estimate_cross_seconds(1, 1, ["15"], span_days=344, rollover=True, workers=4)
    single = estimate_cross_seconds(1, 1, ["15"], span_days=344, rollover=False, workers=4)
    assert fine > coarse
    assert rolled > single
    assert preview_span_days("", "")[0] == 730
    assert preview_span_days("2026-01-01", "2026-12-11")[0] == 344


def test_cross_page_shows_combo_count_while_selecting(qapp, tmp_path) -> None:
    """勾选变化时，名单下面和右侧进度条同时改组数，不必先点开始。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.research_cross_page import CrossTestPage

    page = CrossTestPage(AppContext(root=tmp_path, cfg=copy.deepcopy(MIN_CFG)))
    page.on_show()
    assert "1 个品种" in page.plan_label.text()
    assert page.progress_label.text() == page.plan_label.text()

    page._check_all(False)
    assert "0 组" in page.plan_label.text()

    from PySide6.QtCore import Qt

    page.symbol_list.item(0).setCheckState(Qt.CheckState.Checked)
    page.engine_list.item(0).setCheckState(Qt.CheckState.Checked)
    page.period_list.item(0).setCheckState(Qt.CheckState.Checked)
    assert "1 个品种 × 1 套策略 × 1 档周期 = 1 组" in page.plan_label.text()
    assert page._running is False


def test_cross_page_dates_are_pickers(qapp, tmp_path) -> None:
    """交叉测试页的起止日期用日历选择器；只有「自定义」时可用。"""
    from PySide6.QtWidgets import QDateEdit

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.research_cross_page import CrossTestPage

    page = CrossTestPage(AppContext(root=tmp_path))
    page.on_show()
    assert isinstance(page.date_start, QDateEdit)
    assert isinstance(page.date_end, QDateEdit)
    assert page.date_start.calendarPopup()
    # 日期框始终可点；改日期会自动切到「自定义」，不再被预设禁用。
    assert page.date_start.isEnabled()
    assert page.date_range.currentText() == "全部可用"
    page.date_start.setDate(page.date_start.date().addDays(-1))
    assert page.date_range.currentText() == "自定义"
    start, end = page._date_range()
    assert len(start) == 10 and len(end) == 10


def test_cross_page_keeps_old_page_tools(qapp, tmp_path, monkeypatch) -> None:
    """交叉测试页保留全选/全不选、多品种验收、导出、双击看K线。组合回测已单独成页。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.research_cross_page import CrossTestPage

    page = CrossTestPage(AppContext(root=tmp_path, cfg=copy.deepcopy(MIN_CFG)))
    page.on_show()
    assert page.check_all_btn.text() == "全选"
    assert page.check_none_btn.text() == "全不选"
    assert page.opt_cross_btn.text() == "用最近优化参数做多品种验收"
    assert page.export_btn.text() == "导出本次交叉测试"
    assert not hasattr(page, "portfolio_btn")

    page._check_all(False)
    assert page.symbol_list.count() >= 1
    for widget in (page.symbol_list, page.engine_list, page.period_list):
        for row in range(widget.count()):
            assert widget.item(row).checkState() == page.period_list.item(0).checkState()
    page._check_all(True)
    assert page.symbol_list.item(0).checkState().value == 2

    warned: list[str] = []
    monkeypatch.setattr(
        "src.qt_ui.pages.research_cross_page.warn",
        lambda _parent, title, _text="": warned.append(title),
    )
    page.opt_cross_validate()
    assert "还没有优化结果" in warned

    # 双击结果行时，能从文字里认出勾选的合约，交给K线弹窗。
    opened: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "src.qt_ui.widgets.kline_dialog.open_kline_dialog",
        lambda _parent, _cfg, symbol, period, _post: opened.append((symbol, period)),
    )
    page.output.setPlainText("fu2701 | ema_swing | 15 | 较好")
    page._on_result_double_clicked(0)
    assert opened and opened[0][0] == "fu2701"


def test_config_page_preset_apply_and_delete(qapp, tmp_path, monkeypatch) -> None:
    """配置页要有整页存档下拉、一键应用与删除；应用结果写回 context。"""
    from PySide6.QtWidgets import QComboBox

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.config_page import ConfigPage
    from src.qt_ui.models.config_presets import add_preset, load_presets

    ctx = AppContext(root=tmp_path, cfg=copy.deepcopy(MIN_CFG))
    saved_cfg = copy.deepcopy(MIN_CFG)
    saved_cfg["risk"]["capital"] = 234567
    add_preset(tmp_path, saved_cfg, name="冒烟存档")
    page = ConfigPage(ctx, None)
    assert page.apply_preset_btn.text() == "一键应用"
    assert page.delete_preset_btn.text() == "删除存档"
    assert page.preset_combo.sizeAdjustPolicy() == QComboBox.SizeAdjustPolicy.AdjustToContents
    assert page.preset_combo.minimumWidth() < 320
    assert page.preset_combo.maximumWidth() <= 420
    assert page.preset_combo.currentText() == "冒烟存档"

    # 双状态改名按钮：第一次进入编辑，第二次按输入内容保存。
    assert page.rename_preset_btn.text() == "修改名称"
    page.toggle_rename_preset()
    assert page.rename_preset_btn.text() == "保存名称"
    assert page.preset_combo.isEditable()
    page.preset_combo.setCurrentText("冒烟存档-改名")
    page.toggle_rename_preset()
    assert page.rename_preset_btn.text() == "修改名称"
    assert not page.preset_combo.isEditable()
    assert page.preset_combo.currentText() == "冒烟存档-改名"
    assert [item["name"] for item in load_presets(tmp_path)] == ["冒烟存档-改名"]

    written: list[dict] = []
    monkeypatch.setattr(ctx, "save", lambda cfg=None: written.append(copy.deepcopy(cfg)))
    monkeypatch.setattr("src.qt_ui.pages.config_page.confirm", lambda *a, **k: True)
    monkeypatch.setattr("src.qt_ui.pages.config_page.info", lambda *a, **k: None)
    page.apply_preset()
    assert written and written[-1]["risk"]["capital"] == 234567

    page.delete_preset()
    assert load_presets(tmp_path) == []
    assert page.preset_combo.currentText() == "（还没有保存过配置）"


def test_config_page_apply_keeps_selected_preset(qapp, tmp_path, monkeypatch) -> None:
    """一键应用后：下拉停在选中的存档，实际配置和页面显示都换成那一份。

    回归点：落盘后 sync_after_config_write 会再 reload 一次配置页，
    旧逻辑会把下拉跳回第一条，看起来像「应用完变成了第一个」。
    """
    from datetime import datetime

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.config_page import ConfigPage
    from src.qt_ui.models.config_presets import add_preset

    add_preset(
        tmp_path,
        {"risk": {"capital": 111111}},
        datetime(2026, 11, 29, 10, 0, 0),
        name="旧存档",
    )
    add_preset(
        tmp_path,
        {"risk": {"capital": 222222}},
        datetime(2026, 11, 30, 10, 0, 0),
        name="新存档",
    )
    ctx = AppContext(root=tmp_path, cfg=copy.deepcopy(MIN_CFG))
    page = ConfigPage(ctx, None)
    page.window = type("FakeWindow", (), {"_pages": {"config": page}})()
    assert page.preset_combo.currentText() == "新存档"

    monkeypatch.setattr("src.qt_ui.pages.config_page.confirm", lambda *a, **k: True)
    monkeypatch.setattr("src.qt_ui.pages.config_page.info", lambda *a, **k: None)
    page.preset_combo.setCurrentText("旧存档")
    page.apply_preset()

    assert page.preset_combo.currentText() == "旧存档"
    assert ctx.cfg["risk"]["capital"] == 111111
    assert page._combo_widgets["capital"].value() == 111111
    assert "已一键应用配置：旧存档" in page.status.text()


def test_backtest_panel_keeps_old_page_features(qapp, tmp_path) -> None:
    """旧版回测页的条件、成交模拟、开仓限制、评估与辅助按钮都要在新版保留。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.backtest_page import BacktestPanel

    panel = BacktestPanel(AppContext(root=tmp_path))
    panel.on_show()
    for name in (
        "source",
        "include_night",
        "flatten",
        "rollover",
        "chain",
        "fill_next_open",
        "mirror",
        "slippage",
        "limits_on",
        "capital",
        "risk_pct",
        "margin_usage",
        "ev_enabled",
        "ev_pf",
        "table_btn",
        "output",
    ):
        assert hasattr(panel, name), f"缺少旧版控件 {name}"
    assert panel.range.count() == 5


def test_ofat_header_lines_up_with_rows(qapp, tmp_path) -> None:
    """全选对准勾选框，控制变量对准变量名，测试挡位对准第一格。点全选会全选或取消。"""
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QCheckBox, QLabel, QLineEdit

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.backtest_page import BacktestPanel

    panel = BacktestPanel(AppContext(root=tmp_path))
    panel.on_show()
    seen: dict[str, bool] = {}

    def _left(widget, dlg):
        return widget.mapTo(dlg, widget.rect().topLeft()).x()

    def _inspect() -> None:
        dlg = qapp.activeModalWidget()
        try:
            assert dlg is not None
            dlg.resize(980, 640)
            qapp.processEvents()
            header_box = next(w for w in dlg.findChildren(QCheckBox) if w.text() == "全选")
            header_name = next(w for w in dlg.findChildren(QLabel) if w.text() == "控制变量")
            header_levels = next(w for w in dlg.findChildren(QLabel) if w.text() == "测试挡位")
            row_boxes = [w for w in dlg.findChildren(QCheckBox) if w.text() == ""]
            names = [
                w
                for w in dlg.findChildren(QLabel)
                if "（" in w.text() and w.width() == header_name.width()
            ]
            assert row_boxes and names
            assert abs(_left(header_box, dlg) - _left(row_boxes[0], dlg)) <= 2
            assert abs(_left(header_name, dlg) - _left(names[0], dlg)) <= 2
            edits = row_boxes[0].parentWidget().findChildren(QLineEdit)
            assert edits
            assert abs(_left(header_levels, dlg) - _left(edits[0], dlg)) <= 2
            header_box.click()
            qapp.processEvents()
            assert all(box.isChecked() for box in row_boxes)
            header_box.click()
            qapp.processEvents()
            assert not any(box.isChecked() for box in row_boxes)
            seen["ok"] = True
        finally:
            if dlg is not None:
                dlg.reject()

    QTimer.singleShot(100, _inspect)
    panel._pick_ofat_factors("multi_factor")
    assert seen.get("ok") is True
    panel.deleteLater()
    qapp.processEvents()


def _legs_cfg(tmp_path) -> dict:
    cfg = copy.deepcopy(MIN_CFG)
    cfg["strategy"]["symbols"] = ["fu2701", "rb2701"]
    cfg["strategy"]["legs"] = [
        {
            "symbol": "fu2701",
            "engine": "ema_swing",
            "timeframe": "15",
            "trail_timeframe": "15",
            "params": {},
            "params_version": 1,
            "modules": {},
        },
        {
            "symbol": "rb2701",
            "engine": "dual_ma",
            "timeframe": "60",
            "trail_timeframe": "30",
            "params": {},
            "params_version": 1,
            "modules": {},
        },
    ]
    cfg["trade"]["volume"] = 3
    cfg["risk"]["capital"] = 123456
    return cfg


def test_backtest_config_roundtrip_respects_strategy_legs(qapp, tmp_path, monkeypatch) -> None:
    """配置页拆成交易配置和策略腿后，回测页回填与写回都要按合约命中策略腿。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.models.catalog import read_period
    from src.qt_ui.pages import backtest_page as module
    from src.qt_ui.pages.backtest_page import BacktestPanel

    ctx = AppContext(root=tmp_path, cfg=_legs_cfg(tmp_path))
    panel = BacktestPanel(ctx)
    panel.on_show()

    # 按配置页重新填入：换成第二条腿的合约，要读到它自己的引擎和周期。
    panel.symbol.setCurrentText("rb2701")
    panel._copy_from_config()
    assert panel.engine.currentData() == "dual_ma"
    assert read_period(panel.timeframe) == "60"
    assert read_period(panel.trail) == "30"

    # 把本页参数写入配置页：只改这条腿，别的腿不动，账户权益不写。
    panel.timeframe.setCurrentText("30分")
    monkeypatch.setattr(module, "confirm", lambda *a, **k: True)
    monkeypatch.setattr(module, "info", lambda *a, **k: None)
    panel._write_to_config()
    legs = {leg["symbol"]: leg for leg in ctx.cfg["strategy"]["legs"]}
    assert legs["rb2701"]["engine"] == "dual_ma"
    assert legs["rb2701"]["timeframe"] == "30"
    assert legs["rb2701"]["trail_timeframe"] == "30"
    assert legs["fu2701"]["timeframe"] == "15"
    assert ctx.cfg["risk"]["capital"] == 123456
    assert ctx.cfg["trade"]["volume"] == 3

    # 页面上填了一个不在腿里的合约：写回时新增一条腿，不改别的腿。
    panel.symbol.setCurrentText("ag2701")
    panel._write_to_config()
    legs = {leg["symbol"]: leg for leg in ctx.cfg["strategy"]["legs"]}
    assert "ag2701" in legs
    assert legs["ag2701"]["engine"] == "dual_ma"
    assert legs["fu2701"]["timeframe"] == "15"


def test_cross_and_review_fill_from_config_are_leg_aware(qapp, tmp_path) -> None:
    """交叉测试与复盘的「按配置页重新填入」要读策略腿，而不是只读全局模板。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.models.catalog import read_period
    from src.qt_ui.pages.research_cross_page import CrossTestPage
    from src.qt_ui.pages.research_review_page import ReviewPage
    from PySide6.QtCore import Qt

    ctx = AppContext(root=tmp_path, cfg=_legs_cfg(tmp_path))
    cross = CrossTestPage(ctx)
    assert cross.fill_btn.text() == "按配置页重新填入"
    # 手数取交易手数，不是最小手数。
    assert cross.volume.value() == 3
    cross.capital.setValue(1)
    cross.volume.setValue(1)
    ctx.cfg["risk"]["capital"] = 200000
    ctx.cfg["trade"]["volume"] = 5
    cross.fill_from_config()
    assert cross.capital.value() == 200000
    assert cross.volume.value() == 5
    checked = [
        str(cross.period_list.item(i).data(Qt.ItemDataRole.UserRole))
        for i in range(cross.period_list.count())
        if cross.period_list.item(i).checkState() == Qt.CheckState.Checked
    ]
    assert "15" in checked

    review = ReviewPage(ctx)
    review.symbol.setCurrentText("rb2701")
    review.fill_from_config()
    assert read_period(review.tf) == "60"
    assert read_period(review.trail) == "30"
    assert review.engine.currentText() == "双均线趋势"


def test_governance_defaults_follow_strategy_legs_and_placeholder(qapp, tmp_path) -> None:
    """研究治理的默认策略/周期按策略腿；没有关注品种时用占位项，登记时空品种。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.research_governance_page import PLACEHOLDER_SYMBOL, GovernancePage

    ctx = AppContext(root=tmp_path, cfg=_legs_cfg(tmp_path))
    page = GovernancePage(ctx)
    assert page._default_period() == "15"
    assert page._default_strategy() == "ema_swing"
    assert page._clean_symbol(PLACEHOLDER_SYMBOL) == ""
    assert page.hyp_symbol.currentText() == "fu2701"

    empty_ctx = AppContext(root=tmp_path / "empty", cfg={"strategy": {}, "risk": {}})
    empty_page = GovernancePage(empty_ctx)
    assert empty_page.hyp_symbol.currentText() == PLACEHOLDER_SYMBOL
    empty_page.hyp_title.setText("空关注品种假设")
    empty_page._register_hypothesis()
    from src.research import governance as gov

    rows = gov.list_hypotheses(empty_ctx.root_dir)
    assert rows and rows[-1]["symbol"] == ""


def test_optimize_panel_receives_period_night_from_backtest(qapp, tmp_path, monkeypatch) -> None:
    """旧版优化页的信号周期/止损周期/含当晚夜盘要能从历史回测页同步过来。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.models.catalog import read_period
    from src.qt_ui.pages.backtest_page import BacktestPanel
    from src.qt_ui.pages.research_page import OptimizePanel

    ctx = AppContext(root=tmp_path)
    back = BacktestPanel(ctx)
    back.on_show()
    back.symbol.setCurrentText("fu2701")
    back.timeframe.setCurrentText("30分")
    back.trail.setCurrentText("15分")
    back.include_night.setChecked(True)
    monkeypatch.setattr("src.qt_ui.pages.backtest_page.info", lambda *a, **k: None)
    back._sync_to_optimize()
    assert "30" in str(ctx.research_prefill["timeframe"])
    assert "15" in str(ctx.research_prefill["trail"])
    assert ctx.research_prefill["night"] is True

    opt = OptimizePanel(ctx)
    opt.on_show()
    assert read_period(opt.timeframe) == "30"
    assert read_period(opt.trail) == "15"
    assert opt.include_night.isChecked()
    assert not ctx.research_prefill


def test_extend_end_for_night_pushes_end_to_next_trading_day(qapp, tmp_path) -> None:
    """含当晚夜盘：结束日只到 20:59，夜盘算下一交易日，所以往后推一格。"""
    from src.qt_ui.pages.backtest_page import extend_end_for_night

    cfg = {"_project_root": str(tmp_path), "schedule": {}}
    assert extend_end_for_night("2026-12-01", cfg) == "2026-12-02"


def test_context_desk_session_guard(qapp, tmp_path) -> None:
    """交易台自己登着柜台时启动常驻会开第二条连接；接管常驻不算。"""
    from types import SimpleNamespace

    from src.qt_ui.context import AppContext

    context = AppContext(root=tmp_path, cfg=MIN_CFG)
    assert context.desk_login_block_reason() == ""

    context.desk_session = SimpleNamespace(
        settings=SimpleNamespace(user_id="20318052"),
        gateway=SimpleNamespace(session=SimpleNamespace(phase="idle", ready=False)),
    )
    assert context.desk_login_block_reason() == ""

    # 刚点下连接登录、phase 还是 idle，但后台任务已经开始：同样必须拦住常驻。
    context.desk_login_busy = True
    busy_reason = context.desk_login_block_reason()
    assert "正在登录" in busy_reason
    assert "20318052" in busy_reason
    assert "踢" in busy_reason
    context.desk_login_busy = False

    context.desk_session = SimpleNamespace(
        settings=SimpleNamespace(user_id="20318052"),
        gateway=SimpleNamespace(session=SimpleNamespace(phase="ready", ready=True)),
    )
    reason = context.desk_login_block_reason()
    assert "20318052" in reason
    assert "踢" in reason

    released: list[int] = []
    context.desk_session_closer = lambda: released.append(1)
    assert context.release_desk_session() == ""
    assert released == [1]
    assert context.desk_session is None

    context.desk_session = SimpleNamespace(
        settings=SimpleNamespace(user_id="20318052"),
        gateway=SimpleNamespace(session=SimpleNamespace(phase="ready", ready=True)),
    )
    context.desk_session_closer = lambda: "还在等柜台回应"
    assert "等" in context.release_desk_session()
    assert context.desk_session is not None

    context.desk_session_closer = lambda: ""
    context.desk_login_busy = True
    assert context.release_desk_session() == ""
    assert context.desk_login_busy is False


def test_chart_page_marks_desk_login_busy_before_background_connect(
    qapp, tmp_path
) -> None:
    """连接刚点下、phase 仍为 idle 时，启动常驻也必须被拦住。"""
    from types import SimpleNamespace

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

    context = AppContext(root=tmp_path, cfg=MIN_CFG)
    page = ChartPage(context)
    try:
        fake_trader = SimpleNamespace(
            settings=SimpleNamespace(
                user_id="20318052",
                account_kind="live",
                is_self_test=False,
            ),
            gateway=SimpleNamespace(
                session=SimpleNamespace(phase="idle", ready=False)
            ),
        )

        def fake_ensure():
            context.desk_session = fake_trader
            return fake_trader

        started: list[tuple[str, object]] = []
        page._ensure = fake_ensure  # type: ignore[method-assign]
        page._run_session_bg = (  # type: ignore[method-assign]
            lambda waiting, work: started.append((waiting, work))
        )
        page._connect()
        assert started
        assert context.desk_login_busy is True
        reason = context.desk_login_block_reason()
        assert "正在登录" in reason
        assert "20318052" in reason

        page._finish_session_bg()
        assert context.desk_login_busy is False
    finally:
        page.shutdown()


def test_release_desk_session_falls_back_to_shutdown(qapp, tmp_path) -> None:
    """没有页面注册 closer 时也要能断开，不能带着第二天连接启动常驻。"""
    from types import SimpleNamespace

    from src.qt_ui.context import AppContext

    context = AppContext(root=tmp_path, cfg=MIN_CFG)
    closed: list[int] = []
    context.desk_session = SimpleNamespace(shutdown=lambda: closed.append(1))
    context.desk_login_busy = True
    context.release_desk_session()
    assert closed == [1]
    assert context.desk_session is None
    assert context.desk_login_busy is False


def test_chart_page_busy_keeps_session_for_resident(qapp, tmp_path) -> None:
    """后台还在等柜台回报时不能强关连接，此时运行页应放弃启动。"""
    from types import SimpleNamespace

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

    context = AppContext(root=tmp_path, cfg=MIN_CFG)
    page = ChartPage(context)
    closed: list[int] = []
    trader = SimpleNamespace(shutdown=lambda: closed.append(1))
    page.trader = trader

    page._session_busy = True
    context.desk_login_busy = True
    assert "正在登录" in context.desk_login_block_reason()
    assert "等" in page._drop_session()
    assert page.trader is trader
    assert context.desk_login_busy is True

    page._session_busy = False
    assert page._drop_session() == ""
    assert closed == [1]
    assert page.trader is None
    assert context.desk_login_busy is False


def test_market_overview_quote_follows_renamed_strategy_leg(qapp, tmp_path) -> None:
    """策略腿改了合约后，行情总览列表换成新代码。郑商所三位显示成四位。"""
    import copy

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.market_overview_page import MarketOverviewPage

    cfg = copy.deepcopy(MIN_CFG)
    cfg["trade"]["symbol"] = "fu2703"
    cfg["strategy"]["symbols"] = ["fu2703", "SH2703"]
    context = AppContext(root=tmp_path, cfg=cfg)
    page = MarketOverviewPage(context)
    try:
        assert page.quote_table.item(0, 0).text() == "fu2703"
        assert page.quote_table.item(1, 0).text() == "SH2703"

        cfg["strategy"]["symbols"] = ["fu2703", "SH703"]
        context.cfg = cfg
        page._sync_watch_from_cfg()
        assert page.quote_table.item(1, 0).text() == "SH2703"

        cfg["strategy"]["symbols"] = ["fu2703", "MA2701"]
        context.cfg = cfg
        page._sync_watch_from_cfg()
        assert page.quote_table.item(1, 0).text() == "MA2701"
        assert page.quote_table.item(0, 0).text() == "fu2703"
    finally:
        page.shutdown()


def test_chart_page_registers_desk_session_closer(qapp, tmp_path) -> None:
    """运行页通过 AppContext 让 K 线页断开，而不是直接碰页面控件。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

    context = AppContext(root=tmp_path, cfg=MIN_CFG)
    page = ChartPage(context)
    assert context.desk_session_closer == page._drop_session


def test_run_page_blocks_double_login_when_desk_logged_in(qapp, tmp_path, monkeypatch) -> None:
    """交易台登着时手动启动先确认断开；定时启动不弹窗，直接放弃。"""
    import copy
    from types import SimpleNamespace

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.run_page import RunPage

    context = AppContext(root=tmp_path, cfg=copy.deepcopy(MIN_CFG))
    context.desk_session = SimpleNamespace(
        settings=SimpleNamespace(user_id="20318052"),
        gateway=SimpleNamespace(session=SimpleNamespace(phase="ready", ready=True)),
    )
    page = RunPage(context)

    started: list[dict] = []
    released: list[int] = []
    monkeypatch.setattr(context, "start_bot", lambda cfg, **kwargs: started.append(cfg))
    monkeypatch.setattr(context, "release_desk_session", lambda: released.append(1))
    monkeypatch.setattr("src.qt_ui.pages.run_page.warn", lambda *args, **kwargs: None)

    monkeypatch.setattr("src.qt_ui.pages.run_page.confirm", lambda *args, **kwargs: False)
    page.start()
    assert started == []
    assert released == []

    monkeypatch.setattr("src.qt_ui.pages.run_page.confirm", lambda *args, **kwargs: True)
    page.start()
    assert released == [1]
    assert started

    started.clear()
    released.clear()
    monkeypatch.setattr(
        "src.qt_ui.pages.run_page.confirm",
        lambda *args, **kwargs: pytest.fail("定时启动不应弹窗"),
    )
    context.desk_session = SimpleNamespace(
        settings=SimpleNamespace(user_id="20318052"),
        gateway=SimpleNamespace(session=SimpleNamespace(phase="ready", ready=True)),
    )
    page.start(auto=True)
    assert started == []
    assert released == []


def test_rule_editor_page_keeps_old_features(qapp, tmp_path, monkeypatch) -> None:
    """旧版策略编辑器的文件分组、按钮、指标库与结果框都要在新版保留。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.rule_editor_page import RuleEditorPage
    from src.strategy import rule_dsl

    rules = tmp_path / "rules"
    rules.mkdir()
    monkeypatch.setattr(rule_dsl, "rules_dir", lambda: rules)
    monkeypatch.setattr("src.qt_ui.widgets.app_common.register_rule_engines", lambda *a, **k: [])

    ctx = AppContext(root=tmp_path, cfg=copy.deepcopy(MIN_CFG))
    page = RuleEditorPage(ctx, None)
    page.on_show()

    # 左列分组：程序内置 / 我的规则两组都要有。
    root_item = page.file_list.invisibleRootItem()
    group_titles = [root_item.child(i).text(0) for i in range(root_item.childCount())]
    assert any("程序内置" in title for title in group_titles)
    assert any("我的规则" in title for title in group_titles)

    # 旧版控件齐全。
    for name in ("name", "editor", "status", "bt_result", "rule_title", "builder"):
        assert hasattr(page, name), f"缺少旧版控件 {name}"
    assert page.builder.kind_menu.count() >= 30

    # 仅校验不写盘；保存能落到 config/rules。
    page.new_rule()
    page.name.setText("my_smoke_rule")
    assert page.check() is True
    assert page.save() is True
    saved = rules / "my_smoke_rule.yaml"
    assert saved.exists()
    assert "已保存" in page.status.text()

    # 删除刚保存的用户规则，文件消失。
    monkeypatch.setattr(
        "src.qt_ui.pages.rule_editor_page.confirm", lambda *a, **k: True
    )
    page.delete()
    assert not saved.exists()


def test_rule_editor_backtest_uses_engine_override(qapp, tmp_path, monkeypatch) -> None:
    """规则回测走历史回测页的条件，但引擎换成 rule_dsl:<文件名>，结果写回本页。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.rule_editor_page import RuleEditorPage
    from src.qt_ui.pages.research_page import ResearchBacktestPage
    from src.strategy import rule_dsl

    rules = tmp_path / "rules"
    rules.mkdir()
    monkeypatch.setattr(rule_dsl, "rules_dir", lambda: rules)
    monkeypatch.setattr("src.qt_ui.widgets.app_common.register_rule_engines", lambda *a, **k: [])
    ctx = AppContext(root=tmp_path, cfg=copy.deepcopy(MIN_CFG))
    backtest_page = ResearchBacktestPage(ctx)
    backtest_page.on_show()
    window = type("W", (), {})()
    window._pages = {"research_backtest": backtest_page}
    page = RuleEditorPage(ctx, window)
    page.new_rule()
    page.name.setText("bt_smoke_rule")
    page.save()
    assert page._current_stem() == "bt_smoke_rule"

    recorded: dict[str, object] = {}

    def fake_prepare(engine_override=None):
        recorded["engine_override"] = engine_override
        return (copy.deepcopy(MIN_CFG), "fu2701", "", "", engine_override or "")

    def fake_work(
        cfg, symbol, start, end, engine, use_rollover, chain, *, header, on_start=None
    ):
        recorded["engine"] = engine
        recorded["header"] = header
        return "规则回测完成（冒烟）"

    monkeypatch.setattr(backtest_page.panel, "_prepare", fake_prepare)
    monkeypatch.setattr(backtest_page.panel, "_run_backtest_work", fake_work)
    page.backtest()

    # 回测在后台线程里跑，等 task_done 回主线程后再断言。
    import time

    for _ in range(200):
        qapp.processEvents()
        if "规则回测完成" in page.bt_result.toPlainText():
            break
        time.sleep(0.01)
    assert recorded["engine_override"] == "rule_dsl:bt_smoke_rule"
    assert recorded["engine"] == "rule_dsl:bt_smoke_rule"
    assert recorded["header"] == "规则回测"
    assert "规则回测完成" in page.bt_result.toPlainText()


def test_data_pages_split_and_keep_old_features(qapp, tmp_path) -> None:
    """数据管理拆成四页后，原有读图、tick、库存、质检入口仍全部保留。"""
    from PySide6.QtCore import QDate, QTime
    from PySide6.QtWidgets import QPushButton

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.data_source_page import DataSourcePage
    from src.qt_ui.pages.kline_manage_page import KlineManagePage
    from src.qt_ui.pages.kline_validate_page import KlineValidatePage
    from src.qt_ui.pages.tick_collect_page import TickCollectPage

    cfg = copy.deepcopy(MIN_CFG)
    cfg["data"] = {"source": "akshare", "tick": {}, "_project_root": str(tmp_path)}
    cfg["_project_root"] = str(tmp_path)
    context = AppContext(root=tmp_path, cfg=cfg)

    source = DataSourcePage(context)
    kline = KlineManagePage(context)
    tick = TickCollectPage(context)
    validate = KlineValidatePage(context)
    for page in (source, kline, tick, validate):
        page.on_show()
    qapp.processEvents()

    def _labels(page: object) -> list[str]:
        return [button.text() for button in page.findChildren(QPushButton)]

    # 数据源页：行情账号只在这里配置。
    for name in ("tq_user", "tq_password", "tq_account", "show_pwd", "source_status"):
        assert hasattr(source, name), f"数据源页缺少控件 {name}"
    assert source.tq_user is source.tq_account
    for text in ("保存行情源", "新增账号", "修改账号", "删除账号"):
        assert text in _labels(source), f"数据源页缺少按钮 {text}"

    # K线管理页：读图、库存、缓存。
    assert kline.symbol_combo.count() >= 1
    assert kline.symbol_combo.currentText() == "fu2701"
    assert kline.period_combo.currentText() != ""
    assert kline.estimate_label.text() != ""
    assert kline.stop_btn.isEnabled() is False
    assert kline.progress.value() == 0
    for text in (
        "从同花顺读取K线",
        "停止读图",
        "查看本地K线库存",
        "删除本地K线",
        "清除拼合K线",
        "查看这根K线",
        "持仓量覆盖审计",
        "刷新概况",
        "应用上限",
        "清空缓存",
        "刷新数据目录",
    ):
        assert text in _labels(kline), f"K线管理页缺少按钮 {text}"

    # TICK采集页：自动采集、启停、合成、下载、补齐、库存摘要。
    for name in (
        "tick_auto",
        "tick_status_label",
        "tick_toggle_btn",
        "tick_backfill_label",
        "tick_inventory_label",
    ):
        assert hasattr(tick, name), f"TICK采集页缺少控件 {name}"
    assert tick.tick_auto.isChecked() is False
    for text in (
        "查看本地tick库存",
        "查看这段tick",
        "删除本地tick",
        "下载历史 tick",
        "补齐历史 tick",
        "合成K线",
    ):
        assert text in _labels(tick), f"TICK采集页缺少按钮 {text}"

    # K线校验页：校验入口、旧版行情质量报告、导出与明细筛选。
    assert validate.symbol_combo.count() >= 1
    assert validate.symbol_combo.currentText() == "fu2701"
    for text in ("开始校验", "导出Excel", "检查行情质量"):
        assert text in _labels(validate), f"K线校验页缺少按钮 {text}"
    for name in (
        "filter_combo",
        "detail_table",
        "source_table",
        "ema_pair_table",
        "same_view",
        "conclusion_view",
    ):
        assert hasattr(validate, name), f"K线校验页缺少控件 {name}"

    # 时间段校验与旧版一致：开始必须早于结束。
    kline.start_date.setDate(QDate.currentDate())
    kline.end_date.setDate(QDate.currentDate().addDays(-1))
    import pytest

    with pytest.raises(ValueError, match="开始时间必须早于结束时间"):
        kline._dm_range()
    kline.end_date.setDate(QDate.currentDate())
    kline.start_time.setTime(QTime(10, 0))
    kline.end_time.setTime(QTime(11, 0))
    start, end = kline._dm_range()
    assert start < end
    for page in (source, kline, tick, validate):
        page.shutdown()


def test_purge_dialogs_read_contract_from_editable_combo(qapp, tmp_path, monkeypatch) -> None:
    """删除本地K线 / 查看这根K线 / 删除本地tick 的合约框是可编辑下拉框，取合约不能用 QComboBox.text()。"""
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QPushButton

    import src.data.bar_inspect as bar_inspect
    import src.data.inventory as inventory
    import src.data.tick.manage as tick_manage
    import src.qt_ui.pages.kline_manage_page as kline_page
    import src.qt_ui.pages.tick_collect_page as tick_page
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.kline_manage_page import KlineManagePage
    from src.qt_ui.pages.tick_collect_page import TickCollectPage

    cfg = copy.deepcopy(MIN_CFG)
    cfg["data"] = {"source": "akshare", "tick": {}, "_project_root": str(tmp_path)}
    cfg["_project_root"] = str(tmp_path)
    context = AppContext(root=tmp_path, cfg=cfg)
    kline = KlineManagePage(context)
    tick = TickCollectPage(context)
    qapp.processEvents()

    seen: dict[str, dict] = {}
    shown: list[str] = []
    for module in (kline_page, tick_page):
        monkeypatch.setattr(module, "info", lambda *a, **k: shown.append("info"))
        monkeypatch.setattr(module, "error", lambda *a, **k: shown.append(f"error:{a[2]}"))

    def _run(button_text: str, opener) -> None:
        def _click() -> None:
            dlg = qapp.activeModalWidget()
            try:
                assert dlg is not None
                next(b for b in dlg.findChildren(QPushButton) if b.text() == button_text).click()
            finally:
                if dlg is not None:
                    dlg.reject()

        QTimer.singleShot(50, _click)
        opener()

    def _fake_preview(root, **kwargs):
        seen["purge_kline"] = kwargs
        return {"clean_n": 0, "raw_n": 0}

    def _fake_inspect(root, **kwargs):
        seen["inspect"] = kwargs
        raise ValueError("只看参数")

    def _fake_tick_preview(database, **kwargs):
        seen["purge_tick"] = kwargs
        return {"exchange": "SHFE", "symbol": "fu2701", "count": 0, "start": "", "end": ""}

    monkeypatch.setattr(inventory, "preview_purge", _fake_preview)
    monkeypatch.setattr(bar_inspect, "inspect_kline", _fake_inspect)
    monkeypatch.setattr(tick_manage, "preview_purge_ticks", _fake_tick_preview)

    _run("确认删除", kline._on_purge_local_klines)
    _run("查看", kline._on_inspect_local_kline)
    _run("确认删除", tick._on_purge_ticks)

    assert seen["purge_kline"]["symbol"] == "fu2701"
    assert seen["inspect"]["symbol"] == "fu2701"
    assert seen["purge_tick"]["symbol"] == "fu2701"
    assert not any(item.startswith("error:") for item in shown), shown
    kline.shutdown()
    tick.shutdown()


def test_filter_editor_groups_related_gates(qapp) -> None:
    """信号过滤器按闸门分组，并写明指标跟这条腿的信号周期，不能另选 K 线级别。"""
    from PySide6.QtWidgets import QLabel

    from src.qt_ui.pages.strategy_legs_page import FilterEditor

    editor = FilterEditor({}, engine="ema_swing")
    titles = [label.text() for label in editor.findChildren(QLabel)]
    for name in ("SAR", "乖离", "斜率", "ADX", "均线缠绕", "DI", "量能", "收盘前"):
        assert name in titles
    note = next(text for text in titles if "信号周期" in text)
    assert "不能另选级别" in note
    assert editor.collect()["bias"]["atr_period"] == 20
    assert editor.collect()["adx"]["slow_release"] is False
    assert editor.collect()["adx"]["slow_bars"] == 8
    assert "慢跌放行" in titles




def test_combo_dropdown_arrow_visible(qapp) -> None:
    """所有下拉框右侧都要能看见箭头：深色主题下 Fusion 不自绘，靠 QSS 的 down-arrow 图。"""
    from pathlib import Path

    from PySide6.QtWidgets import QComboBox

    from src.qt_ui.theme.qss import load_qss
    from src.qt_ui.theme.tokens import qss_vars

    qss = load_qss()
    assert "QComboBox::down-arrow" in qss
    arrow = Path(qss_vars()["icon_chevron_down"])
    assert arrow.exists(), arrow
    assert arrow.as_posix() in qss

    # 真的画出来才算：在右侧 22px 下拉区里找接近箭头色 #8A94A6 的像素
    combo = QComboBox()
    combo.addItems(["15", "30"])
    combo.resize(160, 32)
    combo.show()
    qapp.processEvents()
    image = combo.grab().toImage()
    hits = 0
    for y in range(image.height()):
        for x in range(max(0, image.width() - 22), image.width()):
            color = image.pixelColor(x, y)
            if (
                abs(color.red() - 0x8A) < 24
                and abs(color.green() - 0x94) < 24
                and abs(color.blue() - 0xA6) < 24
            ):
                hits += 1
    combo.close()
    qapp.processEvents()
    assert hits >= 8, f"下拉箭头没画出来，命中像素 {hits}"


def test_ai_page_has_code_review_entry(qapp, tmp_path) -> None:
    """AI 分析页要有「代码级审查」入口，跑起来时和其他按钮一起禁用。"""
    import copy

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.ai_analysis_page import AiAnalysisPage

    page = AiAnalysisPage(AppContext(root=tmp_path, cfg=copy.deepcopy(MIN_CFG)))
    assert page.review_btn.text() == "代码级审查"
    assert page.review_btn.isEnabled()
    page._set_busy(True, "跑着")
    assert not page.review_btn.isEnabled()
    page._set_busy(False)
    assert page.review_btn.isEnabled()
    page.close()
    qapp.processEvents()


def test_risk_page_remembers_splitter_width(qapp, tmp_path) -> None:
    """风控页分栏宽度：拖动后会提示保存，保存进 ui.risk_splitter，重载后按它恢复。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.risk_page import RiskPage

    page = RiskPage(AppContext(root=tmp_path, cfg=copy.deepcopy(MIN_CFG)))
    page.resize(1400, 800)
    page.show()
    qapp.processEvents()
    # 打开页面本身不能把分栏算成「用户改过」。
    assert not page._splitter_dirty

    page._splitter.moveSplitter(600, 1)
    qapp.processEvents()
    dragged = [int(x) for x in page._splitter.sizes()]
    assert page._splitter_dirty
    assert page.context.cfg.get("ui", {}).get("risk_splitter") is None

    page.save()
    qapp.processEvents()
    assert not page._splitter_dirty
    assert page.context.cfg["ui"]["risk_splitter"] == dragged

    # 重开一页（按已保存的配置）：分栏宽度按记录恢复，不是默认 3:2。
    page.close()
    fresh = RiskPage(AppContext(root=tmp_path, cfg=copy.deepcopy(page.context.cfg)))
    fresh.resize(1400, 800)
    fresh.show()
    qapp.processEvents()
    restored = [int(x) for x in fresh._splitter.sizes()]
    assert abs(restored[0] - dragged[0]) <= 2
    assert abs(restored[1] - dragged[1]) <= 2
    fresh.close()
    qapp.processEvents()


def test_risk_cash_table_last_column_fills_after_refresh(qapp, tmp_path) -> None:
    """风险金额表：首次载入和点重算后，最后一列都铺到表格右边，不留空白。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.risk_page import RiskPage

    page = RiskPage(AppContext(root=tmp_path, cfg=copy.deepcopy(MIN_CFG)))
    page.resize(2200, 900)
    page.show()
    qapp.processEvents()
    table = page.rc_table
    header = table.horizontalHeader()

    def fills() -> bool:
        return abs(header.length() - table.viewport().width()) <= 2

    page.refresh_risk_cash()
    qapp.processEvents()
    assert not table.horizontalScrollBar().isVisible()
    assert fills(), (header.length(), table.viewport().width())
    first_last = table.columnWidth(table.columnCount() - 1)

    # 再点一次重算：列宽不能缩回去、右边不能露出空白。
    page.refresh_risk_cash()
    qapp.processEvents()
    assert not table.horizontalScrollBar().isVisible()
    assert fills(), (header.length(), table.viewport().width())
    assert table.columnWidth(table.columnCount() - 1) == first_last

    # 拖宽右栏：末列跟着变宽铺满，而不是停在内容宽度。
    page.resize(2500, 900)
    qapp.processEvents()
    assert fills(), (header.length(), table.viewport().width())
    assert table.columnWidth(table.columnCount() - 1) > first_last
    page.close()
    qapp.processEvents()


def test_calendar_defaults_to_mtm_and_toggles_to_realized(qapp, tmp_path) -> None:
    """盈亏日历默认逐日盯市；可切到平仓落账，两种口径取各自数据。"""
    import json
    from datetime import date

    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.accounts_page import AccountsPage
    from src.account.signal_book import append_trade, new_book

    book = new_book(10000, version="test", started_at="2026-11-02 09:00:00")
    for offset, price, when in (
        ("开仓", 100, "2026-11-02 09:00:00"),
        ("平仓", 110, "2026-11-03 10:00:00"),
    ):
        append_trade(
            book,
            symbol="bu2612",
            offset=offset,
            direction="多",
            price=price,
            volume=1,
            multiplier=10,
            bar_id=offset + when,
            when=when,
        )
    cache = tmp_path / "data" / "settlement_prices.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(
        json.dumps({"bu2612": {"2026-11-02": 105.0, "2026-11-03": 108.0}}),
        encoding="utf-8",
    )
    page = AccountsPage(AppContext(root=tmp_path, cfg=MIN_CFG))
    panel = page.stats_panel
    panel.set_book(book, MIN_CFG, root=tmp_path)
    report = panel._report
    assert panel._cal_basis == "逐日盯市"
    assert panel._cal_basis_radios["逐日盯市"].isChecked()
    assert report.daily_pnl_mtm == {
        date(2026, 11, 2): 50.0,
        date(2026, 11, 3): 50.0,
    }
    assert report.daily_pnl == {date(2026, 11, 3): 100.0}
    daily, _returns, fell_back = panel._calendar_maps(report)
    assert not fell_back
    assert daily == report.daily_pnl_mtm

    panel._cal_basis_radios["平仓落账"].setChecked(True)
    qapp.processEvents()
    assert panel._cal_basis == "平仓落账"
    daily, _returns, fell_back = panel._calendar_maps(report)
    assert not fell_back
    assert daily == report.daily_pnl
    page.close()


def test_smart_risk_dialog_preview_and_apply(qapp, tmp_path) -> None:
    """智能风控：三档可切、先预览，点应用才改表单/写盘。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.risk_page import RiskPage
    from src.qt_ui.widgets.smart_risk_dialog import SmartRiskDialog

    context = AppContext(root=tmp_path, cfg=copy.deepcopy(MIN_CFG))
    page = RiskPage(context)
    dialog = SmartRiskDialog(context, page, backtest_page=None, parent=page)
    assert dialog.profile_combo.count() == 3
    assert dialog._plan is not None
    assert dialog._plan.profile_key == "balanced"
    assert dialog.leg_table.rowCount() == 1
    assert "智能风控·平衡" in dialog.summary_edit.toPlainText()
    # 构造/预览不改配置、不改表单。
    assert not page._dirty
    assert context.cfg["risk"]["risk_per_trade_pct"] == pytest.approx(0.8)

    idx = dialog.profile_combo.findData("conservative")
    dialog.profile_combo.setCurrentIndex(idx)
    qapp.processEvents()
    assert dialog._plan is not None and dialog._plan.profile_key == "conservative"
    plan = dialog._plan

    dialog.apply_to_form(save=False)
    qapp.processEvents()
    assert page._dirty
    assert page.risk_pct.value() == pytest.approx(plan.risk_patch["risk_per_trade_pct"])
    assert page.margin_pct.value() == pytest.approx(plan.risk_patch["margin_usage_pct"])
    assert page.dyn_dd_half.value() == pytest.approx(plan.risk_patch["dynamic"]["dd_half_pct"])
    assert page.max_volume.value() == plan.max_order_volume
    assert context.cfg["risk"]["risk_per_trade_pct"] == pytest.approx(0.8)  # 只填表未写盘

    dialog.apply_to_form(save=True)
    qapp.processEvents()
    assert not page._dirty
    saved = context.cfg["risk"]
    assert saved["risk_per_trade_pct"] == pytest.approx(plan.risk_patch["risk_per_trade_pct"])
    assert saved["portfolio"]["mode"] == "enforce"
    assert saved["leg"]["default"]["max_daily_loss"] == pytest.approx(
        plan.risk_patch["leg"]["default"]["max_daily_loss"]
    )
    assert (tmp_path / "config" / "config.yaml").exists()
    dialog.close()
    page.close()


def test_backtest_smart_scheme_only_changes_backtest_copy(qapp, tmp_path) -> None:
    """回测页选智能风控方案：只写本次回测副本，不改实盘配置，并写进开跑日志。"""
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.backtest_page import BacktestPanel

    context = AppContext(root=tmp_path, cfg=copy.deepcopy(MIN_CFG))
    panel = BacktestPanel(context)
    assert panel.smart_scheme.count() == 4
    panel._refresh_symbols()
    panel.symbol.setCurrentText("fu2701")
    panel._load_from_cfg()
    idx = panel.smart_scheme.findData("balanced")
    assert idx > 0
    panel.smart_scheme.setCurrentIndex(idx)
    prepared = panel._prepare()
    assert prepared is not None
    cfg, symbol, start, end, engine = prepared
    assert symbol == "fu2701"
    plan = panel._last_smart_plan
    assert plan is not None and plan.profile_key == "balanced"
    assert cfg["risk"]["risk_per_trade_pct"] == pytest.approx(
        plan.risk_patch["risk_per_trade_pct"]
    )
    assert cfg["risk"]["portfolio"]["mode"] == "enforce"
    assert cfg["risk"]["apply_limits"] is True
    assert cfg["trade"]["ctp"]["max_order_volume"] == plan.max_order_volume
    assert cfg["trade"]["volume"] == plan.max_order_volume
    # 原配置不变
    assert context.cfg["risk"]["risk_per_trade_pct"] == pytest.approx(0.8)
    summary = panel._limits_run_summary(cfg, symbol, start, end, engine, False)
    assert "智能风控=平衡" in summary

    # 切回「当前页面」：不套用智能方案
    panel.smart_scheme.setCurrentIndex(0)
    prepared2 = panel._prepare()
    assert prepared2 is not None
    assert panel._last_smart_plan is None
    cfg2 = prepared2[0]
    assert "enforce" not in str(cfg2.get("risk", {}).get("portfolio", {}).get("mode"))
    panel.close()
