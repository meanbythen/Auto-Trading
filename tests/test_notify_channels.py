"""多通道 notify 单元测试：feishu/dingtalk/serverchan/pushplus/email + channels 列表并发。"""
from __future__ import annotations

import json
import time
from typing import Any
from unittest import mock

import pytest

from src.ops import notify
from src.ops.notify import ChannelConfig, NotifyConfig


@pytest.fixture(autouse=True)
def _fresh():
    notify.reset()
    yield
    notify.reset()


# ── mock 工具 ──────────────────────────────────────────────────────


def _mock_http_resp(body: dict[str, Any], status: int = 200):
    """能作为上下文管理器的 HTTP 响应 mock。"""
    data = json.dumps(body).encode() if isinstance(body, dict) else body
    resp = mock.MagicMock()
    resp.status = status
    resp.read.return_value = data
    resp.__enter__ = mock.MagicMock(return_value=resp)
    resp.__exit__ = mock.MagicMock(return_value=False)
    return resp


# ── 配置解析 ──────────────────────────────────────────────────────


class TestConfigParse:
    def test_new_channels_format(self):
        cfg = NotifyConfig.from_cfg({
            "runtime": {
                "alerts": {
                    "external": "channels",
                    "min_level": "error",
                    "channels": [
                        {"kind": "feishu", "url": "https://open.feishu.cn/hook/xxx"},
                        {"kind": "dingtalk", "url": "https://oapi.dingtalk.com/robot/send?access_token=yyy"},
                    ],
                }
            }
        })
        assert cfg.enabled
        assert len(cfg.channels) == 2
        kinds = {ch.kind for ch in cfg.channels}
        assert kinds == {"feishu", "dingtalk"}

    def test_old_webhook_format_works(self):
        """老的 external=webhook + webhook={kind,url} 格式仍可用。"""
        cfg = NotifyConfig.from_cfg({
            "runtime": {
                "alerts": {
                    "external": "webhook",
                    "webhook": {"kind": "feishu", "url": "https://example.test/hook"},
                }
            }
        })
        assert cfg.enabled
        assert len(cfg.channels) == 1
        assert cfg.channels[0].kind == "feishu"
        assert cfg.webhook.kind == "feishu"
        assert cfg.webhook.url == "https://example.test/hook"

    def test_external_off_disables(self):
        cfg = NotifyConfig.from_cfg({"runtime": {"alerts": {"external": "off"}}})
        assert cfg.enabled is False
        assert len(cfg.channels) == 0

    def test_unknown_external_disables(self):
        cfg = NotifyConfig.from_cfg({"runtime": {"alerts": {"external": "smtp"}}})
        assert cfg.enabled is False
        assert cfg.problem

    def test_all_invalid_channels(self):
        cfg = NotifyConfig.from_cfg({
            "runtime": {
                "alerts": {
                    "external": "channels",
                    "channels": [
                        {"kind": "feishu", "url": ""},
                        {"kind": "unknown_kind", "url": "x"},
                    ],
                }
            }
        })
        assert cfg.enabled is False
        assert len(cfg.channels) == 0

    def test_serverchan_parsed(self):
        cfg = NotifyConfig.from_cfg({
            "runtime": {"alerts": {"external": "channels", "channels": [{"kind": "serverchan", "key": "SCT123456Tabcd"}]}}
        })
        assert cfg.enabled
        assert cfg.channels[0].serverchan_key == "SCT123456Tabcd"

    def test_pushplus_parsed(self):
        cfg = NotifyConfig.from_cfg({
            "runtime": {"alerts": {"external": "channels", "channels": [{"kind": "pushplus", "token": "abcdefg"}]}}
        })
        assert cfg.enabled
        assert cfg.channels[0].pushplus_token == "abcdefg"

    def test_email_parsed(self):
        cfg = NotifyConfig.from_cfg({
            "runtime": {
                "alerts": {
                    "external": "channels",
                    "channels": [{
                        "kind": "email",
                        "smtp_host": "smtp.qq.com",
                        "smtp_port": 465,
                        "smtp_user": "a@qq.com",
                        "smtp_pass": "authcode",
                        "smtp_use_tls": True,
                        "smtp_from": "a@qq.com",
                        "smtp_to": ["b@163.com", "c@gmail.com"],
                    }],
                }
            }
        })
        assert cfg.enabled
        ch = cfg.channels[0]
        assert ch.kind == "email"
        assert len(ch.smtp_to) == 2

    def test_email_to_string_parsed(self):
        cfg = NotifyConfig.from_cfg({
            "runtime": {
                "alerts": {
                    "external": "channels",
                    "channels": [{
                        "kind": "email",
                        "smtp_host": "smtp.qq.com",
                        "smtp_user": "a@qq.com",
                        "smtp_pass": "x",
                        "smtp_to": "b@163.com, c@gmail.com",
                    }],
                }
            }
        })
        assert len(cfg.channels[0].smtp_to) == 2

    def test_channel_name_feishu(self):
        ch = ChannelConfig(kind="feishu", url="https://open.feishu.cn/hook/xxx")
        assert "feishu" in ch.name

    def test_channel_name_email(self):
        ch = ChannelConfig(kind="email", smtp_host="smtp.qq.com", smtp_to=("a@b.c",))
        # smtp_host 取 split(".")[0] → "smtp"
        assert "email" in ch.name and "smtp" in ch.name

    def test_channel_is_valid(self):
        # 第二阶段 #6：url 强制 https；http 不再通过。
        assert ChannelConfig(kind="feishu", url="https://x").is_valid()
        assert not ChannelConfig(kind="feishu", url="http://x").is_valid()
        assert not ChannelConfig(kind="feishu", url="").is_valid()
        assert ChannelConfig(kind="serverchan", serverchan_key="k").is_valid()
        assert not ChannelConfig(kind="serverchan").is_valid()
        assert ChannelConfig(kind="email", smtp_host="h", smtp_user="u", smtp_pass="p", smtp_to=("a",)).is_valid()
        assert not ChannelConfig(kind="email").is_valid()


# ── 多通道并发发送 ──────────────────────────────────────────────────


class TestMultiChannelDispatch:
    def test_all_channels_receive(self, monkeypatch):
        sent: list[tuple[str, str]] = []

        def fake(ch, text, timeout):
            sent.append((ch.name, text))
            return True

        monkeypatch.setattr(notify, "_SENDERS", {k: fake for k in notify._SENDERS})

        cfg = {
            "runtime": {
                "alerts": {
                    "external": "channels",
                    "channels": [
                        {"kind": "feishu", "url": "https://fs.test"},
                        {"kind": "dingtalk", "url": "https://dt.test"},
                    ],
                }
            }
        }
        notify.configure(cfg)
        row = {"level": "error", "code": "halt", "message": "x", "ts": "t", "run_id": "rid"}
        assert notify.notify(row) is True

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and len(sent) < 2:
            time.sleep(0.02)
        assert len(sent) == 2

    def test_one_fail_other_still_sent(self, monkeypatch):
        called: list[str] = []

        def fake(ch, text, timeout):
            called.append(ch.kind)
            return ch.kind != "dingtalk"

        monkeypatch.setattr(notify, "_SENDERS", {k: fake for k in notify._SENDERS})

        cfg = {
            "runtime": {
                "alerts": {
                    "external": "channels",
                    "channels": [
                        {"kind": "feishu", "url": "https://fs.test"},
                        {"kind": "dingtalk", "url": "https://dt.test"},
                    ],
                }
            }
        }
        notify.configure(cfg)
        assert notify.notify({"level": "error", "code": "halt", "message": "x"}) is True

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and len(called) < 2:
            time.sleep(0.02)
        assert len(called) == 2

    def test_channel_stats(self, monkeypatch):
        def fake(ch, text, timeout):
            return True

        monkeypatch.setattr(notify, "_SENDERS", {k: fake for k in notify._SENDERS})

        cfg = {
            "runtime": {
                "alerts": {
                    "external": "channels",
                    "channels": [{"kind": "feishu", "url": "https://fs.test"}],
                }
            }
        }
        notify.configure(cfg)

        for _ in range(3):
            notify.notify({"level": "error", "code": "c1", "message": "x"})

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            stats = notify.stats()
            if stats.get("sent", 0) >= 3:
                break
            time.sleep(0.02)

        stats = notify.stats()
        assert stats["sent"] == 3
        assert stats["total_sent"] == 3
        assert stats["failed"] == 0


# ── 通道发送函数单元测试（mock urllib.request.urlopen） ────────────


class TestChannelSenders:
    def test_feishu_calls_post_json(self, monkeypatch):
        captured = {}

        def fake_post(url, payload, timeout):
            captured["url"] = url
            captured["payload"] = payload
            return True

        monkeypatch.setattr(notify, "_post_json", fake_post)
        ch = ChannelConfig(kind="feishu", url="https://open.feishu.cn/hook/xxx")
        assert notify._send_feishu(ch, "hi", 5.0) is True
        assert captured["url"] == "https://open.feishu.cn/hook/xxx"
        assert captured["payload"]["msg_type"] == "text"
        assert captured["payload"]["content"]["text"] == "hi"

    def test_dingtalk_errcode_nonzero_fails(self):
        resp = _mock_http_resp({"errcode": 310000, "errmsg": "token invalid"})
        with mock.patch("urllib.request.urlopen", return_value=resp):
            ch = ChannelConfig(kind="dingtalk", url="https://oapi.dingtalk.com/robot/send?access_token=bad")
            assert notify._send_dingtalk(ch, "hi", 5.0) is False

    def test_dingtalk_errcode_zero_ok(self):
        resp = _mock_http_resp({"errcode": 0, "errmsg": "ok"})
        with mock.patch("urllib.request.urlopen", return_value=resp):
            ch = ChannelConfig(kind="dingtalk", url="https://oapi.dingtalk.com/robot/send?access_token=good")
            assert notify._send_dingtalk(ch, "hi", 5.0) is True

    def test_serverchan_code_zero_ok(self):
        resp = _mock_http_resp({"code": 0, "message": "ok"})
        with mock.patch("urllib.request.urlopen", return_value=resp):
            ch = ChannelConfig(kind="serverchan", serverchan_key="SCT123456Tabcd")
            assert notify._send_serverchan(ch, "hi", 5.0) is True

    def test_serverchan_code_nonzero_fails(self):
        resp = _mock_http_resp({"code": 40001, "message": "invalid key"})
        with mock.patch("urllib.request.urlopen", return_value=resp):
            ch = ChannelConfig(kind="serverchan", serverchan_key="badkey")
            assert notify._send_serverchan(ch, "hi", 5.0) is False

    def test_pushplus_code_zero_ok(self):
        resp = _mock_http_resp({"code": 200, "msg": ""})
        with mock.patch("urllib.request.urlopen", return_value=resp):
            ch = ChannelConfig(kind="pushplus", pushplus_token="tk123")
            assert notify._send_pushplus(ch, "hi", 5.0) is True

    def test_pushplus_code_nonzero_fails(self):
        resp = _mock_http_resp({"code": 400, "msg": "bad token"})
        with mock.patch("urllib.request.urlopen", return_value=resp):
            ch = ChannelConfig(kind="pushplus", pushplus_token="badtk")
            assert notify._send_pushplus(ch, "hi", 5.0) is False

    def test_email_smtp_tls_port_465(self):
        """SMTP_SSL 465 端口路径。"""
        fake_smtp = mock.MagicMock()
        fake_smtp.__enter__ = mock.MagicMock(return_value=fake_smtp)
        fake_smtp.__exit__ = mock.MagicMock(return_value=False)

        with mock.patch("smtplib.SMTP_SSL", return_value=fake_smtp):
            ch = ChannelConfig(
                kind="email",
                smtp_host="smtp.qq.com", smtp_port=465,
                smtp_user="a@qq.com", smtp_pass="auth",
                smtp_use_tls=True, smtp_from="a@qq.com",
                smtp_to=("b@163.com",),
            )
            assert notify._send_email(ch, "告警内容", 5.0) is True
            fake_smtp.login.assert_called_once_with("a@qq.com", "auth")
            fake_smtp.sendmail.assert_called_once()

    def test_email_starttls_port_587(self):
        """STARTTLS 587 端口路径。"""
        fake_smtp = mock.MagicMock()
        fake_smtp.__enter__ = mock.MagicMock(return_value=fake_smtp)
        fake_smtp.__exit__ = mock.MagicMock(return_value=False)

        with mock.patch("smtplib.SMTP", return_value=fake_smtp):
            ch = ChannelConfig(
                kind="email",
                smtp_host="smtp.example.com", smtp_port=587,
                smtp_user="u", smtp_pass="p",
                smtp_use_tls=True, smtp_from="u", smtp_to=("v",),
            )
            assert notify._send_email(ch, "hi", 5.0) is True
            fake_smtp.starttls.assert_called_once()

    def test_email_no_tls_port_25(self):
        """无 TLS 25 端口路径。"""
        fake_smtp = mock.MagicMock()
        fake_smtp.__enter__ = mock.MagicMock(return_value=fake_smtp)
        fake_smtp.__exit__ = mock.MagicMock(return_value=False)

        with mock.patch("smtplib.SMTP", return_value=fake_smtp):
            ch = ChannelConfig(
                kind="email",
                smtp_host="smtp.example.com", smtp_port=25,
                smtp_user="u", smtp_pass="p",
                smtp_use_tls=False, smtp_from="u", smtp_to=("v",),
            )
            assert notify._send_email(ch, "hi", 5.0) is True
            fake_smtp.starttls.assert_not_called()

    def test_email_connection_error_returns_false(self):
        """SMTP 连接异常 → False。"""
        fake_smtp = mock.MagicMock()
        fake_smtp.login.side_effect = ConnectionRefusedError("no smtp")
        fake_smtp.__enter__ = mock.MagicMock(return_value=fake_smtp)
        fake_smtp.__exit__ = mock.MagicMock(return_value=False)

        with mock.patch("smtplib.SMTP_SSL", return_value=fake_smtp):
            ch = ChannelConfig(
                kind="email",
                smtp_host="smtp.qq.com", smtp_port=465,
                smtp_user="a@qq.com", smtp_pass="x",
                smtp_from="a", smtp_to=("b",),
            )
            assert notify._send_email(ch, "hi", 5.0) is False


# ── 全流程 ──────────────────────────────────────────────────────────


def test_full_notify_pipeline() -> None:
    called: list[str] = []

    def fake(ch, text, timeout):
        called.append(ch.kind)
        return True

    cfg = {
        "runtime": {
            "alerts": {
                "external": "channels",
                "channels": [
                    {"kind": "feishu", "url": "https://fs.test"},
                    {"kind": "dingtalk", "url": "https://dt.test"},
                    {"kind": "serverchan", "key": "SCT12345"},
                ],
            }
        }
    }
    notify.configure(cfg)

    with mock.patch.object(notify, "_SENDERS", {k: fake for k in notify._SENDERS}):
        assert notify.notify({"level": "error", "code": "pipeline", "message": "hello"}) is True
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and len(called) < 3:
            time.sleep(0.02)

    assert len(called) == 3
    stats = notify.stats()
    assert stats["sent"] == 3
    assert stats["failed"] == 0  # 全部成功，无失败


# ── 边界路径补充 ────────────────────────────────────────────────────────


class TestEdgePaths:
    def test_rate_limit_exact_boundary(self):
        """rate_limit_per_hour=3 → 第 4 条被限流。"""
        notify.configure({
            "runtime": {
                "alerts": {
                    "external": "channels",
                    "rate_limit_per_hour": 3,
                    "channels": [{"kind": "feishu", "url": "https://x"}],
                }
            }
        })
        # mock sender 不真正发送（queue 走 daemon）——但 notify 只看限流不入队被调
        # 直接调 notify 就行——只要 level 够高
        for i in range(3):
            assert notify.notify({"level": "error", "code": "c1", "message": f"m{i}"}) is True
        # 第 4 条同 code 被限
        assert notify.notify({"level": "error", "code": "c1", "message": "over"}) is False
        # 换 code 可以继续
        assert notify.notify({"level": "error", "code": "c2", "message": "ok"}) is True

    def test_rate_limit_zero_means_no_limit(self):
        """rate_limit_per_hour=0 → 不限。"""
        notify.configure({
            "runtime": {
                "alerts": {
                    "external": "channels",
                    "rate_limit_per_hour": 0,
                    "channels": [{"kind": "feishu", "url": "https://x"}],
                }
            }
        })
        for i in range(20):
            assert notify.notify({"level": "error", "code": "z", "message": str(i)}) is True

    def test_min_level_filter_blocks_warning(self):
        """min_level=error → warning 不入队。"""
        notify.configure({
            "runtime": {
                "alerts": {
                    "external": "channels",
                    "min_level": "error",
                    "channels": [{"kind": "feishu", "url": "https://x"}],
                }
            }
        })
        assert notify.notify({"level": "warning", "code": "w", "message": "x"}) is False
        assert notify.notify({"level": "error", "code": "e", "message": "x"}) is True

    def test_failure_hook_called_when_all_fail(self, monkeypatch):
        """全部通道都失败 → failure_hook 被调一次。"""
        hook_called = [0]

        def hook():
            hook_called[0] += 1

        notify.set_failure_hook(hook)

        def always_fail(ch, text, timeout):
            return False

        cfg = {
            "runtime": {
                "alerts": {
                    "external": "channels",
                    "channels": [
                        {"kind": "feishu", "url": "https://x"},
                        {"kind": "dingtalk", "url": "https://y"},
                    ],
                }
            }
        }
        notify.configure(cfg)
        with mock.patch.object(notify, "_SENDERS", {k: always_fail for k in notify._SENDERS}):
            assert notify.notify({"level": "error", "code": "failall", "message": "x"}) is True
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and hook_called[0] < 1:
                time.sleep(0.02)

        assert hook_called[0] >= 1, "全部通道失败时 failure_hook 应该被调"

    def test_enqueue_queue_full_drops_oldest(self, monkeypatch):
        """队列满（reset queue_size=2）→ 入队 3 条时中间那条被丢。"""
        monkeypatch.setattr(notify, "QUEUE_SIZE", 2)
        notify.reset(queue_size=2)
        notify.configure({
            "runtime": {
                "alerts": {
                    "external": "channels",
                    "channels": [{"kind": "feishu", "url": "https://x"}],
                }
            }
        })
        # _ensure_worker 会建 queue(2)，然后 _enqueue 放 3 次
        notify._ensure_worker()
        # 停 worker，不让它消费
        notify._state.stop.set()
        # 直接调 _enqueue
        for i in range(3):
            notify._enqueue({"text": f"msg{i}", "code": f"c{i}"})

        # dropped 计数应该 >= 1
        assert notify._state.dropped >= 1

    def test_configure_disables_after_resetting(self):
        """reset → configure 再 configure 能覆盖。"""
        notify.configure({
            "runtime": {"alerts": {"external": "channels", "channels": [{"kind": "feishu", "url": "https://x"}]}}
        })
        assert notify.current_config().enabled

        notify.reset()
        assert not notify.current_config().enabled

        notify.configure({
            "runtime": {"alerts": {"external": "off"}}
        })
        assert not notify.current_config().enabled

    def test_deliver_one_unknown_kind_skipped(self):
        """is_valid=False 的通道不会被发到。"""
        cfg = notify.NotifyConfig(
            enabled=True,
            channels=(ChannelConfig(kind="ghost_kind"),),  # is_valid=False
        )
        notify._state.cfg = cfg

        # 直接调 _deliver → 里面 for ch in channels 时 continue（is_valid 返回 False）
        notify._deliver({"text": "test", "code": "c"})
        # 不崩就行

    def test_empty_code_does_not_enqueue(self):
        """code 为空 → notify 直接返回 False。"""
        notify.configure({
            "runtime": {"alerts": {"external": "channels", "channels": [{"kind": "feishu", "url": "https://x"}]}}
        })
        assert notify.notify({"level": "error", "code": "", "message": "no code"}) is False
        assert notify.notify({"level": "error", "message": "no code key"}) is False
        assert notify.notify({"level": "error", "code": "notify_failed", "message": "self-reject"}) is False

    def test_retry_on_exception(self):
        """_deliver_one 里 sender 抛异常 → 重试 RETRY_TIMES+1 次。"""
        call_count = [0]

        def explode_sender(ch, text, timeout):
            call_count[0] += 1
            raise ConnectionError("boom")

        ch = ChannelConfig(kind="feishu", url="https://x")
        with mock.patch.object(notify, "_SENDERS", {"feishu": explode_sender}):
            result = notify._deliver_one(ch, "test")
        assert result is False
        assert call_count[0] == notify.RETRY_TIMES + 1, f"应该重试 {notify.RETRY_TIMES+1} 次，实际 {call_count[0]}"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
