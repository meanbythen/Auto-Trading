"""
回测里的涨跌停、部分成交与挂单超时近似。

功能：执行K线是一字板（最高=最低）时不开新仓，平仓顺延到下一根能成交的K线；
      开仓挂单最多等 entry_timeout_bars 根，等到超时就当撤单；
      还可以按这根K线的成交量给单笔开仓手数设上限，超出部分按部分成交、余量当根撤掉。
原理：回测只有K线，没有委托队列。用「一根K线完全没有价格波动」代表涨跌停锁死，
      用成交量乘一个参与率代表最多能吃到多少。
      三项默认开启，让回测净盈亏和成交笔数更贴近实盘；要复现旧成绩时在配置里改成 false/0。

配置写在 `backtest.liquidity` 下：
    block_limit_locked: true/false   一字板不成交（默认 true）
    max_volume_pct: 0.1              单根最多吃该根成交量的 10%（0=不限）
    entry_timeout_bars: 1            开仓挂单最多等几根可成交K线（默认 1=下一根仍锁板就撤单）
    use_exchange_limits: false       只用 K 线自带的涨跌停价拦打穿的开仓（默认关）
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from src.strategy.types import config_flag


def _as_bar_row(bar: Any) -> Any:
    """
    收成「当前这一根」再取值。

    平仓时有时会把整段信号窗口 DataFrame 传进来。窗口第一根可能是很早以前的
    一字板，不能拿它判断现在能不能成交；当前根永远是最后一行。
    """
    if bar is None:
        return None
    # DataFrame：ndim=2。Series（单根）保持原样。
    if getattr(bar, "ndim", 1) == 2 and hasattr(bar, "iloc"):
        try:
            if len(bar) <= 0:
                return None
        except TypeError:
            return None
        return bar.iloc[-1]
    return bar


def _field(bar: Any, key: str) -> Any:
    """取一根K线的字段；重名列会返回 Series，取第一列就够用。"""
    row = _as_bar_row(bar)
    value = row[key]
    if hasattr(value, "iloc"):
        return value.iloc[0]
    return value


def _positive_price(raw: Any) -> float | None:
    """把涨跌停价收成正数。空、0、负数和算不出来的都当成「这根没带价」，不编造。"""
    if raw is None:
        return None
    try:
        if hasattr(raw, "iloc"):
            raw = raw.iloc[0]
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if value != value or value <= 0:  # NaN 不等于自己；0 不是交易所涨跌停价
        return None
    return value


@dataclass(frozen=True)
class LiquidityModel:
    """涨跌停/部分成交/挂单超时口径。"""

    block_limit_locked: bool = True
    max_volume_pct: float = 0.1
    entry_timeout_bars: int = 1
    # 默认关闭。关掉时不读涨跌停价，开仓仍只按一字板，和改之前逐笔一致。
    use_exchange_limits: bool = False

    @classmethod
    def from_cfg(cls, cfg: dict[str, Any]) -> LiquidityModel:
        bt = cfg.get("backtest") if isinstance(cfg.get("backtest"), dict) else {}
        box = bt.get("liquidity") if isinstance(bt.get("liquidity"), dict) else {}
        try:
            pct = max(0.0, float(box.get("max_volume_pct", 0.1) or 0))
        except (TypeError, ValueError):
            pct = 0.1
        try:
            wait = int(box.get("entry_timeout_bars", 1) or 1)
        except (TypeError, ValueError):
            wait = 1
        return cls(
            block_limit_locked=config_flag(box.get("block_limit_locked"), default=True),
            max_volume_pct=pct,
            entry_timeout_bars=max(1, wait),
            use_exchange_limits=config_flag(box.get("use_exchange_limits"), default=False),
        )

    def locked(self, bar: Any) -> bool:
        """
        成交那根的最高=最低，按涨跌停一字板处理，不能成交。

        注意：这是回测近似，不是去查交易所涨跌停价。只有这根完全没有高低波动
        才拦；把整段 K 线窗口传进来时只看最后一根（当前根）。
        """
        if not self.block_limit_locked or bar is None:
            return False
        try:
            high = float(_field(bar, "high"))
            low = float(_field(bar, "low"))
        except (KeyError, IndexError, TypeError, ValueError):
            return False
        return abs(high - low) <= 1e-9

    def limit_prices(self, bar: Any) -> tuple[float | None, float | None]:
        """读取这根 K 线自带的涨停价、跌停价。没有该列或不是正数时返回空。"""
        if bar is None:
            return None, None
        up = down = None
        try:
            up = _positive_price(_field(bar, "limit_up"))
        except (KeyError, IndexError, TypeError, ValueError):
            up = None
        try:
            down = _positive_price(_field(bar, "limit_down"))
        except (KeyError, IndexError, TypeError, ValueError):
            down = None
        return up, down

    def frame_has_limits(self, bars: Any) -> bool:
        """整段 K 线里是否至少有一个正的涨跌停价。没有列就当没有，不按百分比去编。"""
        columns = getattr(bars, "columns", None)
        if columns is None:
            return False
        names = [name for name in ("limit_up", "limit_down") if name in list(columns)]
        if not names:
            return False
        try:
            sample = bars[names]
        except (KeyError, TypeError, ValueError):
            return False
        rows = getattr(sample, "itertuples", None)
        if not callable(rows):
            return False
        for row in sample.itertuples(index=False):
            for value in row:
                if _positive_price(value) is not None:
                    return True
        return False

    def open_pierces_limit(self, bar: Any, side: str, price: float) -> bool:
        """开仓价是否打穿这根 K 线自带的涨跌停价。

        原理：交易所不允许买得比涨停更高，也不允许卖得比跌停更低。
        开关关闭时直接返回 False，调用方继续只用一字板，成交和改之前一样。
        开关打开但这根没有涨跌停价时也返回 False，退回一字板，不编造一个百分比。
        价格正好等于涨停或跌停仍允许，那是可以挂的价；只有超出才拦。
        这里不改变方向，调用方仍按原来的多空记一笔没开成。
        """
        if not self.use_exchange_limits:
            return False
        up, down = self.limit_prices(bar)
        if up is None and down is None:
            return False
        try:
            fill = float(price)
        except (TypeError, ValueError):
            return False
        if not fill > 0:
            return False
        if side == "long" and up is not None and fill > up:
            return True
        if side == "short" and down is not None and fill < down:
            return True
        return False

    def wait_fill_index(
        self,
        bars: Any,
        start: int | None,
        *,
        allow_wait: bool = True,
    ) -> int | None:
        """
        从 start 这根开始找第一根能成交的K线。

        allow_wait=False（成交不走下一根开盘）时只看 start 这一根。
        锁板检查关掉时直接返回 start。找不到返回 None，调用方按「超时撤单」处理。
        """
        if start is None:
            return None
        try:
            first = int(start)
        except (TypeError, ValueError):
            return None
        try:
            total = len(bars)
        except TypeError:
            return None
        if first < 0 or first >= total:
            return None
        if not (allow_wait and self.block_limit_locked):
            return first
        last = min(first + self.entry_timeout_bars, total)
        for idx in range(first, last):
            if not self.locked(bars.iloc[idx]):
                return idx
        return None

    def cap_open_volume(self, volume: int, bar: Any) -> int:
        """按这根K线的成交量压一下开仓手数；0 表示不限。"""
        wanted = int(volume)
        if self.max_volume_pct <= 0 or wanted <= 0 or bar is None:
            return wanted
        try:
            traded = float(_field(bar, "volume"))
        except (KeyError, IndexError, TypeError, ValueError):
            return wanted
        if traded <= 0:
            return 0
        allowed = int(traded * self.max_volume_pct)
        return max(0, min(wanted, allowed))

    def snapshot(self) -> dict[str, Any]:
        """写进回测结果，方便事后对照。"""
        return {
            "block_limit_locked": self.block_limit_locked,
            "max_volume_pct": self.max_volume_pct,
            "entry_timeout_bars": self.entry_timeout_bars,
            "use_exchange_limits": self.use_exchange_limits,
        }

    def describe(self, *, limits_on_bars: bool | None = None) -> str:
        """回测结果里说明这次用的成交约束。

        开关关闭时不提涨跌停价，句子和改之前相同。
        开关打开但这段 K 线没有涨跌停价时，写明仍用一字板。
        """
        parts = []
        if self.block_limit_locked:
            parts.append(f"一字板不成交，挂单最多等 {self.entry_timeout_bars} 根")
        if self.max_volume_pct > 0:
            parts.append(f"单根最多吃成交量 {self.max_volume_pct:g}，余量撤单")
        if self.use_exchange_limits:
            if limits_on_bars:
                parts.append("K线带涨跌停价时，打穿涨跌停的开仓不成交")
            else:
                parts.append("没有涨跌停价，仍用一字板")
        if not parts:
            return "成交约束  未开（一字板可成交、不限手数）"
        return "成交约束  " + "；".join(parts)
