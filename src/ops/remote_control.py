"""
飞书遥控收指令（与告警外发独立）。

功能：本机界面常开时，经飞书自建应用长连接接收「遥控 停止/启动常驻/状态」，
      校验白名单与口令前缀后，投递到 Qt 主线程执行；默认关闭。
原理：群 Webhook 只能外发；收指令用企业自建应用 + 长连接（本机主动连出，
      不必公网端口）。协议层可缺 SDK 时降级；指令解析/鉴权不依赖网络。
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from loguru import logger

# 三句固定指令；解析后给桥接层用英文码，方便单测与以后换通道。
CMD_STOP = "stop"
CMD_START = "start"
CMD_STATUS = "status"

_CMD_ALIASES: dict[str, str] = {
    "停止常驻": CMD_STOP,
    "停止": CMD_STOP,
    "stop": CMD_STOP,
    "启动常驻": CMD_START,
    "启动": CMD_START,
    "start": CMD_START,
    "状态": CMD_STATUS,
    "status": CMD_STATUS,
}

# 配置示例/首次开通时常见占位，不算真正白名单；收到消息时回执提示抄 open_id。
_PLACEHOLDER_OPEN_IDS = frozenset(
    {
        "ou_pending",
        "ou_xxx",
        "ou_your_open_id",
        "your_open_id",
        "请填写",
        "填写你的open_id",
    }
)


@dataclass(frozen=True)
class RemoteControlConfig:
    """runtime.remote_control。写错或未就绪时 enabled=False 并给人话 problem。"""

    enabled: bool = False
    provider: str = "feishu"
    app_id: str = ""
    app_secret: str = ""
    app_secret_env: str = "FEISHU_APP_SECRET"
    allow_open_ids: tuple[str, ...] = ()
    command_prefix: str = "遥控"
    allowed_chats: tuple[str, ...] = ("p2p",)
    rate_limit_per_minute: int = 6
    problem: str = ""

    @classmethod
    def from_cfg(cls, cfg: dict[str, Any] | None) -> RemoteControlConfig:
        """读配置；默认全关。密钥优先环境变量，不写进日志。"""
        runtime = (cfg or {}).get("runtime") or {}
        box = runtime.get("remote_control") or {}
        if not isinstance(box, dict):
            return cls(problem="runtime.remote_control 不是映射，已按关闭处理")

        enabled_raw = box.get("enabled", False)
        if isinstance(enabled_raw, str):
            enabled = enabled_raw.strip().lower() in {"1", "true", "yes", "on"}
        else:
            enabled = bool(enabled_raw)

        provider = str(box.get("provider") or "feishu").strip().lower() or "feishu"
        app_id = str(box.get("app_id") or "").strip()
        env_name = str(box.get("app_secret_env") or "FEISHU_APP_SECRET").strip() or "FEISHU_APP_SECRET"
        secret_inline = str(box.get("app_secret") or "").strip()
        secret = (os.environ.get(env_name) or "").strip() or secret_inline

        allow_ids = _as_str_tuple(box.get("allow_open_ids"))
        prefix = str(box.get("command_prefix") or "遥控").strip() or "遥控"
        chats = _as_str_tuple(box.get("allowed_chats")) or ("p2p",)
        try:
            rate = int(box.get("rate_limit_per_minute", 6))
        except (TypeError, ValueError):
            rate = 6
        rate = max(0, rate)

        problem = ""
        if not enabled:
            return cls(
                enabled=False,
                provider=provider,
                app_id=app_id,
                app_secret=secret,
                app_secret_env=env_name,
                allow_open_ids=allow_ids,
                command_prefix=prefix,
                allowed_chats=chats,
                rate_limit_per_minute=rate,
                problem="",
            )
        if provider != "feishu":
            problem = f"不支持的 remote_control.provider={provider}，已按关闭处理"
        elif not app_id:
            problem = "已打开飞书遥控但未填 app_id，已按关闭处理"
        elif not secret:
            problem = (
                f"已打开飞书遥控但未读到密钥（环境变量 {env_name} 或 app_secret），已按关闭处理"
            )
        elif not allow_ids:
            problem = "已打开飞书遥控但 allow_open_ids 为空（拒绝所有人），已按关闭处理"

        return cls(
            enabled=bool(enabled and not problem),
            provider=provider,
            app_id=app_id,
            app_secret=secret,
            app_secret_env=env_name,
            allow_open_ids=allow_ids,
            command_prefix=prefix,
            allowed_chats=chats,
            rate_limit_per_minute=rate,
            problem=problem,
        )


def _as_str_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        text = value.strip()
        return (text,) if text else ()
    if isinstance(value, (list, tuple)):
        out: list[str] = []
        for item in value:
            text = str(item or "").strip()
            if text:
                out.append(text)
        return tuple(out)
    return ()


@dataclass(frozen=True)
class IncomingMessage:
    """一条外来遥控消息（协议层填好，与飞书字段解耦）。"""

    text: str
    open_id: str
    chat_type: str = "p2p"  # p2p / group
    chat_id: str = ""
    message_id: str = ""


@dataclass(frozen=True)
class AuthResult:
    """鉴权结果。ok 时 command 为 stop/start/status。"""

    ok: bool
    command: str = ""
    reason: str = ""
    reply: bool = False  # True=可回一句人话（合法用户写错指令）；False=只记本地日志


def parse_command(text: str, *, prefix: str = "遥控") -> str | None:
    """从正文解析指令码。必须是「前缀 + 空格 + 别名」。"""
    raw = str(text or "").strip()
    head = str(prefix or "遥控").strip() or "遥控"
    if not raw.startswith(head):
        return None
    after = raw[len(head) :]
    # 前缀后面必须先有空白，避免「遥控停止常驻」这种粘在一起也生效。
    if not after or not after[0].isspace():
        return None
    rest = after.strip()
    if not rest:
        return None
    # 去掉 @机器人 残留的多余空白
    key = " ".join(rest.split())
    return _CMD_ALIASES.get(key) or _CMD_ALIASES.get(key.lower())


class RateLimiter:
    """按 open_id 的滑动窗口限流。"""

    def __init__(self, per_minute: int) -> None:
        self.per_minute = max(0, int(per_minute))
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, open_id: str) -> bool:
        if self.per_minute <= 0:
            return True
        key = str(open_id or "").strip() or "?"
        now = time.monotonic()
        with self._lock:
            box = self._hits.setdefault(key, deque())
            while box and now - box[0] > 60.0:
                box.popleft()
            if len(box) >= self.per_minute:
                return False
            box.append(now)
            return True


def authorize(msg: IncomingMessage, cfg: RemoteControlConfig, limiter: RateLimiter) -> AuthResult:
    """白名单 + 会话类型 + 前缀指令 + 限流。"""
    if not cfg.enabled:
        return AuthResult(ok=False, reason="遥控未启用")

    open_id = str(msg.open_id or "").strip()
    allow_raw = {str(x).strip() for x in cfg.allow_open_ids if str(x).strip()}
    allow_real = allow_raw - _PLACEHOLDER_OPEN_IDS
    if open_id not in allow_real:
        # 完整 open_id 进日志；若白名单仍是占位符，回一句方便用户抄到配置页。
        if allow_raw and not allow_real:
            tip = open_id or "(空，请确认应用能读到发送者 open_id)"
            return AuthResult(
                ok=False,
                reason=(
                    f"白名单还是占位符。请把下面 open_id 填进配置页白名单后保存："
                    f"{tip}"
                ),
                reply=True,
            )
        return AuthResult(ok=False, reason="非白名单用户", reply=False)

    chat = str(msg.chat_type or "").strip().lower() or "p2p"
    allowed = {str(x).strip().lower() for x in cfg.allowed_chats}
    if chat not in allowed:
        return AuthResult(ok=False, reason=f"不允许的会话类型 {chat}", reply=True)

    if not limiter.allow(open_id):
        return AuthResult(ok=False, reason="超过每分钟指令次数", reply=True)

    command = parse_command(msg.text, prefix=cfg.command_prefix)
    if command is None:
        return AuthResult(
            ok=False,
            reason=f"无法识别指令。请发「{cfg.command_prefix} 停止常驻 / 启动常驻 / 状态」",
            reply=True,
        )
    return AuthResult(ok=True, command=command)


# ── 桥接：校验后调 UI 回调 ──────────────────────────────────────────

ExecuteFn = Callable[[str], str]  # command -> 回执文案
ReplyFn = Callable[[IncomingMessage, str], None]


@dataclass
class RemoteControlBridge:
    """收消息 → 鉴权 → 主线程执行 → 回执。协议线程只调用 handle_incoming。"""

    cfg: RemoteControlConfig
    execute: ExecuteFn
    reply: ReplyFn | None = None
    post_to_main: Callable[[Callable[[], None]], None] | None = None
    limiter: RateLimiter = field(init=False)

    def __post_init__(self) -> None:
        self.limiter = RateLimiter(self.cfg.rate_limit_per_minute)

    def handle_incoming(self, msg: IncomingMessage) -> None:
        """协议层收到明文消息后调用；异常全部吃掉，不影响扫描。"""
        try:
            auth = authorize(msg, self.cfg, self.limiter)
            if not auth.ok:
                # 完整打出 open_id，方便首次配置白名单（通讯录接口被平台拒绝时也能抄）。
                logger.info(
                    "飞书遥控忽略 | {} | open_id={}",
                    auth.reason,
                    msg.open_id or "(空)",
                )
                if auth.reply and self.reply is not None:
                    self._safe_reply(msg, auth.reason)
                return

            def _run() -> None:
                try:
                    text = self.execute(auth.command)
                except Exception as exc:  # noqa: BLE001
                    logger.exception("飞书遥控执行失败: {}", exc)
                    text = f"执行失败：{exc}"
                # 飞书回话可能被 21001 拦住；本机日志必须先打出结果，否则像「没执行」。
                logger.info("飞书遥控已执行 {} → {}", auth.command, text)
                self._safe_reply(msg, text)

            if self.post_to_main is not None:
                self.post_to_main(_run)
            else:
                _run()
        except Exception as exc:  # noqa: BLE001
            logger.exception("飞书遥控处理异常: {}", exc)

    def _safe_reply(self, msg: IncomingMessage, text: str) -> None:
        if self.reply is None:
            return
        try:
            self.reply(msg, text)
        except Exception as exc:  # noqa: BLE001
            logger.warning("飞书遥控回执失败: {}", exc)


# ── 进程级单例启停 ──────────────────────────────────────────────────

_bridge_lock = threading.Lock()
_bridge: RemoteControlBridge | None = None
_transport: Any = None


def status_text(*, running: bool, dry_run: bool, orders_paused: bool) -> str:
    """状态指令的固定回执格式。"""
    run_bit = "常驻：运行中" if running else "常驻：已停止"
    dry_bit = "模拟：开" if dry_run else "模拟：关（真实下单）"
    pause_bit = "开新仓：已暂停" if orders_paused else "开新仓：允许"
    return f"{run_bit}；{dry_bit}；{pause_bit}"


def configure_remote_control(
    cfg: dict[str, Any] | None,
    *,
    execute: ExecuteFn | None = None,
    post_to_main: Callable[[Callable[[], None]], None] | None = None,
) -> RemoteControlConfig:
    """按配置启停长连接。execute/post_to_main 在界面里注入。"""
    global _bridge, _transport
    parsed = RemoteControlConfig.from_cfg(cfg)
    with _bridge_lock:
        _stop_transport_locked()
        _bridge = None
        if parsed.problem:
            logger.warning("飞书遥控：{}", parsed.problem)
            return parsed
        if not parsed.enabled:
            logger.debug("飞书遥控：关闭")
            return parsed
        if execute is None:
            logger.warning("飞书遥控：已启用但未注入执行回调，不启动长连接")
            return RemoteControlConfig(
                enabled=False,
                provider=parsed.provider,
                app_id=parsed.app_id,
                app_secret_env=parsed.app_secret_env,
                allow_open_ids=parsed.allow_open_ids,
                command_prefix=parsed.command_prefix,
                allowed_chats=parsed.allowed_chats,
                rate_limit_per_minute=parsed.rate_limit_per_minute,
                problem="缺少执行回调",
            )

        from src.ops.feishu_remote import FeishuRemoteTransport, lark_available

        if not lark_available():
            msg = (
                "飞书遥控需要可选依赖 lark-oapi（pip install lark-oapi）。"
                "未安装则只解析配置，不收指令。"
            )
            logger.warning(msg)
            return RemoteControlConfig(
                enabled=False,
                provider=parsed.provider,
                app_id=parsed.app_id,
                app_secret_env=parsed.app_secret_env,
                allow_open_ids=parsed.allow_open_ids,
                command_prefix=parsed.command_prefix,
                allowed_chats=parsed.allowed_chats,
                rate_limit_per_minute=parsed.rate_limit_per_minute,
                problem=msg,
            )

        transport = FeishuRemoteTransport(parsed)

        def _reply(msg: IncomingMessage, text: str) -> None:
            transport.reply(msg, text)

        bridge = RemoteControlBridge(
            cfg=parsed,
            execute=execute,
            reply=_reply,
            post_to_main=post_to_main,
        )
        transport.set_handler(bridge.handle_incoming)
        try:
            transport.start()
        except Exception as exc:  # noqa: BLE001
            logger.exception("飞书遥控长连接启动失败: {}", exc)
            return RemoteControlConfig(
                enabled=False,
                provider=parsed.provider,
                app_id=parsed.app_id,
                app_secret_env=parsed.app_secret_env,
                allow_open_ids=parsed.allow_open_ids,
                command_prefix=parsed.command_prefix,
                allowed_chats=parsed.allowed_chats,
                rate_limit_per_minute=parsed.rate_limit_per_minute,
                problem=f"长连接启动失败：{exc}",
            )
        _bridge = bridge
        _transport = transport
        allow_raw = {str(x).strip() for x in parsed.allow_open_ids if str(x).strip()}
        allow_real = allow_raw - _PLACEHOLDER_OPEN_IDS
        if allow_raw and not allow_real:
            logger.warning(
                "飞书遥控白名单仍是占位符（如 ou_pending）。"
                "请先私聊发「{} 状态」，把回执/日志里的 open_id 填进白名单后再保存。",
                parsed.command_prefix,
            )
        logger.info(
            "飞书遥控已启动 | app_id={}… | 白名单 {} 人（有效 {}）| 前缀「{}」",
            parsed.app_id[:8],
            len(parsed.allow_open_ids),
            len(allow_real),
            parsed.command_prefix,
        )
        return parsed


def shutdown_remote_control() -> None:
    """程序退出时断开长连接。"""
    global _bridge, _transport
    with _bridge_lock:
        _stop_transport_locked()
        _bridge = None


def _stop_transport_locked() -> None:
    global _transport
    transport = _transport
    _transport = None
    if transport is None:
        return
    try:
        transport.stop()
    except Exception as exc:  # noqa: BLE001
        logger.warning("飞书遥控停止异常: {}", exc)


def active_bridge() -> RemoteControlBridge | None:
    """测试或诊断用。"""
    return _bridge
