"""
全流程优化编排层（对应操作手册 Part 0~7）

8 步串行，每步独立可恢复，拦截时自动给出应对方案。
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from loguru import logger


from src.backtest.rollover import dispatch_backtest
from src.backtest.optimizer import optimize_strategy, save_optimization_report
from src.research.filter_combo import (
    run_filter_combos,
    build_per_symbol_recommendations,
    format_filter_combo_table,
)
from src.utils.config_assemble import load_runtime_config, save_runtime_config


PIPELINE_VERSION = "1.0"


STEP_NAMES = [
    "0 恢复出厂参数",
    "1 基线回测",
    "2 参数优化",
    "3 过滤器组合实验",
    "4 因子挖掘",
    "5 稳健性检验",
    "6 组合验证",
    "7 写入配置 + 报告",
]


# ─── 拦截应对方案 ───────────────────────────────────────

def _analyze_diagnosis(result: dict[str, Any]) -> list[dict[str, Any]]:
    """从各步结果里诊断拦截项，返回应对方案列表。

    返回格式: [{"item": str, "current": str, "threshold": str,
                "severity": "info|warn|block", "suggestion": str}]
    """
    diagnosis: list[dict[str, Any]] = []

    # Part 2: optimize_last.json 里的过拟合 / 评估 —— 按品种遍历
    opt_by_sym = result.get("optimize") or {}
    for sym, opt_info in opt_by_sym.items():
        overfit = opt_info.get("overfit") or {}
        dsr = overfit.get("dsr") or {}
        pbo = overfit.get("pbo") or {}

        # PBO
        if not pbo.get("skipped"):
            pbo_val = float(pbo.get("pbo") or 0)
            if pbo_val >= 0.5:
                diagnosis.append({
                    "item": f"PBO ({sym})",
                    "current": f"{pbo_val:.3f}",
                    "threshold": "≤ 0.5",
                    "severity": "block",
                    "suggestion": "过拟合概率极高 → 把深度从「标准」降为「轻量」，缩窄参数搜索网格",
                })
            elif pbo_val >= 0.35:
                diagnosis.append({
                    "item": f"PBO ({sym})",
                    "current": f"{pbo_val:.3f}",
                    "threshold": "≤ 0.35",
                    "severity": "warn",
                    "suggestion": "过拟合风险偏高 → 考虑减少 trials 或缩小搜索空间",
                })
            else:
                diagnosis.append({
                    "item": f"PBO ({sym})",
                    "current": f"{pbo_val:.3f}",
                    "threshold": "≤ 0.35",
                    "severity": "info",
                    "suggestion": "过拟合概率可接受",
                })

        # DSR
        dsr_val = float(dsr.get("dsr") or 0)
        softened = bool(dsr.get("softened"))
        if softened:
            diagnosis.append({
                "item": f"DSR ({sym})",
                "current": f"{dsr_val:.3f}（已软过）",
                "threshold": "≥ 0.95",
                "severity": "info",
                "suggestion": "PBO 已通过，DSR 降级为警告（中低频策略检验段 T 天然少）",
            })
        elif dsr_val <= 0.95:
            diagnosis.append({
                "item": f"DSR ({sym})",
                "current": f"{dsr_val:.3f}",
                "threshold": "≥ 0.95",
                "severity": "block",
                "suggestion": "DSR 不显著 → 建议启用 PBO soft-pass DSR；或用 --dsr-gate 调阈值",
            })

        # 回撤 & 检验效率 —— 从 accept_reason 里解析
        reason = str(opt_info.get("accept_reason") or "")
        if "最大回撤" in reason:
            # 尽量提取回撤数值
            import re

            m = re.search(r"最大回撤[^\d]*([\d.]+)", reason)
            val = m.group(1) if m else "—"
            diagnosis.append({
                "item": f"训练段最大回撤 ({sym})",
                "current": reason.split("最大回撤")[1][:80].strip() if m else val,
                "threshold": "< 30%（评估红线）",
                "severity": "warn",
                "suggestion": "回撤偏高但不硬拦——建议：1) 增加资金额度或缩仓控制；"
                              "2) per_symbol 关 SAR (use_sar=False)；"
                              "3) 加 slope+adx 过滤器；4) stop_atr_mult 从 2.5 降到 2.0",
            })

        if "检验效率" in reason:
            diagnosis.append({
                "item": f"检验效率 ({sym})",
                "current": reason.split("检验效率")[1][:60].strip(),
                "threshold": "≥ 0.30",
                "severity": "warn",
                "suggestion": "训练赚法在检验段保不住 → 用 mode=滚动前进 walk_steps=3 重跑",
            })

        # 最终资格
        accepted = bool(opt_info.get("accepted"))
        if accepted:
            diagnosis.append({
                "item": f"参数写入资格 ({sym})",
                "current": "✅ 通过",
                "threshold": "accepted=True",
                "severity": "info",
                "suggestion": "可安全写入 config.yaml",
            })
        else:
            # 更友好的提示
            reasons: list[str] = []
            if not pbo.get("skipped") and float(pbo.get("pbo") or 0) >= 0.35:
                reasons.append("PBO 偏高")
            if dsr_val <= 0.95 and not softened:
                reasons.append("DSR 不显著")
            if "最大回撤" in reason:
                reasons.append("回撤超红线")
            if "检验效率" in reason:
                reasons.append("检验效率不足")
            diagnosis.append({
                "item": f"参数写入资格 ({sym})",
                "current": f"❌ 未通过（{', '.join(reasons) if reasons else '见 accept_reason'}）",
                "threshold": "accepted=True",
                "severity": "warn",
                "suggestion": f"accept_reason: {reason}",
            })

    # Part 3: 过滤器全反效果
    rec = result.get("filter_recommendations") or {}
    for sym, info in rec.items():
        if str(info.get("verdict", "")) == "keep_global":
            diagnosis.append({
                "item": f"{sym} 过滤器建议",
                "current": "所有 combo 都不如 baseline",
                "threshold": "至少一组 combo 好于 baseline",
                "severity": "info",
                "suggestion": f"{sym} 噪音品种，过滤器反效果 → 保持全局 baseline，不写 per_symbol 覆盖",
            })

    # Part 6: 组合验证
    combo = result.get("combo_validation") or {}
    if combo.get("symbol_pf") and combo.get("combo_pf", 0) < max(combo["symbol_pf"].values()):
        diagnosis.append({
            "item": "组合 vs 单品种",
            "current": f"组合 PF={combo['combo_pf']:.2f} < 单品种最高 PF",
            "threshold": "组合 PF ≥ 单品种 PF",
            "severity": "info",
            "suggestion": "品种相关性高 → 组合没分散效果，考虑换无相关性品种（如化工 + 农产品 + 黑色系）",
        })

    # Part 4: 因子挖掘白话诊断
    fm = result.get("factor_mining") or {}
    if fm:
        tradable = int(fm.get("tradable") or 0)
        observe = int(fm.get("observe") or 0)
        total = int(fm.get("total_found") or 0)
        note = str(fm.get("note") or "")
        if total <= 0:
            diagnosis.append({
                "item": "因子挖掘",
                "current": "0 条过关",
                "threshold": "至少 1 条 FDR + 样本外可交易",
                "severity": "warn",
                "suggestion": note or "加长历史、换周期，或先只用价量因子再扫",
            })
        elif tradable <= 0:
            diagnosis.append({
                "item": "因子挖掘",
                "current": f"FDR 通过 {total} 条，可交易 0 / 观察 {observe}",
                "threshold": "样本外硬门至少 1 条 tradable",
                "severity": "warn",
                "suggestion": note or "历史上相关但后段未延续，不要急着写成实盘腿",
            })
        else:
            diagnosis.append({
                "item": "因子挖掘",
                "current": f"可交易 {tradable} / 观察 {observe}",
                "threshold": "≥1 条可交易候选",
                "severity": "info",
                "suggestion": note or "到因子挖掘页勾选后生成草稿或做组合回测；不自动改实盘",
            })

    if not diagnosis:
        diagnosis.append({
            "item": "全流程",
            "current": "无拦截",
            "threshold": "—",
            "severity": "info",
            "suggestion": "8 步全部正常完成",
        })

    return diagnosis


# ─── 主编排类 ─────────────────────────────────────────

@dataclass
class PipelineStepState:
    step_idx: int
    name: str
    status: str = "pending"  # pending/running/done/blocked/skipped
    output: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    duration_sec: float = 0.0


@dataclass
class PipelineConfig:
    engine: str = "ema_swing"
    symbols: list[str] = field(default_factory=list)
    timeframe: str = "15"
    rollover: bool = True
    reset_factory: bool = True
    max_trials: int = 50
    pbo_soft_passes_dsr: bool = True
    dsr_gate_low: float = 0.95
    skip_factor_mining: bool = False
    data_dir: str = "data"
    # UI 层预先指定的 per_symbol 覆盖（过滤器开关等）
    # 格式: {"fu0": {"ema_swing": {"use_sar": false, ...}}}
    per_symbol_overrides: dict[str, Any] = field(default_factory=dict)


class OptimizationPipeline:
    """8 步串行编排器。

    用法:
        pipe = OptimizationPipeline(PipelineConfig(engine="ema_swing", symbols=["fu0", "lh0"]))
        report = pipe.run()
        print(report["markdown"])
    """

    def __init__(self, cfg: PipelineConfig):
        self.cfg = cfg
        self.states = [
            PipelineStepState(step_idx=i, name=STEP_NAMES[i])
            for i in range(len(STEP_NAMES))
        ]
        self.cfg_dict: dict[str, Any] = {}
        self.results: dict[str, Any] = {}

    # ─── 工具 ─────────────────────────────────────────

    def _load_cfg(self) -> dict[str, Any]:
        """加载 config.yaml，恢复出厂如果需要。"""
        cfg = load_runtime_config()
        # 恢复出厂参数（策略参数的出厂值）
        # 注意：不清 per_symbol —— 它是品种特异性配置，reset 不应该抹掉
        if self.cfg.reset_factory:
            st = cfg.setdefault("strategy", {})
            ema = st.setdefault("ema_swing", {})
            ema.update({
                "dir_ema_pair": "60/120",
                "sig_ema_triple": "5/10/30",
                "side_ema": 120,
                "stop_ema": 120,
                "use_sar": True,
                "use_slope_filter": False,
                "use_adx_filter": False,
                "use_ema_spread_filter": False,
                "max_entry_bias_atr": 2.5,
                "price_stop": "atr",
                "stop_atr_mult": 2.5,
                "stop_style": "fixed",
            })
        # 应用 CLI 参数
        cfg.setdefault("strategy", {})["engine"] = self.cfg.engine
        if self.cfg.rollover is not None:
            cfg.setdefault("backtest", {})["rollover_main"] = self.cfg.rollover
        self.cfg_dict = cfg
        return cfg

    def _emit(self, step: int, status: str, **kwargs: Any) -> None:
        self.states[step].status = status
        for k, v in kwargs.items():
            if k == "output":
                self.states[step].output = v
            elif k == "error":
                self.states[step].error = str(v)

    # ─── 8 步 ────────────────────────────────────────

    def step_0_reset_factory(self) -> None:
        """恢复出厂参数 + 写入 UI 指定的 per_symbol 过滤器覆盖。"""
        self._emit(0, "running")
        try:
            cfg = self._load_cfg()
            # UI 层指定的 per_symbol 覆盖 → 写入
            ps_overrides = self.cfg.per_symbol_overrides
            if ps_overrides:
                cfg.setdefault("strategy", {})["per_symbol"] = ps_overrides
                logger.info(f"step_0: 写入 UI 指定 per_symbol={list(ps_overrides.keys())}")
            save_runtime_config(cfg)
            # 重新加载，让后续 step 用最新 cfg_dict
            self.cfg_dict = load_runtime_config()
            self._emit(0, "done", output={"cfg_keys": list(cfg.keys())})
        except Exception as exc:  # noqa: BLE001
            logger.exception("step_0 异常")
            self._emit(0, "blocked", error=str(exc))

    def step_1_baseline(self) -> None:
        """基线回测：每个 symbol 跑一次 dispatch_backtest。"""
        self._emit(1, "running")
        try:
            results_by_sym: dict[str, Any] = {}
            for sym in self.cfg.symbols:
                r = dispatch_backtest(self.cfg_dict, symbol=sym)
                trades = getattr(r, "trades", None) or []
                perf = getattr(r, "performance", None)
                results_by_sym[sym] = {
                    "trades": len(trades),
                    "win_rate": round(
                        sum(1 for t in trades if (getattr(t, "pnl", 0) or 0) > 0)
                        / max(len(trades), 1), 4
                    ),
                    "pnl_factor": round(
                        float(getattr(perf, "profit_factor", 0) or 0), 4
                    ),
                    "net_pnl": round(float(getattr(perf, "net_pnl", 0) or 0), 2),
                    "max_drawdown": round(
                        float(getattr(perf, "max_drawdown", 0) or 0), 2
                    ),
                    "max_drawdown_pct": round(
                        float(getattr(perf, "max_drawdown_pct", 0) or 0), 4
                    ),
                }
            self.results["baseline"] = results_by_sym
            self._emit(1, "done", output=results_by_sym)
        except Exception as exc:  # noqa: BLE001
            self._emit(1, "blocked", error=str(exc))

    def step_2_optimize(self) -> None:
        """参数优化：跑 optimize_strategy，读 optimize_last.json。"""
        self._emit(2, "running")
        try:
            for sym in self.cfg.symbols:
                opt = optimize_strategy(
                    self.cfg_dict,
                    symbol=sym,
                    engine=self.cfg.engine,
                    max_trials=self.cfg.max_trials,
                    mode="一次切断",
                    dsr_gate_low=self.cfg.dsr_gate_low,
                    pbo_soft_passes_dsr=self.cfg.pbo_soft_passes_dsr,
                )
                # 保存 JSON
                out_path = (
                    Path(self.cfg.data_dir)
                    / f"optimize_{sym}_{datetime.now():%Y%m%d_%H%M%S}.json"
                )
                save_optimization_report(opt, out_path)
                self.results.setdefault("optimize", {})[sym] = {
                    "accepted": opt.accepted,
                    "accept_reason": opt.accept_reason,
                    "best_params": opt.best_params,
                    "best_score": opt.best_score,
                    "train_perf": opt.train_performance,
                    "holdout_perf": opt.holdout_performance,
                    "overfit": opt.overfit,
                    "saved_to": str(out_path),
                }
            self._emit(2, "done", output=self.results.get("optimize", {}))
        except Exception as exc:  # noqa: BLE001
            self._emit(2, "blocked", error=str(exc))

    def step_3_filter_combos(self) -> None:
        """7 组过滤器 × N 品种自动对比。"""
        self._emit(3, "running")
        try:
            results = run_filter_combos(
                self.cfg_dict,
                symbols=self.cfg.symbols,
                rollover=self.cfg.rollover,
            )
            rec = build_per_symbol_recommendations(results)
            self.results["filter_combos"] = [r.to_dict() for r in results]
            self.results["filter_recommendations"] = rec
            self.results["filter_table_md"] = format_filter_combo_table(results)
            self._emit(3, "done", output={"recommendations": rec})
        except Exception as exc:  # noqa: BLE001
            self._emit(3, "blocked", error=str(exc))

    def step_4_factor_mining(self) -> None:
        """因子挖掘：多品种一次扫，写入候选池，并用白话说明为何没合格。"""
        self._emit(4, "running")
        if self.cfg.skip_factor_mining:
            self._emit(4, "skipped", output={"reason": "skip_factor_mining=True"})
            return
        try:
            from pathlib import Path

            from src.data.kline import KlineProvider
            from src.research.pool import save_pool
            from src.research.scan import scan_regularities
            from src.research.styles import STYLE_LABELS, advise_styles

            provider = KlineProvider(self.cfg_dict)
            bars_by_symbol: dict[str, Any] = {}
            bar_counts: dict[str, int] = {}
            skipped: list[str] = []
            for sym in self.cfg.symbols:
                bars = provider.fetch(sym, period=self.cfg.timeframe, max_bars=5000)
                if bars is None or len(bars) < 200:
                    skipped.append(f"{sym}（根数不足或拉不到）")
                    continue
                bars_by_symbol[str(sym)] = bars
                bar_counts[str(sym)] = int(len(bars))

            if not bars_by_symbol:
                self.results["factor_mining"] = {
                    "total_found": 0,
                    "tradable": 0,
                    "observe": 0,
                    "symbols_scanned": [],
                    "skipped": skipped,
                    "note": "没有足够的 K 线，因子挖掘无法开始。请先在数据管理页补齐。",
                }
                self._emit(4, "blocked", error="没有足够的 K 线做因子挖掘", output=self.results["factor_mining"])
                return

            diagnostics: dict[str, Any] = {}
            found = scan_regularities(
                bars_by_symbol,
                require_cross_symbol=len(bars_by_symbol) >= 2,
                cfg=self.cfg_dict,
                period=str(self.cfg.timeframe),
                record=True,
                diagnostics=diagnostics,
            )
            tradable = [item for item in found if getattr(item, "verdict", "") == "tradable"]
            observe = [item for item in found if getattr(item, "verdict", "") != "tradable"]
            # 成绩单只附加说明。可交易条数在上面已经数完，这里不再改 verdict。
            scorecards: list[dict[str, Any]] = []
            try:
                from src.research.factor_scorecard import build_scorecard_notes

                scorecards = build_scorecard_notes(found, bars_by_symbol)
            except Exception as exc:  # noqa: BLE001  成绩单失败不能挡住已经扫完的结论
                logger.warning("因子成绩单没附上: {}", exc)
            advice_obj = advise_styles(found) if found else None
            advice = {
                "primary": getattr(advice_obj, "primary", ""),
                "summary": getattr(advice_obj, "summary", ""),
                "scores": dict(getattr(advice_obj, "scores", {}) or {}),
            } if advice_obj is not None else {}
            root = Path(str((self.cfg_dict or {}).get("_project_root") or ".")).resolve()
            save_pool(
                root,
                found,
                extra={"style_advice": advice} if advice else None,
            )

            why: list[str] = []
            if not found:
                why.append(
                    f"FDR 后 0 条（门2两半显著曾有 {diagnostics.get('gate2', 0)} 条）。"
                    "可加长历史、换周期，或暂时放宽研究门槛后再扫。"
                )
            elif not tradable:
                why.append(
                    f"有 {len(found)} 条过 FDR，但样本外硬门全未过（观察 {len(observe)} 条）。"
                    "说明历史上相关，未必能在后段延续——不要急着写成实盘腿。"
                )
            else:
                why.append(
                    f"可交易候选 {len(tradable)} 条，观察 {len(observe)} 条。"
                    "请到因子挖掘页勾选后，用「一键生成 expr_rule 草稿」或组合回测继续验收；"
                    "本步不会自动改实盘配置。"
                )
            # 回归风格只提示，不推荐新引擎
            primary = str(advice.get("primary") or "")
            primary_label = STYLE_LABELS.get(primary, primary) if primary else ""
            if "回归" in primary_label or "震荡" in primary_label:
                why.append("风格偏回归/震荡：只作过滤提醒，本程序不加震荡专用引擎。")
            if scorecards:
                why.append("成绩单已附上：用了未来涨跌，不会下单，也不改可交易条数。")

            self.results["factor_mining"] = {
                "total_found": len(found),
                "tradable": len(tradable),
                "observe": len(observe),
                "fdr_pass": int(diagnostics.get("fdr_pass") or len(found)),
                "gate2": int(diagnostics.get("gate2") or 0),
                "symbols_scanned": list(bars_by_symbol.keys()),
                "bar_counts": bar_counts,
                "skipped": skipped,
                "diagnostics": diagnostics,
                "style_advice": advice,
                "scorecards": scorecards,
                "note": " ".join(why),
                "pool_written": True,
            }
            self._emit(4, "done", output=self.results["factor_mining"])
        except Exception as exc:  # noqa: BLE001
            self._emit(4, "blocked", error=str(exc))

    def step_5_robustness(self) -> None:
        """稳健性检验：从 optimize_last.json 提取 overfit + rollover 信息。"""
        self._emit(5, "running")
        # Part 2 optimize_strategy 内部已经跑了 PBO/DSR/MC/冻结样本外
        # 这里只是从结果里提取关键指标 + 诊断拦截
        try:
            opt = self.results.get("optimize") or {}
            diagnosis = _analyze_diagnosis(self.results)
            self.results["robustness"] = {
                "opt_overfit_summary": {
                    sym: {
                        "pbo": (info.get("overfit") or {}).get("pbo"),
                        "dsr": (info.get("overfit") or {}).get("dsr"),
                        "accepted": info.get("accepted"),
                    }
                    for sym, info in opt.items()
                },
                "diagnosis": diagnosis,
            }
            self._emit(5, "done", output=self.results["robustness"])
        except Exception as exc:  # noqa: BLE001
            self._emit(5, "blocked", error=str(exc))

    def step_6_combo_validation(self) -> None:
        """多品种等权组合回测。"""
        self._emit(6, "running")
        try:
            from src.backtest.portfolio import run_portfolio_backtest

            # 先读 Part 3 的推荐，临时应用 per_symbol 覆盖
            run_cfg = copy.deepcopy(self.cfg_dict)
            rec = self.results.get("filter_recommendations") or {}
            for sym, info in rec.items():
                if info.get("verdict", "").startswith("use_") and info.get("overrides"):
                    run_cfg.setdefault("strategy", {}).setdefault(
                        "per_symbol", {}
                    )[sym] = {"ema_swing": info["overrides"].get("ema_swing", {})}

            combo_out = run_portfolio_backtest(
                run_cfg, symbols=list(self.cfg.symbols), mode="equal"
            )
            # run_portfolio_backtest 返回 dict，从里面提指标
            combo_pf = float(combo_out.get("pnl_factor") or 0)
            combo_net = float(combo_out.get("net_pnl") or 0)
            combo_trades = len(combo_out.get("trades") or [])
            self.results["combo_validation"] = {
                "combo_pf": round(combo_pf, 4),
                "combo_net_pnl": round(combo_net, 2),
                "combo_trades": combo_trades,
                "symbol_pf": self.results.get("baseline", {}),
                "rollover": self.cfg.rollover,
            }
            self._emit(6, "done", output=self.results["combo_validation"])
        except Exception as exc:  # noqa: BLE001
            # 降级：组合验证可跳过，不影响主流程
            self._emit(6, "skipped", error=str(exc), output={"note": str(exc)})

    def step_7_apply_and_report(self) -> None:
        """写入 per_symbol + 生成 Markdown 报告。

        两条来源合并：
        1) Part 3 过滤器实验结论（优先，更系统）
        2) Part 2 optimize 的 best_params 里值得提的过滤器开关（补充）
        """
        self._emit(7, "running")
        try:
            final_cfg = load_runtime_config()
            per_symbol: dict[str, dict[str, Any]] = {}

            # ── 来源 1: Part 3 过滤器实验 ──
            rec = self.results.get("filter_recommendations") or {}
            for sym, info in rec.items():
                if info.get("verdict", "").startswith("use_") and info.get("overrides"):
                    per_symbol[sym] = {
                        "ema_swing": info["overrides"].get("ema_swing", {})
                    }

            # ── 来源 2: Part 2 optimize best_params 的过滤器开关 ──
            # 如果 Part 3 结论是 keep_global（baseline 最优），但 optimize 挑出来的
            # best_params 里有 "过滤器开关被改过且对该品种有帮助" 的信号，也提出来
            opt_by_sym = self.results.get("optimize") or {}
            FILTER_KEYS = {
                "use_sar", "use_bias_filter", "use_dir_filter", "use_sig_filter",
                "use_slope_filter", "use_adx_filter", "use_ema_spread_filter",
            }
            DEFAULT_FILTER_VALUES = {
                "use_sar": True,
                "use_bias_filter": True,
                "use_dir_filter": True,
                "use_sig_filter": True,
                "use_slope_filter": False,
                "use_adx_filter": False,
                "use_ema_spread_filter": False,
            }
            for sym, info in opt_by_sym.items():
                if sym in per_symbol:
                    continue  # Part 3 已有结论，跳过
                bp = info.get("best_params") or {}
                diff = {}
                for k in FILTER_KEYS:
                    if k in bp and bp[k] != DEFAULT_FILTER_VALUES[k]:
                        diff[k] = bp[k]
                if diff:
                    per_symbol[sym] = {"ema_swing": diff}

            # ── 写入 config.yaml ──
            applied: dict[str, str] = {}
            if per_symbol:
                for sym, ov in per_symbol.items():
                    final_cfg.setdefault("strategy", {}).setdefault(
                        "per_symbol", {}
                    )[sym] = ov
                    # 生成可读描述
                    keys = list(ov.get("ema_swing", {}).keys())
                    applied[sym] = f"apply ({', '.join(keys)})"
                save_runtime_config(final_cfg)
            else:
                for sym in opt_by_sym:
                    applied[sym] = "keep_global"
                for sym in rec:
                    applied.setdefault(sym, "keep_global")

            # ── 生成报告 ──
            diagnosis = self.results.get("robustness", {}).get("diagnosis") or []
            md = self._build_report_md(applied, diagnosis)
            report_path = (
                Path(self.cfg.data_dir)
                / f"pipeline_report_{datetime.now():%Y%m%d_%H%M%S}.md"
            )
            report_path.write_text(md, encoding="utf-8")
            self.results["final"] = {
                "per_symbol_applied": applied,
                "report_path": str(report_path),
                "diagnosis": diagnosis,
            }
            self._emit(7, "done", output=self.results["final"])
        except Exception as exc:  # noqa: BLE001
            self._emit(7, "blocked", error=str(exc))

    # ─── 运行入口 ────────────────────────────────────

    def run(
        self,
        from_step: int = 0,
        to_step: int = 7,
        progress: Callable[[int, str, str], None] | None = None,
    ) -> dict[str, Any]:
        """从 from_step 跑到 to_step（含）。blocked/error 立即停。"""
        step_methods = [
            self.step_0_reset_factory,
            self.step_1_baseline,
            self.step_2_optimize,
            self.step_3_filter_combos,
            self.step_4_factor_mining,
            self.step_5_robustness,
            self.step_6_combo_validation,
            self.step_7_apply_and_report,
        ]
        blocked_step = -1
        for i in range(from_step, min(to_step + 1, len(step_methods))):
            name = STEP_NAMES[i]
            if progress:
                progress(i, "running", name)
            try:
                step_methods[i]()
            except Exception as exc:  # noqa: BLE001
                self._emit(i, "blocked", error=str(exc))
                blocked_step = i
                break

            # 即使没抛异常，也要检查步骤内部状态
            state = self.states[i]
            if state.status == "blocked":
                blocked_step = i
                break

            if progress:
                progress(
                    i,
                    self.states[i].status,
                    f"{name} → {self.states[i].status}",
                )

        if blocked_step >= 0 and blocked_step < 7:
            # 自动补跑诊断（即使主流程被卡住）
            if not self.states[5].error:
                try:
                    self.step_5_robustness()
                except Exception:  # noqa: BLE001
                    pass

        return {
            "version": PIPELINE_VERSION,
            "started_at": datetime.now().isoformat(),
            "config": asdict(self.cfg),
            "steps": [
                {
                    "idx": s.step_idx,
                    "name": s.name,
                    "status": s.status,
                    "error": s.error,
                    "output_keys": list(s.output.keys()),
                }
                for s in self.states
            ],
            "results": self.results,
            "diagnosis": (
                self.results.get("robustness", {}).get("diagnosis")
                or _analyze_diagnosis(self.results)
            ),
            "final": self.results.get("final", {}),
        }

    # ─── 报告生成 ────────────────────────────────────

    def _build_report_md(
        self,
        per_symbol_applied: dict[str, str],
        diagnosis: list[dict[str, Any]],
    ) -> str:
        lines: list[str] = []
        lines.append("# 全流程优化报告")
        lines.append(f"\n**时间**: {datetime.now():%Y-%m-%d %H:%M:%S}  ")
        lines.append(f"**策略**: {self.cfg.engine}  ")
        lines.append(f"**品种**: {', '.join(self.cfg.symbols)}  ")
        lines.append(f"**主力换月**: {self.cfg.rollover}  ")
        lines.append(f"**max_trials**: {self.cfg.max_trials}  ")

        # 1. 基线
        base = self.results.get("baseline") or {}
        lines.append("\n## 1. 基线回测（出厂参数）\n")
        lines.append("| 品种 | 成交 | 胜率 | PF | 净盈亏 | 最大回撤% | 最大回撤金额 |")
        lines.append("|------|------|------|-----|--------|----------|------------|")
        for sym, info in base.items():
            dd_pct = info.get("max_drawdown_pct", 0)
            dd_amt = info.get("max_drawdown", 0)
            lines.append(
                f"| {sym} | {info.get('trades', '-')} | "
                f"{info.get('win_rate', 0)*100:.1f}% | "
                f"{info.get('pnl_factor', 0):.2f} | "
                f"{info.get('net_pnl', 0):.0f} | "
                f"{dd_pct*100:.1f}% | "
                f"{dd_amt:.0f} |"
            )

        # 2. 参数优化
        opt = self.results.get("optimize") or {}
        lines.append("\n## 2. 参数优化（Part 2）\n")
        for sym, info in opt.items():
            lines.append(f"### {sym}\n")
            lines.append(f"- 接受: **{'✅' if info.get('accepted') else '❌'}**")
            lines.append(f"- 最优参数: `{info.get('best_params', {})}`")
            train = info.get("train_perf") or {}
            hold = info.get("holdout_perf") or {}
            # OptimizationResult 里的 key 是 profit_factor（不是 pnl_factor）
            train_pf = train.get("profit_factor", 0)
            hold_pf = hold.get("profit_factor", 0)
            train_sharpe = train.get("sharpe", 0)
            hold_sharpe = hold.get("sharpe", 0)
            lines.append(f"- 训练 PF: `{train_pf:.2f}` (Sharpe {train_sharpe:.3f}) → "
                         f"检验 PF: `{hold_pf:.2f}` (Sharpe {hold_sharpe:.3f})")
            lines.append(f"- 训练回撤: `{train.get('max_drawdown_pct', 0)*100:.1f}%` → "
                         f"检验回撤: `{hold.get('max_drawdown_pct', 0)*100:.1f}%`")
            lines.append(f"- 接受: **{'✅ 通过' if info.get('accepted') else '❌ 未通过'}**")
            reason = str(info.get("accept_reason") or "")
            if reason:
                lines.append(f"- 拦截原因: {reason}")
            lines.append(f"- 过拟合: PBO=`{(info.get('overfit') or {}).get('pbo', {}).get('pbo', '-')}` / "
                         f"DSR=`{(info.get('overfit') or {}).get('dsr', {}).get('dsr', '-')}`")

        # 3. 过滤器推荐
        lines.append("\n## 3. 过滤器组合推荐（Part 3）\n")
        lines.append(self.results.get("filter_table_md", "(无)"))

        # 4. 诊断与应对
        lines.append("\n## 4. 拦截诊断与应对方案\n")
        lines.append("| 指标 | 当前 | 门槛 | 严重度 | 建议 |")
        lines.append("|------|------|------|--------|------|")
        for d in diagnosis:
            sev = {"block": "🔴", "warn": "🟡", "info": "🔵"}.get(d.get("severity", ""), "")
            lines.append(
                f"| {d.get('item', '')} | {d.get('current', '')} | "
                f"{d.get('threshold', '')} | {sev} | {d.get('suggestion', '')} |"
            )

        # 5. 最终写入
        lines.append("\n## 5. 最终写入\n")
        lines.append("```yaml")
        lines.append("strategy:")
        if per_symbol_applied:
            lines.append("  per_symbol:")
            for sym, verdict in per_symbol_applied.items():
                lines.append(f"    {sym}: {verdict}")
        else:
            lines.append("  # 所有品种保持全局 baseline")
        lines.append("```")

        return "\n".join(lines)
