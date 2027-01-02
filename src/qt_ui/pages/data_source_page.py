"""数据源页：天勤行情账号与当前使用的行情源。"""

from __future__ import annotations

from typing import Any

from loguru import logger
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.pages.data_common import _note
from src.qt_ui.widgets.card import Card, FormGrid
from src.qt_ui.widgets.dialogs import confirm, error, info, warn, wrap_slot


class DataSourcePage(QWidget):
    """数据源：行情源与交易账号解耦，只在这一页配置天勤行情账号。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._closing = False
        self._build_ui()
        self._reload_quote_fields()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        content = QWidget()
        left = QVBoxLayout(content)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(10)

        intro = QLabel(
            "行情数据源与交易账号完全解耦：换行情源不会影响下单账号。"
            "天勤行情账号只在本页维护，密码只写本机密钥。"
        )
        intro.setObjectName("CardNote")
        intro.setWordWrap(True)
        left.addWidget(intro)
        left.addWidget(self._build_quote_card())

        self.source_status = QLabel("当前行情源尚未保存新的改动。")
        self.source_status.setObjectName("CardNote")
        self.source_status.setWordWrap(True)
        left.addWidget(self.source_status)
        left.addStretch(1)
        scroll.setWidget(content)
        root.addWidget(scroll, 1)

    def _dm_write(self, text: str) -> None:
        if self._closing:
            return
        self.source_status.setText(text)
        try:
            self.context.emit_log(text)
        except Exception:  # noqa: BLE001 - 日志桥已断开时只留状态文案
            logger.info(text)

    def on_show(self) -> None:
        self._reload_quote_fields()

    def shutdown(self) -> None:
        self._closing = True

    def _build_quote_card(self) -> Card:
        card = Card("行情数据源", "数据源与交易账号完全解耦：换行情源不影响下单")
        form = FormGrid()
        # 下拉只选已经记下的账号。新增、修改、删除改的是账本，保存才换成拉行情用的那一个。
        self.tq_account = QComboBox()
        self.tq_account.setMinimumWidth(220)
        self.tq_account.currentIndexChanged.connect(self._on_tq_account_changed)
        # 旧检查仍认 tq_user 这个名字，下拉框同时挂在这个属性上。
        self.tq_user = self.tq_account
        form.add("天勤行情账号", self.tq_account, "下拉里选一个就能看这个账号和密码")
        self.tq_password = QLineEdit()
        self.tq_password.setEchoMode(QLineEdit.Password)
        form.add("天勤行情密码", self.tq_password, "留空表示不改这个账号已存的密码")
        card.body().addWidget(form)

        tools = QHBoxLayout()
        tools.setSpacing(8)
        add_btn = QPushButton("新增账号")
        add_btn.setObjectName("Ghost")
        add_btn.clicked.connect(self._add_tq_account)
        edit_btn = QPushButton("修改账号")
        edit_btn.setObjectName("Ghost")
        edit_btn.clicked.connect(self._edit_tq_account)
        remove_btn = QPushButton("删除账号")
        remove_btn.setObjectName("Ghost")
        remove_btn.clicked.connect(self._delete_tq_account)
        tools.addWidget(add_btn)
        tools.addWidget(edit_btn)
        tools.addWidget(remove_btn)
        tools.addStretch(1)
        card.body().addLayout(tools)

        row = QHBoxLayout()
        self.show_pwd = QCheckBox("显示密码")
        self.show_pwd.toggled.connect(
            lambda checked: self.tq_password.setEchoMode(
                QLineEdit.Normal if checked else QLineEdit.Password
            )
        )
        row.addWidget(self.show_pwd)
        row.addWidget(_note("同一时间只用保存的那一个登录天勤。已经在跑的常驻要重新打开才会换账号"))
        row.addStretch(1)
        save = QPushButton("保存行情源")
        save.setObjectName("Primary")
        save.clicked.connect(self._save_quote)
        row.addWidget(save)
        card.body().addLayout(row)
        return card

    def _reload_quote_fields(self) -> None:
        from src.data.tq_accounts import active_user, list_users, password_of
        from src.utils.config_loader import load_secrets

        try:
            secrets = load_secrets() or {}
        except Exception:  # noqa: BLE001
            secrets = {}
        names = list_users(self.context.cfg, secrets)
        current = active_user(self.context.cfg, secrets)
        self.tq_account.blockSignals(True)
        self.tq_account.clear()
        self.tq_account.addItems(names)
        if current:
            index = self.tq_account.findText(current)
            if index >= 0:
                self.tq_account.setCurrentIndex(index)
        self.tq_account.blockSignals(False)
        shown = self.tq_account.currentText().strip()
        self.tq_password.setText(password_of(shown, self.context.cfg, secrets))

    def _on_tq_account_changed(self, _index: int) -> None:
        """换下拉里的账号时，把这个账号已存的密码填到框里，方便查看。"""
        from src.data.tq_accounts import password_of
        from src.utils.config_loader import load_secrets

        try:
            secrets = load_secrets() or {}
        except Exception:  # noqa: BLE001
            secrets = {}
        user = self.tq_account.currentText().strip()
        self.tq_password.setText(password_of(user, self.context.cfg, secrets))

    def _ask_tq_account(self, title: str, user: str = "", password: str = "") -> tuple[str, str] | None:
        """弹出账号和密码。取消返回 None。"""
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(420, 180)
        box = QVBoxLayout(dialog)
        form = FormGrid()
        name = QLineEdit(user)
        secret = QLineEdit(password)
        secret.setEchoMode(QLineEdit.Password)
        form.add("账号", name, "手机号或天勤账号")
        form.add("密码", secret, "留空表示不改已存密码")
        box.addWidget(form)
        show = QCheckBox("显示密码")
        show.toggled.connect(
            lambda checked: secret.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password)
        )
        box.addWidget(show)
        buttons = QDialogButtonBox()
        buttons.addButton("确定", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        box.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return name.text().strip(), secret.text()

    def _persist_tq_book(self, book: dict[str, str], *, active_password: str | None = None) -> str:
        """把账本写进本机密钥，配置里的账号名单随 context.save 一起落盘。"""
        from src.utils.config_loader import save_secrets

        extra: dict[str, Any] = {"tq_accounts": book}
        if active_password is not None:
            extra["tq_password"] = active_password
        save_secrets(extra=extra)
        return str(self.context.save())

    @wrap_slot
    def _add_tq_account(self) -> None:
        from src.data.tq_accounts import list_users, remember
        from src.utils.config_loader import load_secrets

        asked = self._ask_tq_account("新增天勤账号")
        if asked is None:
            return
        user, password = asked
        if not user:
            warn(self, "还没填账号", "请填写天勤账号。")
            return
        if not password:
            warn(self, "还没填密码", "新增账号时请把密码一起填上。")
            return
        try:
            secrets = load_secrets() or {}
        except Exception as exc:  # noqa: BLE001
            error(self, "读不到已存密码", str(exc))
            return
        if user in list_users(self.context.cfg, secrets):
            warn(self, "已经有这个账号", "请选中它后点「修改账号」。")
            return
        try:
            book = remember(self.context.cfg, secrets, user, password)
            self._persist_tq_book(book)
        except Exception as exc:  # noqa: BLE001
            error(self, "新增失败", str(exc))
            return
        self._reload_quote_fields()
        index = self.tq_account.findText(user)
        if index >= 0:
            self.tq_account.setCurrentIndex(index)
        info(self, "已新增", "账号已记下。要用来拉行情，请选中它后点「保存行情源」。")

    @wrap_slot
    def _edit_tq_account(self) -> None:
        from src.data.tq_accounts import active_user, list_users, password_of, remember
        from src.utils.config_loader import load_secrets

        current = self.tq_account.currentText().strip()
        if not current:
            warn(self, "还没有账号", "请先新增一个天勤账号。")
            return
        try:
            secrets = load_secrets() or {}
        except Exception as exc:  # noqa: BLE001
            error(self, "读不到已存密码", str(exc))
            return
        asked = self._ask_tq_account(
            "修改天勤账号",
            current,
            password_of(current, self.context.cfg, secrets),
        )
        if asked is None:
            return
        user, password = asked
        if not user:
            warn(self, "还没填账号", "账号不能改成空的。")
            return
        if user != current and user in list_users(self.context.cfg, secrets):
            warn(self, "已经有这个账号", "请改成还没有的名字，或直接去改那个账号。")
            return
        try:
            book = remember(self.context.cfg, secrets, user, password, previous=current)
            extra_password = None
            if active_user(self.context.cfg, secrets) == user:
                extra_password = password or password_of(user, self.context.cfg, {**secrets, "tq_accounts": book})
            self._persist_tq_book(book, active_password=extra_password)
        except Exception as exc:  # noqa: BLE001
            error(self, "修改失败", str(exc))
            return
        self._reload_quote_fields()
        index = self.tq_account.findText(user)
        if index >= 0:
            self.tq_account.setCurrentIndex(index)
        info(self, "已修改", "这个账号的资料已更新。")

    @wrap_slot
    def _delete_tq_account(self) -> None:
        from src.data.tq_accounts import active_user, forget, password_of
        from src.utils.config_loader import load_secrets

        current = self.tq_account.currentText().strip()
        if not current:
            warn(self, "还没有账号", "没有可以删除的天勤账号。")
            return
        try:
            secrets = load_secrets() or {}
        except Exception as exc:  # noqa: BLE001
            error(self, "读不到已存密码", str(exc))
            return
        note = f"删除 {current}？本机保存的密码会一起去掉。"
        if current == active_user(self.context.cfg, secrets):
            note += "\n这是正在用来拉行情的账号。删掉后改用剩下的第一个；一个不剩就不再登录天勤。已经在跑的常驻要重新打开才会换。"
        if not confirm(self, "删除天勤账号", note):
            return
        try:
            book = forget(self.context.cfg, secrets, current)
            nxt = active_user(self.context.cfg, {**secrets, "tq_accounts": book})
            active_password = password_of(nxt, self.context.cfg, {**secrets, "tq_accounts": book}) if nxt else ""
            self._persist_tq_book(book, active_password=active_password)
        except Exception as exc:  # noqa: BLE001
            error(self, "删除失败", str(exc))
            return
        self._reload_quote_fields()
        info(self, "已删除", f"{current} 已从行情账号里去掉。")

    @wrap_slot
    def _save_quote(self) -> None:
        from src.data.tq_accounts import password_of, remember, use_account
        from src.utils.config_loader import load_secrets

        user = self.tq_account.currentText().strip()
        if not user:
            warn(self, "还没有账号", "请先新增一个天勤账号，再保存为当前行情源。")
            return
        typed = self.tq_password.text()
        try:
            secrets = load_secrets() or {}
            password = typed or password_of(user, self.context.cfg, secrets)
            if not password:
                warn(self, "还没有密码", "这个账号还没有保存过密码，请先填上再保存。")
                return
            book = remember(self.context.cfg, secrets, user, typed)
            use_account(self.context.cfg, user)
            path = self._persist_tq_book(book, active_password=password)
        except Exception as exc:  # noqa: BLE001
            error(self, "保存失败", str(exc))
            return
        self._dm_write(f"行情源已改用 {user}：{path}（密码只写本机密钥）")
        info(self, "已保存", f"拉行情改用 {user}。\n已经在跑的常驻要重新打开才会换账号。\n{path}")
