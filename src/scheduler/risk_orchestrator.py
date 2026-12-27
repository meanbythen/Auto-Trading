"""P4 拆分：风控编排 + sizing + runtime config + watchdog。

从 runner.py 迁出的方法（22 个）：

Position 查询：
  - _position_for, _symbol_is_flat

Watchdog + protective：
  - _watchdog_snapshot, _on_watchdog_stale, _on_watchdog_resumed
  - _start_watchdog, _stop_watchdog
  - _protective_status

Sizing / 腿配置：
  - sync_risk_limits, _sizer_for, _generic_stop_for, _leg_cfg_for
  - _all_sizers, _leg_flatten_at_close, _refresh_leg_runtime

Runtime config 推送：
  - set_capital, apply_runtime_config

Portfolio cap：
  - _portfolio_cap_position

Dynamic cut / health：
  - _maybe_dynamic_cut, _maybe_check_health

Snapshot / force close：
  - positions_snapshot, note_force_close, status_snapshot

所有方法体保持原样。self.cfg / self.strategy / self.risk / self.sizer
等属性由 Runner __init__ 初始化，Mixin 之间通过 self 共享状态。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from loguru import logger

from src.risk import PositionSizer
from src.strategy import StrategyAction
from src.strategy.generic_stop import GenericStopOverlay
import src.utils.state_store as _state_store


def _safe_last_alert(
    max_daily_loss: float | None = None,
    root: Any = None,
    run_id: str | None = None,
) -> dict[str, Any] | None:
    """读最近一条告警；文件坏了也不要拖垮运行台刷新。限额对不上现在配置的熔断行会删掉。"""
    try:
        from src.ops.alerts import last_alert

        return last_alert(root, max_daily_loss=max_daily_loss, run_id=run_id)
    except Exception:  # noqa: BLE001
        return None


class RiskOrchestratorMixin:
    """风控编排：sizing + runtime 推送 + watchdog + protective + position 查询。"""

    # ── mypy 类属性类型提示（实际在 Runner.__init__ 初始化） ──
    _health_report: dict[str, Any] | None = None
    _watchdog: Any = None

    # ── Position 查询 ──────────────────────────────────

    def _position_for(self, symbol: str) -> Any | None:
        """按品种找程序记账持仓，大小写不敏感。"""
        positions = getattr(self.strategy, "positions", {}) or {}
        if symbol in positions:
            return positions.get(symbol)
        key = next(
            (name for name in positions if str(name).lower() == str(symbol).lower()),
            None,
        )
        return positions.get(key) if key is not None else None

    def _symbol_is_flat(self, symbol: str) -> bool:
        """程序记账里这个品种是不是空仓。有仓就不做启动回溯。"""
        pos = self._position_for(symbol)
        if pos is None:
            return True
        side = str(getattr(pos, "side", "flat") or "flat")
        volume = int(getattr(pos, "volume", 0) or 0)
        return side == "flat" or volume <= 0

    # ── Watchdog + protective ──────────────────────────

    def _watchdog_snapshot(self) -> dict[str, Any]:
        """看门狗要看的运行快照。"""
        from src.utils.session_clock import in_trading_sessions

        return {
            "last_scan_at": self.last_scan_at,
            "has_position": self._has_open_position(),
            "in_session": in_trading_sessions(self.sessions, now=datetime.now()),
            "positions": _state_store.snapshot_positions(self.strategy),
        }

    def _on_watchdog_stale(self, snap: dict[str, Any]) -> None:
        """主循环停摆：停报单、熔断、留标记并告警。"""
        self.set_orders_paused(True)
        self.risk.set_halt("stale_heartbeat", "主循环超过阈值没有心跳，已暂停报单")
        self._write_unprotected_flag("watchdog_stale")
        age = float(snap.get("age_sec") or 0)
        self._record_event("watchdog_stale", age_sec=snap.get("age_sec"))
        try:
            from src.ops.alerts import emit_alert

            emit_alert("heartbeat_stale", f"主循环 {int(age)} 秒没有心跳，已暂停报单", level="error")
        except Exception:  # noqa: BLE001
            logger.exception("写心跳停滞告警失败")

    def _on_watchdog_resumed(self) -> None:
        """看门狗检测到心跳恢复：自动解除 stale_heartbeat 熔断。"""
        try:
            self.risk.clear_halt("stale_heartbeat")
        except Exception:  # noqa: BLE001
            logger.exception("看门狗恢复时清熔断失败")
        # 注意：_unprotected_flag（退出保护标记）仍由 reconcile_ctp 对账成功后清，
        # 那是独立于看门狗熔断的另一条恢复路径。看门狗只负责解冻自己设的 halt。
        try:
            self.set_orders_paused(False)
        except Exception:  # noqa: BLE001
            logger.exception("看门狗恢复时恢复报单失败")
        logger.info("看门狗：心跳恢复，已自动解除 stale_heartbeat 熔断")
        self._record_event("watchdog_resumed")

    def _start_watchdog(self) -> None:
        """启动主循环心跳看门狗。界面关掉也照跑。"""
        if not bool((self.cfg.get("runtime") or {}).get("watchdog_enabled", True)):
            return
        if getattr(self, "_watchdog", None) is not None:
            return
        from src.ops.watchdog import TradingWatchdog

        threshold = self._watchdog_threshold()
        self._watchdog = TradingWatchdog(
            get_snapshot=self._watchdog_snapshot,
            stale_after_sec=threshold,
            on_stale=self._on_watchdog_stale,
            on_resumed=self._on_watchdog_resumed,
        )
        self._watchdog.start()
        self._record_event("watchdog_started", stale_after_sec=threshold)

    def _stop_watchdog(self) -> None:
        """停止看门狗。退出路径里调用，异常不往外抛。"""
        watchdog = getattr(self, "_watchdog", None)
        if watchdog is None:
            return
        try:
            watchdog.stop()
        except Exception:  # noqa: BLE001
            logger.exception("停止看门狗失败")
        finally:
            self._watchdog = None

    def _protective_status(self) -> str:
        """当前有没有柜台原生保护单。CTP 条件单已支持华泰柜台。"""
        try:
            from src.trader.protective import create_protective_adapter

            adapter = getattr(self, "_protective_adapter", None)
            if adapter is None:
                adapter = create_protective_adapter(self.trader)
                self._protective_adapter = adapter
            return "native" if adapter.supported() else "none"
        except Exception as exc:  # noqa: BLE001
            logger.debug("检查柜台保护单失败: {}", exc)
            return "unknown"

    # ── Portfolio cap ──────────────────────────────────

    def _portfolio_cap_position(self, symbol: str, decision: Any) -> Any | None:
        """组合层风控（vn.py PortfolioManager 最小切片）：

        多腿合计单一品种敞口上限检查。默认关闭（max_position_volume=0）。
        如果两条腿（如 DailyBody + Turtle）同时对 lh2703 开仓，
        这里把新开仓量夹到上限内，避免组合级超敞口。

        返回：
            None — 不用限制（上限 0 或 decision 不是开仓动作）
            StrategyDecision — 新的夹仓后的 decision；如果夹到 0 则返回 HOLD
        """
        from src.strategy import StrategyDecision

        limit = self._max_per_symbol_vol
        if limit <= 0:
            return None  # 未开启
        action = getattr(decision, "action", None)
        if action not in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN):
            return None  # 只管开仓，不管平仓
        # 汇总所有腿对这个品种的现有持仓
        positions_attr = getattr(self.strategy, "positions", None)
        current_vol = 0.0
        if isinstance(positions_attr, dict):
            for sym, pos in positions_attr.items():
                if str(sym).lower() != str(symbol).lower():
                    continue
                if isinstance(pos, dict):
                    current_vol += float(pos.get("volume", 0) or 0)
        # 新开仓量（通常 sizer 已经算好了 entry_volume）
        new_vol = float((decision.meta or {}).get("entry_volume", 0) or 0)
        if new_vol <= 0:
            return None
        total = current_vol + new_vol
        if total <= limit:
            return None  # 没超限
        if current_vol >= limit:
            # 已经满了，拒绝开仓
            logger.warning(
                "组合风控：{} 当前持仓 {:.0f} ≥ 上限 {:.0f}，拒绝新{} | 原因: {}",
                symbol,
                current_vol,
                limit,
                "买入" if action == StrategyAction.BUY_OPEN else "卖出",
                decision.reason,
            )

            why = f"组合风控：{symbol} 持仓 {current_vol:.0f} 已达上限 {limit:.0f}"
            note = getattr(self, "_remember_open_refusal", None)
            if callable(note):
                note(symbol, why, str((decision.meta or {}).get("bar_id") or ""))
            return StrategyDecision(
                StrategyAction.HOLD,
                symbol,
                why,
            )
        # 夹仓：把新开仓量夹到 limit - current_vol
        clipped = limit - current_vol
        logger.info(
            "组合风控：{} 开仓量从 {:.0f} 夹到 {:.0f}（现有 {:.0f}，上限 {:.0f}）",
            symbol,
            new_vol,
            clipped,
            current_vol,
            limit,
        )
        new_decision = StrategyDecision(
            action,
            symbol,
            f"{decision.reason} | 组合风控夹仓 {clipped:.0f}",
            stop_price=getattr(decision, "stop_price", None),
            entry_price=getattr(decision, "entry_price", None),
            trigger_price=getattr(decision, "trigger_price", None),
            meta={**(decision.meta or {}), "entry_volume": clipped, "portfolio_clipped": True},
        )
        return new_decision

    # ── Sizing / 腿配置 ────────────────────────────────

    def sync_risk_limits(
        self,
        max_daily_loss: float | None = None,
        min_order_interval_sec: int | None = None,
        max_orders_per_day: int | None = None,
    ) -> None:
        """
        把风控管理页刚保存的限额同步给运行中的风控。

        常驻机器人启动时就把限额固定下来了，之后改配置只改文件不改内存；
        不同步的话机器人会一直按旧限额熔断、界面按新限额删告警。
        日亏/间隔/次数优先读 risk.leg.default，并双写根键，避免旧读法拿到 0。
        """
        from src.risk.limits_view import RiskLimitsView

        if max_daily_loss is None or min_order_interval_sec is None or max_orders_per_day is None:
            view = RiskLimitsView.from_cfg(self.cfg)
            if max_daily_loss is None:
                max_daily_loss = float(view.max_daily_loss)
            if min_order_interval_sec is None:
                min_order_interval_sec = int(view.min_order_interval_sec)
            if max_orders_per_day is None:
                max_orders_per_day = int(view.max_orders_per_day)
        RiskLimitsView.from_values(
            max_daily_loss=float(max_daily_loss),
            min_order_interval_sec=int(min_order_interval_sec),
            max_orders_per_day=int(max_orders_per_day),
        ).apply_to(self.cfg)
        self.risk.set_max_daily_loss(float(max_daily_loss))
        self.risk.set_order_limits(min_order_interval_sec, max_orders_per_day)

    def _sizer_for(self, symbol: str | None) -> PositionSizer | None:
        """按合约取手数计算器；大小写不敏感，找不到退回主腿。"""
        name = str(symbol or "").strip()
        if not name:
            return None
        sizers = getattr(self, "_sizers", None) or {}
        lower = getattr(self, "_sizers_lower", None) or {}
        return sizers.get(name) or lower.get(name.lower())

    def _generic_stop_for(self, symbol: str | None) -> GenericStopOverlay | None:
        """按合约取通用止损；找不到退回主腿。"""
        name = str(symbol or "").strip()
        if not name:
            return None
        stops = getattr(self, "_generic_stops", None) or {}
        lower = getattr(self, "_generic_stops_lower", None) or {}
        return stops.get(name) or lower.get(name.lower())

    def _leg_cfg_for(self, symbol: str | None) -> dict[str, Any] | None:
        name = str(symbol or "").strip()
        if not name:
            return None
        cfgs = getattr(self, "_leg_cfgs", None) or {}
        if name in cfgs:
            return cfgs[name]
        for key, value in cfgs.items():
            if key.lower() == name.lower():
                return value
        return None

    def _all_sizers(self) -> list[PositionSizer]:
        from src.scheduler.sizers import all_sizers

        return all_sizers(self)

    def _leg_flatten_at_close(self, symbol: str | None) -> bool:
        """每条腿可以单独覆盖收盘清仓；腿没写就继承组合全局 strategy.flatten_at_close。

        隔离原则（**不** fallback 到 LegRouter._primary 腿）：
        primary 腿是按品种表顺序挑的，它的 flatten_at_close 不一定代表全局意图。

        查找顺序（腿级优先、保守默认）：
        1. leg_cfg 顶层直接写了 flatten_at_close（腿级显式覆盖）→ 用它
        2. leg_cfg["strategy"]["flatten_at_close"]（腿 cfg_for_leg 合并后的 strategy box）→ 用它
        3. cfg["strategy"]["flatten_at_close"]（组合全局）→ 用它
        4. 最后保守 False（宁可漏清也不要误清）
        """
        leg_cfg = self._leg_cfg_for(symbol)
        # 1+2. 腿级（顶层直接写 OR strategy box 里）——腿级优先，顶层覆盖 strategy box
        if leg_cfg is not None:
            # 顶层直接写了？（leg dict 里直接嵌的 flatten_at_close）
            direct = leg_cfg.get("flatten_at_close")
            if direct is not None:
                return bool(direct)
            # strategy box 里？（cfg_for_leg 合并后 strategy box 里的 flatten_at_close）
            st = leg_cfg.get("strategy") or {}
            value = st.get("flatten_at_close")
            if value is not None:
                return bool(value)
        # 3. 组合全局 strategy.flatten_at_close
        global_st = self.cfg.get("strategy") if isinstance(self.cfg, dict) else None
        if isinstance(global_st, dict):
            global_val = global_st.get("flatten_at_close")
            if global_val is not None:
                return bool(global_val)
        # 4. 保守默认：没写就不清仓
        return False

    def _leg_flatten_on_friday(self, symbol: str | None) -> bool:
        """这条腿是不是只在周末/长假前最后一段收盘强平（腿 modules.flatten.flatten_on_friday）。

        没写就是普通到点平仓，不猜全局意图：清仓开关本身就是按腿隔离的。
        """
        leg_cfg = self._leg_cfg_for(symbol)
        if leg_cfg is not None:
            direct = leg_cfg.get("flatten_on_friday")
            if direct is not None:
                return bool(direct)
            st = leg_cfg.get("strategy") or {}
            value = st.get("flatten_on_friday")
            if value is not None:
                return bool(value)
        return False

    def _refresh_leg_runtime(self, cfg: dict[str, Any]) -> None:
        """配置保存后重建每腿 sizer/通用止损，保留权益、可用资金与腿配额。"""
        from src.strategy.leg_config import cfg_for_leg, parse_legs

        legs = parse_legs(cfg)
        new_cfgs: dict[str, dict[str, Any]] = {}
        new_sizers: dict[str, PositionSizer] = {}
        new_sizers_lower: dict[str, PositionSizer] = {}
        new_stops: dict[str, GenericStopOverlay] = {}
        new_stops_lower: dict[str, GenericStopOverlay] = {}
        for leg in legs:
            name = str(leg.get("symbol") or "").strip()
            if not name:
                continue
            leg_cfg = cfg_for_leg(cfg, leg, symbol=name)
            new_cfgs[name] = leg_cfg
            # cfg_for_leg 已合并仓位覆盖；Sizer 经 SizingPolicy 读口径
            from src.risk.sizing_policy import SizingPolicy

            sizer = PositionSizer.from_policy(leg_cfg, SizingPolicy.from_cfg(leg_cfg))
            old = self._sizer_for(name)
            if old is not None:
                sizer.capital = old.capital
                sizer.cash_available = old.cash_available
                sizer.leg_quota = old.leg_quota
                sizer.leg_lot_margin = dict(old.leg_lot_margin)
            new_sizers[name] = sizer
            new_sizers_lower[name.lower()] = sizer

            overlay = GenericStopOverlay(leg_cfg)
            old_overlay = self._generic_stop_for(name)
            if old_overlay is not None:
                overlay._armed = dict(getattr(old_overlay, "_armed", {}))
                overlay._signature = dict(getattr(old_overlay, "_signature", {}))
                overlay._last_hit = dict(getattr(old_overlay, "_last_hit", {}))
            new_stops[name] = overlay
            new_stops_lower[name.lower()] = overlay

        current = getattr(self, "sizer", None)
        capital = current.capital if current is not None else None
        cash = getattr(current, "cash_available", None)
        self._leg_cfgs = new_cfgs
        self._sizers = new_sizers
        self._sizers_lower = new_sizers_lower
        self._generic_stops = new_stops
        self._generic_stops_lower = new_stops_lower
        primary = self._primary_symbol()
        self.sizer = self._sizer_for(primary) or PositionSizer(cfg)
        self.generic_stop = self._generic_stop_for(primary) or GenericStopOverlay(cfg)
        if capital is not None:
            self.sizer.capital = float(capital)
        if cash is not None:
            self.sizer.cash_available = cash

    # ── Runtime config 推送 ────────────────────────────

    def set_capital(self, balance: float) -> None:
        """
        账户页或账本改了余额后，把这笔钱同步给算手数的一侧。

        和下单共用交易锁：避免一轮下单正在按旧权益算手数时被改掉，
        出现同一批单前后口径不一致。UI 不再直接改 sizer / cfg。
        """
        amount = float(balance)
        with self._trade_lock:
            for sizer in self._all_sizers():
                sizer.capital = amount
            self.cfg.setdefault("risk", {})["capital"] = amount
        # ── 三层风控（61.4）权益同步 ────────────────────────────
        mgr = getattr(self, "global_risk", None)
        if mgr is not None:
            try:
                mgr.update_equity(amount)
            except Exception:  # noqa: BLE001
                pass

    def apply_runtime_config(self, cfg: dict[str, Any]) -> None:
        """
        配置页保存后，把运行中的扫描间隔、合约时段、合约表和日亏限额推给常驻机器人。

        和下单共用交易锁：避免下一轮扫描按旧参数算手数或旧时段开仓。
        UI 只发这一条命令，不再直接改 bot 的字段。
        """
        from src.risk.limits_view import RiskLimitsView

        interval = int((cfg.get("schedule") or {}).get("scan_interval_sec") or 30)
        sessions = list((cfg.get("schedule") or {}).get("trading_sessions") or [])
        risk_box = cfg.get("risk") or {}
        contracts = risk_box.get("contracts")
        # 经稳定端口读限额，避免根键清空后同步成 0
        limits = RiskLimitsView.from_cfg(cfg)
        limit = float(limits.max_daily_loss or 0)
        min_interval = int(limits.min_order_interval_sec or 0)
        orders = int(limits.max_orders_per_day or 0)
        with self._trade_lock:
            self.scan_interval = interval
            self.cfg = cfg
            self.cfg.setdefault("schedule", {})["trading_sessions"] = sessions
            if isinstance(contracts, dict):
                self.cfg.setdefault("risk", {})["contracts"] = contracts
            self._refresh_leg_runtime(self.cfg)
            self._refresh_sessions()
            self.sync_risk_limits(limit, min_interval, orders)
            # 统一经 RiskGate.reload：刷新 GRM 策略并同步 Guardian 限额
            from src.risk.gate import RiskGate

            gate = getattr(self, "risk_gate", None)
            if gate is None:
                gate = RiskGate.attach(self)
            try:
                gate.reload(self.cfg)
            except Exception:  # noqa: BLE001
                pass
            # reload 会重建 GlobalRiskConfig，重新用本地 K 线收盘价灌一次价值 proxy
            self._seed_global_risk_prices()
            # 单笔最大手数改了要立刻生效；公共配置与当前券商档案取小，和启动时一致。
            ctp = (cfg.get("trade") or {}).get("ctp") or {}
            from src.trader.ctp_limits import effective_max_order_volume
            from src.trader.ctp_profile import resolve_ctp_profile

            resolved = resolve_ctp_profile(
                ctp,
                account=cfg.get("account") or {},
                kind=ctp.get("account_kind"),
            )
            max_volume = effective_max_order_volume(
                ctp.get("max_order_volume"), resolved.get("max_order_volume")
            )
            gateway = getattr(getattr(self, "trader", None), "gateway", None)
            settings = getattr(gateway, "settings", None) or getattr(
                getattr(self, "trader", None), "settings", None
            )
            if settings is not None and hasattr(settings, "max_order_volume"):
                settings.max_order_volume = max_volume

    # ── Dynamic cut / health ────────────────────────────

    def _maybe_dynamic_cut(self, symbol: str) -> Any:
        """
        账户从最高点回撤够深时，把已经拿着的 2 手及以上减到一半（至少留 1 手）。

        返回一条平仓决策；不该减时返回 None。同一档回撤只减一次。
        """
        from src.risk.dynamic import (
            DynamicExposure,
            drawdown_frac,
            live_equity_and_peak_or_error,
        )
        from src.strategy.types import StrategyAction, StrategyDecision

        dyn = DynamicExposure.from_config(self.cfg)
        if not dyn.enabled or not dyn.reduce_held:
            return None
        pos = self._position_for(symbol)
        held = abs(int(pos.volume)) if pos and getattr(pos, "volume", 0) else 0
        if held < 2:
            return None
        equity, peak, _ = live_equity_and_peak_or_error(self.root)
        dd = drawdown_frac(equity, peak)
        target = dyn.held_target(held, dd)
        if target is None or target >= held:
            return None
        key = f"{symbol}|{dd}|{target}"
        if getattr(self, "_dyn_cut_key", "") == key or getattr(self, "_dyn_cut_pending", "") == key:
            return None
        cut = held - target
        self._dyn_cut_pending = key
        pct = (dd or 0) * 100
        note = f"账户回撤{pct:.1f}%，持仓从{held}手减到{target}手"
        self._dynamic_note = note
        logger.warning("{} {}", symbol, note)
        return StrategyDecision(
            StrategyAction.CLOSE,
            symbol,
            note,
            meta={"close_volume": cut},
        )

    def _seed_global_risk_prices(self) -> int:
        """用本地缓存 K 线最新收盘价刷新每手价值 proxy（乘数 × 价格），返回更新条数。"""
        mgr = getattr(self, "global_risk", None)
        updater = getattr(mgr, "update_prices", None)
        if not callable(updater):
            return 0
        try:
            from src.risk.risk_cash import load_cached_bars
            from src.strategy.leg_config import parse_legs

            prices: dict[str, float] = {}
            for leg in parse_legs(self.cfg):
                sym = str(leg.get("symbol") or "").strip()
                if not sym or sym in prices:
                    continue
                tf = str(leg.get("timeframe") or "15")
                frame, _why = load_cached_bars(self.root, sym, tf)
                if frame is None or len(frame) == 0:
                    continue
                try:
                    px = float(frame["close"].iloc[-1])
                except Exception:  # noqa: BLE001
                    continue
                if px > 0:
                    prices[sym] = px
            if not prices:
                return 0
            updated = updater(prices)
            logger.info(
                "全局风控已从本地 K 线同步 {} 个合约最新价（Layer2/3 按合约价值口径）",
                len(prices),
            )
            return int(updated or 0)
        except Exception as exc:  # noqa: BLE001 - 同步失败不阻断扫描
            logger.debug("同步全局风控最新价失败（忽略）: {}", exc)
            return 0

    def _refresh_risk_budget(self) -> None:
        """每轮扫描前刷新账户风险预算：波动目标 + 逆波动分配 + 回撤阶梯。

        结果写到每条腿 sizer 的 risk_pct，并把暂停/最大同时腿数交给
        risk_chain._budget 闸门；不改配置文件，重启按配置重新算。
        """
        from src.risk.risk_budget import compute_budget

        try:
            budget = compute_budget(self.cfg, self.root)
        except Exception as exc:  # noqa: BLE001 - 算不出来保持原风险%
            logger.warning("风险预算计算失败，保持原风险%: {}", exc)
            return
        self._risk_budget = budget
        try:
            self.risk.risk_budget = budget.state_dict()
        except Exception as exc:  # noqa: BLE001
            logger.debug("写入风险预算状态失败（忽略）: {}", exc)
        bases = getattr(self, "_sizer_base_risk_pct", None)
        if not isinstance(bases, dict):
            bases = {}
            self._sizer_base_risk_pct = bases
        sizers = getattr(self, "_sizers", None) or {}
        leg_targets = {str(k).lower(): float(v) for k, v in budget.leg_risk_pct.items()}
        for name, sizer in sizers.items():
            key = id(sizer)
            if key not in bases:
                bases[key] = float(getattr(sizer, "risk_pct", 0.0) or 0.0)
            base = bases[key]
            if base <= 0:
                continue
            target = leg_targets.get(str(name).lower())
            if target is None or budget.base_risk_pct <= 0:
                sizer.risk_pct = base
                continue
            scale = target / budget.base_risk_pct
            floor = min(budget.min_risk_pct, base)
            sizer.risk_pct = float(max(floor, min(base, base * scale)))
        main_sizer = getattr(self, "sizer", None)
        if main_sizer is not None and main_sizer not in set(sizers.values()):
            key = id(main_sizer)
            if key not in bases:
                bases[key] = float(getattr(main_sizer, "risk_pct", 0.0) or 0.0)
            base = bases[key]
            if base > 0:
                scale = (
                    budget.effective_risk_pct / budget.base_risk_pct
                    if budget.base_risk_pct > 0
                    else 1.0
                )
                floor = min(budget.min_risk_pct, base)
                main_sizer.risk_pct = float(max(floor, min(base, base * scale)))
        signature = (
            budget.enabled,
            budget.stage,
            round(budget.effective_risk_pct, 3),
            round(budget.vol_scale, 3),
            budget.max_concurrent_legs,
            budget.paused,
        )
        if getattr(self, "_risk_budget_sig", None) != signature:
            self._risk_budget_sig = signature
            detail = "；".join(budget.notes) if budget.notes else "无调整"
            logger.info(
                "风险预算刷新 | 基准风险%={} 有效风险%={} 波动倍数={} 相关倍数={} "
                "回撤={}% 档位={} 暂停={} 最大同时腿数={} | {}",
                budget.base_risk_pct,
                budget.effective_risk_pct,
                budget.vol_scale,
                budget.corr_scale,
                budget.drawdown_pct,
                budget.stage,
                budget.paused,
                budget.max_concurrent_legs,
                detail,
            )
            recorder = getattr(self, "_record_event", None)
            if callable(recorder):
                try:
                    recorder(
                        "risk_budget",
                        risk_pct=budget.effective_risk_pct,
                        stage=budget.stage,
                        notes=list(budget.notes),
                    )
                except Exception:  # noqa: BLE001 - 事件记录失败不拦主流程
                    pass

    def _maybe_check_health(self) -> None:
        """
        近 N 笔对照最近回测，先核对策略、品种、周期是否同一口径。

        默认只报警。只有 runtime.health_block_entry 打开、且连续偏离达标时，
        才把「停开新仓」的标志交给风控闸门；止损和清仓不受影响。
        """
        try:
            from src.ops.health import entry_block_decision, maybe_emit_health
            from src.utils.paths import project_root

            strategy = self.cfg.get("strategy")
            strategy = strategy if isinstance(strategy, dict) else {}
            trade = self.cfg.get("trade")
            trade = trade if isinstance(trade, dict) else {}
            symbol = str(trade.get("symbol") or (self.symbols[0] if self.symbols else ""))
            report = maybe_emit_health(
                project_root(),
                engine=str(strategy.get("engine") or ""),
                symbol=symbol,
                timeframe=str(strategy.get("timeframe") or ""),
                cfg=self.cfg,
            )
            blocked, reason = entry_block_decision(self.cfg, report)
            self._health_blocked = blocked
            self._health_block_reason = reason
            data = report.as_dict()
            data["entry_blocked"] = blocked
            if blocked:
                data["message"] = reason
                logger.warning("策略健康停开新仓：{}", reason)
            self._health_report = data
        except Exception as exc:  # noqa: BLE001
            logger.debug("策略健康检查跳过：{}", exc)

    # ── Snapshot / force close ──────────────────────────

    def positions_snapshot(self) -> dict[str, dict[str, Any]]:
        """程序账持仓的只读副本，供界面与报告展示；改返回值不影响运行状态。"""
        with self._trade_lock:
            rows = getattr(self.strategy, "positions", None) or {}
            return {
                str(symbol): {
                    "side": str(getattr(pos, "side", "flat") or "flat"),
                    "volume": int(getattr(pos, "volume", 0) or 0),
                    "entry_price": float(getattr(pos, "entry_price", 0.0) or 0.0),
                    # 止损位和旧版状态卡一致：优先当前移动止损，没移动过就用开仓止损。
                    "stop_price": float(
                        getattr(pos, "trail_stop", 0.0)
                        or getattr(pos, "initial_stop", 0.0)
                        or 0.0
                    ),
                    "opened_at": str(getattr(pos, "opened_at", "") or ""),
                }
                for symbol, pos in rows.items()
            }

    def note_force_close(self) -> None:
        """界面在后台线程未退出时强制关窗，记一条关键事件供复盘。"""
        self._record_event("force_close")

    def _market_health_for_ui(self) -> dict[str, dict[str, Any]]:
        """
        给运行页的行情源状态：只复印扫描线程写入的 `_market_health`。

        list() 先拍键值快照，避免扫描线程正在写入时迭代报错，
        把整份 status_snapshot 打空、界面误显示成「检测中」。
        """
        out: dict[str, dict[str, Any]] = {}
        try:
            raw = getattr(self, "_market_health", None) or {}
            for key, value in list(raw.items()):
                if isinstance(value, dict) and value:
                    out[str(key)] = dict(value)
        except Exception:  # noqa: BLE001 - 界面兜底，不能因健康表坏掉
            return {}
        return out

    def status_snapshot(self) -> dict[str, Any]:
        """给界面看的健康快照。"""
        return {
            "running": self._running,
            "run_id": self.run_id,
            "started_at": self.started_at,
            "orders_paused": bool(self._orders_paused),
            "dry_run": bool(self.cfg.get("dry_run", True)),
            "logged_in": bool(self.logged_in),
            "ctp_flow": self._ctp_flow_text(),
            **self._ctp_card_fields(),
            "heartbeat_at": self.heartbeat_at,
            "last_scan_at": self.last_scan_at,
            "last_error": self.last_error,
            "daily_pnl": self.risk.daily_pnl,
            "halted": self.risk.halted,
            "halt_reason": self.risk.halt_reason,
            # 实际用于算手数的权益：CTP 账会被柜台动态权益覆盖，界面要显示这个而不是配置里的初始本金。
            "capital": float(getattr(self.sizer, "capital", 0) or 0),
            "cash_available": getattr(self.sizer, "cash_available", None),
            "halt_kind": str(getattr(self.risk, "halt_kind", "") or ""),
            "positions": _state_store.snapshot_positions(self.strategy),
            "symbols": self.symbols,
            "legs": self.strategy.leg_summary() if hasattr(self.strategy, "leg_summary") else [],
            "scan_symbols": list(getattr(self, "scan_symbols", None) or []),
            "last_alert": _safe_last_alert(
                getattr(self.risk, "max_daily_loss", None),
                root=self.root,
                run_id=self.run_id,
            ),
            "health": getattr(self, "_health_report", None),
            "market_health": self._market_health_for_ui(),
            "dynamic": self._dynamic_status_text(),
            "reconcile": dict(self._reconcile_state or {}),
            "frozen_symbols": sorted(self._frozen_symbols),
            "manual_holdings": dict(self._manual_holdings or {}),
            "protective": str(getattr(self, "_protective_state", "none")),
            "unprotected_resume": bool(getattr(self, "_unprotected_resume", False)),
        }
