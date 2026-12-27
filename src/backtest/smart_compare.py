"""智能风控回测对比：同一份回测条件，并排跑「当前页面风控」与「智能风控方案」。

只读本地缓存与配置，不写实盘配置；两次回测都用同一份起始资金与成交条件，
差别只在智能风控补丁（每笔风险%、热度、日亏、回撤降仓、单笔手数上限等）。
"""

from __future__ import annotations

import copy
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger


def extract_metrics(result: Any) -> dict[str, Any]:
    """把一次 BacktestResult 压成对比要用的指标。"""
    perf = getattr(result, "performance", None)
    if perf is None:
        return {}
    trades = int(getattr(perf, "trades", 0) or 0)
    net = float(getattr(perf, "net_pnl", 0.0) or 0.0)
    max_dd = float(getattr(perf, "max_drawdown", 0.0) or 0.0)
    calmar = getattr(perf, "calmar", None)
    try:
        calmar_value = float(calmar) if calmar is not None else 0.0
    except (TypeError, ValueError):
        calmar_value = 0.0
    if calmar_value <= 0 and max_dd > 0:
        calmar_value = net / max_dd
    equity = getattr(result, "equity", None) or []
    final_equity = float(equity[-1]) if equity else 0.0
    return {
        "trades": trades,
        "net_pnl": round(net, 2),
        "final_equity": round(final_equity, 2),
        "win_rate": round(float(getattr(perf, "win_rate", 0.0) or 0.0), 4),
        "payoff": round(float(getattr(perf, "payoff", 0.0) or 0.0), 3),
        "profit_factor": round(float(getattr(perf, "profit_factor", 0.0) or 0.0), 3),
        "max_drawdown": round(max_dd, 2),
        "max_drawdown_pct": round(float(getattr(perf, "max_drawdown_pct", 0.0) or 0.0), 4),
        "calmar": round(calmar_value, 3),
        "rejected": len(getattr(result, "rejected", []) or []),
    }


def compare_smart(
    cfg: dict[str, Any],
    *,
    symbol: str,
    start_date: str,
    end_date: str,
    engine: str,
    chain_capital: bool = False,
    profile_key: str = "balanced",
    root: Any = None,
    n_paths: int = 1000,
    n_trades: int = 250,
    on_progress: Any = None,
) -> dict[str, Any]:
    """跑基线 + 智能风控两次回测，返回对比结果（含方案对象）。

    阻塞调用，界面请放到后台线程。起始资金用 cfg.risk.capital（本页权益），
    不用账本权益，保证两次回测同资金同条件。
    """
    from src.backtest.rollover import dispatch_backtest
    from src.risk.smart_risk import apply_plan, build_plan

    base_cfg = copy.deepcopy(cfg) if isinstance(cfg, dict) else {}
    plan = build_plan(
        base_cfg,
        root,
        profile_key=profile_key,
        use_ledger=False,
        n_paths=n_paths,
        n_trades=n_trades,
    )
    smart_cfg = apply_plan(base_cfg, plan)

    if callable(on_progress):
        on_progress(f"智能风控对比：先跑当前页面风控（{symbol} {start_date}~{end_date}）…")
    baseline_result = dispatch_backtest(
        copy.deepcopy(base_cfg),
        symbol=symbol,
        start_date=start_date,
        end_date=end_date,
        engine=engine,
        chain_capital=chain_capital,
        source="backtest",
    )
    if callable(on_progress):
        on_progress(f"智能风控对比：再跑智能风控·{plan.profile_label}档…")
    smart_result = dispatch_backtest(
        copy.deepcopy(smart_cfg),
        symbol=symbol,
        start_date=start_date,
        end_date=end_date,
        engine=engine,
        chain_capital=chain_capital,
        source="backtest",
    )
    comparison = {
        "symbol": symbol,
        "start_date": start_date,
        "end_date": end_date,
        "engine": engine,
        "profile_key": plan.profile_key,
        "profile_label": plan.profile_label,
        "plan": plan,
        "baseline": extract_metrics(baseline_result),
        "smart": extract_metrics(smart_result),
    }
    if root is not None:
        try:
            save_comparison_record(root, comparison)
        except Exception as exc:  # noqa: BLE001 - 记录写失败不影响对比结果
            logger.warning("智能风控回测对比记录写入失败（忽略）: {}", exc)
    return comparison


def comparison_record(comparison: dict[str, Any]) -> dict[str, Any]:
    """把对比结果压成 JSON 可存的版本化记录。"""
    plan = comparison.get("plan")
    plan_box: dict[str, Any] | None = None
    if plan is not None:
        plan_box = {
            "profile_key": plan.profile_key,
            "profile_label": plan.profile_label,
            "generated_at": plan.generated_at,
            "risk_patch": copy.deepcopy(plan.risk_patch),
            "max_order_volume": int(plan.max_order_volume),
            "survival": {
                "risk_pct": float(plan.survival.risk_pct),
                "target_dd_pct": float(plan.survival.target_dd_pct),
                "max_dd_prob": float(plan.survival.max_dd_prob),
                "ruin_prob": float(plan.survival.ruin_prob),
                "median_growth": float(plan.survival.median_growth),
                "p05_growth": float(plan.survival.p05_growth),
                "feasible": bool(plan.survival.feasible),
            },
            "stress": copy.deepcopy(plan.stress),
            "warnings": list(plan.warnings),
        }
    return {
        "version": 1,
        "recorded_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "symbol": comparison.get("symbol", ""),
        "start_date": comparison.get("start_date", ""),
        "end_date": comparison.get("end_date", ""),
        "engine": comparison.get("engine", ""),
        "profile_key": comparison.get("profile_key", ""),
        "profile_label": comparison.get("profile_label", ""),
        "baseline": copy.deepcopy(comparison.get("baseline") or {}),
        "smart": copy.deepcopy(comparison.get("smart") or {}),
        "plan": plan_box,
    }


def save_comparison_record(root: str | Path, comparison: dict[str, Any]) -> Path:
    """写 data/smart_compare_last.json（原子替换），保留最近一次回测对比。"""
    path = Path(root) / "data" / "smart_compare_last.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = comparison_record(comparison)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return path


def comparison_text(comparison: dict[str, Any]) -> str:
    """把对比结果排成纯文本表，日志和对话框共用。"""
    plan = comparison.get("plan")
    base = comparison.get("baseline") or {}
    smart = comparison.get("smart") or {}
    label = str(comparison.get("profile_label") or "")
    lines = [
        f"智能风控回测对比（{label}档） {comparison.get('symbol', '')} "
        f"{comparison.get('start_date', '')}~{comparison.get('end_date', '')} "
        f"engine={comparison.get('engine', '')}",
        f"{'指标':<12}{'当前页面':>14}{'智能-' + label:>14}{'变化':>14}",
    ]
    rows = (
        ("交易笔数", "trades", "int"),
        ("净盈亏", "net_pnl", "money"),
        ("期末权益", "final_equity", "money"),
        ("最大回撤", "max_drawdown", "money"),
        ("最大回撤%", "max_drawdown_pct", "pct"),
        ("胜率", "win_rate", "pct"),
        ("盈亏比", "payoff", "float"),
        ("盈利因子", "profit_factor", "float"),
        ("卡尔玛", "calmar", "float"),
        ("被拦信号", "rejected", "int"),
    )
    for name, key, kind in rows:
        a = base.get(key)
        b = smart.get(key)
        if a is None and b is None:
            continue
        if kind == "int":
            a_txt = f"{int(a or 0)}"
            b_txt = f"{int(b or 0)}"
            diff_txt = f"{int(b or 0) - int(a or 0):+d}"
        elif kind == "money":
            a_txt = f"{float(a or 0):,.0f}"
            b_txt = f"{float(b or 0):,.0f}"
            diff_txt = f"{float(b or 0) - float(a or 0):+,.0f}"
        elif kind == "pct":
            a_txt = f"{float(a or 0) * 100:.2f}%"
            b_txt = f"{float(b or 0) * 100:.2f}%"
            diff_txt = f"{(float(b or 0) - float(a or 0)) * 100:+.2f}pt"
        else:
            a_txt = f"{float(a or 0):.3f}"
            b_txt = f"{float(b or 0):.3f}"
            diff_txt = f"{float(b or 0) - float(a or 0):+.3f}"
        lines.append(f"{name:<12}{a_txt:>14}{b_txt:>14}{diff_txt:>14}")
    if plan is not None:
        lines.append("")
        lines.append(
            f"智能方案：每笔风险 {plan.survival.risk_pct:g}% 单笔硬上限 "
            f"{plan.profile.hard_risk_pct:g}% 热度 {plan.stress.get('heat_pct', 0):g}% "
            f"日亏 {plan.risk_patch['leg']['default']['max_daily_loss']:,.0f} 元 "
            f"仓位上限 {plan.risk_patch['margin_usage_pct']:g}% "
            f"单笔最大手数 {plan.max_order_volume} 手"
        )
        lines.append(
            f"方案模拟：回撤≥{plan.survival.target_dd_pct:g}% 概率 {plan.survival.max_dd_prob:.1%}，"
            f"回撤≥{plan.profile.ruin_dd_pct:g}% 概率 {plan.survival.ruin_prob:.2%}，"
            f"{plan.survival.n_trades}笔中位权益倍数 {plan.survival.median_growth:.2f}"
        )
        for item in plan.warnings:
            lines.append(f"注意：{item}")
    return "\n".join(lines)
