"""TICK采集页：实时采集、历史下载/补录/合成与 tick 库存维护。"""

from __future__ import annotations

import threading
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable

from loguru import logger
from PySide6.QtCore import QDate, QTimer, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.models.catalog import symbol_combo
from src.qt_ui.pages.backtest_page import date_edit, date_text, symbols_from_cfg
from src.qt_ui.pages.data_common import (
    PLACEHOLDER_SYMBOL,
    OptionalDateTime,
    _dim,
    _note,
    open_local_file,
    write_activity_log,
)
from src.qt_ui.theme import tokens as T
from src.qt_ui.widgets.card import Card
from src.qt_ui.widgets.dialogs import confirm, error, info, warn, wrap_slot

_TICK_AUTOSTART_RETRY_DELAY_MS = 30_000
_TICK_AUTOSTART_RETRY_LIMIT = 6


class TickCollectPage(QWidget):
    """TICK采集：2 秒刷新只在本页可见时运行；离开页面后台采集继续。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._tick_recorder: Any = None
        self._tick_autostart_tries = 0
        self._tick_download_stop: threading.Event | None = None
        self._tick_download_busy = False
        self._tick_synth_busy = False
        self._closing = False
        self._build_ui()
        self._reload_tick_auto()
        self._refresh_tick_card()
        # 轮询定时器只在本页可见时启动，见 showEvent / hideEvent。
        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self._refresh_tick_card)
        QTimer.singleShot(1600, self._auto_start_tick_if_enabled)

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
            "只存 tick、不修改；采集、下载、补齐与合成都不下单。"
            "离开本页只停界面 2 秒刷新，后台采集继续运行。"
        )
        intro.setObjectName("CardNote")
        intro.setWordWrap(True)
        left.addWidget(intro)
        left.addWidget(self._build_tick_card())
        left.addStretch(1)
        scroll.setWidget(content)

        log_card = Card("TICK采集状态", "采集、下载、补齐、合成与删除的结果会追加在这里")
        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setPlaceholderText("tick 采集与下载的状态会显示在这里。")
        self.log_box.setMinimumWidth(340)
        log_card.body().addWidget(self.log_box, 1)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(scroll)
        splitter.addWidget(log_card)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([500, 500])
        root.addWidget(splitter, 1)

    def _dm_write(self, text: str) -> None:
        write_activity_log(self.log_box, self.context, text, closing=self._closing)

    def _reload_tick_auto(self) -> None:
        tick = (self.context.cfg.get("data") or {}).get("tick")
        tick = tick if isinstance(tick, dict) else {}
        self.tick_auto.blockSignals(True)
        self.tick_auto.setChecked(bool(tick.get("enabled", False)))
        self.tick_auto.blockSignals(False)

    def _default_symbol(self) -> str:
        symbols = [str(item).strip() for item in symbols_from_cfg(self.context.cfg) if str(item).strip()]
        return symbols[0] if symbols else ""

    def _open_local_file(self, path: Path | str) -> bool:
        return open_local_file(path)

    def on_show(self) -> None:
        self._reload_tick_auto()
        self._refresh_tick_card()

    def showEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self._timer.start()
        self._refresh_tick_card()

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        self._timer.stop()
        super().hideEvent(event)

    def shutdown(self) -> None:
        self._closing = True
        try:
            self._timer.stop()
        except Exception:  # noqa: BLE001
            pass
        stop = self._tick_download_stop
        if stop is not None:
            stop.set()
        recorder = self._tick_recorder
        if recorder is not None:
            try:
                recorder.stop(timeout=3)
            except Exception as exc:  # noqa: BLE001
                logger.debug("关闭 TICK 采集页时停止采集失败：{}", exc)
            self._tick_recorder = None

    def _build_tick_card(self) -> Card:
        card = Card("天勤 tick", "只存 tick、不修改；采集与下载都不下单")
        auto_row = QHBoxLayout()
        auto_row.setSpacing(8)
        self.tick_auto = QCheckBox("启动程序时自动采集")
        self.tick_auto.toggled.connect(self._on_toggle_tick_auto)
        auto_row.addWidget(self.tick_auto)
        auto_row.addWidget(_note("只影响下次启动；本次采集用下面的按钮"))
        auto_row.addStretch(1)
        card.body().addLayout(auto_row)

        self.tick_status_label = QLabel("tick 采集：未启动")
        self.tick_status_label.setObjectName("CardNote")
        self.tick_status_label.setWordWrap(True)
        card.body().addWidget(self.tick_status_label)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.tick_toggle_btn = QPushButton("启动 tick 采集")
        self.tick_toggle_btn.setObjectName("Primary")
        self.tick_toggle_btn.clicked.connect(self._on_toggle_tick_record)
        row.addWidget(self.tick_toggle_btn, 1)
        synth = QPushButton("合成K线")
        synth.setObjectName("Ghost")
        synth.clicked.connect(self._on_synth_tick_bars)
        row.addWidget(synth)
        card.body().addLayout(row)

        download = QPushButton("下载历史 tick")
        download.setObjectName("Ghost")
        download.clicked.connect(self._on_download_history_tick)
        card.body().addWidget(download)

        backfill = QPushButton("补齐历史 tick")
        backfill.setObjectName("Ghost")
        backfill.setToolTip("按上面填的回看天数补齐历史 tick")
        backfill.clicked.connect(self._on_backfill_history_tick)
        card.body().addWidget(backfill)

        self.tick_backfill_label = QLabel("")
        self.tick_backfill_label.setObjectName("CardNote")
        self.tick_backfill_label.setWordWrap(True)
        card.body().addWidget(self.tick_backfill_label)

        show = QPushButton("查看本地tick库存")
        show.setObjectName("Ghost")
        show.clicked.connect(self._on_show_tick_inventory)
        card.body().addWidget(show)

        row = QHBoxLayout()
        row.setSpacing(8)
        inspect = QPushButton("查看这段tick")
        inspect.setObjectName("Ghost")
        inspect.clicked.connect(self._on_inspect_ticks)
        row.addWidget(inspect, 1)
        purge = QPushButton("删除本地tick")
        purge.setObjectName("Ghost")
        purge.clicked.connect(self._on_purge_ticks)
        row.addWidget(purge)
        card.body().addLayout(row)

        self.tick_inventory_label = QLabel("tick 库存：未读取")
        self.tick_inventory_label.setObjectName("CardNote")
        self.tick_inventory_label.setWordWrap(True)
        card.body().addWidget(self.tick_inventory_label)

        note = QLabel(
            "合约名单空，自动用「品种与合约.xlsx」启用的合约。打开上面的「启动程序时自动采集」"
            "（写入 data.tick.enabled）后，程序启动会自动采集："
            "开盘前几十秒连接、收盘后断开并合成K线，非交易时段不占天勤连接。"
            "「补齐历史tick」按回看天数一键补，自动暂停实时采集、可断点续传；"
            "盘中暂停后收盘自动续传，再点一次按钮可停止。"
            "「下载历史tick」需天勤专业版/试用。tick只增删查、不修改；"
            "「删除本地tick」清掉乱段后重新下载。"
        )
        note.setObjectName("CardNote")
        note.setWordWrap(True)
        card.body().addWidget(note)
        return card

    def _set_tick_backfill_status(self, text: str, tone: str = "normal") -> None:
        self.tick_backfill_label.setText(text)
        color = {
            "normal": T.TEXT_MUTED,
            "success": T.OK,
            "warning": T.WARN,
            "error": T.DANGER,
        }.get(tone, T.TEXT_MUTED)
        self.tick_backfill_label.setStyleSheet(f"color: {color};")

    @wrap_slot
    def _refresh_tick_card(self) -> None:
        from src.data.tick.downloader import download_settings
        from src.data.tick.recorder import read_status
        from src.data.tick.vnpy_store import tick_overview

        if self._closing:
            return
        try:
            settings = download_settings(self.context.cfg)
            status = read_status(settings["status_file"])
            history_status = read_status(Path(settings["out_dir"]) / "download_status.json")
        except Exception as exc:  # noqa: BLE001
            self.tick_status_label.setText(f"tick 采集：状态读取失败 {exc}")
            return

        running = bool(self._tick_recorder is not None and self._tick_recorder.running)
        self.tick_toggle_btn.setText("停止 tick 采集" if running else "启动 tick 采集")

        if status:
            names = {
                "running": "采集中",
                "reconnecting": "重连中",
                "waiting_open": "等开盘",
                "closed": "已收盘",
                "stopped": "已停止",
                "idle": "未启动",
            }
            state = names.get(str(status.get("state")), str(status.get("state") or "未知"))
            text = (
                f"tick 采集：{state}｜今日 {status.get('ticks_today', 0)} 条"
                f"｜缓冲 {status.get('buffered', 0)}｜最后 {status.get('last_tick_at') or '—'}"
            )
            if status.get("session_only"):
                text += "｜自动：仅交易时段"
                if status.get("next_open"):
                    text += f"｜下次开盘 {str(status['next_open']).replace('T', ' ')}"
            if status.get("last_synth_day"):
                text += f"\n最近合成交易日：{status['last_synth_day']}"
            if status.get("symbols"):
                text += f"\n订阅：{'、'.join(str(s) for s in status['symbols'])}"
            if status.get("error"):
                text += f"\n错误：{status['error']}"
        else:
            text = "tick 采集：未启动（还没有心跳文件）"
        self.tick_status_label.setText(text)

        history_state = str(history_status.get("state") or "")
        if not self._tick_download_busy and history_state == "permission_denied":
            self._set_tick_backfill_status(
                "历史补齐：需专业版权限；免费账号请保持实时 tick 累积", "warning"
            )
        elif not self._tick_download_busy and history_state == "waiting_resume":
            self._set_tick_backfill_status(
                "历史补齐：上次在等待收盘续传时中断，点「补齐历史 tick」继续", "warning"
            )

        try:
            overview = tick_overview(database=settings["database"])
        except Exception as exc:  # noqa: BLE001
            self.tick_inventory_label.setText(f"tick 库存：读不了（{exc}）")
            return
        if overview:
            total = sum(int(item["count"]) for item in overview)
            latest = max((str(item["end"]) for item in overview if item.get("end")), default="")
            self.tick_inventory_label.setText(
                f"tick 库存：{len(overview)} 个合约，{total} 条，最新 {latest or '—'}。"
                "点「查看本地tick库存」看连续时段和来源"
            )
        else:
            self.tick_inventory_label.setText("tick 库存：空，先启动采集或下载历史 tick")

    @wrap_slot
    def _on_toggle_tick_auto(self, enabled: bool) -> None:
        cfg = self.context.cfg
        data_cfg = cfg.setdefault("data", {})
        tick_cfg = data_cfg.get("tick")
        if not isinstance(tick_cfg, dict):
            tick_cfg = {}
            data_cfg["tick"] = tick_cfg
        tick_cfg["enabled"] = bool(enabled)
        try:
            path = self.context.save()
        except Exception as exc:  # noqa: BLE001
            logger.exception("自动采集开关写配置失败")
            tick_cfg["enabled"] = not enabled
            self.tick_auto.blockSignals(True)
            self.tick_auto.setChecked(not enabled)
            self.tick_auto.blockSignals(False)
            self._dm_write(f"自动采集开关没保存：{exc}")
            return
        if enabled:
            self._auto_start_tick_if_enabled()
            self._dm_write(f"已打开启动自动采集（写入 {path}），本次也已开始")
        else:
            self._dm_write(f"已关闭启动自动采集（写入 {path}）；本次采集不受影响")
        self._refresh_tick_card()

    def _auto_start_tick_if_enabled(self) -> None:
        from src.data.tick.recorder import TickRecorder, tick_settings

        if self._closing or self._tick_recorder is not None:
            self._tick_autostart_tries = 0
            return
        try:
            settings = tick_settings(self.context.cfg)
        except Exception as exc:  # noqa: BLE001
            logger.debug("自动 tick 采集配置读取失败：{}", exc)
            return
        if not settings.get("enabled"):
            return
        try:
            recorder = TickRecorder(self.context.cfg)
            recorder.start()
        except Exception as exc:  # noqa: BLE001
            tries = self._tick_autostart_tries + 1
            self._tick_autostart_tries = tries
            logger.warning("自动 tick 采集未启动（第 {} 次）：{}", tries, exc)
            self._dm_write(f"自动 tick 采集未启动（第 {tries} 次）：{exc}")
            if tries <= _TICK_AUTOSTART_RETRY_LIMIT:
                QTimer.singleShot(_TICK_AUTOSTART_RETRY_DELAY_MS, self._auto_start_tick_if_enabled)
            return
        self._tick_autostart_tries = 0
        self._tick_recorder = recorder
        self._dm_write("自动 tick 采集已启动：仅交易时段连接，收盘后自动合成K线")
        self._refresh_tick_card()

    @wrap_slot
    def _on_toggle_tick_record(self) -> None:
        from src.data.tick.recorder import TickRecorder

        recorder = self._tick_recorder
        if recorder is not None and recorder.running:
            recorder.stop(timeout=5)
            self._tick_recorder = None
            self._dm_write("天勤 tick 采集已停止")
            self._refresh_tick_card()
            return
        try:
            recorder = TickRecorder(self.context.cfg)
            recorder.start()
        except Exception as exc:  # noqa: BLE001
            logger.exception("启动 tick 采集失败")
            error(self, "tick 采集", str(exc))
            return
        self._tick_recorder = recorder
        self._dm_write("天勤 tick 采集已启动：盘中挂机即可攒 tick，断线会自动重连")
        self._refresh_tick_card()

    def _request_stop_tick_download(self) -> None:
        event = self._tick_download_stop
        if event is None:
            self._dm_write("历史 tick 还在下载，等这一轮结束再点")
            return
        if not event.is_set():
            event.set()
            self._dm_write("已请求停止历史 tick：当前块结束后退出，断点会保留")
            self._set_tick_backfill_status("历史 tick：正在停止，断点会保留…", "warning")

    def _run_download(
        self,
        settings: dict[str, Any],
        *,
        label: str,
        dry_run: bool = False,
        on_start: Callable[[], None] | None = None,
        on_finish: Callable[[], None] | None = None,
        on_pause: Callable[[str], None] | None = None,
        on_wake: Callable[[], None] | None = None,
    ) -> None:
        """在后台跑 run_download_auto_resume，结果写状态标签与账本。"""
        from src.data.tick.downloader import DownloadPermissionError, run_download_auto_resume

        stop_event = threading.Event()
        self._tick_download_stop = stop_event
        self._tick_download_busy = True

        def work() -> None:
            try:
                if on_start is not None:
                    on_start()
                summary = run_download_auto_resume(
                    settings,
                    dry_run=dry_run,
                    on_progress=lambda text: (
                        logger.info("历史 tick {}", text),
                        self.context.post_to_main(
                            lambda t=text: self._set_tick_backfill_status(f"历史 tick：{t}")
                        ),
                    ),
                    stop=stop_event.is_set,
                    on_pause=on_pause,
                    on_wake=on_wake,
                )
                logger.info("历史 tick 结束：{}", summary)
                rounds = int(summary.get("rounds") or 1)
                suffix = f"（分 {rounds} 轮）" if rounds > 1 else ""
                if summary.get("resume_stopped"):
                    text = f"{label}已停止{suffix}：断点已保留，收盘后再点继续"
                    tone = "warning"
                elif summary.get("status") == "paused":
                    text = f"{label}已暂停：{summary.get('message') or '当前处于交易时段'}"
                    remaining = int(summary.get("remaining") or 0)
                    if remaining:
                        text += f"；剩余 {remaining} 块"
                    text += "，收盘后自动继续"
                    tone = "warning"
                elif dry_run:
                    text = f"历史 tick 计划：共 {summary.get('total', 0)} 块，未下载"
                    tone = "normal"
                else:
                    text = (
                        f"{label}完成{suffix}：计划 {summary.get('total', 0)} 块，"
                        f"新下 {summary.get('downloaded', 0)}，跳过 {summary.get('skipped', 0)}，"
                        f"复用 {summary.get('reused', 0)}，失败 {summary.get('failed', 0)}"
                    )
                    tone = "warning" if summary.get("failed") else "success"
                self.context.post_to_main(
                    lambda t=text, color=tone: self._set_tick_backfill_status(t, color)
                )
                self.context.post_to_main(lambda t=text: self._dm_write(t))
            except DownloadPermissionError as exc:
                logger.warning("历史 tick 没有权限：{}", exc)
                msg = str(exc)
                text = "历史补齐：需专业版权限；免费账号请保持实时 tick 累积"
                self.context.post_to_main(
                    lambda t=text: self._set_tick_backfill_status(t, "warning")
                )
                self.context.post_to_main(lambda m=msg: error(self, "没有下载权限", m))
                self.context.post_to_main(lambda m=msg: self._dm_write(m))
            except Exception as exc:  # noqa: BLE001
                logger.exception("历史 tick 下载失败")
                msg = str(exc)
                self.context.post_to_main(
                    lambda m=msg: self._set_tick_backfill_status(f"历史 tick 失败：{m}", "error")
                )
                self.context.post_to_main(lambda m=msg: error(self, "下载失败", m))
                self.context.post_to_main(lambda m=msg: self._dm_write(f"历史 tick 失败：{m}"))
            finally:
                self._tick_download_stop = None
                self._tick_download_busy = False
                if on_finish is not None:
                    try:
                        on_finish()
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("历史 tick 收尾恢复失败：{}", exc)
                self.context.post_to_main(self._refresh_tick_card)

        threading.Thread(target=work, name="QtTickDownload", daemon=True).start()

    @wrap_slot
    def _on_backfill_history_tick(self) -> None:
        from src.data.tick.downloader import (
            download_settings,
            main_cont_list_from_symbols,
            trading_pause_reason,
        )

        if self._tick_download_busy:
            self._request_stop_tick_download()
            return
        settings = download_settings(self.context.cfg)
        symbols = [
            str(item).strip() for item in (settings.get("symbols") or []) if str(item).strip()
        ]
        if not symbols:
            warn(self, "还不能补齐", "「品种与合约.xlsx」还没有启用的合约。")
            return

        auto = bool(settings.get("auto_resume", True))
        reason = trading_pause_reason(settings)
        if reason and not auto:
            self._set_tick_backfill_status(f"历史补齐：{reason}", "warning")
            warn(self, "交易时段不补齐", reason)
            return

        lookback = max(1, int(settings.get("lookback_days") or 120))
        end = date.today()
        start = end - timedelta(days=lookback)
        settings["enabled"] = True
        settings["start"] = start.isoformat()
        settings["end"] = end.isoformat()
        mains = [
            str(item) for item in (settings.get("main_cont_list") or []) if str(item).strip()
        ]
        if not mains:
            mains = main_cont_list_from_symbols(symbols)
        settings["main_cont_list"] = mains
        if not mains:
            warn(self, "还不能补齐", "启用的合约转不出天勤主连代码，无法查历史主力。")
            return

        recorder = self._tick_recorder
        pause = bool(settings.get("pause_record_during_download", True))
        was_running = bool(recorder is not None and recorder.running)
        resume = pause and was_running and recorder is not None
        span = f"{settings['start']} ~ {settings['end']}"
        if reason:
            self._set_tick_backfill_status(
                f"历史补齐：{span}，交易时段先排队，收盘后自动开始", "warning"
            )
            self._dm_write(f"补齐历史 tick 已排队：{span}，收盘后自动开始")
        else:
            self._set_tick_backfill_status(f"历史补齐：{span}，准备中…")
            self._dm_write(f"开始补齐历史 tick：{span}，回看 {lookback} 天，{'、'.join(mains)}")

        def pause_record() -> None:
            if not (resume and recorder is not None):
                return
            try:
                if recorder.running:
                    recorder.stop(timeout=10)
                self.context.post_to_main(
                    lambda: self._dm_write("补齐历史 tick：实时采集已暂停，下载完自动恢复")
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("暂停实时 tick 采集失败：{}", exc)

        def restore_record() -> None:
            if not (resume and recorder is not None):
                return
            try:
                if not recorder.running:
                    recorder.start()
                    logger.info("历史 tick 补齐暂停等待，实时采集已恢复")
            except Exception as exc:  # noqa: BLE001
                logger.warning("恢复实时 tick 采集失败：{}", exc)

        self._run_download(
            settings,
            label="历史补齐",
            on_start=None if reason else pause_record,
            on_finish=restore_record,
            on_pause=lambda _m: restore_record(),
            on_wake=pause_record,
        )

    @wrap_slot
    def _on_synth_tick_bars(self) -> None:
        from src.data.tick.recorder import tick_settings
        from src.data.tick.synthesize import synthesize_symbol

        if self._tick_synth_busy:
            self._dm_write("tick 合成还在跑，等这一轮结束再点")
            return
        symbols = [
            str(item) for item in symbols_from_cfg(self.context.cfg) if str(item).strip()
        ]
        if not symbols:
            warn(self, "还不能合成", "「品种与合约.xlsx」还没有启用的合约。")
            return
        settings = tick_settings(self.context.cfg)
        self._tick_synth_busy = True
        self._dm_write(f"开始合成 tick K 线：{'、'.join(symbols)}")

        def work() -> None:
            try:
                for symbol in symbols:
                    try:
                        report = synthesize_symbol(
                            symbol,
                            database=settings["database"],
                            bar_store=settings["bar_store"],
                            periods=settings["synth_periods"],
                        )
                        logger.info(
                            "tick 合成 {}：tick {} 条（丢 {}），写库 {}",
                            symbol,
                            report["ticks"],
                            report["dropped"],
                            report["bars"],
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.opt(exception=exc).error("tick 合成 {} 失败", symbol)
                        logger.warning("tick 合成 {} 失败：{}", symbol, exc)
            finally:
                self._tick_synth_busy = False

        threading.Thread(target=work, name="QtTickSynth", daemon=True).start()

    @wrap_slot
    def _on_download_history_tick(self) -> None:
        from src.data.tick.downloader import (
            download_settings,
            main_cont_list_from_symbols,
        )

        if self._tick_download_busy:
            self._request_stop_tick_download()
            return
        recorder = self._tick_recorder
        if recorder is not None and recorder.running:
            if not confirm(
                self,
                "下载历史 tick",
                "实时采集还在跑，下载会再开一条天勤连接。免费账号可能被挤掉。"
                "建议先停采集再下。仍要继续？",
                ok_text="继续",
                cancel_text="取消",
            ):
                return

        dialog = QDialog(self)
        dialog.setWindowTitle("下载历史 tick")
        dialog.resize(440, 360)
        box = QVBoxLayout(dialog)
        box.setContentsMargins(16, 16, 16, 16)
        box.setSpacing(8)
        box.addWidget(
            _note(
                "需要天勤专业版或试用权限。先选一小段日期验证，成功后再拉长区间。\n"
                "合约用启用合约转成主连。已下过的天会跳过，可断点续传。\n"
                "盘中开始会先排队，收盘后自动继续；下载中再点一次按钮可停止。"
            )
        )
        today = QDate.currentDate()
        box.addWidget(_dim("开始日期"))
        start_edit = date_edit(today.addDays(-7))
        box.addWidget(start_edit)
        box.addWidget(_dim("结束日期"))
        end_edit = date_edit(today)
        box.addWidget(end_edit)
        dry_check = QCheckBox("只列计划，不真正下载")
        box.addWidget(dry_check)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("Ghost")
        cancel.clicked.connect(dialog.reject)
        buttons.addWidget(cancel)
        start = QPushButton("开始")
        start.setObjectName("Primary")
        buttons.addWidget(start)
        box.addLayout(buttons)

        def _start() -> None:
            settings = download_settings(self.context.cfg)
            settings["enabled"] = True
            settings["start"] = date_text(start_edit)
            settings["end"] = date_text(end_edit)
            mains = list(settings.get("main_cont_list") or [])
            if not mains:
                mains = main_cont_list_from_symbols(
                    [str(item) for item in symbols_from_cfg(self.context.cfg)]
                )
            settings["main_cont_list"] = mains
            if not mains:
                warn(dialog, "还不能下载", "「品种与合约.xlsx」还没有启用的合约，也无法从配置读到主连名单。")
                return
            dry = dry_check.isChecked()
            dialog.accept()
            self._set_tick_backfill_status("历史 tick：准备中…")
            self._dm_write(
                f"{'只列计划' if dry else '开始下载'}历史 tick：{settings['start']} ~ "
                f"{settings['end']} {'、'.join(mains)}"
            )
            self._run_download(settings, label="历史下载", dry_run=dry)

        start.clicked.connect(_start)
        dialog.exec()

    @wrap_slot
    def _on_show_tick_inventory(self) -> None:
        from src.data.tick.downloader import download_settings
        from src.data.tick.inventory import (
            collect_tick_inventory,
            tick_inventory_message,
            write_tick_inventory,
        )

        try:
            settings = download_settings(self.context.cfg)
            book = collect_tick_inventory(
                self.context.root_dir,
                database=settings["database"],
                history_dir=settings["out_dir"],
            )
            path = write_tick_inventory(self.context.root_dir, book)
        except Exception as exc:  # noqa: BLE001
            logger.exception("查看本地tick库存失败")
            error(self, "打不开库存", str(exc))
            return
        opened = self._open_local_file(path)
        self._dm_write(f"本地tick库存 {tick_inventory_message(book)} | {path}")
        self._refresh_tick_card()
        if not opened:
            error(
                self,
                "打不开统计表",
                f"表已经写好，但系统没能打开 Excel。\n请自己打开：\n{path}",
            )

    @wrap_slot
    def _on_inspect_ticks(self) -> None:
        from src.data.tick.downloader import download_settings
        from src.data.tick.manage import format_tick_inspect, inspect_ticks

        settings = download_settings(self.context.cfg)
        dialog = QDialog(self)
        dialog.setWindowTitle("查看这段tick")
        dialog.resize(560, 620)
        box = QVBoxLayout(dialog)
        box.setContentsMargins(16, 16, 16, 16)
        box.setSpacing(8)
        box.addWidget(
            _note(
                "只看本地已经存下的 tick，不拉网、不改数、不下单。\n"
                "时间段留空表示这一合约全部。夜盘过零点算第二天，"
                "抽查夜盘请把「到」多选一天。"
            )
        )
        box.addWidget(_dim("合约（fu2701 或 SHFE.fu2701）"))
        current = self._default_symbol()
        symbol_edit = symbol_combo(
            current if current != PLACEHOLDER_SYMBOL else "",
            self.context.cfg,
            placeholder="fu2701 或 SHFE.fu2701",
        )
        box.addWidget(symbol_edit)
        box.addWidget(_dim("从（可空）"))
        from_widget = OptionalDateTime(default=QDate.currentDate().addDays(-1))
        box.addWidget(from_widget)
        box.addWidget(_dim("到（可空）"))
        to_widget = OptionalDateTime(default=QDate.currentDate())
        box.addWidget(to_widget)
        result = QPlainTextEdit()
        result.setReadOnly(True)
        result.setPlainText("选好合约和时间后点「查看」。不会改库。")
        box.addWidget(result, 1)

        def _lookup() -> None:
            try:
                book = inspect_ticks(
                    database=settings["database"],
                    symbol=symbol_edit.currentText().strip(),
                    ts_from=from_widget.value() or None,
                    ts_to=to_widget.value() or None,
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("查看这段tick失败")
                result.setPlainText(f"查看失败：{exc}")
                return
            result.setPlainText(format_tick_inspect(book))

        def _open_folder() -> None:
            folder = Path(settings["database"]).parent
            folder.mkdir(parents=True, exist_ok=True)
            if not self._open_local_file(folder):
                result.appendPlainText(f"\n\n打不开文件夹：{folder}")

        buttons = QHBoxLayout()
        look = QPushButton("查看")
        look.setObjectName("Primary")
        look.clicked.connect(_lookup)
        buttons.addWidget(look)
        buttons.addStretch(1)
        folder_btn = QPushButton("打开tick文件夹")
        folder_btn.setObjectName("Ghost")
        folder_btn.clicked.connect(_open_folder)
        buttons.addWidget(folder_btn)
        box.addLayout(buttons)
        dialog.exec()

    @wrap_slot
    def _on_purge_ticks(self) -> None:
        from src.data.tick.downloader import download_settings
        from src.data.tick.manage import preview_purge_ticks, purge_ticks

        recorder = self._tick_recorder
        if recorder is not None and recorder.running:
            if not confirm(
                self,
                "删除本地tick",
                "实时采集还在跑，删库可能和正在写入打架。建议先停采集再删。仍要继续？",
                ok_text="继续",
                cancel_text="取消",
            ):
                return

        settings = download_settings(self.context.cfg)
        dialog = QDialog(self)
        dialog.setWindowTitle("删除本地tick")
        dialog.resize(540, 620)
        box = QVBoxLayout(dialog)
        box.setContentsMargins(16, 16, 16, 16)
        box.setSpacing(8)
        box.addWidget(
            _note(
                "某一段 tick 很乱时，整段删掉再点「下载历史 tick」重下。\n"
                "不会改留下的 tick，只整段删除。时间段留空表示这一合约全部。\n"
                "会同时忘掉这段的下载续传，并删对应历史 csv，否则下次还会跳过。"
            )
        )
        box.addWidget(_dim("合约（fu2701 或 SHFE.fu2701，必填）"))
        current = self._default_symbol()
        symbol_edit = symbol_combo(
            current if current != PLACEHOLDER_SYMBOL else "",
            self.context.cfg,
            placeholder="fu2701 或 SHFE.fu2701",
        )
        box.addWidget(symbol_edit)
        box.addWidget(_dim("从（可空）"))
        from_widget = OptionalDateTime(default=QDate.currentDate().addDays(-1))
        box.addWidget(from_widget)
        box.addWidget(_dim("到（可空）"))
        to_widget = OptionalDateTime(default=QDate.currentDate())
        box.addWidget(to_widget)
        synth_check = QCheckBox("同时删这段 tick 合成的K线")
        synth_check.setChecked(True)
        box.addWidget(synth_check)
        hint = _note("")
        box.addWidget(hint)

        def _args() -> dict[str, Any]:
            return {
                "symbol": symbol_edit.currentText().strip(),
                "ts_from": from_widget.value() or None,
                "ts_to": to_widget.value() or None,
            }

        def _preview() -> None:
            try:
                seen = preview_purge_ticks(database=settings["database"], **_args())
            except Exception as exc:  # noqa: BLE001
                hint.setText(str(exc))
                return
            hint.setText(
                f"将删除 {seen['exchange']}.{seen['symbol']} 共 {seen['count']} 笔"
                f"（{seen['start'] or '起'} ~ {seen['end'] or '止'}）。"
                "确认后不可恢复，请再点下面的删除。"
            )

        def _do_delete() -> None:
            try:
                seen = preview_purge_ticks(database=settings["database"], **_args())
            except Exception as exc:  # noqa: BLE001
                error(dialog, "还不能删", str(exc))
                return
            if int(seen.get("count") or 0) <= 0:
                info(dialog, "没有可删的", "按现在的条件，库里没有匹配的 tick。")
                return
            if not confirm(
                dialog,
                "确认删除",
                f"将删除 {seen['exchange']}.{seen['symbol']} 共 {seen['count']} 笔。\n"
                "对应历史 csv 和续传标记也会清掉，然后才能重新下载。不可恢复。",
                ok_text="删除",
                cancel_text="取消",
            ):
                return
            try:
                result = purge_ticks(
                    self.context.root_dir,
                    database=settings["database"],
                    history_dir=settings["out_dir"],
                    also_synth_bars=bool(synth_check.isChecked()),
                    **_args(),
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("删除本地tick失败")
                error(dialog, "删除失败", str(exc))
                return
            bars = result.get("synth_bars") or {}
            msg = (
                f"已删除 {result['exchange']}.{result['symbol']} {result['deleted']} 笔。"
                f"续传忘掉 {result.get('manifest_cleared') or 0} 块，"
                f"csv 删掉 {len(result.get('csv_deleted') or [])} 个。"
            )
            if bars.get("clean_deleted") or bars.get("raw_deleted"):
                msg += (
                    f" 合成K线删了清洗 {bars.get('clean_deleted') or 0} 根、"
                    f"原样 {bars.get('raw_deleted') or 0} 根。"
                )
            locked = list(result.get("csv_locked") or [])
            if locked:
                msg += (
                    "\n有 csv 正被占用，请关掉后再删一次，否则重下仍可能跳过：\n"
                    + "\n".join(locked)
                )
            self._dm_write(f"删除本地tick {msg.replace(chr(10), ' ')}")
            self._refresh_tick_card()
            info(dialog, "已删除" if not locked else "库已删，csv 还被占用", msg)
            if not locked:
                dialog.accept()

        buttons = QHBoxLayout()
        preview_btn = QPushButton("先看要删多少")
        preview_btn.setObjectName("Ghost")
        preview_btn.clicked.connect(_preview)
        buttons.addWidget(preview_btn)
        buttons.addStretch(1)
        delete_btn = QPushButton("确认删除")
        delete_btn.setObjectName("Danger")
        delete_btn.clicked.connect(_do_delete)
        buttons.addWidget(delete_btn)
        box.addLayout(buttons)
        dialog.exec()
