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
from datetime import datetime
from typing import Any

import pandas as pd

from src.strategy.types import StrategyAction, StrategyDecision

# 这些引擎的 evaluate 已经做了同名闸门。共享层跳过，改界面时写回原参数。
_OWNED_BY_ENGINE = {
    "ema_swing": {"sar", "bias", "slope", "adx", "spread", "dir_gap", "close_guard"},
}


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


def empty_filters() -> dict[str, Any]:
    """出厂全关。别的策略不勾时，开仓结果与现在相同。"""
    return {
        "sar": {"enabled": False, "af_start": 0.02, "af_step": 0.02, "af_max": 0.2},
        "bias": {"enabled": False, "max_atr": 0.0, "atr_period": 20},
        "slope": {"enabled": False, "ema": 60, "min_deg": 3.0, "lookback": 20},
        "adx": {
            "mode": "off",
            "period": 14,
            "threshold": 20.0,
            # 慢跌放行只给均线波段用。默认关，关着时和以前一样。
            "slow_release": False,
            "slow_bars": 8,
        },
        "spread": {"enabled": False, "a": 5, "b": 10, "c": 30, "atr_mult": 0.5},
        "dir_gap": {"enabled": False, "fast": 60, "slow": 120, "min_pct": 0.1},
        "di": {"enabled": False, "period": 14},
        "volume": {"mult": 0.0, "lookback": 20},
        "close_guard_min": 0,
    }


def _merge_defaults(raw: dict[str, Any] | None) -> dict[str, Any]:
    base = empty_filters()
    given = _box(raw)
    for key, default in base.items():
        if key == "close_guard_min":
            if "close_guard_min" in given:
                base[key] = int(_num(given.get("close_guard_min"), 0))
            continue
        if isinstance(default, dict):
            cur = _box(given.get(key))
            merged = dict(default)
            merged.update(cur)
            base[key] = merged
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
    elif engine == "ema_swing":
        params = _box(raw.get("params"))
        out = filters_from_ema(_box(params.get("ema_swing")))
    else:
        out = empty_filters()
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


def _reasons(
    side: str,
    bars: pd.DataFrame,
    filters: dict[str, Any],
    *,
    engine: str,
    stop_price: float,
) -> list[str]:
    """返回要拦住的原因。引擎自己已经判过的闸门跳过。"""
    owned = _OWNED_BY_ENGINE.get(engine, set())
    found: list[str] = []
    close = float(pd.to_numeric(bars["close"], errors="coerce").iloc[-1])
    if not (close > 0):
        return found

    sar = _box(filters.get("sar"))
    if "sar" not in owned and sar.get("enabled"):
        from src.strategy.indicators import parabolic_sar

        line = parabolic_sar(
            bars["high"],
            bars["low"],
            af_start=_num(sar.get("af_start"), 0.02),
            af_step=_num(sar.get("af_step"), 0.02),
            af_max=_num(sar.get("af_max"), 0.2),
        )
        if len(line) and not pd.isna(line.iloc[-1]):
            sar_px = float(line.iloc[-1])
            bull = close > sar_px
            if side == "long" and not bull:
                found.append("SAR 仍是绿点，过滤器不放行做多")
            if side == "short" and bull:
                found.append("SAR 仍是红点，过滤器不放行做空")

    bias = _box(filters.get("bias"))
    # 上限大于 0 就查。旧配置里勾选关着、数字还留着时，以数字为准。
    limit = _num(bias.get("max_atr"), 0)
    if "bias" not in owned and limit > 0 and float(stop_price or 0) > 0:
        period = int(_num(bias.get("atr_period"), 20))
        atr = _last_atr(bars, period)
        if atr > 0 and abs(close - float(stop_price)) / atr > limit:
            found.append(f"乖离超过 {limit:g} 倍 ATR，不追")

    slope = _box(filters.get("slope"))
    if "slope" not in owned and slope.get("enabled"):
        from src.strategy.indicators import ema_series
        from src.strategy.slope import measure_slope

        period = max(2, int(_num(slope.get("ema"), 60)))
        ema = ema_series(pd.to_numeric(bars["close"], errors="coerce"), period)
        atr = _last_atr(bars, 14)
        measured = measure_slope(ema, atr, lookback=int(_num(slope.get("lookback"), 20)))
        min_deg = _num(slope.get("min_deg"), 3.0)
        if measured is None or abs(measured.angle_deg) < min_deg:
            found.append("均线太平，斜率门不放行")
        elif side == "long" and measured.angle_deg < 0:
            found.append("均线向下，斜率门不放行做多")
        elif side == "short" and measured.angle_deg > 0:
            found.append("均线向上，斜率门不放行做空")

    adx = _box(filters.get("adx"))
    mode = str(adx.get("mode") or "off")
    if "adx" not in owned and mode in {"low", "high"}:
        from src.strategy.market_state import adx_series

        series, _plus, _minus = adx_series(
            bars["high"],
            bars["low"],
            bars["close"],
            period=int(_num(adx.get("period"), 14)),
        )
        if series is not None and len(series) and not pd.isna(series.iloc[-1]):
            value = float(series.iloc[-1])
            threshold = _num(adx.get("threshold"), 20.0)
            if mode == "low" and value < threshold:
                found.append(f"ADX {value:.1f} 低于 {threshold:g}，当没趋势不开")
            if mode == "high" and value > threshold:
                found.append(f"ADX {value:.1f} 高于 {threshold:g}，当已经单边不开")

    spread = _box(filters.get("spread"))
    if "spread" not in owned and spread.get("enabled"):
        from src.strategy.indicators import ema_series

        close_s = pd.to_numeric(bars["close"], errors="coerce")
        lines = [
            ema_series(close_s, max(2, int(_num(spread.get(name), default))))
            for name, default in (("a", 5), ("b", 10), ("c", 30))
        ]
        last = [float(item.iloc[-1]) for item in lines if len(item) and not pd.isna(item.iloc[-1])]
        atr = _last_atr(bars, 14)
        mult = _num(spread.get("atr_mult"), 0.5)
        if len(last) == 3 and atr > 0 and (max(last) - min(last)) / atr < mult:
            found.append("短均线缠在一起，不开")

    gap = _box(filters.get("dir_gap"))
    if "dir_gap" not in owned and gap.get("enabled"):
        from src.strategy.indicators import ema_series

        close_s = pd.to_numeric(bars["close"], errors="coerce")
        fast = ema_series(close_s, max(2, int(_num(gap.get("fast"), 60))))
        slow = ema_series(close_s, max(2, int(_num(gap.get("slow"), 120))))
        if len(fast) and len(slow) and not pd.isna(fast.iloc[-1]) and not pd.isna(slow.iloc[-1]):
            slow_px = max(abs(float(slow.iloc[-1])), 1.0)
            pct = abs(float(fast.iloc[-1]) - float(slow.iloc[-1])) / slow_px * 100.0
            min_pct = _num(gap.get("min_pct"), 0.1)
            if min_pct > 0 and pct < min_pct:
                found.append(f"长均线只差 {pct:.3f}%，方向不可信")

    di = _box(filters.get("di"))
    if di.get("enabled"):
        try:
            import talib

            period = max(2, int(_num(di.get("period"), 14)))
            plus = talib.PLUS_DI(bars["high"], bars["low"], bars["close"], timeperiod=period)
            minus = talib.MINUS_DI(bars["high"], bars["low"], bars["close"], timeperiod=period)
            if len(plus) and not pd.isna(plus[-1]) and not pd.isna(minus[-1]):
                if side == "long" and float(plus[-1]) < float(minus[-1]):
                    found.append("DI 与做多不一致")
                if side == "short" and float(minus[-1]) < float(plus[-1]):
                    found.append("DI 与做空不一致")
        except Exception:
            pass

    volume = _box(filters.get("volume"))
    mult = _num(volume.get("mult"), 0.0)
    if mult > 0 and "volume" in bars.columns and len(bars) > 5:
        look = max(2, int(_num(volume.get("lookback"), 20)))
        vol = pd.to_numeric(bars["volume"], errors="coerce")
        avg = float(vol.iloc[-(look + 1) : -1].mean())
        now = float(vol.iloc[-1])
        if avg > 0 and now < avg * mult:
            found.append("这根成交量低于均量门槛")
    return found


def _indicator_gates_on(filters: dict[str, Any], engine: str) -> bool:
    """有没有还没被策略自己做过、并且已经打开的指标闸门。全关时缺 K 线也不能误拦。"""
    owned = _OWNED_BY_ENGINE.get(str(engine or ""), set())
    if "sar" not in owned and _box(filters.get("sar")).get("enabled"):
        return True
    if "bias" not in owned and _box(filters.get("bias")).get("enabled"):
        return True
    if "slope" not in owned and _box(filters.get("slope")).get("enabled"):
        return True
    if "adx" not in owned and str(_box(filters.get("adx")).get("mode") or "off") in {"low", "high"}:
        return True
    if "spread" not in owned and _box(filters.get("spread")).get("enabled"):
        return True
    if "dir_gap" not in owned and _box(filters.get("dir_gap")).get("enabled"):
        return True
    if _box(filters.get("di")).get("enabled"):
        return True
    if _num(_box(filters.get("volume")).get("mult"), 0.0) > 0:
        return True
    return False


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
    if "close_guard" in _OWNED_BY_ENGINE.get(str(engine or ""), set()):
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
    reasons: list[str] = []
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
        reasons.append(guard)
    enough = bars is not None and len(bars) >= 5 and "close" in getattr(bars, "columns", [])
    if not enough:
        if _indicator_gates_on(merged, engine):
            reasons.append("K线不够，开了过滤器就不放行")
    else:
        try:
            reasons.extend(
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
            if _indicator_gates_on(merged, engine):
                reasons.append("过滤器算不出结果，先不开")
    if not reasons:
        return decision
    meta["filter_block"] = True
    return StrategyDecision(
        StrategyAction.HOLD,
        decision.symbol,
        "；".join(reasons),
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
