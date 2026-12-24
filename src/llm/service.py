"""
大模型分析服务。

功能：业务模块把「我是谁」和「要看的文字」交过来，这里按配置选服务商并取回回答。
原理：服务本身不写复盘规则，也不写交易规则。
      提示词来自调用方自己的模块。配置决定用哪家模型。
      复盘打开后，复盘追问和策略优化建议也可以调用。没登记的模块仍会被拦住。
"""

from __future__ import annotations

from typing import Any

from src.llm.client import chat
from src.llm.errors import LlmError
from src.llm.keys import load_provider_key
from src.llm.settings import settings_from_cfg, skill_enabled
from src.llm.skills import get_skill
from src.llm.redact import redact_secrets


def run_skill(
    skill_id: str,
    user_text: str,
    *,
    cfg: dict[str, Any] | None = None,
    api_key: str | None = None,
    opener: Any = None,
    store: Any = None,
    legacy: dict[str, Any] | None = None,
) -> str:
    """
    让当前配置的大模型执行某个模块的提示词。

    skill_id 必须已经登记，并且出现在配置的允许名单里。
    失败抛 LlmError。调用方应保留原来的业务结果。
    回答长度按模块自己的上限走（代码级审查比一句话解读要长）。
    """
    skill = get_skill(skill_id)
    settings = settings_from_cfg(cfg)
    if not skill_enabled(settings, skill.skill_id):
        raise LlmError(f"「{skill.title}」现在还没开放调用大模型。")
    text = redact_secrets(str(user_text or "").strip())
    if not text:
        raise LlmError("没有要发给模型的内容。")
    key = str(api_key).strip() if api_key is not None else load_provider_key(
        settings.provider,
        store=store,
        legacy=legacy,
    )
    messages = [
        {"role": "system", "content": skill.system_prompt},
        {"role": "user", "content": text},
    ]
    return chat(
        settings,
        messages,
        api_key=key,
        opener=opener,
        max_tokens=skill.max_tokens,
        timeout_sec=skill.timeout_sec,
    )
