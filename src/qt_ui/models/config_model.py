"""交易配置页的数据读写：组合级字段与策略腿。"""

from __future__ import annotations

import copy
from typing import Any

from src.strategy.leg_config import derive_from_legs, normalize_strategy_legs, prune_leg_modules

SIZING_LABELS = {"risk_pct": "按风险比例", "fixed": "固定手数"}
STOP_MODE_LABELS = {"touch": "触及即止损", "close": "收盘价确认"}


def sessions_to_text(sessions: Any) -> str:
    parts: list[str] = []
    for item in sessions or []:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            parts.append(f"{item[0]}-{item[1]}")
        elif isinstance(item, str) and item.strip():
            parts.append(item.strip())
    return ", ".join(parts)


def text_to_sessions(text: str) -> list[list[str]]:
    out: list[list[str]] = []
    for chunk in str(text or "").replace("；", ",").replace(";", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "-" in chunk:
            start, end = chunk.split("-", 1)
            start, end = start.strip(), end.strip()
        else:
            start = end = chunk
        if start and end:
            out.append([start, end])
    return out


def text_to_clocks(text: str) -> list[str]:
    """清仓时刻是单个时刻列表，不做区间拆分。"""
    out: list[str] = []
    for chunk in str(text or "").replace("；", ",").replace(";", ",").split(","):
        item = chunk.strip()
        if item and item not in out:
            out.append(item)
    return out


def read_combo(cfg: dict[str, Any]) -> dict[str, Any]:
    risk = cfg.get("risk") or {}
    schedule = cfg.get("schedule") or {}
    strategy = cfg.get("strategy") or {}
    live = (cfg.get("live") or {}).get("multi_symbol") or {}
    generic = strategy.get("generic_stop") if isinstance(strategy.get("generic_stop"), dict) else {}
    return {
        "source": str((cfg.get("data") or {}).get("source") or "akshare"),
        "scan_interval": int(schedule.get("scan_interval_sec") or live.get("scan_interval_sec") or 30),
        "capital": float(risk.get("capital") or 1_000_000),
        "max_daily_loss": float(risk.get("max_daily_loss") or 0),
        "sessions": sessions_to_text(schedule.get("trading_sessions")),
        "allow_live": bool(live.get("allow_live")),
        "stop_mode": str(strategy.get("stop_mode") or "close"),
        "generic_stop_kind": str(generic.get("kind") or "off"),
        "generic_lookback": int(generic.get("lookback") or 20),
        "generic_atr_period": int(generic.get("atr_period") or 14),
        "generic_atr_mult": float(generic.get("atr_mult") or 2.0),
        "generic_sar_step": float(generic.get("sar_af_step") or 0.02),
        "flatten_times": sessions_to_text(strategy.get("flatten_times")),
        "flatten_at_close": bool(strategy.get("flatten_at_close")),
    }


def apply_combo(cfg: dict[str, Any], values: dict[str, Any]) -> None:
    data = cfg.setdefault("data", {})
    if isinstance(data, dict):
        data["source"] = str(values.get("source") or "akshare")
    schedule = cfg.setdefault("schedule", {})
    if isinstance(schedule, dict):
        schedule["scan_interval_sec"] = int(values.get("scan_interval") or 30)
        sessions = text_to_sessions(str(values.get("sessions") or ""))
        if sessions:
            schedule["trading_sessions"] = sessions
    risk = cfg.setdefault("risk", {})
    if isinstance(risk, dict):
        risk["capital"] = float(values.get("capital") or 0)
        risk["max_daily_loss"] = float(values.get("max_daily_loss") or 0)
    live = cfg.setdefault("live", {})
    if isinstance(live, dict):
        multi = live.setdefault("multi_symbol", {})
        if isinstance(multi, dict):
            multi["allow_live"] = bool(values.get("allow_live"))
    strategy = cfg.setdefault("strategy", {})
    if isinstance(strategy, dict):
        strategy["stop_mode"] = str(values.get("stop_mode") or "close")
        strategy["generic_stop"] = {
            "kind": str(values.get("generic_stop_kind") or "off"),
            "lookback": int(values.get("generic_lookback") or 20),
            "atr_period": int(values.get("generic_atr_period") or 14),
            "atr_mult": float(values.get("generic_atr_mult") or 2.0),
            "sar_af_step": float(values.get("generic_sar_step") or 0.02),
        }
        flatten_times = text_to_clocks(str(values.get("flatten_times") or ""))
        if flatten_times:
            strategy["flatten_times"] = flatten_times
        strategy["flatten_at_close"] = bool(values.get("flatten_at_close"))


def validate_legs(legs: list[dict[str, Any]]) -> str:
    if not legs:
        return "至少要有一条策略腿。"
    seen: set[str] = set()
    for leg in legs:
        symbol = str(leg.get("symbol") or "").strip()
        if not symbol:
            return "策略腿的合约不能为空，请填写或删掉这一条。"
        if symbol.lower() in seen:
            return f"合约 {symbol} 重复，同一合约只能有一条策略腿。"
        seen.add(symbol.lower())
        if not str(leg.get("engine") or "").strip():
            return f"策略腿 {symbol} 还没有选择策略。"
    return ""


def build_cfg(base: dict[str, Any], combo: dict[str, Any], legs: list[dict[str, Any]]) -> dict[str, Any]:
    cfg = copy.deepcopy(base)
    apply_combo(cfg, combo)
    cleaned = []
    for leg in legs:
        item = copy.deepcopy(leg)
        item["modules"] = prune_leg_modules(item.get("modules"))
        cleaned.append(item)
    st = cfg.setdefault("strategy", {})
    if isinstance(st, dict):
        st["legs"] = cleaned
    derive_from_legs(cfg)
    normalize_strategy_legs(cfg)
    return cfg
