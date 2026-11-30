"""数据管理页：缓存概况、目录刷新与本地文件入口。"""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from src.qt_ui.context import AppContext
from src.qt_ui.pages.placeholder import PlaceholderPage
from src.qt_ui.widgets.card import Card, FormGrid


class DataPage(QWidget):
    """数据页先把缓存和目录状态搬过来；tick 采集与读图仍可走旧界面。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        cache_card = Card("K线缓存", "进程内解析缓存；清空后下一次回测会重新读文件")
        form = FormGrid()
        self.cache_entries = QLabel("-")
        form.add("缓存表数", self.cache_entries)
        self.cache_bytes = QLabel("-")
        form.add("占用内存", self.cache_bytes)
        self.cache_limit = QLabel("-")
        form.add("上限", self.cache_limit)
        cache_card.body().addWidget(form)
        row = QHBoxLayout()
        refresh = QPushButton("刷新概况")
        refresh.setObjectName("Ghost")
        refresh.clicked.connect(self.refresh)
        row.addWidget(refresh)
        clear = QPushButton("清空缓存")
        clear.setObjectName("Danger")
        clear.clicked.connect(self._clear_cache)
        row.addWidget(clear)
        row.addStretch(1)
        cache_card.body().addLayout(row)
        root.addWidget(cache_card)

        catalog_card = Card("数据目录", "合约快照 / K线目录 / tick 目录共用一个刷新入口")
        cat_row = QHBoxLayout()
        self.catalog_status = QLabel("尚未刷新")
        self.catalog_status.setObjectName("CardNote")
        cat_row.addWidget(self.catalog_status, 1)
        update = QPushButton("刷新数据目录")
        update.setObjectName("Primary")
        update.clicked.connect(self._refresh_catalog)
        cat_row.addWidget(update)
        catalog_card.body().addLayout(cat_row)
        root.addWidget(catalog_card)

        dirs_card = Card("本地目录", "打开文件夹查看原始数据与日志")
        dir_row = QHBoxLayout()
        for label, rel in (("数据目录", "data"), ("配置目录", "config"), ("日志目录", "logs")):
            button = QPushButton(label)
            button.setObjectName("Ghost")
            button.clicked.connect(lambda _checked=False, r=rel: self._open_dir(r))
            dir_row.addWidget(button)
        dir_row.addStretch(1)
        dirs_card.body().addLayout(dir_row)
        root.addWidget(dirs_card)

        root.addWidget(
            PlaceholderPage(
                "tick 采集 / 同花顺读图",
                "tick 下载、同花顺读图与数据质检仍可先用旧界面；K线缓存和目录状态已在这里。",
            ),
            1,
        )

    def on_show(self) -> None:
        self.refresh()

    def refresh(self) -> None:
        from src.data.kline import fetch_cache_info

        info = fetch_cache_info()
        self.cache_entries.setText(str(info.get("entries", 0)))
        self.cache_bytes.setText(f"{float(info.get('bytes') or 0) / 1024:.1f} KB")
        self.cache_limit.setText(
            f"{int(info.get('max_entries') or 0)} 张 / "
            f"{float(info.get('max_bytes') or 0) / (1024 * 1024):.0f} MB"
        )

    def _clear_cache(self) -> None:
        from src.data.kline import clear_fetch_cache

        clear_fetch_cache()
        self.catalog_status.setText("进程缓存已清空")
        self.refresh()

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
        os.startfile(str(path))  # noqa: S606 - 仅打开本地目录
