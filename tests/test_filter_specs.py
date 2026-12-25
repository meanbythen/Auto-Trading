"""信号过滤器的闸门注册表：出厂配置、对照清单、界面控件、共享层判定都从它派生。"""

from __future__ import annotations

import copy

import pandas as pd

from src.backtest.ofat import (
    _FILTER_ARM,
    _filter_factors,
    apply_factor,
    builtin_factors,
    catalog_factors,
    ofat_section,
)
from src.strategy.entry_filters import _JUDGES, _indicator_gates_on, apply_entry_filters
from src.strategy.entry_filters import empty_filters as filters_empty
from src.strategy.entry_filters import filters_from_ema, sync_ema_params
from src.strategy.filter_specs import (
    EMA_FAMILY,
    empty_filters,
    gate_is_on,
    gate_specs,
    gates_by_key,
)
from src.strategy.params import ENGINE_SECTION_DEFAULTS
from src.strategy.types import StrategyAction, StrategyDecision

SHIPPED = {
    "sar": {"enabled": False, "af_start": 0.02, "af_step": 0.02, "af_max": 0.2},
    "bias": {"enabled": False, "max_atr": 0.0, "atr_period": 20},
    "slope": {"enabled": False, "ema": 60, "min_deg": 3.0, "lookback": 20},
    "adx": {
        "mode": "off",
        "period": 14,
        "threshold": 20.0,
        "slow_release": False,
        "slow_bars": 8,
    },
    "spread": {"enabled": False, "a": 5, "b": 10, "c": 30, "atr_mult": 0.5},
    "divergence": {
        "enabled": False,
        "a": 5,
        "b": 10,
        "c": 30,
        "mode": "slope_segments",
        "lookback": 5,
        "min_slope": 0.02,
        "min_t": 1.5,
        "min_r2": 0.3,
        "atr_period": 20,
    },
    "dir_gap": {"enabled": False, "fast": 60, "slow": 120, "min_pct": 0.1},
    "cross_age": {"max_bars": 0},
    "di": {"enabled": False, "period": 14},
    "volume": {"mult": 0.0, "lookback": 20},
    "close_guard_min": 0,
}


def _switch_on(gate) -> dict:
    """按这条闸门自己的开关方式造一份「打开」的 filters。"""
    if gate.switch == "bool":
        return {gate.key: {gate.switch_key: True}}
    if gate.switch == "enum":
        return {gate.key: {gate.switch_key: gate.switch_on[0]}}
    return {gate.key: {gate.switch_key: 1.0}}


def test_registry_and_shipped_defaults_are_the_same_thing() -> None:
    """出厂配置就是注册表的函数，键序与原来逐项一致。"""
    assert filters_empty() == empty_filters()
    assert empty_filters() == SHIPPED
    assert list(empty_filters()) == [gate.key for gate in gate_specs()]
    for gate in gate_specs():
        assert gate.title and gate.section and gate.stage
        names = [param.name for param in gate.fields]
        assert names and len(names) == len(set(names))
        if gate.flat:
            assert len(gate.fields) == 1


def test_every_gate_has_a_judge() -> None:
    """注册表里的每条闸门都要有判定函数，新增闸门漏写会在这里报出来。"""
    assert set(_JUDGES) == {gate.key for gate in gate_specs() if gate.scan}


def test_every_gate_turns_on_and_fails_closed_without_bars() -> None:
    """每条闸门打开后都算「开了过滤器」，缺 K 线时不能静默放行。"""
    decision = StrategyDecision(StrategyAction.BUY_OPEN, "fu2703", "突破")
    for gate in gate_specs():
        if not gate.scan:
            continue
        filters = _switch_on(gate)
        assert gate_is_on(gate, filters) is True, gate.key
        out = apply_entry_filters(decision, None, filters, engine="turtle")
        assert out.action == StrategyAction.HOLD, gate.key
        assert "K线不够" in out.reason
        assert out.meta["filter_stage"] == f"信号过滤·{gate.stage}"


def test_divergence_gate_is_not_silently_open_anymore() -> None:
    """回归：早前 _indicator_gates_on 手写清单漏了发散，只开发散时缺 K 线会静默放行。"""
    out = apply_entry_filters(
        StrategyDecision(StrategyAction.BUY_OPEN, "fu2703", "突破"),
        None,
        {"divergence": {"enabled": True}},
        engine="turtle",
    )
    assert out.action == StrategyAction.HOLD
    assert out.meta["filter_stage"] == "信号过滤·三线发散"


def test_engine_owned_gates_are_not_scanned_again() -> None:
    """均线波段自己判过的闸门，共享层不再算「开了」；DI、量能仍算。"""
    for gate in gate_specs():
        if "ema_swing" not in gate.owned_by:
            continue
        assert _indicator_gates_on(_switch_on(gate), "ema_swing") is False, gate.key
    assert _indicator_gates_on({"di": {"enabled": True}}, "ema_swing") is True
    assert _indicator_gates_on({"volume": {"mult": 1.2}}, "ema_swing") is True


def test_every_gate_is_in_the_ofat_catalog() -> None:
    """共享层的闸门在对照清单里都要有，发散不再只出现在参数页。"""
    for engine in ("bollinger", "sar_trend", "turtle", "keltner"):
        ids = {fac.id for fac in catalog_factors(engine=engine)}
        for gate in gate_specs():
            if "ema_swing" in gate.owned_by:
                continue
            for param in gate.fields:
                if param.ofat_id:
                    assert param.ofat_id in ids, (engine, param.ofat_id)
    bollinger = {fac.id for fac in builtin_factors(engine="bollinger")}
    assert "flt_divg_enabled" in bollinger
    assert "flt_divg_mode" in bollinger


def test_ofat_paths_point_into_the_registry_defaults() -> None:
    """每个对照项的写入路径都能在出厂配置里找到同一个键。"""
    base = empty_filters()
    for fac in _filter_factors():
        assert fac.path[:2] == ("strategy", "entry_filters"), fac.id
        node = base
        for key in fac.path[2:]:
            assert key in node, fac.id
            node = node[key]


def test_arm_table_opens_the_gate() -> None:
    """改数字时自动开闸：每个可开的数字档都能让对应闸门真的打开。"""
    for fac in _filter_factors():
        if fac.id not in _FILTER_ARM:
            continue
        cfg = {"strategy": {"engine": "turtle", "entry_filters": {}}}
        out = apply_factor(cfg, fac, fac.levels[-1])
        gate = gates_by_key()[_FILTER_ARM[fac.id][0]]
        assert gate_is_on(gate, out["strategy"]["entry_filters"]) is True, fac.id
    # 乖离上限是「数值即开关」，填 0 不能把闸门打开。
    zero = next(fac for fac in _filter_factors() if fac.id == "flt_bias_max_atr")
    out = apply_factor({"strategy": {"entry_filters": {}}}, zero, 0.0)
    assert gate_is_on(gates_by_key()["bias"], out["strategy"]["entry_filters"]) is False


def test_ofat_sections_come_from_the_registry() -> None:
    """对照清单的分组直接用注册表里的组名，不再维护前缀表。"""
    for fac in _filter_factors():
        gate = next(
            g for g in gate_specs() if any(p.ofat_id == fac.id for p in g.fields)
        )
        assert ofat_section(fac) == gate.section


def test_filter_editor_builds_from_registry(qapp) -> None:
    """界面控件按注册表生成：老属性名还在，collect 的键与出厂配置一致。"""
    from src.qt_ui.pages.strategy_legs_page import FilterEditor

    editor = FilterEditor({}, engine="turtle")
    assert editor.divg_on.isChecked() is False
    assert editor.divg_mode.count() == 4
    assert editor.collect().keys() == empty_filters().keys()
    assert editor.collect() == empty_filters()
    # 均线波段不显示长短均线根数，但控件还在，旧存档里的数字不会丢。
    ema = FilterEditor({"sar": {"af_step": 0.03, "enabled": True}}, engine="ema_swing")
    assert ema.collect()["sar"]["af_step"] == 0.03
    assert ema.collect()["sar"]["af_start"] == 0.02
    # 还没存过 filters 的均线波段，沿用引擎原来的收盘前 30 分钟。
    fresh = FilterEditor({}, engine="ema_swing")
    assert fresh.collect()["close_guard_min"] == 30


def test_filter_editor_mirrors_bias_switch(qapp) -> None:
    """乖离没有勾选：上限大于 0 自动记成开，填 0 就是关。"""
    from src.qt_ui.pages.strategy_legs_page import FilterEditor

    editor = FilterEditor({}, engine="keltner")
    editor.bias_max.setValue(3.5)
    assert editor.collect()["bias"] == {
        "enabled": True,
        "max_atr": 3.5,
        "atr_period": 20,
    }
    editor.bias_max.setValue(0)
    assert editor.collect()["bias"]["enabled"] is False


def test_reasons_report_gate_and_keep_text() -> None:
    """共享层拦住时记的是哪条闸门，理由文字本身不变。"""
    bars = pd.DataFrame(
        {
            "open": [10.0] * 30,
            "high": [11.0] * 30,
            "low": [9.0] * 30,
            "close": [10.0] * 30,
        }
    )
    out = apply_entry_filters(
        StrategyDecision(StrategyAction.SELL_OPEN, "cu2701", "突破", stop_price=150),
        bars,
        {"bias": {"max_atr": 3.5, "atr_period": 20}},
        engine="keltner",
    )
    assert out.action == StrategyAction.HOLD
    assert out.reason == "乖离超过 3.5 倍 ATR，不追"
    assert out.meta["filter_stage"] == "信号过滤·乖离"


def test_engine_owned_gates_declare_their_param_map() -> None:
    """引擎自己判的闸门都要在注册表里写明参数对应；漏写以后会静默落到「关」。"""
    for gate in gate_specs():
        if gate.owned_by:
            assert gate.engine_fields, gate.key
        else:
            assert not gate.engine_fields, gate.key
        names = {param.name for param in gate.fields}
        for item in gate.engine_fields:
            assert item.field in names, (gate.key, item.field)


def test_engine_param_map_round_trips() -> None:
    """打开一条闸门 → 写回引擎参数 → 再抄出来仍是开的；写回只动引擎自己那一节。"""
    for engine in EMA_FAMILY:
        params = {engine: dict(ENGINE_SECTION_DEFAULTS[engine])}
        base = filters_from_ema(params[engine])
        for gate in gate_specs():
            if not gate.engine_fields:
                continue
            turned = copy.deepcopy(base)
            if gate.flat:
                turned[gate.key] = 45
            elif gate.switch == "enum":
                turned[gate.key][gate.switch_key] = gate.switch_on[0]
            elif gate.switch == "positive":
                turned[gate.key][gate.switch_key] = 5
            else:
                turned[gate.key][gate.switch_key] = True
            synced = sync_ema_params(params, turned, engine)
            assert set(synced) == {engine}, (engine, gate.key)
            back = filters_from_ema(synced[engine])
            assert gate_is_on(gate, back) is True, (engine, gate.key)


def test_cross_age_gate_writes_engine_param() -> None:
    """「离交叉最远根数」在过滤器面板改，写回引擎自己的 max_bars_from_cross。"""
    filters = empty_filters()
    filters["cross_age"]["max_bars"] = 5
    for engine in EMA_FAMILY:
        params = {engine: dict(ENGINE_SECTION_DEFAULTS[engine])}
        synced = sync_ema_params(params, filters, engine)
        assert synced[engine]["max_bars_from_cross"] == 5
        back = filters_from_ema(synced[engine])
        assert back["cross_age"]["max_bars"] == 5


def test_cross_age_gate_is_ema_only() -> None:
    """共享层没有这条判定：不算「开了闸门」，也不进别的引擎的对照清单。"""
    assert gates_by_key()["cross_age"].scan is False
    assert _indicator_gates_on({"cross_age": {"max_bars": 5}}, "turtle") is False
    other = {fac.path[-1] for fac in builtin_factors(engine="bollinger")}
    assert "max_bars_from_cross" not in other
    ema = {fac.path[-1]: fac for fac in builtin_factors(engine="ema_swing")}
    assert ema["max_bars_from_cross"].levels == (0, 3, 5, 9, 13)
    assert ofat_section(ema["max_bars_from_cross"]) == "过滤器"


def test_filter_editor_shows_cross_age_only_for_ema_family(qapp) -> None:
    """离交叉根数只在均线波段/顺大逆小的过滤器面板出现。"""
    from src.qt_ui.pages.strategy_legs_page import FilterEditor

    param = gates_by_key()["cross_age"].fields[0]
    assert FilterEditor({}, engine="turtle")._shown(param) is False
    assert FilterEditor({}, engine="ema_swing")._shown(param) is True
    assert FilterEditor({}, engine="pullback_trend")._shown(param) is True
    ema = FilterEditor({}, engine="ema_swing")
    assert ema.collect()["cross_age"] == {"max_bars": 0}
    ema.cross_age_max.setValue(5)
    assert ema.collect()["cross_age"]["max_bars"] == 5
