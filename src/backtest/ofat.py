"""
控制变量对照（OFAT / 单因素实验）

功能：在历史回测同一条实盘链路下，一次只改一个条件、其余全部固定，
      连跑多轮，对比完整回测指标，并给出该因素下更优取值与原因摘要。
原理：基线 = 当前回测页配置（含腿参数）；每个因素按离散档位各跑一遍
      run_backtest / run_backtest_rollover；不做网格交叉，避免和「交叉测试」混淆。
"""

from __future__ import annotations

import copy
import json
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Sequence

from loguru import logger

# 进度回调：(已完成轮次, 总轮次, 当前说明)
ProgressFn = Callable[[int, int, str], None]

# 防爆炸：一次最多勾几个因素、每个因素最多几个离散档
MAX_OFAT_FACTORS = 6
MAX_OFAT_LEVELS = 7


@dataclass(frozen=True)
class OfatFactor:
    """一个可对照的变量：一次实验只动它。"""

    id: str
    label: str
    group: str
    # 写入路径：相对 cfg 根，例如 ("strategy","ema_swing","use_slope_filter")
    path: tuple[str, ...]
    levels: tuple[Any, ...]
    kind: str = "enum"  # bool / enum / number
    note: str = ""


def level_slot_texts(
    levels: Sequence[Any], *, slots: int = MAX_OFAT_LEVELS
) -> list[str]:
    """把默认档位拆成固定栏位文字列表（不足补空串），供逐格输入框预填。"""
    parts: list[str] = []
    for item in list(levels)[:slots]:
        parts.append(_format_level_token(item))
    while len(parts) < slots:
        parts.append("")
    return parts


def format_levels_slots(
    levels: Sequence[Any], *, slots: int = MAX_OFAT_LEVELS
) -> str:
    """
    把档位排成固定栏位字符串（兼容旧界面/测试）。
    原理：始终输出 slots 段、用英文逗号隔开；不足的栏位留空。
    例：(0.0, 2.5, 3.5, 5.0) → "0, 2.5, 3.5, 5, , , "
    """
    return ", ".join(level_slot_texts(levels, slots=slots))


def _format_level_token(value: Any) -> str:
    """单个档位写成可再解析的短文本。"""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        # :g 去掉多余 0，仍保留小数（2.5 → 2.5，3.0 → 3）
        return f"{value:g}"
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return str(value)


def parse_level_token(token: str, kind: str) -> Any:
    """
    把一栏文字转成该因素类型的取值。
    数字用 float（支持一位及以上小数）；开关认 true/false/0/1/开/关。
    """
    text = str(token).strip()
    if not text:
        raise ValueError("档位不能为空")
    if kind == "bool":
        low = text.lower()
        if low in {"1", "true", "yes", "on", "开", "是"}:
            return True
        if low in {"0", "false", "no", "off", "关", "否"}:
            return False
        raise ValueError(f"开关档位只能填 true/false（或 1/0、开/关），收到「{text}」")
    if kind == "number":
        try:
            return float(text.replace("％", "").replace("%", ""))
        except ValueError as exc:
            raise ValueError(f"数字档位要写成小数，例如 2.5，收到「{text}」") from exc
    # enum / 字符串：原样保留（周期 "15"、止损 "trail" 等）
    return text


def parse_levels_slots(
    slots: Sequence[str], kind: str, *, max_levels: int = MAX_OFAT_LEVELS
) -> list[Any]:
    """
    解析逐格填写的档位。
    空格跳过；最多 max_levels 个有效值；去重但保序。
    """
    values: list[Any] = []
    for raw in slots:
        slot = str(raw or "").strip()
        if not slot:
            continue
        values.append(parse_level_token(slot, kind))
        if len(values) > max_levels:
            raise ValueError(f"每个因素最多 {max_levels} 个档位")
    if not values:
        raise ValueError("请至少填一个档位（不要全空）")
    uniq: list[Any] = []
    for item in values:
        if any(_values_equal(item, old) for old in uniq):
            continue
        uniq.append(item)
    return uniq


def parse_levels_text(text: str, kind: str, *, max_levels: int = MAX_OFAT_LEVELS) -> list[Any]:
    """
    解析逗号分隔的档位文字（兼容旧输入）。
    例："0, 2.5, 3, 4, 5, , ," → [0.0, 2.5, 3.0, 4.0, 5.0]
    """
    raw = str(text or "").strip()
    if not raw:
        raise ValueError("请至少填一个档位")
    normalized = raw.replace("，", ",").replace("、", ",")
    slots = [p.strip() for p in normalized.split(",")]
    return parse_levels_slots(slots, kind, max_levels=max_levels)


# 对照清单的分组。同一组的开关和数字排在一起，界面在组与组之间画分割线。
# 没点名的策略参数仍归「策略参数」，避免打散以后认不出。
_SECTION_ORDER: tuple[str, ...] = (
    "周期",
    "方向",
    "信号",
    "SAR",
    "乖离",
    "斜率",
    "方向缠绕",
    "信号缠绕",
    "ADX",
    "DI",
    "量能",
    "止损",
    "开仓",
    "收盘",
    "成交",
    "交易",
    "风控",
    "策略参数",
    "过滤器",
)

_SECTION_BY_LEAF: dict[str, str] = {
    "timeframe": "周期",
    "trail_timeframe": "周期",
    "dir_ema_pair": "方向",
    "use_dir_filter": "方向",
    "exit_on_dir": "方向",
    "side_ema": "方向",
    "logical_exit_boundary": "方向",
    "sig_ema_triple": "信号",
    "use_sig_filter": "信号",
    "exit_on_sig": "信号",
    "use_sar": "SAR",
    "sar_af_start": "SAR",
    "sar_af_step": "SAR",
    "sar_af_max": "SAR",
    "exit_on_sar": "SAR",
    "use_bias_filter": "乖离",
    "max_entry_bias_atr": "乖离",
    "bias_atr_period": "乖离",
    "bias_mode": "乖离",
    "bias_quantile": "乖离",
    "bias_quantile_window": "乖离",
    "use_slope_filter": "斜率",
    "slope_min_deg": "斜率",
    "slope_ema": "斜率",
    "slope_lookback": "斜率",
    "slope_exit": "斜率",
    "slope_min_t": "斜率",
    "slope_method": "斜率",
    "slope_adaptive": "斜率",
    "slope_adaptive_quantile": "斜率",
    "slope_adaptive_window": "斜率",
    "slope_adaptive_daily": "斜率",
    "use_dir_gap_filter": "方向缠绕",
    "dir_gap_min_pct": "方向缠绕",
    "dir_gap_fast": "方向缠绕",
    "dir_gap_slow": "方向缠绕",
    "use_ema_spread_filter": "信号缠绕",
    "ema_spread_atr_mult": "信号缠绕",
    "use_adx_filter": "ADX",
    "adx_flat": "ADX",
    "adx_period": "ADX",
    "slow_trend_release": "ADX",
    "slow_trend_bars": "ADX",
    "adx_mode": "ADX",
    "adx_trend": "ADX",
    "adx_threshold_mode": "ADX",
    "adx_quantile_window": "ADX",
    "adx_timeframe": "ADX",
    "stop_style": "止损",
    "price_stop": "止损",
    "stop_atr_mult": "止损",
    "stop_ema": "止损",
    "stop_mode": "止损",
    "entry_mode": "开仓",
    "flatten_at_close": "收盘",
    "no_open_before_close_min": "收盘",
    "close_guard_min": "收盘",
    "slippage_ticks": "成交",
}

_SECTION_BY_PREFIX: tuple[tuple[str, str], ...] = (
    ("flt_close_guard", "收盘"),
    ("flt_sar_", "SAR"),
    ("flt_bias_", "乖离"),
    ("flt_slope_", "斜率"),
    ("flt_adx_", "ADX"),
    ("flt_spread_", "信号缠绕"),
    ("flt_dir_gap_", "方向缠绕"),
    ("flt_di_", "DI"),
    ("flt_volume_", "量能"),
)


def ofat_section(factor: OfatFactor) -> str:
    """这一行该跟哪一组放在一起。开关和它的数字用同一个组名。"""
    for prefix, name in _SECTION_BY_PREFIX:
        if factor.id.startswith(prefix):
            return name
    leaf = factor.path[-1] if factor.path else ""
    named = _SECTION_BY_LEAF.get(str(leaf))
    if named:
        return named
    if factor.group in {"风控", "交易", "成交", "止损", "周期", "策略参数"}:
        return factor.group
    return factor.group or "其他"


def section_rank(name: str) -> int:
    """分组在清单里的先后。没点名的组排在最后。"""
    try:
        return _SECTION_ORDER.index(name)
    except ValueError:
        return len(_SECTION_ORDER)


def arrange_factors(items: Sequence[OfatFactor]) -> list[OfatFactor]:
    """按分组排好，组内保持原来的先后。不删任何一项。"""
    rank = {name: index for index, name in enumerate(_SECTION_ORDER)}
    indexed = list(enumerate(items))
    indexed.sort(key=lambda pair: (rank.get(ofat_section(pair[1]), len(rank)), pair[0]))
    return [factor for _, factor in indexed]


def factor_with_levels(factor: OfatFactor, levels: Sequence[Any]) -> OfatFactor:
    """复制因素并换成自定义档位（仍受上限约束）。"""
    lv = tuple(levels)
    if not lv:
        raise ValueError(f"「{factor.label}」至少要有一个档位")
    if len(lv) > MAX_OFAT_LEVELS:
        raise ValueError(f"「{factor.label}」最多 {MAX_OFAT_LEVELS} 个档位")
    return replace(factor, levels=lv)


# 均线波段常用开关与阈值（离散档，便于 OFAT；不是穷举优化）
EMA_SWING_FACTORS: tuple[OfatFactor, ...] = (
    OfatFactor(
        "use_slope_filter",
        "斜率门开关",
        "过滤器",
        ("strategy", "ema_swing", "use_slope_filter"),
        (False, True),
        "bool",
        "倾角不够当震荡不开",
    ),
    OfatFactor(
        "slope_min_deg",
        "斜率最小倾角°",
        "过滤器",
        ("strategy", "ema_swing", "slope_min_deg"),
        (3.0, 5.0, 8.0),
        "number",
        "仅当斜率门打开时有意义",
    ),
    OfatFactor(
        "use_dir_gap_filter",
        "方向均线缠绕开关",
        "过滤器",
        ("strategy", "ema_swing", "use_dir_gap_filter"),
        (False, True),
        "bool",
        "EMA60/120 贴太近不开（不是三线缠绕）",
    ),
    OfatFactor(
        "dir_gap_min_pct",
        "方向缠绕最小差距%",
        "过滤器",
        ("strategy", "ema_swing", "dir_gap_min_pct"),
        (0.05, 0.10, 0.20),
        "number",
        "仅当方向缠绕打开时有意义",
    ),
    OfatFactor(
        "use_sar",
        "SAR 确认开关",
        "开仓条件",
        ("strategy", "ema_swing", "use_sar"),
        (False, True),
        "bool",
    ),
    OfatFactor(
        "use_bias_filter",
        "乖离过滤开关",
        "过滤器",
        ("strategy", "ema_swing", "use_bias_filter"),
        (False, True),
        "bool",
        "离止损均线太远不追",
    ),
    OfatFactor(
        "max_entry_bias_atr",
        "乖离上限×ATR",
        "过滤器",
        ("strategy", "ema_swing", "max_entry_bias_atr"),
        (0.0, 2.5, 3.5, 5.0),
        "number",
        "0=等价关闭乖离距离限制",
    ),
    OfatFactor(
        "use_adx_filter",
        "ADX 过滤开关",
        "过滤器",
        ("strategy", "ema_swing", "use_adx_filter"),
        (False, True),
        "bool",
    ),
    OfatFactor(
        "adx_flat",
        "ADX 震荡阈值",
        "过滤器",
        ("strategy", "ema_swing", "adx_flat"),
        (20.0, 25.0, 30.0),
        "number",
    ),
    OfatFactor(
        "use_ema_spread_filter",
        "信号三线缠绕开关",
        "过滤器",
        ("strategy", "ema_swing", "use_ema_spread_filter"),
        (False, True),
        "bool",
        "5/10/20 挤一起不开",
    ),
    OfatFactor(
        "sig_ema_triple",
        "信号三线组合",
        "开仓条件",
        ("strategy", "ema_swing", "sig_ema_triple"),
        ("5/10/20", "5/10/30"),
        "enum",
    ),
    OfatFactor(
        "stop_style",
        "止损风格",
        "止损",
        ("strategy", "ema_swing", "stop_style"),
        ("fixed", "trail"),
        "enum",
        "fixed=开仓快照；trail=移动均线",
    ),
    OfatFactor(
        "price_stop",
        "价格止损口径",
        "止损",
        ("strategy", "ema_swing", "price_stop"),
        ("atr", "sar"),
        "enum",
    ),
    OfatFactor(
        "stop_atr_mult",
        "止损 ATR 倍数",
        "止损",
        ("strategy", "ema_swing", "stop_atr_mult"),
        (2.0, 2.5, 3.0),
        "number",
    ),
    OfatFactor(
        "exit_on_sig",
        "三线破坏就平仓",
        "止损",
        ("strategy", "ema_swing", "exit_on_sig"),
        (False, True),
        "bool",
    ),
    OfatFactor(
        "flatten_at_close",
        "收盘清仓",
        "风控",
        ("strategy", "flatten_at_close"),
        (False, True),
        "bool",
        "到点强平；打开后很难真正隔夜",
    ),
    OfatFactor(
        "no_open_before_close_min",
        "尾盘不开仓分钟",
        "风控",
        ("strategy", "ema_swing", "no_open_before_close_min"),
        (0, 15, 30),
        "number",
        "0=关闭尾盘限制",
    ),
    OfatFactor(
        "timeframe",
        "信号周期",
        "周期",
        ("strategy", "timeframe"),
        ("5", "15", "30"),
        "enum",
        "会同时改止损周期为同一档",
    ),
    OfatFactor(
        "slippage_ticks",
        "滑点跳数",
        "成交",
        ("backtest", "slippage_ticks"),
        (0.0, 1.0, 2.0),
        "number",
        "只改成交成本，不改开平信号",
    ),
)


# 交易 / 回测通用（各引擎都可对照；与均线波段目录去重后合并）
COMMON_TRADE_FACTORS: tuple[OfatFactor, ...] = (
    OfatFactor(
        "flatten_at_close",
        "收盘清仓",
        "交易",
        ("strategy", "flatten_at_close"),
        (False, True),
        "bool",
        "到点强平；打开后很难真正隔夜",
    ),
    OfatFactor(
        "timeframe",
        "信号周期",
        "交易",
        ("strategy", "timeframe"),
        ("5", "15", "30"),
        "enum",
        "会同时改止损周期为同一档",
    ),
    OfatFactor(
        "trail_timeframe",
        "止损周期(分)",
        "交易",
        ("strategy", "trail_timeframe"),
        ("5", "15", "30"),
        "enum",
        "只改止损/跟踪用的周期",
    ),
    OfatFactor(
        "stop_mode",
        "止损触发方式",
        "交易",
        ("strategy", "stop_mode"),
        ("touch", "close"),
        "enum",
        "touch=影线碰到就平；close=收盘确认",
    ),
    OfatFactor(
        "entry_mode",
        "开仓触发方式",
        "交易",
        ("strategy", "entry_mode"),
        ("close", "trigger"),
        "enum",
        "close=收盘确认；trigger=盘中碰到触发价",
    ),
    OfatFactor(
        "slippage_ticks",
        "滑点跳数",
        "交易",
        ("backtest", "slippage_ticks"),
        (0.0, 1.0, 2.0),
        "number",
        "只改成交成本，不改开平信号",
    ),
)


# 资金 / 风控白名单（回测算仓与闸门能读到的键）
RISK_FACTORS: tuple[OfatFactor, ...] = (
    OfatFactor(
        "risk_per_trade_pct",
        "单笔风险%",
        "风控",
        ("risk", "risk_per_trade_pct"),
        (0.5, 1.0, 2.0),
        "number",
        "固定风险口径；与凯利取更小值",
    ),
    OfatFactor(
        "margin_usage_pct",
        "保证金占用%",
        "风控",
        ("risk", "margin_usage_pct"),
        (50.0, 80.0, 100.0),
        "number",
        "权益里最多拿出多少交保证金；0=按全部权益估",
    ),
    OfatFactor(
        "max_daily_loss",
        "日亏损限额(元)",
        "风控",
        ("risk", "leg", "default", "max_daily_loss"),
        (0.0, 1000.0, 3000.0, 5000.0),
        "number",
        "0=关闭日亏熔断",
    ),
    OfatFactor(
        "min_order_interval_sec",
        "开仓间隔(秒)",
        "风控",
        ("risk", "leg", "default", "min_order_interval_sec"),
        (0, 60, 300),
        "number",
        "0=不限制开仓间隔",
    ),
    OfatFactor(
        "kelly_enabled",
        "启用凯利公式",
        "风控",
        ("risk", "kelly", "enabled"),
        (False, True),
        "bool",
    ),
    OfatFactor(
        "kelly_max_f_pct",
        "凯利每笔最多%",
        "风控",
        ("risk", "kelly", "max_f_pct"),
        (0.5, 1.0, 2.0),
        "number",
        "与单笔风险取更小，不能突破固定风险",
    ),
    OfatFactor(
        "kelly_fraction",
        "凯利占用比例",
        "风控",
        ("risk", "kelly", "fraction"),
        (0.25, 0.5, 1.0),
        "number",
        "0.25=四分之一凯利（推荐）",
    ),
)


# 均线波段（含旧名 macd_swing）的对照。空引擎名沿用原来的均线清单。
_EMA_ENGINES = {"", "ema_swing", "macd_swing"}

# 方向、信号已经用「60/120」「5/10/20」这种组合生效。再改拆开的单根数不会另外生效。
# 收盘清仓已经有单独一项，会同时写策略和腿，不再从参数里重复列。
_EMA_SHADOWED_KEYS = frozenset(
    {
        "ema_fast",
        "ema_slow",
        "dir_ema_fast",
        "dir_ema_slow",
        "sig_ema_a",
        "sig_ema_b",
        "sig_ema_c",
        "flatten_at_close",
    }
)

# 策略参数页上能看到、但旧清单没列的键。放进默认对照，不替换已有项。
_EMA_DEFAULT_EXTRA_KEYS = frozenset(
    {
        "dir_ema_pair",
        "stop_ema",
        "side_ema",
        "sar_af_start",
        "sar_af_step",
        "sar_af_max",
        "slope_exit",
        "use_dir_filter",
        "use_sig_filter",
        "logical_exit_boundary",
        "exit_on_dir",
        "exit_on_sar",
    }
)

# 过滤器面板上的数字。均线波段在自己的参数里判断，不写到共享闸门。
_EMA_FILTER_KEYS = frozenset(
    {
        "bias_atr_period",
        "slope_ema",
        "slope_lookback",
        "adx_period",
        "slow_trend_release",
        "slow_trend_bars",
        "ema_spread_atr_mult",
    }
)

# 出厂值附近自动取的三档不好用时，改成和过滤器面板同一套档。
_EMA_LEVEL_OVERRIDE: dict[str, tuple[Any, ...]] = {
    "slope_ema": (0, 20, 60, 120),
    "slope_lookback": (10, 20, 40),
    "adx_period": (10, 14, 20),
    "slow_trend_bars": (4, 8, 16),
    "bias_atr_period": (14, 20, 60),
    "ema_spread_atr_mult": (0.3, 0.5, 0.8),
}


def _dedupe_factors(items: Sequence[OfatFactor]) -> list[OfatFactor]:
    """按 id 去重保序。"""
    seen: set[str] = set()
    out: list[OfatFactor] = []
    for fac in items:
        if fac.id in seen:
            continue
        seen.add(fac.id)
        out.append(fac)
    return out


def _filter_factors() -> list[OfatFactor]:
    """信号过滤器的开关和数字。路径写在 strategy.entry_filters，回测开仓前会读。

    均线波段的这些闸门在策略自己的参数里，不走这份清单，避免改了过滤器却不生效。
    """
    group = "过滤器"
    root = ("strategy", "entry_filters")

    def item(
        fid: str,
        label: str,
        path: tuple[str, ...],
        levels: tuple[Any, ...],
        kind: str,
        note: str = "",
    ) -> OfatFactor:
        return OfatFactor(fid, label, group, root + path, levels, kind, note)

    return [
        item("flt_sar_enabled", "SAR确认", ("sar", "enabled"), (False, True), "bool", "红点才做多，绿点才做空"),
        item("flt_sar_af_step", "SAR加速步长", ("sar", "af_step"), (0.01, 0.02, 0.04), "number", "改数字时会打开 SAR 确认"),
        item("flt_sar_af_max", "SAR速度上限", ("sar", "af_max"), (0.1, 0.2, 0.3), "number", "改数字时会打开 SAR 确认"),
        item("flt_bias_enabled", "乖离过滤", ("bias", "enabled"), (False, True), "bool", "离止损太远不追"),
        item(
            "flt_bias_max_atr",
            "乖离上限×ATR",
            ("bias", "max_atr"),
            (0.0, 2.5, 3.5, 5.0),
            "number",
            "大于 0 时会打开乖离过滤；0 表示不按距离拦",
        ),
        item("flt_bias_atr_period", "乖离ATR根数", ("bias", "atr_period"), (14, 20, 60), "number", "改数字时会打开乖离过滤"),
        item("flt_slope_enabled", "斜率门", ("slope", "enabled"), (False, True), "bool", "均线太平或方向相反就不开"),
        item("flt_slope_ema", "斜率均线根数", ("slope", "ema"), (20, 60, 120), "number", "改数字时会打开斜率门"),
        item("flt_slope_min_deg", "斜率最小倾角°", ("slope", "min_deg"), (3.0, 5.0, 8.0), "number", "改数字时会打开斜率门"),
        item("flt_slope_lookback", "斜率回看根数", ("slope", "lookback"), (10, 20, 40), "number", "改数字时会打开斜率门"),
        item(
            "flt_adx_mode",
            "ADX过滤",
            ("adx", "mode"),
            ("off", "low", "high"),
            "enum",
            "off=不拦；low=低于阈值不开；high=高于阈值不开",
        ),
        item("flt_adx_period", "ADX周期", ("adx", "period"), (10, 14, 20), "number", "模式还关着时，改数字会改成低于阈值不开"),
        item("flt_adx_threshold", "ADX阈值", ("adx", "threshold"), (20.0, 25.0, 30.0), "number", "模式还关着时，改数字会改成低于阈值不开"),
        item("flt_spread_enabled", "短均线缠绕", ("spread", "enabled"), (False, True), "bool", "三根短均线挤在一起就不开"),
        item("flt_spread_atr_mult", "缠绕ATR倍数", ("spread", "atr_mult"), (0.3, 0.5, 0.8), "number", "改数字时会打开短均线缠绕"),
        item("flt_spread_a", "缠绕均线A", ("spread", "a"), (5, 8, 10), "number", "改数字时会打开短均线缠绕"),
        item("flt_spread_b", "缠绕均线B", ("spread", "b"), (10, 20, 30), "number", "改数字时会打开短均线缠绕"),
        item("flt_spread_c", "缠绕均线C", ("spread", "c"), (20, 30, 60), "number", "改数字时会打开短均线缠绕"),
        item("flt_dir_gap_enabled", "长均线缠绕", ("dir_gap", "enabled"), (False, True), "bool", "两根长均线贴太近就不开"),
        item("flt_dir_gap_min_pct", "长均线最小相差%", ("dir_gap", "min_pct"), (0.05, 0.1, 0.2), "number", "改数字时会打开长均线缠绕"),
        item("flt_dir_gap_fast", "长均线快线", ("dir_gap", "fast"), (20, 60, 120), "number", "改数字时会打开长均线缠绕"),
        item("flt_dir_gap_slow", "长均线慢线", ("dir_gap", "slow"), (60, 120, 200), "number", "改数字时会打开长均线缠绕"),
        item("flt_di_enabled", "DI方向", ("di", "enabled"), (False, True), "bool", "DI 要和开仓方向一致"),
        item("flt_di_period", "DI周期", ("di", "period"), (10, 14, 20), "number", "改数字时会打开 DI"),
        item("flt_volume_mult", "量能倍数", ("volume", "mult"), (0.0, 0.8, 1.0, 1.2), "number", "0=不看量；大于 0 时成交量低于均量×倍数就不开"),
        item("flt_volume_lookback", "量能回看", ("volume", "lookback"), (10, 20, 40), "number", "倍数仍是 0 时，只改回看不会开始看量"),
        item("flt_close_guard_min", "收盘前停开分钟", ("close_guard_min",), (0, 15, 30), "number", "0=不拦。只挡新开仓"),
    ]


# 改过滤器里的数字时，顺手把对应开关打开，否则这一档回测看不出差别。
# 值是 (闸门名, 要写入的键, 写入的值)。ADX 用 mode=low，其它用 enabled=True。
_FILTER_ARM: dict[str, tuple[str, str, Any]] = {
    "flt_sar_af_step": ("sar", "enabled", True),
    "flt_sar_af_max": ("sar", "enabled", True),
    "flt_bias_atr_period": ("bias", "enabled", True),
    "flt_slope_ema": ("slope", "enabled", True),
    "flt_slope_min_deg": ("slope", "enabled", True),
    "flt_slope_lookback": ("slope", "enabled", True),
    "flt_adx_period": ("adx", "mode", "low"),
    "flt_adx_threshold": ("adx", "mode", "low"),
    "flt_spread_atr_mult": ("spread", "enabled", True),
    "flt_spread_a": ("spread", "enabled", True),
    "flt_spread_b": ("spread", "enabled", True),
    "flt_spread_c": ("spread", "enabled", True),
    "flt_dir_gap_min_pct": ("dir_gap", "enabled", True),
    "flt_dir_gap_fast": ("dir_gap", "enabled", True),
    "flt_dir_gap_slow": ("dir_gap", "enabled", True),
    "flt_di_period": ("di", "enabled", True),
}


def _number_levels(value: int | float) -> tuple[Any, ...]:
    """没有优化网格时，在出厂值附近给三档，方便对照变大变小。"""
    if isinstance(value, bool):
        return (False, True)
    if isinstance(value, int):
        if value <= 0:
            return (0, 1, 2)
        low = max(1, value // 2)
        high = value + max(1, value // 2)
        return tuple(dict.fromkeys((low, value, high)))
    number = float(value)
    if abs(number) < 1e-9:
        return (0.0, 0.5, 1.0)
    raw = (number * 0.5, number, number * 1.5)
    rounded = tuple(dict.fromkeys(round(item, 4) for item in raw))
    return rounded


def _enum_levels(key: str, value: str) -> tuple[str, ...] | None:
    """字符串能对上已知选项时返回这些选项；只有一个取值就没法对照。"""
    from src.backtest.param_meta import PARAM_VALUE_LABELS_CN

    labels = PARAM_VALUE_LABELS_CN.get(key)
    if isinstance(labels, dict) and len(labels) >= 2:
        keys = tuple(str(item) for item in labels)
        if str(value) not in keys:
            return (str(value),) + keys
        return keys
    return None


def _strategy_param_factors(engine: str) -> list[OfatFactor]:
    """把这套策略参数小节里的开关和数字收成对照变量。

    优化网格里有的键，档位用网格；没有的在出厂值附近取三档。
    长文本、列表不收，因为改一个字对不上「档位」。
    """
    from src.backtest.param_meta import PARAM_LABELS_CN, default_grid_for_engine
    from src.strategy.factory import param_section
    from src.strategy.params import ENGINE_SECTION_DEFAULTS

    section = param_section(engine)
    box = ENGINE_SECTION_DEFAULTS.get(section)
    if not isinstance(box, dict) or not box:
        return []
    grid = default_grid_for_engine(section, "标准")
    found: list[OfatFactor] = []

    def walk(node: dict[str, Any], keys: tuple[str, ...]) -> None:
        for name, value in node.items():
            path_keys = keys + (str(name),)
            if isinstance(value, dict):
                walk(value, path_keys)
                continue
            if isinstance(value, (list, tuple)) or value is None:
                continue
            if isinstance(value, str) and (len(value) > 24 or "\n" in value):
                continue
            leaf = path_keys[-1]
            dotted = ".".join(path_keys)
            levels: tuple[Any, ...] | None = None
            kind = "enum"
            grid_levels = grid.get(leaf) or grid.get(dotted)
            if isinstance(grid_levels, list) and len(grid_levels) >= 2:
                levels = tuple(grid_levels[:MAX_OFAT_LEVELS])
                sample = levels[0]
                if isinstance(sample, bool):
                    kind = "bool"
                elif isinstance(sample, (int, float)):
                    kind = "number"
            elif isinstance(value, bool):
                levels, kind = (False, True), "bool"
            elif isinstance(value, (int, float)):
                levels, kind = _number_levels(value), "number"
            elif isinstance(value, str):
                levels = _enum_levels(dotted, value) or _enum_levels(leaf, value)
                kind = "enum"
            if not levels or len(levels) < 2:
                continue
            label = str(PARAM_LABELS_CN.get(dotted) or PARAM_LABELS_CN.get(leaf) or leaf)
            found.append(
                OfatFactor(
                    f"{section}.{dotted}",
                    label,
                    "策略参数",
                    ("strategy", section) + path_keys,
                    levels,
                    kind,
                    "这套策略自己的参数",
                )
            )

    walk(box, ())
    return found


def _signal_timeframe_factor(engine: str) -> OfatFactor:
    """信号周期。对照时会连止损周期一起改成同一档。"""
    pool = EMA_SWING_FACTORS if engine in _EMA_ENGINES else COMMON_TRADE_FACTORS
    return next(fac for fac in pool if fac.id == "timeframe")


def _trail_timeframe_factor() -> OfatFactor:
    """止损周期。只改跟踪止损用的 K 线，不动信号周期。"""
    return next(fac for fac in COMMON_TRADE_FACTORS if fac.id == "trail_timeframe")


def _ema_factor_split(engine: str) -> tuple[list[OfatFactor], list[OfatFactor]]:
    """均线波段还没进旧清单的参数，拆成默认行和「从清单添加」。

    旧清单里的路径原样保留。方向、信号的拆开根数不列入，避免改了却不生效。
    """
    covered = {fac.path for fac in EMA_SWING_FACTORS}
    default_rows: list[OfatFactor] = []
    catalog_rows: list[OfatFactor] = []
    for fac in _strategy_param_factors(engine):
        leaf = fac.path[-1]
        if fac.path in covered or leaf in _EMA_SHADOWED_KEYS:
            continue
        levels = _EMA_LEVEL_OVERRIDE.get(leaf)
        if levels is not None:
            fac = replace(fac, levels=levels)
        if leaf in _EMA_FILTER_KEYS:
            fac = replace(
                fac,
                group="过滤器",
                note="写在均线波段自己的参数里。对应开关关着时，这一档和基线一样",
            )
        if leaf in _EMA_DEFAULT_EXTRA_KEYS or leaf in _EMA_FILTER_KEYS:
            default_rows.append(fac)
        else:
            catalog_rows.append(fac)
    # DI 和量能不在均线波段内部，开仓前才看共享闸门。
    shared_ids = {"flt_di_enabled", "flt_di_period", "flt_volume_mult", "flt_volume_lookback"}
    default_rows.extend(fac for fac in _filter_factors() if fac.id in shared_ids)
    return default_rows, catalog_rows


def builtin_factors(*, engine: str | None = None) -> list[OfatFactor]:
    """对话框默认列出的因素。信号周期第一条，止损周期第二条。

    均线波段保留原来那份，后面再补策略参数页和过滤器里还没列的项。
    其它策略先列两个周期，再列自己的参数、信号过滤器，以及收盘清仓、滑点。
    """
    eng = str(engine or "").strip().lower()
    if eng in _EMA_ENGINES:
        rest = [fac for fac in EMA_SWING_FACTORS if fac.id != "timeframe"]
        extra, _catalog = _ema_factor_split("ema_swing")
        rest = [*rest, *extra]
    else:
        want = {"flatten_at_close", "slippage_ticks"}
        trade = [fac for fac in COMMON_TRADE_FACTORS if fac.id in want]
        rest = [*_strategy_param_factors(eng), *_filter_factors(), *trade]
    return arrange_factors(
        _dedupe_factors([_signal_timeframe_factor(eng), _trail_timeframe_factor(), *rest])
    )


def catalog_factors(*, engine: str | None = None) -> list[OfatFactor]:
    """完整可添加清单：默认因素 + 没放进默认行的策略参数 + 交易/风控白名单。"""
    eng = str(engine or "").strip().lower()
    extra: list[OfatFactor] = []
    if eng in _EMA_ENGINES:
        _default, extra = _ema_factor_split("ema_swing")
    return arrange_factors(
        _dedupe_factors(
            [*builtin_factors(engine=engine), *extra, *COMMON_TRADE_FACTORS, *RISK_FACTORS]
        )
    )


def catalog_groups(*, engine: str | None = None) -> dict[str, list[OfatFactor]]:
    """按同一类整理清单，供「从清单添加」使用。组的顺序跟对照页一致。"""
    groups: dict[str, list[OfatFactor]] = {}
    for fac in catalog_factors(engine=engine):
        groups.setdefault(ofat_section(fac), []).append(fac)
    return groups


def list_factors(*, engine: str | None = None) -> list[OfatFactor]:
    """列出可对照因素（运行层用完整目录，含风控白名单）。"""
    return catalog_factors(engine=engine)


def _set_path(cfg: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    """按路径写入；中间缺字典就建空字典。"""
    cur: dict[str, Any] = cfg
    for key in path[:-1]:
        box = cur.get(key)
        if not isinstance(box, dict):
            box = {}
            cur[key] = box
        cur = box
    cur[path[-1]] = copy.deepcopy(value)


def _get_path(cfg: dict[str, Any], path: tuple[str, ...], default: Any = None) -> Any:
    cur: Any = cfg
    for key in path:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(key)
    return default if cur is None else cur


def apply_factor(cfg: dict[str, Any], factor: OfatFactor, value: Any) -> dict[str, Any]:
    """深拷贝配置并写入该因素取值；特殊键做连带处理。"""
    out = copy.deepcopy(cfg)
    _set_path(out, factor.path, value)
    if factor.id == "flatten_at_close":
        st = out.setdefault("strategy", {})
        if isinstance(st, dict):
            st["flatten_at_close"] = bool(value)
            st["_flatten_from_leg"] = True
        # 同步腿模块习惯，避免别处又读 modules
        box = st.setdefault("ema_swing", {}) if isinstance(st, dict) else {}
        if isinstance(box, dict):
            box["flatten_at_close"] = bool(value)
    if factor.id == "timeframe":
        st = out.setdefault("strategy", {})
        if isinstance(st, dict):
            text = str(value)
            st["timeframe"] = text
            st["trail_timeframe"] = text
    if factor.id == "sig_ema_triple":
        # 三线字符串与 a/b/c 保持一致，避免解析读到旧键
        parts = str(value).replace("-", "/").split("/")
        box = (out.get("strategy") or {}).get("ema_swing")
        if isinstance(box, dict) and len(parts) >= 3:
            try:
                box["sig_ema_a"] = int(parts[0])
                box["sig_ema_b"] = int(parts[1])
                box["sig_ema_c"] = int(parts[2])
            except ValueError:
                pass
    if factor.id == "max_entry_bias_atr":
        # 设正数时自动打开乖离开关，否则距离限制不生效
        box = (out.get("strategy") or {}).get("ema_swing")
        if isinstance(box, dict):
            try:
                box["use_bias_filter"] = float(value) > 0
            except (TypeError, ValueError):
                pass
    if factor.path and factor.path[-1] in {"slow_trend_release", "slow_trend_bars"}:
        # 慢跌放行只在 ADX 开着、而且这根不到门槛时才有差别。改根数时把放行也打开。
        box = (out.get("strategy") or {}).get("ema_swing")
        if isinstance(box, dict):
            if factor.path[-1] == "slow_trend_bars":
                box["slow_trend_release"] = True
            try:
                release_on = factor.path[-1] == "slow_trend_bars" or bool(value)
            except (TypeError, ValueError):
                release_on = False
            if release_on and not box.get("use_adx_filter"):
                box["use_adx_filter"] = True
    if factor.id == "use_bias_filter":
        # 策略只认上限。对照里关掉乖离时把上限写成 0，打开时没有正数就补 2.5。
        box = (out.get("strategy") or {}).get("ema_swing")
        if isinstance(box, dict):
            if value is True:
                try:
                    if float(box.get("max_entry_bias_atr") or 0) <= 0:
                        box["max_entry_bias_atr"] = 2.5
                except (TypeError, ValueError):
                    box["max_entry_bias_atr"] = 2.5
                box["use_bias_filter"] = True
            else:
                box["max_entry_bias_atr"] = 0
                box["use_bias_filter"] = False
    # 过滤器只改数字、开关仍关着时，这一档和基线一样。顺手打开对应闸门。
    _arm_filter(out, factor, value)
    return out


def _arm_filter(cfg: dict[str, Any], factor: OfatFactor, value: Any) -> None:
    """改过滤器数字时打开对应闸门。乖离上限为 0 时不打开。"""
    gate_key: tuple[str, str, Any] | None = None
    if factor.id == "flt_bias_max_atr":
        try:
            if float(value) > 0:
                gate_key = ("bias", "enabled", True)
        except (TypeError, ValueError):
            return
    else:
        gate_key = _FILTER_ARM.get(factor.id)
    if gate_key is None:
        return
    strategy = cfg.get("strategy")
    if not isinstance(strategy, dict):
        return
    filters = strategy.setdefault("entry_filters", {})
    if not isinstance(filters, dict):
        return
    gate, key, armed = gate_key
    box = filters.setdefault(gate, {})
    if not isinstance(box, dict):
        return
    if key == "mode" and str(box.get("mode") or "off") not in {"", "off"}:
        return
    box[key] = armed


def _values_equal(a: Any, b: Any) -> bool:
    try:
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            return abs(float(a) - float(b)) < 1e-9
    except (TypeError, ValueError):
        pass
    return str(a) == str(b)


def baseline_value(cfg: dict[str, Any], factor: OfatFactor) -> Any:
    """当前配置里该因素的取值。"""
    raw = _get_path(cfg, factor.path)
    if factor.id == "flatten_at_close" and raw is None:
        return bool((cfg.get("strategy") or {}).get("flatten_at_close", False))
    if factor.kind == "bool":
        return bool(raw)
    if factor.kind == "number" and raw is not None:
        try:
            return float(raw)
        except (TypeError, ValueError):
            return raw
    return raw if raw is not None else factor.levels[0]


@dataclass
class OfatRunMetrics:
    """一轮回测抽出的对照指标（与历史回测报告同一口径）。"""

    factor_id: str
    factor_label: str
    value: Any
    is_baseline: bool
    trades: int = 0
    win_rate: float = 0.0
    net_pnl: float = 0.0
    profit_factor: float = 0.0
    expectancy: float | None = None
    avg_r: float = 0.0
    total_r: float = 0.0
    payoff: float = 0.0
    max_drawdown: float = 0.0
    max_drawdown_pct: float = 0.0
    profit_cover: float = 0.0
    avg_hold_min: float = 0.0
    rejected: int = 0
    conclusion: str = ""
    calmar: float | None = None
    max_consec_losses: int | None = None
    filter_stages: dict[str, int] = field(default_factory=dict)
    exit_mix: dict[str, int] = field(default_factory=dict)
    report_text: str = ""
    ran_at: str = ""
    error: str = ""


def _exit_bucket(reason: str) -> str:
    text = str(reason or "")
    if "收盘清仓" in text:
        return "收盘清仓"
    if "止损" in text:
        return "价格止损"
    if "金叉" in text or "死叉" in text or "排列" in text or "SAR" in text:
        return "逻辑止损"
    if "换月" in text:
        return "换月"
    if "回测结束" in text:
        return "回测结束强平"
    return "其他"


def extract_metrics(
    result: Any,
    *,
    factor: OfatFactor,
    value: Any,
    is_baseline: bool,
    report_text: str = "",
) -> OfatRunMetrics:
    """从 BacktestResult 抽出对照行。"""
    from src.research.kernel import result_summary

    summary = result_summary(result)
    net = float(summary.get("net_pnl") or 0.0)
    dd = float(summary.get("max_drawdown") or 0.0)
    stages: Counter[str] = Counter()
    for row in getattr(result, "filter_blocks", None) or []:
        if isinstance(row, dict):
            stages[str(row.get("stage") or "?")] += 1
    exits: Counter[str] = Counter()
    for trade in getattr(result, "trades", None) or []:
        reason = getattr(trade, "reason_exit", None) or (trade.get("reason_exit") if isinstance(trade, dict) else "")
        exits[_exit_bucket(str(reason))] += 1
    evaluation = getattr(result, "evaluation", None)
    conclusion = ""
    calmar = None
    max_cl = None
    if evaluation is not None:
        conclusion = str(getattr(evaluation, "conclusion", "") or "")
        # checks 里找卡尔玛、连亏
        for check in getattr(evaluation, "checks", None) or []:
            key = str(getattr(check, "key", "") or "")
            if key == "calmar":
                try:
                    calmar = float(getattr(check, "value"))
                except (TypeError, ValueError):
                    calmar = None
            if key in {"max_consecutive_losses", "consecutive_losses"}:
                try:
                    max_cl = int(getattr(check, "value"))
                except (TypeError, ValueError):
                    max_cl = None
    expect = summary.get("expectancy")
    try:
        expect_f = float(expect) if expect is not None else None
    except (TypeError, ValueError):
        expect_f = None
    return OfatRunMetrics(
        factor_id=factor.id,
        factor_label=factor.label,
        value=value,
        is_baseline=is_baseline,
        trades=int(summary.get("trades") or 0),
        win_rate=float(summary.get("win_rate") or 0.0),
        net_pnl=net,
        profit_factor=float(summary.get("profit_factor") or 0.0),
        expectancy=expect_f,
        avg_r=float(summary.get("avg_r") or 0.0),
        total_r=float(summary.get("total_r") or 0.0),
        payoff=float(summary.get("payoff") or 0.0),
        max_drawdown=dd,
        max_drawdown_pct=float(summary.get("max_drawdown_pct") or 0.0),
        profit_cover=net - dd,
        avg_hold_min=float(summary.get("avg_hold_min") or 0.0),
        rejected=len(getattr(result, "rejected", None) or []),
        conclusion=conclusion,
        calmar=calmar,
        max_consec_losses=max_cl,
        filter_stages=dict(stages),
        exit_mix=dict(exits),
        report_text=report_text,
        ran_at=str(getattr(result, "ran_at", "") or ""),
    )


def _score(row: OfatRunMetrics) -> float:
    """给档位打分：优先能用、覆盖为正，再看 PF/期望/回撤。"""
    if row.error:
        return -1e18
    conc = {"pass": 3.0, "通过": 3.0, "watch": 1.0, "观察": 1.0, "reject": -2.0, "淘汰": -2.0}
    s = conc.get(str(row.conclusion).lower(), 0.0) * 1000.0
    s += float(row.profit_cover) / 100.0
    s += float(row.profit_factor) * 50.0
    if row.expectancy is not None:
        s += float(row.expectancy) * 80.0
    s -= float(row.max_drawdown_pct) * 200.0
    if row.calmar is not None:
        s += float(row.calmar) * 30.0
    # 样本太少降权
    if row.trades < 30:
        s -= 80.0
    return s


def pick_best(rows: list[OfatRunMetrics]) -> OfatRunMetrics | None:
    """同一因素下得分最高的档位。"""
    usable = [r for r in rows if not r.error]
    if not usable:
        return None
    return max(usable, key=_score)


def explain_factor(
    baseline: OfatRunMetrics,
    variants: list[OfatRunMetrics],
    best: OfatRunMetrics | None,
) -> str:
    """用白话解释这一因素怎么拉动成绩。"""
    lines: list[str] = []
    lines.append(f"【{baseline.factor_label}】基线取值 = {baseline.value!r}")
    if best is None:
        lines.append("  各档都失败，无法比较。")
        return "\n".join(lines)
    if _values_equal(best.value, baseline.value):
        lines.append(f"  建议：保持基线 {baseline.value!r}（对照档没有明显更好）。")
    else:
        lines.append(
            f"  建议：改为 {best.value!r} "
            f"（相对基线：净盈亏 {best.net_pnl - baseline.net_pnl:+.0f}，"
            f"PF {best.profit_factor - baseline.profit_factor:+.2f}，"
            f"回撤% {(best.max_drawdown_pct - baseline.max_drawdown_pct)*100:+.1f} 个百分点，"
            f"覆盖 {best.profit_cover - baseline.profit_cover:+.0f}）。"
        )
    # 找变化最大的拦截层 / 离场方式
    for row in variants:
        if row.is_baseline or row.error:
            continue
        d_trades = row.trades - baseline.trades
        d_rej = row.rejected - baseline.rejected
        # 哪一层拦截增减最多
        stage_notes: list[str] = []
        all_stages = set(baseline.filter_stages) | set(row.filter_stages)
        deltas = []
        for st in all_stages:
            deltas.append((st, int(row.filter_stages.get(st, 0)) - int(baseline.filter_stages.get(st, 0))))
        deltas.sort(key=lambda x: abs(x[1]), reverse=True)
        for st, d in deltas[:2]:
            if d != 0:
                stage_notes.append(f"{st}{d:+d}")
        exit_notes: list[str] = []
        all_ex = set(baseline.exit_mix) | set(row.exit_mix)
        ed = []
        for k in all_ex:
            ed.append((k, int(row.exit_mix.get(k, 0)) - int(baseline.exit_mix.get(k, 0))))
        ed.sort(key=lambda x: abs(x[1]), reverse=True)
        for k, d in ed[:2]:
            if d != 0:
                exit_notes.append(f"{k}{d:+d}")
        reason = "；".join(
            x
            for x in (
                f"成交{d_trades:+d}笔" if d_trades else "",
                f"没开成{d_rej:+d}" if d_rej else "",
                ("拦截 " + "、".join(stage_notes)) if stage_notes else "",
                ("离场 " + "、".join(exit_notes)) if exit_notes else "",
            )
            if x
        ) or "指标变化较小"
        lines.append(
            f"  · 取值 {row.value!r}：净盈亏{row.net_pnl:.0f} PF{row.profit_factor:.2f} "
            f"回撤{row.max_drawdown_pct:.1%} | {reason}"
        )
    return "\n".join(lines)


def run_one_backtest(
    cfg: dict[str, Any],
    *,
    symbol: str,
    start_date: str | None,
    end_date: str | None,
    engine: str | None,
    use_rollover: bool,
    chain_capital: bool,
) -> Any:
    """与历史回测页同一套引擎入口（不含滑点压力，保证对照速度）。"""
    from src.backtest.evaluation import EvaluationThresholds, evaluate_backtest
    from src.backtest.rollover import dispatch_backtest

    # 显式开关写入配置，统一走 dispatch（避免 OFAT 与换月入口各写一套）。
    local = copy.deepcopy(cfg) if isinstance(cfg, dict) else {}
    local.setdefault("backtest", {})["rollover_main"] = bool(use_rollover)
    result = dispatch_backtest(
        local,
        symbol=symbol,
        start_date=start_date,
        end_date=end_date,
        engine=engine,
        chain_capital=chain_capital,
        source="backtest",
    )
    # 评估结论与历史页同一套门槛；不做压力重跑，避免一轮对照变成几十次压力测试
    th = EvaluationThresholds.from_cfg(cfg)
    if th.enabled:
        result.evaluation = evaluate_backtest(result, thresholds=th)
    return result


def run_ofat(
    cfg: dict[str, Any],
    *,
    symbol: str,
    start_date: str | None,
    end_date: str | None,
    engine: str | None,
    use_rollover: bool = False,
    chain_capital: bool = False,
    factor_ids: list[str] | None = None,
    factor_levels: dict[str, Sequence[Any]] | None = None,
    progress: ProgressFn | None = None,
    include_report_text: bool = False,
) -> dict[str, Any]:
    """
    跑控制变量对照。

    factor_levels：可选，因素 id → 自定义离散档；缺省用目录默认档。
    返回结构含 baseline、按因素分组的 runs、每因素建议、全文说明。
    """
    from src.backtest.report_text import backtest_summary_text

    factors = list_factors(engine=engine or str((cfg.get("strategy") or {}).get("engine") or ""))
    if factor_ids:
        want = set(factor_ids)
        factors = [f for f in factors if f.id in want]
    # 套上用户自定义档位（仍受个数上限）
    if factor_levels:
        patched: list[OfatFactor] = []
        for fac in factors:
            custom = factor_levels.get(fac.id)
            if custom is None:
                patched.append(fac)
            else:
                patched.append(factor_with_levels(fac, custom))
        factors = patched
    if not factors:
        raise ValueError("没有可对照的因素，请至少勾选一项。")
    if len(factors) > MAX_OFAT_FACTORS:
        raise ValueError(f"一次最多对照 {MAX_OFAT_FACTORS} 个因素，请少勾几项。")

    # 预先数总轮次：基线 1 + 每个因素非基线档
    base_cfg = copy.deepcopy(cfg)
    plan: list[tuple[OfatFactor, Any, bool]] = []
    # 先占位基线（用第一个因素的当前值标记；实际基线只跑一次）
    total = 1
    for fac in factors:
        base_v = baseline_value(base_cfg, fac)
        for level in fac.levels:
            if _values_equal(level, base_v):
                continue
            plan.append((fac, level, False))
            total += 1

    done = 0
    if progress:
        progress(done, total, "基线回测…")
    baseline_result = run_one_backtest(
        base_cfg,
        symbol=symbol,
        start_date=start_date,
        end_date=end_date,
        engine=engine,
        use_rollover=use_rollover,
        chain_capital=chain_capital,
    )
    # 为 PBO CSCV 存每期权益列（基线也算一列）。error 的 trial 跳过。
    equity_columns: list[list[float]] = []
    _eq = list(getattr(baseline_result, "equity", None) or [])
    if len(_eq) >= 2:
        equity_columns.append(_eq)
    base_text = ""
    if include_report_text:
        base_text = backtest_summary_text(
            baseline_result,
            cfg=base_cfg,
            root_dir=None,
            report_path=Path("data/ofat_baseline.json"),
            header="控制变量·基线",
            engine_fallback=str(engine or ""),
        )
    done = 1
    if progress:
        progress(done, total, "基线完成")

    by_factor: dict[str, list[OfatRunMetrics]] = {}
    narratives: list[str] = []
    all_rows: list[OfatRunMetrics] = []
    by_factor_out: dict[str, Any] = {}

    for fac in factors:
        base_v = baseline_value(base_cfg, fac)
        base_row = extract_metrics(
            baseline_result,
            factor=fac,
            value=base_v,
            is_baseline=True,
            report_text=base_text if include_report_text else "",
        )
        rows = [base_row]
        for fac2, level, _ in plan:
            if fac2.id != fac.id:
                continue
            if progress:
                progress(done, total, f"{fac.label} = {level!r}")
            try:
                one_cfg = apply_factor(base_cfg, fac, level)
                result = run_one_backtest(
                    one_cfg,
                    symbol=symbol,
                    start_date=start_date,
                    end_date=end_date,
                    engine=engine,
                    use_rollover=use_rollover,
                    chain_capital=chain_capital,
                )
                _eq = list(getattr(result, "equity", None) or [])
                if len(_eq) >= 2:
                    equity_columns.append(_eq)
                text = ""
                if include_report_text:
                    text = backtest_summary_text(
                        result,
                        cfg=one_cfg,
                        root_dir=None,
                        report_path=Path(f"data/ofat_{fac.id}_{level}.json"),
                        header=f"控制变量·{fac.label}={level!r}",
                        engine_fallback=str(engine or ""),
                    )
                row = extract_metrics(
                    result, factor=fac, value=level, is_baseline=False, report_text=text
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("控制变量 {}={} 失败", fac.id, level)
                row = OfatRunMetrics(
                    factor_id=fac.id,
                    factor_label=fac.label,
                    value=level,
                    is_baseline=False,
                    error=str(exc),
                )
            rows.append(row)
            done += 1
            if progress:
                progress(done, total, f"{fac.label} = {level!r} 完成")
        best = pick_best(rows)
        narrative = explain_factor(base_row, rows, best)
        by_factor[fac.id] = rows
        all_rows.extend(rows)
        narratives.append(narrative)
        by_factor_out[fac.id] = {
            "best": _row_to_dict(best),
            "rows": [_row_to_dict(r) for r in rows],
            "narrative": narrative,
        }

    # 组装 trials_returns 矩阵：行=期（K线收盘周期），列=trial（参数组合），值=当期权益变化率。
    # 各 trial 的 equity 点数可能不同，_column_means 会自动跳过缺列的行。
    trials_returns, tr_info = _build_trials_returns(equity_columns)

    payload = {
        "ran_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "method": "OFAT",
        "method_note": "控制变量法：一次只改一个条件，其余固定；与交叉测试（多维组合）不同",
        "symbol": symbol,
        "engine": engine or str((cfg.get("strategy") or {}).get("engine") or ""),
        "start_date": start_date,
        "end_date": end_date,
        "use_rollover": bool(use_rollover),
        "chain_capital": bool(chain_capital),
        "factor_ids": [f.id for f in factors],
        "runs": [_row_to_dict(r) for r in all_rows],
        "by_factor": by_factor_out,
        "narrative": "\n\n".join(narratives),
        # PBO CSCV 逐期收益矩阵；只存前 5000 行避免 JSON 过大（后段对 PBO 排名贡献极小）
        "trials_returns": trials_returns,
        "trials_returns_info": tr_info,
    }
    return payload


def _build_trials_returns(equity_columns: list[list[float]]) -> tuple[list[list[float]], dict[str, Any]]:
    """
    把每档回测的 equity 序列转成 trials_returns 矩阵。

    - 先把每列 equity 转成每期收益率 ret[r] = eq[r+1]/eq[r] - 1（eq[r]==0 时跳过该列）
    - 再按最大长度组装矩阵：行=期，列=trial
    - 各列长度允许不同，_column_means 会自动跳过缺列的行
    - 前 5000 行截断，避免 JSON 过大（期数>5000 时后段对 PBO 排名贡献极小）
    """
    columns: list[list[float]] = []
    for eq in equity_columns or []:
        if not isinstance(eq, list) or len(eq) < 2:
            continue
        rets: list[float] = []
        for i in range(len(eq) - 1):
            base = float(eq[i])
            if abs(base) <= 1e-12:
                continue
            rets.append(float(eq[i + 1]) / base - 1.0)
        if rets:
            columns.append(rets)
    if not columns:
        return [], {"n_rows": 0, "n_cols": 0, "row_grain": "K线周期", "note": "无有效 equity 序列"}

    max_len = max(len(c) for c in columns)
    # 截断避免 JSON 过大；5000 期 ≈ 15 分钟周期下约 52 天，足够 PBO CSCV 分 16 块
    cap = 5000
    if max_len > cap:
        max_len = cap
    matrix: list[list[float]] = []
    for r in range(max_len):
        row: list[float] = []
        for c in range(len(columns)):
            if r < len(columns[c]):
                row.append(columns[c][r])
        matrix.append(row)
    info = {
        "n_rows": max_len,
        "n_cols": len(columns),
        "row_grain": "K线周期收益率",
        "note": "行=每根K线收盘后的权益变化率；各列长度允许不同；前5000行截断",
    }
    return matrix, info


def _row_to_dict(row: OfatRunMetrics | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "factor_id": row.factor_id,
        "factor_label": row.factor_label,
        "value": row.value,
        "is_baseline": row.is_baseline,
        "trades": row.trades,
        "win_rate": row.win_rate,
        "net_pnl": row.net_pnl,
        "profit_factor": row.profit_factor,
        "expectancy": row.expectancy,
        "avg_r": row.avg_r,
        "total_r": row.total_r,
        "payoff": row.payoff,
        "max_drawdown": row.max_drawdown,
        "max_drawdown_pct": row.max_drawdown_pct,
        "profit_cover": row.profit_cover,
        "avg_hold_min": row.avg_hold_min,
        "rejected": row.rejected,
        "conclusion": row.conclusion,
        "calmar": row.calmar,
        "max_consec_losses": row.max_consec_losses,
        "filter_stages": row.filter_stages,
        "exit_mix": row.exit_mix,
        "ran_at": row.ran_at,
        "error": row.error,
        # 全文可能很长，默认存进 json；导出 Excel 时可选用
        "report_text": row.report_text,
    }


def format_ofat_report(payload: dict[str, Any]) -> str:
    """给人看的对照总报告。"""
    lines = [
        f"控制变量对照完成  {payload.get('symbol')}",
        f"跑完时间  {payload.get('ran_at')}",
        f"方法      {payload.get('method')}（{payload.get('method_note')}）",
        f"策略      {payload.get('engine')}",
        f"区间      {payload.get('start_date')} ~ {payload.get('end_date')}",
        f"主力连续  {'开' if payload.get('use_rollover') else '关'}",
        "",
        "—— 各因素建议（一次一因素）——",
        str(payload.get("narrative") or "").strip(),
        "",
        "—— 明细表（每行一档）——",
    ]
    header = (
        f"{'因素':<12} {'取值':<10} {'基线':<4} {'笔数':>4} {'胜率':>5} "
        f"{'净盈亏':>8} {'PF':>5} {'期望':>5} {'回撤%':>6} {'覆盖':>8} {'结论':<4}"
    )
    lines.append(header)
    for row in payload.get("runs") or []:
        if row.get("error"):
            lines.append(
                f"{str(row.get('factor_label')):<12} {str(row.get('value')):<10} "
                f"{'是' if row.get('is_baseline') else '':<4} 失败：{row.get('error')}"
            )
            continue
        exp = row.get("expectancy")
        exp_s = f"{float(exp):.2f}" if isinstance(exp, (int, float)) else "—"
        lines.append(
            f"{str(row.get('factor_label')):<12} {str(row.get('value')):<10} "
            f"{'是' if row.get('is_baseline') else '':<4} "
            f"{int(row.get('trades') or 0):>4} {float(row.get('win_rate') or 0):>5.0%} "
            f"{float(row.get('net_pnl') or 0):>8.0f} {float(row.get('profit_factor') or 0):>5.2f} "
            f"{exp_s:>5} {float(row.get('max_drawdown_pct') or 0):>6.1%} "
            f"{float(row.get('profit_cover') or 0):>8.0f} "
            f"{str(row.get('conclusion') or '—'):<4}"
        )
    lines.append("")
    lines.append("说明：建议取值仅相对「当前基线」；换品种/换区间后请重跑。")
    lines.append("详细 JSON：data/ofat_last.json；可用「导出控制变量对照」写入 Excel。")
    return "\n".join(lines)


def save_ofat_report(payload: dict[str, Any], path: Path | str) -> Path:
    """写入 data/ofat_last.json（报告全文过长时仍保留，便于复盘）。"""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def ofat_ui_prefs_path(root: Path | str) -> Path:
    """控制变量对照界面偏好文件路径（勾选 + 各格档位文字）。"""
    return Path(root) / "data" / "ofat_ui_prefs.json"


def load_ofat_ui_prefs(root: Path | str, engine: str) -> dict[str, Any] | None:
    """读某引擎上次保存的对照界面设置；没有或损坏返回 None。

    返回形如 {"checked": [...], "slots": {...}, "extra_ids": [...]}。
    """
    path = ofat_ui_prefs_path(root)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("读控制变量对照偏好失败 {}: {}", path, exc)
        return None
    if not isinstance(raw, dict):
        return None
    by_engine = raw.get("by_engine")
    if not isinstance(by_engine, dict):
        return None
    box = by_engine.get(str(engine or "").strip())
    if not isinstance(box, dict):
        return None
    checked = box.get("checked")
    slots = box.get("slots")
    if not isinstance(checked, list) or not isinstance(slots, dict):
        return None
    clean_checked = [str(x) for x in checked if str(x or "").strip()]
    clean_slots: dict[str, list[str]] = {}
    for key, vals in slots.items():
        if not isinstance(vals, list):
            continue
        clean_slots[str(key)] = [str(v) if v is not None else "" for v in vals]
    extra_raw = box.get("extra_ids") or []
    extra_ids = [str(x) for x in extra_raw if str(x or "").strip()] if isinstance(extra_raw, list) else []
    return {"checked": clean_checked, "slots": clean_slots, "extra_ids": extra_ids}


def save_ofat_ui_prefs(
    root: Path | str,
    engine: str,
    *,
    checked: Sequence[str],
    slots: dict[str, Sequence[str]],
    extra_ids: Sequence[str] | None = None,
) -> Path:
    """把对照界面勾选与各格文字按引擎写入 data/ofat_ui_prefs.json。"""
    path = ofat_ui_prefs_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {"version": 1, "by_engine": {}}
    if path.is_file():
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(old, dict) and isinstance(old.get("by_engine"), dict):
                payload["by_engine"] = dict(old["by_engine"])
        except (OSError, json.JSONDecodeError):
            pass
    eng = str(engine or "").strip() or "_default"
    payload["by_engine"][eng] = {
        "checked": [str(x) for x in checked if str(x or "").strip()],
        "slots": {
            str(fid): [str(v) if v is not None else "" for v in (vals or [])]
            for fid, vals in slots.items()
        },
        "extra_ids": [str(x) for x in (extra_ids or []) if str(x or "").strip()],
        "saved_at": datetime.now().isoformat(timespec="seconds"),
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path
