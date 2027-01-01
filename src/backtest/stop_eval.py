"""止损事后评估模块。

功能：回测或实盘出结果后，再回头看每一笔成交和出场后的 K 线，回答：
  - 这笔止损/反转离场，事后看是真反转还是误判？
  - 止损后继续持有会不会多亏？换来了多少防损？
  - 趋势未变时被止损、随后同向再入，点位差和踏空损失有多大？

边界：本模块只在结果出来后运行；标签使用出场后的未来 K 线做回看，
不参与开仓/止损/平仓信号计算，也不写回策略状态。
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any

import pandas as pd

from src.backtest.stop_tags import (
    KIND_DISASTER,
    KIND_PROFIT_PROTECTION,
    KIND_TECHNICAL,
    KIND_TREND_LOGIC,
    KIND_UNKNOWN,
    STOP_KIND_LABELS,
    STOP_SUBTYPE_LABELS,
    classify_exit,
    stop_kind_label,
)

_REVERSAL_LABELS = ("true_reversal", "false_reversal", "ambiguous", "neutral")


@dataclass(frozen=True)
class StopEvalParams:
    """事后评估窗口与阈值；可在配置 backtest.stop_eval 覆盖。"""

    horizon_bars: int = 20
    reentry_window_bars: int = 60
    reversal_threshold_r: float = 1.0
    protect_threshold_r: float = 1.0
    protect_strong_r: float = 2.0
    missed_threshold_r: float = 1.0
    ref_ema: int = 120
    ref_slope_bars: int = 10
    ref_flat_pct: float = 0.0005

    @classmethod
    def from_cfg(cls, cfg: dict[str, Any] | None) -> "StopEvalParams":
        raw = (cfg or {}).get("backtest")
        box = raw.get("stop_eval") if isinstance(raw, dict) else None
        if not isinstance(box, dict):
            return cls()
        base = cls()
        return cls(
            horizon_bars=_int(box.get("horizon_bars"), base.horizon_bars, 1, 500),
            reentry_window_bars=_int(
                box.get("reentry_window_bars"), base.reentry_window_bars, 1, 1000
            ),
            reversal_threshold_r=_positive(
                box.get("reversal_threshold_r"), base.reversal_threshold_r
            ),
            protect_threshold_r=_positive(
                box.get("protect_threshold_r"), base.protect_threshold_r
            ),
            protect_strong_r=_positive(
                box.get("protect_strong_r"), base.protect_strong_r
            ),
            missed_threshold_r=_positive(
                box.get("missed_threshold_r"), base.missed_threshold_r
            ),
            ref_ema=_int(box.get("ref_ema"), base.ref_ema, 2, 1000),
            ref_slope_bars=_int(box.get("ref_slope_bars"), base.ref_slope_bars, 1, 500),
            ref_flat_pct=max(0.0, _float(box.get("ref_flat_pct"), base.ref_flat_pct)),
        )


def _float(value: Any, default: float) -> float:
    try:
        got = float(value)
    except (TypeError, ValueError):
        return default
    return got if math.isfinite(got) else default


def _int(value: Any, default: int, low: int, high: int) -> int:
    try:
        got = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, got))


def _positive(value: Any, default: float) -> float:
    got = _float(value, default)
    return got if got > 0 else default


def _optional_float(value: Any) -> float | None:
    try:
        got = float(value)
    except (TypeError, ValueError):
        return None
    return got if math.isfinite(got) else None


def _field(trade: Any, name: str, default: Any = None) -> Any:
    if isinstance(trade, dict):
        return trade.get(name, default)
    return getattr(trade, name, default)


def _parse_ts(value: Any) -> pd.Timestamp | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        ts = pd.Timestamp(value)
    except (TypeError, ValueError):
        return None
    if pd.isna(ts):
        return None
    if ts.tzinfo is not None:
        ts = ts.tz_localize(None)
    return ts


def _prepare_bars(bars: pd.DataFrame | None) -> pd.DataFrame | None:
    if bars is None or not isinstance(bars, pd.DataFrame) or len(bars) == 0:
        return None
    if not {"high", "low", "close"}.issubset(set(bars.columns)):
        return None
    frame = bars.copy()
    try:
        idx = pd.to_datetime(frame.index)
    except (TypeError, ValueError):
        return None
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_localize(None)
    frame.index = idx
    if not frame.index.is_monotonic_increasing:
        frame = frame.sort_index()
    for col in ("high", "low", "close"):
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    return frame


def _trend_series(frame: pd.DataFrame, params: StopEvalParams) -> list[str]:
    """按参考均线斜率给出每根 K 线收盘后的高一级趋势；只用历史数据。"""
    close = frame["close"].astype(float)
    ema = close.ewm(span=params.ref_ema, adjust=False).mean()
    prev = ema.shift(params.ref_slope_bars)
    out: list[str] = []
    for i in range(len(frame)):
        if i < params.ref_slope_bars:
            out.append("unknown")
            continue
        e = _optional_float(ema.iloc[i])
        p = _optional_float(prev.iloc[i])
        if e is None or p is None or p <= 0:
            out.append("unknown")
            continue
        slope = e / p - 1.0
        if slope > params.ref_flat_pct:
            out.append("up")
        elif slope < -params.ref_flat_pct:
            out.append("down")
        else:
            out.append("neutral")
    return out


def _trend_at(trends: list[str], pos: int) -> str:
    if pos < 0 or pos >= len(trends):
        return "unknown"
    return trends[pos]


def _bar_excursions(
    frame: pd.DataFrame, side: str, entry: float, exit_px: float, start: int, end: int
) -> tuple[float, float]:
    """返回 (不利幅度, 有利幅度)，单位是价格点数。end 不含。"""
    if end <= start:
        return 0.0, 0.0
    window = frame.iloc[start:end]
    if len(window) == 0:
        return 0.0, 0.0
    high = _optional_float(window["high"].max())
    low = _optional_float(window["low"].min())
    if high is None or low is None:
        return 0.0, 0.0
    if side == "long":
        adverse = max(0.0, exit_px - low)
        favorable = max(0.0, high - exit_px)
    else:
        adverse = max(0.0, high - exit_px)
        favorable = max(0.0, exit_px - low)
    return adverse, favorable


def _holding_excursions(
    frame: pd.DataFrame, side: str, entry: float, start: int, end: int
) -> tuple[float, float]:
    """持仓区间内 (MFE, MAE)，单位价格点数。"""
    if end <= start:
        return 0.0, 0.0
    window = frame.iloc[start:end]
    if len(window) == 0:
        return 0.0, 0.0
    high = _optional_float(window["high"].max())
    low = _optional_float(window["low"].min())
    if high is None or low is None:
        return 0.0, 0.0
    if side == "long":
        return max(0.0, high - entry), max(0.0, entry - low)
    return max(0.0, entry - low), max(0.0, high - entry)


def _reversal_label(
    frame: pd.DataFrame,
    side: str,
    exit_px: float,
    r_points: float,
    start: int,
    end: int,
    threshold_r: float,
) -> str:
    """按先触及顺序给出反转标签；同一根同时触及算 ambiguous。"""
    if end <= start or r_points <= 0:
        return "neutral"
    threshold = threshold_r * r_points
    for i in range(start, min(end, len(frame))):
        high = _optional_float(frame["high"].iloc[i])
        low = _optional_float(frame["low"].iloc[i])
        if high is None or low is None:
            continue
        if side == "long":
            adverse_hit = exit_px - low >= threshold
            favorable_hit = high - exit_px >= threshold
        else:
            adverse_hit = high - exit_px >= threshold
            favorable_hit = exit_px - low >= threshold
        if adverse_hit and favorable_hit:
            return "ambiguous"
        if adverse_hit:
            return "true_reversal"
        if favorable_hit:
            return "false_reversal"
    return "neutral"


def _risk_points(trade: Any, entry: float) -> float | None:
    initial_stop = _optional_float(_field(trade, "initial_stop"))
    if initial_stop is not None and initial_stop > 0:
        points = abs(entry - initial_stop)
        if points > 1e-9:
            return points
    risk_money = _optional_float(_field(trade, "risk"))
    volume = _optional_float(_field(trade, "volume"))
    mult = _optional_float(_field(trade, "multiplier"))
    if risk_money and risk_money > 0 and volume and volume > 0 and mult and mult > 0:
        points = risk_money / (volume * mult)
        if points > 1e-9:
            return points
    return None


def _entry_index(trades: list[Any]) -> list[tuple[pd.Timestamp, str, str, float, Any]]:
    items: list[tuple[pd.Timestamp, str, str, float, Any]] = []
    for trade in trades:
        ts = _parse_ts(_field(trade, "entry_time"))
        if ts is None:
            continue
        symbol = str(_field(trade, "symbol", "") or "")
        side = str(_field(trade, "side", "") or "").lower()
        price = _optional_float(_field(trade, "entry_price"))
        if price is None or side not in {"long", "short"}:
            continue
        items.append((ts, symbol, side, price, trade))
    items.sort(key=lambda row: row[0])
    return items


def collect_stop_outcomes(
    trades: list[Any] | None,
    bars: pd.DataFrame | None,
    *,
    params: StopEvalParams | None = None,
) -> list[dict[str, Any]]:
    """把成交和出场后 K 线合成逐笔事后标签；不修改传入的成交对象。"""
    p = params or StopEvalParams()
    rows = list(trades or [])
    frame = _prepare_bars(bars)
    trends = _trend_series(frame, p) if frame is not None else []
    entries = _entry_index(rows)
    outcomes: list[dict[str, Any]] = []

    for index, trade in enumerate(rows):
        side = str(_field(trade, "side", "") or "").lower()
        if side not in {"long", "short"}:
            continue
        direction = 1.0 if side == "long" else -1.0
        symbol = str(_field(trade, "symbol", "") or "")
        entry_ts = _parse_ts(_field(trade, "entry_time"))
        exit_ts = _parse_ts(_field(trade, "exit_time"))
        entry = _optional_float(_field(trade, "entry_price"))
        exit_px = _optional_float(_field(trade, "exit_price"))
        pnl = _optional_float(_field(trade, "pnl")) or 0.0
        reason = str(_field(trade, "reason_exit", "") or "")

        raw_kind = str(_field(trade, "stop_kind", "") or "")
        raw_subtype = str(_field(trade, "stop_subtype", "") or "")
        raw_is_stop = _field(trade, "exit_is_stop", None)
        if not raw_kind or raw_is_stop is None:
            fallback = classify_exit(reason)
            raw_kind = raw_kind or fallback.kind
            raw_subtype = raw_subtype or fallback.subtype
            if raw_is_stop is None:
                raw_is_stop = fallback.is_stop
        exit_is_stop = bool(raw_is_stop)

        base = {
            "index": index,
            "symbol": symbol,
            "side": side,
            "entry_time": str(_field(trade, "entry_time", "") or ""),
            "exit_time": str(_field(trade, "exit_time", "") or ""),
            "entry_price": entry,
            "exit_price": exit_px,
            "pnl": pnl,
            "reason_exit": reason,
            "stop_kind": raw_kind or KIND_UNKNOWN,
            "stop_subtype": raw_subtype,
            "stop_label": stop_kind_label(raw_kind or KIND_UNKNOWN, raw_subtype),
            "exit_is_stop": exit_is_stop,
            "risk_money": _optional_float(_field(trade, "risk")),
            "risk_points": None,
            "measurable": False,
            "realized_r": None,
            "mfe_r": None,
            "mae_r": None,
            "post_adverse_r": None,
            "post_favorable_r": None,
            "reversal": "n/a" if not exit_is_stop else "neutral",
            "trend_state": "unknown",
            "trend_unchanged": None,
            "reentered": False,
            "reentry_time": None,
            "reentry_price": None,
            "reentry_gap_r": None,
            "reentry_missed_r": None,
            "no_reentry_missed_r": None,
        }

        if entry is None or exit_px is None or entry_ts is None or exit_ts is None:
            outcomes.append(base)
            continue
        r_points = _risk_points(trade, entry)
        base["risk_points"] = r_points
        if r_points is None or r_points <= 1e-9:
            outcomes.append(base)
            continue
        base["measurable"] = True
        risk_money = base["risk_money"]
        if risk_money and risk_money > 0:
            base["realized_r"] = pnl / float(risk_money)

        if frame is None:
            outcomes.append(base)
            continue

        n = len(frame)
        left = int(frame.index.searchsorted(entry_ts, side="left"))
        right = int(frame.index.searchsorted(exit_ts, side="right"))
        if left < 0:
            left = 0
        if right > n:
            right = n
        mfe, mae = _holding_excursions(frame, side, entry, left, right)
        base["mfe_r"] = mfe / r_points
        base["mae_r"] = mae / r_points

        after = int(frame.index.searchsorted(exit_ts, side="right"))
        if after >= n:
            outcomes.append(base)
            continue
        post_end = min(n, after + p.horizon_bars)
        adverse, favorable = _bar_excursions(frame, side, entry, exit_px, after, post_end)
        base["post_adverse_r"] = adverse / r_points
        base["post_favorable_r"] = favorable / r_points
        base["reversal"] = _reversal_label(
            frame, side, exit_px, r_points, after, post_end, p.reversal_threshold_r
        )

        # 参照趋势：只用离场之前已收的 K 线，避免拿离场后的行情判“事前趋势”。
        prev_exit = int(frame.index.searchsorted(exit_ts, side="left")) - 1
        trend_state = _trend_at(trends, prev_exit)
        base["trend_state"] = trend_state
        if trend_state in {"up", "down"}:
            base["trend_unchanged"] = (side == "long" and trend_state == "up") or (
                side == "short" and trend_state == "down"
            )
        else:
            base["trend_unchanged"] = None

        if not exit_is_stop:
            outcomes.append(base)
            continue

        # 同向再入：只看止损后的同合约、同方向、参照趋势未变之前的再入场。
        reentry = None
        for re_ts, re_symbol, re_side, re_price, _re_trade in entries:
            if re_ts <= exit_ts:
                continue
            if symbol and re_symbol and re_symbol != symbol:
                continue
            if re_side != side:
                continue
            if reentry is not None and re_ts >= reentry[0]:
                continue
            reentry = (re_ts, re_price)
            break
        if reentry is not None:
            re_ts, re_price = reentry
            re_bar = int(frame.index.searchsorted(re_ts, side="left"))
            re_trend = _trend_at(trends, re_bar - 1)
            same_trend = (
                trend_state not in {"up", "down"}
                or re_trend == trend_state
                or re_bar - after <= 1
            )
            if re_bar >= left and re_bar - after <= p.reentry_window_bars and same_trend:
                gap_points = direction * (re_price - exit_px)
                base["reentered"] = True
                base["reentry_time"] = re_ts.isoformat(sep=" ")
                base["reentry_price"] = re_price
                base["reentry_gap_r"] = gap_points / r_points
                between_end = max(after, min(re_bar, n))
                _adv, missed = _bar_excursions(
                    frame, side, entry, exit_px, after, between_end
                )
                base["reentry_missed_r"] = max(gap_points, missed) / r_points

        # 趋势未变且没再入：看看止损后原趋势继续走出的踏空幅度。
        if not base["reentered"] and base["trend_unchanged"] is True:
            opposite = "down" if side == "long" else "up"
            scan_end = min(n, after + p.reentry_window_bars)
            max_favorable = 0.0
            for i in range(after, scan_end):
                if trends and trends[i] == opposite:
                    break
                high = _optional_float(frame["high"].iloc[i])
                low = _optional_float(frame["low"].iloc[i])
                if high is None or low is None:
                    continue
                if side == "long":
                    max_favorable = max(max_favorable, high - exit_px)
                else:
                    max_favorable = max(max_favorable, exit_px - low)
            base["no_reentry_missed_r"] = max_favorable / r_points

        outcomes.append(base)

    return outcomes


def _stats(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"count": 0, "avg": None, "median": None, "p90": None, "max": None}
    ordered = sorted(float(v) for v in values)
    count = len(ordered)

    def _pct(q: float) -> float:
        pos = (count - 1) * q
        low = int(math.floor(pos))
        high = int(math.ceil(pos))
        if low == high:
            return ordered[low]
        return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)

    return {
        "count": count,
        "avg": sum(ordered) / count,
        "median": _pct(0.5),
        "p90": _pct(0.9),
        "max": ordered[-1],
    }


def _ratio(numerator: int, denominator: int) -> float | None:
    return (float(numerator) / float(denominator)) if denominator > 0 else None


def _summarize_group(items: list[dict[str, Any]], params: StopEvalParams) -> dict[str, Any]:
    stop_items = [item for item in items if item.get("exit_is_stop")]
    measurable = [item for item in stop_items if item.get("measurable")]
    reversal_counts = {label: 0 for label in _REVERSAL_LABELS}
    for item in measurable:
        label = str(item.get("reversal") or "neutral")
        if label in reversal_counts:
            reversal_counts[label] += 1
    true_n = reversal_counts["true_reversal"]
    false_n = reversal_counts["false_reversal"]
    decided = true_n + false_n
    accuracy = _ratio(true_n, decided)

    trend_unchanged = [item for item in measurable if item.get("trend_unchanged") is True]
    reentered = [item for item in trend_unchanged if item.get("reentered")]
    without_reentry = [item for item in trend_unchanged if not item.get("reentered")]
    reentry_gap = _stats(
        [v for item in reentered if (v := _optional_float(item.get("reentry_gap_r"))) is not None]
    )
    reentry_missed = _stats(
        [
            v
            for item in reentered
            if (v := _optional_float(item.get("reentry_missed_r"))) is not None
        ]
    )
    no_reentry_vals = [
        v
        for item in without_reentry
        if (v := _optional_float(item.get("no_reentry_missed_r"))) is not None
    ]
    no_reentry_missed = [
        v for v in no_reentry_vals if v >= params.missed_threshold_r
    ]

    post_adverse = [
        v
        for item in measurable
        if (v := _optional_float(item.get("post_adverse_r"))) is not None
    ]
    post_favorable = [
        v
        for item in measurable
        if (v := _optional_float(item.get("post_favorable_r"))) is not None
    ]
    protected_1 = [v for v in post_adverse if v >= params.protect_threshold_r]
    protected_2 = [v for v in post_adverse if v >= params.protect_strong_r]
    premature_1 = [v for v in post_favorable if v >= params.missed_threshold_r]
    realized = [
        v for item in measurable if (v := _optional_float(item.get("realized_r"))) is not None
    ]
    mfe = [v for item in measurable if (v := _optional_float(item.get("mfe_r"))) is not None]
    mae = [v for item in measurable if (v := _optional_float(item.get("mae_r"))) is not None]

    return {
        "total": len(items),
        "stop_exits": len(stop_items),
        "measurable": len(measurable),
        "unmeasurable": len(stop_items) - len(measurable),
        "avg_realized_r": _stats(realized)["avg"],
        "realized_r": _stats(realized),
        "mfe_r": _stats(mfe),
        "mae_r": _stats(mae),
        "reversal": {
            "true": true_n,
            "false": false_n,
            "ambiguous": reversal_counts["ambiguous"],
            "neutral": reversal_counts["neutral"],
            "decided": decided,
            "accuracy": accuracy,
        },
        "trend_unchanged": len(trend_unchanged),
        "reentry": {
            "count": len(reentered),
            "rate": _ratio(len(reentered), len(trend_unchanged)),
            "gap_r": reentry_gap,
            "missed_r": reentry_missed,
        },
        "no_reentry_missed": {
            "count": len(no_reentry_missed),
            "rate": _ratio(len(no_reentry_missed), len(without_reentry)),
            "missed_r": _stats(no_reentry_vals),
        },
        "protection": {
            "protected_1r": len(protected_1),
            "rate_1r": _ratio(len(protected_1), len(post_adverse)),
            "protected_2r": len(protected_2),
            "rate_2r": _ratio(len(protected_2), len(post_adverse)),
            "avg_post_adverse_r": _stats(post_adverse)["avg"],
            "post_adverse_r": _stats(post_adverse),
            "avg_post_favorable_r": _stats(post_favorable)["avg"],
            "post_favorable_r": _stats(post_favorable),
            "premature_1r": len(premature_1),
            "rate_premature": _ratio(len(premature_1), len(post_favorable)),
            "avoided_r_sum": float(sum(post_adverse)),
        },
    }


def summarize_stop_outcomes(
    outcomes: list[dict[str, Any]],
    *,
    params: StopEvalParams | None = None,
    bars_available: bool = True,
) -> dict[str, Any]:
    """把逐笔标签汇总成报告/归档用的字典。"""
    p = params or StopEvalParams()
    items = list(outcomes or [])
    stop_items = [item for item in items if item.get("exit_is_stop")]
    by_kind: dict[str, Any] = {}
    for kind in (
        KIND_DISASTER,
        KIND_TREND_LOGIC,
        KIND_TECHNICAL,
        KIND_PROFIT_PROTECTION,
        KIND_UNKNOWN,
    ):
        group = [item for item in stop_items if str(item.get("stop_kind") or KIND_UNKNOWN) == kind]
        if group:
            by_kind[kind] = {
                "label": STOP_KIND_LABELS.get(kind, kind),
                **_summarize_group(group, p),
            }
    by_subtype: dict[str, Any] = {}
    for subtype in sorted(
        {str(item.get("stop_subtype") or "") for item in stop_items if item.get("stop_subtype")}
    ):
        group = [item for item in stop_items if str(item.get("stop_subtype") or "") == subtype]
        kind = str(group[0].get("stop_kind") or KIND_UNKNOWN)
        by_subtype[subtype] = {
            "label": STOP_SUBTYPE_LABELS.get(subtype, subtype),
            "kind": kind,
            "kind_label": STOP_KIND_LABELS.get(kind, kind),
            **_summarize_group(group, p),
        }
    payload: dict[str, Any] = {
        "params": asdict(p),
        "total_trades": len(items),
        "stop_exits": len(stop_items),
        "non_stop_exits": len(items) - len(stop_items),
        "bars_available": bool(bars_available),
        "overall": _summarize_group(items, p),
        "by_kind": by_kind,
        "by_subtype": by_subtype,
        "notes": [
            "出场后的趋势反转/防损指标使用未来 K 线做回看，仅用于事后评估，不参与开平仓信号。",
            "出场后路径不含出场那根 K 线；参考趋势用止损前已收 K 线的 EMA 斜率判定。",
            "再入只统计同合约同方向且参照趋势未变前的再入场；同根同时触及反转与恢复阈值记为 ambiguous。",
        ],
    }
    return payload


def evaluate_stops(
    trades: list[Any] | None,
    bars: pd.DataFrame | None,
    *,
    cfg: dict[str, Any] | None = None,
    params: StopEvalParams | None = None,
) -> dict[str, Any]:
    """回测结束后入口：返回可直接写进 result.stop_evaluation 的字典。"""
    p = params or StopEvalParams.from_cfg(cfg)
    outcomes = collect_stop_outcomes(trades, bars, params=p)
    return summarize_stop_outcomes(outcomes, params=p, bars_available=_prepare_bars(bars) is not None)


def _pct(value: Any, digits: int = 0) -> str:
    got = _optional_float(value)
    if got is None:
        return "—"
    return f"{got * 100:.{digits}f}%"


def _r(value: Any, digits: int = 2) -> str:
    got = _optional_float(value)
    if got is None:
        return "—"
    return f"{got:+.{digits}f}R" if digits else f"{got:.0f}R"


def _plain(value: Any, digits: int = 2) -> str:
    got = _optional_float(value)
    if got is None:
        return "—"
    return f"{got:+.{digits}f}R"


def format_stop_eval_lines(payload: dict[str, Any] | None, *, title: str = "止损事后评估") -> list[str]:
    """把评估字典写成回测报告里的几行中文；字段缺失时安全降级。"""
    box = dict(payload or {})
    if not box:
        return []
    overall = box.get("overall") if isinstance(box.get("overall"), dict) else {}
    total = int(overall.get("total", box.get("total_trades") or 0) or 0)
    if total <= 0:
        return [f"{title}  没有成交样本，未评估。"]
    stop_exits = int(overall.get("stop_exits", box.get("stop_exits") or 0) or 0)
    params = box.get("params") if isinstance(box.get("params"), dict) else {}
    lines = [
        f"{title}（仅事后回看，不参与开平仓信号）",
        f"样本      总成交 {total} 笔，止损离场 {stop_exits} 笔"
        f"（可计算 {int(overall.get('measurable') or 0)} 笔）",
    ]
    if not box.get("bars_available", True):
        lines.append("提示      缺少信号 K 线，只给出止损标签和笔数，未算出场后路径。")
    if stop_exits <= 0:
        lines.append("说明      本段没有止损离场，无法评估止损后反转准确率与再入损失。")
        return lines

    reversal = overall.get("reversal") if isinstance(overall.get("reversal"), dict) else {}
    lines.append(
        f"反转判定  真反转 {int(reversal.get('true') or 0)} 笔 / "
        f"误判 {int(reversal.get('false') or 0)} 笔 / "
        f"未定 {int(reversal.get('neutral') or 0)} 笔 / "
        f"同根歧义 {int(reversal.get('ambiguous') or 0)} 笔，"
        f"准确率 {_pct(reversal.get('accuracy'), 1)}"
        f"（按真反转÷(真反转+误判)）"
    )
    trend_unch = int(overall.get("trend_unchanged") or 0)
    reentry = overall.get("reentry") if isinstance(overall.get("reentry"), dict) else {}
    gap = reentry.get("gap_r") if isinstance(reentry.get("gap_r"), dict) else {}
    missed = reentry.get("missed_r") if isinstance(reentry.get("missed_r"), dict) else {}
    lines.append(
        f"趋势未变  止损 {trend_unch} 笔；同向再入 {int(reentry.get('count') or 0)} 笔"
        f"（再入率 {_pct(reentry.get('rate'))}），"
        f"再入点差均值 {_r(gap.get('avg'))}、中位 {_r(gap.get('median'))}、最差 {_r(gap.get('max'))}，"
        f"再入前踏空均值 {_r(missed.get('avg'))}"
    )
    no_reentry = overall.get("no_reentry_missed")
    if isinstance(no_reentry, dict):
        nr_missed = no_reentry.get("missed_r") if isinstance(no_reentry.get("missed_r"), dict) else {}
        lines.append(
            f"踏空      未再入且止损后原趋势继续走出的样本 {int(no_reentry.get('count') or 0)} 笔"
            f"（占未再入 {_pct(no_reentry.get('rate'))}），"
            f"最大踏空均值 {_r(nr_missed.get('avg'))}"
        )
    protection = (
        overall.get("protection") if isinstance(overall.get("protection"), dict) else {}
    )
    post_adv = (
        protection.get("post_adverse_r")
        if isinstance(protection.get("post_adverse_r"), dict)
        else {}
    )
    post_fav = (
        protection.get("post_favorable_r")
        if isinstance(protection.get("post_favorable_r"), dict)
        else {}
    )
    lines.append(
        f"防损      止损后继续不利 ≥{params.get('protect_threshold_r', 1)}R "
        f"{int(protection.get('protected_1r') or 0)} 笔（{_pct(protection.get('rate_1r'))}），"
        f"≥{params.get('protect_strong_r', 2)}R {int(protection.get('protected_2r') or 0)} 笔；"
        f"继续不利均值 {_r(post_adv.get('avg'))} / P90 {_r(post_adv.get('p90'))}；"
        f"误止损（后续原方向有利≥{params.get('missed_threshold_r', 1)}R）"
        f"{int(protection.get('premature_1r') or 0)} 笔（{_pct(protection.get('rate_premature'))}）"
        f"，后续有利均值 {_r(post_fav.get('avg'))}"
    )
    by_kind = box.get("by_kind") if isinstance(box.get("by_kind"), dict) else {}
    if by_kind:
        lines.append("按止损大类：")
        for kind, item in by_kind.items():
            if not isinstance(item, dict):
                continue
            rev = item.get("reversal") if isinstance(item.get("reversal"), dict) else {}
            re_ = item.get("reentry") if isinstance(item.get("reentry"), dict) else {}
            g_ = re_.get("gap_r") if isinstance(re_.get("gap_r"), dict) else {}
            prot = item.get("protection") if isinstance(item.get("protection"), dict) else {}
            lines.append(
                f"  · {item.get('label') or kind}: 止损 {int(item.get('stop_exits') or 0)} 笔，"
                f"反转准确率 {_pct(rev.get('accuracy'), 1)}，"
                f"趋势未变 {int(item.get('trend_unchanged') or 0)} 笔，"
                f"再入 {int(re_.get('count') or 0)} 笔（点差均值 {_r(g_.get('avg'))}），"
                f"防损≥1R {_pct(prot.get('rate_1r'))}"
            )
    by_subtype = box.get("by_subtype") if isinstance(box.get("by_subtype"), dict) else {}
    if by_subtype:
        lines.append("按止损子类型：")
        for subtype, item in by_subtype.items():
            if not isinstance(item, dict):
                continue
            rev = item.get("reversal") if isinstance(item.get("reversal"), dict) else {}
            re_ = item.get("reentry") if isinstance(item.get("reentry"), dict) else {}
            g_ = re_.get("gap_r") if isinstance(re_.get("gap_r"), dict) else {}
            prot = item.get("protection") if isinstance(item.get("protection"), dict) else {}
            lines.append(
                f"  · {item.get('label') or subtype}（{item.get('kind_label') or item.get('kind')}）: "
                f"止损 {int(item.get('stop_exits') or 0)} 笔，"
                f"反转准确率 {_pct(rev.get('accuracy'), 1)}，"
                f"再入 {int(re_.get('count') or 0)} 笔（点差均值 {_r(g_.get('avg'))}），"
                f"防损≥1R {_pct(prot.get('rate_1r'))}"
            )
    lines.append("口径      " + str((box.get("notes") or [""])[0]))
    return lines


__all__ = [
    "StopEvalParams",
    "collect_stop_outcomes",
    "evaluate_stops",
    "format_stop_eval_lines",
    "summarize_stop_outcomes",
]
