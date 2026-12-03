"""因子重要性辅助入口：当 sklearn/lightgbm 不可用时回退到 IC 绝对值排序。"""

from __future__ import annotations

import numpy as np
import pandas as pd

from ..performance import ic_series


def ic_importance(
    features: pd.DataFrame,
    forward_return: pd.Series,
    *,
    method: str = "mean_abs",
    ic_method: str = "spearman",
) -> pd.Series:
    """不用 ML 模型也能算"重要性"——每个因子和 forward_return 的平均|IC|。

    ic_method: "spearman"（秩相关= rank IC，默认）或 "pearson"（ Pearson IC）。
    """
    results: dict[str, float] = {}
    fwd = pd.to_numeric(forward_return, errors="coerce").dropna()

    for col in features.columns:
        s = pd.to_numeric(features[col], errors="coerce")
        common_idx = s.dropna().index.intersection(fwd.index)
        if len(common_idx) < 20:
            results[col] = 0.0
            continue

        ic = ic_series(s.reindex(common_idx), fwd.reindex(common_idx), method=ic_method)
        ic_clean = ic.dropna()
        if len(ic_clean) == 0:
            results[col] = 0.0
            continue

        if method == "mean_abs":
            score = float(np.abs(ic_clean).mean())
        elif method == "median_abs":
            score = float(np.abs(ic_clean).median())
        elif method == "mean_sq":
            score = float((ic_clean ** 2).mean())
        elif method == "t_stat":
            score = float(np.abs(ic_clean.mean() / max(ic_clean.std(ddof=1) / np.sqrt(len(ic_clean)), 1e-10)))
        else:
            raise ValueError(f"unknown method: {method!r}")
        results[col] = score

    return pd.Series(results).sort_values(ascending=False)


def select_top_k_factors(
    features: pd.DataFrame,
    forward_return: pd.Series,
    *,
    k: int = 10,
    method: str = "mean_abs",
) -> pd.DataFrame:
    """返回前 k 个最重要因子的 DataFrame（IC 绝对值排序）。"""
    imp = ic_importance(features, forward_return, method=method)
    top_names = list(imp.head(k).index)
    return features[top_names]


__all__ = [
    "ic_importance",
    "select_top_k_factors",
]
