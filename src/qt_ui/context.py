"""Qt 共享应用上下文：配置、后台工人、事件总线、日志桥。"""

from __future__ import annotations

import copy
import threading
import time
from pathlib import Path
from typing import Any, Callable

from loguru import logger
from PySide6.QtCore import QObject, Signal

from src.kernel.events import Event, EventBus
from src.qt_ui.widgets.bot_worker import BotWorker
from src.trader.quote_feed import QuoteFeed
from src.utils.config_assemble import load_runtime_config, save_runtime_config
from src.utils.log_center import CHANNEL_ACTION, CHANNEL_RUN, CHANNEL_SYSTEM, channel_of
from src.utils.paths import project_root
from src.utils.ui_log import ui_sink_filter
from src.utils.workspace_paths import WorkspacePaths
from src.utils.workspace_ports import LogPort
from src.risk.limits_view import RiskLimitsView
from src.risk.sizing_policy import SizingPolicy

# 同一条日志在窗口内重复出现就只留第一条，避免 10 秒一次的柜台刷新把日志刷满。
LOG_DEDUPE_WINDOW_SEC = 600.0
LOG_DEDUPE_MAX_KEYS = 512


class QtBridge(QObject):
    """后台线程 -> 主线程的唯一通道。绝不让后台直接碰控件。"""

    log_line = Signal(str)
    # 第二条参数是日志类别（system/run/action），给日志中心的分类筛选用。
    log_record = Signal(str, str)
    event = Signal(str, object)
    task_done = Signal(str, object)
    call_requested = Signal(object)


class AppContext:
    """跨页面共享状态；页面只依赖这里，不互相拿控件。"""

    def __init__(self, root: Path | None = None, cfg: dict[str, Any] | None = None) -> None:
        self.root_dir = Path(root) if root is not None else project_root()
        self.config_path = self.root_dir / "config" / "config.yaml"
        from src.utils.config_loader import ensure_runtime_layout

        ensure_runtime_layout()
        self.cfg: dict[str, Any] = copy.deepcopy(cfg) if cfg is not None else load_runtime_config()
        logs_sub = str(self.cfg.get("logging", {}).get("dir", "logs") or "logs")
        self.paths = WorkspacePaths.from_root(self.root_dir, logs_subdir=logs_sub)
        self.log_port = LogPort(self.paths)
        self.log_port.setup(level="INFO")
        self.bridge = QtBridge()
        self._log_sink_id: int | None = None
        self._log_lock = threading.Lock()
        self._log_seen: dict[str, float] = {}
        self._log_skipped: dict[str, int] = {}
        self._attach_log_sink()

        self.worker = BotWorker()
        self.events = EventBus()
        # 多页面共享行情：交易台/常驻注册 CTP 行情源，图表页只读并追加订阅。
        self.quote_feed = QuoteFeed()
        # 交易台自己登录的柜台连接（接管常驻连接时为空）：启动常驻前要先确认，
        # 否则同一账号会有两条登录，柜台会踢掉其中一条。
        self.desk_session: Any = None
        self.desk_session_closer: Callable[[], str] | None = None
        # 交易台正在执行「连接登录」后台任务（此时 session.phase 可能仍是 idle）。
        self.desk_login_busy = False
        # 历史回测页「把条件同步到策略优化页」的临时中转；优化页 on_show 取走即清空。
        self.research_prefill: dict[str, Any] = {}
        self.research_busy = ""
        self.prep_busy = False
        self.closing = False
        self.thread_pool: Any = None
        # 飞书遥控：由主窗口注入「执行指令」回调；保存配置或启停时刷新长连接。
        self._remote_execute: Callable[[str], str] | None = None
        self.bridge.call_requested.connect(self._run_callable)

    def _attach_log_sink(self) -> None:
        """把 loguru 的每条日志转成 Qt 信号；格式保持简洁。

        先走 ui_sink_filter：拉 K 线、对账通过等过程明细只进文件；
        扫描解说仅在文案变化时（bind ui=True）上窗口，避免同一根 15 分钟 K
        被扫描间隔反复刷屏，看起来像「没播报」。
        """

        def _sink(message: Any) -> None:
            try:
                text = str(message).rstrip()
                record = getattr(message, "record", None)
                raw = str(record["message"]) if record is not None else text
                level = str(record["level"].name) if record is not None else ""
                channel = channel_of(record) if record is not None else CHANNEL_ACTION
                # 扫描解说一旦判定「文案变了」就强制上屏，不被 10 分钟去重吞掉。
                extra = (record.get("extra") if record is not None else None) or {}
                force_show = extra.get("ui") is True
                if level in {"WARNING", "ERROR", "CRITICAL"} or force_show:
                    # 警告/错误、以及新的扫描解说：每次都保留。
                    if force_show:
                        with self._log_lock:
                            self._log_skipped.pop(f"{level}|{raw}", None)
                            self._log_seen[f"{level}|{raw}"] = time.monotonic()
                    self.bridge.log_line.emit(text)
                    self.bridge.log_record.emit(text, channel)
                else:
                    self._emit_log_line(text, f"{level}|{raw}", channel)
            except Exception:  # noqa: BLE001 - 窗口销毁后丢弃
                pass

        self._log_sink_id = logger.add(
            _sink,
            level="INFO",
            format="{time:HH:mm:ss} | {level:<7} | {message}",
            filter=ui_sink_filter,
        )

    def _emit_log_line(self, line: str, key: str, channel: str = CHANNEL_ACTION) -> None:
        """同一条内容短时间内重复出现只保留第一次；被省略的次数会标在再次出现的行尾。"""
        now = time.monotonic()
        with self._log_lock:
            if len(self._log_seen) > LOG_DEDUPE_MAX_KEYS:
                cutoff = now - LOG_DEDUPE_WINDOW_SEC
                self._log_seen = {
                    name: stamp for name, stamp in self._log_seen.items() if stamp >= cutoff
                }
                if len(self._log_seen) > LOG_DEDUPE_MAX_KEYS:
                    self._log_seen.clear()
                    self._log_skipped.clear()
            seen_at = self._log_seen.get(key)
            if seen_at is not None and now - seen_at < LOG_DEDUPE_WINDOW_SEC:
                self._log_skipped[key] = self._log_skipped.get(key, 0) + 1
                return
            skipped = self._log_skipped.pop(key, 0)
            self._log_seen[key] = now
        if skipped:
            line = f"{line}（此前相同内容已省略 {skipped} 次）"
        self.bridge.log_line.emit(line)
        self.bridge.log_record.emit(line, channel)

    def detach_log_sink(self) -> None:
        if self._log_sink_id is not None:
            try:
                logger.remove(self._log_sink_id)
            except ValueError:
                pass
            self._log_sink_id = None

    def _run_callable(self, func: object) -> None:
        if callable(func):
            try:
                func()
            except Exception as exc:  # noqa: BLE001
                logger.exception("主线程回调异常: {}", exc)

    def post_to_main(self, func: Callable[[], None]) -> None:
        """后台线程安全地排一个主线程回调。"""
        self.bridge.call_requested.emit(func)

    def emit_log(self, text: str, channel: str = CHANNEL_RUN) -> None:
        line = str(text)
        self._emit_log_line(line, line, channel)

    def subscribe_event(self, name: str, handler: Callable[[Event], None]) -> None:
        def _forward(event: Event) -> None:
            self.bridge.event.emit(str(event.name), dict(event.data))

        self.events.subscribe(name, _forward)

    def clone_cfg(self) -> dict[str, Any]:
        return copy.deepcopy(self.cfg)

    def risk_limits(self) -> RiskLimitsView:
        """日亏/间隔/次数：页面只经此读，不直读 risk 裸键。"""
        return RiskLimitsView.from_cfg(self.cfg)

    def sizing_policy(self, leg: dict[str, Any] | None = None) -> SizingPolicy:
        """仓位口径（可含腿覆盖）。"""
        return SizingPolicy.from_cfg(self.cfg, leg=leg)

    def last_alert(self) -> dict[str, Any] | None:
        """最近一条告警：共用 ops.last_alert，页内不解析 alerts.jsonl。"""
        try:
            from src.ops.alerts import last_alert as _last

            limits = self.risk_limits()
            return _last(self.root_dir, max_daily_loss=float(limits.max_daily_loss or 0))
        except Exception:  # noqa: BLE001
            return None

    def reload(self) -> dict[str, Any]:
        # 测试或首次运行时还没有落盘文件：保留内存里的同一份，避免回退到示例配置。
        if self.config_path.exists():
            self.cfg = load_runtime_config(self.config_path)
        return copy.deepcopy(self.cfg)

    def save(self, cfg: dict[str, Any] | None = None) -> Path:
        target = copy.deepcopy(cfg if cfg is not None else self.cfg)
        path = save_runtime_config(target, self.config_path)
        self.cfg = target
        self.emit_log(f"配置已保存: {path}", CHANNEL_SYSTEM)
        self.refresh_remote_control()
        return path

    def set_remote_execute(self, fn: Callable[[str], str] | None) -> None:
        """主窗口注入遥控执行函数后立刻按当前配置启停长连接。"""
        self._remote_execute = fn
        self.refresh_remote_control()

    def refresh_remote_control(self) -> None:
        """按 runtime.remote_control 启停飞书长连接；失败只记日志。"""
        try:
            from src.ops.remote_control import configure_remote_control, shutdown_remote_control

            if self._remote_execute is None:
                shutdown_remote_control()
                return
            parsed = configure_remote_control(
                self.cfg,
                execute=self._remote_execute,
                post_to_main=self.post_to_main,
            )
            if parsed.problem:
                self.emit_log(f"飞书遥控：{parsed.problem}", CHANNEL_SYSTEM)
            elif parsed.enabled:
                self.emit_log(
                    f"飞书遥控已开启（前缀「{parsed.command_prefix}」，白名单 {len(parsed.allow_open_ids)} 人）",
                    CHANNEL_SYSTEM,
                )
            # 关闭时不刷窗口，避免每次保存配置都冒一句。
        except Exception as exc:  # noqa: BLE001
            logger.exception("刷新飞书遥控失败: {}", exc)

    def start_bot(self, cfg: dict[str, Any], on_stopped: Callable[[], None] | None = None) -> None:
        # 把常驻成交/柜台更新桥到界面总线，账户分析无需只靠 10 秒轮询。
        self.worker.start(cfg, on_stopped, ui_events=self.events)

    def desk_login_block_reason(self) -> str:
        """交易台自己还登着柜台或正在登录时返回提示；只是接管常驻连接不算重复登录。"""
        trader = self.desk_session
        busy = bool(self.desk_login_busy)
        if trader is None and not busy:
            return ""
        session = getattr(getattr(trader, "gateway", None), "session", None)
        phase = str(getattr(session, "phase", "") or "").strip().lower()
        # 连接刚点下时 phase 还是 idle，但后台登录任务已经开始；
        # 仅凭 phase 放行会让常驻和交易台同时登录同一真实账号。
        if phase in {"", "idle"} and not busy:
            return ""
        user = str(getattr(getattr(trader, "settings", None), "user_id", "") or "").strip()
        account = f"（{user}）" if user else ""
        if busy and phase in {"", "idle"}:
            return f"交易台正在登录柜台{account}。同一账号开两条连接，柜台会踢掉先登录的那条。"
        return f"交易台还登着柜台{account}。同一账号开两条连接，柜台会踢掉先登录的那条。"

    def release_desk_session(self) -> str:
        """让交易台断开它自己那条连接；接管常驻的连接不归这里管。

        返回空字符串表示已断开；非空表示暂时断不了（页面正等柜台回应），
        调用方应放弃启动，别硬开第二条连接。
        """
        closer = self.desk_session_closer
        if callable(closer):
            reason = str(closer() or "")
            if reason:
                return reason
        else:
            trader = self.desk_session
            if trader is not None:
                try:
                    trader.shutdown()
                except Exception as exc:  # noqa: BLE001 - 断开失败也要继续启动常驻
                    logger.warning("断开交易台连接失败: {}", exc)
        self.desk_session = None
        self.desk_login_busy = False
        return ""

    def stop_bot(self, *, wait: bool = False) -> bool:
        return self.worker.stop(wait=wait)

    @property
    def running(self) -> bool:
        return bool(self.worker.running)

    def thread_count(self) -> int:
        return threading.active_count()

    def memory_text(self) -> str:
        try:
            import psutil

            process = psutil.Process()
            used = process.memory_info().rss / (1024 * 1024)
            total = psutil.virtual_memory().total / (1024 * 1024)
            return f"内存 {used:.0f}/{total:.0f} MB"
        except Exception:  # noqa: BLE001
            return "内存 -"
