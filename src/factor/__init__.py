"""
因子研究框架 vNext。

模块划分：
- processor   去极值 / 标准化 / 中性化
- performance IC / ICIR / 分位收益 / 多空 / 换手率 / Tear Sheet
- expression  字符串公式 → 因子值（安全 AST 白名单）
- lab         主入口：analyze_factor / sweep_exprs
- datasets    Alpha101 / Alpha158 经典清单（纯函数）
- models      ML 模型集成（路线图 3.2.1）：LassoCV / LightGBM / MLP + IC 回退

底层依赖 src.indicators（算子/指标）；models 子包依赖 sklearn/lightgbm；都不依赖 src.strategy 以上。
"""

from __future__ import annotations

from . import datasets
from .expression import (
    eval_factor_expr,
    build_factor_frame_from_exprs,
    list_available_functions,
)
from .lab import analyze_factor, sweep_exprs, pretty_print_perf
from .performance import (
    FactorPerf,
    evaluate_factor,
    forward_return,
    ic_decay,
    ic_mean,
    icir,
    long_short_ts,
    quantile_returns_ts,
    tear_sheet,
    turnover_ts,
)
from .processor import (
    neutralize_cross_section,
    neutralize_regression,
    process_factor,
    standardize_decay_rank,
    standardize_rank,
    standardize_zscore,
    winsorize_3sigma,
    winsorize_mad,
    winsorize_quantile,
)

# models 子包（含 sklearn/lightgbm 依赖）单独 import，避免未装依赖时主 factor 包 import 失败
from . import models

__all__ = [
    # 子模块
    "datasets",
    "models",
    # 表达式引擎
    "eval_factor_expr",
    "build_factor_frame_from_exprs",
    "list_available_functions",
    # 主入口
    "analyze_factor",
    "sweep_exprs",
    "pretty_print_perf",
    # 绩效
    "FactorPerf",
    "evaluate_factor",
    "forward_return",
    "ic_decay",
    "ic_mean",
    "icir",
    "long_short_ts",
    "quantile_returns_ts",
    "tear_sheet",
    "turnover_ts",
    # 预处理
    "neutralize_cross_section",
    "neutralize_regression",
    "process_factor",
    "standardize_decay_rank",
    "standardize_rank",
    "standardize_zscore",
    "winsorize_3sigma",
    "winsorize_mad",
    "winsorize_quantile",
]
