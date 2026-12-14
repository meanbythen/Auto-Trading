"""
多因子自己的行情闸门（ADX + ATR 分位 + 弱趋势加严）

功能：加权打分自己带一套过滤，写在 `strategy.multi_factor.cta_filter` 里，
     不跟趋势策略的 filter_* 混用。
原理：资料里的顶层开关是「先看市场适不适合做趋势，再看因子」。
     ADX < 20 或波动缩在最低 20% → 直接不开；
     ADX 20～25 算偏弱：加权版要更高总分，并且仓位打成数。
     因子分歧仍用原来的上限，但挂在这组开关下面，关掉总开关就一起停。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pandas as pd

from .market_state import adx_series, atr_percent_rank, _as_bool, _as_float, _as_int
from .indicators import average_true_range

# ADX 口径：看盘软件（同花顺/通达信）用 tdx，TA-Lib 等国际实现用 wilder。
ADX_MODE_WILDER = "wilder"
ADX_MODE_TDX = "tdx"
ADX_MODE_LABELS: dict[str, str] = {
    ADX_MODE_WILDER: "Wilder（国际通用）",
    ADX_MODE_TDX: "同花顺（通达信）",
}

# 这些引擎走本模块自己的闸门，不看公共 market_filter。
CTA_OWN_FILTER: frozenset[str] = frozenset({"multi_factor", "cta"})


def normalize_adx_mode(value: Any) -> str:
    """口径写成中文、全大写、简写都认；认不出回 Wilder。"""
    text = str(value or "").strip().lower()
    if text in (ADX_MODE_TDX, "ths", "tonghuashun", "同花顺", "通达信"):
        return ADX_MODE_TDX
    return ADX_MODE_WILDER


def default_cta_filter(kind: str) -> dict[str, Any]:
    """加权打分的出厂数字。"""
    base: dict[str, Any] = {
        "enabled": True,
        "use_adx": True,
        "use_atr": True,
        "use_disagree": True,
        "adx_period": 14,
        "adx_flat": 20.0,
        "adx_trend": 25.0,
        "adx_mode": ADX_MODE_WILDER,
        "adx_rising": False,
        # 抬升判定看几根：1=只看上一根（旧行为）；5=要求高于 5 根前，过滤趋势末端的假抬升。
        "adx_rise_bars": 1,
    # 旧键。DI 同向已改到策略腿的过滤器，这里留着只为旧配置还能读，策略不再用它拦开仓。
    "require_di_align": False,
        "adx_threshold_mode": "fixed",
        "adx_quantile_window": 500,
        "atr_lookback": 60,
        "atr_low_pct": 0.2,
        # 强 ADX 豁免：ADX≥该值时，不再因 ATR 分位低否决开仓；0=关闭。
        "adx_exempt": 0.0,
        # 豁免时仍保留的 ATR 底线（0.02=2%）：再低到这个分位仍不开；0=不设底线。
        "adx_exempt_atr_floor": 0.0,
        "weak_score": 0.75,
        "weak_size": 0.5,
        "weak_votes": 3,
        # 弱趋势档（adx_flat~adx_trend 之间）怎么处理：scale=降仓+抬分（旧行为）；block=不开新仓。
        "weak_mode": "scale",
    }
    # 加权打分用总分和仓位成数，弱趋势不加票门槛。
    if kind == "multi_factor":
        base["weak_votes"] = 0
    return base


@dataclass(frozen=True)
class CtaFilterParams:
    """从 strategy.multi_factor 的 cta_filter 读出来。"""

    enabled: bool = True
    use_adx: bool = True
    use_atr: bool = True
    use_disagree: bool = True
    adx_period: int = 14
    adx_flat: float = 20.0
    adx_trend: float = 25.0
    # ADX 口径：wilder=TA-Lib 递推平滑；tdx=通达信/同花顺滚动求和。
    adx_mode: str = "wilder"
    # 只有 ADX 还在往上抬升时才放行（资料里的「ADX>25 且 ADX>ADX[1]」）。
    adx_rising: bool = False
    # 抬升比较的根数：1=上一根；>1 时要求高于这么多根之前，避免末端小反弹也算抬升。
    adx_rise_bars: int = 1
    # 开仓要求 +DI/-DI 与方向一致。
    require_di_align: bool = False
    # 阈值口径：fixed=直接用 adx_flat/adx_trend；percentile=把这两个数当分位（如 20 表示 P20）。
    adx_threshold_mode: str = "fixed"
    adx_quantile_window: int = 500
    atr_lookback: int = 60
    atr_low_pct: float = 0.2
    # 强 ADX 豁免：ADX≥该值时跳过 ATR 压缩否决；0=关闭。
    adx_exempt: float = 0.0
    # 豁免时仍保留的 ATR 下限分位；0=不设底线。
    adx_exempt_atr_floor: float = 0.0
    weak_score: float = 0.75
    weak_size: float = 0.5
    weak_votes: int = 3
    # 弱趋势档：scale=降仓+抬分（旧行为）；block=直接不开新仓。
    weak_mode: str = "scale"

    @classmethod
    def from_box(cls, box: dict[str, Any] | None, *, kind: str = "multi_factor") -> "CtaFilterParams":
        """策略小节里没有 cta_filter 时，用这一套的出厂值。"""
        raw = box if isinstance(box, dict) else {}
        filt = raw.get("cta_filter") if isinstance(raw.get("cta_filter"), dict) else {}
        seed = default_cta_filter(kind)
        merged = {**seed, **filt}
        atr_low = min(0.9, max(0.01, _as_float(merged.get("atr_low_pct"), 0.2)))
        adx_exempt = min(90.0, max(0.0, _as_float(merged.get("adx_exempt"), 0.0)))
        atr_floor = min(0.9, max(0.0, _as_float(merged.get("adx_exempt_atr_floor"), 0.0)))
        weak_size = min(1.0, max(0.1, _as_float(merged.get("weak_size"), seed["weak_size"])))
        weak_score = min(0.95, max(0.0, _as_float(merged.get("weak_score"), seed["weak_score"])))
        return cls(
            enabled=_as_bool(merged.get("enabled"), True),
            use_adx=_as_bool(merged.get("use_adx"), True),
            use_atr=_as_bool(merged.get("use_atr"), True),
            use_disagree=_as_bool(merged.get("use_disagree"), True),
            adx_period=_as_int(merged.get("adx_period"), 14),
            adx_flat=_as_float(merged.get("adx_flat"), 20.0),
            adx_trend=_as_float(merged.get("adx_trend"), 25.0),
            adx_mode=normalize_adx_mode(merged.get("adx_mode", seed.get("adx_mode"))),
            adx_rising=_as_bool(
                merged.get("adx_rising", seed.get("adx_rising")), False
            ),
            adx_rise_bars=max(1, min(20, _as_int(merged.get("adx_rise_bars"), 1))),
            require_di_align=_as_bool(merged.get("require_di_align"), False),
            weak_mode=(
                "block"
                if str(merged.get("weak_mode", seed.get("weak_mode")) or "").strip().lower()
                in ("block", "reject", "拒", "不开")
                else "scale"
            ),
            adx_threshold_mode=(
                "percentile"
                if str(merged.get("adx_threshold_mode", seed.get("adx_threshold_mode")) or "")
                .strip()
                .lower()
                in ("percentile", "quantile", "分位")
                else "fixed"
            ),
            adx_quantile_window=max(
                30, int(merged.get("adx_quantile_window", seed.get("adx_quantile_window", 500)) or 500)
            ),
            atr_lookback=_as_int(merged.get("atr_lookback"), 60),
            atr_low_pct=atr_low,
            adx_exempt=adx_exempt,
            adx_exempt_atr_floor=atr_floor,
            weak_score=weak_score,
            weak_size=weak_size,
            weak_votes=max(0, int(merged.get("weak_votes", seed["weak_votes"]) or 0)),
        )

    @property
    def need_bars(self) -> int:
        """ADX 和 ATR 分位都要够根数才算得稳。"""
        if not self.enabled:
            return 0
        return self.atr_lookback + self.adx_period + 2 + max(0, self.adx_rise_bars - 1)

    def to_dict(self) -> dict[str, Any]:
        """写回配置文件时用的一份。"""
        return {
            "enabled": self.enabled,
            "use_adx": self.use_adx,
            "use_atr": self.use_atr,
            "use_disagree": self.use_disagree,
            "adx_period": self.adx_period,
            "adx_flat": self.adx_flat,
            "adx_trend": self.adx_trend,
            "adx_mode": self.adx_mode,
            "adx_rising": self.adx_rising,
            "adx_rise_bars": self.adx_rise_bars,
            "require_di_align": self.require_di_align,
            "adx_threshold_mode": self.adx_threshold_mode,
            "adx_quantile_window": self.adx_quantile_window,
            "atr_lookback": self.atr_lookback,
            "atr_low_pct": self.atr_low_pct,
            "adx_exempt": self.adx_exempt,
            "adx_exempt_atr_floor": self.adx_exempt_atr_floor,
            "weak_score": self.weak_score,
            "weak_size": self.weak_size,
            "weak_votes": self.weak_votes,
            "weak_mode": self.weak_mode,
        }


@dataclass(frozen=True)
class CtaGate:
    """一次闸门判断：能不能开、弱趋势要不要加严、仓位打几成。"""

    ok: bool
    reason: str
    adx: float = 0.0
    atr_rank: float = 1.0
    gray: bool = False
    size_scale: float = 1.0
    # 开仓那根 +DI 减 -DI；正数偏多、负数偏空。没算出来时为 None。
    di_diff: float | None = None

    def describe(self) -> str:
        if not self.ok:
            return self.reason
        if self.gray:
            return (
                f"ADX={self.adx:.1f}偏弱 ATR分位={self.atr_rank:.0%} "
                f"仓位{self.size_scale:.0%}"
            )
        return f"ADX={self.adx:.1f} ATR分位={self.atr_rank:.0%}"


def rolling_adx_thresholds(
    adx: pd.Series, params: CtaFilterParams
) -> tuple[pd.Series, pd.Series] | None:
    """分位模式：把 adx_flat/adx_trend 当分位，返回逐根滚动的绝对门槛。"""
    if params.adx_threshold_mode != "percentile" or adx is None:
        return None
    window = max(30, int(params.adx_quantile_window))
    q_flat = min(0.95, max(0.01, float(params.adx_flat) / 100.0))
    q_trend = min(0.99, max(q_flat + 0.01, float(params.adx_trend) / 100.0))
    roll = adx.rolling(window, min_periods=max(30, window // 2))
    return roll.quantile(q_flat), roll.quantile(q_trend)


def gate_from_values(
    adx: float,
    atr_rank: float,
    params: CtaFilterParams,
    *,
    flat: float | None = None,
    trend: float | None = None,
    adx_prev: float | None = None,
    adx_ref: float | None = None,
    di_diff: float | None = None,
) -> CtaGate:
    """
    用已经算好的 ADX 和 ATR 分位做判断，方便单测。

    顺序按资料：先否决，再给弱趋势降仓/加严，不拦已有持仓（调用方只在空仓时问一次）。
    flat/trend 传了就用传进来的（分位模式的逐根门槛），否则用配置里的固定值。
    adx_ref 是 adx_rise_bars 根之前的 ADX；只有抬升根数 >1 时才用它。
    """
    flat_v = float(params.adx_flat if flat is None else flat)
    trend_v = float(params.adx_trend if trend is None else trend)
    if not params.enabled:
        return CtaGate(True, "本策略行情过滤已关闭", di_diff=di_diff)

    reasons: list[str] = []
    if params.use_adx and adx < flat_v:
        reasons.append(f"ADX={adx:.1f}<{flat_v:.1f} 没有趋势")
    rise_bars = max(1, int(params.adx_rise_bars or 1))
    if params.use_adx and params.adx_rising:
        if rise_bars <= 1:
            if adx_prev is not None and adx <= adx_prev:
                reasons.append(f"ADX={adx:.1f} 没有继续抬升")
        elif adx_ref is not None and adx <= adx_ref:
            reasons.append(f"ADX={adx:.1f} 没有高于{rise_bars}根前的{adx_ref:.1f}")
    atr_exempted = False
    if params.use_atr and atr_rank <= params.atr_low_pct:
        strong = params.adx_exempt > 0 and adx >= params.adx_exempt
        floor_hit = (
            params.adx_exempt_atr_floor > 0
            and atr_rank <= params.adx_exempt_atr_floor
        )
        if strong and not floor_hit:
            atr_exempted = True
        else:
            reasons.append(
                f"ATR处于{atr_rank:.0%}分位，低于{params.atr_low_pct:.0%} 波动压缩"
            )
    if reasons:
        return CtaGate(
            False,
            "；".join(reasons) + "，不开新仓",
            adx=adx,
            atr_rank=atr_rank,
            di_diff=di_diff,
        )

    gray = bool(params.use_adx and flat_v <= adx < trend_v)
    if gray and params.weak_mode == "block":
        return CtaGate(
            False,
            f"ADX={adx:.1f}介于{flat_v:.1f}~{trend_v:.1f}，弱趋势档不开新仓",
            adx=adx,
            atr_rank=atr_rank,
            gray=True,
            size_scale=1.0,
            di_diff=di_diff,
        )
    size = params.weak_size if gray else 1.0
    if gray:
        reason = (
            f"ADX={adx:.1f}介于{flat_v:.1f}~{trend_v:.1f}，"
            f"弱趋势加严"
        )
    else:
        reason = (
            "强ADX豁免ATR压缩，行情适合多因子"
            if atr_exempted
            else "行情适合多因子"
        )
    return CtaGate(
        True, reason, adx=adx, atr_rank=atr_rank, gray=gray,
        size_scale=size, di_diff=di_diff,
    )


def evaluate_cta_filter(bars: pd.DataFrame, params: CtaFilterParams) -> CtaGate:
    """用当前信号周期的 K 线算 ADX 和 ATR 分位，再套闸门。"""
    if not params.enabled:
        return CtaGate(True, "本策略行情过滤已关闭")

    need = params.adx_period + 5
    if bars is None or len(bars) < need or not {"high", "low", "close"} <= set(bars.columns):
        # 和公共过滤器一样：数据不够时先不拦，避免刚启动全天空仓。
        return CtaGate(True, "K线不足，暂不限制开仓")

    adx_s, plus, minus = adx_series(
        bars["high"], bars["low"], bars["close"], period=params.adx_period
    )
    atr = average_true_range(
        bars["high"], bars["low"], bars["close"], period=params.adx_period
    )
    adx_now = float(adx_s.iloc[-1]) if len(adx_s) else 0.0
    rank = atr_percent_rank(atr, params.atr_lookback)
    if adx_now != adx_now:  # NaN
        adx_now = 0.0
    rise_bars = max(1, int(params.adx_rise_bars or 1))
    di_diff = float(plus.iloc[-1] - minus.iloc[-1]) if len(plus) else None
    if rise_bars <= 1:
        # 保持旧行为：实时路径不额外比较上一根，回测的历史预计算才比较。
        return gate_from_values(adx_now, rank, params, di_diff=di_diff)
    ref_v = None
    idx = len(adx_s) - rise_bars
    if idx >= 0 and adx_s is not None and not pd.isna(adx_s.iloc[idx]):
        ref_v = float(adx_s.iloc[idx])
    return gate_from_values(adx_now, rank, params, adx_ref=ref_v, di_diff=di_diff)


def ensure_cta_filter_box(box: dict[str, Any], kind: str) -> dict[str, Any]:
    """sanitize 时补齐缺的键，已有数字不覆盖。"""
    seed = default_cta_filter(kind)
    filt = box.get("cta_filter")
    if not isinstance(filt, dict):
        box["cta_filter"] = dict(seed)
        return box["cta_filter"]
    for key, value in seed.items():
        if key not in filt:
            filt[key] = value
    return filt
