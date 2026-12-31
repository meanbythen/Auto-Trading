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

from src.data.chart_timeline import ChartSeries
from src.indicators.channel import (
    bollinger_bands,
    donchian_channel,
    ichimoku,
    keltner_channel,
)
from src.strategy.indicators import parabolic_sar_series, supertrend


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
