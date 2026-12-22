"""定时启动（schedule.login_times）的配置往返与交易日过滤测试。

不启动 Qt 页面：只测配置读写，以及把 RunPage 的方法挂到假 self 上验证触发条件。
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from src.qt_ui.models import config_model
from src.qt_ui.pages import run_page as run_page_mod


def test_read_combo_returns_login_times() -> None:
    values = config_model.read_combo({"schedule": {"login_times": ["08:50", "20:50"]}})
    assert values["login_times"] == ["08:50", "20:50"]


def test_read_combo_defaults_to_empty() -> None:
    assert config_model.read_combo({})["login_times"] == []


def test_apply_combo_writes_login_times() -> None:
    cfg: dict = {}
    config_model.apply_combo(cfg, {"login_times": ["08:50", " 20:50 "], "scan_interval": 30})
    assert cfg["schedule"]["login_times"] == ["08:50", "20:50"]


def test_apply_combo_keeps_when_key_absent() -> None:
    """其他页面保存时不带这个键，不能把定时启动清空。"""
    cfg = {"schedule": {"login_times": ["08:50"]}}
    config_model.apply_combo(cfg, {"scan_interval": 60})
    assert cfg["schedule"]["login_times"] == ["08:50"]


def test_apply_combo_empty_means_disabled() -> None:
    cfg = {"schedule": {"login_times": ["08:50"]}}
    config_model.apply_combo(cfg, {"login_times": []})
    assert cfg["schedule"]["login_times"] == []


class _FakePage:
    """只提供 maybe_start_at_login_time 会碰到的属性。"""

    def __init__(self, cfg: dict, root: Path) -> None:
        self.context = SimpleNamespace(running=False, cfg=cfg, root_dir=root)
        self._login_fired: set[str] = set()
        self.logs: list[str] = []
        self.started = False

    def _append_log(self, text: str) -> None:
        self.logs.append(text)

    def start(self, auto: bool = False) -> None:
        self.started = True


def _freeze_now(monkeypatch, moment: datetime) -> None:
    class _Now:
        @classmethod
        def now(cls) -> datetime:
            return moment

    monkeypatch.setattr(run_page_mod, "datetime", _Now)


def _cfg(times: list[str]) -> dict:
    return {
        "schedule": {"login_times": times},
        "trade": {"executor": "sim"},
    }


def test_weekend_skips_auto_start(monkeypatch, tmp_path: Path) -> None:
    """周六 08:50 不启动，而且只记一条日志。"""
    _freeze_now(monkeypatch, datetime(2026, 12, 26, 8, 50))  # 周六
    page = _FakePage(_cfg(["08:50"]), tmp_path)
    run_page_mod.RunPage.maybe_start_at_login_time(page)
    assert page.started is False
    assert any("休市" in line for line in page.logs)


def test_holiday_skips_auto_start(monkeypatch, tmp_path: Path) -> None:
    """10-01 国庆，即使是工作日也跳过。"""
    _freeze_now(monkeypatch, datetime(2026, 10, 1, 8, 50))
    page = _FakePage(_cfg(["08:50"]), tmp_path)
    run_page_mod.RunPage.maybe_start_at_login_time(page)
    assert page.started is False


def test_closed_day_skips_auto_start(monkeypatch, tmp_path: Path) -> None:
    """配置里的临时休市日同样跳过。"""
    _freeze_now(monkeypatch, datetime(2026, 12, 25, 8, 50))  # 周五，正常开市
    cfg = _cfg(["08:50"])
    cfg["schedule"]["closed_days"] = ["2026-12-25"]
    page = _FakePage(cfg, tmp_path)
    run_page_mod.RunPage.maybe_start_at_login_time(page)
    assert page.started is False


def test_trading_day_starts_once(monkeypatch, tmp_path: Path) -> None:
    """交易日到点启动，同一分钟重复调用只启动一次。"""
    _freeze_now(monkeypatch, datetime(2026, 12, 25, 8, 50))
    page = _FakePage(_cfg(["08:50"]), tmp_path)
    run_page_mod.RunPage.maybe_start_at_login_time(page)
    assert page.started is True
    page.started = False
    run_page_mod.RunPage.maybe_start_at_login_time(page)
    assert page.started is False


def test_off_time_does_nothing(monkeypatch, tmp_path: Path) -> None:
    _freeze_now(monkeypatch, datetime(2026, 12, 25, 9, 1))
    page = _FakePage(_cfg(["08:50"]), tmp_path)
    run_page_mod.RunPage.maybe_start_at_login_time(page)
    assert page.started is False
    assert page.logs == []
