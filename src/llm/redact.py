"""
发给大模型之前隐去不该出门的内容。

功能：账号、密码、密钥换成「已隐去」。
原理：只认这些词后面跟着的那一串。价格数字不在这些词后面，不会被误删。
      这里不读复盘正文，也不调用模型，避免大模型服务反过来依赖复盘模块。
"""

from __future__ import annotations

import re

# 这些词后面如果跟着一串数字或口令，发出去之前换成「已隐去」。
_SECRET_LINE = re.compile(
    r"(密码|口令|密钥|password|passwd|api[_-]?key|secret|token)\s*[:：=]?\s*\S+",
    re.IGNORECASE,
)
_ACCOUNT_LINE = re.compile(
    r"(资金账号|资金号|交易账号|账号|账户)\s*[:：=]?\s*[A-Za-z0-9_-]{4,}",
)
_SK_TOKEN = re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}\b")


def redact_secrets(text: str) -> str:
    """
    只隐去账号、密码和密钥，不截断正文。

    追问摘要、价格行、上一句意见和用户问题都走这里。
    """
    cleaned = str(text or "")
    cleaned = _SECRET_LINE.sub(lambda m: m.group(1) + "：已隐去", cleaned)
    cleaned = _ACCOUNT_LINE.sub(lambda m: m.group(1) + "：已隐去", cleaned)
    return _SK_TOKEN.sub("已隐去", cleaned)
