"""
过滤器组合实验（Part 3）

7 组 × N 品种自动跑，对比 PF / 净盈亏 / 回撤 / 胜率。
结果作为 per_symbol 覆盖层写入的依据（趋势品种→加过滤器；噪音品种→baseline 最优）。
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Callable


from src.backtest.rollover import dispatch_backtest
from src.strategy.filter_specs import filter_switch_keys, resolve_engine_overrides
from src.utils.cancel import PipelineCancelled, check_cancel


# 组合用“裸参数键”登记，真正跑哪个引擎就套到哪个引擎的 section 上，
# 目标引擎没有的键自动剔除（不再写死 ema_swing）。
FILTER_COMBO_PRESETS: list[dict[str, Any]] = [
    {"name": "baseline", "label": "出厂 baseline", "params": {}},
    {
        "name": "+slope",
        "label": "只用 slope_filter",
        "params": {"use_slope_filter": True},
    },
    {"name": "+adx", "label": "只用 adx_filter", "params": {"use_adx_filter": True}},
    {
        "name": "+spread",
        "label": "只用 ema_spread_filter",
        "params": {"use_ema_spread_filter": True},
    },
    {
        "name": "+slope+adx",
        "label": "slope + adx（Part 3 最优）",
        "params": {"use_slope_filter": True, "use_adx_filter": True},
    },
    {
        "name": "+slope+spread",
        "label": "slope + spread",
        "params": {"use_slope_filter": True, "use_ema_spread_filter": True},
    },
    {
        "name": "all_on",
        "label": "全开 slope+adx+spread",
        "params": {
            "use_slope_filter": True,
            "use_adx_filter": True,
            "use_ema_spread_filter": True,
        },
    },
    {
        "name": "-sar",
        "label": "关 SAR（部分品种净盈亏翻倍）",
        "params": {"use_sar": False},
    },
    {
        "name": "+slope+adx-sar",
        "label": "slope+adx + 关 SAR（fu0 实测最优）",
        "params": {
            "use_slope_filter": True,
            "use_adx_filter": True,
            "use_sar": False,
        },
    },
]


def combos_for_engine(engine: str) -> list[dict[str, Any]]:
    """按目标引擎实际支持的开关筛出可跑的组合；至少保留 baseline。"""
    available = set(filter_switch_keys(engine))
    combos: list[dict[str, Any]] = []
    for preset in FILTER_COMBO_PRESETS:
        params = dict(preset.get("params") or {})
        if any(key not in available for key in params):
            continue
        combos.append(
            {
                "name": str(preset["name"]),
                "label": str(preset["label"]),
                "overrides": ({engine: params} if params else {}),
            }
        )
    if not combos:
        combos.append({"name": "baseline", "label": "出厂 baseline", "overrides": {}})
    return combos


# 兼容旧调用：ema_swing 的组合清单
FILTER_COMBOS: list[dict[str, Any]] = combos_for_engine("ema_swing")


@dataclass
class FilterComboResult:
    symbol: str
    combo_name: str
    combo_label: str
    overrides: dict[str, Any]
    trades: int = 0
    win_rate: float = 0.0
    pnl_factor: float = 0.0
    net_pnl: float = 0.0
    max_drawdown: float = 0.0
    max_drawdown_pct: float = 0.0
    rollover_segments: int = 0
    pct_of_baseline: float = 1.0  # PF / baseline PF
    verdict: str = ""  # "best" / "good" / "neutral" / "bad"
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "combo_name": self.combo_name,
            "combo_label": self.combo_label,
            "overrides": self.overrides,
            "trades": self.trades,
            "win_rate": round(self.win_rate, 4),
            "pnl_factor": round(self.pnl_factor, 4),
            "net_pnl": round(self.net_pnl, 2),
            "max_drawdown": round(self.max_drawdown, 2),
            "max_drawdown_pct": round(self.max_drawdown_pct, 4),
            "rollover_segments": self.rollover_segments,
            "pct_of_baseline": round(self.pct_of_baseline, 4),
            "verdict": self.verdict,
            "error": self.error,
        }


def _merge_strategy_overrides(
    cfg: dict[str, Any],
    overrides: dict[str, Any],
    symbol: str,
) -> dict[str, Any]:
    """深拷贝 cfg，把 overrides 映射到当前引擎并叠到 strategy 上。"""
    new_cfg = copy.deepcopy(cfg)
    st = new_cfg.setdefault("strategy", {})
    engine = str(st.get("engine") or "ema_swing")
    params = resolve_engine_overrides(overrides, engine)
    if params:
        target = st.setdefault(engine, {})
        for key, value in params.items():
            target[key] = value
    # 清除 per_symbol（过滤器实验就是要排除品种特异性）
    if "per_symbol" in st:
        st.pop("per_symbol", None)
    return new_cfg


def _perf_from_result(result: Any) -> dict[str, float]:
    """从 dispatch_backtest 返回的 BacktestResult 里提取关键指标。"""
    trades = getattr(result, "trades", None) or []
    trades_count = len(trades)
    win_count = sum(1 for t in trades if (getattr(t, "pnl", 0) or 0) > 0)
    win_rate = win_count / trades_count if trades_count > 0 else 0.0
    gross_profit = sum(max((getattr(t, "pnl", 0) or 0), 0) for t in trades)
    gross_loss = sum(abs(min((getattr(t, "pnl", 0) or 0), 0)) for t in trades)
    pnl_factor = gross_profit / gross_loss if gross_loss > 0 else 0.0
    net_pnl = sum(getattr(t, "pnl", 0) or 0 for t in trades)
    # BacktestResult 没有 max_drawdown 属性，嵌套在 performance 里
    perf = getattr(result, "performance", None)
    drawdown = float(getattr(perf, "max_drawdown", 0) or 0) if perf is not None else 0.0
    drawdown_pct = float(getattr(perf, "max_drawdown_pct", 0) or 0) if perf is not None else 0.0
    segments = 0
    ro = getattr(result, "rollover", None)
    if isinstance(ro, dict):
        segments = int(len(ro.get("segments") or []))
    return {
        "trades": trades_count,
        "win_rate": win_rate,
        "pnl_factor": pnl_factor,
        "net_pnl": net_pnl,
        "max_drawdown": drawdown,
        "max_drawdown_pct": drawdown_pct,
        "rollover_segments": segments,
    }


def run_filter_combos(
    cfg: dict[str, Any],
    *,
    symbols: list[str],
    combos: list[dict[str, Any]] | None = None,
    engine: str | None = None,
    rollover: bool | None = None,
    progress: Callable[[int, int, str], None] | None = None,
    max_trials_per_symbol: int = 50,  # 安全限制
    cancel: Callable[[], bool] | None = None,
) -> list[FilterComboResult]:
    """为每个 symbol 跑所有过滤器组合，返回结果列表。

    不修改原始 cfg（内部深拷贝 + 清除 per_symbol）。
    combos 不传时按目标引擎支持的开关自动生成（至少 baseline）。
    """
    if not combos:
        engine_name = str(
            engine
            or (cfg.get("strategy") or {}).get("engine")
            or "ema_swing"
        )
        combos = combos_for_engine(engine_name)
    results: list[FilterComboResult] = []
    total = len(symbols) * len(combos)
    done = 0

    # 记录 baseline PF 用来算 pct_of_baseline
    baseline_pf: dict[str, float] = {}

    for sym in symbols:
        for combo in combos:
            check_cancel(cancel)
            done += 1
            label = f"过滤器 {sym} / {combo['label']}"
            if progress is not None:
                progress(done, total, label)

            try:
                run_cfg = _merge_strategy_overrides(cfg, combo["overrides"], sym)

                # rollover 设置
                if rollover is not None:
                    run_cfg.setdefault("backtest", {})["rollover_main"] = rollover

                result = dispatch_backtest(run_cfg, symbol=sym)
                perf = _perf_from_result(result)

                r = FilterComboResult(
                    symbol=sym,
                    combo_name=combo["name"],
                    combo_label=combo["label"],
                    overrides=combo["overrides"],
                    trades=perf["trades"],
                    win_rate=perf["win_rate"],
                    pnl_factor=perf["pnl_factor"],
                    net_pnl=perf["net_pnl"],
                    max_drawdown=perf["max_drawdown"],
                    rollover_segments=perf["rollover_segments"],
                )

                # baseline PF 记录一下
                if combo["name"] == "baseline":
                    baseline_pf[sym] = perf["pnl_factor"]

                results.append(r)
            except PipelineCancelled:
                raise
            except Exception as exc:  # noqa: BLE001
                results.append(
                    FilterComboResult(
                        symbol=sym,
                        combo_name=combo["name"],
                        combo_label=combo["label"],
                        overrides=combo["overrides"],
                        error=str(exc),
                    )
                )

    # 回填 pct_of_baseline + verdict
    for r in results:
        if r.error or not baseline_pf.get(r.symbol):
            continue
        base = baseline_pf[r.symbol]
        r.pct_of_baseline = (r.pnl_factor / base) if base > 0 else 0.0

        if r.combo_name == "baseline":
            r.verdict = "baseline"
        elif r.pnl_factor <= baseline_pf[r.symbol] * 0.8:
            r.verdict = "bad"  # PF 掉 20%+
        elif r.pnl_factor > baseline_pf[r.symbol] * 1.05:
            r.verdict = "best"  # PF 提升 5%+
        else:
            r.verdict = "neutral"

    return results


def build_per_symbol_recommendations(
    results: list[FilterComboResult],
) -> dict[str, dict[str, Any]]:
    """根据过滤器实验结果，给出每个品种的 per_symbol 覆盖建议。

    返回 {symbol: {"recommended_combo": "xxx", "overrides": {...}, "verdict": "keep_global"}}
    - best combo PF 比 baseline 高 >5% → 推荐它的 overrides
    - 所有 combo 都不如 baseline → verdict="keep_global"（不写 per_symbol）
    """
    per_symbol: dict[str, list[FilterComboResult]] = {}
    for r in results:
        if r.error:
            continue
        per_symbol.setdefault(r.symbol, []).append(r)

    recommendations: dict[str, dict[str, Any]] = {}
    for sym, rows in per_symbol.items():
        baseline = next((r for r in rows if r.combo_name == "baseline"), None)
        if baseline is None or baseline.pnl_factor <= 0:
            recommendations[sym] = {"verdict": "skip", "reason": "baseline 不赚钱"}
            continue

        improved = [
            r
            for r in rows
            if r.combo_name != "baseline"
            and r.pnl_factor > baseline.pnl_factor * 1.05
            and r.net_pnl > baseline.net_pnl
        ]

        if not improved:
            recommendations[sym] = {
                "verdict": "keep_global",
                "reason": "所有过滤器组合都不如 baseline",
                "baseline_pf": round(baseline.pnl_factor, 4),
                "baseline_net_pnl": round(baseline.net_pnl, 2),
            }
            continue

        # 挑 PF 最高的
        best = max(improved, key=lambda r: r.pnl_factor)
        recommendations[sym] = {
            "verdict": f"use_{best.combo_name}",
            "combo_name": best.combo_name,
            "combo_label": best.combo_label,
            "overrides": best.overrides,
            "baseline_pf": round(baseline.pnl_factor, 4),
            "improved_pf": round(best.pnl_factor, 4),
            "improved_net_pnl": round(best.net_pnl, 2),
            "baseline_net_pnl": round(baseline.net_pnl, 2),
        }

    return recommendations


def format_filter_combo_table(results: list[FilterComboResult]) -> str:
    """生成 Markdown 表格。"""
    if not results:
        return "（无结果）"

    # 按 symbol 分组
    by_sym: dict[str, list[FilterComboResult]] = {}
    for r in results:
        by_sym.setdefault(r.symbol, []).append(r)

    lines: list[str] = []
    for sym, rows in by_sym.items():
        lines.append(f"\n### {sym}")
        lines.append("| 组合 | 成交 | 胜率 | PF | 净盈亏 | 最大回撤% | 最大回撤金额 | PF / baseline | 结论 |")
        lines.append("|------|------|------|-----|--------|----------|------------|---------------|------|")
        for r in rows:
            if r.error:
                lines.append(
                    f"| {r.combo_label} | - | - | - | - | - | - | - | **报错**: {r.error} |"
                )
                continue
            badge = {"best": "🏆 最优", "good": "✅ 好", "neutral": "➖ 平",
                     "bad": "❌ 差", "baseline": "🎯 baseline"}.get(r.verdict, "")
            dd_pct = r.max_drawdown_pct * 100 if r.max_drawdown_pct else 0
            lines.append(
                f"| {r.combo_label} | {r.trades} | "
                f"{r.win_rate*100:.1f}% | {r.pnl_factor:.2f} | "
                f"{r.net_pnl:.0f} | {dd_pct:.1f}% | "
                f"{r.max_drawdown:.0f} | "
                f"{r.pct_of_baseline*100:.1f}% | {badge} |"
            )

    return "\n".join(lines)
