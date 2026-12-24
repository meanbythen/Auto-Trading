"""策略代码级审查：材料怎么拼、预算怎么裁、结果存哪里、回答长度用哪个上限。"""

from __future__ import annotations

import json

import pytest

from src.backtest import strategy_code_review as review
from src.llm.settings import settings_from_cfg, skill_enabled
from src.llm.skills import get_skill
from src.llm.errors import LlmError


def _archive(root, exp_id: str = "EXP-CODE-1") -> str:
    """造一份最小归档：manifest 带策略腿快照，report 带绩效。"""
    folder = root / "data" / "experiments" / exp_id
    folder.mkdir(parents=True, exist_ok=True)
    config = {
        "strategy": {
            "legs": [
                {
                    "symbol": "fu2703",
                    "engine": "dual_ma",
                    "timeframe": "15",
                    "trail_timeframe": "30",
                    "params": {"dual_ma": {"fast": 5, "slow": 20}},
                    "modules": {"stop": {"kind": "atr", "mult": 2.0}},
                    "enabled": True,
                }
            ]
        }
    }
    manifest = {
        "experiment_id": exp_id,
        "created_at": "2026-12-23T00:00:00",
        "kind": "backtest",
        "details": {"symbol": "fu2703", "engine": "dual_ma", "timeframe": "15"},
        "config": {"snapshot": config},
    }
    (folder / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    report = {
        "symbol": "fu2703",
        "timeframe": "15",
        "performance": {"trades": 12, "wins": 7, "losses": 5, "win_rate": 0.583, "net_pnl": 3200},
    }
    (folder / "report.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    return exp_id


def test_material_carries_leg_config_engine_source_and_digest(tmp_path):
    """材料里要能看到：这条腿的参数、引擎源码（带行号）、这份回测的绩效证据。"""
    exp = _archive(tmp_path)
    material, meta = review.build_review_material(tmp_path, exp)

    assert meta["engine"] == "dual_ma"
    assert meta["engine_file"] == "src/strategy/dual_ma.py"
    assert meta["symbol"] == "fu2703"
    assert "# 一、待审策略腿" in material
    assert '"fast": 5' in material  # 腿参数原样带上
    assert "# 三、策略引擎源码" in material
    assert "src/strategy/dual_ma.py" in material
    assert "  1| " in material or "| \"\"\"" in material  # 每行都带行号前缀
    assert "# 五、这份回测的证据" in material
    assert "净盈亏" in material or "3,200" in material
    assert meta["chars"] == len(material)


def test_material_budget_truncates_and_says_what_is_missing(tmp_path):
    """预算不够时必须明说哪些文件没带上，不能让模型以为代码里没有。"""
    exp = _archive(tmp_path)
    material, meta = review.build_review_material(tmp_path, exp, max_chars=60_000)

    assert len(material) <= 60_000 + 40  # 只允许末尾那行省略提示超出
    notes = material.split("# 六、材料说明")[-1]
    assert "材料上限 60000 字符" in notes
    # 要么有文件被截断，要么有文件被预算挡在外面，两种情况都要写在材料说明里
    assert "被截断的文件" in notes or "因预算没纳入的模块" in notes
    assert meta["skipped_files"] or "截断" in notes


def test_material_rejects_archive_without_legs(tmp_path):
    """归档里没有策略腿就直接报错，不能拿空材料去问模型。"""
    with pytest.raises(LlmError):
        review.build_review_material(tmp_path, "NOT-EXIST")


def test_max_chars_from_cfg_is_clamped():
    """配置里的材料上限有上下界，写错就用默认值。"""
    assert review.max_chars_from_cfg(None) == review.DEFAULT_MAX_MATERIAL_CHARS
    assert review.max_chars_from_cfg({"llm": {"code_review_max_chars": 80_000}}) == 80_000
    assert review.max_chars_from_cfg({"llm": {"code_review_max_chars": 5}}) == review.MIN_MATERIAL_CHARS
    assert (
        review.max_chars_from_cfg({"llm": {"code_review_max_chars": 999_999}})
        == review.MAX_MATERIAL_CHARS
    )


def test_review_skill_is_registered_and_allowed(tmp_path):
    """新模块要登记提示词，并且在复盘密钥下允许调用；回答上限单独放大。"""
    skill = get_skill("strategy_code_review")
    assert skill.max_tokens == 4000
    assert skill.timeout_sec >= 120
    settings = settings_from_cfg({"llm": {"enabled_skills": ["review"]}})
    assert skill_enabled(settings, "strategy_code_review")
    narrow = settings_from_cfg({"llm": {"enabled_skills": ["backtest_analysis"]}})
    assert not skill_enabled(narrow, "strategy_code_review")


def test_review_call_uses_skill_max_tokens(tmp_path, monkeypatch):
    """真正发请求时要带 4000 token 上限和材料里的行号，不能被默认 1800 截断。"""
    captured: dict = {}

    def fake_chat(settings, messages, *, api_key, opener=None, max_tokens=1800, timeout_sec=90):
        captured["max_tokens"] = max_tokens
        captured["timeout"] = timeout_sec
        captured["user"] = messages[-1]["content"]
        return "这是模型意见，不是下单指令。\n一、这条策略的思想复原……"

    monkeypatch.setattr("src.llm.service.chat", fake_chat)
    cfg = {"llm": {"enabled_skills": ["review"]}}
    text = review.review_strategy_code("# 三、策略引擎源码\n  1| class DualMa:", cfg=cfg, api_key="k")
    assert "模型意见" in text
    assert captured["max_tokens"] == 4000
    assert captured["timeout"] >= 120
    assert "class DualMa" in captured["user"]


def test_save_review_writes_under_data_strategy_reviews(tmp_path):
    """审查结果存到 data/strategy_reviews，文件名带实验编号和引擎名。"""
    path = review.save_review(
        tmp_path,
        "EXP-CODE-1",
        "dual_ma",
        "这是模型意见，不是下单指令。",
        meta={"engine_name": "双均线", "symbol": "fu2703", "timeframe": "15"},
    )
    assert path.parent == tmp_path / "data" / "strategy_reviews"
    assert path.name == "EXP-CODE-1__dual_ma.md"
    body = path.read_text(encoding="utf-8")
    assert "双均线" in body
    assert "fu2703 / 15" in body
    assert "不是下单指令" in body
