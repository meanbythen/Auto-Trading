"""左侧可折叠树形导航：分组节点 + 子页面按钮。"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui import theme as T

NavGroups = list[tuple[str, list[tuple[str, str]]]]

_CHEVRON_OPEN = "▾"
_CHEVRON_CLOSED = "▸"


class _NavGroup(QWidget):
    """一个可折叠分组：标题按钮 + 缩进子项容器。"""

    def __init__(self, name: str, parent: QWidget | None = None, *, default_open: bool = True) -> None:
        super().__init__(parent)
        self.name = name
        self.buttons: dict[str, QPushButton] = {}
        self._open = bool(default_open)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.header = QPushButton()
        self.header.setObjectName("NavGroupHeader")
        self.header.setCursor(Qt.PointingHandCursor)
        self.header.setFlat(True)
        self.header.setCheckable(False)
        self.header.clicked.connect(self.toggle)
        layout.addWidget(self.header)

        self.body = QWidget()
        self.body.setObjectName("NavGroupBody")
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(8, 0, 0, 2)
        self.body_layout.setSpacing(2)
        layout.addWidget(self.body)
        # 根据 default_open 同步初始可见性；Qt 默认 visible=True，不加这行全部展开
        self.body.setVisible(self._open)
        self._sync_header()

    def add_item(self, key: str, label: str, on_click) -> QPushButton:
        button = QPushButton(label)
        button.setObjectName("NavButton")
        button.setCheckable(True)
        # 分组各自是独立父控件，autoExclusive 管不到别组；选中互斥统一由 Sidebar 处理。
        button.setCursor(Qt.PointingHandCursor)
        button.clicked.connect(lambda _checked=False, k=key: on_click(k))
        self.body_layout.addWidget(button)
        self.buttons[key] = button
        return button

    def toggle(self) -> None:
        self.set_open(not self._open)

    def set_open(self, is_open: bool) -> None:
        self._open = bool(is_open)
        self.body.setVisible(self._open)
        self._sync_header()

    def is_open(self) -> bool:
        return self._open

    def _sync_header(self) -> None:
        chevron = _CHEVRON_OPEN if self._open else _CHEVRON_CLOSED
        self.header.setText(f"{chevron}  {self.name}")
        self.header.setProperty("open", self._open)
        self.header.style().unpolish(self.header)
        self.header.style().polish(self.header)


class Sidebar(QFrame):
    """窄竖向树形导航：分组可展开/收起，叶子节点切换页面。"""

    navigate = Signal(str)
    collapse_requested = Signal()

    def __init__(
        self,
        groups: NavGroups,
        *,
        title: str = "Auto-Trading",
        subtitle: str = "",
        default_open_groups: set[str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("Sidebar")
        self.setFixedWidth(T.SIDEBAR_WIDTH)
        self._buttons: dict[str, QPushButton] = {}
        self._groups: dict[str, _NavGroup] = {}
        self._key_group: dict[str, _NavGroup] = {}
        default_open = default_open_groups or set()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 10, 6, 10)
        layout.setSpacing(2)

        brand_row = QHBoxLayout()
        brand_row.setContentsMargins(0, 0, 0, 0)
        brand_row.setSpacing(4)
        brand = QLabel(title)
        brand.setObjectName("SidebarTitle")
        brand_row.addWidget(brand, 1)
        self.collapse_btn = QPushButton("《")
        self.collapse_btn.setObjectName("SidebarCollapseButton")
        self.collapse_btn.setFixedSize(22, 22)
        self.collapse_btn.setCursor(Qt.PointingHandCursor)
        self.collapse_btn.setToolTip("隐藏左侧边栏")
        self.collapse_btn.clicked.connect(self.collapse_requested.emit)
        brand_row.addWidget(self.collapse_btn, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(brand_row)
        if subtitle:
            note = QLabel(subtitle)
            note.setObjectName("SidebarSubtitle")
            note.setWordWrap(True)
            layout.addWidget(note)
        layout.addSpacing(6)

        scroll = QScrollArea()
        scroll.setObjectName("SidebarScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        container = QWidget()
        container.setObjectName("SidebarTree")
        tree = QVBoxLayout(container)
        tree.setContentsMargins(0, 0, 0, 0)
        tree.setSpacing(1)

        self.system_menu_btn = QPushButton("≡  系统菜单")
        self.system_menu_btn.setObjectName("NavSystemMenuButton")
        self.system_menu_btn.setCursor(Qt.PointingHandCursor)
        self.system_menu_btn.setToolTip("文件 / 视图 / 帮助 / 系统功能菜单")
        tree.addWidget(self.system_menu_btn)

        for group_name, items in groups:
            # 只有显式声明在 default_open_groups 里的才默认展开；全部收起后 set_active 会自动展开选中项所在分组
            is_open = group_name in default_open
            group = _NavGroup(group_name, container, default_open=is_open)
            for key, label in items:
                button = group.add_item(key, label, self.navigate.emit)
                self._buttons[key] = button
                self._key_group[key] = group
            tree.addWidget(group)
            self._groups[group_name] = group
        tree.addStretch(1)
        scroll.setWidget(container)
        layout.addWidget(scroll, 1)

    def set_system_menu(self, menu: QMenu) -> None:
        """把主窗口的「系统菜单」（文件/视图/帮助/系统）挂到左侧一级菜单按钮。"""
        self.system_menu_btn.setMenu(menu)

    def set_active(self, key: str) -> None:
        """选中页面；该页所在分组若被收起，自动展开。"""
        group = self._key_group.get(key)
        if group is not None and not group.is_open():
            group.set_open(True)
        # 选中互斥由这里统一处理，不能靠 autoExclusive：分组各自是独立父控件。
        for item_key, item in self._buttons.items():
            if item_key == key:
                if not item.isChecked():
                    item.setChecked(True)
            elif item.isChecked():
                item.setChecked(False)

    def keys(self) -> list[str]:
        return list(self._buttons)

    def button(self, key: str) -> QPushButton | None:
        return self._buttons.get(key)

    def group_names(self) -> list[str]:
        return list(self._groups)

    def is_group_open(self, name: str) -> bool:
        group = self._groups.get(name)
        return group.is_open() if group is not None else False

    def set_group_open(self, name: str, is_open: bool) -> None:
        group = self._groups.get(name)
        if group is not None:
            group.set_open(is_open)

    def toggle_group(self, name: str) -> None:
        group = self._groups.get(name)
        if group is not None:
            group.toggle()

    def expand_all(self) -> None:
        for group in self._groups.values():
            group.set_open(True)

    def collapse_all(self) -> None:
        for group in self._groups.values():
            group.set_open(False)
