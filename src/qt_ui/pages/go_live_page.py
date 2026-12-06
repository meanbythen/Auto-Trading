"""上线检查页：四阶段进度、华泰必测和本阶段完成。

只作上线流程提示，不拦截策略开仓；账号与连接仍在「交易账号」页管理。
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.widgets.card import Card
from src.qt_ui.widgets.dialogs import error, info, warn, wrap_slot
from src.trader.go_live import (
    HUATAI_REQUIRED,
    STAGE_LABELS,
    STAGE_ORDER,
    apply_stage_to_cfg,
    current_stage_from_cfg,
    load_state as load_go_live,
    mark_stage_passed,
    next_stage,
    normalize_stage,
    save_state as save_go_live,
    stage_hint,
    why_cannot_enter,
)


class GoLivePage(QWidget):
    """上线检查清单；阶段只作提示，不拦截策略开仓。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._build_ui()
        self._refresh_go_live()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(22, 14, 22, 14)
        layout.setSpacing(10)

        layout.addWidget(self._build_go_live_card())
        layout.addStretch(1)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)

    def _build_go_live_card(self) -> Card:
        card = Card(
            "上线阶段",
            "①手工仿真 → ②手工真实 → ③策略仿真 → ④策略真实；阶段只作上线提示，不拦截策略开仓。",
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(QLabel("当前阶段"))
        self.stage_combo = QComboBox()
        for key in STAGE_ORDER:
            self.stage_combo.addItem(STAGE_LABELS[key], key)
        self.stage_combo.setMinimumWidth(260)
        self.stage_combo.currentIndexChanged.connect(self._on_stage_changed)
        row.addWidget(self.stage_combo)
        self.stage_done_btn = QPushButton("本阶段完成")
        self.stage_done_btn.setObjectName("Primary")
        self.stage_done_btn.clicked.connect(self._on_stage_done)
        row.addWidget(self.stage_done_btn)
        self.next_stage_btn = QPushButton("进入下一步")
        self.next_stage_btn.setObjectName("Ghost")
        self.next_stage_btn.clicked.connect(self._on_next_stage)
        row.addWidget(self.next_stage_btn)
        row.addStretch(1)
        card.body().addLayout(row)

        self.stage_hint = QLabel("")
        self.stage_hint.setObjectName("CardNote")
        self.stage_hint.setWordWrap(True)
        card.body().addWidget(self.stage_hint)

        checklist_title = QLabel("华泰必测（①完成前逐项勾选）")
        checklist_title.setObjectName("CardNote")
        card.body().addWidget(checklist_title)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(2)
        self.huatai_checks: dict[str, QCheckBox] = {}
        for index, (key, title) in enumerate(HUATAI_REQUIRED):
            box = QCheckBox(title)
            box.toggled.connect(
                lambda checked, name=key: self._on_huatai_toggled(name, checked)
            )
            self.huatai_checks[key] = box
            grid.addWidget(box, index // 2, index % 2)
        card.body().addLayout(grid)
        return card

    def on_show(self) -> None:
        self._refresh_go_live()

    def _refresh_go_live(self, state: dict | None = None) -> None:
        state = state if state is not None else load_go_live(self.context.root_dir)
        stage = current_stage_from_cfg(self.context.clone_cfg())
        index = self.stage_combo.findData(stage)
        if index >= 0:
            self.stage_combo.blockSignals(True)
            self.stage_combo.setCurrentIndex(index)
            self.stage_combo.blockSignals(False)
        passed = state.get("passed") or {}
        progress = " ".join(
            f"{STAGE_LABELS[key][0]}{'✓' if passed.get(key) else ''}"
            for key in STAGE_ORDER
        )
        self.stage_hint.setText(f"{progress}\n{stage_hint(stage)}")
        ticks = state.get("huatai") or {}
        for key, box in self.huatai_checks.items():
            box.blockSignals(True)
            box.setChecked(bool(ticks.get(key)))
            box.blockSignals(False)
        nxt = next_stage(stage)
        blocked = why_cannot_enter(state, nxt) if nxt else "已经是最后一步"
        self.next_stage_btn.setEnabled(bool(nxt) and not blocked)
        self.next_stage_btn.setToolTip(blocked or f"进入{STAGE_LABELS[nxt]}")

    def _commit_stage(self, state: dict, chosen: str) -> bool:
        cfg = self.context.clone_cfg()
        apply_stage_to_cfg(cfg, chosen)
        state["stage"] = chosen
        try:
            save_go_live(self.context.root_dir, state)
            self.context.save(cfg)
        except Exception as exc:  # noqa: BLE001
            error(self, "保存上线阶段失败", str(exc))
            return False
        return True

    @wrap_slot
    def _on_stage_changed(self, _index: int) -> None:
        chosen = str(self.stage_combo.currentData() or "")
        state = load_go_live(self.context.root_dir)
        blocked = why_cannot_enter(state, chosen)
        if blocked:
            warn(self, "还不能进入这一步", blocked)
            self._refresh_go_live(state)
            return
        if self._commit_stage(state, chosen):
            self._refresh_go_live(state)

    @wrap_slot
    def _on_stage_done(self) -> None:
        state = load_go_live(self.context.root_dir)
        stage = normalize_stage(self.stage_combo.currentData())
        ok, message = mark_stage_passed(state, stage)
        if not ok:
            warn(self, "还不能标记完成", message)
            return
        try:
            save_go_live(self.context.root_dir, state)
        except Exception as exc:  # noqa: BLE001
            error(self, "保存上线进度失败", str(exc))
            return
        advanced = False
        nxt = next_stage(stage)
        if nxt and not why_cannot_enter(state, nxt):
            advanced = self._commit_stage(state, nxt)
        self._refresh_go_live(state)
        info(
            self,
            "已记录",
            message + (f"\n已进入{STAGE_LABELS[nxt]}" if advanced else ""),
        )

    @wrap_slot
    def _on_next_stage(self) -> None:
        state = load_go_live(self.context.root_dir)
        stage = normalize_stage(self.stage_combo.currentData())
        nxt = next_stage(stage)
        if not nxt:
            return
        blocked = why_cannot_enter(state, nxt)
        if blocked:
            warn(self, "还不能进入下一步", blocked)
            return
        if self._commit_stage(state, nxt):
            self._refresh_go_live(state)

    def _on_huatai_toggled(self, key: str, checked: bool) -> None:
        state = load_go_live(self.context.root_dir)
        state.setdefault("huatai", {})[key] = bool(checked)
        try:
            save_go_live(self.context.root_dir, state)
        except Exception as exc:  # noqa: BLE001
            error(self, "保存华泰必测失败", str(exc))
            return
        self._refresh_go_live(state)
