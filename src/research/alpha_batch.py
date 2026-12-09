"""Alpha101 / Alpha158 时序可算子集 → scan 的 extra_factors。

本项目 datasets 已是单合约滚动实现（无股票截面 cs_*），可直接并入因子挖掘。
回归/震荡风格若扫出，只作过滤提醒，不新增震荡引擎。
"""

from __future__ import annotations

from typing import Callable

import pandas as pd

from src.factor.datasets.alpha_101 import ALPHA_FNS
from src.factor.datasets.alpha_158 import WQ_FNS
from src.research.expressions import ExprFactorSpec


def _wrap(fn: Callable[[pd.DataFrame], pd.Series]) -> Callable[[pd.DataFrame], pd.Series]:
    """包一层，避免扫描时抛错拖垮整批。"""

    def _compute(df: pd.DataFrame) -> pd.Series:
        try:
            series = fn(df)
        except Exception:  # noqa: BLE001
            return pd.Series(float("nan"), index=df.index)
        if series is None:
            return pd.Series(float("nan"), index=df.index)
        return pd.to_numeric(series, errors="coerce").reindex(df.index)

    return _compute


def build_alpha_extra_factors(
    *,
    include_101: bool = True,
    include_158: bool = True,
    names_101: list[str] | None = None,
    names_158: list[str] | None = None,
) -> dict[str, tuple[Callable[[pd.DataFrame], pd.Series], ExprFactorSpec]]:
    """构造 scan_regularities 可吃的 extra_factors。

    expr 字段写成 ``__alpha__:<name>``，供候选池识别来源；
    一键 expr_rule 只对真正的用户表达式生效，Alpha 批量子集请走组合回测验收。
    """
    out: dict[str, tuple[Callable[[pd.DataFrame], pd.Series], ExprFactorSpec]] = {}
    if include_101:
        targets = names_101 if names_101 is not None else sorted(ALPHA_FNS.keys())
        for name in targets:
            fn = ALPHA_FNS.get(name)
            if fn is None:
                continue
            doc = (fn.__doc__ or name).strip().splitlines()[0][:120]
            spec = ExprFactorSpec(
                id=str(name),
                title=f"Alpha101·{name}",
                logic=doc,
                expr=f"__alpha__:{name}",
                group="alpha101",
            )
            out[str(name)] = (_wrap(fn), spec)
    if include_158:
        targets = names_158 if names_158 is not None else sorted(WQ_FNS.keys())
        for name in targets:
            fn = WQ_FNS.get(name)
            if fn is None:
                continue
            doc = (fn.__doc__ or name).strip().splitlines()[0][:120]
            spec = ExprFactorSpec(
                id=str(name),
                title=f"Alpha158·{name}",
                logic=doc,
                expr=f"__alpha__:{name}",
                group="alpha158",
            )
            out[str(name)] = (_wrap(fn), spec)
    return out
