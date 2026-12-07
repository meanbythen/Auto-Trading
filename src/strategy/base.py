"""所有策略共用的 K 线处理状态与公开读写接口。"""

from __future__ import annotations

import inspect
import math
from datetime import datetime
from typing import Any

import pandas as pd


def same_signal_bar(left: Any, right: Any) -> bool:
    """两根信号K线是不是同一根。各策略写法可能略有差别，比较时只认字符串。"""
    a = str(left or "").strip()
    b = str(right or "").strip()
    return bool(a and b and a == b)


class StrategyBase:
    """保存信号去重和最近开仓 K 线；外部运行层不得直接改私有字典。

    Phase 4 安全版事件驱动新增：
      - parameters / variables：vn.py 风格参数反射，UI 自动生成表单
      - 生命周期钩子：on_init / on_start / on_stop（默认空实现，子类覆盖）
      - 事件钩子：on_bar_closed / on_tick_update（默认空实现，子类覆盖）
    """

    # ── Phase 4：参数反射（vn.py 风格） ───────────────────────
    # 子类可覆盖这两个类属性，UI 自动生成表单
    # parameters 列出可编辑参数名；variables 列出只读显示变量名
    parameters: list[str] = []
    variables: list[str] = []

    def __init__(self) -> None:
        self._signaled_bar: dict[str, str] = {}
        self._last_entry_bar: dict[str, str] = {}
        # 回测预计算表：整段指标算一次，逐根按索引取，避免按根数平方变慢。
        # 未绑定时为 None，全部走逐根重算（实盘路径）。
        self._hist_index: pd.DatetimeIndex | None = None
        self._hist_prep: list[dict[str, Any] | None] | None = None
        # Phase 4：标记 on_init 是否已调用（runner 负责调 on_init）
        self._initialized: bool = False
        self._started: bool = False

    def bind_history(
        self,
        bars: pd.DataFrame | None,
        trend_bars: pd.DataFrame | None = None,
    ) -> None:
        """把整段 K 线预计算成逐根可查的表。子类覆盖；默认不预计算。"""
        _ = trend_bars
        self._hist_index = None
        self._hist_prep = None

    def _prep_at(self, bars: pd.DataFrame) -> dict[str, Any] | None:
        """按当前长度取预计算结果；没绑定或对不上（实盘换窗）时返回 None。"""
        prep = self._hist_prep
        index = self._hist_index
        if prep is None or index is None or bars is None:
            return None
        n = len(bars)
        if n == 0 or n > len(prep):
            return None
        if index[n - 1] != bars.index[-1]:
            return None
        return prep[n - 1]

    def get_signaled_bar(self, symbol: str) -> str:
        """读这个品种已处理的信号 K 线；没有时返回空字符串。"""
        return str(self._signaled_bar.get(symbol) or "")

    def set_signaled_bar(self, symbol: str, bar_id: Any) -> None:
        """把这个品种的信号 K 线标成已处理。"""
        self._signaled_bar[str(symbol)] = str(bar_id or "")

    def clear_signaled_bar(self, symbol: str, expected_bar_id: Any = None) -> bool:
        """清除信号标记；指定 expected_bar_id 时只清同一根，避免误删新信号。"""
        if expected_bar_id is not None and self.get_signaled_bar(symbol) != str(expected_bar_id or ""):
            return False
        return self._signaled_bar.pop(symbol, None) is not None

    def get_last_entry_bar(self, symbol: str) -> str:
        """读这个品种最近一次开仓的信号 K 线。"""
        return str(self._last_entry_bar.get(symbol) or "")

    def set_last_entry_bar(self, symbol: str, bar_id: Any) -> None:
        """记录这个品种最近一次开仓的信号 K 线。"""
        self._last_entry_bar[str(symbol)] = str(bar_id or "")

    def get_last_entry_bars(self) -> dict[str, str]:
        """返回持久化用副本，调用方改副本不会影响策略状态。"""
        return dict(self._last_entry_bar)

    def restore_last_entry_bars(self, bars: dict[str, Any] | None) -> None:
        """从磁盘恢复最近开仓记录，保留当前进程里已有的其它品种。"""
        if isinstance(bars, dict):
            self._last_entry_bar.update({str(k): str(v) for k, v in bars.items()})

    def note_flat_wait_next_bar(self, symbol: str, bar_id: Any = "") -> None:
        """
        仓已平（含手机/交易台人工平）。本根信号K线不再开仓。

        下一根已收盘K线再按策略评估：还符合才开，不符合就等。
        不要因为柜台和账本对不上而立刻把仓补回去。
        """
        key = str(symbol or "")
        bid = str(bar_id or "")
        if not key:
            return
        if bid:
            self._signaled_bar[key] = bid
            self._last_entry_bar[key] = bid
            used = getattr(self, "_used_bar", None)
            if isinstance(used, dict):
                used[key] = bid

    def adopt_position(
        self,
        symbol: str,
        side: str,
        volume: int,
        entry_price: float,
        *,
        bars: Any = None,
        trail_bars: Any = None,
        trend_bars: Any = None,
        current_price: float = 0.0,
    ) -> float:
        """
        接管外部仓位（柜台/手工）：写进策略持仓，返回策略算出的止损价。

        默认只写持仓、不设止损；具体策略覆盖后用自身规则算止损。
        接管仓标记 managed_only=True，策略只能管止损和离场，不能加仓/减仓。
        """
        positions = getattr(self, "positions", None)
        if not isinstance(positions, dict):
            return 0.0
        if side not in ("long", "short") or int(volume or 0) <= 0 or float(entry_price or 0) <= 0:
            return 0.0
        pos = positions.get(symbol)
        if pos is None:
            return 0.0
        pos.side = side
        pos.volume = int(volume)
        pos.entry_price = float(entry_price)
        pos.initial_stop = 0.0
        pos.trail_stop = 0.0
        pos.trail_armed = False
        pos.opened_at = datetime.now().isoformat(timespec="seconds")
        pos.origin = "manual"
        pos.managed_only = True
        return 0.0

    @staticmethod
    def _safe_adopt_stop(
        side: str,
        stop: float,
        current_price: float,
        atr: float,
        buffer_atr: float = 0.5,
    ) -> float:
        """接管时如果策略止损已在现价不利侧，往外让 0.5×ATR，避免一接管就平。"""
        stop = float(stop or 0)
        current = float(current_price or 0)
        atr = float(atr or 0)
        if not math.isfinite(stop) or stop <= 0 or current <= 0 or atr <= 0:
            return stop if math.isfinite(stop) else 0.0
        pad = max(0.0, float(buffer_atr)) * atr
        if side == "long" and stop >= current:
            return current - pad
        if side == "short" and stop <= current:
            return current + pad
        return stop

    # ── Phase 4：生命周期钩子（默认空实现，子类覆盖） ─────────
    # 防重：多次调用只执行一次（Runner 重启、多腿路由共享实例都可能导致重复调用）。

    def on_init(self) -> None:
        """策略加载时调用一次。可在此预热指标、加载外部数据等。"""
        if getattr(self, "_initialized", False):
            return  # 已初始化过，不重复执行
        self._initialized = True

    def on_start(self) -> None:
        """runner 启动时调用。可在此注册事件订阅、启动后台线程等。"""
        if getattr(self, "_started", False):
            return  # 已启动过，不重复执行
        self._started = True

    def on_stop(self) -> None:
        """runner 停止时调用。可在此清理资源、注销事件订阅等。"""
        if not getattr(self, "_started", False):
            return  # 已停止或从未启动，不重复执行
        self._started = False

    # ── Phase 4：事件钩子（默认空实现，子类覆盖） ─────────────
    # 这些钩子是可选的。不覆盖的策略继续走 scan_once 里的 evaluate() 路径。

    def on_bar_closed(self, symbol: str, bars: pd.DataFrame) -> Any:
        """K 线收盘触发（Phase 3 BAR_CLOSED 事件通道）。

        返回 StrategyDecision 时，runner 会立即执行；返回 None 时，
        runner 继续走 evaluate() 兜底。默认空实现，让 evaluate() 处理。
        """
        return None

    def on_tick_update(
        self,
        symbol: str,
        forming_bar: pd.DataFrame,
    ) -> Any:
        """forming K 线新 tick 到达（Phase 2 TICK_UPDATE 事件通道）。

        返回 StrategyDecision 时，runner 会立即执行（不等下一轮 scan）。
        默认空实现，让 scan_symbol 里的 _intraday_stop_decision() 处理。
        """
        return None

    # ── P3：evaluate 签名适配器（统一 Runner / catch_up / replay 调用方式） ─
    #
    # 31 个策略的 evaluate 签名不统一：
    #   17 个：(symbol, bars, now, trail_bars)
    #    3 个：+ trend_bars
    #   11 个：+ trend_bars + forming
    #
    # 调用方不能直接 evaluate(symbol, bars, now=..., trail_bars=..., trend_bars=..., forming=...)
    # 否则窄签名策略会 TypeError。这里封装签名探测 + kwargs 过滤，
    # 所有调用方统一调 dispatch_evaluate()。

    def _evaluate_kwargs(self, target: Any = None, **all_possible: Any) -> dict[str, Any]:
        """根据 target.evaluate 实际接受的参数，从 all_possible 里挑出能传的。

        target 默认 self（策略实例）。返回 dict，可直接 `**` 展开。
        签名探测缓存到实例上（target.__dict__[cache_key]），避免每次 introspect。

        注意：target 必须是策略**实例**（StrategyBase 子类），不能是 bound method。
        bound method 没有 __dict__ 也不能 setattr，会导致缓存失效。
        """
        target = target if target is not None else self
        if target is None:
            return {}

        # 如果 target 已经是 bound method（被误传进来），回退到它的 __self__
        if hasattr(target, "__self__"):
            target = target.__self__

        cache_key = f"_eval_sig_{type(target).__name__}"
        cached_info = target.__dict__.get(cache_key)
        if cached_info is None:
            try:
                sig = inspect.signature(target.evaluate)
                names: set[str] = set()
                has_var_keyword = False
                for p in sig.parameters.values():
                    names.add(p.name)
                    if p.kind is inspect.Parameter.VAR_KEYWORD:
                        has_var_keyword = True
                cached_info = (names, has_var_keyword)
            except (TypeError, ValueError, AttributeError):
                cached_info = (set(), False)
            try:
                target.__dict__[cache_key] = cached_info
            except Exception:  # noqa: BLE001
                pass  # 少数对象不可 setattr，缓存跳过

        names, has_var_keyword = cached_info
        if has_var_keyword:
            return dict(all_possible)

        accepted: dict[str, Any] = {}
        for name, val in all_possible.items():
            if name in names:
                accepted[name] = val
        return accepted

    def dispatch_evaluate(self, symbol: str, bars: Any, **all_possible: Any) -> Any:
        """统一 evaluate 入口。

        代替 Runner 里手工的 `_evaluate_accepts("forming", ...)` + try/except TypeError。
        所有调用方（Runner / catch_up / replay）都走这个，不再各自做签名探测。

        L0 跨 session 信号作废：bar_time 和 now 必须属于同一个交易 session。
        否则日盘 15:00 收线的信号等到夜盘 21:00 开盘还能补开，这是不允许的。
        """
        if not callable(getattr(self, "evaluate", None)):
            raise NotImplementedError(
                f"{type(self).__name__} 没有 evaluate 方法，无法决策"
            )
        kwargs = self._evaluate_kwargs(**all_possible)

        # ── L0：跨 session 信号作废检查 ──────────────────────────
        # 放在这里而不是每个策略的 evaluate 里，所有 31 个策略自动继承。
        try:
            now = kwargs.get("now") or datetime.now()
            bar_time = self._extract_bar_time(bars)
            if bar_time is not None:
                if self._bars_belong_to_different_session(symbol, bar_time, now):
                    from .types import StrategyAction, StrategyDecision

                    return StrategyDecision(
                        StrategyAction.HOLD,
                        symbol,
                        f"信号 K 线时间 {bar_time.strftime('%H:%M')} 不在当前 session，跨 session 信号作废",
                    )
        except Exception:
            pass  # session 解析失败不影响主流程，让子类 evaluate 自己决定

        return self.evaluate(symbol, bars, **kwargs)

    def _extract_bar_time(self, bars: Any) -> datetime | None:
        """从 bars 里取最后一根已收盘 K 线的时间戳。子类覆盖可改口径。"""
        try:
            if bars is None:
                return None
            if hasattr(bars, "iloc"):
                last = bars.iloc[-1]
                name = getattr(last, "name", None)
                if name is None and hasattr(last, "index"):
                    name = last.index[-1] if len(last.index) > 0 else None
                if name is not None:
                    if isinstance(name, datetime):
                        return name
                    import pandas as pd

                    ts = pd.Timestamp(name)
                    return ts.to_pydatetime()
            # 尝试 dict 形式
            if isinstance(bars, dict):
                close = bars.get("close")
                if close is not None and len(close) > 0:
                    idx = bars.get("index") or list(range(len(close)))
                    return idx[-1]
        except Exception:
            pass
        return None

    def _bars_belong_to_different_session(
        self, symbol: str, bar_time: datetime, now: datetime
    ) -> bool:
        """bar_time 和 now 是否属于不同的交易 session。"""
        try:
            from src.utils.session_clock import (
                in_session_windows,
                parse_hhmm,
                sessions_for_symbol,
            )

            cfg = getattr(self, "_cfg", None) or {}
            sessions_cfg = sessions_for_symbol(cfg, str(symbol or ""))
            all_windows: list[tuple] = []
            for pair in sessions_cfg:
                if len(pair) >= 2:
                    all_windows.append((parse_hhmm(pair[0]), parse_hhmm(pair[1])))
            if not all_windows:
                return False  # 没 session 配置就不拦
            bar_in = in_session_windows(all_windows, bar_time)
            now_in = in_session_windows(all_windows, now)
            # 只有当 now 在 session 里且 bar_time 不在才拦（now 不在任何 session → 后面
            # 的 in_entry_session 会自动拦，不用这里重复）
            return now_in and not bar_in
        except Exception:
            return False

    # ── Phase 4：参数反射工具 ──────────────────────────────────

    def get_parameters(self) -> dict[str, Any]:
        """反射读取 parameters 列表里声明的参数当前值。"""
        return {name: getattr(self, name, None) for name in self.parameters}

    def get_variables(self) -> dict[str, Any]:
        """反射读取 variables 列表里声明的只读变量当前值。"""
        return {name: getattr(self, name, None) for name in self.variables}

    def set_parameters(self, values: dict[str, Any]) -> list[str]:
        """批量设置 parameters 列表里声明的参数。返回设置成功的字段名列表。"""
        if not isinstance(values, dict):
            return []
        applied: list[str] = []
        for name in self.parameters:
            if name in values:
                try:
                    new_val = values[name]
                    cur_val = getattr(self, name, None)
                    # 类型尽量对齐（子类可能用 int / float 不同）
                    if cur_val is not None and not isinstance(cur_val, bool):
                        try:
                            new_val = type(cur_val)(new_val)
                        except (TypeError, ValueError):
                            pass
                    setattr(self, name, new_val)
                    applied.append(name)
                except Exception:  # noqa: BLE001
                    pass
        return applied


def param_names_for_strategy(cls: type, section: str = "") -> list[str]:
    """L1 参数反射的统一入口：拿到某个引擎的可编辑参数名列表。

    规则：
    1. 如果策略子类覆盖了 cls.parameters（非空列表）→ 用它（vn.py 风格反射）
    2. 否则从 ENGINE_SECTION_DEFAULTS[section] 自动生成（保持旧路径）

    调用方：ParamForm（渲染控制）、factory（参数注入范围）。
    不需要引入新依赖，完全向后兼容。
    """
    if cls and getattr(cls, "parameters", None):
        return list(cls.parameters)
    if section:
        from src.strategy.params import ENGINE_SECTION_DEFAULTS

        defaults = ENGINE_SECTION_DEFAULTS.get(section) or {}
        return [k for k, v in defaults.items() if not isinstance(v, dict)]
    return []
