"""
策略腿配置：腿 = 合约 + 策略 + 周期 + 该腿自己的策略参数。

功能：把 strategy.legs 读成统一结构；给某条腿生成独立的 cfg；由腿派生旧的全局字段。
原理：全局 strategy 下仍保留各引擎参数节作为“新建腿默认模板”，每条腿的 params
      只快照这些引擎节。运行时用模板节 + 腿节浅合并，缺的新键自动继承模板。
      所有函数只读写字典，不依赖界面，实盘/回测/配置页共用。
"""

from __future__ import annotations

import copy
from typing import Any

from loguru import logger

from src.strategy.params import DEFAULT_ENGINE
from src.strategy.types import config_flag

# 腿参数结构版本；以后要迁移时看这个号。
LEG_PARAMS_VERSION = 1

# 腿级可选模块：缺省表示继承组合全局，出现才覆盖这一条腿。
LEG_MODULE_NAMES = ("risk", "stop", "flatten", "filters")

# 腿级风控只允许覆盖这些字段；capital / max_daily_loss / contracts 永远取组合级。
LEG_RISK_KEYS = {
    "sizing_mode",
    "risk_per_trade_pct",
    "margin_usage_pct",
    "min_volume",
    "ignore_margin_cap",
    "kelly",
    "fixed_volume",
}

LEG_STOP_KEYS = {"stop_mode", "generic_stop", "breakeven", "breakeven_r"}
LEG_FLATTEN_KEYS = {"flatten_at_close", "flatten_times", "flatten_on_friday"}
GENERIC_STOP_KEYS = {
    "kind",
    "type",
    "lookback",
    "sar_af_start",
    "sar_af_step",
    "sar_af_max",
    "atr_period",
    "atr_mult",
    "be_atr_mult",
}


def _box(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def prune_leg_modules(modules: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """保存前清理腿级模块：只留 risk/stop/flatten/filters，并按已知字段白名单收窄。"""
    out: dict[str, dict[str, Any]] = {}
    box = _box(modules)
    risk = box.get("risk")
    if isinstance(risk, dict):
        cleaned = {key: copy.deepcopy(risk[key]) for key in LEG_RISK_KEYS if key in risk}
        if cleaned:
            out["risk"] = cleaned
    stop = box.get("stop")
    if isinstance(stop, dict):
        cleaned = {}
        if "stop_mode" in stop:
            cleaned["stop_mode"] = str(stop.get("stop_mode") or "close")
        generic = stop.get("generic_stop")
        if isinstance(generic, dict):
            cleaned["generic_stop"] = {
                key: copy.deepcopy(generic[key]) for key in GENERIC_STOP_KEYS if key in generic
            }
        if "breakeven" in stop:
            cleaned["breakeven"] = bool(stop.get("breakeven"))
        if "breakeven_r" in stop:
            try:
                cleaned["breakeven_r"] = float(stop.get("breakeven_r") or 1.0)
            except (TypeError, ValueError):
                cleaned["breakeven_r"] = 1.0
        if cleaned:
            out["stop"] = cleaned
    filters = box.get("filters")
    if isinstance(filters, dict) and filters:
        from src.strategy.entry_filters import prune_filters

        out["filters"] = prune_filters(filters)
    flatten = box.get("flatten")
    if isinstance(flatten, dict):
        cleaned = {}
        if "flatten_at_close" in flatten:
            cleaned["flatten_at_close"] = bool(flatten.get("flatten_at_close"))
        if "flatten_on_friday" in flatten:
            cleaned["flatten_on_friday"] = bool(flatten.get("flatten_on_friday"))
        times = flatten.get("flatten_times")
        if isinstance(times, (list, tuple)):
            clocks = [str(item).strip() for item in times if str(item).strip()]
            if clocks:
                cleaned["flatten_times"] = clocks
        elif isinstance(times, str):
            clocks = [part.strip() for part in times.replace(";", ",").split(",") if part.strip()]
            if clocks:
                cleaned["flatten_times"] = clocks
        if cleaned:
            out["flatten"] = cleaned
    return out


def _apply_leg_modules(cfg: dict[str, Any], leg: dict[str, Any], symbol: str) -> None:
    """把腿级 risk/stop/flatten/filters 覆盖到单腿 cfg；缺省模块保持组合级。"""
    modules = prune_leg_modules(_box(leg.get("modules")))
    st = cfg.setdefault("strategy", {})
    if not isinstance(st, dict):
        st = {}
        cfg["strategy"] = st
    if not modules:
        return
    risk_mod = modules.get("risk")
    if risk_mod:
        risk = cfg.setdefault("risk", {})
        if isinstance(risk, dict):
            for key, value in risk_mod.items():
                if key == "fixed_volume":
                    continue
                risk[key] = copy.deepcopy(value)
        try:
            fixed = int(risk_mod.get("fixed_volume") or 0)
        except (TypeError, ValueError):
            fixed = 0
        if str(risk_mod.get("sizing_mode") or "").lower() == "fixed" and fixed > 0:
            trade = cfg.setdefault("trade", {})
            if isinstance(trade, dict):
                trade["volume"] = fixed
    stop_mod = modules.get("stop")
    if stop_mod:
        if "stop_mode" in stop_mod:
            st["stop_mode"] = str(stop_mod.get("stop_mode") or "close")
        generic = stop_mod.get("generic_stop")
        if isinstance(generic, dict):
            base = st.get("generic_stop")
            merged = copy.deepcopy(base) if isinstance(base, dict) else {}
            merged.update(copy.deepcopy(generic))
            st["generic_stop"] = merged
        # 保本是额外一层，不替换上面选中的那种止损。没写就是关。
        if "breakeven" in stop_mod:
            st["breakeven_enabled"] = bool(stop_mod.get("breakeven"))
            try:
                st["breakeven_r"] = float(stop_mod.get("breakeven_r") or 1.0)
            except (TypeError, ValueError):
                st["breakeven_r"] = 1.0
    filters = modules.get("filters")
    if isinstance(filters, dict) and filters:
        st["entry_filters"] = copy.deepcopy(filters)
    flatten_mod = modules.get("flatten")
    if flatten_mod:
        if "flatten_at_close" in flatten_mod:
            st["flatten_at_close"] = bool(flatten_mod.get("flatten_at_close"))
            # 腿里显式选过「到点平仓 / 隔夜」，引擎这一层也按腿走；
            # 趋势跟随等默认不平仓的引擎只认这个标记，不会被全局开关带跑。
            st["_flatten_from_leg"] = True
        if "flatten_on_friday" in flatten_mod:
            # 只在周末/长假前最后一段收盘强平；周内照常隔夜。
            st["flatten_on_friday"] = bool(flatten_mod.get("flatten_on_friday"))
        times = flatten_mod.get("flatten_times")
        if isinstance(times, (list, tuple)) and times:
            clocks = [str(item).strip() for item in times if str(item).strip()]
            if clocks:
                st["flatten_times"] = clocks
                # flatten_times_for_symbol 先读品种表；不写这里，腿级清仓时刻会被组合级压住。
                from src.utils.session_clock import product_code

                risk = cfg.setdefault("risk", {})
                if isinstance(risk, dict):
                    contracts = risk.setdefault("contracts", {})
                    if isinstance(contracts, dict):
                        product = str(product_code(symbol or leg.get("symbol") or "") or "")
                        if product:
                            box = contracts.get(product)
                            box = dict(box) if isinstance(box, dict) else {}
                            box["flatten_times"] = clocks
                            contracts[product] = box


def legs_param_sections() -> set[str]:
    """允许写进腿 params 的小节名：内置引擎 + 插件引擎 + rule_dsl。"""
    from src.strategy.factory import list_engines, param_section, rule_engine_stem
    from src.strategy.params import ENGINE_SECTION_DEFAULTS

    sections = set(ENGINE_SECTION_DEFAULTS)
    for name in list_engines():
        if rule_engine_stem(name):
            continue
        sections.add(param_section(name))
    sections.add("rule_dsl")
    return sections


def snapshot_leg_params(strategy: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """从一份完整 strategy 里取出引擎参数节，作为某条腿的独立快照。"""
    from src.strategy.factory import REMOVED_ENGINES

    allowed = legs_param_sections()
    out: dict[str, dict[str, Any]] = {}
    for name, value in _box(strategy).items():
        if name in REMOVED_ENGINES or name not in allowed or not isinstance(value, dict):
            continue
        out[name] = copy.deepcopy(value)
    return out


def prune_leg_params(params: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """保存前清理：只留白名单节，去掉已删引擎和旧别名残留。"""
    from src.strategy.factory import REMOVED_ENGINES

    allowed = legs_param_sections()
    out: dict[str, dict[str, Any]] = {}
    for name, value in _box(params).items():
        if name in REMOVED_ENGINES or name == "macd_swing" or name not in allowed:
            continue
        if not isinstance(value, dict):
            continue
        box = copy.deepcopy(value)
        if name == "rule_dsl":
            box = {key: box[key] for key in ("file",) if key in box}
        out[name] = box
    return out


def effective_strategy(
    template: dict[str, Any] | None, params: dict[str, Any] | None
) -> dict[str, Any]:
    """模板 strategy + 腿参数：按小节浅合并，腿里有的键优先。"""
    out = copy.deepcopy(_box(template))
    allowed = legs_param_sections()
    for name, value in _box(params).items():
        if name not in allowed or not isinstance(value, dict):
            continue
        base = out.get(name)
        merged = copy.deepcopy(base) if isinstance(base, dict) else {}
        merged.update(copy.deepcopy(value))
        out[name] = merged
    return out


def _resolve_engine(value: Any, fallback: str) -> str:
    """把策略腿里的引擎名收成正式名；认不出时退回全局引擎。"""
    raw = str(value or "").strip()
    if not raw:
        return fallback or DEFAULT_ENGINE
    try:
        from src.strategy.factory import normalize_engine

        name = normalize_engine(raw)
    except Exception:  # noqa: BLE001
        name = ""
    if name:
        return name
    logger.warning("策略腿的引擎 {} 认不出，改用 {}", raw, fallback or "全局默认")
    return fallback or DEFAULT_ENGINE


def leg_is_enabled(leg: dict[str, Any] | None) -> bool:
    """这条腿是否参与常驻实盘。没写 enabled 视为启用（旧配置不改行为）。"""
    if not isinstance(leg, dict):
        return True
    return config_flag(leg.get("enabled"), default=True)


def live_legs(cfg: dict[str, Any] | None) -> list[dict[str, Any]]:
    """常驻扫描用的腿：只含勾选启用的；历史回测仍用 parse_legs 全量。"""
    return [leg for leg in parse_legs(cfg) if leg_is_enabled(leg)]


def _add_leg(
    out: list[dict[str, Any]],
    seen: set[str],
    symbol: Any,
    engine: Any,
    timeframe: Any,
    trail: Any,
    params: Any,
    base_engine: str,
    base_tf: str,
    base_trail: str,
    modules: Any = None,
    enabled: Any = True,
) -> None:
    text = str(symbol or "").strip()
    if not text:
        return
    key = text.lower()
    if key in seen:
        logger.warning("策略腿 {} 重复，只保留第一条", text)
        return
    seen.add(key)
    raw_tf = str(timeframe or "").strip()
    tf = raw_tf or base_tf
    raw_trail = str(trail or "").strip()
    if raw_trail:
        trail_tf = raw_trail
    elif raw_tf:
        # 只写了一个周期时，信号和止损用同一档。
        trail_tf = raw_tf
    else:
        trail_tf = base_trail
    out.append(
        {
            "symbol": text,
            "engine": _resolve_engine(engine, base_engine),
            "timeframe": tf,
            "trail_timeframe": trail_tf,
            "params": prune_leg_params(_box(params)),
            "params_version": LEG_PARAMS_VERSION,
            "modules": prune_leg_modules(_box(modules)),
            # 实盘启用开关；缺省 True，旧 yaml 不写也能跑
            "enabled": config_flag(enabled, default=True),
        }
    )


def parse_legs(cfg: dict[str, Any] | None) -> list[dict[str, Any]]:
    """读「策略腿」：每条腿 = 合约 + 引擎 + 信号周期 + 止损周期 + 参数快照。

    strategy.legs 没写时退回旧口径：关注品种各一条腿，共用 strategy.engine/timeframe。
    同一合约只保留第一条腿 —— 现有持仓是每合约一个方向净仓，同品种多腿会互相覆盖止损。
    """
    st = _box((cfg or {}).get("strategy"))
    base_engine = str(st.get("engine") or "").strip()
    base_tf = str(st.get("timeframe") or "").strip()
    base_trail = str(st.get("trail_timeframe") or "").strip()
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    raw = st.get("legs")
    if isinstance(raw, list):
        for item in raw:
            box = _box(item)
            _add_leg(
                out,
                seen,
                box.get("symbol"),
                box.get("engine"),
                box.get("timeframe"),
                box.get("trail_timeframe"),
                box.get("params"),
                base_engine,
                base_tf,
                base_trail,
                box.get("modules"),
                box.get("enabled", True),
            )
    if not out:
        for symbol in st.get("symbols") or []:
            _add_leg(
                out,
                seen,
                symbol,
                base_engine,
                base_tf,
                base_trail,
                {},
                base_engine,
                base_tf,
                base_trail,
                {},
                True,
            )
    return out


def leg_from_bundle(bundle: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """从回测归档的配置快照里取出跟这份报告对应的那条策略腿。

    返回 (leg, 说明)。取不到时 leg 为 None，说明写不能恢复的原因。
    快照里带 legs 的按品种/策略/周期挑最贴近的那条；老快照没有 legs 的，
    按 symbol+全局策略合成，参数取 strategy 里那一节，清仓时刻从全局抄。
    """
    cfg = bundle.get("config_snapshot") or {}
    strategy = cfg.get("strategy") if isinstance(cfg.get("strategy"), dict) else {}
    if not strategy:
        return None, "这条归档里没有配置快照，取不到当时的策略腿。"
    symbol = str(bundle.get("symbol") or "").strip()
    engine = str(bundle.get("engine") or "").strip()
    timeframe = str(bundle.get("timeframe") or "").strip()
    legs = [item for item in parse_legs(cfg) if isinstance(item, dict)]
    if not legs:
        return None, "这份快照里没有可用的策略腿。"

    def _score(leg: dict[str, Any]) -> int:
        score = 0
        if symbol and str(leg.get("symbol") or "").strip() == symbol:
            score += 4
        if engine and str(leg.get("engine") or "") == engine:
            score += 2
        if timeframe and str(leg.get("timeframe") or "") == timeframe:
            score += 1
        return score

    best = max(legs, key=_score)
    if _score(best) == 0:
        return None, "这条归档的策略腿跟报告对不上，没法恢复。"
    leg = copy.deepcopy(best)
    had_legs = isinstance(strategy.get("legs"), list) and bool(strategy.get("legs"))
    if symbol and (not had_legs or not str(leg.get("symbol") or "").strip()):
        # 老快照是按 symbols 合成的，合约直接用报告上的那个。
        leg["symbol"] = symbol
    if engine:
        leg["engine"] = engine
    if timeframe:
        leg["timeframe"] = timeframe
        if not str(leg.get("trail_timeframe") or "").strip():
            leg["trail_timeframe"] = str(strategy.get("trail_timeframe") or timeframe)
    if not leg.get("params"):
        leg["params"] = snapshot_leg_params(strategy)
    modules = dict(leg.get("modules") or {})
    if "flatten" not in modules and (
        "flatten_at_close" in strategy
        or "flatten_times" in strategy
        or "flatten_on_friday" in strategy
    ):
        flatten: dict[str, Any] = {}
        if "flatten_at_close" in strategy:
            flatten["flatten_at_close"] = strategy.get("flatten_at_close")
        if "flatten_times" in strategy:
            flatten["flatten_times"] = strategy.get("flatten_times")
        if "flatten_on_friday" in strategy:
            flatten["flatten_on_friday"] = strategy.get("flatten_on_friday")
        modules["flatten"] = flatten
    leg["modules"] = modules
    return leg, ""


def legs_for_symbol(cfg: dict[str, Any] | None, symbol: str) -> dict[str, Any] | None:
    """按合约找腿；找不到返回 None。"""
    key = str(symbol or "").strip().lower()
    for leg in parse_legs(cfg):
        if str(leg.get("symbol") or "").lower() == key:
            return leg
    return None


def cfg_for_leg(
    cfg: dict[str, Any],
    leg: dict[str, Any],
    symbol: str | None = None,
) -> dict[str, Any]:
    """按一条腿生成独立 cfg：策略、周期、合约、参数都换成这条腿的，去掉 legs。"""
    out = copy.deepcopy(cfg or {})
    st = out.setdefault("strategy", {})
    if not isinstance(st, dict):
        st = {}
        out["strategy"] = st
    base_engine = str(st.get("engine") or "").strip()
    engine = _resolve_engine(leg.get("engine"), base_engine)
    text = str(symbol or leg.get("symbol") or "").strip()
    tf = str(leg.get("timeframe") or "").strip() or str(st.get("timeframe") or "")
    trail = str(leg.get("trail_timeframe") or "").strip() or tf

    merged = effective_strategy(st, _box(leg.get("params")))
    merged["engine"] = engine
    merged["timeframe"] = tf
    merged["trail_timeframe"] = trail
    if text:
        merged["symbols"] = [text]
    merged.pop("legs", None)
    out["strategy"] = merged
    out["_leg_param_source"] = "leg"
    if text:
        trade = out.setdefault("trade", {})
        if isinstance(trade, dict):
            trade["symbol"] = text
    _apply_leg_modules(out, leg, text)
    return out


def derive_from_legs(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """用腿回写旧的全局字段：symbols/trade.symbol/engine/timeframe/多品种开白名单。"""
    st = cfg.setdefault("strategy", {})
    if not isinstance(st, dict):
        st = {}
        cfg["strategy"] = st
    legs = parse_legs(cfg)
    if not legs:
        return legs
    symbols = [str(leg["symbol"]) for leg in legs]
    st["symbols"] = symbols
    st["engine"] = legs[0]["engine"]
    st["timeframe"] = legs[0]["timeframe"]
    st["trail_timeframe"] = legs[0]["trail_timeframe"]
    trade = cfg.setdefault("trade", {})
    if isinstance(trade, dict):
        trade["symbol"] = symbols[0]
    live = cfg.setdefault("live", {})
    if isinstance(live, dict):
        multi = live.setdefault("multi_symbol", {})
        if isinstance(multi, dict):
            multi["enabled"] = len(legs) >= 2
            multi["symbols"] = list(symbols)
    return legs


def normalize_strategy_legs(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """旧配置迁移：没有 legs 就按 symbols + 全局策略生成；补齐 params 后回写派生字段。"""
    st = cfg.setdefault("strategy", {})
    if not isinstance(st, dict):
        st = {}
        cfg["strategy"] = st
    raw = st.get("legs")
    have_legs = isinstance(raw, list) and any(isinstance(item, dict) for item in raw)
    if not have_legs:
        symbols = [str(item).strip() for item in (st.get("symbols") or []) if str(item).strip()]
        if not symbols:
            return []
        template = snapshot_leg_params(st)
        st["legs"] = [
            {
                "symbol": symbol,
                "engine": st.get("engine") or DEFAULT_ENGINE,
                "timeframe": st.get("timeframe") or "",
                "trail_timeframe": st.get("trail_timeframe") or "",
                "params": copy.deepcopy(template),
                "params_version": LEG_PARAMS_VERSION,
                "modules": {},
                "enabled": True,
            }
            for symbol in symbols
        ]
    else:
        fixed: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in raw:
            if not isinstance(item, dict):
                continue
            symbol = str(item.get("symbol") or "").strip()
            if not symbol or symbol.lower() in seen:
                continue
            seen.add(symbol.lower())
            box = copy.deepcopy(item)
            box["symbol"] = symbol
            box["engine"] = _resolve_engine(box.get("engine"), str(st.get("engine") or ""))
            box["timeframe"] = str(box.get("timeframe") or st.get("timeframe") or "")
            box["trail_timeframe"] = str(
                box.get("trail_timeframe") or box["timeframe"] or st.get("trail_timeframe") or ""
            )
            if not isinstance(box.get("params"), dict):
                box["params"] = snapshot_leg_params(st)
            box["params"] = prune_leg_params(box["params"])
            box["params_version"] = LEG_PARAMS_VERSION
            box["modules"] = prune_leg_modules(box.get("modules"))
            box["enabled"] = config_flag(box.get("enabled"), default=True)
            fixed.append(box)
        st["legs"] = fixed
    return derive_from_legs(cfg)
