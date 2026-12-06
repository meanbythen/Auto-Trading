"""测试工具 · 完整自检：在后台跑 tools/sim_full_test.py 并显示输出。

强制模拟通道，用假K线测开平仓、止损、清仓和风控；不点真实登录，也不改配置。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.widgets.card import Card
from src.qt_ui.widgets.dialogs import error, warn, wrap_slot

LOG_MAX_BLOCKS = 4000
# 脚本用 loguru 输出带颜色的日志；去掉 ANSI 转义，页面里才看得懂。
_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


class FullSelfTestPage(QWidget):
    """独立进程跑自检脚本；输出实时写入页面，不阻塞界面。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._process: QProcess | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        card = Card("完整自检", "强制模拟通道，不点真实登录")
        note = QLabel(
            "运行程序自带的自检脚本：用假K线测开平仓、止损、清仓和风控，"
            "不会连接真实账户，也不会修改 config.yaml。"
            "怀疑程序坏了、或升级后想快速回归时再跑；日常看盘不必点。"
        )
        note.setObjectName("CardNote")
        note.setWordWrap(True)
        card.body().addWidget(note)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.run_btn = QPushButton("开始完整自检")
        self.run_btn.setObjectName("Primary")
        self.run_btn.clicked.connect(self.start_test)
        row.addWidget(self.run_btn)
        self.stop_btn = QPushButton("停止")
        self.stop_btn.setObjectName("Danger")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_test)
        row.addWidget(self.stop_btn)
        row.addStretch(1)
        self.state_label = QLabel("待命")
        self.state_label.setObjectName("TagMuted")
        row.addWidget(self.state_label)
        card.body().addLayout(row)
        root.addWidget(card)

        log_card = Card("自检输出", "脚本日志与最终退出码")
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(LOG_MAX_BLOCKS)
        self.log_view.setPlaceholderText("点「开始完整自检」后这里显示逐项结果")
        log_card.body().addWidget(self.log_view, 1)
        root.addWidget(log_card, 1)

    def on_show(self) -> None:
        self._sync_buttons()

    @wrap_slot
    def start_test(self) -> None:
        if self._process is not None:
            return
        if getattr(sys, "frozen", False):
            warn(
                self,
                "打包版不跑源码自检",
                "完整自检需要在源码环境运行：python tools/sim_full_test.py。"
                "打包后的程序没有独立 Python 解释器，不能直接执行该脚本。",
            )
            return
        script = Path(self.context.root_dir) / "tools" / "sim_full_test.py"
        if not script.exists():
            error(self, "找不到自检脚本", f"缺少文件：{script}")
            return

        process = QProcess(self)
        process.setProcessChannelMode(QProcess.MergedChannels)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONUNBUFFERED", "1")
        env.insert("PYTHONIOENCODING", "utf-8")
        process.setProcessEnvironment(env)
        process.setWorkingDirectory(str(self.context.root_dir))
        process.readyReadStandardOutput.connect(self._read_output)
        process.finished.connect(self._finished)
        process.errorOccurred.connect(self._failed)
        self._process = process

        self.log_view.appendPlainText(f"开始完整自检：{script}")
        self.state_label.setText("运行中")
        self.state_label.setObjectName("Tag")
        self._repolish()
        self._sync_buttons()
        process.start(sys.executable, ["-u", str(script)])
        self.context.emit_log("完整自检已启动（模拟通道，不点真实登录）。")

    @wrap_slot
    def stop_test(self) -> None:
        process = self._process
        if process is None:
            return
        self.state_label.setText("正在停止…")
        process.kill()

    def shutdown(self) -> None:
        """主程序关窗：自检进程仍在跑就结束它，避免留下孤儿进程。"""
        process = self._process
        if process is None:
            return
        process.kill()
        process.waitForFinished(2000)
        self._process = None

    @wrap_slot
    def _read_output(self) -> None:
        process = self._process
        if process is None:
            return
        raw = bytes(process.readAllStandardOutput())
        if raw:
            text = _ANSI_RE.sub("", raw.decode("utf-8", errors="replace")).rstrip()
            self.log_view.appendPlainText(text)

    @wrap_slot
    def _finished(self, exit_code: int, _status: QProcess.ExitStatus) -> None:
        self._process = None
        ok = exit_code == 0
        self.state_label.setText("通过" if ok else f"失败 exit={exit_code}")
        self.state_label.setObjectName("Tag" if ok else "TagMuted")
        self._repolish()
        self.log_view.appendPlainText(f"完整自检结束，exit={exit_code}。")
        self.context.emit_log(f"完整自检结束，exit={exit_code}。")
        self._sync_buttons()

    @wrap_slot
    def _failed(self, _error: QProcess.ProcessError) -> None:
        process = self._process
        message = process.errorString() if process is not None else "未知错误"
        self._process = None
        self.state_label.setText("启动失败")
        self.state_label.setObjectName("TagMuted")
        self._repolish()
        self.log_view.appendPlainText(f"完整自检启动失败：{message}")
        self.context.emit_log(f"完整自检启动失败：{message}")
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        running = self._process is not None
        self.run_btn.setEnabled(not running)
        self.stop_btn.setEnabled(running)

    def _repolish(self) -> None:
        self.state_label.style().unpolish(self.state_label)
        self.state_label.style().polish(self.state_label)
