"""交易配置页的数据读写：组合级字段与策略腿。"""

from __future__ import annotations

import copy
from typing import Any

from src.strategy.leg_config import derive_from_legs, normalize_strategy_legs, prune_leg_modules

SIZING_LABELS = {"risk_pct": "按风险比例", "fixed": "固定手数"}
STOP_MODE_LABELS = {"touch": "触及即止损", "close": "收盘价确认"}


def text_to_clocks(text: str) -> list[str]:
    """清仓时刻是单个时刻列表，不做区间拆分。"""
    out: list[str] = []
    for chunk in str(text or "").replace("；", ",").replace(";", ",").split(","):
        item = chunk.strip()
        if item and item not in out:
            out.append(item)
    return out


def _as_float(value: Any, fallback: float) -> float:
    """0 是有效值（表示关闭），不能用 or 兜底。"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(fallback)


def _rollover_choice(cfg: dict[str, Any]) -> str:
    """界面只有两项：不接仓，或把旧仓映射到新合约。"""
    from src.backtest.rollover_map import rollover_map_mode

    return "signal" if rollover_map_mode(cfg) == "signal" else "notional"


def read_combo(cfg: dict[str, Any]) -> dict[str, Any]:
    schedule = cfg.get("schedule") or {}
    strategy = cfg.get("strategy") or {}
    live = (cfg.get("live") or {}).get("multi_symbol") or {}
    trade = cfg.get("trade") or {}
    risk = cfg.get("risk") or {}
    runtime = cfg.get("runtime") or {}
    generic = strategy.get("generic_stop") if isinstance(strategy.get("generic_stop"), dict) else {}
    return {
        "source": str((cfg.get("data") or {}).get("source") or "akshare"),
        "scan_interval": int(schedule.get("scan_interval_sec") or 30),
        # 定时启动时刻。空列表 = 不自动启动。
        "login_times": [str(x) for x in (schedule.get("login_times") or [])],
        "allow_live": bool(live.get("allow_live")),
        "trade_volume": int(trade.get("volume") or 1),
        "option_live_enabled": bool(trade.get("option_live_enabled")),
        "entry_mode": str(strategy.get("entry_mode") or "close"),
        "session_scope": str(schedule.get("session_scope") or "all"),
        "sizing_mode": str(risk.get("sizing_mode") or "risk_pct"),
        "capital": float(risk.get("capital") or 0.0),
        "universe_table": str(risk.get("universe_table") or risk.get("margin_table") or ""),
        "stop_mode": str(strategy.get("stop_mode") or "close"),
        "generic_stop_kind": str(generic.get("kind") or "off"),
        "generic_lookback": int(generic.get("lookback") or 20),
        "generic_atr_period": int(generic.get("atr_period") or 14),
        "generic_atr_mult": float(generic.get("atr_mult") or 2.0),
        "generic_sar_start": float(generic.get("sar_af_start") or 0.02),
        "generic_sar_step": float(generic.get("sar_af_step") or 0.02),
        "generic_sar_max": float(generic.get("sar_af_max") or 0.2),
        "generic_be_atr_mult": float(generic.get("be_atr_mult") or 1.0),
        "flatten_times": [str(x) for x in (strategy.get("flatten_times") or [])],
        "flatten_at_close": bool(strategy.get("flatten_at_close")),
        "auto_shutdown": bool(runtime.get("auto_shutdown_after_close")),
        # 没写、或写成等手数/等风险时，界面仍显示「旧仓映射」。只有 signal 才是不接仓。
        "rollover_map": _rollover_choice(cfg),
        "max_entry_slip_atr": _as_float(trade.get("max_entry_slip_atr"), 0.5),
        "max_entry_slip_points": _as_float(trade.get("max_entry_slip_points"), 0.0),
        # 开盘闸门：默认不等硬性K、跳空 2 倍开盘前 ATR；0=关掉对应项。
        "open_wait_signal_bars": int(trade.get("open_wait_signal_bars", 0) or 0),
        "skip_open_gap_atr_mult": _as_float(trade.get("skip_open_gap_atr_mult"), 2.0),
    }


def apply_combo(cfg: dict[str, Any], values: dict[str, Any]) -> None:
    from src.strategy.session_scope import normalize_scope
    from src.strategy.types import normalize_entry_mode

    data = cfg.setdefault("data", {})
    if isinstance(data, dict):
        data["source"] = str(values.get("source") or "akshare")
    schedule = cfg.setdefault("schedule", {})
    if isinstance(schedule, dict):
        schedule["scan_interval_sec"] = int(values.get("scan_interval") or 30)
        # 只有本页带了这一项才写回，避免别的页面保存时把定时启动清空。
        if "login_times" in values:
            schedule["login_times"] = [
                str(item).strip()
                for item in (values.get("login_times") or [])
                if str(item).strip()
            ]
        # 真实时段仍由「品种与合约.xlsx」决定；这里只存「全时段/日盘/夜盘」这一层开关。
        if "session_scope" in values:
            schedule["session_scope"] = normalize_scope(values.get("session_scope"))
    live = cfg.setdefault("live", {})
    if isinstance(live, dict):
        multi = live.setdefault("multi_symbol", {})
        if isinstance(multi, dict):
            multi["allow_live"] = bool(values.get("allow_live"))
    strategy = cfg.setdefault("strategy", {})
    if isinstance(strategy, dict):
        if "entry_mode" in values:
            strategy["entry_mode"] = normalize_entry_mode(values.get("entry_mode"))
        strategy["stop_mode"] = str(values.get("stop_mode") or "close")
        # 合并写回：只改面板上的键，保留没暴露的通用止损参数。
        generic = strategy.get("generic_stop")
        merged = copy.deepcopy(generic) if isinstance(generic, dict) else {}
        for key, cast in (
            ("generic_stop_kind", ("kind", str, "off")),
            ("generic_lookback", ("lookback", int, 20)),
            ("generic_atr_period", ("atr_period", int, 14)),
            ("generic_atr_mult", ("atr_mult", float, 2.0)),
            ("generic_sar_start", ("sar_af_start", float, 0.02)),
            ("generic_sar_step", ("sar_af_step", float, 0.02)),
            ("generic_sar_max", ("sar_af_max", float, 0.2)),
            ("generic_be_atr_mult", ("be_atr_mult", float, 1.0)),
        ):
            if key not in values:
                continue
            name, cast_fn, default = cast
            raw = values.get(key)
            if raw is None:
                merged[name] = default
                continue
            try:
                merged[name] = cast_fn(raw)
            except (TypeError, ValueError):
                merged[name] = default
        strategy["generic_stop"] = merged
        if "flatten_times" in values:
            raw_times = values.get("flatten_times")
            if isinstance(raw_times, str):
                times = text_to_clocks(raw_times)
            elif isinstance(raw_times, (list, tuple)):
                times = [str(x).strip() for x in raw_times if str(x).strip()]
            else:
                times = []
            strategy["flatten_times"] = times
        strategy["flatten_at_close"] = bool(values.get("flatten_at_close"))
    backtest = cfg.setdefault("backtest", {})
    if isinstance(backtest, dict) and "rollover_map" in values:
        # 只改这一项，回测页自己的日期、滑点、是否换月都留着。
        mode = str(values.get("rollover_map") or "notional").strip().lower()
        backtest["rollover_map"] = "signal" if mode == "signal" else "notional"
    risk = cfg.setdefault("risk", {})
    if isinstance(risk, dict):
        if "sizing_mode" in values:
            mode = str(values.get("sizing_mode") or "risk_pct").strip().lower()
            risk["sizing_mode"] = "fixed" if mode == "fixed" else "risk_pct"
        if "universe_table" in values:
            table = str(values.get("universe_table") or "").strip()
            if table:
                risk["universe_table"] = table
                # 兼容旧键：两处指向同一张表。
                risk["margin_table"] = table
    runtime = cfg.setdefault("runtime", {})
    if isinstance(runtime, dict) and "auto_shutdown" in values:
        runtime["auto_shutdown_after_close"] = bool(values.get("auto_shutdown"))
    trade = cfg.setdefault("trade", {})
    if isinstance(trade, dict):
        trade["volume"] = max(1, int(values.get("trade_volume") or 1))
        trade["option_live_enabled"] = bool(values.get("option_live_enabled"))
        trade["max_entry_slip_atr"] = _as_float(values.get("max_entry_slip_atr"), 0.5)
        trade["max_entry_slip_points"] = _as_float(values.get("max_entry_slip_points"), 0.0)
        if "open_wait_signal_bars" in values:
            try:
                trade["open_wait_signal_bars"] = max(
                    0, int(values.get("open_wait_signal_bars") or 0)
                )
            except (TypeError, ValueError):
                trade["open_wait_signal_bars"] = 0
        if "skip_open_gap_atr_mult" in values:
            trade["skip_open_gap_atr_mult"] = max(
                0.0, _as_float(values.get("skip_open_gap_atr_mult"), 2.0)
            )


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
