"""
告警外发（多通道：飞书 / 钉钉 / Server酱 / PushPlus / 邮件 SMTP）。

功能：把熔断、断线、对账差异这类必须人看到的事，推到手机上的飞书/钉钉群或微信。
原理：只入队不阻塞调用方；后台单线程 POST/IMAP，5 秒超时、失败重试 1 次；
     同一条 code 每小时限流；任何异常都降级成本地日志，不影响扫描线程。
     默认关闭（runtime.alerts.external=off），密钥只存本地配置，日志不打印。

配置示例（YAML）:
    runtime:
      alerts:
        external: channels          # channels / webhook / off
        min_level: error
        rate_limit_per_hour: 10
        channels:
          - kind: feishu
            url: https://open.feishu.cn/open-apis/bot/v2/hook/xxx
          - kind: dingtalk
            url: https://oapi.dingtalk.com/robot/send?access_token=xxx
          - kind: serverchan
            key: SCT123456Tabcdefghijk
          - kind: pushplus
            token: abcdefghijklmnop
          - kind: email
            smtp_host: smtp.qq.com
            smtp_port: 465
            smtp_user: xxx@qq.com
            smtp_pass: xxxxxx            # SMTP 授权码
            smtp_use_tls: true
            smtp_from: xxx@qq.com
            smtp_to:
              - xxx@163.com

老格式 webhook 仍可用（向后兼容）：
    runtime:
      alerts:
        external: webhook
        webhook:
          kind: feishu
          url: https://...
"""

from __future__ import annotations

import json
import smtplib
import ssl
import threading
import time
from collections.abc import Callable
from collections import deque
from dataclasses import dataclass
from email.mime.text import MIMEText
from email.header import Header
from queue import Empty, Full, Queue
from typing import Any
from urllib import parse as urlparse
from urllib import request

from loguru import logger

QUEUE_SIZE = 200
RETRY_TIMES = 1
RETRY_SLEEP_SEC = 0.5
RATE_WINDOW_SEC = 3600.0
_LEVEL_ORDER = {"warning": 1, "error": 2}

# ── 支持的通道 kind 集合 ──────────────────────────────────────────
_SUPPORTED_CHANNELS = {"feishu", "dingtalk", "serverchan", "pushplus", "email"}


def _is_https_url(url: str) -> bool:
    """只接受 https:// 开头的合法 URL。空、无 scheme、非 https、无 host、host 含空白都拒。"""
    if not url:
        return False
    try:
        parsed = urlparse.urlparse(str(url).strip())
    except Exception:  # noqa: BLE001
        return False
    if parsed.scheme.lower() != "https":
        return False
    netloc = parsed.netloc
    if not netloc:
        return False
    # netloc 里不允许任何空白（防止 "https://exa mple.test" 这种畸形）
    if any(ch.isspace() for ch in netloc):
        return False
    return True


@dataclass(frozen=True)
class ChannelConfig:
    """单个外发通道配置。kind 决定哪些字段必须有。"""

    kind: str = "feishu"
    url: str = ""
    timeout_sec: float = 5.0
    # Server酱
    serverchan_key: str = ""
    # PushPlus
    pushplus_token: str = ""
    # 邮件 SMTP
    smtp_host: str = ""
    smtp_port: int = 465
    smtp_user: str = ""
    smtp_pass: str = ""
    smtp_use_tls: bool = True
    smtp_from: str = ""
    smtp_to: tuple[str, ...] = ()

    @property
    def name(self) -> str:
        """给日志看的短名字。"""
        if self.kind == "email":
            host = self.smtp_host.split(".")[0] if self.smtp_host else "?"
            return f"email:{host}"
        if self.kind in ("serverchan",):
            return f"{self.kind}:{self.serverchan_key[:6] if self.serverchan_key else ''}"
        if self.kind in ("pushplus",):
            return f"{self.kind}:{self.pushplus_token[:6] if self.pushplus_token else ''}"
        # feishu / dingtalk — 从 url 里摘域名
        try:
            netloc = urlparse.urlparse(self.url).netloc or "?"
            domain = netloc.split(":")[0].split(".")[0]
        except Exception:  # noqa: BLE001
            domain = "?"
        return f"{self.kind}:{domain}"

    def is_valid(self) -> bool:
        """最低有效校验——不抛错，只是能不能发。

        第二阶段 #6：feishu/dingtalk 的 url 强制 https，拒绝 file:/http:/ftp:/javascript: 等协议。
        """
        k = self.kind
        if k in ("feishu", "dingtalk"):
            return _is_https_url(self.url)
        if k == "serverchan":
            return bool(self.serverchan_key)
        if k == "pushplus":
            return bool(self.pushplus_token)
        if k == "email":
            return bool(self.smtp_host and self.smtp_user and self.smtp_pass and self.smtp_to)
        return False


@dataclass(frozen=True)
class NotifyConfig:
    """告警外发配置。problem 非空表示配置有问题、已按关闭处理。"""

    enabled: bool = False
    min_level: str = "error"
    rate_limit_per_hour: int = 10
    channels: tuple[ChannelConfig, ...] = ()
    problem: str = ""

    # 向后兼容老字段——老 webhook 格式仍可读
    @property
    def webhook(self) -> ChannelConfig:
        """兼容旧代码只读 cfg.webhook.kind/url/timeout_sec。"""
        return self.channels[0] if self.channels else ChannelConfig()

    @classmethod
    def from_cfg(cls, cfg: dict[str, Any] | None) -> NotifyConfig:
        """读 runtime.alerts。写错任何一项都只关闭外发，不抛异常。"""
        runtime = (cfg or {}).get("runtime") or {}
        alerts = runtime.get("alerts") or {}
        if not isinstance(alerts, dict):
            return cls(problem="runtime.alerts 不是映射，已按关闭处理")
        channels = _parse_channels(alerts)
        external = str(alerts.get("external") or "off").strip().lower()
        min_level = str(alerts.get("min_level") or "error").strip().lower()
        if min_level not in _LEVEL_ORDER:
            min_level = "error"
        try:
            rate = int(alerts.get("rate_limit_per_hour", 10))
        except (TypeError, ValueError):
            rate = 10
        rate = max(rate, 0)

        problem = ""
        if external == "off":
            channels = ()
        elif external == "webhook":
            # 老格式——从 alerts.webhook 读
            hook = alerts.get("webhook") or {}
            if not isinstance(hook, dict):
                hook = {}
            channels = tuple(_parse_webhook_channel(hook))
        elif external == "channels":
            # 新格式——channels 列表已在 _parse_channels 里处理
            if not channels:
                problem = "external=channels 但 channels 列表为空或全部无效"
        else:
            problem = f"不支持的 external={external}，已按关闭处理"
            channels = ()

        if channels and not problem:
            enabled = True
        elif not channels:
            enabled = False
        else:
            enabled = False

        return cls(
            enabled=enabled,
            min_level=min_level,
            rate_limit_per_hour=rate,
            channels=channels,
            problem=problem,
        )


def _parse_webhook_channel(hook: dict[str, Any]) -> list[ChannelConfig]:
    """老 webhook 格式 → 单通道列表。"""
    kind = str(hook.get("kind") or "feishu").strip().lower()
    url = str(hook.get("url") or "").strip()
    try:
        timeout = float(hook.get("timeout_sec", 5) or 5)
    except (TypeError, ValueError):
        timeout = 5.0
    timeout = min(max(timeout, 1.0), 30.0)
    if kind not in ("feishu", "dingtalk") or not url:
        return []
    ch = ChannelConfig(kind=kind, url=url, timeout_sec=timeout)
    # 老格式同样走 https 校验（第二阶段 #6）
    return [ch] if ch.is_valid() else []


def _parse_channels(alerts: dict[str, Any]) -> tuple[ChannelConfig, ...]:
    """新 channels 列表格式。"""
    raw = alerts.get("channels")
    if not isinstance(raw, list):
        return ()
    result: list[ChannelConfig] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        ch = _parse_one_channel(item)
        if ch.is_valid():
            result.append(ch)
    return tuple(result)


def _parse_one_channel(raw: dict[str, Any]) -> ChannelConfig:
    """解析单个通道条目。"""
    kind = str(raw.get("kind") or "").strip().lower()
    try:
        timeout = float(raw.get("timeout_sec", 5) or 5)
    except (TypeError, ValueError):
        timeout = 5.0
    timeout = min(max(timeout, 1.0), 30.0)

    if kind in ("feishu", "dingtalk"):
        return ChannelConfig(
            kind=kind,
            url=str(raw.get("url") or "").strip(),
            timeout_sec=timeout,
        )
    if kind == "serverchan":
        return ChannelConfig(
            kind="serverchan",
            serverchan_key=str(raw.get("key") or raw.get("sct_key") or "").strip(),
            timeout_sec=timeout,
        )
    if kind == "pushplus":
        return ChannelConfig(
            kind="pushplus",
            pushplus_token=str(raw.get("token") or raw.get("push_token") or "").strip(),
            timeout_sec=timeout,
        )
    if kind == "email":
        to_raw = raw.get("smtp_to") or raw.get("to") or []
        if isinstance(to_raw, str):
            to_list = [s.strip() for s in to_raw.split(",") if s.strip()]
        elif isinstance(to_raw, list):
            to_list = [str(t).strip() for t in to_raw if str(t).strip()]
        else:
            to_list = []
        use_tls = bool(raw.get("smtp_use_tls", raw.get("use_tls", True)))
        try:
            port = int(raw.get("smtp_port", raw.get("port", 465)) or 465)
        except (TypeError, ValueError):
            port = 465
        return ChannelConfig(
            kind="email",
            smtp_host=str(raw.get("smtp_host") or raw.get("host") or "").strip(),
            smtp_port=port,
            smtp_user=str(raw.get("smtp_user") or raw.get("user") or "").strip(),
            smtp_pass=str(raw.get("smtp_pass") or raw.get("password") or "").strip(),
            smtp_use_tls=use_tls,
            smtp_from=str(raw.get("smtp_from") or raw.get("from") or "").strip(),
            smtp_to=tuple(to_list),
            timeout_sec=timeout,
        )
    # 未知 kind 返回空（调用方会判 is_valid=False）
    return ChannelConfig(kind=kind or "unknown", timeout_sec=timeout)


class _State:
    """模块级运行状态；单线程消费、测试可重置。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.cfg = NotifyConfig()
        self.queue: Queue[dict[str, Any]] | None = None
        self.worker: threading.Thread | None = None
        self.stop = threading.Event()
        self.sent_at: dict[str, deque[float]] = {}
        # 分通道计数
        self.channel_stats: dict[str, dict[str, int]] = {}
        self.dropped = 0

    def _ensure_ch(self, name: str) -> dict[str, int]:
        if name not in self.channel_stats:
            self.channel_stats[name] = {"sent": 0, "failed": 0}
        return self.channel_stats[name]


_state = _State()


def configure(cfg: dict[str, Any] | None) -> NotifyConfig:
    """启动时调用一次；不调用就等于关闭。"""
    parsed = NotifyConfig.from_cfg(cfg)
    _state.cfg = parsed
    if parsed.problem:
        logger.warning("告警外发已关闭：{}", parsed.problem)
    elif parsed.enabled:
        names = [ch.name for ch in parsed.channels]
        logger.info(
            "告警外发已开启：通道={}, 级别≥{}, 同 code 每小时最多 {} 条",
            names, parsed.min_level, parsed.rate_limit_per_hour,
        )
    return parsed


def current_config() -> NotifyConfig:
    return _state.cfg


_failure_hook: Callable[[], None] | None = None


def set_failure_hook(hook: Callable[[], None] | None) -> None:
    """失败时补一条本地告警的回调；由 alerts 注册，避免 notify 反向导入。"""
    global _failure_hook
    _failure_hook = hook


def send_text(text: str, cfg: dict[str, Any] | None = None) -> bool:
    """
    把一段普通文字发到已经打开的通知通道。

    复盘推送走这里：它不是熔断告警，所以不受「只发 error」限制。
    通道没开、地址是空的，就返回 False，不抛错。
    传入 cfg 时按这份配置现读通道，窗口没启动常驻也能发。
    """
    try:
        parsed = NotifyConfig.from_cfg(cfg) if cfg is not None else _state.cfg
        if not parsed.enabled or not parsed.channels:
            return False
        body = str(text or "").strip()
        if not body:
            return False
        # 飞书/钉钉机器人若设了关键词，正文必须带上 Auto-Trading。
        if "[Auto-Trading]" not in body:
            body = "[Auto-Trading] " + body
        any_ok = False
        for ch in parsed.channels:
            if not ch.is_valid():
                continue
            if _deliver_one(ch, body):
                any_ok = True
        return any_ok
    except Exception:  # noqa: BLE001 - 推送失败不能打断复盘
        logger.exception("通知通道发送失败")
        return False


def notify(row: dict[str, Any]) -> bool:
    """
    把一条已写入 alerts.jsonl 的告警放进外发队列。

    返回是否真的排队。永远不抛异常、不等待网络，主流程只花一次入队的时间。
    """
    try:
        cfg = _state.cfg
        if not cfg.enabled or not cfg.channels:
            return False
        code = str(row.get("code") or "")
        if not code or code == "notify_failed":
            return False
        level = str(row.get("level") or "warning").strip().lower()
        if _LEVEL_ORDER.get(level, 0) < _LEVEL_ORDER.get(cfg.min_level, 2):
            return False
        if _rate_limited(code):
            return False
        # 队列里只放 text；通道配置从 _state.cfg 里取，避免每个 channel 都序列化进队列
        _enqueue({"text": _format(row), "code": code})
        return True
    except Exception:  # noqa: BLE001
        logger.exception("告警外发入队失败")
        return False


def _format(row: dict[str, Any]) -> str:
    """外发正文。界面看得到 code 和短 run_id 就够定位。

    开头硬标 [Auto-Trading] 是为了过飞书/钉钉机器人的关键词校验——
    用户在后台配置了关键词后，每条外发必须命中否则返回业务错误码。
    """
    level = str(row.get("level") or "warning")
    code = str(row.get("code") or "")
    message = str(row.get("message") or "")
    run_id = str(row.get("run_id") or "")
    head = f"[Auto-Trading] 【{level}】{code}"
    if run_id:
        head += f" [{run_id[-6:]}]"
    stamp = str(row.get("ts") or "")
    return f"{head}\n{message}\n{stamp}".strip()


def _rate_limited(code: str) -> bool:
    """同一 code 一小时内最多 rate_limit_per_hour 条；0 表示不限。"""
    limit = _state.cfg.rate_limit_per_hour
    if limit <= 0:
        return False
    now = time.time()
    marks = _state.sent_at.setdefault(code, deque())
    while marks and now - marks[0] > RATE_WINDOW_SEC:
        marks.popleft()
    if len(marks) >= limit:
        logger.debug("告警 {} 超过每小时 {} 条，本次只记本地", code, limit)
        return True
    marks.append(now)
    return False


def _ensure_worker() -> Queue[dict[str, Any]]:
    """首次入队时启一个后台线程；已有队列就复用。"""
    with _state.lock:
        if _state.queue is None:
            _state.queue = Queue(maxsize=QUEUE_SIZE)
        if _state.worker is None or not _state.worker.is_alive():
            _state.stop = threading.Event()
            _state.worker = threading.Thread(
                target=_loop,
                args=(_state.queue, _state.stop),
                name="alert-notify",
                daemon=True,
            )
            _state.worker.start()
        return _state.queue


def _enqueue(item: dict[str, Any]) -> None:
    """队列满时丢最旧的一条，绝不阻塞调用方。"""
    queue = _ensure_worker()
    try:
        queue.put_nowait(item)
        return
    except Full:
        pass
    try:
        queue.get_nowait()
        queue.task_done()
        _state.dropped += 1
    except Empty:
        pass
    try:
        queue.put_nowait(item)
    except Full:
        _state.dropped += 1


def _loop(queue: Queue[dict[str, Any]], stop: threading.Event) -> None:
    """后台消费。单条失败只记日志，不让线程退出。"""
    while not stop.is_set():
        try:
            item = queue.get(timeout=0.5)
        except Empty:
            continue
        try:
            _deliver(item)
        except Exception:  # noqa: BLE001
            logger.exception("告警外发线程异常，继续下一条")
        finally:
            queue.task_done()


def _deliver(item: dict[str, Any]) -> None:
    """遍历所有 channel 逐条发；每条独立计数。"""
    cfg = _state.cfg
    if not cfg.enabled or not cfg.channels:
        return
    text = str(item.get("text") or "")
    any_failed = False
    for ch in cfg.channels:
        if not ch.is_valid():
            continue
        ok = _deliver_one(ch, text)
        stats = _state._ensure_ch(ch.name)
        if ok:
            stats["sent"] += 1
        else:
            stats["failed"] += 1
            any_failed = True
    if any_failed:
        try:
            if _failure_hook is not None:
                _failure_hook()
        except Exception:  # noqa: BLE001
            logger.exception("写 notify_failed 告警失败")


def _deliver_one(ch: ChannelConfig, text: str) -> bool:
    """单通道发送 + 重试。"""
    sender = _SENDERS.get(ch.kind)
    if sender is None:
        logger.warning("未知通道 kind={}，跳过", ch.kind)
        return False
    for attempt in range(RETRY_TIMES + 1):
        try:
            if sender(ch, text, ch.timeout_sec):
                return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("{} 发送失败（第 {} 次）: {}", ch.name, attempt + 1, exc)
        if attempt < RETRY_TIMES:
            time.sleep(RETRY_SLEEP_SEC)
    logger.warning("{} 发送失败，已重试 {} 次", ch.name, RETRY_TIMES)
    return False


# ══════════════════════════════════════════════════════════════════
# 通道发送实现（全部模块级，不依赖 notify.py 内部状态，单通道可测）
# ══════════════════════════════════════════════════════════════════


def _send_feishu(ch: ChannelConfig, text: str, timeout: float) -> bool:
    """飞书机器人 webhook（text 类型）。返回 True 表示 HTTP 200 + code=0。

    注意：通过模块级 _post_json 调用，保证测试 monkeypatch 能拦截到。
    """
    payload = {"msg_type": "text", "content": {"text": text}}
    return _post_json(ch.url, payload, timeout)


def _send_dingtalk(ch: ChannelConfig, text: str, timeout: float) -> bool:
    """钉钉机器人 webhook。返回 True 表示 errcode=0。"""
    payload = {"msgtype": "text", "text": {"content": text}}
    return _post_json_200_or_biz_ok(ch.url, payload, timeout, ok_keys=("errcode",))


def _send_serverchan(ch: ChannelConfig, text: str, timeout: float) -> bool:
    """Server酱（微信推送）。GET 到 https://sctapi.ftqq.com/{key}.send。"""
    url = f"https://sctapi.ftqq.com/{ch.serverchan_key}.send"
    params = urlparse.urlencode({"title": "Auto-Trading 告警", "desp": text})
    data = params.encode("utf-8")
    req = request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(4096)
        parsed = json.loads(body.decode("utf-8") or "{}")
        return int(parsed.get("code", -1)) == 0
    except Exception:  # noqa: BLE001
        return False


def _send_pushplus(ch: ChannelConfig, text: str, timeout: float) -> bool:
    """PushPlus（微信推送）。POST JSON 到 https://www.pushplus.plus/send。
    PushPlus 成功码是 code=200（不是 0）。"""
    url = "https://www.pushplus.plus/send"
    payload = {
        "token": ch.pushplus_token,
        "title": "Auto-Trading 告警",
        "content": text,
        "template": "txt",
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = request.Request(
        url, data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            body = resp.read(4096)
        if not (200 <= status < 300):
            return False
        try:
            parsed = json.loads(body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            return True  # 非 JSON——HTTP 200 就算 ok
        # PushPlus 成功 code=200；400/500 表示错误
        if isinstance(parsed, dict) and isinstance(parsed.get("code"), int):
            return int(parsed["code"]) == 200
        return True
    except Exception:  # noqa: BLE001
        return False


def _send_email(ch: ChannelConfig, text: str, timeout: float) -> bool:
    """SMTP 邮件。SMTP_SSL（465）或 STARTTLS（587），都用标准库。"""
    msg = MIMEText(text, "plain", "utf-8")
    msg["Subject"] = Header("Auto-Trading 告警", "utf-8")
    msg["From"] = ch.smtp_from or ch.smtp_user
    msg["To"] = ", ".join(ch.smtp_to)
    try:
        ctx = ssl.create_default_context()
        if ch.smtp_use_tls and ch.smtp_port == 465:
            # SMTP_SSL（隐式 TLS，465 端口）
            with smtplib.SMTP_SSL(ch.smtp_host, ch.smtp_port, timeout=timeout, context=ctx) as smtp:
                smtp.login(ch.smtp_user, ch.smtp_pass)
                smtp.sendmail(msg["From"], list(ch.smtp_to), msg.as_string())
        else:
            # STARTTLS（显式升级，587 端口）或无 TLS（25 端口）
            with smtplib.SMTP(ch.smtp_host, ch.smtp_port, timeout=timeout) as smtp:
                smtp.ehlo()
                if ch.smtp_use_tls:
                    smtp.starttls(context=ctx)
                    smtp.ehlo()
                smtp.login(ch.smtp_user, ch.smtp_pass)
                smtp.sendmail(msg["From"], list(ch.smtp_to), msg.as_string())
        return True
    except Exception:  # noqa: BLE001
        return False


# 通道 kind → 发送函数映射
_SENDERS: dict[str, Callable[[ChannelConfig, str, float], bool]] = {
    "feishu": _send_feishu,
    "dingtalk": _send_dingtalk,
    "serverchan": _send_serverchan,
    "pushplus": _send_pushplus,
    "email": _send_email,
}


# ── HTTP POST 工具 ────────────────────────────────────────────────


def _redact_url(url: str) -> str:
    """从完整 webhook URL 里只摘域名前缀，用于失败日志脱敏。

    例：https://open.feishu.cn/open-apis/bot/v2/hook/xxxx → open
        https://oapi.dingtalk.com/robot/send?access_token=yyyy → oapi
    解析失败就返回 "(bad-url)"，不把原值写进日志。
    """
    try:
        netloc = urlparse.urlparse(str(url)).netloc or ""
        host = netloc.split(":")[0]
        return host.split(".")[0] or "?"
    except Exception:  # noqa: BLE001
        return "?"


def _post_json_200_or_biz_ok(
    url: str,
    payload: dict[str, Any],
    timeout: float,
    ok_keys: tuple[str, ...] = ("code", "StatusCode"),
) -> bool:
    """POST JSON → HTTP 2xx + 业务 code=0（飞书/DingTalk 用不同键名）。"""
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    redacted = _redact_url(url)
    try:
        with request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            body = resp.read(4096)
    except Exception as exc:  # noqa: BLE001
        logger.debug("HTTP POST {} 异常: {}", redacted, exc)
        return False
    if not (200 <= status < 300):
        return False
    try:
        parsed = json.loads(body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return True  # 非 JSON 响应——HTTP 200 就算 ok
    if not isinstance(parsed, dict):
        return True
    for key in ok_keys:
        val = parsed.get(key)
        if isinstance(val, int) and val != 0:
            logger.warning("{} 返回业务错误 {}={}", redacted, key, val)
            return False
    return True


# ── 向后兼容层：老代码和老测试 monkeypatch 用 _post_json ──────────


def _post_json(url: str, payload: dict[str, Any], timeout: float) -> bool:
    """兼容旧 API——被测试 monkeypatch。内部指向飞书路径。"""
    return _post_json_200_or_biz_ok(url, payload, timeout)


# ── 公共 API ──────────────────────────────────────────────────────


def stats() -> dict[str, Any]:
    """分通道计数 + 总 dropped + 总 sent/failed（向后兼容）。"""
    ch = {name: dict(v) for name, v in _state.channel_stats.items()}
    total_sent = sum(v["sent"] for v in ch.values())
    total_failed = sum(v["failed"] for v in ch.values())
    return {
        "channels": ch,
        "dropped": _state.dropped,
        "sent": total_sent,          # 向后兼容老代码
        "failed": total_failed,       # 向后兼容老代码
        "total_sent": total_sent,
        "total_failed": total_failed,
    }


def reset(queue_size: int = QUEUE_SIZE) -> None:
    """测试用：停掉后台线程、清空限流与计数。"""
    with _state.lock:
        _state.stop.set()
        _state.cfg = NotifyConfig()
        _state.queue = Queue(maxsize=queue_size)
        _state.worker = None
        _state.sent_at.clear()
        _state.channel_stats.clear()
        _state.dropped = 0
