"""第二阶段 #6：通知地址只允许 https。

验收：配置成 file:/http:/ftp:/javascript: 等奇怪协议时，is_valid() 直接拒绝，
且经过 NotifyConfig.from_cfg 后被剔除、不进入发送通道。
"""

from __future__ import annotations

from typing import Any

import pytest

from src.ops.notify import ChannelConfig, NotifyConfig, _is_https_url


# ── 单元：_is_https_url 直接校验 ─────────────────────────────


@pytest.mark.parametrize(
    "url",
    [
        "https://open.feishu.cn/open-apis/bot/v2/hook/xxx",
        "https://oapi.dingtalk.com/robot/send?access_token=yyy",
        "https://example.test/hook",
        "HTTPS://EXAMPLE.TEST/HOOK",  # 大写 scheme 也接受
        "https://example.test:8443/path?q=1",
        "  https://example.test/hook  ",  # 首尾空格会被 strip
    ],
)
def test_https_url_accepted(url: str) -> None:
    assert _is_https_url(url) is True


@pytest.mark.parametrize(
    "url",
    [
        "",  # 空
        "   ",  # 纯空格
        "http://example.test/hook",  # http 拒绝
        "HTTP://EXAMPLE.TEST/HOOK",  # 大写 http 同样拒绝
        "file:///etc/passwd",  # file 协议拒绝
        "file://C:/Windows/system32/config/sam",
        "ftp://example.test/x",
        "ftps://example.test/x",
        "ws://example.test/x",
        "wss://example.test/x",
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "mailto:x@example.test",
        "tel:+8613800138000",
        "about:blank",
        "chrome://settings",
        "example.test/hook",  # 无 scheme
        "//example.test/hook",  # 协议相对 URL
        "://example.test/hook",  # 残缺 scheme
        "https://",  # 无 host
        "https:///path",  # 无 host（三斜杠）
        "not a url",
        "https://exa mple.test",  # host 含空格（netloc 仍非空，但是畸形）
    ],
)
def test_non_https_url_rejected(url: str) -> None:
    assert _is_https_url(url) is False


def test_is_https_url_handles_none() -> None:
    assert _is_https_url(None) is False  # type: ignore[arg-type]


def test_is_https_url_handles_non_string() -> None:
    """非字符串（int/list）应该被 str() 接住，不抛异常。"""
    assert _is_https_url(12345) is False  # type: ignore[arg-type]
    assert _is_https_url([]) is False  # type: ignore[arg-type]


# ── 单元：ChannelConfig.is_valid 走 https 校验 ────────────────


def test_feishu_http_rejected() -> None:
    assert ChannelConfig(kind="feishu", url="http://open.feishu.cn/hook").is_valid() is False


def test_dingtalk_http_rejected() -> None:
    assert ChannelConfig(kind="dingtalk", url="http://oapi.dingtalk.com/robot").is_valid() is False


def test_feishu_file_scheme_rejected() -> None:
    assert ChannelConfig(kind="feishu", url="file:///etc/passwd").is_valid() is False


def test_feishu_javascript_scheme_rejected() -> None:
    assert ChannelConfig(kind="feishu", url="javascript:alert(1)").is_valid() is False


def test_feishu_https_accepted() -> None:
    assert ChannelConfig(kind="feishu", url="https://open.feishu.cn/hook").is_valid() is True


def test_dingtalk_https_accepted() -> None:
    assert ChannelConfig(kind="dingtalk", url="https://oapi.dingtalk.com/robot").is_valid() is True


def test_feishu_no_scheme_rejected() -> None:
    assert ChannelConfig(kind="feishu", url="open.feishu.cn/hook").is_valid() is False


def test_feishu_empty_rejected() -> None:
    assert ChannelConfig(kind="feishu", url="").is_valid() is False


# ── 集成：NotifyConfig.from_cfg 把畸形协议通道剔除 ─────────────


def _alerts(channels: list[dict[str, Any]]) -> dict[str, Any]:
    return {"runtime": {"alerts": {"external": "channels", "channels": channels}}}


def test_from_cfg_drops_http_channel() -> None:
    cfg = NotifyConfig.from_cfg(_alerts([{"kind": "feishu", "url": "http://x"}]))
    # external=channels 但所有通道被 https 校验拦掉 → enabled=False + problem
    assert cfg.enabled is False
    assert "全部无效" in cfg.problem


def test_from_cfg_drops_file_scheme_channel() -> None:
    cfg = NotifyConfig.from_cfg(_alerts([{"kind": "feishu", "url": "file:///etc/passwd"}]))
    assert cfg.enabled is False
    assert "全部无效" in cfg.problem


def test_from_cfg_drops_javascript_scheme_channel() -> None:
    cfg = NotifyConfig.from_cfg(_alerts([{"kind": "dingtalk", "url": "javascript:alert(1)"}]))
    assert cfg.enabled is False


def test_from_cfg_keeps_only_https_channels() -> None:
    cfg = NotifyConfig.from_cfg(
        _alerts(
            [
                {"kind": "feishu", "url": "http://bad"},
                {"kind": "dingtalk", "url": "https://good"},
            ]
        )
    )
    assert cfg.enabled is True
    assert len(cfg.channels) == 1
    assert cfg.channels[0].kind == "dingtalk"
    assert cfg.channels[0].url == "https://good"


def test_from_cfg_all_channels_bad_scheme_blocks_enabled() -> None:
    cfg = NotifyConfig.from_cfg(
        _alerts(
            [
                {"kind": "feishu", "url": "http://bad1"},
                {"kind": "dingtalk", "url": "ftp://bad2"},
                {"kind": "feishu", "url": "file:///etc/passwd"},
            ]
        )
    )
    assert cfg.enabled is False
    assert cfg.channels == ()


def test_from_cfg_serverchan_pushplus_unaffected() -> None:
    """serverchan/pushplus 不接受 url 字段（url 是代码里硬编码 https），校验只看 key/token。"""
    cfg = NotifyConfig.from_cfg(
        _alerts(
            [
                {"kind": "serverchan", "key": "SCTxxx"},
                {"kind": "pushplus", "token": "tkn"},
            ]
        )
    )
    assert cfg.enabled is True
    assert len(cfg.channels) == 2


def test_from_cfg_email_unaffected_by_https_rule() -> None:
    """邮件走 SMTP，不涉及 url 协议，校验只看 smtp 字段。"""
    cfg = NotifyConfig.from_cfg(
        _alerts(
            [
                {
                    "kind": "email",
                    "smtp_host": "smtp.qq.com",
                    "smtp_user": "u@qq.com",
                    "smtp_pass": "pass",
                    "smtp_to": ["a@163.com"],
                }
            ]
        )
    )
    assert cfg.enabled is True
    assert cfg.channels[0].is_valid() is True


# ── 老 webhook 格式同样收紧 ──────────────────────────────────


def test_legacy_webhook_http_rejected() -> None:
    cfg = NotifyConfig.from_cfg(
        {
            "runtime": {
                "alerts": {
                    "external": "webhook",
                    "webhook": {"kind": "feishu", "url": "http://example.test/hook"},
                }
            }
        }
    )
    assert cfg.enabled is False


def test_legacy_webhook_https_accepted() -> None:
    cfg = NotifyConfig.from_cfg(
        {
            "runtime": {
                "alerts": {
                    "external": "webhook",
                    "webhook": {"kind": "feishu", "url": "https://example.test/hook"},
                }
            }
        }
    )
    assert cfg.enabled is True
    assert cfg.webhook.url == "https://example.test/hook"
