"""策略编辑器页：编辑 config/rules 下的规则 YAML，保存前先校验。"""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QWidget,
)

from src.qt_ui.widgets.card import Card

TEMPLATE = """schema: 1
name: "我的规则"

indicators:
  ma20: { kind: sma, period: 20 }

entry:
  long:  { gt: { left: close, right: { prev: ma20, n: 1 } } }
  short: { lt: { left: close, right: { prev: ma20, n: 1 } } }

stop:
  kind: atr
  mult: 2.0
"""


class RuleEditorPage(QWidget):
    """左列规则文件、中间 YAML、右侧校验与保存。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._files: list[dict[str, Any]] = []
        self._path = ""
        self._build_ui()
        self.reload()

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        list_card = Card("规则文件", "config/rules/*.yaml")
        self.file_list = QListWidget()
        self.file_list.currentRowChanged.connect(self._open_row)
        list_card.body().addWidget(self.file_list, 1)
        row = QHBoxLayout()
        new = QPushButton("新建规则")
        new.setObjectName("Ghost")
        new.clicked.connect(self._new_rule)
        row.addWidget(new)
        reload_btn = QPushButton("刷新列表")
        reload_btn.setObjectName("Ghost")
        reload_btn.clicked.connect(self.reload)
        row.addWidget(reload_btn)
        list_card.body().addLayout(row)
        list_card.setMinimumWidth(230)
        root.addWidget(list_card, 1)

        editor_card = Card("规则内容", "保存前会先编译校验，校验失败不会覆盖文件")
        self.name = QLineEdit()
        self.name.setPlaceholderText("文件名（小写字母/数字/下划线）；改名字再保存 = 另存为")
        editor_card.body().addWidget(self.name)
        self.editor = QPlainTextEdit()
        self.editor.setPlaceholderText("在这里粘贴或编写规则 YAML")
        editor_card.body().addWidget(self.editor, 1)
        buttons = QHBoxLayout()
        self.save_btn = QPushButton("保存")
        self.save_btn.setObjectName("Primary")
        self.save_btn.clicked.connect(self.save)
        buttons.addWidget(self.save_btn)
        check = QPushButton("仅校验")
        check.setObjectName("Ghost")
        check.clicked.connect(self.check)
        buttons.addWidget(check)
        buttons.addStretch(1)
        editor_card.body().addLayout(buttons)
        self.status = QLabel("")
        self.status.setObjectName("CardNote")
        self.status.setWordWrap(True)
        editor_card.body().addWidget(self.status)
        root.addWidget(editor_card, 3)

    def on_show(self) -> None:
        if not self._files:
            self.reload()

    def reload(self) -> None:
        from src.strategy.rule_dsl import list_rule_files

        self._files = list_rule_files()
        self.file_list.blockSignals(True)
        self.file_list.clear()
        for item in self._files:
            label = str(item.get("name") or item.get("stem"))
            suffix = " · 内置" if item.get("builtin") else ""
            entry = QListWidgetItem(f"{label}{suffix}")
            entry.setData(0x0100, str(item.get("path") or ""))
            self.file_list.addItem(entry)
        self.file_list.blockSignals(False)
        if self._files:
            self.file_list.setCurrentRow(0)

    def _open_row(self, row: int) -> None:
        if not (0 <= row < len(self._files)):
            return
        item = self._files[row]
        path = str(item.get("path") or "")
        try:
            text = open(path, "r", encoding="utf-8").read()
        except OSError as exc:
            self.status.setText(f"读取失败：{exc}")
            return
        self._path = path
        self.name.setText(str(item.get("stem") or ""))
        self.editor.setPlainText(text)
        self.status.setText(f"已打开 {path}")

    def _new_rule(self) -> None:
        self._path = ""
        self.name.setText("my_rule")
        self.editor.setPlainText(TEMPLATE)
        self.status.setText("新规则尚未保存；填好文件名后点保存")

    def check(self) -> bool:
        from src.strategy.rule_dsl import compile_rule_text

        try:
            rule = compile_rule_text(self.editor.toPlainText())
        except Exception as exc:  # noqa: BLE001 - 校验错误原样展示
            self.status.setText(f"校验未通过：{exc}")
            return False
        self.status.setText(
            f"校验通过：{rule.name} · 指标 {len(rule.indicators)} 个 · "
            f"开仓条件 {len(rule.entries)} 组 · 至少需要 {rule.required_bars} 根K线"
        )
        return True

    def save(self) -> None:
        from src.strategy.rule_dsl import RuleConfigError, rules_dir, save_rule_text

        stem = self.name.text().strip().lower()
        if not stem:
            self.status.setText("请先填写文件名。")
            return
        target = rules_dir() / f"{stem}.yaml"
        try:
            save_rule_text(target, self.editor.toPlainText())
        except RuleConfigError as exc:
            self.status.setText(f"未保存：{exc}")
            return
        except Exception as exc:  # noqa: BLE001
            self.status.setText(f"保存失败：{exc}")
            return
        self.status.setText(f"已保存 {target}")
        self.reload()
