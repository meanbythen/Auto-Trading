"""Top status cards, health notes, position summaries, and periodic status refresh."""

from __future__ import annotations

from datetime import date
from typing import Any

from loguru import logger
from src.data.periods import period_label
from src.ui import theme as T
from src.ui.app_common import ENGINE_LABELS, format_exec_card
import customtkinter as ctk


def symbol_card_text(current: str, scan_symbols: list[str]) -> str:
    """多品种时状态卡显示扫描清单，单品种仍显示当前选中的关注品种。"""
    names = [str(item).strip() for item in (scan_symbols or []) if str(item).strip()]
    if len(names) <= 1:
        return current
    text = " / ".join(names[:2])
    if len(names) > 2:
        text += f" 等{len(names)}个"
    return text


def reconcile_needs_human(rec: dict[str, Any] | None) -> bool:
    """
    程序持仓卡下的「接管持仓 / 不接管持仓」要不要点亮。

    本程序自己的成交回报会直接改账本，按钮保持灰色。
    只有柜台多出来或账本多出来（又不是刚成交）才变红。
    """
    rec = rec if isinstance(rec, dict) else {}
    if any(str(item).strip() for item in (rec.get("unclaimed") or [])):
        return True
    if any(str(item).strip() for item in (rec.get("phantom") or [])):
        return True
    return False


class DashboardMixin:
    """Methods mixed into AutoTradingApp; UI state remains on the app instance."""

    def _make_stat_card(self, parent: ctk.CTkFrame, col: int, title: str, value: str) -> ctk.CTkLabel:
        """做顶部的一张状态卡。宽度由列的比例决定，文字在卡片里面换行，不把旁边的卡片挤窄。"""
        # 宽高只给一个很小的起点。真正的宽由上面的列比例拉开，高由里面的字撑开。
        # 不写的话，卡片会按默认 200 像素去抢宽度，窗口一窄就会被挤变形。
        card = ctk.CTkFrame(
            parent,
            fg_color=T.BG_PANEL,
            corner_radius=14,
            border_width=1,
            border_color=T.BORDER,
            width=40,
            height=36,
        )
        # nsew：同一行一样高，某一张换成两行字时，旁边的卡不会显得矮一截。
        card.grid(row=0, column=col, sticky="nsew", padx=(0 if col == 0 else 4, 0))
        # 宽高写小。不写的话这一行会按默认 200 像素把整张状态卡撑高。
        title_row = ctk.CTkFrame(card, fg_color="transparent", width=20, height=16)
        title_row.pack(fill="x", padx=10, pady=(10, 0))
        ctk.CTkLabel(title_row, text=title, font=T.FONT_SMALL, text_color=T.TEXT_DIM).pack(side="left")
        # 日期放在「运行状态」这张卡的右上角。这张卡本来就在说现在，标题又短，不会把心跳时间挤成两行。
        if col == 0:
            self.card_date = ctk.CTkLabel(
                title_row, text=date.today().isoformat(), font=T.FONT_SMALL, text_color=T.TEXT_DIM,
            )
            self.card_date.pack(side="right")
        val = ctk.CTkLabel(
            card,
            text=value,
            font=T.FONT_TITLE,
            text_color=T.TEXT,
            anchor="w",
            justify="left",
            width=40,
            wraplength=160,
        )
        bottom = (4, 4) if col == 5 else (4, 10)
        val.pack(anchor="w", fill="x", padx=10, pady=bottom)
        if col == 5:
            self._mount_position_lot_buttons(card)
        self._status_card_frames.append(card)
        return val

    def _mount_position_lot_buttons(self, card: ctk.CTkFrame) -> None:
        """程序持仓卡底下两颗按钮：接管=收进策略并挂止损；不接管=只记账不管理。"""
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=8, pady=(0, 8))
        kw = {
            "height": 22,
            "font": T.FONT_SMALL,
            "text_color_disabled": T.DANGER_TEXT_DISABLED,
        }
        self.btn_claim_lots = ctk.CTkButton(
            row,
            text="接管持仓",
            command=self._on_claim_lots,
            **kw,
        )
        self.btn_reject_lots = ctk.CTkButton(
            row,
            text="不接管持仓",
            command=self._on_reject_lots,
            **kw,
        )
        self.btn_claim_lots.pack(side="left", expand=True, fill="x", padx=(0, 4))
        self.btn_reject_lots.pack(side="left", expand=True, fill="x")
        self._set_lot_reconcile_buttons(False)

    def _set_lot_reconcile_buttons(self, active: bool) -> None:
        """有对账待办时变红可点，平时灰色不可点，不要突然蹦出来。"""
        claim = getattr(self, "btn_claim_lots", None)
        reject = getattr(self, "btn_reject_lots", None)
        if claim is None or reject is None:
            return
        if active:
            color, hover, text, state = T.DANGER, T.DANGER_HOVER, T.DANGER_TEXT, "normal"
        else:
            color, hover, text, state = T.DANGER_MUTED, T.DANGER_MUTED, T.DANGER_TEXT_DISABLED, "disabled"
        for btn in (claim, reject):
            btn.configure(
                state=state,
                fg_color=color,
                hover_color=hover,
                text_color=text,
            )


    def _fit_status_card_text(self, _event: object = None) -> None:
        """窗口变宽或变窄时，让每张卡里的字按卡片实际宽度换行。"""
        labels = (
            self.card_mode,
            self.card_engine,
            self.card_timeframe,
            self.card_exec,
            self.card_symbols,
            self.card_position,
        )
        for card, label in zip(self._status_card_frames, labels):
            width = card.winfo_width()
            if width < 80:
                continue
            # 左右各留 10 像素。界面有屏幕放大时，换行宽度要先换回未放大的像素，否则字会画出边框。
            inner = max(80, width - 20)
            wrap = int(round(card._reverse_widget_scaling(inner)))
            current = int(label.cget("wraplength") or 0)
            if abs(current - wrap) > 4:
                label.configure(wraplength=wrap)


    def _status_legs(self, snap: dict[str, Any], running: bool) -> list[dict[str, str]]:
        """状态栏用：运行中优先用实际腿快照；未运行用当前界面上的组合腿。"""
        if running:
            rows = snap.get("legs")
            if isinstance(rows, list) and len(rows) >= 2:
                return [dict(row) for row in rows if isinstance(row, dict)]
            # 运行中的快照才是准的；不要拿还没保存的界面腿覆盖实际运行状态。
            return []
        try:
            rows = self._legs_from_ui()
        except Exception:  # noqa: BLE001
            return []
        if len(rows) >= 2:
            return rows
        return []

    def _leg_engine_text(self, legs: list[dict[str, str]]) -> str:
        """一条腿一行：合约 + 引擎中文名；周期放在下一张卡，避免这里过长。"""
        lines: list[str] = []
        for leg in legs:
            symbol = str(leg.get("symbol") or "").strip()
            engine = str(leg.get("engine") or "").strip()
            label = str(ENGINE_LABELS.get(engine, engine) or engine)
            # 状态卡很窄，去掉「多因子CTA（加权打分）」这类括号说明，只留主名。
            label = label.split("（", 1)[0].strip()
            text = " ".join(part for part in (symbol, label) if part)
            if text:
                lines.append(text)
        return "\n".join(lines)

    def _leg_timeframe_text(self, legs: list[dict[str, str]]) -> str:
        """组合腿周期去重后显示，例如「15分 / 5分」。"""
        labels: list[str] = []
        for leg in legs:
            code = str(leg.get("timeframe") or "").strip()
            if not code:
                continue
            try:
                label = str(period_label(code) or code).replace("分钟", "分")
            except Exception:  # noqa: BLE001
                label = code
            if label and label not in labels:
                labels.append(label)
        return " / ".join(labels)

    def _refresh_status_cards(self) -> None:
        running = self.worker.running
        snap = self.worker.status_snapshot() if running else {}
        # 过了零点也要换成新的一天。这里用的就是换日清零所用的日历日期。
        if hasattr(self, "card_date"):
            self.card_date.configure(text=date.today().isoformat())
        if running and snap.get("heartbeat_at"):
            mode_txt = f"运行中 · 心跳{str(snap['heartbeat_at'])[-8:]}"
            if snap.get("halted"):
                # 节假日表不够只禁开仓，止损还能走；卡片写清楚，避免当成整机死机。
                if str(snap.get("halt_kind") or "") == "holiday_calendar_missing":
                    # 只停开新仓，不是扫描死机。别写成「已熔断」，免得当成回测把柜台打挂。
                    mode_txt = "禁开新仓"
                else:
                    mode_txt = "已熔断"
            # 第二行放本次运行的短号，方便和 events.jsonl / alerts.jsonl 对上。
            short = str(snap.get("run_id") or "")[-6:]
            if short:
                mode_txt = f"{mode_txt}\n#{short}"
            self.card_mode.configure(text=mode_txt, text_color=T.DANGER if snap.get("halted") else T.OK)
        else:
            self.card_mode.configure(
                text="运行中" if running else self._status,
                text_color=T.OK if running else T.TEXT,
            )
        legs = self._status_legs(snap, running)
        if legs:
            self.card_engine.configure(text=self._leg_engine_text(legs), font=T.FONT_BODY)
            self.card_timeframe.configure(
                text=self._leg_timeframe_text(legs) or "-", font=T.FONT_BODY
            )
        else:
            eng = self.engine_var.get()
            self.card_engine.configure(text=ENGINE_LABELS.get(eng, eng), font=T.FONT_TITLE)
            try:
                tf_code = self._period_code(self.tf_var, self.tf_custom_var)
                self.card_timeframe.configure(
                    text=period_label(tf_code) or "-", font=T.FONT_TITLE
                )
            except Exception:  # noqa: BLE001
                self.card_timeframe.configure(text="-", font=T.FONT_TITLE)
        ex = self.exec_var.get()
        exec_txt = format_exec_card(
            ex,
            running=running,
            daily_pnl=snap.get("daily_pnl") if running else None,
            dry_run=bool(snap.get("dry_run") if running else self.dry_var.get()),
            ctp_ready=bool(snap.get("ctp_ready")),
            ctp_user=str(snap.get("ctp_user") or ""),
            ctp_kind=str(snap.get("ctp_kind") or ""),
            ctp_error=str(snap.get("ctp_error") or ""),
        )
        exec_tone = T.TEXT
        if str(ex).lower() == "ctp" and running:
            if snap.get("dry_run"):
                exec_tone = T.TEXT
            elif snap.get("ctp_ready"):
                exec_tone = T.OK
            else:
                exec_tone = T.DANGER
        self.card_exec.configure(text=exec_txt, text_color=exec_tone)
        current = self.watch_choice_var.get().strip()
        if current in ("", "（还没有）"):
            current = self._watch_symbols[0] if self._watch_symbols else "-"
        scan_symbols = list(snap.get("scan_symbols") or []) if running else []
        if not scan_symbols:
            multi_cfg = (self.cfg.get("live") or {}).get("multi_symbol") or {}
            if multi_cfg.get("enabled"):
                scan_symbols = [str(item) for item in (multi_cfg.get("symbols") or [])]
        self.card_symbols.configure(text=symbol_card_text(current, scan_symbols))
        if hasattr(self, "hero_sub"):
            broker = str((self.cfg.get("account") or {}).get("broker") or "期货公司").strip()
            syms = self._watch_symbols
            sym_txt = " / ".join(syms[:3]) + (f" 等{len(syms)}个" if len(syms) > 3 else "")
            dry_txt = "模拟" if self.dry_var.get() else "实盘"
            from src.account.workspace import profile_of

            book_txt = profile_of(root=self.root_dir)["banner"]
            self.hero_sub.configure(
                text=f"{broker} · {sym_txt or '未选品种'} · 当前{dry_txt}（开关在下方控制台） · {book_txt}"
            )
        position_text = self._position_card_text(snap if running else None)
        self.card_position.configure(
            text=position_text,
            text_color=T.TEXT if position_text == "空仓" else T.OK,
        )
        if hasattr(self, "alert_line"):
            # 按配置页现在的日最大亏损读文件：旧限额的熔断行不显示，但这里只读不改文件。
            try:
                now_limit = float(self.max_loss_var.get())
            except (TypeError, ValueError):
                now_limit = None
            alert = None
            alert_tone = T.DANGER
            try:
                from src.ops.alerts import last_alert

                # 只看当前这次运行写的告警；别的进程/测试写进同一文件的不显示。
                alert = last_alert(
                    self.root_dir,
                    max_daily_loss=now_limit,
                    run_id=str(snap.get("run_id") or "") or None,
                )
            except Exception:  # noqa: BLE001
                alert = snap.get("last_alert") if running else None
            if isinstance(alert, dict) and alert.get("message"):
                recovered = bool(alert.get("recovered"))
                suffix = "（已恢复）" if recovered else ""
                alert_text = f"最近告警 {alert.get('ts', '')}  {alert.get('message')}{suffix}"
                if recovered:
                    alert_tone = T.TEXT_DIM
            else:
                alert_text = ""
        else:
            alert_text = ""
            alert_tone = T.DANGER
        # 对账结果：跑着看内存快照，没跑看上次落盘的状态文件。
        rec: dict[str, Any] = {}
        unprotected = False
        if running:
            rec = snap.get("reconcile") or {}
        else:
            try:
                from src.utils.state_store import default_state_path, load_state

                state = load_state(default_state_path(self.root_dir))
                unprotected = bool(state.get("unprotected"))
                rec = state.get("reconcile") or {}
            except Exception:  # noqa: BLE001
                rec = {}
        if not isinstance(rec, dict):
            rec = {}
        unclaimed = [str(item) for item in (rec.get("unclaimed") or []) if str(item).strip()]
        phantom = [str(item) for item in (rec.get("phantom") or []) if str(item).strip()]
        note = ""
        if unclaimed:
            note = "对账：柜台有、程序账没有的持仓 " + "、".join(unclaimed)
        elif phantom:
            note = "对账：账本有、柜台无 " + "、".join(phantom)
        elif rec.get("ok") is False and rec.get("queried") is not False:
            note = "对账：柜台与账本不一致，已暂停相关品种自动交易"
        elif rec.get("queried") is False:
            note = "对账：本轮未查到柜台，暂不修复持仓"
        if note:
            alert_text = (alert_text + "  " if alert_text else "") + note
        if not running and unprotected:
            hint = "退出保护：上次退出时仍有持仓，启动后将先对账"
            alert_text = (alert_text + "  " if alert_text else "") + hint
        health_text = ""
        health_tone = T.TEXT_DIM
        if hasattr(self, "health_line"):
            health = snap.get("health") if running else None
            if not isinstance(health, dict):
                try:
                    from src.ops.health import evaluate_health

                    # 首页也按当前引擎 / 周期 / 品种核对口径，不能拿别的回测误报偏差。
                    watch = self.watch_choice_var.get().strip()
                    if not watch and self._watch_symbols:
                        watch = self._watch_symbols[0]
                    health = evaluate_health(
                        self.root_dir,
                        engine=str(self.engine_var.get() or ""),
                        symbol=watch,
                        timeframe=self._period_code(self.tf_var, self.tf_custom_var),
                        cfg=self.cfg,
                    ).as_dict()
                except Exception:  # noqa: BLE001
                    health = None
            if isinstance(health, dict) and health.get("message"):
                health_text = str(health.get("message") or "")
                health_tone = T.DANGER if health.get("status") == "watch" else T.TEXT_DIM
        dyn_text = ""
        if hasattr(self, "dyn_line"):
            note = snap.get("dynamic") if running else None
            if not note:
                try:
                    from src.risk.dynamic import describe_status, live_equity_and_peak

                    preview = dict(self.cfg)
                    preview_risk = dict(preview.get("risk") or {})
                    preview_risk["dynamic"] = self._dynamic_cfg_from_ui()
                    preview["risk"] = preview_risk
                    equity, peak = live_equity_and_peak(self.root_dir)
                    note = describe_status(preview, equity=equity, peak=peak)
                except Exception:  # noqa: BLE001
                    note = ""
            dyn_text = str(note or "")
        flow = str(snap.get("ctp_flow") or "") if running else ""
        if flow:
            dyn_text = f"{flow}\n{dyn_text}" if dyn_text else flow
        market_notes: list[str] = []
        market = snap.get("market_health") if running else None
        if isinstance(market, dict):
            for row in market.values():
                if not isinstance(row, dict):
                    continue
                age = row.get("signal_bar_age_minutes", row.get("latest_bar_age_minutes"))
                age_text = "未知" if age is None else f"{float(age):.1f}分钟"
                state = str(row.get("issue") or row.get("status") or "未知")
                market_notes.append(
                    f"行情 {row.get('symbol', '')} {row.get('source', '')}/{row.get('period', '')} "
                    f"{state} · K线 {row.get('signal_bar_time') or row.get('latest_bar_time') or '未知'}"
                    f" · 年龄 {age_text} · 下载 {row.get('download_ms') or 0}ms"
                    f" · 计算 {row.get('evaluation_ms') or 0}ms"
                )
        if market_notes:
            market_text = "\n".join(market_notes)
            dyn_text = f"{market_text}\n{dyn_text}" if dyn_text else market_text
        if running and snap.get("orders_paused"):
            alert_text = (alert_text + "  " if alert_text else "") + "已暂停开新仓，止损和清仓仍会发"
        self._show_status_notes(alert_text, health_text, health_tone, dyn_text, rec=rec, alert_tone=alert_tone)
        # 对账按钮：有待办、手工不接管仓，或选中品种柜台/程序不一致时点亮。
        manual = (snap or {}).get("manual_holdings") or {}
        positions = (snap or {}).get("positions") or {}
        broker = {
            str(name).strip().lower(): int(value or 0)
            for name, value in (rec.get("broker") or {}).items()
        }
        selected = str(self._config_symbol_now() or "").strip().lower()
        selected_needs = False
        if selected and int(broker.get(selected, 0)) != 0:
            at_broker = int(broker[selected])
            side = "long" if at_broker > 0 else "short"
            volume = abs(at_broker)
            row = next(
                (
                    value
                    for symbol, value in positions.items()
                    if str(symbol).strip().lower() == selected
                ),
                None,
            )
            held_side = str((row or {}).get("side") or "flat") if isinstance(row, dict) else "flat"
            held_volume = int((row or {}).get("volume") or 0) if isinstance(row, dict) else 0
            selected_needs = held_side != side or held_volume != volume
        self._set_lot_reconcile_buttons(
            reconcile_needs_human(rec) or bool(manual) or selected_needs
        )
        # 跑着：左边停止常驻，右边暂停/恢复报单。没跑：只能点启动。
        if running:
            paused = bool(snap.get("orders_paused"))
            self.btn_start.configure(
                state="normal",
                text="停止常驻",
                fg_color=T.DANGER,
                hover_color=T.DANGER_HOVER,
                text_color=T.DANGER_TEXT,
                command=self._on_halt_resident,
            )
            self.btn_stop.configure(
                state="normal",
                text="恢复报单" if paused else "暂停报单",
                fg_color=T.ACCENT if paused else T.DANGER,
                hover_color=T.ACCENT_HOVER if paused else T.DANGER_HOVER,
                text_color=T.ACCENT_ON if paused else T.DANGER_TEXT,
            )
        else:
            self.btn_start.configure(
                state="normal",
                text="启动常驻",
                fg_color=T.ACCENT,
                hover_color=T.ACCENT_HOVER,
                text_color=T.ACCENT_ON,
                command=self._on_start,
            )
            self.btn_stop.configure(
                state="disabled",
                text="暂停报单",
                fg_color=T.DANGER_MUTED,
                text_color_disabled=T.DANGER_TEXT_DISABLED,
            )
        # 运行页只补顶部没有的周期和开关。策略、通道、品种已经在状态栏。
        if hasattr(self, "route_summary"):
            bits = [
                f"信号{period_label(self._period_code(self.tf_var, self.tf_custom_var))}",
                f"止损{period_label(self._period_code(self.trail_var, self.trail_custom_var))}",
            ]
            self.route_summary.configure(text=" · ".join(bits))


    def _fit_status_note_wrap(self, _event: Any = None) -> None:
        """窗口拉宽时，三行提示跟着折行，避免字跑出右边缘。"""
        box = getattr(self, "status_notes", None)
        if box is None:
            return
        width = max(240, int(box.winfo_width() or 0) - 4)
        for name in ("alert_line", "health_line", "dyn_line"):
            label = getattr(self, name, None)
            if label is not None:
                label.configure(wraplength=width)


    def _show_status_notes(
        self,
        alert_text: str,
        health_text: str,
        health_tone: str,
        dyn_text: str,
        rec: dict[str, Any] | None = None,
        alert_tone: str = "",
    ) -> None:
        """
        有字才占一行。三句都可能很长，不并成一行，免得挤成看不清的一段。

        只有实际内容变化时才 pack_forget/pack——每轮都重排整窗几何很重，
        1.25Hz 持续触发会拖慢常驻挂机时 UI 响应。
        """
        if not hasattr(self, "alert_line"):
            return
        width = 900
        box = getattr(self, "status_notes", None)
        if box is not None:
            width = max(240, int(box.winfo_width() or 0) - 4) or 900
        rows = (
            (self.alert_line, (alert_text or "").strip(), alert_tone or T.DANGER),
            (self.health_line, (health_text or "").strip(), health_tone or T.TEXT_DIM),
            (self.dyn_line, (dyn_text or "").strip(), T.TEXT_DIM),
        )
        # 先把新文本写进 label（不管当前显示状态），方便下面比对
        for label, text, color in rows:
            label.configure(text=text, text_color=color, wraplength=width, height=18)
        # 只在显示/隐藏或颜色变化时动布局
        for label, _, _ in rows:
            shown = bool(label.winfo_manager())
            should_show = bool(label.cget("text"))
            if shown == should_show:
                continue
            if shown:
                label.pack_forget()
            else:
                label.pack(fill="x", pady=0)
        # 对账按钮长在持仓卡上，平时灰、有待办才红，不再从告警行蹦出来。
        self._set_lot_reconcile_buttons(reconcile_needs_human(rec))


    def _auto_paint_ctp_fund_panel(self) -> None:
        """启动常驻后，账户分析的 CTP 资金面板直接读 runner.trader 的缓存，不用开交易台。

        runner._maybe_broker_heartbeat 每 30 秒刷一次柜台数据进 trader.last_broker_snapshot，
        这里只读缓存、不发新 query。节流：距离上次面板更新超过 10 秒才真正重画。
        """
        import time as _t

        from src.account.workspace import is_ctp_book, load_active_id

        if getattr(self, "_ctp_fund_panel_last_paint", 0) + 10 > _t.time():
            return
        if not is_ctp_book(load_active_id(self.root_dir)):
            return
        worker = getattr(self, "worker", None)
        if worker is None or not getattr(worker, "running", False):
            return
        bot = getattr(worker, "bot", None)
        if bot is None:
            return
        trader = getattr(bot, "trader", None)
        if trader is None:
            return
        snap = getattr(trader, "last_broker_snapshot", None)
        if not isinstance(snap, dict) or not snap:
            return
        try:
            from src.account.signal_book import load_book

            book = load_book(self.root_dir)
            if book is None:
                return
            old_snap = book.get("ctp_snapshot") if isinstance(book, dict) else None
            # 只有 trader 缓存比账本里的新，才写回去（避免频繁写文件）
            if isinstance(old_snap, dict):
                old_time = str(old_snap.get("time") or "")
                new_time = str(snap.get("time") or "")
                if old_time and new_time and old_time >= new_time:
                    # runner 还没刷新数据，账本里的已经是最新了——仍重画面板（值没变但保险）
                    pass
            self._paint_ctp_fund_panel(book)
            self._paint_account_hint()
            self._ctp_fund_panel_last_paint = _t.time()
        except Exception:  # noqa: BLE001
            # 账户分析相关文件缺失或账本被锁：静默跳过，不影响主心跳链
            pass

    def _position_card_text(self, snap: dict[str, Any] | None) -> str:
        """
        顶部「程序持仓」的字。

        常驻开着时用内存里的仓，这样刚下完单马上能看见。
        没开常驻时读 data/bot_state.json，关掉再打开也能看到上次记下的仓。
        """
        from src.utils.state_store import default_state_path, format_position_text, load_state

        positions = (snap or {}).get("positions") if snap else None
        manual = (snap or {}).get("manual_holdings") if snap else None
        if positions is None or manual is None:
            try:
                state = load_state(default_state_path(self.root_dir)) if not snap else {}
            except Exception:  # noqa: BLE001
                state = {}
            if positions is None:
                positions = state.get("positions") or {}
            if manual is None:
                manual = state.get("manual_holdings") or {}
        text = format_position_text(positions)
        if isinstance(manual, dict) and manual:
            suffix = "不接管 " + format_position_text(manual)
            return f"{text}\n{suffix}" if text and text != "空仓" else suffix
        return text


    def _tick(self) -> None:
        """每 2s 刷状态卡和账户余额。内部任何一步异常都不能让心跳链断掉。

        原来 800ms 一刷，每轮都读 profile_of / last_alert / evaluate_health / live_equity_and_peak，
        常驻挂机时 1.25Hz 磁盘读；pack_forget/pack 还触发整窗几何重算。
        状态卡 2 秒刷一次足够跟持仓、心跳；文件读只在常驻没跑时才发生，频率已经自然很低。
        """
        if self._closing:
            return
        try:
            self._refresh_status_cards()
        except Exception as exc:  # noqa: BLE001
            logger.warning("状态卡刷新跳过一轮: {}", exc)
        try:
            self._pull_signal_balance()
        except Exception as exc:  # noqa: BLE001
            logger.warning("账户余额刷新跳过一轮: {}", exc)
        try:
            self._refresh_tick_card()
        except Exception as exc:  # noqa: BLE001
            logger.debug("tick 卡片刷新跳过一轮: {}", exc)
        # CTP 账本 + 常驻开着：账户分析柜台资金面板跟随 runner 已刷好的缓存。
        # runner._maybe_broker_heartbeat 每 30s 刷一次柜台，这里读 last_broker_snapshot，
        # 不发新 query，也不抢 runner 的查询节流。UI 每 2s tick 一次但只有账本/运行中才进。
        try:
            self._auto_paint_ctp_fund_panel()
        except Exception:  # noqa: BLE001
            logger.debug("CTP 面板自动刷新跳过一轮")
        finally:
            if not self._closing:
                try:
                    self._tick_after_id = self.after(2000, self._tick)
                except Exception:  # noqa: BLE001
                    pass

