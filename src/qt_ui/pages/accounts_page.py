"""账户分析页：账本 + 柜台持仓、委托、成交、资金与合约。"""

from __future__ import annotations

import threading
import time
from typing import Any

from PySide6.QtCore import QDateTime, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.account import multiplier_map, open_position_rows, today_realized_pnl
from src.account.ctp_sync import can_pull_from_trader
from src.account.signal_book import (
    add_cash,
    cashflow_records,
    load_named_book,
    matched_closes,
    save_named_book,
    shown_equity,
    trade_records,
)
from src.account.workspace import labels, load_active_id, resolve_choice
from src.qt_ui.context import AppContext
from src.qt_ui.theme import tokens
from src.qt_ui.widgets.account_stats import AccountStatsPanel
from src.qt_ui.widgets.card import Card
from src.qt_ui.widgets.dialogs import confirm, error, info, warn, wrap_slot
from src.utils.log_center import CHANNEL_ACTION
from src.utils.workspace_paths import WorkspacePaths
from src.trader.ctp_display import (
    account_pairs,
    cancelled_volume,
    contract_search_key,
    ctp_row_to_universe_costs,
    describe_contract,
    format_contract_row,
    hedge_cn,
    money_text,
    remaining_volume,
)
from src.trader.ctp_display import order_status_caption
from src.trader.ctp_logic import direction_cn, offset_cn, position_avg_price, symbol_key

COUNTER_POSITION_HEADERS = [
    "合约",
    "买卖",
    "手数",
    "今仓",
    "昨仓",
    "均价",
    "止损",
    "浮盈",
    "保证金",
    "资金占比",
    "投保",
    "行情时间",
    "操作",
]
ORDER_HEADERS = [
    "时间",
    "合约",
    "状态",
    "买卖",
    "开平",
    "委托价",
    "委托量",
    "可撤",
    "已成交",
    "已撤",
    "主场号",
    "投保",
    "编号",
]
TRADE_HEADERS = [
    "成交时间",
    "合约",
    "买卖",
    "开平",
    "成交价",
    "成交量",
    "平仓盈亏",
    "手续费",
    "主场号",
    "投保",
    "编号",
]
CONTRACT_HEADERS = [
    "交易代码",
    "合约名称",
    "市场",
    "类别",
    "每手数量",
    "最小变动价位",
    "多头保证金率",
    "空头保证金率",
    "开仓手续费",
    "平仓手续费",
    "平今手续费",
    "开仓手续费率",
    "平仓手续费率",
    "平今手续费率",
    "上市日",
]
FUND_HEADERS = ["项目", "数值"]
TRADE_RECORD_HEADERS = [
    "成交时间",
    "合约",
    "买卖",
    "开平",
    "手数",
    "成交价",
    "成交额",
    "手续费",
    "平仓盈亏",
    "净盈亏",
    "备注",
]
CASHFLOW_HEADERS = ["时间", "类型", "金额", "来源", "备注"]
PROGRAM_POSITION_HEADERS = ["合约", "方向", "手数", "成本价", "止损", "开仓时间", "操作"]


def _order_sort_key(row: dict[str, Any]) -> tuple[str, int]:
    """委托/成交按时间从早到晚。同一秒再看编号，大的在后（最新在最下方）。"""
    ref = str(row.get("order_ref") or "").strip()
    try:
        number = int(ref)
    except ValueError:
        number = 0
    when = str(row.get("trade_datetime") or row.get("time") or "")
    return (when, number)


class AccountsPage(QWidget):
    """按账号读取账本；柜台只读展示，手工下单仍在交易台。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._current_id = ""
        self._pulling = False
        self._follow_active = True
        self._contracts_cache: list[dict[str, Any]] = []
        # 最近一次柜台持仓净仓（多正空负）；有成功查询后才用来判断「程序仓 vs CTP」是否不一致。
        self._last_broker_nets: dict[str, int] = {}
        self._broker_nets_known = False
        self._build_ui()
        self._render_counter_empty()
        self.reload()
        self._auto_timer = QTimer(self)
        self._auto_timer.setInterval(10000)
        self._auto_timer.timeout.connect(lambda: self._pull_counter(silent=True))

    @property
    def workspace(self) -> WorkspacePaths:
        """账户分析一律经 WorkspacePaths，不手写 data/ 相对路径。"""
        paths = getattr(self.context, "paths", None)
        if isinstance(paths, WorkspacePaths):
            return paths
        return WorkspacePaths.from_root(self.context.root_dir)

    # ---------- 界面 ----------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        bar = Card(
            "账本",
            "默认跟随「交易账号」页设为当前账号的账本；下拉只临时查看其他账，不会切换当前账号。",
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        self.book_combo = QComboBox()
        self.book_combo.setMinimumWidth(260)
        self.book_combo.currentIndexChanged.connect(self._on_book_changed)
        row.addWidget(self.book_combo)
        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.setObjectName("Primary")
        self.refresh_btn.clicked.connect(self._refresh_all)
        row.addWidget(self.refresh_btn)
        self.export_btn = QPushButton("一键导出全部")
        self.export_btn.setObjectName("Ghost")
        self.export_btn.clicked.connect(self._on_export_all)
        row.addWidget(self.export_btn)
        row.addStretch(1)
        bar.body().addLayout(row)

        root.addWidget(bar)

        root.addWidget(self._build_metrics())

        self.tabs = QTabWidget()
        self.stats_panel = AccountStatsPanel()
        self.tabs.addTab(self.stats_panel, "账户统计")
        self.counter_positions = self._table(COUNTER_POSITION_HEADERS)
        self.tabs.addTab(self.counter_positions, "柜台持仓")
        self.counter_positions.setToolTip(
            "期货公司查询结果。挂机运行中以此为准修程序内存；"
            "与「程序持仓」短暂不一致时先看柜台。"
            "细则：docs/系统评估升级/持仓权威状态机.md"
        )
        self.tabs.addTab(self._build_orders_tab(), "委托")
        self.trades = self._table(TRADE_HEADERS)
        self.tabs.addTab(self.trades, "成交")
        self.funds = self._table(FUND_HEADERS)
        self.tabs.addTab(self.funds, "资金")
        self.tabs.addTab(self._build_contracts_tab(), "合约")
        self.positions = self._table(PROGRAM_POSITION_HEADERS)
        self.tabs.addTab(self.positions, "程序持仓")
        self.positions.setToolTip(
            "信号账配对推出的净仓（及运行中策略内存）。"
            "启动校准认账本；运行修复认柜台。"
            "与 CTP 不一致时，末列「手工平仓」可补记平仓并解除开仓限制。"
            "细则：docs/系统评估升级/持仓权威状态机.md"
        )
        self.closes = self._table(["合约", "方向", "手数", "开仓价", "平仓价", "盈亏", "平仓时间"])
        self.tabs.addTab(self.closes, "已平仓")
        self.ledger_table = self._table(TRADE_RECORD_HEADERS, stretch=False)
        ledger_header = self.ledger_table.horizontalHeader()
        # 前 10 列按内容自适应最小宽度（方向/开平/手数/合约 这些短列不浪费空间）
        # 最后 1 列备注 Stretch 吃掉所有剩余空间（长内容不换行撑高行）
        for i in range(len(TRADE_RECORD_HEADERS) - 1):
            ledger_header.setSectionResizeMode(i, QHeaderView.ResizeMode.ResizeToContents)
        ledger_header.setSectionResizeMode(
            len(TRADE_RECORD_HEADERS) - 1, QHeaderView.ResizeMode.Stretch
        )
        self.tabs.addTab(self.ledger_table, "交易记录")

        cashflow_page = QWidget()
        cashflow_layout = QVBoxLayout(cashflow_page)
        cashflow_layout.setContentsMargins(0, 8, 0, 0)
        cashflow_layout.setSpacing(6)
        cashflow_bar = QHBoxLayout()
        cashflow_bar.setSpacing(8)
        deposit_btn = QPushButton("添加入金")
        deposit_btn.clicked.connect(lambda: self._on_add_cash("deposit"))
        withdraw_btn = QPushButton("添加出金")
        withdraw_btn.setObjectName("Ghost")
        withdraw_btn.clicked.connect(lambda: self._on_add_cash("withdraw"))
        cashflow_bar.addWidget(deposit_btn)
        cashflow_bar.addWidget(withdraw_btn)
        cashflow_bar.addStretch(1)
        hint = QLabel("柜台不提供逐笔出入金流水，这里手工补记；交易盈亏和手续费按成交记录自动汇总。")
        hint.setStyleSheet(f"color: {tokens.TEXT_MUTED}; font-size: 8pt;")
        cashflow_bar.addWidget(hint)
        cashflow_layout.addLayout(cashflow_bar)
        self.cashflow_table = self._table(CASHFLOW_HEADERS, stretch=False)
        cashflow_header = self.cashflow_table.horizontalHeader()
        cashflow_header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        cashflow_header.setSectionResizeMode(
            len(CASHFLOW_HEADERS) - 1, QHeaderView.ResizeMode.Stretch
        )
        cashflow_layout.addWidget(self.cashflow_table, 1)
        self.tabs.addTab(cashflow_page, "资金变动")

        root.addWidget(self.tabs, 1)

    def _build_metrics(self) -> Card:
        card = Card("账户摘要")
        row = QHBoxLayout()
        row.setSpacing(26)
        self._metrics: dict[str, QLabel] = {}
        # 今日盈亏拆两行：已实现=账本配对；盯市=柜台资金（含浮盈）。华泰两行都有；同花顺盯市与已实现同口径。
        for key, label in (
            ("balance", "当前余额"),
            ("today_realized", "今日已实现"),
            ("today_mark", "今日盯市"),
            ("open", "未平仓"),
            ("closed", "已平仓"),
        ):
            box = QVBoxLayout()
            box.setSpacing(1)
            value = QLabel("-")
            value.setObjectName("MetricValue")
            value.setStyleSheet("font-size: 13pt;")
            title = QLabel(label)
            title.setObjectName("MetricLabel")
            box.addWidget(value)
            box.addWidget(title)
            row.addLayout(box)
            self._metrics[key] = value
        row.addStretch(1)
        card.body().addLayout(row)
        return card

    def _build_orders_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.cancel_btn = QPushButton("撤选中委托")
        self.cancel_btn.setObjectName("Danger")
        self.cancel_btn.clicked.connect(self.cancel_selected)
        bar.addWidget(self.cancel_btn)
        hint = QLabel("今天的委托，含已成交。选中一行后点「撤选中委托」。")
        hint.setObjectName("CardNote")
        hint.setWordWrap(True)
        bar.addWidget(hint, 1)
        layout.addLayout(bar)
        self.orders = self._table(ORDER_HEADERS)
        layout.addWidget(self.orders, 1)
        return page

    def _build_contracts_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(QLabel("合约搜索"))
        self.contract_q = QLineEdit()
        self.contract_q.setPlaceholderText("合约代码或前缀，如 fu / rb2601")
        self.contract_q.setMinimumWidth(180)
        self.contract_q.returnPressed.connect(self.query_contracts)
        bar.addWidget(self.contract_q)
        query = QPushButton("查询")
        query.setObjectName("Ghost")
        query.clicked.connect(self.query_contracts)
        bar.addWidget(query)
        write = QPushButton("写入品种表")
        write.setObjectName("Ghost")
        write.clicked.connect(self.write_contract_to_universe)
        bar.addWidget(write)
        bar.addStretch(1)
        layout.addLayout(bar)
        self.contract_detail = QLabel("输入合约代码或前缀后点查询；点一行可查保证金和手续费。")
        self.contract_detail.setObjectName("CardNote")
        self.contract_detail.setWordWrap(True)
        layout.addWidget(self.contract_detail)
        self.contracts = self._table(CONTRACT_HEADERS, stretch=False)
        self.contracts.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.contracts.itemClicked.connect(lambda _item: self._load_contract_costs())
        layout.addWidget(self.contracts, 1)
        return page

    @staticmethod
    def _table(headers: list[str], *, stretch: bool = True) -> QTableWidget:
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.setAlternatingRowColors(True)
        if stretch:
            table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        return table

    # ---------- 数据 ----------
    def on_show(self) -> None:
        # 每次进入账户分析都重新跟随「交易账号」页选中的当前账号。
        self._follow_active = True
        self.reload()
        self._auto_timer.start()
        self._pull_counter(silent=True)
        # 订阅界面总线（常驻经 attach_ui_event_bus 转发）→ 成交/柜台更新立即刷新
        self._ui_bus_handler = lambda _event: self.context.post_to_main(self._quick_pull)
        self.context.events.subscribe("counter_update", self._ui_bus_handler)
        self.context.events.subscribe("order_filled", self._ui_bus_handler)
        # 兼容：若网关总线已挂上且与界面总线不是同一条，也订一份
        self._counter_handler = None
        self._counter_bus = None
        trader = self._trader()
        if trader is not None and hasattr(trader, "gateway"):
            bus = getattr(trader.gateway, "event_bus", None)
            if bus is not None and bus is not self.context.events:
                self._counter_bus = bus
                self._counter_handler = lambda _event: self.context.post_to_main(
                    self._quick_pull
                )
                bus.subscribe("counter_update", self._counter_handler)

    def _quick_pull(self) -> None:
        """事件驱动的快速刷新 — 节流：正在拉就跳过。"""
        if getattr(self, "_pulling", False):
            return
        self._pull_counter(silent=True)

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        self._auto_timer.stop()
        handler = getattr(self, "_ui_bus_handler", None)
        if handler is not None:
            try:
                self.context.events.unsubscribe("counter_update", handler)
                self.context.events.unsubscribe("order_filled", handler)
            except Exception:  # noqa: BLE001
                pass
        # 离开页面时取消网关直订，避免无谓的事件处理
        bus = getattr(self, "_counter_bus", None)
        gw_handler = getattr(self, "_counter_handler", None)
        if bus is not None and gw_handler is not None:
            try:
                bus.unsubscribe("counter_update", gw_handler)
            except Exception:  # noqa: BLE001
                pass
        super().hideEvent(event)

    def _trader(self) -> Any:
        if not self.context.running:
            return None
        bot = getattr(self.context.worker, "bot", None)
        return getattr(bot, "trader", None)

    @wrap_slot
    def _on_export_all(self) -> None:
        """把交易记录、资金变动、复盘、回测等写进同一个 Excel 的不同表。"""
        from src.export.book import default_workbook_path
        from src.export.bundle import export_all

        default_path = default_workbook_path(self.workspace.root)
        path, _selected = QFileDialog.getSaveFileName(
            self,
            "导出全部到一个 Excel",
            str(default_path),
            "Excel 文件 (*.xlsx)",
        )
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        try:
            out, counts = export_all(self.workspace.root, path)
        except Exception as exc:  # noqa: BLE001
            error(self, "导出失败", str(exc))
            return
        lines = [f"{name}：{count} 行" for name, count in counts.items()]
        info(
            self,
            "已导出",
            "各功能已写入不同的工作表：\n\n"
            + "\n".join(lines)
            + "\n\n某一表只有一句「还没有…」，表示这项还没做过。\n\n"
            + f"文件：\n{out}",
        )

    def _pull_counter(self, *, silent: bool) -> None:
        """从常驻已登录的柜台刷新资金、持仓、委托与成交。"""
        trader = self._trader()
        if trader is None:
            self._render_counter_empty()
            if not silent:
                warn(self, "无法同步", "先启动常驻并登录柜台，再使用「从柜台刷新」。")
            return
        if self._pulling:
            return
        mismatch = bool(self._current_id) and not can_pull_from_trader(trader, self._current_id)
        self._pulling = True
        threading.Thread(target=self._pull_worker, args=(trader, silent, mismatch), daemon=True).start()

    def _pull_worker(self, trader: Any, silent: bool, mismatch: bool) -> None:
        payload: dict[str, Any] = {"ok": False, "error": "", "text": "", "silent": silent, "mismatch": mismatch}
        try:
            ok, text = trader.fetch_account_snapshot()
            order_ok, _order_text = trader.fetch_working_orders()
            trade_ok, _trade_text = trader.fetch_trades()
            gateway = getattr(trader, "gateway", None)
            payload["ok"] = bool(ok)
            payload["text"] = str(text or "")
            if not ok:
                payload["error"] = str(text or "柜台资金查询失败")
            payload["account"] = dict(getattr(gateway, "account", None) or {})
            payload["positions"] = self._copy_positions(gateway)
            payload["orders"] = self._copy_orders(gateway) if order_ok else []
            payload["trades"] = self._copy_trades(gateway) if trade_ok else []
        except Exception as exc:  # noqa: BLE001 - 柜台异常只提示，不让界面崩
            payload["error"] = str(exc)
            payload["text"] = str(exc)
        self.context.post_to_main(lambda: self._after_pull(payload))

    @staticmethod
    def _copy_positions(gateway: Any) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for symbol, view in dict(getattr(gateway, "positions", None) or {}).items():
            rows.append(
                {
                    "symbol": str(symbol),
                    "long_today": int(getattr(view, "long_today", 0) or 0),
                    "long_yesterday": int(getattr(view, "long_yesterday", 0) or 0),
                    "short_today": int(getattr(view, "short_today", 0) or 0),
                    "short_yesterday": int(getattr(view, "short_yesterday", 0) or 0),
                    "long_open_cost": float(getattr(view, "long_open_cost", 0.0) or 0.0),
                    "short_open_cost": float(getattr(view, "short_open_cost", 0.0) or 0.0),
                    "long_profit": float(getattr(view, "long_profit", 0.0) or 0.0),
                    "short_profit": float(getattr(view, "short_profit", 0.0) or 0.0),
                    "long_margin": float(getattr(view, "long_margin", 0.0) or 0.0),
                    "short_margin": float(getattr(view, "short_margin", 0.0) or 0.0),
                    "hedge": str(getattr(view, "hedge", "") or ""),
                }
            )
        return rows

    @staticmethod
    def _copy_orders(gateway: Any) -> list[dict[str, Any]]:
        table = getattr(gateway, "table", None)
        orders = dict(getattr(table, "orders", None) or {})
        rows: list[dict[str, Any]] = []
        for order in orders.values():
            status = str(getattr(order, "status", "") or "")
            terminal = status in {"filled", "cancelled", "rejected"}
            rows.append(
                {
                    "time": str(getattr(order, "insert_time", "") or ""),
                    "symbol": symbol_key(str(getattr(order, "symbol", "") or "")),
                    "status": status,
                    "direction": str(getattr(order, "direction", "") or ""),
                    "offset": str(getattr(order, "offset", "") or ""),
                    "price": float(getattr(order, "price", 0.0) or 0.0),
                    "volume": int(getattr(order, "volume", 0) or 0),
                    "can_cancel": 0 if terminal else remaining_volume(order),
                    "filled": int(getattr(order, "filled", 0) or 0),
                    "cancelled": cancelled_volume(order),
                    "order_sys_id": str(getattr(order, "order_sys_id", "") or "").strip(),
                    "hedge": str(getattr(order, "hedge", "") or ""),
                    "order_ref": str(getattr(order, "order_ref", "") or "").strip(),
                }
            )
        return rows

    @staticmethod
    def _copy_trades(gateway: Any) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for item in list(getattr(gateway, "trades", None) or []):
            if isinstance(item, dict):
                rows.append(dict(item))
        return rows

    def _after_pull(self, payload: dict[str, Any]) -> None:
        self._pulling = False
        error_text = str(payload.get("error") or "")
        silent = bool(payload.get("silent"))
        # 正在看的账和柜台登录环境不一致（例如看同花顺账、连着华泰）：
        # 后台仍可把资金写入正确的华泰账，但界面柜台四块表必须清空，避免上下两套数混看。
        if payload.get("mismatch"):
            self._render_counter_empty(
                "正在看的账和柜台登录不是同一环境，已隐藏柜台持仓/委托/成交/资金"
            )
            self.reload()
            if not silent:
                warn(
                    self,
                    "柜台表已隐藏",
                    "当前下拉看的账与常驻登录的柜台环境不一致，请切到对应华泰账再刷新。",
                )
            return
        if payload.get("ok"):
            self._render_counter(payload)
            self.reload()
            return
        if not silent:
            warn(self, "同步失败", error_text or str(payload.get("text") or "") or "柜台没有返回资金与持仓")

    def _render_counter(self, payload: dict[str, Any]) -> None:
        self._render_counter_positions(
            list(payload.get("positions") or []),
            dict(payload.get("account") or {}),
        )
        self._render_orders(list(payload.get("orders") or []))
        self._render_trades(list(payload.get("trades") or []))
        self._render_funds(dict(payload.get("account") or {}))

    def _render_counter_empty(self, message: str = "常驻未启动或还没查询") -> None:
        self.counter_positions.setRowCount(0)
        self.orders.setRowCount(0)
        self.trades.setRowCount(0)
        self.funds.setRowCount(1)
        self.funds.setItem(0, 0, QTableWidgetItem("资金"))
        self.funds.setItem(0, 1, QTableWidgetItem(message))
        self._last_broker_nets = {}
        self._broker_nets_known = False

    def _render_counter_positions(self, rows: list[dict[str, Any]], account: dict[str, Any]) -> None:
        # 记下柜台净仓，供「程序持仓」判断哪一行可以点「手工平仓」。
        nets: dict[str, int] = {}
        for row in rows:
            key = symbol_key(str(row.get("symbol") or "")).lower()
            if not key:
                continue
            long_qty = int(row.get("long_today") or 0) + int(row.get("long_yesterday") or 0)
            short_qty = int(row.get("short_today") or 0) + int(row.get("short_yesterday") or 0)
            net = long_qty - short_qty
            if net != 0:
                nets[key] = int(nets.get(key, 0)) + net
        self._last_broker_nets = nets
        self._broker_nets_known = True
        multipliers = multiplier_map(self.context.cfg)
        try:
            balance = float(account.get("balance") or 0)
        except (TypeError, ValueError):
            balance = 0.0

        # ── 多源均价/止损（优先级依次降低）──────────────────
        # 均价：CTP OpenCost → 账本 entry_price（加权均价） → 程序持仓 entry_price
        # 止损：账本 stop_price → 程序持仓 trail_stop（有 trail 用 trail，没 trail 用 initial）
        avg_map: dict[tuple[str, str], float] = {}
        stop_map: dict[tuple[str, str], float] = {}

        # 1. 账本（最可靠：加权均价 + 程序记的止损）
        try:
            active_id = getattr(self, "_current_id", None)
            if active_id:
                from src.account.workspace import load_named_book
                book = load_named_book(self.workspace.root, active_id)
                if isinstance(book, dict):
                    from src.account.signal_book import open_position_rows
                    opens = open_position_rows(book, multipliers)
                    for op in opens:
                        sym = str(op.get("symbol") or "")
                        side = str(op.get("side") or "")  # "long" / "short"
                        key = (symbol_key(sym).lower(), side)
                        entry = float(op.get("entry_price") or 0)
                        stop = float(op.get("stop_price") or 0)
                        if sym:
                            if entry > 0 and key not in avg_map:
                                avg_map[key] = entry
                            if stop > 0 and key not in stop_map:
                                stop_map[key] = stop
        except Exception:  # noqa: BLE001 — 账本坏了不影响柜台持仓展示
            pass

        # 2. 程序持仓（runner.strategy.positions）兜底
        if self.context.running:
            bot = getattr(self.context.worker, "bot", None)
            if bot is not None:
                positions = getattr(bot.strategy, "positions", None)
                if isinstance(positions, dict):
                    for sym, pos in positions.items():
                        side = str(getattr(pos, "side", "flat") or "flat")
                        if side not in ("long", "short"):
                            continue
                        key = (symbol_key(str(sym)).lower(), side)
                        entry = float(getattr(pos, "entry_price", 0) or 0)
                        initial = float(getattr(pos, "initial_stop", 0) or 0)
                        trail = float(getattr(pos, "trail_stop", 0) or 0)
                        # 均价兜底：账本没给时用程序持仓 entry_price
                        if entry > 0 and key not in avg_map:
                            avg_map[key] = entry
                        # 止损兜底：trail_stop 优先（已跟踪到的），否则 initial_stop
                        trail_armed = bool(getattr(pos, "trail_armed", False))
                        if trail_armed and trail > 0:
                            use_stop = trail
                        elif initial > 0:
                            use_stop = initial
                        else:
                            use_stop = trail
                        if use_stop > 0 and key not in stop_map:
                            stop_map[key] = use_stop

        # 从 runner 的 CTP md client 取每个合约的行情时间（和交易台同数据源）
        quote_time_map: dict[str, str] = {}
        if self.context.running:
            bot = getattr(self.context.worker, "bot", None)
            md_client = getattr(bot, "_md_client", None) if bot is not None else None
            if md_client is not None and hasattr(md_client, "latest_for"):
                for row in rows:
                    sym_raw = str(row.get("symbol") or "")
                    key = symbol_key(sym_raw).lower()
                    latest = md_client.latest_for(sym_raw)
                    if latest:
                        t = str(latest.get("time") or "").strip()
                        if t:
                            quote_time_map[key] = t

        items: list[list[str]] = []
        for row in sorted(rows, key=lambda item: str(item.get("symbol") or "")):
            sym_raw = str(row.get("symbol") or "")
            sym_key_lc = symbol_key(sym_raw).lower()
            long_qty = int(row.get("long_today") or 0) + int(row.get("long_yesterday") or 0)
            short_qty = int(row.get("short_today") or 0) + int(row.get("short_yesterday") or 0)
            if long_qty > 0:
                items.append(
                    self._position_values(
                        row,
                        "买",
                        long_qty,
                        int(row.get("long_today") or 0),
                        int(row.get("long_yesterday") or 0),
                        float(row.get("long_open_cost") or 0.0),
                        float(row.get("long_profit") or 0.0),
                        float(row.get("long_margin") or 0.0),
                        multipliers,
                        balance,
                        avg_fallback=avg_map.get((sym_key_lc, "long"), 0.0),
                        stop_price=stop_map.get((sym_key_lc, "long"), 0.0),
                        quote_time=quote_time_map.get(sym_key_lc, ""),
                    )
                )
            if short_qty > 0:
                items.append(
                    self._position_values(
                        row,
                        "卖",
                        short_qty,
                        int(row.get("short_today") or 0),
                        int(row.get("short_yesterday") or 0),
                        float(row.get("short_open_cost") or 0.0),
                        float(row.get("short_profit") or 0.0),
                        float(row.get("short_margin") or 0.0),
                        multipliers,
                        balance,
                        avg_fallback=avg_map.get((sym_key_lc, "short"), 0.0),
                        stop_price=stop_map.get((sym_key_lc, "short"), 0.0),
                        quote_time=quote_time_map.get(sym_key_lc, ""),
                    )
                )
        self.counter_positions.setRowCount(len(items))
        states = self._position_states()
        action_col = len(COUNTER_POSITION_HEADERS) - 1
        for index, values in enumerate(items):
            for col, text in enumerate(values):
                self.counter_positions.setItem(index, col, QTableWidgetItem(text))
            symbol = values[0]
            state = states.get(symbol_key(symbol).lower(), "")
            self.counter_positions.setCellWidget(
                index, action_col, self._position_action_widget(symbol, state)
            )

    @staticmethod
    def _position_values(
        row: dict[str, Any],
        side: str,
        lots: int,
        today: int,
        yesterday: int,
        open_cost: float,
        profit: float,
        margin: float,
        multipliers: dict[str, float],
        balance: float,
        stop_price: float = 0.0,
        quote_time: str = "",
        avg_fallback: float = 0.0,
    ) -> list[str]:
        symbol = str(row.get("symbol") or "")
        multiplier = float(multipliers.get(symbol, 0.0) or 0.0)
        avg = position_avg_price(open_cost, lots, multiplier)
        if avg is None and avg_fallback > 0:
            avg = float(avg_fallback)
        share = f"{margin / balance * 100:.2f}%" if balance > 0 and margin > 0 else ""
        return [
            symbol,
            side,
            str(lots),
            str(today),
            str(yesterday),
            f"{avg:g}" if avg is not None else "—",
            f"{stop_price:.2f}" if stop_price > 0 else "—",
            f"{profit:+.2f}",
            f"{margin:,.2f}" if margin else "",
            share,
            hedge_cn(str(row.get("hedge") or "")),
            quote_time or "—",
            "",
        ]

    # ---------- 接管 / 不接管 ----------
    def _bot_snapshot(self) -> dict[str, Any]:
        if not self.context.running:
            return {}
        bot = getattr(self.context.worker, "bot", None)
        if bot is None:
            return {}
        try:
            snapshot = bot.status_snapshot()
        except Exception:  # noqa: BLE001 - 快照失败不影响表格展示
            return {}
        return snapshot if isinstance(snapshot, dict) else {}

    def _position_states(self) -> dict[str, str]:
        """按合约给出当前处理方式：手工记下的算不接管，程序在管的算接管。"""
        snapshot = self._bot_snapshot()
        states: dict[str, str] = {}
        for name in snapshot.get("manual_holdings") or {}:
            key = symbol_key(str(name)).lower()
            if key:
                states[key] = "不接管"
        for name, row in (snapshot.get("positions") or {}).items():
            if not isinstance(row, dict):
                continue
            if str(row.get("side") or "flat") not in {"long", "short"}:
                continue
            try:
                volume = int(row.get("volume") or 0)
            except (TypeError, ValueError):
                volume = 0
            key = symbol_key(str(name)).lower()
            if key and volume > 0 and key not in states:
                states[key] = "接管"
        return states

    def _position_action_widget(self, symbol: str, state: str) -> QComboBox:
        combo = QComboBox()
        combo.addItems(["接管", "不接管"])
        if state in {"接管", "不接管"}:
            combo.setCurrentText(state)
        else:
            combo.setCurrentIndex(-1)
            combo.setPlaceholderText("选择")
        combo.setMinimumWidth(76)
        combo.setToolTip("接管=收进策略并挂止损；不接管=只记账，不挂止损、不自动平仓")
        combo.activated.connect(
            lambda _index, name=symbol, box=combo, previous=state: self._on_position_action(
                name, box, previous
            )
        )
        return combo

    @wrap_slot
    def _on_position_action(self, symbol: str, combo: QComboBox, previous: str) -> None:
        action = combo.currentText()
        if previous in {"接管", "不接管"} and action == previous:
            return
        bot = getattr(self.context.worker, "bot", None) if self.context.running else None
        if bot is None:
            self._restore_position_combo(combo, previous)
            warn(self, "无法处理", "常驻未启动：先启动常驻并登录柜台，再接管或不接管持仓。")
            return
        if action == "接管":
            title = "接管持仓"
            prompt = (
                f"以柜台持仓为准，接管 {symbol}，并按该品种策略挂止损。\n"
                "接管后只监控止损和离场，不加仓、不减仓。\n\n确定？"
            )
        else:
            title = "不接管持仓"
            prompt = (
                f"只记录 {symbol} 的柜台/程序不一致，不接管，也不改策略持仓。\n"
                "程序不挂止损、不自动平仓，品种保持冻结，由你自己管理止损和离场。\n\n确定？"
            )
        if not confirm(self, title, prompt):
            self._restore_position_combo(combo, previous)
            return
        combo.setEnabled(False)
        threading.Thread(
            target=self._position_action_worker,
            args=(bot, symbol, action),
            daemon=True,
        ).start()

    @staticmethod
    def _restore_position_combo(combo: QComboBox, previous: str) -> None:
        if previous in {"接管", "不接管"}:
            combo.setCurrentText(previous)
        else:
            combo.setCurrentIndex(-1)

    def _position_action_worker(self, bot: Any, symbol: str, action: str) -> None:
        try:
            if action == "接管":
                handler = getattr(bot, "adopt_position", None) or getattr(
                    bot, "adopt_broker_position", None
                )
            else:
                handler = getattr(bot, "hold_broker_position", None) or getattr(
                    bot, "reject_broker_lots", None
                )
            if not callable(handler):
                ok, message = False, "常驻没有提供接管/不接管接口"
            else:
                ok, message = handler(symbol)
        except Exception as exc:  # noqa: BLE001 - 柜台/策略异常只回显
            ok, message = False, f"{action}持仓异常：{exc}"
        self.context.post_to_main(lambda: self._after_position_action(symbol, action, ok, message))

    def _after_position_action(self, symbol: str, action: str, ok: bool, message: str) -> None:
        self.context.emit_log(f"{action}持仓 {symbol}：{'成功' if ok else '失败'} {message}", CHANNEL_ACTION)
        if not ok:
            error(self, f"{action}持仓失败", message or "常驻没有返回原因")
        self.reload()
        self._pull_counter(silent=True)

    # ---------- 程序持仓：手工平仓（程序有仓、柜台已空） ----------
    def _reconcile_phantom_keys(self) -> set[str]:
        """常驻对账里标成幽灵仓（账本有、柜台无）的品种。"""
        snapshot = self._bot_snapshot()
        reconcile = snapshot.get("reconcile") if isinstance(snapshot.get("reconcile"), dict) else {}
        keys: set[str] = set()
        for name in list(reconcile.get("phantom") or []) + list(reconcile.get("extra") or []):
            key = symbol_key(str(name)).lower()
            if key:
                keys.add(key)
        for name in snapshot.get("frozen_symbols") or []:
            key = symbol_key(str(name)).lower()
            if key:
                keys.add(key)
        return keys

    def _program_mismatch_keys(self, opens: list[dict[str, Any]]) -> set[str]:
        """
        哪些程序持仓跟 CTP 对不上，可以点「手工平仓」。

        来源：1) 常驻对账幽灵仓/冻结；2) 最近一次柜台查询净仓与程序净仓不一致。
        还没查过柜台、也对账没报时，按钮保持灰掉，避免误点。
        """
        keys = set(self._reconcile_phantom_keys())
        if self._broker_nets_known:
            broker = dict(self._last_broker_nets)
            for row in opens:
                symbol = str(row.get("symbol") or "")
                key = symbol_key(symbol).lower()
                if not key:
                    continue
                side = str(row.get("side") or "")
                try:
                    volume = int(row.get("volume") or 0)
                except (TypeError, ValueError):
                    volume = 0
                if side not in {"long", "short"} or volume <= 0:
                    continue
                program_net = volume if side == "long" else -volume
                if int(broker.get(key, 0) or 0) != program_net:
                    keys.add(key)
        return keys

    def _program_close_action_widget(
        self, symbol: str, row: dict[str, Any], enabled: bool
    ) -> QPushButton:
        button = QPushButton("手工平仓")
        button.setMinimumWidth(76)
        button.setEnabled(bool(enabled))
        if enabled:
            button.setToolTip("柜台已无此仓或手数对不上：补记平仓、清程序仓，并解除开仓限制")
        else:
            button.setToolTip("与 CTP 一致时不可点；先刷新柜台或等对账标出不一致后再用")
        button.clicked.connect(
            lambda _checked=False, name=symbol, item=dict(row): self._on_manual_close_program(
                name, item
            )
        )
        return button

    @wrap_slot
    def _on_manual_close_program(self, symbol: str, row: dict[str, Any]) -> None:
        side = str(row.get("side") or "")
        side_cn = "多" if side == "long" else "空"
        try:
            volume = int(row.get("volume") or 0)
        except (TypeError, ValueError):
            volume = 0
        try:
            default_price = float(row.get("entry_price") or 0)
        except (TypeError, ValueError):
            default_price = 0.0
        values = self._ask_manual_close(
            symbol,
            side_cn=side_cn,
            volume=volume,
            default_price=default_price,
            opened_at=str(row.get("opened_at") or ""),
        )
        if values is None:
            return
        exit_price, when = values
        bot = getattr(self.context.worker, "bot", None) if self.context.running else None
        threading.Thread(
            target=self._manual_close_program_worker,
            args=(bot, symbol, exit_price, when),
            daemon=True,
        ).start()

    def _ask_manual_close(
        self,
        symbol: str,
        *,
        side_cn: str,
        volume: int,
        default_price: float,
        opened_at: str = "",
    ) -> tuple[float, str] | None:
        """弹出手工平仓对话框：品种只读，可选时间与成交价。"""
        dialog = QDialog(self)
        dialog.setWindowTitle("手工平仓")
        form = QFormLayout(dialog)
        form.addRow("合约", QLabel(str(symbol)))
        form.addRow("方向 / 手数", QLabel(f"{side_cn} {volume} 手"))
        when = QDateTimeEdit(QDateTime.currentDateTime())
        when.setCalendarPopup(True)
        when.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        # 成交时间早于开仓时，账本按时间配不上，仓会仍显示未平。
        open_dt = QDateTime.fromString(str(opened_at or "").strip()[:19], "yyyy-MM-dd HH:mm:ss")
        if open_dt.isValid() and when.dateTime() < open_dt:
            when.setDateTime(open_dt.addSecs(60))
        price = QDoubleSpinBox()
        price.setRange(0.01, 1_000_000_000.0)
        price.setDecimals(4)
        price.setValue(float(default_price) if default_price > 0 else 0.01)
        form.addRow("成交时间", when)
        form.addRow("成交价格", price)
        hint = QLabel(
            "确认后只改程序账与持仓，不会向柜台报单。"
            "请填真实平仓价；时间须晚于开仓时间，否则账本配不平。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {tokens.TEXT_MUTED}; font-size: 8pt;")
        form.addRow(hint)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("确认")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        chosen = when.dateTime()
        if open_dt.isValid() and chosen <= open_dt:
            warn(self, "手工平仓", "成交时间必须晚于开仓时间，请改时间后再确认。")
            return None
        return (
            float(price.value()),
            chosen.toString("yyyy-MM-dd HH:mm:ss"),
        )

    def _manual_close_program_worker(
        self, bot: Any, symbol: str, exit_price: float, when: str
    ) -> None:
        reason = "手工平仓（程序有仓、柜台已空或其他终端已平）"
        try:
            if bot is not None and callable(getattr(bot, "manual_close_mismatch", None)):
                ok, message = bot.manual_close_mismatch(
                    symbol, float(exit_price), when=when or None, reason=reason
                )
            else:
                from src.domain.contracts import DEFAULT_MULTIPLIER
                from src.utils.state_store import manual_close_without_bot

                multipliers = multiplier_map(self.context.cfg)
                mult = float(multipliers.get(symbol) or DEFAULT_MULTIPLIER)
                book = (
                    load_named_book(self.workspace.root, self._current_id)
                    if self._current_id
                    else None
                )
                capital = (
                    float(shown_equity(book, multipliers))
                    if isinstance(book, dict)
                    else 0.0
                )
                closed, balance = manual_close_without_bot(
                    self.workspace.root,
                    symbol=symbol,
                    exit_price=float(exit_price),
                    multiplier=mult,
                    initial_capital=capital,
                    reason=reason,
                    when=when or None,
                )
                if closed is None:
                    ok, message = False, "平账没成功，请核对程序持仓与价格"
                else:
                    bal_text = f"，余额 {balance:.2f}" if balance is not None else ""
                    ok, message = True, f"已按 {float(exit_price):g} 手工平仓{bal_text}"
        except Exception as exc:  # noqa: BLE001 - 后台异常回主线程提示
            ok, message = False, f"手工平仓异常：{exc}"
        self.context.post_to_main(
            lambda: self._after_manual_close_program(symbol, ok, message)
        )

    def _after_manual_close_program(self, symbol: str, ok: bool, message: str) -> None:
        self.context.emit_log(
            f"手工平仓 {symbol}：{'成功' if ok else '失败'} {message}",
            CHANNEL_ACTION,
        )
        if ok:
            info(self, "手工平仓", message or "已平掉程序持仓")
        else:
            error(self, "手工平仓失败", message or "没有返回原因")
        self.reload()
        self._pull_counter(silent=True)

    def _render_orders(self, rows: list[dict[str, Any]]) -> None:
        rows = sorted(rows, key=_order_sort_key, reverse=False)
        self.orders.setRowCount(len(rows))
        for index, row in enumerate(rows):
            status = str(row.get("status") or "")
            values = [
                str(row.get("time") or ""),
                str(row.get("symbol") or ""),
                order_status_caption(status),
                direction_cn(str(row.get("direction") or "")),
                offset_cn(str(row.get("offset") or "")),
                f"{float(row.get('price') or 0):g}" if float(row.get("price") or 0) else "",
                str(row.get("volume") or 0),
                str(row.get("can_cancel") or 0),
                str(row.get("filled") or 0),
                str(row.get("cancelled") or 0),
                str(row.get("order_sys_id") or ""),
                hedge_cn(str(row.get("hedge") or "")),
                str(row.get("order_ref") or ""),
            ]
            for col, text in enumerate(values):
                self.orders.setItem(index, col, QTableWidgetItem(text))

    def _render_trades(self, rows: list[dict[str, Any]]) -> None:
        from src.trader.ctp_logic import format_ctp_trade_datetime

        rows = sorted(rows, key=_order_sort_key, reverse=False)
        self.trades.setRowCount(len(rows))
        for index, row in enumerate(rows):
            close_pnl = float(row.get("close_profit") or 0)
            fee = float(row.get("commission") or 0)
            # 优先用拼好的成交时间；旧缓存只有时分秒时再拼交易日。
            when = str(row.get("trade_datetime") or "").strip()
            if not when:
                when = format_ctp_trade_datetime(row.get("trade_date"), row.get("time"))
            values = [
                when,
                str(row.get("symbol") or ""),
                direction_cn(str(row.get("direction") or "")),
                offset_cn(str(row.get("offset") or "")),
                f"{float(row.get('price') or 0):g}",
                str(row.get("volume") or ""),
                money_text(close_pnl) if abs(close_pnl) > 1e-9 else "—",
                money_text(fee) if abs(fee) > 1e-9 else "—",
                str(row.get("order_sys_id") or ""),
                hedge_cn(str(row.get("hedge") or "")),
                str(row.get("order_ref") or ""),
            ]
            for col, text in enumerate(values):
                self.trades.setItem(index, col, QTableWidgetItem(text))

    def _render_funds(self, account: dict[str, Any]) -> None:
        if not account:
            self.funds.setRowCount(1)
            self.funds.setItem(0, 0, QTableWidgetItem("资金"))
            self.funds.setItem(0, 1, QTableWidgetItem("柜台还没返回资金；先启动常驻并刷新"))
            return
        pairs = account_pairs(account)
        self.funds.setRowCount(len(pairs))
        for index, (title, value) in enumerate(pairs):
            self.funds.setItem(index, 0, QTableWidgetItem(title))
            self.funds.setItem(index, 1, QTableWidgetItem(value))

    # ---------- 合约 ----------
    @wrap_slot
    def query_contracts(self) -> None:
        trader = self._trader()
        if trader is None:
            warn(self, "无法查询", "常驻未启动：先启动常驻并登录柜台，再查询合约。")
            return
        keyword = contract_search_key(self.contract_q.text().strip(), "")
        if not keyword:
            warn(self, "无法查询", "请填写合约代码或前缀，如 fu、rb2601。")
            return
        self.contract_detail.setText(f"正在查询合约 {keyword}…")
        threading.Thread(target=self._contracts_worker, args=(trader, keyword), daemon=True).start()

    def _contracts_worker(self, trader: Any, keyword: str) -> None:
        try:
            ok, text = trader.fetch_contracts(keyword)
        except Exception as exc:  # noqa: BLE001
            ok, text = False, f"查询异常：{exc}"
        if ok:
            gateway = getattr(trader, "gateway", None)
            rows = [dict(item) for item in list(getattr(gateway, "contracts", None) or [])]
        else:
            rows = []
        self.context.post_to_main(lambda: self._after_contracts(ok, text, rows))

    def _after_contracts(self, ok: bool, text: str, rows: list[dict[str, Any]]) -> None:
        if not ok:
            self.contract_detail.setText(f"查询失败：{text}")
            warn(self, "查询失败", text)
            return
        self._contracts_cache = rows
        self._render_contracts(rows)
        self.contract_detail.setText(f"{text}。点一行可查保证金和手续费。")

    def _render_contracts(self, rows: list[dict[str, Any]]) -> None:
        selected = self._selected_contract_code()
        ordered = sorted(rows, key=lambda item: str(item.get("symbol") or ""))
        self.contracts.setRowCount(len(ordered))
        restore = -1
        for index, item in enumerate(ordered):
            for col, text in enumerate(format_contract_row(item)):
                self.contracts.setItem(index, col, QTableWidgetItem(text))
            if selected and str(item.get("symbol") or "") == selected:
                restore = index
        if restore >= 0:
            self.contracts.selectRow(restore)

    def _selected_contract_code(self) -> str:
        model = self.contracts.selectionModel()
        if model is None:
            return ""
        for index in model.selectedRows():
            item = self.contracts.item(index.row(), 0)
            if item is not None and item.text().strip():
                return item.text().strip()
        return ""

    def _contract_row(self, code: str) -> dict[str, Any] | None:
        want = symbol_key(code)
        for item in self._contracts_cache:
            if symbol_key(str(item.get("symbol") or "")) == want:
                return item
        return None

    @staticmethod
    def _has_contract_costs(row: dict[str, Any]) -> bool:
        return any(
            abs(float(row.get(key) or 0)) > 1e-12
            for key in (
                "long_margin_money",
                "short_margin_money",
                "open_money",
                "open_volume",
                "close_money",
                "close_volume",
                "close_today_money",
                "close_today_volume",
            )
        )

    def _load_contract_costs(self) -> None:
        """点中一行后补保证金和手续费。"""
        code = self._selected_contract_code()
        if not code:
            return
        row = self._contract_row(code)
        if row is not None and self._has_contract_costs(row):
            self.contract_detail.setText(describe_contract(row))
            return
        trader = self._trader()
        if trader is None:
            self.contract_detail.setText("常驻未启动：先启动常驻并登录柜台，再查这一行。")
            return
        self.contract_detail.setText(f"正在查询 {code} 的保证金和手续费…")
        threading.Thread(target=self._contract_costs_worker, args=(trader, code), daemon=True).start()

    def _contract_costs_worker(self, trader: Any, code: str) -> None:
        try:
            time.sleep(1.1)
            ok, _row = trader.fetch_contract_costs(code)
        except Exception as exc:  # noqa: BLE001
            ok, _row = False, {"error": str(exc)}
        if ok:
            gateway = getattr(trader, "gateway", None)
            rows = [dict(item) for item in list(getattr(gateway, "contracts", None) or [])]
        else:
            rows = []
        self.context.post_to_main(lambda: self._after_contract_costs(code, ok, rows))

    def _after_contract_costs(self, code: str, ok: bool, rows: list[dict[str, Any]]) -> None:
        if ok and rows:
            self._contracts_cache = rows
            self._render_contracts(rows)
        row = self._contract_row(code)
        if ok and row is not None and self._has_contract_costs(row):
            self.contract_detail.setText(describe_contract(row))
        else:
            self.contract_detail.setText(f"已选 {code}，但保证金或手续费这次没查到。")

    @wrap_slot
    def write_contract_to_universe(self) -> None:
        """把选中合约的每手数量、最小变动、保证金、手续费写入品种表。"""
        from src.risk.universe_table import resolve_universe_path, sync_ctp_contract_to_universe
        from src.utils.config_loader import load_config

        code = self._selected_contract_code()
        if not code:
            warn(self, "写入品种表", "请先查询并点中一行合约。")
            return
        row = self._contract_row(code)
        if row is None:
            warn(self, "写入品种表", "表格里还没有这一行。请先点「查询」，再点中合约。")
            return
        if not self._has_contract_costs(row):
            warn(self, "写入品种表", "这一行还没查到保证金和手续费。请再点一次该行，等下面出现说明后再写入。")
            return
        fields, note = ctp_row_to_universe_costs(row, 0.0)
        if not fields.get("symbol"):
            warn(self, "写入品种表", note)
            return
        if not confirm(
            self,
            "写入品种表",
            note
            + "\n\n会写入 config/品种与合约.xlsx。"
            "不改「启用」「交易时段」「清仓时刻」。"
            "同品种其它月份的保证金和手续费也会改成一样。"
            "请先关掉正在打开的 Excel。\n\n确定写入？",
        ):
            return
        cfg = load_config()
        path = resolve_universe_path(cfg, root=self.workspace.root)
        try:
            sync_ctp_contract_to_universe(path, fields)
        except PermissionError:
            error(self, "写不进去", "品种表正在被 Excel 打开。请先关掉 Excel 再点一次。")
            return
        except Exception as exc:  # noqa: BLE001
            error(self, "写入失败", str(exc))
            return
        self.context.emit_log(f"已写入品种表 {path.name}：{note}")
        QMessageBox.information(
            self,
            "已写入",
            f"{note}\n\n品种表已更新。正在挂机的手数要下次启动常驻才按新保证金算。",
        )

    # ---------- 撤单 ----------
    @wrap_slot
    def cancel_selected(self) -> None:
        trader = self._trader()
        if trader is None:
            warn(self, "无法撤单", "常驻未启动，没有可用的柜台连接。")
            return
        refs: list[str] = []
        model = self.orders.selectionModel()
        for index in (model.selectedRows() if model is not None else []):
            item = self.orders.item(index.row(), ORDER_HEADERS.index("编号"))
            if item is not None and item.text().strip():
                refs.append(item.text().strip())
        if not refs:
            warn(self, "未选择委托", "请先在「委托」表里选中要撤销的行。")
            return
        if not confirm(self, "撤销委托", f"确定撤销 {len(refs)} 笔委托？\n{'、'.join(refs)}"):
            return
        threading.Thread(target=self._cancel_worker, args=(trader, refs), daemon=True).start()

    def _cancel_worker(self, trader: Any, refs: list[str]) -> None:
        messages: list[str] = []
        for ref in refs:
            try:
                result = trader.cancel_ref(ref)
                messages.append(f"{ref}: {result.message}")
            except Exception as exc:  # noqa: BLE001
                messages.append(f"{ref}: 撤单异常 {exc}")
        self.context.post_to_main(lambda: self._after_cancel(messages))

    def _after_cancel(self, messages: list[str]) -> None:
        text = "；".join(messages)
        self.context.emit_log(f"撤单结果：{text}", CHANNEL_ACTION)
        warn(self, "撤单结果", text)
        self._pull_counter(silent=True)

    # ---------- 账本 ----------
    @wrap_slot
    def _refresh_all(self) -> None:
        """刷新账本 + 强制柜台查询（有柜台就连同拉，没柜台只刷账本）。"""
        self.reload()
        trader = self._trader()
        if trader is not None and can_pull_from_trader(trader, self._current_id):
            self._pull_counter(silent=False)

    @wrap_slot
    def reload(self) -> None:
        root = self.workspace.root
        names = labels(root)
        if self._follow_active:
            target = resolve_choice(load_active_id(root), root)
        else:
            target = self._current_id
        self.book_combo.blockSignals(True)
        self.book_combo.clear()
        self.book_combo.addItems(names)
        if target:
            for index, label in enumerate(names):
                if resolve_choice(label, root) == target:
                    self.book_combo.setCurrentIndex(index)
                    break
        self.book_combo.blockSignals(False)
        self._load_selected()

    @wrap_slot
    def _on_book_changed(self, _index: int) -> None:
        # 用户自己下拉 = 临时查看别的账，本次停留期间不再被自动同步拉回当前账号。
        self._follow_active = False
        self._load_selected()

    def _load_selected(self) -> None:
        text = self.book_combo.currentText().strip()
        if not text:
            self._render(None)
            return
        account_id = resolve_choice(text, self.workspace.root)
        self._current_id = account_id
        try:
            book = load_named_book(self.workspace.root, account_id)
        except Exception as exc:  # noqa: BLE001 - 账本文件坏了只清空表格
            self._render(None)
            self.ledger_table.setRowCount(0)
            self.context.emit_log(f"读取账本失败：{exc}")
            return
        self._render(book)

    def _resolve_today_mark_pnl(self, book: dict[str, Any]) -> float | None:
        """
        今日盯市盈亏：柜台资金口径（平仓盈亏 + 浮盈 − 手续费，或权益相对昨结）。

        仅华泰账有快照时能算；没有快照返回 None，界面显示「—」。
        风控日亏熔断仍用这一份（含浮盈，更保守）。
        """
        if str(book.get("funding") or "") != "ctp":
            return None
        snap_raw = book.get("ctp_snapshot")
        snap = snap_raw if isinstance(snap_raw, dict) else {}
        if not snap:
            return None
        try:
            from src.account.broker_pnl import broker_day_pnl

            pnl = broker_day_pnl(snap)
            if pnl is None:
                return None
            return round(float(pnl), 2)
        except Exception:  # noqa: BLE001
            return None

    def _render(self, book: dict[str, Any] | None) -> None:
        multipliers = multiplier_map(self.context.cfg)
        if not isinstance(book, dict):
            self._metrics["balance"].setText("-")
            self._metrics["today_realized"].setText("-")
            self._metrics["today_mark"].setText("-")
            self._metrics["open"].setText("-")
            self._metrics["closed"].setText("-")
            self.positions.setRowCount(0)
            self.closes.setRowCount(0)
            self.stats_panel.set_book(
                None, self.context.cfg, root=self.context.root_dir
            )
            self.ledger_table.setRowCount(0)
            self.cashflow_table.setRowCount(0)
            return

        # 华泰账的余额以柜台动态权益为准；旧版界面也是这么显示的。
        # 只用 balance_of 会把「资金变动」的初始本金当成余额，常驻一停就退回开户时的数。
        self._metrics["balance"].setText(f"{shown_equity(book, multipliers):,.0f}")
        try:
            realized = today_realized_pnl(book, multipliers)
        except Exception:  # noqa: BLE001
            realized = 0.0
        self._metrics["today_realized"].setText(f"{realized:,.0f}")
        mark = self._resolve_today_mark_pnl(book)
        if mark is None:
            # 同花顺账没有柜台盯市；与已实现同口径，避免空一格。
            if str(book.get("funding") or "") != "ctp":
                self._metrics["today_mark"].setText(f"{realized:,.0f}")
            else:
                self._metrics["today_mark"].setText("—")
        else:
            self._metrics["today_mark"].setText(f"{mark:,.0f}")

        opens = open_position_rows(book, multipliers)
        closed = matched_closes(book, multipliers)
        # runner 正在跑 → 优先用内存快照（和运行页一致，止损价有 trail_stop）
        if self.context.running:
            try:
                snap = self.context.worker.positions_snapshot()
                if snap:
                    opens_from_snap = []
                    for symbol, pos in snap.items():
                        vol = int(pos.get("volume") or 0)
                        if vol <= 0:
                            continue
                        opens_from_snap.append(
                            {
                                "symbol": str(symbol),
                                "side": "long" if pos.get("side") in ("long", "buy", "多") else "short",
                                "volume": vol,
                                "entry_price": float(pos.get("entry_price") or 0),
                                "stop_price": float(pos.get("stop_price") or 0),
                                "opened_at": pos.get("opened_at") or "",
                            }
                        )
                    if opens_from_snap:
                        opens = opens_from_snap
            except Exception:  # noqa: BLE001 — runner 快照取不出来就用账本
                pass
        self._metrics["open"].setText(str(sum(int(row.get("volume") or 0) for row in opens)))
        self._metrics["closed"].setText(str(len(closed)))

        mismatch = self._program_mismatch_keys(opens)
        action_col = len(PROGRAM_POSITION_HEADERS) - 1
        self.positions.setRowCount(len(opens))
        for index, item in enumerate(opens):
            symbol = str(item.get("symbol") or "")
            values = [
                symbol,
                "多" if str(item.get("side") or "") == "long" else "空",
                str(item.get("volume") or 0),
                f"{float(item.get('entry_price') or 0):.2f}",
                f"{float(item.get('stop_price') or 0):.2f}",
                str(item.get("opened_at") or "")[:16],
                "",
            ]
            for col, text in enumerate(values[:-1]):
                self.positions.setItem(index, col, QTableWidgetItem(text))
            enabled = symbol_key(symbol).lower() in mismatch
            self.positions.setCellWidget(
                index,
                action_col,
                self._program_close_action_widget(symbol, item, enabled),
            )

        recent = list(reversed(closed))[:300]
        self.closes.setRowCount(len(recent))
        for index, item in enumerate(recent):
            values = [
                str(item.get("symbol") or ""),
                "多" if str(item.get("direction") or item.get("side") or "") in {"long", "多"} else "空",
                str(item.get("volume") or 0),
                f"{float(item.get('entry_price') or item.get('open_price') or 0):.2f}",
                f"{float(item.get('exit_price') or item.get('close_price') or 0):.2f}",
                f"{float(item.get('pnl') or 0):,.0f}",
                str(item.get("exit_time") or item.get("time") or "")[:16],
            ]
            for col, text in enumerate(values):
                self.closes.setItem(index, col, QTableWidgetItem(text))

        self._fill_trade_records(book, multipliers)
        self._fill_cashflows(book, multipliers)
        self.stats_panel.set_book(book, self.context.cfg, root=self.context.root_dir)

    def _fill_trade_records(
        self, book: dict[str, Any], multipliers: dict[str, float]
    ) -> None:
        """逐笔交易记录：平仓行带上先开先平配到的实际盈亏。"""
        try:
            rows = trade_records(book, multipliers)
        except Exception:  # noqa: BLE001 - 配对失败只清空这一页，不影响其他标签
            rows = []
        self.ledger_table.setRowCount(len(rows))
        for index, item in enumerate(rows):
            pnl = item.get("pnl")
            net = item.get("net_pnl")
            values = [
                str(item.get("time") or ""),
                str(item.get("symbol") or ""),
                str(item.get("direction") or ""),
                str(item.get("offset") or ""),
                str(item.get("volume") or 0),
                f"{float(item.get('price') or 0):,.2f}",
                f"{float(item.get('amount') or 0):,.2f}",
                f"{float(item.get('fee') or 0):,.2f}",
                f"{float(pnl):+,.2f}" if pnl is not None else "—",
                f"{float(net):+,.2f}" if net is not None else "—",
                str(item.get("note") or ""),
            ]
            for col, text in enumerate(values):
                cell = QTableWidgetItem(text)
                if col in (4, 5, 6, 7, 8, 9):
                    cell.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                if col == 2:
                    cell.setForeground(
                        QColor(
                            tokens.PNL_PROFIT
                            if text in {"买", "多"}
                            else tokens.PNL_LOSS
                        )
                    )
                if col in (8, 9) and isinstance(pnl, (int, float)):
                    value = pnl if col == 8 else net
                    cell.setForeground(
                        QColor(
                            tokens.PNL_PROFIT
                            if value is not None and value > 0
                            else (
                                tokens.PNL_LOSS
                                if value is not None and value < 0
                                else tokens.TEXT
                            )
                        )
                    )
                self.ledger_table.setItem(index, col, cell)

    def _fill_cashflows(
        self, book: dict[str, Any], multipliers: dict[str, float]
    ) -> None:
        """资金变动：出入金、结算、交易盈亏和手续费，用来看清权益为什么变。"""
        try:
            rows = cashflow_records(book, multipliers)
        except Exception:  # noqa: BLE001 - 汇总失败只清空这一页
            rows = []
        self.cashflow_table.setRowCount(len(rows))
        for index, item in enumerate(rows):
            amount = float(item.get("amount") or 0)
            values = [
                str(item.get("time") or ""),
                str(item.get("name") or ""),
                f"{amount:+,.2f}",
                str(item.get("source") or ""),
                str(item.get("note") or ""),
            ]
            for col, text in enumerate(values):
                cell = QTableWidgetItem(text)
                if col == 2:
                    cell.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                    cell.setForeground(
                        QColor(
                            tokens.PNL_PROFIT
                            if amount > 0
                            else (tokens.PNL_LOSS if amount < 0 else tokens.TEXT)
                        )
                    )
                self.cashflow_table.setItem(index, col, cell)
        self.cashflow_table.resizeRowsToContents()

    def _on_add_cash(self, kind: str) -> None:
        """手工补记一笔出入金；柜台只给资金汇总，没有逐笔转账流水。"""
        if self._current_id is None:
            warn(self, "记出入金", "先选一本账再记出入金。")
            return
        book = load_named_book(self.workspace.root, self._current_id)
        if not isinstance(book, dict):
            warn(self, "记出入金", "这本账还没有内容，先做一笔交易或开户。")
            return
        values = self._ask_cash(kind)
        if values is None:
            return
        amount, when, note = values
        try:
            add_cash(book, kind, amount, note=note, when=when)
            save_named_book(self.workspace.root, self._current_id, book)
        except Exception as exc:  # noqa: BLE001 - 写盘失败提示给用户
            error(self, "记出入金失败", str(exc))
            return
        name = "入金" if kind == "deposit" else "出金"
        self.context.emit_log(f"已补记{name} {amount:,.2f} 元", CHANNEL_ACTION)
        self._load_selected()

    def _ask_cash(self, kind: str) -> tuple[float, str, str] | None:
        dialog = QDialog(self)
        dialog.setWindowTitle("添加入金" if kind == "deposit" else "添加出金")
        form = QFormLayout(dialog)
        amount = QDoubleSpinBox()
        amount.setRange(0.01, 1_000_000_000.0)
        amount.setDecimals(2)
        amount.setValue(1000.0)
        when = QDateTimeEdit(QDateTime.currentDateTime())
        when.setCalendarPopup(True)
        when.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        note = QLineEdit()
        note.setPlaceholderText("备注（可选）")
        form.addRow("金额", amount)
        form.addRow("时间", when)
        form.addRow("备注", note)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return (
            float(amount.value()),
            when.dateTime().toString("yyyy-MM-dd HH:mm:ss"),
            note.text().strip(),
        )
