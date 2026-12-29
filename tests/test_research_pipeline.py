from __future__ import annotations

import copy
from types import SimpleNamespace

import pandas as pd
import pytest

from src.backtest.evaluation import (
    FAIL,
    EvaluationCheck,
    EvaluationReport,
    evaluation_diagnosis,
)
from src.backtest.optimizer import (
    DSR_GATE_LOW,
    PBO_GATE_HIGH,
    overfit_diagnosis,
)
from src.research import pipeline
from src.research.filter_combo import combos_for_engine
from src.research.pipeline import (
    OptimizationPipeline,
    PipelineConfig,
    PipelineStepSpec,
    _analyze_diagnosis,
    get_pipeline_steps,
    register_pipeline_step,
    unregister_pipeline_step,
)
from src.utils.cancel import PipelineCancelled
from src.strategy.filter_specs import (
    filter_switch_defaults,
    filter_switch_keys,
    filter_switch_specs,
    resolve_engine_overrides,
)
from src.strategy.params import section_defaults


def _base_cfg() -> dict:
    return {
        "data": {"source": "akshare"},
        "backtest": {},
        "strategy": {
            "engine": "ema_swing",
            "timeframe": "15",
            "ema_swing": {"stop_atr_mult": 9.9, "legacy_key": 1},
            "pullback_trend": {"stop_atr_mult": 9.9},
        },
    }


def test_filter_switches_come_from_registry_and_include_new_gates() -> None:
    specs = filter_switch_specs("ema_swing")
    keys = [spec.key for spec in specs]
    assert keys[:7] == [
        "use_sar",
        "use_bias_filter",
        "use_dir_filter",
        "use_sig_filter",
        "use_slope_filter",
        "use_adx_filter",
        "use_ema_spread_filter",
    ]
    assert "use_ema_divergence_filter" in keys
    assert "use_dir_gap_filter" in keys
    defaults = filter_switch_defaults("ema_swing")
    for spec in specs:
        assert defaults[spec.key] is bool(section_defaults("ema_swing")[spec.key])
        assert spec.label
    # 别的引擎只列它自己真实存在的开关
    assert filter_switch_keys("pullback_trend") == (
        "use_sar",
        "use_dir_filter",
        "use_sig_filter",
        "use_ema_divergence_filter",
        "use_dir_gap_filter",
    )
    assert filter_switch_specs("not_an_engine") == []


def test_filter_combos_follow_target_engine() -> None:
    ema = combos_for_engine("ema_swing")
    assert any(combo["name"] == "+slope+adx" for combo in ema)
    assert all("ema_swing" in combo["overrides"] for combo in ema if combo["overrides"])
    # 没有这些过滤器的引擎只跑 baseline，不会把 ema_swing 的参数写进去
    keltner = combos_for_engine("keltner")
    assert [combo["name"] for combo in keltner] == ["baseline"]
    pullback = combos_for_engine("pullback_trend")
    assert any(combo["name"] == "-sar" for combo in pullback)
    assert all(
        "ema_swing" not in combo["overrides"]
        for combo in pullback
        if combo["overrides"]
    )


def test_resolve_engine_overrides_maps_legacy_section_and_drops_unknown() -> None:
    legacy = {"ema_swing": {"use_sar": False, "use_slope_filter": True}}
    mapped = resolve_engine_overrides(legacy, "pullback_trend")
    assert mapped == {"use_sar": False}  # 顺大逆小没有 slope 开关
    assert resolve_engine_overrides({"pullback_trend": {"use_sar": True}}, "pullback_trend") == {
        "use_sar": True
    }
    assert resolve_engine_overrides(legacy, "keltner") == {}


def test_load_cfg_reset_factory_uses_engine_registry(monkeypatch) -> None:
    cfg = _base_cfg()
    monkeypatch.setattr(pipeline, "load_runtime_config", lambda: copy.deepcopy(cfg))
    pipe = OptimizationPipeline(
        PipelineConfig(engine="pullback_trend", symbols=["fu0"], reset_factory=True)
    )
    out = pipe._load_cfg()
    assert out["strategy"]["engine"] == "pullback_trend"
    assert out["strategy"]["pullback_trend"] == section_defaults("pullback_trend")
    # 没选中的引擎保持原样
    assert out["strategy"]["ema_swing"]["stop_atr_mult"] == 9.9

    pipe2 = OptimizationPipeline(
        PipelineConfig(engine="ema_swing", symbols=["fu0"], reset_factory=True)
    )
    out2 = pipe2._load_cfg()
    assert out2["strategy"]["ema_swing"] == section_defaults("ema_swing")
    assert "legacy_key" not in out2["strategy"]["ema_swing"]


def test_step_1_stores_evaluation_and_diagnosis_uses_shared_checks(monkeypatch) -> None:
    report = EvaluationReport(
        checks=[
            EvaluationCheck(
                key="brand_new_gate",
                label="新检查项",
                value="0.10",
                threshold="≥ 0.50",
                status=FAIL,
                note="自动进入诊断",
            )
        ],
        conclusion="reject",
    )
    fake_result = SimpleNamespace(
        trades=[],
        performance=SimpleNamespace(
            profit_factor=0.0,
            net_pnl=0.0,
            max_drawdown=0.0,
            max_drawdown_pct=0.0,
        ),
        evaluation=report,
    )
    monkeypatch.setattr(
        pipeline, "dispatch_backtest", lambda *_args, **_kwargs: fake_result
    )
    pipe = OptimizationPipeline(PipelineConfig(symbols=["lh2703"]))
    pipe.cfg_dict = _base_cfg()
    pipe.step_1_baseline()
    info = pipe.results["baseline"]["lh2703"]
    assert info["evaluation"]["conclusion"] == "reject"
    assert "淘汰" in info["evaluation_text"]

    diagnosis = _analyze_diagnosis({"baseline": pipe.results["baseline"]})
    new_item = next(d for d in diagnosis if "新检查项" in d["item"])
    assert new_item["severity"] == "block"
    assert new_item["threshold"] == "≥ 0.50"
    assert new_item["suggestion"] == "自动进入诊断"


def test_evaluation_diagnosis_empty_or_skipped() -> None:
    assert evaluation_diagnosis(None) == []
    assert evaluation_diagnosis({}) == []
    assert evaluation_diagnosis({"skipped": "数据不足", "checks": []}) == []
    summary = evaluation_diagnosis(
        {
            "conclusion": "watch",
            "checks": [
                {
                    "key": "sample",
                    "label": "样本",
                    "value": "44笔",
                    "threshold": "≥150",
                    "status": "watch",
                    "note": "",
                }
            ],
        }
    )
    assert summary[0]["item"] == "策略评估"
    assert summary[1]["severity"] == "warn"


def test_overfit_diagnosis_uses_optimizer_constants_and_skips_missing() -> None:
    items = overfit_diagnosis(
        {
            "pbo": {"pbo": PBO_GATE_HIGH + 0.01, "skipped": False},
            "dsr": {"skipped": True, "skip_reason": "样本不足"},
        },
        scope="fu0",
    )
    pbo = next(item for item in items if item["item"].startswith("PBO"))
    dsr = next(item for item in items if item["item"].startswith("DSR"))
    assert pbo["severity"] == "block"
    assert f"{PBO_GATE_HIGH}" in pbo["threshold"]
    assert dsr["severity"] == "info"  # 跳过不再误判成 block
    assert "未计算" in dsr["current"]

    dsr_low = overfit_diagnosis(
        {"pbo": {"skipped": True}, "dsr": {"dsr": DSR_GATE_LOW - 0.1, "skipped": False}}
    )
    assert dsr_low[0]["severity"] == "block"
    assert f"≥ {DSR_GATE_LOW}" in dsr_low[0]["threshold"]


def test_step_7_writes_selected_engine_key(monkeypatch, tmp_path) -> None:
    final_cfg = _base_cfg()
    final_cfg["strategy"]["engine"] = "pullback_trend"
    saved: dict = {}

    monkeypatch.setattr(
        pipeline, "load_runtime_config", lambda: copy.deepcopy(final_cfg)
    )
    monkeypatch.setattr(
        pipeline, "save_runtime_config", lambda cfg: saved.update(copy.deepcopy(cfg))
    )
    pipe = OptimizationPipeline(
        PipelineConfig(
            engine="pullback_trend",
            symbols=["fu0", "lh0"],
            data_dir=str(tmp_path),
        )
    )
    pipe.cfg_dict = copy.deepcopy(final_cfg)
    pipe.results = {
        "baseline": {},
        "filter_recommendations": {
            "fu0": {
                "verdict": "use_-sar",
                "overrides": {"ema_swing": {"use_sar": False, "use_slope_filter": True}},
            }
        },
        "optimize": {
            "lh0": {
                "accepted": True,
                "best_params": {"use_dir_filter": False, "use_slope_filter": True},
            },
            "fu0": {"accepted": True, "best_params": {"use_dir_filter": True}},
        },
        "robustness": {"diagnosis": []},
    }
    pipe.step_7_apply_and_report()
    per_symbol = saved["strategy"]["per_symbol"]
    # Part 3 旧格式覆盖映射到当前引擎，且丢掉它没有的 use_slope_filter
    assert per_symbol["fu0"] == {"pullback_trend": {"use_sar": False}}
    # Part 2 过滤器开关差异也写到当前引擎；当前引擎没有的键（slope）被丢掉
    assert per_symbol["lh0"] == {"pullback_trend": {"use_dir_filter": False}}
    assert "ema_swing" not in per_symbol["fu0"]
    applied = pipe.results["final"]["per_symbol_applied"]
    assert "use_sar" in applied["fu0"]
    report_path = pipe.results["final"]["report_path"]
    assert (tmp_path / report_path.split("/")[-1]).exists() or (
        tmp_path / report_path.split("\\")[-1]
    ).exists()


def test_pipeline_step_registry_supports_plugin_steps() -> None:
    calls: dict = {}

    def plugin(pipe):
        calls["ran"] = True
        pipe.results["plugin_probe"] = {"ok": True}
        return {"done": True}

    spec = PipelineStepSpec(
        key="plugin_probe",
        name="插件探测步骤",
        description="仅测试用",
        handler=plugin,
    )
    register_pipeline_step(spec, index=0)
    try:
        specs = get_pipeline_steps()
        assert specs[0].key == "plugin_probe"
        assert specs[1].key == "reset_factory"
        with pytest.raises(ValueError):
            register_pipeline_step(spec, index=0)

        pipe = OptimizationPipeline(PipelineConfig(symbols=["fu0"]))
        seen: list[tuple[int, str, str]] = []
        report = pipe.run(
            from_step=0,
            to_step=0,
            progress=lambda idx, status, name: seen.append((idx, status, name)),
        )
        assert calls["ran"] is True
        assert report["steps"][0]["key"] == "plugin_probe"
        assert report["steps"][0]["status"] == "done"
        assert report["steps"][1]["status"] == "pending"
        assert report["results"]["plugin_probe"] == {"ok": True}
        assert report["cancelled"] is False
        assert seen[0] == (0, "running", "插件探测步骤")

        register_pipeline_step(
            PipelineStepSpec(
                key="plugin_probe",
                name="替换后的步骤",
                handler="step_0_reset_factory",
            ),
            index=0,
            replace=True,
        )
        assert get_pipeline_steps()[0].name == "替换后的步骤"
        assert unregister_pipeline_step("plugin_probe") is True
        assert unregister_pipeline_step("plugin_probe") is False
    finally:
        unregister_pipeline_step("plugin_probe")


def test_pipeline_run_cancel_marks_current_and_remaining_cancelled(monkeypatch) -> None:
    cfg = _base_cfg()
    monkeypatch.setattr(pipeline, "load_runtime_config", lambda: copy.deepcopy(cfg))
    monkeypatch.setattr(pipeline, "save_runtime_config", lambda _cfg: None)
    holder: dict = {}

    def fake_backtest(*_args, **_kwargs):
        holder["pipe"].request_cancel()
        return SimpleNamespace(
            trades=[],
            performance=SimpleNamespace(
                profit_factor=0.0,
                net_pnl=0.0,
                max_drawdown=0.0,
                max_drawdown_pct=0.0,
            ),
            evaluation=None,
        )

    monkeypatch.setattr(pipeline, "dispatch_backtest", fake_backtest)
    pipe = OptimizationPipeline(PipelineConfig(symbols=["lh2703"]))
    holder["pipe"] = pipe
    report = pipe.run(from_step=0, to_step=3)
    statuses = [s["status"] for s in report["steps"]]
    assert report["cancelled"] is True
    assert statuses[0] == "done"
    assert all(status == "cancelled" for status in statuses[1:])
    assert any(d.get("item") == "全流程停止" for d in report["diagnosis"])

    # 运行前已请求停止：第一步都不执行
    pipe2 = OptimizationPipeline(PipelineConfig(symbols=["lh2703"]))
    pipe2.request_cancel()
    report2 = pipe2.run()
    assert report2["cancelled"] is True
    assert all(s["status"] == "cancelled" for s in report2["steps"])


def test_cancel_stops_optimizer_filter_and_scan(monkeypatch) -> None:
    from src.backtest import optimizer
    from src.research.filter_combo import run_filter_combos
    from src.research.scan import scan_regularities

    def cancel() -> bool:
        return True

    frame = pd.DataFrame({"close": [1.0, 2.0, 3.0]})
    with pytest.raises(PipelineCancelled):
        optimizer._score_grid_on_slice(
            {},
            symbol="fu0",
            engine_name="ema_swing",
            combos=[()],
            keys=[],
            train_signal=frame,
            train_trail=None,
            min_trades=1,
            cancel=cancel,
        )

    def fail_run(*_args, **_kwargs):
        raise AssertionError("取消后不应继续跑过滤器回测")

    monkeypatch.setattr("src.research.filter_combo.dispatch_backtest", fail_run)
    with pytest.raises(PipelineCancelled):
        run_filter_combos(
            {},
            symbols=["fu0"],
            combos=[{"name": "baseline", "label": "baseline", "overrides": {}}],
            cancel=cancel,
        )
    with pytest.raises(PipelineCancelled):
        scan_regularities({"fu0": frame}, require_cross_symbol=False, cancel=cancel)


def test_step_6_applies_exposure_limits_and_emits_diagnosis(monkeypatch) -> None:
    import src.backtest.portfolio as portfolio_mod

    captured: dict = {}

    def fake_portfolio(cfg, *, symbols, mode, cancel=None):
        captured["cfg"] = copy.deepcopy(cfg)
        captured["cancel"] = cancel
        return {
            "initial_capital": 100_000.0,
            "performance": SimpleNamespace(profit_factor=1.2, net_pnl=500.0, trades=4),
            "margin_peak": 90_000.0,
            "margin_peak_pct": 0.90,
            "margin_ok": False,
            "margin_stress_peak": 135_000.0,
            "margin_stress_pct": 1.35,
            "margin_stress_ok": False,
            "max_margin_usage": 55.0,
            "max_heat_pct": 4.0,
            "daily_loss_limit": 1234.0,
            "shared_capital": {
                "trades_total": 3,
                "trades_accepted": 2,
                "trades_rejected": 1,
                "heat_budget": 4_000.0,
                "heat_peak": 5_000.0,
                "heat_peak_pct": 0.05,
                "blocked_days": ["2024-01-02"],
                "rejected": [{"reason": "保证金不足"}],
            },
            "skipped": [],
        }

    monkeypatch.setattr(portfolio_mod, "run_portfolio_backtest", fake_portfolio)
    pipe = OptimizationPipeline(
        PipelineConfig(
            symbols=["a", "b"],
            portfolio_margin_limit_pct=55.0,
            portfolio_heat_limit_pct=4.0,
            portfolio_daily_loss_limit=1234.0,
        )
    )
    pipe.cfg_dict = {
        "strategy": {"engine": "ema_swing", "ema_swing": {}},
        "risk": {
            "margin_usage_pct": 80.0,
            "max_daily_loss": 3000.0,
            "portfolio": {"max_heat_pct": 6.0},
        },
    }
    pipe.results["robustness"] = {"diagnosis": []}
    pipe.step_6_combo_validation()

    risk = captured["cfg"]["risk"]
    assert risk["margin_usage_pct"] == 55.0
    assert risk["portfolio"]["max_heat_pct"] == 4.0
    assert risk["max_daily_loss"] == 1234.0
    assert callable(captured["cancel"])
    combo = pipe.results["combo_validation"]
    assert combo["combo_pf"] == 1.2
    items = {d["item"]: d for d in combo["exposure_diagnosis"]}
    assert items["组合 保证金占用"]["severity"] == "block"
    assert items["组合 压力保证金"]["severity"] == "warn"
    assert items["组合 风险热度"]["severity"] == "warn"
    assert "共享资金池拒开" in items["组合 共享资金池拒开"]["item"]
    assert items["组合 共享资金池拒开"]["severity"] == "warn"
    assert items["组合 日亏熔断"]["severity"] == "warn"
    # 组合诊断同时并入稳健性诊断，供报告和最终返回使用
    refreshed = pipe.results["robustness"]["diagnosis"]
    assert any(d["item"] == "组合 保证金占用" for d in refreshed)

    # None 时跟随 config，不覆盖
    pipe2 = OptimizationPipeline(PipelineConfig(symbols=["a"]))
    pipe2.cfg_dict = {
        "strategy": {"engine": "ema_swing", "ema_swing": {}},
        "risk": {
            "margin_usage_pct": 80.0,
            "max_daily_loss": 3000.0,
            "portfolio": {"max_heat_pct": 6.0},
        },
    }
    pipe2.step_6_combo_validation()
    risk2 = captured["cfg"]["risk"]
    assert risk2["margin_usage_pct"] == 80.0
    assert risk2["portfolio"]["max_heat_pct"] == 6.0
    assert risk2["max_daily_loss"] == 3000.0


def test_step_6_cancel_is_not_swallowed(monkeypatch) -> None:
    import src.backtest.portfolio as portfolio_mod

    def fake_portfolio(*_args, **_kwargs):
        raise PipelineCancelled()

    monkeypatch.setattr(portfolio_mod, "run_portfolio_backtest", fake_portfolio)
    pipe = OptimizationPipeline(PipelineConfig(symbols=["a"]))
    pipe.cfg_dict = {"strategy": {"engine": "ema_swing"}, "risk": {}}
    with pytest.raises(PipelineCancelled):
        pipe.step_6_combo_validation()


def test_portfolio_exposure_diagnosis_handles_unlimited_config() -> None:
    from src.backtest.portfolio import portfolio_exposure_diagnosis

    items = portfolio_exposure_diagnosis(
        {
            "initial_capital": 100_000.0,
            "margin_peak": 10_000.0,
            "margin_peak_pct": 0.10,
            "max_margin_usage": None,
            "max_heat_pct": None,
        },
        scope="组合",
    )
    assert len(items) == 1
    assert items[0]["severity"] == "info"
    assert "未设置组合敞口限额" in items[0]["threshold"]
