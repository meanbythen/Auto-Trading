"""因子挖掘页：从旧版「策略研究 / 因子挖掘」迁移。

左侧填挖掘条件，右侧看研究报告。后台线程拉 K 线、扫因子、写候选池，
结果只通过 context.post_to_main 回主线程；不下单、不改交易配置。
"""

from __future__ import annotations

import threading
from datetime import date, timedelta
from typing import Any

from loguru import logger
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.context import AppContext
from src.qt_ui.models.catalog import period_combo, read_period
from src.qt_ui.pages.research_page import _symbols_from_cfg
from src.qt_ui.widgets.card import Card, FormGrid
from src.qt_ui.widgets.dialogs import error, warn

SCOPE_CURRENT = "只扫当前这个"
SCOPE_ALL = "扫关注名单全部"
GOAL_FACTOR = "因子挖掘"
GOAL_REGIME = "状态识别"
GOAL_ALL = "全流程"
RANGE_OPTIONS = ("全部可用", "最近3天", "最近7天", "最近14天", "自定义")


def _clean_date(raw: str) -> str | None:
    """把界面上的日期收成 YYYY-MM-DD；空字符串表示不限制。"""
    text = str(raw or "").strip().replace("/", "-").replace(".", "-")
    return text or None


def _valid_date(text: str) -> bool:
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def _resolve_range(preset: str, start_raw: str, end_raw: str) -> tuple[str | None, str | None]:
    """把「时间段」选项换成具体起止日期，None 表示不截。"""
    today = date.today()
    if preset == "最近3天":
        return (today - timedelta(days=3)).isoformat(), today.isoformat()
    if preset == "最近7天":
        return (today - timedelta(days=7)).isoformat(), today.isoformat()
    if preset == "最近14天":
        return (today - timedelta(days=14)).isoformat(), today.isoformat()
    if preset == "自定义":
        return _clean_date(start_raw), _clean_date(end_raw)
    return None, None


def _extend_end_for_night(end: str | None, include_night: bool) -> str | None:
    """勾了「含当晚夜盘」时，只把这次取数的结束日往后推一天，不回写日期框。"""
    if not end or not include_night:
        return end
    try:
        day = date.fromisoformat(str(end))
    except ValueError:
        return end
    return (day + timedelta(days=1)).isoformat()


class FactorMiningPage(QWidget):
    """因子挖掘与研究目标执行页。"""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._running = False
        self._build_ui()

    # ------------------------------ 构建 ------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        body = QHBoxLayout()
        body.setSpacing(10)

        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.NoFrame)
        left_host = QWidget()
        left_layout = QVBoxLayout(left_host)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(10)

        left_card = Card(
            "挖掘条件",
            "在历史 K 线上扫因子与后续涨跌的关系；只写研究报告和候选池，不下单。",
        )
        form = FormGrid()

        from src.data.quote_check import SOURCE_LABELS

        self.source = QComboBox()
        self.source.addItems(list(SOURCE_LABELS))
        form.add("行情数据源", self.source)

        self.symbol = QComboBox()
        self.symbol.setMinimumWidth(150)
        form.add("品种", self.symbol)

        self.scope = QComboBox()
        self.scope.addItems([SCOPE_CURRENT, SCOPE_ALL])
        form.add("扫哪些", self.scope)

        self.period = period_combo("15")
        form.add("K线周期", self.period)

        self.range = QComboBox()
        self.range.addItems(list(RANGE_OPTIONS))
        form.add("时间段", self.range)

        self.start = QLineEdit()
        self.start.setPlaceholderText("YYYY-MM-DD，自定义时使用；留空=最早")
        form.add("开始日期", self.start)

        self.end = QLineEdit()
        self.end.setPlaceholderText("YYYY-MM-DD，自定义时使用；留空=最新")
        form.add("结束日期", self.end)

        self.night = QCheckBox("含当晚夜盘（只对本次结束日往后推一天）")
        form.add("含当晚夜盘", self.night)

        self.cross = QCheckBox("多个品种时，至少两个合约都过关才进池")
        form.add("跨品种", self.cross)

        self.goal = QComboBox()
        self.goal.addItems([GOAL_FACTOR, GOAL_REGIME, GOAL_ALL])
        form.add("目标", self.goal)

        left_card.body().addWidget(form)

        row = QHBoxLayout()
        self.run_btn = QPushButton("开始因子挖掘")
        self.run_btn.setObjectName("Primary")
        self.run_btn.clicked.connect(self.run)
        row.addWidget(self.run_btn)
        row.addStretch(1)
        left_card.body().addLayout(row)

        self.status = QLabel("")
        self.status.setObjectName("CardNote")
        self.status.setWordWrap(True)
        left_card.body().addWidget(self.status)
        left_card.body().addStretch(1)

        left_layout.addWidget(left_card)
        left_layout.addStretch(1)
        left_scroll.setWidget(left_host)
        body.addWidget(left_scroll, 2)

        right_card = Card(
            "因子研究报告",
            "每次运行都会在 data/factor_mining/runs/ 下留 report.md 与 results.json。",
        )
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setPlaceholderText("点「开始因子挖掘」后在这里显示报告")
        right_card.body().addWidget(self.output, 1)
        body.addWidget(right_card, 3)

        root.addLayout(body, 1)

    def on_show(self) -> None:
        symbols = _symbols_from_cfg(self.context.cfg)
        current = self.symbol.currentText()
        self.symbol.clear()
        self.symbol.addItems(symbols)
        if current and self.symbol.findText(current) >= 0:
            self.symbol.setCurrentText(current)
        elif symbols:
            self.symbol.setCurrentIndex(0)

    # ------------------------------ 运行 ------------------------------

    def _target_symbols(self) -> list[str]:
        if self.scope.currentText() == SCOPE_CURRENT:
            one = self.symbol.currentText().strip()
            return [one] if one else []
        return [item for item in _symbols_from_cfg(self.context.cfg) if item]

    def run(self) -> None:
        if self._running:
            return
        if self.context.running:
            warn(self, "常驻扫描运行中", "请先停止常驻扫描，再做因子挖掘。")
            return

        symbols = self._target_symbols()
        if not symbols:
            warn(self, "还没有品种", "请先在配置页的关注品种里添加合约。")
            return

        start, end = _resolve_range(self.range.currentText(), self.start.text(), self.end.text())
        for label, value in (("开始日期", start), ("结束日期", end)):
            if value and not _valid_date(value):
                error(self, "日期不对", f"{label}要写成 YYYY-MM-DD，例如 2026-01-01。")
                return
        end = _extend_end_for_night(end, self.night.isChecked())

        from src.data.quote_check import normalize_source

        period = read_period(self.period)
        source = normalize_source(self.source.currentText())
        require_cross = self.cross.isChecked()
        goal = self.goal.currentText()

        cfg = self.context.clone_cfg()
        cfg.setdefault("data", {})["source"] = source

        self._running = True
        self.run_btn.setEnabled(False)
        self.status.setText("正在准备行情并挖掘，请稍候…")
        if goal == GOAL_REGIME:
            self.output.setPlainText("正在识别市场状态，请稍候。这不会改策略。")
        else:
            self.output.setPlainText("正在做因子挖掘，请稍候。这不会下单。")
        self.context.emit_log(f"开始因子挖掘 目标={goal} 品种={','.join(symbols)} 周期={period}")

        def _work() -> None:
            try:
                import json
                from datetime import datetime

                import pandas as pd

                from src.data import KlineProvider
                from src.data.periods import drop_forming_bar
                from src.research.data_requirements import is_specific_contract
                from src.research.pool import load_pool, save_pool
                from src.research.scan import format_scan_report, scan_regularities
                from src.research.styles import advise_styles, format_style_section

                skipped: list[str] = []
                notes: list[str] = []
                bars_by_symbol: dict[str, Any] = {}
                counts: dict[str, int] = {}
                provider = KlineProvider(cfg)

                for name in symbols:
                    try:
                        frame = provider.fetch(
                            name, period, keep_history=True, start=start, end=end
                        )
                        frame = drop_forming_bar(frame)
                        if frame is None or len(frame) == 0:
                            skipped.append(f"{name}：没有 K 线")
                            continue
                        if not is_specific_contract(name):
                            # 主力连续换月时持仓量会跳变，宁可不算 OI，也不拿错数。
                            frame = frame.drop(columns=["oi"], errors="ignore")
                            notes.append(f"{name} 不是具体合约，本次不算持仓量因子")
                        if start:
                            frame = frame[frame.index >= pd.Timestamp(start)]
                        if end:
                            frame = frame[frame.index < pd.Timestamp(end) + pd.Timedelta(days=1)]
                        if frame is None or len(frame) == 0:
                            skipped.append(f"{name}：这段日期没有 K 线")
                            continue
                        bars_by_symbol[name] = frame
                        counts[name] = int(len(frame))
                    except Exception as exc:  # noqa: BLE001 - 单个品种失败不拖垮整页
                        logger.warning("因子挖掘拉行情失败 {}: {}", name, exc)
                        skipped.append(f"{name}：{exc}")

                items: list[Any] = []
                diagnostics: dict[str, Any] = {}
                if goal != GOAL_REGIME:
                    previous = load_pool(self.context.root_dir).get("items") or []
                    items = scan_regularities(
                        bars_by_symbol,
                        require_cross_symbol=require_cross,
                        previous=previous,
                        cfg=cfg,
                        period=period,
                        record=True,
                        diagnostics=diagnostics,
                    )
                    advice = advise_styles(items)
                    pool_path = save_pool(
                        self.context.root_dir,
                        items,
                        extra={"style_advice": advice.to_dict()},
                    )
                    text = format_scan_report(
                        items,
                        symbols=symbols,
                        bars=counts,
                        skipped=skipped,
                        style_text=format_style_section(advice),
                        notes=notes,
                        diagnostics=diagnostics,
                    )
                    text += f"\n候选池  {pool_path}"
                else:
                    text = "状态识别完成（这不是买卖点，挖掘层不会下单）\n"
                    text += "品种  " + ("、".join(counts) if counts else "无") + "\n"
                    if notes:
                        text += "提示：" + "；".join(notes) + "\n"
                    if skipped:
                        text += "没读成的品种：" + "；".join(skipped) + "\n"

                if goal in (GOAL_REGIME, GOAL_ALL):
                    from src.research.regimes import (
                        fit_regimes,
                        format_regime_report,
                        save_regimes,
                    )

                    blocks: list[str] = []
                    for name, frame in bars_by_symbol.items():
                        try:
                            regime = fit_regimes(frame)
                        except Exception as exc:  # noqa: BLE001
                            blocks.append(f"\n{name}：状态识别跳过（{exc}）")
                            continue
                        save_regimes(self.context.root_dir, regime, symbol=name)
                        blocks.append(f"\n【{name}】" + format_regime_report(regime))
                    text += "\n".join(blocks) if blocks else "\n状态识别没有可用的数据。"

                # 每次研究留一个可回看的目录：报告原文 + 结构化结果。
                run_dir = (
                    self.context.root_dir
                    / "data"
                    / "factor_mining"
                    / "runs"
                    / datetime.now().strftime("%Y%m%d_%H%M%S")
                )
                run_dir.mkdir(parents=True, exist_ok=True)
                text += f"\n研究运行目录  {run_dir}"
                (run_dir / "report.md").write_text(text, encoding="utf-8")
                payload = {
                    "goal": goal,
                    "symbols": list(counts),
                    "period": period,
                    "diagnostics": diagnostics,
                    "items": [item.to_dict() for item in items],
                }
                (run_dir / "results.json").write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2, default=str),
                    encoding="utf-8",
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("因子挖掘失败")
                message = str(exc)
                self.context.post_to_main(lambda: self._finish_error(message))
                return

            self.context.post_to_main(lambda: self._finish(text, len(items)))

        threading.Thread(target=_work, name="QtFactorMining", daemon=True).start()

    def _finish(self, text: str, count: int) -> None:
        self._running = False
        self.run_btn.setEnabled(True)
        self.output.setPlainText(text)
        self.status.setText(f"研究完成，过关 {count} 条" if count else "研究完成")
        self.context.emit_log(f"因子挖掘完成 过关{count}条")

    def _finish_error(self, message: str) -> None:
        self._running = False
        self.run_btn.setEnabled(True)
        self.output.setPlainText(f"因子挖掘失败：\n{message}")
        self.status.setText("因子挖掘失败")
        self.context.emit_log(f"因子挖掘失败: {message}")
