"""
信号账户：按程序自己的开仓、平仓点位记账。

功能：从这一版开始，记下程序真正按信号做成的开仓和平仓。
用这些价格算已平仓盈亏，再加减你手工填的初始资金、入金、出金和每日结算。
手续费按「品种与合约」表扣：开仓、平仓各记一笔支出。滑点仍不单独模拟。
和实盘对不上时，用每日结算把余额改成你要的数。

原理：每一笔让余额变化的钱，都写进 changes，并标明方式。
方式：初始资金、入金、出金、每日结算差额、交易盈亏、手续费。
余额就是这些金额相加。开仓本身不改余额（只记手续费）；没平掉的浮动盈亏不记。
平仓按同一品种、同一方向、先开先平配对，盈亏 = 价差 × 合约乘数 × 手数。
"""

from __future__ import annotations

import json
import os
import threading
from copy import deepcopy
from datetime import date, datetime
from pathlib import Path
from typing import Any

from loguru import logger

from src.domain.contracts import DEFAULT_MULTIPLIER, contract_multipliers
from src.domain.ledger import (
    balance_of,
    ctp_history_equity as ctp_history_equity,
    ensure_changes,
    equity_and_peak as equity_and_peak,
    equity_points,
    read_book_file,
    shown_equity as shown_equity,
)
from src.utils.trading_day import futures_trading_day

# 同一份账本可能被常驻线程和界面同时改，先排队再读写。
_LOCK = threading.RLock()

# 余额只允许被这五种方式改动。键是账本里的记号，值是界面上的中文。
_KIND_NAME = {
    "initial": "初始资金",
    "deposit": "入金",
    "withdraw": "出金",
    "settlement": "每日结算差额",
    "pnl": "交易盈亏",
    "commission": "手续费",
    "ctp_equity": "柜台动态权益",
}


def book_path(root: str | Path) -> Path:
    """当前选中的那本账。实盘仍是 data/signal_account.json，模拟账是另一份文件。"""
    from src.account.workspace import book_file

    return book_file(root)


def multiplier_map(cfg: dict[str, Any] | None) -> dict[str, float]:
    """
    从配置读出各品种一手等于多少吨。没写的品种按 10。

    账户页算说明文字时要用。配置页不再单独记一本手工流水。
    """
    if not cfg:
        return {}
    return contract_multipliers(cfg)


def change_kind_name(kind: Any) -> str:
    """资金变动方式的中文。界面和导出用同一套五种名字。"""
    return _kind_name(kind)


def periods_dir(root: str | Path) -> Path:
    """当前账的旧账期文件夹。模拟账另放，不会盖掉实盘已经存档的账期。"""
    from src.account.workspace import periods_folder

    return periods_folder(root)


def new_book(initial_capital: float, *, version: str, started_at: str | None = None) -> dict[str, Any]:
    """
    建一本空账。

    不把旧日志里的成交补进来。开始时间就是现在，之后的信号才往里加。
    """
    started = started_at or _now()
    capital = round(float(initial_capital), 2)
    return {
        "version_started": str(version or ""),
        "started_at": started,
        "initial_capital": capital,
        "cashflows": [],
        "trades": [],
        # 第一笔就是本金。以后每次余额变化都往这张表追加，不改旧行。
        "changes": [
            {"time": started, "kind": "initial", "amount": capital, "note": "开始记账"},
        ],
    }


def _read_deduped_book(root: str | Path, path: Path) -> dict[str, Any] | None:
    """读一本账，并把「同一笔记了两行」收成一行后写回。

    报单先成交时，程序有时先用报单号记一笔（时间用的是当时的电脑钟），
    柜台成交号随后再到，时间差十几秒。两行内容是同一笔卖开，账本手数就会多 1。
    """
    with _LOCK:
        book = read_book_file(path)
        if not isinstance(book, dict):
            return None
        removed = dedupe_identical_fills(book)
        if removed:
            logger.warning("账本去掉 {} 笔重复成交（同一笔柜台回报被记了两次）", removed)
            _write_json(path, book)
            _mirror_sqlite(root, book)
        return book


def load_named_book(root: str | Path, account_id: Any) -> dict[str, Any] | None:
    """读指定那一本账，不看当前下拉框。"""
    from src.account.workspace import book_file

    return _read_deduped_book(root, book_file(root, account_id))


def load_book(root: str | Path) -> dict[str, Any] | None:
    """读账本。还没有文件、或文件坏了，就返回空，调用方不要当成已经开始记账。"""
    return _read_deduped_book(root, book_path(root))


def save_named_book(root: str | Path, account_id: Any, book: dict[str, Any]) -> Path:
    """把账本写到指定那一本的文件，不改当前下拉框选中的账。"""
    from src.account.workspace import book_file

    path = book_file(root, account_id)
    book["account_id"] = str(account_id)
    _write_json(path, book)
    _mirror_sqlite(root, book)
    return path


_CTP_HISTORY_MAX = 400
_CTP_SNAP_KEYS = (
    "pre_balance",
    "balance",
    "available",
    "withdraw",
    "withdraw_quota",
    "deposit",
    "withdraw_amt",
    "margin",
    "frozen",
    "frozen_margin",
    "frozen_cash",
    "commission",
    "close_profit",
    "position_profit",
    "usage",
    "mortgage_in",
    "mortgage_out",
    "option_value",
)


def apply_ctp_equity(
    book: dict[str, Any] | None,
    snapshot: dict[str, Any] | None,
    *,
    user_id: str,
    version: str,
) -> tuple[float, dict[str, Any]]:
    """
    把期货公司资金查询原样写入华泰账。

    不把柜台数字改成「本地差额」。账号优先用回报里的资金账号。
    程序自己估的成交盈亏不会改这本账的余额。
    """
    from src.trader.ctp_display import parse_account

    raw = dict(snapshot or {})
    data = parse_account(raw)
    broker_id = str(data.get("account_id") or raw.get("account_id") or user_id or "").strip()
    target = round(float(data["balance"]), 2)
    if book is None:
        book = new_book(target, version=version)
        book["changes"] = [
            {
                "time": _now(),
                "kind": "initial",
                "amount": target,
                "note": f"CTP 柜台账户 {broker_id}，余额以期货公司回报为准",
            }
        ]
    book["funding"] = "ctp"
    book["ctp_user_id"] = broker_id
    packed: dict[str, Any] = {
        "user_id": broker_id,
        "account_id": broker_id,
        "time": _now(),
        "currency": str(data.get("currency") or ""),
        "raw": raw,
    }
    for key in _CTP_SNAP_KEYS:
        try:
            packed[key] = float(data.get(key) or 0)
        except (TypeError, ValueError):
            packed[key] = 0.0
    packed["balance"] = target
    book["ctp_snapshot"] = packed
    history = list(book.get("ctp_history") or [])
    last = history[-1] if history else None
    if last is None or _ctp_snap_changed(last, packed):
        slim = {key: packed[key] for key in ("user_id", "account_id", "time", "currency", *_CTP_SNAP_KEYS)}
        history.append(slim)
        book["ctp_history"] = history[-_CTP_HISTORY_MAX:]
    # 先写入历史，再按「白天有效快照」更新日历；结算后空壳 0 不能盖掉已记盈亏。
    try:
        _store_ctp_day_pnl(book, packed)
        repair_ctp_daily(book)
    except Exception:  # noqa: BLE001
        pass
    return target, book


def broker_snapshot_day_pnl_usable(snap: dict[str, Any] | None) -> bool:
    """
    这笔柜台快照能不能用来更新「当日盈亏」日历。

    日盘收完、夜盘还没开，或结算确认之后，柜台常把平仓盈亏/手续费清零，
    并把昨结改成今天收盘权益。这时算出来是 0，不能盖掉白天已经记下的真实盈亏。
    """
    if not isinstance(snap, dict):
        return False
    try:
        close_p = abs(float(snap.get("close_profit") or 0))
        pos_p = abs(float(snap.get("position_profit") or 0))
        fee = abs(float(snap.get("commission") or 0))
        bal = float(snap.get("balance") or 0)
        pre = float(snap.get("pre_balance") or 0)
    except (TypeError, ValueError):
        return True
    if close_p < 0.005 and pos_p < 0.005 and fee < 0.005 and pre > 1 and abs(bal - pre) < 0.05:
        return False
    return True


def day_pnl_from_ctp_history(
    history: list[Any] | None,
    day: date | str,
) -> float | None:
    """从柜台历史里，取某个交易日最后一笔「还没被结算清零」的当日盈亏。"""
    from src.account.broker_pnl import broker_day_pnl

    want = str(day)[:10]
    best: float | None = None
    for row in history or []:
        if not isinstance(row, dict):
            continue
        try:
            key = str(futures_trading_day(row.get("time")))
        except Exception:  # noqa: BLE001
            continue
        if key != want:
            continue
        if not broker_snapshot_day_pnl_usable(row):
            continue
        pnl = broker_day_pnl(row)
        if pnl is None:
            continue
        best = round(float(pnl), 2)
    return best


def _store_ctp_day_pnl(book: dict[str, Any], snap: dict[str, Any]) -> None:
    """把这一笔快照写进 ctp_daily；结算空壳且已有非零记录时不动。"""
    from src.account.broker_pnl import broker_day_pnl

    day_key = str(futures_trading_day(snap.get("time")))
    days = dict(book.get("ctp_daily") or {})
    prev = days.get(day_key)
    try:
        prev_n = float(prev) if prev is not None else None
    except (TypeError, ValueError):
        prev_n = None
    if not broker_snapshot_day_pnl_usable(snap):
        if prev_n is None:
            rebuilt = day_pnl_from_ctp_history(book.get("ctp_history"), day_key)
            if rebuilt is not None:
                days[day_key] = rebuilt
                book["ctp_daily"] = days
        return
    pnl = broker_day_pnl(snap)
    if pnl is None:
        return
    days[day_key] = round(float(pnl), 2)
    book["ctp_daily"] = days


def repair_ctp_daily(book: dict[str, Any] | None) -> bool:
    """
    用柜台历史把日历盈亏补全或纠正。

    返回是否改过账本。已有非零、历史也推不出更好结果时不改。
    """
    if not isinstance(book, dict) or str(book.get("funding") or "") != "ctp":
        return False
    history = list(book.get("ctp_history") or [])
    if not history:
        return False
    days = dict(book.get("ctp_daily") or {})
    day_keys: set[str] = set(str(k)[:10] for k in days.keys())
    for row in history:
        if not isinstance(row, dict):
            continue
        try:
            day_keys.add(str(futures_trading_day(row.get("time"))))
        except Exception:  # noqa: BLE001
            continue
    changed = False
    for day_key in sorted(day_keys):
        rebuilt = day_pnl_from_ctp_history(history, day_key)
        if rebuilt is None:
            continue
        try:
            old = float(days[day_key]) if day_key in days else None
        except (TypeError, ValueError):
            old = None
        # 被结算空壳盖成 0，或这一天还没记过：用历史里白天的数。
        if old is None or (abs(old) < 0.005 and abs(rebuilt) >= 0.01):
            days[day_key] = rebuilt
            changed = True
    if changed:
        book["ctp_daily"] = days
    return changed


def _ctp_snap_changed(old: dict[str, Any], new: dict[str, Any]) -> bool:
    """数字没变就不必再存一条历史，避免每轮扫描把文件写爆。"""
    for key in _CTP_SNAP_KEYS:
        try:
            if abs(float(old.get(key) or 0) - float(new.get(key) or 0)) >= 0.005:
                return True
        except (TypeError, ValueError):
            return True
    return str(old.get("account_id") or old.get("user_id") or "") != str(
        new.get("account_id") or new.get("user_id") or ""
    )


def save_book(root: str | Path, book: dict[str, Any]) -> Path:
    """
    先写临时文件再替换，避免写到一半程序退出，账本变成半截。

    当前账期如果有自己的存档名，同一份内容也写进 data/signal_periods。
    那里是这一期的存档。上一期的文件不会在这里被盖掉。
    """
    from src.account.workspace import profile_of

    path = book_path(root)
    # 账本里记下这是哪一本，以后打开存档时能分清实盘和模拟。
    book["account_id"] = profile_of(root=root)["id"]
    _write_json(path, book)
    _mirror_period(root, book)
    _mirror_sqlite(root, book)
    return path


def _mirror_sqlite(root: str | Path, book: dict[str, Any]) -> None:
    """JSON 成功后再同步投影；SQLite 故障不得把已入账的成交改成失败。"""
    try:
        from src.account.sqlite_ledger import mirror_book_to_sqlite

        mirror_book_to_sqlite(root, book, position_rows=open_position_rows)
    except Exception as exc:  # noqa: BLE001
        logger.warning("账本 SQLite 投影失败（JSON 已保存）: {}", exc)


def begin_period(initial_capital: float, *, version: str, when: str | None = None) -> dict[str, Any]:
    """
    开始一个新账期。

    这不是在旧账上改差额。交易记录、入金、出金、每日结算和交易盈亏都不再留在这本账里。
    返回的新账只剩一笔初始资金，时间就是这个账期的起点。之后的资金变动按时间接着记。
    """
    started = when or _now()
    book = new_book(initial_capital, version=version, started_at=started)
    book["period_started_at"] = started
    book["period_file"] = _period_filename(started)
    book["changes"][0]["note"] = "新账期开始"
    return book


def start_new_period(
    root: str | Path,
    initial_capital: float,
    *,
    version: str,
    when: str | None = None,
) -> tuple[dict[str, Any], Path | None]:
    """
    先把现在这本账整份存档，再开始新账期。

    存档没写成功时，当前账本保持原样，不会被清掉。
    还没有账时，只建立新账期自己的存档。
    返回 (新账, 上一本账的存档路径)。没有旧账时，路径是 None。
    """
    with _LOCK:
        moment = when or _now()
        old = load_book(root)
        archived: Path | None = None
        if old is not None:
            snapshot = deepcopy(old)
            snapshot["closed_at"] = moment
            archived = _write_closed_period(root, snapshot, moment)
        fresh = begin_period(initial_capital, version=version, when=moment)
        if archived is not None:
            fresh["previous_archive"] = archived.name
        save_book(root, fresh)
        return fresh, archived


def set_initial_capital(book: dict[str, Any], amount: float) -> float:
    """
    把本金改成新的数。

    余额不会整本重写。只追加一笔「初始资金」，金额是新旧本金的差额。
    没变化时不记。返回这次差额。
    """
    ensure_changes(book)
    new_amount = round(float(amount), 2)
    delta = round(new_amount - _sum_kind(book, "initial"), 2)
    book["initial_capital"] = new_amount
    if abs(delta) < 0.005:
        return 0.0
    _append_change(book, "initial", delta, note=f"调成 {_money(new_amount)}")
    return delta


def add_cash(
    book: dict[str, Any],
    kind: str,
    amount: float,
    *,
    note: str = "",
    when: str | None = None,
) -> dict[str, Any]:
    """
    记一笔入金或出金。

    金额用正数。入金让余额变多，出金让余额变少。
    when 可以补记以前某一天的出入金，不传就记在当前时刻。
    """
    if kind not in {"deposit", "withdraw"}:
        raise ValueError("只能记入金或出金")
    ensure_changes(book)
    value = round(float(amount), 2)
    if value <= 0:
        raise ValueError("金额要大于 0")
    moment = when or _now()
    row = {"time": moment, "kind": kind, "amount": value, "note": note}
    book.setdefault("cashflows", []).append(row)
    # 出金记成负数，这样余额直接把每笔变动加起来。
    signed = value if kind == "deposit" else -value
    _append_change(book, kind, signed, note=note, when=moment)
    return row


def settle_to(book: dict[str, Any], target: float, multipliers: dict[str, float] | None = None) -> float:
    """
    每日结算：把余额改成你填的实际账户金额。

    差额单独记一笔，不改已经记过的开平仓价格。
    返回这次差额。已经一样时返回 0，不重复记。
    """
    ensure_changes(book)
    current = balance_of(book, multipliers)
    delta = round(float(target) - current, 2)
    if abs(delta) < 0.005:
        return 0.0
    book.setdefault("cashflows", []).append(
        {
            "time": _now(),
            "kind": "settlement",
            "amount": delta,
            "note": "每日结算",
        }
    )
    _append_change(book, "settlement", delta, note="每日结算")
    return delta


def _norm_buy_sell(direction: object) -> str:
    """把多/空/买卖/柜台码收成买或卖，方便指纹比较。"""
    text = str(direction or "").strip()
    if text in {"多", "买", "0"}:
        return "买"
    if text in {"空", "卖", "1"}:
        return "卖"
    return text


def _norm_offset(offset: object) -> str:
    """把柜台开平码收成中文开平。"""
    text = str(offset or "").strip()
    return {
        "0": "开仓",
        "1": "平仓",
        "3": "平今",
        "4": "平昨",
    }.get(text, text)


def trade_fill_fingerprint(
    *,
    symbol: Any,
    direction: Any,
    offset: Any,
    price: Any,
    volume: Any,
    when: Any,
    include_offset: bool = True,
) -> str:
    """
    同一笔真实成交的内容指纹。

    不同入账路径可能生成不同 fill_key（``ctp:tid:…`` 与 ``ctp:交易日:报单号:手数``）。
    ``include_offset=False`` 时忽略开平，用于把「错记成开仓的平仓」纠正回来。
    """
    sym = str(symbol or "").strip().lower()
    direction_cn = _norm_buy_sell(direction)
    offset_cn = _norm_offset(offset) if include_offset else "*"
    when_text = str(when or "").strip()
    try:
        px = f"{round(float(price or 0), 4):.4f}"
    except (TypeError, ValueError):
        px = "0.0000"
    try:
        vol = str(int(volume or 0))
    except (TypeError, ValueError):
        vol = "0"
    return f"{sym}|{when_text}|{direction_cn}|{offset_cn}|{px}|{vol}"


def _ctp_tid_and_ref_pair(left: object, right: object) -> bool:
    """两个键是不是同一笔 CTP 成交的两套写法：一个成交号，一个报单号。"""
    a = str(left or "").strip()
    b = str(right or "").strip()
    a_tid = a.startswith("ctp:tid:")
    b_tid = b.startswith("ctp:tid:")
    a_ref = a.startswith("ctp:") and not a_tid
    b_ref = b.startswith("ctp:") and not b_tid
    return (a_tid and b_ref) or (b_tid and a_ref)


def _ctp_fill_keys_compatible(left: object, right: object) -> bool:
    """
    两个 fill_key 是否可能是同一笔 CTP 成交的两套写法。

    - 任一为空：允许再用内容指纹比（补记/旧行）
    - 完全相同：已是同一键
    - 一个是 ``ctp:tid:…``、另一个是 ``ctp:交易日:报单号:…``：允许内容去重
    - 两个都是普通非空键（如 close-a / close-b）：不能靠内容去重，否则同秒同价分笔平仓会被误删
    """
    a = str(left or "").strip()
    b = str(right or "").strip()
    if not a or not b or a == b:
        return True
    a_tid = a.startswith("ctp:tid:")
    b_tid = b.startswith("ctp:tid:")
    a_ref = a.startswith("ctp:") and not a_tid
    b_ref = b.startswith("ctp:") and not b_tid
    return (a_tid and b_ref) or (b_tid and a_ref)


def find_recorded_fill(
    book: dict[str, Any] | None,
    *,
    fill_key: object = "",
    symbol: object = "",
    direction: object = "",
    offset: object = "",
    price: object = 0,
    volume: object = 0,
    when: object = "",
) -> dict[str, Any] | None:
    """按 fill_key → 完整指纹 → 忽略开平的指纹 查找是否已有同一笔。"""
    if not isinstance(book, dict):
        return None
    trades = book.get("trades") or []
    if not isinstance(trades, list):
        return None
    mark = str(fill_key or "").strip()
    if mark:
        for row in trades:
            if not isinstance(row, dict):
                continue
            if str(row.get("fill_key") or "").strip() == mark:
                return row
    if not str(symbol or "").strip() or not str(when or "").strip():
        return None

    def _match(include_offset: bool) -> dict[str, Any] | None:
        finger = trade_fill_fingerprint(
            symbol=symbol,
            direction=direction,
            offset=offset,
            price=price,
            volume=volume,
            when=when,
            include_offset=include_offset,
        )
        for row in trades:
            if not isinstance(row, dict):
                continue
            if not _ctp_fill_keys_compatible(mark, row.get("fill_key")):
                continue
            if trade_fill_fingerprint(
                symbol=row.get("symbol"),
                direction=row.get("direction"),
                offset=row.get("offset"),
                price=row.get("price"),
                volume=row.get("volume"),
                when=row.get("time"),
                include_offset=include_offset,
            ) == finger:
                return row
        return None

    found = _match(True) or _match(False)
    if found is not None:
        return found
    # 同一笔常先用「报单号」记一笔（当时还没有成交时间，用的是本机现在），
    # 柜台 TradeID 随后再到，时间相差几秒到一两分钟。指纹把时间写死就认不出，
    # 账本会多出一手。只在「报单号键」和「TradeID 键」这一对之间放宽时间。
    return _match_same_fill_with_clock_skew(trades, mark, symbol, direction, offset, price, volume, when)


def merge_ctp_trade_fields(
    row: dict[str, Any],
    *,
    offset: Any = "",
    direction: Any = "",
    when: Any = "",
    fill_key: Any = "",
    commission: Any = None,
) -> bool:
    """
    用 CTP 权威字段修正已有成交行（不是按合约写死某一笔）。

    典型：报单号撞车曾把平仓写成开仓；或先用报单号键入账、后又来 TradeID。
    返回是否改过字段。
    """
    changed = False
    new_off = str(offset or "").strip()
    if new_off and str(row.get("offset") or "").strip() != new_off:
        row["offset"] = new_off
        changed = True
    new_dir = str(direction or "").strip()
    if new_dir and str(row.get("direction") or "").strip() != new_dir:
        row["direction"] = new_dir
        changed = True
    new_when = str(when or "").strip()
    if new_when and str(row.get("time") or "").strip() != new_when:
        row["time"] = new_when
        changed = True
    new_key = str(fill_key or "").strip()
    old_key = str(row.get("fill_key") or "").strip()
    # TradeID 键优先于报单号键。
    if new_key.startswith("ctp:tid:") and not old_key.startswith("ctp:tid:"):
        row["fill_key"] = new_key
        changed = True
    elif new_key and not old_key:
        row["fill_key"] = new_key
        changed = True
    if commission is not None:
        try:
            fee = round(max(0.0, float(commission)), 2)
        except (TypeError, ValueError):
            fee = None
        if fee is not None and fee > 0 and abs(float(row.get("commission") or 0) - fee) > 0.009:
            row["commission"] = fee
            changed = True
    return changed


# 报单号键和 TradeID 键认作同一笔时，允许的成交时间差。
# 先记的那笔经常没有柜台时间，用的是本机「现在」，和柜台时间差十几秒。
_CTP_CLOCK_SKEW_SEC = 180.0


def _fill_moment(text: object) -> datetime | None:
    """把账本里的成交时间读成时刻。读不出来就不当同一笔。"""
    raw = str(text or "").strip().replace("T", " ")
    if len(raw) < 19:
        return None
    try:
        return datetime.strptime(raw[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _fill_times_close(left: object, right: object, *, limit_sec: float = _CTP_CLOCK_SKEW_SEC) -> bool:
    """两笔成交时间是否近到可以当成同一笔柜台回报。"""
    a = _fill_moment(left)
    b = _fill_moment(right)
    if a is None or b is None:
        return False
    return abs((a - b).total_seconds()) <= float(limit_sec)


def _as_float(value: object) -> float:
    """把价格读成小数。空值当 0，读不出来的交给调用方处理。"""
    if value is None or isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    return float(str(value).strip() or "0")


def _as_int(value: object) -> int:
    """把手数读成整数。空值当 0。"""
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return int(str(value).strip() or "0")


def _same_fill_body(
    row: dict[str, Any],
    *,
    symbol: object,
    direction: object,
    offset: object,
    price: object,
    volume: object,
) -> bool:
    """合约、买卖、开平、价格、手数都一样，才可能是同一笔。"""
    if str(row.get("symbol") or "").strip().lower() != str(symbol or "").strip().lower():
        return False
    if _norm_buy_sell(row.get("direction")) != _norm_buy_sell(direction):
        return False
    if _norm_offset(row.get("offset")) != _norm_offset(offset):
        return False
    try:
        same_px = abs(_as_float(row.get("price")) - _as_float(price)) < 0.0001
        same_vol = _as_int(row.get("volume")) == _as_int(volume)
    except (TypeError, ValueError):
        return False
    return same_px and same_vol


def _match_same_fill_with_clock_skew(
    trades: list[Any],
    mark: str,
    symbol: object,
    direction: object,
    offset: object,
    price: object,
    volume: object,
    when: object,
) -> dict[str, Any] | None:
    """报单号键和 TradeID 键、内容相同、时间差在三分钟内，视为同一笔。"""
    if not mark or not str(symbol or "").strip() or not str(when or "").strip():
        return None
    for row in trades:
        if not isinstance(row, dict):
            continue
        if not _ctp_fill_keys_compatible(mark, row.get("fill_key")):
            continue
        if str(row.get("fill_key") or "").strip() == mark:
            continue
        if not _same_fill_body(
            row, symbol=symbol, direction=direction, offset=offset, price=price, volume=volume
        ):
            continue
        if _fill_times_close(when, row.get("time")):
            return row
    return None


def dedupe_identical_fills(book: dict[str, Any]) -> int:
    """
    删掉内容完全相同的重复成交，保留更优先的那一行。

    优先保留带 ``ctp:tid:`` 的行；同级保留先出现的。返回删除条数。
    """
    trades = book.get("trades")
    if not isinstance(trades, list) or len(trades) < 2:
        return 0
    best_index: dict[str, int] = {}
    remove: set[int] = set()
    for index, row in enumerate(trades):
        if not isinstance(row, dict):
            continue
        finger = trade_fill_fingerprint(
            symbol=row.get("symbol"),
            direction=row.get("direction"),
            offset=row.get("offset"),
            price=row.get("price"),
            volume=row.get("volume"),
            when=row.get("time"),
        )
        if not str(row.get("symbol") or "").strip() or not str(row.get("time") or "").strip():
            continue
        prev = best_index.get(finger)
        if prev is None:
            best_index[finger] = index
            continue
        prev_row = trades[prev]
        prev_key = str(prev_row.get("fill_key") or "")
        cur_key = str(row.get("fill_key") or "")
        # 两个普通不同键（分笔平仓）不要合并。
        if not _ctp_fill_keys_compatible(prev_key, cur_key):
            # 当作另一笔：改用「指纹+当前键」占位，避免后续同指纹误并。
            best_index[f"{finger}|{cur_key or index}"] = index
            continue
        prefer_current = cur_key.startswith("ctp:tid:") and not prev_key.startswith("ctp:tid:")
        if prefer_current:
            remove.add(prev)
            best_index[finger] = index
            # 把旧行上可能更好的字段并进保留行。
            merge_ctp_trade_fields(
                row,
                offset=prev_row.get("offset"),
                direction=prev_row.get("direction"),
                when=prev_row.get("time"),
                fill_key=prev_key,
                commission=prev_row.get("commission"),
            )
            merge_ctp_trade_fields(
                row,
                offset=row.get("offset"),
                direction=row.get("direction"),
                when=row.get("time"),
                fill_key=cur_key,
                commission=row.get("commission"),
            )
        else:
            remove.add(index)
            merge_ctp_trade_fields(
                prev_row,
                offset=row.get("offset"),
                direction=row.get("direction"),
                when=row.get("time"),
                fill_key=cur_key,
                commission=row.get("commission"),
            )
    # 时间不完全相同的那一对（本机「现在」和柜台成交时间差十几秒）上面的指纹对不上。
    # 再按内容加三分钟时间窗扫一遍，只合并「报单号键 + TradeID 键」。
    survivors = [i for i in range(len(trades)) if i not in remove and isinstance(trades[i], dict)]
    for pos, index in enumerate(survivors):
        row = trades[index]
        for prev in survivors[:pos]:
            if prev in remove:
                continue
            prev_row = trades[prev]
            # 三分钟窗只合并「报单号键 + 成交号键」。两边都没有键时，
            # 不能因为价格相同就把一分钟后的另一笔真成交删掉。
            if not _ctp_tid_and_ref_pair(prev_row.get("fill_key"), row.get("fill_key")):
                continue
            if not _same_fill_body(
                row,
                symbol=prev_row.get("symbol"),
                direction=prev_row.get("direction"),
                offset=prev_row.get("offset"),
                price=prev_row.get("price"),
                volume=prev_row.get("volume"),
            ):
                continue
            if not _fill_times_close(prev_row.get("time"), row.get("time")):
                continue
            prev_key = str(prev_row.get("fill_key") or "")
            cur_key = str(row.get("fill_key") or "")
            prefer_current = cur_key.startswith("ctp:tid:") and not prev_key.startswith("ctp:tid:")
            if prefer_current:
                remove.add(prev)
                # 留下带成交号的那一行，不拿本机时间盖掉柜台时间。
                merge_ctp_trade_fields(
                    row,
                    offset=prev_row.get("offset"),
                    direction=prev_row.get("direction"),
                    fill_key=cur_key,
                    commission=row.get("commission"),
                )
            else:
                remove.add(index)
                merge_ctp_trade_fields(
                    prev_row,
                    offset=row.get("offset"),
                    direction=row.get("direction"),
                    fill_key=cur_key,
                    commission=row.get("commission"),
                )
            break
    if not remove:
        return 0
    book["trades"] = [row for index, row in enumerate(trades) if index not in remove]
    return len(remove)


def append_trade(
    book: dict[str, Any],
    *,
    symbol: str,
    offset: str,
    direction: str,
    price: float,
    volume: int,
    multiplier: float,
    reason: str = "",
    bar_id: str = "",
    when: str | None = None,
    commission: float = 0.0,
    fill_key: str = "",
    stop_price: float | None = None,
) -> bool:
    """
    追加一条程序信号。

    去重顺序：fill_key 精确匹配 → 成交内容指纹（防 tid/报单号两套键）→ 旧 bar_id。
    已存在同一笔时可用 CTP 字段就地修正开平/时间/键，不再新增行。
    commission 是这一侧（开或平）的手续费，记成负的资金变动。
    返回 True 表示新记上了；False 表示拒记或已存在（调用方勿当新成交改仓）。
    """
    # CTP 账记「买/卖」+「开仓/平仓/平今/平昨」；旧 GUI 账仍可能是「多/空」。
    if not _is_open_offset(offset) and not _is_close_offset(offset):
        logger.error(
            "账本拒记：offset={!r}（必须是 开仓/平仓/平今/平昨） | symbol={}",
            offset, symbol,
        )
        return False
    if str(direction or "") not in {"多", "空", "买", "卖"}:
        logger.error(
            "账本拒记：direction={!r}（必须是 买/卖 或旧口径 多/空） | symbol={}",
            direction, symbol,
        )
        return False
    px = round(float(price), 4)
    vol = int(volume)
    if px <= 0 or vol <= 0:
        return False
    mark = str(fill_key or "").strip()
    moment = str(when or "").strip() or _now()
    # 有 CTP fill_key 才走指纹/跨键去重；无键时仍只用 bar_id，避免同秒同价分笔平仓被误并。
    if mark:
        existing = find_recorded_fill(
            book,
            fill_key=mark,
            symbol=symbol,
            direction=direction,
            offset=offset,
            price=px,
            volume=vol,
            when=moment,
        )
        if existing is not None:
            changed = merge_ctp_trade_fields(
                existing,
                offset=offset,
                direction=direction,
                when=moment if when else "",
                fill_key=mark,
                commission=commission,
            )
            logger.info(
                "信号账户已有同一笔成交，跳过新增{} | {} {} {}",
                "（已按柜台字段修正）" if changed else "",
                symbol,
                mark,
                "changed" if changed else "keep",
            )
            if changed:
                book["_trades_dirty"] = True
            return False
    else:
        key = _trade_key(symbol, offset, direction, bar_id)
        if key and any(_trade_key(row.get("symbol"), row.get("offset"), row.get("direction"), row.get("bar_id")) == key for row in book.get("trades") or []):
            logger.info("信号账户已有同一笔，跳过 | {} {} {}", symbol, offset, bar_id)
            return False
    ensure_changes(book)
    fee = round(max(0.0, float(commission or 0)), 2)
    stop = round(float(stop_price or 0), 4)
    book.setdefault("trades", []).append(
        {
            "time": moment,
            "symbol": str(symbol),
            "offset": offset,
            "direction": direction,
            "price": px,
            "volume": vol,
            "multiplier": float(multiplier or DEFAULT_MULTIPLIER),
            "reason": str(reason or ""),
            "bar_id": str(bar_id or ""),
            "commission": fee,
            "fill_key": mark,
            "stop_price": stop,
        }
    )
    # 华泰账的余额只认柜台回报，程序成交只记交易记录，不改资金。
    if str(book.get("funding") or "") == "ctp":
        return True
    if fee > 0:
        _append_change(
            book,
            "commission",
            -fee,
            note=f"{symbol} {offset} {vol}手",
            when=moment,
        )
    # 开仓只占着手数，余额只因手续费变化。平仓对上了，而且价差不是 0，才记一笔交易盈亏。
    # 盈亏变动的时间跟这笔平仓同一时刻，不能写成「现在」，否则按日期筛权益线会漏掉。
    if _is_close_offset(offset):
        pnl, matched_lots = _pnl_of_last_close(book)
        if matched_lots > 0 and abs(pnl) >= 0.005:
            _append_change(
                book,
                "pnl",
                round(pnl, 2),
                note=f"{symbol} {direction} {matched_lots}手",
                when=moment,
            )
    return True


def describe(book: dict[str, Any], multipliers: dict[str, float] | None = None) -> str:
    """给界面右边看的整段说明。用大白话，不写内部函数名。"""
    ensure_changes(book)
    _trade_pnl, opens, closed, unmatched = _pair(book, multipliers)
    cash_in = _sum_kind(book, "deposit")
    cash_out = -_sum_kind(book, "withdraw")
    settle = _sum_kind(book, "settlement")
    pnl = _sum_kind(book, "pnl")
    commission = _sum_kind(book, "commission")
    bal = balance_of(book)
    wins = sum(1 for item in closed if item > 0)
    losses = sum(1 for item in closed if item < 0)
    decided = wins + losses
    win_text = "还没有平仓" if decided == 0 else f"{wins / decided * 100:.1f}%"
    # 回撤从当时已经到达过的最高余额往下量。不能用最终余额当起点，否则会把后来才赚到的钱算成已经回撤。
    points = equity_points(book, multipliers)
    peak = points[0][1] if points else 0.0
    max_dd = 0.0
    for _moment, point in points:
        peak = max(peak, point)
        max_dd = max(max_dd, peak - point)

    period_at = str(book.get("period_started_at") or book.get("started_at") or "")
    lines = [
        f"本账期从 {period_at} 开始。从这一刻起按时间统计资金。",
        f"记账版本 {book.get('version_started') or '当前版本'}。",
    ]
    if book.get("period_file"):
        lines.append(f"本账期存档    data/signal_periods/{book.get('period_file')}")
    if book.get("previous_archive"):
        lines.append(f"上一账期已存档  data/signal_periods/{book.get('previous_archive')}")
    lines.extend(
        [
            "余额变动方式：初始资金、入金、出金、每日结算差额、交易盈亏、手续费、柜台动态权益。",
            "开仓本身不改余额；手续费按品种表单扣。滑点可并进每日结算差额。",
            f"初始资金    {_money(_sum_kind(book, 'initial'))} 元",
            f"入金        {_money(cash_in)} 元",
            f"出金        {_money(cash_out)} 元",
            f"每日结算差额  {_money(settle)} 元",
            f"交易盈亏    {_money(pnl)} 元",
            f"手续费合计  {_money(commission)} 元",
            f"柜台动态权益  {_money(_sum_kind(book, 'ctp_equity'))} 元",
            f"当前余额    {_money(bal)} 元",
            f"已平仓      {len(closed)} 笔    胜率 {win_text}",
            f"最大回撤    {_money(max_dd)} 元（只看已进余额的钱，不含浮动盈亏）",
            "",
            "还没平的仓（浮动盈亏不改余额）：",
        ]
    )
    if not opens:
        lines.append("  没有")
    for row in opens:
        lines.append(
            f"  {row['time']}  {row['symbol']}  {row['direction']}  {row['left']} 手  开仓价 {_money(row['price'])}"
        )
    if unmatched:
        lines.append("")
        lines.append("这些平仓没有找到这一版之后的开仓，没有算进盈亏：")
        for row in unmatched:
            lines.append(f"  {row.get('time')}  {row.get('symbol')}  {row.get('direction')}  {row.get('volume')} 手")
    lines.append("")
    lines.append("资金变动（每一笔都写了方式）：")
    running = 0.0
    change_rows = list(book.get("changes") or [])
    if not change_rows:
        lines.append("  还没有")
    for row in change_rows:
        running = round(running + float(row.get("amount") or 0), 2)
        extra = f"  {row.get('note')}" if row.get("note") else ""
        lines.append(
            f"  {row.get('time')}  {_kind_name(row.get('kind'))}  {_signed(row.get('amount'))}  "
            f"余额 {_money(running)}{extra}"
        )
    lines.append("")
    lines.append("交易记录：")
    trades = list(book.get("trades") or [])
    if not trades:
        lines.append("  还没有。程序按信号开仓或平仓后，这里会自动出现。")
    for row in trades:
        lines.append(
            f"  {row.get('time')}  {row.get('offset')}  {row.get('direction')}  {row.get('symbol')}  "
            f"价格 {_money(row.get('price'))}  {row.get('volume')} 手"
        )
    return "\n".join(lines)


def describe_ctp_funds(book: dict[str, Any] | None) -> str:
    """华泰账右边说明：柜台资金 + 日历盈亏 + 程序成交。资金数字不按程序估的盈亏改。"""
    from src.trader.ctp_display import account_headline

    if not isinstance(book, dict):
        return (
            "还没有期货公司资金回报。请先打开交易台，用这一本账对应的账号登录，"
            "点「刷新持仓」或本页「从柜台刷新资金」。查到的数字会原样存到本地，不能手改。"
        )
    snap = book.get("ctp_snapshot") if isinstance(book.get("ctp_snapshot"), dict) else {}
    if not snap or (
        abs(float(snap.get("balance") or 0)) < 1e-9 and abs(float(snap.get("available") or 0)) < 1e-9
    ):
        return (
            "还没有期货公司资金回报。请先打开交易台，用这一本账对应的账号登录，"
            "点「刷新持仓」或本页「从柜台刷新资金」。查到的数字会原样存到本地，不能手改。"
        )
    repair_ctp_daily(book)
    lines = [
        account_headline(snap),
        f"资金账号 {snap.get('account_id') or snap.get('user_id') or '—'}",
        f"更新于 {snap.get('time') or '—'}",
        "",
        "账户日历用的「期货公司当日盈亏」（不会被收盘后清零的柜台快照盖掉）：",
    ]
    daily = book.get("ctp_daily") if isinstance(book.get("ctp_daily"), dict) else {}
    if not daily:
        lines.append("  还没有。白天交易时点「从柜台刷新资金」会自动记。")
    else:
        for day_key in sorted(str(k) for k in daily.keys())[-14:]:
            try:
                value = float(daily.get(day_key) or 0)
            except (TypeError, ValueError):
                continue
            lines.append(f"  {day_key}    {_signed(value)} 元")
    trades = list(book.get("trades") or [])
    lines.append("")
    lines.append(f"程序成交记录（共 {len(trades)} 笔，只作策略对照，不改柜台资金）：")
    if not trades:
        lines.append("  还没有。常驻用 CTP 成交后会出现在这里。")
    else:
        for row in trades[-40:]:
            lines.append(
                f"  {row.get('time')}  {row.get('offset')}  {row.get('direction')}  {row.get('symbol')}  "
                f"价格 {_money(row.get('price'))}  {row.get('volume')} 手"
                + (f"  {row.get('reason')}" if row.get("reason") else "")
            )
    lines.append("")
    lines.append("完整柜台资金字段请在「账户分析 · 资金」页查看。")
    return "\n".join(lines)


def record_program_trade(
    root: str | Path,
    *,
    initial_capital: float,
    symbol: str,
    offset: str,
    direction: str,
    price: float,
    volume: int,
    multiplier: float,
    reason: str = "",
    bar_id: str = "",
    when: str | None = None,  # 61.5.12：CTP 真实成交时间，透传给 append_trade
    commission: float = 0.0,
    fill_key: str = "",
    stop_price: float | None = None,
) -> float | None:
    """
    程序内部记账成功后调用。

    账本还不存在就用当时的账户权益当初始资金新建，不补旧成交。
    返回记完后的余额。这一笔被跳过时返回 None。
    """
    from src.version import read_version

    path = book_path(root)
    with _LOCK:
        book = load_book(root)
        if book is None:
            # 文件还在但读不出来时，绝不能当成「还没有账」新建一本盖上去，成交记录会丢。
            if path.exists():
                logger.warning("信号账本存在但读不出来，这一笔不记账，也不新建账本：{}", path)
                return None
            book = new_book(initial_capital, version=read_version())
            logger.info(
                "信号账户从版本 {} 开始记，初始资金 {} 元",
                book["version_started"],
                _money(initial_capital),
            )
        wrote = append_trade(
            book,
            symbol=symbol,
            offset=offset,
            direction=direction,
            price=price,
            volume=volume,
            multiplier=multiplier,
            reason=reason,
            bar_id=bar_id,
            when=when,  # 61.5.12：CTP 真实成交时间
            commission=commission,
            fill_key=fill_key,
            stop_price=stop_price,
        )
        dirty = bool(book.pop("_trades_dirty", False))
        # 价格、手数不对，或同一笔已存在：不改余额。字段就地修正时仍要存盘。
        if not wrote:
            if dirty:
                save_book(root, book)
            return None
        save_book(root, book)
        bal = balance_of(book)
        from src.account.workspace import profile_of

        logger.info(
            "信号账户[{}] {} {} {} 价格 {} {} 手，余额 {} 元",
            profile_of(root=root)["short"],
            symbol,
            offset,
            direction,
            _money(price),
            volume,
            _money(bal),
        )
        return bal


def _resolve_event_book(root: str | Path, recorded_book: str) -> str:
    """把事件携带的账本归属解析成当前可写的账本名。

    迁移前的旧事件可能记的是旧账本名（ctp_live 等），用审计日志的 book_migrate
    映射翻到当前账号键；book_file 再据此定位账本文件。
    """
    target = str(recorded_book or "").strip()
    if not target:
        return ""
    try:
        from src.risk.state_store import _legacy_key_map

        mapping = _legacy_key_map(root)
    except Exception:  # noqa: BLE001
        return target
    return mapping.get(target, target)


def apply_outbox_event(root: str | Path, event: dict[str, Any]) -> None:
    """发件箱消费者：把 pending/ready 的成交补进它归属的账本，其余事件只留日志。

    按事件自带的 book_id（必要时映射到当前账号）定位账本，不要求等于当前选中账，
    这样切账号后旧账的 pending 也能补记。同一 fill_key 已存在则直接返回，崩溃重投不重复入账。
    """
    if event.get("type") != "OrderFilled":
        logger.debug("发件箱事件 {} {} {}", event.get("seq"), event.get("type"), event.get("event_id"))
        return
    payload = event.get("payload") or {}
    recorded_book = str(event.get("book_id") or payload.get("book_id") or "")
    target_book = _resolve_event_book(root, recorded_book)
    if not target_book:
        from src.account.workspace import load_active_id

        target_book = str(load_active_id(root) or "")
    fill_key = str(payload.get("fill_key") or "").strip()
    with _LOCK:
        book = load_named_book(root, target_book) if target_book else load_book(root)
        if book is None:
            raise RuntimeError(
                f"账本 {target_book} 不存在，保留发件箱记录待下次启动补记"
            )
        if fill_key and any(
            str(row.get("fill_key") or "") == fill_key for row in book.get("trades") or []
        ):
            return
        wrote = append_trade(
            book,
            symbol=str(payload.get("symbol") or ""),
            offset=str(payload.get("offset") or ""),
            direction=str(payload.get("direction") or ""),
            price=float(payload.get("price") or 0),
            volume=int(payload.get("volume") or 0),
            multiplier=float(payload.get("multiplier") or 1),
            reason=str(payload.get("reason") or ""),
            bar_id=str(payload.get("bar_id") or ""),
            commission=float(payload.get("commission") or 0),
            fill_key=fill_key,
            stop_price=payload.get("stop_price"),
        )
        if not wrote:
            return
        if target_book:
            save_named_book(root, target_book, book)
        else:
            save_book(root, book)
    logger.info(
        "发件箱补记成交到账本[{}] {} fill_key={}",
        target_book,
        payload.get("symbol"),
        fill_key,
    )


def save_manual(root: str | Path, book: dict[str, Any]) -> float:
    """界面上改初始资金、出入金、结算后保存，并返回新余额。"""
    with _LOCK:
        save_book(root, book)
        return balance_of(book)


def write_capital_to_config(
    balance: float, *, config_path: str | Path | None = None
) -> bool:
    """
    把余额写进配置文件的账户权益，返回是否真的写了。

    先读磁盘上的整份配置，只改这一项再保存，避免把界面上还没保存的别的设置盖掉。
    和磁盘上已经是同一个数时不写，免得盯市每跳刷一遍盘。
    """
    from src.utils.config_assemble import load_runtime_config, save_runtime_config

    disk = load_runtime_config(config_path)
    target = round(float(balance), 2)
    try:
        current = float((disk.get("risk") or {}).get("capital") or 0)
    except (TypeError, ValueError):
        current = 0.0
    if abs(current - target) < 0.01:
        return False
    disk.setdefault("risk", {})["capital"] = target
    save_runtime_config(disk, config_path)
    return True


def _stamp(text: str) -> str:
    """把时间收成可以当文件名的一段。冒号在 Windows 文件名里不能用。"""
    raw = str(text or "").strip() or "未知时间"
    cleaned = raw.replace(":", "").replace(" ", "_").replace("/", "-").replace("\\", "-")
    return "".join(ch for ch in cleaned if ch not in '<>:"|?*')


def _period_filename(started_at: str) -> str:
    """新账期的存档名。同一秒重复开始时，后面再加序号。"""
    return f"{_stamp(started_at)}.json"


def _closed_filename(started_at: str, closed_at: str) -> str:
    """旧账期封存后的文件名。起点和结束时间都写在名字里。"""
    return f"{_stamp(started_at)}_至_{_stamp(closed_at)}.json"


def book_lock() -> threading.RLock:
    """
    账本的进程级读写锁。

    需要「读账本→改→写回」的调用方（例如按柜台权益刷新余额）要自己包一层，
    否则会和成交记账线程互相覆盖。
    """
    return _LOCK


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    """先写临时文件并落盘，再换上，避免存档只写了一半；同一进程内串行写。"""
    from src.utils.jsonio import replace_with_retry

    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(path.suffix + ".tmp")
        try:
            with open(temp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            # 账本写入频繁，占用窗口比报告类文件长：8 次、50ms 递增退避。
            replace_with_retry(temp, path, attempts=8, backoff_sec=0.05)
        finally:
            if temp.exists():
                try:
                    temp.unlink()
                except OSError:
                    pass


def _unique_period_path(folder: Path, filename: str) -> Path:
    """文件已经在时换一个不冲突的名字，不盖掉以前的存档。"""
    path = folder / filename
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    number = 2
    while True:
        candidate = folder / f"{stem}_{number}{suffix}"
        if not candidate.exists():
            return candidate
        number += 1


def _write_closed_period(root: str | Path, snapshot: dict[str, Any], closed_at: str) -> Path:
    """把上一本账原样写进存档目录。调用前当前账本还不能被换掉。"""
    folder = periods_dir(root)
    name = _closed_filename(str(snapshot.get("period_started_at") or snapshot.get("started_at") or ""), closed_at)
    path = _unique_period_path(folder, name)
    _write_json(path, snapshot)
    logger.info("上一账期已存档 {}", path)
    return path


def _mirror_period(root: str | Path, book: dict[str, Any]) -> None:
    """当前账期另存一份。没有存档名时不动目录里的旧文件。"""
    name = str(book.get("period_file") or "")
    if not name or Path(name).name != name or not name.endswith(".json"):
        return
    try:
        _write_json(periods_dir(root) / name, book)
    except OSError as exc:
        logger.warning("本账期存档没有写上: {}", exc)


def _is_open_offset(offset: Any) -> bool:
    """开仓（含旧口径「开仓」）。"""
    text = str(offset or "").strip()
    return text == "开仓" or text.startswith("开")


def _is_close_offset(offset: Any) -> bool:
    """平仓/平今/平昨都算平仓。"""
    text = str(offset or "").strip()
    return text in {"平仓", "平今", "平昨"} or text.startswith("平")


def position_side_of_trade(direction: Any, offset: Any) -> str:
    """
    这笔成交对应的持仓方向：long / short。

    - 旧账「多/空」：直接映射
    - 新账「买/卖」：买开→多，卖开→空；买平→空（平空），卖平→多（平多）
    """
    d = str(direction or "").strip()
    o = str(offset or "").strip()
    if d in {"多", "空"}:
        return "long" if d == "多" else "short"
    if d in {"买", "卖"}:
        if _is_open_offset(o):
            return "long" if d == "买" else "short"
        if _is_close_offset(o):
            return "short" if d == "买" else "long"
    return ""


def _pair(
    book: dict[str, Any],
    multipliers: dict[str, float] | None = None,
) -> tuple[float, list[dict[str, Any]], list[float], list[dict[str, Any]]]:
    """
    先开先平。

    平仓只和同品种、同持仓方向的开仓配对。多单平仓价高于开仓价赚钱，空单相反。
    找不到开仓的平仓放进 unmatched，不编造盈亏。
    """
    _pnl, still, closed, unmatched, _rows = _walk_matches(book, multipliers)
    return _pnl, still, closed, unmatched


def matched_closes(
    book: dict[str, Any],
    multipliers: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """
    已经配对上的每一段平仓。

    每段带上品种、平仓时间、盈亏、手数和开仓价，方便按品种、按日期统计。
    对不上开仓的平仓不会出现在这里。
    """
    return _walk_matches(book, multipliers)[4]


def trade_records(
    book: dict[str, Any],
    multipliers: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """
    逐笔交易记录：一笔成交一行，平仓行带上实际配到的平仓盈亏。

    开仓行只有成交价、手数和手续费；平仓行按先开先平把毛盈亏、配对手续费和
    扣费后的净盈亏算出来。界面的「交易记录」直接照这个展示，不再自己配对。
    """
    details = _walk_matches(book, multipliers)[4]
    matched: dict[int, dict[str, float]] = {}
    for item in details:
        index = item.get("exit_index")
        if not isinstance(index, int):
            continue
        bucket = matched.setdefault(index, {"pnl": 0.0, "fee": 0.0, "net": 0.0, "volume": 0})
        bucket["pnl"] += float(item.get("pnl") or 0)
        bucket["fee"] += float(item.get("commission") or 0)
        bucket["net"] += float(item.get("net_pnl") or 0)
        bucket["volume"] += int(item.get("volume") or 0)

    table = multipliers or {}
    rows: list[dict[str, Any]] = []
    for index, row in enumerate(book.get("trades") or []):
        symbol = str(row.get("symbol") or "")
        volume = int(row.get("volume") or 0)
        price = float(row.get("price") or 0)
        mult = float(row.get("multiplier") or _lookup_multiplier(symbol, table))
        closed = matched.get(index)
        own_fee = round(max(0.0, float(row.get("commission") or 0)), 2)
        rows.append(
            {
                "time": str(row.get("time") or ""),
                "symbol": symbol,
                "direction": str(row.get("direction") or ""),
                "offset": str(row.get("offset") or ""),
                "volume": volume,
                "price": price,
                "amount": round(price * volume * mult, 2),
                "commission": own_fee,
                # 平仓行的手续费是这一笔实际摊到的：本笔平仓费 + 分摊的开仓费。
                "fee": round(closed["fee"], 2) if closed else own_fee,
                "pnl": round(closed["pnl"], 2) if closed else None,
                "net_pnl": round(closed["net"], 2) if closed else None,
                "matched_volume": int(closed["volume"]) if closed else 0,
                "note": str(row.get("reason") or row.get("note") or ""),
            }
        )
    # 按成交时间从早到晚；同一秒再按合约名，最新一笔在表最下方。
    rows.sort(key=lambda item: (str(item.get("time") or ""), str(item.get("symbol") or "")))
    return rows


def cashflow_records(
    book: dict[str, Any],
    multipliers: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """
    资金变动流水：出入金、结算、初始资金，加上按成交配出来的交易盈亏和手续费。

    旧账里的 pnl / commission 不再直接展示，统一从成交记录重算，避免两套数重复。
    这样权益为什么变，一眼能对上：出入金 + 交易盈亏 − 手续费 + 结算差额。
    """
    rows: list[dict[str, Any]] = []
    for row in book.get("changes") or []:
        kind = str(row.get("kind") or "")
        if kind in {"pnl", "commission", "ctp_equity"}:
            continue
        amount = float(row.get("amount") or 0)
        if abs(amount) < 0.005 and kind != "initial":
            continue
        source = "开户" if kind == "initial" else "手工"
        rows.append(
            {
                "time": str(row.get("time") or ""),
                "kind": kind,
                "name": _KIND_NAME.get(kind, kind),
                "amount": round(amount, 2),
                "source": source,
                "note": str(row.get("note") or ""),
            }
        )
    for item in trade_records(book, multipliers):
        moment = str(item.get("time") or "")
        symbol = str(item.get("symbol") or "")
        volume = int(item.get("volume") or 0)
        pnl = item.get("pnl")
        if pnl is not None:
            rows.append(
                {
                    "time": moment,
                    "kind": "pnl",
                    "name": "交易盈亏",
                    "amount": round(float(pnl), 2),
                    "source": "成交记录",
                    "note": f"{symbol} {item.get('direction') or ''} {volume}手 平仓",
                }
            )
        fee = float(item.get("commission") or 0)
        if fee > 0:
            rows.append(
                {
                    "time": moment,
                    "kind": "commission",
                    "name": "手续费",
                    "amount": round(-fee, 2),
                    "source": "成交记录",
                    "note": f"{symbol} {item.get('offset') or ''} {volume}手",
                }
            )
    rows.sort(key=lambda row: (row["time"], 0 if row["kind"] == "initial" else 1))
    return rows


def open_position_rows(
    book: dict[str, Any],
    multipliers: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """
    账本里还没平掉的仓，按品种合成一行。

    先按品种和方向合并。同一品种多空同时存在时取净仓，并写一条警告，
    提醒人工核对，不把两个方向都当成持仓。
    """
    still = _walk_matches(book, multipliers)[1]
    sides: dict[tuple[str, str], dict[str, Any]] = {}
    for row in still:
        left = int(row.get("left") or 0)
        if left <= 0:
            continue
        sym = str(row.get("symbol") or "")
        side = position_side_of_trade(row.get("direction"), row.get("offset")) or "short"
        slot = sides.get((sym, side))
        if slot is None:
            slot = {
                "symbol": sym,
                "side": side,
                "volume": 0,
                "cost": 0.0,
                "opened_at": "",
                "stop_price": 0.0,
            }
            sides[(sym, side)] = slot
        slot["volume"] += left
        slot["cost"] += float(row.get("price") or 0) * left
        opened = str(row.get("time") or "")
        if opened and (not slot["opened_at"] or opened < slot["opened_at"]):
            slot["opened_at"] = opened
        stop = float(row.get("stop_price") or 0)
        if stop > 0 and slot["stop_price"] <= 0:
            slot["stop_price"] = stop

    out: list[dict[str, Any]] = []
    for sym in sorted({key[0] for key in sides}):
        long_slot = sides.get((sym, "long"))
        short_slot = sides.get((sym, "short"))
        long_vol = int(long_slot["volume"]) if long_slot else 0
        short_vol = int(short_slot["volume"]) if short_slot else 0
        net = long_vol - short_vol
        if long_vol > 0 and short_vol > 0:
            logger.warning(
                "信号账户同一品种同时有多空：{} 多{}手 空{}手，按净仓 {} 手校准",
                sym,
                long_vol,
                short_vol,
                net,
            )
        if net == 0:
            continue
        chosen = long_slot if net > 0 else short_slot
        if chosen is None:
            continue
        volume = abs(net)
        out.append(
            {
                "symbol": sym,
                "side": str(chosen["side"]),
                "volume": volume,
                "entry_price": round(float(chosen["cost"]) / int(chosen["volume"]), 4),
                "opened_at": str(chosen["opened_at"] or ""),
                "stop_price": float(chosen["stop_price"] or 0),
            }
        )
    return out


def today_realized_pnl(
    book: dict[str, Any],
    multipliers: dict[str, float] | date | str | None = None,
    day: date | str | None = None,
) -> float:
    """
    某个交易日已经进余额的净盈亏。

    从 trade_records 逐笔成交里重算：平仓行的 pnl + 所有行的 -commission。
    不传 day 时按期货交易日算：夜盘 21:00 起算下一个交易日。
    传了 day 就按那个自然日逐笔筛，给复盘和手工核对用。

    第二参数兼容两种写法：`today_realized_pnl(book, multipliers)` 或
    `today_realized_pnl(book, "2026-11-01")`；日期字符串/date 会当成 day。
    """
    # 测试和旧调用常把日期放在第二位；界面则传乘数表。按类型分流，避免日期被当成乘数。
    rate_map: dict[str, float] | None
    if isinstance(multipliers, datetime):
        if day is None:
            day = multipliers.date()
        rate_map = None
    elif isinstance(multipliers, date) or (
        isinstance(multipliers, str) and multipliers.strip()
    ):
        if day is None:
            day = multipliers  # type: ignore[assignment]
        rate_map = None
    elif isinstance(multipliers, dict):
        rate_map = multipliers
    else:
        rate_map = None
    target = _as_day(day)
    by_futures_day = target is None
    if target is None:
        target = futures_trading_day()
    total = 0.0
    for item in trade_records(book, rate_map):
        moment = _change_moment(item.get("time"))
        if moment is None:
            continue
        if by_futures_day:
            if futures_trading_day(moment) != target:
                continue
        elif moment.date() != target:
            continue
        pnl = item.get("pnl")
        if pnl is not None:
            total += float(pnl)
        fee = float(item.get("commission") or 0)
        if fee > 0:
            total -= fee
    return round(total, 2)


def _as_day(value: date | str | None) -> date | None:
    """把日期或账本里的时间文字收成日期。"""
    if value is None or isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    return _change_day(value)


def _change_moment(value: Any) -> datetime | None:
    """账本里的时间是「年-月-日 时:分:秒」。读不出时刻就跳过。"""
    text = str(value or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _change_day(value: Any) -> date | None:
    """账本里的时间只取日期。"""
    moment = _change_moment(value)
    return moment.date() if moment is not None else None


def _walk_matches(
    book: dict[str, Any],
    multipliers: dict[str, float] | None = None,
) -> tuple[float, list[dict[str, Any]], list[float], list[dict[str, Any]], list[dict[str, Any]]]:
    """先开先平，并留下每一段配对的明细。

    按成交时间从早到晚走；时间相同再按账本里原来的先后。
    柜台查询回放可能先写入较晚的成交，若按写入顺序会「先平后开」配不上。
    exit_index / entry_index 仍是账本原下标，方便界面挂到那一行。
    """
    opens: list[dict[str, Any]] = []
    closed: list[float] = []
    unmatched: list[dict[str, Any]] = []
    details: list[dict[str, Any]] = []
    pnl = 0.0
    table = multipliers or {}
    trades = list(book.get("trades") or [])
    ordered = sorted(
        enumerate(trades),
        key=lambda item: (str(item[1].get("time") or ""), item[0]),
    )
    for index, row in ordered:
        if _is_open_offset(row.get("offset")):
            opens.append(
                {
                    **row,
                    "trade_index": index,
                    "left": int(row.get("volume") or 0),
                    "fee_left": max(0.0, float(row.get("commission") or 0)),
                    "_side": position_side_of_trade(row.get("direction"), row.get("offset")),
                }
            )
            continue
        if not _is_close_offset(row.get("offset")):
            continue
        need = int(row.get("volume") or 0)
        close_fee_left = max(0.0, float(row.get("commission") or 0))
        price = float(row.get("price") or 0)
        close_side = position_side_of_trade(row.get("direction"), row.get("offset"))
        for held in opens:
            if need <= 0:
                break
            if held.get("symbol") != row.get("symbol") or held.get("_side") != close_side:
                continue
            if int(held.get("left") or 0) <= 0:
                continue
            held_left = int(held["left"])
            take = min(held_left, need)
            diff = price - float(held.get("price") or 0)
            if close_side == "short":
                diff = -diff
            mult = float(held.get("multiplier") or _lookup_multiplier(str(row.get("symbol") or ""), table))
            part = diff * take * mult
            # 开、平手续费都按本次配对手数分摊；最后一段收走尾差，重复部分成交不漏费。
            open_fee_left = max(0.0, float(held.get("fee_left") or 0))
            open_fee = open_fee_left if take == held_left else open_fee_left * take / held_left
            close_fee = close_fee_left if take == need else close_fee_left * take / need
            commission = open_fee + close_fee
            pnl += part
            closed.append(part)
            details.append(
                {
                    "symbol": str(row.get("symbol") or ""),
                    "direction": str(row.get("direction") or ""),
                    "exit_time": str(row.get("time") or ""),
                    "entry_time": str(held.get("time") or ""),
                    "entry_price": float(held.get("price") or 0),
                    "exit_price": price,
                    # 账户统计原口径仍是毛 pnl；动态凯利单独使用扣费后的 net_pnl。
                    "pnl": round(part, 2),
                    "commission": round(commission, 2),
                    "net_pnl": round(part - commission, 2),
                    "volume": take,
                    "multiplier": mult,
                    "entry_index": held.get("trade_index"),
                    "exit_index": index,
                }
            )
            held["left"] = held_left - take
            held["fee_left"] = max(0.0, open_fee_left - open_fee)
            close_fee_left = max(0.0, close_fee_left - close_fee)
            need -= take
        if need > 0:
            unmatched.append({**row, "volume": need})
    still = [row for row in opens if int(row.get("left") or 0) > 0]
    return pnl, still, closed, unmatched, details


def _append_change(
    book: dict[str, Any],
    kind: str,
    amount: float,
    *,
    note: str = "",
    when: str | None = None,
) -> None:
    """
    追加一笔余额变动。kind 必须是五种之一。

    when 有值时按那一时刻记账（平仓盈亏要跟成交时间一致）。
    入金、出金、结算不传 when，就用当前时间。
    """
    if kind not in _KIND_NAME:
        raise ValueError("未知的资金变动方式")
    book.setdefault("changes", []).append(
        {
            "time": str(when).strip() if when else _now(),
            "kind": kind,
            "amount": round(float(amount), 2),
            "note": note,
        }
    )


def _sum_kind(book: dict[str, Any], kind: str) -> float:
    """把同一种变动的金额加在一起。出金在账里是负数。"""
    ensure_changes(book)
    return round(
        sum(float(row.get("amount") or 0) for row in book.get("changes") or [] if row.get("kind") == kind),
        2,
    )


def _pnl_of_last_close(book: dict[str, Any]) -> tuple[float, int]:
    """
    只算刚刚追加的那笔平仓。

    返回配对上的盈亏和手数。对不上开仓时手数是 0，调用方不记交易盈亏。
    """
    trades = list(book.get("trades") or [])
    if not trades or not _is_close_offset(trades[-1].get("offset")):
        return 0.0, 0
    opens: list[dict[str, Any]] = []
    last_pnl = 0.0
    last_lots = 0
    for row in trades:
        if _is_open_offset(row.get("offset")):
            opens.append(
                {
                    **row,
                    "left": int(row.get("volume") or 0),
                    "_side": position_side_of_trade(row.get("direction"), row.get("offset")),
                }
            )
            continue
        if not _is_close_offset(row.get("offset")):
            continue
        need = int(row.get("volume") or 0)
        price = float(row.get("price") or 0)
        close_side = position_side_of_trade(row.get("direction"), row.get("offset"))
        part_sum = 0.0
        matched = 0
        for held in opens:
            if need <= 0:
                break
            if held.get("symbol") != row.get("symbol") or held.get("_side") != close_side:
                continue
            if int(held.get("left") or 0) <= 0:
                continue
            take = min(int(held["left"]), need)
            diff = price - float(held.get("price") or 0)
            if close_side == "short":
                diff = -diff
            mult = float(held.get("multiplier") or _lookup_multiplier(str(row.get("symbol") or ""), {}))
            part_sum += diff * take * mult
            held["left"] = int(held["left"]) - take
            need -= take
            matched += take
        last_pnl = part_sum
        last_lots = matched
    return last_pnl, last_lots


def _kind_name(kind: Any) -> str:
    """界面上只出现这五种中文。认不出的旧记号也原样带上，避免把钱藏起来。"""
    return _KIND_NAME.get(str(kind), str(kind or "未标明"))


def _signed(value: Any) -> str:
    """变动金额带上正负号，一眼能看出余额是加还是减。"""
    number = round(float(value or 0), 2)
    text = _money(abs(number)) if number < 0 else _money(number)
    if number > 0:
        return f"+{text}"
    if number < 0:
        return f"-{text}"
    return "0"


def _lookup_multiplier(symbol: str, multipliers: dict[str, float]) -> float:
    """旧记录没写乘数时，用品种字母去配置表里找。找不到按 10。"""
    letters = "".join(ch for ch in str(symbol) if ch.isalpha()).lower()
    if letters in multipliers:
        return float(multipliers[letters])
    return DEFAULT_MULTIPLIER


def _trade_key(symbol: Any, offset: Any, direction: Any, bar_id: Any) -> str:
    """有 K 线编号才用来去重。没有编号的单笔不去重，避免误伤两笔真成交。"""
    text = str(bar_id or "").strip()
    if not text:
        return ""
    return f"{symbol}|{offset}|{direction}|{text}"


def _money(value: Any) -> str:
    """金额最多两位小数。整数不带 .00，方便和配置里的权益对照。"""
    number = round(float(value or 0), 2)
    if number == int(number):
        return str(int(number))
    return f"{number:.2f}"


def _now() -> str:
    """本地时间，精确到秒，和日志里的下单时间同一套格式。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
