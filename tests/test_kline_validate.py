"""多源 K 线校验：同口径15分钟复核、EMA 交叉、结论分类与页面展示。"""

from __future__ import annotations

import copy
from pathlib import Path

import numpy as np
import pandas as pd

from src.data.bar_store import BarStore, RawBarStore
from src.data.kline_validate import format_validation_text, validate_kline, write_validation_report
from src.data.periods import bars_from_lower_bars
from src.data.quote_check import storage_symbol

CFG = {
    "risk": {"contracts": {"fu": {"price_tick": 1, "multiplier": 10}}},
    "strategy": {"symbols": ["fu2701"], "timeframe": "60"},
    "trade": {"symbol": "fu2701", "volume": 1},
}
SYMBOL = "fu2701"


def _stamps(days: int = 24) -> pd.DatetimeIndex:
    out: list[pd.Timestamp] = []
    for day in range(days):
        base = pd.Timestamp("2026-01-01") + pd.Timedelta(days=day)
        for start, end in (("09:00", "10:15"), ("10:30", "11:30"), ("13:30", "15:00"), ("21:00", "23:00")):
            t = base + pd.Timedelta(hours=int(start[:2]), minutes=int(start[3:])) + pd.Timedelta(minutes=15)
            e = base + pd.Timedelta(hours=int(end[:2]), minutes=int(end[3:]))
            while t <= e:
                out.append(t)
                t += pd.Timedelta(minutes=15)
    return pd.DatetimeIndex(out)


def _frame(idx: pd.DatetimeIndex, offset: float = 0.0) -> pd.DataFrame:
    n = len(idx)
    closes = 100 + np.arange(n) * 0.01 + np.sin(np.arange(n) / 30) * 2 + offset
    return pd.DataFrame(
        {
            "open": closes - 0.1,
            "high": closes + 0.5,
            "low": closes - 0.5,
            "close": closes,
            "volume": 100.0,
        },
        index=idx,
    )


def _seed(root: Path, source: str, period: str, frame: pd.DataFrame) -> None:
    stored = storage_symbol(SYMBOL, source)
    BarStore(root / "data" / "klines" / "market.sqlite").upsert(stored, period, frame)
    RawBarStore(root / "data" / "klines" / "raw.sqlite").upsert(stored, period, source, frame)


def _seed_pair(root: Path, days: int = 24) -> tuple[pd.DataFrame, pd.DataFrame]:
    frame15 = _frame(_stamps(days))
    frame60 = bars_from_lower_bars(frame15, "60", "15", symbol=SYMBOL)
    assert frame60 is not None and len(frame60) > 20
    for src in ("tq", "ths"):
        _seed(root, src, "15", frame15)
        _seed(root, src, "60", frame60)
    return frame15, frame60


def test_validate_identical_sources_ok_and_export(tmp_path) -> None:
    _seed_pair(tmp_path)

    result = validate_kline(tmp_path, SYMBOL, "60", cfg=CFG)

    assert result.status == "ok"
    assert result.conclusion == "多源一致"
    assert result.same_caliber.applicable is True
    assert result.same_caliber.available is True
    assert result.same_caliber.consistent is True
    assert result.ema_pairs
    assert all(pair.full_same and pair.aligned_same for pair in result.ema_pairs)
    assert any(row["项目"] == "结论分类" and row["级别"] == "通过" for row in result.findings)

    text = format_validation_text(result)
    assert "结论  多源一致" in text
    assert "同口径 15 分钟复核" in text

    path = write_validation_report(tmp_path, result)
    assert path.exists()
    from openpyxl import load_workbook

    wb = load_workbook(path, read_only=True)
    try:
        assert {"总览", "结论明细", "来源与EMA", "EMA交叉对照", "15分钟复核", "同刻明细", "问题K线"} <= set(
            wb.sheetnames
        )
    finally:
        wb.close()
    assert (tmp_path / "data" / "K线校验.xlsx").exists()


def test_validate_15m_ok_but_60m_diff_is_binning(tmp_path) -> None:
    _, frame60 = _seed_pair(tmp_path)
    shifted = frame60.copy()
    for col in ("open", "high", "low", "close"):
        shifted[col] = shifted[col] + 2.0
    _seed(tmp_path, "ths", "60", shifted)

    result = validate_kline(tmp_path, SYMBOL, "60", cfg=CFG)

    assert result.status == "watch"
    assert result.conclusion == "周期聚合/时间口径差异"
    assert result.same_caliber.consistent is True
    assert any(row["项目"] == "同刻 OHLC 对比" and row["级别"] == "注意" for row in result.findings)
    assert any(row["项目"] == "同口径15分钟复核" and row["级别"] == "通过" for row in result.findings)


def test_validate_15m_diff_classified_as_underlying_data(tmp_path) -> None:
    _seed_pair(tmp_path)
    frame15_diff = _frame(_stamps(), offset=2.0)
    frame60_diff = bars_from_lower_bars(frame15_diff, "60", "15", symbol=SYMBOL)
    assert frame60_diff is not None
    _seed(tmp_path, "ths", "15", frame15_diff)
    _seed(tmp_path, "ths", "60", frame60_diff)

    result = validate_kline(tmp_path, SYMBOL, "60", cfg=CFG)

    assert result.status == "watch"
    assert result.conclusion == "15分钟底层数据不一致"
    assert result.same_caliber.consistent is False


def test_validate_missing_15m_asks_for_review(tmp_path) -> None:
    _, frame60 = _seed_pair(tmp_path)
    # 删掉同花顺图15分钟，只留下天勤15分钟；目标周期仍保留两家。
    store = BarStore(tmp_path / "data" / "klines" / "market.sqlite")
    store.delete_where("symbol = ? AND period = ?", (storage_symbol(SYMBOL, "ths"), "15"))
    shifted = frame60.copy()
    for col in ("open", "high", "low", "close"):
        shifted[col] = shifted[col] + 2.0
    _seed(tmp_path, "ths", "60", shifted)

    result = validate_kline(tmp_path, SYMBOL, "60", cfg=CFG)

    assert result.same_caliber.applicable is True
    assert result.same_caliber.available is False
    assert result.conclusion == "目标周期价格不一致（待15分钟复核）"
    assert "15分钟" in result.same_caliber.message


def test_validate_ema_difference_from_history_warmup(tmp_path) -> None:
    recent_idx = pd.date_range("2026-03-01 09:00", periods=130, freq="60min")
    recent_close = np.r_[np.full(5, 200.0), np.full(125, 100.0)]
    extra_idx = pd.date_range("2026-02-25 09:00", periods=100, freq="60min")
    extra_close = np.full(100, 100.0)

    def _mk(index: pd.DatetimeIndex, closes: np.ndarray) -> pd.DataFrame:
        closes = np.asarray(closes, dtype=float)
        return pd.DataFrame(
            {
                "open": closes - 0.05,
                "high": closes + 0.5,
                "low": closes - 0.5,
                "close": closes,
                "volume": 100.0,
            },
            index=index,
        )

    sh = _mk(recent_idx, recent_close)
    tq = _mk(extra_idx.append(recent_idx), np.r_[extra_close, recent_close])
    _seed(tmp_path, "tq", "60", tq)
    _seed(tmp_path, "ths", "60", sh)

    result = validate_kline(tmp_path, SYMBOL, "60", cfg=CFG)

    assert result.conclusion == "EMA交叉差异来自历史起点/预热"
    pair = next(item for item in result.ema_pairs if item.pair == "天勤 vs 同花顺图")
    assert pair.full_same is False
    assert pair.aligned_same is True
    assert "历史起点/EMA预热" in pair.note


def test_validate_empty_and_single_source(tmp_path) -> None:
    empty = validate_kline(tmp_path, SYMBOL, "60", cfg=CFG)
    assert empty.status == "empty"
    assert empty.conclusion == "没有可比库存"

    frame = _frame(pd.DatetimeIndex(_stamps(8)))
    _seed(tmp_path, "tq", "60", frame)
    single = validate_kline(tmp_path, SYMBOL, "60", cfg=CFG)
    assert single.status == "watch"
    assert single.conclusion == "只有一家数据"


def test_validate_page_shows_and_filters_result(qapp, tmp_path) -> None:
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.kline_validate_page import KlineValidatePage

    _seed_pair(tmp_path)
    cfg = copy.deepcopy(CFG)
    cfg["data"] = {"source": "akshare", "_project_root": str(tmp_path)}
    cfg["_project_root"] = str(tmp_path)
    page = KlineValidatePage(AppContext(root=tmp_path, cfg=cfg))
    page.symbol_combo.setCurrentText(SYMBOL)
    page.period_combo.setCurrentText("60分钟")

    result = page.run_sync()
    qapp.processEvents()

    assert result.conclusion == "多源一致"
    assert "多源一致" in page.conclusion_view.toPlainText()
    assert page.source_table.rowCount() == 3
    assert page.detail_table.rowCount() > 0
    assert "行" in page.detail_count_label.text()

    page.filter_combo.setCurrentText("收盘差≥1跳")
    qapp.processEvents()
    assert page.detail_table.rowCount() == 0
    page.filter_combo.setCurrentText("全部")
    qapp.processEvents()
    assert page.detail_table.rowCount() > 0
    page.shutdown()
