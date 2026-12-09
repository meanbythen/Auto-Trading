"""飞书遥控：配置解析、前缀指令、白名单与限流（不连飞书）。"""

from __future__ import annotations


from src.ops.remote_control import (
    CMD_START,
    CMD_STATUS,
    CMD_STOP,
    IncomingMessage,
    RateLimiter,
    RemoteControlBridge,
    RemoteControlConfig,
    authorize,
    parse_command,
    status_text,
)


def test_parse_command_requires_prefix_and_space() -> None:
    assert parse_command("遥控 停止常驻") == CMD_STOP
    assert parse_command("遥控 启动常驻") == CMD_START
    assert parse_command("遥控 状态") == CMD_STATUS
    assert parse_command("遥控停止常驻") is None
    assert parse_command("停止常驻") is None
    assert parse_command("遥控 清仓") is None


def test_from_cfg_defaults_off_and_empty_whitelist_blocks() -> None:
    off = RemoteControlConfig.from_cfg({"runtime": {"remote_control": {"enabled": False}}})
    assert off.enabled is False

    bad = RemoteControlConfig.from_cfg(
        {
            "runtime": {
                "remote_control": {
                    "enabled": True,
                    "app_id": "cli_x",
                    "app_secret": "secret",
                    "allow_open_ids": [],
                }
            }
        }
    )
    assert bad.enabled is False
    assert "allow_open_ids" in bad.problem


def test_from_cfg_reads_secret_from_env(monkeypatch) -> None:
    monkeypatch.setenv("FEISHU_APP_SECRET", "from-env")
    cfg = RemoteControlConfig.from_cfg(
        {
            "runtime": {
                "remote_control": {
                    "enabled": True,
                    "app_id": "cli_x",
                    "allow_open_ids": ["ou_1"],
                }
            }
        }
    )
    assert cfg.enabled is True
    assert cfg.app_secret == "from-env"
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)


def test_authorize_whitelist_chat_and_rate() -> None:
    cfg = RemoteControlConfig(
        enabled=True,
        allow_open_ids=("ou_ok",),
        command_prefix="遥控",
        allowed_chats=("p2p",),
        rate_limit_per_minute=2,
    )
    limiter = RateLimiter(2)
    stranger = IncomingMessage(text="遥控 状态", open_id="ou_other", chat_type="p2p")
    assert authorize(stranger, cfg, limiter).ok is False

    group = IncomingMessage(text="遥控 状态", open_id="ou_ok", chat_type="group")
    denied = authorize(group, cfg, limiter)
    assert denied.ok is False
    assert denied.reply is True

    ok_msg = IncomingMessage(text="遥控 停止常驻", open_id="ou_ok", chat_type="p2p")
    assert authorize(ok_msg, cfg, limiter).command == CMD_STOP
    assert authorize(ok_msg, cfg, limiter).command == CMD_STOP
    limited = authorize(ok_msg, cfg, limiter)
    assert limited.ok is False
    assert "每分钟" in limited.reason


def test_authorize_placeholder_whitelist_replies_open_id() -> None:
    """首次开通白名单仍是 ou_pending 时，回执里带真实 open_id 方便抄进配置。"""
    cfg = RemoteControlConfig(
        enabled=True,
        allow_open_ids=("ou_pending",),
        command_prefix="遥控",
        allowed_chats=("p2p",),
        rate_limit_per_minute=6,
    )
    limiter = RateLimiter(6)
    msg = IncomingMessage(text="遥控 状态", open_id="ou_real_abc", chat_type="p2p")
    result = authorize(msg, cfg, limiter)
    assert result.ok is False
    assert result.reply is True
    assert "ou_real_abc" in result.reason


def test_extract_text_strips_feishu_at_tags() -> None:
    from src.ops.feishu_remote import _extract_text

    raw = '{"text":"<at user_id=\\"ou_bot\\">交易遥控</at> 遥控 状态"}'
    assert _extract_text(raw) == "遥控 状态"
    assert _extract_text('{"text":"@_user_1 遥控 启动常驻"}') == "遥控 启动常驻"


def test_benign_ws_close_and_lark_filter() -> None:
    """主动断线 / 1000 OK 视为正常；Lark ERROR 行可被过滤器丢掉。"""
    import asyncio
    import logging

    from src.ops.feishu_remote import (
        _LarkBenignCloseFilter,
        _is_benign_ws_close,
        _retrieve_task_exception,
    )

    assert _is_benign_ws_close(asyncio.CancelledError())
    assert _is_benign_ws_close(Exception("sent 1000 (OK); then received 1000 (OK)"))
    assert not _is_benign_ws_close(RuntimeError("boom"))

    filt = _LarkBenignCloseFilter()
    benign = logging.LogRecord(
        name="Lark",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="receive message loop exit, err: sent 1000 (OK); then received 1000 (OK) [conn_id=1]",
        args=(),
        exc_info=None,
    )
    real = logging.LogRecord(
        name="Lark",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="receive message loop exit, err: connection reset",
        args=(),
        exc_info=None,
    )
    assert filt.filter(benign) is False
    assert filt.filter(real) is True

    async def _boom() -> None:
        raise ConnectionError("sent 1000 (OK); then received 1000 (OK)")

    async def _run() -> None:
        task = asyncio.create_task(_boom())
        try:
            await task
        except ConnectionError:
            pass
        _retrieve_task_exception(task)

    asyncio.run(_run())


def test_bridge_posts_execute_and_reply() -> None:
    cfg = RemoteControlConfig(
        enabled=True,
        allow_open_ids=("ou_ok",),
        command_prefix="遥控",
        allowed_chats=("p2p",),
        rate_limit_per_minute=10,
    )
    seen: list[str] = []
    replies: list[str] = []

    def execute(command: str) -> str:
        seen.append(command)
        return f"done:{command}"

    def reply(msg: IncomingMessage, text: str) -> None:
        replies.append(text)

    bridge = RemoteControlBridge(cfg=cfg, execute=execute, reply=reply, post_to_main=None)
    bridge.handle_incoming(IncomingMessage(text="遥控 启动常驻", open_id="ou_ok", chat_type="p2p"))
    assert seen == [CMD_START]
    assert replies == ["done:start"]


def test_status_text() -> None:
    text = status_text(running=True, dry_run=False, orders_paused=True)
    assert "运行中" in text
    assert "真实下单" in text
    assert "已暂停" in text
