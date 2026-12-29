"""风控页「风险金额」：把百分比限制换算成具体金额，并按腿列出本笔止损金额。

口径（和真正开仓时一致，不另立一套）：
- 权益取 risk.capital：实盘对账后它就是柜台动态权益，PositionSizer 算仓也用它。
- 每手风险 = 止损距离 × 乘数 + 开平手续费 + 双边滑点，
  直接取 PositionSizer.calc_open 的 risk_per_lot，不在这里重复一遍手续费公式。
- 持仓腿用实际入场价与止损；空仓腿用本地缓存的 K 线跑一次真实引擎取止损价。
- 算不出止损的腿（无信号、缺本地K线、持仓缺止损）不估算金额，标出来；
  合计只加真正算得出的那几条，不拿假设数字充数。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

# 只读最近这么多根：足够所有引擎算指标，又不至于把几分钟的图全塞进内存。
MAX_BARS = 3000

# 引擎给的「开仓」动作。和 src.strategy.types.StrategyAction 的取值保持一致。
_OPEN_ACTIONS = {"buy_open", "sell_open"}


@dataclass(frozen=True)
class LegRisk:
    """一条腿的风险金额。"""

    symbol: str
    strategy: str = ""
    timeframe: str = ""
    status: str = ""
    side: str = ""
    volume: int = 0
    entry: float = 0.0
    stop: float = 0.0
    stop_distance: float = 0.0
    risk_per_lot: float = 0.0
    risk_cash: float = 0.0
    pct: float = 0.0
    note: str = ""


@dataclass(frozen=True)
class RiskLimits:
    """百分比限制换算出来的金额上限。"""

    equity: float
    per_trade_pct: float = 0.0  # 算仓用的每笔风险%
    max_trade_pct: float = 0.0  # 单笔止损金额硬上限%
    heat_pct: float = 0.0  # 组合热度上限%
    legs_enabled: int = 0

    @property
    def per_trade_cash(self) -> float:
        """每笔按风险%算仓时的预算（缩手数用）。"""
        return self.equity * max(0.0, self.per_trade_pct) / 100.0

    @property
    def max_trade_cash(self) -> float:
        """单笔止损金额上限。0=不限。"""
        return self.equity * max(0.0, self.max_trade_pct) / 100.0

    @property
    def heat_cash(self) -> float:
        """组合热度上限。0=不限。"""
        return self.equity * max(0.0, self.heat_pct) / 100.0

    @property
    def legs_cap_cash(self) -> float:
        """单笔上限 × 启用腿数。没设单笔上限时返回 0（不限）。"""
        cap = self.max_trade_cash
        if cap <= 0 or self.legs_enabled <= 0:
            return 0.0
        return cap * self.legs_enabled


@dataclass(frozen=True)
class RiskSummary:
    """合计行：所有能算出止损的腿加总，再和两个上限比。"""

    total_cash: float = 0.0
    total_pct: float = 0.0
    counted: int = 0
    legs_cap_cash: float = 0.0
    heat_cash: float = 0.0
    over_legs_cap: bool = False
    over_heat: bool = False

    @property
    def tightest_cash(self) -> float:
        """实际卡住的那条线（两条都设了就取小的那条）。0=都不限。"""
        caps = [value for value in (self.legs_cap_cash, self.heat_cash) if value > 0]
        return min(caps) if caps else 0.0

    @property
    def over_cap(self) -> bool:
        return self.over_legs_cap or self.over_heat


def limits_from_cfg(
    cfg: dict[str, Any] | None,
    *,
    legs_enabled: int = 0,
    equity: float | None = None,
) -> RiskLimits:
    """从配置读百分比，换成金额上限。equity 有值时用外部算好的权益。"""
    risk = (cfg or {}).get("risk") or {}
    risk = risk if isinstance(risk, dict) else {}
    try:
        base = float(risk.get("capital") or 0.0) if equity is None else float(equity)
    except (TypeError, ValueError):
        base = 0.0
    try:
        per_trade = float(risk.get("risk_per_trade_pct", 0.0) or 0.0)
    except (TypeError, ValueError):
        per_trade = 0.0
    try:
        max_trade = float(risk.get("max_trade_risk_pct", 0.0) or 0.0)
    except (TypeError, ValueError):
        max_trade = 0.0
    portfolio = risk.get("portfolio") if isinstance(risk.get("portfolio"), dict) else {}
    try:
        heat = float((portfolio or {}).get("max_heat_pct") or 0.0)
    except (TypeError, ValueError):
        heat = 0.0
    return RiskLimits(
        equity=max(0.0, base),
        per_trade_pct=per_trade,
        max_trade_pct=max(0.0, max_trade),
        heat_pct=max(0.0, heat),
        legs_enabled=max(0, int(legs_enabled)),
    )


def effective_per_trade_pct(
    cfg: dict[str, Any] | None,
    symbol: str,
    *,
    kelly_rows: list[dict[str, Any]] | None = None,
) -> tuple[float, str]:
    """这一腿这一笔实际会用的每笔风险%（凯利开启时含回退和封顶），返回 (百分比, 说明)。"""
    risk = (cfg or {}).get("risk") or {}
    risk = risk if isinstance(risk, dict) else {}
    try:
        fixed = float(risk.get("risk_per_trade_pct", 0.0) or 0.0)
    except (TypeError, ValueError):
        fixed = 0.0
    try:
        from src.risk.kelly import kelly_enabled, plan_from_config
    except Exception:  # noqa: BLE001
        return fixed, f"固定风险 {fixed:g}%"
    if not kelly_enabled(cfg):
        return fixed, f"固定风险 {fixed:g}%"
    plan = plan_from_config(cfg, symbol=symbol, closed_rows=kelly_rows)
    if not plan.ok:
        return 0.0, str(plan.reason or "凯利当前不给开仓")
    pct = min(float(plan.risk_pct), fixed)
    return pct, str(plan.reason or f"凯利 {pct:g}%")


def summarize(rows: list[LegRisk], limits: RiskLimits) -> RiskSummary:
    """加总各腿风险，和「单笔上限×腿数」「组合热度上限」比对。"""
    total = 0.0
    counted = 0
    for row in rows:
        if row.risk_cash > 0:
            total += float(row.risk_cash)
            counted += 1
    legs_cap = limits.legs_cap_cash
    heat = limits.heat_cash
    return RiskSummary(
        total_cash=total,
        total_pct=(total / limits.equity * 100.0) if limits.equity > 0 else 0.0,
        counted=counted,
        legs_cap_cash=legs_cap,
        heat_cash=heat,
        over_legs_cap=bool(legs_cap > 0 and total > legs_cap + 1e-6),
        over_heat=bool(heat > 0 and total > heat + 1e-6),
    )


# ---------- 本地缓存 K 线 ----------


def cached_bars_path(root: str | Path, symbol: str, timeframe: str) -> Path | None:
    """本地缓存的 CSV 路径。天勤/同花顺/tick/新浪四种命名都找一遍。

    文件名规则来自 KlineProvider：<库存名>_<周期标签>.csv（如 lh2703@tq_15m.csv）。
    """
    from src.data.periods import cache_tag
    from src.data.quote_check import storage_symbol

    folder = Path(root) / "data" / "klines"
    try:
        tag = cache_tag(timeframe)
    except Exception:  # noqa: BLE001 - 周期写法认不出就当没有缓存
        return None
    names = [
        storage_symbol(str(symbol), "tq"),
        storage_symbol(str(symbol), "ths"),
        storage_symbol(str(symbol), "tick"),
        str(symbol),
    ]
    for name in names:
        path = folder / f"{name}_{tag}.csv"
        if path.exists():
            return path
    return None


def _sqlite_symbol_period_pairs(symbol: str, timeframe: str) -> list[tuple[str, str]]:
    """market.sqlite 里可能用到的 (库存名, 周期) 组合。"""
    from src.data.periods import cache_tag, canonical_period
    from src.data.quote_check import storage_symbol

    try:
        periods = [canonical_period(timeframe)]
    except Exception:  # noqa: BLE001
        periods = [str(timeframe).strip()]
    try:
        tag = cache_tag(timeframe)
    except Exception:  # noqa: BLE001
        tag = ""
    if tag and tag not in periods:
        periods.append(tag)
    names: list[str] = []
    for source in ("tq", "ths", "tick"):
        try:
            name = storage_symbol(str(symbol), source)
        except Exception:  # noqa: BLE001
            continue
        if name and name not in names:
            names.append(name)
    if str(symbol) not in names:
        names.append(str(symbol))
    return [(name, period) for name in names for period in periods]


def latest_bar_stamp(root: str | Path, symbol: str, timeframe: str) -> str:
    """轻量取本地缓存最新一根 K 线的时间（sqlite 优先，没有就退回 CSV 文件修改时间）。"""
    import sqlite3

    db = Path(root) / "data" / "klines" / "market.sqlite"
    if db.exists():
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            try:
                best = ""
                for name, period in _sqlite_symbol_period_pairs(symbol, timeframe):
                    row = con.execute(
                        "SELECT MAX(ts) FROM bars WHERE symbol = ? AND period = ?",
                        (name, period),
                    ).fetchone()
                    if row and row[0] and str(row[0]) > best:
                        best = str(row[0])
                if best:
                    return best
            finally:
                con.close()
        except Exception:  # noqa: BLE001
            pass
    path = cached_bars_path(root, symbol, timeframe)
    if path is not None and path.exists():
        try:
            return f"csv:{path.stat().st_mtime_ns}"
        except OSError:
            return ""
    return ""


def _load_market_sqlite_bars(
    root: str | Path,
    symbol: str,
    timeframe: str,
    *,
    max_bars: int = MAX_BARS,
) -> Any | None:
    """读 KlineProvider 的 market.sqlite（实盘扫描会写入当天盘中 K 线）。只读，不联网。"""
    import sqlite3

    import pandas as pd

    db = Path(root) / "data" / "klines" / "market.sqlite"
    if not db.exists():
        return None
    try:
        pairs = _sqlite_symbol_period_pairs(symbol, timeframe)
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            best: tuple[str, str, str] | None = None
            for name, period in pairs:
                row = con.execute(
                    "SELECT MAX(ts) FROM bars WHERE symbol = ? AND period = ?",
                    (name, period),
                ).fetchone()
                if row and row[0] and (best is None or str(row[0]) > best[0]):
                    best = (str(row[0]), name, period)
            if best is None:
                return None
            _, name, period = best
            frame = pd.read_sql_query(
                "SELECT ts, open, high, low, close, volume, oi FROM bars "
                "WHERE symbol = ? AND period = ? ORDER BY ts DESC LIMIT ?",
                con,
                params=(name, period, int(max_bars or MAX_BARS)),
            )
        finally:
            con.close()
    except Exception:  # noqa: BLE001 - sqlite 被占用/表结构不符就退回 CSV
        return None
    if frame is None or frame.empty:
        return None
    frame["ts"] = pd.to_datetime(frame["ts"], errors="coerce")
    frame = frame.dropna(subset=["ts"]).set_index("ts").sort_index()
    frame.index.name = "datetime"
    for col in ("open", "high", "low", "close", "volume", "oi"):
        if col in frame.columns:
            frame[col] = pd.to_numeric(frame[col], errors="coerce")
    if "close" not in frame.columns:
        return None
    frame = frame.dropna(subset=["close"])
    if len(frame) == 0:
        return None
    if max_bars and len(frame) > max_bars:
        frame = frame.tail(max_bars)
    return frame


def _load_csv_cached_bars(
    root: str | Path,
    symbol: str,
    timeframe: str,
    *,
    max_bars: int = MAX_BARS,
) -> tuple[Any | None, str]:
    """读 data/klines 下的 CSV 缓存（手动/定时导出的那份）。"""
    import pandas as pd

    path = cached_bars_path(root, symbol, timeframe)
    if path is None:
        return None, f"{symbol} 没有本地的 {timeframe} 分钟缓存"
    try:
        frame = pd.read_csv(path, encoding="utf-8-sig")
    except Exception as exc:  # noqa: BLE001 - 文件被 Excel 占用等
        return None, f"{symbol} 的缓存读不出来：{exc}"
    if frame is None or frame.empty:
        return None, f"{symbol} 的缓存是空的"
    frame.columns = [str(col).strip().lower() for col in frame.columns]
    time_col = "datetime" if "datetime" in frame.columns else frame.columns[0]
    frame[time_col] = pd.to_datetime(frame[time_col], errors="coerce")
    frame = frame.dropna(subset=[time_col]).set_index(time_col).sort_index()
    if "close" not in frame.columns:
        return None, f"{symbol} 的缓存缺 close 列"
    for col in ("open", "high", "low", "close", "volume"):
        if col in frame.columns:
            frame[col] = pd.to_numeric(frame[col], errors="coerce")
    frame = frame.dropna(subset=["close"])
    if len(frame) == 0:
        return None, f"{symbol} 的缓存没有有效收盘价"
    if max_bars and len(frame) > max_bars:
        frame = frame.tail(max_bars)
    frame.index.name = "datetime"
    return frame, ""


def load_cached_bars(
    root: str | Path,
    symbol: str,
    timeframe: str,
    *,
    max_bars: int = MAX_BARS,
) -> tuple[Any | None, str]:
    """读本地 K 线，返回 (DataFrame|None, 说明)。

    只读本地，不联网：这是在风控页点「重算」时用的，不能因为拉行情卡住界面。
    优先取 market.sqlite（实盘扫描写进去的盘中 K 线），没有更新时退回 CSV 缓存。
    最后一根是未收盘价也没关系——引擎按已收盘 K 线判断，和实盘读同一份缓存。
    """
    sqlite_frame = _load_market_sqlite_bars(root, symbol, timeframe, max_bars=max_bars)
    csv_frame, csv_note = _load_csv_cached_bars(root, symbol, timeframe, max_bars=max_bars)
    if sqlite_frame is not None and (
        csv_frame is None or sqlite_frame.index[-1] > csv_frame.index[-1]
    ):
        return sqlite_frame, ""
    if csv_frame is not None:
        return csv_frame, csv_note
    if sqlite_frame is not None:
        return sqlite_frame, ""
    return None, csv_note


# ---------- 持仓 ----------


def program_positions(
    root: str | Path,
    cfg: dict[str, Any] | None,
    *,
    snapshot: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """程序持仓：账本里没平掉的仓；有运行快照时用快照（止损带 trail_stop）。

    返回 {合约: {side, volume, entry_price, stop_price}}。
    和「账户管理 → 程序持仓」同一取数口径，风控页不另开一套。
    """
    out: dict[str, dict[str, Any]] = {}
    try:
        from src.account import multiplier_map, open_position_rows
        from src.account.signal_book import load_book

        book = load_book(root)
        if isinstance(book, dict):
            for row in open_position_rows(book, multiplier_map(cfg)):
                symbol = str(row.get("symbol") or "").strip()
                volume = int(row.get("volume") or 0)
                if not symbol or volume <= 0:
                    continue
                out[symbol] = {
                    "symbol": symbol,
                    "side": str(row.get("side") or ""),
                    "volume": volume,
                    "entry_price": float(row.get("entry_price") or 0.0),
                    "stop_price": float(row.get("stop_price") or 0.0),
                }
    except Exception:  # noqa: BLE001 - 账本读不出来就只按快照算，不能拖垮风控页
        pass
    for symbol, pos in (snapshot or {}).items():
        if not isinstance(pos, dict):
            continue
        volume = int(pos.get("volume") or 0)
        if volume <= 0:
            continue
        out[str(symbol).strip()] = {
            "symbol": str(symbol).strip(),
            "side": "long" if pos.get("side") in ("long", "buy", "多") else "short",
            "volume": volume,
            "entry_price": float(pos.get("entry_price") or 0.0),
            "stop_price": float(pos.get("stop_price") or 0.0),
        }
    return out


def ledger_equity(root: str | Path, cfg: dict[str, Any] | None) -> float:
    """账本/柜台看到的权益；读不出来返回 0。只用来提示和配置权益是否一致。"""
    try:
        from src.account import multiplier_map
        from src.account.signal_book import load_book
        from src.domain.ledger import shown_equity

        book = load_book(root)
        if not isinstance(book, dict):
            return 0.0
        return float(shown_equity(book, multiplier_map(cfg)) or 0.0)
    except Exception:  # noqa: BLE001
        return 0.0


# ---------- 逐腿计算 ----------


def build_rows(
    cfg: dict[str, Any] | None,
    *,
    positions: dict[str, dict[str, Any]] | None = None,
    bars_for: Callable[[str, str], tuple[Any | None, str]] | None = None,
    make_strategy: Callable[[dict[str, Any]], Any] | None = None,
    now: datetime | None = None,
    max_per_order: int | None = None,
    kelly_rows: list[dict[str, Any]] | None = None,
) -> tuple[list[LegRisk], list[str], datetime | None]:
    """按策略腿逐条算风险金额。

    返回 (各行, 提示, 用到的最后一根K线时间)。算不出来的腿也占一行，注明原因。

    手数尽量和实盘同源：除了仓位公式本身，还把实盘下单前会用的
    柜台单笔上限（max_per_order）、账本凯利样本（kelly_rows）、
    组合保证金分配、波动预算一起算进来，避免卡里多算手数。
    """
    from src.risk.sizing import PositionSizer
    from src.strategy.leg_config import cfg_for_leg, parse_legs

    cfg = cfg or {}
    held = {
        str(key).strip().lower(): value
        for key, value in (positions or {}).items()
        if isinstance(value, dict)
    }
    net_lots: dict[str, int] = {}
    for key, value in (positions or {}).items():
        if not isinstance(value, dict):
            continue
        volume = int(value.get("volume") or 0)
        net_lots[str(key)] = volume if str(value.get("side")) == "long" else -volume
    bars_for = bars_for or (lambda _symbol, _tf: (None, "没有接上本地缓存读取"))
    now = now or datetime.now()
    rows: list[LegRisk] = []
    notes: list[str] = []
    newest: datetime | None = None
    covered: set[str] = set()

    cache: dict[tuple[str, str], tuple[Any | None, str]] = {}

    def _bars(symbol: str, timeframe: str) -> tuple[Any | None, str]:
        """同一条腿的 K 线只读一次：分保证金、算波动、跑引擎共用。"""
        cache_key = (str(symbol).strip().lower(), str(timeframe))
        if cache_key not in cache:
            cache[cache_key] = bars_for(symbol, timeframe)
        return cache[cache_key]

    # 先建好各腿的 sizer 与周期：组合保证金分配要把所有腿放在一起算。
    items: list[dict[str, Any]] = []
    tf_of: dict[str, str] = {}
    enabled = 0
    for leg in parse_legs(cfg):
        symbol = str(leg.get("symbol") or "").strip()
        if not symbol:
            continue
        leg_cfg = cfg_for_leg(cfg, leg, symbol=symbol)
        strategy_cfg = leg_cfg.get("strategy") if isinstance(leg_cfg.get("strategy"), dict) else {}
        timeframe = str(leg.get("timeframe") or (strategy_cfg or {}).get("timeframe") or "")
        items.append(
            {
                "leg": leg,
                "symbol": symbol,
                "timeframe": timeframe,
                "engine": str(leg.get("engine") or (strategy_cfg or {}).get("engine") or ""),
                "cfg": leg_cfg,
                "sizer": PositionSizer(leg_cfg),
                "enabled": bool(leg.get("enabled", True)),
            }
        )
        tf_of.setdefault(symbol.lower(), timeframe)
        if leg.get("enabled", True):
            enabled += 1

    # 实盘只在多腿挂机时做组合分配；单腿、窗口驱动通道、真实账户未放行都跳过。
    quota_pair: tuple[dict[str, int], dict[str, float]] | None = None
    if _multi_alloc_enabled(cfg, enabled):
        quota_pair, quota_note = _leg_quota_plan(items, _bars)
        if quota_note:
            notes.append(quota_note)
    for item in items:
        sizer = item["sizer"]
        if quota_pair is not None:
            sizer.set_leg_quota(quota_pair[0], quota_pair[1])
        else:
            sizer.set_leg_quota(None)

    vol_names, vol_tf = _vol_names(cfg, items, tf_of)
    vol_cache: dict[int, dict[str, float] | None] = {}

    def _volatilities(sizer: Any) -> dict[str, float] | None:
        """开「按波动分保证金」时，和实盘一样按最近 K 线现算波动。"""
        if not getattr(sizer, "vol_margin_budget", False):
            return None
        window = int(getattr(sizer, "vol_margin_window", 20) or 20)
        if window not in vol_cache:
            vol_cache[window] = _volatility_map(vol_names, vol_tf, _bars, window)
        return vol_cache[window]

    for item in items:
        symbol = item["symbol"]
        engine = item["engine"]
        timeframe = item["timeframe"]
        sizer = item["sizer"]
        leg = item["leg"]
        key = symbol.lower()
        covered.add(key)
        current = held.get(key)

        if current and int(current.get("volume") or 0) > 0:
            rows.append(
                _held_row(
                    symbol,
                    engine,
                    timeframe,
                    current,
                    sizer,
                    positions=net_lots,
                    notes=notes,
                    extra_note=(
                        "" if item["enabled"] else "这条腿已停用，但手上还有仓，风险照算"
                    ),
                )
            )
            continue

        if not item["enabled"]:
            # 停用的腿不开新仓，跑引擎也没意义，省掉一次计算。
            rows.append(
                LegRisk(
                    symbol=symbol,
                    strategy=engine,
                    timeframe=timeframe,
                    status="未启用",
                    note="这条腿在策略腿里关着，不会开新仓",
                )
            )
            continue

        row, bar_time = _planned_row(
            symbol,
            engine,
            timeframe,
            leg,
            item["cfg"],
            sizer,
            bars_for=_bars,
            make_strategy=make_strategy,
            positions=net_lots,
            now=now,
            notes=notes,
            max_per_order=max_per_order,
            kelly_rows=kelly_rows,
            volatilities=_volatilities(sizer),
        )
        rows.append(row)
        if bar_time is not None and (newest is None or bar_time > newest):
            newest = bar_time

    # 有仓位但没有对应策略腿（旧仓/手工仓）：也算进来，别让风险凭空消失。
    for key, current in held.items():
        if key in covered or int(current.get("volume") or 0) <= 0:
            continue
        symbol = str(current.get("symbol") or key)
        sizer = PositionSizer(cfg)
        rows.append(
            _held_row(
                symbol,
                "",
                "",
                current,
                sizer,
                positions=net_lots,
                notes=notes,
                status="持仓·无腿",
                extra_note="这条持仓没有对应的策略腿，按全局风控口径估算",
            )
        )
    return rows, notes, newest


def _multi_alloc_enabled(cfg: dict[str, Any], enabled_legs: int) -> bool:
    """复刻 runner：窗口驱动通道、真实账户未放行多品种时，实盘不做组合分配。"""
    if enabled_legs < 2:
        return False
    trade = cfg.get("trade") if isinstance(cfg.get("trade"), dict) else {}
    executor = (trade or {}).get("executor")
    try:
        from src.trader.base import capabilities_for

        if capabilities_for(executor).window_driven:
            return False
    except Exception:  # noqa: BLE001 - 通道能力取不出来就按能做分配
        pass
    ctp = (trade or {}).get("ctp") if isinstance((trade or {}).get("ctp"), dict) else {}
    kind = str((ctp or {}).get("account_kind") or "").strip().lower()
    if kind in {"live", "real", "prod"}:
        raw_live = cfg.get("live")
        live: dict[str, Any] = raw_live if isinstance(raw_live, dict) else {}
        raw_multi = live.get("multi_symbol")
        multi: dict[str, Any] = raw_multi if isinstance(raw_multi, dict) else {}
        if not bool(multi.get("allow_live", False)):
            return False
    return True


def _leg_quota_plan(
    items: list[dict[str, Any]],
    bars: Callable[[str, str], tuple[Any | None, str]],
) -> tuple[tuple[dict[str, int], dict[str, float]] | None, str]:
    """复刻实盘 _sync_leg_quota：按「权益 × 仓位上限%」给每条腿分总手数上限。

    返回 ((品种→手数, 品种→每手保证金) | None, 说明)。缺价格/保证金时返回 None，
    让单腿公式各自算（实盘也是这么退回的）。
    """
    # 实盘只把「实盘启用」的腿放进组合分配；停用的腿不占预算，也不该让整张表作废。
    items = [item for item in items if item.get("enabled")]
    if len(items) < 2:
        return None, ""
    base = items[0]["sizer"]
    if getattr(base, "ignore_margin_cap", False):
        return None, ""
    key_of = getattr(base, "product_key", None)
    if not callable(key_of):
        return None, ""
    from src.domain.options import is_option

    need: dict[str, float] = {}
    missing: list[str] = []
    for item in items:
        symbol = item["symbol"]
        price = _last_close(bars(symbol, item["timeframe"])[0])
        lot = 0.0
        if price > 0:
            lot = item["sizer"].margin_for(
                symbol, price, "long" if is_option(symbol) else None
            )
        if price <= 0 or lot <= 0:
            missing.append(symbol)
            continue
        need[symbol] = float(lot)
    if missing:
        return None, f"组合保证金分配跳过：{'、'.join(missing)} 缺价格或保证金比例"
    if len(need) < 2:
        return None, ""
    try:
        pct = float(getattr(base, "margin_usage_pct", 0.0) or 0.0)
        budget = float(base.capital)
        if pct > 0:
            budget *= min(pct, 100.0) / 100.0
        from src.risk.leg_alloc import allocate

        plan = allocate(need, budget)
    except Exception as exc:  # noqa: BLE001 - 分配失败退回单腿口径
        return None, f"组合保证金分配没算出来：{exc}"
    if plan.used > plan.budget + 0.01:
        return None, f"组合保证金分配越界（占用{plan.used:.0f} > 预算{plan.budget:.0f}）"
    quota: dict[str, int] = {}
    margins: dict[str, float] = {}
    for symbol, lots in plan.lots.items():
        key = key_of(symbol)
        quota[key] = quota.get(key, 0) + int(lots)
    for symbol, value in need.items():
        key = key_of(symbol)
        margins[key] = max(margins.get(key, 0.0), float(value))
    return (quota, margins), f"组合保证金分配：{plan.summary()}"


def _vol_names(
    cfg: dict[str, Any],
    items: list[dict[str, Any]],
    tf_of: dict[str, str],
) -> tuple[list[str], dict[str, str]]:
    """参与波动预算的品种：实盘用「策略名单 + 当前合约」，这里再补上各条腿。"""
    names: list[str] = []
    strategy = cfg.get("strategy") if isinstance(cfg.get("strategy"), dict) else {}
    raw = (strategy or {}).get("symbols")
    if isinstance(raw, list):
        names.extend(str(item).strip() for item in raw if str(item).strip())
    elif isinstance(raw, str) and raw.strip():
        names.append(raw.strip())
    trade = cfg.get("trade") if isinstance(cfg.get("trade"), dict) else {}
    current = str((trade or {}).get("symbol") or "").strip()
    if current:
        names.append(current)
    names.extend(item["symbol"] for item in items)
    default_tf = next((str(item["timeframe"]) for item in items if item["timeframe"]), "")
    if not default_tf:
        default_tf = str((strategy or {}).get("timeframe") or "")
    tf_map = dict(tf_of)
    out: list[str] = []
    for name in names:
        if name and name not in out:
            out.append(name)
            tf_map.setdefault(name.lower(), default_tf)
    return out, tf_map


def _volatility_map(
    names: list[str],
    tf_of: dict[str, str],
    bars: Callable[[str, str], tuple[Any | None, str]],
    window: int,
) -> dict[str, float] | None:
    """和实盘 same：任一品种算不出波动，整张表作废（这一层不生效）。"""
    from src.risk.margin_budget import trailing_volatility

    if not names:
        return None
    found: dict[str, float] = {}
    for name in names:
        frame, _ = bars(name, tf_of.get(name.lower(), ""))
        if frame is None:
            return None
        value = trailing_volatility(frame, int(window))
        if value is None:
            return None
        found[name] = value
    return found


def _last_close(frame: Any) -> float:
    try:
        return float(frame["close"].iloc[-1])
    except Exception:  # noqa: BLE001
        return 0.0


def kelly_rows_for(cfg: dict[str, Any] | None, root: str | Path) -> list[dict[str, Any]] | None:
    """实盘同源：凯利自动模式才读账本净平仓；关着或手填返回 None。"""
    from src.risk.kelly import kelly_box

    box = kelly_box(cfg)
    if not (box.get("enabled") and box.get("auto_from_ledger", True)):
        return None
    try:
        from src.account.signal_book import load_book, matched_closes

        book = load_book(root)
    except Exception:  # noqa: BLE001 - 账本读不出来按零样本处理
        return []
    return matched_closes(book) if book is not None else []


def _risk_per_lot(result: Any, entry: float, stop: float, multiplier: float) -> float:
    """每手到止损亏多少：优先用 PositionSizer 算好的（含费用与滑点）。"""
    try:
        value = float(getattr(result, "risk_per_lot", 0.0) or 0.0)
    except (TypeError, ValueError):
        value = 0.0
    if value > 0:
        return value
    if entry > 0 and stop > 0 and multiplier > 0:
        return abs(entry - stop) * multiplier
    return 0.0


def _held_row(
    symbol: str,
    engine: str,
    timeframe: str,
    current: dict[str, Any],
    sizer: Any,
    *,
    positions: dict[str, int] | None,
    notes: list[str],
    status: str = "持仓",
    extra_note: str = "",
) -> LegRisk:
    """已持仓的腿：入场价与止损取实际值，手数取当前持仓。"""
    volume = int(current.get("volume") or 0)
    entry = float(current.get("entry_price") or 0.0)
    stop = float(current.get("stop_price") or 0.0)
    side = str(current.get("side") or "")
    side_key = side.strip().lower()
    invalid_stop = (
        entry > 0
        and stop > 0
        and (
            (side_key in ("long", "buy", "多", "做多") and stop >= entry)
            or (side_key in ("short", "sell", "空", "做空") and stop <= entry)
        )
    )
    if invalid_stop:
        note = (
            "止损价在错误一侧（多头止损应低于入场价 / 空头止损应高于入场价），"
            "可能是账本没同步到最新止损或其他合约误写；按这个止损算出的风险不成立，请先核对或补止损"
        )
        notes.append(f"{symbol} 持仓止损方向异常（入场 {entry:g}，止损 {stop:g}），风险金额没有计入合计")
        return LegRisk(
            symbol=symbol,
            strategy=engine,
            timeframe=timeframe,
            status=status,
            side=side,
            volume=volume,
            entry=entry,
            stop=stop,
            stop_distance=abs(entry - stop) if entry > 0 and stop > 0 else 0.0,
            risk_per_lot=0.0,
            risk_cash=0.0,
            note=note,
        )
    multiplier = sizer.multiplier_for(symbol)
    result = sizer.calc_open(
        symbol,
        entry,
        stop,
        current_abs_position=volume,
        positions=positions,
        side=side or None,
    )
    per_lot = _risk_per_lot(result, entry, stop, multiplier)
    distance = abs(entry - stop) if entry > 0 and stop > 0 else 0.0
    cash = per_lot * volume if per_lot > 0 else 0.0
    note = extra_note
    if stop <= 0:
        note = "持仓没有止损价，算不出最多亏多少；请先补止损"
        notes.append(f"{symbol} 持仓缺止损价，风险金额没算进去")
    elif entry <= 0:
        note = "持仓没有入场均价，算不出止损距离"
        notes.append(f"{symbol} 持仓缺入场价，风险金额没算进去")
    return LegRisk(
        symbol=symbol,
        strategy=engine,
        timeframe=timeframe,
        status=status,
        side=side,
        volume=volume,
        entry=entry,
        stop=stop,
        stop_distance=distance,
        risk_per_lot=per_lot,
        risk_cash=cash,
        note=note or str(getattr(result, "reason", "") or ""),
    )


def _planned_row(
    symbol: str,
    engine: str,
    timeframe: str,
    leg: dict[str, Any],
    leg_cfg: dict[str, Any],
    sizer: Any,
    *,
    bars_for: Callable[[str, str], tuple[Any | None, str]],
    make_strategy: Callable[[dict[str, Any]], Any] | None,
    positions: dict[str, int] | None,
    now: datetime,
    notes: list[str],
    max_per_order: int | None = None,
    kelly_rows: list[dict[str, Any]] | None = None,
    volatilities: dict[str, float] | None = None,
) -> tuple[LegRisk, datetime | None]:
    """空仓的腿：跑一次真实引擎，取这一笔的入场/止损，再按仓位公式算手数。"""
    from src.strategy.factory import create_strategy

    multiplier = sizer.multiplier_for(symbol)
    bars, bar_note = bars_for(symbol, timeframe)
    if bars is None:
        notes.append(bar_note)
        return (
            LegRisk(
                symbol=symbol,
                strategy=engine,
                timeframe=timeframe,
                status="无K线",
                note=bar_note,
            ),
            None,
        )
    bar_time = _last_bar_time(bars)
    trail_tf = str(leg.get("trail_timeframe") or "")
    trail_bars = None
    if trail_tf and trail_tf != timeframe:
        trail_bars, _ = bars_for(symbol, trail_tf)
    maker = make_strategy or create_strategy
    try:
        strategy = maker(leg_cfg)
        decision = _evaluate(strategy, symbol, bars, now, trail_bars)
    except Exception as exc:  # noqa: BLE001 - 引擎报错只影响这一行
        note = f"引擎评估失败：{exc}"
        notes.append(f"{symbol} {note}")
        return (
            LegRisk(
                symbol=symbol,
                strategy=engine,
                timeframe=timeframe,
                status="引擎失败",
                note=note,
            ),
            bar_time,
        )

    action = _action_text(getattr(decision, "action", ""))
    reason = str(getattr(decision, "reason", "") or "")
    stop = float(getattr(decision, "stop_price", 0.0) or 0.0)
    if action not in _OPEN_ACTIONS:
        return (
            LegRisk(
                symbol=symbol,
                strategy=engine,
                timeframe=timeframe,
                status="无信号",
                note=reason or "当前没有开仓信号",
            ),
            bar_time,
        )
    entry = float(getattr(decision, "entry_price", 0.0) or 0.0)
    if entry <= 0:
        try:
            entry = float(bars["close"].iloc[-1])
        except Exception:  # noqa: BLE001
            entry = 0.0
    side = "long" if action == "buy_open" else "short"
    result = sizer.calc_open(
        symbol,
        entry,
        stop if stop > 0 else None,
        current_abs_position=0,
        positions=positions,
        max_per_order=max_per_order,
        kelly_rows=kelly_rows,
        side=side,
        volatilities=volatilities,
    )
    volume = int(getattr(result, "volume", 0) or 0)
    per_lot = _risk_per_lot(result, entry, stop, multiplier)
    cash = per_lot * volume if volume > 0 else 0.0
    if volume <= 0:
        status = "被拦"
        note = str(getattr(result, "reason", "") or reason)
        notes.append(f"{symbol} 有开仓信号但开不出来：{note}")
    else:
        status = "计划开仓"
        note = f"手数：{getattr(result, 'reason', '') or '按仓位公式'}"
    return (
        LegRisk(
            symbol=symbol,
            strategy=engine,
            timeframe=timeframe,
            status=status,
            side=side,
            volume=volume,
            entry=entry,
            stop=stop,
            stop_distance=abs(entry - stop) if entry > 0 and stop > 0 else 0.0,
            risk_per_lot=per_lot,
            risk_cash=cash,
            note=note,
        ),
        bar_time,
    )


def _action_text(action: Any) -> str:
    """策略动作统一成字符串（兼容枚举和已转字符串两种）。"""
    value = getattr(action, "value", action)
    return str(value or "").strip().lower()


def _last_bar_time(bars: Any) -> datetime | None:
    try:
        stamp = bars.index[-1]
    except Exception:  # noqa: BLE001
        return None
    try:
        return stamp.to_pydatetime()
    except AttributeError:
        return stamp if isinstance(stamp, datetime) else None


def _evaluate(
    strategy: Any,
    symbol: str,
    bars: Any,
    now: datetime,
    trail_bars: Any,
) -> Any:
    """调引擎：优先走 dispatch_evaluate（自动过滤参数），老策略退回 evaluate。"""
    dispatch = getattr(strategy, "dispatch_evaluate", None)
    if callable(dispatch):
        kwargs: dict[str, Any] = {"now": now}
        if trail_bars is not None:
            kwargs["trail_bars"] = trail_bars
        return dispatch(symbol, bars, **kwargs)
    try:
        return strategy.evaluate(symbol, bars, now=now, trail_bars=trail_bars)
    except TypeError:
        return strategy.evaluate(symbol, bars, now=now)


def enabled_legs(cfg: dict[str, Any] | None) -> list[dict[str, Any]]:
    """实盘启用的策略腿；和 runner 一样，enabled 缺省算开。"""
    from src.strategy.leg_config import parse_legs

    legs = []
    for leg in parse_legs(cfg):
        flag = leg.get("enabled", True)
        if flag is None or bool(flag):
            legs.append(leg)
    return legs
