"""策略优化顾问：只看训练段，建议不能直接变成写入。"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.backtest.optimize_guide import (
    ADVICE_MARK,
    OptimizeGuideError,
    ask_optimize_guide,
    build_train_brief,
    narrow_grid,
    parse_advice,
    save_guide_context,
    train_only_trials,
)
from src.backtest.optimizer import drop_skipped_combos, params_match_skip
from src.llm.settings import settings_from_cfg, skill_enabled


def _context() -> dict:
    return {
        "symbol": "lh2703",
        "engine": "ema_swing",
        "timeframe": "15",
        "depth": "标准",
        "algorithm": "穷举",
        "grid": {"ema_fast": [10, 15, 20], "ema_slow": [40, 60]},
        "best_params": {"ema_fast": 15, "ema_slow": 40},
        "holdout_performance": {"net_pnl": 99999},
        "freeze": {"net_pnl": 88888},
        "trials": [
            {
                "params": {"ema_fast": 15, "ema_slow": 40},
                "score": 1.2,
                "performance": {"net_pnl": 1200, "trades": 8, "max_drawdown": 300, "win_rate": 0.5},
                "holdout_performance": {"net_pnl": 77777},
            },
            {
                "params": {"ema_fast": 10, "ema_slow": 60},
                "score": 0.4,
                "performance": {"net_pnl": 200, "trades": 6, "max_drawdown": 500},
            },
        ],
    }


def test_brief_keeps_train_scores_and_hides_exam_numbers() -> None:
    brief = build_train_brief(_context())
    assert "训练得分" in brief
    assert "1200" in brief
    assert "99999" not in brief
    assert "88888" not in brief
    assert "77777" not in brief
    assert "检验" not in brief
    assert "ema_fast" in brief


def test_saved_context_drops_holdout_fields(tmp_path: Path) -> None:
    save_guide_context(tmp_path, _context())
    text = (tmp_path / "data" / "optimize_guide_context.json").read_text(encoding="utf-8")
    assert "99999" not in text
    assert "77777" not in text
    assert "ema_fast" in text
    rows = train_only_trials(_context()["trials"])
    assert "holdout_performance" not in rows[0]


def test_parse_advice_only_keeps_known_bands() -> None:
    grid = {"ema_fast": [10, 15, 20], "ema_slow": [40, 60]}
    text = """这是建议，不是写入配置。

下一轮保留的旋钮
- ema_fast: 15, 20, 99
- 不存在的旋钮: 1

不要再试的组合
- ema_fast=20 且 ema_slow=40

说明
旁边的档也要看。
"""
    plan = parse_advice(text, grid)
    assert plan.keep["ema_fast"] == [15, 20]
    assert plan.skip_rules == [{"ema_fast": 20, "ema_slow": 40}]
    narrowed = narrow_grid(grid, plan, {"ema_fast": 15, "ema_slow": 60})
    assert narrowed["ema_fast"] == [15, 20]
    # 没点名的慢线钉在上一轮训练最好的那一档，不退回别的旧值。
    assert narrowed["ema_slow"] == [60]


def test_parse_advice_rejects_empty_keep() -> None:
    with pytest.raises(OptimizeGuideError, match="没有读出"):
        parse_advice("这是建议，不是写入配置。\n说明\n随便看看。", {"ema_fast": [10]})


def test_skip_rules_drop_only_matching_combos() -> None:
    combos = [(15, 40), (20, 40), (20, 60)]
    kept = drop_skipped_combos(combos, ["ema_fast", "ema_slow"], [{"ema_fast": 20, "ema_slow": 40}])
    assert kept == [(15, 40), (20, 60)]
    assert params_match_skip({"ema_fast": 20, "ema_slow": 40}, [{"ema_fast": 20.0, "ema_slow": 40}])


def test_optimize_guide_opens_with_review_skill() -> None:
    settings = settings_from_cfg({"llm": {"enabled_skills": ["review"]}})
    assert skill_enabled(settings, "optimize_guide")
    closed = settings_from_cfg({"llm": {"enabled_skills": ["factor"]}})
    assert not skill_enabled(closed, "optimize_guide")


def test_ask_guide_uses_own_prompt_and_hides_exam(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, str] = {}

    def _fake_skill(skill_id, user_text, **_kwargs):
        seen["skill"] = skill_id
        seen["user"] = user_text
        return "下一轮保留的旋钮\n- ema_fast: 15\n\n不要再试的组合\n无\n"

    monkeypatch.setattr("src.backtest.optimize_guide.run_skill", _fake_skill)
    text = ask_optimize_guide(_context(), cfg={}, api_key="test-key")
    assert seen["skill"] == "optimize_guide"
    assert "99999" not in seen["user"]
    assert "77777" not in seen["user"]
    assert text.startswith(ADVICE_MARK)


def test_optimize_panel_guide_buttons_start_disabled(qapp, tmp_path) -> None:
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.optimize_page import OptimizePanel

    panel = OptimizePanel(AppContext(root=tmp_path, cfg={"strategy": {"engine": "ema_swing"}}))
    assert panel.guide_btn.text() == "让大模型建议下一轮搜哪里"
    assert panel.narrow_btn.text() == "按建议再搜一轮"
    assert panel.guide_btn.isEnabled() is False
    assert panel.narrow_btn.isEnabled() is False
    assert panel.algorithm.currentText() == "穷举"
