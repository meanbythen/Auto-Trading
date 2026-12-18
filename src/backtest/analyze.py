"""
回测分析基座（L2 路径风险 + L3 稳健性）。

功能：在引擎跑完得到 BacktestResult 之后，统一算出日波动/VaR/CVaR 与成交层蒙特卡洛，
     写入可序列化字典，供历史回测报告、归档、优化写入闸共用。
原理：不重跑 K 线、不改开仓规则；只读成交与权益曲线。Walk-Forward 不在这里——
     那是协议层多次调用引擎，见 optimizer 滚动前进。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from src.backtest.monte_carlo import (
    DEFAULT_EXEC_DELAY_TICKS,
    DEFAULT_EXEC_JITTER_TICKS,
    DEFAULT_EXEC_RUIN_PCT,
    DEFAULT_EXEC_SLIP_TICKS,
    DEFAULT_MC_RUNS,
    format_execution_monte_carlo_lines,
    format_monte_carlo_lines,
    run_execution_monte_carlo,
    run_trade_monte_carlo,
    trade_pnls,
)
from src.backtest.risk_metrics import format_risk_lines, risk_summary

# 历史回测默认少跑几次，界面不至于卡住；优化闸仍可在配置里用更大次数。
DEFAULT_REPORT_MC_RUNS = 200


@dataclass
class AnalyzeOptions:
    """分析开关。第一阶段全部只展示，不改评估过关结论。"""

    path_risk: bool = True
    monte_carlo: bool = True
    execution_mc: bool = True
    robustness: bool = True
    mc_runs: int | None = None
    seed: int = 42


def _capital_from(result: Any, cfg: dict[str, Any] | None) -> float:
    snap = dict(getattr(result, "params_snapshot", None) or {})
    try:
        capital = float(snap.get("capital") or 0)
    except (TypeError, ValueError):
        capital = 0.0
    if capital > 1e-9:
        return capital
    try:
        margin = float(snap.get("margin_used") or 0)
    except (TypeError, ValueError):
        margin = 0.0
    if margin > 1e-9:
        return margin
    box = (cfg or {}).get("risk") if isinstance((cfg or {}).get("risk"), dict) else {}
    try:
        return float(box.get("capital") or 100_000)
    except (TypeError, ValueError):
        return 100_000.0


def _mc_runs(cfg: dict[str, Any] | None, options: AnalyzeOptions) -> int:
    if options.mc_runs is not None:
        return max(50, int(options.mc_runs))
    ev = (cfg or {}).get("evaluation") if isinstance((cfg or {}).get("evaluation"), dict) else {}
    try:
        configured = int(ev.get("mc_runs") or 0)
    except (TypeError, ValueError):
        configured = 0
    if configured > 0:
        return max(50, configured)
    return DEFAULT_REPORT_MC_RUNS


def _tick_mult(cfg: dict[str, Any] | None, symbol: str) -> tuple[float, float]:
    try:
        from src.backtest.fill import FillModel
        from src.domain.contracts import DEFAULT_MULTIPLIER, contract_multipliers
        from src.risk.universe_table import product_key

        fill = FillModel.from_cfg(cfg or {}, symbol=symbol)
        tick = float(fill.price_tick)
        mult = float(contract_multipliers(cfg or {}).get(product_key(symbol), DEFAULT_MULTIPLIER))
        return max(1e-12, tick), max(1e-12, mult)
    except Exception:  # noqa: BLE001
        return 1.0, 10.0


def build_monte_carlo_bundle(
    trades: list[Any] | None,
    *,
    capital: float,
    cfg: dict[str, Any] | None = None,
    symbol: str = "",
    n_runs: int = DEFAULT_MC_RUNS,
    seed: int = 42,
    include_execution: bool = True,
) -> dict[str, Any]:
    """
    成交打乱 +（可选）执行噪声蒙特卡洛。

    历史回测与优化写入闸共用这一出口，避免两套拼装。
    """
    ev = (cfg or {}).get("evaluation") if isinstance((cfg or {}).get("evaluation"), dict) else {}
    box = run_trade_monte_carlo(
        trade_pnls(trades),
        capital=float(capital),
        n_runs=int(n_runs),
        seed=int(seed),
    )
    if include_execution:
        tick, mult = _tick_mult(cfg, symbol)
        box["execution"] = run_execution_monte_carlo(
            trades,
            capital=float(capital),
            tick_size=tick,
            multiplier=mult,
            n_runs=int(n_runs),
            seed=int(seed),
            slip_ticks=ev.get("exec_mc_slip_ticks", DEFAULT_EXEC_SLIP_TICKS),
            jitter_ticks=ev.get("exec_mc_jitter_ticks", DEFAULT_EXEC_JITTER_TICKS),
            delay_ticks=ev.get("exec_mc_delay_ticks", DEFAULT_EXEC_DELAY_TICKS),
            partial_fill_prob=ev.get("exec_mc_partial_fill_prob", 0.0),
            ruin_pct=ev.get("exec_mc_ruin_pct", DEFAULT_EXEC_RUIN_PCT),
        )
    return box


def analyze_backtest(
    result: Any,
    *,
    cfg: dict[str, Any] | None = None,
    options: AnalyzeOptions | None = None,
) -> dict[str, Any]:
    """
    给一次回测结果补上路径风险与稳健性包，并写回 result.analysis。

    返回同一份字典，方便测试与调用方直接用。不改变 evaluation 过关结论。
    """
    opts = options or AnalyzeOptions()
    capital = _capital_from(result, cfg)
    analysis: dict[str, Any] = {
        "capital": round(float(capital), 2),
        "path_risk": {},
        "monte_carlo": {},
        "robustness": {},
    }

    if opts.path_risk:
        analysis["path_risk"] = risk_summary(
            getattr(result, "equity", None),
            getattr(result, "equity_times", None),
            capital=capital,
        )

    if opts.monte_carlo:
        analysis["monte_carlo"] = build_monte_carlo_bundle(
            list(getattr(result, "trades", None) or []),
            capital=capital,
            cfg=cfg,
            symbol=str(getattr(result, "symbol", "") or ""),
            n_runs=_mc_runs(cfg, opts),
            seed=int(opts.seed),
            include_execution=bool(opts.execution_mc),
        )

    if opts.robustness:
        try:
            from src.backtest.robustness import analyze_experiment

            trades = list(getattr(result, "trades", None) or [])
            # trials 由界面层主动挂到 result.robustness_trials；空列表时 DSR/平原继续跳过
            trials = getattr(result, "robustness_trials", None) or []
            # trials_returns 由界面层从 OFAT payload 顶层读出来再挂；OFAT 没存就跳过 PBO
            trials_returns = getattr(result, "robustness_trials_returns", None) or []
            analysis["robustness"] = analyze_experiment(
                {
                    "trades": [{"pnl": float(getattr(t, "pnl", 0) or 0)} for t in trades],
                    "trials": trials,
                    "trials_returns": trials_returns,
                }
            )
        except Exception as exc:  # noqa: BLE001
            analysis["robustness"] = {
                "skipped": True,
                "skip_reason": f"稳健性分区算不出：{exc}",
            }

    # 写回结果，归档时进 report.json
    try:
        result.analysis = analysis
    except Exception:  # noqa: BLE001
        pass
    return analysis


def format_analysis_lines(analysis: dict[str, Any] | None) -> list[str]:
    """历史回测报告正文里的路径风险 + 蒙特卡洛几节。"""
    box = dict(analysis or {})
    if not box:
        return []
    lines: list[str] = []
    path = box.get("path_risk")
    if path:
        lines.extend(format_risk_lines(path))
    mc = box.get("monte_carlo")
    if mc:
        lines.extend(format_monte_carlo_lines(mc))
        exec_box = mc.get("execution") if isinstance(mc, dict) else None
        if exec_box:
            # 报告里改口：回撤超阈值概率，不叫穿仓
            exec_lines = format_execution_monte_carlo_lines(exec_box)
            lines.extend(exec_lines)
    return [line for line in lines if str(line).strip()]
