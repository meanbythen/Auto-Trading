"""测试工具 · 试跑一轮信号：登录并只扫描一轮，跑完就停。

原来运行页的「单次扫描」就是旧版「试跑一轮」，移到这里后不再在运行页重复保留。
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.theme import tokens
from src.qt_ui.widgets.card import Card
from src.qt_ui.widgets.dialogs import confirm, warn, wrap_slot

LOG_MAX_BLOCKS = 2000


class RunOncePage(QWidget):
    """单次扫描入口；常驻运行时禁用，避免两套一起下单。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._build_ui()
        self.context.bridge.log_line.connect(self._append_log)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh)
        self._timer.setInterval(1000)
        self._refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        card = Card("试跑一轮信号", "登录并只扫一轮，跑完就停，不会一直挂着")
        note = QLabel(
            "和「启动常驻」同一套规则，但跑完这一轮就结束。"
            "常驻正在跑时不能试跑，避免两套一起扫描重复下单。"
        )
        note.setObjectName("CardNote")
        note.setWordWrap(True)
        card.body().addWidget(note)

        self.summary_label = QLabel("-")
        self.summary_label.setWordWrap(True)
        card.body().addWidget(self.summary_label)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.run_btn = QPushButton("试跑一轮")
        self.run_btn.setObjectName("Primary")
        self.run_btn.clicked.connect(self._on_run)
        row.addWidget(self.run_btn)
        row.addStretch(1)
        self.state_label = QLabel("待命")
        self.state_label.setObjectName("TagMuted")
        row.addWidget(self.state_label)
        card.body().addLayout(row)
        root.addWidget(card)

        log_card = Card("试跑日志", "只显示本次打开本页后的日志")
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(LOG_MAX_BLOCKS)
        self.log_view.setPlaceholderText("点「试跑一轮」后这里显示登录、拉K和扫描结论")
        log_card.body().addWidget(self.log_view, 1)
        root.addWidget(log_card, 1)

    def on_show(self) -> None:
        self._refresh()
        self._timer.start()

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        self._timer.stop()
        super().hideEvent(event)

    def shutdown(self) -> None:
        self._timer.stop()

    @wrap_slot
    def _refresh(self) -> None:
        cfg = self.context.cfg or {}
        running = self.context.running
        self.run_btn.setEnabled(not running)
        self.state_label.setText("试跑进行中" if running else "待命")
        self.state_label.setObjectName("Tag" if running else "TagMuted")
        self.state_label.style().unpolish(self.state_label)
        self.state_label.style().polish(self.state_label)

        mode = "模拟 dry_run" if bool(cfg.get("dry_run", True)) else "实盘（会真发单）"
        symbols = [
            str(item).strip()
            for item in ((cfg.get("strategy") or {}).get("symbols") or [])
            if str(item).strip()
        ]
        legs = ((cfg.get("strategy") or {}).get("legs") or [])
        self.summary_label.setText(
            f"执行模式：{mode} · 策略腿 {len(legs)} 条 · 启用合约 "
            + ("、".join(symbols) if symbols else "-")
        )
        color = tokens.WARN if not bool(cfg.get("dry_run", True)) else tokens.TEXT_SECONDARY
        self.summary_label.setStyleSheet(f"color: {color};")

    @wrap_slot
    def _on_run(self) -> None:
        if self.context.running:
            warn(self, "常驻还在跑", "请先到运行页停止常驻，再试跑一轮。两套一起扫会重复下单。")
            return
        cfg = self.context.clone_cfg()
        strategy = cfg.get("strategy") or {}
        if not (strategy.get("legs") or strategy.get("symbols")):
            warn(self, "无法试跑", "配置里至少需要一条策略腿。请先在交易配置页填写合约与策略。")
            return
        if not cfg.get("dry_run", True):
            if not confirm(
                self,
                "真实下单确认",
                "当前配置不是模拟模式，试跑一轮会向真实账户发单。确定试跑？",
                ok_text="确认试跑",
                cancel_text="取消",
            ):
                return
        started = self.context.worker.run_once(cfg)
        if not started:
            warn(self, "常驻还在跑", "请先停止常驻，再试跑一轮。")
            return
        self._append_log("已发起试跑一轮（单次扫描）。")
        self.context.emit_log("已发起试跑一轮（单次扫描）。")
        self._refresh()

    def _append_log(self, text: str) -> None:
        self.log_view.appendPlainText(str(text))
