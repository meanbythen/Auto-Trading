"""K线管理页：同花顺读图、本地K线库存、查看/删除/清理与解析缓存。"""

from __future__ import annotations

import csv
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger
from PySide6.QtCore import QDate, QTime, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.models.catalog import period_combo, symbol_combo
from src.qt_ui.pages.backtest_page import date_edit, date_text, symbols_from_cfg
from src.qt_ui.pages.data_common import (
    PLACEHOLDER_SYMBOL,
    OptionalDateTime,
    _dim,
    _note,
    _time_edit,
    open_local_file,
    write_activity_log,
)
from src.qt_ui.widgets.card import Card, FormGrid
from src.qt_ui.widgets.dialogs import confirm, error, info, warn, wrap_slot


class KlineManagePage(QWidget):
    """K线管理：读图入本地库、库存增删查与解析缓存维护。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._dm_scraping = False
        self._dm_progress_logged = -1
        self._closing = False
        self._build_ui()
        self._reload_symbols()
        self._setup_page_state()
        self._refresh_estimate()
        self.refresh()
        self._shortcut = QShortcut(QKeySequence("Escape"), self)
        self._shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        self._shortcut.activated.connect(self._on_stop_scrape)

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
            "本地K线的增加、删除、查看，不修改已存储基础数据。"
            "读图只写本地库，不会点买卖；按 ESC 或点「停止读图」可中止。"
        )
        intro.setObjectName("CardNote")
        intro.setWordWrap(True)
        left.addWidget(intro)
        left.addWidget(self._build_scrape_card())
        left.addWidget(self._build_inventory_card())
        left.addWidget(self._build_cache_card())
        left.addStretch(1)
        scroll.setWidget(content)

        log_card = Card("读图与库存状态", "每次读图、库存操作和缓存维护的结果都会追加在这里")
        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setPlaceholderText("本地 K 线库状态会显示在这里。")
        self.log_box.setMinimumWidth(340)
        log_card.body().addWidget(self.log_box, 1)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(scroll)
        splitter.addWidget(log_card)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([500, 500])
        root.addWidget(splitter, 1)

    def _dm_write(self, text: str) -> None:
        write_activity_log(self.log_box, self.context, text, closing=self._closing)

    def on_show(self) -> None:
        self._reload_symbols()
        self._refresh_estimate()
        self.refresh()

    def shutdown(self) -> None:
        self._closing = True
        state = getattr(self, "_page_state", None)
        if state is not None:
            state.flush()

    def _setup_page_state(self) -> None:
        """恢复上次改过的合约、周期和时段；结束时间默认仍跟当前时间走。"""
        from src.qt_ui.page_state import PageState

        self._page_state = PageState(
            self.context, "kline_manage", extra=self._extra_page_state
        )
        self._page_state.bind("symbol", self.symbol_combo)
        self._page_state.bind("period", self.period_combo)
        self._page_state.bind("period_custom", self.period_custom)
        self._page_state.bind("start_date", self.start_date)
        self._page_state.bind("start_time", self.start_time)
        # 结束时间只在上次明确固定在历史时段时才恢复；否则保持「现在」。
        self._page_state.bind("end_date", self.end_date, restore=False)
        self._page_state.bind("end_time", self.end_time, restore=False)
        state = self._page_state.restore()
        if str(state.get("end_mode") or "") == "fixed":
            saved_date = QDate.fromString(str(state.get("end_date") or ""), "yyyy-MM-dd")
            saved_time = QTime.fromString(str(state.get("end_time") or ""), "HH:mm")
            if saved_date.isValid():
                self.end_date.setDate(saved_date)
            if saved_time.isValid():
                self.end_time.setTime(saved_time)
        try:
            self._dm_range()
        except ValueError:
            # 隔了几天再打开时，上次的开始时间可能已晚于「现在」，退回默认近 7 天。
            self.start_date.setDate(QDate.currentDate().addDays(-7))
            self.start_time.setTime(QTime.currentTime())
        self._on_period_changed(self.period_combo.currentText())

    def _extra_page_state(self) -> dict[str, str]:
        from src.data.ths_chart import _target_is_latest

        end_text = f"{date_text(self.end_date)} {self.end_time.time().toString('HH:mm')}:00"
        try:
            latest = _target_is_latest(datetime.fromisoformat(end_text), self._dm_period())
        except Exception:  # noqa: BLE001 - 时间没填对时按「跟随现在」处理
            latest = True
        return {
            "end_mode": "latest" if latest else "fixed",
            "end_date": date_text(self.end_date),
            "end_time": self.end_time.time().toString("HH:mm"),
        }

    def _open_local_file(self, path: Path | str) -> bool:
        return open_local_file(path)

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

        self.ths_period_hint = QLabel(
            "同花顺读图只支持 15 分钟及以下（1/5/15 分钟）。同花顺 30/60 分钟的切分和本程序不同，"
            "不要用同花顺图读 30/60 分钟；需要本程序口径的 30/60 分钟时，用本地已保存的 5/15 分钟 K 线合成，"
            "合成前会检查 5/15 分钟是否齐全，缺了会先提醒补全且不合成。"
        )
        self.ths_period_hint.setObjectName("CardNote")
        self.ths_period_hint.setWordWrap(True)
        card.body().addWidget(self.ths_period_hint)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.scrape_btn = QPushButton("从同花顺读取K线")
        self.scrape_btn.setObjectName("Ghost")
        self.scrape_btn.clicked.connect(self._on_scrape_ths)
        row.addWidget(self.scrape_btn, 1)
        self.stop_btn = QPushButton("停止读图")
        self.stop_btn.setObjectName("Ghost")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._on_stop_scrape)
        row.addWidget(self.stop_btn, 1)
        self.synth_btn = QPushButton("由本地5/15分钟合成30/60")
        self.synth_btn.setObjectName("Ghost")
        self.synth_btn.setToolTip(
            "用本地同花顺 15（或 5）分钟 K 线按本程序切分规则合成 30/60 分钟；"
            "所选时段的 5/15 分钟有缺根时只提示补全，不会合成"
        )
        self.synth_btn.clicked.connect(self._on_synthesize_ths_bars)
        row.addWidget(self.synth_btn, 1)
        # 三个按钮同一风格、等宽等高，整齐排一行。
        for button in (self.scrape_btn, self.stop_btn, self.synth_btn):
            button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            button.setMinimumHeight(34)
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

        # 按功能分组：第一行三个都是「看/查」（库存表、单根K线、持仓量审计），
        # 第二行两个是「清」（按条件删K线、只清拼合K线），每行内按钮等宽铺满。
        row_view = QHBoxLayout()
        row_view.setSpacing(8)
        show = QPushButton("查看本地K线库存")
        show.setObjectName("Ghost")
        show.clicked.connect(self._on_show_kline_inventory)
        row_view.addWidget(show, 1)
        inspect = QPushButton("查看这根K线")
        inspect.setObjectName("Ghost")
        inspect.clicked.connect(self._on_inspect_local_kline)
        row_view.addWidget(inspect, 1)
        audit = QPushButton("持仓量覆盖审计")
        audit.setObjectName("Ghost")
        audit.clicked.connect(self._on_audit_oi_coverage)
        row_view.addWidget(audit, 1)
        card.body().addLayout(row_view)

        row_clean = QHBoxLayout()
        row_clean.setSpacing(8)
        purge = QPushButton("删除本地K线")
        purge.setObjectName("Ghost")
        purge.clicked.connect(self._on_purge_local_klines)
        row_clean.addWidget(purge, 1)
        clear = QPushButton("清除拼合K线")
        clear.setObjectName("Ghost")
        clear.setToolTip("只清拼合K线，保留 1 分钟和 tick 数据")
        clear.clicked.connect(self._on_clear_rebuilt_klines)
        row_clean.addWidget(clear, 1)
        card.body().addLayout(row_clean)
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
        from src.data.ths_chart import ths_period_allowed

        period = self._dm_period()
        if not ths_period_allowed(period):
            self.estimate_label.setText(
                "同花顺读图只支持 15 分钟及以下；当前周期的 30/60 分钟请点「由本地5/15分钟合成30/60」"
                "（本地 5/15 分钟有缺根会先提示补全，不合成）。"
            )
            return
        try:
            start, end = self._dm_range()
            from src.data.coverage import expected_bar_count
            from src.data.periods import period_label

            symbol = self.symbol_combo.currentText().strip()
            if symbol == PLACEHOLDER_SYMBOL:
                symbol = ""
            need = expected_bar_count(start, end, period, symbol=symbol)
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
            text = f"{span} 按{period_label(period)}约需 {need} 根（单次上限 {cap} 根）。"
        self.estimate_label.setText(text)

    def _reload_symbols(self) -> None:
        symbols = [item for item in symbols_from_cfg(self.context.cfg) if item] or [PLACEHOLDER_SYMBOL]
        current = self.symbol_combo.currentText()
        self.symbol_combo.blockSignals(True)
        self.symbol_combo.clear()
        self.symbol_combo.addItems(symbols)
        index = self.symbol_combo.findText(current)
        if index >= 0:
            self.symbol_combo.setCurrentIndex(index)
        else:
            self.symbol_combo.setCurrentIndex(0)
            if current.strip() and current.strip() != PLACEHOLDER_SYMBOL:
                # 手填的合约不在启用名单里，刷新名单时保留，不能悄悄换回第一项。
                self.symbol_combo.setCurrentText(current.strip())
        self.symbol_combo.blockSignals(False)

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
        from src.data.ths_chart import ths_period_allowed

        if not ths_period_allowed(period):
            warn(
                self,
                "同花顺读图只支持 15 分钟及以下",
                "同花顺 30/60 分钟的时间切分和本程序不一样，读进来会缺根，所以不读同花顺 30/60 分钟图。\n"
                "需要本程序口径的 30/60 分钟，请把时段和周期选好后点「由本地5/15分钟合成30/60」；"
                "本地 5/15 分钟有缺根时会先提醒补全，且不执行合成。",
            )
            return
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

    @wrap_slot
    def _on_synthesize_ths_bars(self) -> None:
        """用本地同花顺 5/15 分钟按本程序口径合成 30/60 分钟，短周期不全时不合成。"""
        from src.data.kline import KlineProvider
        from src.data.periods import period_label

        symbol = self.symbol_combo.currentText().strip()
        if not symbol or symbol == PLACEHOLDER_SYMBOL:
            warn(self, "还没有品种", "请先在「品种与合约.xlsx」里把要用的合约启用。")
            return
        try:
            start, end = self._dm_range()
        except ValueError as exc:
            warn(self, "时间不对", str(exc))
            return
        period = self._dm_period()
        try:
            minutes = int(str(period).strip())
        except (TypeError, ValueError):
            minutes = 0
        if minutes < 30:
            warn(
                self,
                "周期不对",
                f"当前周期是 {period_label(period)}。要合成 30/60 分钟，请先把上方周期选成 30 或 60 分钟。",
            )
            return
        start_text = start.strftime("%Y-%m-%d %H:%M:%S")
        end_text = end.strftime("%Y-%m-%d %H:%M:%S")
        self._dm_write(
            f"开始由本地同花顺 5/15 分钟合成 {symbol} {period_label(period)}：{start_text} ~ {end_text} ..."
        )

        def work() -> None:
            try:
                cfg = self.context.clone_cfg()
                data = cfg.setdefault("data", {})
                data["source"] = "ths"
                provider = KlineProvider(cfg)
                result = provider.synthesize_ths_bars(
                    symbol, period, start=start_text, end=end_text
                )
                text = "\n".join(
                    [
                        f"合成完成：由本地同花顺 {period_label(result['source_period'])} 合成 "
                        f"{symbol} {period_label(result['period'])}，{result['synth_n']} 根，"
                        f"{result['bar_from']} ~ {result['bar_to']}",
                        f"新增入库 {result['added']} 根，库存 {result['inventory_n']} 根",
                    ]
                )
                self.context.post_to_main(lambda t=text: self._dm_write(t))
            except Exception as exc:  # noqa: BLE001
                err = str(exc)
                logger.exception("由本地短周期合成同花顺K线失败")
                self.context.post_to_main(lambda m=err: self._dm_write(f"合成失败：{m}"))
                self.context.post_to_main(lambda m=err: warn(self, "没有合成", m))

        threading.Thread(target=work, name="QtThsSynth", daemon=True).start()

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
                "symbol": symbol_edit.currentText().strip() or None,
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
                f"将删除清洗后 {seen['clean_n']} 根、接口原样 {seen['raw_n']} 根，"
                f"并清掉对应的读取记录 {seen.get('ingest_n', 0)} 行。"
                "确认后不可恢复，请再点下面的删除。"
            )

        def _do_delete() -> None:
            try:
                seen = preview_purge(self.context.root_dir, **_args())
            except Exception as exc:  # noqa: BLE001
                error(dialog, "还不能删", str(exc))
                return
            if seen["clean_n"] + seen["raw_n"] + seen.get("ingest_n", 0) <= 0:
                info(dialog, "没有可删的", "按现在的条件，库里没有匹配的K线或读取记录。")
                return
            if not confirm(
                dialog,
                "确认删除",
                f"将删除清洗后 {seen['clean_n']} 根、接口原样 {seen['raw_n']} 根，"
                f"并清掉对应的读取记录 {seen.get('ingest_n', 0)} 行。\n"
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
            msg = (
                f"已删除清洗后 {result['clean_deleted']} 根、接口原样 {result['raw_deleted']} 根，"
                f"清掉读取记录 {result.get('ingest_deleted', 0)} 行。"
            )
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
                    symbol=symbol_edit.currentText().strip(),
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
