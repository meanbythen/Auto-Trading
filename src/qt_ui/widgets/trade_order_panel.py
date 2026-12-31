"""K线图页的交易操作面板。

只复用常驻或交易台已经建立的柜台连接，不在这里另开连接或配置账号；
按当前图表合约发手工限价单，支持开平、反手、撤单以及持仓/委托刷新。
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from loguru import logger
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from src.domain import trading_account as ta
from src.trader.ctp_display import account_headline, order_matches_filter, remaining_volume
from src.trader.ctp_logic import ctp_kind_label, normalize_ctp_kind, symbol_key
from src.trader.ctp_orders import ctp_order, flatten_order_steps, reverse_order_steps
from src.trader.manual_orders import fresh_order_limit, resolve_manual_price

BUY_COLOR = "#E5484D"
SELL_COLOR = "#2ECC8A"


class TradeOrderPanel(QWidget):
    """当前图表合约的手工交易操作面板。"""

    connect_requested = Signal()
    kind_changed = Signal()

    def __init__(self, context: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._symbol = ""
        self._quote: dict[str, Any] | None = None
        self._quote_stale = 9999.0
        self._trader: Any = None
        self._source = ""
        self._ready = False
        self._busy = False
        self._page_busy = False
        self._alive = True
        self._last_said = ""
        self._buttons: list[QPushButton] = []
        self._build_ui()
        self._update_connection_ui()

    # ---------- 界面 ----------
    def _build_ui(self) -> None:
        """横向交易台布局：左账户状态、中下单表单与按钮、右限额与回显。"""
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        # 左列：柜台连接、资金、当前合约持仓
        left_host = QWidget()
        left_host.setMinimumWidth(205)
        left_host.setMaximumWidth(235)
        left = QVBoxLayout(left_host)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(6)

        conn_row = QHBoxLayout()
        conn_row.setSpacing(6)
        conn_row.addWidget(QLabel("操作账"))
        self.kind_combo = QComboBox()
        self.kind_combo.addItems(
            [ctp_kind_label("sim"), ctp_kind_label("live"), ta.SELF_TEST_LABEL]
        )
        self.kind_combo.currentIndexChanged.connect(lambda _index: self.kind_changed.emit())
        conn_row.addWidget(self.kind_combo, 1)
        self.connect_btn = QPushButton("连接登录")
        self.connect_btn.clicked.connect(self.connect_requested.emit)
        conn_row.addWidget(self.connect_btn)
        left.addLayout(conn_row)
        self._action_buttons: dict[str, QPushButton] = {"连接登录": self.connect_btn}

        self.conn_label = QLabel("未连接柜台")
        self.conn_label.setObjectName("CardNote")
        self.conn_label.setWordWrap(True)
        left.addWidget(self.conn_label)

        self.money_label = QLabel("")
        self.money_label.setObjectName("CardNote")
        self.money_label.setWordWrap(True)
        left.addWidget(self.money_label)

        self.position_label = QLabel("当前合约持仓：—")
        self.position_label.setObjectName("CardNote")
        self.position_label.setWordWrap(True)
        left.addWidget(self.position_label)
        left.addStretch(1)
        root.addWidget(left_host, 0)

        # 中列：下单表单与可撤委托
        mid_host = QWidget()
        mid_host.setMinimumWidth(320)
        mid = QVBoxLayout(mid_host)
        mid.setContentsMargins(0, 0, 0, 0)
        mid.setSpacing(6)

        top = QGridLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setHorizontalSpacing(6)
        top.setVerticalSpacing(4)
        self.symbol_label = QLabel("—")
        self.symbol_label.setStyleSheet("font-weight: 600;")
        top.addWidget(QLabel("合约"), 0, 0)
        top.addWidget(self.symbol_label, 0, 1, 1, 3)

        top.addWidget(QLabel("价格方式"), 1, 0)
        self.price_mode = QComboBox()
        self.price_mode.addItems(["对手价", "最新价", "手动"])
        top.addWidget(self.price_mode, 1, 1)
        top.addWidget(QLabel("价格"), 1, 2)
        self.price_edit = QLineEdit()
        self.price_edit.setPlaceholderText("对手价自动取；也可点盘口")
        top.addWidget(self.price_edit, 1, 3)

        top.addWidget(QLabel("手数"), 2, 0)
        self.volume_spin = QSpinBox()
        self.volume_spin.setRange(1, 1000)
        self.volume_spin.setValue(1)
        top.addWidget(self.volume_spin, 2, 1)
        top.addWidget(QLabel("止损价"), 2, 2)
        self.stop_price_edit = QLineEdit()
        self.stop_price_edit.setPlaceholderText("留空=不挂条件止损")
        top.addWidget(self.stop_price_edit, 2, 3)
        top.setColumnStretch(1, 1)
        top.setColumnStretch(3, 2)
        mid.addLayout(top)

        self.order_combo = QComboBox()
        self.order_combo.setToolTip("当前柜台里可撤的未成交委托；选中后点「撤选中」")
        mid.addWidget(self.order_combo)
        mid.addStretch(1)
        root.addWidget(mid_host, 1)

        # 按钮列：4 列 × 4 行，适合宽屏交易台
        buttons_host = QWidget()
        buttons_host.setMinimumWidth(382)
        buttons_host.setMaximumWidth(400)
        buttons_layout = QVBoxLayout(buttons_host)
        buttons_layout.setContentsMargins(0, 0, 0, 0)
        buttons = QGridLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setHorizontalSpacing(6)
        buttons.setVerticalSpacing(6)
        specs = (
            ("买开", lambda: self._submit("buy_open"), BUY_COLOR),
            ("卖开", lambda: self._submit("sell_open"), SELL_COLOR),
            ("反手", self._reverse, None),
            ("平仓", self._flatten, None),
            ("买平", lambda: self._submit("buy_close"), BUY_COLOR),
            ("卖平", lambda: self._submit("sell_close"), SELL_COLOR),
            ("刷新持仓", self._refresh_positions, None),
            ("刷新委托", self._refresh_orders, None),
            ("刷新成交", self._refresh_trades, None),
            ("撤选中委托", self._cancel_selected, None),
            ("全撤未成交", self._cancel_all, None),
            ("暂停报单", self._pause, None),
            ("恢复报单", self._resume, None),
            ("错误合约", self._block_symbol, None),
            ("错误价位", self._block_tick, None),
            ("超过手数", self._block_lots, None),
        )
        for index, (text, slot, color) in enumerate(specs):
            button = QPushButton(text)
            button.setMinimumHeight(30)
            if color is not None:
                button.setStyleSheet(f"color: {color}; font-weight: 600;")
            if text in {"撤选中委托", "全撤未成交"}:
                button.setObjectName("Danger")
            button.clicked.connect(slot)
            buttons.addWidget(button, index // 4, index % 4)
            self._buttons.append(button)
            self._action_buttons[text] = button
        for column in range(4):
            buttons.setColumnStretch(column, 1)
        buttons_layout.addLayout(buttons)
        buttons_layout.addStretch(1)
        root.addWidget(buttons_host, 0)

        # 右列：今日限额、报单统计与操作回显
        right_host = QWidget()
        right_host.setMinimumWidth(150)
        right = QVBoxLayout(right_host)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(6)
        self.limit_line = QLabel("")
        self.limit_line.setObjectName("CardNote")
        self.limit_line.setWordWrap(True)
        right.addWidget(self.limit_line)
        self.count_line = QLabel("今日报单 0 笔，撤单 0 笔（笔数不是手数）")
        self.count_line.setObjectName("CardNote")
        self.count_line.setWordWrap(True)
        right.addWidget(self.count_line)
        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumBlockCount(80)
        self.log_box.setMinimumHeight(96)
        self.log_box.setPlaceholderText("交易操作回显")
        right.addWidget(self.log_box, 1)
        root.addWidget(right_host, 2)

    # ---------- 外部数据 ----------
    def position_view(self) -> Any:
        """当前已接入柜台的当前合约持仓视图；未接入或没有该合约返回 None。"""
        trader = self._trader if self._ready else None
        if trader is None:
            return None
        positions = getattr(getattr(trader, "gateway", None), "positions", {}) or {}
        if not hasattr(positions, "get"):
            return None
        return positions.get(symbol_key(self._symbol))

    def set_symbol(self, symbol: str) -> None:
        text = str(symbol or "").strip()
        if text == self._symbol:
            return
        self._symbol = text
        self._quote = None
        self._quote_stale = 9999.0
        self.price_edit.clear()
        self.symbol_label.setText(text or "—")
        self._paint_position_and_orders()

    def set_quote(self, row: dict[str, Any] | None, *, stale_seconds: float = 9999.0) -> None:
        self._quote = dict(row) if isinstance(row, dict) and row else None
        try:
            self._quote_stale = float(stale_seconds)
        except (TypeError, ValueError):
            self._quote_stale = 9999.0

    def fill_price(self, price_text: str) -> None:
        text = str(price_text or "").strip().replace(",", "")
        if not text or text == "—":
            return
        self.price_mode.setCurrentText("手动")
        self.price_edit.setText(text)

    def notify(self, text: str) -> None:
        self._say(text)

    def selected_kind(self) -> str:
        text = self.kind_combo.currentText()
        if text == ta.SELF_TEST_LABEL:
            return "sim"
        return normalize_ctp_kind(text)

    def selected_self_test(self) -> bool:
        return self.kind_combo.currentText() == ta.SELF_TEST_LABEL

    def selected_mode(self) -> str:
        if self.selected_self_test():
            return "self_test"
        return self.selected_kind()

    def set_page_busy(self, busy: bool) -> None:
        self._page_busy = busy
        self._update_buttons()

    def shutdown(self) -> None:
        self._alive = False

    # ---------- 连接解析 ----------
    @staticmethod
    def _session_ready(trader: Any) -> bool:
        gateway = getattr(trader, "gateway", None)
        session = getattr(gateway, "session", None)
        return bool(getattr(session, "ready", False))

    def _resolve_trader(self) -> tuple[Any, str, bool]:
        context = self.context
        pending: tuple[Any, str] | None = None
        if bool(getattr(context, "running", False)):
            bot = getattr(getattr(context, "worker", None), "bot", None)
            trader = getattr(bot, "trader", None)
            if trader is not None:
                if self._session_ready(trader):
                    return trader, "常驻", True
                pending = (trader, "常驻")
        own = getattr(context, "desk_session", None)
        if own is not None:
            if self._session_ready(own):
                return own, "K线图", True
            if pending is None:
                pending = (own, "K线图")
        if pending is not None:
            return pending[0], pending[1], False
        return None, "", False

    def refresh_connection(self) -> None:
        trader, source, ready = self._resolve_trader()
        changed = trader is not self._trader or source != self._source or ready != self._ready
        self._trader = trader
        self._source = source
        self._ready = ready
        if changed:
            self._update_connection_ui()
        self._paint_runtime_status()
        self._paint_position_and_orders()

    def _update_connection_ui(self) -> None:
        trader = self._trader if self._ready else None
        if trader is None:
            if self._trader is not None and self._source:
                self.conn_label.setText(f"{self._source}柜台正在登录，完成后自动接入。")
            else:
                self.conn_label.setText(
                    "未连接柜台：请先启动常驻，或在本页点「连接登录」后再下单。"
                )
        else:
            settings = getattr(trader, "settings", None)
            mode_text = ""
            if settings is not None:
                if getattr(settings, "is_self_test", False):
                    mode_text = ta.SELF_TEST_LABEL
                else:
                    mode_text = ctp_kind_label(getattr(settings, "account_kind", "sim"))
                mode_text += (
                    f" {getattr(settings, 'user_id', '')}  AppID {getattr(settings, 'app_id', '')}"
                    f"  前置 {getattr(settings, 'td_front', '')}"
                )
            extra = "已接入常驻，不再重复登录。" if self._source == "常驻" else "不再重复登录。"
            self.conn_label.setText(
                f"已接入{self._source}柜台：{mode_text}\n{extra}这里下单会真发到柜台；"
                "持仓/委托/成交明细在「账户分析」。"
            )
        self._paint_runtime_status()
        self._update_buttons()

    def _paint_runtime_status(self) -> None:
        trader = self._trader if self._ready else None
        if trader is None:
            self.money_label.setText("")
            self.money_label.setToolTip("")
            self.limit_line.setText("")
            self.count_line.setText("今日报单 0 笔，撤单 0 笔（笔数不是手数）")
            return
        gateway = getattr(trader, "gateway", None)
        account = getattr(gateway, "account", None)
        headline = account_headline(account)
        self.money_label.setText(headline)
        self.money_label.setToolTip(headline)
        settings = getattr(trader, "settings", None)
        pieces = []
        if settings is not None:
            pieces.append(f"本机上限：单笔 ≤ {getattr(settings, 'max_order_volume', 0)} 手")
            warn = getattr(settings, "warn_order_volume", None)
            if warn:
                pieces.append(f"警告 ≥ {warn} 手")
            tick = getattr(settings, "price_tick", 0) or 0
            if tick:
                pieces.append(f"最小价位 {float(tick):g}")
        self.limit_line.setText(" · ".join(pieces))
        orders_n = 0
        cancels_n = 0
        activity = getattr(gateway, "activity", None)
        try:
            orders_n = int(getattr(activity, "orders", 0) or 0)
            cancels_n = int(getattr(activity, "cancels", 0) or 0)
        except Exception:  # noqa: BLE001 - 统计不可用不影响下单
            orders_n = 0
            cancels_n = 0
        line = f"今日报单 {orders_n} 笔，撤单 {cancels_n} 笔（笔数不是手数）"
        describe = getattr(activity, "describe", None)
        if callable(describe):
            try:
                note = str(describe() or "")
            except Exception:  # noqa: BLE001
                note = ""
            if "阈值" in note:
                line += "  " + note.split("。", 1)[-1]
        self.count_line.setText(line)

    def _update_buttons(self) -> None:
        enabled = self._alive and self._ready and not self._busy
        for button in self._buttons:
            button.setEnabled(enabled)
        self.connect_btn.setEnabled(self._alive and not self._busy and not self._page_busy)
        attached = self._ready and self._source == "常驻"
        self.kind_combo.setEnabled(
            self._alive and not self._busy and not self._page_busy and not attached
        )

    def _paint_position_and_orders(self) -> None:
        trader = self._trader if self._ready else None
        if trader is None:
            self.position_label.setText("当前合约持仓：—")
            self._paint_order_combo([])
            return
        gateway = getattr(trader, "gateway", None)
        view = self.position_view()
        if view is None:
            self.position_label.setText("当前合约持仓：无")
        else:
            long_lots = int(getattr(view, "long_lots", 0) or 0)
            short_lots = int(getattr(view, "short_lots", 0) or 0)
            parts = []
            if long_lots:
                parts.append(
                    f"多 {long_lots} 手（今 {int(getattr(view, 'long_today', 0) or 0)}"
                    f" / 昨 {int(getattr(view, 'long_yesterday', 0) or 0)}）"
                )
            if short_lots:
                parts.append(
                    f"空 {short_lots} 手（今 {int(getattr(view, 'short_today', 0) or 0)}"
                    f" / 昨 {int(getattr(view, 'short_yesterday', 0) or 0)}）"
                )
            self.position_label.setText("当前合约持仓：" + ("；".join(parts) if parts else "无"))

        orders = list((getattr(getattr(gateway, "table", None), "orders", {}) or {}).values())
        working = [order for order in orders if order_matches_filter(order, "可撤")]
        working.sort(key=lambda order: str(getattr(order, "order_ref", "") or ""))
        self._paint_order_combo(working)

    def _paint_order_combo(self, working: list[Any]) -> None:
        labels: list[str] = []
        refs: list[str] = []
        for order in working:
            ref = str(getattr(order, "order_ref", "") or "").strip()
            if not ref:
                continue
            price = float(getattr(order, "price", 0) or 0)
            name = symbol_key(str(getattr(order, "symbol", "") or ""))
            refs.append(ref)
            labels.append(f"{ref} {name} {price:g} 剩{remaining_volume(order)}")
        desired = labels if labels else ["（没有可撤委托）"]
        current_labels = [self.order_combo.itemText(i) for i in range(self.order_combo.count())]
        if desired == current_labels:
            return
        current = self.order_combo.currentData()
        self.order_combo.blockSignals(True)
        self.order_combo.clear()
        if labels:
            for label, ref in zip(labels, refs, strict=False):
                self.order_combo.addItem(label, ref)
            if current:
                index = self.order_combo.findData(current)
                if index >= 0:
                    self.order_combo.setCurrentIndex(index)
        else:
            self.order_combo.addItem(desired[0], None)
        self.order_combo.blockSignals(False)

    # ---------- 日志与线程 ----------
    def _append_log(self, text: str) -> None:
        if self._alive:
            self.log_box.appendPlainText(text)

    def _say(self, text: str) -> None:
        message = str(text or "").strip()
        if not message or message == self._last_said:
            return
        self._last_said = message
        logger.info("K线图交易：{}", message)
        if threading.current_thread() is threading.main_thread():
            self._append_log(message)
        else:
            self._post(lambda value=message: self._append_log(value))

    def _post(self, func: Callable[[], None]) -> None:
        try:
            self.context.post_to_main(func)
        except Exception as exc:  # noqa: BLE001 - 窗口关闭后忽略回显
            logger.debug("交易面板回主线程失败: {}", exc)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._update_buttons()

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
                logger.exception("K线图交易后台任务失败")
                self._say(f"出错了：{exc}")
            finally:
                self._post(lambda: self._finish_job())

        threading.Thread(target=job, name="qt-chart-trade", daemon=True).start()

    def _finish_job(self) -> None:
        if not self._alive:
            return
        self._set_busy(False)
        self.refresh_connection()

    def _require_ready(self) -> Any:
        self.refresh_connection()
        trader = self._trader if self._ready else None
        if trader is None:
            self._say("还没接入可用柜台：请先启动常驻，或在本页点「连接登录」。")
            return None
        return trader

    # ---------- 按钮动作 ----------
    def _submit(self, action: str) -> None:
        trader = self._require_ready()
        if trader is None:
            return
        symbol = self._symbol.strip()
        if not symbol:
            self._say("先选择图表合约，再下单。")
            return
        steps: list[dict[str, Any]]
        if action == "flatten":
            gateway = getattr(trader, "gateway", None)
            positions = getattr(gateway, "positions", {}) or {}
            view = positions.get(symbol_key(symbol)) if hasattr(positions, "get") else None
            steps = flatten_order_steps(view)
            if not steps:
                self._say("这个合约没有持仓，不能平仓。")
                return
        elif action == "reverse":
            gateway = getattr(trader, "gateway", None)
            positions = getattr(gateway, "positions", {}) or {}
            view = positions.get(symbol_key(symbol)) if hasattr(positions, "get") else None
            error, steps = reverse_order_steps(view)
            if error:
                self._say(error)
                return
        elif action == "buy_open":
            steps = [{"side": "buy_open"}]
        elif action == "sell_open":
            steps = [{"side": "sell_open"}]
        elif action == "buy_close":
            steps = [{"side": "close", "position_side": "short"}]
        elif action == "sell_close":
            steps = [{"side": "close", "position_side": "long"}]
        else:
            self._say(f"不支持的操作：{action}")
            return

        mode = self.price_mode.currentText()
        price_text = self.price_edit.text()
        volume = int(self.volume_spin.value())
        stop_text = self.stop_price_edit.text().strip()
        try:
            stop_price = float(stop_text.replace(",", "")) if stop_text else 0.0
        except ValueError:
            self._say("止损价要填数字，留空表示不挂条件止损单。")
            return
        if stop_price < 0:
            self._say("止损价不能小于 0，留空表示不挂条件止损单。")
            return
        quote = dict(self._quote) if self._quote else {}
        stale = self._quote_stale
        self._send_chain(
            trader,
            symbol,
            steps,
            mode=mode,
            price_text=price_text,
            quote=quote,
            stale=stale,
            volume=volume,
            stop_price=stop_price,
        )

    def _send_chain(
        self,
        trader: Any,
        symbol: str,
        steps: list[dict[str, Any]],
        *,
        mode: str,
        price_text: str,
        quote: dict[str, Any],
        stale: float,
        volume: int,
        stop_price: float,
        remark: str = "K线图手工",
    ) -> None:
        limit = fresh_order_limit(trader, getattr(self.context, "root_dir", None))
        max_volume = limit if limit > 0 else None
        labels = {"buy_open": "买开", "sell_open": "卖开", "close": "平仓"}

        def work() -> None:
            for index, step in enumerate(steps):
                side = str(step.get("side") or "")
                position_side = step.get("position_side")
                price, note = resolve_manual_price(
                    mode,
                    price_text,
                    quote,
                    side,
                    position_side,
                    stale_seconds=stale,
                )
                if price is None:
                    self._say(note)
                    return
                if mode != "手动":
                    self._post(lambda text=note: self.price_edit.setText(text))
                try:
                    lots = int(step["volume"]) if step.get("volume") is not None else volume
                except (TypeError, ValueError, KeyError):
                    self._say("手数要填正整数。")
                    return
                open_side = side in {"buy_open", "sell_open"}
                request = ctp_order(
                    symbol,
                    side,  # type: ignore[arg-type]
                    lots,
                    price,
                    position_side=position_side,
                    stop_price=stop_price if (open_side and stop_price > 0) else None,
                    remark=remark,
                )
                result = trader.place_order(request, max_volume=max_volume)
                self._say(f"{labels.get(side, side)}：{result.message}")
                self._say_activity_note(trader)
                if not result.ok:
                    if index + 1 < len(steps):
                        self._say("这一笔没有成功，后面的反手开仓没有发。")
                    return

        self._run_bg("正在把这笔单发给柜台。", work)

    def _say_activity_note(self, trader: Any) -> None:
        activity = getattr(getattr(trader, "gateway", None), "activity", None)
        describe = getattr(activity, "describe", None)
        if not callable(describe):
            return
        try:
            note = str(describe() or "")
        except Exception:  # noqa: BLE001
            return
        if "阈值" in note:
            self._say(note)

    def _flatten(self) -> None:
        self._submit("flatten")

    def _reverse(self) -> None:
        self._submit("reverse")

    def _query(self, label: str, call: Callable[[], tuple[bool, str]], waiting: str) -> None:
        trader = self._require_ready()
        if trader is None:
            return

        def work() -> None:
            ok, text = call()
            self._say(text if ok else f"{label}查询失败：{text}")

        self._run_bg(waiting, work)

    def _refresh_positions(self) -> None:
        trader = self._require_ready()
        if trader is None:
            return
        self._query("持仓", trader.fetch_account_snapshot, "正在刷新持仓。")

    def _refresh_orders(self) -> None:
        trader = self._require_ready()
        if trader is None:
            return
        self._query("委托", trader.fetch_working_orders, "正在刷新委托。")

    def _refresh_trades(self) -> None:
        trader = self._require_ready()
        if trader is None:
            return
        self._query("成交", trader.fetch_trades, "正在刷新成交。")

    def _refresh_account(self) -> None:
        trader = self._require_ready()
        if trader is None:
            return

        def work() -> None:
            ok, text = trader.fetch_account_snapshot()
            self._say(text if ok else ("持仓查询失败：" + text))
            ok, text = trader.fetch_working_orders()
            self._say(text if ok else ("委托查询失败：" + text))
            fetch_trades = getattr(trader, "fetch_trades", None)
            if callable(fetch_trades):
                ok, text = fetch_trades()
                self._say(text if ok else ("成交查询失败：" + text))

        self._run_bg("正在刷新持仓和委托。", work)

    def _set_paused(self, paused: bool) -> None:
        trader = self._require_ready()
        if trader is None:
            return
        gateway = getattr(trader, "gateway", None)
        if gateway is None:
            self._say("柜台对象不可用，暂停/恢复失败。")
            return
        gateway.trading_paused = paused
        context = self.context
        worker = getattr(context, "worker", None)
        resident = None
        if bool(getattr(context, "running", False)):
            bot = getattr(worker, "bot", None)
            resident = getattr(bot, "trader", None)
        if resident is trader and worker is not None and hasattr(worker, "set_orders_paused"):
            worker.set_orders_paused(paused)
        if paused:
            self._say("已暂停开新仓，平仓仍可发。")
        else:
            self._say("已恢复报单。")

    def _pause(self) -> None:
        self._set_paused(True)

    def _resume(self) -> None:
        self._set_paused(False)

    def _block_symbol(self) -> None:
        trader = self._require_ready()
        if trader is None:
            return
        price = self.price_edit.text().strip() or "1"
        self._say("将用错误合约报单，应被本机拦住，不会发到柜台。")
        self._send_chain(
            trader,
            "XXXX",
            [{"side": "buy_open"}],
            mode="手动",
            price_text=price,
            quote={},
            stale=0.0,
            volume=1,
            stop_price=0.0,
            remark="K线图自检-错误合约",
        )

    def _block_tick(self) -> None:
        trader = self._require_ready()
        if trader is None:
            return
        settings = getattr(trader, "settings", None)
        tick = float(getattr(settings, "price_tick", 0) or 0)
        if tick <= 0:
            self._say("柜台没给最小价位，没法构造错误价位测试。")
            return
        symbol = self._symbol.strip() or "XXXX"
        self._say("将用错误价位报单，应被本机拦住，不会发到柜台。")
        self._send_chain(
            trader,
            symbol,
            [{"side": "buy_open"}],
            mode="手动",
            price_text=f"{tick / 2:g}",
            quote={},
            stale=0.0,
            volume=int(self.volume_spin.value()),
            stop_price=0.0,
            remark="K线图自检-错误价位",
        )

    def _block_lots(self) -> None:
        trader = self._require_ready()
        if trader is None:
            return
        limit = fresh_order_limit(trader, getattr(self.context, "root_dir", None))
        lots = max(1, min(limit + 1 if limit > 0 else 1001, self.volume_spin.maximum()))
        self.volume_spin.setValue(lots)
        symbol = self._symbol.strip()
        if not symbol:
            self._say("先选择图表合约，再测试超过手数。")
            return
        price = self.price_edit.text().strip() or "1"
        self._say(f"将用 {lots} 手报单，超过本机单笔 {limit} 手，应被拦住。")
        self._send_chain(
            trader,
            symbol,
            [{"side": "buy_open"}],
            mode="手动",
            price_text=price,
            quote={},
            stale=0.0,
            volume=lots,
            stop_price=0.0,
            remark="K线图自检-超过手数",
        )

    def _cancel_selected(self) -> None:
        trader = self._require_ready()
        if trader is None:
            return
        ref = self.order_combo.currentData()
        if not ref:
            self._say("当前没有可撤的未成交委托。")
            return

        def work() -> None:
            result = trader.cancel_ref(str(ref))
            self._say(result.message if result.ok else ("撤单失败：" + result.message))
            self._say_activity_note(trader)

        self._run_bg(f"正在撤销编号 {ref}。", work)

    def _cancel_all(self) -> None:
        trader = self._require_ready()
        if trader is None:
            return

        def work() -> None:
            result = trader.cancel_all_working()
            self._say(result.message)
            self._say_activity_note(trader)

        self._run_bg("正在撤销全部未成交委托。", work)
