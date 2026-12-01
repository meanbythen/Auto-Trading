"""运行页：启停常驻、单次扫描、暂停发单与运行状态卡。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6.QtCore import QDateTime, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QGridLayout,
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
from src.qt_ui.widgets.dialogs import confirm, error, warn
from src.strategy.factory import ENGINE_LABELS
from src.ui.app_common import format_exec_card

LOG_MAX_BLOCKS = 4000

STATUS_CARDS: tuple[tuple[str, str], ...] = (
    ("run", "运行状态"),
    ("channel", "执行通道"),
    ("engine", "策略引擎"),
    ("cycle", "信号周期"),
    ("symbols", "关注品种"),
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
        self._build_ui()
        self.context.bridge.log_line.connect(self._append_log)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.setInterval(1000)

    # ---------- 界面 ----------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        root.addWidget(self._build_controls())
        root.addLayout(self._build_status_cards())
        root.addWidget(self._build_log_card(), 1)

    def _build_controls(self) -> Card:
        card = Card("运行控制", "常驻扫描在后台线程，界面不阻塞")
        row = QHBoxLayout()
        row.setSpacing(8)
        self.toggle_btn = QPushButton("启动常驻")
        self.toggle_btn.setObjectName("Primary")
        self.toggle_btn.clicked.connect(self._on_toggle)
        row.addWidget(self.toggle_btn)

        self.once_btn = QPushButton("单次扫描")
        self.once_btn.setObjectName("Ghost")
        self.once_btn.clicked.connect(self.scan_once)
        row.addWidget(self.once_btn)

        self.pause_btn = QCheckBox("只停发单，不停扫描")
        self.pause_btn.toggled.connect(self._on_pause)
        row.addWidget(self.pause_btn)

        row.addStretch(1)
        self.state_label = QLabel("待命")
        self.state_label.setObjectName("TagMuted")
        row.addWidget(self.state_label)
        card.body().addLayout(row)
        self.config_hint = QLabel("")
        self.config_hint.setObjectName("CardNote")
        self.config_hint.setWordWrap(True)
        card.body().addWidget(self.config_hint)
        return card

    def _build_status_cards(self) -> QGridLayout:
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        for index, (key, title) in enumerate(STATUS_CARDS):
            card = Card(title)
            value = QLabel("-")
            value.setObjectName("MetricValue")
            value.setStyleSheet("font-size: 14pt;")
            detail = QLabel("")
            detail.setObjectName("CardNote")
            detail.setWordWrap(True)
            card.body().addWidget(value)
            card.body().addWidget(detail)
            card.body().addStretch(1)
            self._cards[key] = (value, detail)
            row, col = divmod(index, 3)
            grid.addWidget(card, row, col)
            grid.setColumnStretch(col, 1)
        return grid

    def _build_log_card(self) -> Card:
        card = Card("运行日志", "只保留最近 4000 行")
        self.log_view = QPlainTextEdit()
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
        self.refresh()
        self._timer.start()

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        self._timer.stop()
        super().hideEvent(event)

    def refresh(self) -> None:
        cfg = self.context.cfg or {}
        running = self.context.running
        status = self._status(running)

        self._refresh_controls(cfg, running)
        self._refresh_run_card(status, running)
        self._refresh_channel_card(cfg, status, running)
        self._refresh_engine_card(cfg, status)
        self._refresh_cycle_card(cfg, status)
        self._refresh_symbols_card(cfg, status)
        self._refresh_positions_card()

    def _status(self, running: bool) -> dict[str, Any]:
        if not running or self.context.worker.bot is None:
            return {}
        try:
            return dict(self.context.worker.status_snapshot())
        except Exception:  # noqa: BLE001 - 运行中快照偶发失败不打断界面
            return {}

    def _refresh_controls(self, cfg: dict[str, Any], running: bool) -> None:
        self.state_label.setText("运行中" if running else "待命")
        self.state_label.setObjectName("Tag" if running else "TagMuted")
        self._repolish(self.state_label)

        text = "停止常驻" if running else "启动常驻"
        if self.toggle_btn.text() != text:
            self.toggle_btn.setText(text)
        name = "Danger" if running else "Primary"
        if self.toggle_btn.objectName() != name:
            self.toggle_btn.setObjectName(name)
            self._repolish(self.toggle_btn)

        self.once_btn.setEnabled(not running)
        self.pause_btn.setEnabled(running)
        if not running and self.pause_btn.isChecked():
            self.pause_btn.blockSignals(True)
            self.pause_btn.setChecked(False)
            self.pause_btn.blockSignals(False)

        risk = cfg.get("risk") or {}
        self.config_hint.setText(
            f"资金配额 {float(risk.get('capital') or 0):,.0f} 元 · "
            f"单日最大亏损 {float(risk.get('max_daily_loss') or 0):,.0f} 元 · "
            f"数据源 {(cfg.get('data') or {}).get('source') or '-'}"
        )

    def _refresh_run_card(self, status: dict[str, Any], running: bool) -> None:
        value, detail = self._cards["run"]
        value.setText("运行中" if running else "待命")
        self._set_value_color(value, tokens.OK if running else tokens.TEXT)
        now = QDateTime.currentDateTime().toString("yyyy-MM-dd HH:mm:ss")
        if not running:
            detail.setText(f"尚未启动 · {now}")
            return
        age = self._heartbeat_age(status.get("heartbeat_at"))
        last_scan = str(status.get("last_scan_at") or "").replace("T", " ")[:19]
        parts = [f"心跳 {age} 秒前" if age is not None else "心跳 -", now]
        if last_scan:
            parts.append(f"最近扫描 {last_scan}")
        detail.setText(" · ".join(parts))

    def _refresh_channel_card(self, cfg: dict[str, Any], status: dict[str, Any], running: bool) -> None:
        value, detail = self._cards["channel"]
        executor = str((cfg.get("trade") or {}).get("executor") or "sim")
        text = format_exec_card(
            executor,
            running=running,
            daily_pnl=status.get("daily_pnl") if running else None,
            dry_run=bool(status.get("dry_run", cfg.get("dry_run", True))),
            ctp_ready=bool(status.get("ctp_ready")),
            ctp_user=str(status.get("ctp_user") or ""),
            ctp_kind=str(status.get("ctp_kind") or ""),
            ctp_error=str(status.get("ctp_error") or ""),
        )
        lines = [item.strip() for item in text.splitlines() if item.strip()]
        headline = lines[0] if lines else "-"
        value.setText(headline)
        self._set_value_color(value, self._channel_color(headline))
        detail.setText(" · ".join(lines[1:]))

    def _refresh_engine_card(self, cfg: dict[str, Any], status: dict[str, Any]) -> None:
        value, detail = self._cards["engine"]
        legs = self._legs(cfg, status)
        if not legs:
            value.setText("-")
            detail.setText("配置里还没有策略腿")
            return
        value.setText(f"{len(legs)} 条腿")
        detail.setText(
            "\n".join(
                f"{str(leg.get('symbol') or '-')}  "
                f"{ENGINE_LABELS.get(str(leg.get('engine') or ''), str(leg.get('engine') or '-'))}"
                for leg in legs
            )
        )

    def _refresh_cycle_card(self, cfg: dict[str, Any], status: dict[str, Any]) -> None:
        value, detail = self._cards["cycle"]
        seen: list[str] = []
        for leg in self._legs(cfg, status):
            label = self._timeframe_label(str(leg.get("timeframe") or ""))
            if label and label not in seen:
                seen.append(label)
        value.setText(" / ".join(seen) if seen else "-")
        running_legs = status.get("legs") or []
        configured = [
            str(item.get("timeframe") or "")
            for item in ((cfg.get("strategy") or {}).get("legs") or [])
            if isinstance(item, dict)
        ]
        if running_legs and configured:
            running = [str(item.get("timeframe") or "") for item in running_legs]
            if running != configured:
                detail.setText("常驻仍用启动时的周期；停止后重新启动才会用新配置")
                return
        detail.setText("按策略腿去重")

    def _refresh_symbols_card(self, cfg: dict[str, Any], status: dict[str, Any]) -> None:
        value, detail = self._cards["symbols"]
        symbols = [str(item).strip() for item in (status.get("scan_symbols") or []) if str(item).strip()]
        if not symbols:
            symbols = [str(item).strip() for item in (status.get("symbols") or []) if str(item).strip()]
        if not symbols:
            symbols = [
                str(item).strip()
                for item in ((cfg.get("strategy") or {}).get("symbols") or [])
                if str(item).strip()
            ]
        if not symbols:
            value.setText("-")
            detail.setText("未配置关注品种")
            return
        if len(symbols) == 1:
            value.setText(symbols[0])
        else:
            head = " / ".join(symbols[:2])
            value.setText(head + (f" 等{len(symbols)}个" if len(symbols) > 2 else ""))
        detail.setText("、".join(symbols))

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
    def _on_toggle(self) -> None:
        if self.context.running:
            self.stop()
        else:
            self.start()

    def start(self) -> None:
        if self.context.running:
            return
        cfg = self.context.clone_cfg()
        if not self._has_legs(cfg):
            warn(self, "无法启动", "配置里至少需要一条策略腿。请先在交易配置页填写合约与策略。")
            return
        if not cfg.get("dry_run", True):
            if not confirm(
                self,
                "真实下单确认",
                "当前配置不是模拟模式，启动后会向真实账户发单。确定启动？",
                ok_text="确认启动",
                cancel_text="取消",
            ):
                return
        try:
            self.context.save(cfg)
        except Exception as exc:  # noqa: BLE001
            error(self, "保存配置失败", str(exc))
            return
        self.context.start_bot(cfg, on_stopped=lambda: self.context.post_to_main(self.refresh))
        self._append_log("已请求启动常驻扫描")
        self.refresh()

    def stop(self) -> None:
        if not self.context.running:
            return
        self.context.stop_bot(wait=False)
        self._append_log("已请求停止常驻")
        QTimer.singleShot(800, self.refresh)

    def scan_once(self) -> None:
        if self.context.running:
            return
        cfg = self.context.clone_cfg()
        if not self._has_legs(cfg):
            warn(self, "无法扫描", "配置里至少需要一条策略腿。")
            return
        if self.context.worker.run_once(cfg):
            self._append_log("已发起单次扫描")
            QTimer.singleShot(1500, self.refresh)

    def _on_pause(self, paused: bool) -> None:
        self.context.worker.set_orders_paused(paused)
        self._append_log("已暂停发单" if paused else "已恢复发单")

    @staticmethod
    def _has_legs(cfg: dict[str, Any]) -> bool:
        strategy = cfg.get("strategy") or {}
        return bool(strategy.get("legs") or strategy.get("symbols"))

    def _append_log(self, text: str) -> None:
        self.log_view.appendPlainText(str(text))
