"""测试 src/trader/order_timeline.py。

elapsed_ms / load_rows / format_recent_text / set_record_listener 都是纯逻辑。
OrderTimeline.record 的 GUI 路径需要真实工作区和 SQLite，不测。
"""

from __future__ import annotations

import json
from pathlib import Path

from src.trader.order_timeline import (
    OrderTimeline,
    elapsed_ms,
    format_recent_text,
    load_rows,
    set_record_listener,
)


# ---- elapsed_ms ----

def test_elapsed_ms_ok() -> None:
    start = "2026-12-21T10:00:00+08:00"
    end = "2026-12-21T10:00:01+08:00"
    ms = elapsed_ms(start, end)
    assert ms == 1000.0


def test_elapsed_ms_none_input() -> None:
    assert elapsed_ms(None, "2026-01-01") is None
    assert elapsed_ms("2026-01-01", None) is None
    assert elapsed_ms("", "2026-01-01") is None


def test_elapsed_ms_bad_format() -> None:
    """非法时间串走 except → None。"""
    assert elapsed_ms("not-a-time", "2026-01-01") is None
    assert elapsed_ms("2026-01-01", "also-bad") is None


# ---- set_record_listener ----

def test_set_record_listener_roundtrip() -> None:
    called: list[dict] = []

    def listener(row: dict) -> None:
        called.append(row)

    set_record_listener(listener)
    # OrderTimeline 有 root 时会调 listener，这里用一个临时目录
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        tl = OrderTimeline(d)
        tl.record("order_sent", trace_id="t-1", symbol="fu2703")
        assert len(called) == 1
    set_record_listener(None)  # 清理


# ---- OrderTimeline (内存模式) ----

def test_timeline_in_memory() -> None:
    """root 为空 → 只留内存，不写盘。"""
    tl = OrderTimeline(None)
    tl.record("bar_closed", trace_id="t-1", symbol="fu2703")
    tl.record("strategy_decision", trace_id="t-1", direction="buy")
    assert len(tl.rows) == 2
    assert tl.path is None


def test_timeline_cleans_old_rows() -> None:
    """超过 2000 条 → 砍到 1000。"""
    tl = OrderTimeline(None)
    for i in range(2001):
        tl.record("test", trace_id=f"t-{i}")
    assert len(tl.rows) == 1000


# ---- load_rows (临时目录) ----

def test_load_rows_basic(tmp_path: Path) -> None:
    """读当前轮转 JSONL，过滤 trace_id。"""
    folder = tmp_path / "data"
    folder.mkdir()
    p = folder / "order_timeline.jsonl"
    rows = [
        {"ts": "2026-12-21T10:00:00", "trace_id": "t-1", "stage": "order_sent", "symbol": "fu2703"},
        {"ts": "2026-12-21T10:00:01", "trace_id": "t-1", "stage": "trade", "symbol": "fu2703"},
        {"ts": "2026-12-21T10:00:02", "trace_id": "t-2", "stage": "order_sent", "symbol": "rb2710"},
    ]
    p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    out = load_rows(tmp_path, trace_id="t-1")
    assert len(out) == 2
    assert out[0]["trace_id"] == "t-1"


def test_load_rows_bad_lines_skipped(tmp_path: Path) -> None:
    """坏行（非 JSON、非 dict）不影响其他。"""
    folder = tmp_path / "data"
    folder.mkdir()
    p = folder / "order_timeline.jsonl"
    p.write_text(
        json.dumps({"ts": "a", "trace_id": "t", "stage": "ok"}) + "\n"
        + "this is not json\n"
        + json.dumps("a plain string") + "\n"
        + json.dumps({"ts": "b", "trace_id": "t", "stage": "also ok"}) + "\n",
        encoding="utf-8",
    )
    rows = load_rows(tmp_path)
    assert len(rows) == 2


def test_load_rows_missing_file(tmp_path: Path) -> None:
    assert load_rows(tmp_path) == []


# ---- format_recent_text ----

def test_format_empty(tmp_path: Path) -> None:
    text = format_recent_text(tmp_path)
    assert "还没有订单时间线" in text


def test_format_recent_groups_by_trace(tmp_path: Path) -> None:
    """按 trace_id 分组，每条显示阶段中文名 + 价格/成交号。"""
    folder = tmp_path / "data"
    folder.mkdir()
    p = folder / "order_timeline.jsonl"
    rows = [
        {"ts": "2026-12-21T10:00:00", "trace_id": "abc-1", "stage": "order_sent",
         "symbol": "fu2703", "side": "buy_open", "volume": 2},
        {"ts": "2026-12-21T10:00:01", "trace_id": "abc-1", "stage": "trade",
         "fill_price": 1800.0, "trade_id": "trade-001"},
    ]
    p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    text = format_recent_text(tmp_path)
    assert "abc-1" in text
    assert "fu2703 buy_open 2手" in text
    assert "委托发送" in text  # 中文名映射
    assert "柜台成交" in text
    assert "价1800" in text
    assert "成交号trade-001" in text


def test_format_with_stage_ms_and_slippage(tmp_path: Path) -> None:
    """stage_ms（耗时）和 slip_ticks（滑点）也显示。"""
    folder = tmp_path / "data"
    folder.mkdir()
    p = folder / "order_timeline.jsonl"
    rows = [
        {"ts": "2026-12-21T10:00:00", "trace_id": "abc-1", "stage": "broker_report",
         "symbol": "fu2703", "stage_ms": 123.4, "slip_ticks": 1.5},
    ]
    p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    text = format_recent_text(tmp_path)
    assert "+123.4ms" in text
    assert "滑点+1.50跳" in text


def test_format_unknown_stage_shown_as_is(tmp_path: Path) -> None:
    """不在 names 字典里的 stage 直接显示原名。"""
    folder = tmp_path / "data"
    folder.mkdir()
    p = folder / "order_timeline.jsonl"
    rows = [{"ts": "2026-12-21T10:00:00", "trace_id": "abc-1", "stage": "weird_stage"}]
    p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    text = format_recent_text(tmp_path)
    assert "weird_stage" in text


def test_format_limits_to_recent(tmp_path: Path) -> None:
    """只显示 limit 条（默认 10）。15 个 trace_id → limit=3 → 最后 3 个。"""
    folder = tmp_path / "data"
    folder.mkdir()
    p = folder / "order_timeline.jsonl"
    rows = []
    for i in range(15):
        rows.append({
            "ts": f"2026-12-21T10:{i:02d}:00",
            "trace_id": f"trace-{i}", "stage": "order_sent",
        })
    p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    text = format_recent_text(tmp_path, limit=3)
    # 只保留最后 3 个 trace_id（15 个里 index 12/13/14）
    assert "trace-12" in text
    assert "trace-13" in text
    assert "trace-14" in text
    assert "trace-11" not in text
    assert "trace-0" not in text
