"""历史回测报告归档查询。"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from src.backtest.report_archive import (
    attach_report_text,
    delete_experiment_archive,
    list_backtest_reports,
    load_report_bundle,
)


def test_leg_from_report_bundle_picks_matching_leg() -> None:
    """恢复策略腿：快照里有 legs 时按品种/策略/周期挑对应的那条。"""
    from src.qt_ui.pages.backtest_page import leg_from_report_bundle

    bundle = {
        "symbol": "fu2703",
        "engine": "ema_swing",
        "timeframe": "15",
        "config_snapshot": {
            "strategy": {
                "engine": "ema_swing",
                "timeframe": "15",
                "legs": [
                    {
                        "symbol": "lh2703",
                        "engine": "ema_swing",
                        "timeframe": "15",
                        "params": {"ema_swing": {"stop_atr_mult": 2.0}},
                    },
                    {
                        "symbol": "fu2703",
                        "engine": "ema_swing",
                        "timeframe": "15",
                        "trail_timeframe": "30",
                        "params": {"ema_swing": {"stop_atr_mult": 3.0}},
                        "modules": {"flatten": {"flatten_times": ["14:55"]}},
                    },
                ],
            }
        },
    }
    leg, why = leg_from_report_bundle(bundle)
    assert why == ""
    assert leg is not None
    assert leg["symbol"] == "fu2703"
    assert leg["trail_timeframe"] == "30"
    assert leg["params"]["ema_swing"]["stop_atr_mult"] == 3.0
    assert leg["modules"]["flatten"]["flatten_times"] == ["14:55"]


def test_leg_from_report_bundle_synthesizes_legacy_snapshot() -> None:
    """老快照没有 legs：按报告合约合成一条腿，参数抄 strategy 里那一节。"""
    from src.qt_ui.pages.backtest_page import leg_from_report_bundle

    bundle = {
        "symbol": "fu2701",
        "engine": "ema_swing",
        "timeframe": "15",
        "config_snapshot": {
            "strategy": {
                "engine": "ema_swing",
                "timeframe": "15",
                "symbols": ["fu主力连续"],
                "flatten_at_close": True,
                "flatten_times": ["14:55", "22:55"],
                "ema_swing": {"stop_atr_mult": 2.5, "dir_ema_pair": [60, 120]},
            }
        },
    }
    leg, why = leg_from_report_bundle(bundle)
    assert why == ""
    assert leg is not None
    assert leg["symbol"] == "fu2701"
    assert leg["engine"] == "ema_swing"
    assert leg["params"]["ema_swing"]["stop_atr_mult"] == 2.5
    assert leg["modules"]["flatten"]["flatten_times"] == ["14:55", "22:55"]
    assert leg["modules"]["flatten"]["flatten_at_close"] is True


def test_leg_from_report_bundle_reports_missing_snapshot() -> None:
    from src.qt_ui.pages.backtest_page import leg_from_report_bundle

    leg, why = leg_from_report_bundle({"symbol": "fu2703", "config_snapshot": {}})
    assert leg is None
    assert "配置快照" in why


def test_attach_and_list_report(tmp_path: Path) -> None:
    exp_id = "20261209T120000-abcd123456"
    folder = tmp_path / "data" / "experiments" / exp_id
    folder.mkdir(parents=True)
    manifest = {
        "experiment_id": exp_id,
        "kind": "backtest",
        "created_at": "2026-12-09T12:00:00+08:00",
        "details": {
            "symbol": "lh2703",
            "engine": "ema_swing",
            "timeframe": "15",
            "trail_timeframe": "15",
        },
        "config": {"sha256": "x", "snapshot": {"strategy": {"engine": "ema_swing"}}},
        "code": {"version": "0.0.0"},
        "data": {"files": []},
        "review_gate": {"snapshot_complete": True},
    }
    (folder / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    report = {
        "symbol": "lh2703",
        "timeframe": "15",
        "performance": {
            "net_pnl": 1000,
            "trades": 10,
            "win_rate": 0.5,
            "payoff": 2.0,
            "expectancy": 0.25,
            "max_drawdown": 200,
            "max_drawdown_pct": 0.1,
            "return_rate": 0.5,
            "drawdown_days": 12,
            "annual_return": 0.25,
            "max_win": 400,
            "max_loss": -150,
            "max_win_share": 0.4,
        },
        "evaluation": {
            "metrics": {"calmar": 1.5, "consecutive_losses": 3},
        },
        "params_snapshot": {"engine": "ema_swing", "margin_used": 2000},
        "experiment": {"experiment_id": exp_id},
    }
    (folder / "report.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "data" / "backtest_last.json").write_text(
        json.dumps(report, ensure_ascii=False), encoding="utf-8"
    )
    index = {
        "schema_version": 1,
        "experiments": [
            {
                "experiment_id": exp_id,
                "kind": "backtest",
                "created_at": "2026-12-09T12:00:00+08:00",
                "symbol": "lh2703",
                "engine": "ema_swing",
                "timeframe": "15",
            }
        ],
    }
    (tmp_path / "data" / "experiments" / "index.json").write_text(
        json.dumps(index, ensure_ascii=False), encoding="utf-8"
    )

    path = attach_report_text(tmp_path, "完整报告正文")
    assert path is not None and path.exists()
    assert "完整报告正文" in path.read_text(encoding="utf-8")
    assert (folder / "config_snapshot.json").exists()

    rows = list_backtest_reports(
        tmp_path,
        date_from=date(2026, 12, 1),
        date_to=date(2026, 12, 31),
        symbol="lh2703",
        engine="ema_swing",
        timeframe="15",
    )
    assert len(rows) == 1
    assert rows[0]["has_report_text"] is True
    assert rows[0].get("win_rate") == 0.5
    assert abs(float(rows[0].get("payoff") or 0) - 2.0) < 1e-9
    # 盈利覆盖 = 净盈亏 - 最大回撤
    assert abs(float(rows[0].get("profit_cover") or 0) - 800.0) < 1e-6
    assert abs(float(rows[0].get("expectancy") or 0) - 0.25) < 1e-9
    assert abs(float(rows[0].get("calmar") or 0) - 1.5) < 1e-9
    assert int(float(rows[0].get("consecutive_losses") or 0)) == 3
    assert abs(float(rows[0].get("return_rate") or 0) - 0.5) < 1e-9
    assert int(float(rows[0].get("drawdown_days") or 0)) == 12
    assert abs(float(rows[0].get("annual_return") or 0) - 0.25) < 1e-9
    assert abs(float(rows[0].get("max_win_share") or 0) - 0.4) < 1e-9

    bundle = load_report_bundle(tmp_path, exp_id)
    assert "完整报告正文" in bundle["report_text"]
    assert bundle["config_snapshot"]["strategy"]["engine"] == "ema_swing"

    delete_experiment_archive(tmp_path, exp_id)
    assert not folder.exists()
    assert list_backtest_reports(tmp_path, symbol="lh2703") == []
    assert not (tmp_path / "data" / "backtest_last.json").exists()
