"""
indicators — 通用技术指标库。

设计原则：纯 pandas/numpy，零外部依赖；所有函数是纯函数（Series in → Series out）。
这个包供因子研究、策略、风控、回测共用，不依赖 strategy/risk/backtest。

模块清单：
  _base.py         — 基础设施（rolling_slope, rolling_corr 等底层 rolling helper）
  basic.py         — RSI / Momentum / ROC / OBV / William's R / Chaikin A/D
  channel.py       — Bollinger / Donchian / Keltner 通道
  trend.py         — ADX / +DI / -DI / CCI
  stochastic.py    — Stochastic (KDJ) / Fast Stoch / StochRSI
  timeseries.py    — ts_delay / ts_rank / ts_slope / ts_corr / ts_rsquare / ts_resi ...
  pattern.py       — K线形态：吞没、十字星、锤子、射击之星、早晨/黄昏之星

下游引用（12 处）：
  src/scheduler/runner.py
  src/research/factors.py, regimes.py
  src/risk/dynamic.py
  src/scheduler/catch_up.py, order_pricing.py
  src/strategy/slope_calibration.py
  src/review/technical.py
"""

# ── basic.py ──────────────────────────────────────────────────────────────────
from .basic import (
    chaikin_ad,
    momentum,
    obv,
    obv_slope,
    rate_of_change,
    rsi,
    rsi_rolling_mean,
    typical_price,
    williams_r,
)

# ── channel.py ────────────────────────────────────────────────────────────────
from .channel import (
    bollinger_bands,
    bollinger_bands_df,
    bollinger_bandwidth,
    bollinger_position,
    channel_position,
    donchian_channel,
    donchian_position,
    ichimoku,
    IchimokuResult,
    keltner_channel,
    mass_index,
)

# ── trend.py ──────────────────────────────────────────────────────────────────
from .trend import (
    adx,
    adx_three,
    cci,
    dx,
    minus_di,
    plus_di,
)

# ── stochastic.py ────────────────────────────────────────────────────────────
from .stochastic import (
    kdj,
    stoch_fast,
    stochrsi,
    stochastic,
)

# ── timeseries.py ─────────────────────────────────────────────────────────────
from .timeseries import (
    abs_,
    delta,
    log,
    rank,
    sign,
    ts_argmax,
    ts_argmin,
    ts_corr,
    ts_cov,
    ts_decay_linear,
    ts_delay,
    ts_delta,
    ts_max,
    ts_mean,
    ts_min,
    ts_product,
    ts_quantile,
    ts_rank,
    ts_resi,
    ts_rsquare,
    ts_slope,
    ts_std,
    ts_sum,
    ts_var,
)

# ── pattern.py ────────────────────────────────────────────────────────────────
from .pattern import (
    is_bearish_engulfing,
    is_bullish_engulfing,
    is_doji,
    is_evening_star,
    is_hammer,
    is_morning_star,
    is_shooting_star,
    is_three_black_crows,
    is_three_white_soldiers,
)

__all__ = [
    # basic
    "rsi", "rsi_rolling_mean", "momentum", "rate_of_change", "obv", "obv_slope",
    "williams_r", "chaikin_ad", "typical_price",
    # channel
    "bollinger_bands", "bollinger_bands_df", "bollinger_bandwidth", "bollinger_position",
    "donchian_channel", "donchian_position", "keltner_channel", "channel_position",
    "ichimoku", "IchimokuResult", "mass_index",
    # trend
    "adx", "adx_three", "plus_di", "minus_di", "dx", "cci",
    # stochastic
    "stochastic", "stoch_fast", "stochrsi", "kdj",
    # timeseries
    "ts_delay", "ts_min", "ts_max", "ts_sum", "ts_mean", "ts_std", "ts_var",
    "ts_rank", "ts_argmax", "ts_argmin", "ts_quantile",
    "ts_slope", "ts_rsquare", "ts_resi",
    "ts_corr", "ts_cov", "ts_delta", "ts_decay_linear", "ts_product",
    "rank", "log", "abs_", "sign", "delta",
    # pattern
    "is_bullish_engulfing", "is_bearish_engulfing",
    "is_doji", "is_hammer", "is_shooting_star",
    "is_morning_star", "is_evening_star",
    "is_three_white_soldiers", "is_three_black_crows",
]
