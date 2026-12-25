"""
策略参数默认值（单一事实源）

功能：strategy 根节点的公共参数、各引擎小节的出厂缺省，只在这里写一次。
原理：加载配置补默认、策略内部读兜底、参数存档都从这里取，
      避免同一个数字散落在工厂、策略类、示例配置三四处，改一处漏一处。
      这里只放数字和开关，不含任何交易逻辑。
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

# 主策略；旧配置若还写着已删除的引擎名，会回退到这里。
DEFAULT_ENGINE = "daily_body"


@dataclass(frozen=True, slots=True)
class StrategyParams:
    """strategy 根节点里全策略共用的参数。出厂默认值只在这里定义。"""

    engine: str = DEFAULT_ENGINE
    stop_mode: str = "touch"
    entry_mode: str = "close"
    generic_stop_kind: str = "off"
    generic_stop_lookback: int = 20

    def apply_defaults(self, st: dict[str, Any]) -> None:
        """只补缺的键；用户已经写过的值一律不覆盖。"""
        st.setdefault("engine", self.engine)
        st.setdefault("stop_mode", self.stop_mode)
        st.setdefault("entry_mode", self.entry_mode)
        gs = st.get("generic_stop")
        if not isinstance(gs, dict):
            gs = {}
            st["generic_stop"] = gs
        gs.setdefault("kind", self.generic_stop_kind)
        gs.setdefault("lookback", self.generic_stop_lookback)


# 现有策略小节的出厂缺省。sanitize 只补缺的键，不覆盖用户已写的值。
ENGINE_SECTION_DEFAULTS: dict[str, dict[str, Any]] = {
    "daily_body": {
        "eth_minutes": 20,
        "eth_minutes2": 30,
        "stop_extra_ticks": 1,
        "skip_gap_atr_mult": 2.5,
        "max_box_atr_mult": 5.0,
        "max_chase_atr_mult": 1.0,
        "ema_period": 20,
        "ema_buffer_ticks": 2,
        "day_cutoff": "10:30",
        "night_cutoff": "22:15",
        "filter_enabled": True,
        "filter_adx_period": 14,
        "filter_atr_period": 14,
        "filter_lookback": 60,
        "filter_adx_upper": 30.0,
        "filter_atr_high_pct": 0.8,
    },
    "trend_follow": {
        # 文档 5 分钟海龟：20 根高低点进场、10 根出场，止损 2ATR。
        "entry_bars": 20,
        "exit_bars": 10,
        "atr_period": 14,
        "atr_mult": 2.0,
        "flatten_at_close": True,
        # 可选斜率环境门：默认关闭；开启后只做均线斜率同向的突破。
        "slope_gate": {
            "enabled": False,
            "ema_period": 120,
            "lookback": 20,
            "method": "reg",
            "min_deg": 3.0,
            "min_t": 0.0,
            "price_side": False,
            "adaptive": False,
            "adaptive_quantile": 0.8,
            "adaptive_window": 500,
            "adaptive_daily": True,
        },
    },
    "supertrend": {
        "atr_period": 10,
        "multiplier": 3.0,
        "reverse_on_flip": True,
        "flatten_at_close": False,
        # 15 分钟 A/B 通过（lh+fu，3 折 3/3 为正），默认开启；日线请先重新 A/B。
        "slope_gate": {
            "enabled": True,
            "ema_period": 120,
            "lookback": 20,
            "method": "reg",
            "min_deg": 2.5,
            "min_t": 0.0,
            "price_side": False,
            "adaptive": False,
            "adaptive_quantile": 0.8,
            "adaptive_window": 500,
            "adaptive_daily": True,
        },
    },
    "dual_ma": {
        "short_period": 20,
        "long_period": 60,
        "reverse_on_cross": True,
        "atr_period": 14,
        "atr_stop_mult": 2.0,
    },
    "ema_swing": {
        "ema_fast": 60,
        "ema_slow": 120,
        "dir_ema_fast": 60,
        "dir_ema_slow": 120,
        "dir_ema_pair": "60/120",
        "sig_ema_a": 5,
        "sig_ema_b": 10,
        "sig_ema_c": 30,
        "sig_ema_triple": "5/10/30",
        "stop_ema": 120,
        "side_ema": 120,
        # 开仓逻辑开关：勾上才用这一条。全关时只按方向均线兜底定方向。
        "use_dir_filter": True,
        "use_sig_filter": True,
        # 三线发散确认：开仓即时整体宽度大于信号K线才开；收敛/持平放弃本次信号。
        "use_ema_divergence_filter": False,
        # 判据口径：delta=整体宽度一阶差分（68.0.0 原口径）；
        # segments=快中/中慢两段都要扩张；slope=整体宽度归一化回归斜率+显著性；
        # slope_segments=两段各自回归斜率+显著性（B 与 C 合并）。
        # 开/关只看 use_ema_divergence_filter，判据不再兼做开关。
        "divergence_mode": "slope_segments",
        # 回归窗口根数与三条门槛：斜率按 ATR/根 计，t 与 R² 衡量这段扩张有多稳。
        "divergence_lookback": 5,
        "divergence_min_slope": 0.02,
        "divergence_min_t": 1.5,
        "divergence_min_r2": 0.3,
        # 距三线交叉最多还能追多少根：交叉那根算 0，之后每根 +1。0=不限。
        "max_bars_from_cross": 0,
        # SAR 红绿点确认：做多要红点（价在 SAR 上方），做空要绿点。
        "use_sar": True,
        "sar_af_start": 0.02,
        "sar_af_step": 0.02,
        "sar_af_max": 0.2,
        # 乖离率过滤：价格离止损均线超过这么多倍 ATR 就不追，等回调。0=关。
        "max_entry_bias_atr": 2.5,
        "use_bias_filter": True,
        "bias_atr_period": 20,
        # 斜率门：勾上才按均线倾角过滤开仓（旧版口径 5°）。0=不拦。
        "use_slope_filter": False,
        "slope_ema": 0,
        "slope_min_deg": 3.0,
        "slope_min_t": 0.0,
        "slope_lookback": 20,
        "slope_method": "reg",
        "slope_adaptive": False,
        "slope_adaptive_quantile": 0.8,
        "slope_adaptive_window": 500,
        "slope_adaptive_daily": True,
        "slope_exit": False,
        # fixed=开仓固定止损；trail=旧移动止损（仅对照，不进界面）。
        "stop_style": "fixed",
        # 固定价格止损取哪条线：atr=开仓价±倍数ATR；sar=开仓 SAR。
        "price_stop": "atr",
        "stop_atr_mult": 2.5,
        # 逻辑止损=开仓三条件任一失效；分界线只做开仓把关，打开后额外按收盘破线离场。
        "logical_exit_boundary": False,
        # 逻辑止损开关：勾上才按这一条离场。
        "exit_on_dir": True,
        "exit_on_sig": True,
        "exit_on_sar": True,
        # fixed=固定倍数；quantile=最近窗口 |bias| 的历史分位。
        "bias_mode": "fixed",
        "bias_quantile": 0.90,
        "bias_quantile_window": 500,
        # ADX 趋势强度过滤：ADX<adx_flat 判定为震荡，不开新仓；开关关=完全不看 ADX。
        "use_adx_filter": False,
        # 空着 = 跟信号周期算 ADX。填「D」等才改用另一档 K 线，不改开仓和止损。
        "adx_timeframe": "",
        "adx_period": 14,
        "adx_mode": "wilder",
        "adx_flat": 20.0,
        # 慢跌放行：ADX 不到门槛时，方向和信号排列连续站稳且 DI 同向仍可开。默认关。
        "slow_trend_release": False,
        "slow_trend_bars": 8,
        "adx_trend": 25.0,
        "adx_threshold_mode": "fixed",
        "adx_quantile_window": 500,
        # EMA 缠绕度过滤：三根信号 EMA 距离 < ema_spread_atr_mult × ATR 时判定为震荡，不开新仓。
        # 注意：和 sig_filter（信号排列）层级重叠，单独开几乎无额外效果，建议搭配 ADX 使用。
        "use_ema_spread_filter": False,
        "ema_spread_atr_mult": 0.5,
        # EMA_fast/slow 方向均线缠绕过滤：大级别收敛时 last_cross 方向信息过期，不开新仓。
        # 和上面的 ema_spread_filter 是两回事：这里看 EMA60/120 差距百分比，上面看信号 EMA 排列宽度。
        "use_dir_gap_filter": True,
        "dir_gap_min_pct": 0.1,
        "no_open_before_close_min": 30,
        "flatten_at_close": False,
    },
    # 顺大逆小：方向选择器判了多空就只做顺势；等短期三线逆过来（回调）、
    # 价格回到止损均线附近再进，止损贴着结构放，止损距离比均线波段小。
    # 全部口径与均线波段同一套，只是进场条件反过来、止损口径单独配。
    "pullback_trend": {
        # 方向选择器：出厂 EMA60/120。方向没翻之前只做这一边，不反手。
        "dir_ema_pair": "60/120",
        "dir_ema_fast": 60,
        "dir_ema_slow": 120,
        # 方向站稳缓冲：快慢线差值超过 cross_buffer_atr×ATR 才算方向成立。
        "cross_buffer_atr": 0.1,
        # 大级别缠绕的百分比门槛在这里用不上（改用上面的 ATR 缓冲），关掉。
        "use_dir_gap_filter": False,
        "dir_gap_min_pct": 0.0,
        # 短期三线（逆小趋势就看这三根）。
        "sig_ema_triple": "5/10/30",
        "sig_ema_a": 5,
        "sig_ema_b": 10,
        "sig_ema_c": 30,
        # 三线发散：和均线波段同一套键，由引擎自己判，共享层因 owned_by 跳过。
        # 界面只在「信号过滤器 → 三线发散」改，保存时由 sync_ema_params 写回这一节。
        "use_ema_divergence_filter": False,
        "divergence_mode": "slope_segments",
        "divergence_lookback": 5,
        "divergence_min_slope": 0.02,
        "divergence_min_t": 1.5,
        "divergence_min_r2": 0.3,
        # 逆小趋势判据：opposite=三线完全反向排列（出厂）；loose=只要不再顺势排列。
        "pullback_rule": "opposite",
        # 回踩参照线：止损均线。分界线不单独填，默认跟它同一根。
        "stop_ema": 120,
        # 回踩到位：收盘离止损均线不超过这么多倍 ATR（0=不限深度，只要求不破线）。
        "pullback_touch_atr": 0.6,
        # 止损口径：ema=止损均线再让 buffer（出厂）；atr=进场价±倍数ATR；sar=进场那根 SAR。
        "stop_source": "ema",
        # 均线止损外扩：挂在均线外侧这么多倍 ATR，防一根插针把单扫掉。
        "stop_buffer_atr": 0.3,
        "stop_atr_mult": 1.0,
        "bias_atr_period": 20,
        # 固定止损：开仓时定死，之后不移动。
        "stop_style": "fixed",
        "sar_af_start": 0.02,
        "sar_af_step": 0.02,
        "sar_af_max": 0.2,
        # 开仓闸门：只留方向选择器（分界线站错边不开）；三线排列、SAR、乖离在这里不用。
        "use_dir_filter": True,
        "use_sig_filter": False,
        "use_sar": False,
        "max_entry_bias_atr": 0.0,
        # 逻辑止损：方向均线反交叉（带缓冲）就平；三线排列破坏这条不能用，进场时本来就是逆的。
        "exit_on_dir": True,
        "exit_on_sig": False,
        "exit_on_sar": False,
        "logical_exit_boundary": False,
        "no_open_before_close_min": 30,
        "flatten_at_close": False,
    },
    # 布林突破：中轨方向 + 上下轨突破，ATR 止损，跌回中轨离场。
    "bollinger": {
        "boll_window": 20,
        "boll_dev": 2.0,
        "atr_period": 14,
        "atr_stop_mult": 1.5,
        "flatten_at_close": True,
    },
    # 以损定开：击穿高低点止损聚集区后回流确认，止损放区间外侧。
    "liq_stop": {
        "zone_lookback": 20,
        "zone_tol": 0.005,
        "pivot_span": 2,
        "atr_period": 20,
        "adx_period": 14,
        "adx_min": 20.0,
        "break_window": 3,
        "entry_offset": 0.5,
        "stop_atr": 1.0,
        "take_profit": True,
        "reward_risk": 2.0,
        "vol_mult": 0.0,
    },
    # 凯利突破：收盘突破前 N 根高低点，ATR 止损，固定盈亏比止盈。
    "kelly_break": {
        "lookback": 20,
        "atr_period": 14,
        "stop_atr": 1.2,
        "take_profit": True,
        "reward_risk": 2.5,
        "min_atr_ratio": 0.0,
    },
    # SAR 波段：SAR 翻转 + MA20 方向过滤，SAR 线本身当移动止损。
    "sar_trend": {
        "af_start": 0.02,
        "af_step": 0.02,
        "af_max": 0.2,
        "ma_filter": 20,
        "atr_period": 14,
        "flatten_at_close": True,
    },
    # 多因子 CTA 加权打分。信号周期跟公共 timeframe，不写死 5 分钟。
    "multi_factor": {
        "ma_short": 20,
        "ma_long": 60,
        "channel": 20,
        "boll_window": 20,
        "boll_dev": 2.0,
        "af_start": 0.02,
        "af_step": 0.02,
        "af_max": 0.2,
        "threshold": 0.6,
        "atr_period": 14,
        "atr_stop_mult": 2.0,
        "use_sar": True,
        "disagree_max": 0.7,
        "bias_ma": 60,
        "trend_timeframe": "D",
        "weights": {"ma": 0.30, "turtle": 0.25, "boll": 0.25, "sar": 0.20},
    },
    "swing_trend": {
        "scale": "D_60",
        "signal_timeframe": "60",
        "trend_timeframe": "D",
        "daily_ma": 20,
        "signal_ma": 20,
        "atr_period": 14,
        "pullback_lookback": 8,
        "touch_atr": 0.6,
        "unit_volume": 1,
        "max_adds": 2,
        "add_min_atr": 1.0,
        "reduce_extend_atr": 2.5,
        "min_core_units": 1,
        "stop_atr": 2.0,
        "flatten_at_close": False,
    },
    "dual_donchian": {
        "trend_timeframe": "D",
        "entry_bars": 55,
        "exit_bars": 20,
        "htf_donchian": 55,
        "adx_period": 14,
        "adx_min": 22.0,
        "atr_period": 14,
        "atr_mult": 2.5,
        "flatten_at_close": False,
    },
    "dual_fractal": {
        "trend_timeframe": "D",
        "trend_mode": "ema",
        "trend_ema": 20,
        "htf_donchian": 55,
        "adx_period": 14,
        "adx_min": 22.0,
        "macd_fast": 12,
        "macd_slow": 26,
        "macd_signal": 9,
        "atr_period": 14,
        "atr_mult": 2.8,
        "flatten_at_close": False,
    },
    "swing_box": {
        "lookback": 40,
        "peak_look": 2,
        "min_gap": 5,
        "atr_period": 20,
        "height_atr": 1.2,
        "adx_period": 14,
        "adx_min": 20.0,
        "stop_atr": 0.5,
        "trail_atr": 2.0,
        "trail_start_h": 1.0,
        "vol_mult": 0.0,
        "flatten_at_close": False,
    },
    "rule_dsl": {
        # 规则文件相对 config/ 目录；换成自己的规则只改这里
        "file": "rules/dual_ma_equiv.yaml",
        "use_market_filter": False,
    },
    # 末日期权买方：权利金突破买入，权利金回撤止损，盈利目标止盈。
    "option_long": {
        "lookback": 20,
        "premium_stop_pct": 30.0,
        "reward_risk": 2.0,
        "min_premium": 0.0,
    },
    # 期货黑天鹅保护：权利金低位买入，持有到期或止损，不设止盈。
    "option_hedge": {
        "lookback": 30,
        "premium_stop_pct": 50.0,
        "entry_ratio": 1.0,
        "protect_pct": 100.0,
        "min_premium": 0.0,
    },
    # DualThrust：唐奇安不对称振幅突破（VnPy 经典策略）
    "dual_thrust": {
        "k_up": 0.5,
        "k_down": 0.5,
        "reference_bars": 48,
        "atr_period": 14,
        "atr_mult": 2.0,
    },
    # ATR-RSI：RSI 超买超卖反转 + ATR trailing（VnPy 经典反转策略）
    "atr_rsi": {
        "rsi_period": 14,
        "oversold": 20.0,
        "overbought": 80.0,
        "rsi_confirm": 2.0,
        "atr_period": 14,
        "atr_mult": 2.0,
    },
    # ── VnPy 复刻新引擎（60.21.10 起） ──
    # Turtle：Donchian 20/10 通道突破 + ATR 2× 固定入场止损（VnPy TurtleSignalStrategy 复刻）
    "turtle": {
        "entry_window": 20,
        "exit_window": 10,
        "atr_window": 20,
    },
    # Keltner：SMA 通道 + ATR 半宽 + 固定百分比 trailing（VnPy KingKeltnerStrategy 复刻）
    "keltner": {
        "kk_length": 11,
        "kk_dev": 1.6,
        "trailing_percent": 0.8,
    },
    # MultiTimeframe：大周期 SMA 定方向 + 小周期 RSI 阈值入场（VnPy MultiTimeframeStrategy 复刻）
    "multi_tf": {
        "fast_window": 5,
        "slow_window": 20,
        "rsi_window": 14,
        "rsi_signal": 20,
    },
    # MultiVote：RSI+CCI+SMA 三指标直接求和（VnPy MultiSignalStrategy 复刻）
    "multi_vote": {
        "rsi_window": 14,
        "rsi_level": 20,
        "cci_window": 30,
        "cci_level": 10,
        "fast_window": 5,
        "slow_window": 20,
    },
}


def section_defaults(section: str) -> dict[str, Any]:
    """取某个引擎小节的出厂缺省（副本，调用方可随意改）；没登记的返回空字典。"""
    return copy.deepcopy(ENGINE_SECTION_DEFAULTS.get(section) or {})


def section_default(section: str, key: str, fallback: Any) -> Any:
    """取某个引擎小节某一项的出厂缺省；没登记时用调用方给的兜底值。"""
    box = ENGINE_SECTION_DEFAULTS.get(section) or {}
    return box.get(key, fallback)
