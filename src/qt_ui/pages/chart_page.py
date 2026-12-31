"""K线图页：完整时间槽、缺口留白、后台补全、盘口、连接登录和手工交易。

原来的独立交易台已合并到本页：可自行连接登录（仿真/真实/程序自测），
常驻已登录时直接接管同一条柜台连接，不重复登录；行情走共享 QuoteFeed。
初始加载只读本地 K 线和 tick 合成库，缺口补全由「网络补全」按钮显式触发。
"""

from __future__ import annotations

import copy
import itertools
import json
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import pandas as pd
from loguru import logger
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from src.account.signal_book import (
    load_named_book,
    multiplier_map,
    open_position_rows,
)
from src.account.workspace import load_active_id
from src.data.chart_backfill import (
    BackfillResult,
    ChartBackfillService,
    default_history_sources,
)
from src.data.chart_indicators import (
    DEFAULT_INDICATORS,
    IndicatorLine,
    apply_indicator_keys,
    compute_indicator_lines_for_config,
    compute_sub_indicator_lines,
    config_from_indicator_keys,
    enabled_sub_indicators,
    normalize_indicator_config,
    normalize_indicator_keys,
    resolve_sub_indicator,
    selected_indicator_keys,
    selected_indicator_labels,
)
from src.data.chart_signals import (
    SignalMark,
    SignalReplayResult,
    load_local_warmup_bars,
    replay_signals,
)
from src.data.chart_timeline import (
    ChartSeries,
    apply_forming_bar,
    finalize_forming_bar,
    merge_chart_series,
)
from src.data.live_bar import LiveBarBuilder, LiveBarState
from src.data.periods import canonical_period, period_label
from src.domain import trading_account as ta
from src.domain.contracts import DEFAULT_MULTIPLIER
from src.qt_ui.context import AppContext
from src.qt_ui.models.catalog import engine_choices, period_combo, symbol_combo
from src.qt_ui.pages.backtest_page import symbols_from_cfg
from src.qt_ui.widgets.card import Card
from src.qt_ui.widgets.indicator_settings_dialog import IndicatorSettingsDialog
from src.qt_ui.widgets.kline_chart import KlineChartWidget
from src.qt_ui.widgets.market_quote_panel import MarketQuotePanel
from src.qt_ui.widgets.trade_desk_window import TradeDeskWindow
from src.qt_ui.widgets.trade_order_panel import TradeOrderPanel
from src.trader.ctp_logic import (
    ctp_kind_label,
    normalize_ctp_kind,
    overlay_ctp_profile,
    position_avg_price,
    symbol_key,
)
from src.trader.ctp_orders import prepare_live_ctp_cfg, prepare_self_test_cfg
from src.trader.ctp_symbols import ctp_instrument_id, program_symbol, symbol_key as program_symbol_key
from src.trader.ctp_trader import CtpTrader
from src.trader.quote_feed import QuoteFeed
from src.utils.config_assemble import load_runtime_config

RANGE_DAYS: tuple[tuple[str, int], ...] = (
    ("5 天", 5),
    ("10 天", 10),
    ("20 天", 20),
    ("60 天", 60),
    ("120 天", 120),
    ("250 天", 250),
)
DEFAULT_RANGE_INDEX = 2
_FLOAT_OWNER_SEQ = itertools.count(1)


class ChartPage(QWidget):
    """行情图表页（K线图 UI 接入）。"""

    def __init__(
        self,
        context: AppContext,
        parent: QWidget | None = None,
        *,
        local_service: Any = None,
        remote_service: Any = None,
        quote_feed: Any = None,
        initial_state: dict[str, Any] | None = None,
        persist_state: bool = True,
        quote_owner: str = "chart",
        floating: bool = False,
    ) -> None:
        super().__init__(parent)
        self.context = context
        self._local_service = local_service
        self._remote_service = remote_service
        self._floating = bool(floating)
        self._persist_state = bool(persist_state)
        self._quote_owner = str(quote_owner or "chart")
        self._watch_owner = f"{self._quote_owner}_watch"
        self._initial_state_override = (
            copy.deepcopy(initial_state) if initial_state is not None else None
        )
        self._float_windows: list[Any] = []
        self._float_offset = 0
        if quote_feed is not None:
            self._quote_feed = quote_feed
        else:
            feed = getattr(context, "quote_feed", None)
            if feed is None:
                feed = QuoteFeed()
                context.quote_feed = feed
            self._quote_feed = feed
        self._quote_timer = QTimer(self)
        self._quote_timer.setInterval(500)
        self._quote_timer.timeout.connect(self._refresh_quote)
        self._quote_symbol = ""
        self._quote_sig: Any = None
        self._cfg = dict(context.cfg or {})
        self._page_state = self._load_page_state()
        self._state_save_timer = QTimer(self)
        self._state_save_timer.setSingleShot(True)
        self._state_save_timer.setInterval(350)
        self._state_save_timer.timeout.connect(self._save_page_state)
        self._series: ChartSeries | None = None
        self._last_result: BackfillResult | None = None
        self._current_range: tuple[pd.Timestamp, pd.Timestamp] | None = None
        self._request_seq = 0
        self._current_job_id: str | None = None
        self._current_service: Any = None
        self._loading = False
        self._loaded = False
        self._shutting_down = False
        self._include_night = True
        self._live_builder: LiveBarBuilder | None = None
        self._live_state_sig: Any = None
        self._quote_row_sig = ""
        self._overlay_lines: list[IndicatorLine] = []
        self._signals: list[SignalMark] = []
        self._signal_result: SignalReplayResult | None = None
        self._signal_seq = 0
        self._signal_digest: Any = None
        self._trade_desk_was_open = False
        self._trade_desk_was_collapsed = False
        self._indicator_dialog: IndicatorSettingsDialog | None = None
        self.trader: CtpTrader | None = None
        self.md: Any = None
        self._attached_resident = False
        self._session_busy = False
        self._followed_symbols: tuple[str, ...] = ()
        self._band_quotes: dict[str, dict[str, Any]] = {}
        self._last_session_said = ""
        if not self._floating:
            self.context.desk_session_closer = self._drop_session
        self._build_ui()
        self._connect_signals()
        if self._current_symbol():
            self._bind_quote_symbol(self._current_symbol())

    # ---------- 构建 ----------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(8)

        toolbar_card = Card()
        self.toolbar_card = toolbar_card
        row_host = QWidget()
        self.toolbar_row_host = row_host
        row = QHBoxLayout(row_host)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)

        row.addWidget(QLabel("合约"))
        saved_symbol = str(self._page_state.get("symbol") or "").strip()
        default_symbol = saved_symbol or self._default_symbol()
        self.symbol_box = symbol_combo(
            default_symbol,
            self._cfg,
            extra=symbols_from_cfg(self._cfg),
            width=112,
        )
        row.addWidget(self.symbol_box)

        row.addWidget(QLabel("周期"))
        saved_period = str(self._page_state.get("period") or "").strip()
        initial_period = canonical_period(saved_period) if saved_period else "15"
        self.period_box = period_combo(initial_period)
        self.period_box.setMaximumWidth(94)
        row.addWidget(self.period_box)

        row.addWidget(QLabel("策略"))
        saved_strategy = str(self._page_state.get("strategy") or "").strip()
        self.strategy_box = QComboBox()
        self.strategy_box.setToolTip(
            "策略信号使用的策略引擎；「跟随配置」按当前合约策略腿/全局策略回放"
        )
        self.strategy_box.addItem("跟随配置", "")
        for label, code in engine_choices():
            self.strategy_box.addItem(label, code)
        saved_strategy_index = self.strategy_box.findData(saved_strategy)
        self.strategy_box.setCurrentIndex(
            saved_strategy_index if saved_strategy_index >= 0 else 0
        )
        self.strategy_box.setMinimumWidth(98)
        self.strategy_box.setMaximumWidth(120)
        row.addWidget(self.strategy_box)

        row.addWidget(QLabel("区间"))
        self.range_box = QComboBox()
        for label, _days in RANGE_DAYS:
            self.range_box.addItem(label)
        initial_range_index = DEFAULT_RANGE_INDEX
        saved_days = self._page_state.get("range_days")
        if not isinstance(saved_days, bool):
            try:
                saved_days_int = int(saved_days) if saved_days is not None else 0
            except (TypeError, ValueError):
                saved_days_int = 0
            for index, (_label, days) in enumerate(RANGE_DAYS):
                if days == saved_days_int:
                    initial_range_index = index
                    break
        self.range_box.setCurrentIndex(initial_range_index)
        self.range_box.setMaximumWidth(78)
        row.addWidget(self.range_box)

        self.load_btn = QPushButton("重新加载")
        self.load_btn.setObjectName("ChartToolbarButton")
        self.load_btn.clicked.connect(lambda: self.load_chart(reset_view=True))
        row.addWidget(self.load_btn)

        self.backfill_btn = QPushButton("网络补全")
        self.backfill_btn.setObjectName("ChartToolbarButton")
        self.backfill_btn.setToolTip("后台从本地 tick 和网络历史源补齐当前区间的缺口")
        self.backfill_btn.clicked.connect(self._on_backfill)
        self.backfill_btn.setEnabled(False)
        row.addWidget(self.backfill_btn)

        self._indicator_config = self._initial_indicator_config()
        self.indicator_btn = QPushButton("指标设置")
        self.indicator_btn.setObjectName("ChartToolbarButton")
        self.indicator_btn.setMinimumHeight(32)
        self.indicator_btn.clicked.connect(self._open_indicator_settings)
        self._update_indicator_button()
        row.addWidget(self.indicator_btn)

        self.signal_check = QCheckBox("策略信号")
        self.signal_check.setChecked(bool(self._page_state.get("strategy_signals", False)))
        self.signal_check.setMinimumHeight(32)
        self.signal_check.setToolTip(
            "按当前合约策略腿的引擎和参数，在当前图表周期回放开多/开空/平仓信号"
        )
        self.signal_check.toggled.connect(self._on_signal_toggled)
        row.addWidget(self.signal_check)

        self.popout_btn = QPushButton("弹出")
        self.popout_btn.setObjectName("ChartToolbarButton")
        self.popout_btn.setMinimumHeight(32)
        self.popout_btn.setToolTip(
            "弹出为独立窗口：可同时打开多个，各自独立设置合约、周期、策略"
        )
        self.popout_btn.clicked.connect(self._open_float_window)
        row.addWidget(self.popout_btn)

        self.trade_desk_btn = QPushButton("操作台")
        self.trade_desk_btn.setObjectName("ChartToolbarButton")
        self.trade_desk_btn.setMinimumHeight(32)
        self.trade_desk_btn.setToolTip("打开/收起独立操作台窗口；可拖动并调整大小")
        self.trade_desk_btn.clicked.connect(self._toggle_trade_desk)
        row.addWidget(self.trade_desk_btn)

        row.addStretch(1)
        toolbar_card.body().addWidget(row_host)
        root.addWidget(toolbar_card)

        # 状态/信号/悬停文字不再占用页面布局空间，保留对象供自检读取，
        # 指标与信号明细由K线自带的十字光标/图例展示。
        self.signal_label = QLabel("策略信号：未开启", self)
        self.signal_label.setObjectName("CardNote")
        self.signal_label.hide()
        self.status_label = QLabel("尚未加载", self)
        self.status_label.setObjectName("CardNote")
        self.status_label.setWordWrap(True)
        self.status_label.hide()

        chart_card = Card()
        self.chart_card = chart_card
        self.chart_card.setMinimumWidth(360)
        self.chart = KlineChartWidget()
        chart_card.body().addWidget(self.chart, 1)
        # 副图指标下拉框直接嵌入副图顶部标题行，替代副图名称文字。
        self.sub_indicator_box = QComboBox()
        self.sub_indicator_box.setObjectName("SubIndicatorBox")
        self.sub_indicator_box.setFixedSize(126, 22)
        self.sub_indicator_box.setMaxVisibleItems(18)
        self.sub_indicator_box.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sub_indicator_box.setToolTip("选择下方副图区域当前展示的指标（在指标设置里勾选启用）")
        self.chart.set_sub_selector(self.sub_indicator_box)
        self._refresh_sub_indicator_box()

        right_scroll = QScrollArea()
        self.right_scroll = right_scroll
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        right_scroll.setMinimumWidth(240)
        right_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        right_content = QWidget()
        right_layout = QVBoxLayout(right_content)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(8)

        quote_card = Card()
        self.quote_card = quote_card
        self.quote_panel = MarketQuotePanel()
        quote_card.body().addWidget(self.quote_panel, 1)
        right_layout.addWidget(quote_card)

        right_layout.addStretch(1)
        right_scroll.setWidget(right_content)

        # K 线图与右侧行情栏之间可左右拖动分界线调整宽度。
        self.body_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.body_splitter.setObjectName("ChartBodySplitter")
        self.body_splitter.setChildrenCollapsible(False)
        self.body_splitter.setHandleWidth(6)
        self.body_splitter.addWidget(chart_card)
        self.body_splitter.addWidget(right_scroll)
        self.body_splitter.setStretchFactor(0, 1)
        self.body_splitter.setStretchFactor(1, 0)
        self.body_splitter.setSizes([900, 326])
        root.addWidget(self.body_splitter, 1)

        # 操作台独立为原生非模态窗口，可自由拖动并从边沿调整大小。
        self.trade_desk = TradeDeskWindow()
        self.trade_card = self.trade_desk.card
        self.trade_panel = TradeOrderPanel(self.context)
        self.trade_desk.set_content(self.trade_panel)
        self.trade_desk.collapsedChanged.connect(self._on_trade_desk_collapsed)
        self.trade_desk.hide()

        # 原交易台控件入口在 K 线页继续可用，方便旧脚本/自检直接定位。
        self.symbol_edit = self.symbol_box
        self.connect_btn = self.trade_panel.connect_btn
        self.kind_combo = self.trade_panel.kind_combo
        self.hint = self.trade_panel.conn_label
        self.account_line = self.trade_panel.conn_label
        self.money_line = self.trade_panel.money_label
        self.limit_line = self.trade_panel.limit_line
        self.count_line = self.trade_panel.count_line
        self.price_edit = self.trade_panel.price_edit
        self.price_mode = self.trade_panel.price_mode
        self.volume_spin = self.trade_panel.volume_spin
        self.stop_price_edit = self.trade_panel.stop_price_edit
        self.order_combo = self.trade_panel.order_combo
        self.log_box = self.trade_panel.log_box
        self._action_buttons = self.trade_panel._action_buttons

        self.hover_label = QLabel(
            "鼠标移到K线上查看开高低收、成交量与持仓量", self
        )
        self.hover_label.setObjectName("CardNote")
        self.hover_label.setWordWrap(True)
        self.hover_label.hide()
        if self._floating:
            # 独立弹出窗保留右侧盘口/行情侧栏，隐藏再次弹出和操作台入口。
            self.trade_desk_btn.hide()
            self.popout_btn.hide()

    def _connect_signals(self) -> None:
        self.symbol_box.activated.connect(lambda _index: self.load_chart(reset_view=True))
        self.symbol_box.activated.connect(lambda _index: self._schedule_save_state())
        line = self.symbol_box.lineEdit()
        if line is not None:
            line.editingFinished.connect(self._on_symbol_edit_finished)
            line.editingFinished.connect(self._schedule_save_state)
        self.period_box.activated.connect(lambda _index: self._reload_from_controls())
        self.period_box.activated.connect(lambda _index: self._schedule_save_state())
        period_line = self.period_box.lineEdit()
        if period_line is not None:
            period_line.editingFinished.connect(self._reload_from_controls)
            period_line.editingFinished.connect(self._schedule_save_state)
        self.strategy_box.currentIndexChanged.connect(self._on_strategy_changed)
        self.range_box.currentIndexChanged.connect(lambda _index: self._reload_from_controls())
        self.range_box.currentIndexChanged.connect(lambda _index: self._schedule_save_state())
        self.chart.hovered.connect(self._on_hover)
        self.sub_indicator_box.currentIndexChanged.connect(self._on_sub_indicator_changed)
        self.quote_panel.price_clicked.connect(self._on_quote_price_clicked)
        self.trade_panel.connect_requested.connect(self._connect)
        self.trade_panel.kind_changed.connect(self._on_kind_change)

    # ---------- 指标叠加与策略信号 ----------
    def _initial_indicator_config(self) -> dict[str, Any]:
        saved_config = self._page_state.get("indicator_config")
        if isinstance(saved_config, dict):
            return normalize_indicator_config(saved_config, self._cfg)
        saved_indicators = self._page_state.get("indicators")
        if isinstance(saved_indicators, (list, tuple, str)):
            saved_keys = normalize_indicator_keys(saved_indicators)
            if bool(saved_indicators) and not saved_keys:
                # 旧配置里的指标全都不存在时退回默认，避免打开是一片空白。
                saved_keys = normalize_indicator_keys(DEFAULT_INDICATORS)
            return config_from_indicator_keys(saved_keys, self._cfg)
        return config_from_indicator_keys(DEFAULT_INDICATORS, self._cfg)

    def indicator_config(self) -> dict[str, Any]:
        return copy.deepcopy(self._indicator_config)

    def set_indicator_config(self, config: object) -> None:
        """应用指标设置窗口的配置，并立即重算叠加线、副图和保存。"""
        self._indicator_config = normalize_indicator_config(config, self._cfg)
        self._refresh_sub_indicator_box()
        self._update_indicator_button()
        self._apply_indicators()
        self._schedule_save_state()

    def _refresh_sub_indicator_box(self) -> None:
        options = enabled_sub_indicators(self._indicator_config)
        selected = resolve_sub_indicator(self._indicator_config)
        selected_id = str(selected.get("id") or "") if selected is not None else ""
        if selected_id:
            self._indicator_config["selected_sub"] = selected_id
        else:
            self._indicator_config["selected_sub"] = ""
        self.sub_indicator_box.blockSignals(True)
        self.sub_indicator_box.clear()
        for item_id, label in options:
            self.sub_indicator_box.addItem(label, item_id)
        if selected_id:
            index = self.sub_indicator_box.findData(selected_id)
            if index >= 0:
                self.sub_indicator_box.setCurrentIndex(index)
        else:
            self.sub_indicator_box.addItem("未启用副图指标", "")
            self.sub_indicator_box.setCurrentIndex(0)
        self.sub_indicator_box.setEnabled(bool(options))
        self.sub_indicator_box.blockSignals(False)

    def _on_sub_indicator_changed(self, index: int) -> None:
        if index < 0:
            return
        sub_id = str(self.sub_indicator_box.itemData(index) or "")
        if not sub_id or sub_id == str(self._indicator_config.get("selected_sub") or ""):
            return
        self._indicator_config["selected_sub"] = sub_id
        self._apply_indicators()
        self._schedule_save_state()

    def selected_indicators(self) -> tuple[str, ...]:
        return selected_indicator_keys(self._indicator_config)

    def set_indicators(self, keys: object) -> None:
        """按指标键设置开关（测试/脚本入口），保留已有颜色与参数。"""
        self._indicator_config = apply_indicator_keys(
            self._indicator_config, keys, self._cfg
        )
        self._update_indicator_button()
        self._apply_indicators()
        self._schedule_save_state()

    def _update_indicator_button(self) -> None:
        labels = selected_indicator_labels(self._indicator_config)
        self.indicator_btn.setText(
            f"指标设置 ({len(labels)})" if labels else "指标设置"
        )
        self.indicator_btn.setToolTip(
            "指标设置：打开独立窗口按主图/副图分组启用、调参数、改颜色"
            + ("\n当前：" + "、".join(labels) if labels else "")
        )

    def _open_indicator_settings(self) -> None:
        self._clear_indicator_dialog()
        host = self.window() or self
        dialog = IndicatorSettingsDialog(
            self._indicator_config, self._cfg, parent=host
        )
        dialog.settings_applied.connect(self.set_indicator_config)
        dialog.finished.connect(
            lambda _result, target=dialog: self._on_indicator_dialog_finished(target)
        )
        self._indicator_dialog = dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _on_indicator_dialog_finished(self, dialog: IndicatorSettingsDialog) -> None:
        if self._indicator_dialog is dialog:
            self._indicator_dialog = None
        dialog.deleteLater()

    def _clear_indicator_dialog(self) -> None:
        dialog = getattr(self, "_indicator_dialog", None)
        if dialog is None:
            return
        self._indicator_dialog = None
        try:
            dialog.close()
        except Exception as exc:  # noqa: BLE001
            logger.debug("关闭指标设置窗口失败: {}", exc)
        dialog.deleteLater()

    def _apply_indicators(self) -> None:
        series = self._series
        if series is None:
            self._overlay_lines = []
            self.chart.set_overlays([])
            self.chart.set_sub_title("")
            return
        main_lines = compute_indicator_lines_for_config(series, self._indicator_config)
        sub_title, sub_lines = compute_sub_indicator_lines(series, self._indicator_config)
        lines = main_lines + sub_lines
        self._overlay_lines = lines
        self.chart.set_overlays(lines)
        self.chart.set_sub_title(sub_title)

    def _closed_bars(self, series: ChartSeries | None = None) -> pd.DataFrame:
        target = series if series is not None else self._series
        if target is None or len(target.slots) == 0:
            return pd.DataFrame()
        frame = target.bars.loc[target.present]
        if target.forming_slot is not None and target.forming_slot in frame.index:
            frame = frame.drop(index=target.forming_slot)
        return frame

    def _on_signal_toggled(self, checked: bool) -> None:
        _ = checked
        self._schedule_save_state()
        self._refresh_signals(force=True)

    def _selected_strategy_override(self) -> str:
        return str(self.strategy_box.currentData() or "").strip()

    def _on_strategy_changed(self, _index: int) -> None:
        self._schedule_save_state()
        self._refresh_signals(force=True)

    def _refresh_signals(self, *, force: bool = False) -> None:
        if self._shutting_down:
            return
        if not self.signal_check.isChecked():
            self._signal_seq += 1
            self._signals = []
            self._signal_result = None
            self._signal_digest = None
            self.chart.set_signals([])
            self.signal_label.setText("策略信号：未开启")
            return
        series = self._series
        if series is None:
            self._signal_seq += 1
            self._signals = []
            self._signal_result = None
            self._signal_digest = None
            self.chart.set_signals([])
            self.signal_label.setText("策略信号：尚未加载 K 线")
            return
        frame = self._closed_bars(series)
        if len(frame) == 0:
            self._signal_seq += 1
            self._signals = []
            self._signal_result = None
            self._signal_digest = None
            self.chart.set_signals([])
            self.signal_label.setText("策略信号：当前区间没有已收盘 K 线")
            return
        strategy_code = self._selected_strategy_override()
        digest = (
            series.symbol,
            series.period,
            strategy_code,
            len(frame),
            frame.index[-1],
            float(frame["close"].iloc[-1]),
        )
        if not force and digest == self._signal_digest:
            return
        self._signal_seq += 1
        seq = self._signal_seq
        self._signal_digest = digest
        self._signals = []
        self._signal_result = None
        self.chart.set_signals([])
        self.signal_label.setText(
            f"策略信号：正在按当前策略回放 {series.symbol} {period_label(series.period)}…"
        )
        cfg = dict(self.context.cfg or self._cfg or {})
        symbol = series.symbol
        period = series.period
        bars = frame.copy()

        def work() -> None:
            try:
                warmup = load_local_warmup_bars(cfg, symbol, period, bars.index[0])
                result = replay_signals(
                    cfg,
                    symbol,
                    period,
                    bars,
                    warmup_bars=warmup,
                    cancel=lambda: self._shutting_down or seq != self._signal_seq,
                    strategy_engine=strategy_code or None,
                )
            except Exception as exc:  # noqa: BLE001 - 回放异常只回显，不崩界面
                logger.exception("K线图策略信号回放失败")
                result = SignalReplayResult(symbol=symbol, period=period, error=str(exc))
            try:
                self.context.post_to_main(lambda: self._apply_signal_result(seq, result))
            except Exception as exc:  # noqa: BLE001
                logger.debug("K线信号结果无法排回主线程: {}", exc)

        threading.Thread(target=work, name="qt-chart-signals", daemon=True).start()

    def _apply_signal_result(self, seq: int, result: SignalReplayResult) -> None:
        if self._shutting_down or seq != self._signal_seq:
            return
        self._signal_result = result
        self._signals = list(result.signals or [])
        self.chart.set_signals(self._signals)
        summary = result.summary_text()
        self.signal_label.setText(summary)
        self.signal_check.setToolTip(summary)
        if result.error:
            # 失败后允许下次重新加载/刷新时重试。
            self._signal_digest = None

    def _default_symbol(self) -> str:
        trade = self._cfg.get("trade") or {}
        symbol = str(trade.get("symbol") or "").strip()
        if symbol:
            return symbol
        candidates = [item for item in symbols_from_cfg(self._cfg) if item]
        return candidates[0] if candidates else ""

    # ---------- 页面设置持久化 ----------
    def _page_state_path(self) -> Path:
        return self.context.root_dir / "data" / "chart_page_state.json"

    def _load_page_state(self) -> dict[str, Any]:
        if self._initial_state_override is not None:
            return copy.deepcopy(self._initial_state_override)
        path = self._page_state_path()
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - 状态文件损坏不影响启动
            logger.warning("读取K线图页配置失败: {}", exc)
            return {}
        return data if isinstance(data, dict) else {}

    def _collect_page_state(self) -> dict[str, Any]:
        return {
            "version": 1,
            "saved_at": datetime.now().isoformat(timespec="seconds"),
            "symbol": self._current_symbol(),
            "period": self._current_period(),
            "strategy": self._selected_strategy_override(),
            "range_days": self._range_days(),
            "indicators": list(self.selected_indicators()),
            "indicator_config": self.indicator_config(),
            "strategy_signals": bool(self.signal_check.isChecked()),
        }

    def export_state(self) -> dict[str, Any]:
        """当前页控件快照，用于弹出独立窗口时复制一份初始设置。"""
        return self._collect_page_state()

    def _schedule_save_state(self) -> None:
        if self._shutting_down or not hasattr(self, "_state_save_timer"):
            return
        self._state_save_timer.start()

    def _save_page_state(self) -> None:
        if not self._persist_state:
            return
        if not hasattr(self, "symbol_box") or not hasattr(self, "signal_check"):
            return
        try:
            state = self._collect_page_state()
            path = self._page_state_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(
                json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            tmp.replace(path)
        except Exception as exc:  # noqa: BLE001 - 保存失败只记日志，不打断看图
            logger.debug("保存K线图页配置失败: {}", exc)

    def _on_symbol_edit_finished(self) -> None:
        current = self._current_symbol()
        if current and current != (self._series.symbol if self._series else ""):
            self.load_chart(reset_view=True)

    def _reload_from_controls(self) -> None:
        if self._shutting_down:
            return
        self.load_chart(reset_view=True)

    # ---------- 连接柜台 / 关注盘口（原交易台功能） ----------
    def _say(self, text: str) -> None:
        self.trade_panel.notify(text)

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

    def _resident_trader(self) -> CtpTrader | None:
        if not bool(getattr(self.context, "running", False)):
            return None
        bot = getattr(getattr(self.context, "worker", None), "bot", None)
        trader = getattr(bot, "trader", None)
        return trader if trader is not None else None

    def _check_attached(self) -> None:
        if not self._attached_resident:
            return
        if self._resident_trader() is self.trader:
            return
        self._attached_resident = False
        self._stop_market()
        self.trader = None
        self.context.desk_session = None
        self.trade_panel.kind_combo.setEnabled(True)
        self._say("常驻已停止，柜台连接已断开。")

    def _stop_market(self) -> None:
        if self.md is None:
            return
        old_md = self.md
        feed = self._quote_feed
        if feed is not None:
            unregister = getattr(feed, "unregister_source", None)
            clear = getattr(feed, "clear_owner", None)
            if callable(unregister):
                try:
                    unregister(self._quote_owner, old_md)
                except Exception:  # noqa: BLE001 - 清理不抛
                    pass
            if callable(clear):
                for owner in (self._quote_owner, self._watch_owner):
                    try:
                        clear(owner)
                    except Exception:  # noqa: BLE001 - 清理不抛
                        pass
        try:
            old_md.close()
        except Exception as exc:  # noqa: BLE001
            logger.warning("关闭行情连接失败: {}", exc)
        self.md = None
        self._followed_symbols = ()

    def _drop_session(self, force: bool = False) -> str:
        """换账号/启动常驻前断开本页自己的连接；接管常驻的连接不能关。"""
        if self._session_busy and not force:
            return "K线图还在等柜台回应，请等日志出现结果后再启动常驻。"
        self._stop_market()
        if self._attached_resident:
            self.trader = None
            self._attached_resident = False
            self.context.desk_session = None
            self.context.desk_login_busy = False
            self.trade_panel.kind_combo.setEnabled(True)
            return ""
        if self.trader is not None:
            try:
                self.trader.shutdown()
            except Exception as exc:  # noqa: BLE001
                logger.warning("关闭K线图柜台连接失败: {}", exc)
            self.trader = None
        self.context.desk_session = None
        self.context.desk_login_busy = False
        self.trade_panel.kind_combo.setEnabled(True)
        return ""

    def _on_kind_change(self) -> None:
        if self._attached_resident:
            self._say("正在看常驻柜台，不能在这里换操作账。要换请先停止常驻。")
            trader = self.trader
            if trader is not None:
                self.trade_panel.kind_combo.blockSignals(True)
                self.trade_panel.kind_combo.setCurrentText(self._trader_label(trader))
                self.trade_panel.kind_combo.blockSignals(False)
            return
        mode = self.trade_panel.selected_mode()
        if self.trader is not None and self._settings_mode(self.trader) != mode:
            self._drop_session()
            self._say(f"已改成{self._mode_label(mode)}，换账后请重新点「连接登录」。")

    def _ensure(self) -> CtpTrader | None:
        if self._attached_resident and self.trader is not None:
            return self.trader
        if bool(getattr(self.context, "running", False)):
            self._try_attach_resident()
            if self._attached_resident and self.trader is not None:
                return self.trader
            self._say("常驻正在登录柜台，完成后会自动接入。")
            return None
        mode = self.trade_panel.selected_mode()
        if self.trader is not None:
            if self._settings_mode(self.trader) == mode:
                return self.trader
            self._drop_session()
        cfg = load_runtime_config()
        if mode == "self_test":
            from src.account.session import resolve_session

            session = resolve_session(
                self.context.root_dir,
                cfg,
                account_id=ta.SELF_TEST_ACCOUNT_ID,
            )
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
        self.context.desk_session = self.trader
        return self.trader

    def _need_login(self) -> CtpTrader | None:
        trader = self._ensure()
        if trader is None:
            return None
        session = getattr(getattr(trader, "gateway", None), "session", None)
        if not bool(getattr(session, "ready", False)):
            self._say("请先点「连接登录」。")
            return None
        return trader

    def _try_attach_resident(self) -> None:
        if self._attached_resident:
            current = self._resident_trader()
            if current is self.trader:
                return
            self._attached_resident = False
            self._stop_market()
            self.trader = None
            self.context.desk_session = None
            self.trade_panel.kind_combo.setEnabled(True)
        trader = self._resident_trader()
        if trader is None:
            return
        if self.trader is not None and self.trader is not trader:
            if self._drop_session():
                return
        self.trader = trader
        self._attached_resident = True
        self.context.desk_session = None
        self.trade_panel.kind_combo.blockSignals(True)
        self.trade_panel.kind_combo.setCurrentText(self._trader_label(trader))
        self.trade_panel.kind_combo.blockSignals(False)
        self.trade_panel.kind_combo.setEnabled(False)
        self._say(
            "已接到常驻正在用的柜台，不再重新登录。资金、持仓、委托、成交跟这一条连接。"
            "这里点买开卖开也会真下单，请小心。"
        )
        session = getattr(getattr(trader, "gateway", None), "session", None)
        if session is not None and bool(getattr(session, "ready", False)):
            self._sync_attached_desk(trader)
            return
        QTimer.singleShot(400, lambda: self._wait_resident_ready(0))

    def _wait_resident_ready(self, tries: int) -> None:
        if not self._attached_resident or self._shutting_down:
            return
        trader = self.trader
        session = getattr(getattr(trader, "gateway", None), "session", None) if trader else None
        if trader is not None and session is not None and bool(getattr(session, "ready", False)):
            self._sync_attached_desk(trader)
            return
        if tries >= 40:
            self._say("常驻还没登录完成。等顶栏变成「CTP 已连接」后再点「刷新持仓」。")
            return
        QTimer.singleShot(400, lambda: self._wait_resident_ready(tries + 1))

    def _sync_attached_desk(self, trader: CtpTrader) -> None:
        gateway = getattr(trader, "gateway", None)
        activity = getattr(gateway, "activity", None)
        counted = len(getattr(getattr(gateway, "table", None), "orders", {}) or {})
        sync = getattr(activity, "sync_from_broker_count", None)
        if callable(sync):
            try:
                sync(counted)
            except Exception:  # noqa: BLE001
                pass
        symbol = self._quote_symbol or self._current_symbol()
        symbols = self._watch_symbols()

        def work() -> None:
            self._load_price_band(trader, symbol)
            for name in ("fetch_account_snapshot", "fetch_working_orders", "fetch_trades"):
                fetch = getattr(trader, name, None)
                if callable(fetch):
                    ok, text = fetch()
                    self._say(text if ok else ("查询失败：" + text))
            self._open_market(trader, symbols, symbol)
            self.context.post_to_main(self._refresh_quote)

        self._run_session_bg("正在同步常驻柜台的资金、持仓和委托。", work)

    def _ensure_counter(self) -> None:
        from src.qt_ui.widgets.sim_counter import counter_for

        counter_for(self.context).start()

    def _connect(self) -> None:
        if self._session_busy:
            self._say("上一步还没结束，请等日志出现结果。")
            return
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
        if bool(getattr(self.context, "running", False)):
            self._say("常驻正在启动或登录柜台。要单独登录，请先到「运行」页停止常驻。")
            return
        trader = self._ensure()
        if trader is None:
            return
        symbol = self._quote_symbol or self._current_symbol()
        symbols = self._watch_symbols()
        self._say(f"准备用{self._mode_label(self._settings_mode(trader))}登录 {trader.settings.user_id}")
        # 后台任务还没把 session.phase 推到 connected 前，启动常驻也必须看到这里正在登录。
        self.context.desk_login_busy = True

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
            time.sleep(0.2)
            self._load_price_band(trader, symbol)
            for name in ("fetch_account_snapshot", "fetch_working_orders", "fetch_trades"):
                fetch = getattr(trader, name, None)
                if callable(fetch):
                    ok, text = fetch()
                    self._say(text if ok else ("查询失败：" + text))
            self._open_market(trader, symbols, symbol)
            self.context.post_to_main(self._refresh_quote)

        self._run_session_bg("正在连接柜台，请稍等。窗口不会卡住。", work)

    def _run_session_bg(self, waiting: str, work: Callable[[], None]) -> None:
        if self._session_busy:
            self._say("上一步还没结束，请等日志出现结果。")
            return
        self._session_busy = True
        self.trade_panel.set_page_busy(True)
        self._say(waiting)

        def job() -> None:
            try:
                work()
            except Exception as exc:  # noqa: BLE001 - 柜台异常只回显，不让界面崩
                logger.exception("K线图柜台后台任务失败")
                self._say(f"出错了：{exc}")
            finally:
                try:
                    self.context.post_to_main(self._finish_session_bg)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("柜台回主线程失败: {}", exc)

        threading.Thread(target=job, name="qt-chart-session", daemon=True).start()

    def _finish_session_bg(self) -> None:
        self._session_busy = False
        self.context.desk_login_busy = False
        if not self._shutting_down:
            self.trade_panel.set_page_busy(False)
            self._refresh_quote()

    # ---------- 当前合约行情订阅 ----------
    def _watch_symbols(self) -> list[str]:
        """K 线图页只订阅当前图表合约；全策略腿行情由行情总览页维护。"""
        symbols: list[str] = []
        seen: set[str] = set()
        for item in (self._quote_symbol, self._current_symbol()):
            text = str(item or "").strip()
            key = symbol_key(text)
            if text and key and key not in seen:
                seen.add(key)
                symbols.append(text)
        return symbols

    def _open_market(self, trader: CtpTrader, symbols: list[str], symbol: str) -> None:
        if trader.settings.is_self_test:
            if self.md is not None:
                self._stop_market()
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
        register = getattr(self._quote_feed, "register_source", None)
        if callable(register):
            try:
                register(self._quote_owner, self.md)
            except Exception as exc:  # noqa: BLE001
                logger.debug("登记图表行情源失败: {}", exc)
        self._follow_symbols_list(trader, symbols)
        if symbol:
            self._load_price_band(trader, symbol)

    def _follow_symbols_list(self, trader: CtpTrader, symbols: list[str]) -> None:
        if self.md is None or not symbols:
            return
        feed = self._quote_feed
        update = getattr(feed, "update_symbols", None)
        if callable(update):
            try:
                symbols = update(self._watch_owner, symbols)
            except Exception as exc:  # noqa: BLE001
                logger.debug("合并关注合约失败: {}", exc)
        key = tuple(symbol_key(symbol) for symbol in symbols)
        if key == self._followed_symbols:
            return
        ok, message = self.md.subscribe_many(symbols)
        if ok:
            self._followed_symbols = key
        self._say(message if ok else ("订阅失败：" + message))

    def _load_price_band(self, trader: CtpTrader, symbol: str = "") -> None:
        name = (symbol or self._quote_symbol or self._current_symbol() or "fu2701").strip()
        query = getattr(getattr(trader, "gateway", None), "query_price_band", None)
        if not callable(query):
            return
        ok, text = query(name)
        if not ok:
            self._say(text)
            return
        band = dict(getattr(trader.gateway, "_instrument", {}) or {})
        if not str(band.get("symbol") or "").strip():
            band["symbol"] = name
        self._band_quotes[symbol_key(str(band.get("symbol") or name))] = dict(band)
        md = self.md
        if md is not None:
            try:
                md.apply_tick(band, replace_empty=False)
            except Exception as exc:  # noqa: BLE001
                logger.debug("快照补涨跌停失败: {}", exc)
        try:
            self.context.post_to_main(self._refresh_quote)
        except Exception:  # noqa: BLE001
            pass

    def _resub(self, symbols: list[str] | None = None) -> None:
        trader = self._need_login()
        if trader is None:
            return
        target = list(symbols) if symbols is not None else self._watch_symbols()
        symbol = self._quote_symbol or self._current_symbol()

        def work() -> None:
            self._follow_symbols_list(trader, target)
            self._load_price_band(trader, symbol)

        self._run_session_bg("正在订阅行情。", work)

    def subscribe_overview_symbols(self, symbols: list[str]) -> str:
        """行情总览页「订阅行情」：复用 K 线页柜台连接，追加订阅总览页合约。"""
        self._try_attach_resident()
        trader = self.trader
        session = (
            getattr(getattr(trader, "gateway", None), "session", None)
            if trader is not None
            else None
        )
        if trader is None or session is None or not bool(getattr(session, "ready", False)):
            return (
                "还没有行情连接：请到「K线图」页操作台点「连接登录」，"
                "或先在「运行」页启动常驻，连接后本页会自动订阅。"
            )
        self._resub(list(symbols))
        return f"正在订阅行情：共 {len(symbols)} 个合约。"

    def _sub_diagnose(self, symbols: list[str] | None = None) -> str:
        if self.md is None:
            text = "还没有行情连接。请先连接登录，再点订阅行情。"
            self._say(text)
            return text
        target = list(symbols) if symbols is not None else self._watch_symbols()
        if not target:
            text = "盘口和上方合约都是空的，没有可诊断的订阅。"
            self._say(text)
            return text
        status = dict(getattr(self.md, "sub_status", {}) or {})
        lines = [f"订阅诊断（{len(target)} 个合约）："]
        for symbol in target:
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
        text = "\n".join(lines)
        self._say(text)
        return text

    def diagnose_overview_symbols(self, symbols: list[str]) -> str:
        return self._sub_diagnose(list(symbols))

    def apply_overview_price_click(self, symbol: str, price_text: str) -> str:
        text = symbol.strip()
        if text and symbol_key(text) != symbol_key(self._current_symbol()):
            self.symbol_box.setCurrentText(text)
            self.load_chart(symbol=text, reset_view=True)
        self.trade_panel.fill_price(price_text)
        message = (
            f"已切到 {text or self._current_symbol()}，"
            f"并把盘口价 {price_text} 填入下单价格"
        )
        self.hover_label.setText(message)
        return message

    # ---------- 操作台独立窗口 ----------
    def _show_trade_desk(self, *, reset_position: bool = True) -> None:
        desk = getattr(self, "trade_desk", None)
        if desk is None:
            return
        host = self.window()
        if host is None:
            return
        desk.attach_to(host)
        desk.show_at_bottom(reset_position=reset_position)
        self._update_trade_desk_button()

    def _update_trade_desk_button(self) -> None:
        desk = getattr(self, "trade_desk", None)
        collapsed = bool(getattr(desk, "collapsed", False))
        btn = getattr(self, "trade_desk_btn", None)
        if btn is None:
            return
        btn.setText("恢复" if collapsed else "操作台")
        btn.setToolTip(
            "恢复已最小化的操作台窗口"
            if collapsed
            else "打开/收起独立操作台窗口；可拖动并调整大小"
        )
        btn.setProperty("restore", collapsed)
        style = btn.style()
        if style is not None:
            style.unpolish(btn)
            style.polish(btn)

    def _on_trade_desk_collapsed(self, collapsed: bool) -> None:
        _ = collapsed
        self._update_trade_desk_button()

    def _toggle_trade_desk(self) -> None:
        desk = getattr(self, "trade_desk", None)
        if desk is None:
            return
        if bool(getattr(desk, "collapsed", False)):
            self._restore_trade_desk()
            return
        if desk.isVisible():
            desk.hide()
            return
        self._show_trade_desk(reset_position=not desk.geometry_initialized)

    def _restore_trade_desk(self) -> None:
        desk = getattr(self, "trade_desk", None)
        if desk is None:
            return
        if not desk.geometry_initialized:
            self._show_trade_desk(reset_position=True)
            return
        desk.restore_from_bar()
        self._update_trade_desk_button()

    # ---------- 弹出独立窗口 ----------
    def _open_float_window(self) -> Any:
        """把当前图表弹出为独立窗口；每个窗口拥有自己的合约/周期/策略控件。"""
        host = self.window() or self
        owner = f"chart_float_{next(_FLOAT_OWNER_SEQ)}"
        window = KlineFloatWindow(
            self.context,
            initial_state=self.export_state(),
            quote_feed=self._quote_feed,
            quote_owner=owner,
            parent=host,
        )
        self._float_windows.append(window)
        window.finished.connect(
            lambda _result, target=window: self._on_float_closed(target)
        )
        geo = host.frameGeometry()
        offset = 28 + 26 * (self._float_offset % 6)
        self._float_offset += 1
        if geo.width() > 0 and geo.height() > 0:
            window.move(geo.left() + offset, geo.top() + offset)
        window.show()
        window.raise_()
        window.activateWindow()
        return window

    def _on_float_closed(self, window: Any) -> None:
        if window in self._float_windows:
            self._float_windows.remove(window)
        window.deleteLater()

    # ---------- 对外操作 ----------
    def on_show(self) -> None:
        """首次切到本页时自动读取本地数据；之后切换页面不重复加载。"""
        self._try_attach_resident()
        self._quote_timer.start()
        self._refresh_quote()
        if not self._loaded and not self._loading and not self._shutting_down:
            self.load_chart(reset_view=True)

    def showEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self._try_attach_resident()
        self._quote_timer.start()
        self._refresh_quote()
        if self._trade_desk_was_open:
            desk = getattr(self, "trade_desk", None)
            if self._trade_desk_was_collapsed and desk is not None:
                desk.mark_collapsed()
                self._update_trade_desk_button()
            else:
                self._show_trade_desk(reset_position=False)

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        desk = getattr(self, "trade_desk", None)
        if desk is not None:
            self._trade_desk_was_collapsed = bool(getattr(desk, "collapsed", False))
            self._trade_desk_was_open = bool(desk.isVisible()) or self._trade_desk_was_collapsed
            desk.hide()
        dialog = getattr(self, "_indicator_dialog", None)
        if dialog is not None and dialog.isVisible():
            dialog.hide()
        self._quote_timer.stop()
        super().hideEvent(event)

    def shutdown(self) -> None:
        if not self._shutting_down:
            try:
                self._save_page_state()
            except Exception as exc:  # noqa: BLE001 - 关窗保存失败不能拦住收尾
                logger.debug("关闭时保存K线图页配置失败: {}", exc)
        self._shutting_down = True
        self._state_save_timer.stop()
        self._signal_seq += 1
        self._quote_timer.stop()
        self._drop_session(force=True)
        self.trade_panel.shutdown()
        desk = getattr(self, "trade_desk", None)
        if desk is not None:
            self._trade_desk_was_open = False
            desk.hide()
            desk.deleteLater()
        self._clear_indicator_dialog()
        for window in list(self._float_windows):
            try:
                window.close()
            except Exception as exc:  # noqa: BLE001
                logger.debug("关闭K线独立窗口失败: {}", exc)
        self._float_windows.clear()
        if self._floating:
            clear = getattr(self._quote_feed, "clear_owner", None)
            if callable(clear):
                for owner in (self._quote_owner, self._watch_owner):
                    try:
                        clear(owner)
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("清理独立窗口行情订阅失败: {}", exc)
        for service in (self._local_service, self._remote_service):
            if service is not None:
                try:
                    service.shutdown()
                except Exception as exc:  # noqa: BLE001 - 关窗收尾不能抛
                    logger.debug("关闭K线补全服务失败: {}", exc)

    def _current_symbol(self) -> str:
        return str(self.symbol_box.currentText() or "").strip()

    def _current_period(self) -> str:
        text = str(self.period_box.currentText() or "15").strip()
        return canonical_period(text or "15")

    def _range_days(self) -> int:
        index = self.range_box.currentIndex()
        if 0 <= index < len(RANGE_DAYS):
            return RANGE_DAYS[index][1]
        return RANGE_DAYS[DEFAULT_RANGE_INDEX][1]

    def _date_range(self) -> tuple[pd.Timestamp, pd.Timestamp]:
        end = pd.Timestamp.now().floor("s")
        start = end - pd.Timedelta(days=self._range_days())
        return start, end

    def _get_local_service(self) -> ChartBackfillService:
        if self._local_service is None:
            self._cfg = dict(self.context.cfg or {})
            self._local_service = ChartBackfillService(
                self._cfg,
                sources=default_history_sources(self._cfg, include_remote=False),
            )
        return self._local_service

    def _get_remote_service(self) -> ChartBackfillService:
        if self._remote_service is None:
            self._cfg = dict(self.context.cfg or {})
            self._remote_service = ChartBackfillService(self._cfg)
        return self._remote_service

    def load_chart(
        self,
        symbol: str | None = None,
        period: str | None = None,
        start: Any = None,
        end: Any = None,
        *,
        reset_view: bool = True,
    ) -> None:
        """加载指定合约/周期/区间的本地 K 线；start/end 不传时按「区间」下拉计算。"""
        if self._shutting_down:
            return
        symbol_text = str(symbol if symbol is not None else self._current_symbol()).strip()
        if not symbol_text:
            self.status_label.setText("请先填写合约，例如 fu2701")
            return
        code = canonical_period(period) if period is not None else self._current_period()
        self._sync_controls(symbol_text, code)
        self._schedule_save_state()
        self._live_builder = LiveBarBuilder(
            symbol_text,
            code,
            self._cfg,
            include_night=self._include_night,
        )
        self._live_state_sig = None
        self._quote_row_sig = ""
        self._bind_quote_symbol(symbol_text)
        if start is None or end is None:
            start_ts, end_ts = self._date_range()
        else:
            start_ts, end_ts = pd.Timestamp(start), pd.Timestamp(end)
        self._current_range = (start_ts, end_ts)

        self._request_seq += 1
        seq = self._request_seq
        self._cancel_current_job()
        self._loading = True
        self.load_btn.setEnabled(False)
        self.backfill_btn.setEnabled(False)
        self.status_label.setText(f"正在读取 {symbol_text} {period_label(code)} 本地缓存…")
        service = self._get_local_service()
        try:
            job_id = service.submit(
                symbol_text,
                code,
                start_ts,
                end_ts,
                on_done=lambda result: self._deliver_result(seq, result, reset_view),
            )
        except RuntimeError:
            # 服务已 shutdown（页面关闭中），直接忽略。
            return
        self._current_job_id = job_id
        self._current_service = service

    def _sync_controls(self, symbol: str, period: str) -> None:
        if self._current_symbol() != symbol:
            self.symbol_box.blockSignals(True)
            self.symbol_box.setCurrentText(symbol)
            self.symbol_box.blockSignals(False)
        label = period_label(period)
        if self.period_box.currentText() != label:
            self.period_box.blockSignals(True)
            if self.period_box.findText(label) < 0:
                self.period_box.addItem(label)
            self.period_box.setCurrentText(label)
            self.period_box.blockSignals(False)

    def _on_backfill(self) -> None:
        if self._shutting_down or self._loading:
            return
        if self._series is None or self._current_range is None:
            self.load_chart(reset_view=True)
            return
        if self._series.complete:
            self.status_label.setText("当前区间没有缺口，无需补全")
            return
        symbol = self._series.symbol
        period = self._series.period
        start, end = self._current_range
        self._request_seq += 1
        seq = self._request_seq
        self._cancel_current_job()
        self._loading = True
        self.load_btn.setEnabled(False)
        self.backfill_btn.setEnabled(False)
        self.status_label.setText(f"正在后台补全 {symbol} {period_label(period)} 缺口…")
        service = self._get_remote_service()
        try:
            job_id = service.submit(
                symbol,
                period,
                start,
                end,
                on_done=lambda result: self._deliver_result(seq, result, False),
            )
        except RuntimeError:
            return
        self._current_job_id = job_id
        self._current_service = service

    def _cancel_current_job(self) -> None:
        if self._current_job_id is not None and self._current_service is not None:
            try:
                self._current_service.cancel(self._current_job_id)
            except Exception:  # noqa: BLE001
                pass
        self._current_job_id = None
        self._current_service = None

    # ---------- 后台结果回到界面 ----------
    def _deliver_result(self, seq: int, result: BackfillResult, reset_view: bool) -> None:
        def deliver() -> None:
            self._apply_result(seq, result, reset_view)

        try:
            self.context.post_to_main(deliver)
        except Exception as exc:  # noqa: BLE001 - 窗口已销毁或事件循环退出
            logger.debug("K线结果无法排回主线程: {}", exc)

    def _apply_result(self, seq: int, result: BackfillResult, reset_view: bool) -> None:
        if self._shutting_down or seq != self._request_seq:
            return
        self._loading = False
        self._current_job_id = None
        self._current_service = None
        self._last_result = result
        if result.error:
            self.load_btn.setEnabled(True)
            self.backfill_btn.setEnabled(self._series is not None and not self._series.complete)
            self.status_label.setText(f"加载失败：{result.error}")
            return
        self._loaded = True
        self._series = self._overlay_live_series(result.series)
        self.chart.set_series(self._series, reset_view=reset_view)
        self._apply_indicators()
        self._refresh_signals()
        self._update_status(result)
        self.load_btn.setEnabled(True)
        self.backfill_btn.setEnabled(not self._series.complete)
        if result.cancelled:
            logger.debug("K线{}补全被取消", result.job_id)
        self.hover_label.setText("鼠标移到K线上查看开高低收、成交量与持仓量")

    def show_series(self, series: ChartSeries, *, reset_view: bool = True) -> None:
        """直接展示一份已构建的时间槽序列（后续实时更新/测试用）。"""
        self._series = series
        self._current_range = (series.start, series.end)
        self._live_builder = LiveBarBuilder(
            series.symbol,
            series.period,
            self._cfg,
            include_night=self._include_night,
        )
        self._live_state_sig = None
        self._quote_row_sig = ""
        self._bind_quote_symbol(series.symbol)
        self._last_result = None
        self._loaded = True
        self._request_seq += 1
        self._loading = False
        self.chart.set_series(series, reset_view=reset_view)
        self._apply_indicators()
        self._refresh_signals()
        self.load_btn.setEnabled(True)
        self.backfill_btn.setEnabled(not series.complete)
        self._update_status(None)
        self.hover_label.setText("鼠标移到K线上查看开高低收、成交量与持仓量")

    def _update_status(self, result: BackfillResult | None) -> None:
        series = self._series
        if series is None:
            self.status_label.setText("尚未加载")
            return
        parts = [
            f"{series.symbol} {period_label(series.period)}",
            f"{series.start.strftime('%Y-%m-%d %H:%M')} ~ {series.end.strftime('%Y-%m-%d %H:%M')}",
            f"应有 {series.expected_n} 根",
            f"已有 {series.have_n}",
            f"缺 {series.missing_n}",
        ]
        if series.gaps:
            parts.append(f"缺口 {len(series.gaps)} 段")
        if series.forming_slot is not None:
            parts.append("形成中 1 根（实时）")
        if series.off_grid_n:
            parts.append(f"槽外 {series.off_grid_n}")
        if result is not None:
            if result.added_n:
                parts.append(f"本次补入 {result.added_n}")
            if result.attempts:
                detail = []
                for attempt in result.attempts:
                    if attempt.error:
                        detail.append(f"{attempt.source}失败")
                    elif attempt.read_n:
                        detail.append(f"{attempt.source}+{attempt.added_n}")
                if detail:
                    parts.append("来源 " + " ".join(detail))
            if result.cancelled:
                parts.append("已取消")
        self.status_label.setText(" · ".join(parts))

    # ---------- 共享行情（盘口） ----------
    def _bind_quote_symbol(self, symbol: str) -> None:
        text = str(symbol or "").strip()
        if not text:
            return
        if text != self._quote_symbol:
            self._quote_symbol = text
            self._quote_sig = None
            self.quote_panel.set_symbol(text)
            self.trade_panel.set_symbol(text)
        request = getattr(self._quote_feed, "request_symbols", None)
        if callable(request):
            try:
                request(self._quote_owner, [text])
            except Exception as exc:  # noqa: BLE001 - 订阅失败不影响看图
                logger.debug("图表页请求行情订阅失败: {}", exc)
        self._refresh_quote()

    @staticmethod
    def _position_side(value: Any) -> str:
        text = str(value or "").strip().lower()
        if text in {"long", "buy", "多", "买"}:
            return "long"
        if text in {"short", "sell", "空", "卖"}:
            return "short"
        return ""

    @staticmethod
    def _symbol_multiplier(symbol: str, multipliers: dict[str, float]) -> float:
        key = symbol_key(symbol).lower()
        letters = "".join(ch for ch in key if ch.isalpha())
        try:
            value = float(
                multipliers.get(key)
                or multipliers.get(letters)
                or DEFAULT_MULTIPLIER
            )
        except (TypeError, ValueError):
            value = DEFAULT_MULTIPLIER
        return value if value > 0 else DEFAULT_MULTIPLIER

    def _collect_position_markers(self, symbol: str) -> list[dict[str, Any]]:
        """当前图表合约的持仓线：开仓均价实线 + 止损虚线。"""
        key = symbol_key(symbol).lower()
        if not key:
            return []
        multipliers = multiplier_map(self.context.cfg)
        multiplier = self._symbol_multiplier(symbol, multipliers)
        stops: dict[str, float] = {}
        fallback: dict[str, tuple[int, float]] = {}

        # 1) 常驻程序持仓：移动止损/开仓止损最新。
        if bool(getattr(self.context, "running", False)):
            worker = getattr(self.context, "worker", None)
            snapshot_fn = getattr(worker, "positions_snapshot", None)
            if callable(snapshot_fn):
                try:
                    snapshot = snapshot_fn() or {}
                except Exception as exc:  # noqa: BLE001 - 快照失败只影响持仓画线
                    logger.debug("读取程序持仓快照失败: {}", exc)
                    snapshot = {}
                if isinstance(snapshot, dict):
                    for sym, row in snapshot.items():
                        if not isinstance(row, dict):
                            continue
                        if symbol_key(str(sym)).lower() != key:
                            continue
                        side = self._position_side(row.get("side"))
                        if not side:
                            continue
                        try:
                            lots = int(row.get("volume") or 0)
                            entry = float(row.get("entry_price") or 0)
                            stop = float(row.get("stop_price") or 0)
                        except (TypeError, ValueError):
                            continue
                        if stop > 0:
                            stops.setdefault(side, stop)
                        if lots > 0 and entry > 0:
                            fallback.setdefault(side, (lots, entry))

        # 2) 当前账本持仓：补充账本里记录的止损/成本。
        try:
            active_id = load_active_id(self.context.root_dir)
            book = load_named_book(self.context.root_dir, active_id) if active_id else None
            if isinstance(book, dict):
                for row in open_position_rows(book, multipliers):
                    if symbol_key(str(row.get("symbol") or "")).lower() != key:
                        continue
                    side = self._position_side(row.get("side"))
                    if not side:
                        continue
                    try:
                        lots = int(row.get("volume") or 0)
                        entry = float(row.get("entry_price") or 0)
                        stop = float(row.get("stop_price") or 0)
                    except (TypeError, ValueError):
                        continue
                    if stop > 0:
                        stops.setdefault(side, stop)
                    if lots > 0 and entry > 0:
                        fallback.setdefault(side, (lots, entry))
        except Exception as exc:  # noqa: BLE001 - 账本坏了不影响看图
            logger.debug("读取账本持仓失败: {}", exc)

        # 3) 已接通的柜台持仓优先：用开仓成本反推均价；柜台没给成本再用账本成本。
        lines: list[dict[str, Any]] = []
        view = self.trade_panel.position_view()
        if view is not None:
            sides = (
                (
                    "long",
                    int(getattr(view, "long_lots", 0) or 0),
                    float(getattr(view, "long_open_cost", 0) or 0),
                ),
                (
                    "short",
                    int(getattr(view, "short_lots", 0) or 0),
                    float(getattr(view, "short_open_cost", 0) or 0),
                ),
            )
            for side, lots, open_cost in sides:
                if lots <= 0:
                    continue
                avg = position_avg_price(open_cost, lots, multiplier)
                if (avg is None or avg <= 0) and side in fallback:
                    avg = fallback[side][1]
                if avg is not None and avg > 0:
                    lines.append(
                        {
                            "side": side,
                            "lots": lots,
                            "price": avg,
                            "stop": stops.get(side, 0.0),
                        }
                    )
        if lines:
            return lines

        # 4) 没有柜台连接或柜台暂未同步时，用程序/账本持仓兜底。
        for side in ("long", "short"):
            item = fallback.get(side)
            if item is None or item[0] <= 0 or item[1] <= 0:
                continue
            lines.append(
                {
                    "side": side,
                    "lots": item[0],
                    "price": item[1],
                    "stop": stops.get(side, 0.0),
                }
            )
        return lines

    def _refresh_position_markers(self, symbol: str) -> None:
        chart = getattr(self, "chart", None)
        if chart is None:
            return
        try:
            chart.set_position_markers(self._collect_position_markers(symbol))
        except Exception as exc:  # noqa: BLE001 - 持仓画线失败不影响 K 线
            logger.debug("刷新持仓线失败: {}", exc)

    def _refresh_quote(self) -> None:
        if self._shutting_down:
            return
        self._check_attached()
        if not self._attached_resident and bool(getattr(self.context, "running", False)):
            self._try_attach_resident()
        feed = self._quote_feed
        discover = getattr(feed, "discover", None)
        if callable(discover):
            try:
                discover(self.context)
            except Exception as exc:  # noqa: BLE001
                logger.debug("发现共享行情源失败: {}", exc)
        symbol = self._series.symbol if self._series is not None else self._quote_symbol
        if not symbol:
            symbol = self._current_symbol()
        if not symbol:
            return
        ensure = getattr(feed, "ensure_symbols", None)
        if callable(ensure):
            try:
                ensure(self._quote_owner)
            except Exception as exc:  # noqa: BLE001
                logger.debug("补订图表页行情失败: {}", exc)
        row = None
        stale = 9999.0
        source = ""
        try:
            row = feed.latest_for(symbol)
            stale = float(feed.stale_seconds_for(symbol))
            source_name = getattr(feed, "source_name_for", None)
            source = str(source_name(symbol) or "") if callable(source_name) else ""
        except Exception as exc:  # noqa: BLE001
            logger.debug("读取共享行情失败: {}", exc)
        if row is None:
            band = self._band_quotes.get(symbol_key(symbol))
            if band:
                row = dict(band)
                stale = 0.0
                source = "自测柜台"
        now = pd.Timestamp.now()
        row_signature = repr(row) if row else ""
        if row_signature != self._quote_row_sig:
            self._quote_row_sig = row_signature
            if row is not None:
                self._process_live_quote(row, stale, now)
        self._check_live_finalize(now)

        self.trade_panel.set_symbol(symbol)
        self.trade_panel.set_quote(row, stale_seconds=stale)
        self.trade_panel.refresh_connection()
        self._refresh_position_markers(symbol)

        signature = (
            symbol,
            source,
            int(stale) if stale < 9999 else -1,
            row_signature,
        )
        if signature == self._quote_sig:
            return
        self._quote_sig = signature
        self.quote_panel.set_quote(row, stale_seconds=stale, source_text=source)

    def _on_quote_price_clicked(self, price_text: str) -> None:
        self.trade_panel.fill_price(price_text)
        self.hover_label.setText(f"已把盘口价格 {price_text} 填入交易操作面板（手动价格）")

    # ---------- 实时形成中的 K 线 ----------
    def _process_live_quote(self, row: dict[str, Any], stale: float, now: pd.Timestamp) -> None:
        symbol = self._series.symbol if self._series is not None else self._quote_symbol
        if not symbol:
            symbol = self._current_symbol()
        period = self._series.period if self._series is not None else self._current_period()
        if not symbol or not period:
            return
        builder = self._live_builder
        if builder is None or builder.symbol != symbol or builder.period != period:
            builder = LiveBarBuilder(
                symbol,
                period,
                self._cfg,
                include_night=self._include_night,
            )
            self._live_builder = builder
            self._live_state_sig = None
        state = builder.update_quote(row, now=now, stale_seconds=stale)
        if state is None:
            return
        signature = (
            state.slot,
            state.open,
            state.high,
            state.low,
            state.close,
            state.volume,
            state.oi,
            state.ticks,
        )
        if signature == self._live_state_sig:
            return
        self._live_state_sig = signature
        self._apply_live_state(state)

    def _check_live_finalize(self, now: pd.Timestamp) -> None:
        builder = self._live_builder
        if builder is None:
            return
        finished = builder.finalize_if_overdue(now)
        if finished is None:
            return
        if self._series is not None and self._series.forming_slot == finished.slot:
            self._series = finalize_forming_bar(self._series)
            self.chart.set_series(self._series, reset_view=False)
            self._apply_indicators()
            self._refresh_signals()
            self._update_status(self._last_result)
        self._live_state_sig = None

    def _apply_live_state(self, state: LiveBarState) -> None:
        if self._series is None:
            return
        series = self._series
        if state.symbol != series.symbol or state.period != series.period:
            return
        if state.slot < series.start:
            return
        updated = apply_forming_bar(
            series,
            state.slot,
            state.to_bar(),
            cfg=self._cfg,
            include_night=self._include_night,
        )
        if updated is series:
            return
        self._series = updated
        self._current_range = (updated.start, updated.end)
        self.chart.set_series(updated, reset_view=False)
        self._apply_indicators()
        self._refresh_signals()
        self._update_status(self._last_result)

    def _overlay_live_series(self, series: ChartSeries) -> ChartSeries:
        base = series
        previous = self._series
        if (
            previous is not None
            and previous.symbol == series.symbol
            and previous.period == series.period
        ):
            # 历史缓存/补全结果未必包含刚由实时行情收线的柱子，只补回它缺的柱子。
            old_bars = previous.bars.loc[previous.present]
            candidates = old_bars.loc[old_bars.index.isin(series.slots)]
            if len(candidates):
                present_slots = series.slots[series.present.to_numpy(dtype=bool)]
                needed = candidates.loc[~candidates.index.isin(present_slots)]
                if len(needed):
                    base = merge_chart_series(series, needed, overwrite=False)
        builder = self._live_builder
        if builder is None or builder.current is None:
            return base
        state = builder.current
        if state.symbol != base.symbol or state.period != base.period:
            return base
        if state.slot < base.start:
            return base
        return apply_forming_bar(
            base,
            state.slot,
            state.to_bar(),
            cfg=self._cfg,
            include_night=self._include_night,
        )

    def _on_hover(self, payload: Any) -> None:
        if not isinstance(payload, dict):
            self.hover_label.setText("鼠标移到K线上查看开高低收、成交量与持仓量")
            return
        stamp = str(payload.get("time") or "")
        if not payload.get("present"):
            suffix = ""
            if self._series is not None:
                stamp_ts = pd.Timestamp(stamp)
                for gap in self._series.gaps:
                    if gap.start <= stamp_ts <= gap.end:
                        suffix = f"（缺口 {gap.count} 根）"
                        break
            self.hover_label.setText(f"{stamp} · 该槽位无K线{suffix}")
            return
        def fmt(value: Any) -> str:
            try:
                return f"{float(value):,.2f}"
            except (TypeError, ValueError):
                return "-"

        volume = payload.get("volume")
        oi = payload.get("oi")
        prefix = "形成中 · " if payload.get("forming") else ""
        extras: list[str] = []
        overlays = payload.get("overlays")
        if isinstance(overlays, dict) and overlays:
            extras.append(
                " ".join(f"{name} {fmt(value)}" for name, value in overlays.items())
            )
        signals = payload.get("signals")
        if isinstance(signals, list):
            for item in signals:
                if not isinstance(item, dict):
                    continue
                label = str(item.get("label") or "")
                text = f"信号 {label}"
                if item.get("price") is not None:
                    text += f" @{fmt(item.get('price'))}"
                reason = str(item.get("reason") or "").strip()
                if reason:
                    text += f"（{reason}）"
                extras.append(text)
        base_text = (
            f"{prefix}{stamp} · 开 {fmt(payload.get('open'))} 高 {fmt(payload.get('high'))} "
            f"低 {fmt(payload.get('low'))} 收 {fmt(payload.get('close'))} · "
            f"量 {fmt(volume)} 仓 {fmt(oi)}"
        )
        if extras:
            base_text = f"{base_text} · {' · '.join(extras)}"
        self.hover_label.setText(base_text)


class KlineFloatWindow(QDialog):
    """独立的非模态 K 线图窗口。

    内嵌一份独立的 ChartPage（不写主页面状态文件、使用独立行情订阅 owner），
    可同时打开多个互不影响；窗口使用原生标题栏，可拖动、缩放、最小化、最大化。
    """

    WINDOW_FLAGS = (
        Qt.WindowType.Dialog
        | Qt.WindowType.WindowTitleHint
        | Qt.WindowType.WindowSystemMenuHint
        | Qt.WindowType.WindowMinimizeButtonHint
        | Qt.WindowType.WindowMaximizeButtonHint
        | Qt.WindowType.WindowCloseButtonHint
    )

    def __init__(
        self,
        context: AppContext,
        *,
        initial_state: dict[str, Any] | None = None,
        quote_feed: Any = None,
        quote_owner: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("KlineFloatWindow")
        self.setWindowFlags(self.WINDOW_FLAGS)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setSizeGripEnabled(True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.page = ChartPage(
            context,
            self,
            quote_feed=quote_feed,
            initial_state=initial_state,
            persist_state=False,
            quote_owner=quote_owner or "chart_float",
            floating=True,
        )
        outer.addWidget(self.page, 1)
        toolbar_width = self.page.toolbar_row_host.sizeHint().width()
        self.setMinimumSize(max(860, toolbar_width + 28), 540)
        self.resize(1280, 820)
        self._closed = False
        self.page.symbol_box.currentTextChanged.connect(self._update_title)
        self.page.period_box.currentTextChanged.connect(self._update_title)
        self.page.strategy_box.currentTextChanged.connect(self._update_title)
        self._update_title()

    def _update_title(self, *_args: Any) -> None:
        symbol = self.page._current_symbol() or "未选择合约"
        period = period_label(self.page._current_period())
        strategy = self.page.strategy_box.currentText().strip() or "跟随配置"
        self.setWindowTitle(f"K线图 - {symbol} · {period} · {strategy}")

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt 命名
        if not self._closed:
            self._closed = True
            try:
                self.page.shutdown()
            except Exception:  # noqa: BLE001
                pass
        super().closeEvent(event)
