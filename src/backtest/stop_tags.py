"""结构化止损/离场标签。

回测成交只保留自由文本 ``reason_exit`` 时，事后很难按「初始硬止损、趋势逻辑
反转、纯技术触发、浮盈保护、非止损离场」稳定分组。本模块把平仓原因和引擎
元数据归成固定枚举，供成交记录、报告和事后止损评估共同使用。

只做归类，不改任何开平仓价格与成交时点。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

KIND_DISASTER = "disaster"
KIND_TREND_LOGIC = "trend_logic"
KIND_TECHNICAL = "technical"
KIND_PROFIT_PROTECTION = "profit_protection"
KIND_NON_STOP = "non_stop"
KIND_UNKNOWN = "unknown"

STOP_KIND_LABELS: dict[str, str] = {
    KIND_DISASTER: "初始/灾难硬止损",
    KIND_TREND_LOGIC: "趋势逻辑反转止损",
    KIND_TECHNICAL: "纯技术触发止损",
    KIND_PROFIT_PROTECTION: "浮盈保护/跟踪止损",
    KIND_NON_STOP: "非止损离场",
    KIND_UNKNOWN: "未分类",
}

STOP_SUBTYPE_LABELS: dict[str, str] = {
    "dir_cross": "方向均线反交叉",
    "fixed_atr": "初始 ATR 固定止损",
    "fixed_sar": "初始 SAR 固定止损",
    "fixed_ema": "初始止损均线固定止损",
    "fixed_price": "初始固定价格止损",
    "price_stop": "价格止损",
    "box_stop": "开盘箱体结构止损",
    "structure_stop": "结构止损",
    "trail_stop": "移动止损",
    "breakeven": "保本止损",
    "generic_breakeven": "通用保本（浮盈达标后）",
    "generic_chandelier": "通用 Chandelier 吊灯跟踪",
    "generic_sar": "通用 SAR 移动止损",
    "generic_prior_extreme": "通用前高低点止损",
    "generic_stop": "通用止损",
    "sar_flip": "SAR 翻向",
    "stack_break": "短期三线排列破坏",
    "boundary_break": "跌破/站上分界线",
    "slope_exit": "均线倾角不足",
    "band_exit": "布林中轨离场",
    "channel_exit": "通道反向",
    "rsi_exit": "RSI 反向",
    "indicator_reverse": "指标反向",
    "take_profit": "止盈",
    "close_flatten": "收盘清仓",
    "delivery": "交割月离场",
    "rollover": "换月",
    "end_of_backtest": "回测结束强平",
    "reverse": "反手平仓",
    "active_exit": "策略主动离场",
    "other_exit": "其他离场",
}


@dataclass(frozen=True)
class StopTag:
    """平仓事件的稳定分类。"""

    kind: str
    subtype: str
    is_stop: bool

    @property
    def kind_label(self) -> str:
        return STOP_KIND_LABELS.get(self.kind, self.kind or "未分类")

    @property
    def subtype_label(self) -> str:
        return STOP_SUBTYPE_LABELS.get(self.subtype, self.subtype or "未分类")

    def to_dict(self) -> dict[str, Any]:
        return {
            "stop_kind": self.kind,
            "stop_subtype": self.subtype,
            "stop_label": self.kind_label,
            "stop_subtype_label": self.subtype_label,
            "exit_is_stop": self.is_stop,
        }


def stop_kind_label(kind: str, subtype: str = "") -> str:
    """给界面/报告用：优先写子类型，没有子类型就写大类。"""
    if subtype and subtype in STOP_SUBTYPE_LABELS:
        return STOP_SUBTYPE_LABELS[subtype]
    return STOP_KIND_LABELS.get(kind, kind or "未分类")


def _generic_subtype(generic_kind: str, text: str) -> tuple[str, str]:
    code = str(generic_kind or "").strip().lower()
    if not code or code == "off":
        if "保本" in text:
            code = "breakeven"
        elif "吊灯" in text:
            code = "chandelier"
        elif "前高低点" in text or "前高" in text:
            code = "prior_extreme"
        elif "sar" in text.lower():
            code = "sar"
    mapping = {
        "breakeven": "generic_breakeven",
        "chandelier": "generic_chandelier",
        "sar": "generic_sar",
        "prior_extreme": "generic_prior_extreme",
        "nbar": "generic_prior_extreme",
        "donchian": "generic_prior_extreme",
    }
    return KIND_PROFIT_PROTECTION, mapping.get(code, "generic_stop")


def _fixed_subtype(strategy: Any, text: str = "") -> str:
    price_stop = str(getattr(strategy, "price_stop", "") or "").strip().lower()
    upper = text.upper()
    if price_stop == "atr" or "ATR" in upper:
        return "fixed_atr"
    if price_stop == "sar" or "SAR" in upper:
        return "fixed_sar"
    if price_stop == "ema" or "止损均线" in text or "均线" in text:
        return "fixed_ema"
    return "fixed_price"


def classify_exit(
    reason: str | None,
    *,
    meta: dict[str, Any] | None = None,
    generic_kind: str = "",
    strategy: Any = None,
    used_stop: bool = False,
    override: str = "",
) -> StopTag:
    """把一次平仓归到固定止损类别。

    优先使用引擎显式给出的 override/meta，再按平仓原因里的稳定关键词归类；
    最后才退回 ``used_stop`` 与通用主动离场，避免把所有平仓都误算成止损。
    """
    text = str(reason or "")
    box = dict(meta or {})

    # 引擎明确覆盖：反手平仓、回测结束强平、换月等不是止损。
    ov = str(override or "").strip().lower()
    if ov == "reverse" or "反手" in text:
        return StopTag(KIND_NON_STOP, "reverse", False)
    if ov == "end_of_backtest" or "回测结束" in text or "强平" in text:
        return StopTag(KIND_NON_STOP, "end_of_backtest", False)
    if ov == "rollover" or "换月" in text:
        return StopTag(KIND_NON_STOP, "rollover", False)
    if "收盘清仓" in text:
        return StopTag(KIND_NON_STOP, "close_flatten", False)
    if "交割" in text:
        return StopTag(KIND_NON_STOP, "delivery", False)
    if "止盈" in text:
        return StopTag(KIND_NON_STOP, "take_profit", False)

    # 通用止损：由覆盖层触发，按配置/原因细分。
    if box.get("generic_stop") or "通用止损" in text:
        kind, subtype = _generic_subtype(generic_kind, text)
        return StopTag(kind, subtype, True)

    # 浮盈保护：保本、移动/跟踪止损、吊灯。
    if "保本" in text:
        return StopTag(KIND_PROFIT_PROTECTION, "breakeven", True)
    if "吊灯" in text:
        return StopTag(KIND_PROFIT_PROTECTION, "generic_chandelier", True)
    if "移动" in text and "止损" in text:
        return StopTag(KIND_PROFIT_PROTECTION, "trail_stop", True)
    if "跟踪止损" in text:
        return StopTag(KIND_PROFIT_PROTECTION, "trail_stop", True)

    # 趋势逻辑反转：只有大方向均线反交叉算这一层。
    if any(
        key in text
        for key in ("大方向反了", "方向反了", "方向均线反交叉", "反交叉", "死叉", "金叉")
    ):
        return StopTag(KIND_TREND_LOGIC, "dir_cross", True)

    # 纯技术触发：单个指标/短期排列/结构分界线。
    if "排列破坏" in text:
        return StopTag(KIND_TECHNICAL, "stack_break", True)
    if "SAR" in text and ("翻" in text or "翻向" in text):
        return StopTag(KIND_TECHNICAL, "sar_flip", True)
    if "分界线" in text or "结构破了" in text:
        return StopTag(KIND_TECHNICAL, "boundary_break", True)
    if "倾角不够" in text:
        return StopTag(KIND_TECHNICAL, "slope_exit", True)
    if "中轨" in text:
        return StopTag(KIND_TECHNICAL, "band_exit", True)
    if "RSI" in text.upper():
        return StopTag(KIND_TECHNICAL, "rsi_exit", True)
    if any(key in text for key in ("通道", "Donchian", "海龟")):
        return StopTag(KIND_TECHNICAL, "channel_exit", True)
    if any(key in text for key in ("反向", "反转", "翻向")):
        return StopTag(KIND_TECHNICAL, "indicator_reverse", True)

    # 初始/灾难硬止损：开仓时定死、之后不移动的价格/结构线。
    if "开盘箱体" in text:
        return StopTag(KIND_DISASTER, "box_stop", True)
    if box.get("structure_stop"):
        return StopTag(KIND_DISASTER, "structure_stop", True)
    if "固定" in text and "止损" in text:
        return StopTag(KIND_DISASTER, _fixed_subtype(strategy, text), True)
    if "止损" in text:
        return StopTag(KIND_DISASTER, "price_stop", True)
    if used_stop:
        return StopTag(KIND_DISASTER, "price_stop", True)

    if "主动" in text or "离场" in text or "平仓" in text:
        return StopTag(KIND_NON_STOP, "active_exit", False)
    return StopTag(KIND_NON_STOP, "other_exit", False)


__all__ = [
    "KIND_DISASTER",
    "KIND_NON_STOP",
    "KIND_PROFIT_PROTECTION",
    "KIND_TECHNICAL",
    "KIND_TREND_LOGIC",
    "KIND_UNKNOWN",
    "STOP_KIND_LABELS",
    "STOP_SUBTYPE_LABELS",
    "StopTag",
    "classify_exit",
    "stop_kind_label",
]
