"""行情总览页：全策略腿/关注合约的行情订阅列表（原 K 线图右下角表格迁移）。

与 K 线图同级，类似同花顺自选页：表格展示策略腿与当前交易合约行情，
可直接编辑合约代码、订阅行情/诊断、点击价格切换 K 线并回填下单价格。
"""

from __future__ import annotations

from typing import Any

from loguru import logger
from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from src.qt_ui.context import AppContext
from src.qt_ui.widgets.card import Card
from src.qt_ui.widgets.watch_quote_panel import WatchQuotePanel, watch_seed
from src.trader.ctp_logic import symbol_key
from src.trader.quote_feed import QuoteFeed

OVERVIEW_MIN_ROWS = 20


class MarketOverviewPage(QWidget):
    """行情总览页：完整的多合约行情订阅表。"""

    price_clicked = Signal(str, str)

    def __init__(
        self,
        context: AppContext,
        parent: QWidget | None = None,
        *,
        quote_feed: Any = None,
        chart_page: Any = None,
    ) -> None:
        super().__init__(parent)
        self.context = context
        self._chart_page = chart_page
        self._quote_owner = "market_overview"
        self._cfg = dict(context.cfg or {})
        feed = quote_feed if quote_feed is not None else getattr(context, "quote_feed", None)
        if feed is None:
            feed = QuoteFeed()
            context.quote_feed = feed
        self._quote_feed = feed
        self._shutting_down = False
        self._restored_symbols: list[str] | None = None
        self._cfg_watch_keys = [symbol_key(item) for item in watch_seed(self._cfg)]
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._refresh_quotes)

        rows = max(OVERVIEW_MIN_ROWS, len(watch_seed(self._cfg)) + 2)
        self.watch_panel = WatchQuotePanel(self._cfg, rows=rows, expanded=True)
        self.quote_table = self.watch_panel.table
        self.sub_btn = self.watch_panel.sub_btn
        self.diag_btn = self.watch_panel.diag_btn
        self.local_time = self.watch_panel.local_time
        self._build_ui()
        self._connect_signals()
        self._setup_page_state()
        self._request_feed_symbols()

    def _setup_page_state(self) -> None:
        """记住改过的合约清单；配置里的关注名单变了时仍以配置为准。"""
        from src.qt_ui.page_state import PageState

        self._page_state = PageState(
            self.context,
            "market_overview",
            extra=lambda: {"symbols": self.watch_panel.symbols()},
        )
        state = self._page_state.restore()
        saved = [
            str(item).strip()
            for item in (state.get("symbols") or [])
            if str(item).strip()
        ]
        if saved:
            self._restored_symbols = saved
            self.watch_panel.set_symbols(saved)
        self.watch_panel.symbols_changed.connect(self._page_state.save)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(8)
        self.card = Card()
        self.card.body().addWidget(self.watch_panel, 1)
        self.status_label = QLabel("")
        self.status_label.setObjectName("CardNote")
        self.status_label.setWordWrap(True)
        self.status_label.hide()
        self.card.body().addWidget(self.status_label)
        root.addWidget(self.card, 1)

    def _connect_signals(self) -> None:
        self.watch_panel.symbols_changed.connect(self._on_symbols_changed)
        self.watch_panel.price_clicked.connect(self._on_price_clicked)
        self.watch_panel.subscribe_requested.connect(self._on_subscribe_requested)
        self.watch_panel.diagnose_requested.connect(self._on_diagnose_requested)
        self.watch_panel.message.connect(self._set_status)

    def bind_chart_page(self, chart_page: Any) -> None:
        """绑定 K 线页，用于复用柜台连接订阅、诊断及点击切图/回填价格。"""
        self._chart_page = chart_page

    # ---------- 合约名单与共享行情订阅 ----------
    def _set_status(self, text: str) -> None:
        message = str(text or "").strip()
        self.status_label.setText(message)
        self.status_label.setVisible(bool(message))

    def _request_feed_symbols(self) -> None:
        symbols = self.watch_panel.symbols()
        feed = self._quote_feed
        request = getattr(feed, "request_symbols", None)
        if callable(request):
            try:
                request(self._quote_owner, symbols)
            except Exception as exc:  # noqa: BLE001 - 订阅失败不影响表格
                logger.debug("行情总览请求订阅失败: {}", exc)
            return
        update = getattr(feed, "update_symbols", None)
        if callable(update):
            try:
                update(self._quote_owner, symbols)
            except Exception as exc:  # noqa: BLE001
                logger.debug("行情总览更新订阅列表失败: {}", exc)
        ensure = getattr(feed, "ensure_symbols", None)
        if callable(ensure):
            try:
                ensure(self._quote_owner)
            except Exception as exc:  # noqa: BLE001
                logger.debug("行情总览补订行情失败: {}", exc)

    def _on_symbols_changed(self) -> None:
        self._request_feed_symbols()
        self._refresh_quotes()

    def _sync_watch_from_cfg(self) -> bool:
        cfg_keys = [symbol_key(item) for item in watch_seed(self.context.cfg)]
        if cfg_keys != self._cfg_watch_keys:
            # 品种与合约/策略腿配置变了，关注名单以配置为准。
            self._cfg_watch_keys = cfg_keys
            self._restored_symbols = None
        if self._restored_symbols is not None:
            self._request_feed_symbols()
            return False
        changed = self.watch_panel.sync_from_cfg(self.context.cfg)
        if not changed:
            self._request_feed_symbols()
        return changed

    def _refresh_quotes(self) -> None:
        if self._shutting_down:
            return
        feed = self._quote_feed
        discover = getattr(feed, "discover", None)
        if callable(discover):
            try:
                discover(self.context)
            except Exception as exc:  # noqa: BLE001
                logger.debug("行情总览发现共享行情源失败: {}", exc)
        ensure = getattr(feed, "ensure_symbols", None)
        if callable(ensure):
            try:
                ensure(self._quote_owner)
            except Exception as exc:  # noqa: BLE001
                logger.debug("行情总览补订行情失败: {}", exc)
        for symbol in self.watch_panel.symbols():
            try:
                row = feed.latest_for(symbol)
            except Exception as exc:  # noqa: BLE001
                logger.debug("行情总览读取行情失败: {}", exc)
                continue
            if row is not None:
                self.watch_panel.show_quote(row)

    # ---------- 订阅 / 诊断 / 点击价格 ----------
    def _on_subscribe_requested(self) -> None:
        self._request_feed_symbols()
        chart = self._chart_page
        subscribe = getattr(chart, "subscribe_overview_symbols", None)
        if callable(subscribe):
            self._set_status(str(subscribe(self.watch_panel.symbols())))
            self._refresh_quotes()
            return
        if getattr(self._quote_feed, "has_sources", None) and self._quote_feed.has_sources():
            self._refresh_quotes()
            self._set_status("已向共享行情源请求订阅当前列表合约。")
            return
        self._set_status(
            "还没有行情连接：请到「K线图」页操作台点「连接登录」，"
            "或先在「运行」页启动常驻，连接后本页会自动订阅。"
        )

    def _on_diagnose_requested(self) -> None:
        chart = self._chart_page
        diagnose = getattr(chart, "diagnose_overview_symbols", None)
        if callable(diagnose):
            self._set_status(str(diagnose(self.watch_panel.symbols())))
            return
        symbols = self.watch_panel.symbols()
        if not symbols:
            self._set_status("列表为空，没有可诊断的订阅。")
            return
        lines = [f"订阅诊断（{len(symbols)} 个合约）："]
        for symbol in symbols:
            try:
                row = self._quote_feed.latest_for(symbol)
            except Exception:  # noqa: BLE001
                row = None
            lines.append(f"{symbol}：{'已有行情' if row else '还没收到行情'}")
        self._set_status("\n".join(lines))

    def _on_price_clicked(self, symbol: str, price_text: str) -> None:
        chart = self._chart_page
        apply_price = getattr(chart, "apply_overview_price_click", None)
        message = ""
        if callable(apply_price):
            message = str(apply_price(symbol, price_text))
        self.price_clicked.emit(symbol, price_text)
        if message:
            self._set_status(message)
        host = self.window()
        navigate = getattr(host, "navigate", None)
        if callable(navigate):
            try:
                navigate("chart")
            except Exception as exc:  # noqa: BLE001
                logger.debug("行情总览点击价格切到K线图失败: {}", exc)

    # ---------- 页面生命周期 ----------
    def on_show(self) -> None:
        self._sync_watch_from_cfg()
        self._timer.start()
        self._refresh_quotes()

    def showEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self._sync_watch_from_cfg()
        self._timer.start()
        self._refresh_quotes()

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        self._timer.stop()
        super().hideEvent(event)

    def shutdown(self) -> None:
        self._shutting_down = True
        self._timer.stop()
        clear = getattr(self._quote_feed, "clear_owner", None)
        if callable(clear):
            try:
                clear(self._quote_owner)
            except Exception as exc:  # noqa: BLE001
                logger.debug("清理行情总览订阅失败: {}", exc)
