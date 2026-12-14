"""数据管理页：本地 K 线库的建立、补数、库存与质量检查。

左列读图、tick 采集与库存操作，右列滚动的状态账本。
只调用 src.data 下的读图、tick、库存与质检函数，不在界面里另写解析或写库逻辑。
所有动作都 try/except 兜底，失败只写状态框，不把整页带崩。
"""

from __future__ import annotations

import csv
import os
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from loguru import logger
from PySide6.QtCore import QDate, QTime, QTimer, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.pages.backtest_page import date_edit, date_text, symbols_from_cfg
from src.qt_ui.models.catalog import period_combo, symbol_combo
from src.qt_ui.theme import tokens as T
from src.qt_ui.widgets.card import Card, FormGrid
from src.qt_ui.widgets.dialogs import confirm, error, info, warn, wrap_slot

PLACEHOLDER_SYMBOL = "（还没有）"
_TICK_AUTOSTART_RETRY_DELAY_MS = 30_000
_TICK_AUTOSTART_RETRY_LIMIT = 6


class OptionalDateTime(QWidget):
    """可空的时间段一端：勾「不限」就返回空字符串。"""

    def __init__(self, *, default: QDate | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.any_check = QCheckBox("不限")
        self.any_check.setChecked(True)
        row.addWidget(self.any_check)
        self.date_edit = date_edit(default or QDate.currentDate())
        row.addWidget(self.date_edit)
        self.time_edit = QTimeEdit()
        self.time_edit.setDisplayFormat("HH:mm")
        self.time_edit.setTime(QTime.currentTime())
        row.addWidget(self.time_edit)
        row.addStretch(1)
        self.any_check.toggled.connect(self._on_toggle)
        self._on_toggle(True)

    @wrap_slot
    def _on_toggle(self, checked: bool) -> None:
        self.date_edit.setEnabled(not checked)
        self.time_edit.setEnabled(not checked)

    def value(self) -> str:
        if self.any_check.isChecked():
            return ""
        return f"{date_text(self.date_edit)} {self.time_edit.time().toString('HH:mm')}:00"


class DataPage(QWidget):
    """数据管理：读图、tick、库存与质检。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._dm_scraping = False
        self._dm_progress_logged = -1
        self._tick_recorder: Any = None
        self._tick_autostart_tries = 0
        self._tick_download_stop: threading.Event | None = None
        self._tick_download_busy = False
        self._tick_synth_busy = False
        self._closing = False
        self._build_ui()
        self._reload_symbols()
        self._reload_quote_fields()
        self._refresh_estimate()
        self._refresh_tick_card()
        self.refresh()
        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self._refresh_tick_card)
        self._timer.start()
        QTimer.singleShot(1600, self._auto_start_tick_if_enabled)
        self._shortcut = QShortcut(QKeySequence("Escape"), self)
        self._shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        self._shortcut.activated.connect(self._on_stop_scrape)

    # ------------------------------ 构建 ------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        content = QWidget()
        left = QVBoxLayout(content)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(10)

        intro = QLabel(
            "本地K线和tick的增加、删除、查看，不修改已存储基础数据。"
            "读图和采集都只写本地库，不会点买卖。"
        )
        intro.setObjectName("CardNote")
        intro.setWordWrap(True)
        left.addWidget(intro)

        left.addWidget(self._build_scrape_card())
        left.addWidget(self._build_tick_card())
        left.addWidget(self._build_quote_card())
        left.addWidget(self._build_inventory_card())
        left.addWidget(self._build_cache_card())
        left.addStretch(1)
        scroll.setWidget(content)

        log_card = Card("读图与库存状态", "每次读图、采集、删除和质检的结果都会追加在这里")
        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setPlaceholderText("本地 K 线库状态会显示在这里。")
        self.log_box.setMinimumWidth(340)
        log_card.body().addWidget(self.log_box, 1)

        # 用 QSplitter 组合左右分栏（用户可拖动中间分隔线）
        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(scroll)
        splitter.addWidget(log_card)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([500, 500])
        root.addWidget(splitter, 1)

    def _build_scrape_card(self) -> Card:
        card = Card("从同花顺读取K线", "打开合约 K 线主图并选好同一合约、同一周期")
        form = FormGrid()
        self.symbol_combo = QComboBox()
        self.symbol_combo.setEditable(True)
        self.symbol_combo.setMinimumWidth(160)
        self.symbol_combo.setMaximumWidth(240)
        form.add("合约", self.symbol_combo)
        self.period_combo = period_combo(str(((self.context.cfg.get("strategy") or {}).get("timeframe") or "15")))
        self.period_combo.setMinimumWidth(140)
        self.period_combo.currentTextChanged.connect(self._on_period_changed)
        form.add("K线周期", self.period_combo)
        self.period_custom = QLineEdit()
        self.period_custom.setPlaceholderText("分钟数，如 120")
        self.period_custom.setMaximumWidth(110)
        self.period_custom.setVisible(False)
        self.period_custom.textChanged.connect(lambda _t: self._refresh_estimate())
        form.add("自定义周期", self.period_custom)
        card.body().addWidget(form)

        hint = QLabel(
            "下拉读取「品种与合约.xlsx」启用=是的合约，也可手填。期货通主图请先点成同一个合约，"
            "周期也要点成同一档；程序读完会校验，不一致时不存库。"
        )
        hint.setObjectName("CardNote")
        hint.setWordWrap(True)
        card.body().addWidget(hint)

        start_row = QHBoxLayout()
        start_row.setSpacing(8)
        start_row.addWidget(_dim("开始时间"))
        start_row.addWidget(_dim("日期"))
        self.start_date = date_edit(QDate.currentDate().addDays(-7))
        start_row.addWidget(self.start_date)
        start_row.addWidget(_dim("时"))
        self.start_time = _time_edit(QTime.currentTime())
        start_row.addWidget(self.start_time)
        start_row.addStretch(1)
        card.body().addLayout(start_row)

        end_row = QHBoxLayout()
        end_row.setSpacing(8)
        end_row.addWidget(_dim("结束时间"))
        end_row.addWidget(_dim("日期"))
        self.end_date = date_edit(QDate.currentDate())
        end_row.addWidget(self.end_date)
        end_row.addWidget(_dim("时"))
        self.end_time = _time_edit(QTime.currentTime())
        end_row.addWidget(self.end_time)
        end_row.addStretch(1)
        card.body().addLayout(end_row)

        for widget in (self.start_date, self.end_date):
            widget.dateChanged.connect(lambda _d: self._refresh_estimate())
        for widget in (self.start_time, self.end_time):
            widget.timeChanged.connect(lambda _t: self._refresh_estimate())

        self.estimate_label = QLabel("")
        self.estimate_label.setObjectName("CardNote")
        self.estimate_label.setWordWrap(True)
        card.body().addWidget(self.estimate_label)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.scrape_btn = QPushButton("从同花顺读取K线")
        self.scrape_btn.setObjectName("Primary")
        self.scrape_btn.clicked.connect(self._on_scrape_ths)
        row.addWidget(self.scrape_btn, 1)
        self.stop_btn = QPushButton("停止读图")
        self.stop_btn.setObjectName("Ghost")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._on_stop_scrape)
        row.addWidget(self.stop_btn)
        card.body().addLayout(row)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setMaximumHeight(8)
        card.body().addWidget(self.progress)
        self.progress_label = QLabel("读图进度会显示在这里")
        self.progress_label.setObjectName("CardNote")
        card.body().addWidget(self.progress_label)
        note = QLabel(
            "打开合约K线主图，主图选好合约和周期。结束时间是现在，程序自动推到最新一根；"
            "补历史时，手动把光标停到结束时间K线，再点按钮（点完3秒内把鼠标放回主图）。"
            "按ESC或点「停止读图」可停，已读到的会先存下来。"
        )
        note.setObjectName("CardNote")
        note.setWordWrap(True)
        card.body().addWidget(note)
        return card

    def _build_tick_card(self) -> Card:
        card = Card("天勤 tick", "只存 tick、不修改；采集与下载都不下单")
        auto_row = QHBoxLayout()
        auto_row.setSpacing(8)
        self.tick_auto = QCheckBox("启动程序时自动采集")
        self.tick_auto.toggled.connect(self._on_toggle_tick_auto)
        auto_row.addWidget(self.tick_auto)
        auto_row.addWidget(_note("只影响下次启动；本次采集用下面的按钮"))
        auto_row.addStretch(1)
        card.body().addLayout(auto_row)

        self.tick_status_label = QLabel("tick 采集：未启动")
        self.tick_status_label.setObjectName("CardNote")
        self.tick_status_label.setWordWrap(True)
        card.body().addWidget(self.tick_status_label)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.tick_toggle_btn = QPushButton("启动 tick 采集")
        self.tick_toggle_btn.setObjectName("Primary")
        self.tick_toggle_btn.clicked.connect(self._on_toggle_tick_record)
        row.addWidget(self.tick_toggle_btn, 1)
        synth = QPushButton("合成K线")
        synth.setObjectName("Ghost")
        synth.clicked.connect(self._on_synth_tick_bars)
        row.addWidget(synth)
        card.body().addLayout(row)

        download = QPushButton("下载历史 tick")
        download.setObjectName("Ghost")
        download.clicked.connect(self._on_download_history_tick)
        card.body().addWidget(download)

        backfill = QPushButton("补齐历史 tick")
        backfill.setObjectName("Ghost")
        backfill.setToolTip("按上面填的回看天数补齐历史 tick")
        backfill.clicked.connect(self._on_backfill_history_tick)
        card.body().addWidget(backfill)

        self.tick_backfill_label = QLabel("")
        self.tick_backfill_label.setObjectName("CardNote")
        self.tick_backfill_label.setWordWrap(True)
        card.body().addWidget(self.tick_backfill_label)

        show = QPushButton("查看本地tick库存")
        show.setObjectName("Ghost")
        show.clicked.connect(self._on_show_tick_inventory)
        card.body().addWidget(show)

        row = QHBoxLayout()
        row.setSpacing(8)
        inspect = QPushButton("查看这段tick")
        inspect.setObjectName("Ghost")
        inspect.clicked.connect(self._on_inspect_ticks)
        row.addWidget(inspect, 1)
        purge = QPushButton("删除本地tick")
        purge.setObjectName("Ghost")
        purge.clicked.connect(self._on_purge_ticks)
        row.addWidget(purge)
        card.body().addLayout(row)

        self.tick_inventory_label = QLabel("tick 库存：未读取")
        self.tick_inventory_label.setObjectName("CardNote")
        self.tick_inventory_label.setWordWrap(True)
        card.body().addWidget(self.tick_inventory_label)

        note = QLabel(
            "合约名单空，自动用「品种与合约.xlsx」启用的合约。打开上面的「启动程序时自动采集」"
            "（写入 data.tick.enabled）后，程序启动会自动采集："
            "开盘前几十秒连接、收盘后断开并合成K线，非交易时段不占天勤连接。"
            "「补齐历史tick」按回看天数一键补，自动暂停实时采集、可断点续传；"
            "盘中暂停后收盘自动续传，再点一次按钮可停止。"
            "「下载历史tick」需天勤专业版/试用。tick只增删查、不修改；"
            "「删除本地tick」清掉乱段后重新下载。"
        )
        note.setObjectName("CardNote")
        note.setWordWrap(True)
        card.body().addWidget(note)
        return card

    def _build_quote_card(self) -> Card:
        card = Card("行情数据源", "数据源与交易账号完全解耦：换行情源不影响下单")
        form = FormGrid()
        # 下拉只选已经记下的账号。新增、修改、删除改的是账本，保存才换成拉行情用的那一个。
        self.tq_account = QComboBox()
        self.tq_account.setMinimumWidth(220)
        self.tq_account.currentIndexChanged.connect(self._on_tq_account_changed)
        # 旧检查仍认 tq_user 这个名字，下拉框同时挂在这个属性上。
        self.tq_user = self.tq_account
        form.add("天勤行情账号", self.tq_account, "下拉里选一个就能看这个账号和密码")
        self.tq_password = QLineEdit()
        self.tq_password.setEchoMode(QLineEdit.Password)
        form.add("天勤行情密码", self.tq_password, "留空表示不改这个账号已存的密码")
        card.body().addWidget(form)

        tools = QHBoxLayout()
        tools.setSpacing(8)
        add_btn = QPushButton("新增账号")
        add_btn.setObjectName("Ghost")
        add_btn.clicked.connect(self._add_tq_account)
        edit_btn = QPushButton("修改账号")
        edit_btn.setObjectName("Ghost")
        edit_btn.clicked.connect(self._edit_tq_account)
        remove_btn = QPushButton("删除账号")
        remove_btn.setObjectName("Ghost")
        remove_btn.clicked.connect(self._delete_tq_account)
        tools.addWidget(add_btn)
        tools.addWidget(edit_btn)
        tools.addWidget(remove_btn)
        tools.addStretch(1)
        card.body().addLayout(tools)

        row = QHBoxLayout()
        self.show_pwd = QCheckBox("显示密码")
        self.show_pwd.toggled.connect(
            lambda checked: self.tq_password.setEchoMode(
                QLineEdit.Normal if checked else QLineEdit.Password
            )
        )
        row.addWidget(self.show_pwd)
        row.addWidget(_note("同一时间只用保存的那一个登录天勤。已经在跑的常驻要重新打开才会换账号"))
        row.addStretch(1)
        save = QPushButton("保存行情源")
        save.setObjectName("Primary")
        save.clicked.connect(self._save_quote)
        row.addWidget(save)
        card.body().addLayout(row)
        return card

    def _build_inventory_card(self) -> Card:
        card = Card("本地库存", "K 线和 tick 都只做增加、删除、查看；乱了就删掉再拉")
        note = QLabel(
            "「查看本地K线库存」直接打开Excel，查看「读取记录」。"
            "「查看这根K线」：选数据源、合约、周期、日期和时间，对照同花顺K线检查是否有误。"
            "K线质量差时，可按数据源、合约、时间段删掉再重新拉。"
        )
        note.setObjectName("CardNote")
        note.setWordWrap(True)
        card.body().addWidget(note)

        row = QHBoxLayout()
        row.setSpacing(8)
        show = QPushButton("查看本地K线库存")
        show.setObjectName("Ghost")
        show.clicked.connect(self._on_show_kline_inventory)
        row.addWidget(show, 1)
        purge = QPushButton("删除本地K线")
        purge.setObjectName("Ghost")
        purge.clicked.connect(self._on_purge_local_klines)
        row.addWidget(purge)
        card.body().addLayout(row)

        clear = QPushButton("清除拼合K线")
        clear.setObjectName("Ghost")
        clear.setToolTip("只清拼合K线，保留 1 分钟和 tick 数据")
        clear.clicked.connect(self._on_clear_rebuilt_klines)
        card.body().addWidget(clear)

        inspect = QPushButton("查看这根K线")
        inspect.setObjectName("Ghost")
        inspect.clicked.connect(self._on_inspect_local_kline)
        card.body().addWidget(inspect)

        quality = QPushButton("检查行情质量")
        quality.setObjectName("Ghost")
        quality.clicked.connect(self._on_check_quote_quality)
        card.body().addWidget(quality)

        audit = QPushButton("持仓量覆盖审计")
        audit.setObjectName("Ghost")
        audit.clicked.connect(self._on_audit_oi_coverage)
        card.body().addWidget(audit)
        return card

    def _build_cache_card(self) -> Card:
        card = Card(
            "K线缓存与目录",
            "进程内解析缓存；满了按最久未用丢掉（只变慢）。上限可改，点「应用上限」写入配置。",
        )
        form = FormGrid(columns=2)
        self.cache_entries = QLabel("-")
        form.add("缓存表数", self.cache_entries)
        self.cache_bytes = QLabel("-")
        form.add("占用内存", self.cache_bytes)
        self.cache_limit = QLabel("-")
        form.add("当前生效上限", self.cache_limit)
        self.cache_max_entries = QSpinBox()
        self.cache_max_entries.setRange(1, 512)
        self.cache_max_entries.setValue(32)
        self.cache_max_entries.setToolTip("runtime.fetch_cache_max_entries")
        form.add("最多缓存张数", self.cache_max_entries)
        self.cache_max_mb = QSpinBox()
        self.cache_max_mb.setRange(8, 4096)
        self.cache_max_mb.setValue(256)
        self.cache_max_mb.setSuffix(" MB")
        self.cache_max_mb.setToolTip("runtime.fetch_cache_max_mb")
        form.add("最多占用内存", self.cache_max_mb)
        self.catalog_status = QLabel("尚未刷新")
        self.catalog_status.setObjectName("CardNote")
        form.add("数据目录", self.catalog_status)
        card.body().addWidget(form)

        row = QGridLayout()
        row.setHorizontalSpacing(8)
        row.setVerticalSpacing(6)
        refresh = QPushButton("刷新概况")
        refresh.setObjectName("Ghost")
        refresh.clicked.connect(self.refresh)
        row.addWidget(refresh, 0, 0)
        apply_limit = QPushButton("应用上限")
        apply_limit.setObjectName("Ghost")
        apply_limit.setToolTip("写入 config.yaml 的 runtime，并立刻按新上限挤掉多余缓存")
        apply_limit.clicked.connect(self._apply_cache_limits)
        row.addWidget(apply_limit, 0, 1)
        clear = QPushButton("清空缓存")
        clear.setObjectName("Danger")
        clear.clicked.connect(self._clear_cache)
        row.addWidget(clear, 0, 2)
        update = QPushButton("刷新数据目录")
        update.setObjectName("Ghost")
        update.clicked.connect(self._refresh_catalog)
        row.addWidget(update, 0, 3)
        for index, (label, rel) in enumerate(
            (("数据目录", "data"), ("配置目录", "config"), ("日志目录", "logs"))
        ):
            button = QPushButton(label)
            button.setObjectName("Ghost")
            button.clicked.connect(lambda _checked=False, r=rel: self._open_dir(r))
            row.addWidget(button, 1, index)
        card.body().addLayout(row)
        return card

    # ------------------------------ 通用 ------------------------------

    def _dm_write(self, text: str) -> None:
        if self._closing:
            return
        self.log_box.appendPlainText(f"{datetime.now():%H:%M:%S}  {text}")
        bar = self.log_box.verticalScrollBar()
        bar.setValue(bar.maximum())
        try:
            self.context.emit_log(text)
        except Exception:  # noqa: BLE001 - 日志桥已断开时只留页面账本
            logger.info(text)

    def _on_period_changed(self, text: str) -> None:
        custom = text.strip() in {"自定义", "custom"}
        self.period_custom.setVisible(custom)
        if custom:
            self.period_custom.setFocus()
        self._refresh_estimate()

    def _dm_period(self) -> str:
        from src.data.periods import canonical_period

        return canonical_period(self.period_combo.currentText(), self.period_custom.text())

    def _dm_cap(self) -> int:
        ths_cfg = (self.context.cfg.get("data") or {}).get("ths_chart") or {}
        try:
            cap = int(ths_cfg.get("max_bars", 5000))
        except (TypeError, ValueError):
            cap = 5000
        return max(10, min(5000, cap))

    def _dm_range(self) -> tuple[datetime, datetime]:
        start_text = f"{date_text(self.start_date)} {self.start_time.time().toString('HH:mm')}:00"
        end_text = f"{date_text(self.end_date)} {self.end_time.time().toString('HH:mm')}:00"
        try:
            start = datetime.fromisoformat(start_text)
            end = datetime.fromisoformat(end_text)
        except ValueError as exc:
            raise ValueError(f"时间格式看不懂：{exc}") from exc
        if start >= end:
            raise ValueError("开始时间必须早于结束时间。")
        return start, end

    def _refresh_estimate(self) -> None:
        try:
            start, end = self._dm_range()
            from src.data.coverage import expected_bar_count
            from src.data.periods import period_label

            need = expected_bar_count(start, end, self._dm_period())
        except Exception as exc:  # noqa: BLE001
            self.estimate_label.setText(str(exc))
            return
        cap = self._dm_cap()
        span = f"{start:%Y-%m-%d %H:%M} ~ {end:%Y-%m-%d %H:%M}"
        if need > cap:
            text = (
                f"{span} 约需 {need} 根，超过单次上限 {cap} 根。"
                f"这次读最近 {cap} 根；剩下的可以改时段分几次读，库会按时间接上。"
            )
        else:
            text = f"{span} 按{period_label(self._dm_period())}约需 {need} 根（单次上限 {cap} 根）。"
        self.estimate_label.setText(text)

    def _reload_symbols(self) -> None:
        symbols = [item for item in symbols_from_cfg(self.context.cfg) if item] or [PLACEHOLDER_SYMBOL]
        current = self.symbol_combo.currentText()
        self.symbol_combo.blockSignals(True)
        self.symbol_combo.clear()
        self.symbol_combo.addItems(symbols)
        index = self.symbol_combo.findText(current)
        self.symbol_combo.setCurrentIndex(index if index >= 0 else 0)
        self.symbol_combo.blockSignals(False)

    def _reload_quote_fields(self) -> None:
        from src.data.tq_accounts import active_user, list_users, password_of
        from src.utils.config_loader import load_secrets

        data = self.context.cfg.get("data") or {}
        try:
            secrets = load_secrets() or {}
        except Exception:  # noqa: BLE001
            secrets = {}
        names = list_users(self.context.cfg, secrets)
        current = active_user(self.context.cfg, secrets)
        self.tq_account.blockSignals(True)
        self.tq_account.clear()
        self.tq_account.addItems(names)
        if current:
            index = self.tq_account.findText(current)
            if index >= 0:
                self.tq_account.setCurrentIndex(index)
        self.tq_account.blockSignals(False)
        shown = self.tq_account.currentText().strip()
        self.tq_password.setText(password_of(shown, self.context.cfg, secrets))
        tick = data.get("tick") if isinstance(data.get("tick"), dict) else {}
        self.tick_auto.blockSignals(True)
        self.tick_auto.setChecked(bool(tick.get("enabled", False)))
        self.tick_auto.blockSignals(False)

    def _on_tq_account_changed(self, _index: int) -> None:
        """换下拉里的账号时，把这个账号已存的密码填到框里，方便查看。"""
        from src.data.tq_accounts import password_of
        from src.utils.config_loader import load_secrets

        try:
            secrets = load_secrets() or {}
        except Exception:  # noqa: BLE001
            secrets = {}
        user = self.tq_account.currentText().strip()
        self.tq_password.setText(password_of(user, self.context.cfg, secrets))

    def _ask_tq_account(self, title: str, user: str = "", password: str = "") -> tuple[str, str] | None:
        """弹出账号和密码。取消返回 None。"""
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(420, 180)
        box = QVBoxLayout(dialog)
        form = FormGrid()
        name = QLineEdit(user)
        secret = QLineEdit(password)
        secret.setEchoMode(QLineEdit.Password)
        form.add("账号", name, "手机号或天勤账号")
        form.add("密码", secret, "留空表示不改已存密码")
        box.addWidget(form)
        show = QCheckBox("显示密码")
        show.toggled.connect(
            lambda checked: secret.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password)
        )
        box.addWidget(show)
        buttons = QDialogButtonBox()
        buttons.addButton("确定", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        box.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return name.text().strip(), secret.text()

    def _persist_tq_book(self, book: dict[str, str], *, active_password: str | None = None) -> str:
        """把账本写进本机密钥，配置里的账号名单随 context.save 一起落盘。"""
        from src.utils.config_loader import save_secrets

        extra: dict[str, Any] = {"tq_accounts": book}
        if active_password is not None:
            extra["tq_password"] = active_password
        save_secrets(extra=extra)
        return str(self.context.save())

    @wrap_slot
    def _add_tq_account(self) -> None:
        from src.data.tq_accounts import list_users, remember
        from src.utils.config_loader import load_secrets

        asked = self._ask_tq_account("新增天勤账号")
        if asked is None:
            return
        user, password = asked
        if not user:
            warn(self, "还没填账号", "请填写天勤账号。")
            return
        if not password:
            warn(self, "还没填密码", "新增账号时请把密码一起填上。")
            return
        try:
            secrets = load_secrets() or {}
        except Exception as exc:  # noqa: BLE001
            error(self, "读不到已存密码", str(exc))
            return
        if user in list_users(self.context.cfg, secrets):
            warn(self, "已经有这个账号", "请选中它后点「修改账号」。")
            return
        try:
            book = remember(self.context.cfg, secrets, user, password)
            self._persist_tq_book(book)
        except Exception as exc:  # noqa: BLE001
            error(self, "新增失败", str(exc))
            return
        self._reload_quote_fields()
        index = self.tq_account.findText(user)
        if index >= 0:
            self.tq_account.setCurrentIndex(index)
        info(self, "已新增", "账号已记下。要用来拉行情，请选中它后点「保存行情源」。")

    @wrap_slot
    def _edit_tq_account(self) -> None:
        from src.data.tq_accounts import active_user, list_users, password_of, remember
        from src.utils.config_loader import load_secrets

        current = self.tq_account.currentText().strip()
        if not current:
            warn(self, "还没有账号", "请先新增一个天勤账号。")
            return
        try:
            secrets = load_secrets() or {}
        except Exception as exc:  # noqa: BLE001
            error(self, "读不到已存密码", str(exc))
            return
        asked = self._ask_tq_account(
            "修改天勤账号",
            current,
            password_of(current, self.context.cfg, secrets),
        )
        if asked is None:
            return
        user, password = asked
        if not user:
            warn(self, "还没填账号", "账号不能改成空的。")
            return
        if user != current and user in list_users(self.context.cfg, secrets):
            warn(self, "已经有这个账号", "请改成还没有的名字，或直接去改那个账号。")
            return
        try:
            book = remember(self.context.cfg, secrets, user, password, previous=current)
            extra_password = None
            if active_user(self.context.cfg, secrets) == user:
                extra_password = password or password_of(user, self.context.cfg, {**secrets, "tq_accounts": book})
            self._persist_tq_book(book, active_password=extra_password)
        except Exception as exc:  # noqa: BLE001
            error(self, "修改失败", str(exc))
            return
        self._reload_quote_fields()
        index = self.tq_account.findText(user)
        if index >= 0:
            self.tq_account.setCurrentIndex(index)
        info(self, "已修改", "这个账号的资料已更新。")

    @wrap_slot
    def _delete_tq_account(self) -> None:
        from src.data.tq_accounts import active_user, forget, password_of
        from src.utils.config_loader import load_secrets

        current = self.tq_account.currentText().strip()
        if not current:
            warn(self, "还没有账号", "没有可以删除的天勤账号。")
            return
        try:
            secrets = load_secrets() or {}
        except Exception as exc:  # noqa: BLE001
            error(self, "读不到已存密码", str(exc))
            return
        note = f"删除 {current}？本机保存的密码会一起去掉。"
        if current == active_user(self.context.cfg, secrets):
            note += "\n这是正在用来拉行情的账号。删掉后改用剩下的第一个；一个不剩就不再登录天勤。已经在跑的常驻要重新打开才会换。"
        if not confirm(self, "删除天勤账号", note):
            return
        try:
            book = forget(self.context.cfg, secrets, current)
            nxt = active_user(self.context.cfg, {**secrets, "tq_accounts": book})
            active_password = password_of(nxt, self.context.cfg, {**secrets, "tq_accounts": book}) if nxt else ""
            self._persist_tq_book(book, active_password=active_password)
        except Exception as exc:  # noqa: BLE001
            error(self, "删除失败", str(exc))
            return
        self._reload_quote_fields()
        info(self, "已删除", f"{current} 已从行情账号里去掉。")

    @wrap_slot
    def _save_quote(self) -> None:
        from src.data.tq_accounts import password_of, remember, use_account
        from src.utils.config_loader import load_secrets

        user = self.tq_account.currentText().strip()
        if not user:
            warn(self, "还没有账号", "请先新增一个天勤账号，再保存为当前行情源。")
            return
        typed = self.tq_password.text()
        try:
            secrets = load_secrets() or {}
            password = typed or password_of(user, self.context.cfg, secrets)
            if not password:
                warn(self, "还没有密码", "这个账号还没有保存过密码，请先填上再保存。")
                return
            book = remember(self.context.cfg, secrets, user, typed)
            use_account(self.context.cfg, user)
            path = self._persist_tq_book(book, active_password=password)
        except Exception as exc:  # noqa: BLE001
            error(self, "保存失败", str(exc))
            return
        self._dm_write(f"行情源已改用 {user}：{path}（密码只写本机密钥）")
        info(self, "已保存", f"拉行情改用 {user}。\n已经在跑的常驻要重新打开才会换账号。\n{path}")

    def on_show(self) -> None:
        self._reload_symbols()
        self._refresh_estimate()
        self._refresh_tick_card()
        self.refresh()

    def shutdown(self) -> None:
        self._closing = True
        try:
            self._timer.stop()
        except Exception:  # noqa: BLE001
            pass
        stop = self._tick_download_stop
        if stop is not None:
            stop.set()
        recorder = self._tick_recorder
        if recorder is not None:
            try:
                recorder.stop(timeout=3)
            except Exception as exc:  # noqa: BLE001
                logger.debug("关闭数据页时停止 tick 采集失败：{}", exc)
            self._tick_recorder = None

    # ------------------------------ 同花顺读图 ------------------------------

    def _set_scraping(self, busy: bool) -> None:
        self._dm_scraping = bool(busy)
        self.scrape_btn.setEnabled(not busy)
        self.stop_btn.setEnabled(busy)

    def _dm_progress_reset(self) -> None:
        self.progress.setValue(0)
        self.progress_label.setText("正在准备读图…")
        self._dm_progress_logged = -1

    def _dm_progress(self, read_n: int, total: int, latest: str = "") -> None:
        total = max(1, int(total or 0))
        read_n = max(0, int(read_n))
        self.progress.setValue(min(1000, int(1000 * read_n / total)))
        detail = f"已读 {read_n} / {total} 根" + (f" · 读到 {latest}" if latest else "")
        self.progress_label.setText(detail)
        if read_n == 0 or read_n >= total or read_n - self._dm_progress_logged >= 5:
            self._dm_progress_logged = read_n
            self._dm_write(f"读图进度 {detail}")

    @wrap_slot
    def _on_stop_scrape(self) -> None:
        from src.data.ths_chart import request_ths_stop

        if not self._dm_scraping:
            return
        request_ths_stop()
        self._dm_write("已请求停止读图。按 ESC 也可以。已读到的会先存下来。")

    def _confirm_scrape(self, start: datetime, end: datetime, period: str) -> bool:
        from src.data.ths_chart import _target_is_latest

        manual = not _target_is_latest(end, period)
        if manual:
            guide = (
                f"目标时段：{start:%Y-%m-%d %H:%M} ~ {end:%Y-%m-%d %H:%M}\n"
                "结束时间在历史里：点确定后有 3 秒，请把鼠标移到主图上、"
                "把光标停在这个结束时间那根K线上，程序会先预读确认，"
                "再向右多读几根做接续余量，然后往回读。\n"
            )
        else:
            guide = (
                f"目标时段：{start:%Y-%m-%d %H:%M} ~ {end:%Y-%m-%d %H:%M}\n"
                "结束时间就是现在：点确定后先等 3 秒，程序会自己把光标推到最新一根。\n"
            )
        return confirm(
            self,
            "从同花顺读取K线",
            "请先打开期货通并进入合约的 K 线主图，"
            "主图选好这个合约和这个周期。\n"
            + guide
            + "读的时候请不要动鼠标键盘。按 ESC 或点「停止读图」可停。\n"
            "信息框顶部是这根K线的结束时间。不会点买卖。\n\n继续？",
            ok_text="继续",
            cancel_text="取消",
        )

    @wrap_slot
    def _on_scrape_ths(self) -> None:
        from src.data.kline import KlineProvider
        from src.data.periods import period_label
        from src.data.ths_chart import ThsScrapeStopped

        symbol = self.symbol_combo.currentText().strip()
        if not symbol or symbol == PLACEHOLDER_SYMBOL:
            warn(self, "还没有品种", "请先在「品种与合约.xlsx」里把要用的合约启用。")
            return
        if self._dm_scraping:
            info(self, "正在读图", "正在读同花顺图。要停请按 ESC 或点「停止读图」。")
            return
        try:
            start, end = self._dm_range()
        except ValueError as exc:
            warn(self, "时间不对", str(exc))
            return
        period = self._dm_period()
        cap = self._dm_cap()
        if not self._confirm_scrape(start, end, period):
            return
        start_text = start.strftime("%Y-%m-%d %H:%M:%S")
        end_text = end.strftime("%Y-%m-%d %H:%M:%S")
        from src.data.ths_chart import _target_is_latest

        manual = not _target_is_latest(end, period)
        self._dm_progress_reset()
        self._set_scraping(True)
        self._dm_write(
            f"准备读取 {symbol} {period_label(period)}：{start_text} ~ {end_text}，"
            f"单次上限 {cap} 根。"
            + (
                "3 秒后开始，请把光标停在结束时间那根K线上。"
                if manual
                else "3 秒后开始，请把主图放到前面。"
            )
        )

        def work() -> None:
            try:
                cfg = self.context.clone_cfg()
                data = cfg.setdefault("data", {})
                data["source"] = "ths"
                ths_cfg = dict(data.get("ths_chart") or {})
                ths_cfg.setdefault("ready_sec", 3)
                ths_cfg["max_bars"] = cap
                data["ths_chart"] = ths_cfg
                provider = KlineProvider(cfg)
                result = provider.import_ths_chart_batch(
                    symbol,
                    period,
                    start=start_text,
                    end=end_text,
                    limit=cap,
                    progress=lambda n, total, ts: self.context.post_to_main(
                        lambda n=n, total=total, ts=ts: self._dm_progress(n, total, ts)
                    ),
                )
                cover = result.get("coverage") or {}
                expected = int(cover.get("expected_n") or 0)
                missing = int(cover.get("missing_n") or 0)
                lines = [
                    f"读图完成：实读 {result.get('read_n', 0)} 根，"
                    f"{result.get('bar_from', '')} ~ {result.get('bar_to', '')}",
                    f"新增入库 {result.get('added', 0)} 根",
                ]
                if expected:
                    lines.append(f"目标时段应有 {expected} 根，还缺 {missing} 根")
                    ranges = cover.get("missing_ranges") or []
                    if ranges:
                        lines.append(
                            "缺口：" + "；".join(f"{a} ~ {b}（{n} 根）" for a, b, n in ranges)
                        )
                if result.get("inventory_path"):
                    lines.append(f"库存 Excel：{result['inventory_path']}")
                text = "\n".join(lines)
                self.context.post_to_main(lambda t=text: self._dm_write(t))
            except ThsScrapeStopped as exc:
                err = str(exc)
                self.context.post_to_main(lambda m=err: self._dm_write(m))
                self.context.post_to_main(lambda m=err: info(self, "已停止", m))
            except Exception as exc:  # noqa: BLE001
                err = str(exc)
                logger.exception("从同花顺图读取失败")
                self.context.post_to_main(lambda m=err: self._dm_write(f"读取失败：{m}"))
                self.context.post_to_main(lambda m=err: error(self, "没读到", m))
            finally:
                self.context.post_to_main(lambda: self._set_scraping(False))

        threading.Thread(target=work, name="QtThsScrape", daemon=True).start()

    # ------------------------------ tick ------------------------------

    def _set_tick_backfill_status(self, text: str, tone: str = "normal") -> None:
        self.tick_backfill_label.setText(text)
        color = {
            "normal": T.TEXT_MUTED,
            "success": T.OK,
            "warning": T.WARN,
            "error": T.DANGER,
        }.get(tone, T.TEXT_MUTED)
        self.tick_backfill_label.setStyleSheet(f"color: {color};")

    @wrap_slot
    def _refresh_tick_card(self) -> None:
        from src.data.tick.downloader import download_settings
        from src.data.tick.recorder import read_status
        from src.data.tick.vnpy_store import tick_overview

        if self._closing:
            return
        try:
            settings = download_settings(self.context.cfg)
            status = read_status(settings["status_file"])
            history_status = read_status(Path(settings["out_dir"]) / "download_status.json")
        except Exception as exc:  # noqa: BLE001
            self.tick_status_label.setText(f"tick 采集：状态读取失败 {exc}")
            return

        running = bool(self._tick_recorder is not None and self._tick_recorder.running)
        self.tick_toggle_btn.setText("停止 tick 采集" if running else "启动 tick 采集")

        if status:
            names = {
                "running": "采集中",
                "reconnecting": "重连中",
                "waiting_open": "等开盘",
                "closed": "已收盘",
                "stopped": "已停止",
                "idle": "未启动",
            }
            state = names.get(str(status.get("state")), str(status.get("state") or "未知"))
            text = (
                f"tick 采集：{state}｜今日 {status.get('ticks_today', 0)} 条"
                f"｜缓冲 {status.get('buffered', 0)}｜最后 {status.get('last_tick_at') or '—'}"
            )
            if status.get("session_only"):
                text += "｜自动：仅交易时段"
                if status.get("next_open"):
                    text += f"｜下次开盘 {str(status['next_open']).replace('T', ' ')}"
            if status.get("last_synth_day"):
                text += f"\n最近合成交易日：{status['last_synth_day']}"
            if status.get("symbols"):
                text += f"\n订阅：{'、'.join(str(s) for s in status['symbols'])}"
            if status.get("error"):
                text += f"\n错误：{status['error']}"
        else:
            text = "tick 采集：未启动（还没有心跳文件）"
        self.tick_status_label.setText(text)

        history_state = str(history_status.get("state") or "")
        if not self._tick_download_busy and history_state == "permission_denied":
            self._set_tick_backfill_status(
                "历史补齐：需专业版权限；免费账号请保持实时 tick 累积", "warning"
            )
        elif not self._tick_download_busy and history_state == "waiting_resume":
            self._set_tick_backfill_status(
                "历史补齐：上次在等待收盘续传时中断，点「补齐历史 tick」继续", "warning"
            )

        try:
            overview = tick_overview(database=settings["database"])
        except Exception as exc:  # noqa: BLE001
            self.tick_inventory_label.setText(f"tick 库存：读不了（{exc}）")
            return
        if overview:
            total = sum(int(item["count"]) for item in overview)
            latest = max((str(item["end"]) for item in overview if item.get("end")), default="")
            self.tick_inventory_label.setText(
                f"tick 库存：{len(overview)} 个合约，{total} 条，最新 {latest or '—'}。"
                "点「查看本地tick库存」看连续时段和来源"
            )
        else:
            self.tick_inventory_label.setText("tick 库存：空，先启动采集或下载历史 tick")

    @wrap_slot
    def _on_toggle_tick_auto(self, enabled: bool) -> None:
        cfg = self.context.cfg
        data_cfg = cfg.setdefault("data", {})
        tick_cfg = data_cfg.get("tick")
        if not isinstance(tick_cfg, dict):
            tick_cfg = {}
            data_cfg["tick"] = tick_cfg
        tick_cfg["enabled"] = bool(enabled)
        try:
            path = self.context.save()
        except Exception as exc:  # noqa: BLE001
            logger.exception("自动采集开关写配置失败")
            tick_cfg["enabled"] = not enabled
            self.tick_auto.blockSignals(True)
            self.tick_auto.setChecked(not enabled)
            self.tick_auto.blockSignals(False)
            self._dm_write(f"自动采集开关没保存：{exc}")
            return
        if enabled:
            self._auto_start_tick_if_enabled()
            self._dm_write(f"已打开启动自动采集（写入 {path}），本次也已开始")
        else:
            self._dm_write(f"已关闭启动自动采集（写入 {path}）；本次采集不受影响")
        self._refresh_tick_card()

    def _auto_start_tick_if_enabled(self) -> None:
        from src.data.tick.recorder import TickRecorder, tick_settings

        if self._closing or self._tick_recorder is not None:
            self._tick_autostart_tries = 0
            return
        try:
            settings = tick_settings(self.context.cfg)
        except Exception as exc:  # noqa: BLE001
            logger.debug("自动 tick 采集配置读取失败：{}", exc)
            return
        if not settings.get("enabled"):
            return
        try:
            recorder = TickRecorder(self.context.cfg)
            recorder.start()
        except Exception as exc:  # noqa: BLE001
            tries = self._tick_autostart_tries + 1
            self._tick_autostart_tries = tries
            logger.warning("自动 tick 采集未启动（第 {} 次）：{}", tries, exc)
            self._dm_write(f"自动 tick 采集未启动（第 {tries} 次）：{exc}")
            if tries <= _TICK_AUTOSTART_RETRY_LIMIT:
                QTimer.singleShot(_TICK_AUTOSTART_RETRY_DELAY_MS, self._auto_start_tick_if_enabled)
            return
        self._tick_autostart_tries = 0
        self._tick_recorder = recorder
        self._dm_write("自动 tick 采集已启动：仅交易时段连接，收盘后自动合成K线")
        self._refresh_tick_card()

    @wrap_slot
    def _on_toggle_tick_record(self) -> None:
        from src.data.tick.recorder import TickRecorder

        recorder = self._tick_recorder
        if recorder is not None and recorder.running:
            recorder.stop(timeout=5)
            self._tick_recorder = None
            self._dm_write("天勤 tick 采集已停止")
            self._refresh_tick_card()
            return
        try:
            recorder = TickRecorder(self.context.cfg)
            recorder.start()
        except Exception as exc:  # noqa: BLE001
            logger.exception("启动 tick 采集失败")
            error(self, "tick 采集", str(exc))
            return
        self._tick_recorder = recorder
        self._dm_write("天勤 tick 采集已启动：盘中挂机即可攒 tick，断线会自动重连")
        self._refresh_tick_card()

    def _request_stop_tick_download(self) -> None:
        event = self._tick_download_stop
        if event is None:
            self._dm_write("历史 tick 还在下载，等这一轮结束再点")
            return
        if not event.is_set():
            event.set()
            self._dm_write("已请求停止历史 tick：当前块结束后退出，断点会保留")
            self._set_tick_backfill_status("历史 tick：正在停止，断点会保留…", "warning")

    def _run_download(
        self,
        settings: dict[str, Any],
        *,
        label: str,
        dry_run: bool = False,
        on_start: Callable[[], None] | None = None,
        on_finish: Callable[[], None] | None = None,
        on_pause: Callable[[str], None] | None = None,
        on_wake: Callable[[], None] | None = None,
    ) -> None:
        """在后台跑 run_download_auto_resume，结果写状态标签与账本。"""
        from src.data.tick.downloader import DownloadPermissionError, run_download_auto_resume

        stop_event = threading.Event()
        self._tick_download_stop = stop_event
        self._tick_download_busy = True

        def work() -> None:
            try:
                if on_start is not None:
                    on_start()
                summary = run_download_auto_resume(
                    settings,
                    dry_run=dry_run,
                    on_progress=lambda text: (
                        logger.info("历史 tick {}", text),
                        self.context.post_to_main(
                            lambda t=text: self._set_tick_backfill_status(f"历史 tick：{t}")
                        ),
                    ),
                    stop=stop_event.is_set,
                    on_pause=on_pause,
                    on_wake=on_wake,
                )
                logger.info("历史 tick 结束：{}", summary)
                rounds = int(summary.get("rounds") or 1)
                suffix = f"（分 {rounds} 轮）" if rounds > 1 else ""
                if summary.get("resume_stopped"):
                    text = f"{label}已停止{suffix}：断点已保留，收盘后再点继续"
                    tone = "warning"
                elif summary.get("status") == "paused":
                    text = f"{label}已暂停：{summary.get('message') or '当前处于交易时段'}"
                    remaining = int(summary.get("remaining") or 0)
                    if remaining:
                        text += f"；剩余 {remaining} 块"
                    text += "，收盘后自动继续"
                    tone = "warning"
                elif dry_run:
                    text = f"历史 tick 计划：共 {summary.get('total', 0)} 块，未下载"
                    tone = "normal"
                else:
                    text = (
                        f"{label}完成{suffix}：计划 {summary.get('total', 0)} 块，"
                        f"新下 {summary.get('downloaded', 0)}，跳过 {summary.get('skipped', 0)}，"
                        f"复用 {summary.get('reused', 0)}，失败 {summary.get('failed', 0)}"
                    )
                    tone = "warning" if summary.get("failed") else "success"
                self.context.post_to_main(
                    lambda t=text, color=tone: self._set_tick_backfill_status(t, color)
                )
                self.context.post_to_main(lambda t=text: self._dm_write(t))
            except DownloadPermissionError as exc:
                logger.warning("历史 tick 没有权限：{}", exc)
                msg = str(exc)
                text = "历史补齐：需专业版权限；免费账号请保持实时 tick 累积"
                self.context.post_to_main(
                    lambda t=text: self._set_tick_backfill_status(t, "warning")
                )
                self.context.post_to_main(lambda m=msg: error(self, "没有下载权限", m))
                self.context.post_to_main(lambda m=msg: self._dm_write(m))
            except Exception as exc:  # noqa: BLE001
                logger.exception("历史 tick 下载失败")
                msg = str(exc)
                self.context.post_to_main(
                    lambda m=msg: self._set_tick_backfill_status(f"历史 tick 失败：{m}", "error")
                )
                self.context.post_to_main(lambda m=msg: error(self, "下载失败", m))
                self.context.post_to_main(lambda m=msg: self._dm_write(f"历史 tick 失败：{m}"))
            finally:
                self._tick_download_stop = None
                self._tick_download_busy = False
                if on_finish is not None:
                    try:
                        on_finish()
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("历史 tick 收尾恢复失败：{}", exc)
                self.context.post_to_main(self._refresh_tick_card)

        threading.Thread(target=work, name="QtTickDownload", daemon=True).start()

    @wrap_slot
    def _on_backfill_history_tick(self) -> None:
        from src.data.tick.downloader import (
            download_settings,
            main_cont_list_from_symbols,
            trading_pause_reason,
        )

        if self._tick_download_busy:
            self._request_stop_tick_download()
            return
        settings = download_settings(self.context.cfg)
        symbols = [
            str(item).strip() for item in (settings.get("symbols") or []) if str(item).strip()
        ]
        if not symbols:
            warn(self, "还不能补齐", "「品种与合约.xlsx」还没有启用的合约。")
            return

        auto = bool(settings.get("auto_resume", True))
        reason = trading_pause_reason(settings)
        if reason and not auto:
            self._set_tick_backfill_status(f"历史补齐：{reason}", "warning")
            warn(self, "交易时段不补齐", reason)
            return

        lookback = max(1, int(settings.get("lookback_days") or 120))
        end = date.today()
        start = end - timedelta(days=lookback)
        settings["enabled"] = True
        settings["start"] = start.isoformat()
        settings["end"] = end.isoformat()
        mains = [
            str(item) for item in (settings.get("main_cont_list") or []) if str(item).strip()
        ]
        if not mains:
            mains = main_cont_list_from_symbols(symbols)
        settings["main_cont_list"] = mains
        if not mains:
            warn(self, "还不能补齐", "启用的合约转不出天勤主连代码，无法查历史主力。")
            return

        recorder = self._tick_recorder
        pause = bool(settings.get("pause_record_during_download", True))
        was_running = bool(recorder is not None and recorder.running)
        resume = pause and was_running and recorder is not None
        span = f"{settings['start']} ~ {settings['end']}"
        if reason:
            self._set_tick_backfill_status(
                f"历史补齐：{span}，交易时段先排队，收盘后自动开始", "warning"
            )
            self._dm_write(f"补齐历史 tick 已排队：{span}，收盘后自动开始")
        else:
            self._set_tick_backfill_status(f"历史补齐：{span}，准备中…")
            self._dm_write(f"开始补齐历史 tick：{span}，回看 {lookback} 天，{'、'.join(mains)}")

        def pause_record() -> None:
            if not (resume and recorder is not None):
                return
            try:
                if recorder.running:
                    recorder.stop(timeout=10)
                self.context.post_to_main(
                    lambda: self._dm_write("补齐历史 tick：实时采集已暂停，下载完自动恢复")
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("暂停实时 tick 采集失败：{}", exc)

        def restore_record() -> None:
            if not (resume and recorder is not None):
                return
            try:
                if not recorder.running:
                    recorder.start()
                    logger.info("历史 tick 补齐暂停等待，实时采集已恢复")
            except Exception as exc:  # noqa: BLE001
                logger.warning("恢复实时 tick 采集失败：{}", exc)

        self._run_download(
            settings,
            label="历史补齐",
            on_start=None if reason else pause_record,
            on_finish=restore_record,
            on_pause=lambda _m: restore_record(),
            on_wake=pause_record,
        )

    @wrap_slot
    def _on_synth_tick_bars(self) -> None:
        from src.data.tick.recorder import tick_settings
        from src.data.tick.synthesize import synthesize_symbol

        if self._tick_synth_busy:
            self._dm_write("tick 合成还在跑，等这一轮结束再点")
            return
        symbols = [
            str(item) for item in symbols_from_cfg(self.context.cfg) if str(item).strip()
        ]
        if not symbols:
            warn(self, "还不能合成", "「品种与合约.xlsx」还没有启用的合约。")
            return
        settings = tick_settings(self.context.cfg)
        self._tick_synth_busy = True
        self._dm_write(f"开始合成 tick K 线：{'、'.join(symbols)}")

        def work() -> None:
            try:
                for symbol in symbols:
                    try:
                        report = synthesize_symbol(
                            symbol,
                            database=settings["database"],
                            bar_store=settings["bar_store"],
                            periods=settings["synth_periods"],
                        )
                        logger.info(
                            "tick 合成 {}：tick {} 条（丢 {}），写库 {}",
                            symbol,
                            report["ticks"],
                            report["dropped"],
                            report["bars"],
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.opt(exception=exc).error("tick 合成 {} 失败", symbol)
                        logger.warning("tick 合成 {} 失败：{}", symbol, exc)
            finally:
                self._tick_synth_busy = False

        threading.Thread(target=work, name="QtTickSynth", daemon=True).start()

    @wrap_slot
    def _on_download_history_tick(self) -> None:
        from src.data.tick.downloader import (
            download_settings,
            main_cont_list_from_symbols,
        )

        if self._tick_download_busy:
            self._request_stop_tick_download()
            return
        recorder = self._tick_recorder
        if recorder is not None and recorder.running:
            if not confirm(
                self,
                "下载历史 tick",
                "实时采集还在跑，下载会再开一条天勤连接。免费账号可能被挤掉。"
                "建议先停采集再下。仍要继续？",
                ok_text="继续",
                cancel_text="取消",
            ):
                return

        dialog = QDialog(self)
        dialog.setWindowTitle("下载历史 tick")
        dialog.resize(440, 360)
        box = QVBoxLayout(dialog)
        box.setContentsMargins(16, 16, 16, 16)
        box.setSpacing(8)
        box.addWidget(
            _note(
                "需要天勤专业版或试用权限。先选一小段日期验证，成功后再拉长区间。\n"
                "合约用启用合约转成主连。已下过的天会跳过，可断点续传。\n"
                "盘中开始会先排队，收盘后自动继续；下载中再点一次按钮可停止。"
            )
        )
        today = QDate.currentDate()
        box.addWidget(_dim("开始日期"))
        start_edit = date_edit(today.addDays(-7))
        box.addWidget(start_edit)
        box.addWidget(_dim("结束日期"))
        end_edit = date_edit(today)
        box.addWidget(end_edit)
        dry_check = QCheckBox("只列计划，不真正下载")
        box.addWidget(dry_check)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("Ghost")
        cancel.clicked.connect(dialog.reject)
        buttons.addWidget(cancel)
        start = QPushButton("开始")
        start.setObjectName("Primary")
        buttons.addWidget(start)
        box.addLayout(buttons)

        def _start() -> None:
            settings = download_settings(self.context.cfg)
            settings["enabled"] = True
            settings["start"] = date_text(start_edit)
            settings["end"] = date_text(end_edit)
            mains = list(settings.get("main_cont_list") or [])
            if not mains:
                mains = main_cont_list_from_symbols(
                    [str(item) for item in symbols_from_cfg(self.context.cfg)]
                )
            settings["main_cont_list"] = mains
            if not mains:
                warn(dialog, "还不能下载", "「品种与合约.xlsx」还没有启用的合约，也无法从配置读到主连名单。")
                return
            dry = dry_check.isChecked()
            dialog.accept()
            self._set_tick_backfill_status("历史 tick：准备中…")
            self._dm_write(
                f"{'只列计划' if dry else '开始下载'}历史 tick：{settings['start']} ~ "
                f"{settings['end']} {'、'.join(mains)}"
            )
            self._run_download(settings, label="历史下载", dry_run=dry)

        start.clicked.connect(_start)
        dialog.exec()

    # ------------------------------ 库存与质检 ------------------------------

    def _open_local_file(self, path: Path | str) -> bool:
        try:
            os.startfile(str(path))  # type: ignore[attr-defined]  # noqa: S606
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("打开本地文件失败 {}: {}", path, exc)
            return False

    @wrap_slot
    def _on_show_kline_inventory(self) -> None:
        from src.data.inventory import (
            collect_kline_inventory,
            inventory_message,
            write_kline_inventory,
        )

        try:
            book = collect_kline_inventory(self.context.root_dir)
            path = write_kline_inventory(self.context.root_dir, book)
        except Exception as exc:  # noqa: BLE001
            logger.exception("查看本地K线库存失败")
            error(self, "打不开库存", str(exc))
            return
        opened = self._open_local_file(path)
        self._dm_write(f"本地K线库存 {inventory_message(book)} | {path}")
        if not opened:
            error(
                self,
                "打不开统计表",
                f"表已经写好，但系统没能打开 Excel。\n请自己打开：\n{path}",
            )

    @wrap_slot
    def _on_clear_rebuilt_klines(self) -> None:
        from src.data.inventory import preview_rebuilt_klines, purge_rebuilt_klines
        from src.data.periods import period_label

        tick_store = str(
            ((self.context.cfg.get("data") or {}).get("tick") or {}).get("bar_store") or ""
        )
        try:
            seen = preview_rebuilt_klines(
                self.context.root_dir, tick_store=tick_store or None
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("预览拼合K线失败")
            error(self, "打不开本地库", str(exc))
            return
        if not seen["clean_n"] and not seen["tick_n"] and not seen["csv_keys"]:
            info(self, "没有可清的", "本地没有 2 分钟及以上的拼合K线。")
            return
        periods = "、".join(period_label(period) for period in seen["periods"]) or "无"
        ask = (
            f"将清除本地拼合K线：{periods}。\n\n"
            f"清洗库 {seen['clean_n']} 根，tick 合成库 {seen['tick_n']} 根。\n"
            "1 分钟 K 线、日线/周线、tick 原始数据都不会删除。\n\n"
            "清完后需要重新拉取或合成这些周期，并重跑回测。继续？"
        )
        if not confirm(self, "清除拼合K线", ask, ok_text="继续", cancel_text="取消"):
            return
        try:
            result = purge_rebuilt_klines(
                self.context.root_dir, tick_store=tick_store or None
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("清除拼合K线失败")
            error(self, "清除失败", str(exc))
            return
        msg = (
            f"已清除拼合K线：清洗库 {result['clean_deleted']} 根，"
            f"tick 合成库 {result['tick_deleted']} 根。\n"
            "1 分钟 K 线和 tick 原始数据已保留。"
        )
        if result["csv_locked"]:
            msg += (
                "\n以下 CSV 正被占用，已标记跳过；关掉 Excel 后再清一次：\n"
                + "\n".join(result["csv_locked"])
            )
        self._dm_write(msg.replace("\n", " | "))
        info(self, "已清除", msg)

    @wrap_slot
    def _on_purge_local_klines(self) -> None:
        from src.data.inventory import preview_purge, purge_klines
        from src.data.periods import PERIOD_MENU, canonical_period
        from src.data.quote_check import BACKTEST_SOURCE_LABELS, normalize_source

        dialog = QDialog(self)
        dialog.setWindowTitle("删除本地K线")
        dialog.resize(540, 640)
        box = QVBoxLayout(dialog)
        box.setContentsMargins(16, 16, 16, 16)
        box.setSpacing(8)
        box.addWidget(
            _note(
                "某一家质量差时，只删这一家，再重新拉。不会点买卖。\n"
                "至少选一个数据源，或填一个合约。时间段留空表示这一组全部时间。\n"
                "若 CSV 正用 Excel 打开，请先关掉，否则清洗库删了还会被旧表补回来。"
            )
        )

        box.addWidget(_dim("数据源"))
        source_combo = QComboBox()
        source_combo.addItems(["不限", *list(BACKTEST_SOURCE_LABELS)])
        box.addWidget(source_combo)

        box.addWidget(_dim("合约（如 fu2701，留空=该数据源全部合约）"))
        current = self.symbol_combo.currentText().strip()
        symbol_edit = symbol_combo(
            current if current != PLACEHOLDER_SYMBOL else "",
            self.context.cfg,
            placeholder="fu2701",
        )
        box.addWidget(symbol_edit)

        box.addWidget(_dim("周期"))
        period_pick = QComboBox()
        period_pick.addItems(["不限", *[x for x in PERIOD_MENU if x != "自定义"]])
        box.addWidget(period_pick)

        box.addWidget(_dim("从（可空）"))
        from_widget = OptionalDateTime(default=QDate.currentDate().addDays(-30))
        box.addWidget(from_widget)
        box.addWidget(_dim("到（可空）"))
        to_widget = OptionalDateTime(default=QDate.currentDate())
        box.addWidget(to_widget)

        box.addWidget(_dim("删哪一份"))
        layer_combo = QComboBox()
        layer_combo.addItems(["两份都删", "只删清洗后（开仓看的）", "只删接口原样"])
        box.addWidget(layer_combo)

        hint = _note("")
        box.addWidget(hint)

        def _args() -> dict[str, Any]:
            source_label = source_combo.currentText().strip()
            source = None if source_label in {"", "不限"} else normalize_source(source_label)
            period_text = period_pick.currentText().strip()
            period = (
                None if period_text in {"", "不限"} else canonical_period(period_text)
            )
            layer_label = layer_combo.currentText()
            layers = "both"
            if "清洗" in layer_label:
                layers = "clean"
            elif "原样" in layer_label:
                layers = "raw"
            return {
                "source": source,
                "symbol": symbol_edit.text().strip() or None,
                "period": period,
                "ts_from": from_widget.value() or None,
                "ts_to": to_widget.value() or None,
                "layers": layers,
            }

        def _preview() -> None:
            try:
                seen = preview_purge(self.context.root_dir, **_args())
            except Exception as exc:  # noqa: BLE001
                hint.setText(str(exc))
                return
            hint.setText(
                f"将删除清洗后 {seen['clean_n']} 根、接口原样 {seen['raw_n']} 根。"
                "确认后不可恢复，请再点下面的删除。"
            )

        def _do_delete() -> None:
            try:
                seen = preview_purge(self.context.root_dir, **_args())
            except Exception as exc:  # noqa: BLE001
                error(dialog, "还不能删", str(exc))
                return
            if seen["clean_n"] + seen["raw_n"] <= 0:
                info(dialog, "没有可删的", "按现在的条件，库里没有匹配的K线。")
                return
            if not confirm(
                dialog,
                "确认删除",
                f"将删除清洗后 {seen['clean_n']} 根、接口原样 {seen['raw_n']} 根。\n"
                "删完若要再用，请重新拉这一家。不可恢复。",
                ok_text="删除",
                cancel_text="取消",
            ):
                return
            try:
                result = purge_klines(self.context.root_dir, **_args())
            except Exception as exc:  # noqa: BLE001
                logger.exception("删除本地K线失败")
                error(dialog, "删除失败", str(exc))
                return
            msg = f"已删除清洗后 {result['clean_deleted']} 根、接口原样 {result['raw_deleted']} 根。"
            locked = list(result.get("csv_locked") or [])
            if locked:
                msg += (
                    "\n\n有 CSV 正被 Excel 打开，没能一起改掉。\n"
                    "请先关掉这些表，再点一次删除（否则下次读图会把旧 CSV 补回库里）：\n"
                    + "\n".join(locked)
                )
            self._dm_write(f"删除本地K线 {msg.replace(chr(10), ' ')}")
            info(dialog, "已删除" if not locked else "库已删，CSV 还被占用", msg)
            if not locked:
                dialog.accept()

        buttons = QHBoxLayout()
        preview_btn = QPushButton("先看要删多少")
        preview_btn.setObjectName("Ghost")
        preview_btn.clicked.connect(_preview)
        buttons.addWidget(preview_btn)
        buttons.addStretch(1)
        delete_btn = QPushButton("确认删除")
        delete_btn.setObjectName("Danger")
        delete_btn.clicked.connect(_do_delete)
        buttons.addWidget(delete_btn)
        box.addLayout(buttons)
        dialog.exec()

    @wrap_slot
    def _on_inspect_local_kline(self) -> None:
        from src.data.bar_inspect import format_kline_inspect, inspect_kline
        from src.data.periods import PERIOD_MENU, canonical_period, period_label
        from src.data.quote_check import BACKTEST_SOURCE_LABELS, normalize_source

        dialog = QDialog(self)
        dialog.setWindowTitle("查看这根K线")
        dialog.resize(560, 700)
        box = QVBoxLayout(dialog)
        box.setContentsMargins(16, 16, 16, 16)
        box.setSpacing(8)
        box.addWidget(
            _note(
                "对照同花顺信息框时，开盘、最高、最低、收盘、成交量都能对。\n"
                "今结、涨跌、日增仓本地没有；持仓量只有同花顺读图存的那批才有。"
                "时间是这根K线的结束时刻。不下单。"
            )
        )

        box.addWidget(_dim("数据源"))
        source_combo = QComboBox()
        source_combo.addItems(list(BACKTEST_SOURCE_LABELS))
        default_src = str(((self.context.cfg.get("data") or {}).get("source") or "akshare"))
        from src.data.quote_check import source_label

        label = source_label(default_src)
        index = source_combo.findText(label)
        source_combo.setCurrentIndex(index if index >= 0 else 0)
        box.addWidget(source_combo)

        box.addWidget(_dim("合约（如 fu2701）"))
        current = self.symbol_combo.currentText().strip()
        symbol_edit = symbol_combo(
            current if current != PLACEHOLDER_SYMBOL else "",
            self.context.cfg,
            placeholder="fu2701",
        )
        box.addWidget(symbol_edit)

        box.addWidget(_dim("周期"))
        period_pick = QComboBox()
        period_values = [x for x in PERIOD_MENU if x != "自定义"]
        period_pick.addItems(period_values)
        default_period = period_label(self._dm_period())
        if default_period in period_values:
            period_pick.setCurrentText(default_period)
        box.addWidget(period_pick)

        box.addWidget(_dim("日期"))
        when_date = date_edit(QDate.currentDate())
        box.addWidget(when_date)
        box.addWidget(_dim("时间（日线、周线可不选；分钟线要选到这根结束时刻）"))
        when_time = OptionalDateTime(default=QDate.currentDate())
        box.addWidget(when_time)

        result = QPlainTextEdit()
        result.setReadOnly(True)
        result.setPlainText("选好日期和时间后点「查看」。不会改库，也不会下单。")
        box.addWidget(result, 1)
        last_paths: dict[str, str] = {}

        def _lookup() -> dict[str, Any] | None:
            try:
                book = inspect_kline(
                    self.context.root_dir,
                    source=normalize_source(source_combo.currentText()),
                    symbol=symbol_edit.text().strip(),
                    period=canonical_period(period_pick.currentText()),
                    date_text=date_text(when_date),
                    time_text=when_time.value(),
                )
            except ValueError as exc:
                result.setPlainText(str(exc))
                return None
            except Exception as exc:  # noqa: BLE001
                logger.exception("查看这根K线失败")
                result.setPlainText(f"查看失败：{exc}")
                return None
            last_paths.clear()
            last_paths.update(book.get("paths") or {})
            result.setPlainText(format_kline_inspect(book))
            self._dm_write(
                f"查看K线 {book.get('source_label')} {book.get('symbol')} "
                f"{book.get('period_label')} {book.get('when')}"
            )
            return book

        def _open_csv() -> None:
            if not last_paths.get("csv"):
                _lookup()
            path = last_paths.get("csv") or ""
            if not path:
                return
            if not Path(path).exists():
                result.appendPlainText(
                    f"\n\n还没有这份 CSV。\n{path}\n可改点「打开库存文件夹」。"
                )
                return
            if not self._open_local_file(path):
                result.appendPlainText(f"\n\n系统没能打开：{path}")

        def _open_folder() -> None:
            folder = last_paths.get("folder") or str(
                self.context.root_dir / "data" / "klines"
            )
            Path(folder).mkdir(parents=True, exist_ok=True)
            if not self._open_local_file(folder):
                result.appendPlainText(f"\n\n打不开文件夹：{folder}")

        buttons = QHBoxLayout()
        look = QPushButton("查看")
        look.setObjectName("Primary")
        look.clicked.connect(_lookup)
        buttons.addWidget(look)
        csv_btn = QPushButton("打开对应CSV")
        csv_btn.setObjectName("Ghost")
        csv_btn.clicked.connect(_open_csv)
        buttons.addWidget(csv_btn)
        buttons.addStretch(1)
        folder_btn = QPushButton("打开库存文件夹")
        folder_btn.setObjectName("Ghost")
        folder_btn.clicked.connect(_open_folder)
        buttons.addWidget(folder_btn)
        box.addLayout(buttons)
        dialog.exec()

    @wrap_slot
    def _on_check_quote_quality(self) -> None:
        from src.data.quality import inspect_quote_book, write_quality_report

        symbol = self.symbol_combo.currentText().strip()
        period = self._dm_period()
        if not symbol or symbol == PLACEHOLDER_SYMBOL:
            warn(self, "还不能检查", "请先选一个合约。")
            return
        try:
            report = inspect_quote_book(
                self.context.root_dir, symbol, period, cfg=self.context.cfg
            )
            path = write_quality_report(self.context.root_dir, report)
        except Exception as exc:  # noqa: BLE001
            logger.exception("检查行情质量失败")
            error(self, "检查失败", str(exc))
            return
        title = {"ok": "行情能用", "watch": "该看一眼", "empty": "还没有库存"}.get(
            report.status, "行情质量"
        )
        info(self, title, f"{report.message}\n\n已保存 {path}")
        self._open_local_file(path)
        self._dm_write(f"行情质量 {symbol} {report.status} | {path}")

    @wrap_slot
    def _on_audit_oi_coverage(self) -> None:
        from src.data.bar_store import BarStore

        data_cfg = self.context.cfg.get("data") or {}
        store = BarStore(
            self.context.root_dir
            / str(data_cfg.get("cache_dir", "data/klines"))
            / "market.sqlite"
        )
        rows = [store.coverage(item["symbol"], item["period"]) for item in store.summarize()]
        if not rows:
            info(self, "还没有K线", "本地K线库是空的，先补齐K线再审计持仓量。")
            return
        out = (
            self.context.root_dir
            / "data"
            / "factor_mining"
            / "持仓量覆盖审计.csv"
        )
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["合约", "周期", "根数", "持仓量非空", "覆盖率", "首根", "末根"])
            for row in rows:
                writer.writerow(
                    [
                        row["symbol"],
                        row["period"],
                        row["n"],
                        row["oi_n"],
                        f"{row['oi_ratio']:.2%}",
                        row["ts_from"],
                        row["ts_to"],
                    ]
                )
        ok = sum(1 for row in rows if row["oi_ratio"] >= 0.90)
        info(
            self,
            "持仓量覆盖",
            f"{len(rows)} 组（合约+周期）中有 {ok} 组达到 90%。\n已保存 {out}",
        )
        self._open_local_file(out)
        self._dm_write(f"持仓量覆盖审计 {ok}/{len(rows)} 组达标 | {out}")

    @wrap_slot
    def _on_show_tick_inventory(self) -> None:
        from src.data.tick.downloader import download_settings
        from src.data.tick.inventory import (
            collect_tick_inventory,
            tick_inventory_message,
            write_tick_inventory,
        )

        try:
            settings = download_settings(self.context.cfg)
            book = collect_tick_inventory(
                self.context.root_dir,
                database=settings["database"],
                history_dir=settings["out_dir"],
            )
            path = write_tick_inventory(self.context.root_dir, book)
        except Exception as exc:  # noqa: BLE001
            logger.exception("查看本地tick库存失败")
            error(self, "打不开库存", str(exc))
            return
        opened = self._open_local_file(path)
        self._dm_write(f"本地tick库存 {tick_inventory_message(book)} | {path}")
        self._refresh_tick_card()
        if not opened:
            error(
                self,
                "打不开统计表",
                f"表已经写好，但系统没能打开 Excel。\n请自己打开：\n{path}",
            )

    @wrap_slot
    def _on_inspect_ticks(self) -> None:
        from src.data.tick.downloader import download_settings
        from src.data.tick.manage import format_tick_inspect, inspect_ticks

        settings = download_settings(self.context.cfg)
        dialog = QDialog(self)
        dialog.setWindowTitle("查看这段tick")
        dialog.resize(560, 620)
        box = QVBoxLayout(dialog)
        box.setContentsMargins(16, 16, 16, 16)
        box.setSpacing(8)
        box.addWidget(
            _note(
                "只看本地已经存下的 tick，不拉网、不改数、不下单。\n"
                "时间段留空表示这一合约全部。夜盘过零点算第二天，"
                "抽查夜盘请把「到」多选一天。"
            )
        )
        box.addWidget(_dim("合约（fu2701 或 SHFE.fu2701）"))
        current = self.symbol_combo.currentText().strip()
        symbol_edit = symbol_combo(
            current if current != PLACEHOLDER_SYMBOL else "",
            self.context.cfg,
            placeholder="fu2701 或 SHFE.fu2701",
        )
        box.addWidget(symbol_edit)
        box.addWidget(_dim("从（可空）"))
        from_widget = OptionalDateTime(default=QDate.currentDate().addDays(-1))
        box.addWidget(from_widget)
        box.addWidget(_dim("到（可空）"))
        to_widget = OptionalDateTime(default=QDate.currentDate())
        box.addWidget(to_widget)
        result = QPlainTextEdit()
        result.setReadOnly(True)
        result.setPlainText("选好合约和时间后点「查看」。不会改库。")
        box.addWidget(result, 1)

        def _lookup() -> None:
            try:
                book = inspect_ticks(
                    database=settings["database"],
                    symbol=symbol_edit.text().strip(),
                    ts_from=from_widget.value() or None,
                    ts_to=to_widget.value() or None,
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("查看这段tick失败")
                result.setPlainText(f"查看失败：{exc}")
                return
            result.setPlainText(format_tick_inspect(book))

        def _open_folder() -> None:
            folder = Path(settings["database"]).parent
            folder.mkdir(parents=True, exist_ok=True)
            if not self._open_local_file(folder):
                result.appendPlainText(f"\n\n打不开文件夹：{folder}")

        buttons = QHBoxLayout()
        look = QPushButton("查看")
        look.setObjectName("Primary")
        look.clicked.connect(_lookup)
        buttons.addWidget(look)
        buttons.addStretch(1)
        folder_btn = QPushButton("打开tick文件夹")
        folder_btn.setObjectName("Ghost")
        folder_btn.clicked.connect(_open_folder)
        buttons.addWidget(folder_btn)
        box.addLayout(buttons)
        dialog.exec()

    @wrap_slot
    def _on_purge_ticks(self) -> None:
        from src.data.tick.downloader import download_settings
        from src.data.tick.manage import preview_purge_ticks, purge_ticks

        recorder = self._tick_recorder
        if recorder is not None and recorder.running:
            if not confirm(
                self,
                "删除本地tick",
                "实时采集还在跑，删库可能和正在写入打架。建议先停采集再删。仍要继续？",
                ok_text="继续",
                cancel_text="取消",
            ):
                return

        settings = download_settings(self.context.cfg)
        dialog = QDialog(self)
        dialog.setWindowTitle("删除本地tick")
        dialog.resize(540, 620)
        box = QVBoxLayout(dialog)
        box.setContentsMargins(16, 16, 16, 16)
        box.setSpacing(8)
        box.addWidget(
            _note(
                "某一段 tick 很乱时，整段删掉再点「下载历史 tick」重下。\n"
                "不会改留下的 tick，只整段删除。时间段留空表示这一合约全部。\n"
                "会同时忘掉这段的下载续传，并删对应历史 csv，否则下次还会跳过。"
            )
        )
        box.addWidget(_dim("合约（fu2701 或 SHFE.fu2701，必填）"))
        current = self.symbol_combo.currentText().strip()
        symbol_edit = symbol_combo(
            current if current != PLACEHOLDER_SYMBOL else "",
            self.context.cfg,
            placeholder="fu2701 或 SHFE.fu2701",
        )
        box.addWidget(symbol_edit)
        box.addWidget(_dim("从（可空）"))
        from_widget = OptionalDateTime(default=QDate.currentDate().addDays(-1))
        box.addWidget(from_widget)
        box.addWidget(_dim("到（可空）"))
        to_widget = OptionalDateTime(default=QDate.currentDate())
        box.addWidget(to_widget)
        synth_check = QCheckBox("同时删这段 tick 合成的K线")
        synth_check.setChecked(True)
        box.addWidget(synth_check)
        hint = _note("")
        box.addWidget(hint)

        def _args() -> dict[str, Any]:
            return {
                "symbol": symbol_edit.text().strip(),
                "ts_from": from_widget.value() or None,
                "ts_to": to_widget.value() or None,
            }

        def _preview() -> None:
            try:
                seen = preview_purge_ticks(database=settings["database"], **_args())
            except Exception as exc:  # noqa: BLE001
                hint.setText(str(exc))
                return
            hint.setText(
                f"将删除 {seen['exchange']}.{seen['symbol']} 共 {seen['count']} 笔"
                f"（{seen['start'] or '起'} ~ {seen['end'] or '止'}）。"
                "确认后不可恢复，请再点下面的删除。"
            )

        def _do_delete() -> None:
            try:
                seen = preview_purge_ticks(database=settings["database"], **_args())
            except Exception as exc:  # noqa: BLE001
                error(dialog, "还不能删", str(exc))
                return
            if int(seen.get("count") or 0) <= 0:
                info(dialog, "没有可删的", "按现在的条件，库里没有匹配的 tick。")
                return
            if not confirm(
                dialog,
                "确认删除",
                f"将删除 {seen['exchange']}.{seen['symbol']} 共 {seen['count']} 笔。\n"
                "对应历史 csv 和续传标记也会清掉，然后才能重新下载。不可恢复。",
                ok_text="删除",
                cancel_text="取消",
            ):
                return
            try:
                result = purge_ticks(
                    self.context.root_dir,
                    database=settings["database"],
                    history_dir=settings["out_dir"],
                    also_synth_bars=bool(synth_check.isChecked()),
                    **_args(),
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("删除本地tick失败")
                error(dialog, "删除失败", str(exc))
                return
            bars = result.get("synth_bars") or {}
            msg = (
                f"已删除 {result['exchange']}.{result['symbol']} {result['deleted']} 笔。"
                f"续传忘掉 {result.get('manifest_cleared') or 0} 块，"
                f"csv 删掉 {len(result.get('csv_deleted') or [])} 个。"
            )
            if bars.get("clean_deleted") or bars.get("raw_deleted"):
                msg += (
                    f" 合成K线删了清洗 {bars.get('clean_deleted') or 0} 根、"
                    f"原样 {bars.get('raw_deleted') or 0} 根。"
                )
            locked = list(result.get("csv_locked") or [])
            if locked:
                msg += (
                    "\n有 csv 正被占用，请关掉后再删一次，否则重下仍可能跳过：\n"
                    + "\n".join(locked)
                )
            self._dm_write(f"删除本地tick {msg.replace(chr(10), ' ')}")
            self._refresh_tick_card()
            info(dialog, "已删除" if not locked else "库已删，csv 还被占用", msg)
            if not locked:
                dialog.accept()

        buttons = QHBoxLayout()
        preview_btn = QPushButton("先看要删多少")
        preview_btn.setObjectName("Ghost")
        preview_btn.clicked.connect(_preview)
        buttons.addWidget(preview_btn)
        buttons.addStretch(1)
        delete_btn = QPushButton("确认删除")
        delete_btn.setObjectName("Danger")
        delete_btn.clicked.connect(_do_delete)
        buttons.addWidget(delete_btn)
        box.addLayout(buttons)
        dialog.exec()

    # ------------------------------ 缓存与目录 ------------------------------

    @wrap_slot
    def refresh(self) -> None:
        from src.data.kline import apply_fetch_cache_from_cfg, fetch_cache_info

        # 先按当前配置套一次上限，再读概况（避免界面数字与生效值脱节）
        try:
            apply_fetch_cache_from_cfg(self.context.cfg)
        except Exception:  # noqa: BLE001
            pass
        try:
            info_row = fetch_cache_info()
        except Exception as exc:  # noqa: BLE001
            self.cache_entries.setText(f"读取失败：{exc}")
            return
        self.cache_entries.setText(str(info_row.get("entries", 0)))
        self.cache_bytes.setText(f"{float(info_row.get('bytes') or 0) / 1024:.1f} KB")
        max_entries = int(info_row.get("max_entries") or 0)
        max_mb = float(info_row.get("max_bytes") or 0) / (1024 * 1024)
        self.cache_limit.setText(f"{max_entries} 张 / {max_mb:.0f} MB")
        # 输入框跟生效值对齐（用户正在改、尚未应用时不抢焦点覆盖——仅当未聚焦）
        if not self.cache_max_entries.hasFocus():
            self.cache_max_entries.setValue(max(1, max_entries))
        if not self.cache_max_mb.hasFocus():
            self.cache_max_mb.setValue(max(8, int(round(max_mb))))

    @wrap_slot
    def _apply_cache_limits(self) -> None:
        """把界面上限写入 runtime 配置并立刻生效。"""
        from src.data.kline import configure_fetch_cache

        entries = int(self.cache_max_entries.value())
        mb = int(self.cache_max_mb.value())
        runtime = self.context.cfg.setdefault("runtime", {})
        if not isinstance(runtime, dict):
            runtime = {}
            self.context.cfg["runtime"] = runtime
        runtime["fetch_cache_max_entries"] = entries
        runtime["fetch_cache_max_mb"] = mb
        try:
            configure_fetch_cache(max_entries=entries, max_mb=mb)
            self.context.save()
        except Exception as exc:  # noqa: BLE001
            warn(self, "应用上限失败", str(exc))
            return
        self.catalog_status.setText(f"缓存上限已改为 {entries} 张 / {mb} MB，并写入配置")
        self.refresh()

    @wrap_slot
    def _clear_cache(self) -> None:
        from src.data.kline import clear_fetch_cache

        clear_fetch_cache()
        self.catalog_status.setText("进程缓存已清空")
        self.refresh()

    @wrap_slot
    def _refresh_catalog(self) -> None:
        try:
            from src.data.catalog import refresh_all

            result = refresh_all(self.context.root_dir, self.context.cfg)
        except Exception as exc:  # noqa: BLE001
            self.catalog_status.setText(f"刷新失败：{exc}")
            return
        parts = [f"{key} {value}" for key, value in result.items()]
        self.catalog_status.setText("已刷新：" + " · ".join(parts))

    def _open_dir(self, rel: str) -> None:
        path: Path = self.context.root_dir / rel
        path.mkdir(parents=True, exist_ok=True)
        self._open_local_file(path)


def _time_edit(default: QTime) -> QTimeEdit:
    edit = QTimeEdit()
    edit.setDisplayFormat("HH:mm")
    edit.setTime(default)
    return edit


def _dim(text: str) -> QLabel:
    label = QLabel(text)
    label.setStyleSheet(f"color: {T.TEXT_SECONDARY};")
    return label


def _note(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("CardNote")
    label.setWordWrap(True)
    return label
