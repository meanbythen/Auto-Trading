"""交易账号页：账号与连接档案管理，切换当前账号。"""

from __future__ import annotations

from typing import Any

from loguru import logger
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.account.registry import AccountRegistry, record_audit
from src.domain.accounts import load_active_id
from src.domain.trading_account import (
    CHANNEL_CTP,
    CHANNEL_GUI,
    CHANNEL_SIM,
    ENV_LIVE,
    ENV_SIM,
    BrokerProfileTemplate,
    SIMNOW_BROKER_ID,
    SIMNOW_APP_ID,
    SIMNOW_AUTH_CODE,
    SIMNOW_TD_FRONT_PRIMARY,
    SIMNOW_TD_FRONT_BACKUP,
    SIMNOW_MD_FRONT_PRIMARY,
    SIMNOW_MD_FRONT_BACKUP,
    TradingAccount,
    normalize_environment,
)
from src.qt_ui.context import AppContext
from src.qt_ui.widgets.card import Card, FormGrid
from src.qt_ui.widgets.dialogs import error, warn, wrap_slot
from src.utils.log_center import CHANNEL_ACTION
from src.utils.workspace_paths import WorkspacePaths
from src.trader.ctp_fronts import split_fronts


def _front_text(fronts: list[str]) -> str:
    return ", ".join(str(item) for item in fronts if str(item).strip())


class NewAccountDialog(QDialog):
    """新增账号；CTP 账号可新建连接，也可复用已有连接。"""

    def __init__(
        self,
        parent: QWidget | None,
        registry: AccountRegistry,
        cfg: dict,
    ) -> None:
        super().__init__(parent)
        self.registry = registry
        self.cfg = cfg
        self.accepted_account = None
        self.setWindowTitle("新增账号")
        self.setMinimumWidth(560)
        form = QFormLayout(self)

        ctp_cfg = (cfg.get("trade") or {}).get("ctp") or {}
        account_cfg = cfg.get("account") or {}
        self.default_app_id = str(ctp_cfg.get("app_id") or "")
        self.default_flow_dir = str(ctp_cfg.get("flow_dir") or "data/ctp_flow")
        self.default_auth_env = str(ctp_cfg.get("auth_code_env") or "")
        self.default_broker = str(account_cfg.get("broker") or "")

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("例如 华泰仿真-2号")
        form.addRow("显示名", self.name_edit)

        self.env_combo = QComboBox()
        self.env_combo.addItem("仿真", ENV_SIM)
        self.env_combo.addItem("真实", ENV_LIVE)
        form.addRow("环境", self.env_combo)

        self.channel_combo = QComboBox()
        self.channel_combo.addItem("CTP 柜台直连", CHANNEL_CTP)
        self.channel_combo.addItem("同花顺 GUI", CHANNEL_GUI)
        self.channel_combo.addItem("模拟", CHANNEL_SIM)
        form.addRow("执行通道", self.channel_combo)

        self.investor_edit = QLineEdit()
        self.investor_edit.setPlaceholderText("可先留空，账号会先停用")
        form.addRow("资金账号", self.investor_edit)

        self.conn_combo = QComboBox()
        form.addRow("连接", self.conn_combo)
        self.conn_hint = QLabel("连接只描述怎么连柜台，不含资金号和密码；一条连接可被多个账号共用。")
        self.conn_hint.setObjectName("CardNote")
        self.conn_hint.setWordWrap(True)
        form.addRow("", self.conn_hint)

        self.broker_edit = QLineEdit(self.default_broker)
        form.addRow("期货公司", self.broker_edit)

        # --- 快速预设 ---
        preset_row = QHBoxLayout()
        self.btn_simnow = QPushButton("📋 SimNow 仿真预设")
        self.btn_simnow.setToolTip("填入上期所官方仿真柜台 SimNow 的默认参数（BrokerID=9999）")
        self.btn_simnow.clicked.connect(self._apply_simnow_preset)
        preset_row.addWidget(self.btn_simnow)
        preset_row.addStretch(1)
        preset_wrap = QWidget()
        preset_wrap.setLayout(preset_row)
        form.addRow("快速预设", preset_wrap)

        self.broker_id_edit = QLineEdit()
        self.broker_id_edit.setPlaceholderText("柜台给的 BrokerID，例如 8080 / 9999")
        form.addRow("BrokerID", self.broker_id_edit)
        self.td_edit = QLineEdit()
        self.td_edit.setPlaceholderText("tcp://ip:port，多台用逗号分隔")
        form.addRow("交易前置", self.td_edit)
        self.md_edit = QLineEdit()
        self.md_edit.setPlaceholderText("留空则跟交易前置相同")
        form.addRow("行情前置", self.md_edit)
        self.app_edit = QLineEdit(self.default_app_id)
        form.addRow("AppID", self.app_edit)
        self.auth_env_edit = QLineEdit(self.default_auth_env)
        form.addRow("认证码变量", self.auth_env_edit)
        self.limit_spin = QSpinBox()
        self.limit_spin.setRange(1, 1000)
        self.limit_spin.setValue(20)
        form.addRow("单笔上限", self.limit_spin)
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.Password)
        self.password_edit.setPlaceholderText("可留空，之后在旧界面改密码")
        form.addRow("密码（可选）", self.password_edit)
        self.notes_edit = QLineEdit()
        form.addRow("备注", self.notes_edit)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

        self.env_combo.currentIndexChanged.connect(self._on_env_changed)
        self.channel_combo.currentIndexChanged.connect(self._sync_fields)
        self.conn_combo.currentIndexChanged.connect(self._sync_fields)
        self._on_env_changed()

    def _on_env_changed(self) -> None:
        env = str(self.env_combo.currentData())
        previous = self.conn_combo.currentData()
        self.conn_combo.blockSignals(True)
        self.conn_combo.clear()
        self.conn_combo.addItem("新建连接", "")
        for profile in self.registry.profiles:
            if profile.environment != env:
                continue
            if profile.profile_id.startswith("selftest"):
                continue
            self.conn_combo.addItem(profile.label or profile.profile_id, profile.profile_id)
        if previous:
            index = self.conn_combo.findData(previous)
            if index >= 0:
                self.conn_combo.setCurrentIndex(index)
        self.conn_combo.blockSignals(False)
        self._sync_fields()

    @wrap_slot
    def _apply_simnow_preset(self) -> None:
        """一键填入 SimNow 默认参数。"""
        # 环境必须是仿真
        self.env_combo.setCurrentIndex(0)  # 仿真
        # 通道必须是 CTP
        for i in range(self.channel_combo.count()):
            if self.channel_combo.itemData(i) == CHANNEL_CTP:
                self.channel_combo.setCurrentIndex(i)
                break
        # 选"新建连接"
        self.conn_combo.setCurrentIndex(0)
        # 填入 SimNow 默认值
        self.broker_edit.setText("SimNow 仿真")
        self.broker_id_edit.setText(SIMNOW_BROKER_ID)
        self.td_edit.setText(f"{SIMNOW_TD_FRONT_PRIMARY}, {SIMNOW_TD_FRONT_BACKUP}")
        self.md_edit.setText(f"{SIMNOW_MD_FRONT_PRIMARY}, {SIMNOW_MD_FRONT_BACKUP}")
        self.app_edit.setText(SIMNOW_APP_ID)
        # auth_code 从环境变量读（SIMNow 不需要真认证，填 16 位零即可）
        # SimNow 固定 auth_code，不走环境变量（避免用户漏配导致无法连接）
        self.auth_env_edit.setText("")
        # SimNow auth_code 不需要 env，直接填常量值
        self._simnow_auth_hint = SIMNOW_AUTH_CODE  # 保存供后续写入 profile 用

    @wrap_slot
    def _sync_fields(self) -> None:
        is_ctp = str(self.channel_combo.currentData()) == CHANNEL_CTP
        profile_id = str(self.conn_combo.currentData() or "")
        profile = self.registry.profile(profile_id) if profile_id else None
        reuse = is_ctp and profile is not None
        self.conn_combo.setEnabled(is_ctp)
        self.conn_hint.setVisible(is_ctp)
        self.conn_hint.setText(
            f"将复用连接「{profile.label or profile.profile_id}」，前后置在「编辑连接」里改。"
            if reuse
            else "连接只描述怎么连柜台，不含资金号和密码；一条连接可被多个账号共用。"
        )
        for widget in (
            self.broker_edit,
            self.broker_id_edit,
            self.td_edit,
            self.md_edit,
            self.app_edit,
            self.auth_env_edit,
        ):
            widget.setEnabled(is_ctp and not reuse)
        self.limit_spin.setEnabled(is_ctp)
        if profile is not None:
            self.broker_edit.setText(profile.broker or self.default_broker)
            self.broker_id_edit.setText(profile.broker_id)
            self.td_edit.setText(_front_text(profile.td_fronts))
            self.md_edit.setText(_front_text(profile.md_fronts))
            self.app_edit.setText(profile.app_id or self.default_app_id)
            self.auth_env_edit.setText(profile.auth_code_env)
            self.limit_spin.setValue(max(1, int(profile.max_order_volume or 20)))
        elif is_ctp:
            self.broker_id_edit.clear()
            self.td_edit.clear()
            self.md_edit.clear()
            self.app_edit.setText(self.default_app_id)
            self.auth_env_edit.setText(self.default_auth_env)
            self.limit_spin.setValue(20)

    def _confirm_live(self, investor: str) -> bool:
        if len(investor) < 4:
            warn(self, "资金账号不对", "真实资金账号至少 4 位，才能做后四位确认。")
            return False
        text, ok = QInputDialog.getText(
            self,
            "实盘确认",
            f"即将使用真实账号 {investor}。\n请输入资金账号后四位确认：",
        )
        if not ok or str(text).strip() != investor[-4:]:
            warn(self, "已取消", "后四位不一致，没有保存任何改动。")
            return False
        return True

    def accept(self) -> None:  # noqa: D102 - Qt 命
        name = self.name_edit.text().strip()
        if not name:
            warn(self, "还不能保存", "请填写显示名。")
            return
        env = str(self.env_combo.currentData())
        channel = str(self.channel_combo.currentData())
        investor = self.investor_edit.text().strip()
        if env == ENV_LIVE and investor and not self._confirm_live(investor):
            return
        template = None
        if channel == CHANNEL_CTP:
            profile_id = str(self.conn_combo.currentData() or "")
            if profile_id:
                template = self.registry.profile(profile_id)
                if template is None:
                    error(self, "连接不存在", f"找不到连接档案 {profile_id}。")
                    return
            else:
                td_fronts = split_fronts(self.td_edit.text())
                if not td_fronts:
                    warn(self, "还不能保存", "新建 CTP 连接至少要填一台交易前置。")
                    return
                template = BrokerProfileTemplate(
                    profile_id="",
                    label=name,
                    broker=self.broker_edit.text().strip() or self.default_broker,
                    environment=env,
                    broker_id=self.broker_id_edit.text().strip(),
                    td_fronts=td_fronts,
                    md_fronts=split_fronts(self.md_edit.text()) or td_fronts,
                    app_id=self.app_edit.text().strip() or self.default_app_id,
                    flow_dir=self.default_flow_dir,
                    password_env="CTP_LIVE_PASSWORD" if env == ENV_LIVE else "CTP_PASSWORD",
                    auth_code_env=self.auth_env_edit.text().strip(),
                    max_order_volume=int(self.limit_spin.value()),
                )
                # SimNow 预设：auth_code 固定值，写 auth_code_ref（直接存值，不走环境变量）
                simnow_auth = getattr(self, "_simnow_auth_hint", "")
                if simnow_auth:
                    template.auth_code_ref = simnow_auth
                    template.auth_code_env = ""  # 清掉 env，避免覆盖 ref
        account = self.registry.add_account(
            name,
            env,
            investor,
            channel=channel,
            broker=self.broker_edit.text().strip() or self.default_broker,
            template=template,
            max_order_volume=int(self.limit_spin.value()),
            notes=self.notes_edit.text().strip(),
        )
        if channel == CHANNEL_GUI:
            account.password_ref = f"secret://gui/{account.account_id}/password"
            account.captcha_mode = "pause"
            account.skip_auto_login = True
        problems = self.registry.validate()
        if problems:
            error(
                self,
                "账号配置有问题",
                "下面这些必须先改好再保存：\n\n" + "\n".join(f"· {item}" for item in problems[:8]),
            )
            return
        password = self.password_edit.text()
        if password:
            ref = account.password_ref or f"secret://ctp/{env}/{account.account_id}/password"
            try:
                from src.utils.secret_store import default_store

                default_store().set(ref, password)
                account.password_ref = ref
            except Exception as exc:  # noqa: BLE001 - 密钥库不可用不拦账号保存
                error(self, "密码没保存", f"账号会建好，但密码没写进本机密钥库：\n{exc}")
        self.accepted_account = account
        super().accept()


class ConnectionDialog(QDialog):
    """编辑一条连接档案 + 账号的资金号和密码。"""

    def __init__(
        self,
        parent: QWidget | None,
        profile: BrokerProfileTemplate,
        shared: int,
        investor_id: str = "",
        *,
        connection_only: bool = False,
        account: TradingAccount | None = None,
    ) -> None:
        super().__init__(parent)
        self.profile = profile
        self._connection_only = connection_only
        self._account = account
        self._password_ref = (account.password_ref if account is not None else "") or ""
        self.setWindowTitle("编辑连接" if connection_only else "编辑连接与账号")
        self.setMinimumWidth(560)
        form = QFormLayout(self)
        if shared > 1:
            note = QLabel(f"这条连接被 {shared} 个账号共用，改前置会影响全部账号。改完重新登录后生效。")
            note.setWordWrap(True)
            form.addRow(note)
        if not connection_only:
            note = QLabel("资金号和密码属于账号（不是连接），一条连接下不同账号可以有不同的资金号。")
            note.setObjectName("CardNote")
            note.setWordWrap(True)
            form.addRow(note)
        self.investor_edit = QLineEdit(investor_id)
        self.investor_edit.setPlaceholderText("不填 = 用 config.yaml 的默认账号")
        self.investor_edit.setEnabled(not connection_only)
        form.addRow("资金号", self.investor_edit)
        if not connection_only:
            self.password_edit = QLineEdit()
            self.password_edit.setEchoMode(QLineEdit.Password)
            existing = "已保存" if self._password_ref else "未保存"
            self.password_edit.setPlaceholderText(f"留空=不改；当前{existing}")
            form.addRow("密码", self.password_edit)
        self.label_edit = QLineEdit(profile.label)
        form.addRow("显示名", self.label_edit)
        self.broker_edit = QLineEdit(profile.broker)
        form.addRow("期货公司", self.broker_edit)
        self.broker_id_edit = QLineEdit(profile.broker_id)
        form.addRow("BrokerID", self.broker_id_edit)
        self.td_edit = QLineEdit(_front_text(profile.td_fronts))
        form.addRow("交易前置", self.td_edit)
        self.md_edit = QLineEdit(_front_text(profile.md_fronts))
        form.addRow("行情前置", self.md_edit)
        self.app_edit = QLineEdit(profile.app_id)
        form.addRow("AppID", self.app_edit)
        self.password_env_edit = QLineEdit(profile.password_env)
        form.addRow("密码变量", self.password_env_edit)
        self.auth_env_edit = QLineEdit(profile.auth_code_env)
        form.addRow("认证码变量", self.auth_env_edit)
        self.limit_spin = QSpinBox()
        self.limit_spin.setRange(1, 1000)
        self.limit_spin.setValue(max(1, int(profile.max_order_volume or 20)))
        form.addRow("单笔上限", self.limit_spin)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    @property
    def investor_id(self) -> str:
        return self.investor_edit.text().strip()

    @property
    def password(self) -> str:
        return self.password_edit.text() if hasattr(self, "password_edit") else ""

    @property
    def password_ref(self) -> str:
        return self._password_ref

    def accept(self) -> None:  # noqa: D102 - Qt 命
        td_fronts = split_fronts(self.td_edit.text())
        if not td_fronts:
            warn(self, "还不能保存", "交易前置不能为空。")
            return
        self.profile.label = self.label_edit.text().strip() or self.profile.label
        self.profile.broker = self.broker_edit.text().strip()
        self.profile.broker_id = self.broker_id_edit.text().strip()
        self.profile.td_fronts = td_fronts
        self.profile.md_fronts = split_fronts(self.md_edit.text()) or td_fronts
        self.profile.app_id = self.app_edit.text().strip()
        self.profile.password_env = self.password_env_edit.text().strip()
        self.profile.auth_code_env = self.auth_env_edit.text().strip()
        self.profile.max_order_volume = int(self.limit_spin.value())
        # 密码非空就存到本机密钥库；留空 = 不改
        if hasattr(self, "password_edit") and self.password_edit.text():
            account = self._account
            if account is not None:
                env = normalize_environment(account.environment)
                channel = account.channel
                ref = account.password_ref
                if not ref:
                    if channel == CHANNEL_GUI:
                        ref = f"secret://gui/{account.account_id}/password"
                    else:
                        ref = f"secret://ctp/{env}/{account.account_id}/password"
                    account.password_ref = ref
                try:
                    from src.utils.secret_store import default_store

                    default_store().set(ref, self.password_edit.text())
                    self._password_ref = ref
                except Exception as exc:  # noqa: BLE001
                    error(
                        self,
                        "密码没保存",
                        f"资金号和其他连接参数已保存，但密码没写进本机密钥库：\n{exc}",
                    )
        super().accept()


class CredentialsPage(QWidget):
    """列出账号注册表；敏感信息只显示是否已保存，不回显密码。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._accounts: list[object] = []
        self._build_ui()
        self.reload()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 上线阶段卡加进来后整页变高，套滚动区，窗口矮时连接详情也能滚到。
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(22, 14, 22, 14)
        layout.setSpacing(10)

        bar = Card(
            "账号",
            "当前使用账号决定执行通道、柜台和账本；选 GUI 实盘账号再设为当前，就会切到同花顺 GUI。",
        )
        self.current_label = QLabel("当前使用：—")
        self.current_label.setWordWrap(True)
        bar.body().addWidget(self.current_label)
        row = QHBoxLayout()
        row.setSpacing(8)
        new_account = QPushButton("新增账号")
        new_account.setObjectName("Ghost")
        new_account.clicked.connect(self._new_account)
        row.addWidget(new_account)
        self.new_account_btn = new_account
        edit_connection = QPushButton("编辑连接")
        edit_connection.setObjectName("Ghost")
        edit_connection.clicked.connect(self._edit_connection)
        row.addWidget(edit_connection)
        self.edit_connection_btn = edit_connection
        set_current = QPushButton("设为当前账号")
        set_current.setObjectName("Primary")
        set_current.clicked.connect(self._set_current)
        row.addWidget(set_current)
        self.set_current_btn = set_current
        refresh = QPushButton("刷新")
        refresh.setObjectName("Ghost")
        refresh.clicked.connect(self.reload)
        row.addWidget(refresh)
        row.addStretch(1)
        bar.body().addLayout(row)
        layout.addWidget(bar)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["账号", "环境", "执行通道", "资金号", "连接", "状态", "账本"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.itemSelectionChanged.connect(self._show_detail)
        table_card = Card(
            "账号列表",
            "执行通道由账号决定：CTP=柜台直连，同花顺 GUI=桌面点击下单，模拟=内置撮合；"
            "新增账号、改连接前置用上方按钮，点一行查看连接详情。",
        )
        table_card.body().addWidget(self.table)
        layout.addWidget(table_card, 2)

        self.detail = Card("连接详情", "密码与认证码只显示是否已保存")
        self._detail_form: FormGrid | None = None
        layout.addWidget(self.detail, 1)
        layout.addStretch(1)

        scroll.setWidget(body)
        root.addWidget(scroll, 1)

    def on_show(self) -> None:
        self.reload()

    @wrap_slot
    def reload(self) -> None:
        registry = AccountRegistry.load(self.context.root_dir)
        self._accounts = list(registry.accounts) if registry is not None else []
        active = load_active_id(self.context.root_dir)
        active_row = -1
        self.table.setRowCount(len(self._accounts))
        for index, account in enumerate(self._accounts):
            profile = registry.profile(account.profile_id) if registry is not None else None
            values = [
                str(getattr(account, "display_name", "") or getattr(account, "account_id", "")),
                str(getattr(account, "environment", "")),
                self._channel_label(str(getattr(account, "channel", "") or "")),
                str(getattr(account, "investor_id", "") or "-"),
                str(getattr(profile, "label", "") or getattr(account, "profile_id", "") or "-"),
                str(getattr(account, "status", "")),
                str(getattr(account, "book_id", "") or getattr(account, "account_id", "")),
            ]
            for col, text in enumerate(values):
                self.table.setItem(index, col, QTableWidgetItem(text))
            if active and active in (account.account_id, account.book_id):
                active_row = index
        self._refresh_current_label(active)
        if self._accounts:
            # 和旧版一样停在上次「设为当前账号」的那一行，不要每次都跳回第一个。
            target_row = active_row if active_row >= 0 else 0
            self.table.selectRow(target_row)
            item = self.table.item(target_row, 0)
            if item is not None:
                self.table.scrollToItem(item)
        else:
            self._show_detail()

    def _refresh_current_label(self, active: str) -> None:
        account = next(
            (
                item
                for item in self._accounts
                if active and active in (item.account_id, item.book_id)
            ),
            None,
        )
        if account is None:
            self.current_label.setText("当前使用：还没选择账号，启动时按旧配置执行。")
            return
        env = "仿真" if account.environment == "sim" else "真实"
        channel = self._channel_label(str(account.channel or ""))
        book = account.book_id or account.account_id
        self.current_label.setText(
            f"当前使用：{account.display_name} · {env} · {channel} · 账本 {book}"
        )

    @wrap_slot
    def _set_current(self) -> None:
        account = self._selected_account()
        if account is None:
            warn(self, "没有选中账号", "先在列表里点一行，再点「设为当前账号」。")
            return
        from src.account.session import set_active_account
        from src.utils.config_loader import load_secrets

        try:
            session = set_active_account(
                self.context.root_dir, self.context.cfg, account.account_id, load_secrets()
            )
        except (KeyError, ValueError) as exc:
            error(self, "不能切换账号", str(exc))
            return
        self.context.emit_log(f"当前交易账号：{session.summary}")
        self.reload()

    @wrap_slot
    def _new_account(self) -> None:
        registry = AccountRegistry.load(self.context.root_dir)
        if registry is None:
            error(self, "没有账号注册表", "先在配置页保存一次配置，生成 config/accounts.yaml。")
            return
        dialog = NewAccountDialog(self, registry, self.context.cfg)
        if dialog.exec() != QDialog.Accepted or dialog.accepted_account is None:
            return
        account = dialog.accepted_account
        if self._save_registry(registry, "add", account.account_id, account.display_name):
            self._select_account(account.account_id)

    @wrap_slot
    def _edit_connection(self) -> None:
        account = self._selected_account()
        if account is None:
            warn(self, "没有选中账号", "先在列表里点一行，再点「编辑连接」。")
            return
        registry = AccountRegistry.load(self.context.root_dir)
        if registry is None:
            error(self, "没有账号注册表", "先在配置页保存一次配置，生成 config/accounts.yaml。")
            return
        if not account.profile_id:
            warn(self, "这个账号没有柜台连接", "同花顺 GUI / 模拟账号不需要连接档案。")
            return
        profile = registry.profile(account.profile_id)
        if profile is None:
            warn(self, "连接不存在", f"找不到连接档案 {account.profile_id}。")
            return
        shared = len(registry.accounts_for_connection(profile.profile_id))
        dialog = ConnectionDialog(
            self, profile, shared, investor_id=account.investor_id or "", account=account
        )
        if dialog.exec() != QDialog.Accepted:
            return
        # 资金号改了就同步到账号（CTP 连接用的 user_id 来自 account.investor_id）
        new_investor = dialog.investor_id
        changes: dict[str, Any] = {}
        if new_investor != account.investor_id:
            changes["investor_id"] = new_investor
        if dialog.password_ref and dialog.password_ref != account.password_ref:
            changes["password_ref"] = dialog.password_ref
        if changes:
            registry.update_account(account.account_id, **changes)
            logger.info("账号 {} 已更新: {}", account.account_id, ", ".join(changes.keys()))
        self._save_registry(registry, "connection_update", account.account_id, profile.profile_id)

    def _save_registry(
        self, registry: AccountRegistry, action: str, account_id: str, detail: str
    ) -> bool:
        try:
            registry.save(self.context.root_dir)
        except OSError as exc:
            error(self, "保存失败", f"账号注册表写不进去：\n{exc}")
            return False
        record_audit(self.context.root_dir, action, account_id=account_id, detail=detail)
        try:
            from src.utils.config_loader import load_secrets

            registry.materialize(self.context.cfg, load_secrets())
        except Exception as exc:  # noqa: BLE001 - 注册表已落盘，内存物化失败只提示
            self.context.emit_log(f"账号注册表物化失败：{exc}")
        try:
            from src.account.sqlite_migrate import sync_projection

            paths = getattr(self.context, "paths", None)
            db_path = paths.trading_db if paths is not None else WorkspacePaths.from_root(self.context.root_dir).trading_db
            sync_projection(self.context.root_dir, db_path)
        except Exception:  # noqa: BLE001 - 投影失败不影响账号与交易
            pass
        self.context.emit_log(f"账号注册表已更新：{action} {account_id}", CHANNEL_ACTION)
        self.reload()
        return True

    def _select_account(self, account_id: str) -> None:
        for index, account in enumerate(self._accounts):
            if account.account_id == account_id:
                self.table.selectRow(index)
                item = self.table.item(index, 0)
                if item is not None:
                    self.table.scrollToItem(item)
                return

    def _selected_account(self):
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return None
        index = rows[0].row()
        if 0 <= index < len(self._accounts):
            return self._accounts[index]
        return None

    @wrap_slot
    def _show_detail(self) -> None:
        if self._detail_form is not None:
            self._detail_form.setParent(None)
            self._detail_form.deleteLater()
            self._detail_form = None
        account = self._selected_account()
        if account is None:
            note = QLabel("没有可显示的账号。点上方「新增账号」建一个，或先在配置页保存一次生成注册表。")
            note.setWordWrap(True)
            self.detail.body().addWidget(note)
            return
        self._detail_form = FormGrid()
        self.detail.body().addWidget(self._detail_form)
        registry = AccountRegistry.load(self.context.root_dir)
        profile = registry.profile(account.profile_id) if registry is not None else None
        rows = [
            ("账号 ID", str(account.account_id)),
            ("显示名", str(account.display_name or "-")),
            ("环境", "仿真" if str(account.environment) == "sim" else "真实"),
            ("执行通道", self._channel_label(str(account.channel or ""))),
            ("资金号", str(account.investor_id or "-")),
            ("状态", "启用" if str(account.status) == "enabled" else "停用"),
            ("备注", str(account.notes or "-")),
        ]
        if profile is not None:
            rows.extend(
                [
                    ("期货公司", str(profile.broker or profile.label or "-")),
                    ("交易前置", " / ".join(profile.td_fronts) or "-"),
                    ("行情前置", " / ".join(profile.md_fronts) or "-"),
                    ("BrokerID", str(profile.broker_id or "-")),
                    ("AppID", str(profile.app_id or "-")),
                    ("密码", "已保存" if profile.password_ref or profile.password_env else "未保存"),
                    (
                        "认证码",
                        "已保存" if profile.auth_code_ref or profile.auth_code_env else "不需要/未保存",
                    ),
                ]
            )
        for label, value in rows:
            text = QLabel(value)
            text.setWordWrap(True)
            self._detail_form.add(label, text)

    @staticmethod
    def _channel_label(channel: str) -> str:
        text = str(channel or "").strip().lower()
        return {"ctp": "CTP", "gui": "同花顺 GUI", "sim": "模拟"}.get(text, text.upper() or "-")


