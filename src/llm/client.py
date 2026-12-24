"""
大模型对话请求。

功能：按当前服务商发一次对话，拿回模型写的文字。
原理：各家都走相近的对话接口。这里只负责联网和读回文字，
      不决定问什么。问什么由各业务模块自己的提示词决定。
      请求头里有密钥，所以这里不把请求内容写进日志。
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Any

from loguru import logger

from src.llm.errors import LlmError
from src.llm.settings import LlmSettings

_TIMEOUT_SEC = 90
_SK_TOKEN = re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}\b")


def _friendly_http_error(label: str, status: int, body: str) -> str:
    """把接口错误收成一句人话。正文里如果碰巧带回密钥样式，先隐去。"""
    snippet = _SK_TOKEN.sub("已隐去", str(body or ""))[:180].replace("\n", " ")
    if status in {401, 403}:
        return f"{label} 不接受这把密钥。请到复盘页重新保存，或到服务商网站核对密钥是否有效。"
    if status == 402:
        return f"{label} 账户余额不够，这次没有完成。原来的内容还在。"
    if status == 429:
        return f"{label} 这会儿请求太多，请稍后再试。原来的内容还在。"
    if status >= 500:
        return f"{label} 服务暂时不可用，请稍后再试。原来的内容还在。"
    if snippet:
        return f"{label} 返回错误 {status}：{snippet}"
    return f"{label} 返回错误 {status}。原来的内容还在。"


def build_payload(
    settings: LlmSettings,
    messages: list[dict[str, str]],
    *,
    max_tokens: int = 1800,
) -> dict[str, Any]:
    """
    组装请求正文。

    只带各家都认识的字段。DeepSeek 额外关掉思考。Kimi 不传 temperature。
    max_tokens 由各模块的提示词决定：一句话解读留 1800，代码级审查要写满七八段，
    按模块自己的上限给，不然会被截在半句话。
    """
    payload: dict[str, Any] = {
        "model": settings.model,
        "stream": False,
        "max_tokens": int(max_tokens),
        "messages": messages,
    }
    if settings.provider.send_temperature:
        payload["temperature"] = 0.2
    if settings.provider.disable_thinking:
        payload["thinking"] = {"type": "disabled"}
    return payload


def chat(
    settings: LlmSettings,
    messages: list[dict[str, str]],
    *,
    api_key: str,
    opener: Any = None,
    max_tokens: int = 1800,
    timeout_sec: float = _TIMEOUT_SEC,
) -> str:
    """
    发一次对话，返回模型文字。

    opener 只给测试注入。正式运行走系统网络请求。
    """
    key = str(api_key or "").strip()
    label = settings.provider.label
    if not key:
        raise LlmError(f"还没有 {label} 的密钥。请在复盘页粘贴后点「保存接入设置」。原来的内容还在。")
    if not messages:
        raise LlmError("没有要发给模型的内容。")

    payload = build_payload(settings, messages, max_tokens=max_tokens)
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        settings.url,
        data=raw,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        },
    )
    open_url = opener or urllib.request.urlopen
    logger.info("开始调用大模型，服务商 {}，模型 {}", label, settings.model)
    try:
        with open_url(request, timeout=float(timeout_sec)) as response:
            body = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - 读不出错误正文也要给人一句原因
            detail = ""
        raise LlmError(_friendly_http_error(label, int(exc.code), detail)) from exc
    except urllib.error.URLError as exc:
        raise LlmError(f"连不上 {label}。请检查网络后再试。原来的内容还在。") from exc
    except TimeoutError as exc:
        raise LlmError(f"等 {label} 太久了，请稍后再试。原来的内容还在。") from exc

    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise LlmError(f"{label} 返回的内容读不懂。原来的内容还在。") from exc
    choices = data.get("choices") if isinstance(data, dict) else None
    message: dict[str, Any] = {}
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        raw_message = choices[0].get("message") or {}
        if isinstance(raw_message, dict):
            message = raw_message
    content = str(message.get("content") or "").strip()
    if not content:
        raise LlmError("模型没有返回文字。原来的内容还在。")
    logger.info("大模型已返回，服务商 {}", label)
    return content
