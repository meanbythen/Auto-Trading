"""
读取大模型配置。

功能：从 config.yaml 的 llm 小节读出当前服务商、模型和地址。
原理：这一节只放不保密的选择。密钥另存在本机密钥库。
      旧配置没有这一节时，默认仍用 DeepSeek，原来的用法不变。
      复盘打开时，复盘追问和策略优化建议也可以手动调用。模型仍然不改配置、不下单。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from src.llm.errors import LlmError
from src.llm.providers import DEFAULT_PROVIDER, Provider, chat_url, get_provider

# 当前允许调用大模型的模块。复盘是唯一打开的入口，方便先调试。
DEFAULT_ENABLED_SKILLS = ("review",)


@dataclass(frozen=True)
class LlmSettings:
    """一次调用要用的服务商、模型和地址。不含密钥。"""

    provider: Provider
    model: str
    base_url: str
    enabled_skills: tuple[str, ...]

    @property
    def url(self) -> str:
        return chat_url(self.base_url)


def settings_from_cfg(cfg: dict[str, Any] | None) -> LlmSettings:
    """
    从配置字典读出大模型设置。

    缺项用服务商默认值。第三方中转没填地址或模型时直接报错。
    """
    box = {}
    if isinstance(cfg, dict) and isinstance(cfg.get("llm"), dict):
        box = cfg.get("llm") or {}
    try:
        provider = get_provider(str(box.get("provider") or DEFAULT_PROVIDER))
    except ValueError as exc:
        raise LlmError(str(exc)) from exc

    model = str(box.get("model") or "").strip() or provider.default_model
    base_url = str(box.get("base_url") or "").strip() or provider.base_url
    if provider.base_url_required and not base_url:
        raise LlmError("第三方中转要先填写接口地址，再保存接入设置。")
    if not model:
        raise LlmError("请填写模型名，再保存接入设置。")
    if not base_url:
        raise LlmError("请填写接口地址，再保存接入设置。")

    raw_skills = box.get("enabled_skills")
    if isinstance(raw_skills, list) and raw_skills:
        skills = tuple(str(item).strip() for item in raw_skills if str(item).strip())
    else:
        skills = DEFAULT_ENABLED_SKILLS
    return LlmSettings(provider=provider, model=model, base_url=base_url, enabled_skills=skills)


def skill_enabled(settings: LlmSettings, skill_id: str) -> bool:
    """这个业务模块现在能不能调用大模型。复盘追问、优化建议、回测分析跟着复盘一起开放。"""
    key = str(skill_id or "").strip()
    allowed = set(settings.enabled_skills)
    if "review" in allowed:
        # 同一把密钥、同一家服务商。都要人点一下才调用，不会在搜索或回测过程中自动跑。
        allowed.add("review_followup")
        allowed.add("optimize_guide")
        allowed.add("backtest_analysis")
        allowed.add("backtest_followup")
        allowed.add("strategy_code_review")
    return key in allowed
