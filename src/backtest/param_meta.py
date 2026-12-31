"""优化参数元数据：内置网格、参数中文名与取值说明。

参数表、优化器和界面都读这一份；参数表不再反向依赖优化器。
"""

from __future__ import annotations

import copy
from typing import Any


# 趋势跟随只搜进场看多长、止损放几倍波动。出场通道保持更短的默认，避免和进场通道拧在一起。
GRID_TREND_LIGHT: dict[str, list[Any]] = {
    "entry_bars": [24, 36, 48],
}

GRID_TREND: dict[str, list[Any]] = {
    "entry_bars": [24, 36, 48],
    "atr_mult": [1.5, 2.0, 2.5],
}

# SuperTrend 只搜 ATR 根数和通道倍数。
GRID_ST_LIGHT: dict[str, list[Any]] = {
    "multiplier": [2.5, 3.0, 3.5],
}

GRID_ST: dict[str, list[Any]] = {
    "atr_period": [7, 10, 14],
    "multiplier": [2.5, 3.0, 3.5],
}

# 双均线：常用短/长搭配。
GRID_DUAL_MA_LIGHT: dict[str, list[Any]] = {
    "short_period": [10, 20],
    "long_period": [60, 120],
}
GRID_DUAL_MA: dict[str, list[Any]] = {
    "short_period": [10, 20, 30],
    "long_period": [60, 80, 120],
    "reverse_on_cross": [True, False],
    "atr_stop_mult": [1.5, 2.0, 3.0],
}

# 均线波段网格。想试 EMA(21)/EMA(122) 这类任意根数，改 config/优化参数.xlsx 或配置文件即可，不必改代码。
GRID_MACD_SWING_LIGHT: dict[str, list[Any]] = {
    "timeframe": ["5"],
    "dir_ema_pair": ["60/120"],
    "sig_ema_triple": ["5/10/30", "5/10/20"],
    "stop_ema": [120],
    "side_ema": [120],
    "use_sar": [True],
    "max_entry_bias_atr": [2.5, 3.5],
    "bias_atr_period": [20],
}
GRID_MACD_SWING: dict[str, list[Any]] = {
    "timeframe": ["5", "15"],
    "dir_ema_pair": ["20/60", "60/120"],
    "sig_ema_triple": ["5/10/20", "5/10/30"],
    "stop_ema": [60, 120],
    "side_ema": [60, 120],
    "use_sar": [True, False],
    "max_entry_bias_atr": [2.0, 2.5, 3.5],
    "bias_atr_period": [20, 60, 120],
    "sar_af_step": [0.01, 0.02],
    "stop_mode": ["touch", "close"],
}

# 顺大逆小网格。方向和三线用出厂，主要搜「回踩多深才进」和「止损松紧」。
# 停损均线换根数时，分界线跟着走（side_ema 不填就等同 stop_ema）。
GRID_PULLBACK_LIGHT: dict[str, list[Any]] = {
    "dir_ema_pair": ["60/120"],
    "sig_ema_triple": ["5/10/30"],
    "pullback_touch_atr": [0.4, 0.6, 0.8],
    "stop_buffer_atr": [0.2, 0.3, 0.5],
}
GRID_PULLBACK: dict[str, list[Any]] = {
    "dir_ema_pair": ["20/60", "60/120"],
    "sig_ema_triple": ["5/10/20", "5/10/30"],
    "pullback_rule": ["opposite", "loose"],
    "stop_ema": [60, 120],
    "pullback_touch_atr": [0.4, 0.6, 0.8, 1.1],
    "stop_source": ["ema", "atr"],
    "stop_buffer_atr": [0.2, 0.3, 0.5],
    "stop_atr_mult": [0.8, 1.0, 1.5],
    "stop_mode": ["touch", "close"],
}

# 布林突破：轨道宽度和止损倍数。轨道周期只在常用档里比（20/26/30）。
GRID_BOLL_LIGHT: dict[str, list[Any]] = {
    "boll_window": [20, 30],
    "boll_dev": [2.0],
}
GRID_BOLL: dict[str, list[Any]] = {
    "boll_window": [20, 26, 30],
    "boll_dev": [1.8, 2.0, 2.5],
    "atr_stop_mult": [1.2, 1.5, 2.0],
}

# SAR 波段：只搜方向过滤的均线根数和加速步长，速度上限固定 0.2。
GRID_SAR_LIGHT: dict[str, list[Any]] = {
    "ma_filter": [20, 60],
}
GRID_SAR: dict[str, list[Any]] = {
    "ma_filter": [20, 40, 60],
    "af_step": [0.01, 0.02],
}

# 多因子 CTA：搜真正决定开仓的参数——阈值、信号周期、三类因子结构、日线方向均线、
# SAR 开关/翻转、分歧上限、行情闸门；不搜权重本身（容易过拟合）。
GRID_MULTI_LIGHT: dict[str, list[Any]] = {
    "threshold": [0.5, 0.6],
    "bias_ma": [60, 120],
    "use_sar": [True, False],
}
GRID_MULTI: dict[str, list[Any]] = {
    "threshold": [0.5, 0.6, 0.7],
    "timeframe": ["5", "15"],
    "ma_short": [10, 20],
    "ma_long": [40, 60],
    "channel": [20, 30],
    "bias_ma": [60, 120],
    "use_sar": [True, False],
    "disagree_max": [0.6, 0.7, 0.9],
    "atr_stop_mult": [1.5, 2.0, 2.5],
}
GRID_MULTI_FULL: dict[str, list[Any]] = {
    **GRID_MULTI,
    "ma_short": [5, 10, 20],
    "ma_long": [30, 40, 60],
    "channel": [20, 30, 55],
    "boll_window": [20, 26, 30],
    "boll_dev": [1.8, 2.0, 2.5],
    "atr_period": [10, 14, 20],
    "bias_ma": [30, 60, 90, 120],
    # 行情闸门：ADX 太平、ATR 分位太低时否决开仓；关掉后完全不拦。
    "cta_filter.enabled": [True, False],
    "cta_filter.adx_flat": [15, 20, 25],
    "cta_filter.atr_low_pct": [0.1, 0.2, 0.3],
}

# 日内实体：只搜少数结构旋钮，避免又变成影线细则过拟合。
# 精简 24 组；标准 2592 组；完整约 398 万组（都再被「最多试几组」抽样）。
# 通用止损另由 _with_generic_stop 接到所有策略上，见下方公共旋钮。
# eth_minutes / eth_minutes2 写回 daily_body（和配置页「第一/第二ETH窗口」同一处）。
# timeframe 写回 strategy.timeframe；优化拉 K 线时用网格里最细的一档，策略内部再收成信号周期。
GRID_BODY_LIGHT: dict[str, list[Any]] = {
    "eth_minutes": [15, 20, 30],
    "timeframe": ["5", "15"],
    # 止损触发方式：触及即止损 / 收盘价确认。用来比较两种止损的差距。
    "stop_mode": ["touch", "close"],
}

GRID_BODY: dict[str, list[Any]] = {
    "eth_minutes": [15, 20, 30],
    # 第二ETH窗口：0=只用第一窗口；30=从开盘起另算 30 分钟箱子，过点后丢掉第一窗口。
    "eth_minutes2": [0, 30],
    "timeframe": ["5", "15"],
    # 开仓截止钟点：过点就不追，日盘、夜盘各搜三档（都对齐 5/15 分钟的收盘）。
    # 注意 10:15～10:30 是上午休盘：截止 10:15 和 10:30 会拦住同一批 K 线，等于同一组，
    # 所以日盘用 09:45 / 10:15 / 10:45 三档，避开这段休息。
    "day_cutoff": ["09:45", "10:15", "10:45"],
    "night_cutoff": ["22:00", "22:15", "22:30"],
    # 公共交易时段：写回 schedule 小节（和配置页「交易时段」同一处）。
    "session_scope": ["all", "day", "night"],
    # 止损触发方式：触及即止损 / 收盘价确认（写回 strategy 根，全策略共用）。
    "stop_mode": ["touch", "close"],
}

# 完整：把配置页里适合搜的项目都放进来。组合很多，靠「最多试几组」随机抽样。
GRID_BODY_FULL: dict[str, list[Any]] = {
    **GRID_BODY,
    # 箱沿止损再让几跳。
    "stop_extra_ticks": [1, 2],
    # 开盘跳空超过几倍开盘前 ATR 不开（0=关闭）。
    "skip_gap_atr_mult": [0, 2.5],
    # 箱体总宽超过几倍开盘前 ATR 不开（0=关闭）。
    "max_box_atr_mult": [5.0, 8.0],
    # 急破超过几倍开盘前 ATR 不追（0=关闭）。
    "max_chase_atr_mult": [0, 1.0],
    # 等回抽时看哪条 EMA（0=关闭），以及有效打穿要几跳。
    "ema_period": [20, 60],
    "ema_buffer_ticks": [2, 4],
}

# 通用止损：任何策略都能叠加的一层止损（配置页「止损设置 → 通用止损」同一处）。
# 精简只比关/SAR；标准四种都试；完整再把通用止损自己的参数放进来。
GENERIC_STOP_KIND_LIGHT: list[Any] = ["off", "sar"]
GENERIC_STOP_KIND: list[Any] = ["off", "sar", "prior_extreme", "chandelier"]
GENERIC_STOP_PARAMS: dict[str, list[Any]] = {
    # 前高低 / 吊灯的回看根数。
    "generic_stop.lookback": [10, 20, 40],
    # SAR 加速步长。
    "generic_stop.sar_af_step": [0.01, 0.02],
    # 吊灯止损的 ATR 根数和倍数。
    "generic_stop.atr_period": [14, 20],
    "generic_stop.atr_mult": [2.0, 3.0],
}

# 未知引擎：不搜参数，避免误改别的策略小节。
GRID_FIXED: dict[str, list[Any]] = {}

# VnPy Turtle 复刻（trend_follow 重命名）：Donchian 通道入场/出场 + ATR 固定止损。
GRID_TURTLE_LIGHT: dict[str, list[Any]] = {
    "entry_window": [20, 30],
}
GRID_TURTLE: dict[str, list[Any]] = {
    "entry_window": [20, 30, 48],
    "atr_window": [14, 20],
}

# VnPy KingKeltner 复刻（supertrend 重命名）：EMA 通道 ± 倍数 ATR。
GRID_KELTNER_LIGHT: dict[str, list[Any]] = {
    "kk_length": [10, 20],
}
GRID_KELTNER: dict[str, list[Any]] = {
    "kk_length": [10, 14, 20],
    "kk_dev": [1.6, 2.0, 2.5],
}

# VnPy MultiTimeframe 复刻（swing_trend + dual_donchian 合并重命名）：大周期 SMA 定方向 + 小周期 RSI 阈值入场。
GRID_MULTI_TF_LIGHT: dict[str, list[Any]] = {
    "fast_window": [5, 10],
}
GRID_MULTI_TF: dict[str, list[Any]] = {
    "fast_window": [5, 10],
    "slow_window": [20, 30, 55],
    "rsi_window": [10, 14],
    "rsi_signal": [15, 20, 25],
}

# 长线趋势：主要搜仓位门槛。信号/止损周期跟配置页，优化网格不另搜。
GRID_SWING_LIGHT: dict[str, list[Any]] = {
    "daily_ma": [20, 40],
    "add_min_atr": [0.8, 1.2],
    "reduce_extend_atr": [2.0, 3.0],
}
GRID_SWING: dict[str, list[Any]] = {
    "daily_ma": [20, 40, 60],
    "add_min_atr": [0.8, 1.0, 1.5],
    "reduce_extend_atr": [2.0, 2.5, 3.5],
    "max_adds": [1, 2],
}
GRID_DUAL_DONCHIAN_LIGHT: dict[str, list[Any]] = {
    "entry_bars": [20, 55],
    "atr_mult": [2.0, 2.5],
}
GRID_DUAL_DONCHIAN: dict[str, list[Any]] = {
    "entry_bars": [20, 55],
    "exit_bars": [10, 20],
    "atr_mult": [2.0, 2.5, 3.0],
    "adx_min": [18.0, 22.0],
}
GRID_DUAL_FRACTAL_LIGHT: dict[str, list[Any]] = {
    "trend_ema": [20, 40],
    "atr_mult": [2.5, 2.8],
}
GRID_DUAL_FRACTAL: dict[str, list[Any]] = {
    "trend_ema": [20, 40],
    "atr_mult": [2.5, 2.8, 3.5],
    "adx_min": [18.0, 22.0],
    "trend_mode": ["ema", "donchian"],
}
GRID_SWING_BOX_LIGHT: dict[str, list[Any]] = {
    "lookback": [30, 40],
    "adx_min": [18, 22],
}
GRID_SWING_BOX: dict[str, list[Any]] = {
    "lookback": [30, 40, 60],
    "height_atr": [1.0, 1.2],
    "trail_atr": [2.0, 2.5],
    "adx_min": [18, 20],
}


def _with_generic_stop(
    grid: dict[str, list[Any]],
    kinds: list[Any],
    *,
    full: bool = False,
) -> dict[str, list[Any]]:
    """把通用止损接到任一策略的网格上。返回深拷贝，不改原常量。"""
    out = copy.deepcopy(grid)
    out["generic_stop.kind"] = list(kinds)
    if full:
        out.update(copy.deepcopy(GENERIC_STOP_PARAMS))
    return out


def _depth_grid(
    light: dict[str, list[Any]],
    standard: dict[str, list[Any]],
    full: dict[str, list[Any]] | None,
    depth: str,
) -> dict[str, list[Any]]:
    """按深度挑网格，再统一接上通用止损。没有单独完整网格时，完整 = 标准 + 通用止损参数。"""
    if depth == "精简":
        return _with_generic_stop(light, GENERIC_STOP_KIND_LIGHT)
    if depth == "完整":
        return _with_generic_stop(full or standard, GENERIC_STOP_KIND, full=True)
    return _with_generic_stop(standard, GENERIC_STOP_KIND)


# 参数中文说明（界面展示用）。只保留现有策略还会搜到的项。
PARAM_LABELS_CN: dict[str, str] = {
    "eth_minutes": "第一ETH窗口（分钟）",
    "entry_bars": "趋势进场看前几根",
    "exit_bars": "趋势出场看前几根",
    "atr_period": "ATR用几根K线",
    "atr_mult": "趋势止损用几倍波动",
    "multiplier": "SuperTrend通道倍数",
    "short_period": "双均线短根数",
    "long_period": "双均线长根数",
    "reverse_on_cross": "均线反向时是否反手",
    "reverse_on_flip": "SuperTrend翻向时是否反手",
    "atr_stop_mult": "止损用几倍波动",
    "boll_window": "布林轨道周期",
    "boll_dev": "布林标准差倍数",
    "ma_filter": "SAR方向过滤均线根数",
    "af_step": "SAR加速步长",
    "threshold": "多因子总分阈值",
    "ma_short": "多因子短均线根数",
    "ma_long": "多因子长均线根数",
    "channel": "多因子唐奇安通道根数",
    "use_sar": "启用SAR确认（红绿点）",
    "disagree_max": "多因子分歧上限",
    "bias_ma": "日线方向均线根数",
    "cta_filter.enabled": "行情过滤开关",
    "cta_filter.use_adx": "启用ADX",
    "cta_filter.use_atr": "启用波动",
    "cta_filter.use_disagree": "启用分歧",
    "cta_filter.adx_flat": "ADX 无趋势线",
    "cta_filter.atr_low_pct": "ATR 低波动分位",
    "cta_filter.atr_lookback": "波动回看根数",
    "cta_filter.adx_rising": "还要往上抬",
    "cta_filter.adx_rise_bars": "ADX 抬升判定根数",
    "cta_filter.adx_exempt": "强趋势可豁免",
    "cta_filter.adx_exempt_atr_floor": "豁免时的波动底线",
    "cta_filter.weak_score": "弱趋势分数门槛",
    "cta_filter.weak_size": "弱趋势仓位",
    "cta_filter.weak_votes": "弱趋势至少几票",
    "cta_filter.require_di_align": "开仓要求 DI 同向",
    "cta_filter.weak_mode": "弱趋势档处理",
    "chase_atr_mult": "追单距均线几倍ATR",
    "chase_size": "追单仓位比例",
    "chase_ma": "追单参考均线根数",
    "timeframe": "信号周期（分钟）",
    "day_cutoff": "日盘开仓截止时间",
    "night_cutoff": "夜盘开仓截止时间",
    "session_scope": "交易时段",
    "stop_mode": "止损触发方式",
    "daily_ma": "长线日线均线根数",
    "add_min_atr": "长线加仓最少浮盈（倍波动）",
    "reduce_extend_atr": "长线伸展减仓（倍波动）",
    "max_adds": "长线最多加仓次数",
    "vol_mult": "放量倍数",
    "lookback": "长线箱子回看根数",
    "height_atr": "箱子最矮几倍ATR",
    "adx_min": "ADX下限",
    "trend_ema": "趋势过滤均线根数",
    "trend_mode": "趋势过滤方式（ema/donchian）",
    "trail_atr": "长线跟踪ATR倍数",
    "trail_start_h": "几倍箱高才跟踪",
    # 日内实体配置页上的结构旋钮。
    "eth_minutes2": "第二ETH窗口（分钟，0=不用）",
    "stop_extra_ticks": "箱沿止损外扩跳数",
    "skip_gap_atr_mult": "跳空超过几倍ATR不开（0=关闭）",
    "max_box_atr_mult": "箱体超过几倍ATR不开（0=关闭）",
    "max_chase_atr_mult": "急破超过几倍ATR不追（0=关闭）",
    "ema_period": "等回抽参考的EMA根数",
    "ema_buffer_ticks": "EMA 有效打穿跳数",
    "be_atr_mult": "浮盈几倍ATR后保本",
    "stop_atr_mult": "止损ATR倍数",
    "no_open_before_close_min": "尾盘不开仓(分钟)",
    "swing_side_bars": "高低点左右各看几根",
    "cluster_width": "快线聚合差价（已不用）",
    "gap_align_atr_mult": "跳空超过几倍ATR只顺向（0=关闭）",
    "macd_timeframe": "MACD周期（分钟）",
    "macd_combo": "MACD参数（快/慢/平滑）",
    "use_dir_filter": "开仓：方向选择器",
    "use_sig_filter": "开仓：信号发生器",
    "use_bias_filter": "开仓：乖离率过滤",
    "pullback_rule": "逆小趋势判据",
    "pullback_touch_atr": "回踩离止损均线几倍ATR",
    "stop_source": "固定止损口径",
    "stop_buffer_atr": "均线止损外扩（倍ATR）",
    "exit_on_dir": "逻辑止损：方向选择器",
    "exit_on_sig": "逻辑止损：信号发生器",
    "exit_on_sar": "逻辑止损：SAR确认",
    "dir_ema_pair": "方向选择器（单线/双线）",
    "sig_ema_triple": "信号发生器（3根）",
    "stop_ema": "止损均线",
    "side_ema": "多空分界线",
    "sar_af_start": "SAR起始加速",
    "sar_af_step": "SAR加速步长",
    "sar_af_max": "SAR加速上限",
    "max_entry_bias_atr": "乖离率上限(×ATR)",
    "use_slope_filter": "开仓：斜率门",
    "slope_ema": "斜率均线(0=跟止损)",
    "slope_min_deg": "最小倾角(°)",
    "slope_min_t": "斜率t值门槛",
    "slope_lookback": "倾角回看根数",
    "slope_method": "斜率算法",
    "slope_adaptive": "自适应倾角阈值",
    "slope_adaptive_quantile": "自适应分位",
    "slope_adaptive_window": "自适应回看根数",
    "slope_adaptive_daily": "按交易日冻结阈值",
    "slope_exit": "倾角不足平仓",
    "bias_atr_period": "乖离率ATR根数",
    "bias_mode": "乖离率阈值口径",
    "bias_quantile": "乖离率分位",
    "bias_quantile_window": "乖离率分位回看根数",
    # ADX 趋势过滤
    "use_adx_filter": "开仓：ADX趋势过滤",
    "adx_timeframe": "ADX的K线周期",
    "adx_period": "ADX周期",
    "adx_mode": "ADX口径",
    "adx_flat": "震荡阈值",
    "slow_trend_release": "慢跌放行",
    "slow_trend_bars": "慢跌连续根数",
    "adx_trend": "趋势阈值",
    "adx_threshold_mode": "ADX阈值口径",
    "adx_quantile_window": "ADX分位回看",
    "use_ema_spread_filter": "EMA缠绕过滤",
    "max_bars_from_cross": "离交叉最远根数",
    "use_ema_divergence_filter": "开仓：三线发散",
    "divergence_mode": "发散判据",
    "divergence_lookback": "发散回看根数",
    "divergence_min_slope": "最小扩张斜率（ATR/根）",
    "divergence_min_t": "斜率t值下限",
    "divergence_min_r2": "斜率拟合R²下限",
    "ema_spread_atr_mult": "信号均线缠绕阈值（ATR倍）",
    "use_dir_gap_filter": "方向均线缠绕过滤",
    "dir_gap_min_pct": "方向均线缠绕阈值（%）",
    "price_stop": "固定止损取线",
    "stop_style": "止损方式",
    "logical_exit_boundary": "逻辑止损含分界线",
    "flatten_at_close": "收盘清仓",
    "direction": "方向选择器",
    # VnPy Turtle 复刻（trend_follow 重命名）
    "entry_window": "Donchian 通道入场根数",
    "exit_window": "Donchian 通道出场根数",
    "atr_window": "ATR 计算根数",
    # VnPy KingKeltner 复刻（supertrend 重命名）
    "kk_length": "Keltner 通道均线周期",
    "kk_dev": "Keltner 通道倍数",
    "trailing_percent": "Trailing 百分比",
    # VnPy MultiTimeframe 复刻（swing_trend 重命名）
    "fast_window": "大周期快线根数",
    "slow_window": "大周期慢线根数",
    "rsi_window": "小周期 RSI 根数",
    "rsi_signal": "RSI 入场阈值",
    # 通用止损（全策略公共设置，写回 strategy.generic_stop）。
    "generic_stop.kind": "通用止损类型",
    "generic_stop.lookback": "通用止损回看根数",
    "generic_stop.sar_af_step": "SAR 加速步长",
    "generic_stop.atr_period": "通用止损 ATR 根数",
    "generic_stop.atr_mult": "通用止损 ATR 倍数",
}


def default_grid_for_engine(engine: str, depth: str = "标准") -> dict[str, list[Any]]:
    """
    代码内置的默认网格（优化参数表缺行时回退用）。

    depth:
        精简 = 少参数、跑得快
        标准 = 含 Pinbar 定义等（推荐）
        完整 = 参数更全，组合更多，靠随机抽样控制次数

    60.21.10 起旧引擎名 alias 到 VnPy 复刻新引擎：
      trend_follow → turtle, supertrend → keltner, swing_trend → multi_tf,
      dual_donchian → multi_tf, st → keltner
    旧名传入也返回对应新引擎的网格，避免搜了参数但策略读不到。
    """
    from src.strategy.factory import ENGINE_ALIASES

    e = (engine or "daily_body").lower()
    d = (depth or "标准").strip()
    # 先 alias 到新引擎名
    canonical = ENGINE_ALIASES.get(e, e)
    if canonical != e:
        e = canonical

    if e == "turtle":
        return _depth_grid(GRID_TURTLE_LIGHT, GRID_TURTLE, None, d)
    if e == "keltner":
        return _depth_grid(GRID_KELTNER_LIGHT, GRID_KELTNER, None, d)
    if e == "multi_tf":
        return _depth_grid(GRID_MULTI_TF_LIGHT, GRID_MULTI_TF, None, d)
    # 旧名 trend_follow/supertrend/swing_trend/dual_donchian/st 已在上面 alias 到新名
    # 保留以下旧分支作为兜底（factory alias 表可能漏项）
    if e == "trend_follow":
        return _depth_grid(GRID_TREND_LIGHT, GRID_TREND, None, d)
    if e in ("supertrend", "st"):
        return _depth_grid(GRID_ST_LIGHT, GRID_ST, None, d)
    if e in ("dual_ma", "ma_cross"):
        return _depth_grid(GRID_DUAL_MA_LIGHT, GRID_DUAL_MA, None, d)
    if e in ("ema_swing", "macd_swing"):
        return _depth_grid(GRID_MACD_SWING_LIGHT, GRID_MACD_SWING, None, d)
    if e == "pullback_trend":
        return _depth_grid(GRID_PULLBACK_LIGHT, GRID_PULLBACK, None, d)
    if e in ("bollinger", "boll"):
        return _depth_grid(GRID_BOLL_LIGHT, GRID_BOLL, None, d)
    if e in ("sar_trend", "parabolic_sar"):
        return _depth_grid(GRID_SAR_LIGHT, GRID_SAR, None, d)
    if e in ("multi_factor", "cta"):
        # 多因子先用自身开仓 + ATR 止损做组合；通用止损是可选的第二层，不掺进来。
        grid = _depth_grid(GRID_MULTI_LIGHT, GRID_MULTI, GRID_MULTI_FULL, d)
        return {k: v for k, v in grid.items() if not k.startswith("generic_stop")}
    if e == "daily_body":
        return _depth_grid(GRID_BODY_LIGHT, GRID_BODY, GRID_BODY_FULL, d)
    if e == "swing_trend":
        return _depth_grid(GRID_SWING_LIGHT, GRID_SWING, None, d)
    if e == "swing_box":
        return _depth_grid(GRID_SWING_BOX_LIGHT, GRID_SWING_BOX, None, d)
    if e == "dual_donchian":
        return _depth_grid(GRID_DUAL_DONCHIAN_LIGHT, GRID_DUAL_DONCHIAN, None, d)
    if e == "dual_fractal":
        return _depth_grid(GRID_DUAL_FRACTAL_LIGHT, GRID_DUAL_FRACTAL, None, d)
    # 未知引擎：不搜参数，避免误改别的策略小节
    return copy.deepcopy(GRID_FIXED)


PARAM_VALUE_LABELS_CN: dict[str, dict[str, str]] = {
    "stop_mode": {"touch": "触及即止损", "close": "收盘价确认"},
    "cta_filter.weak_mode": {"scale": "降仓并抬分", "block": "不开新仓"},
    "session_scope": {
        "all": "全时段",
        "day": "只做日盘",
        "night": "只做夜盘",
        "linked": "夜日连续（跳空小）",
    },
    "generic_stop.kind": {
        "off": "关闭",
        "sar": "SAR 移动止损",
        "prior_extreme": "前高低点",
        "chandelier": "ATR 吊灯",
    },
    "macd_timeframe": {"1": "1分钟", "5": "5分钟"},
    "macd_combo": {
        "12/26/9": "12 / 26 / 9（常用）",
        "5/34/5": "5 / 34 / 5",
        "8/17/9": "8 / 17 / 9",
        "6/13/5": "6 / 13 / 5",
    },
    "dir_ema_pair": {
        "120": "单线 EMA120（线上多/线下空）",
        "5/20": "EMA5 / EMA20",
        "20/60": "EMA20 / EMA60",
        "60/120": "EMA60 / EMA120",
    },
    "direction": {
        "eth_trend": "观察结束顺大方向",
        "day_cluster": "观察结束看昨日密集区",
        "opening_box": "开盘箱体突破",
        "macd_cycle": "MACD一轮循环",
    },
    "flatten_at_close": {"true": "当天清仓", "false": "可拿到隔夜"},
    "use_sar": {"true": "SAR红绿点确认", "false": "不用SAR"},
    "stop_style": {"fixed": "固定止损", "trail": "移动止损"},
    "price_stop": {"atr": "ATR", "sar": "SAR"},
    "stop_source": {"ema": "止损均线（让一点）", "atr": "进场价±倍数ATR", "sar": "进场SAR"},
    "pullback_rule": {"opposite": "三线反向排列", "loose": "只要不再顺势排列"},
    "divergence_mode": {
        "delta": "整体宽度一阶差分",
        "segments": "两段都要扩张",
        "slope": "整体斜率+显著性",
        "slope_segments": "两段斜率+显著性",
    },
    "bias_mode": {"fixed": "固定阈值", "quantile": "分位自适应"},
    "adx_mode": {"wilder": "Wilder (TA-Lib)", "tdx": "同花顺/通达信"},
    "adx_threshold_mode": {"fixed": "固定数值", "percentile": "滚动分位"},
}

# 参数右侧的简短说明。只写一两句，太长会占满整行；能从控件本身看出来的不写。
PARAM_HINTS_CN: dict[str, str] = {
    "stop_ema": "算乖离率用；止损取线=SAR 时兜底",
    "use_sar": "做多要红点，做空要绿点",
    "sar_af_step": "每创新高/新低就加一点",
    "sar_af_max": "加速因子封顶",
    "price_stop": "ATR=开仓价±倍数×ATR；SAR=开仓SAR；移动止损也按这条线逐根重算",
    "stop_atr_mult": "止损取线=ATR 时用，0.2~10",
    "pullback_touch_atr": "越小越贴着止损均线进，止损更近；0=不限深度",
    "stop_buffer_atr": "均线外侧再让这么多倍 ATR，防插针",
    "stop_source": "ema=止损均线外扩；atr=进场价±倍数；sar=进场那根 SAR",
    "pullback_rule": "opposite 要三线完全反向；loose 只要不再顺势排列",
    "max_entry_bias_atr": "离止损均线超过这么多倍 ATR 就不追；0=关",
    "bias_atr_period": "算乖离率用几根 ATR；ATR 止损取线也共用这个根数",
    "bias_mode": "固定倍数=用「乖离率上限」；分位自适应=用最近窗口 |乖离| 的历史分位",
    "bias_quantile": "阈值口径=分位时用，0.9 表示 90 分位",
    "bias_quantile_window": "按信号周期K线算，默认 500 根",
    "no_open_before_close_min": "收盘前这么多分钟不开新仓；0=关，午休不算",
    "logical_exit_boundary": "收盘跌破/站上分界线就平",
    "use_dir_filter": "开仓要方向均线同向",
    "use_sig_filter": "开仓要信号三线按方向排列",
    "use_bias_filter": "开仓要过乖离率上限",
    "use_slope_filter": "开仓要均线倾角够陡（旧版斜率门）",
    "slope_ema": "看哪根均线的倾角；0=跟止损均线",
    "slope_min_deg": "长/空要求倾角至少这么陡；0=关",
    "slope_min_t": "斜率 t 值低于这个数当震荡；0=关",
    "slope_lookback": "量倾角用最近多少根均线",
    "slope_method": "reg=线性回归（默认）；diff=首尾两点",
    "slope_adaptive": "阈值改成过去窗口 |倾角| 的分位（需「最小倾角」>0）",
    "slope_adaptive_quantile": "自适应阈值取多少分位",
    "slope_adaptive_window": "算自适应分位回看多少根",
    "slope_adaptive_daily": "冻结的是自适应倾角阈值：当天第一根算出的阈值用一整天，次日重算；需先开自适应",
    "slope_exit": "倾角不够也平掉已有仓（出厂只拦开仓）",
    "exit_on_dir": "方向均线反向交叉就平",
    "exit_on_sig": "信号三线排列破坏就平",
    "exit_on_sar": "SAR 翻向就平",
    "use_adx_filter": "ADX<震荡阈值=无趋势（震荡），不开新仓；关=完全不看 ADX",
    "adx_timeframe": "算 ADX 用哪档 K 线。跟信号周期=和开仓 K 线一样；改成日线只影响拦不拦，不改开仓和止损",
    "adx_period": "ADX 计算周期，经典 14",
    "adx_mode": "Wilder=国际通用 TA-Lib 口径；tdx=同花顺/通达信",
    "cta_filter.use_adx": "关了就不看 ADX，弱趋势降仓也一起停",
    "cta_filter.use_atr": "关了就不因波动缩在最低一截而拦开仓",
    "cta_filter.use_disagree": "关了就不因几个因子互相打架而拦开仓",
    "cta_filter.adx_rising": "开了以后，ADX 还要高于前几根才放行",
    "cta_filter.atr_lookback": "跟最近多少根比，看波动是不是缩在最低一截",
    "cta_filter.adx_exempt": "ADX 高于这个数时，不再因波动太低而拦；0=不豁免",
    "cta_filter.adx_exempt_atr_floor": "豁免时仍要高于这个波动分位；0=不设底线",
    "cta_filter.weak_score": "ADX 落在无趋势和强趋势之间时，总分要达到这个数",
    "cta_filter.weak_size": "弱趋势时仓位打成这个成数，0.5 就是一半",
    "cta_filter.weak_votes": "弱趋势时至少要这么多票；0=不看票数",
    "adx_flat": "ADX<此值判定为震荡，不开新仓；经典 20",
    "slow_trend_release": "ADX 不到门槛时，方向和信号排列连续站稳且 DI 同向仍可开。默认关",
    "slow_trend_bars": "慢跌放行要求连续站稳的根数，出厂 8",
    "adx_trend": "ADX≥此值判定为强趋势（预留）",
    "adx_threshold_mode": "fixed=直接用数值；percentile=当滚动分位（10~90）",
    "adx_quantile_window": "percentile 模式下的回看窗口，默认 500 根",
    "use_ema_spread_filter": "三根信号 EMA 挤在一起（缠绕）时不开新仓；单独开几乎无效果，建议搭配 ADX 使用",
    "max_bars_from_cross": "距信号三线交叉的根数上限，交叉那根算 0；超过就不再追这一段，等下一次交叉。0=不限",
    "use_ema_divergence_filter": "开仓即时三线宽度确认在扩张才开；收敛或持平放弃本次信号。已在策略腿「信号过滤器 · 三线发散」里设，默认关",
    "divergence_mode": "根据信号均线是否发散拦截开仓信号",
    "divergence_lookback": "回归看最近多少根宽度；越大越稳、反应越慢。2 ~ 60，默认 5",
    "divergence_min_slope": "宽度每根至少扩大多少倍 ATR 才算发散；0~1，默认 0.02。填 0 取消这一条",
    "divergence_min_t": "回归斜率的 t 值下限，衡量这段扩张有多稳；默认 1.5。填 0 取消这一条",
    "divergence_min_r2": "回归拟合度下限，太低说明宽度上下乱跳不像稳定扩张；默认 0.3。填 0 取消这一条",
    "ema_spread_atr_mult": "spread < 此值 × ATR 判定为缠绕；0.25 ~ 1.5，默认 0.5",
    "use_dir_gap_filter": "启用 EMA60/120 大级别均线收敛（缠绕）时不开新仓；默认开",
    "dir_gap_min_pct": "EMA60/120 差距 < 此百分比判定缠绕；黑色系 0.1~0.2，农产品 0.05~0.1，默认 0.1",
    "stop_style": "固定=开仓后不动；移动=每根按下面选的 ATR/SAR 线重算（对照口径）",
    "flatten_at_close": "策略内收盘离场；实盘清仓时刻看组合设置",
    "flatten_times": "实盘以品种表里的清仓时刻为准",
}
