"""
后台机器人线程
功能：在独立线程跑 TradingBot，避免卡住图形界面。
原理：daemon 线程 + stop() 分段 sleep，界面可随时请求停止。
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from loguru import logger

from src.scheduler import TradingBot


class BotWorker:
    """包装 TradingBot 的可启停后台工人。"""

    def __init__(self) -> None:
        self.bot: TradingBot | None = None
        self._thread: threading.Thread | None = None
        self._on_stopped: Callable[[], None] | None = None
        # 一点「启动常驻」就记为在跑，不必等主循环真正转起来。
        # 否则开头那一小段里，界面还以为没启动，下单模拟器仍能被点到。
        self._alive = False

    @property
    def running(self) -> bool:
        """是否正在常驻扫描。"""
        return self._alive or bool(self.bot and self.bot.is_running)

    @property
    def is_running(self) -> bool:
        """running 的别名：避免旧代码写成 is_running 时弹出报错并抢到 Python 黑框焦点。"""
        return self.running

    def start(
        self,
        cfg: dict[str, Any],
        on_stopped: Callable[[], None] | None = None,
        *,
        ui_events: Any = None,
    ) -> None:
        """启动常驻扫描。只读预览模式下直接拒绝，避免误连柜台下单。

        ui_events：界面 EventBus；传入后把常驻成交/柜台更新转发过去，供账户分析刷新。
        """
        from src.utils.view_only import enabled as view_only

        if view_only():
            logger.warning("只读预览模式：不启动常驻")
            return
        if self.running:
            logger.warning("机器人已在运行")
            return
        self._on_stopped = on_stopped
        self.bot = TradingBot(cfg)
        attach = getattr(self.bot, "attach_ui_event_bus", None)
        if callable(attach) and ui_events is not None:
            attach(ui_events)
        self._alive = True

        def _run() -> None:
            try:
                assert self.bot is not None
                self.bot.run_forever()
            except Exception as e:  # noqa: BLE001
                logger.exception("机器人线程异常: {}", e)
            finally:
                self._alive = False
                detach = getattr(self.bot, "attach_ui_event_bus", None)
                if callable(detach):
                    try:
                        detach(None)
                    except Exception:  # noqa: BLE001
                        pass
                if self._on_stopped:
                    self._on_stopped()

        self._thread = threading.Thread(target=_run, name="TradingBotWorker", daemon=True)
        self._thread.start()

    def stop(self, *, wait: bool = False, timeout: float = 15.0) -> bool:
        """请求停止；wait=True 时等待线程退出，返回是否已退出。"""
        if self.bot is None:
            return True
        self.bot.stop()
        if not wait:
            return not self.running
        thread = self._thread
        if thread is None or thread is threading.current_thread():
            return True
        thread.join(timeout)
        stopped = not thread.is_alive()
        if not stopped:
            logger.error("后台线程 {} 秒内未退出", timeout)
        return stopped

    def set_orders_paused(self, paused: bool) -> None:
        """只停发单，不停扫描。"""
        if self.bot:
            self.bot.set_orders_paused(paused)

    def confirm_positions_reviewed(self) -> tuple[bool, str]:
        """人工核对持仓后解除遗留委托/发单未知/风控同步失败等熔断。"""
        import traceback
        if self.bot is None:
            return False, "机器人未启动，没有需要解除的熔断。"
        hook = getattr(self.bot, "confirm_positions_reviewed", None)
        if not callable(hook):
            return False, "机器人未实现 confirm_positions_reviewed。"
        try:
            ok, msg = hook()
            return bool(ok), str(msg or "")
        except TypeError as exc:
            # 签名不匹配（比如旧版本 bot 要求 bot_state 参数）：给完整 traceback 方便定位
            tb = traceback.format_exc()
            from loguru import logger
            logger.error("confirm_positions_reviewed 签名不匹配: {}\n{}", exc, tb)
            return False, f"签名不匹配：{exc}（详细见日志）"
        except Exception as exc:  # noqa: BLE001
            tb = traceback.format_exc()
            from loguru import logger
            logger.error("confirm_positions_reviewed 调用失败: {}\n{}", exc, tb)
            return False, f"解除熔断失败：{exc}"

    def sync_risk_limits(self, max_daily_loss: float | None = None) -> None:
        """把配置页刚保存的日亏限额同步给正在跑的机器人。"""
        if self.bot:
            self.bot.sync_risk_limits(max_daily_loss)

    def apply_runtime_config(self, cfg: dict[str, Any]) -> None:
        """配置页保存后，把新参数推给正在跑的机器人。"""
        if self.bot:
            self.bot.apply_runtime_config(cfg)

    def positions_snapshot(self) -> dict[str, dict[str, Any]]:
        """程序账持仓只读副本。"""
        if not self.bot:
            return {}
        return self.bot.positions_snapshot()

    def orders_paused(self) -> bool:
        return bool(self.bot and getattr(self.bot, "orders_paused", False))

    def status_snapshot(self) -> dict[str, Any]:
        if not self.bot:
            return {}
        return self.bot.status_snapshot()

    def run_once(self, cfg: dict[str, Any]) -> bool:
        """
        单次扫描（后台线程）。

        常驻已经在跑时不能再起一套，否则会重复下单。拦住时返回 False。
        """
        from src.utils.view_only import enabled as view_only

        if view_only():
            logger.warning("只读预览模式：不执行单次扫描")
            return False
        if self.running:
            logger.warning("常驻还在跑，不能再开一套试跑")
            return False

        # 和常驻共用同一个 busy 标志：试跑期间连点第二次也会被拦住。
        self._alive = True

        def _run() -> None:
            try:
                bot = TradingBot(cfg)
                bot.do_login()
                bot.scan_once(force=True)
                logger.info("单次扫描完成")
            except Exception as e:  # noqa: BLE001
                logger.exception("单次扫描失败: {}", e)
            finally:
                self._alive = False

        try:
            threading.Thread(target=_run, name="TradingBotOnce", daemon=True).start()
        except Exception:
            self._alive = False
            raise
        return True
