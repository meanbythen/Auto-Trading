"""
技术指标工具（实盘/回测热路径统一入口）。

功能：Pinbar、SAR、EMA/ATR 等策略侧实现；并 re-export `src.indicators` 通用函数。
调用约定：调度与回测优先 `from src.strategy.indicators import …`，避免第三处复制 ATR。
因子/表达式研究可直接 `from src.indicators…`。
"""

from __future__ import annotations

# ── 通用指标：从 src.indicators 包 re-export（勿在本文件再写一套）────────
try:
    # 可选兼容层导入（vNext indicators 包），供外部 re-export 使用
    from src.indicators.basic import (  # noqa: F401
        rsi, rsi_rolling_mean, momentum, rate_of_change, obv, obv_slope,
        williams_r, chaikin_ad, typical_price,
    )
    from src.indicators.channel import (  # noqa: F401
        bollinger_bands, bollinger_bands_df, bollinger_bandwidth, bollinger_position,
        donchian_channel, donchian_position, keltner_channel, channel_position,
    )
    from src.indicators.trend import adx, adx_three, plus_di, minus_di, dx, cci  # noqa: F401
    from src.indicators.stochastic import stochastic, stoch_fast, stochrsi, kdj  # noqa: F401
    from src.indicators.timeseries import (  # noqa: F401
        ts_delay, ts_min, ts_max, ts_rank, ts_mean, ts_std, ts_var,
        ts_slope, ts_rsquare, ts_resi, ts_corr, ts_cov, ts_delta,
        ts_decay_linear, ts_product, ts_argmax, ts_argmin, ts_quantile, ts_sum,
        rank, log, abs_, sign, delta,
    )
    from src.indicators.pattern import (  # noqa: F401
        is_bullish_engulfing, is_bearish_engulfing, is_doji, is_hammer,
        is_shooting_star, is_morning_star, is_evening_star,
        is_three_white_soldiers, is_three_black_crows,
    )
except ImportError:
    pass  # 新包不存在时静默跳过，旧代码不受影响

import math
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
import pandas as pd

import talib as _talib_lib  # noqa: F401  # 在本文件多处使用 SAR()


PinbarSide = Literal["bull", "bear", "none"]


@dataclass
class PinbarResult:
    """单根 K 线的 Pinbar 判定结果。"""

    side: PinbarSide
    wick_extreme: float  # 多头 Pinbar=最低点；空头 Pinbar=最高点（用作初始止损）
    body: float
    upper_wick: float
    lower_wick: float
    reason: str = ""


def detect_pinbar(
    open_: float,
    high: float,
    low: float,
    close: float,
    *,
    wick_body_ratio: float = 2.0,
    wick_range_ratio: float = 0.6,
    max_opposite_wick_ratio: float = 0.3,
) -> PinbarResult:
    """
    识别经典 Pinbar（针形线）。

    规则（通俗版）：
    - 实体很小，某一侧影线很长
    - 长下影线 = 看涨 Pinbar（锤子）：影线反向做多，止损放在最低点
    - 长上影线 = 看跌 Pinbar（流星）：影线反向做空，止损放在最高点

    参数:
        wick_body_ratio: 主影线至少是实体的几倍
        wick_range_ratio: 主影线至少占整根 K 线振幅的比例
        max_opposite_wick_ratio: 另一侧影线不能太长（相对振幅）
    """
    rng = max(high - low, 1e-9)
    body = abs(close - open_)
    upper = high - max(open_, close)
    lower = min(open_, close) - low

    # 看涨：长下影
    if (
        lower >= body * wick_body_ratio
        and lower / rng >= wick_range_ratio
        and upper / rng <= max_opposite_wick_ratio
    ):
        return PinbarResult(
            side="bull",
            wick_extreme=low,
            body=body,
            upper_wick=upper,
            lower_wick=lower,
            reason="长下影 Pinbar，影线反向做多",
        )

    # 看跌：长上影
    if (
        upper >= body * wick_body_ratio
        and upper / rng >= wick_range_ratio
        and lower / rng <= max_opposite_wick_ratio
    ):
        return PinbarResult(
            side="bear",
            wick_extreme=high,
            body=body,
            upper_wick=upper,
            lower_wick=lower,
            reason="长上影 Pinbar，影线反向做空",
        )

    return PinbarResult("none", wick_extreme=close, body=body, upper_wick=upper, lower_wick=lower)


def price_1d(values: Any) -> pd.Series:
    """
    把开高低收收成一列数字。

    表里同一列名出现两次时，传入的会是一张小表而不是一列。
    后面的均线、ATR、ADX 必须用一列，否则会把一串数字拿去写 if。
    """
    if values is None:
        return pd.Series(dtype=float)
    if isinstance(values, pd.DataFrame):
        if values.shape[1] == 0:
            return pd.Series(dtype=float)
        values = values.iloc[:, -1]
    # 本来就是数字列时 pd.to_numeric 也是原样返回，省掉这一趟转换。
    if isinstance(values, pd.Series) and values.dtype.kind in "fiu":
        return values
    series = pd.to_numeric(values, errors="coerce")
    if not isinstance(series, pd.Series):
        series = pd.Series(series)
    return series


def ema_series(close: pd.Series, period: int) -> pd.Series:
    """
    N 根指数均线，和同花顺 EXPMA 同一类。

    全程序价格均线都走这里，不再用简单平均。成交量均量、ATR 不算均线，不走这里。
    """
    n = max(1, int(period))
    return pd.to_numeric(close, errors="coerce").ewm(span=n, adjust=False).mean()


def ema_angle_deg(now: float, prev: float, bars: int, scale: float) -> float:
    """
    均线自己的倾角（度）。正数往上、负数往下。

    竖直用「现在的均线 − 回看那根的均线」，水平用「回看根数 × 当时 ATR」。
    均线波段拦走平开仓时用。
    """
    n = max(1, int(bars))
    step = float(scale) if scale is not None and float(scale) > 1e-12 else 1.0
    rise = float(now) - float(prev)
    return math.degrees(math.atan(rise / (n * step)))


def macd_lines(
    close: pd.Series,
    *,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> pd.DataFrame:
    """
    计算经典 MACD。

    DIF 是快慢两条指数均线的差，DEA 是 DIF 自己的均线，柱子是两者的差。
    背离看的是 DIF：价格走新低时 DIF 没有走新低，或价格走新高时 DIF 没有走新高。
    """
    fast_ema = ema_series(close, fast)
    slow_ema = ema_series(close, slow)
    dif = fast_ema - slow_ema
    dea = dif.ewm(span=int(signal), adjust=False).mean()
    hist = dif - dea
    return pd.DataFrame({"dif": dif, "dea": dea, "hist": hist}, index=close.index)


def macd(
    close: pd.Series,
    *,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> pd.DataFrame:
    """MACD 零轴交叉还用这个名字。算出来的线和 macd_lines 是同一套。"""
    return macd_lines(close, fast=fast, slow=slow, signal=signal)


def ths_top_bottom_divergence(
    high: pd.Series,
    low: pd.Series,
    diff: pd.Series,
    dea: pd.Series,
) -> dict[str, Any] | None:
    """
    按同花顺副图公式，判断最后一根是不是顶背离或底背离。

    死叉：DIFF 从上往下穿过 DEA。金叉：DIFF 从下往上穿过 DEA。
    顶背离写在死叉这根上：从上次金叉到这次死叉，价格最高点比上一段更高，
    但这根公式里的 MACD 柱（DIFF-DEA 再乘 2）的最高点却比上一段更低。
    底背离写在金叉这根上：这一段价格最低点更低，MACD 柱的最低点却更高。
    第一次交叉还没有上一段可比，不算背离。
    """
    n = len(high)
    if n < 3 or len(low) != n or len(diff) != n or len(dea) != n:
        return None
    highs = high.astype(float).to_numpy()
    lows = low.astype(float).to_numpy()
    dif = diff.astype(float).to_numpy()
    signal = dea.astype(float).to_numpy()
    # 同花顺副图的柱子是 (DIFF-DEA)*2，比较高低时用这个数。
    stick = (dif - signal) * 2.0

    last_jc: int | None = None
    last_sc: int | None = None
    prev_hh: float | None = None
    prev_mhd: float | None = None
    prev_ll: float | None = None
    prev_mld: float | None = None
    found: dict[str, Any] | None = None

    for i in range(1, n):
        # CROSS：这一根 DIFF 在 DEA 上面，上一根还在下面或重合。
        golden = dif[i] > signal[i] and dif[i - 1] <= signal[i - 1]
        # CROSSDOWN：这一根 DIFF 在 DEA 下面，上一根还在上面或重合。
        death = dif[i] < signal[i] and dif[i - 1] >= signal[i - 1]
        if death and last_jc is not None:
            # BARSLAST(金叉)+1，窗口从上次金叉那根算到这次死叉，两头都算。
            start = last_jc
            price_high = float(np.max(highs[start : i + 1]))
            stick_high = float(np.max(stick[start : i + 1]))
            if prev_hh is not None and prev_mhd is not None and price_high > prev_hh and stick_high < prev_mhd:
                found = {"side": "bear", "stop": price_high, "index": i, "label": "顶背离"}
            else:
                found = None
            prev_hh = price_high
            prev_mhd = stick_high
            last_sc = i
        elif death:
            last_sc = i
            found = None
        elif golden and last_sc is not None:
            start = last_sc
            price_low = float(np.min(lows[start : i + 1]))
            stick_low = float(np.min(stick[start : i + 1]))
            if prev_ll is not None and prev_mld is not None and price_low < prev_ll and stick_low > prev_mld:
                found = {"side": "bull", "stop": price_low, "index": i, "label": "底背离"}
            else:
                found = None
            prev_ll = price_low
            prev_mld = stick_low
            last_jc = i
        elif golden:
            last_jc = i
            found = None
        else:
            found = None

    if found is not None and int(found["index"]) == n - 1:
        return found
    return None


def ths_macd_top_bottom(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    *,
    short: int = 5,
    long: int = 34,
    m: int = 5,
) -> dict[str, Any] | None:
    """
    用同花顺 MACD(SHORT, LONG, M) 算出 DIFF、DEA，再看最后一根有没有顶底背离。

    图上常见的是 MACD(5,34,5)。SHORT 是快线，LONG 是慢线，M 是 DIFF 的平滑根数。
    """
    lines = macd_lines(close, fast=int(short), slow=int(long), signal=int(m))
    return ths_top_bottom_divergence(high, low, lines["dif"], lines["dea"])


def find_regular_divergence(
    high: pd.Series,
    low: pd.Series,
    dif: pd.Series,
    *,
    left: int = 3,
    right: int = 3,
    min_gap: int = 5,
    max_gap: int = 40,
    require_zero: bool = True,
) -> dict[str, Any] | None:
    """
    找刚刚确认的常规背离。

    转折点要左右各有几根 K 线衬托，所以信号出现在转折点之后的第 right 根，不是转折点那根本身。
    只认常规背离：价格更低、DIF 更高是看涨；价格更高、DIF 更低是看跌。
    require_zero 为真时，看涨要发生在零轴下方，看跌要发生在零轴上方。这是比较常见的过滤。
    同一根上如果涨跌两边都算背离，就放弃，避免方向打架。
    """
    n = len(low)
    if n != len(high) or n != len(dif) or n < left + right + min_gap + 2:
        return None
    pivot_at = n - 1 - int(right)
    if pivot_at < left:
        return None

    def _is_pivot(i: int, kind: str) -> bool:
        if i < left or i + right >= n:
            return False
        if kind == "low":
            value = float(low.iloc[i])
            others = [float(low.iloc[j]) for j in range(i - left, i + right + 1) if j != i]
            return value < min(others)
        value = float(high.iloc[i])
        others = [float(high.iloc[j]) for j in range(i - left, i + right + 1) if j != i]
        return value > max(others)

    def _earlier(kind: str) -> int | None:
        # 从刚确认的这个转折点往前找上一个同类转折点，距离要落在设定的根数里。
        start = max(left, pivot_at - int(max_gap))
        end = pivot_at - int(min_gap)
        for i in range(end, start - 1, -1):
            if _is_pivot(i, kind):
                return i
        return None

    bull = None
    bear = None
    if _is_pivot(pivot_at, "low"):
        prev = _earlier("low")
        if prev is not None:
            price_now = float(low.iloc[pivot_at])
            price_prev = float(low.iloc[prev])
            dif_now = float(dif.iloc[pivot_at])
            dif_prev = float(dif.iloc[prev])
            zero_ok = (not require_zero) or dif_now < 0
            if price_now < price_prev and dif_now > dif_prev and zero_ok:
                bull = {
                    "side": "bull",
                    "stop": price_now,
                    "pivot_index": pivot_at,
                    "prev_index": prev,
                }
    if _is_pivot(pivot_at, "high"):
        prev = _earlier("high")
        if prev is not None:
            price_now = float(high.iloc[pivot_at])
            price_prev = float(high.iloc[prev])
            dif_now = float(dif.iloc[pivot_at])
            dif_prev = float(dif.iloc[prev])
            zero_ok = (not require_zero) or dif_now > 0
            if price_now > price_prev and dif_now < dif_prev and zero_ok:
                bear = {
                    "side": "bear",
                    "stop": price_now,
                    "pivot_index": pivot_at,
                    "prev_index": prev,
                }
    if bull is not None and bear is not None:
        return None
    return bull or bear


def trend_bias(closes: pd.Series, lookback: int = 8) -> Literal["up", "down", "flat"]:
    """
    用最近 lookback 根收盘价判断是否刚经历一段上涨/下跌。

    原理：简单比较「现在」和「lookback 根之前」的价格差，足够做 Pinbar 前置过滤。
    """
    if len(closes) < lookback + 1:
        return "flat"
    now = float(closes.iloc[-1])
    past = float(closes.iloc[-(lookback + 1)])
    change = (now - past) / max(abs(past), 1e-9)
    if change > 0.003:  # 约 0.3% 视为有上涨过程
        return "up"
    if change < -0.003:
        return "down"
    return "flat"


def average_true_range(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 14,
) -> pd.Series:
    """
    平均真实波幅 ATR（TA-Lib Wilder 指数平滑口径）。

    每根取 TR = max(H-L, |H-C_prev|, |L-C_prev|)，再对 TR 做 Wilder 指数平滑。
    与 TA-Lib ATR() 零差；前 period 根 warm-up 为 NaN。
    """
    h = price_1d(high)
    low_s = price_1d(low)
    c = price_1d(close)
    window = max(2, int(period))
    h_a = h.to_numpy(dtype=np.float64, na_value=np.nan, copy=False)
    low_a = low_s.to_numpy(dtype=np.float64, na_value=np.nan, copy=False)
    c_a = c.to_numpy(dtype=np.float64, na_value=np.nan, copy=False)
    arr = _talib_lib.ATR(h_a, low_a, c_a, timeperiod=window)
    return pd.Series(arr, index=h.index, name="atr")


def supertrend(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    *,
    period: int = 10,
    multiplier: float = 3.0,
) -> tuple[pd.Series, pd.Series]:
    """
    SuperTrend（ATR 通道趋势线）。

    返回 (趋势线, 方向)。方向 1=多头环境（线在价格下方），-1=空头（线在价格上方）。
    收盘穿越通道带时翻转，比单纯均线交叉更少在窄幅里来回抽打。
    """
    n = len(close)
    empty = pd.Series(dtype=float)
    if n == 0:
        return empty, empty
    atr = average_true_range(high, low, close, period=period)
    hl2 = (high.astype(float) + low.astype(float)) / 2.0
    basic_upper = hl2 + float(multiplier) * atr
    basic_lower = hl2 - float(multiplier) * atr

    final_upper = np.zeros(n, dtype=float)
    final_lower = np.zeros(n, dtype=float)
    st = np.zeros(n, dtype=float)
    direction = np.ones(n, dtype=float)

    for i in range(n):
        bu = float(basic_upper.iloc[i]) if not pd.isna(basic_upper.iloc[i]) else np.nan
        bl = float(basic_lower.iloc[i]) if not pd.isna(basic_lower.iloc[i]) else np.nan
        c = float(close.iloc[i])
        if i == 0 or np.isnan(bu) or np.isnan(bl):
            final_upper[i] = bu if not np.isnan(bu) else c
            final_lower[i] = bl if not np.isnan(bl) else c
            st[i] = final_lower[i]
            direction[i] = 1.0
            continue

        prev_fu = final_upper[i - 1]
        prev_fl = final_lower[i - 1]
        prev_c = float(close.iloc[i - 1])
        if bu < prev_fu or prev_c > prev_fu:
            final_upper[i] = bu
        else:
            final_upper[i] = prev_fu
        if bl > prev_fl or prev_c < prev_fl:
            final_lower[i] = bl
        else:
            final_lower[i] = prev_fl

        prev_dir = direction[i - 1]
        if prev_dir >= 0:
            if c < final_lower[i]:
                direction[i] = -1.0
                st[i] = final_upper[i]
            else:
                direction[i] = 1.0
                st[i] = final_lower[i]
        else:
            if c > final_upper[i]:
                direction[i] = 1.0
                st[i] = final_lower[i]
            else:
                direction[i] = -1.0
                st[i] = final_upper[i]

    return (
        pd.Series(st, index=close.index, name="supertrend"),
        pd.Series(direction, index=close.index, name="st_dir"),
    )


def _parabolic_sar_state(
    high: pd.Series,
    low: pd.Series,
    *,
    af_start: float = 0.02,
    af_step: float = 0.02,
    af_max: float = 0.2,
) -> tuple[np.ndarray, bool, float, float, np.ndarray]:
    """计算完整段 SAR，带方向状态（TA-Lib Wilder 标准版本）。

    优先走 TA-Lib `talib.SAR(high, low, acceleration, maximum)`。
    方向口径：close > sar → True（多头，SAR 在价格下方 = 红点），否则 False。
    标准 Wilder 翻向时 SAR = 上一段极值，close 已穿越 SAR，方向口径自洽，
    不需要 AT 保守版里的"内部 bull 状态 vs close 对比"那种双轨判断。

    参数映射：TA-Lib `acceleration` = af_step（AF 每根递增步长），
    `maximum` = af_max。af_start 在标准 Wilder 中不存在；若 af_start != af_step
    打 warning 并忽略 af_start（AF 从 acceleration 直接开始累加）。

    返回与 AT 保守版同签名：(sar_array, last_bull, last_af, trend_extreme, bulls)
    """
    n = len(high)
    if n == 0:
        return np.zeros(0, dtype=float), True, af_step, 0.0, np.zeros(0, dtype=bool)

    h_arr = pd.to_numeric(high, errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan, copy=False)
    l_arr = pd.to_numeric(low, errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan, copy=False)
    sar_arr = _talib_lib.SAR(h_arr, l_arr, acceleration=float(af_step), maximum=float(af_max))
    # bulls 需要 close 来判方向——调用方 parabolic_sar_series 会覆盖
    bulls = np.zeros(n, dtype=bool)
    last_hi = float(h_arr[-1]) if np.isfinite(h_arr[-1]) else 0.0
    return sar_arr, True, float(af_step), last_hi, bulls


def _parabolic_sar_conservative_state(
    high: pd.Series,
    low: pd.Series,
    *,
    af_start: float = 0.02,
    af_step: float = 0.02,
    af_max: float = 0.2,
) -> tuple[np.ndarray, bool, float, float, np.ndarray]:
    """AT 历史保守版 SAR（保留）。

    翻向起始值做了"更保守"的业务改动：
    - 翻空时 SAR = peak 或 peak + af_start * (lo - peak)（条件分支）
    - 翻多时 SAR = min(lo, prev_lo)

    实测假反转率 31% vs TA-Lib 17%，保留但不再作为默认。
    """
    n = len(high)
    if n == 0:
        return np.zeros(0, dtype=float), True, af_start, 0.0, np.zeros(0, dtype=bool)

    sar = np.zeros(n, dtype=float)
    bulls = np.zeros(n, dtype=bool)
    bull = True
    af = af_start
    trend_extreme = float(high.iloc[0])
    sar[0] = float(low.iloc[0])
    bulls[0] = bull

    for i in range(1, n):
        hi = float(high.iloc[i])
        lo = float(low.iloc[i])
        prev_hi = float(high.iloc[i - 1])
        prev_lo = float(low.iloc[i - 1])
        if bull:
            trend_extreme = max(trend_extreme, hi)
        else:
            trend_extreme = min(trend_extreme, lo)

        prev_sar = sar[i - 1]
        reference = prev_hi if bull else prev_lo
        value = prev_sar + af * (reference - prev_sar)
        if bull:
            value = max(prev_sar, min(value, lo, prev_lo))
        else:
            value = min(prev_sar, max(value, hi, prev_hi))

        flipped = False
        if bull and lo < value:
            bull = False
            peak = trend_extreme
            value = peak if prev_hi == peak else peak + af_start * (lo - peak)
            trend_extreme = lo
            af = af_start
            flipped = True
        elif not bull and hi > value:
            bull = True
            value = min(lo, prev_lo)
            trend_extreme = hi
            af = af_start
            flipped = True
        sar[i] = value
        bulls[i] = bull
        if not flipped:
            af = min(af + af_step, af_max)

    return sar, bull, af, trend_extreme, bulls


def parabolic_sar(
    high: pd.Series,
    low: pd.Series,
    *,
    af_start: float = 0.02,
    af_step: float = 0.02,
    af_max: float = 0.2,
) -> pd.Series:
    """计算抛物线 SAR（Parabolic Stop and Reverse）。默认 TA-Lib Wilder 标准版本。

    参数：
    - af_step → TA-Lib `acceleration`（AF 每根递增步长，默认 0.02）
    - af_max → TA-Lib `maximum`（AF 上限，默认 0.2）
    - af_start 仅 AT 保守版用，标准版忽略

    要 AT 保守版（更保守翻向，假反转率更高），用 `parabolic_sar_conservative`。
    """
    if len(high) == 0:
        return pd.Series(dtype=float)
    h_arr = pd.to_numeric(high, errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan, copy=False)
    l_arr = pd.to_numeric(low, errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan, copy=False)
    sar_arr = _talib_lib.SAR(h_arr, l_arr, acceleration=float(af_step), maximum=float(af_max))
    return pd.Series(sar_arr, index=high.index, name="sar")


def parabolic_sar_conservative(
    high: pd.Series,
    low: pd.Series,
    *,
    af_start: float = 0.02,
    af_step: float = 0.02,
    af_max: float = 0.2,
) -> pd.Series:
    """AT 历史保守版 SAR。保留仅供回测对比。默认已切到 TA-Lib 标准版。"""
    if len(high) == 0:
        return pd.Series(dtype=float)
    sar, _, _, _, _ = _parabolic_sar_conservative_state(
        high, low, af_start=af_start, af_step=af_step, af_max=af_max
    )
    return pd.Series(sar, index=high.index, name="sar")


def parabolic_sar_conservative_series(
    high: pd.Series,
    low: pd.Series,
    *,
    af_start: float = 0.02,
    af_step: float = 0.02,
    af_max: float = 0.2,
) -> tuple[pd.Series, pd.Series]:
    """AT 历史保守版 SAR + bull 状态。"""
    if len(high) == 0:
        return pd.Series(dtype=float), pd.Series(dtype=bool)
    sar, _, _, _, bulls = _parabolic_sar_conservative_state(
        high, low, af_start=af_start, af_step=af_step, af_max=af_max
    )
    return (pd.Series(sar, index=high.index, name="sar"),
            pd.Series(bulls, index=high.index, name="sar_bull"))


def parabolic_sar_conservative_last(
    high: pd.Series,
    low: pd.Series,
    *,
    af_start: float = 0.02,
    af_step: float = 0.02,
    af_max: float = 0.2,
) -> tuple[float, bool] | None:
    """AT 历史保守版最后一根 SAR 值和方向。"""
    if len(high) == 0:
        return None
    sar, bull, _, _, _ = _parabolic_sar_conservative_state(
        high, low, af_start=af_start, af_step=af_step, af_max=af_max
    )
    value = float(sar[-1])
    if not np.isfinite(value):
        return None
    return value, bull


def parabolic_sar_conservative_next_state(
    high: pd.Series,
    low: pd.Series,
    *,
    af_start: float = 0.02,
    af_step: float = 0.02,
    af_max: float = 0.2,
) -> tuple[float, bool] | None:
    """AT 历史保守版下一根 SAR 翻向价位和方向。"""
    return parabolic_sar_conservative_last(
        high, low, af_start=af_start, af_step=af_step, af_max=af_max
    )


def parabolic_sar_conservative_next_level(
    high: pd.Series,
    low: pd.Series,
    *,
    af_start: float = 0.02,
    af_step: float = 0.02,
    af_max: float = 0.2,
) -> float | None:
    """AT 历史保守版下一根 SAR 价位（只取数值）。"""
    state = parabolic_sar_conservative_next_state(
        high, low, af_start=af_start, af_step=af_step, af_max=af_max
    )
    return None if state is None else state[0]


def parabolic_sar_series(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series | None = None,
    *,
    af_start: float = 0.02,
    af_step: float = 0.02,
    af_max: float = 0.2,
) -> tuple[pd.Series, pd.Series]:
    """整段 SAR 和每根自己的多空状态。默认 TA-Lib Wilder 标准版本。

    close 用于判方向：close > sar → True（多头，SAR 在下方）。
    close=None 时用 (high + low) / 2 估计（调用方不常传 close）。
    """
    if len(high) == 0:
        return pd.Series(dtype=float), pd.Series(dtype=bool)
    h_arr = pd.to_numeric(high, errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan, copy=False)
    l_arr = pd.to_numeric(low, errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan, copy=False)
    sar_arr = _talib_lib.SAR(h_arr, l_arr, acceleration=float(af_step), maximum=float(af_max))
    c_arr: np.ndarray
    if close is not None and len(close) >= len(high):
        c_arr = pd.to_numeric(close, errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan, copy=False)
    else:
        c_arr = (h_arr + l_arr) / 2.0  # 用 mid-price 估计 close（调用方不传时）
    bulls_arr = c_arr >= sar_arr
    return (pd.Series(sar_arr, index=high.index, name="sar"),
            pd.Series(bulls_arr, index=high.index, name="sar_bull"))


def parabolic_sar_last(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series | None = None,
    *,
    af_start: float = 0.02,
    af_step: float = 0.02,
    af_max: float = 0.2,
) -> tuple[float, bool] | None:
    """最后一根的 SAR 值和方向。默认 TA-Lib Wilder 标准版本。

    方向口径：close > sar → True（多头/红点），close < sar → False（空头/绿点）。
    标准 Wilder 翻向时 SAR 就是极值点，close 已经穿越，方向直接用比较。
    """
    if len(high) == 0:
        return None
    h_arr = pd.to_numeric(high, errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan, copy=False)
    l_arr = pd.to_numeric(low, errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan, copy=False)
    sar_arr = _talib_lib.SAR(h_arr, l_arr, acceleration=float(af_step), maximum=float(af_max))
    value = float(sar_arr[-1])
    if not np.isfinite(value):
        return None
    if close is not None and len(close) > 0:
        bull = float(pd.to_numeric(close.iloc[-1], errors="coerce")) >= value
    else:
        bull = True  # 无 close 时保守 True
    return value, bull


def parabolic_sar_next_state(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series | None = None,
    *,
    af_start: float = 0.02,
    af_step: float = 0.02,
    af_max: float = 0.2,
) -> tuple[float, bool] | None:
    """下一根 K 线的 SAR 翻向价位和方向。默认 TA-Lib Wilder 标准版本。

    翻向价位 = 最后一根的 SAR 本身。下一根 close 穿越它就翻。
    """
    if len(high) == 0:
        return None
    result = parabolic_sar_last(high, low, close,
                                  af_start=af_start, af_step=af_step, af_max=af_max)
    return result


def parabolic_sar_next_level(
    high: pd.Series,
    low: pd.Series,
    *,
    af_start: float = 0.02,
    af_step: float = 0.02,
    af_max: float = 0.2,
) -> float | None:
    """下一根K线要碰到的 SAR 价位，方向用 parabolic_sar_next_state 取。"""
    state = parabolic_sar_next_state(
        high, low, af_start=af_start, af_step=af_step, af_max=af_max
    )
    return None if state is None else state[0]
