"""候选池 ↔ ML 因子组合桥接。

把 `data/因子挖掘候选池.json` 里勾选的条目变成 `FactorComboTab` 可消费的因子列表，
让"先扫统计候选 → 再 ML 加权合成"的闭环能跑通。

不影响原有 ML 因子池（硬编码的 12 条），只多一个「从候选池加载」入口。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
from loguru import logger

from .factors import (
    FACTOR_BY_ID,
    PAIR_BY_ID,
    compute_factor_frame,
)
from .pool import load_pool
from .scan import _interaction


# ── 候选池条目 → ML 因子池条目映射 ────────────────────────────────────────

def _strip_horizon(item_id: str) -> str:
    """候选池 item.id 可能带 |h3 / |h6 / |h12 后缀（扫描 horizon 标记）。

    ML 组合只用因子本身，不关心往后看几根（那是旧因子挖掘的扫描维度）。
    去掉后缀，拿到纯因子 id 或双因子组合 id。
    """
    return item_id.split("|h")[0]


def load_selected_from_pool(root: Path | str) -> list[dict[str, Any]]:
    """读候选池，返回 selected=True 的条目（不含 horizon 后缀）。"""
    pool = load_pool(Path(root))
    items: list[dict[str, Any]] = []
    for raw in pool.get("items") or []:
        if raw.get("selected"):
            clean_id = _strip_horizon(str(raw.get("id") or ""))
            if not clean_id:
                continue
            entry = dict(raw)
            entry["clean_id"] = clean_id
            items.append(entry)
    return items


def classify_pool_item(clean_id: str) -> tuple[str, str] | None:
    """判断 clean_id 对应什么类型的因子。

    返回 (kind, canonical_id) 或 None（找不到定义）。

    kind 取值:
      "factor"  — 旧因子目录 FACTORS 里的单因子
      "pair"    — PAIRS 里的双因子组合
    """
    # 双因子组合 id 格式统一：候选池里用 "ret_5×ret_20" 或 "ret_5|ret_20"，
    # PAIR_BY_ID 里用 "ret_5|ret_20"（竖线分隔）。两种写法都标准化成竖线。
    normalized = clean_id.replace("×", "|").replace("*", "|")
    if normalized in PAIR_BY_ID:
        return ("pair", normalized)
    if clean_id in PAIR_BY_ID:
        return ("pair", clean_id)
    if clean_id in FACTOR_BY_ID:
        return ("factor", clean_id)
    if normalized in FACTOR_BY_ID:
        return ("factor", normalized)
    return None


def build_factor_frame_from_pool_items(
    items: list[dict[str, Any]],
    bars: pd.DataFrame,
) -> pd.DataFrame:
    """对候选池勾选的条目逐条计算因子序列，拼成 DataFrame。

    返回的 DataFrame:
      - index 与 bars.index 对齐
      - 列名: clean_id（如 ret_5、ret_5×ret_20、ret_20 等）
      - 所有因子自动 shift(1) 防前视偏差
      - 算不了的列跳过，不报错
    """
    if bars is None or len(bars) < 30:
        return pd.DataFrame(index=getattr(bars, "index", []))

    # 先算一次完整因子目录（后面 pair 会用到）
    frame = compute_factor_frame(bars)
    result = pd.DataFrame(index=bars.index)
    computed = set()

    for item in items:
        cid = str(item.get("clean_id") or "")
        if not cid or cid in computed:
            continue
        typed = classify_pool_item(cid)
        try:
            series = None
            already_shifted = False
            if typed is None:
                # 表达式因子：从条目 details.expr / expr 字段取公式
                expr = _expr_from_item(item)
                if not expr:
                    logger.debug("桥接跳过 {}: 目录里找不到，也没有表达式", cid)
                    continue
                from src.factor.expression import eval_factor_expr

                # eval_factor_expr 默认 shift_protection=True，已防前视，不再二次 shift
                series = eval_factor_expr(expr, bars, shift_protection=True)
                already_shifted = True
            else:
                kind, canonical = typed
                if kind == "factor":
                    spec = FACTOR_BY_ID[canonical]
                    series = spec.compute(bars)
                elif kind == "pair":
                    pair = PAIR_BY_ID[canonical]
                    left = frame[pair.left] if pair.left in frame.columns else None
                    right = frame[pair.right] if pair.right in frame.columns else None
                    if left is None or right is None:
                        continue
                    series = _interaction(left, right)
                else:
                    continue
            if series is None or len(series) == 0:
                continue
            shifted = series if already_shifted else series.shift(1)
            # 防前视偏差：硬编码因子仍手动 shift(1)；表达式引擎已自带保护
            result[cid] = shifted
            computed.add(cid)
            logger.debug("桥接因子 {} ok  (n={}, na_ratio={:.1%})",
                         cid, len(series), pd.Series(shifted).isna().mean())
        except Exception as exc:  # noqa: BLE001
            logger.warning("桥接因子 {} 失败: {}", cid, exc)

    return result


def _expr_from_item(item: dict[str, Any]) -> str:
    """从候选池条目里取出表达式字符串。"""
    expr = str(item.get("expr") or "").strip()
    if expr:
        return expr
    details = item.get("details") if isinstance(item.get("details"), dict) else {}
    return str(details.get("expr") or "").strip()
