"""实盘策略腿路由：一个品种一条腿，各自引擎与周期，共享同一份账户状态。

组合回测早就按 strategy.legs 分引擎跑；实盘以前只有一个全局引擎。
这里把每条腿各建一个策略实例，再把持仓、信号去重、挂单意图等状态指向同一份，
保证运行层仍然只看到「一个账户、一份持仓」。
"""

from __future__ import annotations

from typing import Any

from loguru import logger

from src.trader.ctp_symbols import symbol_key

# 这些状态必须跨腿共享；否则 A 腿开的仓，B 腿的信号去重和持仓检查都看不见。
SHARED_STATE_ATTRS = (
    "_signaled_bar",
    "_last_entry_bar",
    "_pending",
    "_close_side",
    "_close_entry",
    "_used_bar",
    "_used_session",
    "_base_stop",
    "_pending_add",
)


# 这些属性/字典跨腿**共享**。LegStrategyRouter 的 __getattr__ 只对这些属性做委托，
# 其余属性/方法**显式不委托**到 primary 腿——避免 primary 腿的参数（flatten_at_close /
# flatten_times / entry_sessions / market_filter / _linked 等）意外污染其他腿的行为。
# Runner 已在 60.22.4 改成所有清仓/时段判断都按 symbol 显式取 cfg，不再依赖 __getattr__ 委托。
_SHARED_PASSTHROUGH_ATTRS = (
    "positions",
    *SHARED_STATE_ATTRS,
)


class LegStrategyRouter:
    """按品种把 evaluate/on_filled 分给对应腿；共享状态字典通过 __getattr__ 合并。"""

    def __init__(
        self,
        strategies: dict[str, Any],
        symbols: list[str],
        cfgs: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self._strategies = {str(key).strip().lower(): value for key, value in strategies.items()}
        self._cfgs = {str(key).strip().lower(): value for key, value in (cfgs or {}).items()}
        self._primary = next(iter(self._strategies.values()))
        self.symbols = list(symbols)

    def __getattr__(self, item: str) -> Any:
        """**只**把合并后的共享状态字典暴露出去，其余属性显式返回 None（不委托 primary 腿）。

        为什么不全部委托？primary 腿按品种表顺序挑，它的 flatten_at_close / flatten_times /
        entry_sessions / market_filter / _linked 等配置不代表全局意图。60.22.4 已经把 Runner
        里所有读这些属性的路径改成了按 symbol 显式取 cfg，不再依赖 __getattr__ 委托。
        """
        if item in ("_strategies", "_primary", "_cfgs"):
            raise AttributeError(item)
        if item in _SHARED_PASSTHROUGH_ATTRS:
            # 共享状态：_share_state() 已把各腿的合并字典指向同一份引用，读 primary 就等于读全部
            return getattr(self._primary, item)
        # 其余属性：不委托 primary 腿。显式返回 None，让调用方的 getattr(..., None) 安全 fallback。
        return None

    def __setattr__(self, name: str, value: Any) -> None:
        """共享状态被整体重置时，所有腿一起换，不能只换第一条腿。"""
        object.__setattr__(self, name, value)
        if name in SHARED_STATE_ATTRS:
            for strategy in self.__dict__.get("_strategies", {}).values():
                setattr(strategy, name, value)

    def _match_name(self, symbol: str, table: dict[str, Any]) -> Any | None:
        """按程序合约名找腿。郑商所 SH703 和 SH2703 算同一条。"""
        key = symbol_key(symbol)
        if not key:
            return None
        found = table.get(key)
        if found is not None:
            return found
        for name, item in table.items():
            if symbol_key(name) == key:
                return item
        return None

    def strategy_for(self, symbol: str) -> Any:
        """取这个品种对应的腿；没配腿的品种退回第一条腿。"""
        return self._match_name(symbol, self._strategies) or self._primary

    def cfg_for(self, symbol: str) -> dict[str, Any] | None:
        """这个品种的腿配置。回溯补开仓要用它另建临时实例，别污染实盘状态。"""
        found = self._match_name(symbol, self._cfgs)
        if found is not None:
            return found
        return self._cfgs.get(next(iter(self._cfgs), ""))

    # ── Runner 状态持久化接口（60.22.13：补 LegStrategyRouter 缺失的代理方法）──

    def restore_last_entry_bars(self, bars: dict[str, Any] | None) -> None:
        """按 symbol 路由到对应腿恢复，遍历所有腿确保完整覆盖。"""
        if not isinstance(bars, dict) or not bars:
            return
        for symbol, bar_id in bars.items():
            leg = self._match_name(symbol, self._strategies)
            if leg is None:
                continue
            hook = getattr(leg, "restore_last_entry_bars", None)
            if callable(hook):
                try:
                    hook({symbol: bar_id})
                except Exception:  # noqa: BLE001
                    logger.exception("策略腿 {} restore_last_entry_bars 失败", symbol)

    def get_last_entry_bar(self, symbol: str) -> str:
        """按 symbol 取单品种最近开仓 K 线；未命中返回空串。Runner L841/L847 用。"""
        key = symbol_key(symbol)
        leg = self._match_name(symbol, self._strategies)
        if leg is not None:
            hook = getattr(leg, "get_last_entry_bar", None)
            if callable(hook):
                try:
                    val = hook(symbol)
                    if val:
                        return str(val)
                except Exception:  # noqa: BLE001
                    logger.exception("策略腿 {} get_last_entry_bar 失败", symbol)
        # fallback: 从合并 map 里按名字精确找一次
        merged = self.get_last_entry_bars()
        return str(merged.get(key) or merged.get(symbol_key(symbol)) or merged.get(str(symbol or "").strip()) or "")

    def get_last_entry_bars(self) -> dict[str, str]:
        """合并所有腿的 last_entry_bar 为一个 dict[symbol → bar_id]。"""
        merged: dict[str, str] = {}
        for symbol, leg in self._strategies.items():
            hook = getattr(leg, "get_last_entry_bars", None)
            if callable(hook):
                try:
                    merged.update(hook())
                except Exception:  # noqa: BLE001
                    logger.exception("策略腿 {} get_last_entry_bars 失败", symbol)
        return merged

    def set_signaled_bar(self, symbol: str, bar_id: Any) -> None:
        """按 symbol 路由到对应腿设信号标记；找不到腿就写到 primary。"""
        leg = self._match_name(symbol, self._strategies) or self._primary
        hook = getattr(leg, "set_signaled_bar", None)
        if callable(hook):
            hook(symbol, bar_id)

    def get_signaled_bar(self, symbol: str) -> str:
        """按 symbol 路由到对应腿读信号标记；找不到腿就从 primary 读。"""
        leg = self._match_name(symbol, self._strategies) or self._primary
        hook = getattr(leg, "get_signaled_bar", None)
        if callable(hook):
            return str(hook(symbol) or "")
        return ""

    def clear_signaled_bar(self, symbol: str, expected_bar_id: Any = None) -> bool:
        """按 symbol 路由到对应腿清信号标记；找不到腿就从 primary 清。"""
        leg = self._match_name(symbol, self._strategies) or self._primary
        hook = getattr(leg, "clear_signaled_bar", None)
        if callable(hook):
            return bool(hook(symbol, expected_bar_id=expected_bar_id))
        return False

    def set_last_entry_bar(self, symbol: str, bar_id: Any) -> None:
        """按 symbol 路由到对应腿记最近开仓 K 线；找不到腿就写到 primary。"""
        leg = self._match_name(symbol, self._strategies) or self._primary
        hook = getattr(leg, "set_last_entry_bar", None)
        if callable(hook):
            hook(symbol, bar_id)

    def evaluate(self, symbol: str, bars: Any, **kwargs: Any) -> Any:
        return self.strategy_for(symbol).evaluate(symbol, bars, **kwargs)

    def on_filled(self, symbol: str, *args: Any, **kwargs: Any) -> Any:
        return self.strategy_for(symbol).on_filled(symbol, *args, **kwargs)

    def adopt_position(self, symbol: str, *args: Any, **kwargs: Any) -> Any:
        return self.strategy_for(symbol).adopt_position(symbol, *args, **kwargs)

    def on_trade_closed(self, symbol: str, *args: Any, **kwargs: Any) -> Any:
        """平仓后的进化/统计跟着这条腿走；腿不支持就静默跳过。"""
        callback = getattr(self.strategy_for(symbol), "on_trade_closed", None)
        return callback(symbol, *args, **kwargs) if callable(callback) else None

    def note_factor_pnl(self, symbol: str, *args: Any, **kwargs: Any) -> Any:
        callback = getattr(self.strategy_for(symbol), "note_factor_pnl", None)
        return callback(symbol, *args, **kwargs) if callable(callback) else None

    # ── L2 生命周期钩子：遍历所有腿 ──────────────────────────

    def on_init(self) -> None:
        for strategy in self._strategies.values():
            hook = getattr(strategy, "on_init", None)
            if callable(hook):
                try:
                    hook()
                except Exception:  # noqa: BLE001 - 单腿失败不影响其他腿
                    logger.exception("策略腿 {} on_init 失败", getattr(strategy, "engine_name", type(strategy).__name__))

    def on_start(self) -> None:
        for strategy in self._strategies.values():
            hook = getattr(strategy, "on_start", None)
            if callable(hook):
                try:
                    hook()
                except Exception:  # noqa: BLE001
                    logger.exception("策略腿 {} on_start 失败", getattr(strategy, "engine_name", type(strategy).__name__))

    def on_stop(self) -> None:
        for strategy in self._strategies.values():
            hook = getattr(strategy, "on_stop", None)
            if callable(hook):
                try:
                    hook()
                except Exception:  # noqa: BLE001
                    logger.exception("策略腿 {} on_stop 失败", getattr(strategy, "engine_name", type(strategy).__name__))

    # ── L3 事件钩子：按品种路由到对应腿 ─────────────────────

    def on_bar_closed(self, symbol: str, bars: Any) -> Any:
        callback = getattr(self.strategy_for(symbol), "on_bar_closed", None)
        return callback(symbol, bars) if callable(callback) else None

    def on_tick_update(self, symbol: str, forming_bar: Any) -> Any:
        callback = getattr(self.strategy_for(symbol), "on_tick_update", None)
        return callback(symbol, forming_bar) if callable(callback) else None

    def bind_symbol_sessions(self, symbol: str) -> None:
        """每条腿建实例时已按自己的品种绑定时段，这里不再用选中品种覆盖。"""
        del symbol

    def is_flatten_time(self, now: Any = None) -> bool:
        """Runner 在多品种未开启时的兜底 fallback：调 primary 腿的清仓判断。

        多品种开启时 Runner 走 `_symbol_flatten_due`（按 symbol 查 leg cfg），
        根本不碰这个方法。这里只覆盖「单品种 + 用了 LegRouter」的罕见兜底路径。
        """
        try:
            hook = getattr(self._primary, "is_flatten_time", None)
            if callable(hook):
                try:
                    return bool(hook(now))
                except TypeError:
                    return bool(hook())
        except Exception:  # noqa: BLE001
            logger.exception("LegRouter.is_flatten_time 失败")
        return False

    @property
    def timeframe(self) -> str:
        """Runner 打印心跳日志用的周期标签；取 primary 腿的。"""
        return str(getattr(self._primary, "timeframe", "") or "")

    def leg_summary(self) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        for name, strategy in self._strategies.items():
            out.append(
                {
                    "symbol": name,
                    "engine": str(getattr(strategy, "engine_name", "") or type(strategy).__name__),
                    "timeframe": str(getattr(strategy, "timeframe", "") or ""),
                }
            )
        return out


def _share_state(strategies: list[Any]) -> None:
    primary = strategies[0]
    for attr in SHARED_STATE_ATTRS:
        container = next(
            (getattr(strategy, attr) for strategy in strategies if hasattr(strategy, attr)),
            None,
        )
        if not isinstance(container, dict):
            continue
        for strategy in strategies:
            own = getattr(strategy, attr, None)
            if isinstance(own, dict) and own is not container:
                container.update(own)
        for strategy in strategies:
            if hasattr(strategy, attr):
                setattr(strategy, attr, container)

    positions: dict[str, Any] = {}
    for strategy in strategies:
        own = getattr(strategy, "positions", None)
        if isinstance(own, dict):
            positions.update(own)
    primary.positions = positions
    for strategy in strategies:
        strategy.positions = positions


def create_leg_router(cfg: dict[str, Any], fallback: Any) -> Any:
    """按 strategy.legs 建实盘腿路由；腿不足两条或建不起来时退回原策略。"""
    try:
        from src.strategy.factory import create_strategy
        from src.strategy.leg_config import cfg_for_leg, parse_legs

        strategy_box = cfg.get("strategy") if isinstance(cfg.get("strategy"), dict) else {}
        raw_legs = strategy_box.get("legs")
        explicit_legs = isinstance(raw_legs, list) and len(raw_legs) >= 2
        legs = parse_legs(cfg)
        if len(legs) <= 1:
            logger.info("策略腿不足两条，继续使用全局引擎")
            return fallback
        built: dict[str, Any] = {}
        cfgs: dict[str, dict[str, Any]] = {}
        for leg in legs:
            symbol = str(leg.get("symbol") or "").strip()
            if not symbol:
                continue
            leg_cfg = cfg_for_leg(cfg, leg, symbol=symbol)
            built[symbol] = create_strategy(leg_cfg)
            cfgs[symbol] = leg_cfg
        if len(built) <= 1:
            logger.info("策略腿创建后不足两条，继续使用全局引擎")
            return fallback
        strategies = list(built.values())
        _share_state(strategies)
        router = LegStrategyRouter(built, list(built), cfgs)
        if explicit_legs:
            logger.info("按 strategy.legs 启用实盘策略腿：{}", router.leg_summary())
        else:
            logger.warning(
                "未配置 strategy.legs，{} 个品种按全局引擎 {} / {} 回退：{}",
                len(built),
                strategy_box.get("engine"),
                strategy_box.get("timeframe"),
                router.leg_summary(),
            )
        return router
    except Exception as exc:  # noqa: BLE001
        # 建腿失败不能把实盘带崩：退回全局引擎，按单策略继续跑。
        logger.error("实盘策略腿创建失败，退回全局引擎：{}", exc)
        return fallback
