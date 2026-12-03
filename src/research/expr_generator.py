"""
把 scan.py 产出的 Regularity 一键生成 `[strategy.expr_rule]` 配置小节。

只处理 kind=="表达式" 的 Regularity（Phase 3 extra_factors 里的用户表达式）。
硬编码 FACTORS 的 Regularity 没有 expr 字段，这里跳过。

用法::

    from src.research.expr_generator import generate_strategy_config
    cfg_text = generate_strategy_config(selected_regularities, engine_name="expr_rule")
    # 直接粘到 strategy.toml 里就能用
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


from .scan import Regularity


# ── 把 scan 的 ExprFactorSpec 挂回 Regularity（scan.py Phase 3 已有逻辑） ──

@dataclass(frozen=True)
class StrategyConfig:
    """生成的策略配置片段 + 元信息。"""

    engine: str                     # "expr_rule" 或 alias
    section_key: str                # "strategy.expr_rule"
    ini_text: str                   # 可直接粘进 strategy.toml 的 INI 片段
    title: str                      # 因子中文名
    expr: str                       # 因子表达式
    horizon: int                    # scan 里的 horizon（不是策略的信号周期）
    symbols: list[str]              # 过门的品种
    reason: str                     # 解释性文本（经济学逻辑 + IC + FDR adj_p）


# ── 主入口 ────────────────────────────────────────────────────────────────────

def generate_strategy_config(
    item: Regularity,
    *,
    engine_name: str = "expr_rule",
    atr_stop_mult: float = 2.0,
    atr_period: int = 20,
    threshold_mode: str = "rolling_quantile",  # "rolling_quantile" | "fixed_from_details"
    q_long: float = 0.95,
    q_short: float = 0.05,
    threshold_window: int = 200,
    exit_on_reverse: bool = True,
) -> StrategyConfig | None:
    """单条 Regularity → StrategyConfig。expr 字符串从 `_expr_by_id` 反查（见下）。

    返回 None 的情况：
    - Regularity.kind != "表达式"（硬编码 FACTORS 没有 expr，跳过）
    - 反查不到 expr 字符串
    """
    # 只处理表达式因子（硬编码 FACTORS 路径暂不支持）
    if item.kind != "表达式":
        return None

    expr = _extract_expr(item)
    if not expr:
        return None

    # 阈值模式
    threshold_block = _threshold_block(
        item, mode=threshold_mode, q_long=q_long, q_short=q_short, threshold_window=threshold_window
    )

    # 注释头：把 scan 的元信息写进去，方便以后看配置
    reason_lines = [
        "# 来自 scan.py 候选池（2026-12-03 自动生成）",
        f"# 因子名: {item.title}",
        f"# 经济学逻辑: {item.logic}",
        f"# scan horizon: {item.horizon}",
        f"# 过门品种: {', '.join(item.symbols) if item.symbols else '—'}",
    ]
    ic_mean = item.details.get("ic_mean")
    t_first = item.details.get("t_first")
    t_second = item.details.get("t_second")
    adj_p = item.details.get("adj_p")
    if ic_mean is not None:
        reason_lines.append(f"# scan IC mean: {ic_mean:+.4f}")
    if t_first is not None:
        reason_lines.append(f"# 两半显著 t_first={t_first:+.2f}")
    if t_second is not None:
        reason_lines.append(f"# 两半显著 t_second={t_second:+.2f}")
    if adj_p is not None:
        reason_lines.append(f"# BH-FDR adjusted p={adj_p:.4f}")

    lines = reason_lines + [
        f"[strategy.{engine_name}]",
        f"expr = \"{expr}\"",
        *threshold_block,
        f"atr_stop_mult = {atr_stop_mult}",
        f"atr_period = {atr_period}",
        f"exit_on_reverse = {'true' if exit_on_reverse else 'false'}",
        "",
    ]
    ini_text = "\n".join(lines)

    return StrategyConfig(
        engine=engine_name,
        section_key=f"strategy.{engine_name}",
        ini_text=ini_text,
        title=item.title,
        expr=expr,
        horizon=item.horizon,
        symbols=list(item.symbols),
        reason=item.logic,
    )


def generate_batch(
    items: list[Regularity],
    **kwargs: Any,
) -> list[StrategyConfig]:
    """批量生成，过滤掉返回 None 的。"""
    out: list[StrategyConfig] = []
    for item in items:
        cfg = generate_strategy_config(item, **kwargs)
        if cfg is not None:
            out.append(cfg)
    return out


def generate_ini_bundle(
    items: list[Regularity],
    *,
    prefix: str = "expr_rule_",
    **kwargs: Any,
) -> str:
    """把多条 StrategyConfig 拼成一个大 INI 块（用不同 section 名，如 expr_rule_01/02/...）。

    注意：ExprRuleStrategy 目前只认 [strategy.expr_rule] 单块。
    批量生成的语义是"把每条分别粘进各自的 strategy.toml 里跑"，不是一个 tom 里塞 N 个引擎。
    """
    configs = generate_batch(items, **kwargs)
    pieces: list[str] = []
    for i, cfg in enumerate(configs, start=1):
        # 给每段加唯一编号注释
        header = f"# ===== {prefix}{i}: {cfg.title} =====\n"
        pieces.append(header + cfg.ini_text)
    return "\n".join(pieces)


# ── Expr 反查机制 ──────────────────────────────────────────────────────────────
# scan.py 在 Phase 3 里把 ExprFactorSpec 塞到 extra_factors 里传给 scan_regularities，
# 但 Regularity 本身没有 expr 字段（只有 kind/group/id）。
# 所以 scan_regularities 里需要把 expr 也挂到 Regularity 上——改 scan.py 加一行正则。
# 为避免强耦合，这里提供一个可选的全局 registry：scan.py 也可以填进去。

_EXPR_REGISTRY: dict[str, str] = {}


def register_expr(id_: str, expr: str) -> None:
    """scan.py / expressions.py 在构造 extra_factors 时可以 register，方便反查。"""
    _EXPR_REGISTRY[str(id_)] = str(expr)


def _lookup_expr(item_or_id: str | Regularity) -> str | None:
    """Expr 反查：优先从 Regularity.details["expr"] 里取（scan.py Phase 3 已写入）；
    再查全局 registry；都没就返回 None。"""
    if isinstance(item_or_id, Regularity):
        expr = str(item_or_id.details.get("expr", "") or "")
        if expr:
            return expr
        id_ = str(item_or_id.id)
    else:
        id_ = str(item_or_id)
    return _EXPR_REGISTRY.get(id_)


def _extract_expr(item: Regularity) -> str | None:
    """generate_strategy_config 内部用的提取函数——优先用 _lookup_expr，次选 details.expr。"""
    expr = _lookup_expr(item)
    if expr:
        return expr
    expr = str(item.details.get("expr", "") or "")
    return expr or None


# ── 阈值块生成 ─────────────────────────────────────────────────────────────────

def _threshold_block(
    item: Regularity,
    *,
    mode: str,
    q_long: float,
    q_short: float,
    threshold_window: int,
) -> list[str]:
    """生成 1~3 行 INI 配置：阈值模式不同，输出不同。"""
    if mode == "rolling_quantile":
        return [
            f"q_long = {q_long}",
            f"q_short = {q_short}",
            f"threshold_window = {threshold_window}",
        ]
    if mode == "fixed_from_details":
        # 从 scan.details 里取（scan.py 没固定阈值，跳过）
        return [
            "# fixed threshold 模式暂不支持（scan 只产出统计量）",
            "# 回退到滚动分位:",
            f"q_long = {q_long}",
            f"q_short = {q_short}",
        ]
    # 默认滚动分位
    return [
        f"q_long = {q_long}",
        f"q_short = {q_short}",
        f"threshold_window = {threshold_window}",
    ]
