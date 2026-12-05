"""
逐 tick 增量合成多周期 K 线（流式 / 实时场景）。

和 synthesize.py 的关系：
  - synthesize_symbol / build_tick_bars：离线一次性批量合成，入口在 data_tab.py UI
  - BarGenerator：增量流式合成，入口在实盘 tick 回调链 / 回测驱动

两者复用相同的 periods.py helpers（bars_from_minutes / resample_ohlc / canonicalize_ohlc），
增量逐 tick 喂入的结果应和一次性 build_tick_bars 完全一致（6 个周期 OHLCV 零差）。

典型用法：

    gen = BarGenerator(
        periods=("1", "5", "15", "30", "60", "D"),
        symbol="fu2701",
        event_bus=self.event_bus,
    )
    for tick in tick_stream:
        gen.update_tick(tick)
    closed = gen.get_closed("5")     # 返回 DataFrame，右标签
    forming = gen.get_forming("15")  # 正在形成中的 15min bar

核心设计：
  - tick → 1min forming bar（open/high/low/close/volume/oi）
  - 分钟 key 变了 → 1min close → 推进 closed 列表
  - 每根 1min close 同时推动上级周期检查：5min 形成中 → 到 09:05 close → 入 closed → 推动 15min → ...
  - 上级周期同样维护 forming/closed
  - 每 close 一根 bar → event_bus.publish_safe("bar_closed", {...})（如果有 EventBus）
"""

from __future__ import annotations

from typing import Any, TYPE_CHECKING

import pandas as pd

from loguru import logger

from src.data.periods import canonical_period

if TYPE_CHECKING:
    from src.kernel.events import EventBus

# tick 的时间列名（不同源可能叫 datetime / time / ts）
_TICK_INDEX_ALIASES = ("datetime", "time", "ts", "timestamp")
_TICK_PRICE_ALIASES = ("last_price", "price", "last")
_TICK_VOL_ALIASES = ("volume", "vol")
_TICK_OI_ALIASES = ("open_interest", "oi", "open_oi", "close_oi")

OHLCV = ("open", "high", "low", "close", "volume", "oi")


def _pick(d: dict[str, Any], aliases: tuple[str, ...]) -> Any:
    for a in aliases:
        if a in d and d[a] is not None:
            return d[a]
    return None


class BarGenerator:
    """逐 tick 增量合成多周期 K 线。

    Args:
        periods: 要维护的周期 tuple，每项是 canonical_period 可识别的代码。
        symbol: 合约标识（用于日线期货交易日归属）。
        event_bus: 可选 EventBus，每 close 一根 bar 时 publish_safe("bar_closed", payload)。
    """

    def __init__(
        self,
        periods: tuple[str, ...] = ("1", "5", "15", "30", "60", "D"),
        *,
        symbol: str = "",
        event_bus: EventBus | None = None,
    ) -> None:
        self._periods: tuple[str, ...] = tuple(canonical_period(p) for p in periods)
        self._symbol = symbol
        self._event_bus = event_bus

        # 1 分钟 staging buffer + 当前 forming 分钟 key
        self._minute_buf: list[dict[str, Any]] = []
        self._minute_key: pd.Timestamp | None = None
        self._minute_vol_start: float | None = None  # 这分钟开始时的 tick 累计量

        # 各周期 forming / closed（closed 存 DataFrame，forming 存 dict 或 None）
        self._forming: dict[str, dict[str, Any] | None] = {p: None for p in self._periods}
        self._closed: dict[str, list[dict[str, Any]]] = {p: [] for p in self._periods}

    # ── 核心入口：喂一个 tick ────────────────────────────────

    def update_tick(self, tick: dict[str, Any]) -> None:
        """喂一个 tick。内部：更新 1min forming → 分钟 close → 推动上级周期。"""
        ts = _pick(tick, _TICK_INDEX_ALIASES)
        price = _pick(tick, _TICK_PRICE_ALIASES)
        vol = _pick(tick, _TICK_VOL_ALIASES)
        oi = _pick(tick, _TICK_OI_ALIASES)

        if ts is None or price is None:
            return  # 脏 tick 跳过
        ts = pd.Timestamp(ts)
        if getattr(ts, "tz", None) is not None:
            ts = ts.tz_convert("Asia/Shanghai").tz_localize(None)

        # 这分钟的右标签（end-of-minute timestamp）。
        # closed="right", label="right" 语义：
        #   tick 正好在 09:30:00 → (09:29, 09:30] → bucket=09:30
        #   tick 在 09:30:01   → (09:30, 09:31] → bucket=09:31
        # ceil("min") 正好复现这个分桶。
        minute_end = ts.ceil("min")

        # 如果进入了一个新分钟，先 close 掉上一分钟的 forming bar
        if self._minute_key is not None and minute_end != self._minute_key:
            self._close_minute()

        # 初始化 / 更新 forming 分钟状态
        if self._minute_key is None:
            self._minute_key = minute_end
            self._minute_buf = []
            self._minute_vol_start = float(vol) if vol is not None else None

        self._minute_buf.append({
            "ts": ts,
            "price": float(price),
            "vol": float(vol) if vol is not None else None,
            "oi": float(oi) if oi is not None else None,
        })

    def force_close_all(self) -> None:
        """会话结束时强制 close 所有 forming bars，不等下一个 tick 触发。

        实盘日盘 15:00 / 夜盘 02:30 后调用。batch 合成是一次性全量处理的，
        增量版需要这个显式 close。
        """
        self._close_minute()
        for p in self._periods:
            self._close_period(p)

    # ── 取数接口 ────────────────────────────────────────────

    def get_closed(self, period: str) -> pd.DataFrame:
        """取某周期已收盘 K 线（右标签）。返回空表若未开始。"""
        code = canonical_period(period)
        rows = self._closed.get(code, [])
        if not rows:
            return pd.DataFrame(columns=list(OHLCV), dtype=float)
        df = pd.DataFrame(rows)
        df = df.set_index("datetime").sort_index()
        return df[list(OHLCV)]

    def get_forming(self, period: str) -> pd.DataFrame | None:
        """取某周期 forming 中的 K 线（copy）。None 表示没有正在形成的。"""
        code = canonical_period(period)
        forming = self._forming.get(code)
        if forming is None:
            return None
        df = pd.DataFrame([forming]).set_index("datetime")
        return df[list(OHLCV)]

    def reset(self) -> None:
        """清空所有状态。"""
        self._minute_buf.clear()
        self._minute_key = None
        self._minute_vol_start = None
        for p in self._periods:
            self._forming[p] = None
            self._closed[p].clear()

    # ── 内部：close 1min ──────────────────────────────────

    def _close_minute(self) -> None:
        """把 forming 分钟结算成一根 bar，入 closed_1min，推动上级周期。"""
        if self._minute_key is None or not self._minute_buf:
            self._minute_key = None
            self._minute_buf = []
            self._minute_vol_start = None
            return

        buf = self._minute_buf
        end = self._minute_key  # 右标签

        open_ = buf[0]["price"]
        high_ = max(r["price"] for r in buf)
        low_ = min(r["price"] for r in buf)
        close_ = buf[-1]["price"]

        # volume: 末笔累计量 − 首笔累计量，负数钳 0（跨交易日重置）
        first_vol = self._minute_vol_start
        last_vol = buf[-1]["vol"] if buf[-1]["vol"] is not None else None
        if first_vol is not None and last_vol is not None:
            vol = max(0.0, last_vol - first_vol)
        else:
            vol = 0.0

        # oi: 分钟内最后一笔的 oi
        oi_val = buf[-1]["oi"] if buf[-1]["oi"] is not None else None

        bar = {
            "datetime": end,
            "open": open_,
            "high": high_,
            "low": low_,
            "close": close_,
            "volume": vol,
            "oi": oi_val if oi_val is not None else float("nan"),
        }

        self._closed["1"].append(bar)
        self._publish_bar_closed("1", bar)

        # 推进上级周期
        self._update_higher_periods_from_1min(bar)

        # 清分钟状态
        self._minute_key = None
        self._minute_buf = []
        self._minute_vol_start = None

    # ── 内部：上级周期推进 ────────────────────────────────

    def _update_higher_periods_from_1min(self, bar_1min: dict[str, Any]) -> None:
        """每 close 一根 1min bar，检查 5/15/30/60/D/W 的 forming 是否该 close。"""
        dt = bar_1min["datetime"]

        # 先处理简单分钟周期（5/15/30/60）
        for minutes in (5, 15, 30, 60):
            code = str(minutes)
            if code not in self._periods:
                continue
            self._update_minute_period(code, minutes, dt, bar_1min)

        # 日线
        if "D" in self._periods:
            self._update_daily(dt, bar_1min)

    def _update_minute_period(
        self, code: str, minutes: int, dt: pd.Timestamp, bar_1min: dict[str, Any]
    ) -> None:
        """5/15/30/60 min bar 增量更新。"""
        forming = self._forming.get(code)

        # 这根 1min 属于哪个分钟周期桶（右标签）
        # 5min: 09:01~09:05 → 09:05  （dt 本身就是右标签，floor 到 5min 起点 + 5min）
        bucket_start = (dt - pd.Timedelta(minutes=1)).floor(f"{minutes}min")
        expected_end = bucket_start + pd.Timedelta(minutes=minutes)

        if forming is None or forming["datetime"] != expected_end:
            # 进入了新桶 → 旧桶 close，开新桶
            if forming is not None:
                self._close_bar(code, forming)

            self._forming[code] = {
                "datetime": expected_end,
                "open": bar_1min["open"],
                "high": bar_1min["high"],
                "low": bar_1min["low"],
                "close": bar_1min["close"],
                "volume": bar_1min["volume"],
                "oi": bar_1min["oi"],
            }
        else:
            # 同一桶 → OHLC 更新
            self._forming[code]["high"] = max(forming["high"], bar_1min["high"])
            self._forming[code]["low"] = min(forming["low"], bar_1min["low"])
            self._forming[code]["close"] = bar_1min["close"]
            self._forming[code]["volume"] += bar_1min["volume"]
            self._forming[code]["oi"] = bar_1min["oi"]

    def _update_daily(self, dt: pd.Timestamp, bar_1min: dict[str, Any]) -> None:
        """日线增量更新：按期货交易日归属（分钟 dt 已经是 1min 右标签）。"""
        from src.utils.trading_day import futures_trading_day

        trading_day = futures_trading_day(dt.to_pydatetime())
        forming = self._forming.get("D")

        if forming is None or forming["datetime"].normalize() != pd.Timestamp(trading_day):
            # 新交易日 → close 旧的，开新的
            if forming is not None:
                self._close_bar("D", forming)

            self._forming["D"] = {
                "datetime": pd.Timestamp(trading_day),
                "open": bar_1min["open"],
                "high": bar_1min["high"],
                "low": bar_1min["low"],
                "close": bar_1min["close"],
                "volume": bar_1min["volume"],
                "oi": bar_1min["oi"],
            }
        else:
            # 同一交易日
            self._forming["D"]["high"] = max(forming["high"], bar_1min["high"])
            self._forming["D"]["low"] = min(forming["low"], bar_1min["low"])
            self._forming["D"]["close"] = bar_1min["close"]
            self._forming["D"]["volume"] += bar_1min["volume"]
            self._forming["D"]["oi"] = bar_1min["oi"]

    # ── 内部：close bar ──────────────────────────────────

    def _close_bar(self, code: str, bar: dict[str, Any]) -> None:
        self._closed[code].append(bar)
        self._forming[code] = None
        self._publish_bar_closed(code, bar)

    def _close_period(self, period: str) -> None:
        """把 forming bar close 掉，session 结束时用。"""
        forming = self._forming.get(period)
        if forming is not None:
            self._close_bar(period, forming)

    # ── 内部：EventBus 发布 ──────────────────────────────

    def _publish_bar_closed(self, period: str, bar: dict[str, Any]) -> None:
        if self._event_bus is None:
            return
        try:
            self._event_bus.publish_safe(
                "bar_closed",
                {
                    "symbol": self._symbol,
                    "period": period,
                    "open": bar["open"],
                    "high": bar["high"],
                    "low": bar["low"],
                    "close": bar["close"],
                    "volume": bar["volume"],
                    "oi": bar["oi"],
                    "datetime": str(bar["datetime"]),
                },
                suppress_log=True,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("BarGenerator bar_closed publish 异常: {}", exc)
