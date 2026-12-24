"""
各业务模块的大模型提示词登记处。

功能：按模块名字找到它自己的提示词。
原理：大模型服务只负责把文字送出去、把回答拿回来。
      问什么、不许说什么，由各模块自己的提示词决定。
      现在登记了复盘解读、复盘追问和策略优化建议。以后别的模块要接入时，在这里加一份自己的提示词。
"""

from __future__ import annotations

from dataclasses import dataclass

from src.llm.errors import LlmError
from src.llm.skills import (
    backtest_analysis,
    backtest_followup,
    optimize_guide,
    review,
    review_followup,
    strategy_code_review,
)


@dataclass(frozen=True)
class Skill:
    """一个业务模块调用大模型时用的提示词。"""

    skill_id: str
    title: str
    system_prompt: str
    # 这一次回答最多写多少 token。代码级审查要写满七段，默认的 1800 不够。
    max_tokens: int = 1800
    # 等多久算超时。读大段代码再写长回答，比一句话解读慢得多。
    timeout_sec: int = 90


_SKILLS: dict[str, Skill] = {
    review.SKILL_ID: Skill(
        skill_id=review.SKILL_ID,
        title=review.TITLE,
        system_prompt=review.SYSTEM_PROMPT,
    ),
    review_followup.SKILL_ID: Skill(
        skill_id=review_followup.SKILL_ID,
        title=review_followup.TITLE,
        system_prompt=review_followup.SYSTEM_PROMPT,
    ),
    optimize_guide.SKILL_ID: Skill(
        skill_id=optimize_guide.SKILL_ID,
        title=optimize_guide.TITLE,
        system_prompt=optimize_guide.SYSTEM_PROMPT,
    ),
    backtest_analysis.SKILL_ID: Skill(
        skill_id=backtest_analysis.SKILL_ID,
        title=backtest_analysis.TITLE,
        system_prompt=backtest_analysis.SYSTEM_PROMPT,
    ),
    backtest_followup.SKILL_ID: Skill(
        skill_id=backtest_followup.SKILL_ID,
        title=backtest_followup.TITLE,
        system_prompt=backtest_followup.SYSTEM_PROMPT,
    ),
    strategy_code_review.SKILL_ID: Skill(
        skill_id=strategy_code_review.SKILL_ID,
        title=strategy_code_review.TITLE,
        system_prompt=strategy_code_review.SYSTEM_PROMPT,
        max_tokens=strategy_code_review.MAX_TOKENS,
        timeout_sec=strategy_code_review.TIMEOUT_SEC,
    ),
}


def get_skill(skill_id: str) -> Skill:
    """取出某个模块的提示词。没登记的模块不能调用。"""
    key = str(skill_id or "").strip()
    skill = _SKILLS.get(key)
    if skill is None:
        raise LlmError(f"还没有给「{skill_id}」准备大模型提示词，所以不能调用。")
    return skill


def registered_skills() -> tuple[str, ...]:
    """已经准备好提示词的模块名字。"""
    return tuple(_SKILLS)
