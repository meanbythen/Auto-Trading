"""控制变量对照：因素写入与选优。"""

from __future__ import annotations

import pytest

from src.backtest.ofat import (
    MAX_OFAT_LEVELS,
    OfatRunMetrics,
    apply_factor,
    baseline_value,
    builtin_factors,
    catalog_factors,
    catalog_groups,
    format_levels_slots,
    list_factors,
    parse_levels_text,
    pick_best,
)


def test_list_factors_ema_swing_has_bias_and_slope() -> None:
    ids = {f.id for f in list_factors(engine="ema_swing")}
    assert "use_slope_filter" in ids
    assert "use_dir_gap_filter" in ids
    assert "max_entry_bias_atr" in ids
    assert "flatten_at_close" in ids


def test_apply_factor_opens_bias_when_distance_set() -> None:
    cfg = {"strategy": {"engine": "ema_swing", "ema_swing": {"use_bias_filter": False, "max_entry_bias_atr": 0.0}}}
    fac = next(f for f in list_factors(engine="ema_swing") if f.id == "max_entry_bias_atr")
    out = apply_factor(cfg, fac, 2.5)
    box = out["strategy"]["ema_swing"]
    assert box["max_entry_bias_atr"] == 2.5
    assert box["use_bias_filter"] is True
    off = next(f for f in list_factors(engine="ema_swing") if f.id == "use_bias_filter")
    closed = apply_factor(out, off, False)
    assert closed["strategy"]["ema_swing"]["max_entry_bias_atr"] == 0
    assert closed["strategy"]["ema_swing"]["use_bias_filter"] is False


def test_apply_factor_timeframe_sets_trail() -> None:
    cfg = {"strategy": {"engine": "ema_swing", "timeframe": "15", "trail_timeframe": "15"}}
    fac = next(f for f in list_factors(engine="ema_swing") if f.id == "timeframe")
    out = apply_factor(cfg, fac, "30")
    assert out["strategy"]["timeframe"] == "30"
    assert out["strategy"]["trail_timeframe"] == "30"


def test_pick_best_prefers_cover_and_pf() -> None:
    rows = [
        OfatRunMetrics(
            factor_id="x",
            factor_label="x",
            value=False,
            is_baseline=True,
            trades=100,
            net_pnl=1000,
            profit_factor=1.2,
            expectancy=0.1,
            max_drawdown=2000,
            max_drawdown_pct=0.2,
            profit_cover=-1000,
            conclusion="watch",
        ),
        OfatRunMetrics(
            factor_id="x",
            factor_label="x",
            value=True,
            is_baseline=False,
            trades=90,
            net_pnl=5000,
            profit_factor=1.5,
            expectancy=0.2,
            max_drawdown=1000,
            max_drawdown_pct=0.08,
            profit_cover=4000,
            conclusion="pass",
        ),
    ]
    best = pick_best(rows)
    assert best is not None
    assert best.value is True


def test_baseline_value_reads_nested() -> None:
    cfg = {"strategy": {"ema_swing": {"use_slope_filter": True}}}
    fac = next(f for f in list_factors(engine="ema_swing") if f.id == "use_slope_filter")
    assert baseline_value(cfg, fac) is True


def test_parse_levels_slots_from_boxes() -> None:
    from src.backtest.ofat import level_slot_texts, parse_levels_slots

    assert level_slot_texts((0.0, 2.5, 3.5))[:3] == ["0", "2.5", "3.5"]
    got = parse_levels_slots(["0", "2.5", "", "3", " ", "4"], "number")
    assert got == [0.0, 2.5, 3.0, 4.0]


def test_ofat_ui_prefs_roundtrip(tmp_path) -> None:
    from src.backtest.ofat import load_ofat_ui_prefs, save_ofat_ui_prefs

    path = save_ofat_ui_prefs(
        tmp_path,
        "ema_swing",
        checked=["use_sar", "flatten_at_close"],
        slots={"use_sar": ["false", "true"], "max_entry_bias_atr": ["0", "2.5", "", ""]},
        extra_ids=["risk_per_trade_pct", "margin_usage_pct"],
    )
    assert path.is_file()
    got = load_ofat_ui_prefs(tmp_path, "ema_swing")
    assert got is not None
    assert got["checked"] == ["use_sar", "flatten_at_close"]
    assert got["slots"]["use_sar"] == ["false", "true"]
    assert got["slots"]["max_entry_bias_atr"][1] == "2.5"
    assert got["extra_ids"] == ["risk_per_trade_pct", "margin_usage_pct"]
    assert load_ofat_ui_prefs(tmp_path, "other_engine") is None


def test_catalog_includes_trade_and_risk() -> None:
    """白名单：交易/风控项并入完整目录；其它引擎默认行含自己的参数和过滤器。"""
    cat = {f.id for f in catalog_factors(engine="turtle")}
    assert "risk_per_trade_pct" in cat
    assert "margin_usage_pct" in cat
    assert "kelly_enabled" in cat
    assert "stop_mode" in cat
    assert "entry_mode" in cat
    builtin_list = builtin_factors(engine="turtle")
    assert builtin_list[0].id == "timeframe"
    assert builtin_list[0].label == "信号周期"
    builtin = {f.id for f in builtin_list}
    assert {"flatten_at_close", "timeframe", "slippage_ticks"} <= builtin
    ema_list = builtin_factors(engine="ema_swing")
    assert ema_list[0].id == "timeframe"
    assert ema_list[0].label == "信号周期"
    assert ema_list[1].id == "trail_timeframe"
    assert builtin_list[1].id == "trail_timeframe"
    assert "turtle.entry_window" in builtin
    assert "flt_sar_enabled" in builtin
    assert "flt_close_guard_min" in builtin
    assert "flt_di_enabled" in builtin
    assert "flt_volume_mult" in builtin
    groups = catalog_groups(engine="turtle")
    assert "周期" in groups and "风控" in groups
    assert "策略参数" in groups and "ADX" in groups
    # 均线波段保留自己的闸门，不把共享 SAR 再列一次；DI 和量能只在共享层，要单独列。
    ema_ids = {f.id for f in list_factors(engine="ema_swing")}
    ema_builtin = {f.id for f in ema_list}
    assert "use_slope_filter" in ema_ids
    assert "risk_per_trade_pct" in ema_ids
    assert "flt_sar_enabled" not in ema_ids
    assert "flt_di_enabled" in ema_builtin
    assert "flt_volume_mult" in ema_builtin
    assert "ema_swing.dir_ema_pair" in ema_builtin
    assert "ema_swing.adx_period" in ema_builtin
    assert "ema_swing.bias_mode" not in ema_builtin
    assert "ema_swing.bias_mode" in ema_ids
    assert "ema_swing.sig_ema_a" not in ema_ids


def test_apply_filter_factor_writes_and_arms() -> None:
    """改过滤器数字会写到共享闸门，并在开关还关着时打开，否则这一档没有差别。"""
    cfg = {"strategy": {"engine": "turtle", "entry_filters": {"adx": {"mode": "off", "threshold": 20}}}}
    sar = next(f for f in builtin_factors(engine="turtle") if f.id == "flt_sar_enabled")
    opened = apply_factor(cfg, sar, True)
    assert opened["strategy"]["entry_filters"]["sar"]["enabled"] is True
    assert cfg["strategy"]["entry_filters"].get("sar") is None
    adx = next(f for f in builtin_factors(engine="turtle") if f.id == "flt_adx_threshold")
    armed = apply_factor(cfg, adx, 25)
    assert armed["strategy"]["entry_filters"]["adx"]["threshold"] == 25
    assert armed["strategy"]["entry_filters"]["adx"]["mode"] == "low"
    window = next(f for f in builtin_factors(engine="turtle") if f.id == "turtle.entry_window")
    tuned = apply_factor(cfg, window, 48)
    assert tuned["strategy"]["turtle"]["entry_window"] == 48


def test_related_ofat_rows_stay_in_one_block() -> None:
    """同一类的开关和数字排成连续的一块，不因为后补而散到清单两头。"""
    from src.backtest.ofat import ofat_section

    factors = builtin_factors(engine="ema_swing")
    ids = [fac.id for fac in factors]
    assert len(ids) == len(set(ids))

    def block(section: str) -> list[str]:
        return [fac.id for fac in factors if ofat_section(fac) == section]

    adx = block("ADX")
    assert adx[:3] == ["use_adx_filter", "adx_flat", "ema_swing.adx_period"]
    slope = block("斜率")
    assert slope[:2] == ["use_slope_filter", "slope_min_deg"]
    assert "ema_swing.slope_ema" in slope and "ema_swing.slope_lookback" in slope
    assert block("DI") == ["flt_di_enabled", "flt_di_period"]
    assert block("量能") == ["flt_volume_mult", "flt_volume_lookback"]
    # 组与组之间不交叉：ADX 这一块在清单里是连续下标。
    start = ids.index(adx[0])
    assert ids[start : start + len(adx)] == adx


def test_ema_di_and_direction_pair_write_where_the_strategy_reads() -> None:
    """DI 写共享闸门；方向组合写均线波段参数。旧的斜率开关仍在。"""
    cfg = {"strategy": {"engine": "ema_swing", "ema_swing": {}, "entry_filters": {}}}
    di = next(f for f in builtin_factors(engine="ema_swing") if f.id == "flt_di_enabled")
    opened = apply_factor(cfg, di, True)
    assert opened["strategy"]["entry_filters"]["di"]["enabled"] is True
    pair = next(f for f in builtin_factors(engine="ema_swing") if f.id == "ema_swing.dir_ema_pair")
    tuned = apply_factor(cfg, pair, "20/60")
    assert tuned["strategy"]["ema_swing"]["dir_ema_pair"] == "20/60"
    period = next(f for f in builtin_factors(engine="ema_swing") if f.id == "ema_swing.adx_period")
    assert period.group == "过滤器"
    assert period.levels == (10, 14, 20)


def test_ema_swing_ofat_lists_divergence_and_arms(tmp_path) -> None:
    """均线波段的控制变量里要有三线发散：写策略参数、归三线发散组、改数字会开闸。"""
    from src.backtest.ofat import ofat_section

    rows = {f.id: f for f in builtin_factors(engine="ema_swing")}
    expected = {
        "ema_swing.use_ema_divergence_filter",
        "ema_swing.divergence_mode",
        "ema_swing.divergence_lookback",
        "ema_swing.divergence_min_slope",
        "ema_swing.divergence_min_t",
        "ema_swing.divergence_min_r2",
    }
    assert expected <= set(rows)
    for factor_id in expected:
        assert ofat_section(rows[factor_id]) == "三线发散"
    assert rows["ema_swing.divergence_lookback"].levels == (3, 5, 10)
    assert rows["ema_swing.divergence_min_r2"].levels == (0.0, 0.3, 0.6)

    cfg = {"strategy": {"ema_swing": {"use_ema_divergence_filter": False}, "entry_filters": {}}}
    tuned = apply_factor(cfg, rows["ema_swing.divergence_min_slope"], 0.05)
    assert tuned["strategy"]["ema_swing"]["divergence_min_slope"] == 0.05
    # 开关还关着时这一档和基线一样，改数字要把它打开。
    assert tuned["strategy"]["ema_swing"]["use_ema_divergence_filter"] is True


def test_engine_owned_gates_are_not_listed_as_shared_filters() -> None:
    """引擎自己判的闸门不进共享过滤器清单，避免列出来却改了不生效。"""
    ids = {f.id for f in catalog_factors(engine="pullback_trend")}
    for factor_id in ("flt_divg_enabled", "flt_sar_enabled", "flt_adx_threshold"):
        assert factor_id not in ids
    # DI 和量能不在这两个引擎内部，仍由共享层判。
    assert {"flt_di_enabled", "flt_volume_mult"} <= ids


def test_apply_factor_risk_path_isolated() -> None:
    """对照只改拷贝，不改原配置；风控路径可写入。"""
    cfg = {"risk": {"risk_per_trade_pct": 1.0}}
    fac = next(f for f in catalog_factors(engine="turtle") if f.id == "risk_per_trade_pct")
    out = apply_factor(cfg, fac, 2.0)
    assert out["risk"]["risk_per_trade_pct"] == 2.0
    assert cfg["risk"]["risk_per_trade_pct"] == 1.0


def test_parse_levels_text_skips_empty_and_accepts_float() -> None:
    # 固定 7 栏：中间空位跳过；中文逗号也认
    got = parse_levels_text("0, 2.5, 3，4, 5, , ", "number")
    assert got == [0.0, 2.5, 3.0, 4.0, 5.0]


def test_parse_levels_text_bool() -> None:
    assert parse_levels_text("false, true, , , , , ", "bool") == [False, True]


def test_parse_levels_text_rejects_too_many() -> None:
    text = ", ".join(str(i) for i in range(MAX_OFAT_LEVELS + 1))
    with pytest.raises(ValueError, match="最多"):
        parse_levels_text(text, "number")


def test_format_levels_slots_pads_to_seven() -> None:
    text = format_levels_slots((0.0, 2.5, 3.5, 5.0))
    parts = [p.strip() for p in text.split(",")]
    assert len(parts) == MAX_OFAT_LEVELS
    assert parts[0] == "0"
    assert parts[1] == "2.5"


def test_build_trials_returns_converts_equity_to_matrix() -> None:
    """equity 列 → 每期收益率矩阵；各列长度允许不同；空输入返回空。"""
    from src.backtest.ofat import _build_trials_returns

    # 三列 equity，长度不同：101、101、51（第三列只跑了一半期）
    equity_a = [10000 + i * 10 for i in range(101)]    # 101 点，每期 +10
    equity_b = [10000 - i * 5 for i in range(101)]    # 101 点，每期 -5
    equity_c = [10000 + i * 20 for i in range(51)]    # 51 点，每期 +20

    matrix, info = _build_trials_returns([equity_a, equity_b, equity_c])
    assert info["n_rows"] == 100, f"101 equity 点 → 100 期收益率，实际 {info['n_rows']}"
    assert info["n_cols"] == 3
    # 前 50 行应该每行都有 3 个值（三列都够长）
    for r in range(50):
        assert len(matrix[r]) == 3, f"row {r} 应该有 3 列，实际 {len(matrix[r])}"
    # 第 51-100 行应该只有 2 个值（第三列到 row 49 就没了，因为 equity_c 只有 51 点 → 50 期收益率）
    for r in range(50, 100):
        assert len(matrix[r]) == 2, f"row {r} 应该有 2 列，实际 {len(matrix[r])}"
    # 前几行值：equity_a 每期 +10 / 期初 ≈ 0.001
    assert abs(matrix[0][0] - 10 / 10000) < 1e-9
    assert abs(matrix[0][1] - (-5) / 10000) < 1e-9

    # 边界：空列表
    assert _build_trials_returns([]) == ([], {"n_rows": 0, "n_cols": 0, "row_grain": "K线周期", "note": "无有效 equity 序列"})
    # 边界：只有 1 个点（不足以生成收益率）
    assert _build_trials_returns([[10000.0]])[1]["n_cols"] == 0
    # 边界：eq[r]==0 时跳过该列
    matrix2, info2 = _build_trials_returns([[0, 100], [10000, 10010]])
    assert info2["n_cols"] == 1  # 第一列被跳过

