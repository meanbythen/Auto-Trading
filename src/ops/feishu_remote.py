"""
飞书自建应用：长连接收消息 + 应用身份回执。

功能：把飞书 im.message.receive_v1 转成 IncomingMessage；用 im/v1/messages 回一句。
原理：依赖可选包 lark-oapi；未安装时 lark_available()=False，上层不启动桥。
      长连接在后台守护线程里 cli.start()；stop 时断开 WS 并 join 线程，
      避免双连接（飞书集群模式只随机推一条，旧连接会吃掉消息却无人处理）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from collections.abc import Callable
from typing import Any

from loguru import logger

from src.ops.remote_control import IncomingMessage, RemoteControlConfig

Handler = Callable[[IncomingMessage], None]

# 飞书正文里常见的 @ 机器人标签，去掉后再认「遥控 …」
_AT_TAG = re.compile(r"<at[^>]*>.*?</at>", re.IGNORECASE | re.DOTALL)
_AT_USER = re.compile(r"@_user_\d+")

# SDK 在正常关连接（code 1000）时仍会 logger.error；过滤掉这条，避免终端吓人。
_LARK_BENIGN_CLOSE = re.compile(
    r"receive message loop exit.*(?:1000\s*\(OK\)|ConnectionClosedOK|sent 1000)",
    re.IGNORECASE,
)


def _is_benign_ws_close(exc: BaseException | None) -> bool:
    """主动断线或双方 1000 正常关闭，不算故障。"""
    if exc is None:
        return False
    if isinstance(exc, asyncio.CancelledError):
        return True
    name = type(exc).__name__
    if name in {"ConnectionClosedOK", "ConnectionClosed"}:
        return True
    text = str(exc)
    return "1000 (OK)" in text or "ConnectionClosedOK" in text


def _retrieve_task_exception(task: asyncio.Task[Any]) -> None:
    """取走已结束任务的异常，避免 asyncio 打印 Task exception was never retrieved。"""
    if not task.done() or task.cancelled():
        return
    try:
        exc = task.exception()
    except (asyncio.CancelledError, asyncio.InvalidStateError):
        return
    if exc is not None and not _is_benign_ws_close(exc):
        logger.debug("飞书 WS 任务结束异常: {}: {}", type(exc).__name__, exc)


async def _drain_loop_tasks(*, current: asyncio.Task[Any] | None = None) -> None:
    """取消未完成任务并取走所有异常，收干净关闭残留。"""
    me = current or asyncio.current_task()
    tasks = [t for t in asyncio.all_tasks() if t is not me]
    for task in tasks:
        if task.done():
            _retrieve_task_exception(task)
        else:
            task.cancel()
    pending = [t for t in tasks if not t.done()]
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    for task in tasks:
        _retrieve_task_exception(task)


class _LarkBenignCloseFilter(logging.Filter):
    """丢掉飞书 SDK 对正常关闭（1000 OK）的 ERROR 行。"""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001
            return True
        if _LARK_BENIGN_CLOSE.search(msg):
            return False
        return True


def _install_lark_benign_close_filter() -> None:
    """给 Lark 标准日志装一次过滤器（可重复调用）。"""
    lark_logger = logging.getLogger("Lark")
    marker = "_at_benign_close_filter"
    if getattr(lark_logger, marker, False):
        return
    lark_logger.addFilter(_LarkBenignCloseFilter())
    setattr(lark_logger, marker, True)


def lark_available() -> bool:
    """是否装了飞书官方 Python SDK。"""
    try:
        import lark_oapi  # noqa: F401
    except ImportError:
        return False
    return True


def _extract_text(content: str) -> str:
    """飞书 text 消息 content 是 JSON 字符串：{"text":"..."}。"""
    raw = str(content or "").strip()
    if not raw:
        return ""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        text = raw
    else:
        if isinstance(payload, dict):
            text = str(payload.get("text") or "").strip()
        else:
            text = raw
    text = _AT_TAG.sub(" ", text)
    text = _AT_USER.sub(" ", text)
    return " ".join(text.split())


def _message_from_event(data: Any) -> IncomingMessage | None:
    """从 SDK 事件对象抽出 IncomingMessage；结构不对返回 None。"""
    try:
        event = getattr(data, "event", None) or data
        message = getattr(event, "message", None)
        sender = getattr(event, "sender", None)
        if message is None:
            logger.info("飞书遥控收到事件但无 message 字段，已忽略")
            return None
        sender_id = getattr(sender, "sender_id", None) if sender is not None else None
        open_id = ""
        if sender_id is not None:
            open_id = str(getattr(sender_id, "open_id", "") or "").strip()
            if not open_id:
                open_id = str(getattr(sender_id, "user_id", "") or "").strip()
        chat_type = str(getattr(message, "chat_type", "") or "p2p").strip().lower() or "p2p"
        if chat_type in {"private", "user"}:
            chat_type = "p2p"
        msg_type = str(getattr(message, "message_type", "") or "").strip().lower()
        if msg_type and msg_type != "text":
            logger.info("飞书遥控忽略非文本消息 type={}", msg_type)
            return None
        text = _extract_text(str(getattr(message, "content", "") or ""))
        if not text:
            logger.info("飞书遥控收到空文本，已忽略 open_id={}", open_id or "(空)")
            return None
        return IncomingMessage(
            text=text,
            open_id=open_id,
            chat_type=chat_type,
            chat_id=str(getattr(message, "chat_id", "") or ""),
            message_id=str(getattr(message, "message_id", "") or ""),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("飞书遥控解析事件失败: {}", exc)
        return None


class FeishuRemoteTransport:
    """长连接客户端封装。同一时刻只应有一个实例在跑。"""

    def __init__(self, cfg: RemoteControlConfig) -> None:
        self.cfg = cfg
        self._handler: Handler | None = None
        self._thread: threading.Thread | None = None
        self._client: Any = None
        self._api: Any = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop = threading.Event()

    def set_handler(self, handler: Handler) -> None:
        self._handler = handler

    def start(self) -> None:
        if not lark_available():
            raise RuntimeError("未安装 lark-oapi")
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="FeishuRemoteWS",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        """断开长连接并等待线程结束，避免飞书仍向旧连接推消息。"""
        self._stop.set()
        _install_lark_benign_close_filter()
        loop = self._loop
        client = self._client
        if loop is not None and client is not None and loop.is_running():
            try:
                fut = asyncio.run_coroutine_threadsafe(self._async_shutdown(client), loop)
                fut.result(timeout=5.0)
            except Exception as exc:  # noqa: BLE001
                logger.debug("飞书长连接异步关闭: {}", exc)
            try:
                loop.call_soon_threadsafe(loop.stop)
            except Exception:  # noqa: BLE001
                pass
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=8.0)
            if thread.is_alive():
                logger.warning("飞书遥控长连接线程 8 秒内未退出")
        self._client = None
        self._loop = None
        self._thread = None

    async def _async_shutdown(self, client: Any) -> None:
        # 只断 WS、关重连；不要在这里 cancel 掉 start() 里的 _select，
        # 否则 CancelledError 会冒出线程被当成「崩溃未捕获」。真正收尾在 _run finally。
        try:
            client._auto_reconnect = False
        except Exception:  # noqa: BLE001
            pass
        disconnect = getattr(client, "_disconnect", None)
        if callable(disconnect):
            try:
                await disconnect()
            except Exception:  # noqa: BLE001
                pass
        # 给 SDK 的 _receive_message_loop 一点时间走完 except 并 raise，再取走异常。
        await asyncio.sleep(0.05)
        await _drain_loop_tasks()

    def reply(self, msg: IncomingMessage, text: str) -> None:
        """以应用身份往原会话回一句话。失败只记日志。"""
        body = str(text or "").strip()
        if not body:
            return
        if not lark_available():
            return
        try:
            import lark_oapi as lark
            from lark_oapi.api.im.v1 import (
                CreateMessageRequest,
                CreateMessageRequestBody,
            )
        except ImportError:
            return

        if self._api is None:
            self._api = (
                lark.Client.builder()
                .app_id(self.cfg.app_id)
                .app_secret(self.cfg.app_secret)
                .build()
            )
        receive_id = str(msg.chat_id or "").strip() or str(msg.open_id or "").strip()
        id_type = "chat_id" if str(msg.chat_id or "").strip() else "open_id"
        if not receive_id:
            logger.warning("飞书遥控回执缺少 chat_id/open_id")
            return
        request = (
            CreateMessageRequest.builder()
            .receive_id_type(id_type)
            .request_body(
                CreateMessageRequestBody.builder()
                .receive_id(receive_id)
                .msg_type("text")
                .content(json.dumps({"text": body}, ensure_ascii=False))
                .build()
            )
            .build()
        )
        try:
            resp = self._api.im.v1.message.create(request)
            ok = True
            if resp is not None and hasattr(resp, "success"):
                try:
                    ok = bool(resp.success())
                except Exception:  # noqa: BLE001
                    ok = True
            if not ok:
                code = getattr(resp, "code", "")
                msg_txt = getattr(resp, "msg", "")
                logger.warning("飞书遥控回执失败 code={} msg={}", code, msg_txt)
                if str(code) == "21001" or "platform policy" in str(msg_txt).lower():
                    logger.warning(
                        "飞书禁止本应用换取发消息凭证(21001)。"
                        "请到开放平台：开通 send_as_bot → 创建并发布版本（或用测试企业免审）；"
                        "指令仍可执行，只是飞书里暂时回不了话。看本地日志即可。"
                    )
            else:
                logger.info("飞书遥控已回执 → {}", receive_id[:16])
        except Exception as exc:  # noqa: BLE001
            err = str(exc)
            logger.warning("飞书遥控回执异常: {}", err)
            if "21001" in err or "platform policy" in err.lower():
                logger.warning(
                    "飞书禁止本应用换取发消息凭证(21001)，飞书里回不了话。"
                    "若开放平台显示「正式应用@豆包账号」，请改用手机号/邮箱登录的飞书账号，"
                    "在企业或「测试企业」里新建应用并换 App ID/密钥；重置旧 Secret 通常无效。"
                    "本机指令是否生效请看上一条「飞书遥控已执行」日志。"
                )

    def _run(self) -> None:
        # lark_oapi.ws.client 模块级 loop 在 import 时绑定；为本线程新建并写回，
        # 避免与 Qt 主循环冲突，也避免双连接时互相改 loop。
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            import lark_oapi.ws.client as lark_ws_client

            lark_ws_client.loop = loop
        except Exception as exc:  # noqa: BLE001
            logger.warning("无法替换飞书 WS 事件循环: {}", exc)

        import lark_oapi as lark

        def on_message(data: Any) -> None:
            logger.info("飞书遥控收到消息事件")
            if self._stop.is_set():
                return
            incoming = _message_from_event(data)
            if incoming is None:
                return
            logger.info(
                "飞书遥控解析成功 | chat={} | open_id={} | 正文={!r}",
                incoming.chat_type,
                incoming.open_id or "(空)",
                incoming.text[:80],
            )
            handler = self._handler
            if handler is None:
                return
            try:
                handler(incoming)
            except Exception as exc:  # noqa: BLE001
                logger.exception("飞书遥控回调异常: {}", exc)

        def on_message_v1(data: Any) -> None:
            # 少数应用仍订的是 v1.0 事件；结构不同，尽量从 dict 里抠正文。
            logger.info("飞书遥控收到 v1 消息事件")
            try:
                raw = getattr(data, "event", None) or data
                if isinstance(raw, dict):
                    message = raw.get("message") or {}
                    sender = raw.get("sender") or {}
                    sid = sender.get("sender_id") or {}
                    content = message.get("content") or ""
                    incoming = IncomingMessage(
                        text=_extract_text(str(content)),
                        open_id=str(sid.get("open_id") or sid.get("user_id") or ""),
                        chat_type=str(message.get("chat_type") or "p2p"),
                        chat_id=str(message.get("chat_id") or ""),
                        message_id=str(message.get("message_id") or ""),
                    )
                else:
                    incoming = _message_from_event(data)
            except Exception as exc:  # noqa: BLE001
                logger.warning("飞书遥控 v1 事件解析失败: {}", exc)
                return
            if incoming is None or not incoming.text:
                return
            handler = self._handler
            if handler is None:
                return
            try:
                handler(incoming)
            except Exception as exc:  # noqa: BLE001
                logger.exception("飞书遥控 v1 回调异常: {}", exc)

        inner_handler = (
            lark.EventDispatcherHandler.builder("", "")
            .register_p2_im_message_receive_v1(on_message)
            .register_p1_customized_event("im.message.receive_v1", on_message_v1)
            .build()
        )

        class _LoggingHandler:
            """包一层：任何事件先打日志，避免「连上了但平台推了别的类型」时完全静默。"""

            def __init__(self, inner: Any) -> None:
                self._inner = inner

            def _do_without_validation(self, payload: bytes) -> Any:
                try:
                    text = payload.decode("utf-8") if isinstance(payload, (bytes, bytearray)) else str(payload)
                    snippet = text.replace("\n", " ")[:240]
                    logger.info("飞书遥控收到原始事件: {}", snippet)
                except Exception as exc:  # noqa: BLE001
                    logger.info("飞书遥控收到原始事件（解码失败: {}）", exc)
                return self._inner._do_without_validation(payload)

        event_handler = _LoggingHandler(inner_handler)
        _install_lark_benign_close_filter()

        def _loop_exception_handler(_loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
            # 主动关闭时，未取走的 ConnectionClosedOK 只记 debug，不刷默认堆栈。
            exc = context.get("exception")
            if isinstance(exc, BaseException) and self._stop.is_set() and _is_benign_ws_close(exc):
                logger.debug("飞书 WS 关闭残留（已忽略）: {}", context.get("message") or exc)
                return
            if isinstance(exc, BaseException) and _is_benign_ws_close(exc):
                logger.debug("飞书 WS 正常关闭: {}", context.get("message") or exc)
                return
            try:
                asyncio.default_exception_handler(context)
            except Exception:  # noqa: BLE001
                msg = context.get("message") or "飞书事件循环异常"
                logger.warning("{}: {}", msg, exc)

        loop.set_exception_handler(_loop_exception_handler)
        client = lark.ws.Client(
            self.cfg.app_id,
            self.cfg.app_secret,
            event_handler=event_handler,  # type: ignore[arg-type]
            log_level=lark.LogLevel.INFO,
        )
        self._client = client
        logger.info("飞书遥控长连接线程已启动")
        try:
            client.start()
        except asyncio.CancelledError:
            # Python 3.8+ CancelledError 不是 Exception；主动 stop 时属正常。
            if self._stop.is_set():
                logger.info("飞书遥控长连接已断开（程序退出或保存配置时正常）")
            else:
                logger.warning("飞书遥控长连接任务被取消")
        except Exception as exc:  # noqa: BLE001
            # 主动 stop：断开 WS / loop.stop 会带出 ConnectionClosedOK 等，属正常退出。
            if self._stop.is_set() or _is_benign_ws_close(exc):
                logger.info("飞书遥控长连接已断开（程序退出或保存配置时正常）")
            else:
                logger.exception("飞书遥控长连接异常退出: {}", exc)
        finally:
            self._client = None
            try:
                if not loop.is_closed():
                    try:
                        loop.run_until_complete(_drain_loop_tasks())
                    except Exception:  # noqa: BLE001
                        for task in asyncio.all_tasks(loop):
                            if task.done():
                                _retrieve_task_exception(task)
                            else:
                                task.cancel()
                        pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
                        if pending:
                            try:
                                loop.run_until_complete(
                                    asyncio.gather(*pending, return_exceptions=True)
                                )
                            except Exception:  # noqa: BLE001
                                pass
                    loop.close()
            except Exception:  # noqa: BLE001
                pass
            self._loop = None
            logger.info("飞书遥控长连接线程结束")
