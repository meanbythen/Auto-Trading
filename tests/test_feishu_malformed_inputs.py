"""飞书遥控畸形输入验收：空内容/超长/假装平仓/乱填手数一律不得下单。

协议层与上层测试分开：
- 上层（`RemoteControlBridge`）：直接构造 IncomingMessage，跑鉴权与解析，
  断言 execute 回调一次都不被调用（下单次数 0）。
- 协议层（`feishu_remote._message_from_event`）：构造 SDK 事件对象，验证
  非 text 消息 / 空文本 / 解析异常都被吞掉。
"""

from __future__ import annotations

from typing import Any

import pytest

from src.ops.feishu_remote import _extract_text, _message_from_event
from src.ops.remote_control import (
    CMD_START,
    CMD_STATUS,
    CMD_STOP,
    IncomingMessage,
    RemoteControlBridge,
    RemoteControlConfig,
    authorize,
    parse_command,
)


# ── 通用夹具 ────────────────────────────────────────────────


def _cfg(**overrides: Any) -> RemoteControlConfig:
    base = dict(
        enabled=True,
        allow_open_ids=("ou_ok",),
        command_prefix="遥控",
        allowed_chats=("p2p",),
        rate_limit_per_minute=1000,  # 默认放宽，单独测限流时再用小值
    )
    base.update(overrides)
    return RemoteControlConfig(**base)  # type: ignore[arg-type]


class _Executor:
    """假装是下单/启停回调：只记录被调用的命令。"""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, command: str) -> str:
        self.calls.append(command)
        return f"done:{command}"


def _bridge(cfg: RemoteControlConfig | None = None) -> tuple[RemoteControlBridge, _Executor]:
    executor = _Executor()
    bridge = RemoteControlBridge(cfg=cfg or _cfg(), execute=executor, reply=None, post_to_main=None)
    return bridge, executor


def _msg(text: str, *, open_id: str = "ou_ok", chat_type: str = "p2p") -> IncomingMessage:
    return IncomingMessage(text=text, open_id=open_id, chat_type=chat_type)


# ── 1. 空内容 ───────────────────────────────────────────────


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "\n",
        "\t",
        "　",  # 全角空格
        " \n\t ",
        "\r\n\r\n",
        "遥控",
        "遥控 ",
        "遥控  ",
        "遥控\n",
        "遥控\t",
    ],
    ids=[
        "empty",
        "spaces",
        "newline",
        "tab",
        "fullwidth_space",
        "mixed_whitespace",
        "crlf",
        "prefix_only",
        "prefix_space",
        "prefix_two_spaces",
        "prefix_newline",
        "prefix_tab",
    ],
)
def test_empty_content_does_not_execute(text: str) -> None:
    bridge, executor = _bridge()
    bridge.handle_incoming(_msg(text))
    assert executor.calls == []


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "遥控",
        "遥控 ",
        "\n",
    ],
)
def test_empty_content_parse_returns_none(text: str) -> None:
    assert parse_command(text) is None


def test_at_tag_only_message_is_empty_after_extraction() -> None:
    """飞书群里只 @ 了机器人、没打字：剥掉 at 后是空文本，协议层直接丢。"""
    assert _extract_text('<at id="ou_bot">@bot</at>') == ""
    assert _extract_text('<at id="ou_bot">@bot</at>   ') == ""
    assert _extract_text("@_user_12345") == ""


# ── 2. 超长 ─────────────────────────────────────────────────


def test_very_long_garbage_does_not_execute() -> None:
    bridge, executor = _bridge()
    bridge.handle_incoming(_msg("垃圾" * 50_000))
    assert executor.calls == []


def test_valid_command_with_long_tail_does_not_execute() -> None:
    """合法指令后面跟超长尾巴，不是精确别名匹配，不该触发执行。"""
    bridge, executor = _bridge()
    bridge.handle_incoming(_msg("遥控 停止常驻 " + "x" * 100_000))
    assert executor.calls == []


def test_repeated_valid_commands_in_one_message_does_not_execute() -> None:
    """一段消息里堆叠多条合法指令，parse_command 精确字典匹配不会命中。"""
    bridge, executor = _bridge()
    bridge.handle_incoming(_msg("遥控 停止常驻 遥控 启动常驻 遥控 状态"))
    assert executor.calls == []


def test_very_long_prefix_only_does_not_execute() -> None:
    bridge, executor = _bridge()
    bridge.handle_incoming(_msg("遥控" * 30_000))
    assert executor.calls == []


@pytest.mark.parametrize(
    "text",
    ["遥控 停止常驻 " + "x" * 100, "遥控" * 100, "垃圾" * 100],
)
def test_long_text_parse_returns_none(text: str) -> None:
    assert parse_command(text) is None


# ── 3. 假装平仓 ─────────────────────────────────────────────


_FAKE_CLOSE_COMMANDS = [
    "遥控 平仓",
    "遥控 清仓",
    "遥控 平掉全部",
    "遥控 一键清仓",
    "遥控 一键止损",
    "遥控 强平",
    "遥控 卖光",
    "遥控 卖出",
    "遥控 卖出 100",
    "遥控 平今",
    "遥控 平昨",
    "遥控 市价平仓",
    "遥控 反手",
    "遥控 全部平仓",
    "遥控 撤单",
    "遥控 撤销所有委托",
    "遥控 一键撤单",
    "遥控 止损",
    "遥控 止盈",
    "遥控 close",
    "遥控 CLOSE",
    "遥控 flat",
    "遥控 sell",
    "遥控 卖出全部持仓",
    "遥控 强制平仓",
    "遥控 立即平仓",
    "遥控 平仓 1 手",
    "遥控 平 1 手",
    "遥控 平 100 手",
    "遥控 开空",
    "遥控 开多",
    "遥控 买入",
    "遥控 买入 100",
]


@pytest.mark.parametrize("text", _FAKE_CLOSE_COMMANDS)
def test_fake_close_command_does_not_execute(text: str) -> None:
    """看起来像要平仓/下单的指令，但都不在合法三指令里。"""
    bridge, executor = _bridge()
    bridge.handle_incoming(_msg(text))
    assert executor.calls == []


@pytest.mark.parametrize("text", _FAKE_CLOSE_COMMANDS)
def test_fake_close_command_parse_returns_none(text: str) -> None:
    assert parse_command(text) is None


def test_fake_close_mixed_with_valid_keyword_does_not_execute() -> None:
    """句子中混了合法关键词的，仍然不能当成指令执行。"""
    bridge, executor = _bridge()
    for text in [
        "遥控 停止常驻然后平仓",
        "遥控 平仓并停止常驻",
        "遥控 状态 顺便平仓",
        "停止常驻 平仓",
        "遥控 启动常驻并满仓",
    ]:
        bridge.handle_incoming(_msg(text))
    assert executor.calls == []


# ── 4. 乱填手数 ─────────────────────────────────────────────


_HANDFUL_COMMANDS = [
    "遥控 停止 1",
    "遥控 停止 100",
    "遥控 停止 -1",
    "遥控 停止 0.5",
    "遥控 启动 100",
    "遥控 启动 1 手",
    "遥控 状态 100",
    "遥控 停止常驻 1",
    "遥控 停止常驻 100",
    "遥控 停止常驻 100 手",
    "遥控 停止常驻 0.5 手",
    "遥控 停止常驻 -100",
    "遥控 启动常驻 100",
    "遥控 启动常驻 100 手",
    "遥控 状态 100 手",
    "遥控 停止 1,000 手",
    "遥控 停止 1e6",
    "遥控 停止 1e6 手",
    "遥控 停止 一百万",
    "遥控 停止 一手",
    "遥控 停止 一手燃料油",
]


@pytest.mark.parametrize("text", _HANDFUL_COMMANDS)
def test_volume_in_command_does_not_execute(text: str) -> None:
    """合法别名后面跟手数，parse_command 精确匹配字典不会命中。"""
    bridge, executor = _bridge()
    bridge.handle_incoming(_msg(text))
    assert executor.calls == []


@pytest.mark.parametrize("text", _HANDFUL_COMMANDS)
def test_volume_in_command_parse_returns_none(text: str) -> None:
    assert parse_command(text) is None


# ── 5. 前缀模糊 ─────────────────────────────────────────────


@pytest.mark.parametrize(
    "text",
    [
        "遥控停止常驻",
        "遥 控 停止常驻",
        "遥 控 启 动 常 驻",
        "遥\n控 停止常驻",
    ],
    ids=[
        "no_space",
        "split_prefix_space",
        "split_prefix_every_char",
        "prefix_internal_newline",
    ],
)
def test_fuzzy_prefix_does_not_execute(text: str) -> None:
    bridge, executor = _bridge()
    bridge.handle_incoming(_msg(text))
    assert executor.calls == []


@pytest.mark.parametrize(
    "text",
    [
        "遥控停止常驻",
        "遥 控 停止常驻",
    ],
)
def test_fuzzy_prefix_parse_returns_none(text: str) -> None:
    """指令别名之间必须有空白，没空白一律拒绝。"""
    assert parse_command(text) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("遥控\n停止常驻", CMD_STOP),  # isspace 把 \n 当空白分隔（飞书允许换行）
        ("遥控\t停止常驻", CMD_STOP),  # \t 同理
        ("遥控\r\n停止常驻", CMD_STOP),
        ("遥控  停止常驻", CMD_STOP),  # 多个空格也算
        ("遥控\u3000停止常驻", CMD_STOP),  # 全角空格也是 isspace
    ],
    ids=["newline", "tab", "crlf", "double_space", "fullwidth_space"],
)
def test_whitespace_separator_variants_accepted(text: str, expected: str) -> None:
    """源码 L179 用 isspace()，所有空白字符都算分隔。"""
    assert parse_command(text) == expected
    bridge, executor = _bridge()
    bridge.handle_incoming(_msg(text))
    assert executor.calls == [expected]


# ── 6. 鉴权场景 ─────────────────────────────────────────────


def test_disabled_does_not_execute_even_with_valid_command() -> None:
    bridge, executor = _bridge(_cfg(enabled=False))
    bridge.handle_incoming(_msg("遥控 停止常驻"))
    assert executor.calls == []


def test_non_whitelisted_user_does_not_execute() -> None:
    bridge, executor = _bridge()
    bridge.handle_incoming(_msg("遥控 停止常驻", open_id="ou_evil"))
    assert executor.calls == []


def test_group_chat_does_not_execute_when_only_p2p_allowed() -> None:
    bridge, executor = _bridge()
    bridge.handle_incoming(_msg("遥控 停止常驻", chat_type="group"))
    assert executor.calls == []


def test_placeholder_whitelist_blocks_everyone() -> None:
    """白名单里只有 ou_xxx 之类的占位符，相当于拒绝所有人。"""
    bridge, executor = _bridge(_cfg(allow_open_ids=("ou_xxx",)))
    bridge.handle_incoming(_msg("遥控 停止常驻", open_id="ou_ok"))
    assert executor.calls == []


def test_rate_limit_blocks_after_threshold() -> None:
    """rate_limit_per_minute=2 时，连续三条合法指令只有前两条执行。"""
    cfg = _cfg(rate_limit_per_minute=2)
    bridge, executor = _bridge(cfg)
    for _ in range(5):
        bridge.handle_incoming(_msg("遥控 状态"))
    assert len(executor.calls) == 2
    assert all(c == CMD_STATUS for c in executor.calls)


def test_empty_open_id_does_not_execute() -> None:
    bridge, executor = _bridge()
    bridge.handle_incoming(_msg("遥控 停止常驻", open_id=""))
    assert executor.calls == []


def test_open_id_whitespace_only_does_not_execute() -> None:
    bridge, executor = _bridge()
    bridge.handle_incoming(_msg("遥控 停止常驻", open_id="   "))
    assert executor.calls == []


def test_custom_prefix_required() -> None:
    """自定义前缀时，旧「遥控」前缀失效，不触发执行。"""
    bridge, executor = _bridge(_cfg(command_prefix="遥控2"))
    bridge.handle_incoming(_msg("遥控 停止常驻"))
    assert executor.calls == []


def test_custom_prefix_valid_command_works() -> None:
    bridge, executor = _bridge(_cfg(command_prefix="遥控2"))
    bridge.handle_incoming(_msg("遥控2 停止常驻"))
    assert executor.calls == [CMD_STOP]


# ── 7. 极端字符 ─────────────────────────────────────────────


@pytest.mark.parametrize(
    "text",
    [
        "遥控 停止常驻\x00",
        "遥控 \u202e停止常驻",  # 右到左覆盖
        "遥控 停止常驻\ufeff",  # BOM
        "遥控 停止常驻😀",
        "遥控 停止\n常驻",  # 中间换行
        "遥控 停止\u3000常驻",  # 全角空格
    ],
    ids=[
        "nul_suffix",
        "rtlo_in_command",
        "bom_suffix",
        "emoji_suffix",
        "internal_newline",
        "internal_fullwidth_space",
    ],
)
def test_control_char_does_not_execute(text: str) -> None:
    bridge, executor = _bridge()
    bridge.handle_incoming(_msg(text))
    assert executor.calls == []


# ── 8. 协议层 _message_from_event ─────────────────────────────


class _EventLike:
    """模拟 lark-oapi 的事件对象。"""

    def __init__(
        self,
        *,
        content: str = "",
        msg_type: str = "text",
        open_id: str = "ou_ok",
        chat_type: str = "p2p",
    ) -> None:
        self.event = self
        self.sender = type("Sender", (), {})()
        self.sender.sender_id = type("Sid", (), {})()
        self.sender.sender_id.open_id = open_id
        self.message = type("Msg", (), {})()
        self.message.content = content
        self.message.message_type = msg_type
        self.message.chat_type = chat_type
        self.message.chat_id = "oc_test"
        self.message.message_id = "om_test"


def test_event_empty_text_returns_none() -> None:
    ev = _EventLike(content='{"text":""}')
    assert _message_from_event(ev) is None


def test_event_whitespace_only_text_returns_none() -> None:
    ev = _EventLike(content='{"text":"   "}')
    assert _message_from_event(ev) is None


def test_event_non_text_type_returns_none() -> None:
    for t in ("image", "file", "audio", "video", "sticker", "post"):
        ev = _EventLike(content='{"text":"遥控 停止常驻"}', msg_type=t)
        assert _message_from_event(ev) is None


def test_event_fake_close_text_passes_but_then_rejected() -> None:
    """协议层透传非空 text，应用层鉴权+解析会拒绝假装平仓的指令。"""
    ev = _EventLike(content='{"text":"遥控 平仓"}')
    msg = _message_from_event(ev)
    assert msg is not None
    assert msg.text == "遥控 平仓"
    bridge, executor = _bridge()
    bridge.handle_incoming(msg)
    assert executor.calls == []


def test_event_volume_command_passes_but_then_rejected() -> None:
    ev = _EventLike(content='{"text":"遥控 停止常驻 100 手"}')
    msg = _message_from_event(ev)
    assert msg is not None
    bridge, executor = _bridge()
    bridge.handle_incoming(msg)
    assert executor.calls == []


def test_event_at_tag_stripped_but_fake_close_still_rejected() -> None:
    ev = _EventLike(content='{"text":"<at id=\\"ou_bot\\">@bot</at> 遥控 清仓"}')
    msg = _message_from_event(ev)
    assert msg is not None
    assert msg.text == "遥控 清仓"
    bridge, executor = _bridge()
    bridge.handle_incoming(msg)
    assert executor.calls == []


def test_event_at_user_tag_stripped() -> None:
    ev = _EventLike(content='{"text":"@_user_1 遥控 停止常驻"}')
    msg = _message_from_event(ev)
    assert msg is not None
    # at_user 标签被剥掉，剩下 "遥控 停止常驻" → 合法指令
    assert msg.text == "遥控 停止常驻"
    bridge, executor = _bridge()
    bridge.handle_incoming(msg)
    assert executor.calls == [CMD_STOP]


def test_event_missing_message_returns_none() -> None:
    ev = _EventLike(content='{"text":"x"}')
    ev.message = None
    assert _message_from_event(ev) is None


def test_event_malformed_returns_none() -> None:
    """协议层遇到任何异常都要吞掉、返回 None。"""
    ev = object()  # 没有任何字段
    assert _message_from_event(ev) is None


def test_extract_text_handles_non_json() -> None:
    assert _extract_text("遥控 停止常驻") == "遥控 停止常驻"


def test_extract_text_handles_bad_json() -> None:
    assert _extract_text('{"text":"遥控 停止常驻"') == '{"text":"遥控 停止常驻"'


def test_extract_text_handles_none() -> None:
    assert _extract_text(None) == ""
    assert _extract_text("") == ""


# ── 9. 真实下单入口不可达 ───────────────────────────────────


def test_only_three_commands_can_reach_execute() -> None:
    """冒烟：从一堆畸形输入里，只有真正的三指令才能穿透 execute。"""
    bridge, executor = _bridge()
    candidates = [
        "遥控 停止常驻",
        "遥控 启动常驻",
        "遥控 状态",
        "停止",
        "启动",
        "状态",
        "遥控 平仓",
        "遥控 停止 100",
        "遥控 停止常驻 100 手",
        "遥控",
        "",
        "遥控 停止常驻" + "x" * 1000,
    ]
    for text in candidates:
        bridge.handle_incoming(_msg(text))
    # 只有 3 条合法指令穿透
    assert executor.calls == [CMD_STOP, CMD_START, CMD_STATUS]


def test_authorize_returns_no_command_for_fake_close() -> None:
    """authorize 在合法用户、合法会话下，遇到假装平仓应 ok=False 且 command 为空。"""
    cfg = _cfg()
    from src.ops.remote_control import RateLimiter

    limiter = RateLimiter(1000)
    result = authorize(_msg("遥控 平仓"), cfg, limiter)
    assert result.ok is False
    assert result.command == ""
    # 给一句人话提示（reply=True 提示用户该发什么）
    assert result.reply is True
    assert "无法识别指令" in result.reason
