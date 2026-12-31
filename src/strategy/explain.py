"""
扫描解说（给人看的白话日志）

功能：每次拉完 K 线、策略评估后，说明这根 K 线的开高低收，以及这套策略自己在看的数字。
原理：只做展示，不参与开仓。影线、针形线曾经给旧的形态策略看，现在的开仓不看它们，
所以解说里不再写「像不像 Pin」。均线波段改报方向均线、信号排列和止损均线。
"""

from __future__ import annotations

from typing import Any

import pandas as pd
from loguru import logger

from .types import StrategyAction, StrategyDecision

# 同一句话不要每 10 秒刷窗口；文件里每轮都记。键是合约。
_last_brief: dict[str, str] = {}


def _bar_headline(row: pd.Series) -> str:
    """这根已收盘 K 线的阴阳和开高低收。不判针形线，开仓也不看这个。"""
    o = float(row["open"])
    h = float(row["high"])
    lo = float(row["low"])
    c = float(row["close"])
    candle = "阳线" if c > o else ("阴线" if c < o else "十字星")
    return f"{candle} 开{o:.0f} 高{h:.0f} 低{lo:.0f} 收{c:.0f}"


def _ema_last(close: pd.Series, period: int) -> float | None:
    """取一根均线的最新值。根数不够或算出来是空，就跳过，不影响开仓。"""
    from .indicators import ema_series

    if len(close) < max(1, int(period)):
        return None
    value = float(ema_series(close, int(period)).iloc[-1])
    if value != value:
        return None
    return value


def _strategy_facts(strategy: Any, bars: pd.DataFrame) -> str:
    """均线波段解说：方向哪边、三线排没排好、止损均线在哪。其它策略没有这些数字就不写。"""
    fast = getattr(strategy, "fast_ma", None)
    slow = getattr(strategy, "slow_ma", None)
    if not isinstance(fast, int) or not isinstance(slow, int):
        return ""
    close = pd.to_numeric(bars["close"], errors="coerce")
    parts: list[str] = []
    fast_now = _ema_last(close, fast)
    single = bool(getattr(strategy, "dir_single", False))
    if single:
        if fast_now is not None and len(close) > 0:
            price = float(close.iloc[-1])
            if price > fast_now:
                side = "多头"
            elif price < fast_now:
                side = "空头"
            else:
                side = "走平"
            parts.append(
                f"方向单线EMA{fast}={fast_now:.2f}（收盘{price:.2f}，{side}）"
            )
    else:
        slow_now = _ema_last(close, slow)
        if fast_now is not None and slow_now is not None:
            if fast_now > slow_now:
                side = "多头"
            elif fast_now < slow_now:
                side = "空头"
            else:
                side = "走平"
            parts.append(f"方向EMA{fast}/{slow}={fast_now:.2f}/{slow_now:.2f}（{side}）")
    lengths = [getattr(strategy, name, None) for name in ("sig_a", "sig_b", "sig_c")]
    if all(isinstance(item, int) for item in lengths):
        values = [_ema_last(close, int(item)) for item in lengths]
        if all(item is not None for item in values):
            first, second, third = values
            if first > second > third:
                stack = "多头排列"
            elif first < second < third:
                stack = "空头排列"
            else:
                stack = "还没排好"
            parts.append(
                f"信号EMA{lengths[0]}/{lengths[1]}/{lengths[2]}"
                f"={first:.2f}/{second:.2f}/{third:.2f}（{stack}）"
            )
    stop_len = getattr(strategy, "stop_ema", None)
    if isinstance(stop_len, int):
        stop_now = _ema_last(close, stop_len)
        if stop_now is not None:
            parts.append(f"止损EMA{stop_len}={stop_now:.2f}")
    return " | ".join(parts)


def _is_holding(strategy: Any, symbol: str) -> bool:
    """按策略里的真实持仓判断，不拿 reason 里的字眼去猜。"""
    positions = getattr(strategy, "positions", None) or {}
    pos = positions.get(symbol)
    if pos is None:
        key = next((name for name in positions if str(name).lower() == str(symbol).lower()), None)
        pos = positions.get(key) if key is not None else None
    if pos is None:
        return False
    side = str(getattr(pos, "side", "flat") or "flat")
    volume = int(getattr(pos, "volume", 0) or 0)
    return side != "flat" and volume > 0


def _entry_verdict(decision: StrategyDecision, holding: bool) -> str:
    """是否符合开仓：直接翻译决策动作。"""
    if decision.action == StrategyAction.BUY_OPEN:
        return f"符合开仓条件 → 做多 | {decision.reason}"
    if decision.action == StrategyAction.SELL_OPEN:
        return f"符合开仓条件 → 做空 | {decision.reason}"
    if decision.action == StrategyAction.CLOSE:
        return f"持仓平仓信号（非新开仓）| {decision.reason}"
    # HOLD：持仓中继续拿着，还是空仓观望，看真实持仓，不看文字。
    reason = decision.reason or "无信号"
    if holding:
        return f"已有持仓，继续持有 | {reason}"
    return f"不符合开仓条件（观望）| {reason}"


def log_scan_brief(
    symbol: str,
    bars: pd.DataFrame | None,
    decision: StrategyDecision,
    strategy: Any,
    *,
    signal_tf: str = "15",
) -> None:
    """
    打出扫描解说日志。

    参数:
        symbol: 合约
        bars: 策略评估用的已收盘信号周期K线
        decision: 本轮策略结论
        strategy: 当前策略实例（保留参数，方便以后加解说）
        signal_tf: 信号周期（仅用于日志文字）
    """
    if bars is None or len(bars) == 0:
        _emit_scan_brief(symbol, f"{symbol} 扫描解说：暂无K线")
        return

    last = bars.iloc[-1]
    ts = str(bars.index[-1])
    pieces = [
        f"{symbol} 扫描解说",
        f"信号{signal_tf}m 最新已收盘 {ts}",
        _bar_headline(last),
    ]
    facts = _strategy_facts(strategy, bars)
    if facts:
        pieces.append(facts)
    pieces.append(_entry_verdict(decision, _is_holding(strategy, symbol)))
    _emit_scan_brief(symbol, " | ".join(pieces))


def _emit_scan_brief(symbol: str, text: str) -> None:
    """文件每轮都写；窗口只在这句话变了才出现（例如从观望变成开仓）。"""
    changed = _last_brief.get(symbol) != text
    _last_brief[symbol] = text
    logger.bind(ui=changed).info(text)
