"""回测结果文本：历史回测页（Tk / Qt）共用同一份格式，避免两边各写一套。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.backtest.volume_slippage import format_section_line, format_trade_compare


def source_line(snap: dict[str, Any]) -> str:
    """结果里写明这一把用的哪家行情，避免和内存缓存串库。"""
    from src.data.quote_check import source_label

    code = str(snap.get("data_source") or "")
    label = source_label(code)
    if label in {"天勤"}:
        return f"{label}（本地库存名带 @tq，不和新浪混）"
    if label in {"同花顺图"}:
        return f"{label}（本地库存名带 @ths）"
    if label in {"tick合成"}:
        return f"{label}（本地库存名带 @tick）"
    return f"{label}（本地库存名不带后缀）"


def cost_calibration_lines(snap: dict[str, Any]) -> list[str]:
    """本次回测实际滑点与实盘校准记录的对照，只读展示。"""
    source = str(snap.get("slippage_source") or "配置默认")
    lines = [
        "—— 成本校准 ——",
        f"本次滑点  {float(snap.get('slippage_ticks') or 0):g} 跳（来源：{source}）",
    ]
    if snap.get("slippage_calibrated"):
        lines.append(
            f"实盘建议  {float(snap.get('slippage_live_suggested') or 0):g} 跳 vs "
            f"回测假设 {float(snap.get('slippage_backtest_assumed') or 0):g} 跳；"
            f"diff {float(snap.get('slippage_diff') or 0):+g} 跳"
        )
        lines.append(
            f"生效日期  {snap.get('slippage_effective_date') or '—'}；"
            f"样本数 {int(snap.get('slippage_sample_n') or 0)} 笔"
        )
    else:
        reason = str(snap.get("slippage_calibration_reason") or "使用配置默认")
        lines.append(f"未校准：{reason}")
    return lines


def format_skipped(skipped: dict[str, Any], *, max_items: int = 4) -> str:
    """把没开成的原因收成一行：只报总数和前几类，明细在下方「有开仓信号但没做」。"""
    if not skipped:
        return "跳过开仓  无"
    items: list[tuple[str, int]] = []
    for name, count in skipped.items():
        try:
            value = int(count or 0)
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            items.append((str(name), value))
    if not items:
        return "跳过开仓  无"
    items.sort(key=lambda kv: (-kv[1], kv[0]))
    total = sum(value for _, value in items)
    parts = [f"{name}{count}次" for name, count in items[:max_items]]
    rest = sum(value for _, value in items[max_items:])
    if rest > 0:
        parts.append(f"其他{rest}次")
    return f"跳过开仓  {total} 次（" + "，".join(parts) + "）"


def _analysis_lines(result: Any, cfg: dict[str, Any] | None) -> list[str]:
    """路径风险 + 蒙特卡洛。优先用已挂上的 analysis，没有就现场算。"""
    from src.backtest.analyze import analyze_backtest, format_analysis_lines

    analysis = getattr(result, "analysis", None) or {}
    if not analysis:
        analysis = analyze_backtest(result, cfg=cfg)
    return format_analysis_lines(analysis)


def _stop_eval_lines(result: Any, cfg: dict[str, Any] | None) -> list[str]:
    """止损事后评估。优先用引擎挂好的 stop_evaluation，没有就用信号K线现场回看。"""
    from src.backtest.stop_eval import evaluate_stops, format_stop_eval_lines

    payload = getattr(result, "stop_evaluation", None) or {}
    if not payload:
        bars = (getattr(result, "_experiment_data", None) or {}).get("signal")
        try:
            payload = evaluate_stops(
                list(getattr(result, "trades", None) or []), bars, cfg=cfg
            )
        except Exception:  # noqa: BLE001
            payload = {}
    return format_stop_eval_lines(payload)


def _robustness_lines(result: Any) -> list[str]:
    """稳健性分区：优先读 analysis.robustness，否则现场 bootstrap。"""
    from src.backtest.robustness import analyze_experiment, format_robustness_lines

    analysis = getattr(result, "analysis", None) or {}
    rob = analysis.get("robustness") if isinstance(analysis, dict) else None
    if not rob:
        rob = analyze_experiment(
            {
                "trades": [{"pnl": float(t.pnl)} for t in (getattr(result, "trades", None) or [])],
                "trials": [],
            }
        )
    return format_robustness_lines(rob)


def format_limit_lines(snap: dict[str, Any]) -> str:
    """结果里写明这次有没有套用开仓限制，方便和上一把对比。"""
    if not snap.get("apply_limits", True):
        return "开仓限制  关（固定1手，不看止损距离、日亏损和开仓次数）"
    skipped = format_skipped(snap.get("skipped_opens") or {})
    return (
        f"开仓限制  开\n"
        f"仓位      {snap.get('sizing_mode')}  起始权益{float(snap.get('capital') or 0):.0f}元"
        f"  每笔{snap.get('risk_per_trade_pct')}%"
        f"  仓位上限{snap.get('margin_usage_pct', '—')}%"
        f"  固定{snap.get('fixed_volume')}手"
        f"{'  手数跟剩余权益走（真实账户口径开）' if snap.get('chain_capital') or snap.get('rollover_chain') else '  手数按起始权益（真实账户口径关）'}\n"
        f"限制      最少{snap.get('min_volume')}手"
        f"  日亏停{float(snap.get('max_daily_loss') or 0):.0f}元"
        f"  间隔{snap.get('min_order_interval_sec')}秒"
        f"  每天最多开{snap.get('max_orders_per_day')}次\n"
        f"凯利      {'按回测已平仓样本动态算风险%（受下限/单笔上限约束）' if snap.get('kelly_in_backtest') else '关（按仓位模式和每笔风险%）'}\n"
        f"{skipped}"
    )


def backtest_summary_text(
    result: Any,
    *,
    cfg: dict[str, Any] | None,
    root_dir: Path | str | None,
    report_path: Path,
    stress_note: str = "",
    engine_fallback: str = "",
    header: str = "历史回测完成",
    max_trades: int = 15,
) -> str:
    """把一次回测结果写成绩效报告文本。历史回测页和策略编辑器共用这一份。"""
    from src.backtest.evaluation import format_evaluation_lines
    from src.backtest.live_gates import format_mirror_gate_lines
    from src.backtest.metrics import (
        format_expectancy_line,
        format_payoff_lines,
        format_return_rate_line,
        format_risk_metrics_lines,
        format_simple_extra_lines,
    )
    from src.backtest.rollover import format_rollover_lines
    from src.backtest.slippage import build_ladder, ladder_lines
    from src.backtest.stop_tags import stop_kind_label
    from src.data.periods import period_label
    from src.research.kernel import result_summary
    from src.screen.picker import format_cover_lines
    from src.strategy.profile import header_line

    p = result.performance
    summary = result_summary(result)
    snap = result.params_snapshot or {}
    profile_note = header_line(
        str(snap.get("engine", engine_fallback)),
        {"strategy": {"flatten_at_close": snap.get("flatten_at_close", True)}},
    )
    rollover_text = format_rollover_lines(snap)
    used_slip = snap.get("slippage_ticks")
    ladder = build_ladder(
        cfg,
        symbol=str(result.symbol or ""),
        root=root_dir,
        baseline=used_slip,
    )
    note = ""
    if summary["trades"] < 3:
        note = (
            f"\n注意：K线 {result.bars} 根、成交仅 {summary['trades']} 笔，"
            "胜率参考价值低（可改成「全部可用」再试）。"
        )
    lines = [
        f"{header}  {result.symbol}",
        f"跑完时间  {result.ran_at}",
        f"策略      {snap.get('engine', engine_fallback)}",
        *([profile_note] if profile_note else []),
        "收盘清仓  开（到点强平）"
        if snap.get("flatten_at_close", True)
        else "收盘清仓  关（可留过收盘；区间最后一根仍会按收盘价结算未平的仓）",
        f"周期      信号{period_label(result.timeframe)} / 止损{period_label(result.trail_timeframe)}",
        f"行情来源  {source_line(snap)}",
        format_limit_lines(snap),
        f"你选的区间  {snap.get('start_date') or '不限'} ~ {snap.get('end_date') or '到最新'}",
        f"行情能给的  {str(snap.get('available_from', ''))[:16]}  →  {str(snap.get('available_to', ''))[:16]}",
        f"实际区间    {str(snap.get('data_from', ''))[:16]}  →  {str(snap.get('data_to', ''))[:16]}",
        str(snap.get("coverage_note") or "").strip(),
        *([rollover_text] if rollover_text else []),
        str(snap.get("fill_note") or "").strip(),
        *cost_calibration_lines(snap),
        *([f"口径差异  {snap['live_gap_note']}"] if snap.get("live_gap_note") else []),
        *ladder_lines(
            ladder,
            used=float(used_slip) if isinstance(used_slip, (int, float)) else None,
        ),
        *format_mirror_gate_lines(
            snap.get("mirror_gate_hits") or [],
            enabled=bool(snap.get("mirror_live_gates")),
        ),
        f"K线根数   {result.bars}",
        f"成交      {summary['trades']} 笔（赢{p.wins} / 亏{p.losses}）",
        f"没开成    {len(result.rejected)} 条开仓信号（被策略过滤或风控挡住，明细在下面）"
        if result.rejected
        else "没开成    无（每个开仓信号都成交了）",
        f"胜率      {summary['win_rate']:.0%}",
        f"平均R     {summary['avg_r']:+.2f}",
        f"累计R     {summary['total_r']:+.2f}",
        f"平均持仓  {summary['avg_hold_min']:.0f} 分钟",
        *format_payoff_lines(p.avg_win, p.avg_loss, p.payoff),
        format_expectancy_line(summary["win_rate"], p.avg_win, p.avg_loss, p.expectancy),
        f"净盈亏    {summary['net_pnl']:.0f} 元",
        format_return_rate_line(
            getattr(p, "return_rate", None),
            margin_used=(
                float(snap["margin_used"])
                if isinstance(snap.get("margin_used"), (int, float))
                else None
            ),
            margin_rate=(
                float(snap["margin_rate"])
                if isinstance(snap.get("margin_rate"), (int, float))
                else None
            ),
        ),
        f"盈利因子  {summary['profit_factor']:.2f}",
        f"最大回撤  {summary['max_drawdown']:.0f} 元（{p.max_drawdown_pct:.2%}；权益峰值口径）",
        *format_simple_extra_lines(p),
        "口径旁注  收益率÷峰值保证金；年化÷配置本金；回撤看权益峰值；"
        "路径 VaR 看日收益率（≥20 天）；实盘限额 VaR 看日盈亏金额——同名勿混读",
        *format_cover_lines(
            summary["net_pnl"],
            summary["max_drawdown"],
            summary["trades"],
            str(snap.get("data_from") or ""),
            str(snap.get("data_to") or ""),
        ),
        stress_note,
        *format_evaluation_lines(result.evaluation),
        *_stop_eval_lines(result, cfg),
        # 批次1可信度底座：按笔风险指标（只展示，不改变评估结论）。
        *format_risk_metrics_lines(p),
        # L2/L3：路径风险 + 成交层蒙特卡洛；没有 analysis 时现场算一份（旧结果兼容）。
        *_analysis_lines(result, cfg),
        *_robustness_lines(result),
        f"报告      {report_path}",
        note.strip(),
        "",
        f"—— 成交明细（最多显示最近 {max_trades} 笔）——",
    ]
    if result.trades:
        lines.append(format_section_line())
    for t in result.trades[-max_trades:]:
        # 换月连续时必须写出合约，否则 lh2609 平仓和 lh2611 开仓会看成同一张合约被强平。
        exit_txt = str(t.reason_exit or "")
        tag_txt = (
            f" [{stop_kind_label(t.stop_kind, t.stop_subtype)}]"
            if getattr(t, "stop_kind", "")
            else ""
        )
        lines.append(
            f"{t.symbol} {t.entry_time[:16]}→{t.exit_time[:16]} {t.side}{t.volume}手 "
            f"{t.entry_price:.1f}->{t.exit_price:.1f} "
            f"pnl={t.pnl:.0f} | {exit_txt[:48]}{tag_txt}"
            + format_trade_compare(t)
        )
    if result.rejected:
        lines.append("")
        lines.append(
            f"—— 有开仓信号但没做（同一交易时段同类原因只记一次，共 "
            f"{len(result.rejected)} 条，最多显示最近 20 条）——"
        )
        for item in result.rejected[-20:]:
            price = f"{item.price:.2f}" if item.price else "—"
            stop = f"{item.stop:.2f}" if item.stop else "—"
            lines.append(
                f"{item.time[:16]} {item.side} 价{price} 止损{stop} "
                f"| {item.stage}：{item.reason[:80]}"
            )
    return "\n".join(x for x in lines if x is not None)
