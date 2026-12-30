"""右侧盘口面板：最新价、涨跌、CTP 快照统计与五档买卖盘。

只展示从共享行情源拿到的数据；没有行情时明确显示等待状态，不自己登录柜台。
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QGridLayout,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.theme import tokens

PRICE_UP = "#E5484D"
PRICE_DOWN = "#2ECC8A"
STALE_WARN = "#D97706"

_STAT_SPECS: tuple[tuple[str, str, str], ...] = (
    ("open", "开盘", "open_text"),
    ("high", "最高", "high_text"),
    ("low", "最低", "low_text"),
    ("pre_settlement", "昨结", "pre_settlement_text"),
    ("pre_close", "昨收", "pre_close_text"),
    ("average", "均价", "average_text"),
    ("volume", "成交量", "volume_text"),
    ("open_interest", "持仓量", "open_interest_text"),
    ("oi_change", "增仓", "oi_change_text"),
    ("upper", "涨停", "upper_text"),
    ("lower", "跌停", "lower_text"),
    ("time", "行情时间", "time_text"),
)
_BOOK_LABELS = ("卖5", "卖4", "卖3", "卖2", "卖1", "买1", "买2", "买3", "买4", "买5")


class _ClickableLabel(QLabel):
    clicked = Signal()

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class MarketQuotePanel(QWidget):
    """共享行情盘口展示控件。"""

    price_clicked = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._symbol = ""
        self._prev_volume: float | None = None
        self._prev_oi: float | None = None
        self._has_quote = False
        self._build_ui()
        self.set_symbol("")

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        self.symbol_label = QLabel("未选择合约")
        self.symbol_label.setStyleSheet("font-weight: 600; font-size: 14px;")
        root.addWidget(self.symbol_label)

        self.status_label = QLabel("等待共享行情源")
        self.status_label.setObjectName("CardNote")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        price_row = QVBoxLayout()
        price_row.setSpacing(0)
        self.last_label = _ClickableLabel("—")
        self.last_label.setStyleSheet("font-weight: 700; font-size: 22px;")
        self.last_label.setToolTip("点击把最新价填入下方下单价格")
        self.last_label.setCursor(Qt.CursorShape.PointingHandCursor)
        self.last_label.clicked.connect(self._emit_last_price)
        price_row.addWidget(self.last_label)
        self.change_label = QLabel("涨跌 —")
        self.change_label.setStyleSheet(f"font-weight: 600; color: {tokens.TEXT_SECONDARY};")
        price_row.addWidget(self.change_label)
        root.addLayout(price_row)

        stats = QGridLayout()
        stats.setContentsMargins(0, 2, 0, 2)
        stats.setHorizontalSpacing(6)
        stats.setVerticalSpacing(3)
        self.stat_labels: dict[str, QLabel] = {}
        for index, (key, title, _view_key) in enumerate(_STAT_SPECS):
            row = index // 2
            col = (index % 2) * 2
            name = QLabel(title)
            name.setObjectName("CardNote")
            value = QLabel("—")
            value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.stat_labels[key] = value
            stats.addWidget(name, row, col)
            stats.addWidget(value, row, col + 1)
        stats.setColumnStretch(1, 1)
        stats.setColumnStretch(3, 1)
        root.addLayout(stats)

        book_title = QLabel("五档盘口")
        book_title.setStyleSheet(f"font-weight: 600; color: {tokens.TEXT_SECONDARY};")
        root.addWidget(book_title)

        self.book_table = QTableWidget(len(_BOOK_LABELS), 3)
        self.book_table.setHorizontalHeaderLabels(["档位", "价格", "手数"])
        self.book_table.verticalHeader().setVisible(False)
        self.book_table.horizontalHeader().setFixedHeight(24)
        self.book_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.book_table.verticalHeader().setDefaultSectionSize(21)
        self.book_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.book_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.book_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.book_table.setShowGrid(False)
        self.book_table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.book_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.book_table.setFixedHeight(24 + len(_BOOK_LABELS) * 21 + 8)
        self.book_table.setToolTip("点击五档价格，填入下方下单价格")
        self.book_table.cellClicked.connect(self._on_book_cell_clicked)
        for row, label_text in enumerate(_BOOK_LABELS):
            self.book_table.setItem(row, 0, self._book_item(label_text, muted=True))
            self.book_table.setItem(row, 1, self._book_item("—", muted=True))
            self.book_table.setItem(row, 2, self._book_item("—", muted=True))
        root.addWidget(self.book_table)

        self.click_hint = QLabel("点击最新价或五档价格，可填入下单价格（自动切到手动）")
        self.click_hint.setObjectName("CardNote")
        self.click_hint.setWordWrap(True)
        root.addWidget(self.click_hint)

        self.delta_label = QLabel("")
        self.delta_label.setObjectName("CardNote")
        self.delta_label.setWordWrap(True)
        root.addWidget(self.delta_label)
        root.addStretch(1)

    @staticmethod
    def _clean_price(text: str) -> str:
        cleaned = str(text or "").strip().replace(",", "")
        return "" if cleaned == "—" else cleaned

    def _emit_last_price(self) -> None:
        text = self._clean_price(self.last_label.text())
        if text:
            self.price_clicked.emit(text)

    def _on_book_cell_clicked(self, row: int, col: int) -> None:
        if col != 1:
            return
        item = self.book_table.item(row, col)
        if item is None:
            return
        text = self._clean_price(item.text())
        if text:
            self.price_clicked.emit(text)

    @staticmethod
    def _book_item(text: str, *, color: str | None = None, muted: bool = False) -> QTableWidgetItem:
        item = QTableWidgetItem(str(text))
        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        if color is not None:
            item.setForeground(QColor(color))
        elif muted:
            item.setForeground(QColor(tokens.TEXT_MUTED))
        return item

    def set_symbol(self, symbol: str) -> None:
        self._symbol = str(symbol or "").strip()
        self._prev_volume = None
        self._prev_oi = None
        self._has_quote = False
        self.symbol_label.setText(self._symbol or "未选择合约")
        self.status_label.setText("等待实时行情：启动常驻或到交易台连接后共享行情")
        self.status_label.setStyleSheet("")
        self.last_label.setText("—")
        self.last_label.setStyleSheet("font-weight: 700; font-size: 22px;")
        self.change_label.setText("涨跌 —")
        self.change_label.setStyleSheet(f"font-weight: 600; color: {tokens.TEXT_SECONDARY};")
        for label in self.stat_labels.values():
            label.setText("—")
        for row in range(len(_BOOK_LABELS)):
            self._set_book_cell(row, 1, "—", muted=True)
            self._set_book_cell(row, 2, "—", muted=True)
        self.delta_label.setText("")

    def _set_book_cell(
        self,
        row: int,
        col: int,
        text: str,
        *,
        color: str | None = None,
        muted: bool = False,
    ) -> None:
        item = self.book_table.item(row, col)
        if item is None:
            item = self._book_item(text, color=color, muted=muted)
            self.book_table.setItem(row, col, item)
            return
        item.setText(str(text))
        if color is not None:
            item.setForeground(QColor(color))
        elif muted:
            item.setForeground(QColor(tokens.TEXT_MUTED))
        else:
            item.setForeground(QColor(tokens.TEXT))

    def set_quote(
        self,
        row: dict[str, Any] | None,
        *,
        stale_seconds: float = 0.0,
        source_text: str = "",
    ) -> None:
        if not isinstance(row, dict) or not row:
            if not self._has_quote:
                self.status_label.setText("等待实时行情：启动常驻或到交易台连接后共享行情")
                self.delta_label.setText("")
            else:
                self.status_label.setText("行情等待中：当前共享行情源暂未推送，保留上次快照")
            return
        from src.trader.ctp_md import describe_quote, quote_text

        view = describe_quote(row)
        symbol = str(view.get("symbol") or self._symbol or "").strip()
        if symbol and symbol != self._symbol:
            self.set_symbol(symbol)
        elif symbol:
            self.symbol_label.setText(symbol)

        stale = float(stale_seconds or 0.0)
        source = str(source_text or "").strip() or "共享行情"
        if stale >= 9999:
            stale_text = "等待推送"
        else:
            stale_text = f"{stale:.1f} 秒前"
        expired = stale >= 10.0
        self.status_label.setText(
            f"来源 {source} · {stale_text}" + (" · 行情已过期" if expired else "")
        )
        self.status_label.setStyleSheet(
            f"color: {STALE_WARN}; font-weight: 600;" if expired else ""
        )

        last_text = str(view.get("last_text") or "—")
        self.last_label.setText(last_text)
        change_value = view.get("change")
        color = tokens.TEXT_SECONDARY
        try:
            change_num = float(change_value)
        except (TypeError, ValueError):
            change_num = 0.0
        if change_value is not None:
            if change_num > 0:
                color = PRICE_UP
            elif change_num < 0:
                color = PRICE_DOWN
        self.change_label.setText(
            f"{view.get('change_text') or '—'} ({view.get('change_pct_text') or '—'})"
        )
        self.change_label.setStyleSheet(f"font-weight: 600; color: {color};")
        self.last_label.setStyleSheet(
            f"font-weight: 700; font-size: 22px; color: {color if change_value is not None else tokens.TEXT};"
        )

        for key, _title, view_key in _STAT_SPECS:
            self.stat_labels[key].setText(str(view.get(view_key) or "—"))
        self.stat_labels["oi_change"].setStyleSheet(
            f"color: {PRICE_UP};"
            if str(view.get("oi_change_text") or "").startswith("+")
            else (
                f"color: {PRICE_DOWN};"
                if str(view.get("oi_change_text") or "").startswith("-")
                else ""
            )
        )

        asks = list(view.get("asks") or [])
        bids = list(view.get("bids") or [])
        for row_index, label_text in enumerate(_BOOK_LABELS):
            if row_index < 5:
                level = asks[4 - row_index] if 4 - row_index < len(asks) else {}
                level_color = PRICE_DOWN
            else:
                level = bids[row_index - 5] if row_index - 5 < len(bids) else {}
                level_color = PRICE_UP
            price_raw = level.get("price") if isinstance(level, dict) else None
            price_text = quote_text(price_raw)
            volume_raw = level.get("volume") if isinstance(level, dict) else 0
            if price_text == "—":
                volume_text = "—"
            else:
                try:
                    volume_text = f"{int(volume_raw or 0):,}"
                except (TypeError, ValueError):
                    volume_text = "—"
            self._set_book_cell(row_index, 1, price_text, color=level_color if price_text != "—" else None, muted=price_text == "—")
            self._set_book_cell(row_index, 2, volume_text, muted=price_text == "—")

        self._update_delta(view)
        self._has_quote = True

    def _update_delta(self, view: dict[str, Any]) -> None:
        def _number(value: Any) -> float | None:
            try:
                number = float(value)
            except (TypeError, ValueError):
                return None
            return number if number == number else None

        volume = _number(view.get("volume"))
        oi = _number(view.get("open_interest"))
        volume_delta: float | None = None
        oi_delta: float | None = None
        if volume is not None and self._prev_volume is not None and volume >= self._prev_volume:
            volume_delta = volume - self._prev_volume
        if oi is not None and self._prev_oi is not None:
            oi_delta = oi - self._prev_oi
        if volume is not None:
            self._prev_volume = volume
        if oi is not None:
            self._prev_oi = oi
        volume_text = f"+{int(volume_delta):,}" if volume_delta is not None else "—"
        oi_text = f"{int(oi_delta):+,}" if oi_delta is not None else "—"
        self.delta_label.setText(
            f"快照增量：现手 {volume_text} · 增仓 {oi_text}"
            "（由相邻行情快照推算；标准 CTP 不提供逐笔成交/开平方向）"
        )
