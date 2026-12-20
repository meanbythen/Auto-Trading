"""复盘大模型解读：只整理报告、隐去密钥，失败时不改原文。不访问外网。"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from src.llm.client import build_payload
from src.llm.errors import LlmError
from src.llm.service import run_skill
from src.llm.settings import settings_from_cfg
from src.review.llm_comment import (
    COMMENT_START,
    ReviewLlmError,
    attach_comment,
    has_saved_key,
    interpret_review,
    redact_for_model,
    save_api_key,
    strip_comment,
)
from src.utils import secret_store as ss


class _FakeCipher:
    """测试用可逆编码；密文里看不到明文。"""

    def protect(self, text: str) -> str:
        return base64.b64encode(("x" + text).encode("utf-8")).decode("ascii")

    def unprotect(self, token: str) -> str:
        return base64.b64decode(token.encode("ascii")).decode("utf-8")[1:]


class _FakeResponse:
    """假装模型已经返回。"""

    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return json.dumps(self._payload, ensure_ascii=False).encode("utf-8")

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def test_redact_hides_account_password_and_key() -> None:
    report = (
        "成绩单：今天没有开仓。\n"
        "资金账号：12345678\n"
        "密码：should-not-leave\n"
        "备注 sk-abcdefghijk\n"
        "收盘价 8690\n"
    )
    sent = redact_for_model(report)
    assert "12345678" not in sent
    assert "should-not-leave" not in sent
    assert "sk-abcdefghijk" not in sent
    assert "8690" in sent
    assert "今天没有开仓" in sent


def test_attach_comment_replaces_previous_opinion() -> None:
    first = attach_comment("原文成绩单", "第一次意见")
    second = attach_comment(first, "第二次意见")
    assert second.count(COMMENT_START) == 1
    assert "第一次意见" not in second
    assert "第二次意见" in second
    assert "原文成绩单" in second
    assert "不是下单指令" in second
    assert strip_comment(second) == "原文成绩单"


def test_missing_config_still_defaults_to_deepseek() -> None:
    settings = settings_from_cfg({})
    assert settings.provider.provider_id == "deepseek"
    assert settings.model == "deepseek-flash"
    assert settings.url == "https://api.deepseek.com/chat/completions"
    assert settings.enabled_skills == ("review",)


def test_moonshot_payload_omits_temperature() -> None:
    settings = settings_from_cfg({"llm": {"provider": "moonshot"}})
    payload = build_payload(settings, [{"role": "user", "content": "你好"}])
    assert payload["model"] == "kimi-k3"
    assert "temperature" not in payload
    assert "thinking" not in payload
    assert settings.url == "https://api.moonshot.cn/v1/chat/completions"


def test_other_module_cannot_call_llm_yet() -> None:
    with pytest.raises(LlmError, match="还没有给"):
        run_skill("backtest", "看看这份回测", cfg={}, api_key="test-key")


def test_review_skill_can_be_closed_by_config() -> None:
    cfg = {"llm": {"provider": "deepseek", "enabled_skills": ["factor"]}}
    with pytest.raises(ReviewLlmError, match="还没开放"):
        interpret_review("成绩单：有效。", cfg=cfg, api_key="test-key")


def test_missing_key_keeps_original_report() -> None:
    with pytest.raises(ReviewLlmError, match="还没有 DeepSeek 的密钥"):
        interpret_review("一篇复盘", cfg={}, api_key="")


def test_interpret_uses_review_prompt_and_selected_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, str] = {}

    def _opener(request, timeout=0):  # noqa: ANN001 - 测试替身，签名跟 urlopen 一样
        seen["url"] = request.full_url
        seen["auth"] = request.get_header("Authorization")
        body = json.loads(request.data.decode("utf-8"))
        seen["system"] = body["messages"][0]["content"]
        seen["user"] = body["messages"][1]["content"]
        seen["model"] = body["model"]
        seen["thinking"] = body.get("thinking", {}).get("type", "")
        return _FakeResponse({"choices": [{"message": {"content": "今天策略没有开仓。"}}]})

    text = interpret_review(
        "成绩单：有效。\n资金账号：87654321\n",
        cfg={"llm": {"provider": "deepseek"}},
        api_key="test-key-not-real",
        opener=_opener,
    )
    assert seen["url"] == "https://api.deepseek.com/chat/completions"
    assert seen["auth"] == "Bearer test-key-not-real"
    assert "87654321" not in seen["user"]
    assert "不是下单指令" in seen["system"]
    assert "品种资讯" in seen["system"]
    assert seen["thinking"] == "disabled"
    assert seen["model"] == "deepseek-flash"
    assert "成绩单：有效。" in text
    assert "今天策略没有开仓。" in text
    assert "不是下单指令" in text


def test_qwen_uses_dashscope_address() -> None:
    seen: dict[str, str] = {}

    def _opener(request, timeout=0):  # noqa: ANN001
        seen["url"] = request.full_url
        body = json.loads(request.data.decode("utf-8"))
        seen["model"] = body["model"]
        assert "thinking" not in body
        return _FakeResponse({"choices": [{"message": {"content": "对照完成。"}}]})

    interpret_review(
        "成绩单：有效。",
        cfg={"llm": {"provider": "dashscope"}},
        api_key="test-key-not-real",
        opener=_opener,
    )
    assert seen["url"] == "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
    assert seen["model"] == "qwen3.7-plus"


def test_http_failure_does_not_return_comment() -> None:
    import urllib.error

    def _opener(request, timeout=0):  # noqa: ANN001
        raise urllib.error.HTTPError(
            request.full_url,
            401,
            "unauthorized",
            hdrs=None,
            fp=None,
        )

    with pytest.raises(ReviewLlmError, match="不接受这把密钥"):
        interpret_review("原文还在", cfg={}, api_key="bad-key", opener=_opener)


def test_save_key_stays_out_of_plaintext(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    store = ss.SecretStore(tmp_path / "secrets.dpapi.json", cipher=_FakeCipher())
    save_api_key("local-test-key", {"llm": {"provider": "deepseek"}}, store=store)
    raw = store.path.read_text(encoding="utf-8")
    assert "local-test-key" not in raw
    assert has_saved_key({"llm": {"provider": "deepseek"}}, store=store, legacy={})
    assert store.resolve("secret://llm/deepseek") == "local-test-key"
    # 换一家服务商时，不会误用 DeepSeek 的密钥。
    assert has_saved_key({"llm": {"provider": "gemini"}}, store=store, legacy={}) is False
