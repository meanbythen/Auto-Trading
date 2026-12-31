"""K线图阶段6：指标叠加与策略信号标记测试。"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pandas as pd
import pytest


def _series(closes: list[float | None], *, symbol: str = "fu2703") -> Any:
    from src.data.chart_timeline import ChartSeries

    slots = pd.date_range("2026-01-05 09:30", periods=len(closes), freq="15min")
    bars = pd.DataFrame(
        {
            "open": closes,
            "high": closes,
            "low": closes,
            "close": closes,
            "volume": [10.0] * len(closes),
            "oi": [100.0] * len(closes),
        },
        index=slots,
    )
    present = bars["close"].notna()
    return ChartSeries(
        symbol=symbol,
        period="15",
        start=slots[0],
        end=slots[-1],
        slots=slots,
        bars=bars,
        present=present,
        missing_slots=slots[~present],
        gaps=(),
    )


def _bars_from_closes(rows: list[tuple[str, float]]) -> pd.DataFrame:
    slots = pd.DatetimeIndex(pd.to_datetime([item[0] for item in rows]))
    closes = [item[1] for item in rows]
    return pd.DataFrame(
        {
            "open": closes,
            "high": [value + 0.5 for value in closes],
            "low": [value - 0.5 for value in closes],
            "close": closes,
            "volume": [10.0] * len(rows),
            "oi": [100.0] * len(rows),
        },
        index=slots,
    )


def _dual_ma_cfg(timeframe: str = "15") -> dict[str, Any]:
    params = {
        "dual_ma": {
            "short_period": 2,
            "long_period": 4,
            "atr_period": 2,
            "atr_stop_mult": 2.0,
            "reverse_on_cross": True,
        }
    }
    return {
        "strategy": {
            "engine": "dual_ma",
            "symbols": ["fu2703"],
            "flatten_at_close": True,
            "legs": [
                {
                    "symbol": "fu2703",
                    "engine": "dual_ma",
                    "timeframe": timeframe,
                    "params": params,
                }
            ],
        },
        "trade": {"symbol": "fu2703"},
    }


def _signal_bars() -> pd.DataFrame:
    return _bars_from_closes(
        [
            ("2026-12-28 09:30", 100.0),
            ("2026-12-28 09:45", 100.0),
            ("2026-12-28 10:00", 100.0),
            ("2026-12-28 10:15", 100.0),
            ("2026-12-28 10:30", 100.0),
            ("2026-12-29 09:30", 100.0),
            ("2026-12-29 09:45", 100.0),
            ("2026-12-29 10:00", 99.0),
            ("2026-12-29 10:15", 98.0),
            ("2026-12-29 10:30", 97.0),
            ("2026-12-30 09:30", 96.0),
            ("2026-12-30 09:45", 95.0),
            ("2026-12-30 10:00", 96.0),
            ("2026-12-30 10:15", 97.0),
            ("2026-12-30 10:30", 98.0),
            ("2026-12-30 11:00", 99.0),
            ("2026-12-30 11:15", 100.0),
            ("2026-12-31 09:30", 101.0),
            ("2026-12-31 09:45", 102.0),
            ("2026-12-31 10:00", 103.0),
            ("2026-12-31 10:15", 104.0),
            ("2026-12-31 14:50", 105.0),
            ("2026-12-31 14:55", 105.0),
        ]
    )


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    from src.qt_ui.theme.qss import apply_theme

    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    yield app


def test_indicator_lines_align_to_slots_and_skip_gaps() -> None:
    from src.data.chart_indicators import compute_indicator_lines

    series = _series([10.0, 11.0, 12.0, None, 14.0, 15.0, 16.0, 17.0, 18.0, 19.0, 20.0, 21.0, 22.0])
    lines = {
        line.key: line for line in compute_indicator_lines(series, ["MA5", "EMA12"])
    }

    ma5 = lines["MA5"].values
    assert len(ma5) == len(series.slots)
    assert pd.isna(ma5.iloc[0])
    assert pd.isna(ma5.iloc[4])  # 缺口前只有 3 根，加上缺口后的 1 根也不够 5 根
    assert pd.isna(ma5.iloc[3])  # 缺口槽位留空，时间轴不压缩
    assert ma5.iloc[5] == pytest.approx(12.4)  # 只按有数据的 K 线做窗口
    assert ma5.iloc[6] == pytest.approx(13.6)

    ema12 = lines["EMA12"].values
    assert ema12.iloc[0] == pytest.approx(10.0)
    assert pd.isna(ema12.iloc[3])
    assert ema12.iloc[4] > ema12.iloc[2]  # 缺口没有参与 EMA 更新
    assert pd.notna(ema12.iloc[-1])


def test_overlay_colors_distinct_for_common_emas() -> None:
    from src.qt_ui.widgets.kline_chart import overlay_color

    keys = ("EMA5", "EMA10", "EMA20", "EMA60", "EMA120")
    ema_colors = [overlay_color(key).name() for key in keys]
    assert len(set(ema_colors)) == len(keys)
    common = (
        "MA5",
        "MA10",
        "MA20",
        "MA60",
        "EMA5",
        "EMA10",
        "EMA12",
        "EMA20",
        "EMA30",
        "EMA60",
        "EMA120",
    )
    assert len({overlay_color(key).name() for key in common}) == len(common)
    dynamic = overlay_color("EMA90")
    assert dynamic.isValid()
    assert dynamic.name() not in {overlay_color(key).name() for key in common}


def test_indicator_options_include_strategy_emas() -> None:
    from src.data.chart_indicators import (
        INDICATOR_KEYS,
        compute_indicator_lines,
        indicator_options_for_cfg,
    )

    for key in (
        "MA5", "MA10", "MA20", "MA60",
        "EMA5", "EMA10", "EMA20", "EMA30", "EMA60", "EMA120", "BOLL",
        "SAR", "KC", "DC", "ST", "ICH",
    ):
        assert key in INDICATOR_KEYS
    cfg = {
        "strategy": {
            "engine": "ema_swing",
            "ema_swing": {"dir_ema_pair": "30/90", "sig_ema_triple": "8/21/55"},
            "legs": [
                {
                    "symbol": "fu2703",
                    "engine": "dual_ma",
                    "params": {"dual_ma": {"short_period": 15, "long_period": 45}},
                }
            ],
        }
    }
    keys = [option.key for option in indicator_options_for_cfg(cfg)]
    for key in ("EMA5", "EMA8", "EMA10", "EMA15", "EMA20", "EMA21", "EMA30", "EMA45", "EMA55", "EMA60", "EMA90", "EMA120"):
        assert key in keys
    # 静态选项之外，当前策略配置里用到的 EMA 周期也会补进列表
    assert keys.index("EMA20") < keys.index("EMA30") < keys.index("EMA90")
    assert keys.index("BOLL") < keys.index("SAR") < keys.index("KC") < keys.index("DC") < keys.index("ST") < keys.index("ICH")
    for key in ("SAR", "KC", "DC", "ST", "ICH"):
        assert key in keys

    series = _series([100.0 + index for index in range(130)])
    lines = compute_indicator_lines(series, ["EMA5", "EMA120"])
    by_key = {line.key: line for line in lines}
    assert pd.notna(by_key["EMA120"].values.iloc[-1])
    assert by_key["EMA5"].values.iloc[-1] > by_key["EMA120"].values.iloc[-1]


def test_indicator_boll_and_key_normalization() -> None:
    from src.data.chart_indicators import (
        compute_indicator_lines,
        normalize_indicator_keys,
    )

    assert normalize_indicator_keys(["ma5", "BOLL", "ma5", "未知", "ema12"]) == (
        "MA5",
        "EMA12",
        "BOLL",
    )
    assert normalize_indicator_keys(None) == ()

    closes = [100.0 + index for index in range(25)]
    series = _series(closes)
    lines = {line.key: line for line in compute_indicator_lines(series, ["MA20", "BOLL"])}
    assert lines["BOLL_MID"].values.iloc[-1] == pytest.approx(
        lines["MA20"].values.iloc[-1]
    )
    assert lines["BOLL_UP"].values.iloc[-1] > lines["BOLL_MID"].values.iloc[-1]
    assert lines["BOLL_LOW"].values.iloc[-1] < lines["BOLL_MID"].values.iloc[-1]
    assert pd.isna(lines["MA20"].values.iloc[18])
    assert pd.notna(lines["MA20"].values.iloc[19])


def test_indicator_settings_dialog_groups_lines_parameters_and_colors(qapp) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QSpinBox

    from src.data.chart_indicators import (
        compute_indicator_lines_for_config,
        default_indicator_config,
        selected_indicator_keys,
    )
    from src.qt_ui.widgets.indicator_settings_dialog import IndicatorSettingsDialog

    dialog = IndicatorSettingsDialog(default_indicator_config(), None)
    try:
        dialog.show()
        qapp.processEvents()
        names = [
            dialog.group_list.item(index).text()
            for index in range(dialog.group_list.count())
        ]
        assert len(names) == 8
        assert "MA" in names[0] and "EMA" in names[1] and "BOLL" in names[2]
        assert "SAR" in names[3] and "KC" in names[4] and "DC" in names[5]
        assert "ST" in names[6] and "ICH" in names[7]
        headers = [
            dialog.lines_table.horizontalHeaderItem(index).text()
            for index in range(dialog.lines_table.columnCount())
        ]
        assert headers == ["启用", "指标线", "参数", "颜色"]
        assert all("线宽" not in text for text in headers)

        from PySide6.QtTest import QTest

        first_check = dialog.lines_table.item(0, 0)
        assert first_check is not None
        initial_state = first_check.checkState()
        cell_rect = dialog.lines_table.visualRect(
            dialog.lines_table.model().index(0, 0)
        )
        QTest.mouseClick(
            dialog.lines_table.viewport(),
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            cell_rect.center(),
        )
        qapp.processEvents()
        assert first_check.checkState() != initial_state
        QTest.mouseClick(
            dialog.lines_table.viewport(),
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            cell_rect.center(),
        )
        qapp.processEvents()
        assert first_check.checkState() == initial_state

        dialog.select_group("EMA")
        qapp.processEvents()
        target_row = None
        for row in range(dialog.lines_table.rowCount()):
            spin = dialog.lines_table.cellWidget(row, 2)
            if isinstance(spin, QSpinBox) and spin.value() == 12:
                target_row = row
                break
        assert target_row is not None
        dialog.lines_table.item(target_row, 0).setCheckState(
            Qt.CheckState.Checked
        )
        spin = dialog.lines_table.cellWidget(target_row, 2)
        assert isinstance(spin, QSpinBox)
        spin.setValue(33)
        color_btn = dialog.lines_table.cellWidget(target_row, 3)
        dialog._apply_color_button(color_btn, "#123456")
        applied: list[dict] = []
        dialog.settings_applied.connect(applied.append)
        dialog.apply_btn.click()
        qapp.processEvents()
        assert applied
        ema_cfg = dialog.current_config()
        ema_line = next(
            row for row in ema_cfg["EMA"]["lines"] if row["period"] == 33
        )
        assert ema_line["enabled"] is True
        assert ema_line["color"] == "#123456"
        assert "EMA33" in selected_indicator_keys(ema_cfg)

        dialog.select_group("MA")
        qapp.processEvents()
        before_rows = dialog.lines_table.rowCount()
        dialog.add_line_btn.click()
        qapp.processEvents()
        assert dialog.lines_table.rowCount() == before_rows + 1

        dialog.select_group("BOLL")
        qapp.processEvents()
        assert not dialog.boll_params.isHidden()
        assert dialog.lines_table.rowCount() == 3
        dialog.boll_period_spin.setValue(25)
        dialog.boll_std_spin.setValue(2.5)
        dialog.lines_table.item(0, 0).setCheckState(Qt.CheckState.Checked)
        dialog.lines_table.item(1, 0).setCheckState(Qt.CheckState.Checked)
        dialog._apply_color_button(
            dialog.lines_table.cellWidget(1, 3), "#ABCDEF"
        )

        dialog.select_group("SAR")
        qapp.processEvents()
        assert not dialog._param_pages["SAR"].isHidden()
        assert dialog.lines_table.rowCount() == 2
        dialog._param_spins["SAR"]["step"].setValue(0.03)
        dialog._param_spins["SAR"]["max"].setValue(0.3)
        dialog.lines_table.item(0, 0).setCheckState(Qt.CheckState.Checked)
        dialog.lines_table.item(1, 0).setCheckState(Qt.CheckState.Checked)
        dialog._apply_color_button(dialog.lines_table.cellWidget(0, 3), "#FF1111")
        dialog._apply_color_button(dialog.lines_table.cellWidget(1, 3), "#11FF11")

        dialog.select_group("ICH")
        qapp.processEvents()
        assert not dialog._param_pages["ICH"].isHidden()
        assert dialog.lines_table.rowCount() == 5
        dialog._param_spins["ICH"]["tenkan"].setValue(7)
        dialog._param_spins["ICH"]["kijun"].setValue(21)
        dialog._param_spins["ICH"]["senkou_b"].setValue(44)
        dialog.lines_table.item(0, 0).setCheckState(Qt.CheckState.Checked)
        dialog.ok_btn.click()
        qapp.processEvents()
        final = dialog.current_config()
        assert final["BOLL"]["period"] == 25
        assert final["BOLL"]["std"] == 2.5
        assert [row["enabled"] for row in final["BOLL"]["lines"]] == [
            True,
            True,
            False,
        ]
        assert final["BOLL"]["lines"][1]["color"] == "#ABCDEF"
        assert final["SAR"]["step"] == 0.03
        assert final["SAR"]["max"] == 0.3
        assert [row["enabled"] for row in final["SAR"]["lines"]] == [True, True]
        assert final["SAR"]["lines"][0]["color"] == "#FF1111"
        assert final["SAR"]["lines"][1]["color"] == "#11FF11"
        assert (final["ICH"]["tenkan"], final["ICH"]["kijun"], final["ICH"]["senkou_b"]) == (7, 21, 44)
        assert final["ICH"]["lines"][0]["enabled"] is True

        series = _series([100.0 + index for index in range(60)])
        lines = compute_indicator_lines_for_config(series, final)
        keys = {line.key for line in lines}
        assert {"BOLL_MID", "BOLL_UP", "SAR_UP", "SAR_DOWN", "ICH_TENKAN"}.issubset(keys)
        assert "BOLL_LOW" not in keys
        ema33 = [line for line in lines if line.key == "EMA33"]
        assert ema33 and ema33[0].color == "#123456"
        assert next(line for line in lines if line.key == "BOLL_UP").color == "#ABCDEF"
        assert next(line for line in lines if line.key == "SAR_UP").style == "dots"
        assert next(line for line in lines if line.key == "SAR_DOWN").color == "#11FF11"
    finally:
        dialog.close()


def test_chart_new_overlay_indicators_compute_normalize_and_labels() -> None:
    """SAR 红绿点、肯特纳/唐奇安通道、超级趋势都能按配置计算并正确标注样式。"""
    import math

    from src.data.chart_indicators import (
        apply_indicator_keys,
        compute_indicator_lines,
        compute_indicator_lines_for_config,
        default_indicator_color,
        normalize_indicator_config,
        selected_indicator_keys,
        selected_indicator_labels,
    )

    closes = [100.0 + 6.0 * math.sin(index / 4.0) + index * 0.02 for index in range(80)]
    series = _series(closes)
    raw = {
        "SAR": {
            "step": 0.05,
            "max": 9.0,
            "lines": [
                {"role": "up", "enabled": True, "color": "#112233"},
                {"role": "down", "enabled": True},
            ],
        },
        "KC": {"ema": 12, "atr": 8, "mult": 1.5},
        "DC": {"period": 10},
        "ST": {"period": 7, "mult": 2.5},
        "ICH": {"tenkan": 7, "kijun": 21, "senkou_b": 44},
    }
    cfg = normalize_indicator_config(raw)
    assert cfg["SAR"]["step"] == 0.05
    assert cfg["SAR"]["max"] == 1.0
    assert cfg["SAR"]["lines"][0]["color"] == "#112233"
    assert cfg["SAR"]["lines"][1]["color"] == default_indicator_color("SAR_DOWN")
    assert (cfg["KC"]["ema"], cfg["KC"]["atr"], cfg["KC"]["mult"]) == (12, 8, 1.5)
    assert cfg["DC"]["period"] == 10
    assert (cfg["ST"]["period"], cfg["ST"]["mult"]) == (7, 2.5)
    assert (cfg["ICH"]["tenkan"], cfg["ICH"]["kijun"], cfg["ICH"]["senkou_b"]) == (7, 21, 44)
    cfg = apply_indicator_keys(cfg, ["SAR", "KC", "DC", "ST", "ICH"])
    assert selected_indicator_keys(cfg) == ("SAR", "KC", "DC", "ST", "ICH")
    labels = selected_indicator_labels(cfg)
    assert labels == (
        "SAR多", "SAR空", "KC中", "KC上", "KC下", "DC中", "DC上", "DC下",
        "ST多", "ST空", "ICH转", "ICH基", "ICH云A", "ICH云B", "ICH迟",
    )

    lines = {line.key: line for line in compute_indicator_lines_for_config(series, cfg)}
    assert {"SAR_UP", "SAR_DOWN", "KC_MID", "KC_UP", "KC_LOW",
            "DC_MID", "DC_UP", "DC_LOW", "ST_UP", "ST_DOWN",
            "ICH_TENKAN", "ICH_KIJUN", "ICH_SENKOU_A", "ICH_SENKOU_B", "ICH_CHIKOU"}.issubset(lines)
    assert lines["SAR_UP"].style == "dots" and lines["SAR_DOWN"].style == "dots"
    assert lines["SAR_UP"].color == "#112233"
    assert lines["KC_UP"].style == "line"
    valid_sar = (lines["SAR_UP"].values.notna() | lines["SAR_DOWN"].values.notna()).sum()
    assert valid_sar > 30
    # 唐奇安中轨等于上下轨均值。
    index = series.slots[-1]
    assert lines["DC_MID"].values.loc[index] == pytest.approx(
        (lines["DC_UP"].values.loc[index] + lines["DC_LOW"].values.loc[index]) / 2.0
    )
    assert lines["KC_UP"].values.loc[index] > lines["KC_MID"].values.loc[index] > lines["KC_LOW"].values.loc[index]
    assert lines["ST_UP"].values.notna().sum() + lines["ST_DOWN"].values.notna().sum() > 60

    legacy = {line.key: line for line in compute_indicator_lines(series, ["SAR", "KC", "DC", "ST", "ICH"])}
    assert legacy["SAR_UP"].style == "dots"
    assert legacy["SAR_UP"].color == default_indicator_color("SAR_UP")
    assert "ST_DOWN" in legacy
    assert "ICH_KIJUN" in legacy


def test_chart_page_indicator_settings_persist_colors_and_params(
    qapp, tmp_path: Path
) -> None:
    from src.data.chart_indicators import config_from_indicator_keys
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

    cfg = {
        "_project_root": str(tmp_path),
        "data": {"source": "tq", "cache_dir": "klines"},
        "trade": {"symbol": "fu2703"},
    }
    page1 = ChartPage(AppContext(root=tmp_path, cfg=cfg))
    try:
        custom = config_from_indicator_keys(["EMA5", "BOLL"], cfg)
        for row in custom["EMA"]["lines"]:
            row["enabled"] = row["period"] in {5, 33}
            if row["period"] == 5:
                row["color"] = "#445566"
        custom["EMA"]["lines"].append(
            {"enabled": True, "period": 33, "color": "#112233"}
        )
        custom["BOLL"]["period"] = 25
        custom["BOLL"]["std"] = 2.5
        for row in custom["BOLL"]["lines"]:
            row["enabled"] = row["role"] in {"mid", "up"}
            if row["role"] == "up":
                row["color"] = "#778899"
        page1.set_indicator_config(custom)
        page1.show_series(_series([100.0 + index for index in range(60)]))
        colors = {line.key: line.color for line in page1._overlay_lines}
        assert colors["EMA5"] == "#445566"
        assert colors["EMA33"] == "#112233"
        assert colors["BOLL_UP"] == "#778899"
        assert "BOLL_LOW" not in colors

        page1._open_indicator_settings()
        qapp.processEvents()
        dialog = page1._indicator_dialog
        assert dialog is not None
        assert dialog.isVisible()
        dialog.close()
        qapp.processEvents()
        assert page1._indicator_dialog is None
    finally:
        page1.shutdown()

    page2 = ChartPage(AppContext(root=tmp_path, cfg=cfg))
    try:
        restored = page2.indicator_config()
        assert restored["BOLL"]["period"] == 25
        assert restored["BOLL"]["std"] == 2.5
        assert next(
            row for row in restored["EMA"]["lines"] if row["period"] == 33
        ) == {"enabled": True, "period": 33, "color": "#112233"}
        assert next(
            row for row in restored["BOLL"]["lines"] if row["role"] == "up"
        )["color"] == "#778899"
    finally:
        page2.shutdown()


def test_replay_signals_uses_leg_engine_and_marks_actions() -> None:
    from src.data.chart_signals import replay_signals

    result = replay_signals(
        _dual_ma_cfg(), "fu2703", "15", _signal_bars(), cancel=lambda: False
    )
    assert result.error == ""
    assert result.period_mismatch is False
    assert result.engine == "dual_ma"
    assert result.source == "leg"
    actions = [mark.action for mark in result.signals or []]
    assert "sell_open" in actions
    assert "buy_open" in actions
    assert "close" in actions
    marks = result.signals or []
    assert all(pd.Timestamp(mark.slot) in _signal_bars().index for mark in marks)
    assert all(mark.side in {"long", "short"} for mark in marks)
    assert all(mark.label in {"开多", "开空", "平多", "平空"} for mark in marks)
    assert any(mark.action == "close" and mark.label in {"平多", "平空"} for mark in marks)
    summary = result.summary_text()
    assert "开多" in summary and "开空" in summary and "平仓" in summary


def test_replay_signals_uses_warmup_history_and_marks_visible_only() -> None:
    from src.data.chart_signals import replay_signals

    cfg = _dual_ma_cfg("15")
    dual = cfg["strategy"]["legs"][0]["params"]["dual_ma"]
    dual.update({"short_period": 2, "long_period": 10, "atr_period": 2})
    warmup_rows = [
        (f"2026-12-25 {9 + index // 4:02d}:{(index % 4) * 15:02d}", 100.0)
        for index in range(20)
    ]
    warmup = _bars_from_closes(warmup_rows)
    visible = _bars_from_closes(
        [
            ("2026-12-28 09:30", 100.0),
            ("2026-12-28 09:45", 98.0),
            ("2026-12-28 10:00", 96.0),
            ("2026-12-28 10:15", 94.0),
            ("2026-12-28 10:30", 92.0),
            ("2026-12-28 10:45", 90.0),
            ("2026-12-28 11:00", 88.0),
            ("2026-12-28 11:15", 86.0),
        ]
    )
    without_warmup = replay_signals(cfg, "fu2703", "15", visible)
    assert without_warmup.signals == []
    assert "历史K线不足" in without_warmup.summary_text()

    result = replay_signals(cfg, "fu2703", "15", visible, warmup_bars=warmup)
    assert result.error == ""
    assert result.warmup_n == len(warmup)
    assert result.bars_n == len(warmup) + len(visible)
    assert result.signals
    assert all(pd.Timestamp(mark.slot) in visible.index for mark in result.signals)
    assert any(mark.action == "sell_open" for mark in result.signals)


def test_load_local_warmup_bars_reads_only_before_visible(tmp_path: Path) -> None:
    from src.data.bar_store import BarStore
    from src.data.chart_signals import load_local_warmup_bars

    cfg = {
        "_project_root": str(tmp_path),
        "data": {"source": "tq", "cache_dir": "klines"},
    }
    rows = [
        (f"2026-12-28 {9 + index // 4:02d}:{(index % 4) * 15:02d}", 100.0 + index)
        for index in range(12)
    ]
    BarStore(tmp_path / "klines" / "market.sqlite").upsert(
        "fu2703@tq", "15", _bars_from_closes(rows)
    )
    warmup = load_local_warmup_bars(
        cfg, "fu2703", "15", "2026-12-28 10:15", limit=5
    )
    assert len(warmup) == 5
    assert warmup.index.max() < pd.Timestamp("2026-12-28 10:15")
    assert warmup.index.is_monotonic_increasing


def test_replay_signals_refuses_period_mismatch() -> None:
    from src.data.chart_signals import replay_signals

    result = replay_signals(
        _dual_ma_cfg("15"), "fu2703", "5", _signal_bars(), cancel=lambda: False
    )
    assert result.period_mismatch is True
    assert result.signals == []
    assert "不一致" in result.summary_text()


def test_daily_aggregate_uses_futures_trading_day() -> None:
    from src.data.chart_signals import _aggregate_daily_bars

    bars = _bars_from_closes(
        [
            ("2026-01-05 21:30", 100.0),
            ("2026-01-05 22:00", 102.0),
            ("2026-01-06 09:15", 99.0),
            ("2026-01-06 14:45", 101.0),
            ("2026-01-06 21:30", 103.0),
        ]
    )
    daily = _aggregate_daily_bars(bars)
    assert list(daily.index) == [
        pd.Timestamp("2026-01-06"),
        pd.Timestamp("2026-01-07"),
    ]
    first = daily.loc[pd.Timestamp("2026-01-06")]
    assert first["open"] == pytest.approx(100.0)
    assert first["high"] == pytest.approx(102.5)
    assert first["low"] == pytest.approx(98.5)
    assert first["close"] == pytest.approx(101.0)


def test_chart_widget_draws_overlays_and_signal_markers(qapp) -> None:
    from src.data.chart_indicators import compute_indicator_lines
    from src.data.chart_signals import SignalMark
    from src.qt_ui.widgets.kline_chart import KlineChartWidget

    series = _series([10.0, 11.0, 12.0, 13.0, 14.0, 15.0])
    overlays = compute_indicator_lines(series, ["EMA12", "BOLL", "SAR"])
    assert any(line.style == "dots" for line in overlays)
    signals = [
        SignalMark(
            slot=series.slots[2],
            action="buy_open",
            price=12.0,
            reason="金叉开多",
            stop=11.0,
        ),
        SignalMark(
            slot=series.slots[2],
            action="close",
            price=12.0,
            reason="收盘清仓",
        ),
    ]
    widget = KlineChartWidget()
    widget.resize(900, 520)
    try:
        widget.set_series(series, reset_view=True)
        widget.set_overlays(overlays)
        widget.set_signals(signals)
        info = widget.view_info()
        assert info["overlay_count"] == len(overlays)
        assert info["visible_signals"] == 2
        pixmap = widget.grab()
        assert not pixmap.isNull()

        captured: list[dict[str, Any]] = []
        widget.hovered.connect(captured.append)
        widget._hover_index = 2
        widget._emit_hover()
        payload = captured[-1]
        expected_ema = (
            pd.Series([10.0, 11.0, 12.0, 13.0, 14.0, 15.0])
            .ewm(span=12, adjust=False)
            .mean()
            .iloc[2]
        )
        assert payload["overlays"]["EMA12"] == pytest.approx(expected_ema)
        assert len(payload["signals"]) == 2
        assert payload["signals"][0]["label"] == "开多"
        assert payload["signals"][0]["reason"] == "金叉开多"
    finally:
        widget.set_overlays([])
        widget.set_signals([])
        widget.close()


def test_chart_widget_draws_position_open_and_stop_lines(qapp) -> None:
    from src.qt_ui.widgets.kline_chart import KlineChartWidget

    series = _series([10.0, 11.0, 12.0, 13.0, 14.0, 15.0])
    widget = KlineChartWidget()
    widget.resize(900, 520)
    try:
        widget.set_series(series, reset_view=True)
        widget.set_position_markers(
            [
                {"side": "long", "lots": 2, "price": 11.5, "stop": 10.5},
                {"side": "short", "lots": 1, "price": 14.0, "stop": 15.0},
                {"side": "flat", "lots": 1, "price": 12.0},
                {"side": "long", "lots": 0, "price": 12.0},
            ]
        )
        assert widget.position_markers == [
            {"side": "long", "lots": 2, "price": 11.5, "stop": 10.5},
            {"side": "short", "lots": 1, "price": 14.0, "stop": 15.0},
        ]
        assert widget.view_info()["position_lines"] == 2
        assert not widget.grab().isNull()

        widget.set_position_markers([])
        assert widget.position_markers == []
        assert widget.view_info()["position_lines"] == 0
    finally:
        widget.close()


def test_chart_page_draws_account_position_lines_from_ledger(
    qapp, tmp_path: Path
) -> None:
    from src.account.signal_book import (
        append_trade,
        new_book,
        save_named_book,
    )
    from src.account.workspace import set_active_id
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

    book = new_book(100_000, version="test")
    append_trade(
        book,
        symbol="fu2703",
        offset="开仓",
        direction="空",
        price=3610,
        volume=2,
        multiplier=10,
        fill_key="1|sell_open|1",
        stop_price=3650,
        when="2026-12-30 09:20:00",
    )
    save_named_book(tmp_path, "live", book)
    set_active_id(tmp_path, "live")
    cfg = {
        "_project_root": str(tmp_path),
        "data": {"source": "tq", "cache_dir": "klines"},
        "trade": {"symbol": "fu2703"},
        "strategy": {"symbols": ["fu2703"], "legs": [{"symbol": "fu2703"}]},
    }
    page = ChartPage(AppContext(root=tmp_path, cfg=cfg))
    try:
        page.show_series(_series([3590.0, 3600.0, 3610.0, 3620.0], symbol="fu2703"))
        page._refresh_quote()
        assert page.chart.position_markers == [
            {"side": "short", "lots": 2, "price": 3610.0, "stop": 3650.0}
        ]
        assert page.chart.view_info()["position_lines"] == 1
        assert not page.chart.grab().isNull()

        # 换到没有持仓的合约时清掉持仓线。
        page.show_series(_series([3590.0, 3600.0, 3610.0, 3620.0], symbol="lh2703"))
        page._refresh_quote()
        assert page.chart.position_markers == []
    finally:
        page.shutdown()


def test_chart_page_overlays_and_signal_toggle(qapp, tmp_path: Path) -> None:
    from src.data.bar_store import BarStore
    from src.qt_ui.context import AppContext
    from src.qt_ui.pages.chart_page import ChartPage

    cfg = _dual_ma_cfg("15")
    cfg.update(
        {
            "_project_root": str(tmp_path),
            "data": {"source": "tq", "cache_dir": "klines"},
        }
    )
    BarStore(tmp_path / "klines" / "market.sqlite").upsert(
        "fu2703@tq", "15", _signal_bars()
    )
    context = AppContext(root=tmp_path, cfg=cfg)
    page = ChartPage(context)
    try:
        page.set_indicators(["EMA12"])
        page.chart.set_series(
            _series([10.0, 11.0, 12.0, 13.0]), reset_view=True
        )
        page._series = page.chart.series
        page._apply_indicators()
        assert [line.key for line in page._overlay_lines] == ["EMA12"]
        assert page.chart.view_info()["overlay_count"] == 1

        page.load_chart(
            "fu2703",
            "15",
            "2026-12-28 09:00",
            "2026-12-31 15:00",
            reset_view=True,
        )
        deadline = time.time() + 5.0
        while time.time() < deadline:
            qapp.processEvents()
            if page._series is not None and not page._loading:
                break
            time.sleep(0.01)
        assert page._series is not None
        page.set_indicators(["MA5", "BOLL"])
        assert len(page._overlay_lines) == 4
        assert page.chart.view_info()["overlay_count"] == 4
        ema_periods = {
            int(row["period"]) for row in page.indicator_config()["EMA"]["lines"]
        }
        for period in (5, 10, 20, 60, 120):
            assert period in ema_periods
        page.set_indicators(["EMA5", "EMA120"])
        assert [line.key for line in page._overlay_lines] == ["EMA5", "EMA120"]

        page.signal_check.setChecked(True)
        deadline = time.time() + 10.0
        while time.time() < deadline:
            qapp.processEvents()
            result = page._signal_result
            if result is not None and result.signals is not None:
                break
            time.sleep(0.01)
        result = page._signal_result
        assert result is not None
        assert result.error == ""
        assert result.period_mismatch is False
        assert page._signals
        assert page.chart.view_info()["visible_signals"] >= 1
        assert "策略信号：" in page.signal_label.text()

        page.signal_check.setChecked(False)
        assert page._signals == []
        assert page.chart.view_info()["visible_signals"] == 0
        assert "未开启" in page.signal_label.text()
        assert not page.chart.grab().isNull()
    finally:
        page.shutdown()
