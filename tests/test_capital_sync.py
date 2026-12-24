"""账户权益同步：配置里的 risk.capital 跟当前启用账户的实际权益走。"""

from __future__ import annotations

from types import SimpleNamespace

from src.account.signal_book import write_capital_to_config
from src.scheduler.login_flow import LoginFlowMixin


def _config(tmp_path, capital: float = 100000.0):
    path = tmp_path / "config" / "config.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"risk:\n  capital: {capital}\n", encoding="utf-8")
    return path


def test_write_capital_skips_unchanged(tmp_path) -> None:
    """写账户权益：值变了才落盘，同一个数再写一次不动文件。"""
    path = _config(tmp_path)
    assert write_capital_to_config(47966.85, config_path=path) is True
    assert "47966.85" in path.read_text(encoding="utf-8")
    assert write_capital_to_config(47966.85, config_path=path) is False


def test_login_writes_broker_equity_once(monkeypatch, tmp_path) -> None:
    """登录后第一次拿到柜台权益就写盘；之后每轮对账不再重复写。"""
    path = _config(tmp_path)
    calls: list[tuple[float, dict]] = []
    monkeypatch.setattr(
        "src.account.signal_book.write_capital_to_config",
        lambda balance, **kwargs: calls.append((balance, kwargs)),
    )
    host = SimpleNamespace(root=str(tmp_path), sizer=SimpleNamespace(capital=47966.85))
    LoginFlowMixin._sync_capital_once(host)
    LoginFlowMixin._sync_capital_once(host)
    assert calls == [(47966.85, {"config_path": path})]


def test_login_sync_skips_when_no_config_file(monkeypatch, tmp_path) -> None:
    """没有配置文件（测试、工具目录）时什么都不写，别去碰别的工程。"""
    calls: list[float] = []
    monkeypatch.setattr(
        "src.account.signal_book.write_capital_to_config",
        lambda balance, **kwargs: calls.append(balance),
    )
    host = SimpleNamespace(root=str(tmp_path), sizer=SimpleNamespace(capital=47966.85))
    LoginFlowMixin._sync_capital_once(host)
    assert calls == []


def test_login_sync_swallows_zero_equity(monkeypatch, tmp_path) -> None:
    """柜台还没给出权益时保持原样，不能把账户权益写成 0。"""
    _config(tmp_path)
    calls: list[float] = []
    monkeypatch.setattr(
        "src.account.signal_book.write_capital_to_config",
        lambda balance, **kwargs: calls.append(balance),
    )
    host = SimpleNamespace(root=str(tmp_path), sizer=SimpleNamespace(capital=0.0))
    LoginFlowMixin._sync_capital_once(host)
    assert calls == []
