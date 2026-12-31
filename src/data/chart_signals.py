"""K 线图策略信号标记：用实盘同一套策略引擎回放当前区间。

信号计算不重写任何策略规则：按当前合约所属策略腿的引擎与参数创建策略，
逐根已收盘 K 线调用 `dispatch_evaluate()`，维护策略持仓状态，输出开多、
开空、平仓标记。当前图表周期与策略信号周期不一致时不回放，避免给出
和实盘对不上的信号。
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import pandas as pd
from loguru import logger

from src.data.periods import canonical_period, period_label
from src.strategy import PositionState, StrategyAction, create_strategy
from src.strategy.engine_labels import label_for_engine
from src.strategy.factory import normalize_engine, sanitize_strategy_config
from src.strategy.leg_config import cfg_for_leg, legs_for_symbol
from src.strategy.params import DEFAULT_ENGINE
from src.utils.trading_day import futures_trading_day

ACTION_LABELS: dict[str, str] = {
    "buy_open": "开多",
    "sell_open": "开空",
    "close": "平仓",
}

# 策略回放前从本地缓存补的历史预热根数：ema_swing 最长均线 120 时至少需要 360 根，
# 只回放图表当前可见的 20 天往往只有 200 根，会全部判为「K线不足」而不出信号。
SIGNAL_WARMUP_BARS = 1200

# 回放时策略会在每根 K 线上打日志；先关掉这些模块，结束后恢复。
_QUIET_MODULES = (
    "src.strategy.daily_body",
    "src.strategy.archive.trend_follow",
    "src.strategy.archive.supertrend",
    "src.strategy.dual_ma",
    "src.strategy.ema_swing",
    "src.strategy.multi_factor",
    "src.strategy.archive.swing_trend",
    "src.strategy.swing_box",
    "src.strategy.dual_donchian",
    "src.strategy.dual_fractal",
    "src.strategy.multi_tf",
    "src.strategy.multi_vote",
)


@dataclass(frozen=True, slots=True)
class SignalMark:
    """一根 K 线上的策略信号。"""

    slot: pd.Timestamp
    action: str
    price: float
    reason: str
    stop: float | None = None
    side: str = ""

    @property
    def label(self) -> str:
        if self.action == "buy_open":
            return "开多"
        if self.action == "sell_open":
            return "开空"
        if self.action == "close":
            if self.side == "long":
                return "平多"
            if self.side == "short":
                return "平空"
        return ACTION_LABELS.get(self.action, self.action)


@dataclass(slots=True)
class SignalReplayResult:
    """一次历史信号回放的结论。"""

    symbol: str
    period: str
    engine: str = ""
    engine_label: str = ""
    source: str = "global"
    leg_timeframe: str = ""
    period_mismatch: bool = False
    signals: list[SignalMark] = field(default_factory=list)
    bars_n: int = 0
    warmup_n: int = 0
    error: str = ""
    message: str = ""
    cancelled: bool = False

    def summary_text(self) -> str:
        engine = self.engine_label or self.engine or "策略"
        if self.error:
            return f"策略信号：回放失败：{self.error}"
        if self.period_mismatch:
            return f"策略信号：{self.message}"
        if self.cancelled:
            return "策略信号：回放已取消"
        marks = self.signals or []
        if self.message:
            return f"策略信号：{engine} · {self.message}"
        if not marks:
            return f"策略信号：{engine} · 当前区间未触发开平仓"
        buy = sum(1 for mark in marks if mark.action == "buy_open")
        sell = sum(1 for mark in marks if mark.action == "sell_open")
        close = sum(1 for mark in marks if mark.action == "close")
        parts = [f"策略信号：{engine}"]
        if buy:
            parts.append(f"开多 {buy}")
        if sell:
            parts.append(f"开空 {sell}")
        if close:
            parts.append(f"平仓 {close}")
        if self.source == "global":
            parts.append("全局策略")
        return " · ".join(parts)


def _clean_bars(bars: pd.DataFrame | None) -> pd.DataFrame:
    if bars is None or len(bars) == 0:
        return pd.DataFrame()
    required = {"open", "high", "low", "close"}
    if not required.issubset(set(map(str, bars.columns))):
        return pd.DataFrame()
    out = bars.copy()
    out.index = pd.DatetimeIndex(pd.to_datetime(out.index)).floor("s")
    out = out[~out.index.duplicated(keep="last")].sort_index()
    for column in ("open", "high", "low", "close"):
        out[column] = pd.to_numeric(out[column], errors="coerce")
    return out.dropna(subset=["open", "high", "low", "close"])


def load_local_warmup_bars(
    cfg: dict[str, Any] | None,
    symbol: str,
    period: str,
    before: Any,
    *,
    limit: int = SIGNAL_WARMUP_BARS,
) -> pd.DataFrame:
    """从本地 K 线库读取可见区间之前的历史，作为策略指标预热。

    只读 market.sqlite，不联网；读不到时返回空表，回放退回只用当前可见 K 线。
    """
    try:
        from src.data.bar_store import BarStore
        from src.data.quote_check import (
            DEFAULT_SOURCE,
            normalize_source,
            storage_symbol,
        )

        box = cfg if isinstance(cfg, dict) else {}
        data_cfg = box.get("data") or {}
        root = Path(str(box.get("_project_root", ".")))
        cache_dir = root / str(data_cfg.get("cache_dir", "data/klines"))
        path = cache_dir / "market.sqlite"
        if not path.is_file():
            return pd.DataFrame()
        source = normalize_source(data_cfg.get("source", DEFAULT_SOURCE))
        frame = BarStore(path).load(
            storage_symbol(symbol, source), canonical_period(period)
        )
        if frame is None or len(frame) == 0:
            return pd.DataFrame()
        frame = frame.copy()
        frame.index = pd.DatetimeIndex(pd.to_datetime(frame.index)).floor("s")
        frame = frame[frame.index < pd.Timestamp(before)].sort_index()
        if limit and len(frame) > int(limit):
            frame = frame.iloc[-int(limit) :]
        return frame
    except Exception as exc:  # noqa: BLE001 - 预热读取失败不影响只用当前区间回放
        logger.debug("读取策略信号预热K线失败: symbol={} error={}", symbol, exc)
        return pd.DataFrame()


def _resolve_signal_config(
    cfg: dict[str, Any] | None,
    symbol: str,
    period: str,
    strategy_engine: str | None = None,
) -> tuple[dict[str, Any], str, str, str]:
    """返回 (单腿 cfg, 引擎名, 策略腿信号周期, 来源 leg|global|manual)。"""
    base = cfg if isinstance(cfg, dict) else {}
    override = str(strategy_engine or "").strip()
    if override:
        # K 线页/独立窗口手动指定策略：不套合约绑定的策略腿，按当前图表周期回放所选引擎。
        local = copy.deepcopy(base)
        st = local.setdefault("strategy", {})
        if not isinstance(st, dict):
            st = {}
            local["strategy"] = st
        engine_name = normalize_engine(override) or override
        st["engine"] = engine_name
        st["symbols"] = [symbol]
        st["timeframe"] = period
        trade = local.setdefault("trade", {})
        if isinstance(trade, dict):
            trade["symbol"] = symbol
        try:
            sanitize_strategy_config(local)
        except Exception as exc:  # noqa: BLE001 - 配置补全失败仍按原样回放
            logger.debug("指定策略回放配置补全失败: engine={} error={}", engine_name, exc)
        st = local.get("strategy") if isinstance(local.get("strategy"), dict) else {}
        st["engine"] = normalize_engine(engine_name) or engine_name
        st["symbols"] = [symbol]
        st["timeframe"] = period
        return local, str(st["engine"]), period, "manual"
    leg = legs_for_symbol(base, symbol)
    if leg is not None:
        local = cfg_for_leg(base, leg, symbol)
        source = "leg"
        leg_tf = str(leg.get("timeframe") or "").strip()
    else:
        local = copy.deepcopy(base)
        st = local.setdefault("strategy", {})
        if not isinstance(st, dict):
            st = {}
            local["strategy"] = st
        raw_engine = str(st.get("engine") or "").strip()
        engine_name = normalize_engine(raw_engine) if raw_engine else ""
        if not engine_name:
            engine_name = normalize_engine(DEFAULT_ENGINE) or DEFAULT_ENGINE
        st["engine"] = engine_name
        st["symbols"] = [symbol]
        leg_tf = str(st.get("timeframe") or "").strip()
        trade = local.setdefault("trade", {})
        if isinstance(trade, dict):
            trade["symbol"] = symbol
        source = "global"
    strategy_cfg = local.get("strategy") if isinstance(local.get("strategy"), dict) else {}
    engine = str((strategy_cfg or {}).get("engine") or DEFAULT_ENGINE)
    if not leg_tf:
        leg_tf = str((strategy_cfg or {}).get("timeframe") or period)
    return local, engine, leg_tf, source


def _aggregate_daily_bars(bars: pd.DataFrame) -> pd.DataFrame:
    """把分钟 K 线按期货交易日聚成日线，作为策略所需的大周期方向。"""
    days: list[pd.Timestamp] = []
    for ts in bars.index:
        moment = pd.Timestamp(ts)
        if moment.tzinfo is not None:
            moment = moment.tz_convert("Asia/Shanghai").tz_localize(None)
        days.append(pd.Timestamp(futures_trading_day(moment.to_pydatetime())))
    grouped = bars.groupby(pd.DatetimeIndex(days, name="datetime"), sort=True)
    out = pd.DataFrame(
        {
            "open": grouped["open"].first(),
            "high": grouped["high"].max(),
            "low": grouped["low"].min(),
            "close": grouped["close"].last(),
        }
    )
    if "volume" in bars.columns:
        out["volume"] = pd.to_numeric(grouped["volume"].sum(), errors="coerce")
    if "oi" in bars.columns:
        out["oi"] = grouped["oi"].last()
    return out.dropna(subset=["open", "high", "low", "close"]).sort_index()


def _slice_trend(
    trend_bars: pd.DataFrame | None,
    last_ts: pd.Timestamp,
    trend_period: str,
) -> pd.DataFrame | None:
    """决策时能看到的大周期 K 线；日线按期货交易日切，避免看到还没走完的当天。"""
    if trend_bars is None or len(trend_bars) == 0:
        return None
    code = canonical_period(trend_period) if trend_period else ""
    if code == "D":
        moment = pd.Timestamp(last_ts).to_pydatetime()
        if moment.tzinfo is not None:
            moment = moment.replace(tzinfo=None)
        cutoff = pd.Timestamp(futures_trading_day(moment))
        return trend_bars[trend_bars.index < cutoff]
    return trend_bars[trend_bars.index <= last_ts]


def _price(value: Any, fallback: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    if number != number or number <= 0:
        return fallback
    return number


def _stop_value(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number <= 0:
        return None
    return number


def replay_signals(
    cfg: dict[str, Any] | None,
    symbol: str,
    period: str,
    bars: pd.DataFrame | None,
    *,
    warmup_bars: pd.DataFrame | None = None,
    cancel: Callable[[], bool] | None = None,
    strategy_engine: str | None = None,
) -> SignalReplayResult:
    """回放已收盘 K 线，返回开多/开空/平多/平空标记。

    `warmup_bars` 是可见区间之前的历史：只用来预热策略指标和建立持仓状态，
    返回的 marks 只保留可见区间内的信号。传入 `strategy_engine` 时不使用
    配置里绑定的策略腿，改按所选策略在当前图表周期回放。
    """
    code = canonical_period(period)
    result = SignalReplayResult(symbol=symbol, period=code)
    local, engine, leg_tf, source = _resolve_signal_config(
        cfg, symbol, code, strategy_engine
    )
    result.engine = engine
    result.engine_label = label_for_engine(engine)
    result.source = source
    result.leg_timeframe = canonical_period(leg_tf) if leg_tf else code

    clean = _clean_bars(bars)
    result.bars_n = len(clean)
    if leg_tf and canonical_period(leg_tf) != code:
        result.period_mismatch = True
        result.message = (
            f"当前图表周期 {period_label(code)} 与策略信号周期 "
            f"{period_label(leg_tf)} 不一致，不显示信号标记"
        )
        return result
    if len(clean) == 0:
        result.message = "当前区间没有已收盘 K 线"
        return result

    visible_start = pd.Timestamp(clean.index[0])
    combined = clean
    warm = _clean_bars(warmup_bars) if warmup_bars is not None else pd.DataFrame()
    if len(warm):
        warm = warm[warm.index < visible_start]
        if len(warm):
            combined = _clean_bars(pd.concat([warm, clean]))
            combined = (
                combined[~combined.index.duplicated(keep="last")]
                .sort_index()
            )
    result.bars_n = len(combined)
    result.warmup_n = max(0, len(combined) - len(clean))

    strategy_cfg = local.get("strategy")
    if isinstance(strategy_cfg, dict):
        strategy_cfg["timeframe"] = code
    try:
        strategy = create_strategy(local)
    except Exception as exc:  # noqa: BLE001 - 引擎名/参数异常只回显
        result.error = str(exc)
        return result
    try:
        required = int(getattr(strategy, "required_bars", 0) or 0)
    except (TypeError, ValueError):
        required = 0
    if required > 0 and len(combined) < required:
        result.message = (
            f"历史K线不足（策略至少需要 {required} 根，"
            f"当前含预热 {len(combined)} 根），无法计算信号"
        )
        return result
    positions = getattr(strategy, "positions", None)
    if isinstance(positions, dict):
        positions[symbol] = PositionState(symbol=symbol)

    trend_tf = ""
    if getattr(strategy, "uses_trend_bars", False):
        trend_tf = str(getattr(strategy, "trend_timeframe", "") or "")
    trend_bars: pd.DataFrame | None = None
    if trend_tf:
        trend_code = canonical_period(trend_tf)
        if trend_code == code:
            trend_bars = None
        elif trend_code == "D" and code not in ("D", "W"):
            trend_bars = _aggregate_daily_bars(combined)
    trail_tf = str(getattr(strategy, "trail_timeframe", "") or "")
    use_trail = not trail_tf or canonical_period(trail_tf) == code

    for module in _QUIET_MODULES:
        logger.disable(module)
    marks: list[SignalMark] = []
    try:
        binder = getattr(strategy, "bind_history", None)
        if callable(binder):
            try:
                binder(combined, trend_bars)
            except Exception as exc:  # noqa: BLE001 - 预计算失败退回逐根
                logger.warning("K线信号回放预计算失败，改回逐根计算: {}", exc)
        for i in range(len(combined)):
            if cancel is not None and cancel():
                result.cancelled = True
                break
            window = combined.iloc[: i + 1]
            ts = pd.Timestamp(combined.index[i])
            in_visible = ts >= visible_start
            now = ts.to_pydatetime()
            if now.tzinfo is not None:
                now = now.replace(tzinfo=None)
            trail_df = window if use_trail else None
            trend_df = _slice_trend(trend_bars, ts, trend_tf) if trend_bars is not None else None
            pos_before = positions.get(symbol) if isinstance(positions, dict) else None
            stop_before = 0.0
            if pos_before is not None and pos_before.side != "flat":
                try:
                    stop_before = float(
                        pos_before.trail_stop or pos_before.initial_stop or 0.0
                    )
                except (TypeError, ValueError):
                    stop_before = 0.0
            close_px = float(window["close"].iloc[-1])
            decision = strategy.dispatch_evaluate(
                symbol,
                window,
                now=now,
                trail_bars=trail_df,
                trend_bars=trend_df,
            )
            action = decision.action
            meta = decision.meta if isinstance(decision.meta, dict) else {}
            if action in (StrategyAction.BUY_OPEN, StrategyAction.SELL_OPEN):
                pos = positions.get(symbol) if isinstance(positions, dict) else None
                if pos is not None and pos.side != "flat":
                    if not meta.get("reverse"):
                        continue
                    # 反手：先按同一根收盘价平掉旧仓，再开新仓，与回测处理一致。
                    strategy.on_filled(
                        symbol,
                        StrategyAction.CLOSE,
                        close_px,
                        int(pos.volume or 1),
                    )
                entry = _price(decision.entry_price, close_px)
                strategy.on_filled(
                    symbol,
                    action,
                    entry,
                    1,
                    initial_stop=decision.stop_price,
                )
                bar_id = str(meta.get("bar_id", "") or "")
                if bar_id:
                    strategy.set_last_entry_bar(symbol, bar_id)
                kind = "buy_open" if action == StrategyAction.BUY_OPEN else "sell_open"
                if in_visible:
                    marks.append(
                        SignalMark(
                            slot=ts,
                            action=kind,
                            price=entry,
                            reason=str(decision.reason or ""),
                            stop=_stop_value(decision.stop_price),
                            side="long" if kind == "buy_open" else "short",
                        )
                    )
            elif action == StrategyAction.CLOSE:
                pos = positions.get(symbol) if isinstance(positions, dict) else None
                if pos is None or pos.side == "flat":
                    continue
                side = str(pos.side or "")
                fill = close_px
                bar = window.iloc[-1]
                if stop_before > 0:
                    hit = (
                        pos.side == "long" and float(bar["low"]) <= stop_before
                    ) or (
                        pos.side == "short" and float(bar["high"]) >= stop_before
                    )
                    if hit:
                        fill = stop_before
                strategy.on_filled(
                    symbol,
                    StrategyAction.CLOSE,
                    fill,
                    int(pos.volume or 1),
                )
                if in_visible:
                    marks.append(
                        SignalMark(
                            slot=ts,
                            action="close",
                            price=fill,
                            reason=str(decision.reason or ""),
                            side=side,
                        )
                    )
    except Exception as exc:  # noqa: BLE001 - 回放失败只回显，不崩界面
        logger.exception("K线策略信号回放失败: symbol={} period={} engine={}", symbol, code, engine)
        result.error = str(exc)
        result.signals = []
        return result
    finally:
        for module in _QUIET_MODULES:
            logger.enable(module)
        clearer = getattr(strategy, "bind_history", None)
        if callable(clearer):
            try:
                clearer(None, None)
            except Exception:  # noqa: BLE001 - 清理失败不影响结果
                pass
    result.signals = marks
    return result
