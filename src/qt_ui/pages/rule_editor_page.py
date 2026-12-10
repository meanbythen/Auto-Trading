"""策略编辑器页：编辑 config/rules 下的规则 YAML，保存前先校验。

三栏布局对齐旧版：左列规则文件（内置/我的分组），中列文件名与 YAML 编辑、
保存/校验/回测/重命名/删除，右列指标库可视化配置与语法速查。
只调用 rule_dsl 的编译、保存、重命名、删除函数，不在界面里另写规则解析。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.theme import tokens as T
from src.qt_ui.widgets.card import Card
from src.qt_ui.widgets.dialogs import confirm, warn, wrap_slot
from src.qt_ui.widgets.indicator_builder import IndicatorBuilder

_DSL_NOTE = (
    "条件只按已收盘的 K 线判断，成交价仍由回测/实盘引擎决定，不会出现未来函数。\n"
    "左侧带 [内置] 的模板只读：改文件名后点「保存」即另存为自己的规则。\n"
    "支持：开仓、离场、ATR/百分比/摆动点初始止损；可加 trail 移动止损、breakeven 保本、"
    "max_hold_bars 限持仓根数。暂不支持加减仓和反手。\n"
    "指标可用 expr 公式（+ - * /、括号、max/min/abs/sqrt/log/sign/pow/clip，"
    "以及 avg/std/hhv/llv/sum(序列, 根数) 滚动计算）组合行情字段和已有指标。\n"
    "还可以写 filters_htf（用「止损周期」的 K 线做高周期过滤）和 time 条件（限定交易时段）。\n"
    "保存规则不会自动切换运行策略；要让它在运行/回测里生效，去「交易配置/策略腿」里选。\n"
    "规则写错时程序会拒绝开仓并写一条告警，不会悄悄换成别的策略。\n"
    "现成模板：dualthrust / r_breaker / turtle_adx / adx_atr_break / dual_ma_equiv。"
)

_RESULT_HINT = (
    "点「回测当前规则」后，这里显示胜率、盈亏比、收益期望、最大回撤、"
    "评估结论和成交明细。"
)


class RuleEditorPage(QWidget):
    """左列规则文件、中间 YAML、右侧指标库与速查。"""

    def __init__(
        self,
        context: AppContext | None = None,
        window: QWidget | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.context = context
        self.window = window
        self._files: list[dict[str, Any]] = []
        self._loaded_stem = ""
        self._saved_text = ""
        self._dirty = False
        self._loading = False
        self._loaded = False
        self._build_ui()
        self._shortcut = QShortcut(QKeySequence.Save, self)
        # 只在编辑器页内生效，不抢主窗口「保存配置」的 Ctrl+S。
        self._shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        self._shortcut.activated.connect(self.save)
        self.reload()

    # ------------------------------ 构建 ------------------------------

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        root.addWidget(self._build_file_card())

        editor_card = Card("规则内容", "保存前会先编译校验，校验失败不会覆盖文件")
        self.rule_title = QLabel("当前：未命名")
        self.rule_title.setStyleSheet(f"color: {T.TEXT};")
        editor_card.body().addWidget(self.rule_title)

        file_row = QHBoxLayout()
        file_row.setSpacing(8)
        name_label = QLabel("文件名")
        name_label.setStyleSheet(f"color: {T.TEXT_SECONDARY};")
        file_row.addWidget(name_label)
        self.name = QLineEdit()
        self.name.setPlaceholderText("例如 my_rule")
        self.name.setMaximumWidth(180)
        file_row.addWidget(self.name)
        name_hint = QLabel("小写字母/数字/下划线；填新名字再保存 = 另存为")
        name_hint.setObjectName("CardNote")
        file_row.addWidget(name_hint, 1)
        editor_card.body().addLayout(file_row)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.save_btn = QPushButton("保存")
        self.save_btn.setObjectName("Primary")
        self.save_btn.clicked.connect(self.save)
        buttons.addWidget(self.save_btn)
        check = QPushButton("仅校验")
        check.setObjectName("Ghost")
        check.clicked.connect(self.check)
        buttons.addWidget(check)
        backtest = QPushButton("回测当前规则")
        backtest.setObjectName("Ghost")
        backtest.clicked.connect(self.backtest)
        buttons.addWidget(backtest)
        rename = QPushButton("重命名")
        rename.setObjectName("Ghost")
        rename.clicked.connect(self.rename)
        buttons.addWidget(rename)
        delete = QPushButton("删除")
        delete.setObjectName("Ghost")
        delete.clicked.connect(self.delete)
        buttons.addWidget(delete)
        buttons.addWidget(_note("Ctrl+S 保存"))
        buttons.addStretch(1)
        editor_card.body().addLayout(buttons)

        self.editor = QPlainTextEdit()
        self.editor.setPlaceholderText("在这里粘贴或编写规则 YAML")
        self.editor.textChanged.connect(self._on_modified)
        editor_card.body().addWidget(self.editor, 1)

        self.status = QLabel("")
        self.status.setObjectName("CardNote")
        self.status.setWordWrap(True)
        editor_card.body().addWidget(self.status)

        editor_card.body().addWidget(_note(
            "绩效报告：品种、周期、日期、滑点和开仓限制沿用「历史回测」页；"
            "报告同时写入 data/backtest_last.json，可到历史回测页导出 Excel。"
        ))
        self.bt_result = QPlainTextEdit()
        self.bt_result.setReadOnly(True)
        self.bt_result.setMinimumHeight(150)
        self.bt_result.setPlainText(_RESULT_HINT)
        editor_card.body().addWidget(self.bt_result)

        root.addWidget(editor_card, 3)

        root.addWidget(self._build_side(), 2)

    def _build_file_card(self) -> Card:
        card = Card("规则文件", "config/rules/*.yaml")
        self.file_list = QTreeWidget()
        self.file_list.setHeaderHidden(True)
        self.file_list.setMinimumWidth(240)
        self.file_list.setMaximumWidth(320)
        self.file_list.currentItemChanged.connect(self._on_tree_current)
        card.body().addWidget(self.file_list, 1)

        row = QHBoxLayout()
        row.setSpacing(8)
        new = QPushButton("新建规则")
        new.setObjectName("Primary")
        new.clicked.connect(self.new_rule)
        row.addWidget(new)
        refresh = QPushButton("刷新列表")
        refresh.setObjectName("Ghost")
        refresh.clicked.connect(self.reload)
        row.addWidget(refresh)
        row.addStretch(1)
        card.body().addLayout(row)
        return card

    def _build_side(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setMinimumWidth(340)
        content = QWidget()
        box = QVBoxLayout(content)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(10)

        builder_card = Card("指标库与计算公式", "选指标填参数，自动生成公式和 YAML")
        self.builder = IndicatorBuilder(self.editor)
        self.builder.toggle()  # 独立页空间足够，默认展开。
        builder_card.body().addWidget(self.builder, 1)
        box.addWidget(builder_card, 1)

        note_card = Card("语法速查")
        note = QLabel(_DSL_NOTE)
        note.setObjectName("CardNote")
        note.setWordWrap(True)
        note.setTextInteractionFlags(Qt.TextSelectableByMouse)
        note_card.body().addWidget(note)
        box.addWidget(note_card)
        box.addStretch(1)

        scroll.setWidget(content)
        return scroll

    # ------------------------------ 列表 ------------------------------

    def on_show(self) -> None:
        if not self._loaded:
            self.reload()
            return
        self._refresh_list(highlight=self._loaded_stem)

    @wrap_slot
    def reload(self) -> None:
        """重读规则文件列表，并载入当前运行策略对应的规则（首次打开时）。"""
        from src.strategy.rule_dsl import list_rule_files

        try:
            self._files = list_rule_files()
        except Exception as exc:  # noqa: BLE001 - 规则目录异常不能拖垮页面
            self._files = []
            self.status.setText(f"读取规则列表失败：{exc}")
        self._loaded = True
        self._refresh_list(highlight=self._loaded_stem)
        if self._files and not self._loaded_stem:
            stem = self._default_stem()
            if stem:
                self._load_rule_text(stem)

    def _default_stem(self) -> str:
        from src.strategy.rule_dsl import rule_engine_stem

        stems = [str(item["stem"]) for item in self._files]
        stem = ""
        if self.context is not None:
            engine = str((self.context.cfg.get("strategy") or {}).get("engine") or "")
            stem = rule_engine_stem(engine) or ""
            if not stem:
                configured = (self.context.cfg.get("strategy") or {}).get("rule_dsl") or {}
                if isinstance(configured, dict):
                    stem = Path(str(configured.get("file") or "")).stem
        if stem not in stems:
            stem = stems[0] if stems else ""
        return stem

    def _refresh_list(self, highlight: str = "") -> None:
        self.file_list.blockSignals(True)
        self.file_list.clear()
        groups = (
            ("程序内置", [item for item in self._files if item.get("builtin")]),
            ("我的规则", [item for item in self._files if not item.get("builtin")]),
        )
        for title, items in groups:
            group = QTreeWidgetItem([f"{title}（{len(items)}）"])
            group.setFlags(Qt.ItemIsEnabled)
            group.setForeground(0, QColor(T.TEXT_SECONDARY))
            self.file_list.addTopLevelItem(group)
            if not items:
                empty = QTreeWidgetItem(["（空）"])
                empty.setFlags(Qt.ItemIsEnabled)
                empty.setForeground(0, QColor(T.TEXT_MUTED))
                group.addChild(empty)
                group.setExpanded(True)
                continue
            for item in items:
                stem = str(item.get("stem") or "")
                label = f"{stem}.yaml  {item.get('name') or stem}"
                if item.get("builtin"):
                    label += "  [内置]"
                child = QTreeWidgetItem([label])
                child.setData(0, Qt.UserRole, stem)
                group.addChild(child)
            group.setExpanded(True)
        self.file_list.blockSignals(False)
        if highlight:
            self._select_stem(highlight)

    def _select_stem(self, stem: str) -> None:
        root = self.file_list.invisibleRootItem()
        for i in range(root.childCount()):
            group = root.child(i)
            for j in range(group.childCount()):
                child = group.child(j)
                if str(child.data(0, Qt.UserRole) or "") == stem:
                    self.file_list.blockSignals(True)
                    self.file_list.setCurrentItem(child)
                    self.file_list.blockSignals(False)
                    return

    @wrap_slot
    def _on_tree_current(self, current: QTreeWidgetItem | None, _previous: Any) -> None:
        stem = str(current.data(0, Qt.UserRole) or "") if current is not None else ""
        if stem and stem != self._loaded_stem:
            self.open_rule(stem)

    def set_dirty(self, dirty: bool, stem: str) -> None:
        """标题上标出当前文件、是否内置、有没有未保存修改。"""
        self._dirty = dirty
        name = f"{stem}.yaml" if stem else "未命名"
        tag = "  [内置]" if stem and self._is_builtin(stem) else ""
        mark = "  *" if dirty else ""
        self.rule_title.setText(f"当前：{name}{tag}{mark}")

    # ------------------------------ 文件 ------------------------------

    def _is_builtin(self, stem: str) -> bool:
        from src.strategy.rule_dsl import is_builtin_rule

        return is_builtin_rule(stem)

    def _load_rule_text(self, stem: str) -> None:
        from src.strategy.rule_dsl import rules_dir

        try:
            text = (rules_dir() / f"{stem}.yaml").read_text(encoding="utf-8")
        except OSError as exc:
            self.status.setText(f"读取失败：{exc}")
            return
        self._loaded_stem = stem
        self.name.setText(stem)
        self._loading = True
        self.editor.setPlainText(text)
        self._loading = False
        self._saved_text = text
        self._select_stem(stem)
        self.set_dirty(False, stem)
        builtin = self._is_builtin(stem)
        tag = "（程序自带，不可删改，可另存为）" if builtin else ""
        self.status.setText(f"正在编辑 {stem}.yaml{tag}；改完点「保存」。")

    def _current_stem(self) -> str:
        return self._loaded_stem or self.name.text().strip().lower()

    @wrap_slot
    def _on_modified(self) -> None:
        if self._loading:
            return
        text = self.editor.toPlainText()
        self.set_dirty(text.strip() != (self._saved_text or "").strip(), self._loaded_stem)

    def _confirm_discard(self) -> bool:
        if not self._dirty:
            return True
        return confirm(
            self,
            "未保存的修改",
            "当前规则有未保存的修改，放弃并继续？",
            ok_text="放弃修改",
            cancel_text="继续编辑",
        )

    def open_rule(self, stem: str) -> None:
        if not stem or stem == self._loaded_stem:
            return
        if not self._confirm_discard():
            self._select_stem(self._loaded_stem)
            return
        self._load_rule_text(stem)

    @wrap_slot
    def new_rule(self) -> None:
        from src.strategy.rule_dsl import NEW_RULE_TEXT

        if not self._confirm_discard():
            return
        self._loaded_stem = ""
        self.name.setText("")
        self._loading = True
        self.editor.setPlainText(NEW_RULE_TEXT)
        self._loading = False
        self._saved_text = ""
        self.set_dirty(False, "")
        self.status.setText("填个文件名（小写字母/数字/下划线），写好后点「保存」。")

    # ------------------------------ 动作 ------------------------------

    @wrap_slot
    def check(self) -> bool:
        from src.strategy.rule_dsl import RuleConfigError, compile_rule_text

        try:
            rule = compile_rule_text(self.editor.toPlainText().strip())
        except RuleConfigError as exc:
            self.status.setText(f"校验没通过：{exc}")
            return False
        self.status.setText(f"校验通过：{rule.name}。还没写盘，点「保存」才会存成文件。")
        return True

    @wrap_slot
    def save(self) -> bool:
        from src.strategy.rule_dsl import (
            RuleConfigError,
            is_rule_stem,
            rules_dir,
            save_rule_text,
        )

        stem = self.name.text().strip().lower()
        if not is_rule_stem(stem):
            self.status.setText(
                "文件名只能用小写字母、数字、下划线或短横线，且以字母或数字开头。"
            )
            return False
        text = self.editor.toPlainText().strip()
        target = rules_dir() / f"{stem}.yaml"
        try:
            rule = save_rule_text(target, text)
        except RuleConfigError as exc:
            self.status.setText(f"没有保存：{exc}")
            return False
        except Exception as exc:  # noqa: BLE001
            self.status.setText(f"保存失败：{exc}")
            return False

        from src.qt_ui.widgets.app_common import register_rule_engines

        register_rule_engines()
        self._refresh_engine_dropdowns()
        self._reload_files()
        self._load_rule_text(stem)
        self.status.setText(
            f"已保存：{stem}.yaml（{rule.name}）。要在运行/回测里用它，"
            "到「交易配置/策略腿」里选择；保存本身不会切换运行策略。"
        )
        return True

    @wrap_slot
    def rename(self) -> None:
        from src.strategy.rule_dsl import (
            RuleConfigError,
            is_builtin_rule,
            is_rule_stem,
            rename_rule_file,
            rule_engine_code,
            rule_engine_stem,
        )

        old = self._loaded_stem
        new = self.name.text().strip().lower()
        if not old:
            self.status.setText("先加载一条用户规则，再在文件名字段填新名字后点重命名。")
            return
        if not new:
            self.status.setText("重命名需要在文件名字段填上新名字。")
            return
        if old == new:
            self.status.setText("新旧文件名一样，没有改。")
            return
        if is_builtin_rule(old):
            self.status.setText(
                f"{old}.yaml 是程序自带规则，不能改名；想改就「另存为」自己的规则。"
            )
            return
        if not is_rule_stem(new):
            self.status.setText(
                "文件名只能用小写字母、数字、下划线或短横线，且以字母或数字开头。"
            )
            return
        try:
            rename_rule_file(old, new)
        except RuleConfigError as exc:
            self.status.setText(f"没有改名：{exc}")
            return

        from src.qt_ui.widgets.app_common import register_rule_engines

        register_rule_engines()
        self._refresh_engine_dropdowns()
        self._switch_engine_if_matched(old, rule_engine_code(new), rule_engine_stem)
        self._reload_files()
        self._load_rule_text(new)
        self.status.setText(f"已把 {old}.yaml 改名为 {new}.yaml。")

    @wrap_slot
    def delete(self) -> None:
        from src.strategy.rule_dsl import (
            RuleConfigError,
            delete_rule_file,
            is_builtin_rule,
            rule_engine_stem,
        )

        stem = self._current_stem()
        if not stem:
            self.status.setText("先选一条要删除的规则（非内置）。")
            return
        if is_builtin_rule(stem):
            self.status.setText(
                f"{stem}.yaml 是程序自带规则，不能删除；想改就「另存为」自己的规则。"
            )
            return
        if not confirm(
            self,
            "删除规则",
            f"确定删除 {stem}.yaml？删除后策略下拉里也会少这一项。",
            ok_text="删除",
            cancel_text="取消",
        ):
            return
        try:
            delete_rule_file(stem)
        except RuleConfigError as exc:
            self.status.setText(f"没有删除：{exc}")
            return

        from src.qt_ui.widgets.app_common import register_rule_engines

        register_rule_engines()
        self._refresh_engine_dropdowns()
        self._switch_engine_if_matched(stem, "daily_body", rule_engine_stem)
        self._loaded_stem = ""
        self._saved_text = ""
        self._reload_files()
        stems = [str(item["stem"]) for item in self._files]
        if stems:
            self._load_rule_text(stems[0])
        else:
            self.name.clear()
            self._loading = True
            self.editor.clear()
            self._loading = False
            self.set_dirty(False, "")
        self.status.setText(f"已删除 {stem}.yaml，并从策略下拉移除。")

    @wrap_slot
    def backtest(self) -> None:
        """按历史回测页的条件跑当前规则，报告显示在编辑框下方。"""
        from src.strategy.rule_dsl import (
            RuleConfigError,
            compile_rule_text,
            is_builtin_rule,
            is_rule_stem,
            rule_engine_code,
            rules_dir,
        )

        stem = self._current_stem()
        if not is_rule_stem(stem):
            self.status.setText(
                "先填一个合法的文件名（小写字母/数字/下划线），再回测当前规则。"
            )
            return
        text = self.editor.toPlainText().strip()
        try:
            compile_rule_text(text)
        except RuleConfigError as exc:
            self.status.setText(f"规则没通过校验，未开始回测：{exc}")
            return
        path = rules_dir() / f"{stem}.yaml"
        if text != (self._saved_text or "").strip() or not path.exists():
            if is_builtin_rule(stem):
                warn(
                    self,
                    "内置规则不能覆盖",
                    f"{stem}.yaml 是程序自带规则。要回测改动后的内容，"
                    "请先在文件名里填新名字并「保存」为自己的规则。",
                )
                return
            if not confirm(
                self,
                "回测前先保存",
                f"当前规则有未保存的修改。\n回测读的是磁盘上的 {stem}.yaml，先保存再跑？",
                ok_text="保存并回测",
                cancel_text="取消",
            ):
                return
            if not self.save():
                warn(self, "没有保存", "规则没写盘，回测没有开始。看编辑框下方的提示。")
                return

        panel = self._backtest_panel()
        if panel is None:
            self.status.setText("找不到历史回测页，无法回测当前规则。")
            return
        panel.on_show()
        self.bt_result.setPlainText("规则回测进行中，请稍候…\n正在下载行情。")
        if not panel.run_with_engine(
            rule_engine_code(stem), header="规则回测", on_done=self._on_backtest_done
        ):
            self.bt_result.setPlainText("回测没有开始：可能常驻扫描在运行，或回测页条件不全。")

    def _on_backtest_done(self, text: str) -> None:
        self.bt_result.setPlainText(text)
        self.status.setText("回测失败" if text.startswith("回测失败") else "回测完成")

    # ------------------------------ 辅助 ------------------------------

    def _backtest_panel(self) -> Any:
        if self.window is None:
            return None
        page = getattr(self.window, "_pages", {}).get("research_backtest")
        return getattr(page, "panel", None)

    def _reload_files(self) -> None:
        from src.strategy.rule_dsl import list_rule_files

        try:
            self._files = list_rule_files()
        except Exception as exc:  # noqa: BLE001
            self._files = []
            self.status.setText(f"读取规则列表失败：{exc}")

    def _refresh_engine_dropdowns(self) -> None:
        """保存/改名/删除后让回测、优化与交叉测试页立刻看到新引擎。"""
        if self.window is None:
            return
        try:
            from src.qt_ui.models.catalog import engine_choices

            choices = engine_choices()
        except Exception:  # noqa: BLE001
            return
        pages = getattr(self.window, "_pages", {})
        for key in ("research_backtest", "research_optimize"):
            panel = getattr(pages.get(key), "panel", None)
            combo = getattr(panel, "engine", None)
            if combo is None:
                continue
            try:
                current = combo.currentData()
                combo.blockSignals(True)
                combo.clear()
                for label, code in choices:
                    combo.addItem(label, code)
                index = combo.findData(current)
                if index >= 0:
                    combo.setCurrentIndex(index)
                combo.blockSignals(False)
            except Exception:  # noqa: BLE001 - 下拉刷新失败不影响保存
                continue
        try:
            cross = pages.get("research_cross")
            fill = getattr(cross, "_fill_engines", None)
            if callable(fill):
                fill()
        except Exception:  # noqa: BLE001
            pass

    def _switch_engine_if_matched(
        self, old_stem: str, new_code: str, rule_engine_stem: Any
    ) -> None:
        """当前运行引擎指向被改名/删除的规则时，跟着切到新名字或回到日内实体。"""
        if self.context is None:
            return
        strategy = self.context.cfg.setdefault("strategy", {})
        if rule_engine_stem(strategy.get("engine")) == old_stem:
            strategy["engine"] = new_code
            self.context.emit_log(
                f"策略编辑器：运行策略从 {old_stem}.yaml 换成 {new_code}"
            )
        self._sync_legs_engine(old_stem, new_code, rule_engine_stem)

    def _sync_legs_engine(self, old_stem: str, new_code: str, rule_engine_stem: Any) -> None:
        """策略腿里选着这条规则的，跟着改成新名字或日内实体，避免下拉引用已删文件。"""
        if self.window is None:
            return
        legs_page = getattr(self.window, "_pages", {}).get("strategy_legs")
        for row in getattr(legs_page, "rows", []):
            combo = getattr(row, "engine", None)
            if combo is None:
                continue
            try:
                if rule_engine_stem(row.engine_code()) != old_stem:
                    continue
                index = combo.findData(new_code)
                if index < 0:
                    combo.addItem(new_code, new_code)
                    index = combo.count() - 1
                combo.setCurrentIndex(index)
            except Exception:  # noqa: BLE001 - 单行同步失败不影响规则文件操作
                continue


def _note(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("CardNote")
    label.setWordWrap(True)
    return label
