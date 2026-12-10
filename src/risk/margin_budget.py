"""多品种保证金预算。

功能：按每个品种的波动，算出它最多占用多少比例的保证金预算。
PositionSizer 只有在 risk.vol_margin_budget 打开时才调用。这个开关默认关闭，
关闭时开仓手数与原来逐笔一致。组合回测里的共享保证金池不在这里，两边各算各的。

原理：
期货不能把股票组合优化里「权重加起来等于 1」直接当成手数。
这里的数字是保证金预算占比。手数仍用价格、合约乘数、保证金率去换，
并且不能超过现有的单笔风险和单笔上限，最后取更小的那个。

逆波动：波动越大，分到的占比越小。占比 = (1 / 波动) / 全部 (1 / 波动) 之和，
再乘以上限。上限默认 1，表示这些占比加起来不超过 100% 的预算。

单品种时返回 1.0，手数不因此变少。
任何一个品种的波动不是正数，整次分配作废并返回空字典。
调用方应保持原来的手数，不能把剩下的那个品种当成全仓。

窗口长度只从配置读取，不在同一段行情上搜索「哪段窗口赚得多」。
要比较不同窗口，用策略优化里已经有的训练段和冻结段分开看。
"""

from __future__ import annotations

from typing import Any


def _section(cfg: dict[str, Any] | None, key: str) -> dict[str, Any]:
    """取出配置里已经确认是字典的一节。

    配置缺了、这一节没写、或者写的不是字典，都当成「这一节不存在」。
    调用方接着用自己写明的默认值。这样不会对 None 再取字段。
    """
    if not isinstance(cfg, dict):
        return {}
    section = cfg.get(key)
    if isinstance(section, dict):
        return section
    return {}


def window_bars(cfg: dict[str, Any] | None, default: int = 20) -> int:
    """读波动窗口有几根已收盘 K 线。写错或小于 2 时用默认，不在行情上搜索窗口。"""
    risk = _section(cfg, "risk")
    raw = risk.get("vol_margin_window", default)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = default
    return value if value >= 2 else default


def budget_cap(cfg: dict[str, Any] | None, default: float = 1.0) -> float:
    """占比之和的上限，收在 (0, 1]。写错时用 1，表示预算可以加满，但仍按波动切开。"""
    risk = _section(cfg, "risk")
    raw = risk.get("vol_margin_cap", default)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = default
    if not value > 0:
        return default
    return min(value, 1.0)


def budget_enabled(cfg: dict[str, Any] | None) -> bool:
    """开关没写或写关闭时，仓位计算不读波动。旧配置因此不会改手数。"""
    from src.strategy.types import config_flag

    risk = _section(cfg, "risk")
    return config_flag(risk.get("vol_margin_budget"), default=False)


def budget_shares(
    volatility: dict[str, float] | None,
    *,
    cap: float = 1.0,
) -> dict[str, float]:
    """全部品种波动都是正数才分配。缺一个或有一个不是正数，整次作废。

    作废时返回空字典。调用方保持原来的手数，不要把还剩下的品种当成可以占满预算。
    """
    if not volatility:
        return {}
    for raw in volatility.values():
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return {}
        if not value > 0:
            return {}
    return inverse_vol_budget(volatility, cap=cap)


def trailing_volatility(bars: Any, window: int) -> float | None:
    """用最近 window 根已经收完的收盘涨跌幅，算标准差。不够长或没有波动就返回空。

    只看调用方传来的 K 线，不向后偷看。窗口长度不在这里挑选。
    """
    if bars is None or int(window) < 2:
        return None
    close = bars
    if hasattr(bars, "columns") and "close" in getattr(bars, "columns", []):
        close = bars["close"]
    try:
        series = close.astype(float)
    except (TypeError, ValueError, AttributeError):
        return None
    returns = series.pct_change().dropna()
    if len(returns) < int(window):
        return None
    tail = returns.iloc[-int(window) :]
    try:
        value = float(tail.std(ddof=0))
    except (TypeError, ValueError):
        return None
    if value != value or not value > 0:
        return None
    return value


def live_volatility_map(
    last_bars: dict[str, Any] | None,
    symbols: list[str] | None,
    window: int,
) -> dict[str, float] | None:
    """从各品种最近一根已收盘 K 线里抄波动。任何一个算不出，就整张表作废。"""
    names = [str(item).strip() for item in (symbols or []) if str(item).strip()]
    if len(names) < 1:
        return None
    cached = last_bars if isinstance(last_bars, dict) else {}
    found: dict[str, float] = {}
    for name in names:
        packed = cached.get(name.lower())
        if packed is None:
            packed = cached.get(name)
        closed = packed[0] if isinstance(packed, tuple) and packed else packed
        value = trailing_volatility(closed, window)
        if value is None:
            return None
        found[name] = value
    return found


def inverse_vol_budget(
    volatility: dict[str, float],
    *,
    cap: float = 1.0,
) -> dict[str, float]:
    """按逆波动分配保证金预算占比。

    参数:
        volatility: 品种到波动的映射。波动必须是正数，否则该品种被跳过。
        cap: 全部占比之和的上限，必须落在 (0, 1]。超过 1 会先收成 1。

    返回:
        品种到占比。空字典表示这次分配不可用。
    """
    try:
        limit = float(cap)
    except (TypeError, ValueError):
        return {}
    if not (limit > 0):
        return {}
    limit = min(limit, 1.0)

    clean: dict[str, float] = {}
    for name, raw in (volatility or {}).items():
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if value > 0 and name:
            clean[str(name)] = value
    if not clean:
        return {}
    # 只有一个品种时不削减。多品种才按逆波动把总预算切开。
    if len(clean) == 1:
        name = next(iter(clean))
        return {name: 1.0}

    inverse = {name: 1.0 / value for name, value in clean.items()}
    total = sum(inverse.values())
    if not (total > 0):
        return {}
    shares = {name: weight / total * limit for name, weight in inverse.items()}
    # 浮点相加可能略高于上限，把超出的部分从最大的一档里扣掉。
    overflow = sum(shares.values()) - limit
    if overflow > 1e-12:
        largest = max(shares, key=lambda name: shares[name])
        shares[largest] = max(0.0, shares[largest] - overflow)
    return shares
