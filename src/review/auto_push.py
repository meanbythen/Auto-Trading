"""
收盘后自动复盘并推送。

功能：窗口或常驻开着时，日盘收完后给每条已启用的策略腿生成当天复盘，
      再把摘要发到已经配好的飞书等通知通道。
原理：期货交易日的夜盘在前一天晚上已经走完，所以日盘收盘后，这一天的
      「前夜盘+日盘」就齐了。有夜盘的品种也不用等到夜里。
      同一天、同一合约、同一周期只推一次。推送失败会在下一分钟再试。
      已经有的复盘文件直接拿来推，不覆盖你手动生成或解读过的全文。
      不调用大模型，不改策略，也不下单。默认关闭，旧配置行为不变。
"""

from __future__ import annotations

import json
import threading
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from loguru import logger

from src.review.archive import review_stem, reviews_dir
from src.review.llm_comment import redact_for_model
from src.review.session import SCOPE_BOTH
from src.strategy.leg_config import cfg_for_leg, live_legs
from src.utils.holidays import calendar_from_config
from src.utils.session_clock import bounds_for_symbol
from src.utils.trading_day import is_trading_day

# 日盘收完后再等一会儿，让最后一根 K 线和成交记录落稳。
_DEFAULT_GRACE_MINUTES = 15
# 飞书一条文字不宜太长，摘要只留手机上能看完的部分。
_DIGEST_LIMIT = 2800
_RUN_LOCK = threading.Lock()
_STATE_NAME = "auto_push.json"


def settings_from_cfg(cfg: dict[str, Any] | None) -> dict[str, Any]:
    """读复盘自动推送开关。没写这一节就当关闭。"""
    box = (cfg or {}).get("review") or {}
    if not isinstance(box, dict):
        box = {}
    try:
        grace = int(box.get("auto_push_grace_minutes", _DEFAULT_GRACE_MINUTES))
    except (TypeError, ValueError):
        grace = _DEFAULT_GRACE_MINUTES
    return {
        "enabled": bool(box.get("auto_push", False)),
        "grace_minutes": max(grace, 0),
    }


def state_path(root: Path | str) -> Path:
    """记下哪些腿已经推过，避免同一天重复发。"""
    return reviews_dir(root) / _STATE_NAME


def job_key(trade_date: date, symbol: str, timeframe: str) -> str:
    """一条腿在某一天的推送记号。"""
    return f"{trade_date.isoformat()}|{str(symbol).strip()}|{str(timeframe).strip()}"


def latest_closed_day(
    now: datetime,
    *,
    day_close: time,
    grace_minutes: int,
    calendar: Any = None,
) -> date | None:
    """
    现在可以复盘的最近一个交易日。

    当天是交易日、并且已经过了日盘收盘加等待时间，就用当天。
    否则往回找上一个交易日。周末和休市日不会单独出一份。
    """
    close_at = datetime.combine(now.date(), day_close) + timedelta(minutes=max(grace_minutes, 0))
    if is_trading_day(now.date(), calendar=calendar) and now >= close_at:
        return now.date()
    day = now.date() - timedelta(days=1)
    # 最多回看两周，避免日历坏了时死循环。
    for _ in range(14):
        if is_trading_day(day, calendar=calendar):
            return day
        day -= timedelta(days=1)
    return None


def due_jobs(cfg: dict[str, Any], *, now: datetime | None = None, root: Path | str | None = None) -> list[dict[str, Any]]:
    """列出此刻该复盘、还没推成功的腿。开关关着时返回空。"""
    settings = settings_from_cfg(cfg)
    if not settings["enabled"]:
        return []
    stamp = now or datetime.now()
    root_path = Path(root or (cfg or {}).get("_project_root") or ".")
    calendar = calendar_from_config(cfg, root_path)
    done = _load_state(root_path)
    jobs: list[dict[str, Any]] = []
    for leg in live_legs(cfg):
        symbol = str(leg.get("symbol") or "").strip()
        if not symbol:
            continue
        bounds = bounds_for_symbol(cfg, symbol)
        day_close = bounds.get("day_close") or time(15, 0)
        trade_day = latest_closed_day(
            stamp,
            day_close=day_close,
            grace_minutes=int(settings["grace_minutes"]),
            calendar=calendar,
        )
        if trade_day is None:
            continue
        timeframe = str(leg.get("timeframe") or "").strip()
        key = job_key(trade_day, symbol, timeframe)
        if done.get(key, {}).get("pushed"):
            continue
        jobs.append(
            {
                "key": key,
                "symbol": symbol,
                "engine": str(leg.get("engine") or "").strip(),
                "timeframe": timeframe,
                "trade_date": trade_day,
                "leg": leg,
            }
        )
    return jobs


def build_digest(
    *,
    symbol: str,
    trade_date: date,
    engine: str,
    timeframe: str,
    report: str,
    summary: dict[str, Any] | None,
    archive_name: str,
) -> str:
    """把成绩单和综合结论收成一条能发到手机上的摘要。"""
    lines = [
        f"收盘复盘 {symbol}  {trade_date.isoformat()}",
        f"策略 {engine or '未写'}    信号周期 {timeframe or '未写'}",
        "这是盘后回顾，不是下单指令。",
    ]
    box = summary or {}
    if box:
        lines.append(
            "成绩单："
            f"有效性 {box.get('effectiveness', '—')}，"
            f"稳定性 {box.get('stability', '—')}，"
            f"可信度 {box.get('credibility', '—')}。"
        )
        summary_text = str(box.get("summary") or "").strip()
        if summary_text:
            lines.append(summary_text)
        opens = box.get("opens")
        if opens is not None:
            lines.append(f"策略对照开仓 {opens} 次。")
    excerpt = _excerpt(redact_for_model(report))
    if excerpt:
        lines.append("")
        lines.append(excerpt)
    lines.append("")
    lines.append(f"全文在 data/reviews/{archive_name}")
    text = redact_for_model("\n".join(lines))
    if len(text) > _DIGEST_LIMIT:
        text = text[: _DIGEST_LIMIT - 12].rstrip() + "\n……后面省略"
    return text


def run_due(
    cfg: dict[str, Any],
    *,
    root: Path | str,
    now: datetime | None = None,
    build=None,
    send=None,
) -> list[str]:
    """
    做完此刻到期的复盘并推送。返回已经推成功的记号。

    build / send 只给测试替换，正式运行走真正的复盘和通知通道。
    """
    from src.utils.view_only import enabled as view_only

    if view_only():
        return []
    if not _RUN_LOCK.acquire(blocking=False):
        return []
    try:
        return _run_due_locked(cfg, root=Path(root), now=now, build=build, send=send)
    finally:
        _RUN_LOCK.release()


def start_background(cfg: dict[str, Any], root: Path | str) -> None:
    """丢到后台线程去做。调用方马上返回，交易扫描和界面都不等复盘。"""
    if not settings_from_cfg(cfg)["enabled"]:
        return

    def _work() -> None:
        try:
            run_due(cfg, root=root)
        except Exception:  # noqa: BLE001 - 自动复盘失败不能带倒主程序
            logger.exception("收盘后自动复盘失败")

    threading.Thread(target=_work, name="review-auto-push", daemon=True).start()


def _run_due_locked(
    cfg: dict[str, Any],
    *,
    root: Path,
    now: datetime | None,
    build,
    send,
) -> list[str]:
    """已经拿到锁之后，逐条腿生成或读取复盘，再推送。"""
    jobs = due_jobs(cfg, now=now, root=root)
    if not jobs:
        return []
    builder = build or _build_one
    sender = send or _send_one
    pushed: list[str] = []
    state = _load_state(root)
    for job in jobs:
        key = str(job["key"])
        try:
            report, summary, archive_name = _report_for_job(cfg, root, job, builder)
            digest = build_digest(
                symbol=str(job["symbol"]),
                trade_date=job["trade_date"],
                engine=str(job["engine"]),
                timeframe=str(job["timeframe"]),
                report=report,
                summary=summary,
                archive_name=archive_name,
            )
            ok = bool(sender(digest, cfg))
        except Exception as exc:  # noqa: BLE001 - 一条腿失败，其它腿继续
            logger.warning("自动复盘 {} 失败: {}", key, exc)
            state[key] = {"pushed": False, "error": str(exc)[:200]}
            _save_state(root, state)
            continue
        if ok:
            state[key] = {"pushed": True, "at": datetime.now().isoformat(timespec="seconds")}
            pushed.append(key)
            logger.info("收盘复盘已推送 {}", key)
        else:
            state[key] = {"pushed": False, "error": "通知通道没有发出去"}
            logger.warning("收盘复盘已生成，但通知通道没有发出去：{}", key)
        _save_state(root, state)
    return pushed


def _report_for_job(cfg: dict[str, Any], root: Path, job: dict[str, Any], builder) -> tuple[str, dict[str, Any], str]:
    """已有归档就直接读；没有才重新生成。不覆盖手动解读过的全文。"""
    trade_day: date = job["trade_date"]
    symbol = str(job["symbol"])
    timeframe = str(job["timeframe"])
    stem = review_stem(trade_day, symbol, timeframe)
    txt = reviews_dir(root) / f"{stem}.txt"
    js = reviews_dir(root) / f"{stem}.json"
    if txt.exists():
        report = txt.read_text(encoding="utf-8")
        summary = _read_json(js)
        return report, summary, txt.name
    report = str(builder(cfg, root, job) or "")
    if not report.strip():
        raise RuntimeError("复盘没有写出正文")
    summary = _read_json(js)
    return report, summary, f"{stem}.txt"


def _build_one(cfg: dict[str, Any], root: Path, job: dict[str, Any]) -> str:
    """按这条策略腿的合约、策略和周期生成复盘。"""
    from src.review.service import build_review

    leg_cfg = cfg_for_leg(cfg, job["leg"])
    return build_review(
        leg_cfg,
        symbol=str(job["symbol"]),
        trade_date=job["trade_date"],
        scope=SCOPE_BOTH,
        engine=str(job["engine"]) or None,
        root=root,
        fetch_remote=True,
        save=True,
    )


def _send_one(text: str, cfg: dict[str, Any]) -> bool:
    """发到配置里已经打开的通知通道。"""
    from src.ops.notify import send_text

    return send_text(text, cfg)


def _excerpt(report: str) -> str:
    """从全文里抽出综合结论，以及写了开仓或拦截的几句。"""
    text = str(report or "")
    picked: list[str] = []
    marker = "十四、综合"
    pos = text.find(marker)
    if pos >= 0:
        chunk = text[pos:].strip().splitlines()
        picked.extend(line.strip() for line in chunk[:8] if line.strip())
    for line in text.splitlines():
        raw = line.strip()
        if not raw or raw in picked:
            continue
        if any(word in raw for word in ("没开仓", "未开仓", "拦截", "没有开仓")):
            picked.append(raw)
        if len(picked) >= 12:
            break
    return "\n".join(picked[:12])


def _load_state(root: Path) -> dict[str, Any]:
    path = state_path(root)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_state(root: Path, state: dict[str, Any]) -> None:
    folder = reviews_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    state_path(root).write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}
