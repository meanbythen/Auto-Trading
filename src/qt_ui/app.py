"""Qt 主窗口：菜单栏 + 左侧分组导航 + 右侧内容区 + 底部状态栏。"""

from __future__ import annotations

import sys
from pathlib import Path

from loguru import logger
from PySide6.QtCore import QDateTime, Qt, QTimer
from PySide6.QtGui import QAction, QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QDockWidget,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.pages.placeholder import PlaceholderPage
from src.qt_ui.theme.qss import apply_theme
from src.qt_ui.widgets.sidebar import NavGroups, Sidebar
from src.version import __version__

NAV_GROUPS: NavGroups = [
    ("监控", [("run", "运行"), ("account_analysis", "账户分析")]),
    ("交易", [("desk", "交易台"), ("accounts", "交易账号"), ("config", "交易配置"), ("risk_manage", "风控管理"), ("rule_editor", "策略编辑器")]),
    (
        "策略研究",
        [
            ("research_backtest", "历史回测"),
            ("research_cross", "交叉测试"),
            ("research_optimize", "策略优化"),
            ("research_review", "复盘"),
            ("research_factor", "因子挖掘"),
            ("research_governance", "研究治理"),
        ],
    ),
    ("数据", [("data", "数据管理")]),
    ("测试工具", [
        ("test_go_live", "上线检查"),
        ("sim_counter", "仿真柜台"),
        ("test_once", "试跑一轮信号"),
        ("test_order", "点击下单自检"),
        ("test_full", "完整自检"),
    ]),
]

PAGE_META: dict[str, tuple[str, str]] = {
    "run": ("运行", "启动、停止、暂停与运行日志"),
    "account_analysis": ("账户分析", "权益、程序/柜台持仓、委托、成交、资金与合约"),
    "desk": ("交易台", "状态、连接登录、行情订阅、5 行盘口与手工开平撤；明细在账户分析"),
    "accounts": ("交易账号", "仿真/真实账户与 CTP 登录"),
    "config": ("交易配置", "组合级设置与每条策略腿的模块化配置"),
    "risk_manage": ("风控管理", "全局资金配额、日亏、凯利、动态减仓与下单频率"),
    "rule_editor": ("策略编辑器", "自定义规则 YAML 的编辑与校验"),
    "research_backtest": ("历史回测", "单品种/换月回测，报告写 data/backtest_last.json"),
    "research_cross": ("交叉测试", "策略 × 合约 × 周期组合测试与优选"),
    "research_optimize": ("策略优化", "网格搜索训练/检验分段，只出报告不自动写配置"),
    "research_review": ("复盘", "用当天真实行情检验策略并保存基线"),
    "research_factor": ("因子挖掘", "扫因子、识别市场状态并写入候选池"),
    "research_governance": ("研究治理", "假设登记、追踪链、决策变更与再认证体检"),
    "data": ("数据管理", "K线、tick 与同花顺读图"),
    "sim_counter": ("仿真柜台", "本机柜台启停、报单场景、行情推送与柜台明细"),
    "test_go_live": ("上线检查", "四阶段进度、华泰必测与上线前提示；只提示，不拦截策略开仓"),
    "test_once": ("试跑一轮信号", "登录并只扫描一轮，跑完就停"),
    "test_order": ("点击下单自检", "用常驻同一套点击验同花顺坐标与委托链路"),
    "test_full": ("完整自检", "假K线跑通开平仓、止损、清仓与风控"),
}

LOG_MAX_BLOCKS = 4000


class MainWindow(QMainWindow):
    def __init__(self, context: AppContext | None = None) -> None:
        super().__init__()
        self.context = context or AppContext()
        from src.qt_ui.widgets.wheel_guard import install_wheel_guard

        install_wheel_guard()
        self.setWindowTitle(f"Auto-Trading {__version__} · 期货自动交易台")
        self.resize(1440, 900)
        self.setMinimumSize(1180, 760)

        self._pages: dict[str, QWidget] = {}
        self._nav_actions: dict[str, QAction] = {}

        self._build_ui()
        self._build_menus()
        self._wire_context()
        self.navigate("run")

        self._status_timer = QTimer(self)
        self._status_timer.timeout.connect(self._tick_status)
        self._status_timer.start(2000)
        self._tick_status()

        # 登录时间自动启动放在主窗口：运行页隐藏后自己的计时器会停。
        self._login_timer = QTimer(self)
        self._login_timer.timeout.connect(self._check_login_time)
        self._login_timer.start(20000)
        self._check_login_time()

    # ---------- 外壳 ----------
    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.sidebar = Sidebar(
            NAV_GROUPS,
            title="Auto-Trading",
            subtitle=f"期货自动交易台 v{__version__}",
        )
        self.sidebar.navigate.connect(self.navigate)
        layout.addWidget(self.sidebar)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        right_layout.addWidget(self._build_top_bar())

        self.stack = QStackedWidget()
        right_layout.addWidget(self.stack, 1)
        layout.addWidget(right, 1)

        self._register_pages()
        self._build_status_bar()
        self._build_log_dock()

    def _build_top_bar(self) -> QWidget:
        bar = QWidget()
        bar.setObjectName("TopBar")
        bar.setFixedHeight(64)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(22, 10, 22, 10)
        layout.setSpacing(12)
        text_box = QVBoxLayout()
        text_box.setSpacing(1)
        self.page_title = QLabel("运行")
        self.page_title.setObjectName("PageTitle")
        self.page_subtitle = QLabel("")
        self.page_subtitle.setObjectName("PageSubtitle")
        text_box.addWidget(self.page_title)
        text_box.addWidget(self.page_subtitle)
        layout.addLayout(text_box)
        layout.addStretch(1)
        self.top_actions = QHBoxLayout()
        self.top_actions.setSpacing(8)
        layout.addLayout(self.top_actions)
        return bar

    def _register_pages(self) -> None:
        """页面只建一次；切页只改 stack 索引。"""
        from loguru import logger

        def _add(key: str, factory: object, title: str) -> None:
            try:
                page = factory()  # type: ignore[operator]
            except Exception as exc:  # noqa: BLE001 - 单页异常不能让整个外壳打不开
                logger.exception("Qt 页面 {} 初始化失败: {}", key, exc)
                page = PlaceholderPage(title, f"页面初始化失败：{exc}")
            self._pages[key] = page
            self.stack.addWidget(page)

        from src.qt_ui.pages.accounts_page import AccountsPage
        from src.qt_ui.pages.config_page import ConfigPage
        from src.qt_ui.pages.credentials_page import CredentialsPage
        from src.qt_ui.pages.data_page import DataPage
        from src.qt_ui.pages.desk_page import DeskPage
        from src.qt_ui.pages.full_self_test_page import FullSelfTestPage
        from src.qt_ui.pages.go_live_page import GoLivePage
        from src.qt_ui.pages.order_simulator_page import OrderSimulatorPage
        from src.qt_ui.pages.research_cross_page import CrossTestPage
        from src.qt_ui.pages.research_factor_page import FactorMiningPage
        from src.qt_ui.pages.research_governance_page import GovernancePage
        from src.qt_ui.pages.research_page import ResearchBacktestPage, ResearchOptimizePage
        from src.qt_ui.pages.research_review_page import ReviewPage
        from src.qt_ui.pages.risk_page import RiskPage
        from src.qt_ui.pages.rule_editor_page import RuleEditorPage
        from src.qt_ui.pages.run_once_page import RunOncePage
        from src.qt_ui.pages.run_page import RunPage
        from src.qt_ui.pages.sim_counter_page import SimCounterPage

        _add("run", lambda: RunPage(self.context), "运行")
        _add("account_analysis", lambda: AccountsPage(self.context), "账户分析")
        _add("desk", lambda: DeskPage(self.context), "交易台")
        _add("accounts", lambda: CredentialsPage(self.context), "交易账号")
        _add("config", lambda: ConfigPage(self.context, self), "交易配置")
        _add("risk_manage", lambda: RiskPage(self.context, self), "风控管理")
        _add("rule_editor", lambda: RuleEditorPage(), "策略编辑器")
        _add("research_backtest", lambda: ResearchBacktestPage(self.context), "历史回测")
        _add("research_cross", lambda: CrossTestPage(self.context), "交叉测试")
        _add("research_optimize", lambda: ResearchOptimizePage(self.context), "策略优化")
        _add("research_review", lambda: ReviewPage(self.context), "复盘")
        _add("research_factor", lambda: FactorMiningPage(self.context), "因子挖掘")
        _add("research_governance", lambda: GovernancePage(self.context), "研究治理")
        _add("data", lambda: DataPage(self.context), "数据管理")
        _add("sim_counter", lambda: SimCounterPage(self.context), "仿真柜台")
        _add("test_once", lambda: RunOncePage(self.context), "试跑一轮信号")
        _add("test_order", lambda: OrderSimulatorPage(self.context), "点击下单自检")
        _add("test_full", lambda: FullSelfTestPage(self.context), "完整自检")
        _add("test_go_live", lambda: GoLivePage(self.context), "上线检查")

    def _build_status_bar(self) -> None:
        bar = self.statusBar()
        self.status_source = QLabel("-")
        self.status_version = QLabel(f"v{__version__}")
        self.status_threads = QLabel("线程 -")
        self.status_memory = QLabel("内存 -")
        self.status_clock = QLabel("-")
        for label in (
            self.status_source,
            self.status_version,
            self.status_threads,
            self.status_memory,
            self.status_clock,
        ):
            bar.addPermanentWidget(label)
        self.log_button = QPushButton("日志")
        self.log_button.setObjectName("Ghost")
        self.log_button.clicked.connect(lambda: self.log_dock.setVisible(not self.log_dock.isVisible()))
        bar.addPermanentWidget(self.log_button)

    def _build_log_dock(self) -> None:
        self.log_dock = QDockWidget("运行日志", self)
        self.log_dock.setObjectName("LogDock")
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(LOG_MAX_BLOCKS)
        self.log_dock.setWidget(self.log_view)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.log_dock)
        self.log_dock.hide()

    def _build_menus(self) -> None:
        menu = self.menuBar()

        file_menu = menu.addMenu("文件")
        save_action = QAction("保存配置", self)
        save_action.setShortcut("Ctrl+S")
        save_action.triggered.connect(self._save_config)
        file_menu.addAction(save_action)
        reload_action = QAction("重新载入配置", self)
        reload_action.triggered.connect(self._reload_config)
        file_menu.addAction(reload_action)
        file_menu.addSeparator()
        quit_action = QAction("退出", self)
        quit_action.setShortcut("Ctrl+Q")
        quit_action.triggered.connect(self.close)
        file_menu.addAction(quit_action)

        view_menu = menu.addMenu("视图")
        for key in self._pages:
            action = QAction(PAGE_META.get(key, (key, ""))[0], self)
            action.triggered.connect(lambda _checked=False, k=key: self.navigate(k))
            view_menu.addAction(action)
            self._nav_actions[key] = action
        view_menu.addSeparator()
        log_action = QAction("运行日志", self)
        log_action.setCheckable(True)
        log_action.toggled.connect(self.log_dock.setVisible)
        self.log_dock.visibilityChanged.connect(log_action.setChecked)
        view_menu.addAction(log_action)

        help_menu = menu.addMenu("帮助")
        about_action = QAction("关于 Auto-Trading", self)
        about_action.triggered.connect(self._show_about)
        help_menu.addAction(about_action)

        system_menu = menu.addMenu("系统")
        open_config = QAction("打开配置目录", self)
        open_config.triggered.connect(lambda: self._open_dir(self.context.root_dir / "config"))
        system_menu.addAction(open_config)
        open_logs = QAction("打开日志目录", self)
        open_logs.triggered.connect(
            lambda: self._open_dir(self.context.root_dir / str(self.context.cfg.get("logging", {}).get("dir", "logs")))
        )
        system_menu.addAction(open_logs)

    def _wire_context(self) -> None:
        self.context.bridge.log_line.connect(self._append_log)
        self.context.bridge.event.connect(self._on_event)

    # ---------- 导航 ----------
    def navigate(self, key: str) -> None:
        page = self._pages.get(key)
        if page is None:
            return
        self.stack.setCurrentWidget(page)
        self.sidebar.set_active(key)
        title, subtitle = PAGE_META.get(key, (key, ""))
        self.page_title.setText(title)
        self.page_subtitle.setText(subtitle)
        action = self._nav_actions.get(key)
        if action is not None and not action.isChecked():
            action.setChecked(True)
        on_show = getattr(page, "on_show", None)
        if callable(on_show):
            try:
                on_show()
            except Exception as exc:  # noqa: BLE001
                from loguru import logger

                logger.exception("页面 {} 刷新失败: {}", key, exc)

    def current_page(self) -> QWidget | None:
        return self.stack.currentWidget()

    def _check_login_time(self) -> None:
        page = self._pages.get("run")
        check = getattr(page, "maybe_start_at_login_time", None)
        if callable(check):
            check()

    # ---------- 菜单动作 ----------
    def _save_config(self) -> None:
        page = self.current_page()
        save = getattr(page, "save", None)
        if callable(save):
            save()
            return
        try:
            self.context.save()
        except Exception as exc:  # noqa: BLE001
            self._append_log(f"保存配置失败: {exc}")

    def _reload_config(self) -> None:
        try:
            self.context.reload()
        except Exception as exc:  # noqa: BLE001
            self._append_log(f"重新载入配置失败: {exc}")
            return
        page = self.current_page()
        reload_page = getattr(page, "reload", None)
        if callable(reload_page):
            reload_page()
        self._tick_status()
        self._append_log("配置已重新载入")

    def _show_about(self) -> None:
        from PySide6.QtWidgets import QMessageBox

        QMessageBox.about(
            self,
            "关于 Auto-Trading",
            f"Auto-Trading {__version__}\n期货自动交易台\n\n界面：PySide6 / Qt Widgets\n策略与交易逻辑沿用原有模块。",
        )

    def _open_dir(self, path: Path) -> None:
        import os

        path.mkdir(parents=True, exist_ok=True)
        os.startfile(str(path))  # noqa: S606 - 仅打开本地目录

    # ---------- 日志与状态 ----------
    def _append_log(self, text: str) -> None:
        self.log_view.appendPlainText(str(text))

    def _on_event(self, name: str, data: object) -> None:
        self._append_log(f"[事件] {name}: {data}")

    def _tick_status(self) -> None:
        cfg = self.context.cfg or {}
        source = ((cfg.get("data") or {}).get("source") or "akshare")
        self.status_source.setText(f"数据源 {source}")
        self.status_version.setText(f"v{__version__}")
        self.status_threads.setText(f"线程 {self.context.thread_count()}")
        self.status_memory.setText(self.context.memory_text())
        self.status_clock.setText(QDateTime.currentDateTime().toString("yyyy-MM-dd HH:mm:ss"))

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt 命名
        self.context.closing = True
        try:
            for key in ("config", "risk_manage"):
                saver = getattr(self._pages.get(key), "save_if_dirty", None)
                if callable(saver):
                    saver()
        except Exception as exc:  # noqa: BLE001 - 关窗口前尽力保存
            logger.exception("关闭前保存配置失败: {}", exc)
        try:
            if self.context.running:
                self.context.stop_bot(wait=False)
        except Exception:  # noqa: BLE001
            pass
        for page in self._pages.values():
            shutdown_page = getattr(page, "shutdown", None)
            if callable(shutdown_page):
                try:
                    shutdown_page()
                except Exception as exc:  # noqa: BLE001 - 单页收尾失败不能拦住关窗
                    logger.exception("关闭页面收尾失败: {}", exc)
        try:
            from src.ui.sim_counter import shutdown_owned_counter

            shutdown_owned_counter(self.context)
        except Exception as exc:  # noqa: BLE001 - 柜台回收失败不能拦住关窗
            logger.exception("回收仿真柜台进程失败: {}", exc)
        self.context.detach_log_sink()
        event.accept()


def main() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Auto-Trading")
    apply_theme(app)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())
