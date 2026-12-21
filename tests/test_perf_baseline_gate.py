"""第二阶段 #4 性能基准验收：慢 20% 以上要报警。

验收点：
1. 基线文件存在且可读；
2. 当本次值相对基线慢 20% 以上（ratio > 1.2）时，`perf_report --strict` 返回非零；
3. 当本次值相对基线快 20% 以内时，不报警；
4. 吞吐类指标反过来：慢 15% 以上（ratio < 0.85）报警。

不跑真实 perf 用例（太慢），直接构造 result JSON 喂给 perf_report。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tools.perf_report import build_markdown, evaluate_case, load_baseline


def _write_result(results_dir: Path, *, case_id: str, headline: float, threshold: float = 100.0) -> None:
    """构造一份最小 result JSON。"""
    results_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "run_id": "test-run",
        "generated_at": "2026-12-21T20:00:00",
        "env": {
            "machine": "test",
            "platform": "Windows",
            "cpu": "test",
            "cores": 8,
            "ram_gb": 16,
            "python": "3.12.10",
            "deps_hash": "abc123",
            "strict": True,
        },
        "cases": [
            {
                "case": case_id,
                "unit": "ms",
                "samples": [headline],
                "median": headline,
                "p95": headline,
                "headline": headline,
                "threshold": threshold,
                "higher_is_better": False,
                "relative_floor": 0.0,
                "passed": True,
                "note": "",
            }
        ],
    }
    (results_dir / "result-20261221-200000.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )


def _write_baseline(results_dir: Path, *, case_id: str, value: float) -> None:
    baseline = {
        "generated_at": "2026-12-01T00:00:00",
        "env": {"machine": "test", "deps_hash": "abc123"},
        "cases": {case_id: value},
    }
    (results_dir / "baseline.json").write_text(json.dumps(baseline), encoding="utf-8")


# ── 单元：evaluate_case 的 ratio 判定 ──────────────────────────


def test_ratio_above_1_2_fails() -> None:
    """耗时类：本次 / 基线 > 1.2 时 ratio_ok=False。"""
    case = {
        "case": "PERF-TEST",
        "unit": "ms",
        "headline": 130.0,  # 基线 100，慢 30%
        "threshold": 1000.0,  # 绝对阈值很大，不拦
        "higher_is_better": False,
        "relative_floor": 0.0,
    }
    result = evaluate_case(case, {"PERF-TEST": 100.0})
    assert result["ratio"] == pytest.approx(1.3)
    assert result["ratio_ok"] is False
    assert result["passed"] is False


def test_ratio_exactly_1_2_passes() -> None:
    """耗时类：恰好 1.2 不报警（≤1.2 通过）。"""
    case = {
        "case": "PERF-TEST",
        "unit": "ms",
        "headline": 120.0,
        "threshold": 1000.0,
        "higher_is_better": False,
        "relative_floor": 0.0,
    }
    result = evaluate_case(case, {"PERF-TEST": 100.0})
    assert result["ratio"] == pytest.approx(1.2)
    assert result["ratio_ok"] is True
    assert result["passed"] is True


def test_ratio_below_1_2_passes() -> None:
    """耗时类：慢 10% 以内通过。"""
    case = {
        "case": "PERF-TEST",
        "unit": "ms",
        "headline": 110.0,
        "threshold": 1000.0,
        "higher_is_better": False,
        "relative_floor": 0.0,
    }
    result = evaluate_case(case, {"PERF-TEST": 100.0})
    assert result["ratio_ok"] is True
    assert result["passed"] is True


def test_ratio_improvement_passes() -> None:
    """耗时类：变快（ratio < 1）通过。"""
    case = {
        "case": "PERF-TEST",
        "unit": "ms",
        "headline": 50.0,
        "threshold": 1000.0,
        "higher_is_better": False,
        "relative_floor": 0.0,
    }
    result = evaluate_case(case, {"PERF-TEST": 100.0})
    assert result["ratio"] == pytest.approx(0.5)
    assert result["passed"] is True


def test_throughput_ratio_below_0_85_fails() -> None:
    """吞吐类：本次 / 基线 < 0.85（慢 15%）时失败。"""
    case = {
        "case": "PERF-THROUGHPUT",
        "unit": "bars/s",
        "headline": 800.0,  # 基线 1000，慢 20%
        "threshold": 100.0,  # 绝对阈值很低，不拦
        "higher_is_better": True,
        "relative_floor": 0.0,
    }
    result = evaluate_case(case, {"PERF-THROUGHPUT": 1000.0})
    assert result["ratio"] == pytest.approx(0.8)
    assert result["ratio_ok"] is False
    assert result["passed"] is False


def test_throughput_ratio_exactly_0_85_passes() -> None:
    """吞吐类：恰好 0.85 不报警。"""
    case = {
        "case": "PERF-THROUGHPUT",
        "unit": "bars/s",
        "headline": 850.0,
        "threshold": 100.0,
        "higher_is_better": True,
        "relative_floor": 0.0,
    }
    result = evaluate_case(case, {"PERF-THROUGHPUT": 1000.0})
    assert result["ratio_ok"] is True
    assert result["passed"] is True


def test_noisy_floor_skips_ratio_gate() -> None:
    """绝对差值 ≤ relative_floor 时只看绝对阈值，不看 ratio。"""
    case = {
        "case": "PERF-NOISY",
        "unit": "ms",
        "headline": 1.76,  # 基线 1.0，ratio 1.76 但绝对差 0.76 ≤ floor 5
        "threshold": 2000.0,
        "higher_is_better": False,
        "relative_floor": 5.0,
    }
    result = evaluate_case(case, {"PERF-NOISY": 1.0})
    assert result["ratio_ok"] is True  # 被 relative_floor 兜住
    assert result["passed"] is True


def test_no_baseline_skips_ratio_gate() -> None:
    """没有基线时不做 ratio 判定，只看绝对阈值。"""
    case = {
        "case": "PERF-NEW",
        "unit": "ms",
        "headline": 100.0,
        "threshold": 1000.0,
        "higher_is_better": False,
        "relative_floor": 0.0,
    }
    result = evaluate_case(case, {})
    assert result["ratio"] is None
    assert result["ratio_ok"] is True
    assert result["passed"] is True


# ── 端到端：perf_report --strict 退出码 ───────────────────────


def test_strict_exit_code_when_slow_20_percent(tmp_path: Path) -> None:
    """慢 30% 时 perf_report --strict 返回 1。"""
    _write_baseline(tmp_path, case_id="PERF-TEST", value=100.0)
    _write_result(tmp_path, case_id="PERF-TEST", headline=130.0, threshold=1000.0)

    proc = subprocess.run(
        [sys.executable, "tools/perf_report.py", "--results-dir", str(tmp_path), "--strict"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 1
    assert "失败" in proc.stdout or "失败" in proc.stderr


def test_strict_exit_code_when_within_20_percent(tmp_path: Path) -> None:
    """慢 10% 以内时 perf_report --strict 返回 0。"""
    _write_baseline(tmp_path, case_id="PERF-TEST", value=100.0)
    _write_result(tmp_path, case_id="PERF-TEST", headline=110.0, threshold=1000.0)

    proc = subprocess.run(
        [sys.executable, "tools/perf_report.py", "--results-dir", str(tmp_path), "--strict"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0


def test_strict_exit_code_when_improved(tmp_path: Path) -> None:
    """变快时 perf_report --strict 返回 0。"""
    _write_baseline(tmp_path, case_id="PERF-TEST", value=100.0)
    _write_result(tmp_path, case_id="PERF-TEST", headline=50.0, threshold=1000.0)

    proc = subprocess.run(
        [sys.executable, "tools/perf_report.py", "--results-dir", str(tmp_path), "--strict"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0


def test_report_marks_failed_case_in_markdown(tmp_path: Path) -> None:
    """慢 30% 时 Markdown 报告里明确标注「失败」和比值。"""
    _write_baseline(tmp_path, case_id="PERF-TEST", value=100.0)
    _write_result(tmp_path, case_id="PERF-TEST", headline=130.0, threshold=1000.0)

    baseline = load_baseline(tmp_path / "baseline.json")
    results = json.loads((tmp_path / "result-20261221-200000.json").read_text(encoding="utf-8"))
    report = build_markdown([results], baseline)
    assert "失败" in report
    assert "1.30" in report  # 比值
    assert "超过 1.2 相对门禁" in report


# ── 基线文件存在性 ──────────────────────────────────────────


def test_project_has_baseline_file() -> None:
    """项目根目录 build/perf/baseline.json 必须存在（第二阶段 #4 验收点）。"""
    baseline_path = Path(__file__).resolve().parents[1] / "build" / "perf" / "baseline.json"
    assert baseline_path.exists(), "性能基线文件缺失"
    baseline = load_baseline(baseline_path)
    assert "cases" in baseline
    assert len(baseline["cases"]) >= 5, "基线至少包含 5 个用例"
    # 基线里的值都是正数
    for case_id, value in baseline["cases"].items():
        assert isinstance(value, (int, float)), f"{case_id} 基线值不是数字"
        assert value > 0, f"{case_id} 基线值必须为正"
