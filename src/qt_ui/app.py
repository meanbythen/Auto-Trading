"""Qt 主窗口：菜单栏 + 左侧分组导航 + 右侧内容区 + 底部状态栏。"""

from __future__ import annotations

import signal
import sys
from collections import deque
from pathlib import Path
from typing import Any

from loguru import logger
from PySide6.QtCore import QDateTime, QEvent, Qt, QTimer
from PySide6.QtGui import QAction, QCloseEvent, QIcon, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.assets import app_icon_path
from src.qt_ui.context import AppContext
from src.qt_ui.pages.placeholder import PlaceholderPage
from src.qt_ui.system_prefs import (
    autostart_supported,
    build_autostart_command,
    load_system_ui_prefs,
    save_system_ui_prefs,
    set_launch_at_startup,
)
from src.qt_ui.theme.qss import apply_theme
from src.qt_ui.widgets.sidebar import NavGroups, Sidebar
from src.utils.log_center import (
    CHANNEL_ACTION,
    CHANNEL_ERROR,
    CHANNEL_LABELS,
    CHANNEL_RUN,
    CHANNEL_SYSTEM,
    level_rank,
    read_recent,
)
from src.version import __version__

NAV_GROUPS: NavGroups = [
    ("监控", [("run", "运行"), ("account_analysis", "账户分析")]),
    ("交易", [
        ("chart", "K线图"),
        ("market_overview", "行情总览"),
        ("accounts", "交易账号"),
        ("config", "交易配置"),
        ("strategy_legs", "策略腿"),
        ("risk_manage", "风控管理"),
    ]),
    (
        "策略研究",
        [
            ("research_pipeline", "全流程优化"),
            ("research_backtest", "历史回测"),
            ("research_portfolio", "组合回测"),
            ("research_cross", "交叉测试"),
            ("research_optimize", "策略优化"),
            ("research_review", "复盘"),
            ("research_ai", "AI 分析"),
            ("research_factor", "因子挖掘"),
            ("research_governance", "研究治理"),
            ("rule_editor", "策略编辑器"),
        ],
    ),
    (
        "数据",
        [
            ("data_source", "数据源"),
            ("kline_manage", "K线管理"),
            ("tick_collect", "TICK采集"),
            ("kline_validate", "K线校验"),
        ],
    ),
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
    "chart": ("K线图", ""),
    "market_overview": (
        "行情总览",
        "全策略腿与关注合约行情列表；可编辑合约、订阅行情/诊断，点击价格切到 K 线并回填下单价",
    ),
    "accounts": ("交易账号", "仿真/真实账户与 CTP 登录"),
    "config": ("交易配置", "各策略共用的开仓、时段、仓位、开仓设置与止损设置"),
    "strategy_legs": ("策略腿", "每条腿的合约、策略、周期，以及独立风控与策略外止损"),
    "risk_manage": ("风控管理", "全局资金配额、日亏、凯利、动态减仓与下单频率"),
    "rule_editor": ("策略编辑器", "规则 YAML 编辑、指标库、校验与规则回测"),
    "research_pipeline": ("全流程优化", "8 步自动编排：恢复出厂→基线回测→参数优化→过滤器组合→因子挖掘→稳健性检验→组合验证→写入配置"),
    "research_backtest": ("历史回测", "单品种/换月回测，报告写 data/backtest_last.json"),
    "research_portfolio": ("组合回测", "多品种/多腿组合回测，共享保证金池 vn.py 风格；ML 因子加权组合 Walk-forward"),
    "research_cross": ("交叉测试", "策略 × 合约 × 周期组合测试与优选"),
    "research_optimize": ("策略优化", "网格搜索训练/检验分段，只出报告不自动写配置"),
    "research_review": ("复盘", "用当天真实行情检验策略并保存基线"),
    "research_ai": ("AI 分析", "挑一份历史回测，让大模型结合行情画像、分段绩效与过拟合检验给建议，可追问"),
    "research_factor": ("因子挖掘", "扫因子、识别市场状态并写入候选池"),
    "research_governance": ("研究治理", "假设登记、追踪链、决策变更与再认证体检"),
    "data_source": ("数据源", "天勤行情账号与当前使用的行情源"),
    "kline_manage": ("K线管理", "同花顺读图、本地K线库存增删查与解析缓存"),
    "tick_collect": ("TICK采集", "实时采集、历史下载/补录/合成与 tick 库存维护"),
    "kline_validate": ("K线校验", "多源覆盖、时间口径、同刻OHLC、15分钟复核与EMA60/120交叉"),
    "sim_counter": ("仿真柜台", "本机柜台启停、报单场景、行情推送与柜台明细"),
    "test_go_live": ("上线检查", "四阶段进度、华泰必测与上线前提示；只提示，不拦截策略开仓"),
    "test_once": ("试跑一轮信号", "登录并只扫描一轮，跑完就停"),
    "test_order": ("点击下单自检", "用常驻同一套点击验同花顺坐标与委托链路"),
    "test_full": ("完整自检", "假K线跑通开平仓、止损、清仓与风控"),
}

LOG_MAX_BLOCKS = 10000
# 打开日志中心时从文件尾部回读的行数。
LOG_PAGE_SIZES: tuple[int, ...] = (200, 500, 1000, 2000, 5000)

# 日志类别过滤：错误日志是交叉维度，按级别 >= ERROR 汇总，不单独占一个通道。
LOG_CHANNEL_FILTERS: tuple[tuple[str, str], ...] = (
    ("全部日志", ""),
    (CHANNEL_LABELS[CHANNEL_SYSTEM], CHANNEL_SYSTEM),
    (CHANNEL_LABELS[CHANNEL_RUN], CHANNEL_RUN),
    (CHANNEL_LABELS[CHANNEL_ACTION], CHANNEL_ACTION),
    (CHANNEL_LABELS[CHANNEL_ERROR], CHANNEL_ERROR),
)

# 日志级别过滤；日志中心只做「按已收到的行筛」，级别从 loguru 的格式化行里解析。
LOG_LEVEL_FILTERS: tuple[tuple[str, str], ...] = (
    ("全部", "ALL"),
    ("警告及以上", "WARNING"),
    ("错误及以上", "ERROR"),
    ("仅信息", "INFO"),
)
LOG_LEVEL_RANK: dict[str, int] = {
    "TRACE": 5,
    "DEBUG": 10,
    "INFO": 20,
    "SUCCESS": 25,
    "WARNING": 30,
    "ERROR": 40,
    "CRITICAL": 50,
}


def log_level_of(line: str) -> str:
    """从「21:23:48 | INFO    | 消息」里取级别；续行（traceback、事件）返回空串。"""
    parts = line.split(" | ", 2)
    if len(parts) < 2:
        return ""
    token = parts[1].strip()
    return token.upper() if token.isalpha() else ""


def log_key_of(line: str) -> tuple[str, str]:
    """去重键：级别 + 消息本体，兼容历史行「时间|级别|类别|消息」和实时行「时间|级别|消息」。"""
    parts = line.split(" | ")
    if len(parts) >= 2 and parts[1].strip().isalpha():
        level = parts[1].strip().upper()
        offset = 3 if len(parts) > 3 and parts[2].strip() in CHANNEL_LABELS.values() else 2
        return level, " | ".join(parts[offset:])
    return "", line


class MainWindow(QMainWindow):
    def __init__(
        self,
        context: AppContext | None = None,
        *,
        progress: Any = None,
    ) -> None:
        super().__init__()
        # 启动画面刷新用：主窗口还没出来时把当前加载到哪一步写出来。
        self._boot_progress = progress if callable(progress) else (lambda _msg: None)
        self._boot_progress("正在读取配置…")
        self.context = context or AppContext()
        from src.qt_ui.widgets.wheel_guard import install_wheel_guard

        install_wheel_guard()
        self.setWindowTitle(f"Auto-Trading {__version__} · 期货自动交易台")
        self.resize(1440, 900)
        self.setMinimumSize(1180, 760)
        # 关掉窗口图标后系统托盘/任务栏会退回默认图标，这里显式带上旧版 logo。
        icon = app_icon_path("app.ico")
        if icon is not None:
            self.setWindowIcon(QIcon(str(icon)))

        self._pages: dict[str, QWidget] = {}
        self._nav_actions: dict[str, QAction] = {}
        # 日志中心的原始行缓冲：(类别, 级别, 展示行)；筛选时从这里重建视图。
        self._log_entries: deque[tuple[str, str, str]] = deque(maxlen=LOG_MAX_BLOCKS)
        self._log_loaded = False
        # 系统偏好：托盘隐藏 / 开机自启（见 data/system_ui_prefs.json）
        self._system_prefs = load_system_ui_prefs(self.context.root_dir)
        self._tray: QSystemTrayIcon | None = None
        self._force_quit = False  # True=托盘「退出」或关托盘后确认退出，不再藏托盘

        self._boot_progress("正在构建界面…")
        self._build_ui()
        self._boot_progress("正在准备菜单与状态栏…")
        self._build_menus()
        self._wire_context()
        self._apply_tray_from_prefs()
        self._sync_autostart_from_prefs()
        self._boot_progress("正在显示运行页…")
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

        # 收盘后自动复盘：窗口开着就检查。真正生成和推送在后台，不挡界面。
        self._review_push_timer = QTimer(self)
        self._review_push_timer.timeout.connect(self._tick_review_push)
        self._review_push_timer.start(60000)
        self._tick_review_push()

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
            default_open_groups={"监控", "交易"},
        )
        self.sidebar.navigate.connect(self.navigate)
        self.sidebar.collapse_requested.connect(self._hide_sidebar)
        layout.addWidget(self.sidebar)

        # 收起整个左侧边栏后保留一条窄把手，随时可用「》」展开。
        self.sidebar_rail = QFrame()
        self.sidebar_rail.setObjectName("SidebarRail")
        self.sidebar_rail.setFixedWidth(22)
        rail_layout = QVBoxLayout(self.sidebar_rail)
        rail_layout.setContentsMargins(0, 8, 0, 0)
        rail_layout.setSpacing(0)
        self.show_sidebar_btn = QPushButton("》")
        self.show_sidebar_btn.setObjectName("SidebarRailButton")
        self.show_sidebar_btn.setFixedSize(22, 38)
        self.show_sidebar_btn.setCursor(Qt.PointingHandCursor)
        self.show_sidebar_btn.setToolTip("显示左侧边栏")
        self.show_sidebar_btn.clicked.connect(self._show_sidebar)
        rail_layout.addWidget(
            self.show_sidebar_btn,
            0,
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
        )
        rail_layout.addStretch(1)
        self.sidebar_rail.setVisible(False)
        layout.addWidget(self.sidebar_rail)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        self._top_bar = self._build_top_bar()
        right_layout.addWidget(self._top_bar)

        self.stack = QStackedWidget()
        right_layout.addWidget(self.stack, 1)
        layout.addWidget(right, 1)

        self._boot_progress("正在构建侧栏…")
        self._register_pages()
        self._boot_progress("正在连接后台控制…")
        self._bind_remote_control()
        self._build_status_bar()
        self._build_log_window()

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
            self._boot_progress(f"正在加载页面：{title}…")
            try:
                page = factory()  # type: ignore[operator]
            except Exception as exc:  # noqa: BLE001 - 单页异常不能让整个外壳打不开
                logger.exception("Qt 页面 {} 初始化失败: {}", key, exc)
                page = PlaceholderPage(title, f"页面初始化失败：{exc}")
            self._pages[key] = page
            self.stack.addWidget(page)

        from src.qt_ui.pages.accounts_page import AccountsPage
        from src.qt_ui.pages.chart_page import ChartPage
        from src.qt_ui.pages.config_page import ConfigPage
        from src.qt_ui.pages.credentials_page import CredentialsPage
        from src.qt_ui.pages.data_source_page import DataSourcePage
        from src.qt_ui.pages.full_self_test_page import FullSelfTestPage
        from src.qt_ui.pages.kline_manage_page import KlineManagePage
        from src.qt_ui.pages.kline_validate_page import KlineValidatePage
        from src.qt_ui.pages.tick_collect_page import TickCollectPage
        from src.qt_ui.pages.go_live_page import GoLivePage
        from src.qt_ui.pages.market_overview_page import MarketOverviewPage
        from src.qt_ui.pages.order_simulator_page import OrderSimulatorPage
        from src.qt_ui.pages.research_cross_page import CrossTestPage
        from src.qt_ui.pages.ai_analysis_page import AiAnalysisPage
        from src.qt_ui.pages.research_factor_page import FactorMiningPage
        from src.qt_ui.pages.research_governance_page import GovernancePage
        from src.qt_ui.pages.research_page import ResearchBacktestPage, ResearchOptimizePage
        from src.qt_ui.pages.research_pipeline_page import PipelinePage
        from src.qt_ui.pages.research_portfolio_page import PortfolioBacktestPage
        from src.qt_ui.pages.research_review_page import ReviewPage
        from src.qt_ui.pages.risk_page import RiskPage
        from src.qt_ui.pages.rule_editor_page import RuleEditorPage
        from src.qt_ui.pages.strategy_legs_page import StrategyLegsPage
        from src.qt_ui.pages.run_once_page import RunOncePage
        from src.qt_ui.pages.run_page import RunPage
        from src.qt_ui.pages.sim_counter_page import SimCounterPage

        _add("run", lambda: RunPage(self.context), "运行")
        _add("account_analysis", lambda: AccountsPage(self.context), "账户分析")
        _add("chart", lambda: ChartPage(self.context), "K线图")
        _add(
            "market_overview",
            lambda: MarketOverviewPage(
                self.context, quote_feed=getattr(self.context, "quote_feed", None)
            ),
            "行情总览",
        )
        overview = self._pages.get("market_overview")
        chart_page = self._pages.get("chart")
        if hasattr(overview, "bind_chart_page") and chart_page is not None:
            overview.bind_chart_page(chart_page)
        _add("accounts", lambda: CredentialsPage(self.context), "交易账号")
        _add("config", lambda: ConfigPage(self.context, self), "交易配置")
        _add("strategy_legs", lambda: StrategyLegsPage(self.context, self), "策略腿")
        _add("risk_manage", lambda: RiskPage(self.context, self), "风控管理")
        _add("rule_editor", lambda: RuleEditorPage(self.context, self), "策略编辑器")
        _add("research_pipeline", lambda: PipelinePage(self.context, self), "全流程优化")
        _add("research_backtest", lambda: ResearchBacktestPage(self.context, self), "历史回测")
        _add("research_portfolio", lambda: PortfolioBacktestPage(self.context, self), "组合回测")
        _add("research_cross", lambda: CrossTestPage(self.context), "交叉测试")
        _add("research_optimize", lambda: ResearchOptimizePage(self.context, self), "策略优化")
        _add("research_review", lambda: ReviewPage(self.context), "复盘")
        _add("research_ai", lambda: AiAnalysisPage(self.context), "AI 分析")
        _add("research_factor", lambda: FactorMiningPage(self.context), "因子挖掘")
        _add("research_governance", lambda: GovernancePage(self.context, self), "研究治理")
        _add("data_source", lambda: DataSourcePage(self.context), "数据源")
        _add("kline_manage", lambda: KlineManagePage(self.context), "K线管理")
        _add("tick_collect", lambda: TickCollectPage(self.context), "TICK采集")
        _add("kline_validate", lambda: KlineValidatePage(self.context), "K线校验")
        _add("sim_counter", lambda: SimCounterPage(self.context), "仿真柜台")
        _add("test_once", lambda: RunOncePage(self.context), "试跑一轮信号")
        _add("test_order", lambda: OrderSimulatorPage(self.context), "点击下单自检")
        _add("test_full", lambda: FullSelfTestPage(self.context), "完整自检")
        _add("test_go_live", lambda: GoLivePage(self.context), "上线检查")

    def _bind_remote_control(self) -> None:
        """把飞书遥控三指令接到运行页启停；必须在页面建好后调用。"""
        from src.ops.remote_control import CMD_START, CMD_STATUS, CMD_STOP, status_text

        run_page = self._pages.get("run")

        def execute(command: str) -> str:
            code = str(command or "").strip()
            if code == CMD_STATUS:
                dry = bool((self.context.cfg or {}).get("dry_run", True))
                paused = False
                try:
                    paused = bool(self.context.worker.orders_paused())
                except Exception:  # noqa: BLE001
                    paused = False
                return status_text(
                    running=bool(self.context.running),
                    dry_run=dry,
                    orders_paused=paused,
                )
            if code == CMD_STOP:
                if not self.context.running:
                    return "常驻本来就已停止"
                if run_page is not None and hasattr(run_page, "stop"):
                    run_page.stop()
                else:
                    self.context.stop_bot(wait=False)
                return "已请求停止常驻"
            if code == CMD_START:
                if self.context.running:
                    return "常驻已在运行"
                if run_page is None or not hasattr(run_page, "start"):
                    return "运行页未就绪，无法远程启动"
                run_page.start(auto=True)
                return "按自动启动口径已请求启动常驻（跳过弹窗确认）"
            return f"未知指令 {code}"

        self.context.set_remote_execute(execute)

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
        self.log_button.setToolTip("打开日志中心：按类别/级别筛选、按关键字搜索")
        self.log_button.clicked.connect(self._toggle_log_window)
        bar.addPermanentWidget(self.log_button)

    def _build_log_window(self) -> None:
        # 用独立窗口而不是底部 dock：dock 的最大高度被中央控件的最小高度卡住，
        # 只能露出一小条；独立窗口才能铺满，也方便挪到第二块屏幕看日志。
        self.log_window = QDialog(self)
        self.log_window.setObjectName("LogWindow")
        self.log_window.setWindowTitle("日志中心")
        self.log_window.setWindowFlag(Qt.Window)
        self.log_window.setModal(False)
        self.log_window.resize(1180, 780)
        self.log_window.installEventFilter(self)

        box = QVBoxLayout(self.log_window)
        box.setContentsMargins(12, 10, 12, 12)
        box.setSpacing(8)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(QLabel("类别"))
        self.log_channel = QComboBox()
        for label, value in LOG_CHANNEL_FILTERS:
            self.log_channel.addItem(label, value)
        self.log_channel.setToolTip("系统 / 运行 / 操作按功能通道分；错误日志汇总所有 ERROR 及以上记录")
        self.log_channel.currentIndexChanged.connect(self._rebuild_log_view)
        bar.addWidget(self.log_channel)

        bar.addWidget(QLabel("级别"))
        self.log_level = QComboBox()
        for label, value in LOG_LEVEL_FILTERS:
            self.log_level.addItem(label, value)
        self.log_level.setToolTip("按日志级别筛选；异常与 traceback 续行会跟着它上一条日志一起显示")
        self.log_level.currentIndexChanged.connect(self._rebuild_log_view)
        bar.addWidget(self.log_level)

        self.log_filter = QLineEdit()
        self.log_filter.setPlaceholderText("搜索关键字：合约、策略、错误信息…")
        self.log_filter.setClearButtonEnabled(True)
        self.log_filter.textChanged.connect(self._rebuild_log_view)
        bar.addWidget(self.log_filter, 1)

        bar.addWidget(QLabel("行数"))
        self.log_size = QComboBox()
        for size in LOG_PAGE_SIZES:
            self.log_size.addItem(str(size), size)
        self.log_size.setCurrentIndex(1)  # 默认 500 行
        self.log_size.setToolTip("从日志文件尾部回读的行数")
        self.log_size.currentIndexChanged.connect(self._refresh_log)
        bar.addWidget(self.log_size)

        refresh = QPushButton("刷新")
        refresh.setObjectName("Ghost")
        refresh.setToolTip("重新从日志文件读取（Ctrl+R）")
        refresh.setShortcut("Ctrl+R")
        refresh.clicked.connect(self._refresh_log)
        bar.addWidget(refresh)

        open_dir = QPushButton("打开目录")
        open_dir.setObjectName("Ghost")
        open_dir.setToolTip("在文件管理器里打开 logs 目录")
        open_dir.clicked.connect(lambda: self._open_dir(self._log_dir()))
        bar.addWidget(open_dir)

        self.log_count = QLabel("")
        self.log_count.setObjectName("CardNote")
        bar.addWidget(self.log_count)
        clear = QPushButton("清空")
        clear.setObjectName("Ghost")
        clear.clicked.connect(self._clear_log)
        bar.addWidget(clear)
        box.addLayout(bar)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(LOG_MAX_BLOCKS)
        self.log_view.setPlaceholderText("这里显示日志；可按类别、级别筛选，按关键字搜索")
        box.addWidget(self.log_view, 1)

    # ---------- 日志窗口 ----------
    def _log_dir(self) -> Path:
        return self.context.root_dir / str(self.context.cfg.get("logging", {}).get("dir", "logs"))

    def _log_matches(self, channel: str, level: str, line: str) -> bool:
        channel_mode = self.log_channel.currentData() or ""
        if channel_mode == CHANNEL_ERROR:
            if level_rank(level) < level_rank("ERROR"):
                return False
        elif channel_mode and channel != channel_mode:
            return False
        mode = self.log_level.currentData() or "ALL"
        if mode != "ALL":
            rank = level_rank(level)
            if mode == "INFO":
                if rank >= LOG_LEVEL_RANK["WARNING"]:
                    return False
            elif rank < LOG_LEVEL_RANK.get(mode, 0):
                return False
        keyword = self.log_filter.text().strip().lower()
        return keyword in line.lower() if keyword else True

    def _append_entry(self, channel: str, level: str, line: str) -> None:
        self._log_entries.append((channel, level, line))
        if self._log_matches(channel, level, line):
            self.log_view.appendPlainText(line)
            self.log_view.moveCursor(QTextCursor.End)
        self._update_log_count()

    def _append_log(self, text: str, channel: str | None = None, level: str | None = None) -> None:
        """界面自身产生的日志（配置保存、事件等）；续行沿用上一条的级别与类别。"""
        line = str(text)
        prefixed = log_level_of(line)
        prev = self._log_entries[-1] if self._log_entries else None
        if level is None:
            level = prefixed or (prev[1] if prev else "INFO")
        if channel is None:
            channel = CHANNEL_ACTION if prefixed or prev is None else prev[0]
        self._append_entry(channel, level, line)

    def _append_log_record(self, text: str, channel: str) -> None:
        """loguru 实时日志：级别从格式化行里取，续行沿用上一条的级别。"""
        line = str(text)
        level = log_level_of(line) or (self._log_entries[-1][1] if self._log_entries else "INFO")
        self._append_entry(channel, level, line)

    def _rebuild_log_view(self) -> None:
        lines = [
            line
            for channel, level, line in self._log_entries
            if self._log_matches(channel, level, line)
        ]
        self.log_view.setPlainText("\n".join(lines))
        self.log_view.moveCursor(QTextCursor.End)
        self._update_log_count(len(lines))

    def _update_log_count(self, shown: int | None = None) -> None:
        total = len(self._log_entries)
        if shown is None:
            shown = self.log_view.blockCount() if self.log_view.toPlainText() else 0
        self.log_count.setText(f"显示 {shown} / {total} 行")

    def _load_history(self) -> None:
        """从各通道日志文件尾部回读；文件里没有的实时行保留在缓冲区。"""
        try:
            rows = read_recent(self._log_dir(), limit=int(self.log_size.currentData() or 500))
        except Exception as exc:  # noqa: BLE001 - 读日志失败不能影响界面
            logger.warning("读取日志文件失败: {}", exc)
            return
        seen = {log_key_of(display) for _channel, _level, display in rows}
        live = [item for item in self._log_entries if log_key_of(item[2]) not in seen]
        self._log_entries.clear()
        for item in rows:
            self._log_entries.append(item)
        for item in live:
            self._log_entries.append(item)
        self._rebuild_log_view()

    def _refresh_log(self) -> None:
        self._log_loaded = True
        self._load_history()

    def _clear_log(self) -> None:
        self._log_entries.clear()
        self.log_view.clear()
        self._update_log_count(0)

    def _toggle_log_window(self) -> None:
        if self.log_window.isVisible():
            self.log_window.hide()
            return
        self._show_log_window()

    def _show_log_window(self) -> None:
        if not self._log_loaded:
            self._log_loaded = True
            self._load_history()
        self.log_window.showMaximized()
        self.log_window.raise_()
        self.log_window.activateWindow()

    def _on_log_action(self, checked: bool) -> None:
        if checked:
            self._show_log_window()
        else:
            self.log_window.hide()

    def eventFilter(self, watched: Any, event: Any) -> bool:  # noqa: N802 - Qt 命名
        # 日志窗口被 X 关掉后，把「视图 → 运行日志」的对勾同步回去。
        if watched is getattr(self, "log_window", None) and event.type() in (QEvent.Show, QEvent.Hide):
            action = getattr(self, "_log_action", None)
            if action is not None and action.isEnabled():
                action.blockSignals(True)
                action.setChecked(self.log_window.isVisible())
                action.blockSignals(False)
        return super().eventFilter(watched, event)

    def _build_menus(self) -> None:
        # 原生标题栏不能直接嵌入菜单按钮，按备选方案迁到左侧「系统菜单」：
        # 一级入口在左侧边栏，文件/视图/帮助/系统作为二级子菜单。
        self.system_menu = QMenu(self)
        self.system_menu.setObjectName("SystemPopupMenu")
        self._system_submenus: dict[str, QMenu] = {}

        file_menu = self.system_menu.addMenu("文件")
        self._system_submenus["文件"] = file_menu
        save_action = QAction("保存配置", self)
        save_action.setShortcut("Ctrl+S")
        save_action.triggered.connect(self._save_config)
        file_menu.addAction(save_action)
        self.addAction(save_action)
        reload_action = QAction("重新载入配置", self)
        reload_action.triggered.connect(self._reload_config)
        file_menu.addAction(reload_action)
        file_menu.addSeparator()
        quit_action = QAction("退出", self)
        quit_action.setShortcut("Ctrl+Q")
        quit_action.triggered.connect(self.close)
        file_menu.addAction(quit_action)
        self.addAction(quit_action)

        view_menu = self.system_menu.addMenu("视图")
        self._system_submenus["视图"] = view_menu
        for key in self._pages:
            action = QAction(PAGE_META.get(key, (key, ""))[0], self)
            action.triggered.connect(lambda _checked=False, k=key: self.navigate(k))
            view_menu.addAction(action)
            self._nav_actions[key] = action
        view_menu.addSeparator()
        log_action = QAction("日志中心", self)
        log_action.setCheckable(True)
        log_action.setToolTip("系统 / 运行 / 操作 / 错误四类日志，可分级筛选与关键字搜索")
        log_action.toggled.connect(self._on_log_action)
        self._log_action = log_action
        view_menu.addAction(log_action)

        help_menu = self.system_menu.addMenu("帮助")
        self._system_submenus["帮助"] = help_menu
        about_action = QAction("关于 Auto-Trading", self)
        about_action.triggered.connect(self._show_about)
        help_menu.addAction(about_action)

        system_menu = self.system_menu.addMenu("系统")
        self._system_submenus["系统"] = system_menu
        settings_action = QAction("系统设置…", self)
        settings_action.triggered.connect(self._show_system_settings)
        system_menu.addAction(settings_action)
        system_menu.addSeparator()
        open_config = QAction("打开配置目录", self)
        open_config.triggered.connect(lambda: self._open_dir(self.context.root_dir / "config"))
        system_menu.addAction(open_config)
        open_logs = QAction("打开日志目录", self)
        open_logs.triggered.connect(lambda: self._open_dir(self._log_dir()))
        system_menu.addAction(open_logs)

        self.sidebar.set_system_menu(self.system_menu)

    def _wire_context(self) -> None:
        # 日志中心用带类别的信号；log_line 留给运行页等只关心文本的页面。
        self.context.bridge.log_record.connect(self._append_log_record)
        self.context.bridge.event.connect(self._on_event)

    # ---------- 导航 ----------
    def _hide_sidebar(self) -> None:
        self._set_sidebar_collapsed(True)

    def _show_sidebar(self) -> None:
        self._set_sidebar_collapsed(False)

    def _toggle_sidebar(self) -> None:
        self._set_sidebar_collapsed(self.sidebar.isVisible())

    def _set_sidebar_collapsed(self, collapsed: bool) -> None:
        self.sidebar.setVisible(not collapsed)
        self.sidebar_rail.setVisible(collapsed)

    def navigate(self, key: str) -> None:
        page = self._pages.get(key)
        if page is None:
            return
        # 离开页面前把还没落盘的页面设置写掉，切页后立即生效。
        previous = self.stack.currentWidget()
        previous_state = getattr(previous, "_page_state", None)
        flush_state = getattr(previous_state, "flush", None)
        if callable(flush_state) and previous is not page:
            try:
                flush_state()
            except Exception as exc:  # noqa: BLE001 - 保存页面设置失败不挡切页
                logger.exception("切页前保存页面设置失败: {}", exc)
        self.stack.setCurrentWidget(page)
        self.sidebar.set_active(key)
        title, subtitle = PAGE_META.get(key, (key, ""))
        self.page_title.setText(title)
        self.page_subtitle.setText(subtitle)
        # K线图以图表和盘口为主体，不占顶部标题/说明栏高度。
        self._top_bar.setVisible(key != "chart")
        action = self._nav_actions.get(key)
        if action is not None and not action.isChecked():
            action.setChecked(True)
        on_show = getattr(page, "on_show", None)
        if callable(on_show):
            try:
                on_show()
            except Exception as exc:  # noqa: BLE001
                logger.exception("页面 {} 刷新失败: {}", key, exc)

    def current_page(self) -> QWidget | None:
        return self.stack.currentWidget()

    def _check_login_time(self) -> None:
        page = self._pages.get("run")
        check = getattr(page, "maybe_start_at_login_time", None)
        if callable(check):
            check()

    def _tick_review_push(self) -> None:
        """每分钟看一次：开关打开且日盘已收，就在后台出复盘并推送。"""
        try:
            from src.review.auto_push import start_background

            start_background(self.context.clone_cfg(), self.context.root_dir)
        except Exception as exc:  # noqa: BLE001 - 自动复盘失败不影响看盘
            logger.warning("收盘后自动复盘没有启动: {}", exc)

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
            self._append_log(f"保存配置失败: {exc}", CHANNEL_SYSTEM, "ERROR")

    def _reload_config(self) -> None:
        try:
            self.context.reload()
        except Exception as exc:  # noqa: BLE001
            self._append_log(f"重新载入配置失败: {exc}", CHANNEL_SYSTEM, "ERROR")
            return
        page = self.current_page()
        reload_page = getattr(page, "reload", None)
        if callable(reload_page):
            reload_page()
        self._tick_status()
        self._append_log("配置已重新载入", CHANNEL_SYSTEM)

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
    def _on_event(self, name: str, data: object) -> None:
        self._append_log(f"[事件] {name}: {data}", CHANNEL_RUN)

    def _tick_status(self) -> None:
        cfg = self.context.cfg or {}
        source = ((cfg.get("data") or {}).get("source") or "akshare")
        self.status_source.setText(f"数据源 {source}")
        self.status_version.setText(f"v{__version__}")
        self.status_threads.setText(f"线程 {self.context.thread_count()}")
        self.status_memory.setText(self.context.memory_text())
        self.status_clock.setText(QDateTime.currentDateTime().toString("yyyy-MM-dd HH:mm:ss"))
        # 运行页自己的 1 秒计时器若被 hideEvent 停掉、又没再走 on_show，
        # 行情源会永久停在「检测中」。主窗口在本页可见时补启计时器。
        page = self._pages.get("run")
        if page is not None and self.stack.currentWidget() is page:
            ensure = getattr(page, "_ensure_timer_running", None)
            if callable(ensure):
                ensure()

    def _minimize_to_tray_enabled(self) -> bool:
        return bool(self._system_prefs.get("minimize_to_tray"))

    def _sync_autostart_from_prefs(self) -> None:
        """启动时按偏好双向对齐注册表：偏好 false 也清掉残留项。

        之前的版本在偏好为 false 时故意不清注册表（注释写着「避免误伤用户手改」），
        但偏好文件就是用户的明确意图，不应该因为注册表残留而违背。
        """
        if not autostart_supported():
            return
        want = bool(self._system_prefs.get("launch_at_startup"))
        try:
            if want:
                set_launch_at_startup(True, command=build_autostart_command())
            else:
                # 偏好是 false → 清掉可能残留的注册表项，不让用户关掉后还被开机启动
                set_launch_at_startup(False)
        except OSError as exc:
            logger.warning("同步开机启动项失败: {}", exc)

    def _apply_tray_from_prefs(self) -> None:
        """按偏好创建或拆除系统托盘图标。"""
        want = self._minimize_to_tray_enabled()
        if want:
            if not QSystemTrayIcon.isSystemTrayAvailable():
                logger.warning("系统不支持托盘图标，无法启用「最小化到托盘」")
                self._system_prefs["minimize_to_tray"] = False
                save_system_ui_prefs(self.context.root_dir, self._system_prefs)
                if self._tray is not None:
                    self._tray.hide()
                    self._tray.deleteLater()
                    self._tray = None
                return
            if self._tray is None:
                tray = QSystemTrayIcon(self)
                icon_path = app_icon_path("app.ico") or app_icon_path()
                if icon_path is not None:
                    tray.setIcon(QIcon(str(icon_path)))
                elif not self.windowIcon().isNull():
                    tray.setIcon(self.windowIcon())
                tray.setToolTip(f"Auto-Trading {__version__}")
                menu = QMenu()
                show_act = menu.addAction("显示主窗口")
                show_act.triggered.connect(self._restore_from_tray)
                menu.addSeparator()
                quit_act = menu.addAction("退出")
                quit_act.triggered.connect(self._quit_from_tray)
                tray.setContextMenu(menu)
                tray.activated.connect(self._on_tray_activated)
                self._tray = tray
            self._tray.show()
        else:
            if self._tray is not None:
                self._tray.hide()
                self._tray.deleteLater()
                self._tray = None

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        # 双击托盘图标恢复主窗口（左键单击在部分系统上也会触发，这里只认双击）
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self._restore_from_tray()

    def _restore_from_tray(self) -> None:
        """从托盘显示并前置主窗口。"""
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _hide_to_tray(self) -> None:
        """藏到托盘；程序继续跑。"""
        if self._tray is None:
            self._apply_tray_from_prefs()
        if self._tray is not None:
            self.hide()
            # 首次藏托盘给一句提示，避免用户以为程序退出了
            if not getattr(self, "_tray_tip_shown", False):
                self._tray.showMessage(
                    "Auto-Trading",
                    "程序仍在运行。双击托盘图标可打开窗口；右键可选退出。",
                    QSystemTrayIcon.MessageIcon.Information,
                    4000,
                )
                self._tray_tip_shown = True

    def _quit_from_tray(self) -> None:
        """托盘菜单退出：与关窗确认同一套收尾。"""
        self._force_quit = True
        self.close()

    def _show_system_settings(self) -> None:
        """系统设置：开机自启 + 最小化到托盘。"""
        dlg = QDialog(self)
        dlg.setWindowTitle("系统设置")
        dlg.setMinimumWidth(420)
        lay = QVBoxLayout(dlg)
        tip = QLabel(
            "登陆退出：\n"
            "· 开机自动启动只打开本程序界面，不会自动「启动常驻」。\n"
            "· 打开「最小化到托盘」后，最小化或点 × 都会藏到右下角；真正退出请用托盘右键「退出」。"
        )
        tip.setWordWrap(True)
        lay.addWidget(tip)

        launch_box = QCheckBox("开机自动启动")
        launch_box.setChecked(bool(self._system_prefs.get("launch_at_startup")))
        if not autostart_supported():
            launch_box.setEnabled(False)
            launch_box.setToolTip("开机自动启动仅支持 Windows")
        lay.addWidget(launch_box)

        tray_box = QCheckBox("最小化时隐藏到右下角托盘区域")
        tray_box.setChecked(bool(self._system_prefs.get("minimize_to_tray")))
        if not QSystemTrayIcon.isSystemTrayAvailable():
            tray_box.setEnabled(False)
            tray_box.setToolTip("当前系统不支持托盘图标")
        lay.addWidget(tray_box)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("关闭")
        buttons.rejected.connect(dlg.reject)
        buttons.accepted.connect(dlg.accept)
        lay.addWidget(buttons)

        def _on_launch_toggled(checked: bool) -> None:
            try:
                if checked:
                    set_launch_at_startup(True, command=build_autostart_command())
                else:
                    set_launch_at_startup(False)
            except OSError as exc:
                QMessageBox.warning(dlg, "开机自动启动", f"设置失败：{exc}")
                launch_box.blockSignals(True)
                launch_box.setChecked(False)
                launch_box.blockSignals(False)
                checked = False
            self._system_prefs["launch_at_startup"] = bool(checked)
            save_system_ui_prefs(self.context.root_dir, self._system_prefs)

        def _on_tray_toggled(checked: bool) -> None:
            self._system_prefs["minimize_to_tray"] = bool(checked)
            save_system_ui_prefs(self.context.root_dir, self._system_prefs)
            self._apply_tray_from_prefs()
            # 关掉托盘时若窗口被藏着，立刻恢复，避免「没图标也看不见」
            if not checked and not self.isVisible():
                self._restore_from_tray()

        launch_box.toggled.connect(_on_launch_toggled)
        tray_box.toggled.connect(_on_tray_toggled)
        dlg.exec()

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt 命名
        # 开托盘时：最小化 → 藏托盘（不进任务栏）
        if (
            event.type() == QEvent.Type.WindowStateChange
            and self._minimize_to_tray_enabled()
            and self.isMinimized()
            and not self._force_quit
        ):
            event.accept()
            # 延后 hide，避免与最小化动画抢状态
            QTimer.singleShot(0, self._hide_to_tray)
            return
        super().changeEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt 命名
        # 开托盘且非强制退出：× 只藏托盘，不退出
        if self._minimize_to_tray_enabled() and not self._force_quit:
            event.ignore()
            self._hide_to_tray()
            return

        reply = QMessageBox.question(
            self,
            "Auto-Trading",
            "确认退出?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            self._force_quit = False
            event.ignore()
            return
        self.context.closing = True
        try:
            for key in ("config", "strategy_legs", "risk_manage"):
                saver = getattr(self._pages.get(key), "save_if_dirty", None)
                if callable(saver):
                    saver()
        except Exception as exc:  # noqa: BLE001 - 关窗口前尽力保存
            logger.exception("关闭前保存配置失败: {}", exc)
        for page in self._pages.values():
            page_state = getattr(page, "_page_state", None)
            flush_state = getattr(page_state, "flush", None)
            if callable(flush_state):
                try:
                    flush_state()
                except Exception as exc:  # noqa: BLE001 - 单页设置保存失败不能拦住关窗
                    logger.exception("关闭前保存页面设置失败: {}", exc)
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
            from src.qt_ui.widgets.sim_counter import shutdown_owned_counter

            shutdown_owned_counter(self.context)
        except Exception as exc:  # noqa: BLE001 - 柜台回收失败不能拦住关窗
            logger.exception("回收仿真柜台进程失败: {}", exc)
        try:
            from src.ops.remote_control import shutdown_remote_control

            shutdown_remote_control()
        except Exception as exc:  # noqa: BLE001 - 遥控收尾失败不能拦住关窗
            logger.exception("关闭飞书遥控失败: {}", exc)
        if self._tray is not None:
            self._tray.hide()
        self.context.detach_log_sink()
        event.accept()
        # 先卸滚轮过滤器，再 quit：避免退出瞬间 Ctrl+C/析构打进 eventFilter
        try:
            from src.qt_ui.widgets.wheel_guard import uninstall_wheel_guard

            uninstall_wheel_guard()
        except Exception:  # noqa: BLE001
            pass
        # QuitOnLastWindowClosed=False（托盘模式需要），确认退出后手动结束事件循环
        app = QApplication.instance()
        if app is not None:
            app.quit()


def _install_console_interrupt_quit(app: QApplication) -> None:
    """终端 Ctrl+C 改成正常退出界面，而不是在 Qt 回调里抛 KeyboardInterrupt。

    原理：默认 SIGINT 会在某个 Python 字节码间隙抛异常；若正巧落在 eventFilter，
    PySide 会先刷「Error calling Python override…」，看起来像还有未处理报错。
    这里改成 app.quit()，并用短定时器让 Windows 上也能及时收到信号。
    """

    def _quit_from_sigint(*_args: object) -> None:
        try:
            from src.qt_ui.widgets.wheel_guard import uninstall_wheel_guard

            uninstall_wheel_guard()
        except Exception:  # noqa: BLE001
            pass
        app.quit()

    try:
        signal.signal(signal.SIGINT, _quit_from_sigint)
    except (ValueError, OSError):
        # 非主线程或不支持信号的环境：保持默认行为
        return
    # Windows：信号处理只在解释器运行 Python 代码时触发；Qt 卡住时靠定时器「醒」一下
    tick = QTimer(app)
    tick.setInterval(200)
    tick.timeout.connect(lambda: None)
    tick.start()

    def _on_about_to_quit() -> None:
        try:
            from src.qt_ui.widgets.wheel_guard import uninstall_wheel_guard

            uninstall_wheel_guard()
        except Exception:  # noqa: BLE001
            pass

    app.aboutToQuit.connect(_on_about_to_quit)


def _boot_status(splash: Any, message: str) -> None:
    setter = getattr(splash, "set_status", None)
    if callable(setter):
        try:
            setter(message)
        except Exception:  # noqa: BLE001
            pass


def _close_splash(splash: Any) -> None:
    closer = getattr(splash, "close", None)
    if callable(closer):
        try:
            closer()
        except Exception:  # noqa: BLE001
            pass


def main(splash: Any = None) -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Auto-Trading")
    # 藏到托盘后主窗口 hide，不能跟着退出；真正退出在 closeEvent 里 app.quit()
    app.setQuitOnLastWindowClosed(False)
    icon = app_icon_path()
    if icon is not None:
        app.setWindowIcon(QIcon(str(icon)))
    try:
        _boot_status(splash, "正在应用主题…")
        apply_theme(app)
        _install_console_interrupt_quit(app)
        _boot_status(splash, "正在读取配置…")
        window = MainWindow(progress=lambda msg: _boot_status(splash, msg))
        _boot_status(splash, "正在显示主界面…")
        window.show()
        window.raise_()
        finisher = getattr(splash, "finish", None)
        if callable(finisher):
            try:
                finisher(window)
            except Exception:  # noqa: BLE001
                _close_splash(splash)
        else:
            _close_splash(splash)
        sys.exit(app.exec())
    except BaseException:
        _close_splash(splash)
        raise
