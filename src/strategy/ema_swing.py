"""
均线波段（可隔夜）。

功能：方向均线金叉后只做多、死叉后只做空，没再叉就不改方向。
     开仓要同时满足：三条信号均线按方向排好；价格在多空分界线正确一侧；
     当前信号周期 SAR 红点（多）/ 绿点（空）；价格离止损均线不太远（乖离率过滤）。
     不要求抓住交叉那一根（跳空错过也可以开）。
     空仓时，日盘/夜盘收盘前若干分钟不再开新仓（出厂 30，可改；午休 11:30 不算收盘）。
     逻辑止损=开仓三条件任一失效：长期双均线反交叉、短期三线排列破坏、SAR 翻向。
     固定价格止损是每笔最大亏损的兜底，开仓时定死（SAR / 止损均线 / 倍数ATR 三选一），
     之后不再移动；逻辑先判，逻辑没破再看价格。
原理：慢均线定大方向；快线排列给出场点；SAR 红绿点确认顺势；
     乖离率过滤避免追高/追低，等回调靠近止损均线再开。
     多空分界线、止损各看一根均线，出厂都是 120，根数可自己填。
     仓位和信号周期用配置页公共项。
"""

from __future__ import annotations

from datetime import datetime
import math
from typing import Any

import numpy as np
import pandas as pd
from loguru import logger

from .base import StrategyBase
from .indicators import (
    average_true_range,
    ema_series,
    parabolic_sar,
    parabolic_sar_last,
    parabolic_sar_series,
)
from .session_scope import scope_allows, scope_from_cfg
from ..utils.trading_day import futures_trading_day
from .slope import (
    adaptive_threshold_from_bars,
    latest_atr,
    measure_slope,
    regression_stats,
    slope_angle_series,
)
from .types import (
    STOP_MODE_TOUCH,
    PositionState,
    StrategyAction,
    StrategyDecision,
    config_flag,
    flatten_at_close_from_cfg,
    stop_mode_from_cfg,
    stop_triggered,
)


def _align_adx_to_signal(
    signal_index: pd.Index,
    adx_values: pd.Series | None,
    period: str,
) -> list[float | None]:
    """把另一档 K 线上的 ADX 对齐到每根信号 K 线。

    日线、周线的标签是交易日 00:00。夜盘 21:00 之后才算当天这根日线走完，
    和回测看大周期的规则一样：信号所属的期货交易日之前的日线才能用。
    分钟线则用结束时间不晚于这根信号的最后一根。还没算稳的空值保持空，不能拿更早的数凑。
    """
    from src.data.periods import canonical_period

    n = len(signal_index)
    if adx_values is None or len(adx_values) == 0 or n == 0:
        return [None] * n
    idx = pd.DatetimeIndex(pd.to_datetime(adx_values.index))
    vals = pd.to_numeric(adx_values, errors="coerce").to_numpy(dtype=float, copy=False)
    daily = canonical_period(period) in {"D", "W"}
    out: list[float | None] = []
    for raw_ts in signal_index:
        moment = pd.Timestamp(raw_ts).to_pydatetime()
        if getattr(moment, "tzinfo", None) is not None:
            moment = moment.replace(tzinfo=None)
        if daily:
            cutoff = pd.Timestamp(futures_trading_day(moment))
            pos = int(idx.searchsorted(cutoff, side="left")) - 1
        else:
            pos = int(idx.searchsorted(pd.Timestamp(moment), side="right")) - 1
        if pos < 0 or pos >= len(vals):
            out.append(None)
            continue
        value = float(vals[pos])
        out.append(None if math.isnan(value) else value)
    return out


class EmaSwingStrategy(StrategyBase):
    """均线波段：方向均线定多空，信号均线排好 + SAR 确认就开，开仓后用固定止损。

    引擎名、配置节、下单记录都用 ema_swing / 「均线波段」。
    """

    SIGNAL_NAME = "ema_swing"  # 成交记录、回测表上的引擎名
    SECTION = "ema_swing"  # 配置文件里这一节的名字
    # 开仓说明、持仓提示里显示的策略名。子类（顺大逆小）只改这一行。
    DISPLAY_NAME = "均线波段"
    # 空仓时，离日盘/夜盘收盘不到这么多分钟就不开。已有仓继续拿。出厂 30。
    NO_OPEN_BEFORE_CLOSE_MIN = 30
    # 本策略只用「固定价格 + 逻辑」两层止损，不再叠加通用止损。
    skip_generic_stop = True

    def __init__(self, cfg: dict[str, Any]) -> None:
        super().__init__()
        self.cfg = cfg
        st = cfg.get("strategy", {}) or {}
        box = st.get(self.SECTION) or {}
        trade = cfg.get("trade", {}) or {}

        self.timeframe = str(st.get("timeframe", "5"))
        # 止损周期跟左边公共项，不再强行抄成信号周期。
        self.trail_timeframe = str(st.get("trail_timeframe") or self.timeframe)
        self.symbols: list[str] = list(st.get("symbols") or [trade.get("symbol", "bu2612")])
        self.volume = int(trade.get("volume", 1))
        self.stop_mode = stop_mode_from_cfg(cfg)
        self.stop_on_touch = self.stop_mode == STOP_MODE_TOUCH
        from src.domain.contracts import price_tick_for

        self.price_tick = price_tick_for(cfg, self.symbols[0] if self.symbols else "")

        # 方向选择器：双线（60/120）或单线（如 120）。兼容旧键 ema_fast / ema_slow。
        self.fast_ma, self.slow_ma, self.dir_single = parse_dir_selection(
            box.get("dir_ema_pair"),
            box.get("dir_ema_fast", box.get("ema_fast", 60)),
            box.get("dir_ema_slow", box.get("ema_slow", 120)),
        )
        self.sig_a, self.sig_b, self.sig_c = parse_sig_triple(
            box.get("sig_ema_triple"),
            box.get("sig_ema_a", 5),
            box.get("sig_ema_b", 10),
            box.get("sig_ema_c", 30),
        )
        # 开仓时比较即时三线整体宽度与信号K线；默认关，不改变旧配置的开仓结果。
        self.use_ema_divergence_filter = config_flag(
            box.get("use_ema_divergence_filter", False), default=False
        )
        # 判据口径与门槛。delta 保留 68.0.0 原口径（整体宽度一阶差分），
        # 其余模式先把宽度按 ATR 归一化，再判斜率/显著性，避免波动放大被当成发散。
        self.divergence_mode = parse_divergence_mode(
            box.get("divergence_mode", "slope_segments")
        )
        self.divergence_lookback = _period(box.get("divergence_lookback", 5), 5, 2, 60)
        self.divergence_min_slope = _non_negative_float(
            box.get("divergence_min_slope", 0.02), 0.02
        )
        self.divergence_min_t = _non_negative_float(
            box.get("divergence_min_t", 1.5), 1.5
        )
        self.divergence_min_r2 = _non_negative_float(
            box.get("divergence_min_r2", 0.3), 0.3
        )
        # 距三线交叉的根数上限：交叉那根算 0，之后每根 +1；超了就不追，等下一次交叉。0=不限。
        self.max_bars_from_cross = _period(box.get("max_bars_from_cross", 0), 0, 0, 500)
        # 止损、多空分界线默认同一根。旧配置只写了 stop_ema 时，分界线跟着它。
        self.stop_ema = parse_ema_len(box.get("stop_ema", 120), 120)
        self.side_ema = parse_ema_len(box.get("side_ema", self.stop_ema), self.stop_ema)

        # SAR 红绿点确认：做多要红点（价在 SAR 上方），做空要绿点（价在 SAR 下方）。
        self.use_sar = config_flag(box.get("use_sar", True), default=True)
        # 开仓逻辑开关：勾上才用这一条，全部关掉时只按方向均线兜底。
        self.use_dir_filter = config_flag(box.get("use_dir_filter", True), default=True)
        self.use_sig_filter = config_flag(box.get("use_sig_filter", True), default=True)
        # 逻辑止损开关：勾上才按这一条离场。
        self.exit_on_dir = config_flag(box.get("exit_on_dir", True), default=True)
        self.exit_on_sig = config_flag(box.get("exit_on_sig", True), default=True)
        self.exit_on_sar = config_flag(box.get("exit_on_sar", True), default=True)
        self.sar_af_start = parse_positive_float(box.get("sar_af_start", 0.02), 0.02)
        self.sar_af_step = parse_positive_float(box.get("sar_af_step", 0.02), 0.02)
        self.sar_af_max = parse_positive_float(box.get("sar_af_max", 0.2), 0.2)
        # 乖离只认这一个数。大于 0：收盘时这里查一次，下单前再用实时价查一次。0：两处都不查。
        # 旧配置里单独的勾选不再生效，避免开关关着、上限却仍在拦。
        self.max_entry_bias_atr = parse_bias_atr(box.get("max_entry_bias_atr", 2.5), 2.5)
        self.use_bias_filter = self.max_entry_bias_atr > 0
        self.bias_atr_period = _period(box.get("bias_atr_period", 20), 20, 2, 200)
        # 止损口径：fixed=开仓快照（默认）；trail=旧移动止损，仅用于对照。
        self.stop_style = parse_stop_style(box.get("stop_style", "fixed"))
        # 固定价格止损取哪条线：atr=开仓价±倍数ATR（默认）；sar=开仓 SAR。
        self.price_stop = parse_price_stop(box.get("price_stop", "atr"))
        self.stop_atr_mult = parse_stop_atr_mult(box.get("stop_atr_mult", 2.5), 2.5)
        # 方向反了要看确认：快慢线的差要超过 该倍数×ATR 才平仓，贴线来回穿不平。
        # 默认 0.1×ATR；写 0 回到原始的金叉/死叉判定。
        self.cross_buffer_atr = _non_negative_float(box.get("cross_buffer_atr", 0.1), 0.1)
        # 逻辑止损=开仓三条件任一失效（交叉反向 / 三线排列破坏 / SAR 翻向）。
        # 分界线只做开仓把关；要额外按收盘破线离场，把 logical_exit_boundary 打开。
        self.logical_exit_boundary = config_flag(
            box.get("logical_exit_boundary", False), default=False
        )
        # 分位阈值：默认 fixed，保持原来的固定倍数；quantile 时按最近窗口 |bias| 的分位。
        self.bias_mode = parse_bias_mode(box.get("bias_mode", "fixed"))
        self.bias_quantile = parse_bias_quantile(box.get("bias_quantile", 0.90), 0.90)
        self.bias_quantile_window = _period(
            box.get("bias_quantile_window", 500), 500, 50, 5000
        )
        # —— 斜率门（旧版口径，59.7.0 重写时丢失，这里恢复并用开关控制）——
        # 开关关掉时完全不看倾角，方便和不过滤的版本对照。
        self.use_slope_filter = config_flag(box.get("use_slope_filter", False), default=False)
        # 看哪根均线的倾角；0 表示跟止损均线走（旧版默认）。
        self.slope_ema = parse_ema_len(box.get("slope_ema", 0), 0) or self.stop_ema
        self.slope_min_deg = _non_negative_float(box.get("slope_min_deg", 3.0), 3.0)
        self.slope_min_t = _non_negative_float(box.get("slope_min_t", 0.0), 0.0)
        self.slope_lookback = _period(box.get("slope_lookback", 20), 20, 2, 120)
        slope_method = str(box.get("slope_method", "reg") or "reg").strip().lower()
        self.slope_method = slope_method if slope_method in {"reg", "diff"} else "reg"
        # 自适应阈值：过去 window 根 |倾角| 的分位，夹在基准 0.7~1.3 倍内。
        self.slope_adaptive = config_flag(box.get("slope_adaptive", False), default=False)
        self.slope_adaptive_quantile = min(
            max(_non_negative_float(box.get("slope_adaptive_quantile", 0.80), 0.80), 0.05),
            0.95,
        )
        self.slope_adaptive_window = _period(
            box.get("slope_adaptive_window", 500), 500, 50, 5000
        )
        self.slope_adaptive_daily = config_flag(
            box.get("slope_adaptive_daily", True), default=True
        )
        # 倾角不够就平仓：出厂关，只拦新开仓。
        self.slope_exit = config_flag(box.get("slope_exit", False), default=False)
        self._slope_cache: dict[str, tuple[str, float]] = {}
        # —— ADX 趋势强度过滤：震荡市 ADX<adx_flat 不开新仓 ——
        # 和 slope_filter 同位置同模式；开关关掉时完全不看 ADX。
        self.use_adx_filter = config_flag(box.get("use_adx_filter", False), default=False)
        self.adx_period = _period(box.get("adx_period", 14), 14, 2, 60)
        # ADX 口径：wilder=国际通用（TA-Lib 递推）；tdx=同花顺/通达信。
        adx_mode_raw = str(box.get("adx_mode", "wilder") or "").strip().lower()
        self.adx_mode = "tdx" if adx_mode_raw in {"tdx", "ths", "tonghuashun", "同花顺", "通达信"} else "wilder"
        # ADX < adx_flat 判定为无趋势（震荡），不开新仓。
        self.adx_flat = _non_negative_float(box.get("adx_flat", 20.0), 20.0)
        # ADX < adx_trend 算偏弱：和 flat 同档拦截（简单版，不分强弱降仓）。
        self.adx_trend = _non_negative_float(box.get("adx_trend", 25.0), 25.0)
        # ADX 阈值口径：fixed=直接用；percentile=把 flat/trend 当分位。
        adx_tm = str(box.get("adx_threshold_mode", "fixed") or "fixed").strip().lower()
        self.adx_threshold_mode = adx_tm if adx_tm in {"fixed", "percentile"} else "fixed"
        self.adx_quantile_window = _period(
            box.get("adx_quantile_window", 500), 500, 30, 5000
        )
        # 空着或写「跟信号周期」时，ADX 仍用信号 K 线。填日线、60 分钟等才另拉一串。
        self.adx_timeframe = str(box.get("adx_timeframe", "") or "").strip()
        # 慢跌放行：ADX 低于门槛时，方向和信号排列已连续站稳、且 DI 同向，仍允许开仓。
        # 默认关。关着时下面的拦截和以前一字不差。急跌只要 ADX 过门槛，不用等这几根。
        self.slow_trend_release = config_flag(
            box.get("slow_trend_release", False), default=False
        )
        self.slow_trend_bars = _period(box.get("slow_trend_bars", 8), 8, 2, 40)
        # —— EMA 缠绕度过滤（ema_spread_filter）——
        # 三根信号 EMA 挤得太近 = 排列本身就是噪声（震荡），不开新仓。
        # 阈值：spread < ema_spread_atr_mult × ATR 时判定为缠绕。
        self.use_ema_spread_filter = config_flag(
            box.get("use_ema_spread_filter", False), default=False
        )
        self.ema_spread_atr_mult = _non_negative_float(
            box.get("ema_spread_atr_mult", 0.5), 0.5
        )
        # —— EMA60/120 方向均线缠绕过滤（强制版）——
        # 这和上面的 spread_filter 是两回事：
        #   spread_filter 看信号 EMA5/10/20 的排列宽度（相对 ATR）
        #   dir_gap_filter 看大级别 EMA60/120 的收敛度（绝对 gap_pct）
        # 大级别收敛时 last_cross 方向信息过期，即使小级别多头排列也不开仓。
        # 默认 True，关掉等于回退到 v61.2.3 之前的行为。
        self.use_dir_gap_filter = config_flag(
            box.get("use_dir_gap_filter", True), default=True
        )
        self.dir_gap_min_pct = _non_negative_float(
            box.get("dir_gap_min_pct", 0.1), 0.1
        )
        # 尾盘空仓不开：填 0 等于关掉这一条。
        self.no_open_before_close_min = parse_close_guard_min(
            box.get("no_open_before_close_min", self.NO_OPEN_BEFORE_CLOSE_MIN),
            self.NO_OPEN_BEFORE_CLOSE_MIN,
        )

        # 收盘清仓：腿里显式选过就按腿，其次总开关，最后本节旧值。
        self.flatten_at_close = flatten_at_close_from_cfg(cfg, box, default=False)
        from src.utils.session_clock import flatten_clocks_for_symbol, session_tuples

        live = self.symbols[0] if self.symbols else ""
        self.flatten_times = flatten_clocks_for_symbol(cfg, live)
        self.entry_sessions = session_tuples(cfg, live)
        self.session_scope = scope_from_cfg(cfg)

        self.positions: dict[str, PositionState] = {
            s: PositionState(symbol=s) for s in self.symbols
        }
        self._pending: dict[str, dict[str, Any]] = {}
        self._close_side: dict[str, str] = {}
        self._close_entry: dict[str, float] = {}
        # 换月移仓：上一段结束时还拿着仓，新主力沿用这个方向，不再等三线重新排。
        self._carry_side: str | None = None
        self._carry_volume: int = 1
        # 映射过来的止损。没给就用这张合约自己的止损线。
        self._carry_stop: float = 0.0

    @property
    def slope_gate_on(self) -> bool:
        """斜率门是否真的生效：开关打开且有门槛（角度或 t 值）。"""
        return self.use_slope_filter and (self.slope_min_deg > 0 or self.slope_min_t > 0)

    @property
    def adx_gate_on(self) -> bool:
        """ADX 过滤器是否真的生效。"""
        return self.use_adx_filter and self.adx_flat > 0

    def adx_bar_period(self) -> str:
        """ADX 单独用的 K 线代码。

        空着、写「跟信号周期」、或选成和信号一样时，返回空字符串，
        计算仍用手里这串信号 K 线，哪根会开仓不变。
        """
        raw = str(getattr(self, "adx_timeframe", "") or "").strip()
        if not raw or raw in {"signal", "same", "跟信号周期"}:
            return ""
        from src.data.periods import canonical_period

        code = canonical_period(raw)
        signal = canonical_period(str(self.timeframe or "15"))
        if code == signal:
            return ""
        return code

    @property
    def uses_trend_bars(self) -> bool:
        """ADX 开着并且指定了另一档 K 线时，调度和回测才去拉那一串。"""
        return bool(self.adx_gate_on and self.adx_bar_period())

    @property
    def trend_timeframe(self) -> str:
        """给拉 K 线用的周期代码。没单独指定时是空的。"""
        return self.adx_bar_period()

    @property
    def spread_gate_on(self) -> bool:
        """EMA 缠绕度过滤器是否真的生效。"""
        return self.use_ema_spread_filter and self.ema_spread_atr_mult > 0

    @property
    def divergence_gate_on(self) -> bool:
        """发散拦截是否真的生效。只有「启用」勾选框一个开关，判据只管口径。"""
        return self.use_ema_divergence_filter

    @property
    def uses_forming_for_entry_filter(self) -> bool:
        """发散拦截生效时，收盘信号之外还要一根开仓时刻的即时K线。"""
        return self.divergence_gate_on

    def _dir_label(self) -> str:
        """方向选择器的说明名：单线写 EMA120，双线写 EMA60/120。"""
        if self.dir_single:
            return f"EMA{self.fast_ma}"
        return f"EMA{self.fast_ma}/{self.slow_ma}"

    @property
    def required_bars(self) -> int:
        """均线最长根数 + 几根缓冲，少了算不热；斜率门/ADX 门开着时还要留出回看。

        指数均线对「从哪根开始算」很敏感。预热只刚够慢线根数（例如 120+一点）时，
        EMA60/120 的金叉/死叉会比同花顺、通达信（用更长历史）晚好几根，
        短区间回测就会出现「图上已金叉、程序还在等开空」的错位。
        至少再留 3 倍慢线根数（120→360），贴近实盘默认扫描约 600 根的量级。
        """
        base = max(self.slow_ma, self.stop_ema, self.side_ema, self.sig_c)
        extra = 2
        if self.slope_gate_on:
            extra += max(2, self.slope_lookback)
        if self.adx_gate_on:
            extra += max(2, self.adx_period)
        need = base + extra + 3
        return max(need, int(self.slow_ma) * 3)

    def bind_history(
        self,
        bars: pd.DataFrame | None,
        trend_bars: pd.DataFrame | None = None,
    ) -> None:
        """回测开始前把整段指标算一遍。

        逐根重算 7 条 EMA、整段 SAR（纯 Python 循环）和全历史交叉扫描，
        总耗时按根数平方增长；这里一次算完，evaluate 只按位置取。
        列不全或数据太短时不绑定，自动退回原来的单根计算。
        """
        _ = trend_bars
        self._hist_index = None
        self._hist_prep = None
        if bars is None or len(bars) < self.required_bars:
            return
        if not {"close", "high", "low"}.issubset(bars.columns):
            return
        n = len(bars)
        close = pd.to_numeric(bars["close"], errors="coerce")
        high = bars["high"]
        low = bars["low"]
        ema_a = ema_series(close, self.sig_a)
        ema_b = ema_series(close, self.sig_b)
        ema_c = ema_series(close, self.sig_c)
        ema_fast = ema_series(close, self.fast_ma)
        ema_slow = ema_fast if self.dir_single else ema_series(close, self.slow_ma)
        ema_stop = ema_series(close, self.stop_ema)
        ema_side = (
            ema_stop if self.side_ema == self.stop_ema else ema_series(close, self.side_ema)
        )
        sar_s = sar_bull_s = None
        if self.use_sar:
            sar_s, sar_bull_s = parabolic_sar_series(
                high,
                low,
                af_start=self.sar_af_start,
                af_step=self.sar_af_step,
                af_max=self.sar_af_max,
            )

        # 交叉方向：从第一根扫到最后，O(n)，不是每根再扫一遍。
        fast_v = ema_fast.to_numpy(dtype=float, copy=False)
        slow_v = ema_slow.to_numpy(dtype=float, copy=False)
        close_v = close.to_numpy(dtype=float, copy=False)
        sides: list[str] = [""] * n
        if self.dir_single:
            for i in range(n):
                c_i, l_i = close_v[i], fast_v[i]
                if math.isnan(c_i) or math.isnan(l_i):
                    sides[i] = ""
                elif c_i > l_i:
                    sides[i] = "long"
                elif c_i < l_i:
                    sides[i] = "short"
        else:
            side = ""
            for i in range(1, n):
                f0, f1 = fast_v[i - 1], fast_v[i]
                s0, s1 = slow_v[i - 1], slow_v[i]
                if not (math.isnan(f0) or math.isnan(f1) or math.isnan(s0) or math.isnan(s1)):
                    if f0 <= s0 and f1 > s1:
                        side = "long"
                    elif f0 >= s0 and f1 < s1:
                        side = "short"
                sides[i] = side

        # 乖离率：ATR 与 |收盘-止损均线| 的比值；止损接口也用这份 ATR。
        atr_s = average_true_range(high, low, close, self.bias_atr_period)
        atr_v = pd.to_numeric(atr_s, errors="coerce").ffill().fillna(0.0)
        bias_s = (close - ema_stop).abs() / pd.to_numeric(atr_s, errors="coerce").where(
            pd.to_numeric(atr_s, errors="coerce") > 0
        )
        bias_s = bias_s.replace([math.inf, -math.inf], float("nan"))
        base = self.max_entry_bias_atr
        if base > 0 and self.bias_mode == "quantile":
            raw = bias_s.rolling(
                self.bias_quantile_window, min_periods=50
            ).quantile(self.bias_quantile)
            usable = raw.notna() & (raw > 0)
            limit_s = raw.clip(lower=base * 0.7, upper=base * 1.3).where(usable, base)
        else:
            usable = pd.Series(False, index=close.index)
            limit_s = pd.Series(float(base), index=close.index)
        bias_valid = bias_s.notna()
        extra_v = usable.to_numpy(dtype=bool, copy=False)
        limit_v = limit_s.to_numpy(dtype=float, copy=False)
        bias_v = bias_s.to_numpy(dtype=float, copy=False)
        bias_ok = bias_valid.to_numpy(dtype=bool, copy=False)

        # 斜率门：均线倾角逐根预计算（整段一次算完），评估时按位置取。
        slope_deg_v = slope_thr_v = None
        slope_t_v = None
        if self.slope_gate_on:
            if self.slope_ema == self.stop_ema:
                ema_slope = ema_stop
            elif self.slope_ema == self.side_ema:
                ema_slope = ema_side
            else:
                ema_slope = ema_series(close, self.slope_ema)
            atr14 = pd.to_numeric(average_true_range(high, low, close, 14), errors="coerce")
            ang_s = slope_angle_series(
                ema_slope, atr14, lookback=self.slope_lookback, method=self.slope_method
            )
            base_deg = float(self.slope_min_deg)
            thr_s = pd.Series(base_deg, index=close.index, dtype=float)
            if self.slope_adaptive and base_deg > 0:
                raw = ang_s.abs().rolling(
                    self.slope_adaptive_window, min_periods=50
                ).quantile(self.slope_adaptive_quantile)
                usable = raw.notna() & (raw > 0)
                thr_s = raw.clip(lower=base_deg * 0.7, upper=base_deg * 1.3).where(
                    usable, base_deg
                )
                if self.slope_adaptive_daily:
                    # 同一交易日只用当日第一根算出的阈值（旧版按交易日冻结）。
                    days = pd.Series(
                        [
                            futures_trading_day(pd.Timestamp(t).to_pydatetime()).isoformat()
                            for t in bars.index
                        ],
                        index=close.index,
                    )
                    thr_s = thr_s.groupby(days).transform("first")
            slope_deg_v = ang_s.to_numpy(dtype=float, copy=False)
            slope_thr_v = thr_s.to_numpy(dtype=float, copy=False)
            if self.slope_min_t > 0:
                slope_t_v = _slope_t_series(ema_slope, self.slope_lookback).to_numpy(
                    dtype=float, copy=False
                )

        a_v = ema_a.to_numpy(dtype=float, copy=False)
        b_v = ema_b.to_numpy(dtype=float, copy=False)
        c_v = ema_c.to_numpy(dtype=float, copy=False)
        f_v = fast_v
        l_v = slow_v
        st_v = ema_stop.to_numpy(dtype=float, copy=False)
        sd_v = ema_side.to_numpy(dtype=float, copy=False)
        sar_v = None if sar_s is None else sar_s.to_numpy(dtype=float, copy=False)
        bull_v = None if sar_bull_s is None else sar_bull_s.to_numpy(dtype=bool, copy=False)
        # ADX 趋势过滤（只在开关开时预计算，节省 CPU）。
        # 指定了另一档 K 线时，用那一串算完再对齐到信号 K 线，不能直接按下标取。
        adx_s_for_bind = None
        adx_mapped: list[float | None] | None = None
        if self.adx_gate_on:
            own_period = self.adx_bar_period()
            if own_period:
                series = self._adx_series_on(trend_bars)
                adx_mapped = _align_adx_to_signal(bars.index, series, own_period)
            else:
                from .market_state import adx_series

                _adx_s, _, _ = adx_series(
                    high, low, close, period=self.adx_period, mode=self.adx_mode
                )
                adx_s_for_bind = (
                    None if _adx_s is None else _adx_s.to_numpy(dtype=float, copy=False)
                )

        prep: list[dict[str, Any] | None] = [None] * n
        for i in range(self.required_bars - 1, n):
            if math.isnan(f_v[i]) or math.isnan(l_v[i]) or math.isnan(st_v[i]):
                continue
            prep[i] = {
                "close": float(close_v[i]),
                "e_fast": float(f_v[i]),
                "e_fast_p": float(f_v[i - 1]),
                "e_slow": float(l_v[i]),
                "e_slow_p": float(l_v[i - 1]),
                "e_stop": float(st_v[i]),
                "e_side": float(sd_v[i]),
                "va": float(a_v[i]),
                "vb": float(b_v[i]),
                "vc": float(c_v[i]),
                "last_cross": sides[i],
                "cross_up": (
                    bool(close_v[i] > f_v[i])
                    if self.dir_single
                    else bool(f_v[i - 1] <= l_v[i - 1] and f_v[i] > l_v[i])
                ),
                "cross_down": (
                    bool(close_v[i] < f_v[i])
                    if self.dir_single
                    else bool(f_v[i - 1] >= l_v[i - 1] and f_v[i] < l_v[i])
                ),
                "sar_now": None if sar_v is None else float(sar_v[i]),
                "sar_bull": None if bull_v is None else bool(bull_v[i]),
                "atr": float(atr_v.iloc[i]),
                "bias": float(bias_v[i]) if bias_ok[i] else None,
                "bias_limit": float(limit_v[i]),
                "bias_extra": bool(extra_v[i]),
                "slope_deg": None if slope_deg_v is None else float(slope_deg_v[i]),
                "slope_limit": None if slope_thr_v is None else float(slope_thr_v[i]),
                "slope_t": None if slope_t_v is None else float(slope_t_v[i]),
                "adx_now": (
                    adx_mapped[i]
                    if adx_mapped is not None
                    else (
                        None
                        if adx_s_for_bind is None or math.isnan(adx_s_for_bind[i])
                        else float(adx_s_for_bind[i])
                    )
                ),
                # 三根信号 EMA 相对 ATR 的缠绕度：(max-min) / ATR。
                # 缠在一起时这个值 < 0.5 左右（和 ema_spread_atr_mult 对比）。
                "spread_atr": (
                    (max(a_v[i], b_v[i], c_v[i]) - min(a_v[i], b_v[i], c_v[i]))
                    / float(atr_v.iloc[i])
                    if not math.isnan(a_v[i]) and not math.isnan(b_v[i]) and not math.isnan(c_v[i])
                    else None
                ),
            }
        self._hist_index = pd.DatetimeIndex(bars.index)
        self._hist_prep = prep

    def set_rollover_carry(self, side: str, volume: int = 1, stop: float | None = None) -> None:
        """
        换月映射：下一根空仓时按这个方向和手数开，不再问均线信号。

        方向和手数来自旧仓。stop 是已经按价差平移过的止损；不传就用本合约自己的止损线。
        新合约排列坏了、甚至看起来该开反方向，也不改这一笔。
        """
        text = str(side or "").strip().lower()
        self._carry_side = text if text in {"long", "short"} else None
        try:
            self._carry_volume = max(1, int(volume or 1))
        except (TypeError, ValueError):
            self._carry_volume = 1
        try:
            self._carry_stop = float(stop or 0)
        except (TypeError, ValueError):
            self._carry_stop = 0.0

    def is_flatten_time(self, now: datetime | None = None) -> bool:
        if not self.flatten_at_close:
            return False
        from src.utils.session_clock import in_flatten_window

        return in_flatten_window(self.flatten_times, now or datetime.now())

    def _is_daily_or_weekly(self) -> bool:
        """日线/周线没有盘中交易时段，别把 00:00 当成非交易时段。"""
        return str(self.timeframe or "").strip().upper() in {"D", "1D", "W", "1W", "DAY", "DAILY"}

    def _too_close_to_session_close(self, now: datetime, symbol: str | None = None) -> bool:
        """空仓专用：日盘 15:00、夜盘 23:00/02:30 前若干分钟不开。午休不算。填 0 关掉。"""
        if self.no_open_before_close_min <= 0:
            return False
        if self._is_daily_or_weekly():
            return False
        from src.utils.session_clock import near_session_close, sessions_for_symbol

        live = symbol or (self.symbols[0] if self.symbols else "")
        return near_session_close(
            now,
            sessions_for_symbol(self.cfg, live),
            minutes=self.no_open_before_close_min,
        )

    def in_entry_session(self, now: datetime, symbol: str | None = None) -> bool:
        if self._is_daily_or_weekly():
            return True
        if not scope_allows(self.session_scope, now):
            return False
        from src.utils.session_clock import in_session_windows, parse_hhmm, sessions_for_symbol

        windows = self.entry_sessions
        if symbol:
            rows = sessions_for_symbol(self.cfg, symbol)
            if rows:
                windows = [(parse_hhmm(a), parse_hhmm(b)) for a, b in rows]
        if not windows:
            return True
        return in_session_windows(windows, now)

    def on_filled(
        self,
        symbol: str,
        action: StrategyAction,
        price: float,
        volume: int,
        initial_stop: float | None = None,
        *,
        bars: pd.DataFrame | None = None,
    ) -> None:
        from src.strategy.fill_accounting import atr_from_bars, book_open_fill

        pos = self.positions.setdefault(symbol, PositionState(symbol=symbol))
        pending = self._pending.pop(symbol, None) or {}
        if action in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN):
            new_side = "long" if action == StrategyAction.BUY_OPEN else "short"
            stop_in = float(initial_stop if initial_stop is not None else pending.get("stop") or price)
            atr_v = atr_from_bars(bars, int(self.bias_atr_period or 14))

            # foreign 成交：没有预设止损时，先用 ATR/比例给出初始 stop，再交给统一方向校验
            is_foreign_case = (
                initial_stop is None
                and not pending
                and (stop_in == price or stop_in <= 0)
            )
            if is_foreign_case:
                if atr_v and atr_v > 0:
                    mult = self.stop_atr_mult * atr_v
                    stop_in = price - mult if new_side == "long" else price + mult
                    logger.info(
                        "foreign 成交重算止损 | symbol={} side={} fill={} "
                        "→ stop={} ({}xATR={:.2f})",
                        symbol, new_side, price, stop_in, self.stop_atr_mult, atr_v,
                    )
                else:
                    pct = max(0.005, float(self.stop_atr_mult or 2.5) * 0.01)
                    stop_in = price * (1 - pct if new_side == "long" else 1 + pct)
                    logger.info(
                        "foreign 成交重算止损(ATR不可用) | symbol={} side={} fill={} "
                        "→ stop={} ({:.2%})",
                        symbol, new_side, price, stop_in, pct,
                    )

            book_open_fill(
                pos,
                side=new_side,
                price=float(price or 0.0),
                volume=int(volume or 0),
                stop_in=float(stop_in or 0.0),
                atr=atr_v,
                atr_mult=float(self.stop_atr_mult or 2.0),
                log_ctx=f"symbol={symbol} engine={self.SIGNAL_NAME}",
            )
            when = pending.get("time") or datetime.now()
            pos.opened_at = when.isoformat(timespec="seconds")
        elif action == StrategyAction.CLOSE:
            if not pos.reduce_close(volume):
                if pending:
                    self._pending[symbol] = pending
                return
            self.positions[symbol] = PositionState(symbol=symbol)
            self._close_side.pop(symbol, None)
            self._close_entry.pop(symbol, None)

    def _adx_series_on(self, frame: pd.DataFrame | None) -> pd.Series | None:
        """在给定的 K 线上算 ADX。列不全或太短时返回空，调用方先不开新仓。"""
        if frame is None or len(frame) == 0:
            return None
        if not {"high", "low", "close"}.issubset(set(frame.columns)):
            return None
        from .market_state import adx_series

        adx_s, _, _ = adx_series(
            frame["high"],
            frame["low"],
            frame["close"],
            period=self.adx_period,
            mode=self.adx_mode,
        )
        if adx_s is None or len(adx_s) == 0:
            return None
        # 对齐函数按时间找「当时已经走完的那根」，索引必须是这串 K 线自己的时间。
        out = pd.Series(pd.to_numeric(adx_s, errors="coerce").to_numpy(dtype=float, copy=False))
        out.index = pd.DatetimeIndex(pd.to_datetime(frame.index))
        return out

    def evaluate(
        self,
        symbol: str,
        bars: pd.DataFrame,
        now: datetime | None = None,
        trail_bars: pd.DataFrame | None = None,
        trend_bars: pd.DataFrame | None = None,
        forming: pd.DataFrame | None = None,
    ) -> StrategyDecision:
        """空仓看信号排列 + SAR 红绿点 + 乖离率；有仓时止损跟止损均线，方向反向交叉则平。

        trend_bars 只在 ADX 另选了 K 线周期时使用，开仓和止损仍看 bars。
        forming 只供三线发散开关读取开仓即时价，不参与方向、排列或止损计算。
        """
        _ = trail_bars
        now = now or datetime.now()
        # 上一笔留下的「日线没拿到」不能带到这一笔。有仓时仍要先看止损，缺数据只拦新开仓。
        self._adx_block_reason = ""
        pos = self.positions.setdefault(symbol, PositionState(symbol=symbol))
        need = self.required_bars
        if bars is None or len(bars) < need:
            return StrategyDecision(
                StrategyAction.HOLD,
                symbol,
                f"K线不足，算不出 EMA{self.slow_ma}",
            )
        if "close" not in bars.columns:
            return StrategyDecision(StrategyAction.HOLD, symbol, "K线没有收盘价")

        bar = bars.iloc[-1]
        bar_id = str(bar.name)
        # 回测已 bind_history 预计算整段指标时按位置取；实盘/单根调用返回 None，走下面重算。
        prep = self._prep_at(bars)
        if prep is not None:
            close = float(prep["close"])
            e_fast = float(prep["e_fast"])
            e_slow = float(prep["e_slow"])
            e_stop = float(prep["e_stop"])
            e_side = float(prep["e_side"])
            va, vb, vc = float(prep["va"]), float(prep["vb"]), float(prep["vc"])
            last_cross = str(prep["last_cross"])
            cross_up = bool(prep["cross_up"])
            cross_down = bool(prep["cross_down"])
            sar_now = prep["sar_now"]
            sar_bull = prep["sar_bull"]
            atr_now = float(prep["atr"])
            slope_deg = prep.get("slope_deg")
            slope_limit = prep.get("slope_limit")
            slope_t = prep.get("slope_t")
            # adx_now 只在 bind_history 预计算时由 _prep_at 一并算出；
            # 没算或没开 ADX 过滤时 fallback 为 None，后面 749 行会检查 adx_now is not None。
            adx_now = prep.get("adx_now")
            # spread_atr 也是 bind_history 里预计算的，evaluate 末尾用。
            spread_atr_now = prep.get("spread_atr")
        else:
            close_s = pd.to_numeric(bars["close"], errors="coerce")
            ema_a = ema_series(close_s, self.sig_a)
            ema_b = ema_series(close_s, self.sig_b)
            ema_c = ema_series(close_s, self.sig_c)
            ema_fast = ema_series(close_s, self.fast_ma)
            ema_slow = ema_fast if self.dir_single else ema_series(close_s, self.slow_ma)
            ema_stop = ema_series(close_s, self.stop_ema)
            ema_side = (
                ema_stop
                if self.side_ema == self.stop_ema
                else ema_series(close_s, self.side_ema)
            )
            series_ok = (ema_a, ema_b, ema_c, ema_fast, ema_slow, ema_stop, ema_side)
            if any(pd.isna(s.iloc[i]) for s in series_ok for i in (-1, -2)):
                return StrategyDecision(StrategyAction.HOLD, symbol, "均线还没算稳")

            close = float(close_s.iloc[-1])
            e_fast, e_fast_p = float(ema_fast.iloc[-1]), float(ema_fast.iloc[-2])
            e_slow, e_slow_p = float(ema_slow.iloc[-1]), float(ema_slow.iloc[-2])
            e_stop = float(ema_stop.iloc[-1])
            e_side = float(ema_side.iloc[-1])
            va, vb, vc = float(ema_a.iloc[-1]), float(ema_b.iloc[-1]), float(ema_c.iloc[-1])
            if self.dir_single:
                last_cross = _single_line_side(close, e_fast)
                cross_up = close > e_fast
                cross_down = close < e_fast
            else:
                last_cross = _last_cross_side(ema_fast, ema_slow)
                cross_up = e_fast_p <= e_slow_p and e_fast > e_slow
                cross_down = e_fast_p >= e_slow_p and e_fast < e_slow
            sar_now, sar_bull = None, None
            if self.use_sar:
                if "high" not in bars.columns or "low" not in bars.columns:
                    return StrategyDecision(
                        StrategyAction.HOLD, symbol, "K线没有高低价，算不出 SAR"
                    )
                sar_state = parabolic_sar_last(
                    bars["high"],
                    bars["low"],
                    af_start=self.sar_af_start,
                    af_step=self.sar_af_step,
                    af_max=self.sar_af_max,
                )
                if sar_state is None:
                    return StrategyDecision(StrategyAction.HOLD, symbol, "SAR 还没算稳")
                sar_now, sar_bull = sar_state
            atr_now = None
            slope_deg = slope_limit = slope_t = None
            if self.slope_gate_on:
                if self.slope_ema == self.stop_ema:
                    ema_slope = ema_stop
                elif self.slope_ema == self.side_ema:
                    ema_slope = ema_side
                else:
                    ema_slope = ema_series(close_s, self.slope_ema)
                measure = measure_slope(
                    ema_slope,
                    latest_atr(bars, close_s),
                    lookback=self.slope_lookback,
                    method=self.slope_method,
                )
                if measure is not None:
                    slope_deg = measure.angle_deg
                    slope_t = measure.t_stat
                slope_limit = float(self.slope_min_deg)
                if self.slope_adaptive and self.slope_min_deg > 0:
                    slope_limit = adaptive_threshold_from_bars(
                        bars,
                        ema_slope,
                        base_deg=self.slope_min_deg,
                        lookback=self.slope_lookback,
                        method=self.slope_method,
                        quantile=self.slope_adaptive_quantile,
                        window=self.slope_adaptive_window,
                        daily=self.slope_adaptive_daily,
                        cache=self._slope_cache,
                        key=symbol,
                    )
            adx_now: float | None = None
            if self.adx_gate_on:
                own_period = self.adx_bar_period()
                adx_frame = trend_bars if own_period else bars
                if own_period and (adx_frame is None or len(adx_frame) == 0):
                    from src.data.periods import period_label

                    self._adx_block_reason = (
                        f"{period_label(own_period)}还没拿到，ADX 算不了，先不开新仓"
                    )
                elif adx_frame is None or "high" not in adx_frame.columns or "low" not in adx_frame.columns:
                    if own_period:
                        self._adx_block_reason = "K线没有高低价，算不出 ADX，先不开新仓"
                    else:
                        return StrategyDecision(
                            StrategyAction.HOLD, symbol, "K线没有高低价，算不出 ADX"
                        )
                else:
                    adx_s = self._adx_series_on(adx_frame)
                    if adx_s is None or len(adx_s) == 0 or pd.isna(adx_s.iloc[-1]):
                        if own_period:
                            from src.data.periods import period_label

                            self._adx_block_reason = (
                                f"{period_label(own_period)} ADX 还没算稳，先不开新仓"
                            )
                        else:
                            return StrategyDecision(StrategyAction.HOLD, symbol, "ADX 还没算稳")
                    else:
                        adx_now = float(adx_s.iloc[-1])
                        if self.adx_threshold_mode == "percentile":
                            q_flat = min(0.95, max(0.01, float(self.adx_flat) / 100.0))
                            roll = adx_s.rolling(
                                self.adx_quantile_window,
                                min_periods=max(30, self.adx_quantile_window // 2),
                            )
                            flat_q = roll.quantile(q_flat).iloc[-1]
                            if not pd.isna(flat_q):
                                self.adx_flat_abs = float(flat_q)
                            else:
                                self.adx_flat_abs = float(self.adx_flat)
                        else:
                            self.adx_flat_abs = float(self.adx_flat)

        # —— EMA 缠绕度：只在开关开时算，和 bind_history 分支的 spread_atr_now 变量同名 ——
        if prep is not None:
            # 预计算分支已经算过 spread_atr_now（第 546 行）
            pass
        else:
            # 手动分支自己算：(max(ema_a,b,c) - min(ema_a,b,c)) / ATR
            spread_atr_now: float | None = None
            if self.spread_gate_on:
                if atr_now is None or atr_now <= 0:
                    spread_atr_now = None
                else:
                    a_now = float(ema_a.iloc[-1])
                    b_now = float(ema_b.iloc[-1])
                    c_now = float(ema_c.iloc[-1])
                    spread_atr_now = (max(a_now, b_now, c_now) - min(a_now, b_now, c_now)) / atr_now

        def entry_stop(side: str, *, announce: bool = False) -> float:
            """如果这一侧真的开仓，固定止损放在哪。ATR / SAR / EMA 三选一。

            announce=True 只给马上要下的那一单。
            观望、三线没排好、分界线站错边时，也会算一个数放进记录，方便事后看。
            那不是下单，不能打「开空止损方向冲突」——否则每扫一次都像已经认定要开空。

            方向安全规则（只在真的下单时才说出来）：
              - ATR 止损：做多=收盘价减倍数，做空=收盘价加倍数，方向天然正确
              - SAR 止损：点要在仓位的保护一侧（多在下方，空在上方）
              - 止损均线：做多收盘价要在均线上方，做空收盘价要在均线下方。
                信号价到成交价之间若跳空穿过去，就改用 ATR 重新算一个安全止损。
            """
            atr_v = atr_now if atr_now is not None else latest_atr(
                bars, pd.to_numeric(bars["close"], errors="coerce"), self.bias_atr_period
            )

            def _fallback_atr(side_needed: str) -> float:
                """均线或 SAR 站错边时，用 ATR 算出一个方向正确的止损价。"""
                if atr_v and atr_v > 0:
                    mult = self.stop_atr_mult * atr_v
                    return close - mult if side_needed == "long" else close + mult
                # 连 ATR 都没有，用一个小比例兜底，避免止损贴在成交价上。
                pct = max(0.001, float(self.stop_atr_mult or 1.0) * 0.01)
                return close * (1 - pct if side_needed == "long" else 1 + pct)

            def _warn(text: str, *args: object) -> None:
                """只有真的要下单才警告。被信号或过滤器拦住时保持安静。"""
                if announce:
                    logger.warning(text, *args)

            if self.price_stop == "atr":
                if atr_v > 0:
                    mult = self.stop_atr_mult * atr_v
                    return close - mult if side == "long" else close + mult
                # ATR 停损但算不出 ATR，兜底
                return _fallback_atr(side)

            if self.use_sar and sar_now is not None and float(sar_now) > 0:
                sar_v = float(sar_now)
                # SAR 方向安全检查：SAR 必须在正确一侧
                if side == "long" and close > sar_v:
                    return sar_v  # SAR 支撑线，close 在上方
                if side == "short" and close < sar_v:
                    return sar_v  # SAR 压力线，close 在下方
                # SAR 方向冲突——信号到成交之间跳空了，用 ATR 兜底
                _warn(
                    "SAR 止损方向冲突: side={} close={} sar={}，改用 ATR 兜底 close={}",
                    side, close, sar_v, _fallback_atr(side),
                )
                return _fallback_atr(side)

            # SAR 没开、又没选 ATR 时，退回止损均线（配置里的 stop_ema，常见是 60）。
            e_stop_v = float(e_stop)
            stop_name = f"EMA{self.stop_ema}"
            if side == "long":
                if close >= e_stop_v:
                    return e_stop_v  # close 在止损均线上方，均线自然是下方支撑
                # 真要开多，但价格已经在止损均线下面，这条线不能当止损。
                _warn(
                    "{} 止损方向冲突: 开多 close={} < e_stop={}，改用 ATR 兜底 close={}",
                    stop_name, close, e_stop_v, _fallback_atr("long"),
                )
                return _fallback_atr("long")
            if side == "short":
                if close <= e_stop_v:
                    return e_stop_v  # close 在止损均线下方，均线自然是上方压力
                # 真要开空，但价格还在止损均线上面，这条线在价格下方，空单止损无效。
                _warn(
                    "{} 止损方向冲突: 开空 close={} > e_stop={}，改用 ATR 兜底 close={}",
                    stop_name, close, e_stop_v, _fallback_atr("short"),
                )
                return _fallback_atr("short")
            return _fallback_atr(side)  # should-not-happen

        if pos.side != "flat" and self.is_flatten_time(now):
            return self._close_decision(
                symbol, pos, now, bar_id, f"收盘清仓时间到，{self.DISPLAY_NAME}强制平仓"
            )

        if pos.side != "flat":
            # 方向反了要看确认：双线时快慢线的差要越过 cross_buffer_atr×ATR 才算死叉/金叉；
            # 单线按「线上多、线下空」，收盘穿到线另一侧就平，不加 ATR 缓冲。
            dir_buffer = 0.0
            dir_gap = None if self.dir_single else e_fast - e_slow
            if not self.dir_single and self.cross_buffer_atr > 0:
                atr_buf = self._ensure_atr(bars, atr_now)
                if atr_buf:
                    dir_buffer = float(atr_buf) * self.cross_buffer_atr
            return self._manage(
                symbol,
                pos,
                now,
                bar_id,
                close,
                high=float(bar.get("high", close)),
                low=float(bar.get("low", close)),
                stop_line=entry_stop(pos.side),
                side_ma=e_side,
                cross_up=cross_up,
                cross_down=cross_down,
                dir_gap=dir_gap,
                dir_buffer=dir_buffer,
                stacked=_fast_stacked(pos.side, va, vb, vc),
                sar_now=sar_now,
                sar_bull=sar_bull,
                slope_deg=slope_deg,
                slope_limit=slope_limit,
                slope_t=slope_t,
            )

        # 换月映射：空仓的第一根直接按旧方向开，不看排列、死叉或反向信号。
        # 收盘前和非交易时段先拿着这笔意图，下一根能交易再开，避免映射被时段丢掉。
        if self._carry_side in {"long", "short"}:
            wait_side = self._carry_side
            if self.is_flatten_time(now):
                return StrategyDecision(StrategyAction.HOLD, symbol, "收盘清仓时段，换月移仓等下一根")
            if not self.in_entry_session(now, symbol):
                return StrategyDecision(StrategyAction.HOLD, symbol, "非交易时段，换月移仓等下一根")
            lots = max(1, int(self._carry_volume or 1))
            carried_stop = float(self._carry_stop or 0)
            self._carry_side = None
            self._carry_stop = 0.0
            stop = carried_stop if carried_stop > 0 else entry_stop(wait_side, announce=True)
            _atr_for_snap = self._ensure_atr(bars, atr_now)
            snap = self._build_factor_snapshot(
                atr=_atr_for_snap,
                e_fast=e_fast, e_slow=e_slow, e_stop=e_stop, e_side=e_side,
                va=va, vb=vb, vc=vc,
                sar_bull=sar_bull, sar_now=sar_now,
                slope_deg=slope_deg, adx_now=adx_now, spread_atr=spread_atr_now,
            )
            return self._open(
                symbol,
                now,
                bar_id,
                close,
                wait_side,
                stop,
                va,
                vb,
                vc,
                rollover=True,
                volume=lots,
                factor_snapshot=snap,
            )

        if self.is_flatten_time(now):
            return StrategyDecision(StrategyAction.HOLD, symbol, "收盘清仓时段，不再开新仓")
        if not self.in_entry_session(now, symbol):
            return StrategyDecision(StrategyAction.HOLD, symbol, "非交易时段")
        if self._too_close_to_session_close(now, symbol):
            mins = self.no_open_before_close_min
            return StrategyDecision(
                StrategyAction.HOLD,
                symbol,
                f"空仓且收盘前{mins}分钟，不再开新仓（风险大于这段能赚的）",
            )
        if self._signaled_bar.get(symbol) == bar_id:
            return StrategyDecision(StrategyAction.HOLD, symbol, "这一根已经处理过")

        side, side_msg = self._entry_side(
            last_cross, va, vb, vc, sar_bull, e_fast=e_fast, e_slow=e_slow, close=close
        )
        if not side:
            # 以前这里只 HOLD、不带 blocked，回测「没开成」列表完全看不到。
            # 典型情况：上次死叉仍记空，但 EMA60 已重新站上 EMA120（金叉尚未
            # 被粘性状态吃进 / 或缠绕门判不可信）——图上像多，程序却静默。
            atr_v = self._ensure_atr(bars, atr_now)
            if self.dir_single:
                tip_side = _single_line_side(close, e_fast)
                if tip_side not in {"long", "short"}:
                    tip_side = last_cross if last_cross in {"long", "short"} else "long"
            elif e_fast > e_slow:
                tip_side = "long"
            elif e_fast < e_slow:
                tip_side = "short"
            else:
                tip_side = last_cross if last_cross in {"long", "short"} else "long"
            return self._hold_filter_block(
                symbol,
                bar_id,
                "dir_filter",
                side_msg or f"{self._dir_label()} 方向未定，暂不开仓",
                tip_side,
                close,
                entry_stop(tip_side),
                atr=atr_v,
            )
        wait = "空" if side == "short" else "多"

        # 开仓门槛仍是「方向 + 三线 +（可选）SAR + 过滤器」全部过才开。
        # 检查顺序保持旧版：先分界线，再三线，再 SAR……不改哪根 K 线会开仓。
        # 被拦住时仍可能算一笔假设止损写入 meta，但 announce=False，
        # 不再刷「开空止损方向冲突」——那不是已经下的单。
        if self.use_dir_filter and _broke_stop_ma(side, close, e_side):
            if self.dir_single:
                if side == "short":
                    msg = (
                        f"大方向仍是空（收盘在单线 {self._dir_label()} 下方）。"
                        f"价格 {close:.2f} 还在多空分界线 EMA{self.side_ema} {e_side:.2f} 上面，"
                        f"站错边，等跌破再开空"
                    )
                else:
                    msg = (
                        f"大方向仍是多（收盘在单线 {self._dir_label()} 上方）。"
                        f"价格 {close:.2f} 还在多空分界线 EMA{self.side_ema} {e_side:.2f} 下面，"
                        f"站错边，等站上再开多"
                    )
            elif side == "short":
                msg = (
                    f"大方向仍是空（EMA{self.fast_ma}/{self.slow_ma} 没金叉）。"
                    f"价格 {close:.2f} 还在多空分界线 EMA{self.side_ema} {e_side:.2f} 上面，"
                    f"站错边，等跌破再开空"
                )
            else:
                msg = (
                    f"大方向仍是多（EMA{self.fast_ma}/{self.slow_ma} 没死叉）。"
                    f"价格 {close:.2f} 还在多空分界线 EMA{self.side_ema} {e_side:.2f} 下面，"
                    f"站错边，等站上再开多"
                )
            atr_v = self._ensure_atr(bars, atr_now)
            return self._hold_filter_block(
                symbol, bar_id, "dir_filter", msg, side, close, entry_stop(side), atr=atr_v,
            )
        if self.use_sig_filter and not _fast_stacked(side, va, vb, vc):
            need = "多头" if side == "long" else "空头"
            if va > vb > vc:
                arranged = "多头排列"
            elif va < vb < vc:
                arranged = "空头排列"
            else:
                arranged = "还没排好"
            msg = (
                f"大方向{wait}，等 EMA{self.sig_a}/{self.sig_b}/{self.sig_c} "
                f"{need}排列（现在 {va:.2f}/{vb:.2f}/{vc:.2f} 是{arranged}）"
            )
            atr_v = self._ensure_atr(bars, atr_now)
            return self._hold_filter_block(
                symbol, bar_id, "sig_filter", msg, side, close, entry_stop(side), atr=atr_v,
            )
        if self.use_sar and sar_bull is not None:
            if side == "long" and not sar_bull:
                msg = "大方向多，但 SAR 还是绿点（价在 SAR 下方），等翻红再做多"
                atr_v = self._ensure_atr(bars, atr_now)
                return self._hold_filter_block(
                    symbol, bar_id, "sar", msg, side, close, entry_stop(side), atr=atr_v,
                    sar_bull=sar_bull,
                )
            if side == "short" and sar_bull:
                msg = "大方向空，但 SAR 还是红点（价在 SAR 上方），等翻绿再做空"
                atr_v = self._ensure_atr(bars, atr_now)
                return self._hold_filter_block(
                    symbol, bar_id, "sar", msg, side, close, entry_stop(side), atr=atr_v,
                    sar_bull=sar_bull,
                )
        if self.use_bias_filter:
            blocked, bias_msg = self._bias_blocks(
                close,
                e_stop,
                bars,
                None if prep is not None else close_s,
                None if prep is not None else ema_stop,
                precomputed=prep,
            )
            if blocked:
                atr_v = self._ensure_atr(bars, atr_now)
                return self._hold_filter_block(
                    symbol, bar_id, "bias_filter", bias_msg, side, close, entry_stop(side), atr=atr_v,
                )
        if self.slope_gate_on:
            blocked, slope_msg = self._slope_blocks(side, slope_deg, slope_limit, slope_t)
            if blocked:
                atr_v = self._ensure_atr(bars, atr_now)
                return self._hold_filter_block(
                    symbol, bar_id, "slope_filter", slope_msg, side, close, entry_stop(side), atr=atr_v,
                    slope_deg=slope_deg,
                )
        if self.adx_gate_on and self.adx_bar_period() and adx_now is None:
            from src.data.periods import period_label

            label = period_label(self.adx_bar_period())
            atr_v = self._ensure_atr(bars, atr_now)
            return self._hold_filter_block(
                symbol, bar_id, "adx_filter",
                self._adx_block_reason or f"{label} ADX 还没算稳，先不开新仓",
                side, close, entry_stop(side), atr=atr_v,
            )
        # 这根若是靠慢跌放行开的，开仓说明里带一句，方便和普通 ADX 过线区分。
        slow_note = ""
        if self.adx_gate_on and adx_now is not None:
            from src.data.periods import period_label

            flat_v = getattr(self, "adx_flat_abs", self.adx_flat)
            if adx_now < flat_v:
                label = period_label(self.adx_bar_period() or self.timeframe)
                msg = f"{label} ADX={adx_now:.1f}<{flat_v:.1f}，市场无趋势（震荡），不开新仓"
                # 开关关着：原样拦截。打开后，连续站稳且 DI 同向才跳过这一道。
                if self.slow_trend_release:
                    released, why, run = self._slow_trend_status(bars, side)
                    if released:
                        slow_note = f"慢跌放行：方向和排列已连续 {run} 根，DI 同向"
                    else:
                        msg = f"{msg}；慢跌放行未满足：{why}"
                        atr_v = self._ensure_atr(bars, atr_now)
                        return self._hold_filter_block(
                            symbol, bar_id, "adx_filter", msg, side, close, entry_stop(side), atr=atr_v,
                            adx_now=adx_now,
                        )
                else:
                    atr_v = self._ensure_atr(bars, atr_now)
                    return self._hold_filter_block(
                        symbol, bar_id, "adx_filter", msg, side, close, entry_stop(side), atr=atr_v,
                        adx_now=adx_now,
                    )
        if self.spread_gate_on and spread_atr_now is not None:
            mult = self.ema_spread_atr_mult
            if spread_atr_now < mult:
                msg = (
                    f"EMA 缠绕 spread={spread_atr_now:.2f}×ATR < {mult:.2f}×ATR，"
                    f"三线挤在一起（振荡），不开新仓"
                )
                atr_v = self._ensure_atr(bars, atr_now)
                return self._hold_filter_block(
                    symbol, bar_id, "spread_filter", msg, side, close, entry_stop(side), atr=atr_v,
                )
        if self.max_bars_from_cross > 0:
            # 交叉那根算第 1 根，age=0；离交叉越远，这笔越可能是在追行情末尾。
            age = max(0, self._signal_run(bars, side) - 1)
            if age > self.max_bars_from_cross:
                msg = (
                    f"距 EMA{self.sig_a}/{self.sig_b}/{self.sig_c} 交叉已 {age} 根，"
                    f"超过上限 {self.max_bars_from_cross} 根，不追这一段，等下一次交叉"
                )
                atr_v = self._ensure_atr(bars, atr_now)
                return self._hold_filter_block(
                    symbol,
                    bar_id,
                    "cross_age_filter",
                    msg,
                    side,
                    close,
                    entry_stop(side),
                    atr=atr_v,
                )
        _atr_for_snap = self._ensure_atr(bars, atr_now)
        # 子类扩展点：顺大逆小在这里判「逆小趋势 + 回踩到位」，并用自己的止损口径。
        # 均线波段没覆盖这个方法，返回 None，下面与旧版一字不差。
        extra = self._entry_extra_gate(
            side,
            close,
            va=va,
            vb=vb,
            vc=vc,
            e_fast=e_fast,
            e_slow=e_slow,
            e_stop=e_stop,
            e_side=e_side,
            atr=_atr_for_snap,
            sar_now=sar_now,
            symbol=symbol,
            bar_id=bar_id,
            bars=bars,
        )
        open_stop: float | None = None
        if extra is not None:
            block_stage, block_reason, extra_stop = extra
            if block_reason:
                return self._hold_filter_block(
                    symbol,
                    bar_id,
                    block_stage or "pullback",
                    block_reason,
                    side,
                    close,
                    extra_stop if extra_stop > 0 else entry_stop(side),
                    atr=_atr_for_snap,
                )
            if extra_stop > 0:
                open_stop = float(extra_stop)
        if open_stop is None:
            open_stop = entry_stop(side, announce=True)
        divergence_meta: dict[str, Any] = {}
        if self.divergence_gate_on:
            status, reason, divergence_meta = self._entry_divergence_status(bars, forming)
            if status != "pass":
                held = self._hold_filter_block(
                    symbol,
                    bar_id,
                    "divergence_filter",
                    reason,
                    side,
                    close,
                    open_stop,
                    atr=_atr_for_snap,
                )
                held.meta.update(divergence_meta)
                if status == "wait":
                    # 还没拿到开仓即时价时允许下一轮补数据；收敛本身不留待重试。
                    held.meta["retry_same_bar"] = True
                else:
                    self._signaled_bar[symbol] = bar_id
                return held
        snap = self._build_factor_snapshot(
            atr=_atr_for_snap,
            e_fast=e_fast, e_slow=e_slow, e_stop=e_stop, e_side=e_side,
            va=va, vb=vb, vc=vc,
            sar_bull=sar_bull, sar_now=sar_now,
            slope_deg=slope_deg, adx_now=adx_now, spread_atr=spread_atr_now,
        )
        snap.update(divergence_meta)
        return self._open(
            symbol, now, bar_id, close, side, open_stop, va, vb, vc,
            factor_snapshot=snap,
            slow_note=slow_note,
        )

    def _entry_divergence_status(
        self,
        bars: pd.DataFrame,
        forming: pd.DataFrame | None,
    ) -> tuple[str, str, dict[str, Any]]:
        """比较开仓即时三线宽度与参照K线，返回 pass / block / wait。

        下一根开仓K线以信号K线为参照；当根成交口径则用本根最新价替换收盘价，
        参照前一根已收K线。只读取 forming 最新收盘价，不读取其未来高低点。

        量什么由 divergence_mode 决定：
          delta          整体宽度 max-min，一阶差分 > 0（68.0.0 原口径）
          segments       快中、中慢两段各自一阶差分 > 0
          slope          整体宽度先除以 ATR，回归斜率/t/R² 三条都要过
          slope_segments 快中、中慢两段各自回归，两段都要过（B 与 C 合并）
        """
        if (
            bars is None
            or len(bars) == 0
            or forming is None
            or len(forming) == 0
            or "close" not in bars.columns
            or "close" not in forming.columns
        ):
            return "wait", "等待开仓K线即时价，暂不能判断三线是否发散", {}
        live_close = float(pd.to_numeric(forming["close"], errors="coerce").iloc[-1])
        if not math.isfinite(live_close) or live_close <= 0:
            return "wait", "开仓即时价无效，暂不能判断三线是否发散", {}

        same_bar = forming.index[-1] == bars.index[-1]
        if same_bar:
            # 本根收盘就是开仓即时价，前一根已收K线自然成为参照点。
            current = bars.copy()
            current.iloc[-1, current.columns.get_loc("close")] = live_close
        else:
            current = pd.concat([bars, forming.iloc[-1:]])
        closes = pd.to_numeric(current["close"], errors="coerce")
        if len(closes) < 3:
            return "block", "K线不足 3 根，无法判断三线是否发散，本次不开仓", {}

        e_a = ema_series(closes, self.sig_a)
        e_b = ema_series(closes, self.sig_b)
        e_c = ema_series(closes, self.sig_c)
        stack = pd.concat([e_a, e_b, e_c], axis=1)
        width = stack.max(axis=1) - stack.min(axis=1)
        # 快中、中慢两段分开看：整体宽度可能只被最慢那根拖着走。
        seg_fast = (e_a - e_b).abs()
        seg_slow = (e_b - e_c).abs()
        before = float(width.iloc[-2])
        now = float(width.iloc[-1])
        if not (math.isfinite(before) and math.isfinite(now)):
            return "block", "三线宽度算不出，无法确认发散，本次不开仓", {}

        # ATR 只用已收盘K线算，live 与回测取到的是同一根，归一化尺度才可比。
        atr = latest_atr(bars, pd.to_numeric(bars["close"], errors="coerce"), self.bias_atr_period)
        meta: dict[str, Any] = {
            "divergence_mode": self.divergence_mode,
            "divergence_atr": atr,
            "ema_spread_before": before,
            "ema_spread_now": now,
            "ema_spread_delta": now - before,
            "divergence_bar_id": str(forming.index[-1]),
        }
        mode = self.divergence_mode
        if mode == "delta":
            if now > before:
                return "pass", "", meta
            state = "收敛" if now < before else "持平"
            return "block", (
                f"EMA{self.sig_a}/{self.sig_b}/{self.sig_c} 整体宽度 "
                f"{before:.6f} → {now:.6f}（{state} {now - before:+.6f}），"
                "开仓即时未发散，放弃本次信号"
            ), meta

        if mode == "segments":
            fast_before, fast_now = float(seg_fast.iloc[-2]), float(seg_fast.iloc[-1])
            slow_before, slow_now = float(seg_slow.iloc[-2]), float(seg_slow.iloc[-1])
            meta.update(
                {
                    "divergence_seg_fast": fast_now,
                    "divergence_seg_slow": slow_now,
                }
            )
            if fast_now > fast_before and slow_now > slow_before:
                return "pass", "", meta
            stuck = "快中" if fast_now <= fast_before else "中慢"
            return "block", (
                f"EMA{self.sig_a}/{self.sig_b}/{self.sig_c} {stuck}段没有继续扩张"
                f"（快中 {fast_before:.6f}→{fast_now:.6f}，"
                f"中慢 {slow_before:.6f}→{slow_now:.6f}），"
                "开仓即时未发散，放弃本次信号"
            ), meta

        window = self.divergence_lookback + 1
        if len(width) < window:
            return (
                "block",
                f"K线不足 {window} 根，无法算三线扩张斜率，本次不开仓",
                meta,
            )
        scale = atr if math.isfinite(atr) and atr > 1e-12 else max(abs(now), abs(before), 1e-6)

        def judge(series: pd.Series) -> tuple[bool, float, float, float]:
            values = [float(v) / scale for v in series.iloc[-window:]]
            return divergence_slope_ok(
                values,
                min_slope=self.divergence_min_slope,
                min_t=self.divergence_min_t,
                min_r2=self.divergence_min_r2,
            )

        gate = (
            f"门槛 斜率>{self.divergence_min_slope:.4f}×ATR/根、"
            f"t≥{self.divergence_min_t:.2f}、R²≥{self.divergence_min_r2:.2f}"
        )
        if mode == "slope":
            ok, slope, t_stat, r2 = judge(width)
            meta.update(
                {"divergence_slope": slope, "divergence_t": t_stat, "divergence_r2": r2}
            )
            if ok:
                return "pass", "", meta
            return "block", (
                f"EMA{self.sig_a}/{self.sig_b}/{self.sig_c} 整体宽度最近 {window} 根"
                f"斜率 {slope:+.4f}×ATR/根（t={t_stat:.2f}，R²={r2:.2f}），"
                f"未达{gate}，放弃本次信号"
            ), meta

        ok_fast, slope_fast, t_fast, r2_fast = judge(seg_fast)
        ok_slow, slope_slow, t_slow, r2_slow = judge(seg_slow)
        meta.update(
            {
                "divergence_seg_fast_slope": slope_fast,
                "divergence_seg_slow_slope": slope_slow,
                "divergence_seg_fast_r2": r2_fast,
                "divergence_seg_slow_r2": r2_slow,
            }
        )
        if ok_fast and ok_slow:
            return "pass", "", meta
        stuck = "快中" if not ok_fast else "中慢"
        return "block", (
            f"EMA{self.sig_a}/{self.sig_b}/{self.sig_c} {stuck}段扩张不成立"
            f"（快中 斜率 {slope_fast:+.4f} t={t_fast:.2f} R²={r2_fast:.2f}；"
            f"中慢 斜率 {slope_slow:+.4f} t={t_slow:.2f} R²={r2_slow:.2f}），"
            f"{gate}，放弃本次信号"
        ), meta

    def _entry_extra_gate(
        self,
        side: str,
        close: float,
        *,
        va: float,
        vb: float,
        vc: float,
        e_fast: float,
        e_slow: float,
        e_stop: float,
        e_side: float,
        atr: float | None,
        sar_now: float | None,
        symbol: str,
        bar_id: str,
        bars: pd.DataFrame,
    ) -> tuple[str, str, float] | None:
        """开仓前最后一道扩展：子类可在这里改判据、换止损口径。

        返回 (拦截阶段, 拦截说明, 止损价)：
          说明非空 → 这一根不开，按拦截记录返回 HOLD（止损价只写进记录）；
          说明为空 → 放行，止损价 >0 时用它，否则用下面的默认止损。
        返回 None → 不做额外判断（均线波段自己就是这一种）。
        """
        _ = (side, close, va, vb, vc, e_fast, e_slow, e_stop, e_side)
        _ = (atr, sar_now, symbol, bar_id, bars)
        return None

    def _slow_trend_status(
        self, bars: pd.DataFrame, side: str
    ) -> tuple[bool, str, int]:
        """ADX 力度不够时，看方向有没有已经慢慢站稳。

        三件一起才放行：方向均线连续站在这一边、信号均线连续排好、当前这根 DI 同向。
        少一条就继续等。DI 用 ADX 的周期，和过滤器里单独的 DI 开关互不替代。
        返回 (能不能放行, 不能放行的原因, 已经连续的根数)。
        """
        need = int(self.slow_trend_bars)
        run = self._aligned_run(bars, side)
        if run < need:
            return False, f"方向和排列只连续 {run} 根，需要 {need} 根", run
        agreed, why = self._di_agrees(bars, side)
        if not agreed:
            return False, why, run
        return True, "", run

    def _signal_run(self, bars: pd.DataFrame, side: str) -> int:
        """从最新一根往回数，信号三线保持同向排列的连续根数，交叉那根算第 1 根。"""
        if "close" not in bars.columns or len(bars) == 0 or side not in {"long", "short"}:
            return 0
        close_s = pd.to_numeric(bars["close"], errors="coerce")
        line_a = ema_series(close_s, self.sig_a)
        line_b = ema_series(close_s, self.sig_b)
        line_c = ema_series(close_s, self.sig_c)
        count = 0
        for i in range(len(close_s) - 1, -1, -1):
            values = (line_a.iloc[i], line_b.iloc[i], line_c.iloc[i])
            if any(pd.isna(item) for item in values):
                break
            va, vb, vc = (float(item) for item in values)
            if not _fast_stacked(side, va, vb, vc):
                break
            count += 1
        return count

    def _aligned_run(self, bars: pd.DataFrame, side: str) -> int:
        """从最新一根往回数，方向均线和信号排列同时成立的连续根数。"""
        if "close" not in bars.columns or len(bars) == 0:
            return 0
        close_s = pd.to_numeric(bars["close"], errors="coerce")
        fast = ema_series(close_s, self.fast_ma)
        slow = fast if self.dir_single else ema_series(close_s, self.slow_ma)
        line_a = ema_series(close_s, self.sig_a)
        line_b = ema_series(close_s, self.sig_b)
        line_c = ema_series(close_s, self.sig_c)
        count = 0
        for i in range(len(close_s) - 1, -1, -1):
            values = (
                close_s.iloc[i],
                fast.iloc[i],
                slow.iloc[i],
                line_a.iloc[i],
                line_b.iloc[i],
                line_c.iloc[i],
            )
            if any(pd.isna(item) for item in values):
                break
            px, e_fast, e_slow, va, vb, vc = (float(item) for item in values)
            # 贴在一起不算站稳，必须明确站在趋势一侧；单线看收盘，双线看快慢线。
            if side == "long" and not (px > e_fast if self.dir_single else e_fast > e_slow):
                break
            if side == "short" and not (px < e_fast if self.dir_single else e_fast < e_slow):
                break
            if side not in {"long", "short"}:
                break
            if not _fast_stacked(side, va, vb, vc):
                break
            count += 1
        return count

    def _di_agrees(self, bars: pd.DataFrame, side: str) -> tuple[bool, str]:
        """当前这根的 DI 是否和开仓方向一致。相等不算同向。算不出来就当没满足。"""
        if "high" not in bars.columns or "low" not in bars.columns:
            return False, "没有高低价，DI 算不了"
        try:
            import talib

            period = max(2, int(self.adx_period))
            # 转成数组再取最后一格。直接用带时间的序列时，-1 会被当成时间标签。
            high = pd.to_numeric(bars["high"], errors="coerce").to_numpy(dtype=float)
            low = pd.to_numeric(bars["low"], errors="coerce").to_numpy(dtype=float)
            close = pd.to_numeric(bars["close"], errors="coerce").to_numpy(dtype=float)
            plus = talib.PLUS_DI(high, low, close, timeperiod=period)
            minus = talib.MINUS_DI(high, low, close, timeperiod=period)
        except Exception:
            return False, "DI 还没算稳"
        if plus is None or minus is None or len(plus) == 0 or len(minus) == 0:
            return False, "DI 还没算稳"
        if np.isnan(plus[-1]) or np.isnan(minus[-1]):
            return False, "DI 还没算稳"
        up = float(plus[-1])
        down = float(minus[-1])
        if side == "long" and up > down:
            return True, ""
        if side == "short" and down > up:
            return True, ""
        return False, f"DI 还没同向（+DI {up:.1f}，-DI {down:.1f}）"

    def _entry_side(
        self,
        last_cross: str,
        va: float,
        vb: float,
        vc: float,
        sar_bull: bool | None,
        *,
        e_fast: float,
        e_slow: float,
        close: float | None = None,
    ) -> tuple[str, str]:
        """按勾选的开仓条件决定做多/做空。返回 (方向, 不能开仓的说明)。

        关键设计：双线 use_dir_filter=True 时，必须同时满足——
          1. last_cross 存在（历史上发生过金叉/死叉）
          2. 当前 EMA_fast / EMA_slow 方向和 last_cross 一致
          3. EMA_fast / EMA_slow 没有缠绕（差距不能太小）
        否则 last_cross 就是过时的信息，不能用来开仓。
        单线模式不看交叉：收盘在线上做多、线下做空，贴线不算方向。
        """
        if self.use_dir_filter:
            if self.dir_single:
                line = float(e_fast)
                price = float(close) if close is not None else line
                side = _single_line_side(price, line)
                if side:
                    return side, ""
                return "", (
                    f"收盘 {price:.2f} 贴着单线 EMA{self.fast_ma}={line:.2f}，"
                    f"线上多线下空，方向未定"
                )
            if not last_cross:
                return "", (
                    f"还没有 EMA{self.fast_ma}/{self.slow_ma} 金叉或死叉，"
                    f"EMA{self.fast_ma}={e_fast:.2f} EMA{self.slow_ma}={e_slow:.2f}"
                )
            # ── EMA_fast/slow 缠绕检测（大级别方向过滤）──
            # 关掉 use_dir_gap_filter 或 dir_gap_min_pct=0 就跳过这一层。
            slow_ref = max(abs(e_slow), 1.0)
            gap_pct = abs(e_fast - e_slow) / slow_ref * 100.0
            if self.use_dir_gap_filter and self.dir_gap_min_pct > 0 and gap_pct < self.dir_gap_min_pct:
                return "", (
                    f"EMA{self.fast_ma}/{self.slow_ma} 缠绕中（差距 {gap_pct:.3f}% < {self.dir_gap_min_pct:.2f}%），"
                    f"last_cross='{last_cross}' 不可信，不开新仓"
                )
            # 方向一致性：last_cross 必须和当前 EMA_fast vs EMA_slow 位置一致
            if last_cross == "long" and e_fast <= e_slow:
                return "", (
                    f"EMA{self.fast_ma}/{self.slow_ma} 上次金叉记为多，"
                    f"但现在 EMA{self.fast_ma}={e_fast:.2f} 已经跌到 EMA{self.slow_ma}={e_slow:.2f} 下方"
                )
            if last_cross == "short" and e_fast >= e_slow:
                return "", (
                    f"EMA{self.fast_ma}/{self.slow_ma} 上次死叉记为空，"
                    f"但现在 EMA{self.fast_ma}={e_fast:.2f} 已经涨到 EMA{self.slow_ma}={e_slow:.2f} 上方"
                )
            return last_cross, ""
        if self.use_sig_filter:
            if _fast_stacked("long", va, vb, vc):
                return "long", ""
            if _fast_stacked("short", va, vb, vc):
                return "short", ""
            return "", f"方向选择器已关，等 EMA{self.sig_a}/{self.sig_b}/{self.sig_c} 按方向排列"
        if self.use_sar and sar_bull is not None:
            return ("long" if sar_bull else "short"), ""
        if last_cross:
            return last_cross, ""
        return "", "开仓条件全关，无法确定方向"

    def _slope_blocks(
        self,
        side: str,
        deg: float | None,
        limit: float | None,
        t_stat: float | None,
    ) -> tuple[bool, str]:
        """斜率门：均线倾角不够陡就往震荡处理，拦下这一笔开仓。"""
        n = int(self.slope_lookback)
        period = int(self.slope_ema)
        want = "多" if side == "long" else "空"
        if deg is None or not math.isfinite(float(deg)):
            return True, f"EMA{period} 倾角还没算稳，先不开{want}"
        ang = float(deg)
        thr = float(limit) if limit is not None else float(self.slope_min_deg)
        note = ""
        if self.slope_adaptive and self.slope_min_deg > 0 and abs(thr - self.slope_min_deg) > 1e-9:
            note = f"（自适应阈值 {thr:.1f}°，基准 {self.slope_min_deg:g}°）"
        if self.slope_min_deg > 0:
            if side == "long" and ang < thr:
                return True, (
                    f"EMA{period} 近 {n} 根倾角 {ang:.1f}°，不够往上（要 ≥ {thr:g}°），"
                    f"走平或在往下，当震荡不开多{note}"
                )
            if side == "short" and ang > -thr:
                return True, (
                    f"EMA{period} 近 {n} 根倾角 {ang:.1f}°，不够往下（要 ≤ -{thr:g}°），"
                    f"走平或在往上，当震荡不开空{note}"
                )
        if self.slope_min_t > 0:
            if t_stat is None or math.isnan(float(t_stat)):
                return True, (
                    f"EMA{period} 近 {n} 根斜率 t 值算不出（{self.slope_method} 口径），"
                    f"这条线不够可信，当震荡不开{want}"
                )
            if abs(float(t_stat)) < self.slope_min_t:
                return True, (
                    f"EMA{period} 近 {n} 根斜率 t 值 {float(t_stat):.2f}，"
                    f"绝对值低于 {self.slope_min_t:g}，这条线不够可信，当震荡不开{want}"
                )
        return False, ""

    def _bias_blocks(
        self,
        close: float,
        stop_ma: float,
        bars: pd.DataFrame,
        close_s: pd.Series | None = None,
        ema_stop: pd.Series | None = None,
        *,
        precomputed: dict[str, Any] | None = None,
    ) -> tuple[bool, str]:
        """价格离止损均线超过阈值就不追，等回调。0=关掉；quantile 用历史分位。"""
        base = self.max_entry_bias_atr
        if base <= 0:
            return False, ""
        if precomputed is not None:
            bias = float(precomputed["bias"]) if precomputed.get("bias") is not None else float("nan")
            limit = float(precomputed["bias_limit"])
            extra = f"（{self.bias_quantile:.0%}分位，基准{base:g}倍）" if precomputed.get("bias_extra") else ""
        else:
            if close_s is None or ema_stop is None or "high" not in bars.columns or "low" not in bars.columns:
                return False, ""
            atr_s = average_true_range(
                bars["high"], bars["low"], bars["close"], self.bias_atr_period
            )
            if len(atr_s) != len(close_s):
                return False, ""
            atr_s = pd.to_numeric(atr_s, errors="coerce")
            bias_s = (pd.to_numeric(close_s, errors="coerce") - pd.to_numeric(ema_stop, errors="coerce")).abs()
            bias_s = bias_s / atr_s.where(atr_s > 0)
            bias_s = bias_s.replace([math.inf, -math.inf], float("nan"))
            current = bias_s.iloc[-1]
            if not math.isfinite(float(current)):
                return False, ""
            bias = float(current)
            limit = base
            extra = ""
            if self.bias_mode == "quantile":
                hist = bias_s.dropna().iloc[-self.bias_quantile_window :]
                if len(hist) >= 50:
                    raw = float(hist.quantile(self.bias_quantile))
                    if math.isfinite(raw) and raw > 0:
                        limit = min(max(raw, base * 0.7), base * 1.3)
                        extra = f"（{self.bias_quantile:.0%}分位，基准{base:g}倍）"
        if not math.isfinite(bias) or bias <= limit:
            return False, ""
        return True, (
            f"乖离率 {bias:.2f} 倍ATR 超过上限 {limit:.2f}{extra}，"
            f"离止损均线 EMA{self.stop_ema}={stop_ma:.2f} 太远，不追，等回调"
        )

    def adopt_position(
        self,
        symbol: str,
        side: str,
        volume: int,
        entry_price: float,
        *,
        bars: pd.DataFrame | None = None,
        trail_bars: pd.DataFrame | None = None,
        trend_bars: pd.DataFrame | None = None,
        current_price: float = 0.0,
    ) -> float:
        """接管柜台仓：固定止损挂 SAR（否则挂止损均线）；若已在现价不利侧，外扩 0.5×ATR。"""
        super().adopt_position(
            symbol,
            side,
            volume,
            entry_price,
            bars=bars,
            trail_bars=trail_bars,
            trend_bars=trend_bars,
            current_price=current_price,
        )
        pos = self.positions.get(symbol)
        if pos is None or pos.side == "flat" or bars is None or len(bars) < 2:
            return 0.0
        close = pd.to_numeric(bars["close"], errors="coerce").astype(float)
        stop = 0.0
        if self.use_sar and "high" in bars.columns and "low" in bars.columns:
            sar = parabolic_sar(
                bars["high"],
                bars["low"],
                af_start=self.sar_af_start,
                af_step=self.sar_af_step,
                af_max=self.sar_af_max,
            )
            if len(sar) and not pd.isna(sar.iloc[-1]):
                stop = float(sar.iloc[-1])
        if not math.isfinite(stop) or stop <= 0:
            ema_stop = ema_series(close, self.stop_ema)
            stop = float(ema_stop.iloc[-1]) if len(ema_stop) else 0.0
        if not math.isfinite(stop) or stop <= 0:
            return 0.0
        atr = latest_atr(bars, close)
        if self.price_stop == "atr":
            atr_fixed = latest_atr(bars, close, self.bias_atr_period)
            if atr_fixed > 0:
                mult = self.stop_atr_mult * atr_fixed
                stop = float(close.iloc[-1]) - mult if side == "long" else float(close.iloc[-1]) + mult
        stop = self._safe_adopt_stop(side, stop, current_price, atr)
        pos.initial_stop = stop
        pos.trail_stop = stop
        pos.trail_armed = True
        return stop

    def _stop_label(self) -> str:
        """固定止损线的名字：ATR 或 SAR。"""
        if self.price_stop == "atr":
            return f"{self.stop_atr_mult:g}×ATR{self.bias_atr_period}"
        return "SAR" if self.use_sar else f"EMA{self.stop_ema}"

    def _manage(
        self,
        symbol: str,
        pos: PositionState,
        now: datetime,
        bar_id: str,
        close: float,
        *,
        high: float,
        low: float,
        stop_line: float,
        side_ma: float,
        cross_up: bool,
        cross_down: bool,
        dir_gap: float | None = None,
        dir_buffer: float = 0.0,
        stacked: bool | None = None,
        sar_now: float | None = None,
        sar_bull: bool | None = None,
        slope_deg: float | None = None,
        slope_limit: float | None = None,
        slope_t: float | None = None,
    ) -> StrategyDecision:
        # 固定价格止损：只认开仓时的快照；旧仓没有快照时用当前线补一次，之后不再移动。
        # stop_style=trail 仅用于对照旧行为：每根把止损线往上/往下推。
        if self.stop_style == "trail":
            judge_stop = float(pos.trail_stop or pos.initial_stop or stop_line or 0.0)
            if stop_line > 0:
                pos.trail_stop = float(stop_line)
        else:
            if not pos.initial_stop:
                pos.initial_stop = float(pos.trail_stop or stop_line or 0.0)
                if not pos.trail_stop:
                    pos.trail_stop = pos.initial_stop
            judge_stop = float(pos.initial_stop or pos.trail_stop or 0.0)

        # 逻辑止损=开仓三条件任一失效：方向交叉反向 / 三线排列破坏 / SAR 翻向。
        # 先走逻辑，逻辑没破再看固定价格止损兜底。
        # 方向反了要看确认：快慢线的差要越过 dir_buffer（=cross_buffer_atr×ATR）才算换向，
        # 贴线来回穿（差不到一个缓冲区）不平仓。dir_buffer 为 0 时退回当根交叉事件。
        if dir_buffer > 0 and dir_gap is not None:
            opposite = (pos.side == "long" and dir_gap < -dir_buffer) or (
                pos.side == "short" and dir_gap > dir_buffer
            )
            crossed_down = pos.side == "long"
        else:
            opposite = (pos.side == "long" and cross_down) or (pos.side == "short" and cross_up)
            crossed_down = cross_down
        if self.exit_on_dir and opposite:
            if self.dir_single:
                word = "跌破" if pos.side == "long" else "站上"
                return self._close_decision(
                    symbol,
                    pos,
                    now,
                    bar_id,
                    f"收盘 {close:.2f} {word}单线 EMA{self.fast_ma}，"
                    f"线下空线上多，方向反了，平"
                    f"{'多' if pos.side == 'long' else '空'}",
                )
            detail = ""
            if dir_buffer > 0 and dir_gap is not None:
                detail = f"（快慢线差 {dir_gap:+.2f}，已超过缓冲 {dir_buffer:.2f}）"
            return self._close_decision(
                symbol,
                pos,
                now,
                bar_id,
                f"EMA{self.fast_ma}/{self.slow_ma}"
                f"{'死叉' if crossed_down else '金叉'}{detail}，大方向反了，平"
                f"{'多' if pos.side == 'long' else '空'}",
            )
        if self.exit_on_sig and stacked is False:
            return self._close_decision(
                symbol,
                pos,
                now,
                bar_id,
                f"短期 EMA{self.sig_a}/{self.sig_b}/{self.sig_c} "
                f"{'多头' if pos.side == 'long' else '空头'}排列破坏，开仓逻辑不成立，平"
                f"{'多' if pos.side == 'long' else '空'}",
            )
        if self.exit_on_sar and self.use_sar and sar_bull is not None:
            against = (pos.side == "long" and not sar_bull) or (pos.side == "short" and sar_bull)
            if against:
                dot = "绿点" if pos.side == "long" else "红点"
                text = f"{sar_now:.2f}" if sar_now is not None else "另一侧"
                return self._close_decision(
                    symbol,
                    pos,
                    now,
                    bar_id,
                    f"SAR 翻{dot}（收盘 {close:.2f} 到 SAR {text} "
                    f"{'下方' if pos.side == 'long' else '上方'}），开仓逻辑不成立，平"
                    f"{'多' if pos.side == 'long' else '空'}",
                )
        if self.logical_exit_boundary and _broke_stop_ma(pos.side, close, side_ma):
            side_name = "跌破" if pos.side == "long" else "站上"
            return self._close_decision(
                symbol,
                pos,
                now,
                bar_id,
                f"收盘 {close:.2f} {side_name}多空分界线 EMA{self.side_ema}={side_ma:.2f}，"
                f"结构破了，平{'多' if pos.side == 'long' else '空'}",
            )

        stop_word = "移动" if self.stop_style == "trail" else "固定"
        stop_note = "" if self.stop_style == "trail" else "（开仓后不再移动）"
        if judge_stop > 0 and stop_triggered(
            side=pos.side, stop=judge_stop, close=close, high=high, low=low, mode=self.stop_mode
        ):
            return self._close_decision(
                symbol,
                pos,
                now,
                bar_id,
                f"碰到{stop_word} {self._stop_label()} 止损 {judge_stop:.2f}，平仓",
                stop_price=judge_stop,
            )

        if self.slope_gate_on and self.slope_exit:
            blocked, slope_msg = self._slope_blocks(pos.side, slope_deg, slope_limit, slope_t)
            if blocked:
                return self._close_decision(
                    symbol,
                    pos,
                    now,
                    bar_id,
                    f"倾角不够就平仓：{slope_msg}",
                )

        return StrategyDecision(
            StrategyAction.HOLD,
            symbol,
            f"{self.DISPLAY_NAME}持有{'多' if pos.side == 'long' else '空'}，"
            f"{stop_word}止损 {self._stop_label()}={judge_stop:.2f}{stop_note}",
            stop_price=judge_stop,
            entry_price=pos.entry_price,
        )

    def _open(
        self,
        symbol: str,
        now: datetime,
        bar_id: str,
        entry: float,
        side: str,
        stop: float,
        e_a: float,
        e_b: float,
        e_c: float,
        *,
        rollover: bool = False,
        volume: int | None = None,
        factor_snapshot: dict[str, Any] | None = None,
        slow_note: str = "",
    ) -> StrategyDecision:
        action = StrategyAction.BUY_OPEN if side == "long" else StrategyAction.SELL_OPEN
        if rollover:
            text = (
                f"换月移仓：上一段还是{'多' if side == 'long' else '空'}，"
                f"新主力同方向开{'多' if side == 'long' else '空'}，"
                f"止损改挂 {self._stop_label()}={stop:.2f}"
            )
        else:
            parts: list[str] = []
            if self.use_dir_filter:
                parts.append(f"{self._dir_label()}方向")
            if self.use_sig_filter:
                parts.append(f"EMA{self.sig_a}/{self.sig_b}/{self.sig_c}排列")
            if self.divergence_gate_on:
                parts.append("三线发散")
            if self.use_sar:
                parts.append("SAR红点" if side == "long" else "SAR绿点")
            if self.use_bias_filter:
                parts.append("乖离率通过")
            text = (
                f"{self.DISPLAY_NAME}（{' + '.join(parts) or '仅价格止损'}），开"
                f"{'多' if side == 'long' else '空'} "
                f"（EMA{self.sig_a}={e_a:.2f} {self.sig_b}={e_b:.2f} {self.sig_c}={e_c:.2f}），"
                f"止损 {self._stop_label()}={stop:.2f}"
            )
            if slow_note:
                text = f"{text}。{slow_note}"
        self._pending[symbol] = {"time": now, "stop": stop, "bar_id": bar_id}
        self._signaled_bar[symbol] = bar_id
        logger.info("{} {}", symbol, text)
        meta: dict[str, Any] = {"signal": self.SIGNAL_NAME, "bar_id": bar_id}
        # 展开开仓因子快照：让回测成交里的 atr / score 等字段有值。
        if factor_snapshot:
            meta.update(factor_snapshot)
        if rollover:
            meta["rollover_carry"] = True
            try:
                meta["volume"] = max(1, int(volume or 1))
            except (TypeError, ValueError):
                meta["volume"] = 1
        return StrategyDecision(
            action,
            symbol,
            text,
            stop_price=stop,
            entry_price=entry,
            meta=meta,
        )

    def _build_factor_snapshot(
        self,
        *,
        atr: float | None,
        e_fast: float | None = None,
        e_slow: float | None = None,
        e_stop: float | None = None,
        e_side: float | None = None,
        va: float | None = None,
        vb: float | None = None,
        vc: float | None = None,
        sar_bull: bool | None = None,
        sar_now: float | None = None,
        slope_deg: float | None = None,
        adx_now: float | None = None,
        spread_atr: float | None = None,
    ) -> dict[str, Any]:
        """构造开仓因子快照 dict。

        填的字段既服务多因子回测成交衰减表（atr / score），
        也保留 ema_swing 自身的开仓上下文，方便后验分析。
        """
        snap: dict[str, Any] = {}
        if atr is not None and atr > 0:
            snap["atr"] = float(atr)
        # score：按"启用的过滤器里实际通过的比例"算一个 0~1 的粗分。
        # 能走到这里说明所有启用的过滤器都通过了，所以分母就是启用的数量。
        filters_enabled = 0
        if self.use_dir_filter:
            filters_enabled += 1
        if self.use_sig_filter:
            filters_enabled += 1
        if self.use_sar:
            filters_enabled += 1
        if self.use_bias_filter:
            filters_enabled += 1
        if self.slope_gate_on:
            filters_enabled += 1
        if self.adx_gate_on:
            filters_enabled += 1
        if self.spread_gate_on:
            filters_enabled += 1
        # 基础项（方向 + 信号排列）总是算，避免 0 分母
        total = max(filters_enabled, 2)
        # 额外加权：ATR 越大 +0.1，ADX 越高 +0.1，斜率越陡 +0.1
        strength_bonus = 0.0
        if adx_now is not None and adx_now > 25:
            strength_bonus += 0.1
        if slope_deg is not None and abs(slope_deg) > 5:
            strength_bonus += 0.1
        snap["score"] = min(1.0, round(1.0 * (filters_enabled / max(total, 1)) + strength_bonus, 3))
        # EMA 快照
        if e_fast is not None:
            snap["ema_dir_fast"] = float(e_fast)
        if e_slow is not None:
            snap["ema_dir_slow"] = float(e_slow)
        if e_stop is not None:
            snap["ema_stop"] = float(e_stop)
        if e_side is not None:
            snap["ema_side"] = float(e_side)
        if va is not None:
            snap["ema_sig_a"] = float(va)
        if vb is not None:
            snap["ema_sig_b"] = float(vb)
        if vc is not None:
            snap["ema_sig_c"] = float(vc)
        if sar_bull is not None:
            snap["sar_bull"] = bool(sar_bull)
        if sar_now is not None:
            snap["sar_now"] = float(sar_now)
        if slope_deg is not None:
            snap["slope_deg"] = float(slope_deg)
        if adx_now is not None:
            snap["adx_now"] = float(adx_now)
        if spread_atr is not None:
            snap["spread_atr"] = float(spread_atr)
        return snap

    def _ensure_atr(self, bars: pd.DataFrame, atr_now: float | None) -> float | None:
        """拿一个可用的 ATR 值：已经算过就直接用，否则即时算一根。"""
        if atr_now is not None and atr_now > 0:
            return float(atr_now)
        try:
            close_s = pd.to_numeric(bars["close"], errors="coerce")
            v = latest_atr(bars, close_s, self.bias_atr_period)
            if v is not None and v > 0:
                return float(v)
        except Exception:  # noqa: BLE001
            return None
        return None

    def _hold_filter_block(
        self,
        symbol: str,
        bar_id: str,
        stage: str,
        reason: str,
        side: str,
        close: float,
        stop: float,
        *,
        atr: float | None = None,
        sar_bull: bool | None = None,
        slope_deg: float | None = None,
        adx_now: float | None = None,
    ) -> StrategyDecision:
        """被某个过滤器拦截时返回 HOLD，同时 meta 带快照供事后分析用。

        stage 取值（与 evaluate 里的 return 点一一对应）:
          dir_filter  多空分界线站错边
          sig_filter  三线排列没成形
          sar         SAR 红绿点未通过
          bias_filter 乖离率太远
          slope_filter 均线倾角不够陡
          adx_filter  ADX 太低震荡
          spread_filter EMA 三线挤一起
          divergence_filter 开仓即时三线宽度未按 divergence_mode 口径确认扩张
          cross_age_filter 距三线交叉的根数超过 max_bars_from_cross
          pullback    顺大逆小：逆小趋势/回踩没到位（子类给的拦截阶段）
        """
        meta: dict[str, Any] = {
            "blocked": True,
            "block_stage": stage,
            "bar_id": bar_id,
            "side": side,
            "entry_price": float(close),
            "stop_price": float(stop),
            "atr": float(atr) if atr is not None and atr > 0 else None,
        }
        if sar_bull is not None:
            meta["sar_bull"] = bool(sar_bull)
        if slope_deg is not None:
            meta["slope_deg"] = float(slope_deg)
        if adx_now is not None:
            meta["adx_now"] = float(adx_now)
        return StrategyDecision(
            StrategyAction.HOLD, symbol, reason, meta=meta
        )

    def _close_decision(
        self,
        symbol: str,
        pos: PositionState,
        now: datetime,
        bar_id: str,
        reason: str,
        *,
        stop_price: float | None = None,
    ) -> StrategyDecision:
        self._pending[symbol] = {"time": now, "bar_id": bar_id}
        self._close_side[symbol] = pos.side
        self._close_entry[symbol] = float(pos.entry_price or 0.0)
        return StrategyDecision(
            StrategyAction.CLOSE,
            symbol,
            reason,
            entry_price=pos.entry_price,
            stop_price=stop_price if stop_price is not None else (pos.trail_stop or pos.initial_stop),
        )


def _period(value: Any, default: int, lo: int, hi: int) -> int:
    """均线根数。写错就用出厂值。"""
    try:
        out = int(float(value))
    except (TypeError, ValueError):
        return int(default)
    return max(int(lo), min(int(hi), out))


def parse_close_guard_min(value: Any, default: int = 30) -> int:
    """尾盘空仓不开的分钟数。0=关掉。最多 180（三个小时）。"""
    return _period(value, default, 0, 180)


def parse_positive_float(value: Any, default: float) -> float:
    """正浮点数参数（SAR 加速等）。写错或非正数用默认。"""
    try:
        out = float(value)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(out) or out <= 0:
        return float(default)
    return out


def _non_negative_float(value: Any, default: float) -> float:
    """非负浮点参数（倾角阈值、t 值门槛）。写错或负数用默认；0 保留表示关闭。"""
    try:
        out = float(value)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(out):
        return float(default)
    return max(0.0, out)


def _slope_t_series(ema: pd.Series, lookback: int) -> pd.Series:
    """逐根算斜率 t 值，口径与 measure_slope 的 reg 完全一致（diff 口径没 t 值）。

    滑动窗口一次算完，避免回测里每根重算一遍回归。
    """
    n = max(2, int(lookback))
    y = pd.to_numeric(ema, errors="coerce").to_numpy(dtype=float)
    out = np.full(len(y), np.nan, dtype=float)
    m = n + 1
    if len(y) < m:
        return pd.Series(out, index=ema.index)
    x = np.arange(m, dtype=float)
    dx = x - (m - 1) / 2.0
    sxx = float((dx**2).sum())
    windows = np.lib.stride_tricks.sliding_window_view(y, m)
    mean_y = windows.mean(axis=1)
    slope = ((windows - mean_y[:, None]) @ dx) / sxx
    resid = windows - (mean_y[:, None] + slope[:, None] * dx)
    ss_res = (resid**2).sum(axis=1)
    se = np.sqrt((ss_res / (m - 2)) / sxx)
    with np.errstate(divide="ignore", invalid="ignore"):
        t_vals = np.where(se > 0, slope / se, np.where(np.abs(slope) > 0, np.inf, 0.0))
    t_vals = np.where(np.isfinite(mean_y), t_vals, np.nan)
    out[n:] = t_vals
    return pd.Series(out, index=ema.index)


def parse_bias_atr(value: Any, default: float = 2.5) -> float:
    """乖离率上限（倍 ATR）。0=关掉；最多 20 倍。写错用默认。"""
    try:
        out = float(value)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(out):
        return float(default)
    return max(0.0, min(20.0, out))


# 只管口径，「开/关」由 use_ema_divergence_filter 一个开关决定，不再有第二处。
DIVERGENCE_MODES = ("delta", "segments", "slope", "slope_segments")


def parse_divergence_mode(value: Any) -> str:
    """三线发散判据口径。认不出的按 slope_segments（两段各自回归）。"""
    text = str(value or "").strip().lower()
    if text in DIVERGENCE_MODES:
        return text
    aliases = {
        "差分": "delta",
        "一阶差分": "delta",
        "两段": "segments",
        "分段": "segments",
        "斜率": "slope",
        "两段斜率": "slope_segments",
    }
    return aliases.get(text, "slope_segments")


def divergence_slope_ok(
    values: Any,
    *,
    min_slope: float,
    min_t: float,
    min_r2: float,
) -> tuple[bool, float, float, float]:
    """这段宽度是不是「稳定扩张」：斜率够陡、t 够大、拟合够好，三条同时成立。

    斜率单位是 ATR/根，调用方先把宽度除以 ATR 再传进来。
    """
    slope, t_stat, r2 = regression_stats(values)
    if not math.isfinite(slope):
        return False, slope, t_stat, r2
    ok = slope > float(min_slope) and t_stat >= float(min_t) and r2 >= float(min_r2)
    return ok, slope, t_stat, r2


def parse_bias_mode(value: Any) -> str:
    """乖离率阈值口径：fixed=固定倍数（默认），quantile=历史分位。"""
    text = str(value or "").strip().lower()
    if text in {"quantile", "分位", "自适应", "adaptive"}:
        return "quantile"
    return "fixed"


def parse_stop_style(value: Any) -> str:
    """止损口径：fixed=开仓快照（默认）；trail=旧移动止损，仅用于对照。"""
    text = str(value or "").strip().lower()
    return "trail" if text == "trail" else "fixed"


def parse_price_stop(value: Any) -> str:
    """固定价格止损取哪条线：atr=开仓价±倍数ATR（默认）、sar=开仓 SAR。"""
    text = str(value or "").strip().lower()
    if text in {"sar", "抛物线"}:
        return "sar"
    return "atr"


def parse_stop_atr_mult(value: Any, default: float = 2.5) -> float:
    """ATR 止损倍数。夹在 0.2~10 倍，写错用默认。"""
    try:
        out = float(value)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(out):
        return float(default)
    return min(max(out, 0.2), 10.0)


def parse_bias_quantile(value: Any, default: float = 0.90) -> float:
    """分位阈值。填 90 或 0.90 都认；夹在 50%~99%。"""
    try:
        out = float(value)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(out):
        return float(default)
    if out > 1.0:
        out = out / 100.0
    return min(max(out, 0.5), 0.99)


def parse_ema_len(value: Any, default: int = 120) -> int:
    """认「120」「EMA120」「EMA(21)」这种写法。算均线时就用这个根数。"""
    text = str(value or "").upper()
    # 去掉 EMA、括号和空格，只留下数字。不算斜杠，免得 60/120 被糊成一个数。
    for junk in ("EMA", "(", ")", "（", "）", " "):
        text = text.replace(junk, "")
    if not text:
        return _period(default, 120, 2, 240)
    return _period(text, default, 2, 240)


def parse_ema_pair_label(value: Any, *, default_fast: int = 5, default_slow: int = 20) -> tuple[int, int]:
    """认「EMA5 / EMA20」「5/20」。认不出就用出厂短线和长线。"""
    text = str(value or "").strip().upper().replace(" ", "")
    text = text.replace("EMA", "")
    for sep in ("/", "-", ",", "对"):
        if sep in text:
            left, right = text.split(sep, 1)
            try:
                return _ema_pair_ints(int(left), int(right), default_fast, default_slow)
            except (TypeError, ValueError):
                break
    return _ema_pair_ints(default_fast, default_slow, default_fast, default_slow)


def _ema_pair_ints(fast: Any, slow: Any, default_fast: int, default_slow: int) -> tuple[int, int]:
    """短均线必须小于长均线。"""
    try:
        a = int(float(fast))
    except (TypeError, ValueError):
        a = int(default_fast)
    try:
        b = int(float(slow))
    except (TypeError, ValueError):
        b = int(default_slow)
    a = max(2, min(240, a))
    b = max(3, min(240, b))
    if a == b:
        b = a + 1
    if a > b:
        a, b = b, a
    return a, b


def parse_dir_pair(label: Any, fast: Any, slow: Any) -> tuple[int, int]:
    """方向均线对。认「EMA(21)/EMA(122)」或两个数字。短的在前、长的在后。"""
    if label:
        text = str(label)
        for junk in ("(", ")", "（", "）"):
            text = text.replace(junk, "")
        return parse_ema_pair_label(text, default_fast=60, default_slow=120)
    return parse_ema_pair_label(f"{fast}/{slow}", default_fast=60, default_slow=120)


def _ints_in_text(text: str) -> list[int]:
    """把文字里的连续数字挑出来，例如 EMA(21)/EMA(122) → [21, 122]。"""
    nums: list[int] = []
    buf = ""
    for ch in text:
        if ch.isdigit():
            buf += ch
        else:
            if buf:
                nums.append(int(buf))
                buf = ""
    if buf:
        nums.append(int(buf))
    return nums


def parse_dir_selection(
    label: Any,
    fast: Any,
    slow: Any,
) -> tuple[int, int, bool]:
    """方向选择器。一个数字=单线（线上多、线下空），两个数字=双线交叉。

    返回 (fast_ma, slow_ma, dir_single)。单线时两根都记同一根，方便旧代码取用。
    """
    if label:
        text = str(label).strip().upper()
        for junk in ("EMA", "(", ")", "（", "）", " "):
            text = text.replace(junk, "")
        nums = _ints_in_text(text)
        if len(nums) >= 2:
            a, b = _ema_pair_ints(nums[0], nums[1], 60, 120)
            return a, b, False
        if len(nums) == 1:
            value = max(2, min(240, int(nums[0])))
            return value, value, True
    a, b = parse_dir_pair(None, fast, slow)
    return a, b, False


def format_dir_selection(fast: int, slow: int, single: bool) -> str:
    """方向选择器写回配置的文字：单线写一个数，双线写 60/120。"""
    return str(int(fast)) if single else f"{int(fast)}/{int(slow)}"


def parse_sig_triple(
    label: Any,
    a: Any = 5,
    b: Any = 10,
    c: Any = 30,
) -> tuple[int, int, int]:
    """
    信号三线。认「5/10/30」「EMA(5)/EMA(10)/EMA(30)」或三个分开的数字。
    读完按从短到长排好：前面必须比后面小。做多时短>中>长才算多头排列。
    """
    text = str(label or "").upper().replace("EMA", " ")
    nums: list[int] = []
    buf = ""
    for ch in text + "/":
        if ch.isdigit():
            buf += ch
        else:
            if buf:
                nums.append(int(buf))
                buf = ""
    if len(nums) < 3:
        nums = [_period(a, 5, 2, 120), _period(b, 10, 3, 180), _period(c, 30, 4, 240)]
    x, y, z = nums[0], nums[1], nums[2]
    x, y, z = _period(x, 5, 2, 120), _period(y, 10, 3, 180), _period(z, 30, 4, 240)
    ordered = tuple(sorted({x, y, z}))
    if len(ordered) < 3:
        return (5, 10, 30)
    return ordered[0], ordered[1], ordered[2]


def format_sig_triple(a: int, b: int, c: int) -> str:
    """写成 5/10/30，给优化网格和配置对照。"""
    x, y, z = parse_sig_triple(f"{a}/{b}/{c}")
    return f"{x}/{y}/{z}"


def _fast_stacked(side: str, e_a: float, e_b: float, e_c: float) -> bool:
    """三条信号均线已经按大方向排好（现在的状态，不要求本根刚交叉）。"""
    if side == "long":
        return e_a > e_b > e_c
    if side == "short":
        return e_a < e_b < e_c
    return False


def _broke_stop_ma(side: str, close: float, stop_ma: float) -> bool:
    """多空分界线：做多必须收盘高于这根均线，做空必须低于。贴着也不开。"""
    if side == "long":
        return close <= stop_ma
    return close >= stop_ma


def _single_line_side(close: float, line: float) -> str:
    """单线方向：收盘在线上做多、线下做空，正好贴线不算方向。"""
    if not (math.isfinite(float(close)) and math.isfinite(float(line))):
        return ""
    if float(close) > float(line):
        return "long"
    if float(close) < float(line):
        return "short"
    return ""


def _broke_ema120(side: str, close: float, ema120: float) -> bool:
    """旧名字，测试还在用。"""
    return _broke_stop_ma(side, close, ema120)


def _last_cross_side(fast: pd.Series, slow: pd.Series) -> str:
    """从历史里找出最近一次金叉/死叉。金叉后一直算多，直到再死叉。"""
    side = ""
    n = min(len(fast), len(slow))
    for i in range(1, n):
        f0, f1 = fast.iloc[i - 1], fast.iloc[i]
        s0, s1 = slow.iloc[i - 1], slow.iloc[i]
        if pd.isna(f0) or pd.isna(f1) or pd.isna(s0) or pd.isna(s1):
            continue
        if float(f0) <= float(s0) and float(f1) > float(s1):
            side = "long"
        elif float(f0) >= float(s0) and float(f1) < float(s1):
            side = "short"
    return side
