"""天勤行情账号本：多个账号记在名单里，正在使用的仍是原来的 user / tq_password。"""

from __future__ import annotations

import pytest

from src.data.tq_accounts import (
    active_user,
    forget,
    list_users,
    password_of,
    remember,
    use_account,
)


def _cfg(user: str = "old", accounts: list[str] | None = None) -> dict:
    tq: dict = {"user": user, "password": ""}
    if accounts is not None:
        tq["accounts"] = list(accounts)
    return {"data": {"tq": tq}}


def test_old_single_account_still_shows_up() -> None:
    """以前只写了 user、没有账号名单时，下拉里仍能看到正在用的那个。"""
    cfg = _cfg("meanbythen")
    secrets = {"tq_password": "kept"}
    assert list_users(cfg, secrets) == ["meanbythen"]
    assert password_of("meanbythen", cfg, secrets) == "kept"
    assert active_user(cfg, secrets) == "meanbythen"


def test_remember_adds_without_switching_the_active_account() -> None:
    """新增只进账本，不把正在拉行情的账号换掉。"""
    cfg = _cfg("meanbythen", ["meanbythen"])
    secrets = {"tq_password": "kept", "tq_accounts": {"meanbythen": "kept"}}
    book = remember(cfg, secrets, "18600000000", "second")
    assert cfg["data"]["tq"]["user"] == "meanbythen"
    assert cfg["data"]["tq"]["password"] == ""
    assert list_users(cfg, {"tq_accounts": book}) == ["meanbythen", "18600000000"]
    assert book["18600000000"] == "second"
    assert book["meanbythen"] == "kept"


def test_password_lookup_and_blank_keeps_the_old_one() -> None:
    """查密码先看账本。修改时密码留空，不把原来的清掉。"""
    cfg = _cfg("meanbythen", ["meanbythen", "other"])
    secrets = {"tq_accounts": {"meanbythen": "kept", "other": "two"}}
    assert password_of("other", cfg, secrets) == "two"
    book = remember(cfg, secrets, "other", "", previous="other")
    assert book["other"] == "two"


def test_rename_moves_password_and_follows_the_active_name() -> None:
    """改正在使用的账号名时，名单、密码和当前账号一起改。"""
    cfg = _cfg("old-name", ["old-name"])
    secrets = {"tq_accounts": {"old-name": "secret"}}
    book = remember(cfg, secrets, "new-name", "", previous="old-name")
    assert "old-name" not in book
    assert book["new-name"] == "secret"
    assert cfg["data"]["tq"]["user"] == "new-name"
    assert list_users(cfg, {"tq_accounts": book}) == ["new-name"]


def test_forget_the_active_account_switches_to_the_next() -> None:
    """删掉正在用的账号后，改用剩下的第一个。"""
    cfg = _cfg("first", ["first", "second"])
    secrets = {"tq_accounts": {"first": "a", "second": "b"}}
    book = forget(cfg, secrets, "first")
    assert "first" not in book
    assert cfg["data"]["tq"]["user"] == "second"
    assert cfg["data"]["tq"]["password"] == ""
    assert password_of("second", cfg, {"tq_accounts": book}) == "b"


def test_forget_the_last_account_clears_the_login() -> None:
    cfg = _cfg("only", ["only"])
    book = forget(cfg, {"tq_accounts": {"only": "a"}}, "only")
    assert book == {}
    assert cfg["data"]["tq"]["user"] == ""
    assert list_users(cfg, {"tq_accounts": book}) == []


def test_use_account_writes_the_name_and_not_the_password() -> None:
    """保存行情源只把选中的名字写成当前账号，密码不进配置文件。"""
    cfg = _cfg("meanbythen", ["meanbythen", "other"])
    use_account(cfg, "other")
    assert cfg["data"]["tq"]["user"] == "other"
    assert cfg["data"]["tq"]["password"] == ""


def test_remember_rejects_a_blank_name() -> None:
    with pytest.raises(ValueError, match="请填写天勤账号"):
        remember(_cfg(), {}, "  ", "x")
