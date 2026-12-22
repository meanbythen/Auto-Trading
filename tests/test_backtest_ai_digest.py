"""ai_digest / ai_comment 的纯函数测试。

不联网、不调模型：全部用临时目录伪造一份回测归档，验证摘要内容和会话读写。
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from src.backtest import ai_comment, ai_digest

EXP_ID = "20260101T101010-abcdef123456"


def _write(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _make_archive(root: Path, *, with_bars: bool = True, engine: str = "ema_swing") -> Path:
    """造一份最小可读的回测归档。"""
    folder = root / "data" / "experiments" / EXP_ID
    folder.mkdir(parents=True, exist_ok=True)
    _write(
        root / "data" / "experiments" / "index.json",
        {
            "experiments": [
                {
                    "experiment_id": EXP_ID,
                    "kind": "backtest",
                    "created_at": "2026-01-01T10:10:10",
                    "symbol": "fu2701",
                    "engine": engine,
                    "timeframe": "15",
                }
            ]
        },
    )
    _write(
        folder / "manifest.json",
        {
            "created_at": "2026-01-01T10:10:10",
            "kind": "backtest",
            "details": {
                "symbol": "fu2701",
                "engine": engine,
                "timeframe": "15",
                "trail_timeframe": "30",
                "start_date": "2025-12-01",
                "end_date": "2026-01-01",
            },
        },
    )
    _write(
        folder / "report.json",
        {
            "symbol": "fu2701",
            "timeframe": "15",
            "performance": {
                "trades": 40,
                "wins": 22,
                "losses": 18,
                "win_rate": 0.55,
                "net_pnl": 12000.0,
                "payoff": 1.4,
                "profit_factor": 1.5,
                "max_drawdown": 3000.0,
                "max_drawdown_pct": 0.1,
                "sharpe": 1.2,
            },
            "trades": [
                {"entry_time": "2025-12-02T09:15:00", "pnl": 500.0},
                {"entry_time": "2025-12-03T09:15:00", "pnl": -200.0},
                {"entry_time": "2025-12-04T09:15:00", "pnl": 300.0},
            ],
            "analysis": {
                "robustness": {
                    "pbo": {"pbo": 0.25, "n_strategies": 4, "n_partitions": 8},
                    "dsr": {"dsr": 0.4, "sharpe": 1.2, "n_trials": 4},
                    "bootstrap": {"low": -5.0, "high": 60.0, "mean": 30.0, "n": 500},
                }
            },
            "joint_perturbation": {"cliff": False, "points": [{"net_pnl": 9000.0}, {"net_pnl": 12000.0}]},
            "evaluation": {"conclusion_text": "观察", "watch_items": ["震荡组"]},
        },
    )
    if with_bars:
        rows = ["datetime,open,high,low,close,volume,oi"]
        price = 3000.0
        for day in range(1, 25):
            for hour, minute in ((9, 15), (9, 30), (13, 45)):
                rows.append(
                    f"2025-12-{day:02d} {hour:02d}:{minute:02d}:00,{price:.1f},"
                    f"{price + 8:.1f},{price - 8:.1f},{price + 2:.1f},100,1000"
                )
                price += 4 if day % 2 else -3
        payload = "\n".join(rows) + "\n"
        bar_path = folder / "data" / "segment_001_signal.csv.gz"
        bar_path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(bar_path, "wt", encoding="utf-8") as fh:
            fh.write(payload)
    return folder


def test_build_digest_contains_all_sections(tmp_path: Path) -> None:
    _make_archive(tmp_path)
    digest = ai_digest.build_digest(tmp_path, EXP_ID)
    for keyword in ("该次回测的绩效", "这段行情长什么样", "策略在每类行情里的表现", "稳健性与过拟合检验"):
        assert keyword in digest
    assert "净盈亏 12000" in digest
    assert "PBO 25.00%" in digest
    assert "DSR 0.400" in digest


def test_build_digest_reports_missing_bars(tmp_path: Path) -> None:
    """归档没有 K 线时要说缺失，不能让模型凭空推测走势。"""
    _make_archive(tmp_path, with_bars=False)
    digest = ai_digest.build_digest(tmp_path, EXP_ID)
    assert "没有可读的信号 K 线" in digest


def test_build_digest_flags_identical_perturbation(tmp_path: Path) -> None:
    """扰动结果完全相同时要说明，不能当成「参数平台很稳」。"""
    folder = _make_archive(tmp_path)
    report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    report["joint_perturbation"] = {"cliff": False, "points": [{"net_pnl": 1.0}, {"net_pnl": 1.0}]}
    _write(folder / "report.json", report)
    digest = ai_digest.build_digest(tmp_path, EXP_ID)
    assert "结果完全相同" in digest


def test_digest_meta_falls_back_to_manifest(tmp_path: Path) -> None:
    _make_archive(tmp_path)
    meta = ai_digest.digest_meta(tmp_path, EXP_ID)
    assert meta["symbol"] == "fu2701"
    assert meta["engine"] == "ema_swing"
    assert meta["timeframe"] == "15"


def test_session_key_is_per_experiment() -> None:
    assert ai_digest.session_key_for(EXP_ID) != ai_digest.session_key_for("other-exp")
    assert EXP_ID in ai_digest.session_key_for(EXP_ID)


def test_attach_and_strip_comment_round_trip() -> None:
    digest = "摘要正文\n第二行"
    text = ai_comment.attach_comment(digest, "模型意见")
    assert ai_comment.COMMENT_START in text
    assert ai_comment.strip_comment(text) == digest


def test_attach_comment_rejects_empty() -> None:
    from src.llm.errors import LlmError

    with pytest.raises(LlmError):
        ai_comment.attach_comment("摘要", "   ")


def test_session_round_trip(tmp_path: Path) -> None:
    session = ai_comment.load_session(tmp_path, EXP_ID)
    assert session["turns"] == []
    session["turns"] = [
        {"role": "user", "content": "震荡段为什么亏"},
        {"role": "assistant", "content": "因为样本里震荡段胜率偏低"},
    ]
    ai_comment.save_session(tmp_path, EXP_ID, session)
    loaded = ai_comment.load_session(tmp_path, EXP_ID)
    assert len(loaded["turns"]) == 2
    transcript = ai_comment.format_transcript(loaded)
    assert "震荡段为什么亏" in transcript


def test_save_session_bad_root_does_not_raise(tmp_path: Path) -> None:
    """目录写不进去时只记日志，不该把页面搞崩。"""
    bad = tmp_path / "file-as-dir"
    bad.write_text("x", encoding="utf-8")
    ai_comment.save_session(bad, EXP_ID, {"turns": []})


def test_backtest_skills_open_with_review() -> None:
    """复盘开着时回测分析和追问要一起开放，否则点「生成分析」会报「还没开放」。"""
    from src.llm.settings import settings_from_cfg, skill_enabled

    settings = settings_from_cfg({"llm": {"enabled_skills": ["review"]}})
    assert skill_enabled(settings, "backtest_analysis")
    assert skill_enabled(settings, "backtest_followup")
    closed = settings_from_cfg({"llm": {"enabled_skills": ["factor"]}})
    assert not skill_enabled(closed, "backtest_analysis")
    assert not skill_enabled(closed, "backtest_followup")
