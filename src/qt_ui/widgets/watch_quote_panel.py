"""多合约关注盘口（原交易台 5 行盘口迁移到 K 线图页）。

默认显示 5 行关注合约的最新价/买一/卖一/涨跌停，点击价格可切图表或回填下单价格；
「行情总览」页使用 expanded 模式展示完整策略腿/关注合约列表。
"""

from __future__ import annotations

from typing import Any

import time

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.trader.ctp_logic import program_symbol, symbol_key

WATCH_ROWS = 5
WATCH_COLUMNS = ("合约", "最新", "买一", "买一量", "卖一", "卖一量", "涨停", "跌停", "行情时间")
QUOTE_DEFAULTS = {1: "—", 2: "—", 3: "0", 4: "—", 5: "0", 6: "—", 7: "—", 8: "—"}
PRICE_COLS = (1, 2, 4, 6, 7)


def watch_seed(cfg: dict[str, Any]) -> list[str]:
    """盘口清单：当前交易合约排第一，后面跟策略腿里的合约，去重保序。"""
    trade = cfg.get("trade") or {}
    strategy = cfg.get("strategy") or {}
    first = str(trade.get("symbol") or "").strip()
    items = [first] if first else []
    items.extend(
        str(item).strip() for item in (strategy.get("symbols") or []) if str(item).strip()
    )
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        shown = program_symbol(item) or item
        key = symbol_key(shown)
        if key and key not in seen:
            seen.add(key)
            result.append(shown)
    return result or ["fu2701"]


class WatchQuotePanel(QWidget):
    """关注盘口列表。"""

    symbols_changed = Signal()
    price_clicked = Signal(str, str)
    subscribe_requested = Signal()
    diagnose_requested = Signal()
    message = Signal(str)

    def __init__(
        self,
        cfg: dict[str, Any],
        parent: QWidget | None = None,
        *,
        rows: int = WATCH_ROWS,
        expanded: bool = False,
    ) -> None:
        super().__init__(parent)
        self._rows = max(1, int(rows))
        self._expanded = bool(expanded)
        self._watch = watch_seed(cfg)
        self._quote_sig: list[Any] = [None] * self._rows
        self._suppress = False
        self._build_ui()
        self.sync_from_cfg(cfg, force=True)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        self.table = QTableWidget(self._rows, len(WATCH_COLUMNS))
        self.table.setHorizontalHeaderLabels(list(WATCH_COLUMNS))
        self.table.verticalHeader().setVisible(False)
        if self._expanded:
            self.table.setMinimumHeight(240)
            self.table.verticalHeader().setDefaultSectionSize(28)
            self.table.horizontalHeader().setSectionResizeMode(
                QHeaderView.ResizeMode.Stretch
            )
        else:
            self.table.setMinimumHeight(24 + self._rows * 22 + 4)
            self.table.horizontalHeader().setSectionResizeMode(
                QHeaderView.ResizeMode.ResizeToContents
            )
        self.table.setAlternatingRowColors(True)
        for row in range(self._rows):
            for col in range(len(WATCH_COLUMNS)):
                item = QTableWidgetItem("" if col == 0 else QUOTE_DEFAULTS.get(col, "—"))
                if col == 0:
                    item.setToolTip("可直接改成别的合约，或用策略腿合约")
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(row, col, item)
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.cellClicked.connect(self._on_cell_clicked)
        root.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self.sub_btn = QPushButton("订阅行情")
        self.sub_btn.clicked.connect(self.subscribe_requested.emit)
        buttons.addWidget(self.sub_btn)
        self.diag_btn = QPushButton("订阅诊断")
        self.diag_btn.clicked.connect(self.diagnose_requested.emit)
        buttons.addWidget(self.diag_btn)
        buttons.addStretch(1)
        self.local_time = QLabel("—")
        self.local_time.setObjectName("Mono")
        buttons.addWidget(self.local_time)
        root.addLayout(buttons)

    # ---------- 合约名单 ----------
    def symbols(self) -> list[str]:
        result: list[str] = []
        seen: set[str] = set()
        for row in range(self._rows):
            text = self._row_symbol(row)
            key = symbol_key(text)
            if text and key and key not in seen:
                seen.add(key)
                result.append(text)
        return result

    def set_symbols(self, symbols: list[str]) -> None:
        """整表换成给定合约名单（恢复页面设置用），不改配置、不发 symbols_changed。"""
        rows = [str(item).strip() for item in symbols][: self._rows]
        self._suppress = True
        try:
            for row in range(self._rows):
                want = rows[row] if row < len(rows) else ""
                if self._row_symbol(row) != want:
                    item = self.table.item(row, 0)
                    if item is not None:
                        item.setText(want)
                self._clear_row(row)
        finally:
            self._suppress = False

    def _row_symbol(self, row: int) -> str:
        item = self.table.item(row, 0)
        return item.text().strip() if item is not None else ""

    def _index_of(self, symbol: str) -> int:
        key = symbol_key(symbol)
        if not key:
            return -1
        for row in range(self._rows):
            if symbol_key(self._row_symbol(row)) == key:
                return row
        return -1

    def _set_symbol(self, row: int, symbol: str) -> None:
        self._suppress = True
        try:
            item = self.table.item(row, 0)
            if item is not None:
                item.setText(symbol)
        finally:
            self._suppress = False
        self._clear_row(row)

    def _clear_row(self, row: int) -> None:
        self._quote_sig[row] = None
        for col, default in QUOTE_DEFAULTS.items():
            self._set_cell(row, col, default)

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._suppress or item.column() != 0:
            return
        self._clear_row(item.row())
        self.symbols_changed.emit()

    def sync_from_cfg(self, cfg: dict[str, Any], *, force: bool = False) -> bool:
        new = watch_seed(cfg)
        old = list(self._watch)
        old_keys = [symbol_key(item) for item in old]
        new_keys = [symbol_key(item) for item in new]
        row_keys = [symbol_key(self._row_symbol(row)) for row in range(self._rows)]
        seeded = row_keys[: len(old_keys)] == old_keys and not any(row_keys[len(old_keys) :])
        if not force and new_keys == old_keys and seeded:
            return False
        self._watch = list(new)
        for row in range(self._rows):
            want = new[row] if row < len(new) else ""
            current = self._row_symbol(row)
            current_key = symbol_key(current)
            if force or seeded or current_key in old_keys or not current_key:
                if current_key != symbol_key(want):
                    self._set_symbol(row, want)
        if not force:
            self.symbols_changed.emit()
        return True

    # ---------- 行情显示 ----------
    def show_quote(self, row: dict[str, Any]) -> None:
        from src.trader.ctp_md import describe_quote

        view = describe_quote(row)
        index = self._index_of(str(view.get("symbol") or ""))
        if index < 0:
            return
        signature = (
            str(view.get("symbol") or ""),
            str(view.get("last_text") or "—"),
            str(view.get("bid_text") or "—"),
            str(view.get("bid_vol_text") or "0"),
            str(view.get("ask_text") or "—"),
            str(view.get("ask_vol_text") or "0"),
            str(view.get("upper_text") or "—"),
            str(view.get("lower_text") or "—"),
            str(view.get("time_text") or "—"),
        )
        if signature == self._quote_sig[index]:
            return
        self._quote_sig[index] = signature
        values = {
            1: signature[1],
            2: signature[2],
            3: signature[3],
            4: signature[4],
            5: signature[5],
            6: signature[6],
            7: signature[7],
            8: signature[8],
        }
        for col, text in values.items():
            self._set_cell(index, col, text)
        self.local_time.setText(time.strftime("%H:%M:%S"))

    def _set_cell(self, row: int, col: int, text: str) -> None:
        item = self.table.item(row, col)
        if item is not None and item.text() != text:
            item.setText(text)

    def _on_cell_clicked(self, row: int, col: int) -> None:
        if col not in PRICE_COLS:
            return
        symbol = self._row_symbol(row)
        item = self.table.item(row, col)
        text = item.text().strip() if item is not None else ""
        if text and text != "—":
            self.price_clicked.emit(symbol, text)
            return
        names = {1: "最新价", 2: "买一", 4: "卖一", 6: "涨停价", 7: "跌停价"}
        self.message.emit(
            f"{symbol or '这一行'}现在没有{names.get(col, '价格')}，请先订阅行情。"
        )
