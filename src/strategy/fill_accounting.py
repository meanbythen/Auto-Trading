"""
成交记账与止损三层共用工具。

功能：
  1) 开仓成交手数累加（部分成交 / 同向加仓），开仓价改加权均价；
  2) 成交价相对信号止损的方向安全校验：跳空越过止损时按 ATR 或比例重算。

原理：
  以前只有均线波段完整做了这两步，其它引擎用本笔手数覆盖持仓、止损也不重算，
  部分成交后策略仓会小于账本，集合竞价跳空后可能立刻被触价平掉。
  这里抽成宿主能力，策略 on_filled 与柜台条件单共用同一套口径。
"""

from __future__ import annotations

from typing import Any, Literal

from loguru import logger

from src.domain.position import PositionState

Side = Literal["long", "short"]


def apply_open_lots(
    pos: PositionState,
    side: Side,
    price: float,
    volume: int,
) -> None:
    """开仓成交写入持仓：同向累加手数并重算均价，反向/空仓则整笔替换。

    参数:
        pos: 策略记住的持仓对象（原地修改）
        side: 本笔开仓方向 long/short
        price: 成交价
        volume: 本笔成交手数（已成交部分）
    """
    lots = max(0, int(volume or 0))
    px = float(price or 0.0)
    if lots <= 0:
        return
    if pos.side == side and int(pos.volume or 0) > 0:
        old_v = int(pos.volume)
        old_p = float(pos.entry_price or px)
        new_v = old_v + lots
        pos.volume = new_v
        # 加权均价：旧仓成本 + 本笔成本，再除以总手数
        pos.entry_price = (old_p * old_v + px * lots) / max(1, new_v)
    else:
        pos.side = side
        pos.volume = lots
        pos.entry_price = px


def stop_direction_violated(side: Side, fill_price: float, stop_price: float) -> bool:
    """成交价是否已经越过止损价（再挂条件单会瞬间触发）。

    多仓止损应在成交价下方；空仓止损应在成交价上方。
    """
    fill = float(fill_price or 0.0)
    stop = float(stop_price or 0.0)
    if fill <= 0 or stop <= 0:
        return False
    if side == "long" and fill <= stop:
        return True
    if side == "short" and fill >= stop:
        return True
    return False


def resolve_stop_after_fill(
    side: Side,
    fill_price: float,
    stop_in: float,
    *,
    atr: float | None = None,
    atr_mult: float = 2.0,
    pct_fallback: float | None = None,
    log_ctx: str = "",
) -> tuple[float, bool]:
    """成交后重算方向安全的止损价。

    返回 (止损价, 是否发生了修正)。
    未越界时原样返回 stop_in；越界时优先用 atr_mult×ATR，再退回固定比例。
    """
    fill = float(fill_price or 0.0)
    stop = float(stop_in or 0.0)
    if fill <= 0:
        return stop, False
    # 没有预设止损（0）时不要用成交价冒充止损，否则会立刻触价
    if stop <= 0:
        return 0.0, False
    if not stop_direction_violated(side, fill, stop):
        return stop, False

    mult = max(0.1, float(atr_mult or 2.0))
    atr_v = float(atr or 0.0)
    if atr_v > 0:
        new_stop = fill - mult * atr_v if side == "long" else fill + mult * atr_v
        logger.warning(
            "成交止损方向冲突已修正{} side={} fill={} old_stop={} → new_stop={} ({}×ATR={:.4f})",
            f" {log_ctx}" if log_ctx else "",
            side,
            fill,
            stop,
            new_stop,
            mult,
            atr_v,
        )
        return float(new_stop), True

    pct = float(pct_fallback) if pct_fallback is not None else max(0.001, mult * 0.01)
    pct = max(0.001, pct)
    new_stop = fill * (1.0 - pct if side == "long" else 1.0 + pct)
    logger.warning(
        "成交止损方向冲突已修正{} side={} fill={} old_stop={} → new_stop={} (ATR 不可用，比例 {:.2%})",
        f" {log_ctx}" if log_ctx else "",
        side,
        fill,
        stop,
        new_stop,
        pct,
    )
    return float(new_stop), True


def atr_from_bars(bars: Any, period: int = 14) -> float | None:
    """从 K 线表估最新 ATR；失败返回 None，调用方再走比例兜底。"""
    if bars is None:
        return None
    try:
        import pandas as pd

        from src.strategy.indicators import average_true_range
        from src.strategy.slope import latest_atr

        n = int(period or 14)
        if hasattr(bars, "__len__") and len(bars) <= 1:
            return None
        # 与均线波段同一套 latest_atr；失败再退回整列 ATR 末值
        try:
            close_s = pd.to_numeric(bars["close"], errors="coerce").astype(float)
            val = latest_atr(bars, close_s, n)
            if val is not None and float(val) > 0:
                return float(val)
        except Exception:  # noqa: BLE001
            pass
        series = average_true_range(bars, n)
        if series is None or len(series) == 0:
            return None
        last = float(series.iloc[-1])
        return last if last > 0 else None
    except Exception:  # noqa: BLE001
        return None


def book_open_fill(
    pos: PositionState,
    *,
    side: Side,
    price: float,
    volume: int,
    stop_in: float,
    atr: float | None = None,
    atr_mult: float = 2.0,
    pct_fallback: float | None = None,
    log_ctx: str = "",
) -> float:
    """开仓成交一站式记账：累加手数 + 方向安全止损，返回最终写入的止损价。"""
    apply_open_lots(pos, side, price, volume)
    stop, _ = resolve_stop_after_fill(
        side,
        float(price or 0.0),
        float(stop_in or 0.0),
        atr=atr,
        atr_mult=atr_mult,
        pct_fallback=pct_fallback,
        log_ctx=log_ctx,
    )
    pos.initial_stop = float(stop or 0.0)
    pos.trail_stop = float(stop or 0.0)
    if pos.initial_stop > 0:
        pos.trail_armed = True
    return float(stop or 0.0)
