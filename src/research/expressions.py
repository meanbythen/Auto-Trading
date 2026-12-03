"""
把 src.factor.expression 的 eval_factor_expr 转成 scan_one_symbol 能消费的 callable。

scan.py 扫每条因子的方式是：先拿到 Series，再跑 _half_stats / _window_agreement 等门控。
表达式字符串 → Series 的活交给 factor 包；这里只做薄包装。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import pandas as pd

from src.factor.expression import eval_factor_expr


@dataclass(frozen=True)
class ExprFactorSpec:
    """一条用户写的表达式因子：id / 标题 / 逻辑 / 表达式本身。"""

    id: str           # 用于 key，例如 "expr_01"
    title: str        # 候选池里显示的中文标题
    logic: str        # 经济学逻辑（必填，避免瞎扫）
    expr: str         # 实际表达式字符串
    group: str = "expr"


def make_expr_callable(spec: ExprFactorSpec) -> Callable[[pd.DataFrame], pd.Series]:
    """把 ExprFactorSpec 变成 scan_one_symbol 能消费的 callable(df) → Series。

    eval_factor_expr 在第一次调用时会 parse AST + 建 namespace；
    多个品种共享同一条 spec 时，AST 只 parse 一次（Python 模块级缓存）。
    """

    def _compute(df: pd.DataFrame) -> pd.Series:
        return eval_factor_expr(spec.expr, df)

    return _compute


def build_extra_factors(
    specs: list[ExprFactorSpec],
) -> dict[str, tuple[Callable[[pd.DataFrame], pd.Series], ExprFactorSpec]]:
    """批量构造 extra_factors：{spec.id: (callable, spec)}。

    返回 tuple 而不是只返回 callable，方便 scan.py 在 Regularity 里写入 title/logic。
    """
    out: dict[str, tuple[Callable[[pd.DataFrame], pd.Series], ExprFactorSpec]] = {}
    for spec in specs:
        out[spec.id] = (make_expr_callable(spec), spec)
    return out


def parse_expr_lines(lines: list[tuple[str, str, str]]) -> list[ExprFactorSpec]:
    """从简单的 (id, title, expr) 列表构造 ExprFactorSpec。

    UI 里用户每行写一条，dialog 层负责收集成 tuple list。
    """
    return [
        ExprFactorSpec(
            id=str(i),
            title=str(title),
            logic=f"用户表达式：{expr}",
            expr=str(expr).strip(),
        )
        for i, (title, logic, expr) in enumerate(lines)
        if str(expr).strip()
    ]


def parse_expr_text(raw_text: str) -> dict[str, tuple[Callable[[pd.DataFrame], pd.Series], ExprFactorSpec]] | None:
    """把多行文本解析成 extra_factors dict。

    每行格式："标题 | 经济学逻辑 | 表达式"（竖线分隔）。
    以 # 开头的行跳过，空行跳过。返回 None 表示用户没写任何有效表达式。

    用法（UI 层）::

        extra = parse_expr_text(self.expr_edit.toPlainText())
        scan_regularities(bars, ..., extra_factors=extra)
    """
    specs: list[ExprFactorSpec] = []
    line_idx = 0
    for lineno, raw in enumerate(raw_text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) >= 3:
            title, logic, expr = parts[0], parts[1], parts[2]
        elif len(parts) == 2:
            title, expr = parts[0], parts[1]
            logic = f"用户表达式（第 {lineno} 行）"
        elif len(parts) == 1:
            title = f"expr_{lineno}"
            expr = parts[0]
            logic = f"用户表达式（第 {lineno} 行）"
        else:
            continue
        if not expr:
            continue
        specs.append(ExprFactorSpec(
            id=f"expr_{line_idx}",
            title=title or f"expr_{line_idx}",
            logic=logic,
            expr=expr,
        ))
        line_idx += 1

    if not specs:
        return None
    return build_extra_factors(specs)
