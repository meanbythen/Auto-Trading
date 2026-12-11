"""退出保护标记与冷备守护提醒。

方法挂在 ExitProtectMixin 上，共享状态由 TradingBot 提供；本模块不持有运行状态。
从 runner 按主题切出，行为不变：退出时有仓/挂单落标记，重启先对账再报单。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger

from src.utils.state_store import snapshot_positions


def _now() -> datetime:
    """当前时间。单独放一个函数，测试可以换成固定钟点。"""
    return datetime.now()


class ExitProtectMixin:
    """退出保护：标记文件读写、是否还有敞口、冷备守护动作提醒。"""

    def _unprotected_flag_path(self) -> Path:
        """退出保护标记文件路径。"""
        return self._unprotected_path

    def _load_unprotected_flag(self) -> dict[str, Any] | None:
        """读上次退出留下的持仓标记。文件坏了按「有仓未确认」处理，宁可多拦一轮。"""
        path = self._unprotected_flag_path()
        if not path.exists():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("退出保护标记读不出来，按未对账处理: {}", exc)
            return {"reason": "unreadable", "positions": {}}
        if not isinstance(raw, dict):
            logger.warning("退出保护标记格式不对，按未对账处理: {}", path)
            return {"reason": "unreadable", "positions": {}}
        return raw

    def _clear_unprotected_flag(self) -> None:
        """清掉退出保护标记。"""
        try:
            self._unprotected_flag_path().unlink(missing_ok=True)
        except OSError as exc:  # noqa: BLE001
            logger.warning("清除退出保护标记失败: {}", exc)

    def _open_position_symbols(self) -> list[str]:
        """程序账上还拿着的品种。空仓不在里面。"""
        names: list[str] = []
        for name, pos in (getattr(self.strategy, "positions", {}) or {}).items():
            side = str(getattr(pos, "side", "flat") or "flat")
            volume = int(getattr(pos, "volume", 0) or 0)
            if side != "flat" and volume > 0:
                names.append(str(name))
        return names

    def _held_symbols_all_outside_session(self, now: datetime | None = None) -> bool:
        """每一笔持仓都在自己的休市里。

        生猪没有夜盘，晚上拿着隔夜空仓是正常的，不应当成「退出时没收拾干净」。
        没有持仓，或其中一笔正在交易时段，都返回 False，仍走原来的先对账再报单。
        """
        from src.scheduler.session import in_trading_session
        from src.utils.session_clock import sessions_for_symbol

        names = self._open_position_symbols()
        if not names:
            return False
        moment = now or _now()
        cfg = getattr(self, "cfg", None) or {}
        for name in names:
            sessions = sessions_for_symbol(cfg, name)
            # 时段没写出来时，不敢当成休市。
            if not sessions or in_trading_session(sessions, moment):
                return False
        return True

    def _closed_market_hold_is_normal(self, *, working_orders: bool, now: datetime | None = None) -> bool:
        """只有休市中的持仓、没有未完成委托：这是正常隔夜，不暂停报单。"""
        if working_orders:
            return False
        return self._held_symbols_all_outside_session(now)

    def _release_closed_market_hold(self) -> None:
        """休市扫不了止损时，正常隔夜仓放开报单。

        启动时若品种正在交易，会先暂停，等一轮扫描对完账再恢复。
        若这一轮因为休市直接返回，暂停就会留到下一交易时段。
        这里在「确认没有未完成委托、每笔仓都在自己的休市里」时清掉暂停。
        查询委托失败，或还有正在交易时段的仓，继续暂停。
        """
        if not getattr(self, "_unprotected_resume", False):
            return
        live_working = False
        check = getattr(self.trader, "has_working_order", None)
        if callable(check):
            try:
                live_working = bool(check())
            except Exception as exc:  # noqa: BLE001
                logger.warning("查询未完成委托失败，休市也不放开报单: {}", exc)
                live_working = True
        gateway = getattr(self.trader, "gateway", None)
        if gateway is not None and getattr(gateway, "unknown_working", False):
            live_working = True
        if not self._closed_market_hold_is_normal(working_orders=live_working):
            return
        held = "、".join(self._open_position_symbols())
        self._unprotected_resume = False
        if getattr(self, "_orders_paused", False):
            self.set_orders_paused(False)
        self._clear_unprotected_flag()
        self._record_event("unprotected_released_closed_market", symbols=held)
        logger.warning(
            "持仓 {} 正在休市，这是正常隔夜，恢复报单。回到交易时段再评估止损",
            held,
        )

    def _has_open_position(self) -> bool:
        """程序账上还有没有非空仓。"""
        for pos in (getattr(self.strategy, "positions", {}) or {}).values():
            side = str(getattr(pos, "side", "flat") or "flat")
            volume = int(getattr(pos, "volume", 0) or 0)
            if side != "flat" and volume > 0:
                return True
        return False

    def _has_open_risk(self) -> bool:
        """有持仓或柜台还有没走完的委托，重启后都要先对账。"""
        if self._has_open_position():
            return True
        check = getattr(self.trader, "has_working_order", None)
        if not callable(check):
            return False
        try:
            return bool(check())
        except Exception as exc:  # noqa: BLE001
            logger.warning("查询未完成委托失败，按有挂单处理: {}", exc)
            return True

    def _write_unprotected_flag(self, reason: str) -> None:
        """退出前还有持仓/挂单就落个标记，下次启动先对账再恢复报单。"""
        if not self._has_open_risk():
            self._clear_unprotected_flag()
            return
        check = getattr(self.trader, "has_working_order", None)
        working = bool(check()) if callable(check) else False
        positions = snapshot_positions(self.strategy)
        payload = {
            "at": datetime.now().isoformat(timespec="seconds"),
            "reason": str(reason or ""),
            "positions": positions,
            "working_orders": working,
        }
        try:
            path = self._unprotected_flag_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:  # noqa: BLE001
            logger.warning("写退出保护标记失败: {}", exc)
        self._record_event("exit_with_positions", reason=reason, positions=positions)
        try:
            from src.ops.alerts import emit_alert

            emit_alert(
                "exit_with_positions",
                "退出时仍有持仓或挂单，重启后先对账再交易",
                level="error",
                root=self.root,
            )
        except Exception:  # noqa: BLE001
            logger.exception("写退出持仓告警失败")

    def _check_guardian_actions(self) -> None:
        """
        上次运行如果被冷备守护平过仓，启动时提醒一句。

        启动对账本来就在报单前跑三方核对，这里只负责让人知道「仓不是自己平的」。
        """
        from src.utils.workspace_paths import WorkspacePaths

        paths = getattr(self, "paths", None) or WorkspacePaths.from_root(self.root)
        actions = paths.guardian_actions
        if not actions.exists():
            return
        try:
            if actions.stat().st_mtime <= Path(self.state_path).stat().st_mtime:
                return
            last_row: dict[str, Any] = {}
            for line in actions.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    last_row = json.loads(line)
            stamp = str(last_row.get("ts") or "")
            run_id = str(last_row.get("run_id") or "")
            message = (
                f"冷备守护在 {stamp or '上次运行'} 平过仓"
                f"（主进程 {run_id[-6:]}），已按对账流程先核对柜台"
            )
        except (OSError, json.JSONDecodeError):
            logger.exception("读取冷备守护动作记录失败")
            return
        self._record_event("guardian_flatten_seen", run_id=run_id, ts_guardian=stamp)
        try:
            from src.ops.alerts import emit_alert

            emit_alert("guardian_flatten", message, level="error")
        except Exception:  # noqa: BLE001
            logger.exception("写冷备守护告警失败")
