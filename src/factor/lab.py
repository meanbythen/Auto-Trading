"""
因子主实验室：用一个入口函数把"因子 → 预处理 → 绩效评估 → 可视化"串起来。

对上提供：
    analyze_expr(df, expr, horizon=10)      # 用表达式字符串
    analyze_factor(df, factor_series, horizon=10)  # 用现成 Series
    sweep_exprs(df, {"mom": "...", "vol": "..."})  # 批量扫一堆表达式

对下调用 processor.process_factor 和 performance.evaluate_factor。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from .expression import eval_factor_expr
from .performance import FactorPerf, evaluate_factor, tear_sheet
from .processor import process_factor


def analyze_factor(
    df: pd.DataFrame,
    factor: pd.Series | str,
    *,
    horizon: int = 10,
    mode: str = "cum",
    window: int = 60,
    n_quantile: int = 5,
    winsorize: str = "mad",
    standardize: str = "rank",
    save_tear_sheet: str | Path | None = None,
) -> FactorPerf:
    """分析单个因子：处理 → 评估 → 可选画 Tear Sheet。

    factor 可以是 Series（已算好的因子值），也可以是表达式字符串（走 expression engine 先算）。
    """
    if isinstance(factor, str):
        f_raw = eval_factor_expr(factor, df)
    else:
        f_raw = pd.to_numeric(factor, errors="coerce").reindex(df.index)

    # 预处理
    f_clean = process_factor(
        f_raw,
        winsorize=winsorize,
        standardize=standardize,
        window=window,
    )

    # 评估
    perf = evaluate_factor(
        f_clean,
        df["close"],
        horizon=horizon,
        mode=mode,  # type: ignore[arg-type]
        window=window,
        n_quantile=n_quantile,
    )

    # 画图
    if save_tear_sheet:
        tear_sheet(
            f_clean,
            df["close"],
            horizon=horizon,
            mode=mode,  # type: ignore[arg-type]
            window=window,
            n_quantile=n_quantile,
            save_path=str(save_tear_sheet),
        )

    return perf


def sweep_exprs(
    df: pd.DataFrame,
    exprs: dict[str, str],
    *,
    horizon: int = 10,
    mode: str = "cum",
    window: int = 60,
    winsorize: str = "mad",
    standardize: str = "rank",
) -> pd.DataFrame:
    """批量扫多条表达式因子，返回一个 DataFrame，每行一条因子绩效摘要。

    列：name, ic_mean, icir, q5_q1, ls_sharpe, turnover_mean, n_samples
    """
    rows: list[dict[str, Any]] = []
    for name, expr in exprs.items():
        try:
            perf = analyze_factor(
                df,
                expr,
                horizon=horizon,
                mode=mode,  # type: ignore[arg-type]
                window=window,
                winsorize=winsorize,
                standardize=standardize,
            )
            rows.append({
                "name": name,
                "ic_mean": perf.ic_mean,
                "icir": perf.icir,
                "q5_q1": perf.q5_q1,
                "ls_sharpe": perf.ls_sharpe,
                "turnover_mean": perf.turnover_mean,
                "n_samples": perf.n_samples,
            })
        except Exception as e:  # noqa: BLE001
            rows.append({
                "name": name,
                "ic_mean": None,
                "icir": None,
                "q5_q1": None,
                "ls_sharpe": None,
                "turnover_mean": None,
                "n_samples": 0,
                "error": str(e),
            })
    return pd.DataFrame(rows)


def pretty_print_perf(name: str, perf: FactorPerf) -> str:
    """把 FactorPerf 格式化成易读的单行字符串（console 输出用）。"""
    parts = [f"[{name}]"]
    if perf.ic_mean is not None:
        parts.append(f"IC={perf.ic_mean:+.4f}")
    if perf.icir is not None:
        parts.append(f"ICIR={perf.icir:+.2f}")
    if perf.q5_q1 is not None:
        parts.append(f"Q5-Q1={perf.q5_q1:+.4f}")
    if perf.ls_sharpe is not None:
        parts.append(f"LS_Sharpe={perf.ls_sharpe:+.2f}")
    if perf.turnover_mean is not None:
        parts.append(f"TO={perf.turnover_mean:.3f}")
    parts.append(f"N={perf.n_samples}")
    return " ".join(parts)
