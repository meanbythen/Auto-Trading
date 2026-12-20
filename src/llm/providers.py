"""
大模型服务商目录。

功能：记下每家的名字、官方地址、默认模型和密钥存放位置。
原理：这些服务商都提供和 OpenAI 相近的对话接口，所以调用代码只写一份。
      地址和模型可以在配置里改。密钥不写在这里，只写密钥库里的引用名。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Provider:
    """一家大模型服务商。"""

    provider_id: str
    label: str
    base_url: str
    default_model: str
    secret_ref: str
    # DeepSeek 可以关掉思考模式，解读更快。别家不认识这个字段，不能带上。
    disable_thinking: bool = False
    # Kimi K3 的 temperature 固定，乱传会报错，所以这家不传。
    send_temperature: bool = True
    # 第三方中转没有固定地址，必须由用户填写。
    base_url_required: bool = False
    model_hint: str = ""


PROVIDERS: dict[str, Provider] = {
    "deepseek": Provider(
        provider_id="deepseek",
        label="DeepSeek",
        base_url="https://api.deepseek.com",
        default_model="deepseek-flash",
        secret_ref="secret://llm/deepseek",
        disable_thinking=True,
    ),
    "moonshot": Provider(
        provider_id="moonshot",
        label="Kimi / Moonshot",
        base_url="https://api.moonshot.cn/v1",
        default_model="kimi-k3",
        secret_ref="secret://llm/moonshot",
        send_temperature=False,
    ),
    "gemini": Provider(
        provider_id="gemini",
        label="Gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        default_model="gemini-helium",
        secret_ref="secret://llm/gemini",
    ),
    "dashscope": Provider(
        provider_id="dashscope",
        label="通义千问",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_model="qwen3.7-plus",
        secret_ref="secret://llm/dashscope",
        model_hint="若控制台给了业务空间地址，把接口地址改成那个地址。",
    ),
    "volcengine": Provider(
        provider_id="volcengine",
        label="豆包 / 火山方舟",
        base_url="https://ark.cn-beijing.volces.com/api/v3",
        default_model="doubao-seed-2-2-turbo-261215",
        secret_ref="secret://llm/volcengine",
        model_hint="若控制台给的是接入点编号，把模型名改成那个编号。",
    ),
    "openai": Provider(
        provider_id="openai",
        label="第三方中转",
        base_url="",
        default_model="",
        secret_ref="secret://llm/openai",
        base_url_required=True,
        model_hint="填写中转平台给你的模型名和接口地址。",
    ),
}

DEFAULT_PROVIDER = "deepseek"


def get_provider(provider_id: str) -> Provider:
    """按配置里的名字取服务商。不认识就报错，避免悄悄打到别家。"""
    key = str(provider_id or "").strip().lower() or DEFAULT_PROVIDER
    provider = PROVIDERS.get(key)
    if provider is None:
        names = "、".join(item.label for item in PROVIDERS.values())
        raise ValueError(f"不认识的大模型服务商：{provider_id}。现在可以选：{names}。")
    return provider


def chat_url(base_url: str) -> str:
    """把配置里的地址收成对话接口。已经写全路径的不再重复拼接。"""
    base = str(base_url or "").strip().rstrip("/")
    if not base:
        return ""
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"
