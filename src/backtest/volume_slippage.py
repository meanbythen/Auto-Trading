"""按参与成交量估算的滑点，只给研究报告做对照。

功能：回答「如果不用固定跳数，而按这笔手数占这根 K 线成交量的比例来加滑点，
成交价会差多少」。算出来的价格不写入真正的开仓价、平仓价，也不进净盈亏。

原理：
参与比例 = 手数 / 这根成交量，并且不超过配置的上限。
对照价 = 成交参考价 ± 参考价 × 冲击系数 × 参与比例。
买入往上加，卖出往下减，所以对照只会更差，不会更有利。
这根没有成交量、手数不是正数、或参考价不是正数时，对照价留空，
调用方继续用原来的跳数成交价。

默认冲击系数 0.1、参与上限 0.1：吃掉这根一成成交量时，对照价大约再让 1%。
这两个数只影响对照列。优化器打分和实盘委托价仍看 slippage_ticks。
"""

from __future__ import annotations

from typing import Any


def settings(cfg: dict[str, Any] | None) -> tuple[float, float]:
    """从配置抄出对照用的冲击系数和参与上限。写错时退回默认，不改跳数。"""
    box = cfg if isinstance(cfg, dict) else {}
    backtest = box.get("backtest") if isinstance(box.get("backtest"), dict) else {}
    return _ratio(backtest.get("volume_slip_impact"), 0.1), _ratio(
        backtest.get("volume_slip_max_share"), 0.1
    )


def _ratio(raw: Any, default: float) -> float:
    """比例必须在 0 到 1 之间。空或写错就用默认值。"""
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if value < 0:
        return 0.0
    if value > 1:
        return 1.0
    return value


def read_bar_volume(bar: Any) -> float | None:
    """读这根 K 线的成交量。没有、不是正数，就当算不出对照。"""
    if bar is None:
        return None
    row = bar
    if getattr(bar, "ndim", 1) == 2 and hasattr(bar, "iloc"):
        try:
            if len(bar) <= 0:
                return None
            row = bar.iloc[-1]
        except TypeError:
            return None
    try:
        raw = row["volume"]
    except (KeyError, IndexError, TypeError):
        return None
    if hasattr(raw, "iloc"):
        try:
            raw = raw.iloc[0]
        except (IndexError, TypeError):
            return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if value != value or value <= 0:
        return None
    return value


def compare_price(
    ref: float,
    *,
    is_buy: bool,
    lots: int,
    bar_volume: float | None,
    impact: float,
    max_share: float,
) -> float | None:
    """按参与比例给出对照成交价。不能算时返回 None，表示仍只看跳数。

    参与比例先被上限截住，避免一笔小 K 线被算成吃完整根成交量。
    """
    try:
        base = float(ref)
        size = int(lots)
    except (TypeError, ValueError):
        return None
    if not base > 0 or size <= 0 or bar_volume is None or not bar_volume > 0:
        return None
    if impact <= 0 or max_share <= 0:
        return round(base, 10)
    share = min(size / float(bar_volume), float(max_share))
    if share <= 0:
        return round(base, 10)
    adverse = base * float(impact) * share
    price = base + adverse if is_buy else base - adverse
    if not price > 0:
        return None
    return round(price, 10)


def blend_entry(previous: float | None, previous_lots: int, added: float | None, added_lots: int) -> float | None:
    """加仓时把两笔对照开仓价按手数加权。任何一笔算不出，整笔对照就留空。"""
    if previous is None or added is None:
        return None
    total = int(previous_lots) + int(added_lots)
    if total <= 0:
        return None
    return round((float(previous) * int(previous_lots) + float(added) * int(added_lots)) / total, 10)


def format_trade_compare(trade: Any) -> str:
    """成交明细末尾的对照文字。不参与净盈亏。"""
    entry_alt = getattr(trade, "volume_slip_entry", None)
    exit_alt = getattr(trade, "volume_slip_exit", None)
    if entry_alt is None and exit_alt is None:
        return " 量滑点对照 —（没有成交量，成交价仍按跳数）"

    def one(alt: float | None, official: float, label: str) -> str:
        if alt is None:
            return f"{label}—"
        return f"{label}{float(alt) - float(official):+.2f}"

    return (
        " 量滑点对照 "
        + one(entry_alt, getattr(trade, "entry_price", 0) or 0, "开")
        + " "
        + one(exit_alt, getattr(trade, "exit_price", 0) or 0, "平")
        + "（不进净盈亏）"
    )


def format_section_line() -> str:
    """报告里先说明这一列是什么，避免把它当成已经采用的成交价。"""
    return (
        "成交量滑点对照  若按手数占这根成交量的比例来加滑点，成交价会差多少。"
        "净盈亏、优化打分和实盘委托价仍用跳数。"
    )
