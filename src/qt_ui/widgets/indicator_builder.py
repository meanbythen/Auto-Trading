"""指标库可视化配置面板（Qt）：选指标 → 填参数 → 看公式和 YAML → 插进编辑框。

数据与拼装逻辑都在 rule_dsl（indicator_snippet / indicator_formula_text /
validate_indicator / insert_indicator_line），这里只负责控件和交互，不重复实现
规则校验，保证「面板里能通过」和「保存时能通过」是同一套判定。
"""

from __future__ import annotations

import re
from typing import Any

from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.theme import tokens as T

_KIND_ITEMS: list[tuple[str, str]] = []
_KIND_LABELS: dict[str, str] = {}
_LABEL_TO_KIND: dict[str, str] = {}

_PARAM_LABELS = {
    "period": "周期",
    "atr_period": "ATR周期",
    "fast": "快线",
    "slow": "慢线",
    "signal": "信号线",
    "std": "标准差倍数",
    "field": "取值字段",
    "source": "取值字段",
    "smooth": "平滑根数",
    "d": "D周期",
    "mult": "ATR倍数",
    "af_start": "起始AF",
    "af_step": "AF步长",
    "af_max": "AF上限",
    "formula": "公式",
}

_TOKEN_INSERT_TEXT = {
    "open": "open",
    "high": "high",
    "low": "low",
    "close": "close",
    "volume": "volume",
}


def _load_kind_items() -> None:
    """从指标库取类型清单；只在第一次用到时读一次。"""
    if _KIND_ITEMS:
        return
    from src.strategy.rule_dsl import INDICATOR_LIBRARY

    for item in INDICATOR_LIBRARY:
        kind = str(item["kind"])
        label = str(item["label"])
        _KIND_ITEMS.append((kind, label))
        _KIND_LABELS[kind] = f"{label}（{kind}）"
        _LABEL_TO_KIND[_KIND_LABELS[kind]] = kind


class IndicatorBuilder(QWidget):
    """指标库面板：选类型、填参数、看公式、插入编辑框。"""

    def __init__(self, editor: QPlainTextEdit, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        _load_kind_items()
        self.editor = editor
        self.param_vars: dict[str, QLineEdit] = {}
        self.formula_entry: QLineEdit | None = None
        self._syncing = False
        self._body_on = False
        self._build()
        self._load_kind(_KIND_ITEMS[0][0] if _KIND_ITEMS else "ema")

    # ------------------------------ 界面 ------------------------------

    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.toggle_btn = QPushButton("▶ 指标库与计算公式（可视化配置）")
        self.toggle_btn.setObjectName("Ghost")
        self.toggle_btn.setCheckable(False)
        self.toggle_btn.clicked.connect(self.toggle)
        head.addWidget(self.toggle_btn)
        hint = QLabel("选指标填参数，自动生成公式和 YAML，点「插入」即写进编辑框")
        hint.setObjectName("CardNote")
        hint.setWordWrap(True)
        head.addWidget(hint, 1)
        outer.addLayout(head)

        self.body = QScrollArea()
        self.body.setWidgetResizable(True)
        self.body.setMinimumHeight(300)
        content = QWidget()
        box = QVBoxLayout(content)
        box.setContentsMargins(10, 8, 10, 8)
        box.setSpacing(6)

        pick = QHBoxLayout()
        pick.setSpacing(8)
        pick.addWidget(_dim("指标类型"))
        self.kind_menu = QComboBox()
        self.kind_menu.addItems(list(_LABEL_TO_KIND))
        self.kind_menu.setMinimumWidth(200)
        self.kind_menu.currentIndexChanged.connect(lambda _i: self._on_kind_changed())
        pick.addWidget(self.kind_menu)
        pick.addWidget(_dim("名字"))
        self.name_entry = QLineEdit()
        self.name_entry.setMaximumWidth(110)
        self.name_entry.textChanged.connect(lambda _t: self._refresh_preview())
        pick.addWidget(self.name_entry)
        pick.addStretch(1)
        box.addLayout(pick)

        self.param_host = QWidget()
        self.param_layout = QVBoxLayout(self.param_host)
        self.param_layout.setContentsMargins(0, 0, 0, 0)
        self.param_layout.setSpacing(4)
        box.addWidget(self.param_host)

        box.addWidget(_dim("计算公式（按当前参数代入）"))
        self.formula_label = QLabel("")
        self.formula_label.setWordWrap(True)
        self.formula_label.setStyleSheet(f"color: {T.TEXT};")
        box.addWidget(self.formula_label)

        box.addWidget(_dim("写入 indicators: 的内容"))
        self.snippet_label = QLabel("")
        self.snippet_label.setWordWrap(True)
        self.snippet_label.setStyleSheet(f"color: {T.TEXT}; font-family: {T.FONT_MONO};")
        box.addWidget(self.snippet_label)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        for text, slot, primary in (
            ("自动起名", self._suggest_name, False),
            ("校验", self.validate, False),
            ("插入到 indicators", self.insert, True),
        ):
            btn = QPushButton(text)
            btn.setObjectName("Primary" if primary else "Ghost")
            btn.clicked.connect(slot)
            actions.addWidget(btn)
        actions.addStretch(1)
        box.addLayout(actions)

        self.status_label = QLabel("")
        self.status_label.setObjectName("CardNote")
        self.status_label.setWordWrap(True)
        box.addWidget(self.status_label)

        box.addStretch(1)
        self.body.setWidget(content)
        self.body.setVisible(False)
        outer.addWidget(self.body, 1)

    def toggle(self) -> None:
        """展开 / 收起指标库，默认收起，避免把编辑框挤出可视区。"""
        self._body_on = not self._body_on
        self.body.setVisible(self._body_on)
        self.toggle_btn.setText(
            ("▼" if self._body_on else "▶") + " 指标库与计算公式（可视化配置）"
        )

    # ------------------------------ 参数区 ------------------------------

    def current_kind(self) -> str:
        return _LABEL_TO_KIND.get(self.kind_menu.currentText(), _KIND_ITEMS[0][0])

    def current_name(self) -> str:
        return self.name_entry.text().strip()

    def _on_kind_changed(self) -> None:
        if not self._syncing:
            self._load_kind(self.current_kind())

    def _load_kind(self, kind: str) -> None:
        from src.strategy.rule_dsl import INDICATOR_LIBRARY, indicator_defaults

        spec = next((item for item in INDICATOR_LIBRARY if item["kind"] == kind), None)
        if spec is None:
            return
        while self.param_layout.count():
            item = self.param_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self.param_vars = {}
        self.formula_entry = None
        defaults = indicator_defaults(kind)
        for param in spec.get("params", []):
            name = str(param["name"])
            row = QHBoxLayout()
            row.setSpacing(6)
            label = _dim(f"{_PARAM_LABELS.get(name, name)} {name}")
            label.setMinimumWidth(96)
            row.addWidget(label)
            entry = QLineEdit(str(defaults.get(name, "")))
            entry.setMaximumWidth(220 if name == "formula" else 90)
            entry.textChanged.connect(lambda _t: self._refresh_preview())
            row.addWidget(entry)
            self.param_vars[name] = entry
            if name == "formula":
                self.formula_entry = entry
            desc = str(param.get("desc") or "")
            if desc:
                note = QLabel(desc)
                note.setObjectName("CardNote")
                note.setWordWrap(True)
                row.addWidget(note, 1)
            else:
                row.addStretch(1)
            host = QWidget()
            host.setLayout(row)
            self.param_layout.addWidget(host)
        if kind == "expr":
            self._build_token_rows()
        self._syncing = True
        self.name_entry.setText(self._default_name(kind))
        self._syncing = False
        self._refresh_preview()
        self._say("", T.TEXT_MUTED)

    def _build_token_rows(self) -> None:
        """expr 专用：字段、函数、已有指标各占一行，点一下就插进公式输入框。"""
        groups: list[tuple[str, list[str]]] = [
            ("行情字段", list(_TOKEN_INSERT_TEXT)),
            ("函数", ["max(", "min(", "abs(", "avg(", "std(", "sqrt(", "clip("]),
        ]
        defined = self._defined_names()
        if defined:
            groups.append(("已有指标", defined[:5]))
        for title, tokens in groups:
            row = QHBoxLayout()
            row.setSpacing(4)
            label = _dim(title)
            label.setMinimumWidth(96)
            row.addWidget(label)
            for token in tokens:
                btn = QPushButton(token)
                btn.setObjectName("Ghost")
                btn.setMaximumWidth(max(44, 8 * len(token) + 16))
                btn.clicked.connect(lambda _c=False, t=token: self._insert_token(t))
                row.addWidget(btn)
            row.addStretch(1)
            host = QWidget()
            host.setLayout(row)
            self.param_layout.addWidget(host)

    def _insert_token(self, token: str) -> None:
        if self.formula_entry is not None:
            self.formula_entry.insert(token)
            self.formula_entry.setFocus()

    def _default_name(self, kind: str) -> str:
        from src.strategy.rule_dsl import indicator_defaults, indicator_name_hint

        hint = indicator_name_hint(kind)
        period = indicator_defaults(kind).get("period")
        return f"{hint}{period}" if period else hint

    def _suggest_name(self) -> None:
        """按编辑框里已有的指标名避重，生成 ma20、ma20_2 这样的名字。"""
        kind = self.current_kind()
        base = self._default_name(kind)
        used = set(self._defined_names())
        name = base
        index = 2
        while name in used:
            name = f"{base}_{index}"
            index += 1
        self.name_entry.setText(name)

    # ------------------------------ 预览与校验 ------------------------------

    def _params(self) -> dict[str, Any]:
        from src.strategy.rule_dsl import indicator_param_type

        params: dict[str, Any] = {}
        for name, entry in self.param_vars.items():
            raw = entry.text().strip()
            if not raw:
                continue
            ptype = indicator_param_type(name)
            try:
                if ptype == "int":
                    params[name] = int(raw)
                elif ptype == "float":
                    params[name] = float(raw)
                else:
                    params[name] = raw
            except ValueError:
                # 原样传下去，让规则校验给出「必须是整数」这类明确提示。
                params[name] = raw
        return params

    def _refresh_preview(self) -> None:
        from src.strategy.rule_dsl import indicator_formula_text, indicator_snippet

        kind = self.current_kind()
        params = self._params()
        name = self.current_name() or self._default_name(kind)
        try:
            self.formula_label.setText(indicator_formula_text(kind, params))
        except Exception:  # noqa: BLE001
            self.formula_label.setText("")
        self.snippet_label.setText(indicator_snippet(name, kind, params))

    def _defined_names(self) -> list[str]:
        """从编辑框的 indicators: 段里扫出已定义的指标名。"""
        if self.editor is None:
            return []
        text = self.editor.toPlainText()
        names: list[str] = []
        in_block = False
        for line in text.splitlines():
            if line.strip() == "indicators:":
                in_block = True
                continue
            if not in_block:
                continue
            if not line.strip():
                continue
            if line[:1] not in (" ", "\t"):
                break
            match = re.match(r"\s+([A-Za-z_][A-Za-z0-9_]*)\s*:", line)
            if match:
                names.append(match.group(1))
        return names

    def validate(self) -> bool:
        from src.strategy.rule_dsl import (
            RuleConfigError,
            validate_expr_formula,
            validate_indicator,
        )

        kind = self.current_kind()
        name = self.current_name()
        if not name:
            self._say("先起个指标名，比如 ma20 / atr14。", T.WARN)
            return False
        params = self._params()
        try:
            if kind == "expr":
                formula = str(params.get("formula") or "").strip()
                if not formula:
                    self._say("expr 需要先在「公式」里写内容。", T.WARN)
                    return False
                validate_expr_formula(formula, self._defined_names())
                validate_indicator(name, kind, {})
            else:
                validate_indicator(
                    name, kind, {k: v for k, v in params.items() if k != "formula"}
                )
        except RuleConfigError as exc:
            self._say(f"校验没通过：{exc}", T.DANGER)
            return False
        self._say(f"{name} 的写法没问题，可以插入。", T.OK)
        return True

    def insert(self) -> None:
        from src.strategy.rule_dsl import indicator_snippet, insert_indicator_line

        if not self.validate():
            return
        if self.editor is None:
            self._say("取不到编辑框内容，先点开策略编辑器试试。", T.DANGER)
            return
        kind = self.current_kind()
        name = self.current_name()
        if name in self._defined_names():
            self._say(f"编辑框里已经有叫 {name} 的指标了，换个名字或点「自动起名」。", T.WARN)
            return
        snippet = indicator_snippet(name, kind, self._params())
        new_text = insert_indicator_line(self.editor.toPlainText(), snippet)
        self.editor.setPlainText(new_text)
        self._say(f"已插入 {name}，接着在 entry / exit 条件里引用它。", T.OK)

    def _say(self, text: str, color: str) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"color: {color};")


def _dim(text: str) -> QLabel:
    label = QLabel(text)
    label.setStyleSheet(f"color: {T.TEXT_SECONDARY};")
    return label
