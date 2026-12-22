"""运行页：启停常驻、暂停发单与运行状态卡。

单次扫描（旧版「试跑一轮」）已移到左侧「测试工具 → 试跑一轮信号」。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6.QtCore import QDateTime, QEvent, QSize, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from src.data.quote_check import source_label
from src.qt_ui.context import AppContext
from src.qt_ui.theme import tokens
from src.qt_ui.widgets.card import Card
from src.qt_ui.widgets.dialogs import confirm, error, warn, wrap_slot
from src.strategy.factory import ENGINE_LABELS, engine_label
from src.qt_ui.widgets.app_common import format_exec_card

LOG_MAX_BLOCKS = 4000
LOG_HINT_HEIGHT = 180
# 策略引擎卡默认只露出两条腿。再多就在这张卡里滚动，不把下面的卡挤出屏幕。
ENGINE_LEGS_MAX_VISIBLE = 2
# 运行提示最多大约四行。再多就在这张卡里滚动，不把整页撑出滚动条。
NOTICE_MAX_HEIGHT = 88


class LogView(QPlainTextEdit):
    """运行日志框：默认 sizeHint 高近 200，单独就会把运行页撑出滚动条。"""

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        base = super().sizeHint()
        return QSize(base.width(), LOG_HINT_HEIGHT)


STATUS_CARDS: tuple[tuple[str, str], ...] = (
    ("run", "运行状态"),
    ("channel", "执行通道"),
    ("engine", "策略引擎"),
    ("account", "当前账户"),
    ("risk", "风控管理"),
    ("positions", "程序持仓"),
)

TIMEFRAME_LABELS: dict[str, str] = {
    "1m": "1分",
    "3m": "3分",
    "5m": "5分",
    "15m": "15分",
    "30m": "30分",
    "60m": "60分",
    "1h": "60分",
    "2h": "120分",
    "4h": "240分",
    "1d": "日线",
    "d": "日线",
    "day": "日线",
}


class RunPage(QWidget):
    """运行控制台；后台线程只通过 QtBridge 回主线程。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._cards: dict[str, tuple[QLabel, QLabel]] = {}
        self._login_fired: set[str] = set()
        self._build_ui()
        self.context.bridge.log_line.connect(self._append_log)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.setInterval(1000)

    # ---------- 界面 ----------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ── 只读预览模式横幅（60.22.11）──────────────────────────
        try:
            from src.utils.view_only import enabled as view_only_enabled
        except Exception:  # noqa: BLE001
            def view_only_enabled():
                return False
        if view_only_enabled():
            banner = QFrame()
            banner.setObjectName("ViewOnlyBanner")
            banner.setStyleSheet(
                "QFrame { background: #FFB020; border-bottom: 2px solid #FF8800; }"
                "QLabel { color: #2A1800; font-weight: 600; padding: 8px 22px; }"
            )
            banner_layout = QHBoxLayout(banner)
            banner_layout.setContentsMargins(0, 0, 0, 0)
            banner_label = QLabel(
                "⚠ 当前是【只读预览模式】—— 启动常驻已禁用，"
                "不会连接柜台、不会下单。需要实盘/仿真运行时请关闭当前窗口，"
                "去掉启动参数 --view-only 后重新打开。"
            )
            banner_label.setWordWrap(True)
            banner_layout.addWidget(banner_label, 1)
            outer.addWidget(banner)

        content = QWidget()
        # 6 列：首行三张卡各占 2 列；下方左列（状态卡 + 运行提示）占 2 列，
        # 运行日志占右侧 4 列并填满剩下的高度。列宽用 6 列切分是为了让左列
        # 和首行的卡严格同宽，不会差几像素。
        root = QGridLayout(content)
        root.setContentsMargins(22, 14, 22, 14)
        root.setHorizontalSpacing(10)
        root.setVerticalSpacing(10)
        for col in range(6):
            root.setColumnStretch(col, 1)
        # 首行按卡片自然高度，多出来的高度全给下面一行（日志去掉空缺）。
        root.setRowStretch(1, 1)

        cards = self._build_status_cards()
        self.notice_card = self._build_notice_card()

        root.addWidget(self._build_controls(), 0, 0, 1, 2)
        root.addWidget(cards["run"], 0, 2, 1, 2)
        root.addWidget(cards["channel"], 0, 4, 1, 2)

        left = QVBoxLayout()
        left.setSpacing(10)
        for key in ("engine", "account", "risk", "positions"):
            left.addWidget(cards[key])
        left.addWidget(self.notice_card)
        left.addStretch(1)
        root.addLayout(left, 1, 0, 1, 2)
        root.addWidget(self._build_log_card(), 1, 2, 1, 4)

        # 窗口不够高时滚动，而不是把状态卡压扁。
        # 页面里有自动换行标签，QBoxLayout 走 heightForWidth 分配，空间不足时会
        # 按 sizeHint 等比压缩、无视最小高度，策略腿文字就被裁成半截。
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(content)
        outer.addWidget(scroll)

    def _build_controls(self) -> Card:
        card = Card("运行控制", "常驻扫描在后台线程，界面不阻塞")
        row = QHBoxLayout()
        row.setSpacing(8)
        self.toggle_btn = QPushButton("启动常驻")
        self.toggle_btn.setObjectName("Primary")

        # ── 只读预览模式：启动按钮禁用（60.22.11）──────────────────
        try:
            from src.utils.view_only import enabled as view_only_enabled
        except Exception:  # noqa: BLE001
            def view_only_enabled():
                return False
        if view_only_enabled():
            self.toggle_btn.setEnabled(False)
            self.toggle_btn.setToolTip(
                "当前是只读预览模式（--view-only），启动常驻已禁用。"
                "去掉启动参数 --view-only 后重新打开即可启动。"
            )
        self.toggle_btn.clicked.connect(self._on_toggle)
        row.addWidget(self.toggle_btn)

        # 旧版「暂停报单」：只停开新仓，扫描和止损/清仓照常；放在启动按钮旁边。
        self.pause_btn = QPushButton("暂停报单")
        self.pause_btn.setObjectName("Ghost")
        self.pause_btn.setToolTip("扫描继续，只停开新仓；止损和收盘清仓仍会发")
        self.pause_btn.setEnabled(False)
        self.pause_btn.clicked.connect(self._on_pause_orders)
        row.addWidget(self.pause_btn)

        # 人工核对持仓 / 解除熔断：需要人工恢复的熔断出现时自动显示。
        self.review_btn = QPushButton("核对持仓")
        self.review_btn.setObjectName("Ghost")
        self.review_btn.setToolTip(
            "运行中出现发单未知/遗留委托/风控同步失败等熔断时可用；"
            "请先到交易终端核对柜台持仓与程序台账一致再点"
        )
        self.review_btn.setVisible(False)
        self.review_btn.clicked.connect(self._on_review_positions_clicked)
        row.addWidget(self.review_btn)
        row.addStretch(1)
        card.body().addLayout(row)

        # 卡片只占一列宽（约 1/3 页宽），勾选框和说明竖排，横向放会挤成一条窄条。
        self.dry_run_check = QCheckBox("模拟模式 dry_run（只算不下单）")
        self.dry_run_check.setChecked(bool(self.context.cfg.get("dry_run", True)))
        self.dry_run_check.setToolTip("勾选：不连柜台、不发真单；取消：实盘会真发单")
        self.dry_run_check.setStyleSheet("font-weight: 600;")
        self.dry_run_check.toggled.connect(self._on_dry_run_toggled)
        card.body().addWidget(self.dry_run_check)
        self.dry_run_hint = QLabel("")
        self.dry_run_hint.setWordWrap(True)
        card.body().addWidget(self.dry_run_hint)
        return card

    def _build_status_cards(self) -> dict[str, Card]:
        """按 STATUS_CARDS 建卡，摆放位置由 _build_ui 决定。"""
        cards: dict[str, Card] = {}
        for key, title in STATUS_CARDS:
            card = Card(title)
            if key == "positions":
                # 与柜台持仓对照：启动认账本、运行认柜台。见持仓权威状态机文档。
                card.setToolTip(
                    "程序持仓=策略内存（或上次保存的 bot_state）。\n"
                    "启动时按信号账校准；挂机后以柜台查询为准修内存。\n"
                    "对照账户分析「柜台持仓」页；细则见 docs/系统评估升级/持仓权威状态机.md"
                )
            value = QLabel("-")
            value.setObjectName("MetricValue")
            detail = QLabel("")
            detail.setObjectName("CardNote")
            detail.setWordWrap(True)
            if key == "engine":
                # 「N 条腿」固定贴在标题右侧。常驻提示在条数右边，出现或消失都不把条数顶走。
                # 卡片自带的空说明带着拉伸，会把条数挤到空白区中间，先拿掉。
                value.setStyleSheet(f"font-size: 9pt; color: {tokens.TEXT_MUTED};")
                value.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
                value.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
                # 标题默认会把多余宽度吃掉，条数就被顶到右边；改成按文字宽度，位置才固定。
                card.title_label.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
                card.header.removeWidget(card.note_label)
                card.note_label.hide()
                card.header.addWidget(value, 0, Qt.AlignVCenter)
                detail.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
                detail.setMinimumWidth(0)
                detail.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
                # 这句提示一直占着条数右边的位置。没有内容时是空白，条数不会左右跳。
                card.header.addWidget(detail, 1, Qt.AlignVCenter)
                self.engine_legs_box = QWidget()
                self.engine_legs_layout = QVBoxLayout(self.engine_legs_box)
                self.engine_legs_layout.setContentsMargins(0, 0, 0, 0)
                self.engine_legs_layout.setSpacing(2)
                self._engine_leg_labels: list[QLabel] = []
                self._engine_signature: Any = None
                self.engine_legs_scroll = QScrollArea()
                self.engine_legs_scroll.setWidgetResizable(True)
                self.engine_legs_scroll.setFrameShape(QFrame.NoFrame)
                self.engine_legs_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
                self.engine_legs_scroll.setWidget(self.engine_legs_box)
                self._engine_legs_fit_width = -1
                self.engine_legs_scroll.installEventFilter(self)
                card.body().addWidget(self.engine_legs_scroll)
            else:
                value.setStyleSheet("font-size: 14pt;")
                card.body().addWidget(value)
                if key == "channel":
                    # 数据源健康与 CTP 主状态同级，沿用同一个 MetricValue 字体。
                    self.channel_data_label = QLabel("")
                    self.channel_data_label.setObjectName("MetricValue")
                    self.channel_data_label.setWordWrap(True)
                    self.channel_data_label.setStyleSheet(
                        f"font-size: 14pt; color: {tokens.TEXT_MUTED};"
                    )
                    card.body().addWidget(self.channel_data_label)
            if key != "engine":
                card.body().addWidget(detail)
            if key == "risk":
                # 小字少一行时要把标签高度收回来，否则卡片仍按三行留白。
                self._risk_card = card
                self._risk_detail_fit_width = -1
                card.installEventFilter(self)
            card.body().addStretch(1)
            self._cards[key] = (value, detail)
            cards[key] = card
        return cards

    def _build_notice_card(self) -> Card:
        card = Card("运行提示", "交割日平时灰色，临近或已进交割月变黄")
        self.notice_label = QLabel("")
        self.notice_label.setTextFormat(Qt.RichText)
        self.notice_label.setWordWrap(True)
        self.notice_label.setAlignment(Qt.AlignTop)
        self.notice_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        host = QWidget()
        host_layout = QVBoxLayout(host)
        host_layout.setContentsMargins(0, 0, 0, 0)
        host_layout.addWidget(self.notice_label)
        self.notice_scroll = QScrollArea()
        self.notice_scroll.setWidgetResizable(True)
        self.notice_scroll.setFrameShape(QFrame.NoFrame)
        self.notice_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.notice_scroll.setWidget(host)
        self._notice_fit_width = -1
        self.notice_scroll.installEventFilter(self)
        card.body().addWidget(self.notice_scroll)
        card.hide()
        return card

    def _build_log_card(self) -> Card:
        card = Card(
            "运行日志",
            "扫描解说在结论/K线变化时播报；完整每轮见 logs/run_日期.log",
        )
        self.log_view = LogView()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(LOG_MAX_BLOCKS)
        self.log_view.setPlaceholderText("启动后这里显示后台日志")
        clear = QPushButton("清空")
        clear.setObjectName("Ghost")
        clear.clicked.connect(self.log_view.clear)
        card.add_header_widget(clear)
        card.body().addWidget(self.log_view, 1)
        return card

    # ---------- 数据 ----------
    def on_show(self) -> None:
        # 切回本页立刻刷一次；真正启停计时器交给 showEvent/hideEvent，
        # 避免只走了 hide、没再走 navigate/on_show 时状态卡永久冻住。
        self.refresh()
        self._ensure_timer_running()

    def showEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self._ensure_timer_running()

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        self._timer.stop()
        super().hideEvent(event)

    def _ensure_timer_running(self) -> None:
        """本页可见时保证 1 秒刷新在转；主窗口也会巡检补启。"""
        if self.isVisible() and not self._timer.isActive():
            self._timer.start()

    @wrap_slot
    def refresh(self) -> None:
        cfg = self.context.cfg or {}
        running = self.context.running
        status = self._status(running)

        self._refresh_controls(cfg, running)
        self._refresh_run_card(status, running)
        self._refresh_channel_card(cfg, status, running)
        self._refresh_engine_card(cfg, status, running)
        self._refresh_account_card()
        self._refresh_risk_card(cfg, status, running)
        self._refresh_notices(status, running)
        self._refresh_positions_card()

    def _status(self, running: bool) -> dict[str, Any]:
        if not running or self.context.worker.bot is None:
            return {}
        try:
            return dict(self.context.worker.status_snapshot())
        except Exception as exc:  # noqa: BLE001 - 运行中快照偶发失败不打断界面
            from loguru import logger

            logger.warning("运行状态快照失败（界面暂用空状态）: {}", exc)
            return {}

    def _refresh_controls(self, cfg: dict[str, Any], running: bool) -> None:
        text = "停止常驻" if running else "启动常驻"
        if self.toggle_btn.text() != text:
            self.toggle_btn.setText(text)
        name = "Danger" if running else "Primary"
        if self.toggle_btn.objectName() != name:
            self.toggle_btn.setObjectName(name)
            self._repolish(self.toggle_btn)

        # 暂停报单仿旧版三态：待命灰色禁用，运行红色，已暂停强调色「恢复报单」。
        paused = running and self.context.worker.orders_paused()
        self.pause_btn.setEnabled(running)
        if not running:
            name, pause_text = "Ghost", "暂停报单"
        elif paused:
            name, pause_text = "Primary", "恢复报单"
        else:
            name, pause_text = "Danger", "暂停报单"
        if self.pause_btn.text() != pause_text:
            self.pause_btn.setText(pause_text)
        if self.pause_btn.objectName() != name:
            self.pause_btn.setObjectName(name)
            self._repolish(self.pause_btn)
        self.pause_btn.setToolTip(
            "扫描继续，只停开新仓；止损和收盘清仓仍会发" if not paused else "恢复开新仓"
        )

        self.dry_run_check.setEnabled(not running)
        if not running:
            value = bool(cfg.get("dry_run", True))
            if self.dry_run_check.isChecked() != value:
                self.dry_run_check.blockSignals(True)
                self.dry_run_check.setChecked(value)
                self.dry_run_check.blockSignals(False)
        if running:
            mode = "模拟" if bool(cfg.get("dry_run", True)) else "实盘"
            self.dry_run_hint.setText(f"运行中：本次按{mode}运行；停止后才能切换")
            self.dry_run_hint.setStyleSheet(f"color: {tokens.TEXT_MUTED};")
        elif self.dry_run_check.isChecked():
            self.dry_run_hint.setText("当前模拟：不连柜台、不发真单")
            self.dry_run_hint.setStyleSheet(f"color: {tokens.ACCENT};")
        else:
            self.dry_run_hint.setText("当前实盘：会连接柜台并真发单，请确认账户与资金")
            self.dry_run_hint.setStyleSheet(f"color: {tokens.ACCENT};")

    def _refresh_run_card(self, status: dict[str, Any], running: bool) -> None:
        value, detail = self._cards["run"]
        value.setText("运行中" if running else "待命")
        self._set_value_color(value, tokens.OK if running else tokens.TEXT_MUTED)
        now = QDateTime.currentDateTime().toString("yyyy-MM-dd HH:mm:ss")
        if not running:
            detail.setText(f"尚未启动 · {now}")
            return
        # 用 last_scan_at 算 age：heartbeat_at 和 last_scan_at 现在是同一个值（scan_once 进入时写），
        # 但语义上"扫描 X 秒前"更清楚——既展示扫描间隔，又表明程序没卡死。
        scan_stamp = str(status.get("last_scan_at") or status.get("heartbeat_at") or "")
        age = self._heartbeat_age(scan_stamp)
        last_scan = scan_stamp.replace("T", " ")[:19] if scan_stamp else ""
        parts = [f"扫描 {age} 秒前" if age is not None else "扫描 -", now]
        if last_scan:
            parts.append(f"最近扫描 {last_scan}")
        detail.setText(" · ".join(parts))

    def _refresh_channel_card(self, cfg: dict[str, Any], status: dict[str, Any], running: bool) -> None:
        value, detail = self._cards["channel"]
        executor = str((cfg.get("trade") or {}).get("executor") or "sim")
        # 当日盈亏只在风控管理卡展示；执行通道只回答通道/连接问题。
        text = format_exec_card(
            executor,
            running=running,
            dry_run=bool(status.get("dry_run", cfg.get("dry_run", True))),
            ctp_ready=bool(status.get("ctp_ready")),
            ctp_user=str(status.get("ctp_user") or ""),
            ctp_kind=str(status.get("ctp_kind") or ""),
            ctp_error=str(status.get("ctp_error") or ""),
        )
        lines = [item.strip() for item in text.splitlines() if item.strip()]
        headline = lines[0] if lines else "-"
        value.setText(headline)
        # 未挂机时通道和行情源都是待命，统一用弱化色，和真正有状态的数据区分开。
        self._set_value_color(
            value, tokens.TEXT_MUTED if not running else self._channel_color(headline)
        )
        # 已连接时柜台账号由「当前账户」卡负责，这里不再重复；错误/连接中仍保留说明。
        detail.setText("" if "已连接" in headline else " · ".join(lines[1:]))

        # 行情源只认 market_health，不用「最近扫描」等旁路信号冒充连接正常。
        data_text, data_color, data_tip = self._data_health(cfg, status, running)
        self.channel_data_label.setText(data_text)
        self.channel_data_label.setStyleSheet(f"font-size: 14pt; color: {data_color};")
        self.channel_data_label.setToolTip(data_tip)

    def _data_health(
        self, cfg: dict[str, Any], status: dict[str, Any], running: bool
    ) -> tuple[str, str, str]:
        """把逐品种的 market_health 收成一条数据源状态：正常/延迟/异常/待命。"""
        label = source_label((cfg.get("data") or {}).get("source")) or "未知"
        prefix = f"行情数据源 {label}"
        if not running:
            return f"{prefix} 待命", tokens.TEXT_MUTED, "启动常驻后检测行情连接"
        rows = [
            row
            for row in (status.get("market_health") or {}).values()
            if isinstance(row, dict) and row
        ]
        if not rows:
            return f"{prefix} 检测中", tokens.TEXT_SECONDARY, "首轮扫描后显示行情状态"
        # 只有明确标成 error 才算异常；status=ok 时 error 空串不能误判。
        errors = [
            row
            for row in rows
            if str(row.get("status") or "").strip().lower() == "error"
            or (
                str(row.get("error") or "").strip()
                and str(row.get("status") or "").strip().lower()
                not in {"ok", "slow", "cache", "stale", "fallback"}
            )
        ]
        if errors:
            first = errors[0]
            reason = str(
                first.get("error") or first.get("issue") or "拉取失败"
            ).strip()
            return f"{prefix} 异常", tokens.DANGER, reason
        stale = [
            row
            for row in rows
            if str(row.get("status")) == "stale" or row.get("stale")
        ]
        if stale:
            ages = [
                float(row.get("signal_bar_age_minutes"))
                for row in stale
                if row.get("signal_bar_age_minutes") is not None
            ]
            detail = f"最新 K 线已 {max(ages):.1f} 分钟未更新" if ages else "行情延迟"
            return f"{prefix} 延迟", tokens.WARN, detail
        fallback = [
            row
            for row in rows
            if str(row.get("status")) == "fallback" or row.get("fallback_from")
        ]
        if fallback:
            reason = str(fallback[0].get("fallback_reason") or "已切换备用源").strip()
            return f"{prefix} 回退", tokens.WARN, reason
        slow = [row for row in rows if str(row.get("status")) in {"slow", "cache"}]
        if slow:
            reason = str(slow[0].get("issue") or slow[0].get("status") or "偏慢").strip()
            return f"{prefix} 偏慢", tokens.WARN, reason
        if any(row.get("synthetic") for row in rows):
            return f"{prefix} 假数据", tokens.WARN, "当前为演示/合成行情"
        last = rows[0]
        bar_time = str(last.get("signal_bar_time") or last.get("latest_bar_time") or "-")
        download = last.get("download_ms")
        detail = f"最新 K 线 {bar_time}"
        if download is not None:
            detail += f" · 下载 {float(download):.0f}ms"
        return f"{prefix} 正常", tokens.OK, detail

    def _refresh_engine_card(
        self,
        cfg: dict[str, Any],
        status: dict[str, Any],
        running: bool = False,
    ) -> None:
        value, detail = self._cards["engine"]
        legs = self._legs(cfg, status)
        rows: list[tuple[str, str, str]] = []
        configured = {
            str(item.get("symbol") or "").strip().lower(): item
            for item in ((cfg.get("strategy") or {}).get("legs") or [])
            if isinstance(item, dict) and str(item.get("symbol") or "").strip()
        }
        for leg in legs:
            symbol = str(leg.get("symbol") or "-")
            # 勾选以策略腿页为准。常驻快照里的腿没有「启用」这一项。
            current = configured.get(symbol.strip().lower()) or leg
            engine = str(current.get("engine") or leg.get("engine") or "")
            timeframe = str(current.get("timeframe") or leg.get("timeframe") or "")
            trail = str(
                current.get("trail_timeframe")
                or leg.get("trail_timeframe")
                or timeframe
            )
            text = (
                f"{symbol} · {self._engine_label(engine)} · "
                f"信号 {self._timeframe_label(timeframe) or '-'} · "
                f"止损 {self._timeframe_label(trail) or '-'}"
            )
            color, tip = self._engine_leg_color(current, status, running)
            rows.append((text, color, tip))
        headline = f"{len(legs)} 条腿"
        if self._legs_changed_after_start(cfg, status):
            hint = "常驻仍用启动时的策略腿；停止后重新启动才会用新配置"
        else:
            hint = ""
        signature = (headline, tuple((text, color) for text, color, _tip in rows), hint)
        if signature == self._engine_signature:
            return
        self._engine_signature = signature
        value.setText(headline)
        # 条数宽度按「99 条腿」留死，1 条和 12 条都不带动后面那句提示挪位置。
        value.ensurePolished()
        value.setFixedWidth(value.fontMetrics().horizontalAdvance("99 条腿") + 16)
        detail.setText(hint)
        detail.show()
        self._clear_engine_legs()
        if not rows:
            self._add_engine_leg("配置里还没有策略腿", muted=True)
        else:
            for text, color, tip in rows:
                self._add_engine_leg(text, color=color, tip=tip)
        self._fit_engine_legs_height()

    @staticmethod
    def _engine_leg_color(
        leg: dict[str, Any],
        status: dict[str, Any],
        running: bool,
    ) -> tuple[str, str]:
        """策略腿一行的颜色，和运行状态、执行通道用同一套绿/红。

        策略腿页勾了「启用」：绿色，和「运行中」「CTP 已连接」「行情正常」相同。
        启用之后这条腿自己出了故障（冻结，或它的行情明确报错）：红色。
        没勾启用：灰色。没启动时常驻还没有故障可报，只按勾选分绿和灰。
        旧配置没写启用时当成启用，避免以前的腿突然变成灰色。
        """
        from src.strategy.leg_config import leg_is_enabled

        if not leg_is_enabled(leg):
            return tokens.TEXT_MUTED, "未启用，不参与实盘扫描"
        if not running:
            return tokens.OK, "已启用"
        fault = RunPage._engine_leg_fault(str(leg.get("symbol") or ""), status)
        if fault:
            return tokens.DANGER, fault
        return tokens.OK, "已启用"

    @staticmethod
    def _engine_leg_fault(symbol: str, status: dict[str, Any]) -> str:
        """这条腿自己的故障说明。没有就返回空串，调用方保持绿色。

        只认两类：品种被冻结，或这块行情被标成错误。
        延迟、偏慢、备用源仍算能用，不把整行打成红色。
        """
        key = str(symbol or "").strip().lower()
        if not key:
            return ""
        frozen = {
            str(item).strip().lower()
            for item in (status.get("frozen_symbols") or [])
            if str(item).strip()
        }
        if key in frozen:
            return "已冻结，自动交易暂停"
        book = status.get("market_health") or {}
        if not isinstance(book, dict):
            return ""
        for name, row in book.items():
            if not isinstance(row, dict):
                continue
            head = str(name).split("|", 1)[0].strip().lower()
            marked = str(row.get("symbol") or "").strip().lower()
            if head != key and marked != key:
                continue
            state = str(row.get("status") or "").strip().lower()
            reason = str(row.get("error") or row.get("issue") or "").strip()
            hard_error = state == "error" or (
                bool(reason)
                and state not in {"ok", "slow", "cache", "stale", "fallback"}
            )
            if hard_error:
                return reason or "行情异常"
        return ""

    def _fit_engine_legs_height(self) -> None:
        """两条及以内按实际高度贴合；超过两条就停在两条的高度，其余在卡里滚动。"""
        if not self._engine_leg_labels:
            self.engine_legs_scroll.setFixedHeight(0)
            return
        spacing = self.engine_legs_layout.spacing()
        # 左列只有一卡宽：长策略名会折行，行高必须按滚动区实际宽度算，
        # 用固定 sizeHint 会把限高算成一行、把第二条腿裁掉。
        # resize 事件里 viewport 宽度还是旧值，只有滚动区自身宽度是新的；
        # 再预留纵向滚动条的宽度，宁可早折行也不让文字被横向裁掉。
        width = self.engine_legs_scroll.width() - 2 * self.engine_legs_scroll.frameWidth()
        if width > 0:
            width -= self.engine_legs_scroll.verticalScrollBar().sizeHint().width()
        heights = [
            label.heightForWidth(width) if width > 0 else label.sizeHint().height()
            for label in self._engine_leg_labels
        ]
        visible = heights[:ENGINE_LEGS_MAX_VISIBLE]
        content = sum(visible) + max(0, len(visible) - 1) * spacing
        self.engine_legs_scroll.setFixedHeight(max(int(content), 1))

    def eventFilter(self, watched: Any, event: Any) -> bool:  # noqa: N802 - Qt 命名
        # 刷新时滚动区还是默认宽度，算出的一行高度会在真正排版后被折行推翻，
        # 所以宽度一变就重算一次限高。改高度会再触发 resize，靠宽度比对止住。
        if watched is getattr(self, "engine_legs_scroll", None) and event.type() == QEvent.Resize:
            width = self.engine_legs_scroll.width()
            if width != self._engine_legs_fit_width:
                self._engine_legs_fit_width = width
                self._fit_engine_legs_height()
        if watched is getattr(self, "_risk_card", None) and event.type() == QEvent.Resize:
            self._fit_risk_detail_height()
        if watched is getattr(self, "notice_scroll", None) and event.type() == QEvent.Resize:
            width = self.notice_scroll.width()
            if width != self._notice_fit_width:
                self._notice_fit_width = width
                self._fit_notice_height()
        return super().eventFilter(watched, event)

    def _clear_engine_legs(self) -> None:
        while self.engine_legs_layout.count():
            item = self.engine_legs_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._engine_leg_labels = []

    def _add_engine_leg(
        self,
        text: str,
        *,
        muted: bool = False,
        color: str = "",
        tip: str = "",
    ) -> None:
        label = QLabel(text)
        label.setTextFormat(Qt.PlainText)
        label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        # 左列只有一卡宽，长策略名要折行而不是被横向裁掉。
        label.setWordWrap(True)
        if tip:
            label.setToolTip(tip)
        if muted:
            label.setObjectName("CardNote")
        else:
            # 启用绿、故障红、未启用灰，字号仍是原来的小字，避免把卡片撑高。
            paint = color or tokens.TEXT
            label.setStyleSheet(f"font-size: 10.5pt; color: {paint};")
        # 行高按样式解析后的字体算，否则会拿到全局 9pt 的高度、把卡内限高算小。
        label.ensurePolished()
        self.engine_legs_layout.addWidget(label)
        self._engine_leg_labels.append(label)

    def engine_legs_text(self) -> str:
        """测试和辅助脚本读取每条腿的展示文字。"""
        return "\n".join(label.text() for label in self._engine_leg_labels)

    def _refresh_account_card(self) -> None:
        """当前账号 / 连接 / 账本；只读，账号切换仍在「交易账号」页。"""
        value, detail = self._cards["account"]
        try:
            from src.account.session import resolve_session

            session = resolve_session(
                self.context.root_dir, self.context.clone_cfg(), apply=False
            )
        except Exception:  # noqa: BLE001 - 只是展示，读不到就退回旧账本
            session = None
        if session is not None:
            value.setText(session.display_name or session.account_id or "-")
            self._set_value_color(value, tokens.TEXT)
            env = "仿真 SIM" if session.environment == "sim" else "真实 LIVE"
            # 通道状态归「执行通道」，这里只留账户身份与账本。
            pieces = [env]
            if session.book_id:
                pieces.append(f"账本 {session.book_id}")
            detail.setText(" · ".join(pieces))
            return
        value.setText("-")
        self._set_value_color(value, tokens.TEXT)
        try:
            from src.domain.accounts import load_active_id, profile_of

            info = profile_of(load_active_id(self.context.root_dir), root=self.context.root_dir)
            label = str(info.get("label") or "").strip()
            value.setText(label or "旧账本")
            detail.setText("未绑定交易账号 · 按旧配置执行")
        except Exception:  # noqa: BLE001
            detail.setText("还没选择账号，启动时按旧配置执行")

    @staticmethod
    def _legs_changed_after_start(cfg: dict[str, Any], status: dict[str, Any]) -> bool:
        running_legs = status.get("legs") or []
        configured = [
            (str(item.get("symbol") or ""), str(item.get("timeframe") or ""))
            for item in ((cfg.get("strategy") or {}).get("legs") or [])
            if isinstance(item, dict)
        ]
        if not running_legs or not configured:
            return False
        running = [
            (str(item.get("symbol") or ""), str(item.get("timeframe") or ""))
            for item in running_legs
            if isinstance(item, dict)
        ]
        return running != configured

    @staticmethod
    def _engine_label(value: str) -> str:
        raw = str(value or "").strip()
        if not raw:
            return "-"
        try:
            return engine_label(raw, short=True)
        except Exception:  # noqa: BLE001 - 未知插件名原样显示
            return ENGINE_LABELS.get(raw, raw)

    def _refresh_risk_card(
        self, cfg: dict[str, Any], status: dict[str, Any], running: bool
    ) -> None:
        """当日盈亏占主位大字；资金配额与风控上限收进下方小字。"""
        value, detail = self._cards["risk"]
        risk = cfg.get("risk") or {}
        capital = float(risk.get("capital") or 0)
        # 实盘连上柜台后，算手数用的是柜台动态权益（常驻那份 cfg 和界面这份是两本），
        # 卡片跟运行时权益走，才不会出现「配置 40279.11 / 柜台 40275.12」两套数字。
        runtime_capital = float(status.get("capital") or 0) if running else 0.0
        if runtime_capital > 0:
            capital = runtime_capital
        by_ctp = running and self._account_funded_by_ctp()
        if by_ctp and runtime_capital > 0:
            # 旧版界面和常驻共用一份 cfg，柜台资金能直接同步到风控配置；Qt 版常驻
            # 用的是启动时的副本，这里把柜台权益写回界面这份，风控页才不会两套数字。
            self._sync_runtime_capital(runtime_capital)
        limits = self.context.risk_limits()
        loss_limit = float(limits.max_daily_loss or 0)
        risk_pct = risk.get("risk_per_trade_pct")
        margin_pct = risk.get("margin_usage_pct")
        max_orders = int(float(limits.max_orders_per_day or 0))

        if running and status.get("daily_pnl") is not None:
            pnl = float(status.get("daily_pnl") or 0)
            # 口径跟账本：CTP 账是柜台动态权益（含浮盈），其余账是当日已实现累计。
            # 两种口径都是「当天累计」，标签统一写今日累计盈亏，细节差异放悬浮说明。
            label = "今日累计盈亏"
            value.setText(f"{label} {pnl:+,.0f}")
            value.setToolTip(
                "当日累计：柜台动态权益 − 昨结 − 入金 + 出金，含浮盈与手续费"
                if by_ctp
                else "当日累计：今天已平仓盈亏之和（含手续费），不是单笔"
            )
            # 国内交易习惯：盈利红、亏损绿；与多空方向一致，故障色仍用 DANGER。
            tone = (
                tokens.PNL_PROFIT
                if pnl > 0
                else (tokens.PNL_LOSS if pnl < 0 else tokens.TEXT)
            )
            self._set_value_color(value, tone)
        elif running:
            value.setText("今日盈亏 -")
            self._set_value_color(value, tokens.TEXT_MUTED)
        else:
            value.setText("待命")
            # 未挂机的待命统一弱化，和其它卡片的待命状态保持一致。
            self._set_value_color(value, tokens.TEXT_MUTED)

        lines: list[str] = []
        if running and status.get("halted"):
            reason = str(status.get("halt_reason") or "").strip() or "达到风控上限"
            lines.append(f"已熔断：{reason}")
        detail.setToolTip(
            "实盘按柜台动态权益（资金同步柜台），不是配置页的初始本金"
            if runtime_capital > 0
            else ""
        )
        # 资金和单日亏损同一行，单笔风险那一组单独一行。少一行，卡片就矮一行。
        loss_text = (
            f"单日最大亏损 {loss_limit:,.0f}" if loss_limit > 0 else "单日最大亏损 不限"
        )
        lines.append(f"资金 {self._money_short(capital)} · {loss_text}")

        parts: list[str] = []
        if risk_pct is not None:
            parts.append(f"单笔风险 {float(risk_pct):g}%")
        if margin_pct is not None:
            parts.append(f"保证金 {float(margin_pct):g}%")
        if max_orders > 0:
            parts.append(f"每日 ≤{max_orders} 单")
        if parts:
            lines.append(" · ".join(parts))

        custom_legs = sum(
            1
            for leg in ((cfg.get("strategy") or {}).get("legs") or [])
            if isinstance(leg, dict) and ((leg.get("modules") or {}).get("risk"))
        )
        if custom_legs:
            lines.append(f"另有 {custom_legs} 条腿使用专属手数/风控")
        frozen = [str(item) for item in (status.get("frozen_symbols") or []) if str(item)]
        if running and frozen:
            shown = "、".join(frozen[:3]) + ("…" if len(frozen) > 3 else "")
            lines.append(f"冻结品种 {shown}")
        detail.setText("\n".join(lines))
        self._risk_detail_fit_width = -1
        self._fit_risk_detail_height()

    def _fit_risk_detail_height(self) -> None:
        """按小字实际行数定高。两行就两行高，卡片不再留出第三行的空白。"""
        if getattr(self, "_risk_detail_fitting", False):
            return
        detail = self._cards["risk"][1]
        width = detail.width()
        if width <= 0:
            card = getattr(self, "_risk_card", None)
            if card is not None and card.width() > 0:
                margins = card.contentsMargins()
                width = card.width() - margins.left() - margins.right()
        if width <= 0 or width == self._risk_detail_fit_width:
            return
        self._risk_detail_fitting = True
        try:
            # 上次锁过高度的话，heightForWidth 会一直报旧行数，卡片只能变高不能变矮。
            detail.setMinimumHeight(0)
            detail.setMaximumHeight(16777215)
            height = detail.heightForWidth(width)
            if height <= 0:
                height = detail.sizeHint().height()
            height = max(int(height), 1)
            self._risk_detail_fit_width = width
            if detail.height() != height:
                detail.setFixedHeight(height)
        finally:
            self._risk_detail_fitting = False

    def _sync_runtime_capital(self, capital: float) -> None:
        """把柜台动态权益写回界面这份配置，风控页与实际算手数用同一个数。"""
        risk = self.context.cfg.setdefault("risk", {})
        if abs(float(risk.get("capital") or 0) - capital) >= 0.01:
            risk["capital"] = round(capital, 2)

    def _account_funded_by_ctp(self) -> bool:
        """当前账本是否以柜台资金为准；决定当日盈亏叫「动态」还是「累计」。"""
        try:
            from src.account.workspace import is_ctp_book, load_active_id

            return is_ctp_book(
                load_active_id(self.context.root_dir), root=self.context.root_dir
            )
        except Exception:  # noqa: BLE001 - 读不到账本时按已实现累计处理
            return False

    @staticmethod
    def _money_short(value: float) -> str:
        # 10 万以下直接给实际金额；上了规模才用万/亿，避免「4.0 万」看不出零头。
        if value >= 1e8:
            return f"{value / 1e8:.2f} 亿"
        if value >= 1e5:
            return f"{value / 1e4:.1f} 万"
        return f"{value:,.2f} 元"

    # 需要人工核对持仓后才能解除的熔断种类，和后端 order_state._MANUAL_RECOVER_HALT_KINDS 同步。
    _MANUAL_RECOVER_HALT_KINDS = frozenset(
        {"pending_intent", "order_dispatch_unknown", "risk_sync_failed", "risk_state_migration_conflict"}
    )

    def _add_delivery_lines(self, add) -> None:
        """每条启用的腿写交割月和最晚换月日。临近或已进交割月时用黄字。"""
        from src.risk.delivery import live_hint
        from src.strategy.leg_config import live_legs

        for leg in live_legs(self.context.cfg or {}):
            symbol = str(leg.get("symbol") or "").strip()
            if not symbol:
                continue
            try:
                text, warn = live_hint(symbol)
            except Exception:  # noqa: BLE001 - 认不出合约不能把整张提示卡刷掉
                continue
            if not text:
                continue
            add(text, tokens.WARN if warn else tokens.TEXT_MUTED)

    def _refresh_notices(self, status: dict[str, Any], running: bool) -> None:
        """交割日和运行中的异常收在一张卡里；一行都没有就整卡隐藏。"""
        from html import escape

        lines: list[tuple[str, str]] = []

        def add(text: str, color: str) -> None:
            text = str(text or "").strip()
            if text and all(text != item[0] for item in lines):
                lines.append((text, color))

        # 没启动也能看交割日，免得开常驻之后才发现这张合约快到期。
        self._add_delivery_lines(add)
        if not running:
            self.review_btn.setVisible(False)
        else:
            self._add_runtime_notices(status, add)

        if not lines:
            self.notice_card.hide()
            return
        self.notice_label.setText(
            "<br>".join(
                f'<span style="color:{color}">{escape(text)}</span>'
                for text, color in lines
            )
        )
        self.notice_label.setToolTip("\n".join(text for text, _color in lines))
        self._fit_notice_height()
        self.notice_card.show()

    def _fit_notice_height(self) -> None:
        """提示短就贴着文字；超过大约四行就停住，多出来的在这张卡里滚动。"""
        scroll = getattr(self, "notice_scroll", None)
        label = getattr(self, "notice_label", None)
        if scroll is None or label is None:
            return
        if not label.text():
            scroll.setFixedHeight(0)
            return
        width = scroll.width() - 2 * scroll.frameWidth()
        if width > 0:
            width -= scroll.verticalScrollBar().sizeHint().width()
        height = label.heightForWidth(width) if width > 0 else label.sizeHint().height()
        if height <= 0:
            height = label.sizeHint().height()
        scroll.setFixedHeight(min(max(int(height), 1), NOTICE_MAX_HEIGHT))

    def _add_runtime_notices(self, status: dict[str, Any], add) -> None:
        """常驻跑起来之后才有的熔断、对账、冻结。没启动时这些行不出现。"""
        if status.get("unprotected_resume"):
            add(
                "上次退出时仍有持仓/挂单：本轮先对账评估止损，恢复前不报单",
                tokens.DANGER,
            )

        halted = bool(status.get("halted"))
        halt_kind = str(status.get("halt_kind") or "").strip()
        halt_reason = str(status.get("halt_reason") or "").strip() or "达到风控上限"
        if halted:
            add(f"已熔断：{halt_reason}", tokens.DANGER)
            # 只有人工核对才能解除的熔断种类才显示按钮；daily_loss 等自动解除的不显示。
            self.review_btn.setVisible(halt_kind in self._MANUAL_RECOVER_HALT_KINDS)
        else:
            self.review_btn.setVisible(False)

        health = status.get("health") if isinstance(status.get("health"), dict) else {}
        if health.get("entry_blocked"):
            reason = str(health.get("message") or "").strip() or "见日志"
            add(f"策略健康检查拦下开仓：{reason}", tokens.WARN)

        reconcile = (
            status.get("reconcile") if isinstance(status.get("reconcile"), dict) else {}
        )
        if reconcile:
            if not reconcile.get("queried", True):
                add("柜台对账暂不可用：本轮不修复持仓", tokens.WARN)
            elif reconcile.get("ok") is False:
                diffs = [str(item) for item in (reconcile.get("diffs") or []) if str(item)]
                shown = "；".join(diffs[:2]) + ("…" if len(diffs) > 2 else "")
                add("柜台对账不一致：" + (shown or "见日志"), tokens.WARN)

        manual = [
            str(key) for key in (status.get("manual_holdings") or {}) if str(key)
        ]
        if manual:
            add(f"有 {len(manual)} 个手工持仓未被策略接管，自动交易已避开", tokens.WARN)

        frozen = [str(item) for item in (status.get("frozen_symbols") or []) if str(item)]
        if frozen:
            shown = "、".join(frozen[:3]) + ("…" if len(frozen) > 3 else "")
            add(f"冻结品种：{shown}", tokens.WARN)

        dynamic = str(status.get("dynamic") or "").strip()
        if dynamic and "正常" not in dynamic:
            add(dynamic, tokens.WARN)

        alert = status.get("last_alert") if isinstance(status.get("last_alert"), dict) else {}
        message = str(alert.get("message") or "").strip()
        if message:
            if alert.get("recovered"):
                add(f"（已恢复）{message}", tokens.TEXT_MUTED)
            else:
                color = tokens.DANGER if str(alert.get("level")) == "error" else tokens.WARN
                add(f"最近告警：{message}", color)

    def _refresh_positions_card(self) -> None:
        value, detail = self._cards["positions"]
        rows: list[dict[str, Any]] = []
        if self.context.running:
            try:
                snapshot = self.context.worker.positions_snapshot()
            except Exception:  # noqa: BLE001 - 快照失败只显示空仓
                snapshot = {}
            rows = [dict(item, symbol=key) for key, item in snapshot.items() if int(item.get("volume") or 0)]
        if not rows:
            value.setText("空仓")
            self._set_value_color(value, tokens.TEXT)
            detail.setText("程序账没有未平仓持仓")
            return
        value.setText(f"{len(rows)} 个合约")
        self._set_value_color(value, tokens.TEXT)
        detail.setText(self._position_detail(rows))

    @staticmethod
    def _position_detail(rows: list[dict[str, Any]]) -> str:
        """持仓行按方向着色：多单红、空单绿；空仓和汇总保持普通颜色。"""
        lines: list[str] = []
        for item in rows[:4]:
            side = "多" if str(item.get("side") or "").lower() in {"long", "buy", "多"} else "空"
            color = tokens.DANGER if side == "多" else tokens.OK
            text = (
                f"{item.get('symbol') or '-'}  {side} {int(item.get('volume') or 0)} 手  "
                f"均价 {float(item.get('entry_price') or 0):.2f}"
            )
            # 和旧版状态卡一样带上止损位，持仓时能一眼看到这条腿的止损在哪。
            try:
                stop_price = float(item.get("stop_price") or 0)
            except (TypeError, ValueError):
                stop_price = 0.0
            if stop_price > 0:
                text += f"  止损 {stop_price:.2f}"
            lines.append(f'<span style="color:{color}">{text}</span>')
        if len(rows) > 4:
            lines.append(f"… 另有 {len(rows) - 4} 个合约")
        return "<br>".join(lines)

    # ---------- 工具 ----------
    @staticmethod
    def _set_value_color(label: QLabel, color: str) -> None:
        label.setStyleSheet(f"font-size: 14pt; color: {color};")

    @staticmethod
    def _channel_color(headline: str) -> str:
        """通道正常绿灯，未连接/失败红灯，其余保持普通文字色。"""
        text = str(headline or "")
        if any(word in text for word in ("已连接", "已登录", "已就绪")):
            return tokens.OK
        if any(word in text for word in ("未连接", "未挂机", "失败", "错误", "断开")):
            return tokens.DANGER
        return tokens.TEXT

    @staticmethod
    def _repolish(widget: QWidget) -> None:
        widget.style().unpolish(widget)
        widget.style().polish(widget)

    @staticmethod
    def _heartbeat_age(value: Any) -> int | None:
        raw = str(value or "").strip()
        if not raw:
            return None
        try:
            moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
        now = datetime.now(moment.tzinfo) if moment.tzinfo else datetime.now()
        return max(0, int((now - moment).total_seconds()))

    @staticmethod
    def _timeframe_label(value: str) -> str:
        raw = str(value or "").strip().lower()
        if not raw:
            return ""
        if raw in TIMEFRAME_LABELS:
            return TIMEFRAME_LABELS[raw]
        if raw.isdigit():
            return "日线" if int(raw) >= 1440 else f"{int(raw)}分"
        return raw

    @staticmethod
    def _legs(cfg: dict[str, Any], status: dict[str, Any]) -> list[dict[str, Any]]:
        legs = status.get("legs") or []
        if legs:
            return [dict(item) for item in legs if isinstance(item, dict)]
        strategy = cfg.get("strategy") or {}
        raw = strategy.get("legs") or []
        if raw:
            return [dict(item) for item in raw if isinstance(item, dict)]
        return [
            {"symbol": symbol, "engine": strategy.get("engine"), "timeframe": strategy.get("timeframe")}
            for symbol in (strategy.get("symbols") or [])
            if str(symbol).strip()
        ]

    # ---------- 动作 ----------
    @wrap_slot
    def _on_dry_run_toggled(self, checked: bool) -> None:
        """运行页是模拟开关的唯一入口；改完立即写回配置，启动时再以开关为准。"""
        if self.context.running:
            return
        cfg = self.context.clone_cfg()
        cfg["dry_run"] = bool(checked)
        try:
            self.context.save(cfg)
        except Exception as exc:  # noqa: BLE001
            error(self, "保存模拟开关失败", str(exc))
            self.dry_run_check.blockSignals(True)
            self.dry_run_check.setChecked(not checked)
            self.dry_run_check.blockSignals(False)
            return
        self._append_log("已切换为模拟模式（不连柜台、不发真单）" if checked else "已关闭模拟模式（实盘会真发单）")
        self.refresh()

    @wrap_slot
    def _on_toggle(self) -> None:
        if self.context.running:
            self.stop()
        else:
            self.start()

    @wrap_slot
    def start(self, *, auto: bool = False) -> None:
        if self.context.running:
            return
        cfg = self.context.clone_cfg()
        cfg["dry_run"] = self.dry_run_check.isChecked()
        if not self._has_legs(cfg):
            self._notify(auto, "无法启动", "配置里至少需要一条策略腿。请先在交易配置页填写合约与策略。")
            return
        from src.strategy.leg_config import live_legs

        if not live_legs(cfg):
            self._notify(
                auto,
                "无法启动",
                "没有启用的策略腿。请到「策略腿」页勾选至少一条「启用」后再启动常驻。",
            )
            return
        # 旧版同样限制：交易台自己登着柜台时启动常驻，会是同一账号两条连接。
        block = self.context.desk_login_block_reason()
        if block:
            if auto:
                self._append_log("定时启动放弃：" + block)
                return
            if not confirm(
                self,
                "交易台还连着柜台",
                block + "\n\n要断开交易台那条连接再启动常驻吗？",
                ok_text="断开并启动",
                cancel_text="不启动",
            ):
                return
            reason = self.context.release_desk_session()
            if reason:
                self._append_log("没有启动：" + reason)
                return
            self._append_log("已断开交易台的登录，继续启动常驻。")
        if not self._preflight(cfg, auto=auto):
            return
        try:
            self.context.save(cfg)
        except Exception as exc:  # noqa: BLE001
            error(self, "保存配置失败", str(exc))
            return
        self.context.start_bot(cfg, on_stopped=lambda: self.context.post_to_main(self.refresh))
        self._append_log("已请求启动常驻扫描")
        self.refresh()

    def _notify(self, auto: bool, title: str, text: str, *, level: str = "warn") -> None:
        """定时启动不弹窗，只写运行日志。"""
        if auto:
            self._append_log(f"{title}：{text}")
            return
        if level == "error":
            error(self, title, text)
        else:
            warn(self, title, text)

    def _preflight(self, cfg: dict[str, Any], *, auto: bool = False) -> bool:
        """启动前只提示上线阶段与账本，不再拦截策略开仓。"""
        from src.trader.base import capabilities_for
        from src.trader.go_live import (
            STAGE_AUTO_LIVE,
            allows_strategy_orders,
            current_stage_from_cfg,
            load_state,
            strategy_order_block_reason,
            why_cannot_enter,
        )

        notes: list[str] = []
        reason = strategy_order_block_reason(cfg)
        if reason:
            notes.append(reason)
        stage = current_stage_from_cfg(cfg)
        if allows_strategy_orders(stage):
            blocked = why_cannot_enter(load_state(self.context.root_dir), stage)
            if blocked:
                notes.append("上线进度提示：" + blocked)

        executor = str(((cfg.get("trade") or {}).get("executor") or "sim")).strip() or "sim"
        if capabilities_for(executor).orders_via_broker:
            from src.account.ctp_sync import align_active_book_to_ctp, resident_book_guard

            aligned = align_active_book_to_ctp(self.context.root_dir, cfg, running=False)
            if aligned:
                self._append_log(aligned)
            book_block = resident_book_guard(self.context.root_dir, cfg)
            if book_block:
                notes.append(
                    "账户提示：" + book_block + "\n本次仍按当前配置启动，请自行核对。"
                )

        if notes:
            text = "\n\n".join(notes)
            if auto:
                self._append_log("启动提示：" + text.replace("\n\n", " "))
            else:
                warn(
                    self,
                    "启动前提示",
                    text + "\n\n以上只是上线流程提示，不会拦截本次启动。",
                )

        if bool(cfg.get("dry_run", True)):
            return True
        extra = ""
        if stage == STAGE_AUTO_LIVE:
            from src.trader.protective import overnight_unprotected_notice

            notice = overnight_unprotected_notice(live=True, dry_run=False)
            if notice:
                extra = "\n\n" + notice
        message = (
            "策略将用和交易台同一套接口，向真实资金账户报单。\n"
            "确认前置、资金账号都填对了吗？" + extra
        )
        if auto:
            self._append_log("定时启动：真实资金自动下单。")
            return True
        return confirm(
            self,
            "真实下单确认",
            message,
            ok_text="确认启动",
            cancel_text="取消",
        )

    def maybe_start_at_login_time(self) -> None:
        """到 schedule.login_times 的分钟且今天没触发过，就自动启动常驻。

        只在交易日触发：周末、节假日和 schedule.closed_days 里的临时休市日都跳过，
        否则周末和长假每天都会白启动一次。
        """
        if self.context.running:
            return
        cfg = self.context.cfg or {}
        schedule = cfg.get("schedule") or {}
        times = [str(item).strip() for item in (schedule.get("login_times") or [])]
        now = datetime.now()
        current = now.strftime("%H:%M")
        if current not in times:
            return
        key = now.strftime("%Y-%m-%d ") + current
        if key in self._login_fired:
            return
        self._login_fired.add(key)

        from src.utils.holidays import calendar_from_config
        from src.utils.trading_day import is_trading_day, parse_closed_days

        calendar = calendar_from_config(cfg, self.context.root_dir)
        closed = parse_closed_days(schedule.get("closed_days"))
        if not is_trading_day(now.date(), extra_closed=closed, calendar=calendar):
            self._append_log(f"到点 {current}：{now:%Y-%m-%d} 休市，定时启动跳过。")
            return

        from src.trader.base import capabilities_for

        executor = str(((cfg.get("trade") or {}).get("executor") or "sim")).strip() or "sim"
        if capabilities_for(executor).window_driven:
            self._append_log(f"到点 {current}：同花顺通道需人工打开并登录，未自动启动。")
            return
        self._append_log(f"到点 {current}：自动启动常驻。")
        self.start(auto=True)

    @wrap_slot
    def stop(self) -> None:
        if not self.context.running:
            return
        self.context.stop_bot(wait=False)
        self._append_log("已请求停止常驻")
        QTimer.singleShot(800, self.refresh)

    @wrap_slot
    def _on_pause_orders(self) -> None:
        """只停开新仓；扫描、止损和收盘清仓继续。与旧版「暂停报单」一致。"""
        if not self.context.running:
            return
        paused = not self.context.worker.orders_paused()
        self.context.worker.set_orders_paused(paused)
        self._append_log(
            "已暂停开新仓，止损和清仓仍会发。" if paused else "已恢复报单。"
        )
        self.refresh()

    @wrap_slot
    def _on_review_positions_clicked(self) -> None:
        """人工核对持仓后解除遗留委托/发单未知/风控同步失败等熔断。"""
        if not self.context.running:
            warn(self, "机器人未启动", "没有需要解除的熔断。")
            return
        ok = confirm(
            self,
            "确认解除熔断",
            "请先到交易终端核对持仓和委托，确认柜台与程序台账一致后再继续。\n\n"
            "是否确认解除熔断？",
        )
        if not ok:
            return
        success, detail = self.context.worker.confirm_positions_reviewed()
        if success:
            self._append_log(f"人工核对后解除熔断：{detail}")
            self.refresh()
        else:
            warn(self, "无法解除熔断", detail or "未知原因")

    @staticmethod
    def _has_legs(cfg: dict[str, Any]) -> bool:
        strategy = cfg.get("strategy") or {}
        return bool(strategy.get("legs") or strategy.get("symbols"))

    def _append_log(self, text: str) -> None:
        self.log_view.appendPlainText(str(text))
