"""测试工具 · 点击下单自检：用常驻同一套点击去点同花顺，验坐标和委托链路。

这一笔不记入账户；价格请离现价远一些，让它停在委托里，核对后手动撤掉。
"""

from __future__ import annotations

import threading
import time
from typing import Any

from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.models.catalog import symbol_combo
from src.qt_ui.widgets.card import Card, FormGrid
from src.qt_ui.widgets.dialogs import confirm, error, warn, wrap_slot
from src.utils.log_center import CHANNEL_ACTION

LOG_MAX_BLOCKS = 1000


class OrderSimulatorPage(QWidget):
    """填品种、手数、限价和方向，确认后才去点同花顺。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._busy = False
        self._build_ui()
        self._setup_page_state()

    def _setup_page_state(self) -> None:
        """记住上次填的品种、手数、价格和操作方向。"""
        from src.qt_ui.page_state import PageState

        self._page_state = PageState(self.context, "order_simulator")
        self._page_state.bind("symbol", self.symbol_edit)
        self._page_state.bind("volume", self.volume_edit)
        self._page_state.bind("price", self.price_edit)
        self._page_state.bind("side", self.side_combo)
        self._page_state.restore()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        card = Card("点击下单自检", "须先停止常驻；这一笔不记入账户")
        note = QLabel(
            "确认后会调用启动常驻的同一套点击：填价格、填手数、点你选的按钮、按回车。"
            "常驻扫描仍使用对手价，不会改成这里的限价。"
            "请把价格放得离现价远一些，让它停在委托里；看完后请在同花顺撤掉。"
            "点下去时请不要自己动鼠标。"
        )
        note.setObjectName("CardNote")
        note.setWordWrap(True)
        card.body().addWidget(note)

        self.symbol_note = QLabel("")
        self.symbol_note.setObjectName("CardNote")
        self.symbol_note.setWordWrap(True)
        card.body().addWidget(self.symbol_note)

        form = FormGrid()
        self.symbol_edit = symbol_combo(
            self._default_symbol(),
            self.context.cfg,
            placeholder="如 fu2701",
        )
        self.symbol_edit.setMaximumWidth(220)
        form.add("品种", self.symbol_edit)
        self.volume_edit = QLineEdit("1")
        self.volume_edit.setMaximumWidth(120)
        form.add("手数", self.volume_edit)
        self.price_edit = QLineEdit("")
        self.price_edit.setMaximumWidth(220)
        self.price_edit.setPlaceholderText("限价，建议远离现价")
        form.add("价格", self.price_edit)
        self.side_combo = QComboBox()
        self.side_combo.setMaximumWidth(140)
        self.side_combo.addItems(["买多", "卖空", "平仓"])
        form.add("操作", self.side_combo)
        card.body().addWidget(form)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.coord_btn = QPushButton("标定点击坐标")
        self.coord_btn.setObjectName("Ghost")
        self.coord_btn.clicked.connect(self._on_pick_coords)
        row.addWidget(self.coord_btn)
        self.run_btn = QPushButton("确认并点击同花顺")
        self.run_btn.setObjectName("Primary")
        self.run_btn.clicked.connect(self._on_click)
        row.addWidget(self.run_btn)
        row.addStretch(1)
        self.state_label = QLabel("待命")
        self.state_label.setObjectName("TagMuted")
        row.addWidget(self.state_label)
        card.body().addLayout(row)

        self.hint_label = QLabel("")
        self.hint_label.setObjectName("CardNote")
        self.hint_label.setWordWrap(True)
        card.body().addWidget(self.hint_label)
        root.addWidget(card)

        log_card = Card("执行结果", "点击过程与同花顺返回会写在这里")
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(LOG_MAX_BLOCKS)
        self.log_view.setPlaceholderText("还没有执行过点击下单")
        log_card.body().addWidget(self.log_view, 1)
        root.addWidget(log_card, 1)

    def on_show(self) -> None:
        self._refresh()

    def _refresh(self) -> None:
        cfg = self.context.cfg or {}
        gui = (cfg.get("trade") or {}).get("gui") or {}
        calibrated = bool(gui.get("symbol_input"))
        self.symbol_note.setText(
            "已标定品种框：确认后会把上面的品种写进同花顺。"
            if calibrated
            else "还没标定品种框，程序不会改同花顺上的合约；请先让面板上的合约和这里一致。"
        )
        running = self.context.running
        self.run_btn.setEnabled(not running and not self._busy)
        if running:
            self.hint_label.setText("常驻正在运行：请先到运行页停止常驻，再点击下单自检。")
        elif not self._busy:
            self.hint_label.setText("")

    def read_request(self) -> Any:
        """把表单收成一笔下单请求；填错时返回说明文字。"""
        from src.qt_ui.widgets.order_simulator import parse_simulator_order

        return parse_simulator_order(
            self.symbol_edit.currentText(),
            self.volume_edit.text(),
            self.price_edit.text(),
            self.side_combo.currentText(),
        )

    def _on_pick_coords(self) -> None:
        """打开坐标标定工具；只改点击坐标，不启动常驻、不下单。"""
        if self.context.running:
            warn(
                self,
                "请先停止常驻",
                "常驻还在跑，标定坐标会和自动点击抢鼠标。请先到运行页停止常驻。",
            )
            return
        import os
        import subprocess
        from pathlib import Path

        from src.qt_ui.widgets.coord_picker import picker_launch_command

        command = picker_launch_command()
        launcher = Path(command[0]).name.lower()
        flags = 0
        if os.name == "nt" and launcher not in {"pythonw.exe", "auto-trading.exe"}:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            subprocess.Popen(command, creationflags=flags)
        except Exception as exc:  # noqa: BLE001 - 启动失败要显示在页面上
            error(self, "打开坐标标定失败", str(exc))
            return
        text = "已打开坐标标定窗口；标定只改点击坐标，不启动常驻、不下单。"
        self._append_log(text)
        self.context.emit_log(text, CHANNEL_ACTION)

    @wrap_slot
    def _on_click(self) -> None:
        if self._busy:
            return
        if self.context.running:
            warn(self, "请先停止常驻", "常驻还在跑，两处会抢鼠标。请先到运行页停止常驻。")
            return
        request = self.read_request()
        if isinstance(request, str):
            warn(self, "还不能点", request)
            return
        side_name = self.side_combo.currentText()
        if not confirm(
            self,
            "确认点击同花顺",
            f"将按常驻的点击步骤发送：\n\n"
            f"{request.symbol}  {side_name}  {request.volume} 手  价格 {request.price}\n\n"
            "这会真的点同花顺。这一笔不记入账户。\n"
            "请确认价格远离现价；看完委托后请手动撤掉。",
            ok_text="确认点击",
            cancel_text="取消",
        ):
            return
        self._busy = True
        self.run_btn.setEnabled(False)
        self.state_label.setText("正在点击")
        self.hint_label.setText("正在点同花顺，请不要自己动鼠标…")
        line = (
            f"下单模拟器开始：{request.symbol} {side_name} {request.volume} 手，价格 {request.price}。"
            "走常驻的点击代码，不记入账户。"
        )
        self._append_log(line)
        self.context.emit_log(line, CHANNEL_ACTION)
        cfg = self.context.cfg or {}

        def job() -> None:
            time.sleep(0.2)
            try:
                from src.qt_ui.widgets.order_simulator import run_simulator_order

                result = run_simulator_order(cfg, request)
                ok = bool(result.ok)
                text = result.message if ok else f"没有点成：{result.message}"
            except Exception as exc:  # noqa: BLE001 - 点击失败要显示在页面上
                ok, text = False, f"下单模拟器出错：{exc}"
            self.context.post_to_main(lambda: self._finish(text, ok))

        threading.Thread(target=job, daemon=True, name="qt-order-simulator").start()

    def _finish(self, text: str, ok: bool) -> None:
        self._busy = False
        self.run_btn.setEnabled(not self.context.running)
        self.state_label.setText("已完成" if ok else "没有点成")
        self.state_label.setObjectName("Tag" if ok else "TagMuted")
        self.state_label.style().unpolish(self.state_label)
        self.state_label.style().polish(self.state_label)
        self.hint_label.setText(text)
        self._append_log(text)
        self.context.emit_log(text, CHANNEL_ACTION)
        if not ok:
            error(self, "没有点成", text)

    def _append_log(self, text: str) -> None:
        self.log_view.appendPlainText(str(text))

    def _default_symbol(self) -> str:
        cfg = self.context.cfg or {}
        symbols = (cfg.get("strategy") or {}).get("symbols") or []
        for item in symbols:
            text = str(item).strip()
            if text:
                return text
        return "bu2612"
