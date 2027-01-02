"""测试工具 · 仿真柜台：启停本机柜台、报单场景、行情与柜台明细。

柜台是独立本机进程；本页只做进程管理、查看原始状态和推送行情，不参与报单状态迁移。
离开页面只停界面刷新和跟随天勤；柜台进程保留，退出主程序时只回收本程序启动的进程。
"""

from __future__ import annotations

import threading
from typing import Any

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.theme import tokens
from src.qt_ui.widgets.card import Card
from src.qt_ui.widgets.dialogs import wrap_slot
from src.trader.ctp_logic import direction_cn, offset_cn
from src.trader.sim_counter import SCENARIO_LABELS, request_once
from src.qt_ui.widgets.sim_counter import counter_for

# 柜台自己不登录天勤（同账号会顶掉挂机/实盘的行情连接），
# 由打开本页的程序进程拉 TQ 实时盘口再推给柜台。
FOLLOW_INTERVAL_SEC = 2.0

ORDER_HEADERS = ["编号", "合约", "方向/开平", "价格", "手数/成交", "状态", "说明"]
TRADE_HEADERS = ["时间", "合约", "方向/开平", "价格", "手数", "成交编号"]
POSITION_HEADERS = ["合约", "方向", "今仓", "昨仓", "保证金"]
QUOTE_HEADERS = ["合约", "最新", "买一", "卖一", "涨停", "跌停"]
EVENT_HEADERS = ["时间", "类型", "说明"]

ORDER_STATUS = {
    "0": "全部成交",
    "1": "部分成交",
    "2": "部分成交(未挂)",
    "3": "已报",
    "4": "未报",
    "5": "已撤",
    "rejected": "拒单",
}
POSITION_SIDE = {"2": "多", "3": "空"}


class SimCounterPage(QWidget):
    """测试工具下的仿真柜台页；后台请求只通过 AppContext 回主线程。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self.controller = counter_for(context)
        self._released = False
        self._refreshing = False
        self._action_busy = False
        self._syncing_scenario = False
        self._follow_guard = False
        self._follow_pending = False
        self._follow_desired = False
        self._follower_stop: threading.Event | None = None
        self._follower_thread: threading.Thread | None = None
        self._follow_provider: Any = None
        self._instrument_symbols: set[str] = set()
        self._signature: Any = None
        self._build_ui()
        self._setup_page_state()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.setInterval(1000)

    def _setup_page_state(self) -> None:
        """记住手填的合约与行情；报单场景和跟随开关是柜台进程状态，不在这里存。"""
        from src.qt_ui.page_state import PageState

        self._page_state = PageState(self.context, "sim_counter")
        self._page_state.bind("symbol", self.symbol_edit)
        self._page_state.bind("last", self.last_edit)
        self._page_state.bind("bid", self.bid_edit)
        self._page_state.bind("ask", self.ask_edit)
        self._page_state.restore()

    # ---------- 界面 ----------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        root.addWidget(self._build_controls())
        root.addWidget(self._build_settings())
        root.addWidget(self._build_tables(), 1)

    def _build_controls(self) -> Card:
        card = Card("柜台进程", "独立本机回环地址，随时可测，不依赖仿真账号开放时段")
        row = QHBoxLayout()
        row.setSpacing(8)
        self.start_btn = QPushButton("启动 / 检测")
        self.start_btn.setObjectName("Primary")
        self.start_btn.clicked.connect(self.start)
        row.addWidget(self.start_btn)
        self.stop_btn = QPushButton("停止柜台")
        self.stop_btn.setObjectName("Danger")
        self.stop_btn.clicked.connect(self.stop)
        row.addWidget(self.stop_btn)
        self.refresh_btn = QPushButton("刷新状态")
        self.refresh_btn.setObjectName("Ghost")
        self.refresh_btn.clicked.connect(self.refresh)
        row.addWidget(self.refresh_btn)
        self.status_label = QLabel(f"正在检测 {self.controller.host}:{self.controller.port}…")
        self.status_label.setObjectName("Mono")
        row.addWidget(self.status_label, 1)
        card.body().addLayout(row)

        self.account_label = QLabel("交易台连接时会自动启动柜台；也可以点「启动 / 检测」。")
        self.account_label.setWordWrap(True)
        card.body().addWidget(self.account_label)

        self.message_label = QLabel("")
        self.message_label.setWordWrap(True)
        self.message_label.setStyleSheet(f"color: {tokens.WARN};")
        card.body().addWidget(self.message_label)

        self.hint_label = QLabel("")
        self.hint_label.setObjectName("CardNote")
        self.hint_label.setWordWrap(True)
        card.body().addWidget(self.hint_label)
        return card

    def _build_settings(self) -> Card:
        card = Card("报单场景与行情", "无回报/断线用于暴露等待与恢复问题；拒单用于检查是否显示真实阻断原因")
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)

        grid.addWidget(QLabel("后续报单场景"), 0, 0)
        self.scenario_combo = QComboBox()
        self.scenario_combo.addItems(list(SCENARIO_LABELS.values()))
        self.scenario_combo.setMinimumWidth(210)
        self.scenario_combo.currentTextChanged.connect(self._on_scenario_changed)
        grid.addWidget(self.scenario_combo, 0, 1, 1, 3)
        grid.addWidget(
            QLabel("场景只影响后续报单；已挂委托保持原状态。"), 0, 4, 1, 3
        )

        for column, (label, attr, width) in enumerate(
            (
                ("合约", "symbol_edit", 110),
                ("最新", "last_edit", 90),
                ("买一", "bid_edit", 90),
                ("卖一", "ask_edit", 90),
            )
        ):
            grid.addWidget(QLabel(label), 1, column * 2)
            edit = QLineEdit()
            edit.setMaximumWidth(width)
            setattr(self, attr, edit)
            grid.addWidget(edit, 1, column * 2 + 1)
        self.symbol_edit.setText("fu2701")
        self.last_edit.setText("2500")
        self.bid_edit.setText("2499")
        self.ask_edit.setText("2501")
        self.quote_btn = QPushButton("设置行情 / 加入合约")
        self.quote_btn.setObjectName("Primary")
        self.quote_btn.clicked.connect(self._set_quote)
        grid.addWidget(self.quote_btn, 1, 8)

        self.follow_check = QCheckBox("跟随天勤价格")
        self.follow_check.toggled.connect(self._toggle_follow)
        grid.addWidget(self.follow_check, 2, 0, 1, 2)
        self.follow_status = QLabel("关闭")
        self.follow_status.setObjectName("CardNote")
        grid.addWidget(self.follow_status, 2, 2, 1, 7)
        grid.setColumnStretch(9, 1)

        card.body().addLayout(grid)
        return card

    def _build_tables(self) -> QTabWidget:
        tabs = QTabWidget()
        self.orders_table = self._table(ORDER_HEADERS)
        tabs.addTab(self.orders_table, "委托")
        self.trades_table = self._table(TRADE_HEADERS)
        tabs.addTab(self.trades_table, "成交")

        holding = QWidget()
        holding_layout = QVBoxLayout(holding)
        holding_layout.setContentsMargins(8, 8, 8, 8)
        holding_layout.setSpacing(6)
        position_title = QLabel("持仓")
        position_title.setObjectName("CardTitle")
        holding_layout.addWidget(position_title)
        self.positions_table = self._table(POSITION_HEADERS)
        holding_layout.addWidget(self.positions_table, 1)
        quote_title = QLabel("合约行情")
        quote_title.setObjectName("CardTitle")
        holding_layout.addWidget(quote_title)
        self.quotes_table = self._table(QUOTE_HEADERS)
        holding_layout.addWidget(self.quotes_table, 1)
        tabs.addTab(holding, "持仓 / 行情")

        self.events_table = self._table(EVENT_HEADERS)
        tabs.addTab(self.events_table, "柜台事件（含错误）")
        return tabs

    @staticmethod
    def _table(headers: list[str]) -> QTableWidget:
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.setAlternatingRowColors(True)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        return table

    # ---------- 生命周期 ----------
    def on_show(self) -> None:
        self._timer.start()
        self.refresh()
        self._drive_follower(self._follow_desired)

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        self._timer.stop()
        self._stop_follower()
        super().hideEvent(event)

    def shutdown(self) -> None:
        """主程序关窗：停界面定时器和拉价线程；柜台进程由主窗口统一回收。"""
        self._released = True
        self._timer.stop()
        self._stop_follower()

    # ---------- 后台请求 ----------
    def _async(self, work: Any, done: Any) -> None:
        def job() -> None:
            try:
                result, error = work(), None
            except Exception as exc:  # noqa: BLE001 - 柜台请求错误要显示在页面上
                result, error = None, exc
            self.context.post_to_main(lambda: done(result, error))

        threading.Thread(target=job, daemon=True, name="qt-sim-counter").start()

    # ---------- 刷新 ----------
    def refresh(self) -> None:
        if self._released or self._refreshing:
            return
        self._refreshing = True

        def done(data: Any, error: Exception | None) -> None:
            self._refreshing = False
            if self._released:
                return
            if error is not None:
                if self._follow_desired:
                    self.follow_status.setText("柜台未运行")
                self._follow_desired = False
                self._stop_follower()
                self.status_label.setText(f"未运行 · {self.controller.host}:{self.controller.port}")
                self.account_label.setText("交易台连接时会自动启动柜台；也可以点「启动 / 检测」。")
                # 自动刷新只写提示，不覆盖「启动 / 检测」留下的真实错误。
                self.hint_label.setText(str(error))
            else:
                self._paint(data)

        self._async(self.controller.status, done)

    def _paint(self, data: dict[str, Any]) -> None:
        self.hint_label.setText("")
        account = data.get("account") or {}
        self.status_label.setText(
            f"运行中 · {data.get('host')}:{data.get('port')} · 交易连接 {data.get('connections', 0)}"
        )
        self.account_label.setText(
            f"权益 {float(account.get('balance') or 0):,.2f} · "
            f"可用 {float(account.get('available') or 0):,.2f} · "
            f"保证金 {float(account.get('margin') or 0):,.2f} · "
            f"当前场景 {data.get('scenario_label')}"
        )
        label = str(data.get("scenario_label") or "")
        if label and self.scenario_combo.currentText() != label:
            self._syncing_scenario = True
            self.scenario_combo.setCurrentText(label)
            self._syncing_scenario = False
        self._paint_follow(data)
        self._render(data)

    def _render(self, data: dict[str, Any]) -> None:
        orders = data.get("orders") or []
        trades = data.get("trades") or []
        positions = data.get("positions") or []
        instruments = data.get("instruments") or []
        events = data.get("events") or []
        self._instrument_symbols = {str(row.get("symbol") or "") for row in instruments}
        signature = repr((orders, trades, positions, instruments, events))
        if signature == self._signature:
            return
        self._signature = signature

        self._fill_orders(orders[-200:])
        self._fill_trades(trades[-200:])
        self._fill_positions(positions)
        self._fill_quotes(instruments)
        self._fill_events(events[-200:])

    def _fill_orders(self, rows: list[dict[str, Any]]) -> None:
        rows = list(reversed(rows))
        self.orders_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            status = str(row.get("status_code") or "")
            values = [
                str(row.get("order_ref") or ""),
                str(row.get("symbol") or ""),
                f"{direction_cn(str(row.get('direction') or ''))}/{offset_cn(str(row.get('offset') or ''))}",
                f"{float(row.get('price') or 0):g}",
                f"{int(row.get('volume') or 0)}/{int(row.get('filled') or 0)}",
                ORDER_STATUS.get(status, status),
                str(row.get("message") or ""),
            ]
            self._set_row(self.orders_table, index, values)

    def _fill_trades(self, rows: list[dict[str, Any]]) -> None:
        rows = list(reversed(rows))
        self.trades_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            values = [
                str(row.get("trade_time") or row.get("time") or ""),
                str(row.get("symbol") or ""),
                f"{direction_cn(str(row.get('direction') or ''))}/{offset_cn(str(row.get('offset') or ''))}",
                f"{float(row.get('price') or 0):g}",
                str(int(row.get("volume") or 0)),
                str(row.get("trade_id") or ""),
            ]
            self._set_row(self.trades_table, index, values)

    def _fill_positions(self, rows: list[dict[str, Any]]) -> None:
        self.positions_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            side = str(row.get("direction") or "")
            values = [
                str(row.get("symbol") or ""),
                POSITION_SIDE.get(side, side),
                str(int(row.get("today") or 0)),
                str(int(row.get("yesterday") or 0)),
                f"{float(row.get('use_margin') or 0):,.2f}",
            ]
            self._set_row(self.positions_table, index, values)

    def _fill_quotes(self, rows: list[dict[str, Any]]) -> None:
        rows = sorted(rows, key=lambda item: str(item.get("symbol")))
        self.quotes_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            values = [
                str(row.get("symbol") or ""),
                f"{float(row.get('last') or 0):g}",
                f"{float(row.get('bid') or 0):g}",
                f"{float(row.get('ask') or 0):g}",
                f"{float(row.get('upper') or 0):g}",
                f"{float(row.get('lower') or 0):g}",
            ]
            self._set_row(self.quotes_table, index, values)

    def _fill_events(self, rows: list[dict[str, Any]]) -> None:
        rows = list(reversed(rows))
        self.events_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            values = [
                str(row.get("ts") or ""),
                str(row.get("kind") or ""),
                str(row.get("message") or ""),
            ]
            self._set_row(self.events_table, index, values)

    @staticmethod
    def _set_row(table: QTableWidget, index: int, values: list[str]) -> None:
        for column, text in enumerate(values):
            table.setItem(index, column, QTableWidgetItem(text))

    # ---------- 开关同步 ----------
    def _paint_follow(self, data: dict[str, Any]) -> None:
        """柜台里的跟随开关同步到界面；刚点开关、请求还没回来时不覆盖。"""
        if self._follow_pending:
            return
        enabled = bool(data.get("follow_tq"))
        self._set_follow_checked(enabled)
        self._drive_follower(enabled)
        if not enabled:
            self.follow_status.setText("关闭")
            return
        updated = str(data.get("follow_updated") or "")
        self.follow_status.setText(
            f"已开启 · 最近跟随 {updated}" if updated else "已开启 · 正在拉天勤价格…"
        )

    def _set_follow_checked(self, enabled: bool) -> None:
        self._follow_guard = True
        self.follow_check.setChecked(bool(enabled))
        self._follow_guard = False

    # ---------- 动作 ----------
    @wrap_slot
    def start(self) -> None:
        if self._action_busy:
            return
        self._action_busy = True
        self.message_label.setText("正在启动或检测已有实例…")

        def done(data: Any, error: Exception | None) -> None:
            self._action_busy = False
            if self._released:
                return
            if error is not None:
                self.message_label.setText(str(error))
                return
            self.hint_label.setText("")
            self._paint(data)
            self.message_label.setText("柜台已就绪；已有实例会直接复用，不会重复启动。")

        self._async(self.controller.start, done)

    def stop(self) -> None:
        if self._action_busy:
            return
        self._action_busy = True

        def done(_data: Any, error: Exception | None) -> None:
            self._action_busy = False
            if self._released:
                return
            if error is None:
                self.hint_label.setText("")
            self.message_label.setText(
                "柜台已停止；账本文件保留，下次启动可恢复。" if error is None else str(error)
            )
            self.refresh()

        self._async(self.controller.stop, done)

    def _on_scenario_changed(self, label: str) -> None:
        if self._syncing_scenario:
            return
        key = next((name for name, text in SCENARIO_LABELS.items() if text == label), "")
        if not key:
            return

        def work() -> Any:
            return request_once(
                "set_scenario",
                {"scenario": key},
                host=self.controller.host,
                port=self.controller.port,
                timeout=1.0,
            )

        def done(_data: Any, error: Exception | None) -> None:
            if self._released:
                return
            self.message_label.setText(f"后续报单场景：{label}" if error is None else str(error))

        self._async(work, done)

    def _set_quote(self) -> None:
        payload = {
            "symbol": self.symbol_edit.text().strip(),
            "last": self.last_edit.text().strip(),
            "bid": self.bid_edit.text().strip(),
            "ask": self.ask_edit.text().strip(),
        }

        def work() -> Any:
            return request_once(
                "set_quote",
                payload,
                host=self.controller.host,
                port=self.controller.port,
                timeout=1.0,
            )

        def done(data: Any, error: Exception | None) -> None:
            if self._released:
                return
            if error is not None:
                self.message_label.setText(str(error))
                return
            self.message_label.setText(
                f"已设置 {data['symbol']} 最新价 {data['last']}；交易台轮询会读到新盘口。"
            )
            self.refresh()

        self._async(work, done)

    def _toggle_follow(self, checked: bool) -> None:
        if self._follow_guard or self._action_busy:
            return
        enabled = bool(checked)
        self._follow_pending = True
        self.follow_status.setText("正在开启…" if enabled else "正在关闭…")

        def work() -> Any:
            return request_once(
                "set_follow_tq",
                {"enabled": enabled},
                host=self.controller.host,
                port=self.controller.port,
                timeout=1.0,
            )

        def done(data: Any, error: Exception | None) -> None:
            self._follow_pending = False
            if self._released:
                return
            actual = (not enabled) if error is not None else bool((data or {}).get("follow_tq"))
            self._set_follow_checked(actual)
            self._drive_follower(actual)
            if error is not None:
                self.follow_status.setText("关闭")
                self.message_label.setText(f"切换跟随天勤失败：{error}")
                return
            self.follow_status.setText("已开启 · 正在拉天勤价格…" if actual else "关闭")
            self.message_label.setText(
                "已开启跟随天勤：本程序每 2 秒拉一次天勤实时盘口（最新/买一/卖一/买卖量），推给柜台刷新。"
                if actual
                else "已关闭跟随天勤。"
            )
            self.refresh()

        self._async(work, done)

    # ---------- 跟随天勤 ----------
    def _drive_follower(self, enabled: bool) -> None:
        self._follow_desired = bool(enabled)
        if enabled and not self._released:
            self._ensure_follower()
        else:
            self._stop_follower()

    def _ensure_follower(self) -> None:
        thread = self._follower_thread
        if thread is not None and thread.is_alive():
            return
        stop = threading.Event()
        self._follower_stop = stop
        self._follower_thread = threading.Thread(
            target=self._follow_loop,
            args=(stop,),
            daemon=True,
            name="qt-sim-counter-follow",
        )
        self._follower_thread.start()

    def _stop_follower(self) -> None:
        stop = self._follower_stop
        if stop is not None:
            stop.set()
        self._follower_stop = None
        self._follower_thread = None

    def _follow_loop(self, stop: threading.Event) -> None:
        while not stop.wait(FOLLOW_INTERVAL_SEC):
            if not self._follow_desired or self._released:
                continue
            try:
                self._push_follow_quotes()
            except Exception:  # noqa: BLE001 - 行情拉不到不能把页面带崩
                continue

    def _push_follow_quotes(self) -> None:
        """推天勤实时一档：最新、买一、卖一和买卖一量。"""
        targets = self._follow_targets()
        if not targets:
            return
        from src.data.tq_source import fetch_quotes

        user, password = self._follow_tq_credentials()
        quotes = fetch_quotes(targets, user=user, password=password)
        for symbol, quote in quotes.items():
            last = float(quote.get("last") or 0)
            if last <= 0:
                continue
            tick = self._follow_price_tick(symbol)
            # 天勤没给买一/卖一（比如刚开盘）时，退回最新价加减一跳。
            bid = float(quote.get("bid") or 0) or max(tick, last - tick)
            ask = float(quote.get("ask") or 0) or last + tick
            request_once(
                "set_quote",
                {
                    "symbol": symbol,
                    "last": last,
                    "bid": bid,
                    "ask": ask,
                    "bid_volume": float(quote.get("bid_volume") or 0),
                    "ask_volume": float(quote.get("ask_volume") or 0),
                    "quiet": True,
                },
                host=self.controller.host,
                port=self.controller.port,
                timeout=0.5,
            )

    def _follow_targets(self) -> list[str]:
        """关注列表里、柜台已经有的合约。柜台没有的不自动建，免得凭空多出合约。"""
        known = {name.lower() for name in self._instrument_symbols}
        return [name for name in self._watch_symbols() if name.strip().lower() in known]

    def _watch_symbols(self) -> list[str]:
        box = (self.context.cfg or {}).get("strategy") or {}
        symbols = box.get("symbols") if isinstance(box, dict) else None
        return [str(item).strip() for item in (symbols or []) if str(item).strip()]

    def _follow_tq_credentials(self) -> tuple[str, str]:
        """复用 KlineProvider 那套账号解析（配置 → 环境变量 → 本地密钥），不重复写一份。"""
        provider = self._follow_provider
        if provider is None:
            from src.data import KlineProvider

            provider = KlineProvider(self.context.cfg or {})
            self._follow_provider = provider
        return str(getattr(provider, "tq_user", "")), str(getattr(provider, "tq_password", ""))

    def _follow_price_tick(self, symbol: str) -> float:
        from src.domain.contracts import build_contracts

        row = build_contracts(self.context.cfg or {}).get(str(symbol or "").strip().lower()) or {}
        try:
            tick = float(row.get("price_tick") or 0)
        except (TypeError, ValueError):
            tick = 0.0
        return tick if tick > 0 else 0.01
