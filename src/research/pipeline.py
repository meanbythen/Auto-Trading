"""
全流程优化编排层（对应操作手册 Part 0~7）

8 步串行，每步独立可恢复，拦截时自动给出应对方案。
"""

from __future__ import annotations

import copy
import threading
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from loguru import logger


from src.backtest.rollover import dispatch_backtest
from src.backtest.evaluation import (
    evaluation_diagnosis,
    format_evaluation_lines,
    verdict_tag,
)
from src.backtest.optimizer import (
    DSR_GATE_LOW,
    optimize_strategy,
    overfit_diagnosis,
    save_optimization_report,
)
from src.research.filter_combo import (
    run_filter_combos,
    build_per_symbol_recommendations,
    format_filter_combo_table,
)
from src.strategy.filter_specs import (
    filter_switch_defaults,
    resolve_engine_overrides,
)
from src.strategy.params import section_defaults
from src.utils.cancel import PipelineCancelled, check_cancel
from src.utils.config_assemble import load_runtime_config, save_runtime_config


PIPELINE_VERSION = "1.0"


@dataclass(frozen=True)
class PipelineStepSpec:
    """全流程步骤定义：界面卡片和编排执行共用同一份注册表。

    handler 可以是方法名字符串（如 "step_1_baseline"），也可以是接收
    OptimizationPipeline 的可调用对象；可调用对象适合插件式扩展步骤。
    """

    key: str
    name: str
    description: str = ""
    handler: str | Callable[["OptimizationPipeline"], Any] = ""


DEFAULT_PIPELINE_STEPS: tuple[PipelineStepSpec, ...] = (
    PipelineStepSpec(
        key="reset_factory",
        name="0 恢复出厂参数",
        description="按当前策略引擎从参数注册表恢复出厂参数，并写入 per_symbol 覆盖",
        handler="step_0_reset_factory",
    ),
    PipelineStepSpec(
        key="baseline",
        name="1 基线回测",
        description="出厂参数下逐品种跑基线回测，并生成策略评估",
        handler="step_1_baseline",
    ),
    PipelineStepSpec(
        key="optimize",
        name="2 参数优化",
        description="逐品种做样本内搜索 + 样本外验收（可中途停止）",
        handler="step_2_optimize",
    ),
    PipelineStepSpec(
        key="filter_combos",
        name="3 过滤器组合实验",
        description="按当前引擎支持的过滤器开关跑组合实验并给出 per_symbol 建议",
        handler="step_3_filter_combos",
    ),
    PipelineStepSpec(
        key="factor_mining",
        name="4 因子挖掘",
        description="多品种扫统计规律，结果只作研究候选，不自动改实盘",
        handler="step_4_factor_mining",
    ),
    PipelineStepSpec(
        key="robustness",
        name="5 稳健性检验",
        description="汇总过拟合/评估/组合敞口诊断与应对方案",
        handler="step_5_robustness",
    ),
    PipelineStepSpec(
        key="combo_validation",
        name="6 组合验证",
        description="按等权把各腿合成组合，检查保证金、压力、热度与共享资金池拒开",
        handler="step_6_combo_validation",
    ),
    PipelineStepSpec(
        key="apply_report",
        name="7 写入配置 + 报告",
        description="写入 per_symbol 覆盖并生成本次全流程 Markdown 报告",
        handler="step_7_apply_and_report",
    ),
)

# 外部旧代码仍在 import 的名字；实际执行和界面都读注册表。
STEP_NAMES = [spec.name for spec in DEFAULT_PIPELINE_STEPS]

_PIPELINE_STEPS: list[PipelineStepSpec] = list(DEFAULT_PIPELINE_STEPS)


def get_pipeline_steps() -> list[PipelineStepSpec]:
    """返回当前步骤注册表快照。"""
    return list(_PIPELINE_STEPS)


def register_pipeline_step(
    spec: PipelineStepSpec,
    index: int | None = None,
    replace: bool = False,
) -> list[PipelineStepSpec]:
    """注册一个步骤。index=None 追加到末尾；replace=True 时替换同 key 步骤。"""
    if not isinstance(spec, PipelineStepSpec):
        raise TypeError("spec 必须是 PipelineStepSpec")
    if not str(spec.key or "").strip():
        raise ValueError("步骤 key 不能为空")
    for pos, existing in enumerate(_PIPELINE_STEPS):
        if existing.key == spec.key:
            if not replace:
                raise ValueError(f"步骤 key 已存在: {spec.key}")
            _PIPELINE_STEPS[pos] = spec
            return list(_PIPELINE_STEPS)
    if index is None:
        _PIPELINE_STEPS.append(spec)
    else:
        pos = max(0, min(int(index), len(_PIPELINE_STEPS)))
        _PIPELINE_STEPS.insert(pos, spec)
    return list(_PIPELINE_STEPS)


def unregister_pipeline_step(key: str) -> bool:
    """移除注册步骤；不存在返回 False。"""
    for pos, existing in enumerate(_PIPELINE_STEPS):
        if existing.key == key:
            del _PIPELINE_STEPS[pos]
            return True
    return False


# ─── 拦截应对方案 ───────────────────────────────────────

def _analyze_diagnosis(result: dict[str, Any]) -> list[dict[str, Any]]:
    """从各步结果里诊断拦截项，返回应对方案列表。

    返回格式: [{"item": str, "current": str, "threshold": str,
                "severity": "info|warn|block", "suggestion": str}]
    """
    diagnosis: list[dict[str, Any]] = []

    # Part 1: 基线策略评估 —— 统一走 evaluation_diagnosis，新检查项自动出现
    baseline = result.get("baseline") or {}
    for sym, base_info in baseline.items():
        if isinstance(base_info, dict):
            diagnosis.extend(
                evaluation_diagnosis(base_info.get("evaluation"), scope=f"基线 {sym}")
            )

    # Part 2: 优化结果 —— 过拟合闸门 + 策略评估 + 写入资格
    opt_by_sym = result.get("optimize") or {}
    for sym, opt_info in opt_by_sym.items():
        if not isinstance(opt_info, dict):
            continue
        robust_items = overfit_diagnosis(opt_info.get("overfit"), scope=sym)
        diagnosis.extend(robust_items)
        diagnosis.extend(
            evaluation_diagnosis(opt_info.get("evaluation"), scope=f"优化 {sym}")
        )

        accepted = bool(opt_info.get("accepted"))
        reason = str(opt_info.get("accept_reason") or "")
        if accepted:
            diagnosis.append({
                "item": f"参数写入资格 ({sym})",
                "current": "✅ 通过",
                "threshold": "accepted=True",
                "severity": "info",
                "suggestion": "可安全写入 config.yaml",
            })
            continue
        reasons: list[str] = []
        evaluation = opt_info.get("evaluation") or {}
        failed = (
            evaluation.get("failed_items")
            if isinstance(evaluation, dict)
            else []
        )
        if opt_info.get("evaluation_ok") is False:
            reasons.append("策略评估未通过")
        if failed:
            reasons.append("评估红线：" + "、".join(str(item) for item in failed))
        for item in robust_items:
            if item.get("severity") in ("block", "warn"):
                reasons.append(str(item.get("item") or "过拟合闸门"))
        eval_reason = str(opt_info.get("evaluation_reason") or "").strip()
        if eval_reason:
            reasons.append(f"评估说明：{eval_reason[:80]}")
        diagnosis.append({
            "item": f"参数写入资格 ({sym})",
            "current": (
                f"❌ 未通过（{'；'.join(dict.fromkeys(reasons))}）"
                if reasons
                else "❌ 未通过（见 accept_reason）"
            ),
            "threshold": "accepted=True",
            "severity": "warn",
            "suggestion": (
                f"accept_reason: {reason}"
                if reason
                else "优化结果未通过写入闸门，保持现有参数"
            ),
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
    if combo:
        from src.backtest.portfolio import portfolio_exposure_diagnosis

        diagnosis.extend(portfolio_exposure_diagnosis(combo, scope="组合"))
    symbol_pfs = [
        float(info.get("pnl_factor") or 0)
        for info in (combo.get("symbol_pf") or {}).values()
        if isinstance(info, dict)
    ]
    combo_pf = combo.get("combo_pf")
    if (
        symbol_pfs
        and isinstance(combo_pf, (int, float))
        and float(combo_pf or 0) < max(symbol_pfs)
    ):
        diagnosis.append({
            "item": "组合 vs 单品种",
            "current": f"组合 PF={float(combo_pf):.2f} < 单品种最高 PF={max(symbol_pfs):.2f}",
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
            "suggestion": "全部步骤正常完成",
        })

    return diagnosis


# ─── 主编排类 ─────────────────────────────────────────

@dataclass
class PipelineStepState:
    step_idx: int
    name: str
    key: str = ""
    status: str = "pending"  # pending/running/done/blocked/skipped/cancelled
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
    dsr_gate_low: float = DSR_GATE_LOW
    skip_factor_mining: bool = False
    data_dir: str = "data"
    # UI 层预先指定的 per_symbol 覆盖（过滤器开关等）
    # 格式: {"fu0": {<当前策略引擎>: {"use_sar": false, ...}}}
    per_symbol_overrides: dict[str, Any] = field(default_factory=dict)
    # 组合验证敞口限额：None=跟随 config.yaml；0=不限；>0=本次覆盖
    portfolio_margin_limit_pct: float | None = None
    portfolio_heat_limit_pct: float | None = None
    portfolio_daily_loss_limit: float | None = None


class OptimizationPipeline:
    """串行编排器，步骤来自可插拔注册表。

    用法:
        pipe = OptimizationPipeline(PipelineConfig(engine="ema_swing", symbols=["fu0", "lh0"]))
        report = pipe.run()
        print(report["markdown"])
    """

    def __init__(self, cfg: PipelineConfig):
        self.cfg = cfg
        self.step_specs = get_pipeline_steps()
        self.states = [
            PipelineStepState(step_idx=i, name=spec.name, key=spec.key)
            for i, spec in enumerate(self.step_specs)
        ]
        self.cfg_dict: dict[str, Any] = {}
        self.results: dict[str, Any] = {}
        self._cancel_event = threading.Event()

    # ─── 取消与工具 ─────────────────────────────────────

    def request_cancel(self) -> None:
        """请求停止当前全流程：各长任务在下一个循环边界抛出 PipelineCancelled。"""
        self._cancel_event.set()

    def reset_cancel(self) -> None:
        self._cancel_event.clear()

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def _cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def _check_cancel(self) -> None:
        check_cancel(self._cancelled)

    def _idx(self, key: str, fallback: int) -> int:
        """按 key 找当前注册表里的步骤下标；找不到时退回默认下标。"""
        for i, spec in enumerate(self.step_specs):
            if spec.key == key:
                return i
        return fallback

    def _mark_cancelled(self, start: int) -> None:
        for i in range(max(0, start), len(self.states)):
            if self.states[i].status in ("pending", "running"):
                self.states[i].status = "cancelled"

    # ─── 工具 ─────────────────────────────────────────

    def _load_cfg(self) -> dict[str, Any]:
        """加载 config.yaml，恢复出厂如果需要。"""
        cfg = load_runtime_config()
        # 恢复出厂参数（策略参数的出厂值）：从 params 注册表取，不再写死某一引擎
        # 注意：不清 per_symbol —— 它是品种特异性配置，reset 不应该抹掉
        if self.cfg.reset_factory:
            st = cfg.setdefault("strategy", {})
            defaults = section_defaults(self.cfg.engine)
            if defaults:
                st[self.cfg.engine] = defaults
            else:
                logger.warning(
                    f"step_0: 引擎 {self.cfg.engine} 没有登记出厂默认参数，跳过恢复出厂"
                )
        # 应用 CLI 参数
        cfg.setdefault("strategy", {})["engine"] = self.cfg.engine
        if self.cfg.rollover is not None:
            cfg.setdefault("backtest", {})["rollover_main"] = self.cfg.rollover
        self.cfg_dict = cfg
        return cfg

    def _emit(self, step: int, status: str, **kwargs: Any) -> None:
        if not (0 <= step < len(self.states)):
            return
        self.states[step].status = status
        for k, v in kwargs.items():
            if k == "output":
                self.states[step].output = v
            elif k == "error":
                self.states[step].error = str(v)

    # ─── 8 步 ────────────────────────────────────────

    def step_0_reset_factory(self) -> None:
        """恢复出厂参数 + 写入 UI 指定的 per_symbol 过滤器覆盖。"""
        idx = self._idx("reset_factory", 0)
        self._emit(idx, "running")
        try:
            self._check_cancel()
            cfg = self._load_cfg()
            # UI 层指定的 per_symbol 覆盖 → 写入
            ps_overrides = self.cfg.per_symbol_overrides
            if ps_overrides:
                cfg.setdefault("strategy", {})["per_symbol"] = ps_overrides
                logger.info(f"step_0: 写入 UI 指定 per_symbol={list(ps_overrides.keys())}")
            save_runtime_config(cfg)
            # 重新加载，让后续 step 用最新 cfg_dict
            self.cfg_dict = load_runtime_config()
            self._emit(idx, "done", output={"cfg_keys": list(cfg.keys())})
        except PipelineCancelled:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("step_0 异常")
            self._emit(idx, "blocked", error=str(exc))

    def step_1_baseline(self) -> None:
        """基线回测：每个 symbol 跑一次 dispatch_backtest。"""
        idx = self._idx("baseline", 1)
        self._emit(idx, "running")
        try:
            results_by_sym: dict[str, Any] = {}
            for sym in self.cfg.symbols:
                self._check_cancel()
                r = dispatch_backtest(self.cfg_dict, symbol=sym)
                self._check_cancel()
                trades = getattr(r, "trades", None) or []
                perf = getattr(r, "performance", None)
                evaluation = getattr(r, "evaluation", None)
                if hasattr(evaluation, "to_dict"):
                    evaluation_dict = evaluation.to_dict()
                    evaluation_text = verdict_tag(evaluation)
                elif isinstance(evaluation, dict):
                    evaluation_dict = evaluation
                    evaluation_text = str(
                        evaluation.get("conclusion_text") or "未评估"
                    )
                else:
                    evaluation_dict = {}
                    evaluation_text = "未评估"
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
                    "evaluation": evaluation_dict,
                    "evaluation_text": evaluation_text,
                }
            self.results["baseline"] = results_by_sym
            self._emit(idx, "done", output=results_by_sym)
        except PipelineCancelled:
            raise
        except Exception as exc:  # noqa: BLE001
            self._emit(idx, "blocked", error=str(exc))

    def step_2_optimize(self) -> None:
        """参数优化：跑 optimize_strategy，读 optimize_last.json。"""
        idx = self._idx("optimize", 2)
        self._emit(idx, "running")
        try:
            for sym in self.cfg.symbols:
                self._check_cancel()
                opt = optimize_strategy(
                    self.cfg_dict,
                    symbol=sym,
                    engine=self.cfg.engine,
                    max_trials=self.cfg.max_trials,
                    mode="一次切断",
                    dsr_gate_low=self.cfg.dsr_gate_low,
                    pbo_soft_passes_dsr=self.cfg.pbo_soft_passes_dsr,
                    cancel=self._cancelled,
                )
                self._check_cancel()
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
                    "evaluation": opt.evaluation,
                    "evaluation_ok": opt.evaluation_ok,
                    "evaluation_reason": opt.evaluation_reason,
                    "walk_efficiency": opt.walk_efficiency,
                    "slippage": opt.slippage,
                    "perturbation": opt.perturbation,
                    "monte_carlo": opt.monte_carlo,
                    "freeze": opt.freeze,
                    "saved_to": str(out_path),
                }
            self._emit(idx, "done", output=self.results.get("optimize", {}))
        except PipelineCancelled:
            raise
        except Exception as exc:  # noqa: BLE001
            self._emit(idx, "blocked", error=str(exc))

    def step_3_filter_combos(self) -> None:
        """7 组过滤器 × N 品种自动对比。"""
        idx = self._idx("filter_combos", 3)
        self._emit(idx, "running")
        try:
            self._check_cancel()
            results = run_filter_combos(
                self.cfg_dict,
                symbols=self.cfg.symbols,
                engine=self.cfg.engine,
                rollover=self.cfg.rollover,
                cancel=self._cancelled,
            )
            self._check_cancel()
            rec = build_per_symbol_recommendations(results)
            self.results["filter_combos"] = [r.to_dict() for r in results]
            self.results["filter_recommendations"] = rec
            self.results["filter_table_md"] = format_filter_combo_table(results)
            self._emit(idx, "done", output={"recommendations": rec})
        except PipelineCancelled:
            raise
        except Exception as exc:  # noqa: BLE001
            self._emit(idx, "blocked", error=str(exc))

    def step_4_factor_mining(self) -> None:
        """因子挖掘：多品种一次扫，写入候选池，并用白话说明为何没合格。"""
        idx = self._idx("factor_mining", 4)
        self._emit(idx, "running")
        if self.cfg.skip_factor_mining:
            self._emit(idx, "skipped", output={"reason": "skip_factor_mining=True"})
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
                self._check_cancel()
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
                self._emit(idx, "blocked", error="没有足够的 K 线做因子挖掘", output=self.results["factor_mining"])
                return

            diagnostics: dict[str, Any] = {}
            self._check_cancel()
            found = scan_regularities(
                bars_by_symbol,
                require_cross_symbol=len(bars_by_symbol) >= 2,
                cfg=self.cfg_dict,
                period=str(self.cfg.timeframe),
                record=True,
                diagnostics=diagnostics,
                cancel=self._cancelled,
            )
            self._check_cancel()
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
            self._emit(idx, "done", output=self.results["factor_mining"])
        except PipelineCancelled:
            raise
        except Exception as exc:  # noqa: BLE001
            self._emit(idx, "blocked", error=str(exc))

    def step_5_robustness(self) -> None:
        """稳健性检验：从 optimize_last.json 提取 overfit + rollover 信息。"""
        idx = self._idx("robustness", 5)
        self._emit(idx, "running")
        # Part 2 optimize_strategy 内部已经跑了 PBO/DSR/MC/冻结样本外
        # 这里只是从结果里提取关键指标 + 诊断拦截
        try:
            self._check_cancel()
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
            self._emit(idx, "done", output=self.results["robustness"])
        except PipelineCancelled:
            raise
        except Exception as exc:  # noqa: BLE001
            self._emit(idx, "blocked", error=str(exc))

    def step_6_combo_validation(self) -> None:
        """多品种等权组合回测，并校验组合敞口限额。"""
        idx = self._idx("combo_validation", 6)
        self._emit(idx, "running")
        try:
            from src.backtest.portfolio import (
                portfolio_exposure_diagnosis,
                run_portfolio_backtest,
            )

            self._check_cancel()
            # 先读 Part 3 的推荐，临时应用 per_symbol 覆盖
            run_cfg = copy.deepcopy(self.cfg_dict)
            rec = self.results.get("filter_recommendations") or {}
            engine = str(
                (run_cfg.get("strategy") or {}).get("engine") or self.cfg.engine
            )
            for sym, info in rec.items():
                if info.get("verdict", "").startswith("use_") and info.get("overrides"):
                    params = resolve_engine_overrides(info.get("overrides"), engine)
                    if params:
                        run_cfg.setdefault("strategy", {}).setdefault(
                            "per_symbol", {}
                        )[sym] = {engine: params}

            # 本次运行的组合敞口限额覆盖：None=跟随 config.yaml；0=不限
            risk_box = run_cfg.setdefault("risk", {})
            if self.cfg.portfolio_margin_limit_pct is not None:
                risk_box["margin_usage_pct"] = float(self.cfg.portfolio_margin_limit_pct)
            if self.cfg.portfolio_heat_limit_pct is not None:
                risk_box.setdefault("portfolio", {})["max_heat_pct"] = float(
                    self.cfg.portfolio_heat_limit_pct
                )
            if self.cfg.portfolio_daily_loss_limit is not None:
                risk_box["max_daily_loss"] = float(self.cfg.portfolio_daily_loss_limit)

            combo_out = run_portfolio_backtest(
                run_cfg,
                symbols=list(self.cfg.symbols),
                mode="equal",
                cancel=self._cancelled,
            )
            self._check_cancel()
            # run_portfolio_backtest 返回组合绩效对象与敞口汇总
            perf = combo_out.get("performance")
            combo_pf = float(
                getattr(perf, "profit_factor", 0)
                or (perf.get("profit_factor") if isinstance(perf, dict) else 0)
                or 0
            )
            combo_net = float(
                getattr(perf, "net_pnl", 0)
                or (perf.get("net_pnl") if isinstance(perf, dict) else 0)
                or 0
            )
            combo_trades = int(
                getattr(perf, "trades", 0)
                or (perf.get("trades") if isinstance(perf, dict) else 0)
                or 0
            )
            shared_full = combo_out.get("shared_capital") or {}
            shared_summary = {
                key: shared_full.get(key)
                for key in (
                    "trades_total",
                    "trades_accepted",
                    "trades_rejected",
                    "accepted_pnl",
                    "rejected_pnl",
                    "pnl_gap",
                    "margin_peak",
                    "margin_peak_pct",
                    "heat_budget",
                    "heat_peak",
                    "heat_peak_pct",
                    "blocked_days",
                    "rejected",
                    "risk_budget",
                )
                if key in shared_full
            }
            combo_result: dict[str, Any] = {
                "combo_pf": round(combo_pf, 4),
                "combo_net_pnl": round(combo_net, 2),
                "combo_trades": combo_trades,
                "symbol_pf": self.results.get("baseline", {}),
                "rollover": self.cfg.rollover,
                "initial_capital": combo_out.get("initial_capital", 0.0),
                "margin_peak": combo_out.get("margin_peak", 0.0),
                "margin_peak_pct": combo_out.get("margin_peak_pct", 0.0),
                "margin_ok": combo_out.get("margin_ok"),
                "margin_stress_peak": combo_out.get("margin_stress_peak", 0.0),
                "margin_stress_pct": combo_out.get("margin_stress_pct", 0.0),
                "margin_stress_ok": combo_out.get("margin_stress_ok"),
                "max_margin_usage": combo_out.get("max_margin_usage"),
                "max_heat_pct": combo_out.get("max_heat_pct"),
                "daily_loss_limit": combo_out.get("daily_loss_limit"),
                "shared_capital": shared_summary,
                "skipped": list(combo_out.get("skipped") or []),
            }
            combo_result["exposure_diagnosis"] = portfolio_exposure_diagnosis(
                combo_result, scope="组合"
            )
            self.results["combo_validation"] = combo_result
            # 组合诊断在 step_5 之后才知道；这里刷新一次，保证报告和最终诊断带上敞口
            if isinstance(self.results.get("robustness"), dict):
                self.results["robustness"]["diagnosis"] = _analyze_diagnosis(self.results)
            self._emit(idx, "done", output=combo_result)
        except PipelineCancelled:
            raise
        except Exception as exc:  # noqa: BLE001
            # 降级：组合验证可跳过，不影响主流程
            self._emit(idx, "skipped", error=str(exc), output={"note": str(exc)})

    def step_7_apply_and_report(self) -> None:
        """写入 per_symbol + 生成 Markdown 报告。

        两条来源合并：
        1) Part 3 过滤器实验结论（优先，更系统）
        2) Part 2 optimize 的 best_params 里值得提的过滤器开关（补充）
        """
        idx = self._idx("apply_report", 7)
        self._emit(idx, "running")
        try:
            self._check_cancel()
            final_cfg = load_runtime_config()
            per_symbol: dict[str, dict[str, Any]] = {}
            engine = str(
                (final_cfg.get("strategy") or {}).get("engine") or self.cfg.engine
            )

            # ── 来源 1: Part 3 过滤器实验 ──
            rec = self.results.get("filter_recommendations") or {}
            for sym, info in rec.items():
                if info.get("verdict", "").startswith("use_") and info.get("overrides"):
                    params = resolve_engine_overrides(info.get("overrides"), engine)
                    if params:
                        per_symbol[sym] = {engine: params}

            # ── 来源 2: Part 2 optimize best_params 的过滤器开关 ──
            # 开关键和默认值统一来自 filter_specs + params 注册表，不再手写清单。
            opt_by_sym = self.results.get("optimize") or {}
            default_switches = filter_switch_defaults(engine)
            for sym, info in opt_by_sym.items():
                if sym in per_symbol:
                    continue  # Part 3 已有结论，跳过
                bp = info.get("best_params") or {}
                diff = {
                    key: bp[key]
                    for key, default in default_switches.items()
                    if key in bp and bp[key] != default
                }
                if diff:
                    per_symbol[sym] = {engine: diff}

            # ── 写入 config.yaml ──
            applied: dict[str, str] = {}
            if per_symbol:
                for sym, ov in per_symbol.items():
                    final_cfg.setdefault("strategy", {}).setdefault(
                        "per_symbol", {}
                    )[sym] = ov
                    # 生成可读描述（所有引擎 section 的键拼在一起）
                    keys: list[str] = []
                    for section_params in ov.values():
                        if isinstance(section_params, dict):
                            keys.extend(str(key) for key in section_params.keys())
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
            self._emit(idx, "done", output=self.results["final"])
        except PipelineCancelled:
            raise
        except Exception as exc:  # noqa: BLE001
            self._emit(idx, "blocked", error=str(exc))

    # ─── 运行入口 ────────────────────────────────────

    def _run_step(self, spec: PipelineStepSpec, idx: int) -> None:
        handler = spec.handler
        if callable(handler):
            import inspect

            try:
                positional = [
                    param
                    for param in inspect.signature(handler).parameters.values()
                    if param.kind
                    in (
                        inspect.Parameter.POSITIONAL_ONLY,
                        inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    )
                ]
            except (TypeError, ValueError):
                positional = [object()]
            result = handler(self) if positional else handler()
        else:
            fn = getattr(self, str(handler), None)
            if fn is None:
                raise AttributeError(f"步骤 {spec.key} 找不到处理方法: {handler}")
            result = fn()
        if isinstance(result, dict) and idx < len(self.states):
            self.states[idx].output = result

    def _run_step_by_key(self, key: str) -> None:
        for i, spec in enumerate(self.step_specs):
            if spec.key == key:
                self._run_step(spec, i)
                if self.states[i].status == "running":
                    self.states[i].status = "done"
                return

    def run(
        self,
        from_step: int = 0,
        to_step: int | None = None,
        progress: Callable[[int, str, str], None] | None = None,
    ) -> dict[str, Any]:
        """从 from_step 跑到 to_step（含，默认到最后一步）。

        blocked/error 立即停；用户 request_cancel 后抛出的 PipelineCancelled
        会把当前步骤和未执行步骤标成 cancelled，并保留已完成步骤的结果。
        """
        started_at = datetime.now().isoformat()
        total_steps = len(self.step_specs)
        if to_step is None:
            to_step = total_steps - 1
        start = max(0, min(int(from_step), total_steps))
        stop = min(int(to_step), total_steps - 1)
        blocked_step = -1
        cancelled = False
        for i in range(start, stop + 1):
            spec = self.step_specs[i]
            state = self.states[i]
            if self._cancel_event.is_set():
                cancelled = True
                self._mark_cancelled(i)
                if progress:
                    progress(i, "cancelled", f"{spec.name} → cancelled")
                break
            state.status = "running"
            state.error = ""
            if progress:
                progress(i, "running", spec.name)
            began = time.perf_counter()
            try:
                self._run_step(spec, i)
            except PipelineCancelled:
                cancelled = True
                state.duration_sec = round(time.perf_counter() - began, 3)
                self._emit(i, "cancelled", error="用户已停止")
                self._mark_cancelled(i + 1)
                if progress:
                    progress(i, "cancelled", f"{spec.name} → cancelled")
                break
            except Exception as exc:  # noqa: BLE001
                state.duration_sec = round(time.perf_counter() - began, 3)
                self._emit(i, "blocked", error=str(exc))
                blocked_step = i
                if progress:
                    progress(i, "blocked", f"{spec.name} → blocked: {exc}")
                break
            state.duration_sec = round(time.perf_counter() - began, 3)
            if state.status == "running":
                state.status = "done"

            # 即使没抛异常，也要检查步骤内部状态
            if state.status == "blocked":
                blocked_step = i
                if progress:
                    progress(i, "blocked", f"{spec.name} → blocked")
                break

            if progress:
                progress(i, state.status, f"{spec.name} → {state.status}")

        robustness_idx = next(
            (i for i, spec in enumerate(self.step_specs) if spec.key == "robustness"),
            -1,
        )
        if (
            blocked_step >= 0
            and not cancelled
            and robustness_idx >= 0
            and blocked_step != robustness_idx
            and self.states[robustness_idx].status not in ("done", "blocked")
            and not self.states[robustness_idx].error
        ):
            # 自动补跑诊断（即使主流程被卡住）
            try:
                self._run_step_by_key("robustness")
            except Exception:  # noqa: BLE001
                pass

        diagnosis = _analyze_diagnosis(self.results)
        if isinstance(self.results.get("robustness"), dict):
            self.results["robustness"]["diagnosis"] = diagnosis
        if cancelled:
            diagnosis.append(
                {
                    "item": "全流程停止",
                    "current": "用户已停止",
                    "threshold": "—",
                    "severity": "info",
                    "suggestion": "已完成的步骤结果保留；调整配置后可重新运行",
                }
            )

        return {
            "version": PIPELINE_VERSION,
            "started_at": started_at,
            "finished_at": datetime.now().isoformat(),
            "cancelled": cancelled,
            "config": asdict(self.cfg),
            "steps": [
                {
                    "idx": s.step_idx,
                    "key": s.key,
                    "name": s.name,
                    "status": s.status,
                    "error": s.error,
                    "duration_sec": s.duration_sec,
                    "output_keys": list(s.output.keys()),
                }
                for s in self.states
            ],
            "results": self.results,
            "diagnosis": diagnosis,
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
        lines.append("| 品种 | 成交 | 胜率 | PF | 净盈亏 | 最大回撤% | 最大回撤金额 | 策略评估 |")
        lines.append("|------|------|------|-----|--------|----------|------------|----------|")
        for sym, info in base.items():
            dd_pct = info.get("max_drawdown_pct", 0)
            dd_amt = info.get("max_drawdown", 0)
            lines.append(
                f"| {sym} | {info.get('trades', '-')} | "
                f"{info.get('win_rate', 0)*100:.1f}% | "
                f"{info.get('pnl_factor', 0):.2f} | "
                f"{info.get('net_pnl', 0):.0f} | "
                f"{dd_pct*100:.1f}% | "
                f"{dd_amt:.0f} | "
                f"{info.get('evaluation_text') or '未评估'} |"
            )
        for sym, info in base.items():
            evaluation = info.get("evaluation")
            if evaluation:
                lines.extend(
                    format_evaluation_lines(evaluation, title=f"{sym} 策略评估")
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
            evaluation = info.get("evaluation")
            if evaluation:
                lines.extend(
                    format_evaluation_lines(evaluation, title=f"{sym} 优化后策略评估")
                )

        # 3. 过滤器推荐
        lines.append("\n## 3. 过滤器组合推荐（Part 3）\n")
        lines.append(self.results.get("filter_table_md", "(无)"))

        # 3.5 组合验证敞口摘要
        combo = self.results.get("combo_validation") or {}
        if combo:
            lines.append("\n## 3.5 组合验证（等权 + 共享资金池敞口）\n")
            lines.append(
                f"- 组合 PF: `{combo.get('combo_pf', 0):.2f}`，"
                f"净盈亏: `{combo.get('combo_net_pnl', 0):,.0f}`，"
                f"成交: `{combo.get('combo_trades', 0)}`"
            )
            margin_pct = float(combo.get("margin_peak_pct") or 0)
            margin_limit = combo.get("max_margin_usage")
            lines.append(
                f"- 保证金峰值: `{margin_pct:.2%}`"
                + (f"（上限 {float(margin_limit):g}%）" if margin_limit else "（未设上限）")
                + f"，压力占用: `{float(combo.get('margin_stress_pct') or 0):.2%}`"
            )
            heat_limit = combo.get("max_heat_pct")
            shared = combo.get("shared_capital") or {}
            if shared:
                lines.append(
                    f"- 共享资金池：接受 `{shared.get('trades_accepted', 0)}` /"
                    f" 拒开 `{shared.get('trades_rejected', 0)}` /"
                    f" 共 `{shared.get('trades_total', 0)}` 笔"
                    + (
                        f"，风险热度峰值 `{float(shared.get('heat_peak_pct') or 0):.2%}`"
                        f"（上限 {float(heat_limit):g}%）"
                        if heat_limit
                        else ""
                    )
                )
            skipped = combo.get("skipped") or []
            if skipped:
                lines.append(
                    "- 跳过/取消的腿: "
                    + "；".join(
                        f"{item.get('symbol', '?')}（{item.get('reason', '')}）"
                        for item in skipped
                    )
                )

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
