"""通用卡片、表单行与折叠模块。"""

from __future__ import annotations


from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QTableWidget,
    QTextEdit,
    QTreeWidget,
    QVBoxLayout,
    QWidget,
)

# 值输入框统一初始宽度；内容更长时按内容放宽，最多到上限。
FIELD_WIDTH = 180
FIELD_MAX_WIDTH = 520


class Card(QFrame):
    """1px 细边卡片；不做阴影，层级靠 surface 明度差。"""

    def __init__(self, title: str = "", note: str = "", *, inner: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("CardInner" if inner else "Card")
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(14, 12, 14, 12)
        self._layout.setSpacing(8)
        self.header = QHBoxLayout()
        self.header.setSpacing(8)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("CardTitle")
        self.note_label = QLabel(note)
        self.note_label.setObjectName("CardNote")
        self.note_label.setWordWrap(True)
        self.note_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.header.addWidget(self.title_label)
        self.header.addWidget(self.note_label, 1)
        if title:
            self._layout.addLayout(self.header)

    def body(self) -> QVBoxLayout:
        return self._layout

    def add_row(self, widget: QWidget) -> None:
        self._layout.addWidget(widget)

    def add_header_widget(self, widget: QWidget) -> None:
        self.header.addWidget(widget, 0, Qt.AlignRight)


class FormGrid(QWidget):
    """两列表单：左标签、中值控件、右说明。

    值控件统一给一个初始宽度，内容更长时按内容自然放宽（有上限），
    多出来的横向空间由右侧说明吃掉，不再让值框把整块铺满。
    """

    # 这些控件天生需要铺开，跨到说明列一起用剩余宽度。
    WIDE_WIDGETS = (
        QPlainTextEdit,
        QTextEdit,
        QListWidget,
        QTreeWidget,
        QTableWidget,
        QScrollArea,
    )

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        columns: int = 1,
        field_width: int = FIELD_WIDTH,
        hug: bool = False,
    ) -> None:
        super().__init__(parent)
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(10)
        self.grid.setVerticalSpacing(8)
        # 值列不抢剩余宽度；第 2 列（说明/占位）负责吃掉空白。
        self.grid.setColumnStretch(0, 0)
        self.grid.setColumnStretch(1, 0)
        self.grid.setColumnStretch(2, 1)
        self._row = 0
        self._columns = max(1, columns)
        self._field_width = int(field_width)
        # 过滤器：每个框按自己的文字收窄，说明紧跟在这个框后面，不跟最宽的那一列对齐。
        self._hug = bool(hug)

    def add(self, label: str, widget: QWidget, hint: str = "") -> None:
        col = self._row % self._columns
        if self._columns == 1:
            self.grid.addWidget(self._label(label), self._row, 0)
            if isinstance(widget, QCheckBox):
                # 勾选框的文字长短不一，跨到说明列一起排，免得把值列整体撑宽。
                host = QWidget()
                row = QHBoxLayout(host)
                row.setContentsMargins(0, 0, 0, 0)
                row.setSpacing(8)
                row.addWidget(widget)
                if hint:
                    note = QLabel(hint)
                    note.setObjectName("CardNote")
                    note.setWordWrap(True)
                    # 说明文字可以被压缩到很窄，靠自动换行在块边缘折行，不能撑宽整块。
                    note.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
                    row.addWidget(note, 1)
                else:
                    row.addStretch(1)
                self.grid.addWidget(host, self._row, 1, 1, 2)
            elif isinstance(widget, self.WIDE_WIDGETS):
                # 多行文本/列表需要横向铺开，跨过说明列。
                self.grid.addWidget(widget, self._row, 1, 1, 2)
            elif self._hug:
                # 说明跟在这个框右边约 10 像素，不跟其它行里更宽的框对齐。
                self._fit_hug(widget)
                host = QWidget()
                row = QHBoxLayout(host)
                row.setContentsMargins(0, 0, 0, 0)
                row.setSpacing(10)
                row.addWidget(widget, 0, Qt.AlignVCenter)
                if hint:
                    note = QLabel(hint)
                    note.setObjectName("CardNote")
                    note.setWordWrap(True)
                    note.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
                    row.addWidget(note, 1)
                else:
                    row.addStretch(1)
                self.grid.addWidget(host, self._row, 1, 1, 2)
            else:
                self._fit_field(widget)
                self.grid.addWidget(widget, self._row, 1)
                note = QLabel(hint) if hint else QWidget()
                if hint:
                    note.setObjectName("CardNote")
                    note.setWordWrap(True)
                    # 同上：只靠换行占剩余宽度，最小值归零。
                    note.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
                else:
                    # 没说明也留一个空占位，值框才不会把整块宽度撑满。
                    note.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
                self.grid.addWidget(note, self._row, 2)
        else:
            base = col * 2
            if not isinstance(widget, self.WIDE_WIDGETS):
                self._fit_field(widget)
            self.grid.addWidget(self._label(label), self._row, base)
            self.grid.addWidget(widget, self._row, base + 1)
        self._row += 1

    def add_full(self, widget: QWidget) -> None:
        self.grid.addWidget(widget, self._row, 0, 1, self._columns * 2 + 1)
        self._row += 1

    def _fit_hug(self, widget: QWidget) -> None:
        """按当前文字收窄。数字变长时框跟着变宽，说明仍贴在框右边。"""
        if isinstance(widget, QAbstractSpinBox):
            self._fit_spin(widget)
            return
        if isinstance(widget, QComboBox):
            self._fit_combo(widget)
            return
        for spin in widget.findChildren(QAbstractSpinBox):
            self._fit_spin(spin)
        # 两三个数字拼在一起的那一行，不要被表格再拉宽。
        widget.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)

    def _fit_spin(self, box: QAbstractSpinBox) -> None:
        if not box.property("_hug_wired"):
            box.setProperty("_hug_wired", True)
            box.valueChanged.connect(lambda *_args, target=box: self._apply_spin_width(target))
        self._apply_spin_width(box)

    def _apply_spin_width(self, box: QAbstractSpinBox) -> None:
        box.ensurePolished()
        text = box.text() or "0"
        advance = QFontMetrics(box.font()).horizontalAdvance(text)
        style = box.style()
        frame = style.pixelMetric(QStyle.PixelMetric.PM_SpinBoxFrameWidth, None, box)
        button = style.pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent, None, box)
        # 文字和上下箭头之间留一点，避免数字贴边。下限保证箭头还能点。
        width = advance + max(button, 18) + frame * 2 + 16
        box.setFixedWidth(max(64, min(width, FIELD_MAX_WIDTH)))

    def _fit_combo(self, box: QComboBox) -> None:
        if not box.property("_hug_wired"):
            box.setProperty("_hug_wired", True)
            box.currentIndexChanged.connect(lambda *_args, target=box: self._apply_combo_width(target))
        self._apply_combo_width(box)

    def _apply_combo_width(self, box: QComboBox) -> None:
        """闭合时只按当前这一项的文字，下拉里的长句子不把框撑宽。"""
        box.ensurePolished()
        metrics = QFontMetrics(box.font())
        advance = metrics.horizontalAdvance(box.currentText())
        style = box.style()
        frame = style.pixelMetric(QStyle.PixelMetric.PM_ComboBoxFrameWidth, None, box)
        arrow = style.pixelMetric(QStyle.PixelMetric.PM_MenuButtonIndicator, None, box)
        width = advance + max(arrow, 16) + frame * 2 + 20
        box.setFixedWidth(max(64, min(width, FIELD_MAX_WIDTH)))
        # 闭合框按当前项收窄后，下拉列表仍要能看全最长的那一项。
        view = box.view()
        if view is not None and box.count():
            longest = max(metrics.horizontalAdvance(box.itemText(i)) for i in range(box.count()))
            view.setMinimumWidth(longest + 28)

    def _fit_field(self, widget: QWidget) -> None:
        """统一初始宽度；下拉项、长路径等按内容放宽，数值框固定统一宽度。"""
        if isinstance(widget, QAbstractSpinBox):
            # 数值框按最大范围算出来的首选宽度很宽（带千分位更宽），固定成统一宽度。
            widget.setFixedWidth(min(self._field_width, widget.maximumWidth()))
            return
        if isinstance(widget, QLineEdit):
            base_min = int(widget.property("_form_base_min") or widget.minimumWidth())
            widget.setProperty("_form_base_min", base_min)

            def _fit_text(*_args: object) -> None:
                metrics = QFontMetrics(widget.font())
                need = metrics.horizontalAdvance(widget.text()) + 28
                width = min(max(self._field_width, need), FIELD_MAX_WIDTH)
                width = min(width, widget.maximumWidth())
                widget.setMinimumWidth(max(base_min, width))

            widget.textChanged.connect(_fit_text)
            _fit_text()
            return
        if not isinstance(widget, QComboBox):
            return
        natural = widget.sizeHint().width()
        width = min(max(self._field_width, int(natural)), FIELD_MAX_WIDTH)
        if widget.minimumWidth() < width:
            widget.setMinimumWidth(width)

    @staticmethod
    def _label(text: str) -> QLabel:
        label = QLabel(text)
        label.setStyleSheet("color: #8A94A6;")
        label.setMinimumWidth(76)
        return label


class CollapsibleCard(QFrame):
    """可折叠卡片；标题行始终显示，内容区按需展开。"""

    # 点标题行空白处/标题文字时发出，供策略腿做「选中」用；标题行上的按钮不触发。
    header_clicked = Signal()

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(6)
        self.header_host = QWidget()
        self.header_host.setCursor(Qt.PointingHandCursor)
        self.header_host.installEventFilter(self)
        # 标题行里可以点出「选中」的区域；按钮不在此列，避免误触。
        self._click_targets: list[QWidget] = [self.header_host]
        self.header = QHBoxLayout(self.header_host)
        self.header.setContentsMargins(0, 0, 0, 0)
        self.header.setSpacing(8)
        self.toggle = QPushButton()
        self.toggle.setObjectName("Ghost")
        self.toggle.setCheckable(True)
        self.toggle.setChecked(True)
        self.toggle.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.toggle.setText("▾")
        self.toggle.setFixedWidth(28)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("CardTitle")
        self.title_label.setCursor(Qt.PointingHandCursor)
        self.title_label.installEventFilter(self)
        self._click_targets.append(self.title_label)
        self.header.addWidget(self.toggle)
        self.header.addWidget(self.title_label)
        self.header.addStretch(1)
        outer.addWidget(self.header_host)
        self.content = QWidget()
        self.content_layout = QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(0, 2, 0, 0)
        self.content_layout.setSpacing(8)
        outer.addWidget(self.content)
        self.toggle.toggled.connect(self._on_toggle)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt 命名
        if (
            watched in self._click_targets
            and event.type() == QEvent.MouseButtonRelease
            and event.button() == Qt.LeftButton  # type: ignore[attr-defined]
        ):
            self.header_clicked.emit()
        return super().eventFilter(watched, event)

    def _on_toggle(self, checked: bool) -> None:
        self.content.setVisible(checked)
        self.toggle.setText("▾" if checked else "▸")

    def add_header_widget(self, widget: QWidget) -> None:
        self.header.addWidget(widget, 0, Qt.AlignRight)


def hline() -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.HLine)
    line.setStyleSheet("color: #202635; background: #202635; max-height: 1px;")
    return line
