"""
开仓过滤器：策略已经给出做多或做空之后，决定这根还开不开。

功能：SAR 确认、乖离、斜率、ADX、均线缠绕、DI、量能。参数在策略腿的 filters 里。
原理：过滤器自己算指标，不读策略的 60/120 或 5/10/30。
      均线波段里这些闸门本来就在 evaluate 里跑过，这里不再跑第二遍，
      避免同一条腿被拦两次、或者参考线不一致导致哪根 K 线开仓变了。
      其它策略默认全关；勾上才额外拦。
"""

from __future__ import annotations

import copy
import math
from datetime import datetime
from typing import Any

import pandas as pd

from src.strategy.filter_specs import (
    EMA_FAMILY,
    empty_filters,
    gate_is_on,
    gate_owned,
    gate_specs,
)
from src.strategy.types import StrategyAction, StrategyDecision

__all__ = [
    "EMA_FAMILY",
    "empty_filters",
    "apply_after_signal",
    "apply_entry_filters",
    "bar_high_low",
    "filters_for_leg",
    "filters_from_ema",
    "prune_filters",
    "sync_ema_params",
]


def _box(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _flag(value: Any, default: bool = False) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "是"}
    if value is None:
        return default
    return bool(value)


def _num(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _merge_defaults(raw: dict[str, Any] | None) -> dict[str, Any]:
    base = empty_filters()
    given = _box(raw)
    for key, default in base.items():
        if isinstance(default, dict):
            cur = _box(given.get(key))
            merged = dict(default)
            merged.update(cur)
            base[key] = merged
        elif key in given:
            # 标量闸门（收盘前分钟）只有一项，写成整数。
            base[key] = int(_num(given.get(key), 0))
    return base



def filters_from_ema(box: dict[str, Any] | None) -> dict[str, Any]:
    """把均线波段现有开关抄成过滤器，数字保持原样。"""
    src = _box(box)
    out = empty_filters()
    out["sar"]["enabled"] = _flag(src.get("use_sar"), True)
    out["sar"]["af_start"] = _num(src.get("sar_af_start"), 0.02)
    out["sar"]["af_step"] = _num(src.get("sar_af_step"), 0.02)
    out["sar"]["af_max"] = _num(src.get("sar_af_max"), 0.2)
    # 乖离没有单独的勾选。上限大于 0 就是开，0 就是关。
    bias_limit = _num(src.get("max_entry_bias_atr"), 2.5)
    out["bias"]["enabled"] = bias_limit > 0
    out["bias"]["max_atr"] = bias_limit
    out["bias"]["atr_period"] = int(_num(src.get("bias_atr_period"), 20))
    out["slope"]["enabled"] = _flag(src.get("use_slope_filter"), False)
    # 0 表示跟止损均线，不能改写成另一根，否则勾上斜率门后参考线会变。
    raw_slope = src.get("slope_ema")
    if raw_slope in (None, "", 0, 0.0, "0"):
        out["slope"]["ema"] = int(_num(src.get("stop_ema"), 120))
    else:
        out["slope"]["ema"] = int(_num(raw_slope, 120))
    out["slope"]["min_deg"] = _num(src.get("slope_min_deg"), 3.0)
    out["slope"]["lookback"] = int(_num(src.get("slope_lookback"), 20))
    if _flag(src.get("use_adx_filter"), False):
        out["adx"]["mode"] = "low"
    out["adx"]["period"] = int(_num(src.get("adx_period"), 14))
    out["adx"]["threshold"] = _num(src.get("adx_flat"), 20.0)
    out["adx"]["slow_release"] = _flag(src.get("slow_trend_release"), False)
    out["adx"]["slow_bars"] = int(_num(src.get("slow_trend_bars"), 8))
    out["spread"]["enabled"] = _flag(src.get("use_ema_spread_filter"), False)
    out["spread"]["atr_mult"] = _num(src.get("ema_spread_atr_mult"), 0.5)
    out["spread"]["a"] = int(_num(src.get("sig_ema_a"), 5))
    out["spread"]["b"] = int(_num(src.get("sig_ema_b"), 10))
    out["spread"]["c"] = int(_num(src.get("sig_ema_c"), 30))
    # 发散只用均线波段自己的信号均线和乖离 ATR，过滤器这边不另存一份。
    dvg = out["divergence"]
    dvg["enabled"] = _flag(src.get("use_ema_divergence_filter"), False)
    dvg["mode"] = str(src.get("divergence_mode") or "slope_segments")
    dvg["lookback"] = int(_num(src.get("divergence_lookback"), 5))
    dvg["min_slope"] = _num(src.get("divergence_min_slope"), 0.02)
    dvg["min_t"] = _num(src.get("divergence_min_t"), 1.5)
    dvg["min_r2"] = _num(src.get("divergence_min_r2"), 0.3)
    dvg["a"] = int(_num(src.get("sig_ema_a"), 5))
    dvg["b"] = int(_num(src.get("sig_ema_b"), 10))
    dvg["c"] = int(_num(src.get("sig_ema_c"), 30))
    dvg["atr_period"] = int(_num(src.get("bias_atr_period"), 20))
    out["dir_gap"]["enabled"] = _flag(src.get("use_dir_gap_filter"), True)
    out["dir_gap"]["fast"] = int(_num(src.get("dir_ema_fast"), 60))
    out["dir_gap"]["slow"] = int(_num(src.get("dir_ema_slow"), 120))
    out["dir_gap"]["min_pct"] = _num(src.get("dir_gap_min_pct"), 0.1)
    out["close_guard_min"] = int(_num(src.get("no_open_before_close_min"), 30))
    return out


def filters_for_leg(leg: dict[str, Any] | None) -> dict[str, Any]:
    """已保存的 filters 优先；没有时均线波段从自己的参数抄一份，其它策略全关。

    多因子以前在自己的参数里另有一个「DI 要同向」。那个开关和这里的 DI 是同一件事，
    策略内部不再判。腿上还没存过过滤器、旧开关却是开的，就抄到这里，避免原来会拦的单突然放行。
    """
    raw = _box(leg)
    modules = _box(raw.get("modules"))
    saved = modules.get("filters")
    engine = str(raw.get("engine") or "")
    if isinstance(saved, dict) and saved:
        out = _merge_defaults(saved)
    elif engine in EMA_FAMILY:
        params = _box(raw.get("params"))
        out = filters_from_ema(_box(params.get(engine)))
    else:
        out = empty_filters()
    # 老存档的 filters 里还没有发散这一块，从策略参数抄一次，避免界面上显示关、引擎却开着。
    if engine in EMA_FAMILY and isinstance(saved, dict) and "divergence" not in saved:
        seeded = filters_from_ema(_box(_box(raw.get("params")).get(engine)))
        out["divergence"] = seeded["divergence"]
    if engine == "multi_factor" and not (isinstance(saved, dict) and isinstance(saved.get("di"), dict)):
        params = _box(_box(raw.get("params")).get("multi_factor"))
        cta = _box(params.get("cta_filter"))
        if _flag(cta.get("require_di_align"), False):
            out["di"]["enabled"] = True
            out["di"]["period"] = int(_num(cta.get("adx_period"), 14))
    return out


def prune_filters(raw: dict[str, Any] | None) -> dict[str, Any]:
    """只留已知闸门，避免界面多写的键进配置。"""
    return _merge_defaults(raw if isinstance(raw, dict) else {})


def sync_ema_params(params: dict[str, Any] | None, filters: dict[str, Any] | None) -> dict[str, Any]:
    """均线波段仍用自己的 evaluate 跑这些闸门，所以保存时把过滤器写回原参数。

    方向、信号、出场的键不动。这样改过滤器不会改 60/120 或 5/10/30。
    """
    out = copy.deepcopy(_box(params))
    box = _box(out.get("ema_swing"))
    flt = _merge_defaults(filters)
    sar = _box(flt.get("sar"))
    bias = _box(flt.get("bias"))
    slope = _box(flt.get("slope"))
    adx = _box(flt.get("adx"))
    spread = _box(flt.get("spread"))
    gap = _box(flt.get("dir_gap"))
    # 加速因子仍放在出场逻辑里，入场确认和翻向止损共用，这里只同步开关。
    box["use_sar"] = bool(sar.get("enabled"))
    bias_limit = _num(bias.get("max_atr"), 2.5)
    box["max_entry_bias_atr"] = bias_limit
    box["use_bias_filter"] = bias_limit > 0
    box["bias_atr_period"] = int(_num(bias.get("atr_period"), 20))
    box["use_slope_filter"] = bool(slope.get("enabled"))
    if slope.get("enabled"):
        box["slope_ema"] = int(_num(slope.get("ema"), 120))
    box["slope_min_deg"] = _num(slope.get("min_deg"), 3.0)
    box["slope_lookback"] = int(_num(slope.get("lookback"), 20))
    box["use_adx_filter"] = str(adx.get("mode") or "off") == "low"
    box["adx_period"] = int(_num(adx.get("period"), 14))
    box["adx_flat"] = _num(adx.get("threshold"), 20.0)
    # 慢跌放行写回均线波段自己的参数。关着时不改变原来的 ADX 拦截。
    box["slow_trend_release"] = bool(adx.get("slow_release"))
    box["slow_trend_bars"] = int(_num(adx.get("slow_bars"), 8))
    box["use_ema_spread_filter"] = bool(spread.get("enabled"))
    box["ema_spread_atr_mult"] = _num(spread.get("atr_mult"), 0.5)
    dvg = _box(flt.get("divergence"))
    box["use_ema_divergence_filter"] = bool(dvg.get("enabled"))
    box["divergence_mode"] = str(dvg.get("mode") or "slope_segments")
    box["divergence_lookback"] = int(_num(dvg.get("lookback"), 5))
    box["divergence_min_slope"] = _num(dvg.get("min_slope"), 0.02)
    box["divergence_min_t"] = _num(dvg.get("min_t"), 1.5)
    box["divergence_min_r2"] = _num(dvg.get("min_r2"), 0.3)
    box["use_dir_gap_filter"] = bool(gap.get("enabled"))
    box["dir_gap_min_pct"] = _num(gap.get("min_pct"), 0.1)
    box["no_open_before_close_min"] = int(_num(flt.get("close_guard_min"), 0))
    out["ema_swing"] = box
    return out


def _side_of(action: StrategyAction) -> str:
    if action == StrategyAction.BUY_OPEN:
        return "long"
    if action == StrategyAction.SELL_OPEN:
        return "short"
    return "flat"


def _last_atr(bars: pd.DataFrame, period: int) -> float:
    from src.strategy.indicators import average_true_range

    if bars is None or len(bars) < 2 or "high" not in bars.columns:
        return 0.0
    series = average_true_range(bars["high"], bars["low"], bars["close"], max(2, int(period)))
    if series is None or len(series) == 0 or pd.isna(series.iloc[-1]):
        return 0.0
    value = float(series.iloc[-1])
    return value if value > 0 else 0.0


def _divergence_ok(
    width: pd.Series,
    seg_fast: pd.Series,
    seg_slow: pd.Series,
    atr: float,
    *,
    mode: str,
    lookback: int,
    min_slope: float,
    min_t: float,
    min_r2: float,
) -> tuple[bool, str]:
    """三线还在不在扩张。共享层只有已收K线，所以拿本根和上一根比、或最近 N 根回归。"""
    if mode in {"slope", "slope_segments"}:
        from src.strategy.slope import regression_stats

        window = max(2, int(lookback)) + 1
        if len(width) < window:
            return False, f"K线不足 {window} 根，算不出三线扩张斜率，不开"
        scale = atr if math.isfinite(atr) and atr > 1e-12 else max(abs(float(width.iloc[-1])), 1e-6)

        def judge(series: pd.Series) -> tuple[bool, float, float, float]:
            values = [float(item) / scale for item in series.iloc[-window:]]
            slope, t_stat, r2 = regression_stats(values)
            ok = (
                math.isfinite(slope)
                and slope > min_slope
                and t_stat >= min_t
                and r2 >= min_r2
            )
            return ok, slope, t_stat, r2

        if mode == "slope":
            ok, slope, t_stat, r2 = judge(width)
            if ok:
                return True, ""
            return False, (
                f"三线整体宽度最近 {window} 根斜率 {slope:+.4f}×ATR/根"
                f"（t={t_stat:.2f}，R²={r2:.2f}）没达门槛，不开"
            )
        ok_fast, slope_fast, t_fast, _ = judge(seg_fast)
        ok_slow, slope_slow, t_slow, _ = judge(seg_slow)
        if ok_fast and ok_slow:
            return True, ""
        stuck = "快中" if not ok_fast else "中慢"
        return False, (
            f"三线{stuck}段扩张不成立（快中 {slope_fast:+.4f}/t={t_fast:.2f}，"
            f"中慢 {slope_slow:+.4f}/t={t_slow:.2f}），不开"
        )

    if len(width) < 2:
        return False, "K线不足 2 根，判不了三线是否发散"
    before = float(width.iloc[-2])
    now = float(width.iloc[-1])
    if not (math.isfinite(before) and math.isfinite(now)):
        return False, "三线宽度算不出，不开"
    if mode == "segments":
        fast_before, fast_now = float(seg_fast.iloc[-2]), float(seg_fast.iloc[-1])
        slow_before, slow_now = float(seg_slow.iloc[-2]), float(seg_slow.iloc[-1])
        if fast_now > fast_before and slow_now > slow_before:
            return True, ""
        stuck = "快中" if fast_now <= fast_before else "中慢"
        return False, f"三线{stuck}段没有继续扩张，不开"
    if now > before:
        return True, ""
    state = "收敛" if now < before else "持平"
    return False, f"三线宽度 {before:.6f}→{now:.6f}（{state}），不开"


def _judge_sar(
    *, side: str, box: dict[str, Any], bars: pd.DataFrame, close: float, stop_price: float
) -> str:
    from src.strategy.indicators import parabolic_sar

    line = parabolic_sar(
        bars["high"],
        bars["low"],
        af_start=_num(box.get("af_start"), 0.02),
        af_step=_num(box.get("af_step"), 0.02),
        af_max=_num(box.get("af_max"), 0.2),
    )
    if not len(line) or pd.isna(line.iloc[-1]):
        return ""
    sar_px = float(line.iloc[-1])
    bull = close > sar_px
    if side == "long" and not bull:
        return "SAR 仍是绿点，过滤器不放行做多"
    if side == "short" and bull:
        return "SAR 仍是红点，过滤器不放行做空"
    return ""


def _judge_bias(
    *, side: str, box: dict[str, Any], bars: pd.DataFrame, close: float, stop_price: float
) -> str:
    # 上限大于 0 就查。旧配置里勾选关着、数字还留着时，以数字为准。
    limit = _num(box.get("max_atr"), 0)
    if limit <= 0 or not float(stop_price or 0) > 0:
        return ""
    atr = _last_atr(bars, int(_num(box.get("atr_period"), 20)))
    if atr > 0 and abs(close - float(stop_price)) / atr > limit:
        return f"乖离超过 {limit:g} 倍 ATR，不追"
    return ""


def _judge_slope(
    *, side: str, box: dict[str, Any], bars: pd.DataFrame, close: float, stop_price: float
) -> str:
    from src.strategy.indicators import ema_series
    from src.strategy.slope import measure_slope

    period = max(2, int(_num(box.get("ema"), 60)))
    ema = ema_series(pd.to_numeric(bars["close"], errors="coerce"), period)
    atr = _last_atr(bars, 14)
    measured = measure_slope(ema, atr, lookback=int(_num(box.get("lookback"), 20)))
    min_deg = _num(box.get("min_deg"), 3.0)
    if measured is None or abs(measured.angle_deg) < min_deg:
        return "均线太平，斜率门不放行"
    if side == "long" and measured.angle_deg < 0:
        return "均线向下，斜率门不放行做多"
    if side == "short" and measured.angle_deg > 0:
        return "均线向上，斜率门不放行做空"
    return ""


def _judge_adx(
    *, side: str, box: dict[str, Any], bars: pd.DataFrame, close: float, stop_price: float
) -> str:
    from src.strategy.market_state import adx_series

    mode = str(box.get("mode") or "off")
    if mode not in {"low", "high"}:
        return ""
    series, _plus, _minus = adx_series(
        bars["high"],
        bars["low"],
        bars["close"],
        period=int(_num(box.get("period"), 14)),
    )
    if series is None or not len(series) or pd.isna(series.iloc[-1]):
        return ""
    value = float(series.iloc[-1])
    threshold = _num(box.get("threshold"), 20.0)
    if mode == "low" and value < threshold:
        return f"ADX {value:.1f} 低于 {threshold:g}，当没趋势不开"
    if mode == "high" and value > threshold:
        return f"ADX {value:.1f} 高于 {threshold:g}，当已经单边不开"
    return ""


def _judge_spread(
    *, side: str, box: dict[str, Any], bars: pd.DataFrame, close: float, stop_price: float
) -> str:
    from src.strategy.indicators import ema_series

    close_s = pd.to_numeric(bars["close"], errors="coerce")
    lines = [
        ema_series(close_s, max(2, int(_num(box.get(name), default))))
        for name, default in (("a", 5), ("b", 10), ("c", 30))
    ]
    last = [float(item.iloc[-1]) for item in lines if len(item) and not pd.isna(item.iloc[-1])]
    atr = _last_atr(bars, 14)
    mult = _num(box.get("atr_mult"), 0.5)
    if len(last) == 3 and atr > 0 and (max(last) - min(last)) / atr < mult:
        return "短均线缠在一起，不开"
    return ""


def _judge_divergence(
    *, side: str, box: dict[str, Any], bars: pd.DataFrame, close: float, stop_price: float
) -> str:
    from src.strategy.indicators import ema_series

    close_s = pd.to_numeric(bars["close"], errors="coerce")
    line_a = ema_series(close_s, max(2, int(_num(box.get("a"), 5))))
    line_b = ema_series(close_s, max(2, int(_num(box.get("b"), 10))))
    line_c = ema_series(close_s, max(2, int(_num(box.get("c"), 30))))
    frame = pd.concat([line_a, line_b, line_c], axis=1)
    width = frame.max(axis=1) - frame.min(axis=1)
    ok, why = _divergence_ok(
        width,
        (line_a - line_b).abs(),
        (line_b - line_c).abs(),
        _last_atr(bars, int(_num(box.get("atr_period"), 20))),
        mode=str(box.get("mode") or "slope_segments"),
        lookback=int(_num(box.get("lookback"), 5)),
        min_slope=_num(box.get("min_slope"), 0.02),
        min_t=_num(box.get("min_t"), 1.5),
        min_r2=_num(box.get("min_r2"), 0.3),
    )
    return "" if ok else why


def _judge_dir_gap(
    *, side: str, box: dict[str, Any], bars: pd.DataFrame, close: float, stop_price: float
) -> str:
    from src.strategy.indicators import ema_series

    close_s = pd.to_numeric(bars["close"], errors="coerce")
    fast = ema_series(close_s, max(2, int(_num(box.get("fast"), 60))))
    slow = ema_series(close_s, max(2, int(_num(box.get("slow"), 120))))
    if not len(fast) or not len(slow) or pd.isna(fast.iloc[-1]) or pd.isna(slow.iloc[-1]):
        return ""
    slow_px = max(abs(float(slow.iloc[-1])), 1.0)
    pct = abs(float(fast.iloc[-1]) - float(slow.iloc[-1])) / slow_px * 100.0
    min_pct = _num(box.get("min_pct"), 0.1)
    if min_pct > 0 and pct < min_pct:
        return f"长均线只差 {pct:.3f}%，方向不可信"
    return ""


def _judge_di(
    *, side: str, box: dict[str, Any], bars: pd.DataFrame, close: float, stop_price: float
) -> str:
    try:
        import talib

        period = max(2, int(_num(box.get("period"), 14)))
        plus = talib.PLUS_DI(bars["high"], bars["low"], bars["close"], timeperiod=period)
        minus = talib.MINUS_DI(bars["high"], bars["low"], bars["close"], timeperiod=period)
        if len(plus) and not pd.isna(plus[-1]) and not pd.isna(minus[-1]):
            if side == "long" and float(plus[-1]) < float(minus[-1]):
                return "DI 与做多不一致"
            if side == "short" and float(minus[-1]) < float(plus[-1]):
                return "DI 与做空不一致"
    except Exception:
        pass
    return ""


def _judge_volume(
    *, side: str, box: dict[str, Any], bars: pd.DataFrame, close: float, stop_price: float
) -> str:
    mult = _num(box.get("mult"), 0.0)
    if mult <= 0 or "volume" not in bars.columns or len(bars) <= 5:
        return ""
    look = max(2, int(_num(box.get("lookback"), 20)))
    vol = pd.to_numeric(bars["volume"], errors="coerce")
    avg = float(vol.iloc[-(look + 1) : -1].mean())
    now = float(vol.iloc[-1])
    if avg > 0 and now < avg * mult:
        return "这根成交量低于均量门槛"
    return ""


# 每条闸门怎么判，注册表里有几个键这里就有几个。少一个会在导入时就报 KeyError。
_JUDGES: dict[str, Any] = {
    "sar": _judge_sar,
    "bias": _judge_bias,
    "slope": _judge_slope,
    "adx": _judge_adx,
    "spread": _judge_spread,
    "divergence": _judge_divergence,
    "dir_gap": _judge_dir_gap,
    "di": _judge_di,
    "volume": _judge_volume,
}


def _reasons(
    side: str,
    bars: pd.DataFrame,
    filters: dict[str, Any],
    *,
    engine: str,
    stop_price: float,
) -> list[tuple[str, str]]:
    """返回（闸门名, 要拦住的原因）。引擎自己已经判过的闸门跳过。"""
    found: list[tuple[str, str]] = []
    close = float(pd.to_numeric(bars["close"], errors="coerce").iloc[-1])
    if not (close > 0):
        return found
    for gate in gate_specs():
        if not gate.scan or gate_owned(gate, engine):
            continue
        if not gate_is_on(gate, filters):
            continue
        box = _box(filters.get(gate.key))
        reason = _JUDGES[gate.key](
            side=side, box=box, bars=bars, close=close, stop_price=stop_price
        )
        if reason:
            found.append((gate.stage, reason))
    return found


def _open_gate_stages(filters: dict[str, Any], engine: str) -> list[str]:
    """还没被策略自己做过、并且已经打开的闸门名，按注册表顺序。"""
    return [
        gate.stage
        for gate in gate_specs()
        if gate.scan and not gate_owned(gate, engine) and gate_is_on(gate, filters)
    ]


def _indicator_gates_on(filters: dict[str, Any], engine: str) -> bool:
    """有没有还没被策略自己做过、并且已经打开的指标闸门。全关时缺 K 线也不能误拦。

    收盘前停开走钟点那一条，不算在指标闸门里，所以注册表里标了 scan=False。
    """
    return bool(_open_gate_stages(filters, engine))



def _close_guard_reason(
    filters: dict[str, Any],
    *,
    engine: str,
    symbol: str,
    cfg: dict[str, Any] | None,
    when: Any,
    timeframe: str,
) -> str:
    """收盘前几分钟不再开新仓。均线波段自己已经判过，这里不再判第二次。"""
    if gate_owned("close_guard_min", engine):
        return ""
    minutes = int(_num(filters.get("close_guard_min"), 0))
    if minutes <= 0:
        return ""
    tf = str(timeframe or "").strip().upper()
    if tf in {"D", "1D", "W", "1W", "DAY", "DAILY"}:
        return ""
    from src.utils.session_clock import near_session_close, sessions_for_symbol

    moment = when if isinstance(when, datetime) else datetime.now()
    if near_session_close(moment, sessions_for_symbol(cfg, symbol), minutes=minutes):
        return f"收盘前{minutes}分钟，过滤器不再开新仓"
    return ""


def apply_entry_filters(
    decision: StrategyDecision,
    bars: pd.DataFrame | None,
    filters: dict[str, Any] | None,
    *,
    engine: str,
    cfg: dict[str, Any] | None = None,
    when: Any = None,
    timeframe: str = "",
) -> StrategyDecision:
    """给决策补上 side，并在共享闸门命中时改成观望。

    平仓、持有不动。闸门全关时缺 K 线也放行，避免没勾过滤器却把原来能开的单停掉。
    已经勾了指标闸门、但这根 K 线不够算时，不放行，避免过滤器形同虚设。
    """
    meta = dict(decision.meta or {})
    meta.setdefault("side", _side_of(decision.action))
    decision.meta = meta
    if decision.action not in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN):
        return decision
    merged = _merge_defaults(filters)
    hits: list[tuple[str, str]] = []
    try:
        guard = _close_guard_reason(
            merged,
            engine=engine,
            symbol=decision.symbol,
            cfg=cfg,
            when=when,
            timeframe=timeframe,
        )
    except Exception:
        guard = "收盘前停开算不出结果，先不开" if int(_num(merged.get("close_guard_min"), 0)) > 0 else ""
    if guard:
        hits.append(("收盘前停开", guard))
    enough = bars is not None and len(bars) >= 5 and "close" in getattr(bars, "columns", [])
    open_stages = _open_gate_stages(merged, engine)
    if not enough:
        if open_stages:
            hits.append((open_stages[0], "K线不够，开了过滤器就不放行"))
    else:
        try:
            hits.extend(
                _reasons(
                    _side_of(decision.action),
                    bars,
                    merged,
                    engine=str(engine or ""),
                    stop_price=float(decision.stop_price or 0),
                )
            )
        except Exception:
            # 指标算错时，只有真的开了闸门才拦住。全关不能因为计算失败停掉原来的开仓。
            if open_stages:
                hits.append((open_stages[0], "过滤器算不出结果，先不开"))
    if not hits:
        return decision
    meta["filter_block"] = True
    # 回测报告按这一层统计拦截次数，能分到具体是哪条闸门。
    stage = hits[0][0]
    meta["filter_stage"] = "信号过滤" if stage == "信号过滤" else f"信号过滤·{stage}"
    return StrategyDecision(
        StrategyAction.HOLD,
        decision.symbol,
        "；".join(text for _stage, text in hits),
        stop_price=decision.stop_price,
        entry_price=decision.entry_price,
        meta=meta,
    )


def bar_high_low(frame: pd.DataFrame | None) -> tuple[float, float]:
    """取最后一根的最高、最低，给保本判断用。没有高低价就当 0，保本不会动。"""
    if frame is None or len(frame) == 0 or "high" not in frame.columns or "low" not in frame.columns:
        return 0.0, 0.0
    row = frame.iloc[-1]
    try:
        return float(row["high"]), float(row["low"])
    except (TypeError, ValueError):
        return 0.0, 0.0


def apply_after_signal(
    decision: StrategyDecision,
    bars: pd.DataFrame | None,
    *,
    engine: str,
    filters: dict[str, Any] | None,
    pos: Any = None,
    high: float = 0.0,
    low: float = 0.0,
    breakeven: bool = False,
    breakeven_r: float = 1.0,
) -> StrategyDecision:
    """策略给出动作之后：补方向、按需拦截开仓、按需把止损收到成本价。

    回测换月有自己的映射，不在这里再拦一次。
    """
    try:
        decision = apply_entry_filters(decision, bars, filters, engine=engine)
    except Exception:
        # 过滤器自己算错时放行，避免一条新闸门把原来能开的单全部停掉。
        meta = dict(decision.meta or {})
        meta.setdefault("side", _side_of(decision.action))
        decision.meta = meta
    if pos is not None and breakeven:
        from src.strategy.breakeven import tighten_breakeven

        tighten_breakeven(pos, high=high, low=low, enabled=True, r_mult=breakeven_r)
    return decision
