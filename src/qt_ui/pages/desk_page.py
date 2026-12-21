"""交易台：状态显示、操作账连接登录、行情订阅、5 行盘口与手工开平撤。

持仓、委托、成交、资金与合约的明细仍在「账户分析」。
若常驻已登录 CTP（仿真/真实），本页直接接管同一条连接，不再重复登录。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

from loguru import logger
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.domain import trading_account as ta
from src.qt_ui.context import AppContext
from src.qt_ui.models.catalog import symbol_combo
from src.qt_ui.theme import tokens as T
from src.qt_ui.widgets.card import Card
from src.qt_ui.widgets.dialogs import wrap_slot
from src.trader.ctp_display import (
    account_headline,
    order_matches_filter,
    remaining_volume,
)
from src.trader.ctp_gateway import CtpSettings
from src.trader.ctp_logic import (
    ctp_kind_label,
    normalize_ctp_kind,
    overlay_ctp_profile,
    symbol_key,
)
from src.trader.ctp_orders import (
    ctp_order,
    flatten_order_steps,
    prepare_live_ctp_cfg,
    prepare_self_test_cfg,
    reverse_order_steps,
)
from src.trader.ctp_symbols import ctp_instrument_id, program_symbol, symbol_key as program_symbol_key
from src.trader.ctp_trader import CtpTrader
from src.utils.config_assemble import load_runtime_config

QUOTE_ROWS = 5
QUOTE_HEADERS = ("合约", "最新", "买一", "买一量", "卖一", "卖一量", "涨停", "跌停", "行情时间")
# 可点击回填的价格列：最新 / 买一 / 卖一 / 涨停 / 跌停。
PRICE_COLUMNS = {1: "last", 2: "bid", 4: "ask", 6: "upper", 7: "lower"}
PRICE_COLUMN_NAMES = {1: "最新", 2: "买一", 4: "卖一", 6: "涨停", 7: "跌停"}
QUOTE_DEFAULTS = {1: "—", 2: "—", 3: "0", 4: "—", 5: "0", 6: "—", 7: "—", 8: "—"}

ACTION_BUTTONS: tuple[tuple[str, str], ...] = (
    ("连接登录", "_connect"),
    ("刷新持仓", "_query_positions"),
    ("刷新委托", "_query_orders"),
    ("刷新成交", "_query_trades"),
    ("买开", "_buy_open"),
    ("卖开", "_sell_open"),
    ("买平", "_buy_close"),
    ("卖平", "_sell_close"),
    ("平仓", "_flatten"),
    ("反手", "_reverse"),
    ("撤选中委托", "_cancel_selected"),
    ("全撤未成交", "_cancel_all"),
    ("暂停报单", "_pause"),
    ("恢复报单", "_resume"),
    ("错误合约", "_block_symbol"),
    ("错误价位", "_block_tick"),
    ("超过手数", "_block_lots"),
)


def watch_seed(cfg: dict[str, Any]) -> list[str]:
    """盘口清单：当前交易合约排第一，后面跟策略腿里的合约，去重保序。

    策略腿改了合约名并保存后，交易台下次打开会按这份新名单重填，不再沿用打开程序时的旧代码。
    """
    trade = cfg.get("trade") or {}
    strategy = cfg.get("strategy") or {}
    first = str(trade.get("symbol") or "").strip()
    items = [first] if first else []
    items.extend(str(item).strip() for item in (strategy.get("symbols") or []) if str(item).strip())
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        shown = program_symbol(item) or item
        key = symbol_key(shown)
        if key and key not in seen:
            seen.add(key)
            # 盘口写程序用的四位代码。策略腿里若填了柜台的三位，这里补成四位。
            result.append(shown)
    return result or ["fu2701"]


class DeskPage(QWidget):
    """旧版交易台上半区在 Qt 的完整实现。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self.trader: CtpTrader | None = None
        self.md: Any = None

        self._attached_resident = False
        self._busy = False
        self._last_said = ""
        self._followed_symbols: tuple[str, ...] = ()
        self._quote_sig: list[tuple[str, ...] | None] = [None] * QUOTE_ROWS
        self._suppress_quote = False
        self._watch = watch_seed(context.cfg)
        # 供运行页在启动常驻前检查：本页自己登的柜台不能和常驻同时挂着。
        context.desk_session_closer = self._drop_session
        self._action_buttons: dict[str, QPushButton] = {}

        self._build_ui()
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._tick)

    # ---------- 界面 ----------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)
        root.addWidget(self._build_status_card())
        root.addWidget(self._build_quote_card())
        root.addWidget(self._build_action_card())
        root.addStretch(1)
        scroll.setWidget(content)
        outer.addWidget(scroll)

    def _build_status_card(self) -> Card:
        card = Card("交易台状态", "连接柜台或启动常驻后，这里显示账号、资金与报撤计数。")
        self.hint = QLabel("常驻未启动：先连接登录或启动常驻。")
        self.hint.setObjectName("CardNote")
        self.hint.setWordWrap(True)
        card.body().addWidget(self.hint)

        self.account_line = QLabel("还没登录")
        self.account_line.setWordWrap(True)
        card.body().addWidget(self.account_line)

        self.money_line = QLabel("资金还没查到。")
        self.money_line.setStyleSheet("font-weight: 600;")
        self.money_line.setWordWrap(True)
        card.body().addWidget(self.money_line)

        self.limit_line = QLabel("")
        self.limit_line.setObjectName("CardNote")
        self.limit_line.setWordWrap(True)
        card.body().addWidget(self.limit_line)

        self.count_line = QLabel("今日报单 0 笔，撤单 0 笔（笔数不是手数）")
        card.body().addWidget(self.count_line)

        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumBlockCount(300)
        self.log_box.setMaximumHeight(96)
        self.log_box.setPlaceholderText("交易台动作回显")
        card.body().addWidget(self.log_box)
        return card

    def _build_quote_card(self) -> Card:
        card = Card(
            "连接登录与行情",
            "操作账可选仿真/真实/程序自测；常驻已在跑 CTP 时自动接管，不再重复登录。",
        )
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(QLabel("操作账"))
        self.kind_combo = QComboBox()
        self.kind_combo.addItems([ctp_kind_label("sim"), ctp_kind_label("live"), ta.SELF_TEST_LABEL])
        self.kind_combo.currentIndexChanged.connect(self._on_kind_change)
        top.addWidget(self.kind_combo)
        note = QLabel("程序自测只在本机柜台成交；仿真/真实走同一套下单。换账后请再点「连接登录」。")
        note.setObjectName("CardNote")
        note.setWordWrap(True)
        top.addWidget(note, 1)
        card.body().addLayout(top)

        form = QHBoxLayout()
        form.setSpacing(8)
        form.addWidget(QLabel("合约"))
        self.symbol_edit = symbol_combo(
            self._watch[0] if self._watch else "",
            self.context.cfg,
            extra=list(self._watch or []),
            placeholder="如 rb2601",
        )
        self.symbol_edit.setMinimumWidth(110)
        form.addWidget(self.symbol_edit)
        form.addWidget(QLabel("价格"))
        self.price_edit = QLineEdit()
        self.price_edit.setMinimumWidth(90)
        self.price_edit.setPlaceholderText("点盘口回填")
        form.addWidget(self.price_edit)
        form.addWidget(QLabel("手数"))
        self.volume_spin = QSpinBox()
        self.volume_spin.setRange(1, 1000)
        self.volume_spin.setValue(1)
        form.addWidget(self.volume_spin)
        form.addWidget(QLabel("止损价"))
        self.stop_price_edit = QLineEdit()
        self.stop_price_edit.setMinimumWidth(90)
        self.stop_price_edit.setPlaceholderText("留空=不挂条件止损单")
        form.addWidget(self.stop_price_edit)
        form.addWidget(QLabel("价格方式"))
        self.price_mode = QComboBox()
        self.price_mode.addItems(["手动", "对手价", "最新价"])
        form.addWidget(self.price_mode)
        self.sub_btn = QPushButton("订阅行情")
        self.sub_btn.setObjectName("Ghost")
        self.sub_btn.clicked.connect(self._resub)
        form.addWidget(self.sub_btn)
        self.diag_btn = QPushButton("订阅诊断")
        self.diag_btn.setObjectName("Ghost")
        self.diag_btn.clicked.connect(self._sub_diagnose)
        form.addWidget(self.diag_btn)
        form.addStretch(1)
        card.body().addLayout(form)

        self.quote_table = QTableWidget(QUOTE_ROWS, len(QUOTE_HEADERS))
        self.quote_table.setHorizontalHeaderLabels(list(QUOTE_HEADERS))
        self.quote_table.verticalHeader().setVisible(False)
        self.quote_table.setAlternatingRowColors(True)
        self.quote_table.setSelectionMode(QTableWidget.NoSelection)
        self.quote_table.setEditTriggers(
            QTableWidget.DoubleClicked | QTableWidget.SelectedClicked | QTableWidget.EditKeyPressed
        )
        self.quote_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.quote_table.setMinimumHeight(200)
        self.quote_table.setMaximumHeight(220)
        self._fill_quote_shell()
        self.quote_table.itemChanged.connect(self._on_quote_item_changed)
        self.quote_table.cellClicked.connect(self._on_quote_cell_clicked)
        card.body().addWidget(self.quote_table)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.quote_hint = QLabel("点蓝色的最新/买一/卖一/涨停/跌停，会把这一行的合约和价格填进上面的框。")
        self.quote_hint.setObjectName("CardNote")
        self.quote_hint.setWordWrap(True)
        bottom.addWidget(self.quote_hint, 1)
        self.local_time = QLabel("—")
        self.local_time.setObjectName("Mono")
        bottom.addWidget(self.local_time)
        card.body().addLayout(bottom)

        self.watch_line = QLabel("")
        self.watch_line.setObjectName("CardNote")
        self.watch_line.setWordWrap(True)
        card.body().addWidget(self.watch_line)
        self._paint_watch_line()
        return card

    def _fill_quote_shell(self) -> None:
        self._suppress_quote = True
        try:
            for row in range(QUOTE_ROWS):
                for col, _title in enumerate(QUOTE_HEADERS):
                    item = QTableWidgetItem("")
                    if col == 0:
                        item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsEditable | Qt.ItemIsSelectable)
                        if row < len(self._watch):
                            item.setText(self._watch[row])
                    else:
                        item.setFlags(Qt.ItemIsEnabled)
                        item.setText(QUOTE_DEFAULTS.get(col, ""))
                        if col in PRICE_COLUMNS:
                            item.setForeground(QBrush(QColor(T.ACCENT)))
                            item.setToolTip("点击把这一行的合约和价格填进上方")
                    self.quote_table.setItem(row, col, item)
        finally:
            self._suppress_quote = False

    def _build_action_card(self) -> Card:
        card = Card(
            "操作",
            "买开/卖开/买平/卖平/平仓/反手与旧版一致：点击即按当前合约、价格、手数发单。",
        )
        pick = QHBoxLayout()
        pick.setSpacing(8)
        pick.addWidget(QLabel("撤单选择"))
        self.order_combo = QComboBox()
        self.order_combo.setMinimumWidth(260)
        pick.addWidget(self.order_combo)
        pick.addStretch(1)
        card.body().addLayout(pick)

        grid = QGridLayout()
        grid.setSpacing(6)
        for index, (text, slot) in enumerate(ACTION_BUTTONS):
            button = QPushButton(text)
            if text in {"撤选中委托", "全撤未成交"}:
                button.setObjectName("Danger")
            button.clicked.connect(getattr(self, slot))
            grid.addWidget(button, index // 5, index % 5)
            self._action_buttons[text] = button
            if text == "连接登录":
                self.connect_btn = button
        card.body().addLayout(grid)
        return card

    # ---------- 定时刷新 / 页面生命周期 ----------
    def on_show(self) -> None:
        # 策略腿页切走时会先保存。这里再读一遍配置，把改过的合约名填进盘口。
        changed = self._sync_watch_from_cfg()
        self._try_attach_resident()
        self._refresh_hint()
        self._paint_status()
        self._refresh_quote()
        self.local_time.setText(time.strftime("%H:%M:%S"))
        self._timer.start()
        if changed:
            self._resub_if_ready()

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        self._timer.stop()
        super().hideEvent(event)

    @wrap_slot
    def _tick(self) -> None:
        self._check_attached()
        # 常驻在后台启动/登录：等它拿到连接后自动接管，不必让用户再点「连接登录」。
        if not self._attached_resident and self.context.running:
            self._try_attach_resident()
        self._paint_status()
        self._refresh_quote()
        self.local_time.setText(time.strftime("%H:%M:%S"))

    def _check_attached(self) -> None:
        """常驻停止后自动解除接管，不去 shutdown 常驻那条连接。"""
        if not self._attached_resident:
            return
        if self._resident_trader() is self.trader:
            return
        self._attached_resident = False
        self.trader = None
        self.kind_combo.setEnabled(True)
        self.account_line.setText("常驻已停止，柜台连接已断开。")
        self.money_line.setText("资金还没查到。")
        self._refresh_hint()

    def _refresh_hint(self) -> None:
        if self.trader is None:
            if self.context.running:
                self.hint.setText("常驻正在启动或登录柜台，完成后会自动接入。")
            else:
                self.hint.setText("常驻未启动：先连接登录或启动常驻。")
            return
        if self._attached_resident:
            self.hint.setText("已接入常驻柜台，不再重复登录；在这里下单会真发到柜台。")
        else:
            self.hint.setText("已连接柜台，可手工开平撤；持仓/委托/成交明细在「账户分析」。")

    # ---------- 线程 ----------
    def _say(self, text: str) -> None:
        message = str(text or "")
        if not message or message == self._last_said:
            return
        self._last_said = message
        logger.info("交易台：{}", message)
        if threading.current_thread() is threading.main_thread():
            self._append_log(message)
        else:
            self.context.post_to_main(lambda: self._append_log(message))

    def _append_log(self, text: str) -> None:
        self.log_box.appendPlainText(text)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for button in self._action_buttons.values():
            button.setEnabled(not busy)

    def _run_bg(self, waiting: str, work: Callable[[], None]) -> None:
        if self._busy:
            self._say("上一步还没结束，请等日志出现结果。")
            return
        self._set_busy(True)
        self._say(waiting)

        def job() -> None:
            try:
                work()
            except Exception as exc:  # noqa: BLE001 - 柜台异常只回显，不让界面崩
                logger.exception("交易台后台任务失败")
                self.context.post_to_main(lambda message=str(exc): self._say(f"出错了：{message}"))
            finally:
                self.context.post_to_main(lambda: self._set_busy(False))
                self.context.post_to_main(self._paint_status)

        threading.Thread(target=job, name="qt-ctp-desk", daemon=True).start()

    # ---------- 操作账与连接 ----------
    def _selected_kind(self) -> str:
        return normalize_ctp_kind(self.kind_combo.currentText())

    def _selected_self_test(self) -> bool:
        return str(self.kind_combo.currentText()).strip() == ta.SELF_TEST_LABEL

    def _selected_mode(self) -> str:
        return "self_test" if self._selected_self_test() else self._selected_kind()

    @staticmethod
    def _settings_mode(trader: CtpTrader) -> str:
        if trader.settings.is_self_test:
            return "self_test"
        return normalize_ctp_kind(trader.settings.account_kind)

    @staticmethod
    def _mode_label(mode: str) -> str:
        return ta.SELF_TEST_LABEL if mode == "self_test" else ctp_kind_label(mode)

    def _trader_label(self, trader: CtpTrader) -> str:
        return self._mode_label(self._settings_mode(trader))

    def _drop_session(self) -> str:
        """换账号时先关掉本页自己的连接；接管常驻的连接不能关。

        返回空字符串表示已断开；非空是暂时断不了（后台还在等柜台回报），
        调用方（运行页启动常驻前）应放弃启动。
        """
        if self._busy:
            return "交易台还在等柜台回应，请等窗口出现结果后再启动常驻。"
        if self.md is not None:
            try:
                self.md.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("关闭行情连接失败: {}", exc)
            self.md = None
        if self._attached_resident:
            self.trader = None
            self._attached_resident = False
            self.kind_combo.setEnabled(True)
            self.context.desk_session = None
            return ""
        if self.trader is not None:
            try:
                self.trader.shutdown()
            except Exception as exc:  # noqa: BLE001
                logger.warning("关闭交易台柜台连接失败: {}", exc)
            self.trader = None
        self.context.desk_session = None
        self.kind_combo.setEnabled(True)
        return ""

    @wrap_slot
    def _on_kind_change(self, _index: int) -> None:
        if self._attached_resident:
            self._say("正在看常驻柜台，不能在这里换操作账。要换请先停止常驻。")
            if self.trader is not None:
                self.kind_combo.setCurrentText(self._trader_label(self.trader))
            return
        mode = self._selected_mode()
        if self.trader is not None and self._settings_mode(self.trader) != mode:
            self._drop_session()
            self.account_line.setText("已换操作账，请重新点「连接登录」")
            self._say(f"已改成{self._mode_label(mode)}。换账后必须重新登录。")

    def _ensure(self) -> CtpTrader | None:
        if self._attached_resident and self.trader is not None:
            return self.trader
        if self.context.running:
            # 常驻在跑：交易台只接入它那条连接，绝不另建第二条交易连接。
            # 下面的动作按钮都会走这里，所以即使常驻还没登录完，也只提示等待。
            self._try_attach_resident()
            if self._attached_resident and self.trader is not None:
                return self.trader
            self._say("常驻正在登录柜台，完成后交易台会自动接入。")
            return None
        mode = self._selected_mode()
        if self.trader is not None:
            if self._settings_mode(self.trader) == mode:
                return self.trader
            self._drop_session()
        cfg = load_runtime_config()
        if mode == "self_test":
            from src.account.session import resolve_session

            session = resolve_session(self.context.root_dir, cfg, account_id=ta.SELF_TEST_ACCOUNT_ID)
            if session is None or session.account_id != ta.SELF_TEST_ACCOUNT_ID:
                self._say("账号页里没有内置的「程序自测仿真柜台」。请重启程序让账号注册表自检补齐。")
                return None
            cfg = prepare_self_test_cfg(cfg)
        else:
            kind = mode
            cfg = prepare_live_ctp_cfg(cfg, kind)
            ctp = (cfg.get("trade") or {}).get("ctp") or {}
            preview = overlay_ctp_profile(ctp, kind, account=cfg.get("account"))
            if kind == "live" and not str(preview.get("td_front") or "").strip():
                self._say("真实账号还缺交易前置。请到配置页在「档案交易前置」里填实盘地址。")
                return None
            if kind == "live" and not str(preview.get("user_id") or "").strip():
                self._say("真实账号还缺资金账号。请到「账号」页填「资金账号」。")
                return None
        self.trader = CtpTrader(cfg)
        # 只登记、不登录：运行页据此拦住「交易台登着 + 启动常驻」的双登录。
        self.context.desk_session = self.trader
        return self.trader

    def _need_login(self) -> CtpTrader | None:
        trader = self._ensure()
        if trader is None:
            return None
        if not trader.gateway.session.ready:
            self._say("请先点「连接登录」。")
            return None
        return trader

    # ---------- 常驻接管 ----------
    def _resident_trader(self) -> CtpTrader | None:
        if not self.context.running:
            return None
        bot = getattr(self.context.worker, "bot", None)
        trader = getattr(bot, "trader", None)
        return trader if isinstance(trader, CtpTrader) else None

    def _try_attach_resident(self) -> None:
        if self._attached_resident:
            current = self._resident_trader()
            if current is self.trader:
                return
            # 常驻换了一条连接（例如重启）：先放开旧引用，再接管新的。
            self._attached_resident = False
            self.trader = None
            self.kind_combo.setEnabled(True)
        trader = self._resident_trader()
        if trader is None:
            return
        if self.trader is not None and self.trader is not trader:
            if self._drop_session():
                # 本页还在等柜台回报，先别换引用，否则旧连接会留成第二条登录。
                return
        self.trader = trader
        self._attached_resident = True
        # 接管的是常驻那条连接，本页不再持有独立会话。
        self.context.desk_session = None
        self.kind_combo.setCurrentText(self._trader_label(trader))
        self.kind_combo.setEnabled(False)

        bot = getattr(self.context.worker, "bot", None)
        watch = ""
        if bot is not None:
            watch = str(getattr(bot, "default_symbol", "") or "").strip()
            if not watch:
                symbols = list(getattr(bot, "scan_symbols", None) or [])
                watch = str(symbols[0]).strip() if symbols else ""
        if watch and not self.symbol_edit.currentText().strip():
            self.symbol_edit.setCurrentText(watch)
        self._ensure_top_row()
        self._say(
            "已接到常驻正在用的柜台，不再重新登录。资金、持仓、委托、成交跟这一条连接。"
            "这里点买开卖开也会真下单，请小心。"
        )
        session = getattr(getattr(trader, "gateway", None), "session", None)
        if session is not None and bool(getattr(session, "ready", False)):
            self._paint_logged_in_header(trader, attached=True)
            self._sync_attached_desk(trader)
            return
        self.hint.setText("常驻正在登录柜台，登录完成后会自动填表。")
        self.symbol_edit.setEnabled(True)
        QTimer.singleShot(400, lambda: self._wait_resident_ready(0))

    def _wait_resident_ready(self, tries: int) -> None:
        if not self._attached_resident:
            return
        trader = self.trader
        session = getattr(getattr(trader, "gateway", None), "session", None) if trader else None
        if trader is not None and session is not None and bool(getattr(session, "ready", False)):
            self._paint_logged_in_header(trader, attached=True)
            self._sync_attached_desk(trader)
            return
        if tries >= 40:
            self._say("常驻还没登录完成。等顶栏变成「CTP 已连接」后再点「刷新持仓」。")
            return
        QTimer.singleShot(400, lambda: self._wait_resident_ready(tries + 1))

    def _paint_logged_in_header(self, trader: CtpTrader, *, attached: bool) -> None:
        prefix = "正在看常驻 · " if attached else ""
        warn_count = trader.settings.order_count_warn
        lots = trader.settings.max_order_volume
        self_test = trader.settings.is_self_test
        mode = ta.SELF_TEST_LABEL if self_test else ctp_kind_label(trader.settings.account_kind)
        self.account_line.setText(
            f"{prefix}已登录{mode} {trader.settings.user_id}  "
            f"AppID {trader.settings.app_id}  前置 {trader.settings.td_front}"
        )
        extra = "关掉页面不断线。" if attached else "挂单留给你手撤（测撤单用）；常驻挂机仍会超时自动撤。"
        self.limit_line.setText(
            f"本机单笔最多 {lots} 手（超过会拦住，不是柜台上限）。"
            f"报单/撤单到 {warn_count} 笔只提醒、不拦单。"
            f"最小变动价位 {trader.settings.price_tick}。{extra}"
        )
        self._refresh_hint()
        self._paint_status()

    def _sync_attached_desk(self, trader: CtpTrader) -> None:
        counted = len(getattr(getattr(trader.gateway, "table", None), "orders", {}) or {})
        trader.gateway.activity.sync_from_broker_count(counted)
        self._ensure_top_row()
        symbol = self.symbol_edit.currentText().strip()
        symbols = self._watch_symbols()

        def work() -> None:
            self._load_price_band(trader, symbol)
            time.sleep(0.4)
            self._show_positions(trader)
            time.sleep(0.4)
            self._show_orders(trader)
            time.sleep(0.4)
            self._show_trades(trader)
            self._open_market(trader, symbols, symbol)
            self.context.post_to_main(lambda: self._paint_logged_in_header(trader, attached=True))

        self._run_bg("正在同步常驻柜台的资金、持仓和委托。", work)

    def _ensure_counter(self) -> None:
        """自测登录前确认柜台在跑；没有就启动独立进程。"""
        from src.qt_ui.widgets.sim_counter import counter_for

        counter_for(self.context).start()

    def _connect(self) -> None:
        if self._attached_resident and self.trader is not None:
            if self.trader.gateway.session.ready:
                self._say("已经在看常驻柜台，不用再登录。正在刷新持仓和委托。")
                self._sync_attached_desk(self.trader)
                return
            self._say("常驻还在登录，请稍等。")
            return
        resident = self._resident_trader()
        if resident is not None:
            self._try_attach_resident()
            return
        if self.context.running:
            self._say("常驻正在启动或登录柜台。要单独登录，请先到「运行」页停止常驻。")
            return
        trader = self._ensure()
        if trader is None:
            return
        self._ensure_top_row()
        symbol = self.symbol_edit.currentText().strip()
        symbols = self._watch_symbols()
        self._say(f"准备用{self._mode_label(self._settings_mode(trader))}登录 {trader.settings.user_id}")

        def work() -> None:
            if trader.settings.is_self_test:
                try:
                    self._ensure_counter()
                except Exception as exc:  # noqa: BLE001 - 柜台起不来要显示真实原因
                    self._say(f"本机仿真柜台没起来：{exc}")
                    return
            ok, message = trader.connect()
            self._say(("连接成功：" if ok else "连接失败：") + message)
            if not ok:
                return
            self.context.post_to_main(lambda: self._paint_logged_in_header(trader, attached=False))
            time.sleep(1.1)
            self._load_price_band(trader, symbol)
            time.sleep(1.1)
            self._show_positions(trader)
            time.sleep(1.1)
            self._show_orders(trader)
            time.sleep(1.1)
            self._show_trades(trader)
            self._open_market(trader, symbols, symbol)

        self._run_bg("正在连接柜台，请稍等。窗口不会卡住。", work)

    # ---------- 行情 ----------
    def _open_market(self, trader: CtpTrader, symbols: list[str], symbol: str) -> None:
        if trader.settings.is_self_test:
            # 自测只替换最底层柜台通信；盘口也来自该进程，不加载真实 CTP 行情客户端。
            self.md = None
            self._say("程序自测盘口来自本机仿真柜台，不连接 CTP 行情前置。")
            self._load_price_band(trader, symbol)
            return
        from src.trader.ctp_md import CtpMdClient

        if self.md is None:
            self.md = CtpMdClient(trader.settings)
        ok, message = self.md.start()
        self._say(message)
        if not ok:
            return
        self._follow_symbols_list(trader, symbols)

    @wrap_slot
    def _resub(self) -> None:
        trader = self._need_login()
        if trader is None:
            return
        self._ensure_top_row()
        symbol = self.symbol_edit.currentText().strip()
        symbols = self._watch_symbols()

        def work() -> None:
            self._follow_symbols_list(trader, symbols)
            self._load_price_band(trader, symbol)

        self._run_bg("正在订阅行情。", work)

    @wrap_slot
    def _sub_diagnose(self) -> None:
        """逐合约报柜台应答：有没有被接受、多久没来行情。"""
        if self.md is None:
            self._say("还没有行情连接。请先连接登录，再点订阅行情。")
            return
        symbols = self._watch_symbols()
        if not symbols:
            self._say("盘口和上方合约都是空的，没有可诊断的订阅。")
            return
        status = dict(getattr(self.md, "sub_status", {}) or {})
        lines = [f"订阅诊断（{len(symbols)} 个合约）："]
        for symbol in symbols:
            shown = program_symbol(symbol) or symbol
            wire = ctp_instrument_id(symbol)
            label = shown if shown.upper() == wire.upper() else f"{shown}（柜台 {wire}）"
            state = status.get(program_symbol_key(symbol))
            if state is None:
                lines.append(f"{label}：柜台还没回应")
                continue
            ok, message = state
            if not ok:
                lines.append(f"{label}：被拒绝，{message or '柜台没有说明原因'}")
                continue
            stale = float(self.md.stale_seconds_for(symbol))
            age = "还没收到行情" if stale >= 9999 else f"{stale:.0f} 秒前有行情"
            lines.append(f"{label}：已接受，{age}")
        self._say("\n".join(lines))

    def _watch_symbols(self) -> list[str]:
        symbols: list[str] = []
        seen: set[str] = set()
        for row in range(QUOTE_ROWS):
            text = self._row_symbol(row)
            key = symbol_key(text)
            if text and key and key not in seen:
                seen.add(key)
                symbols.append(text)
        top = self.symbol_edit.currentText().strip()
        if top and symbol_key(top) not in seen:
            symbols.append(top)
        return symbols

    def _ensure_top_row(self) -> bool:
        top = self.symbol_edit.currentText().strip()
        if not top:
            return False
        key = symbol_key(top)
        for row in range(QUOTE_ROWS):
            if symbol_key(self._row_symbol(row)) == key:
                return True
        for row in range(QUOTE_ROWS):
            if not self._row_symbol(row):
                self._set_row_symbol(row, top)
                return True
        self._say(f"5 行盘口都填了合约，{top} 仍会订阅，但没有单独一行；先清空一行再加。")
        return False

    def _follow_symbols_list(self, trader: CtpTrader, symbols: list[str]) -> None:
        if self.md is None or not symbols:
            return
        key = tuple(symbol_key(symbol) for symbol in symbols)
        if key == self._followed_symbols:
            return
        ok, message = self.md.subscribe_many(symbols)
        if ok:
            self._followed_symbols = key
        self._say(message if ok else ("订阅失败：" + message))

    def _load_price_band(self, trader: CtpTrader, symbol: str = "") -> None:
        name = (symbol or "fu2701").strip()
        ok, text = trader.gateway.query_price_band(name)
        if not ok:
            self._say(text)
            return
        band = dict(getattr(trader.gateway, "_instrument", {}) or {})
        if not str(band.get("symbol") or "").strip():
            band["symbol"] = name
        md = self.md
        if md is not None:
            # 柜台快照用来补涨跌停；缺卖一时不要把实时盘口擦掉。
            md.apply_tick(band, replace_empty=False)
            latest_for = getattr(md, "latest_for", None)
            snapshot = latest_for(name) if callable(latest_for) else md.latest
            if snapshot:
                self._show_quote_soon(snapshot)
                return
        self._show_quote_soon(band)

    def _show_quote_soon(self, row: dict[str, Any]) -> None:
        copied = dict(row)
        self.context.post_to_main(lambda: self._show_quote(copied))

    def _refresh_quote(self) -> None:
        md = self.md
        if md is None:
            return
        latest_for = getattr(md, "latest_for", None)
        for row in range(QUOTE_ROWS):
            symbol = self._row_symbol(row)
            if not symbol:
                continue
            quote = latest_for(symbol) if callable(latest_for) else getattr(md, "latest", None)
            if quote:
                self._show_quote(quote)

    def _show_quote(self, row: dict[str, Any]) -> None:
        from src.trader.ctp_md import describe_quote

        view = describe_quote(row)
        index = self._quote_index(str(view.get("symbol") or ""))
        if index < 0:
            return
        signature = (
            str(view.get("symbol") or ""),
            str(view.get("last_text") or "—"),
            str(view.get("bid_text") or "—"),
            str(view.get("ask_text") or "—"),
            str(view.get("upper_text") or "—"),
            str(view.get("lower_text") or "—"),
            str(view.get("time_text") or "—"),
            str(view.get("bid_vol_text") or "0"),
            str(view.get("ask_vol_text") or "0"),
        )
        if signature == self._quote_sig[index]:
            return
        self._quote_sig[index] = signature
        values = {1: signature[1], 2: signature[2], 4: signature[3], 6: signature[4], 7: signature[5], 8: signature[6]}
        values[3] = signature[7]
        values[5] = signature[8]
        for col, text in values.items():
            self._set_quote_cell(index, col, text)
        self.local_time.setText(time.strftime("%H:%M:%S"))
        if signature[3] == "—":
            self.quote_hint.setText("卖一是横线=这一行盘口暂时没人挂卖。卖开请点买一填价（对手价），不要等卖一。")
        else:
            self.quote_hint.setText("点蓝色的最新/买一/卖一/涨停/跌停，会把这一行的合约和价格填进上面的框。")

    def _sync_watch_from_cfg(self) -> bool:
        """按最新策略腿重填盘口合约。没变化就不动，避免把正在跳的价格擦掉。"""
        new = watch_seed(self.context.cfg)
        old = list(self._watch)
        old_keys = [symbol_key(item) for item in old]
        new_keys = [symbol_key(item) for item in new]
        row_keys = [symbol_key(self._row_symbol(row)) for row in range(QUOTE_ROWS)]
        seeded = row_keys[: len(old_keys)] == old_keys and not any(row_keys[len(old_keys) :])
        if new_keys == old_keys and seeded:
            return False
        self._watch = list(new)
        for row in range(QUOTE_ROWS):
            want = new[row] if row < len(new) else ""
            # 只改还停在旧名单上的格子。用户另手填的合约留着。
            current = self._row_symbol(row)
            current_key = symbol_key(current)
            if seeded or current_key in old_keys or not current_key:
                if current_key != symbol_key(want):
                    self._set_row_symbol(row, want)
        self._paint_watch_line()
        current = self.symbol_edit.currentText().strip()
        current_key = symbol_key(current)
        if current_key in old_keys and current_key not in set(new_keys):
            for index, item in enumerate(old):
                if symbol_key(item) == current_key and index < len(new):
                    self.symbol_edit.setCurrentText(new[index])
                    break
        return True

    def _resub_if_ready(self) -> None:
        """盘口合约变了且行情已经连上时，按新合约再订一次。"""
        trader = self.trader
        session = getattr(getattr(trader, "gateway", None), "session", None) if trader else None
        if self.md is None or session is None or not bool(getattr(session, "ready", False)):
            return
        symbols = self._watch_symbols()
        symbol = self.symbol_edit.currentText().strip()

        def work() -> None:
            self._follow_symbols_list(trader, symbols)
            self._load_price_band(trader, symbol)

        self._run_bg("策略腿合约已变，正在重新订阅行情。", work)

    def _paint_watch_line(self) -> None:
        shown = min(len(self._watch), QUOTE_ROWS)
        line = f"盘口 {shown} 行来自策略腿里的合约（当前交易合约排第一）。"
        if len(self._watch) > QUOTE_ROWS:
            line += (
                f"配置关注共 {len(self._watch)} 个，其余 {len(self._watch) - QUOTE_ROWS} 个未订阅；"
                "需要看时先清空一行，再在上方切换；当前合约仍会订阅，但不会多占一行。"
            )
        self.watch_line.setText(line)

    # ---------- 盘口单元格 ----------
    def _row_symbol(self, row: int) -> str:
        item = self.quote_table.item(row, 0)
        return item.text().strip() if item is not None else ""

    def _quote_index(self, symbol: str) -> int:
        key = symbol_key(symbol)
        if not key:
            return -1
        for row in range(QUOTE_ROWS):
            if symbol_key(self._row_symbol(row)) == key:
                return row
        return -1

    def _set_quote_cell(self, row: int, col: int, text: str) -> None:
        item = self.quote_table.item(row, col)
        if item is not None and item.text() != text:
            item.setText(text)

    def _set_row_symbol(self, row: int, symbol: str) -> None:
        self._suppress_quote = True
        try:
            item = self.quote_table.item(row, 0)
            if item is not None:
                item.setText(symbol)
        finally:
            self._suppress_quote = False
        self._clear_quote_row(row)

    def _clear_quote_row(self, row: int) -> None:
        self._quote_sig[row] = None
        for col, default in QUOTE_DEFAULTS.items():
            self._set_quote_cell(row, col, default)

    def _on_quote_item_changed(self, item: QTableWidgetItem) -> None:
        if self._suppress_quote or item.column() != 0:
            return
        self._clear_quote_row(item.row())

    @wrap_slot
    def _on_quote_cell_clicked(self, row: int, col: int) -> None:
        if col not in PRICE_COLUMNS:
            return
        symbol = self._row_symbol(row)
        item = self.quote_table.item(row, col)
        text = item.text().strip() if item is not None else ""
        name = PRICE_COLUMN_NAMES.get(col, "价格")
        if text and text != "—":
            if symbol:
                self.symbol_edit.setCurrentText(symbol)
            self.price_edit.setText(text)
            self.price_mode.setCurrentText("手动")
            self._say(f"已切到 {symbol or '当前合约'}，并把{name} {text} 填进价格框。")
            return
        missing = {
            4: "这一行现在没有卖一。盘口没人挂卖单。卖开请点买一；买开才用卖一。",
            2: "这一行现在没有买一。盘口没人挂买单。买开请点卖一。",
            6: "这一行现在没有涨停价。请先订阅行情。",
            7: "这一行现在没有跌停价。请先订阅行情。",
        }
        self._say(missing.get(col, "这一行现在没有最新价。请先订阅行情。"))

    # ---------- 状态行 ----------
    def _paint_status(self) -> None:
        trader = self.trader
        if trader is None:
            return
        gateway = getattr(trader, "gateway", None)
        if gateway is None:
            return
        self.money_line.setText(account_headline(getattr(gateway, "account", None)))
        activity = getattr(gateway, "activity", None)
        orders = int(getattr(activity, "orders", 0) or 0)
        cancels = int(getattr(activity, "cancels", 0) or 0)
        line = f"今日报单 {orders} 笔，撤单 {cancels} 笔（笔数不是手数）"
        note = activity.describe() if hasattr(activity, "describe") else ""
        if "阈值" in note:
            line += "  " + note.split("。", 1)[-1]
        self.count_line.setText(line)
        self._paint_order_combo(gateway)

    def _paint_order_combo(self, gateway: Any) -> None:
        orders = list((getattr(getattr(gateway, "table", None), "orders", {}) or {}).values())
        working = [order for order in orders if order_matches_filter(order, "可撤")]
        working.sort(key=lambda order: str(getattr(order, "order_ref", "") or ""))
        labels: list[str] = []
        refs: list[str] = []
        for order in working:
            ref = str(getattr(order, "order_ref", "") or "").strip()
            if not ref:
                continue
            price = float(getattr(order, "price", 0) or 0)
            refs.append(ref)
            labels.append(f"{ref} {symbol_key(str(getattr(order, 'symbol', '') or ''))} {price:g} 剩{remaining_volume(order)}")
        current_labels = [self.order_combo.itemText(i) for i in range(self.order_combo.count())]
        if labels == current_labels:
            return
        current = self.order_combo.currentData()
        self.order_combo.blockSignals(True)
        self.order_combo.clear()
        for label, ref in zip(labels, refs, strict=False):
            self.order_combo.addItem(label, ref)
        if current:
            index = self.order_combo.findData(current)
            if index >= 0:
                self.order_combo.setCurrentIndex(index)
        self.order_combo.blockSignals(False)

    # ---------- 按钮动作 ----------
    def _query_positions(self) -> None:
        trader = self._need_login()
        if trader is None:
            return
        self._run_bg("正在查询持仓和资金。", lambda: self._show_positions(trader))

    def _show_positions(self, trader: CtpTrader) -> None:
        ok, text = trader.fetch_account_snapshot()
        self._say(text if ok else ("查询失败：" + text))

    def _query_orders(self) -> None:
        trader = self._need_login()
        if trader is None:
            return
        self._run_bg("正在查询委托。", lambda: self._show_orders(trader))

    def _show_orders(self, trader: CtpTrader) -> None:
        ok, text = trader.fetch_working_orders()
        self._say(text if ok else ("查询失败：" + text))

    def _query_trades(self) -> None:
        trader = self._need_login()
        if trader is None:
            return
        self._run_bg("正在查询成交。", lambda: self._show_trades(trader))

    def _show_trades(self, trader: CtpTrader) -> None:
        ok, text = trader.fetch_trades()
        self._say(text if ok else ("查询失败：" + text))

    def _buy_open(self) -> None:
        self._send("buy_open")

    def _sell_open(self) -> None:
        self._send("sell_open")

    def _buy_close(self) -> None:
        self._send("close", position_side="short")

    def _sell_close(self) -> None:
        self._send("close", position_side="long")

    def _flatten(self) -> None:
        trader = self._need_login()
        if trader is None:
            return
        name = symbol_key(self.symbol_edit.currentText().strip())
        view = trader.gateway.positions.get(name)
        steps = flatten_order_steps(view)
        if not steps:
            self._say("这个合约没有持仓，不能点平仓。")
            return
        self._place_chain(steps)

    def _reverse(self) -> None:
        trader = self._need_login()
        if trader is None:
            return
        name = symbol_key(self.symbol_edit.currentText().strip())
        view = trader.gateway.positions.get(name)
        error, steps = reverse_order_steps(view)
        if error:
            self._say(error)
            return
        self._place_chain(steps)

    def _send(self, side: str, position_side: str | None = None) -> None:
        self._place_chain([{"side": side, "position_side": position_side}])

    def _block_symbol(self) -> None:
        self.symbol_edit.setCurrentText("XXXX")
        if not self.price_edit.text().strip():
            self.price_edit.setText("1")
        self._say("将用错误合约报单，应被本机拦住，不会发到柜台。")
        self._send("buy_open")

    def _block_tick(self) -> None:
        trader = self._ensure()
        tick = float(trader.settings.price_tick) if trader is not None else 1.0
        try:
            price = float(self.price_edit.text().strip() or "0")
        except ValueError:
            price = 0.0
        bad = price + tick / 2 if tick > 0 else price + 0.5
        self.price_edit.setText(str(bad))
        self._say("将用错误价位报单，应被本机拦住，不会发到柜台。")
        self._send("buy_open")

    def _block_lots(self) -> None:
        trader = self._ensure()
        limit = int(trader.settings.max_order_volume) if trader is not None else 2
        self.volume_spin.setValue(min(limit + 1, self.volume_spin.maximum()))
        if not self.price_edit.text().strip():
            self.price_edit.setText("1")
        self._say(f"将用 {limit + 1} 手报单，超过本机单笔 {limit} 手，应被拦住。")
        self._send("buy_open")

    def _pause(self) -> None:
        trader = self._ensure()
        if trader is None:
            return
        trader.gateway.trading_paused = True
        if self._attached_resident:
            self.context.worker.set_orders_paused(True)
        self._say("已暂停开新仓，平仓仍可发。")

    def _resume(self) -> None:
        trader = self._ensure()
        if trader is None:
            return
        trader.gateway.trading_paused = False
        if self._attached_resident:
            self.context.worker.set_orders_paused(False)
        self._say("已恢复报单。")

    def _cancel_selected(self) -> None:
        trader = self._need_login()
        if trader is None:
            return
        ref = self.order_combo.currentData()
        if not ref:
            self._say("委托下拉里没有可撤的委托。请先点「刷新委托」。")
            return

        def work() -> None:
            result = trader.cancel_ref(str(ref))
            self._say(result.message if result.ok else ("撤单失败：" + result.message))
            note = trader.gateway.activity.describe()
            if "阈值" in note:
                self._say(note)

        self._run_bg(f"正在撤销编号 {ref}。", work)

    def _cancel_all(self) -> None:
        trader = self._need_login()
        if trader is None:
            return

        def work() -> None:
            result = trader.cancel_all_working()
            self._say(result.message)
            note = trader.gateway.activity.describe()
            if "阈值" in note:
                self._say(note)

        self._run_bg("正在撤销全部未成交委托。", work)

    # ---------- 报单 ----------
    def _current_order_limit(self, trader: CtpTrader) -> int:
        """配置页可能在登录后改过；按当前配置再压一次，避免继续用旧上限。"""
        try:
            cfg = load_runtime_config(apply_universe=False)
            if trader.settings.is_self_test:
                from src.account.session import resolve_session

                resolve_session(self.context.root_dir, cfg, account_id=ta.SELF_TEST_ACCOUNT_ID)
                cfg = prepare_self_test_cfg(cfg)
            else:
                cfg = prepare_live_ctp_cfg(cfg, normalize_ctp_kind(trader.settings.account_kind))
            fresh = CtpSettings.from_cfg(cfg)
        except Exception:  # noqa: BLE001 - 读不到配置就沿用登录时的上限
            return int(trader.settings.max_order_volume)
        if fresh.account_id != trader.settings.account_id:
            return int(trader.settings.max_order_volume)
        return int(fresh.max_order_volume)

    def _quote_prices(self, symbol: str) -> dict[str, str]:
        """在主线程读盘口，供后台报单取价。"""
        row = self._quote_index(symbol)
        if row < 0:
            return {}
        result: dict[str, str] = {}
        for col, key in PRICE_COLUMNS.items():
            item = self.quote_table.item(row, col)
            result[key] = item.text().strip() if item is not None else ""
        return result

    @staticmethod
    def _resolve_price(
        mode: str,
        price_text: str,
        quotes: dict[str, str],
        side: str,
        position_side: str | None,
    ) -> tuple[float | None, str]:
        if mode == "手动":
            text = str(price_text or "").strip()
        elif mode == "最新价":
            text = str(quotes.get("last") or "")
        elif side == "buy_open" or (side == "close" and position_side == "short"):
            text = str(quotes.get("ask") or "")
        else:
            text = str(quotes.get("bid") or "")
        if not text or text == "—":
            return None, text
        try:
            return float(text), text
        except ValueError:
            return None, text

    def _place_chain(self, steps: list[dict[str, Any]]) -> None:
        """按顺序发几笔限价单；前一笔失败就停下，避免平仓失败又开反向。"""
        trader = self._ensure()
        if trader is None:
            return
        self._ensure_top_row()
        followed = self._watch_symbols()
        symbol = self.symbol_edit.currentText().strip()
        quotes = self._quote_prices(symbol)
        mode = self.price_mode.currentText()
        price_text = self.price_edit.text()
        volume = int(self.volume_spin.value())
        # 止损价：留空或 ≤0 不挂条件止损单；只对开仓生效
        stop_price_text = self.stop_price_edit.text().strip()
        try:
            stop_price = float(stop_price_text) if stop_price_text else 0.0
        except ValueError:
            stop_price = 0.0
        labels = {"buy_open": "买开", "sell_open": "卖开", "close": "平仓"}

        def work() -> None:
            self._follow_symbols_list(trader, followed)
            for index, step in enumerate(steps):
                side = str(step.get("side") or "")
                position_side = step.get("position_side")
                price, chosen = self._resolve_price(mode, price_text, quotes, side, position_side)
                if price is None:
                    self._say("还没有报价，请先订阅行情，或改回手动填价格。")
                    return
                if chosen and chosen != price_text:
                    self.context.post_to_main(lambda text=chosen: self.price_edit.setText(text))
                try:
                    lots = int(step["volume"]) if step.get("volume") is not None else volume
                except (TypeError, ValueError, KeyError):
                    self._say("价格和手数要填数字。点买一或卖一可以把价格填进来。")
                    return
                # 止损价只对开仓（买开/卖开）传递，平仓忽略
                open_side = side in {"buy_open", "sell_open"}
                request = ctp_order(
                    symbol,
                    side,  # type: ignore[arg-type]
                    lots,
                    price,
                    position_side=position_side,
                    stop_price=float(stop_price) if (open_side and stop_price > 0) else None,
                    remark="交易台手工",
                )
                result = trader.place_order(request, max_volume=self._current_order_limit(trader))
                self._say(f"{labels.get(side, side)}：{result.message}")
                note = trader.gateway.activity.describe()
                if "阈值" in note:
                    self._say(note)
                if not result.ok:
                    if index + 1 < len(steps):
                        self._say("这一笔没有成功，后面的反手开仓没有发。")
                    return

        self._run_bg("正在把这笔单发给柜台。", work)
