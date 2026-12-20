"""
复盘追问。

功能：对着已经生成的这一天、这一个合约接着问一句。
原理：每次提问都带上报告事实、结论摘要、策略、周期和会话编号。
      「继续」「再详细说说」沿用当前合约，不换成一次新的分析。
      问到别的合约时停在本地，不把讨论对象改掉。
      来回的问题和回答存在 data/review_chats。模型只解读，不改策略，也不下单。
      行情、新闻和指标只引用报告里已经写明的内容，追问时不再另外去拉。
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

from loguru import logger

from src.llm.errors import LlmError
from src.llm.service import run_skill
from src.llm.skills import review_followup
from src.review.archive import safe_period, safe_symbol
from src.review.llm_comment import COMMENT_START, redact_for_model, redact_secrets, strip_comment

_SYMBOL_RE = re.compile(r"(?<![A-Za-z])([A-Za-z]{1,3}\d{3,4})(?!\d)")
_CONTINUE_RE = re.compile(r"继续|再详细|详细说说|展开说说|接着说|上面|刚才")
_MAX_TURNS = 12
_SUMMARY_KEYS = ("成绩单", "综合", "开仓", "拦截", "有效")
_PRICE_KEYS = ("收盘", "价格", "现货", "基差", "成交价")


def session_id_for(trade_date: str, symbol: str, timeframe: str) -> str:
    """同一天、同一合约、同一信号周期共用一个会话编号。"""
    day = str(trade_date or "").strip()
    return f"{day}_{safe_symbol(symbol)}_{safe_period(timeframe) or 'na'}"


def chats_dir(root: Path | str) -> Path:
    return Path(root) / "data" / "review_chats"


def session_path(root: Path | str, session_id: str) -> Path:
    return chats_dir(root) / f"{safe_symbol(session_id)}.json"


def other_symbol(question: str, current: str) -> str:
    """问题里如果点了别的合约，返回那个代码；没有就返回空串。"""
    current_key = str(current or "").lower()
    for match in _SYMBOL_RE.findall(str(question or "")):
        if match.lower() != current_key:
            return match
    return ""


def is_continuation(question: str) -> bool:
    """「继续」「再详细说说」这类话是在接着问，不是新开一份分析。"""
    return bool(_CONTINUE_RE.search(str(question or "")))


def classify_question(question: str, symbol: str) -> str:
    """
    判断这句话怎么处理。

    followup：沿用当前合约。
    new：点名了别的合约，不能在这个会话里改讨论对象。
    """
    if other_symbol(question, symbol):
        return "new"
    return "followup"


def extract_summary(report: str) -> str:
    """从报告里抽出和结论有关的几行，作为追问上下文。"""
    picked: list[str] = []
    for line in strip_comment(report).splitlines():
        text = line.strip()
        if text and any(key in text for key in _SUMMARY_KEYS):
            picked.append(text)
        if len(picked) >= 8:
            break
    if not picked:
        picked = [line.strip() for line in strip_comment(report).splitlines() if line.strip()][:6]
    return "\n".join(picked)[:1200]


def extract_prices(report: str) -> str:
    """从报告里抽出已经写明的价格，追问时不再另查行情。"""
    picked: list[str] = []
    for line in strip_comment(report).splitlines():
        text = line.strip()
        if text and any(key in text for key in _PRICE_KEYS):
            picked.append(text)
        if len(picked) >= 6:
            break
    return "\n".join(picked)[:800]


def previous_opinion(report: str, turns: list[dict[str, str]]) -> str:
    """上一句模型意见。优先用会话里最后一次回答，否则用报告末尾的解读。"""
    for turn in reversed(turns):
        if turn.get("role") == "assistant" and str(turn.get("content") or "").strip():
            return str(turn["content"]).strip()[:1200]
    text = str(report or "")
    start = text.find(COMMENT_START)
    if start < 0:
        return ""
    return text[start:start + 1200].strip()


def build_context(
    *,
    report: str,
    symbol: str,
    trade_date: str,
    strategy: str,
    timeframe: str,
    question: str,
    turns: list[dict[str, str]],
) -> dict[str, str]:
    """打包这一次要记住的讨论对象。策略和周期来自这份复盘，不从问题里另猜。"""
    kind = classify_question(question, symbol)
    return {
        "session_id": session_id_for(trade_date, symbol, timeframe),
        "symbol": symbol,
        "trade_date": trade_date,
        "strategy": strategy or "未记录",
        "timeframe": timeframe or "未记录",
        "kind": kind,
        "summary": extract_summary(report),
        "prices": extract_prices(report),
        "previous_opinion": previous_opinion(report, turns),
    }


def build_user_text(context: dict[str, str], report: str, question: str, turns: list[dict[str, str]]) -> str:
    """把讨论对象、报告事实、上一句意见和这次的问题拼成一条用户消息。"""
    history: list[str] = []
    for turn in turns[-6:]:
        role = "你" if turn.get("role") == "user" else "模型"
        content = str(turn.get("content") or "").strip()
        if content:
            history.append(f"{role}：{content}")
    history_text = "\n".join(history) if history else "（还没有更早的追问）"
    kind_note = (
        "这句话是在接着问，沿用上面的合约、策略和周期，不是一次全新分析。"
        if context.get("kind") == "followup"
        else "这句话点了别的合约。不要改讨论对象。"
    )
    # 报告正文、摘要、价格、上一句意见、历史对话和这次的问题都可能夹带账号。
    # 出门前逐段隐去，不能只洗报告正文。
    digest = redact_for_model(report)
    summary = redact_secrets(context.get("summary") or "报告里没有单独的结论行。")
    prices = redact_secrets(context.get("prices") or "报告里没有单独抽出价格。")
    opinion = redact_secrets(context.get("previous_opinion") or "还没有上一句模型意见。")
    history_text = redact_secrets(history_text)
    asked = redact_secrets(question.strip())
    return (
        f"会话编号：{context['session_id']}\n"
        f"正在讨论：合约 {context['symbol']}，策略 {context['strategy']}，"
        f"信号周期 {context['timeframe']}，日期 {context['trade_date']}\n"
        f"{kind_note}\n\n"
        f"结论摘要：\n{summary}\n\n"
        f"报告里的价格：\n{prices}\n\n"
        f"上一句模型意见：\n{opinion}\n\n"
        f"此前对话：\n{history_text}\n\n"
        f"报告正文：\n{digest}\n\n"
        f"这次的问题：\n{asked}"
    )


def load_session(root: Path | str, session_id: str) -> dict[str, Any]:
    """读出这个复盘的追问记录。没有文件时返回空会话。"""
    path = session_path(root, session_id)
    if not path.exists():
        return {"session_id": session_id, "turns": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.info("追问记录读不出来，按空会话: {}", exc)
        return {"session_id": session_id, "turns": []}
    if not isinstance(data, dict):
        return {"session_id": session_id, "turns": []}
    turns = data.get("turns")
    data["turns"] = [item for item in turns if isinstance(item, dict)] if isinstance(turns, list) else []
    data["session_id"] = session_id
    return data


def save_session(root: Path | str, session: dict[str, Any]) -> None:
    """把追问记录写到本机。只存问题和回答，不存密钥。"""
    path = session_path(root, str(session.get("session_id") or "session"))
    path.parent.mkdir(parents=True, exist_ok=True)
    turns = list(session.get("turns") or [])[-_MAX_TURNS:]
    payload = {
        "session_id": session.get("session_id"),
        "symbol": session.get("symbol"),
        "trade_date": session.get("trade_date"),
        "strategy": session.get("strategy"),
        "timeframe": session.get("timeframe"),
        "turns": turns,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def format_transcript(session: dict[str, Any]) -> str:
    """把会话显示成可读的对话。"""
    turns = session.get("turns") or []
    if not turns:
        return "还没有追问。生成复盘后，可以问「今天为什么没开仓」或「这个拦截合理吗」。"
    lines = [f"会话 {session.get('session_id') or ''}"]
    subject = " ".join(
        part
        for part in (
            str(session.get("symbol") or ""),
            str(session.get("strategy") or ""),
            str(session.get("timeframe") or ""),
        )
        if part
    )
    if subject:
        lines.append(f"正在讨论：{subject}")
    for turn in turns:
        role = "你" if turn.get("role") == "user" else "模型"
        lines.append(f"\n{role}：{str(turn.get('content') or '').strip()}")
    return "\n".join(lines).strip()


def ask_followup(
    *,
    root: Path | str,
    report: str,
    symbol: str,
    trade_date: str,
    strategy: str,
    timeframe: str,
    question: str,
    cfg: dict[str, Any] | None = None,
    api_key: str | None = None,
    opener: Any = None,
) -> tuple[str, dict[str, Any]]:
    """
    追问一句，并记进会话。

    点了别的合约时不调用模型，讨论对象保持不变。
    返回（给人看的回答，更新后的会话）。
    """
    text = str(question or "").strip()
    if not text:
        raise LlmError("请先写下要追问的话。")
    if not str(report or "").strip():
        raise LlmError("还没有复盘正文。请先点「生成复盘」。")

    session_key = session_id_for(trade_date, symbol, timeframe)
    session = load_session(root, session_key)
    session.update(
        {
            "symbol": symbol,
            "trade_date": trade_date,
            "strategy": strategy,
            "timeframe": timeframe,
        }
    )
    turns = list(session.get("turns") or [])
    kind = classify_question(text, symbol)
    if kind == "new":
        other = other_symbol(text, symbol)
        answer = (
            f"这次追问只讨论 {symbol} {trade_date}。"
            f"问题里出现了 {other}，没有改成分析那个合约。"
            "要看别的合约，请先生成那一份复盘。"
        )
        turns.append({"role": "user", "content": text})
        turns.append({"role": "assistant", "content": answer})
        session["turns"] = turns
        save_session(root, session)
        return answer, session

    context = build_context(
        report=report,
        symbol=symbol,
        trade_date=trade_date,
        strategy=strategy,
        timeframe=timeframe,
        question=text,
        turns=turns,
    )
    user_text = build_user_text(context, report, text, turns)
    try:
        answer = run_skill(
            review_followup.SKILL_ID,
            user_text,
            cfg=cfg,
            api_key=api_key,
            opener=opener,
        )
    except LlmError:
        raise
    turns.append({"role": "user", "content": text})
    turns.append({"role": "assistant", "content": answer.strip()})
    session["turns"] = turns
    save_session(root, session)
    logger.info("复盘追问已记录，会话 {}", session_key)
    return answer.strip(), session


def parse_trade_date(raw_day: str) -> str:
    """日期保持 YYYY-MM-DD。不合规则原样返回，交给上层提示。"""
    try:
        return date.fromisoformat(str(raw_day)).isoformat()
    except ValueError:
        return str(raw_day or "")
