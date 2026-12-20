"""大模型调用失败。界面把这句话给人看，原来的业务结果不动。"""

from __future__ import annotations


class LlmError(RuntimeError):
    """调用大模型失败。消息是给人看的中文，不含密钥。"""
