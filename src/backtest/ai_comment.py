"""
历史回测 AI 分析的调用层。

功能：把 ai_digest 整理出的摘要交给大模型，拿回解读；并保存针对这份回测的追问。
原理：服务商、密钥、脱敏、超长裁剪全部走 src/llm，不重复实现。
      分析结果单独成段，方便再次点击时整段替换，也方便从发给模型的正文里拿掉。
      失败时抛 LlmError，页面继续显示原来的摘要。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger

from src.backtest.ai_digest import session_key_for
from src.llm.errors import LlmError
from src.llm.redact import redact_secrets
from src.llm.service import run_skill
from src.llm.skills import backtest_analysis, backtest_followup

COMMENT_START = "======== 大模型分析（模型意见，不是下单指令）========"
COMMENT_END = "======== 分析结束 ========"

# 摘要本身已经控在 20000 字内，这里再兜一层，避免把整份归档塞进请求。
_MAX_CHARS = 24000


def strip_comment(text: str) -> str:
    """去掉上次的分析段，只留程序算出的摘要。"""
    body = str(text or "")
    start = body.find(COMMENT_START)
    if start < 0:
        return body.rstrip()
    return body[:start].rstrip()


def redact_for_model(digest: str) -> str:
    """发给模型前去掉账号密钥；超长时保留开头。"""
    text = redact_secrets(strip_comment(digest))
    if len(text) <= _MAX_CHARS:
        return text
    return text[:_MAX_CHARS] + "\n\n……摘要过长，后面省略……"


def attach_comment(digest: str, comment: str) -> str:
    """把分析附在摘要后面。再点一次换掉旧分析，摘要不动。"""
    body = strip_comment(digest)
    opinion = str(comment or "").strip()
    if not opinion:
        raise LlmError("模型没有返回文字。原来的摘要还在。")
    return f"{body}\n\n{COMMENT_START}\n{opinion}\n{COMMENT_END}\n"


def interpret_backtest(
    digest: str,
    *,
    cfg: dict[str, Any] | None = None,
    api_key: str | None = None,
    opener: Any = None,
) -> str:
    """分析一份回测摘要，返回「摘要 + 分析」。失败抛 LlmError。"""
    body = redact_for_model(digest)
    if not body.strip():
        raise LlmError("还没有回测摘要。请先选一份回测归档。")
    comment = run_skill(
        backtest_analysis.SKILL_ID,
        backtest_analysis.user_prompt(body),
        cfg=cfg,
        api_key=api_key,
        opener=opener,
    )
    return attach_comment(digest, comment)


# ---------- 追问：一份回测一份会话 ----------


def _session_path(root: Path | str, experiment_id: str) -> Path:
    key = session_key_for(experiment_id)
    return Path(root) / "data" / "backtest_ai" / f"{key}.json"


def load_session(root: Path | str, experiment_id: str) -> dict[str, Any]:
    path = _session_path(root, experiment_id)
    if not path.exists():
        return {"experiment_id": str(experiment_id or ""), "turns": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("读取回测追问会话失败 {}: {}", path, exc)
        return {"experiment_id": str(experiment_id or ""), "turns": []}
    return data if isinstance(data, dict) else {"experiment_id": str(experiment_id or ""), "turns": []}


def save_session(root: Path | str, experiment_id: str, session: dict[str, Any]) -> None:
    path = _session_path(root, experiment_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        session["updated_at"] = datetime.now().isoformat(timespec="seconds")
        path.write_text(json.dumps(session, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        logger.warning("写入回测追问会话失败 {}: {}", path, exc)


def format_transcript(session: dict[str, Any]) -> str:
    """把追问记录排成给人看的文字。"""
    turns = session.get("turns") or []
    if not turns:
        return ""
    lines: list[str] = []
    for turn in turns:
        if not isinstance(turn, dict):
            continue
        role = "你" if turn.get("role") == "user" else "模型"
        lines.append(f"\n{role}：{str(turn.get('content') or '').strip()}")
    return "\n".join(lines).strip()


def ask_backtest(
    *,
    root: Path | str,
    digest: str,
    experiment_id: str,
    symbol: str,
    strategy: str,
    timeframe: str,
    question: str,
    cfg: dict[str, Any] | None = None,
    api_key: str | None = None,
    opener: Any = None,
) -> tuple[str, dict[str, Any]]:
    """对着这份回测追问一句，并记进会话。返回（回答，更新后的会话）。"""
    text = str(question or "").strip()
    if not text:
        raise LlmError("请先写下要追问的话。")
    body = strip_comment(digest)
    if not body.strip():
        raise LlmError("还没有回测摘要。请先选一份回测归档。")

    session = load_session(root, experiment_id)
    session.update(
        {
            "experiment_id": str(experiment_id or ""),
            "symbol": symbol,
            "strategy": strategy,
            "timeframe": timeframe,
        }
    )
    turns = list(session.get("turns") or [])
    history = format_transcript(session)

    user_text = backtest_followup.user_prompt(body, text)
    if history:
        user_text += f"\n\n【之前已经聊过】\n{history}"
    answer = run_skill(
        backtest_followup.SKILL_ID,
        user_text,
        cfg=cfg,
        api_key=api_key,
        opener=opener,
    )
    turns.append({"role": "user", "content": text})
    turns.append({"role": "assistant", "content": answer.strip()})
    session["turns"] = turns
    save_session(root, experiment_id, session)
    logger.info("回测追问已记录，会话 {}", session_key_for(experiment_id))
    return answer.strip(), session
