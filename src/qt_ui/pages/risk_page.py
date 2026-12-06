"""交易 -> 风控管理：全局资金配额、日亏、凯利、动态减仓与下单频率。

只改组合级风控，策略腿自己的风控模块仍归「交易配置」管。
"""

from __future__ import annotations

import copy
import time
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QDoubleValidator
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.qt_ui.widgets.dialogs import wrap_slot
from src.qt_ui.context import AppContext
from src.qt_ui.widgets.card import Card, FormGrid
from src.risk import dynamic as dynamic_mod
from src.risk.kelly import (
    FRACTION_LABELS,
    SOURCE_AUTO,
    SOURCE_MANUAL,
    fraction_from_label,
    label_from_fraction,
    parse_payoff,
    parse_win_rate,
    read_manual_factors,
    status_text,
    win_rate_pct_display,
)
from src.risk.sizing import DEFAULT_MARGIN_USAGE_PCT


class RiskPage(QWidget):
    """全局风控设置页。"""

    def __init__(self, context: AppContext, window: QWidget | None = None) -> None:
        super().__init__()
        self.context = context
        self.window = window
        self._dirty = False
        self._loading = False
        self._kelly_live_cache: tuple[float, str] | None = None
        self._build_ui()
        self.reload()

    # ---------- 界面 ----------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(10)

        bar = QHBoxLayout()
        self.status = QLabel("全局风控只在这里改；策略腿自己的「风控」模块仍在交易配置里")
        self.status.setObjectName("CardNote")
        bar.addWidget(self.status, 1)
        reload_btn = QPushButton("重新载入")
        reload_btn.setObjectName("Ghost")
        reload_btn.clicked.connect(self.reload)
        bar.addWidget(reload_btn)
        save_btn = QPushButton("保存风控配置")
        save_btn.setObjectName("Primary")
        save_btn.clicked.connect(lambda: self.save())
        bar.addWidget(save_btn)
        root.addLayout(bar)

        tabs = QTabWidget()

        # ---- Tab 0：原有配置（资金/凯利/动态减仓/下单频率） ----
        tab0 = QWidget()
        tab0_layout = QVBoxLayout(tab0)
        tab0_layout.setContentsMargins(4, 4, 4, 4)
        tab0_scroll = QScrollArea()
        tab0_scroll.setWidgetResizable(True)
        tab0_scroll.setFrameShape(QFrame.NoFrame)
        tab0_body = QWidget()
        tab0_body_layout = QVBoxLayout(tab0_body)
        tab0_body_layout.setContentsMargins(0, 0, 8, 0)
        tab0_body_layout.setSpacing(10)
        tab0_body_layout.addWidget(self._build_sizing_card())
        tab0_body_layout.addWidget(self._build_portfolio_risk_card())
        tab0_body_layout.addWidget(self._build_kelly_card())
        tab0_body_layout.addWidget(self._build_dynamic_card())
        tab0_body_layout.addWidget(self._build_orders_card())
        tab0_body_layout.addStretch(1)
        tab0_scroll.setWidget(tab0_body)
        tab0_layout.addWidget(tab0_scroll, 1)
        tabs.addTab(tab0, "配置")

        # ---- Tab 1：高级风险分析（只读工具卡） ----
        tab1 = QWidget()
        tab1_layout = QVBoxLayout(tab1)
        tab1_layout.setContentsMargins(4, 4, 4, 4)
        tab1_layout.setSpacing(10)
        tab1_layout.addWidget(self._build_advanced_risk_card())
        tab1_layout.addStretch(1)
        tabs.addTab(tab1, "高级风险分析")

        root.addWidget(tabs, 1)

    def _build_sizing_card(self) -> Card:
        card = Card("资金与仓位", "对所有未单独设置风控的策略腿生效")
        form = FormGrid()
        self.capital = QDoubleSpinBox()
        self.capital.setRange(0, 1e12)
        self.capital.setDecimals(2)
        self.capital.setGroupSeparatorShown(True)
        self.capital.setSuffix(" 元")
        self.capital.valueChanged.connect(self.mark_dirty)
        form.add(
            "初始本金",
            self.capital,
            "估算手数用。实盘对账后会按柜台余额自动改写这里，手填的值会被覆盖",
        )

        self.max_loss = QDoubleSpinBox()
        self.max_loss.setRange(0, 1e12)
        self.max_loss.setDecimals(2)
        self.max_loss.setGroupSeparatorShown(True)
        self.max_loss.setSuffix(" 元")
        self.max_loss.valueChanged.connect(self.mark_dirty)
        form.add("单日最大亏损", self.max_loss, "当日亏损达到该数就停止开新仓；0=不限")

        self.risk_pct = QDoubleSpinBox()
        self.risk_pct.setRange(0, 100)
        self.risk_pct.setDecimals(2)
        self.risk_pct.setSingleStep(0.1)
        self.risk_pct.setSuffix(" %")
        self.risk_pct.valueChanged.connect(self._on_kelly_changed)
        form.add("单笔风险", self.risk_pct, "每笔最多亏资金配额的百分比；止损越远开得越少")

        self.margin_pct = QDoubleSpinBox()
        self.margin_pct.setRange(0, 100)
        # 旧版保证金占用按 float 保存，这里也要能填 62.5 这类小数。
        self.margin_pct.setDecimals(2)
        self.margin_pct.setSingleStep(0.1)
        self.margin_pct.setSuffix(" %")
        self.margin_pct.valueChanged.connect(self.mark_dirty)
        form.add("保证金占用", self.margin_pct, "新仓最多占用资金配额的比例；0=按全部权益")
        card.body().addWidget(form)
        return card

    def _build_portfolio_risk_card(self) -> Card:
        card = Card(
            "组合风控",
            "跨品种、跨腿的组合级风险；单腿风控仍在「资金与仓位」和策略腿页。"
            "组合回测（共享保证金池）和实盘多腿 Runner 都读这里。",
        )
        form = FormGrid()

        self.max_heat_pct = QDoubleSpinBox()
        self.max_heat_pct.setRange(0.0, 100.0)
        self.max_heat_pct.setDecimals(1)
        self.max_heat_pct.setSuffix(" %")
        self.max_heat_pct.setValue(30.0)
        self.max_heat_pct.valueChanged.connect(self.mark_dirty)
        form.add(
            "风险热度上限",
            self.max_heat_pct,
            "组合级：已持仓风险 + 本笔风险占资金%；超了拒开。"
            "0=不限。mode=shared 组合回测撮合和实盘 Runner 都用。",
        )

        self.corr_threshold = QDoubleSpinBox()
        self.corr_threshold.setRange(0.0, 1.0)
        self.corr_threshold.setDecimals(2)
        self.corr_threshold.setSingleStep(0.05)
        self.corr_threshold.setValue(0.70)
        self.corr_threshold.valueChanged.connect(self.mark_dirty)
        form.add(
            "相关性阈值",
            self.corr_threshold,
            "日收益 Pearson |corr| ≥ 该值视为高相关；"
            "mode=shared 撮合时排后或拒开。0.70=期货常用，0.85=严格。",
        )

        self.allowed_slip_ticks = QDoubleSpinBox()
        self.allowed_slip_ticks.setRange(0.0, 50.0)
        self.allowed_slip_ticks.setDecimals(1)
        self.allowed_slip_ticks.setSuffix(" tick")
        self.allowed_slip_ticks.setValue(2.0)
        self.allowed_slip_ticks.valueChanged.connect(self.mark_dirty)
        form.add(
            "滑点余量（回测）",
            self.allowed_slip_ticks,
            "mode=shared 组合回测撮合排序用：预计滑点 ÷ 允许滑点，"
            "余量大的先成交。实盘 CTP 自己处理滑点。",
        )

        card.body().addWidget(form)
        return card

    def _build_kelly_card(self) -> Card:
        card = Card("凯利公式", "可选；打开后由凯利给目标，固定风险仍封顶")
        form = FormGrid()
        self.kelly_enabled = QCheckBox("启用凯利公式")
        self.kelly_enabled.toggled.connect(self._on_kelly_changed)
        form.add("开关", self.kelly_enabled)

        self.kelly_fraction = QComboBox()
        for label in FRACTION_LABELS:
            self.kelly_fraction.addItem(label)
        self.kelly_fraction.currentIndexChanged.connect(self._on_kelly_changed)
        form.add("凯利占用", self.kelly_fraction, "推荐四分之一；全凯利波动很大")

        self.kelly_max = QDoubleSpinBox()
        self.kelly_max.setRange(0.05, 10)
        self.kelly_max.setDecimals(2)
        self.kelly_max.setSingleStep(0.05)
        self.kelly_max.setSuffix(" %")
        self.kelly_max.valueChanged.connect(self._on_kelly_changed)
        form.add("凯利每笔最多", self.kelly_max, "与「单笔风险」取更小值，不能突破固定风险")

        self.kelly_source = QComboBox()
        self.kelly_source.addItems([SOURCE_AUTO, SOURCE_MANUAL])
        self.kelly_source.currentIndexChanged.connect(self._on_kelly_changed)
        form.add("参数来源", self.kelly_source, "自动按每条腿最近净平仓算")

        self.kelly_win = QLineEdit()
        self.kelly_win.setPlaceholderText("如 46")
        self.kelly_win.setValidator(QDoubleValidator(0.0, 100.0, 2, self.kelly_win))
        self.kelly_win.textChanged.connect(self._on_kelly_changed)
        form.add("凯利胜率 %", self.kelly_win, "只在「手填」时生效")

        self.kelly_payoff = QLineEdit()
        self.kelly_payoff.setPlaceholderText("如 1.2")
        self.kelly_payoff.setValidator(QDoubleValidator(0.01, 100.0, 2, self.kelly_payoff))
        self.kelly_payoff.textChanged.connect(self._on_kelly_changed)
        form.add("凯利盈亏比", self.kelly_payoff, "平均盈利 ÷ 平均亏损，不是盈利因子")
        card.body().addWidget(form)

        self.kelly_status = QLabel("")
        self.kelly_status.setObjectName("CardNote")
        self.kelly_status.setWordWrap(True)
        card.body().addWidget(self.kelly_status)
        return card

    def _build_dynamic_card(self) -> Card:
        card = Card("动态减仓", "账户回撤或波动放大时自动少开")
        form = FormGrid()
        self.dyn_enabled = QCheckBox("启用动态减仓")
        self.dyn_enabled.toggled.connect(self.mark_dirty)
        form.add("开关", self.dyn_enabled)

        self.dyn_dd_half = QDoubleSpinBox()
        self.dyn_dd_half.setRange(0.5, 50)
        self.dyn_dd_half.setDecimals(2)
        self.dyn_dd_half.setSuffix(" %")
        self.dyn_dd_half.valueChanged.connect(self.mark_dirty)
        form.add("回撤减半", self.dyn_dd_half, "从账户最高点回落到这里，下一笔手数减半")

        self.dyn_dd_pause = QDoubleSpinBox()
        self.dyn_dd_pause.setRange(0.5, 50)
        self.dyn_dd_pause.setDecimals(2)
        self.dyn_dd_pause.setSuffix(" %")
        self.dyn_dd_pause.valueChanged.connect(self.mark_dirty)
        form.add("回撤停手", self.dyn_dd_pause, "再往下就暂停开新仓；回撤收回来会恢复")

        self.dyn_atr_half = QDoubleSpinBox()
        self.dyn_atr_half.setRange(1.01, 10)
        self.dyn_atr_half.setDecimals(2)
        self.dyn_atr_half.setSuffix(" 倍")
        self.dyn_atr_half.valueChanged.connect(self.mark_dirty)
        form.add(
            "波动几倍减半",
            self.dyn_atr_half,
            "当前波动相对近 20 根中位，默认 1.8 倍；只减半，不暂停",
        )
        card.body().addWidget(form)
        return card

    def _build_orders_card(self) -> Card:
        card = Card("下单频率与保护", "频率和单笔手数上限，所有策略腿共用")
        form = FormGrid()
        self.min_interval = QSpinBox()
        self.min_interval.setRange(0, 86400)
        self.min_interval.setSuffix(" 秒")
        self.min_interval.valueChanged.connect(self.mark_dirty)
        form.add(
            "下单最小间隔",
            self.min_interval,
            "平仓后再开新仓也要等够；止损和收盘清仓不耽误",
        )

        self.max_orders = QSpinBox()
        self.max_orders.setRange(0, 10000)
        self.max_orders.setSuffix(" 单")
        self.max_orders.valueChanged.connect(self.mark_dirty)
        form.add("每日最多下单", self.max_orders, "每日开仓次数上限；0=不限")

        self.max_volume = QSpinBox()
        self.max_volume.setRange(1, 1000)
        self.max_volume.setSuffix(" 手")
        self.max_volume.valueChanged.connect(self.mark_dirty)
        form.add(
            "单笔最大手数",
            self.max_volume,
            "仓位计算时的单笔上限，和风控一起决定手数；不是发单前的额外拦截，默认 20",
        )
        card.body().addWidget(form)
        return card

    # ---------- 高级风险分析（Tab 1，只读工具）----------
    def _build_advanced_risk_card(self) -> Card:
        """多品种组合的高级风险分析：HRP/ERP/FullSummary + 尾部风险预算。

        纯分析工具，不改任何配置；数据来自本地 data/klines/*.@tq_1d.csv。
        """
        card = Card(
            "高级风险分析",
            "多品种组合的风险平价 / 层次风险平价 / CVaR 尾部预算 / VaR / 溃疡指数",
        )
        form = FormGrid()

        # 品种选择：手动填 CSV 名（如 "bu2701, fu2701, ag"），自动补 @tq_1d.csv
        self.adv_symbols = QLineEdit("bu2701, fu2701, ag")
        self.adv_symbols.setPlaceholderText("逗号分隔的品种 CSV 名（data/klines/<name>@tq_1d.csv）")
        form.add("品种列表", self.adv_symbols)

        # 分析类型（4 选 1）
        self.adv_analysis = QComboBox()
        self.adv_analysis.addItem("HRP 层次风险平价权重", "hrp")
        self.adv_analysis.addItem("ERP 等风险贡献权重", "erp")
        self.adv_analysis.addItem("尾部 CVaR 风险预算", "cvar_budget")
        self.adv_analysis.addItem("单品种完整风险报告", "summary")
        form.add("分析类型", self.adv_analysis)

        # 置信度（VaR/CVaR）
        self.adv_confidence = QDoubleSpinBox()
        self.adv_confidence.setRange(0.50, 0.99)
        self.adv_confidence.setDecimals(2)
        self.adv_confidence.setSingleStep(0.01)
        self.adv_confidence.setSuffix("  (95%)")
        self.adv_confidence.setValue(0.95)
        form.add("VaR/CVaR 置信度", self.adv_confidence)

        # CVaR 总预算（tail_risk_budget 用）
        self.adv_budget = QDoubleSpinBox()
        self.adv_budget.setRange(0.001, 0.20)
        self.adv_budget.setDecimals(3)
        self.adv_budget.setSingleStep(0.005)
        self.adv_budget.setSuffix("  (总 CVaR 预算)")
        self.adv_budget.setValue(0.05)
        form.add("尾部风险总预算", self.adv_budget)

        # 计算按钮
        compute_btn = QPushButton("开始计算")
        compute_btn.setObjectName("Primary")
        compute_btn.clicked.connect(self._on_advanced_compute)
        form.add_full(compute_btn)

        # 结果表
        self.adv_table = QTableWidget(0, 0)
        self.adv_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.adv_table.horizontalHeader().setStretchLastSection(True)
        self.adv_table.setAlternatingRowColors(True)
        self.adv_table.setMinimumHeight(200)
        card.body().addWidget(form)
        card.body().addWidget(self.adv_table, 1)
        return card

    def _load_returns(self, symbols_text: str) -> dict[str, Any]:
        """从 data/klines/*.@tq_1d.csv 拉日收益率。返回 {name: pd.Series} + 错误列表。"""
        import pandas as pd
        from pathlib import Path

        result: dict[str, Any] = {"returns": {}, "errors": []}
        root = getattr(self.context, "root_dir", None) or Path.cwd()
        klines_dir = Path(root) / "data" / "klines"
        symbols = [s.strip() for s in symbols_text.split(",") if s.strip()]
        for sym in symbols:
            # 接受 "bu2701" 或 "bu2701@tq_1d.csv" 两种写法
            csv_name = sym if sym.endswith(".csv") else f"{sym}@tq_1d.csv"
            csv_path = klines_dir / csv_name
            if not csv_path.exists():
                result["errors"].append(f"{sym}: 找不到 {csv_name}")
                continue
            try:
                df = pd.read_csv(csv_path, parse_dates=["datetime"])
                if "close" not in df.columns:
                    result["errors"].append(f"{sym}: CSV 缺少 close 列")
                    continue
                close = df.set_index("datetime")["close"].astype(float)
                rets = close.pct_change().dropna()
                if len(rets) < 100:
                    result["errors"].append(f"{sym}: 只有 {len(rets)} 根收益率，太少")
                    continue
                result["returns"][sym] = rets
            except Exception as e:
                result["errors"].append(f"{sym}: {e}")
        return result

    @wrap_slot
    def _on_advanced_compute(self) -> None:
        tab = self.adv_analysis.currentData()
        confidence = float(self.adv_confidence.value())
        budget = float(self.adv_budget.value())
        loaded = self._load_returns(self.adv_symbols.text())
        rets = loaded["returns"]
        if loaded["errors"]:
            self.status.setText(f"⚠️ 加载错误: {'; '.join(loaded['errors'][:3])}")
            self.status.setObjectName("CardNote")
            self.adv_table.setRowCount(0)
            return
        if not rets:
            self.status.setText("⚠️ 没有任何品种数据，请检查 data/klines 目录")
            return

        try:
            self._status_text = "计算中..."
            from src.risk import (
                AdvancedRiskMetrics,
                equal_risk_weights_from_returns,
                hrp_weights,
                inverse_volatility_weights,
                tail_risk_budget,
            )

            sym_order = list(rets.keys())
            # 收益率 DataFrame（对齐 + dropna）
            import pandas as pd

            rets_df = pd.concat(rets, axis=1).dropna()

            if tab in {"hrp", "erp"}:
                # hrp_weights / equal_risk_weights_from_returns / inverse_volatility_weights
                # 全部接受 returns_dict，返回 dict[str, float]
                if tab == "hrp":
                    weights = hrp_weights(rets)
                    title = "HRP 层次风险平价权重"
                else:
                    weights = equal_risk_weights_from_returns(rets)
                    title = "ERP 等风险贡献权重"
                ivp = inverse_volatility_weights(rets)
                rows = []
                for sym in sym_order:
                    rows.append((
                        sym,
                        f"{weights.get(sym, 0.0):.4f}",
                        f"{ivp.get(sym, 0.0):.4f}",
                    ))
                self._fill_table([("品种", ""), (title, ""), ("逆波动(参考)", "")], rows)
                self.status.setText(f"✅ {title} — {len(rets)} 品种，样本 {len(rets_df)} 根")

            elif tab == "cvar_budget":
                budgets = tail_risk_budget(rets, target_cvar_budget=budget, confidence=confidence)
                rows = [(sym, f"{budgets.get(sym, 0.0):.4f}") for sym in sym_order]
                self._fill_table([("品种", ""), (f"CVaR 预算 (总{budget:.1%})", "")], rows)
                self.status.setText(f"✅ 尾部风险预算 — {len(rets)} 品种，置信度 {confidence:.0%}")

            elif tab == "summary":
                arm = AdvancedRiskMetrics()
                rows = []
                for sym in sym_order:
                    r = rets[sym]
                    eq = (1 + r).cumprod()
                    full = arm.full_summary(r, eq, confidence=confidence)
                    rows.append((sym, full))
                # 所有指标名取并集
                all_keys: list[str] = []
                seen = set()
                for _, f in rows:
                    for k in f:
                        if k not in seen:
                            all_keys.append(k)
                            seen.add(k)
                headers = [("品种", "")] + [(k, "") for k in all_keys]
                cells = [
                    (sym,) + tuple(
                        (f"{full[k]:.4%}" if any(x in k for x in ["Vol", "VaR", "CVaR", "max_dd"]) and isinstance(full.get(k), float) else f"{full[k]:.4f}" if isinstance(full.get(k), float) else str(full.get(k)))
                        if k in full else "-"
                        for k in all_keys
                    )
                    for sym, full in rows
                ]
                self._fill_table(headers, cells)
                self.status.setText(f"✅ 完整风险报告 — {len(rets)} 品种")

        except Exception as e:
            self.status.setText(f"⚠️ 计算失败: {e}")
            self.adv_table.setRowCount(0)

    def _fill_table(self, headers: list[tuple[str, str]], rows: list[tuple[Any, ...]]) -> None:
        """headers: [(key, label), ...]  若 label="" 则显示 key；rows: 行数据（tuple 长度 = headers 长度）。"""
        table = self.adv_table
        table.clear()
        table.setColumnCount(len(headers))
        table.setHorizontalHeaderLabels([lbl if lbl else key for key, lbl in headers])
        table.setRowCount(len(rows))
        for ri, row in enumerate(rows):
            for ci, val in enumerate(row):
                item = QTableWidgetItem(str(val))
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight)
                table.setItem(ri, ci, item)
        table.resizeColumnsToContents()

    # ---------- 读写 ----------
    @wrap_slot
    def reload(self) -> None:
        cfg = self.context.cfg or {}
        risk = cfg.get("risk") or {}
        kelly = risk.get("kelly") if isinstance(risk.get("kelly"), dict) else {}
        dyn = dynamic_mod.DynamicExposure.from_config(cfg)

        self._loading = True
        try:
            self.capital.setValue(float(risk.get("capital") or 0))
            self.max_loss.setValue(float(risk.get("max_daily_loss") or 0))
            self.risk_pct.setValue(float(risk.get("risk_per_trade_pct", 0.5)))
            self.margin_pct.setValue(
                float(risk.get("margin_usage_pct", DEFAULT_MARGIN_USAGE_PCT))
            )

            # ── 组合风控字段（60.22.10）──────────────────────────────
            portfolio_risk = risk.get("portfolio") if isinstance(risk.get("portfolio"), dict) else {}
            self.max_heat_pct.setValue(float(portfolio_risk.get("max_heat_pct") or 30.0))
            self.corr_threshold.setValue(float(portfolio_risk.get("corr_threshold") or 0.70))
            backtest = cfg.get("backtest") if isinstance(cfg.get("backtest"), dict) else {}
            self.allowed_slip_ticks.setValue(float(backtest.get("allowed_slip_ticks") or 2.0))

            self.kelly_enabled.setChecked(bool(kelly.get("enabled")))
            self.kelly_fraction.setCurrentText(
                label_from_fraction(kelly.get("fraction", 0.25))
            )
            self.kelly_max.setValue(float(kelly.get("max_f_pct", 1.0)))
            self.kelly_source.setCurrentText(
                SOURCE_AUTO if kelly.get("auto_from_ledger", True) else SOURCE_MANUAL
            )
            win, payoff = read_manual_factors(kelly)
            self.kelly_win.setText(win_rate_pct_display(win))
            self.kelly_payoff.setText("" if payoff is None else f"{payoff:g}")

            self.dyn_enabled.setChecked(bool(dyn.enabled))
            self.dyn_dd_half.setValue(float(dyn.dd_half_pct))
            self.dyn_dd_pause.setValue(float(dyn.dd_pause_pct))
            self.dyn_atr_half.setValue(float(dyn.atr_half_mult))

            self.min_interval.setValue(int(risk.get("min_order_interval_sec", 60)))
            self.max_orders.setValue(int(risk.get("max_orders_per_day", 20)))
            self.max_volume.setValue(self._effective_max_volume(cfg))
        finally:
            self._loading = False
        self._sync_kelly_enabled()
        self._refresh_kelly_status()
        self._dirty = False
        self.status.setText("已载入当前全局风控；修改后点保存，切页也会自动保存")
        self.status.setStyleSheet("color: #8A94A6;")

    def _effective_max_volume(self, cfg: dict[str, Any]) -> int:
        ctp = (cfg.get("trade") or {}).get("ctp") or {}
        try:
            from src.trader.ctp_limits import effective_max_order_volume
            from src.trader.ctp_profile import resolve_ctp_profile

            resolved = resolve_ctp_profile(
                ctp,
                account=cfg.get("account") or {},
                kind=ctp.get("account_kind"),
            )
            return int(
                effective_max_order_volume(
                    ctp.get("max_order_volume"), resolved.get("max_order_volume")
                )
            )
        except Exception:  # noqa: BLE001 - 档案缺失时退回公共值
            try:
                return max(1, int(ctp.get("max_order_volume") or 20))
            except (TypeError, ValueError):
                return 20

    def _kelly_cfg_from_form(self) -> dict[str, Any]:
        risk = self.context.cfg.get("risk") or {}
        old = risk.get("kelly") if isinstance(risk.get("kelly"), dict) else {}
        box = dict(old) if isinstance(old, dict) else {}
        box["enabled"] = bool(self.kelly_enabled.isChecked())
        box["fraction"] = fraction_from_label(self.kelly_fraction.currentText())
        box["max_f_pct"] = max(0.05, min(10.0, float(self.kelly_max.value())))
        box["auto_from_ledger"] = self.kelly_source.currentText() != SOURCE_MANUAL

        rate = parse_win_rate(self.kelly_win.text())
        if rate is None:
            box.pop("win_rate_pct", None)
            box.pop("win_rate", None)
        else:
            box["win_rate_pct"] = round(rate * 100.0, 4)
        payoff = parse_payoff(self.kelly_payoff.text())
        if payoff is None:
            box.pop("payoff", None)
        else:
            box["payoff"] = payoff
        box.pop("snapshot", None)
        box.pop("min_trades", None)
        return box

    def _collect(self) -> dict[str, Any]:
        cfg = copy.deepcopy(self.context.cfg)
        risk = cfg.setdefault("risk", {})
        risk["capital"] = float(self.capital.value())
        risk["max_daily_loss"] = float(self.max_loss.value())
        risk["risk_per_trade_pct"] = float(self.risk_pct.value())
        risk["margin_usage_pct"] = float(self.margin_pct.value())
        risk["min_order_interval_sec"] = int(self.min_interval.value())
        risk["max_orders_per_day"] = int(self.max_orders.value())
        risk["kelly"] = self._kelly_cfg_from_form()
        risk.pop("max_position", None)

        # ── 组合风控字段（60.22.10）──────────────────────────────
        portfolio_risk = risk.setdefault("portfolio", {})
        portfolio_risk["max_heat_pct"] = float(self.max_heat_pct.value())
        portfolio_risk["corr_threshold"] = float(self.corr_threshold.value())
        cfg.setdefault("backtest", {})["allowed_slip_ticks"] = float(self.allowed_slip_ticks.value())

        old_dyn = risk.get("dynamic") if isinstance(risk.get("dynamic"), dict) else {}
        dyn = dict(old_dyn) if isinstance(old_dyn, dict) else {}
        fallback = dynamic_mod.DynamicExposure()
        dyn["enabled"] = bool(self.dyn_enabled.isChecked())
        dyn["dd_half_pct"] = float(self.dyn_dd_half.value())
        dyn["dd_pause_pct"] = float(self.dyn_dd_pause.value())
        dyn["atr_half_mult"] = max(1.01, float(self.dyn_atr_half.value()))
        dyn.setdefault("atr_period", fallback.atr_period)
        dyn.setdefault("atr_lookback", fallback.atr_lookback)
        dyn.setdefault("reduce_held", fallback.reduce_held)
        risk["dynamic"] = dyn

        self._apply_max_volume(cfg, int(self.max_volume.value()))
        return cfg

    @staticmethod
    def _apply_max_volume(cfg: dict[str, Any], volume: int) -> None:
        trade = cfg.setdefault("trade", {})
        ctp = trade.get("ctp") if isinstance(trade.get("ctp"), dict) else {}
        if not isinstance(ctp, dict):
            ctp = {}
            trade["ctp"] = ctp
        value = max(1, min(1000, int(volume)))
        ctp["max_order_volume"] = value
        profiles = ctp.get("ctp_profiles")
        if not isinstance(profiles, dict) or not profiles:
            return
        from src.trader.ctp_profile import profile_name_for_kind

        selected = str(ctp.get("ctp_profile") or "").strip()
        name = (
            selected
            if selected in profiles
            else profile_name_for_kind(ctp, ctp.get("account_kind"))
        )
        item = profiles.get(name)
        if isinstance(item, dict):
            item["max_order_volume"] = value

    # ---------- 保存 ----------
    def mark_dirty(self) -> None:
        if self._loading or self._dirty:
            return
        self._dirty = True
        self.status.setText("有未保存修改：点「保存风控配置」写回；切页会自动保存")
        self.status.setStyleSheet("color: #FF9F0A;")

    @wrap_slot
    def save(self, *, auto: bool = False) -> None:
        try:
            cfg = self._collect()
            self.context.save(cfg)
        except Exception as exc:  # noqa: BLE001
            self.status.setText(f"保存失败：{exc}")
            self.status.setStyleSheet("color: #FF453A;")
            return
        self._dirty = False
        running = self.context.running
        if running:
            try:
                self.context.worker.apply_runtime_config(cfg)
            except Exception as exc:  # noqa: BLE001
                self.status.setText(f"已写入文件，但同步给常驻失败：{exc}")
                self.status.setStyleSheet("color: #FF453A;")
                return
        if auto:
            self.status.setText("离开页面已自动保存到 config/config.yaml")
        elif running:
            self.status.setText("已保存；运行中的常驻已同步手数与频率，下一轮生效")
        else:
            self.status.setText("已保存到 config/config.yaml")
        self.status.setStyleSheet("color: #30D158;")

    def save_if_dirty(self) -> None:
        if self._dirty:
            self.save(auto=True)

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        self.save_if_dirty()
        super().hideEvent(event)

    def on_show(self) -> None:
        if not self._dirty:
            self.reload()

    # ---------- 凯利状态 ----------
    def _on_kelly_changed(self, *_args: object) -> None:
        if self._loading:
            return
        self._kelly_live_cache = None
        self._sync_kelly_enabled()
        self._refresh_kelly_status()
        self.mark_dirty()

    def _sync_kelly_enabled(self) -> None:
        manual = self.kelly_source.currentText() == SOURCE_MANUAL
        for widget in (self.kelly_win, self.kelly_payoff):
            widget.setEnabled(manual)

    def _refresh_kelly_status(self) -> None:
        cfg = {"risk": {"risk_per_trade_pct": float(self.risk_pct.value())}}
        cfg["risk"]["kelly"] = self._kelly_cfg_from_form()
        text = status_text(cfg)
        if cfg["risk"]["kelly"].get("enabled") and cfg["risk"]["kelly"].get(
            "auto_from_ledger", True
        ):
            text += self._kelly_live_text(cfg)
        self.kelly_status.setText(text)

    def _kelly_symbol(self) -> str:
        strategy = self.context.cfg.get("strategy") or {}
        for leg in strategy.get("legs") or []:
            if not isinstance(leg, dict):
                continue
            symbol = str(leg.get("symbol") or "").strip()
            if symbol:
                return symbol
        for item in strategy.get("symbols") or []:
            text = str(item or "").strip()
            if text:
                return text
        trade = self.context.cfg.get("trade") or {}
        return str(trade.get("symbol") or "").strip()

    def _kelly_live_text(self, cfg: dict[str, Any]) -> str:
        now = time.monotonic()
        if self._kelly_live_cache and now - self._kelly_live_cache[0] < 5.0:
            return self._kelly_live_cache[1]
        try:
            text = self._kelly_live_text_now(cfg)
        except Exception:  # noqa: BLE001 - 账本异常不能拖垮风控页
            text = ""
        self._kelly_live_cache = (now, text)
        return text

    def _kelly_live_text_now(self, cfg: dict[str, Any]) -> str:
        from src.account.signal_book import load_book, matched_closes
        from src.risk.kelly import (
            DEFAULT_MIN_SAMPLES,
            DEFAULT_WINDOW,
            full_kelly_f,
            kelly_box,
            summarize_closed_rows,
        )

        box = kelly_box(cfg)
        window = int(box.get("window", DEFAULT_WINDOW) or DEFAULT_WINDOW)
        min_samples = int(box.get("min_samples", DEFAULT_MIN_SAMPLES) or DEFAULT_MIN_SAMPLES)
        symbol = self._kelly_symbol()
        book = load_book(self.context.root_dir)
        rows = matched_closes(book) if book is not None else []
        stats = summarize_closed_rows(rows, symbol, window=window)
        count = int(stats["sample_count"])
        flat = int(stats.get("flat_count", 0) or 0)
        shown = symbol or "本腿"
        note = f"，另有 {flat} 笔打平未计" if flat else ""
        if count < min_samples:
            fixed = float(cfg["risk"].get("risk_per_trade_pct", 1.0) or 0.0)
            max_f = float(box.get("max_f_pct", 10.0) or 10.0)
            return (
                f" ｜ 当前 {shown}：净样本 {count}/{min_samples} 笔{note}，"
                f"暂按固定风险 {min(fixed, max_f):g}%。"
            )
        rate = float(stats["win_rate"])
        payoff = float(stats["payoff"])
        if full_kelly_f(rate, payoff) <= 1e-12:
            fixed = float(cfg["risk"].get("risk_per_trade_pct", 1.0) or 0.0)
            max_f = float(box.get("max_f_pct", 10.0) or 10.0)
            tail = f"负期望，回退固定风险 {min(fixed, max_f):g}%"
        else:
            tail = "正期望"
        return (
            f" ｜ 当前 {shown}：最近 {count} 笔{note}，"
            f"胜率 {rate:.0%}、盈亏比 {payoff:.2f}（{tail}）。"
        )


__all__ = ["RiskPage"]
