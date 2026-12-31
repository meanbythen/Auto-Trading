"""K 线图指标叠加层：均线与常用主图通道/转向指标。

指标只在有数据的 K 线上计算（缺失槽位不参与 rolling/EMA 窗口），算完再按
ChartSeries 的完整时间槽重对齐：缺失槽位保持 NaN，绘制时线条自然断开，
时间轴不会被压缩。
"""

from __future__ import annotations

import colorsys
import copy
import math
import re
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd
from loguru import logger

from src.data.chart_timeline import ChartSeries
from src.indicators.channel import (
    bollinger_bands,
    donchian_channel,
    ichimoku,
    keltner_channel,
)
from src.strategy.indicators import parabolic_sar_series, supertrend
from src.strategy.rule_dsl import (
    INDICATOR_LIBRARY,
    compute_indicator_values,
)


@dataclass(frozen=True, slots=True)
class IndicatorOption:
    """工具栏可选的一项叠加指标。"""

    key: str
    label: str
    group: str


@dataclass(frozen=True, slots=True)
class IndicatorLine:
    """一条叠加线：values 已按时间槽对齐，缺失/未预热为 NaN。

    style=line 画折线；style=dots 画散点（SAR 红绿点）。
    """

    key: str
    label: str
    values: pd.Series
    color: str = ""
    style: str = "line"
    panel: str = "main"  # main=主图价格轴叠加；sub=副图独立小窗
    pane: str = ""  # 副图分组名，同名指标共用一个副图


INDICATOR_OPTIONS: tuple[IndicatorOption, ...] = (
    IndicatorOption("MA5", "MA5", "MA"),
    IndicatorOption("MA10", "MA10", "MA"),
    IndicatorOption("MA20", "MA20", "MA"),
    IndicatorOption("MA60", "MA60", "MA"),
    IndicatorOption("EMA5", "EMA5", "EMA"),
    IndicatorOption("EMA10", "EMA10", "EMA"),
    IndicatorOption("EMA12", "EMA12", "EMA"),
    IndicatorOption("EMA20", "EMA20", "EMA"),
    IndicatorOption("EMA26", "EMA26", "EMA"),
    IndicatorOption("EMA30", "EMA30", "EMA"),
    IndicatorOption("EMA60", "EMA60", "EMA"),
    IndicatorOption("EMA120", "EMA120", "EMA"),
    IndicatorOption("BOLL", "BOLL(20,2)", "BOLL"),
    IndicatorOption("SAR", "SAR(0.02,0.2)", "SAR"),
    IndicatorOption("KC", "KC(20,10,2)", "KC"),
    IndicatorOption("DC", "DC(20)", "DC"),
    IndicatorOption("ST", "ST(10,3)", "ST"),
    IndicatorOption("ICH", "一目均衡(9,26,52)", "ICH"),
)

INDICATOR_KEYS: tuple[str, ...] = tuple(option.key for option in INDICATOR_OPTIONS)
DEFAULT_INDICATORS: tuple[str, ...] = ("MA5", "MA10", "MA20", "MA60")

_BOLL_PERIOD = 20
_BOLL_DEV = 2.0
_SAR_STEP = 0.02
_SAR_MAX = 0.2
_KC_EMA = 20
_KC_ATR = 10
_KC_MULT = 2.0
_DC_PERIOD = 20
_ST_PERIOD = 10
_ST_MULT = 3.0
_ICH_TENKAN = 9
_ICH_KIJUN = 26
_ICH_SENKOU_B = 52
_DYNAMIC_KEY_RE = re.compile(r"^(MA|EMA)(\d{1,3})$")
_GROUP_ORDER = {"MA": 0, "EMA": 1, "BOLL": 2, "SAR": 3, "KC": 4, "DC": 5, "ST": 6, "ICH": 7}
_EXTRA_GROUPS = ("SAR", "KC", "DC", "ST", "ICH")

# 策略引擎配置里会写出的 EMA 根数字段；按字段名收，避免把 ATR/ADX 等周期混进来。
_EMA_NUMERIC_KEYS = {
    "dir_ema_fast",
    "dir_ema_slow",
    "ema_fast",
    "ema_slow",
    "sig_ema_a",
    "sig_ema_b",
    "sig_ema_c",
    "side_ema",
    "stop_ema",
    "slope_ema",
    "ema_period",
    "trend_ema",
    "ma_short",
    "ma_long",
    "chase_ma",
    "bias_ma",
    "ma_period",
}
_EMA_STRING_KEYS = ("dir_ema_pair", "sig_ema_triple")


def _valid_dynamic_key(key: str) -> bool:
    match = _DYNAMIC_KEY_RE.match(key)
    if match is None:
        return False
    period = int(match.group(2))
    return 1 <= period <= 500


def normalize_indicator_keys(
    keys: object,
    *,
    allowed: tuple[str, ...] | None = None,
) -> tuple[str, ...]:
    """收成受支持的指标键，去重并保持固定顺序。"""
    if keys is None:
        return ()
    if isinstance(keys, str):
        raw = [part.strip() for part in keys.replace(";", ",").split(",")]
    else:
        try:
            raw = [str(item).strip() for item in keys]  # type: ignore[union-attr]
        except TypeError:
            return ()
    wanted = {item.upper() for item in raw if item}
    if allowed is not None:
        return tuple(key for key in allowed if key in wanted)
    result = [key for key in INDICATOR_KEYS if key in wanted]
    dynamic = sorted(
        (key for key in wanted - set(result) if _valid_dynamic_key(key)),
        key=lambda key: (int(key[2:]) if key.startswith("MA") else int(key[3:]), key),
    )
    return tuple(result + dynamic)


def _as_period(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        period = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return period if 1 <= period <= 500 else None


def _collect_ema_periods(obj: Any, periods: set[int], *, section: str = "") -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            if not isinstance(key, str):
                continue
            if key in _EMA_NUMERIC_KEYS or (
                section == "dual_ma" and key in {"short_period", "long_period"}
            ):
                period = _as_period(value)
                if period is not None:
                    periods.add(period)
            elif key in _EMA_STRING_KEYS and isinstance(value, str):
                for part in re.split(r"[/,;\s]+", value):
                    period = _as_period(part)
                    if period is not None:
                        periods.add(period)
            if isinstance(value, dict):
                _collect_ema_periods(value, periods, section=key)
            elif isinstance(value, list):
                _collect_ema_periods(value, periods, section=section)
    elif isinstance(obj, list):
        for item in obj:
            _collect_ema_periods(item, periods, section=section)


def indicator_options_for_cfg(cfg: object = None) -> tuple[IndicatorOption, ...]:
    """静态常用指标 + 当前配置里策略实际用到的 EMA 周期（去重排序）。"""
    periods = {
        int(option.key[3:])
        for option in INDICATOR_OPTIONS
        if option.group == "EMA"
    }
    if isinstance(cfg, dict):
        scanned = False
        for root in ("strategy", "legs"):
            if root in cfg:
                _collect_ema_periods(cfg[root], periods)
                scanned = True
        if not scanned:
            _collect_ema_periods(cfg, periods)
    existing = {option.key for option in INDICATOR_OPTIONS}
    merged = list(INDICATOR_OPTIONS)
    for period in sorted(periods):
        key = f"EMA{period}"
        if key not in existing:
            merged.append(IndicatorOption(key, key, "EMA"))

    def sort_key(option: IndicatorOption) -> tuple[int, int, str]:
        if option.group == "MA":
            return (_GROUP_ORDER["MA"], int(option.key[2:]), option.label)
        if option.group == "EMA":
            return (_GROUP_ORDER["EMA"], int(option.key[3:]), option.label)
        return (_GROUP_ORDER.get(option.group, 9), 0, option.label)

    return tuple(sorted(merged, key=sort_key))


def _aligned(values: pd.Series, slots: pd.DatetimeIndex) -> pd.Series:
    """把只在有数据的 K 线上算出的指标按完整时间槽重排。"""
    if values is None or len(values) == 0:
        return pd.Series(np.nan, index=slots, dtype=float)
    return pd.to_numeric(values, errors="coerce").reindex(slots)


def _moving_average(close: pd.Series, period: int, *, exponential: bool) -> pd.Series:
    if exponential:
        return close.ewm(span=period, adjust=False).mean()
    return close.rolling(period, min_periods=period).mean()


_LINE_COLOR_HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_FIXED_LINE_COLORS = {
    "MA5": "#F5C542",
    "MA10": "#4DA3FF",
    "MA20": "#C084FC",
    "MA60": "#E5E7EB",
    "EMA5": "#FF9F0A",
    "EMA10": "#2DD4BF",
    "EMA12": "#F472B6",
    "EMA20": "#A3E635",
    "EMA26": "#38BDF8",
    "EMA30": "#FBBF24",
    "EMA60": "#FB7185",
    "EMA120": "#34D399",
    "BOLL_MID": "#8A94A6",
    "BOLL_UP": "#64748B",
    "BOLL_LOW": "#64748B",
    "SAR_UP": "#E5484D",
    "SAR_DOWN": "#2ECC8A",
    "KC_MID": "#EAB308",
    "KC_UP": "#FB923C",
    "KC_LOW": "#60A5FA",
    "DC_MID": "#A78BFA",
    "DC_UP": "#F472B6",
    "DC_LOW": "#22D3EE",
    "ST_UP": "#F87171",
    "ST_DOWN": "#34D399",
    "ICH_TENKAN": "#FBBF24",
    "ICH_KIJUN": "#A855F7",
    "ICH_SENKOU_A": "#22C55E",
    "ICH_SENKOU_B": "#EF4444",
    "ICH_CHIKOU": "#94A3B8",
}
_MA_DEFAULT_PERIODS = (5, 10, 20, 60, 120, 250)
_MA_DEFAULT_ENABLED = {5, 10, 20, 60}
_EMA_STATIC_PERIODS = (5, 10, 12, 20, 26, 30, 60, 120)
_BOLL_ROLES = (
    ("mid", "中轨", "BOLL_MID", "BOLL中"),
    ("up", "上轨", "BOLL_UP", "BOLL上"),
    ("low", "下轨", "BOLL_LOW", "BOLL下"),
)
_SAR_ROLES = (
    ("up", "多头点", "SAR_UP", "SAR多"),
    ("down", "空头点", "SAR_DOWN", "SAR空"),
)
_KC_ROLES = (
    ("mid", "中轨", "KC_MID", "KC中"),
    ("up", "上轨", "KC_UP", "KC上"),
    ("low", "下轨", "KC_LOW", "KC下"),
)
_DC_ROLES = (
    ("mid", "中轨", "DC_MID", "DC中"),
    ("up", "上轨", "DC_UP", "DC上"),
    ("low", "下轨", "DC_LOW", "DC下"),
)
_ST_ROLES = (
    ("up", "多头线", "ST_UP", "ST多"),
    ("down", "空头线", "ST_DOWN", "ST空"),
)
_ICH_ROLES = (
    ("tenkan", "转换线", "ICH_TENKAN", "ICH转"),
    ("kijun", "基准线", "ICH_KIJUN", "ICH基"),
    ("senkou_a", "先行A", "ICH_SENKOU_A", "ICH云A"),
    ("senkou_b", "先行B", "ICH_SENKOU_B", "ICH云B"),
    ("chikou", "迟行线", "ICH_CHIKOU", "ICH迟"),
)
_ROLE_GROUPS: dict[str, tuple[tuple[str, str, str, str], ...]] = {
    "BOLL": _BOLL_ROLES,
    "SAR": _SAR_ROLES,
    "KC": _KC_ROLES,
    "DC": _DC_ROLES,
    "ST": _ST_ROLES,
    "ICH": _ICH_ROLES,
}
_EXTRA_PARAM_RULES: dict[str, tuple[tuple[str, type, float, float, float], ...]] = {
    "SAR": (("step", float, 0.001, 0.2, _SAR_STEP), ("max", float, 0.02, 1.0, _SAR_MAX)),
    "KC": (
        ("ema", int, 2, 500, _KC_EMA),
        ("atr", int, 2, 500, _KC_ATR),
        ("mult", float, 0.1, 10.0, _KC_MULT),
    ),
    "DC": (("period", int, 2, 500, _DC_PERIOD),),
    "ST": (("period", int, 2, 500, _ST_PERIOD), ("mult", float, 0.1, 10.0, _ST_MULT)),
    "ICH": (
        ("tenkan", int, 2, 500, _ICH_TENKAN),
        ("kijun", int, 2, 500, _ICH_KIJUN),
        ("senkou_b", int, 2, 500, _ICH_SENKOU_B),
    ),
}
INDICATOR_GROUP_LABELS = {
    "MA": "MA 均线",
    "EMA": "EMA 均线",
    "BOLL": "BOLL 布林带",
    "SAR": "SAR 抛物线转向",
    "KC": "KC 肯特纳通道",
    "DC": "DC 唐奇安通道",
    "ST": "ST 超级趋势",
    "ICH": "ICH 一目均衡表",
}
INDICATOR_GROUP_DESCRIPTIONS = {
    "MA": "简单移动平均线：每条线可设周期与颜色，可添加多条。",
    "EMA": "指数移动平均线：每条线可设周期与颜色，可添加多条。",
    "BOLL": "布林带：设置周期与标准差倍数，三条轨道分别启用和配色。",
    "SAR": "抛物线转向指标：多头在价格下方画红点、空头在价格上方画绿点，可分别配色。",
    "KC": "肯特纳通道：EMA(典型价) ± 倍数×ATR，三条轨道分别启用和配色。",
    "DC": "唐奇安通道：近 N 根最高/最低价构成上下轨，中轨为两者均值。",
    "ST": "超级趋势：ATR 通道趋势线，多头段与空头段分别启用和配色。",
    "ICH": "一目均衡表：转换线、基准线、先行带 A/B 和迟行线，五条线分别启用和配色。",
}

_LIBRARY_BY_KIND: dict[str, dict[str, Any]] = {
    str(item.get("kind") or ""): item for item in INDICATOR_LIBRARY
}
# 价格轴量纲与 K 线相同、可直接叠加在主图的指标库种类；其余画到副图。
MAIN_PANEL_KINDS: frozenset[str] = frozenset(
    {
        "ema",
        "sma",
        "highest",
        "lowest",
        "boll_upper",
        "boll_lower",
        "boll_mid",
        "keltner_upper",
        "keltner_lower",
        "donchian_mid",
        "supertrend",
        "psar",
        "ichimoku",
        "vwap",
        "day_open",
        "prev_day_high",
        "prev_day_low",
        "prev_day_close",
        "opening_range_high",
        "opening_range_low",
        "expr",
    }
)
_PANE_FAMILY: dict[str, str] = {
    "macd_hist": "MACD",
    "macd_dif": "MACD",
    "macd_dea": "MACD",
    "stoch_k": "KDJ",
    "stoch_d": "KDJ",
    "plus_di": "DMI",
    "minus_di": "DMI",
    "adx": "DMI",
    "boll_width": "BOLL带宽",
    "atr": "ATR",
    "atr_pct": "ATR%",
    "rsi": "RSI",
    "cci": "CCI",
    "williams_r": "WR",
    "roc": "ROC",
    "obv": "OBV",
    "vol_sma": "成交量",
    "stddev": "标准差",
    "mass_index": "Mass",
}
_KIND_SHORT_LABELS: dict[str, str] = {
    "ema": "EMA",
    "sma": "MA",
    "atr": "ATR",
    "adx": "ADX",
    "highest": "窗口最高",
    "lowest": "窗口最低",
    "rsi": "RSI",
    "macd_hist": "MACD柱",
    "boll_upper": "BOLL上",
    "boll_lower": "BOLL下",
    "stddev": "标准差",
    "atr_pct": "ATR%",
    "plus_di": "+DI",
    "minus_di": "-DI",
    "donchian_mid": "DC中",
    "macd_dif": "DIF",
    "macd_dea": "DEA",
    "boll_mid": "BOLL中",
    "boll_width": "BOLL宽",
    "keltner_upper": "KC上",
    "keltner_lower": "KC下",
    "stoch_k": "%K",
    "stoch_d": "%D",
    "cci": "CCI",
    "williams_r": "%R",
    "roc": "ROC",
    "obv": "OBV",
    "vol_sma": "量均",
    "supertrend": "ST",
    "psar": "SAR",
    "ichimoku": "一目",
    "mass_index": "Mass",
    "vwap": "VWAP",
    "day_open": "日开",
    "prev_day_high": "昨高",
    "prev_day_low": "昨低",
    "prev_day_close": "昨收",
    "opening_range_high": "开盘高",
    "opening_range_low": "开盘低",
    "expr": "公式",
}
_CUSTOM_COLORS: tuple[str, ...] = (
    "#E5484D",
    "#2ECC8A",
    "#F59E0B",
    "#3B82F6",
    "#A855F7",
    "#EC4899",
    "#14B8A6",
    "#F97316",
    "#8B5CF6",
    "#22D3EE",
)
# 副图内置指标：kind 为内置组合（volume/oi/macd/kdj/dmi）或指标库单指标 kind。
_SUB_BUILTIN_SPECS: dict[str, dict[str, Any]] = {
    "volume": {
        "label": "成交量",
        "desc": "每根 K 线对应的成交量柱，颜色随阳线/阴线区分。",
        "params": (),
        "lines": (("VOL", "成交量", "#E5484D", "bars", None),),
    },
    "oi": {
        "label": "持仓量",
        "desc": "持仓量曲线，展示当前合约持仓变化。",
        "params": (),
        "lines": (("OI", "持仓量", "#F59E0B", "line", None),),
    },
    "macd": {
        "label": "MACD",
        "desc": "MACD 指标：柱状线 + DIF 快线 + DEA 信号线。",
        "params": (
            {"name": "fast", "desc": "快线周期", "default": 12},
            {"name": "slow", "desc": "慢线周期", "default": 26},
            {"name": "signal", "desc": "信号线周期", "default": 9},
        ),
        "lines": (
            ("MACD_HIST", "MACD柱", "#E5484D", "hist", "macd_hist"),
            ("MACD_DIF", "DIF", "#F8FAFC", "line", "macd_dif"),
            ("MACD_DEA", "DEA", "#F59E0B", "line", "macd_dea"),
        ),
    },
    "kdj": {
        "label": "KDJ",
        "desc": "随机指标 KDJ：K、D、J 三条线。",
        "params": (
            {"name": "period", "desc": "高低点窗口", "default": 9},
            {"name": "smooth", "desc": "K 平滑根数", "default": 3},
            {"name": "d", "desc": "D 平滑根数", "default": 3},
        ),
        "lines": (
            ("KDJ_K", "K", "#F8FAFC", "line", "stoch_k"),
            ("KDJ_D", "D", "#F59E0B", "line", "stoch_d"),
            ("KDJ_J", "J", "#A855F7", "line", "__kdj_j"),
        ),
    },
    "dmi": {
        "label": "DMI",
        "desc": "趋向指标：+DI、-DI 和 ADX。",
        "params": ({"name": "period", "desc": "周期", "default": 14},),
        "lines": (
            ("DMI_PLUS", "+DI", "#E5484D", "line", "plus_di"),
            ("DMI_MINUS", "-DI", "#2ECC8A", "line", "minus_di"),
            ("DMI_ADX", "ADX", "#F59E0B", "line", "adx"),
        ),
    },
}
_SUB_PRESETS: tuple[tuple[str, str, str, bool, str], ...] = (
    ("VOL", "volume", "成交量", True, "#E5484D"),
    ("OI", "oi", "持仓量", True, "#F59E0B"),
    ("MACD", "macd", "MACD", True, "#E5484D"),
    ("KDJ", "kdj", "KDJ", True, "#F8FAFC"),
    ("RSI", "rsi", "RSI", True, "#A855F7"),
    ("ATR", "atr", "ATR", True, "#22D3EE"),
    ("CCI", "cci", "CCI", True, "#F472B6"),
    ("WR", "williams_r", "WR", True, "#34D399"),
    ("DMI", "dmi", "DMI", True, "#E5484D"),
    ("OBV", "obv", "OBV", True, "#22D3EE"),
    ("ROC", "roc", "ROC", True, "#A855F7"),
    ("ATR_PCT", "atr_pct", "ATR占比", False, "#22D3EE"),
    ("VOL_SMA", "vol_sma", "量均", False, "#F59E0B"),
    ("STDDEV", "stddev", "标准差", False, "#F472B6"),
    ("BOLL_WIDTH", "boll_width", "BOLL带宽", False, "#8A94A6"),
    ("MASS", "mass_index", "Mass", False, "#34D399"),
)
SUB_PRESET_IDS: frozenset[str] = frozenset(item[0] for item in _SUB_PRESETS)


def sub_param_spec(kind: str) -> tuple[dict[str, Any], ...]:
    """副图指标参数说明（内置组合或指标库单指标）。"""
    normalized = str(kind or "").strip().lower()
    builtin = _SUB_BUILTIN_SPECS.get(normalized)
    if builtin is not None:
        return tuple(dict(item) for item in builtin.get("params") or ())
    item = _LIBRARY_BY_KIND.get(normalized) or {}
    return tuple(dict(param) for param in item.get("params") or ())


def sub_indicator_desc(kind: str) -> str:
    normalized = str(kind or "").strip().lower()
    builtin = _SUB_BUILTIN_SPECS.get(normalized)
    if builtin is not None:
        return str(builtin.get("desc") or "")
    item = _LIBRARY_BY_KIND.get(normalized) or {}
    return str(item.get("formula") or item.get("label") or "")


def _sub_default_params(kind: str) -> dict[str, Any]:
    return {
        str(spec.get("name") or ""): spec.get("default")
        for spec in sub_param_spec(kind)
        if str(spec.get("name") or "")
    }


def _default_sub_lines_for(kind: str, label: str, color: str) -> list[dict[str, Any]]:
    builtin = _SUB_BUILTIN_SPECS.get(kind)
    if builtin is not None:
        return [
            {
                "key": key,
                "label": line_label,
                "enabled": True,
                "color": color if index == 0 else line_color,
                "style": style,
                "source_kind": source_kind or "",
            }
            for index, (key, line_label, line_color, style, source_kind) in enumerate(
                builtin.get("lines") or ()
            )
        ]
    return [
        {
            "key": f"SUB_{kind.upper()}",
            "label": label,
            "enabled": True,
            "color": color,
            "style": "line",
            "source_kind": "",
        }
    ]


def _default_sub_indicators() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for item_id, kind, label, enabled, color in _SUB_PRESETS:
        items.append(
            {
                "id": item_id,
                "kind": kind,
                "label": label,
                "enabled": enabled,
                "params": _sub_default_params(kind),
                "lines": _default_sub_lines_for(kind, label, color),
            }
        )
    return items


def _coerce_sub_params(kind: str, raw_params: object) -> dict[str, Any]:
    given = dict(raw_params) if isinstance(raw_params, dict) else {}
    out: dict[str, Any] = {}
    for spec in sub_param_spec(kind):
        name = str(spec.get("name") or "")
        if not name:
            continue
        default = spec.get("default")
        value = given.get(name, default)
        if isinstance(default, bool):
            out[name] = bool(value)
        elif isinstance(default, int):
            try:
                number = int(round(float(value)))
            except (TypeError, ValueError):
                number = int(default)
            out[name] = max(1, min(1000, number))
        elif isinstance(default, float):
            try:
                number_f = float(value)
            except (TypeError, ValueError):
                number_f = float(default)
            out[name] = number_f if math.isfinite(number_f) else float(default)
        else:
            text = str(value if value is not None else default)
            choices = _SUB_PARAM_CHOICES.get(name)
            out[name] = text if not choices or text in choices else str(default)
    return out


_SUB_PARAM_CHOICES: dict[str, tuple[str, ...]] = {
    "source": ("open", "high", "low", "close", "volume"),
    "field": ("open", "high", "low", "close"),
    "output": (
        "tenkan",
        "kijun",
        "senkou_a",
        "senkou_b",
        "cloud_top",
        "cloud_bottom",
        "chikou",
    ),
}


def _normalize_sub_item(
    raw: dict[str, Any],
    index: int,
    used_ids: set[str],
) -> dict[str, Any] | None:
    kind = str(raw.get("kind") or "").strip().lower()
    if kind not in _SUB_BUILTIN_SPECS and kind not in _LIBRARY_BY_KIND:
        return None
    raw_id = str(raw.get("id") or f"{kind.upper()}-{index + 1}").strip()
    cid = raw_id or f"{kind.upper()}-{index + 1}"
    base_id = cid
    suffix = 2
    while cid in used_ids:
        cid = f"{base_id}-{suffix}"
        suffix += 1
    used_ids.add(cid)
    params = _coerce_sub_params(kind, raw.get("params"))
    default_label = (
        str((_SUB_BUILTIN_SPECS.get(kind) or {}).get("label") or kind.upper())
    )
    label = str(raw.get("label") or "").strip() or default_label
    default_color = custom_indicator_default_color(index)
    default_lines = _default_sub_lines_for(kind, label, default_color)
    lines_raw = raw.get("lines")
    if isinstance(lines_raw, list):
        by_key = {
            str(item.get("key") or ""): item
            for item in lines_raw
            if isinstance(item, dict)
        }
        by_index = [item for item in lines_raw if isinstance(item, dict)]
        for line_index, line in enumerate(default_lines):
            source = by_key.get(str(line.get("key") or ""))
            if source is None and line_index < len(by_index):
                source = by_index[line_index]
            if source is None:
                continue
            line["enabled"] = bool(source.get("enabled", line.get("enabled", True)))
            color_text = str(source.get("color") or "").strip()
            if _LINE_COLOR_HEX_RE.match(color_text):
                line["color"] = color_text.upper()
            source_label = str(source.get("label") or "").strip()
            if source_label:
                line["label"] = source_label
    return {
        "id": cid,
        "kind": kind,
        "label": label,
        "enabled": bool(raw.get("enabled", True)),
        "params": params,
        "lines": default_lines,
    }


def new_sub_indicator(
    kind: str,
    params: dict[str, Any] | None = None,
    *,
    existing: object = (),
    label: str | None = None,
    color: str | None = None,
) -> dict[str, Any]:
    """构造一条新的副图指标；内置组合或指标库单指标均可。"""
    normalized = str(kind or "").strip().lower()
    if normalized not in _SUB_BUILTIN_SPECS and normalized not in _LIBRARY_BY_KIND:
        raise ValueError(f"指标库里没有副图指标 {kind!r}")
    existing_list = [entry for entry in (existing or []) if isinstance(entry, dict)]
    used = {str(entry.get("id") or "") for entry in existing_list}
    default_label = (
        str((_SUB_BUILTIN_SPECS.get(normalized) or {}).get("label") or normalized.upper())
    )
    base_label = label or (
        suggest_custom_label(normalized, params)
        if normalized in _LIBRARY_BY_KIND and normalized not in _SUB_BUILTIN_SPECS
        else default_label
    )
    raw = {
        "kind": normalized,
        "label": base_label,
        "params": dict(params or {}),
        "enabled": True,
        "lines": _default_sub_lines_for(
            normalized,
            base_label,
            color or custom_indicator_default_color(len(existing_list)),
        ),
    }
    created = _normalize_sub_item(raw, len(existing_list), used)
    assert created is not None
    return created


def enabled_sub_indicators(config: object) -> tuple[tuple[str, str], ...]:
    """配置里已启用的副图指标，按配置顺序返回 (id, 标签)。"""
    if not isinstance(config, dict):
        return ()
    out: list[tuple[str, str]] = []
    for item in config.get("sub") or []:
        if not isinstance(item, dict) or not item.get("enabled"):
            continue
        item_id = str(item.get("id") or "")
        if item_id:
            out.append((item_id, str(item.get("label") or item.get("kind") or item_id)))
    return tuple(out)


def resolve_sub_indicator(config: object) -> dict[str, Any] | None:
    """当前下拉选中的副图指标；被停用或不存在时回退到第一条已启用。"""
    if not isinstance(config, dict):
        return None
    target = str(config.get("selected_sub") or "")
    subs = [item for item in (config.get("sub") or []) if isinstance(item, dict)]
    for item in subs:
        if item.get("enabled") and str(item.get("id") or "") == target:
            return item
    for item in subs:
        if item.get("enabled"):
            return item
    return None


def custom_indicator_panel(kind: str) -> str:
    """指标库种类画主图还是副图。"""
    return "main" if str(kind or "").strip().lower() in MAIN_PANEL_KINDS else "sub"


def custom_indicator_pane(kind: str) -> str:
    """副图分组：同类指标共用一个副图（如 K/D 同属 KDJ）。"""
    normalized = str(kind or "").strip().lower()
    return _PANE_FAMILY.get(normalized, normalized.upper() or "指标")


def custom_indicator_default_color(index: int) -> str:
    return _CUSTOM_COLORS[int(index) % len(_CUSTOM_COLORS)]


def suggest_custom_label(kind: str, params: dict[str, Any] | None = None) -> str:
    """按指标库定义和参数自动生成短名称，例如 RSI14、MACD柱(12,26,9)。"""
    normalized = str(kind or "").strip().lower()
    base = _KIND_SHORT_LABELS.get(normalized, normalized.upper() or "指标")
    item = _LIBRARY_BY_KIND.get(normalized) or {}
    specs = item.get("params") or []
    values: list[str] = []
    numeric_single = ""
    for spec in specs:
        name = str(spec.get("name") or "")
        if name == "formula":
            continue
        value = (params or {}).get(name, spec.get("default"))
        if isinstance(value, float):
            text = f"{value:g}"
        else:
            text = str(value)
        values.append(text)
        if len(specs) == 1 and name == "period":
            numeric_single = text
    if numeric_single:
        return f"{base}{numeric_single}"
    if values:
        return f"{base}({','.join(values)})"
    return base


def _library_param_defaults(kind: str) -> dict[str, Any]:
    item = _LIBRARY_BY_KIND.get(kind) or {}
    return {
        str(spec.get("name") or ""): spec.get("default")
        for spec in (item.get("params") or [])
        if str(spec.get("name") or "")
    }


def _coerce_custom_params(kind: str, raw_params: object) -> dict[str, Any]:
    defaults = _library_param_defaults(kind)
    given = dict(raw_params) if isinstance(raw_params, dict) else {}
    out: dict[str, Any] = {}
    for name, default in defaults.items():
        value = given.get(name, default)
        if isinstance(default, bool):
            out[name] = bool(value)
        elif isinstance(default, int):
            try:
                out[name] = int(round(float(value)))
            except (TypeError, ValueError):
                out[name] = int(default)
        elif isinstance(default, float):
            try:
                number = float(value)
            except (TypeError, ValueError):
                number = float(default)
            out[name] = number if math.isfinite(number) else float(default)
        else:
            out[name] = str(value if value is not None else default)
    if kind == "expr":
        out["formula"] = str(given.get("formula", defaults.get("formula", "")) or "").strip()
    return out


def _normalize_custom_item(
    raw: dict[str, Any],
    index: int,
    used_ids: set[str],
) -> dict[str, Any] | None:
    kind = str(raw.get("kind") or "").strip().lower()
    if kind not in _LIBRARY_BY_KIND:
        return None
    cid = str(raw.get("id") or f"{kind}-{index + 1}").strip() or f"{kind}-{index + 1}"
    base_id = cid
    suffix = 2
    while cid in used_ids:
        cid = f"{base_id}-{suffix}"
        suffix += 1
    used_ids.add(cid)
    params = _coerce_custom_params(kind, raw.get("params"))
    label = str(raw.get("label") or "").strip() or suggest_custom_label(kind, params)
    color_text = str(raw.get("color") or "").strip()
    color = (
        color_text.upper()
        if _LINE_COLOR_HEX_RE.match(color_text)
        else custom_indicator_default_color(index)
    )
    style = str(raw.get("style") or ("dots" if kind == "psar" else "line")).strip().lower()
    if style not in {"line", "dots"}:
        style = "line"
    return {
        "id": cid,
        "kind": kind,
        "label": label,
        "params": params,
        "enabled": bool(raw.get("enabled", True)),
        "color": color,
        "style": style,
        "panel": custom_indicator_panel(kind),
        "pane": custom_indicator_pane(kind),
    }


def new_custom_indicator(
    kind: str,
    params: dict[str, Any] | None = None,
    *,
    existing: object = (),
    label: str | None = None,
    color: str | None = None,
) -> dict[str, Any]:
    """构造一条待加入配置的新指标；kind 必须来自指标库。"""
    normalized = str(kind or "").strip().lower()
    item = _LIBRARY_BY_KIND.get(normalized)
    if item is None:
        raise ValueError(f"指标库里没有 {kind!r}")
    used = {
        str(entry.get("id") or "")
        for entry in (existing or [])
        if isinstance(entry, dict)
    }
    raw = {
        "kind": normalized,
        "label": label or suggest_custom_label(normalized, params),
        "params": dict(params or {}),
        "enabled": True,
        "color": color or "",
    }
    created = _normalize_custom_item(raw, len(used), used)
    assert created is not None
    created["style"] = "dots" if normalized == "psar" else "line"
    return created


def default_indicator_color(key: str) -> str:
    """给指标线分配默认颜色；与 K 线绘制使用的固定色/动态色相保持一致。"""
    explicit = _FIXED_LINE_COLORS.get(key.upper())
    if explicit:
        return explicit
    period = None
    upper = key.upper()
    if upper.startswith("EMA") and upper[3:].isdigit():
        period = int(upper[3:])
    elif upper.startswith("MA") and upper[2:].isdigit():
        period = int(upper[2:])
    if period is None:
        return "#4DA3FF"
    hue = ((period * 137.508) % 360.0) / 360.0
    red, green, blue = colorsys.hls_to_rgb(hue, 0.64, 0.78)
    return f"#{int(red * 255):02X}{int(green * 255):02X}{int(blue * 255):02X}"


def _normalize_line_color(value: object, key: str) -> str:
    text = str(value or "").strip()
    if _LINE_COLOR_HEX_RE.match(text):
        return text.upper()
    return default_indicator_color(key)


def _default_role_lines(roles: tuple[tuple[str, str, str, str], ...]) -> list[dict[str, Any]]:
    return [
        {
            "role": role,
            "label": name,
            "enabled": False,
            "color": default_indicator_color(color_key),
        }
        for role, name, color_key, _label in roles
    ]


def default_indicator_config(cfg: object = None) -> dict[str, Any]:
    """默认指标设置：MA 默认开 4 条，EMA/BOLL 与新增主图指标默认关闭。"""
    ema_periods: set[int] = set(_EMA_STATIC_PERIODS)
    for option in indicator_options_for_cfg(cfg):
        if option.group == "EMA" and option.key[3:].isdigit():
            ema_periods.add(int(option.key[3:]))
    return {
        "MA": {
            "lines": [
                {
                    "enabled": period in _MA_DEFAULT_ENABLED,
                    "period": period,
                    "color": default_indicator_color(f"MA{period}"),
                }
                for period in _MA_DEFAULT_PERIODS
            ]
        },
        "EMA": {
            "lines": [
                {
                    "enabled": False,
                    "period": period,
                    "color": default_indicator_color(f"EMA{period}"),
                }
                for period in sorted(ema_periods)
            ]
        },
        "BOLL": {
            "period": _BOLL_PERIOD,
            "std": _BOLL_DEV,
            "lines": [
                {
                    "role": role,
                    "label": name,
                    "enabled": False,
                    "color": default_indicator_color(color_key),
                }
                for role, name, color_key, _label in _BOLL_ROLES
            ],
        },
        "SAR": {
            "step": _SAR_STEP,
            "max": _SAR_MAX,
            "lines": _default_role_lines(_SAR_ROLES),
        },
        "KC": {
            "ema": _KC_EMA,
            "atr": _KC_ATR,
            "mult": _KC_MULT,
            "lines": _default_role_lines(_KC_ROLES),
        },
        "DC": {
            "period": _DC_PERIOD,
            "lines": _default_role_lines(_DC_ROLES),
        },
        "ST": {
            "period": _ST_PERIOD,
            "mult": _ST_MULT,
            "lines": _default_role_lines(_ST_ROLES),
        },
        "ICH": {
            "tenkan": _ICH_TENKAN,
            "kijun": _ICH_KIJUN,
            "senkou_b": _ICH_SENKOU_B,
            "lines": _default_role_lines(_ICH_ROLES),
        },
        "custom": [],
        "sub": _default_sub_indicators(),
        "selected_sub": "VOL",
    }


def normalize_indicator_config(
    raw: object,
    cfg: object = None,
) -> dict[str, Any]:
    """把界面/JSON 读回的指标配置收成合法结构；损坏部分回退默认。"""
    base = default_indicator_config(cfg)
    if not isinstance(raw, dict):
        return base
    result = copy.deepcopy(base)

    for group in ("MA", "EMA"):
        section = raw.get(group)
        if not isinstance(section, dict):
            continue
        lines_raw = section.get("lines")
        if not isinstance(lines_raw, list):
            continue
        parsed: list[dict[str, Any]] = []
        seen: set[int] = set()
        for item in lines_raw:
            if not isinstance(item, dict):
                continue
            period = _as_period(item.get("period"))
            if period is None or period in seen:
                continue
            seen.add(period)
            key = f"{group}{period}"
            parsed.append(
                {
                    "enabled": bool(item.get("enabled", True)),
                    "period": period,
                    "color": _normalize_line_color(item.get("color"), key),
                }
            )
        if parsed:
            parsed.sort(key=lambda row: int(row["period"]))
            result[group]["lines"] = parsed

    # 旧配置没有记录后来策略新增的 EMA 周期时，补成未勾选行，保持指标列表完整。
    existing_ema = {int(row["period"]) for row in result["EMA"]["lines"]}
    for row in base["EMA"]["lines"]:
        if int(row["period"]) not in existing_ema:
            result["EMA"]["lines"].append(
                {
                    "enabled": False,
                    "period": int(row["period"]),
                    "color": str(row["color"]),
                }
            )
    result["EMA"]["lines"].sort(key=lambda row: int(row["period"]))

    boll_raw = raw.get("BOLL")
    if isinstance(boll_raw, dict):
        period = _as_period(boll_raw.get("period"))
        if period is not None and period >= 2:
            result["BOLL"]["period"] = period
        elif period == 1:
            result["BOLL"]["period"] = 2
        try:
            std = float(boll_raw.get("std", boll_raw.get("dev", result["BOLL"]["std"])))
        except (TypeError, ValueError):
            std = result["BOLL"]["std"]
        if 0.1 <= std <= 20.0:
            result["BOLL"]["std"] = round(std, 3)
        lines_raw = boll_raw.get("lines")
        if isinstance(lines_raw, list):
            by_role = {
                str(item.get("role") or ""): item
                for item in lines_raw
                if isinstance(item, dict)
            }
            for index, (role, name, color_key, _label) in enumerate(_BOLL_ROLES):
                item = by_role.get(role)
                if item is None:
                    continue
                result["BOLL"]["lines"][index] = {
                    "role": role,
                    "label": name,
                    "enabled": bool(item.get("enabled", False)),
                    "color": _normalize_line_color(item.get("color"), color_key),
                }

    for group in _EXTRA_GROUPS:
        _normalize_extra_group(result, raw, group)
    custom_raw = raw.get("custom")
    migrated_subs: list[dict[str, Any]] = []
    if isinstance(custom_raw, list):
        used_ids = set()
        normalized_custom: list[dict[str, Any]] = []
        for index, item in enumerate(custom_raw):
            if not isinstance(item, dict):
                continue
            normalized_item = _normalize_custom_item(item, index, used_ids)
            if normalized_item is None:
                continue
            if normalized_item.get("panel") == "sub":
                # 兼容 74.23.0：旧版通过「添加指标」加进来的副图单指标改挂到副图列表。
                migrated_subs.append(
                    {
                        "id": normalized_item["id"],
                        "kind": normalized_item["kind"],
                        "label": normalized_item["label"],
                        "enabled": normalized_item["enabled"],
                        "params": normalized_item["params"],
                        "lines": [
                            {
                                "key": f"SUB_{normalized_item['kind'].upper()}",
                                "label": normalized_item["label"],
                                "enabled": True,
                                "color": normalized_item["color"],
                                "style": normalized_item["style"],
                                "source_kind": "",
                            }
                        ],
                    }
                )
            else:
                normalized_custom.append(normalized_item)
        result["custom"] = normalized_custom
    sub_raw = raw.get("sub")
    used_sub_ids: set[str] = set()
    normalized_sub: list[dict[str, Any]] = []
    if isinstance(sub_raw, list):
        for index, item in enumerate(sub_raw):
            if not isinstance(item, dict):
                continue
            normalized_sub_item = _normalize_sub_item(item, index, used_sub_ids)
            if normalized_sub_item is not None:
                normalized_sub.append(normalized_sub_item)
    else:
        for index, item in enumerate(_default_sub_indicators()):
            normalized_sub_item = _normalize_sub_item(item, index, used_sub_ids)
            if normalized_sub_item is not None:
                normalized_sub.append(normalized_sub_item)
    for index, item in enumerate(migrated_subs):
        normalized_sub_item = _normalize_sub_item(item, index + len(normalized_sub), used_sub_ids)
        if normalized_sub_item is not None:
            normalized_sub.append(normalized_sub_item)
    result["sub"] = normalized_sub
    selected_sub = str(raw.get("selected_sub") or "").strip()
    enabled_ids = [
        str(item.get("id") or "")
        for item in normalized_sub
        if item.get("enabled")
    ]
    if selected_sub not in enabled_ids:
        selected_sub = enabled_ids[0] if enabled_ids else ""
    result["selected_sub"] = selected_sub
    return result


def _normalize_extra_group(
    result: dict[str, Any],
    raw: dict[str, Any],
    group: str,
) -> None:
    section_raw = raw.get(group)
    if not isinstance(section_raw, dict):
        return
    section = result[group]
    for field, kind, low, high, fallback in _EXTRA_PARAM_RULES[group]:
        try:
            value = float(section_raw.get(field, fallback))
        except (TypeError, ValueError):
            value = float(fallback)
        if not math.isfinite(value):
            value = float(fallback)
        value = max(low, min(high, value))
        section[field] = int(round(value)) if kind is int else round(value, 3)
    lines_raw = section_raw.get("lines")
    if not isinstance(lines_raw, list):
        return
    by_role = {
        str(item.get("role") or ""): item
        for item in lines_raw
        if isinstance(item, dict)
    }
    for index, (role, name, color_key, _legend) in enumerate(_ROLE_GROUPS[group]):
        item = by_role.get(role)
        if item is None:
            continue
        section["lines"][index] = {
            "role": role,
            "label": name,
            "enabled": bool(item.get("enabled", False)),
            "color": _normalize_line_color(item.get("color"), color_key),
        }


def apply_indicator_keys(
    config: object,
    keys: object,
    cfg: object = None,
) -> dict[str, Any]:
    """在保留颜色/参数/额外行的情况下，按旧版指标键集合开关指标。"""
    result = normalize_indicator_config(config, cfg)
    wanted = set(normalize_indicator_keys(keys))
    for group in ("MA", "EMA"):
        wanted_periods = {
            int(key[len(group) :])
            for key in wanted
            if key.startswith(group) and key[len(group) :].isdigit()
            and _valid_dynamic_key(key)
        }
        lines = result[group]["lines"]
        existing = {int(row["period"]) for row in lines}
        for period in sorted(wanted_periods - existing):
            lines.append(
                {
                    "enabled": True,
                    "period": period,
                    "color": default_indicator_color(f"{group}{period}"),
                }
            )
        for row in lines:
            row["enabled"] = int(row["period"]) in wanted_periods
        lines.sort(key=lambda row: int(row["period"]))
    for group in ("BOLL", *_EXTRA_GROUPS):
        on = group in wanted
        for row in result[group]["lines"]:
            row["enabled"] = on
    return result


def config_from_indicator_keys(keys: object, cfg: object = None) -> dict[str, Any]:
    return apply_indicator_keys(default_indicator_config(cfg), keys, cfg)


def selected_indicator_keys(config: object) -> tuple[str, ...]:
    """从配置推导旧版指标键（MA5、EMA12、BOLL），保持兼容接口与持久化。"""
    if not isinstance(config, dict):
        return ()
    keys: list[str] = []
    for group in ("MA", "EMA"):
        section = config.get(group)
        lines = section.get("lines") if isinstance(section, dict) else None
        if not isinstance(lines, list):
            continue
        for row in lines:
            if not isinstance(row, dict) or not row.get("enabled"):
                continue
            period = _as_period(row.get("period"))
            if period is not None:
                keys.append(f"{group}{period}")
    for group in ("BOLL", *_EXTRA_GROUPS):
        section = config.get(group)
        lines = section.get("lines") if isinstance(section, dict) else None
        if isinstance(lines, list) and any(
            isinstance(row, dict) and row.get("enabled") for row in lines
        ):
            keys.append(group)
    return normalize_indicator_keys(keys)


def selected_indicator_labels(config: object) -> tuple[str, ...]:
    """按钮图例/悬浮提示用的已启用线名称。"""
    if not isinstance(config, dict):
        return ()
    labels: list[str] = []
    for group in ("MA", "EMA"):
        section = config.get(group)
        lines = section.get("lines") if isinstance(section, dict) else None
        if isinstance(lines, list):
            for row in lines:
                if isinstance(row, dict) and row.get("enabled"):
                    period = _as_period(row.get("period"))
                    if period is not None:
                        labels.append(f"{group}{period}")
    for group, roles in _ROLE_GROUPS.items():
        section = config.get(group)
        lines = section.get("lines") if isinstance(section, dict) else None
        if not isinstance(lines, list):
            continue
        name_by_role = {role: legend for role, _name, _key, legend in roles}
        for row in lines:
            if isinstance(row, dict) and row.get("enabled"):
                role = str(row.get("role") or "")
                if role in name_by_role:
                    labels.append(name_by_role[role])
    custom = config.get("custom")
    if isinstance(custom, list):
        for item in custom:
            if isinstance(item, dict) and item.get("enabled"):
                label = str(item.get("label") or "").strip()
                if label:
                    labels.append(label)
    return tuple(labels)


def _extra_group_lines(
    group: str,
    section: dict[str, Any],
    ohlc: pd.DataFrame,
    slots: pd.Index,
) -> list[IndicatorLine]:
    """计算 SAR / KC / DC / ST 中已启用角色的线，并按时间槽对齐。"""
    if len(ohlc) == 0:
        return []
    high = ohlc["high"]
    low = ohlc["low"]
    close = ohlc["close"]
    style = "line"
    if group == "SAR":
        sar, bull = parabolic_sar_series(
            high,
            low,
            close,
            af_step=float(section.get("step", _SAR_STEP)),
            af_max=float(section.get("max", _SAR_MAX)),
        )
        bull_mask = bull.fillna(False).astype(bool)
        values_by_role = {"up": sar.where(bull_mask), "down": sar.where(~bull_mask)}
        style = "dots"
    elif group == "KC":
        middle, upper, lower = keltner_channel(
            high,
            low,
            close,
            ema_period=int(section.get("ema", _KC_EMA)),
            atr_period=int(section.get("atr", _KC_ATR)),
            mult=float(section.get("mult", _KC_MULT)),
        )
        values_by_role = {"mid": middle, "up": upper, "low": lower}
    elif group == "DC":
        upper, lower = donchian_channel(
            high,
            low,
            period=int(section.get("period", _DC_PERIOD)),
        )
        values_by_role = {"mid": (upper + lower) / 2.0, "up": upper, "low": lower}
    elif group == "ST":
        line, direction = supertrend(
            high,
            low,
            close,
            period=int(section.get("period", _ST_PERIOD)),
            multiplier=float(section.get("mult", _ST_MULT)),
        )
        values_by_role = {"up": line.where(direction > 0), "down": line.where(direction < 0)}
    else:  # ICH
        result = ichimoku(
            high,
            low,
            close,
            tenkan_period=int(section.get("tenkan", _ICH_TENKAN)),
            kijun_period=int(section.get("kijun", _ICH_KIJUN)),
            senkou_b_period=int(section.get("senkou_b", _ICH_SENKOU_B)),
        )
        values_by_role = {
            "tenkan": result.tenkan,
            "kijun": result.kijun,
            "senkou_a": result.senkou_a,
            "senkou_b": result.senkou_b,
            "chikou": result.chikou,
        }
    configured = {
        str(row.get("role") or ""): row
        for row in (section.get("lines") or [])
        if isinstance(row, dict)
    }
    out: list[IndicatorLine] = []
    for role, _name, color_key, legend in _ROLE_GROUPS[group]:
        row = configured.get(role)
        if not row or not row.get("enabled"):
            continue
        out.append(
            IndicatorLine(
                color_key,
                legend,
                _aligned(values_by_role[role], slots),
                str(row.get("color") or default_indicator_color(color_key)),
                style,
            )
        )
    return out


def _sub_item_series_values(
    item: dict[str, Any],
    bars: pd.DataFrame,
) -> dict[str, pd.Series]:
    """算一条副图指标的各输出线，返回 key -> 原始序列（索引同 bars）。"""
    kind = str(item.get("kind") or "").strip().lower()
    params = dict(item.get("params") or {})
    if kind == "volume":
        return {"VOL": pd.to_numeric(bars["volume"], errors="coerce")}
    if kind == "oi":
        if "oi" in bars.columns:
            return {"OI": pd.to_numeric(bars["oi"], errors="coerce")}
        return {"OI": pd.Series(float("nan"), index=bars.index, dtype=float)}
    values_by_key: dict[str, pd.Series] = {}
    for line in item.get("lines") or []:
        if not isinstance(line, dict):
            continue
        if not line.get("enabled", True):
            continue
        key = str(line.get("key") or "")
        source_kind = str(line.get("source_kind") or "").strip().lower()
        if not source_kind:
            source_kind = kind
        if source_kind == "__kdj_j":
            k_values = compute_indicator_values("stoch_k", params, bars)
            d_values = compute_indicator_values("stoch_d", params, bars)
            values_by_key[key] = 3.0 * k_values - 2.0 * d_values
            continue
        if source_kind == "volume":
            values_by_key[key] = pd.to_numeric(bars["volume"], errors="coerce")
        elif source_kind == "oi":
            if "oi" in bars.columns:
                values_by_key[key] = pd.to_numeric(bars["oi"], errors="coerce")
        else:
            values_by_key[key] = compute_indicator_values(source_kind, params, bars)
    return values_by_key


def compute_sub_indicator_lines(
    series: ChartSeries | None,
    config: object,
) -> tuple[str, list[IndicatorLine]]:
    """计算下拉当前选中的副图指标，返回 (副图标题, 线列表)。"""
    if series is None or len(series.slots) == 0:
        return "", []
    item = resolve_sub_indicator(config)
    if item is None:
        return "", []
    label = str(item.get("label") or item.get("kind") or "副图")
    present = series.present.to_numpy(dtype=bool)
    bars = series.bars.iloc[present]
    if len(bars) == 0:
        return label, []
    try:
        values_by_key = _sub_item_series_values(item, bars)
    except Exception as exc:  # 参数不合法时该副图留空，不影响主图
        logger.warning("副图指标 {} 计算失败：{}", label, exc)
        return label, []
    slots = series.slots
    lines: list[IndicatorLine] = []
    for line in item.get("lines") or []:
        if not isinstance(line, dict) or not line.get("enabled", True):
            continue
        key = str(line.get("key") or "")
        values = values_by_key.get(key)
        if values is None:
            continue
        lines.append(
            IndicatorLine(
                key,
                str(line.get("label") or key),
                _aligned(values, slots),
                str(line.get("color") or custom_indicator_default_color(0)),
                str(line.get("style") or "line"),
                "sub",
                label,
            )
        )
    return label, lines


def compute_indicator_lines_for_config(
    series: ChartSeries | None,
    config: object,
) -> list[IndicatorLine]:
    """按指标设置窗口的配置计算叠加线，颜色与参数随各行配置生效。"""
    if series is None or len(series.slots) == 0:
        return []
    normalized = normalize_indicator_config(config)
    present = series.present.to_numpy(dtype=bool)
    bars = series.bars.iloc[present]
    if len(bars) == 0:
        return []
    close = pd.to_numeric(bars["close"], errors="coerce").dropna()
    if len(close) == 0:
        return []
    slots = series.slots
    lines: list[IndicatorLine] = []
    for group, exponential in (("MA", False), ("EMA", True)):
        for row in normalized[group]["lines"]:
            if not row.get("enabled"):
                continue
            period = int(row["period"])
            key = f"{group}{period}"
            values = _moving_average(close, period, exponential=exponential)
            lines.append(
                IndicatorLine(
                    key,
                    key,
                    _aligned(values, slots),
                    str(row.get("color") or default_indicator_color(key)),
                )
            )
    boll = normalized["BOLL"]
    boll_lines = boll["lines"]
    if any(row.get("enabled") for row in boll_lines):
        middle, upper, lower = bollinger_bands(
            close, int(boll["period"]), float(boll["std"])
        )
        values_by_role = {"mid": middle, "up": upper, "low": lower}
        for index, (role, name, color_key, legend_label) in enumerate(_BOLL_ROLES):
            row = boll_lines[index]
            if not row.get("enabled"):
                continue
            lines.append(
                IndicatorLine(
                    color_key,
                    legend_label,
                    _aligned(values_by_role[role], slots),
                    str(row.get("color") or default_indicator_color(color_key)),
                )
            )
    enabled_extra = [
        group
        for group in _EXTRA_GROUPS
        if any(row.get("enabled") for row in normalized[group]["lines"])
    ]
    if enabled_extra:
        ohlc = bars[["high", "low", "close"]].apply(pd.to_numeric, errors="coerce").dropna()
        for group in enabled_extra:
            lines.extend(_extra_group_lines(group, normalized[group], ohlc, slots))
    for item in normalized.get("custom") or []:
        if not item.get("enabled"):
            continue
        try:
            values = compute_indicator_values(item["kind"], item["params"], bars)
        except Exception as exc:  # 用户参数不合法时跳过这一条，不影响其他指标
            logger.warning("图表自定义指标 {} 计算失败：{}", item.get("label"), exc)
            continue
        lines.append(
            IndicatorLine(
                f"CUSTOM_{item['id']}",
                str(item["label"]),
                _aligned(values, slots),
                str(item["color"]),
                str(item.get("style") or "line"),
                str(item.get("panel") or "main"),
                str(item.get("pane") or ""),
            )
        )
    return lines


def compute_indicator_lines(
    series: ChartSeries | None,
    keys: object,
) -> list[IndicatorLine]:
    """按选中指标计算叠加线；结果与 series.slots 等长，可直接按槽位下标绘制。"""
    if series is None or len(series.slots) == 0:
        return []
    selected = normalize_indicator_keys(keys)
    if not selected:
        return []
    present = series.present.to_numpy(dtype=bool)
    bars = series.bars.iloc[present]
    if len(bars) == 0:
        return []
    close = pd.to_numeric(bars["close"], errors="coerce").dropna()
    if len(close) == 0:
        return []
    slots = series.slots
    lines: list[IndicatorLine] = []
    for key in selected:
        if key.startswith("MA"):
            period = max(1, int(key[2:]))
            values = _moving_average(close, period, exponential=False)
            lines.append(IndicatorLine(key, key, _aligned(values, slots)))
        elif key.startswith("EMA"):
            period = max(1, int(key[3:]))
            values = _moving_average(close, period, exponential=True)
            lines.append(IndicatorLine(key, key, _aligned(values, slots)))
        elif key == "BOLL":
            middle, upper, lower = bollinger_bands(close, _BOLL_PERIOD, _BOLL_DEV)
            lines.extend(
                [
                    IndicatorLine("BOLL_MID", "BOLL中", _aligned(middle, slots)),
                    IndicatorLine("BOLL_UP", "BOLL上", _aligned(upper, slots)),
                    IndicatorLine("BOLL_LOW", "BOLL下", _aligned(lower, slots)),
                ]
            )
        elif key in _EXTRA_GROUPS:
            section = default_indicator_config()[key]
            for row in section["lines"]:
                row["enabled"] = True
            ohlc = bars[["high", "low", "close"]].apply(pd.to_numeric, errors="coerce").dropna()
            lines.extend(_extra_group_lines(key, section, ohlc, slots))
    return lines
