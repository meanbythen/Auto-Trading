"""天勤行情账号本。

功能：数据管理页可以记下多个天勤账号，下拉选择当前用来拉行情的那一个。
原理：账号名字写在 data.tq.accounts，密码写在本机密钥的 tq_accounts。
      正在使用的账号仍写回 data.tq.user 和 tq_password，原来只认一个账号的地方不用改。
      密码不写进 config.yaml。
"""

from __future__ import annotations

from typing import Any


def _tq_box(cfg: dict[str, Any]) -> dict[str, Any]:
    """取出 data.tq；没有就建一个空的。"""
    data = cfg.setdefault("data", {})
    if not isinstance(data, dict):
        data = {}
        cfg["data"] = data
    tq = data.get("tq")
    if not isinstance(tq, dict):
        tq = {}
        data["tq"] = tq
    return tq


def _password_book(secrets: dict[str, Any] | None) -> dict[str, str]:
    """本机密钥里的账号→密码。缺了或不是字典就当空账本。"""
    raw = (secrets or {}).get("tq_accounts")
    if not isinstance(raw, dict):
        return {}
    book: dict[str, str] = {}
    for user, password in raw.items():
        name = str(user or "").strip()
        if name:
            book[name] = str(password or "")
    return book


def active_user(cfg: dict[str, Any], secrets: dict[str, Any] | None = None) -> str:
    """当前拉行情用的账号。配置里没有时，退回密钥里的旧 tq_user。"""
    tq = _tq_box(cfg)
    name = str(tq.get("user") or "").strip()
    if name:
        return name
    return str((secrets or {}).get("tq_user") or "").strip()


def list_users(cfg: dict[str, Any], secrets: dict[str, Any] | None = None) -> list[str]:
    """账本里的账号。当前正在用的、密钥里有密码的，都会补进名单，避免下拉是空的。"""
    tq = _tq_box(cfg)
    names: list[str] = []
    raw = tq.get("accounts")
    if isinstance(raw, list):
        for item in raw:
            name = str(item or "").strip()
            if name and name not in names:
                names.append(name)
    current = active_user(cfg, secrets)
    if current and current not in names:
        names.insert(0, current)
    for name in _password_book(secrets):
        if name not in names:
            names.append(name)
    return names


def password_of(user: str, cfg: dict[str, Any], secrets: dict[str, Any] | None = None) -> str:
    """查出这个账号的密码。账本没有时，正在使用的账号退回旧的 tq_password。"""
    name = str(user or "").strip()
    if not name:
        return ""
    saved = _password_book(secrets).get(name, "")
    if saved:
        return saved
    if name != active_user(cfg, secrets):
        return ""
    box = secrets or {}
    tq = _tq_box(cfg)
    return str(box.get("tq_password") or tq.get("password") or "")


def remember(
    cfg: dict[str, Any],
    secrets: dict[str, Any] | None,
    user: str,
    password: str,
    *,
    previous: str = "",
) -> dict[str, str]:
    """记下或改写一个账号。

    previous 是改名前的账号。正在使用的账号被改名时，当前账号跟着改。
    不在这里切换「正在使用」，除非改的就是正在使用的那个名字。
    返回写回密钥的 tq_accounts。
    """
    name = str(user or "").strip()
    old = str(previous or "").strip()
    if not name:
        raise ValueError("请填写天勤账号")
    book = _password_book(secrets)
    if old and old != name:
        book.pop(old, None)
        _replace_name(cfg, old, name)
    elif name not in list_users(cfg, secrets):
        _append_name(cfg, name)
    text = str(password or "")
    if text:
        book[name] = text
    elif name not in book and old and old in _password_book(secrets):
        book[name] = _password_book(secrets)[old]
    _write_names(cfg, list_users(cfg, {**(secrets or {}), "tq_accounts": book}))
    return book


def forget(cfg: dict[str, Any], secrets: dict[str, Any] | None, user: str) -> dict[str, str]:
    """从账本删掉一个账号。删的是正在使用的，就改用剩下的第一个；一个不剩就清空。"""
    name = str(user or "").strip()
    book = _password_book(secrets)
    book.pop(name, None)
    names = [item for item in list_users(cfg, secrets) if item != name]
    _write_names(cfg, names)
    if active_user(cfg, secrets) == name:
        nxt = names[0] if names else ""
        _tq_box(cfg)["user"] = nxt
        _tq_box(cfg)["password"] = ""
    return book


def use_account(cfg: dict[str, Any], user: str) -> None:
    """把这个账号设成拉行情用的那一个。密码仍留在密钥里，不写进配置。"""
    name = str(user or "").strip()
    if not name:
        raise ValueError("请先选择一个天勤账号")
    if name not in list_users(cfg, None):
        _append_name(cfg, name)
    tq = _tq_box(cfg)
    tq["user"] = name
    tq["password"] = ""


def _append_name(cfg: dict[str, Any], user: str) -> None:
    names = list_users(cfg, None)
    if user not in names:
        names.append(user)
    _write_names(cfg, names)


def _replace_name(cfg: dict[str, Any], old: str, new: str) -> None:
    names = [new if item == old else item for item in list_users(cfg, None)]
    if new not in names:
        names.append(new)
    deduped: list[str] = []
    for item in names:
        if item not in deduped:
            deduped.append(item)
    _write_names(cfg, deduped)
    if str(_tq_box(cfg).get("user") or "").strip() == old:
        _tq_box(cfg)["user"] = new


def _write_names(cfg: dict[str, Any], names: list[str]) -> None:
    clean: list[str] = []
    for item in names:
        name = str(item or "").strip()
        if name and name not in clean:
            clean.append(name)
    _tq_box(cfg)["accounts"] = clean
