"""
复盘报告的大模型解读。

功能：用户点一下之后，把已经生成的复盘交给大模型服务，拿回一段中文解读。
原理：复盘只负责整理报告、隐去不该出门的内容、附上模型意见。
      选哪家模型、怎么联网，交给 src/llm。提示词在 src/llm/skills/review.py。
      模型只看报告里的事实，不改策略、不下单、不改配置。
      调用失败时，原来的复盘原文保持不动。
"""

from __future__ import annotations

import re
from typing import Any

from src.llm.errors import LlmError
from src.llm.keys import has_provider_key, load_provider_key, save_provider_key
from src.llm.service import run_skill
from src.llm.settings import settings_from_cfg
from src.llm.skills import review as review_skill

# 解读单独成段，方便再次点击时整段替换，也方便从发给模型的正文里拿掉。
COMMENT_START = "======== 大模型解读（模型意见，不是下单指令）========"
COMMENT_END = "======== 解读结束 ========"
# 报告太长时只送开头和结尾，避免一次请求过大。中间用一句话标明省略。
_MAX_CHARS = 24000
_HEAD_CHARS = 18000
_TAIL_CHARS = 5000

# 这些词后面如果跟着一串数字或口令，发出去之前换成「已隐去」。
_SECRET_LINE = re.compile(
    r"(密码|口令|密钥|password|passwd|api[_-]?key|secret|token)\s*[:：=]?\s*\S+",
    re.IGNORECASE,
)
_ACCOUNT_LINE = re.compile(
    r"(资金账号|资金号|交易账号|账号|账户)\s*[:：=]?\s*[A-Za-z0-9_-]{4,}",
)
_SK_TOKEN = re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}\b")


class ReviewLlmError(LlmError):
    """解读失败。界面把这句话给人看，原来的复盘不动。"""


def strip_comment(report: str) -> str:
    """去掉上次附上的模型解读，只留程序自己写的复盘。"""
    text = str(report or "")
    start = text.find(COMMENT_START)
    if start < 0:
        return text.rstrip()
    return text[:start].rstrip()


def redact_for_model(report: str) -> str:
    """
    发给模型之前去掉不该出门的内容。

    账号、密码、密钥整段换成「已隐去」。价格数字不在这些词后面，不会被误删。
    """
    text = strip_comment(report)
    text = _SECRET_LINE.sub(lambda m: m.group(1) + "：已隐去", text)
    text = _ACCOUNT_LINE.sub(lambda m: m.group(1) + "：已隐去", text)
    text = _SK_TOKEN.sub("已隐去", text)
    if len(text) <= _MAX_CHARS:
        return text
    # 太长就留开头的成绩单和结尾的对照，中间标明省略了多少字。
    omitted = len(text) - _HEAD_CHARS - _TAIL_CHARS
    return (
        text[:_HEAD_CHARS]
        + f"\n\n……中间省略 {omitted} 字，模型只看到开头和结尾……\n\n"
        + text[-_TAIL_CHARS:]
    )


def attach_comment(report: str, comment: str) -> str:
    """把模型解读附在复盘后面。再点一次会换掉旧解读，原文不动。"""
    body = strip_comment(report)
    opinion = str(comment or "").strip()
    if not opinion:
        raise ReviewLlmError("模型没有返回文字。原来的复盘还在。")
    return f"{body}\n\n{COMMENT_START}\n{opinion}\n{COMMENT_END}\n"


def current_provider_label(cfg: dict[str, Any] | None) -> str:
    """当前配置选中的服务商名字。配置坏了时退回 DeepSeek，避免页面打不开。"""
    try:
        return settings_from_cfg(cfg).provider.label
    except LlmError:
        return "DeepSeek"


def has_saved_key(
    cfg: dict[str, Any] | None = None,
    *,
    store: Any = None,
    legacy: dict[str, Any] | None = None,
) -> bool:
    """当前选中的服务商是否已经有密钥。只回答有或没有。"""
    settings = settings_from_cfg(cfg)
    return has_provider_key(settings.provider, store=store, legacy=legacy)


def save_api_key(
    value: str,
    cfg: dict[str, Any] | None = None,
    *,
    store: Any = None,
) -> None:
    """把密钥存到当前选中的服务商名下。"""
    settings = settings_from_cfg(cfg)
    save_provider_key(settings.provider, value, store=store)


def interpret_review(
    report: str,
    *,
    cfg: dict[str, Any] | None = None,
    api_key: str | None = None,
    opener: Any = None,
    store: Any = None,
    legacy: dict[str, Any] | None = None,
) -> str:
    """
    解读一篇复盘，返回「原文 + 模型意见」。

    先去掉账号密码，再交给大模型服务。用的是复盘自己的提示词。
    失败抛 ReviewLlmError，调用方应继续显示原文。
    """
    digest = redact_for_model(report)
    if not digest.strip():
        raise ReviewLlmError("还没有复盘正文。请先点「生成复盘」。")
    try:
        comment = run_skill(
            review_skill.SKILL_ID,
            review_skill.user_prompt(digest),
            cfg=cfg,
            api_key=api_key,
            opener=opener,
            store=store,
            legacy=legacy,
        )
    except LlmError as exc:
        raise ReviewLlmError(str(exc)) from exc
    return attach_comment(report, comment)


def load_api_key(
    cfg: dict[str, Any] | None = None,
    *,
    store: Any = None,
    legacy: dict[str, Any] | None = None,
) -> str:
    """读取当前服务商的密钥。调用方不要把返回值写进日志。"""
    settings = settings_from_cfg(cfg)
    return load_provider_key(settings.provider, store=store, legacy=legacy)
