"""智能风控方案：按当前权益 + 启用策略腿自动算出可执行的风控参数，并评估生存/增长。

借鉴的成熟模型（只借思路，口径都落成这里能算的实数）：
- 分数凯利（Kelly 1956 / Thorp）：全凯利 f* = p − q/b，只取 1/4 并封顶，防过度下注。
- 破产/回撤概率（Ralph Vince）：用固定分数下注的蒙特卡洛路径，直接算
  「最大回撤 ≥ 目标」和「最大回撤 ≥ 50%」的概率，概率不达标就降每笔风险。
- 风险平价 / 逆波动（Qian；Maillard 等）与有效品种数（López de Prado）：
  多腿时用本地日收益算风险权重与相关性，提示集中度。
- 波动率目标（Moskowitz 等）：用 ATR×止损倍数估每手风险，再换算成占权益百分比。
- 回撤控制 / 动态降仓（CPPI 思路）：落到已有的 dynamic.dd_half_pct / dd_pause_pct。
- 熔断器与尾部风险：日亏上限、连亏冷却、组合热度总闸（enforce）、全腿同时止损压力测试。

原则：算不出来的腿不编数字，标出来；所有估算都写明来源；不自动写盘，只产出补丁。
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd

from src.risk.kelly import full_kelly_f, summarize_closed_rows
from src.risk.symbol_risk import product_key

# 蒙特卡洛默认规模：2000 条路径 × 250 笔交易。固定种子保证同一输入结果可复现。
DEFAULT_PATHS = 2000
DEFAULT_HORIZON = 250
DEFAULT_SEED = 42

# 没有样本时的占位假设（明确标 assumed，不冒充真实统计）。
FALLBACK_WIN_RATE = 0.40
FALLBACK_PAYOFF = 1.80

# 每手止损距离拿不到策略参数时按 2.5×ATR 估，和 ema_swing 默认值一致。
DEFAULT_STOP_ATR_MULT = 2.5
ATR_PERIOD = 14


@dataclass(frozen=True)
class SmartProfile:
    """一档风控画像：回撤目标、单笔/热度上限、执行节奏。"""

    key: str
    label: str
    target_dd_pct: float
    soft_risk_pct: float
    hard_risk_pct: float
    heat_pct: float
    daily_loss_pct: float
    margin_usage_pct: float
    max_order_volume: int
    min_order_interval_sec: int
    max_orders_per_day: int
    cool_down_losses: int
    cool_down_sec: int
    atr_half_mult: float
    max_dd_prob: float = 0.05
    ruin_dd_pct: float = 50.0
    max_ruin_prob: float = 0.005
    kelly_fraction: float = 0.25
    target_vol_pct: float = 30.0
    var_95_pct: float = 8.0
    cvar_95_pct: float = 12.0
    note: str = ""

    @property
    def dd_half_pct(self) -> float:
        """回撤到目标的 1/3 就减半开仓（动态降仓）。"""
        return float(max(2, round(self.target_dd_pct / 3.0)))

    @property
    def dd_pause_pct(self) -> float:
        """回撤到目标的 60% 就暂停开新仓。"""
        return float(max(self.dd_half_pct + 1, round(self.target_dd_pct * 0.6)))


PROFILES: dict[str, SmartProfile] = {
    "conservative": SmartProfile(
        key="conservative",
        label="保守",
        target_dd_pct=15.0,
        soft_risk_pct=0.5,
        hard_risk_pct=2.0,
        heat_pct=3.0,
        daily_loss_pct=1.0,
        margin_usage_pct=40.0,
        max_order_volume=1,
        min_order_interval_sec=120,
        max_orders_per_day=4,
        cool_down_losses=3,
        cool_down_sec=1800,
        atr_half_mult=1.6,
        target_vol_pct=25.0,
        var_95_pct=6.0,
        cvar_95_pct=9.0,
        note="回撤目标15%，单笔风险最多0.5%，宁少赚也要先活下来",
    ),
    "balanced": SmartProfile(
        key="balanced",
        label="平衡",
        target_dd_pct=25.0,
        soft_risk_pct=1.0,
        hard_risk_pct=3.0,
        heat_pct=6.0,
        daily_loss_pct=2.0,
        margin_usage_pct=60.0,
        max_order_volume=2,
        min_order_interval_sec=90,
        max_orders_per_day=6,
        cool_down_losses=3,
        cool_down_sec=1200,
        atr_half_mult=1.8,
        target_vol_pct=30.0,
        var_95_pct=8.0,
        cvar_95_pct=12.0,
        note="回撤目标25%，单笔风险最多1.0%，在生存和增长之间取平衡",
    ),
    "aggressive": SmartProfile(
        key="aggressive",
        label="进取",
        target_dd_pct=35.0,
        soft_risk_pct=1.5,
        hard_risk_pct=5.0,
        heat_pct=10.0,
        daily_loss_pct=3.0,
        margin_usage_pct=75.0,
        max_order_volume=3,
        min_order_interval_sec=60,
        max_orders_per_day=10,
        cool_down_losses=2,
        cool_down_sec=600,
        atr_half_mult=2.0,
        target_vol_pct=35.0,
        var_95_pct=10.0,
        cvar_95_pct=15.0,
        note="回撤目标35%，单笔风险最多1.5%，用更高波动换增长，仍以不爆仓为底线",
    ),
}

PROFILE_ORDER = ("conservative", "balanced", "aggressive")


def get_profile(key: str | None) -> SmartProfile:
    """按 key 取画像；认不出时退回平衡档。"""
    text = str(key or "").strip().lower()
    return PROFILES.get(text, PROFILES["balanced"])


def list_profiles() -> list[SmartProfile]:
    return [PROFILES[key] for key in PROFILE_ORDER]


# ---------- 数据结构 ----------


@dataclass(frozen=True)
class LegInput:
    """一条启用腿的现状与 1 手风险估算。"""

    symbol: str
    engine: str = ""
    timeframe: str = ""
    price: float = 0.0
    stop_distance: float = 0.0
    risk_per_lot: float = 0.0
    margin_per_lot: float = 0.0
    risk_pct_1lot: float = 0.0
    margin_pct_1lot: float = 0.0
    ann_vol: float = 0.0
    bars: int = 0
    weight: float = 0.0
    note: str = ""


@dataclass(frozen=True)
class TradeStats:
    """用于模拟的胜率/盈亏比。source 说明数据来源。"""

    win_rate: float
    payoff: float
    sample_count: int
    source: str
    assumed: bool = False


@dataclass(frozen=True)
class SurvivalReport:
    """固定分数下注的蒙特卡洛生存/增长评估。"""

    risk_pct: float
    target_dd_pct: float
    max_dd_prob: float
    ruin_prob: float
    median_growth: float
    p05_growth: float
    expected_log_growth: float
    kelly_full_pct: float
    kelly_fraction_pct: float
    feasible: bool
    n_paths: int = DEFAULT_PATHS
    n_trades: int = DEFAULT_HORIZON


@dataclass
class SmartRiskPlan:
    """一次智能风控的完整结果，供界面展示和写入配置。"""

    profile_key: str
    profile_label: str
    equity: float
    equity_source: str
    risk_patch: dict[str, Any]
    legs: list[LegInput]
    stats: TradeStats
    survival: SurvivalReport
    weights: dict[str, float]
    correlation_note: str
    stress: dict[str, Any]
    warnings: list[str]
    rationale: list[str]
    profile: SmartProfile
    max_order_volume: int
    generated_at: str


# ---------- 蒙特卡洛 ----------


def simulate_risk_paths(
    win_rate: float,
    payoff: float,
    risk_frac: float,
    *,
    n_paths: int = DEFAULT_PATHS,
    n_trades: int = DEFAULT_HORIZON,
    seed: int = DEFAULT_SEED,
) -> tuple[np.ndarray, np.ndarray]:
    """固定分数下注蒙特卡洛：返回 (每条路径最大回撤, 期末权益倍数)。

    每笔盈利 +盈亏比×risk_frac，亏损 −risk_frac（都按当前权益的比例）。
    同一 seed 同一输入结果可复现。
    """
    p = min(1.0, max(0.0, float(win_rate or 0.0)))
    b = max(0.0, float(payoff or 0.0))
    r = min(0.95, max(0.0, float(risk_frac or 0.0)))
    paths = max(1, int(n_paths))
    trades = max(1, int(n_trades))
    if r <= 0.0:
        return np.zeros(paths, dtype=float), np.ones(paths, dtype=float)
    rng = np.random.default_rng(int(seed))
    wins = rng.random((paths, trades)) < p
    win_step = 1.0 + b * r
    loss_step = max(1e-6, 1.0 - r)
    steps = np.where(wins, win_step, loss_step)
    equity = np.cumprod(steps, axis=1)
    padded = np.concatenate([np.ones((paths, 1), dtype=float), equity], axis=1)
    peak = np.maximum.accumulate(padded, axis=1)[:, 1:]
    drawdown = 1.0 - equity / np.maximum(peak, 1e-12)
    return drawdown.max(axis=1), equity[:, -1]


def evaluate_survival(
    win_rate: float,
    payoff: float,
    risk_pct: float,
    profile: SmartProfile,
    *,
    n_paths: int = DEFAULT_PATHS,
    n_trades: int = DEFAULT_HORIZON,
    seed: int = DEFAULT_SEED,
) -> SurvivalReport:
    """在给定每笔风险%下评估目标回撤/破产概率与增长。"""
    max_dd, final = simulate_risk_paths(
        win_rate,
        payoff,
        risk_pct / 100.0,
        n_paths=n_paths,
        n_trades=n_trades,
        seed=seed,
    )
    p_target = float(np.mean(max_dd >= profile.target_dd_pct / 100.0))
    p_ruin = float(np.mean(max_dd >= profile.ruin_dd_pct / 100.0))
    median_growth = float(np.median(final))
    p05_growth = float(np.quantile(final, 0.05))
    expected_log = float(np.mean(np.log(np.maximum(final, 1e-12))))
    f_full = full_kelly_f(win_rate, payoff)
    kelly_full_pct = f_full * 100.0
    kelly_fraction_pct = min(profile.hard_risk_pct, kelly_full_pct * profile.kelly_fraction)
    feasible = bool(
        p_target <= profile.max_dd_prob + 1e-12 and p_ruin <= profile.max_ruin_prob + 1e-12
    )
    return SurvivalReport(
        risk_pct=round(float(risk_pct), 3),
        target_dd_pct=profile.target_dd_pct,
        max_dd_prob=p_target,
        ruin_prob=p_ruin,
        median_growth=median_growth,
        p05_growth=p05_growth,
        expected_log_growth=expected_log,
        kelly_full_pct=kelly_full_pct,
        kelly_fraction_pct=kelly_fraction_pct,
        feasible=feasible,
        n_paths=max(1, int(n_paths)),
        n_trades=max(1, int(n_trades)),
    )


def choose_survival_risk_pct(
    profile: SmartProfile,
    win_rate: float,
    payoff: float,
    *,
    max_pct: float | None = None,
    n_paths: int = DEFAULT_PATHS,
    n_trades: int = DEFAULT_HORIZON,
    seed: int = DEFAULT_SEED,
) -> SurvivalReport:
    """在 [0.05%, 上限] 里选满足生存约束且对数增长最高的每笔风险%。

    上限默认取该档软上限；若没有可行点（概率全超），返回最小档并标 feasible=False。
    """
    ceiling = profile.soft_risk_pct if max_pct is None else float(max_pct)
    ceiling = max(0.05, min(ceiling, profile.hard_risk_pct))
    steps = max(0, int(math.floor((ceiling - 0.05) / 0.05 + 1e-9)))
    grid = [round(0.05 + 0.05 * index, 2) for index in range(steps + 1)]
    if grid[-1] < ceiling - 1e-9:
        grid.append(round(ceiling, 2))
    best: SurvivalReport | None = None
    for risk in grid:
        report = evaluate_survival(
            win_rate,
            payoff,
            risk,
            profile,
            n_paths=n_paths,
            n_trades=n_trades,
            seed=seed,
        )
        if report.feasible and (
            best is None or report.expected_log_growth > best.expected_log_growth + 1e-12
        ):
            best = report
    if best is not None:
        return best
    return evaluate_survival(
        win_rate,
        payoff,
        grid[0],
        profile,
        n_paths=n_paths,
        n_trades=n_trades,
        seed=seed,
    )


# ---------- 本地数据采集 ----------


def _stop_atr_mult(leg_cfg: dict[str, Any], engine: str) -> float:
    """从腿配置读止损 ATR 倍数；找不到用默认 2.5。"""
    raw_strategy = leg_cfg.get("strategy")
    strategy: dict[str, Any] = raw_strategy if isinstance(raw_strategy, dict) else {}
    boxes: list[dict[str, Any]] = []
    if engine:
        engine_box = strategy.get(engine)
        if isinstance(engine_box, dict):
            boxes.append(engine_box)
    boxes.append(strategy)
    for box in boxes:
        for key in ("stop_atr_mult", "atr_stop_mult", "atr_mult", "stop_atr"):
            raw = box.get(key)
            if raw is None:
                continue
            try:
                value = float(raw)
            except (TypeError, ValueError):
                continue
            if value > 0:
                return value
    return DEFAULT_STOP_ATR_MULT


def _atr_stop_distance(bars: Any, multiplier: float) -> float:
    """用 ATR(14) × 止损倍数估一手止损距离（价格点）。"""
    try:
        if bars is None or len(bars) < ATR_PERIOD + 2:
            return 0.0
        if not {"high", "low", "close"}.issubset(set(bars.columns)):
            return 0.0
        from src.strategy.indicators import average_true_range

        atr = average_true_range(
            bars["high"], bars["low"], bars["close"], period=ATR_PERIOD
        )
        valid = atr.dropna()
        if valid.empty:
            return 0.0
        value = float(valid.iloc[-1])
        return value * float(multiplier) if value > 0 else 0.0
    except Exception:  # noqa: BLE001 - 指标算不出来就按未知处理
        return 0.0


def _risk_per_lot(
    cfg: dict[str, Any],
    leg_cfg: dict[str, Any],
    symbol: str,
    stop_distance: float,
    multiplier: float,
) -> float:
    """每手到止损亏多少：止损距离×乘数 + 开平手续费 + 双边滑点。"""
    if stop_distance <= 0 or multiplier <= 0:
        return 0.0
    base = stop_distance * multiplier
    try:
        from src.backtest.fill import FillModel
        from src.risk.commission import close_commission_per_lot, open_commission_per_lot

        fee_contracts = (cfg.get("risk") or {}).get("contracts") or {}
        open_fee = open_commission_per_lot(fee_contracts, symbol)
        close_fee = close_commission_per_lot(fee_contracts, symbol, close_today=True)
        fill = FillModel.from_cfg(leg_cfg, symbol)
        slippage = 2 * fill.slippage_ticks * fill.price_tick * multiplier
        return float(base + open_fee + close_fee + slippage)
    except Exception:  # noqa: BLE001 - 缺费用表时退回纯价格风险，不夸大
        return float(base)


def daily_returns_from_bars(frame: Any, *, max_days: int = 250) -> pd.Series:
    """本地 K 线 → 日收益率序列（按日最后一根收盘算）。"""
    try:
        if frame is None or len(frame) < 2 or "close" not in frame.columns:
            return pd.Series(dtype=float)
        close = pd.to_numeric(frame["close"], errors="coerce").dropna()
        if close.empty:
            return pd.Series(dtype=float)
        if isinstance(close.index, pd.DatetimeIndex):
            daily = close.resample("1D").last().dropna()
        else:
            daily = close
        if len(daily) < 3:
            return pd.Series(dtype=float)
        returns = daily.pct_change().dropna()
        return returns.tail(max(1, int(max_days))).astype(float)
    except Exception:  # noqa: BLE001 - 数据格式不对就按无收益序列
        return pd.Series(dtype=float)


def collect_legs(
    cfg: dict[str, Any],
    root: str | Path | None = None,
    *,
    equity: float = 0.0,
    bars_for: Callable[[str, str], tuple[Any | None, str]] | None = None,
) -> tuple[list[LegInput], dict[str, pd.Series], list[str]]:
    """逐条启用腿算 1 手风险、保证金、波动；返回 (腿, 日收益, 提示)。"""
    from src.risk.risk_cash import load_cached_bars
    from src.risk.sizing import PositionSizer
    from src.strategy.leg_config import cfg_for_leg, parse_legs

    loader = bars_for
    if loader is None:
        if root is None:
            loader = lambda _symbol, _tf: (None, "没有提供本地 K 线目录")  # noqa: E731
        else:
            loader = lambda symbol, tf: load_cached_bars(root, symbol, tf)  # noqa: E731

    legs: list[LegInput] = []
    returns: dict[str, pd.Series] = {}
    notes: list[str] = []
    for leg in parse_legs(cfg):
        if not leg.get("enabled", True):
            continue
        symbol = str(leg.get("symbol") or "").strip()
        if not symbol:
            continue
        engine = str(leg.get("engine") or "")
        timeframe = str(leg.get("timeframe") or "")
        leg_cfg = cfg_for_leg(cfg, leg, symbol=symbol)
        sizer = PositionSizer(leg_cfg)
        frame, bar_note = loader(symbol, timeframe)
        note_parts: list[str] = []
        price = 0.0
        stop_distance = 0.0
        risk_per_lot = 0.0
        margin_per_lot = 0.0
        ann_vol = 0.0
        bar_count = 0
        if frame is None:
            note_parts.append(bar_note or "缺本地K线，无法估算每手风险")
        else:
            bar_count = int(len(frame))
            try:
                price = float(pd.to_numeric(frame["close"], errors="coerce").dropna().iloc[-1])
            except Exception:  # noqa: BLE001
                price = 0.0
            series = daily_returns_from_bars(frame)
            if len(series) >= 10:
                returns[symbol] = series
                ann_vol = float(series.std() * math.sqrt(250.0))
            stop_distance = _atr_stop_distance(frame, _stop_atr_mult(leg_cfg, engine))
            multiplier = sizer.multiplier_for(symbol)
            risk_per_lot = _risk_per_lot(cfg, leg_cfg, symbol, stop_distance, multiplier)
            if risk_per_lot <= 0:
                note_parts.append("本地K线不足，算不出ATR止损距离")
            try:
                margin_per_lot = float(sizer.margin_for(symbol, price, None) or 0.0)
            except Exception:  # noqa: BLE001
                margin_per_lot = 0.0
            if margin_per_lot <= 0:
                note_parts.append("缺保证金比例/价格，算不出1手保证金")
        risk_pct_1lot = (risk_per_lot / equity * 100.0) if equity > 0 and risk_per_lot > 0 else 0.0
        margin_pct_1lot = (
            (margin_per_lot / equity * 100.0) if equity > 0 and margin_per_lot > 0 else 0.0
        )
        legs.append(
            LegInput(
                symbol=symbol,
                engine=engine,
                timeframe=timeframe,
                price=price,
                stop_distance=stop_distance,
                risk_per_lot=risk_per_lot,
                margin_per_lot=margin_per_lot,
                risk_pct_1lot=risk_pct_1lot,
                margin_pct_1lot=margin_pct_1lot,
                ann_vol=ann_vol,
                bars=bar_count,
                note="；".join(part for part in note_parts if part),
            )
        )
    if not legs:
        notes.append("配置里没有启用的策略腿；只按权益和交易统计给通用参数")
    return legs, returns, notes


# ---------- 交易统计（胜率/盈亏比） ----------


def stats_from_rows(
    rows: list[dict[str, Any]] | None,
    source: str,
    *,
    window: int = 200,
) -> TradeStats | None:
    """从平仓/成交行聚合胜率与盈亏比；无有效样本返回 None。"""
    if not rows:
        return None
    stats = summarize_closed_rows(rows, "", window=max(1, int(window)))
    count = int(stats.get("sample_count", 0) or 0)
    if count <= 0:
        return None
    return TradeStats(
        win_rate=float(stats.get("win_rate", 0.0) or 0.0),
        payoff=float(stats.get("payoff", 0.0) or 0.0),
        sample_count=count,
        source=source,
    )


def stats_from_backtest_payload(
    payload: dict[str, Any] | None,
    *,
    source: str = "最近回测（data/backtest_last.json）",
) -> TradeStats | None:
    """从回测结果 JSON 的 trades 聚合；没有明细返回 None（不拿盈利因子冒充盈亏比）。"""
    if not isinstance(payload, dict):
        return None
    trades = payload.get("trades")
    if not isinstance(trades, list) or not trades:
        return None
    return stats_from_rows(trades, source, window=len(trades))


def stats_from_ledger(root: str | Path, *, window: int = 50) -> TradeStats | None:
    """从账本净平仓聚合。"""
    try:
        from src.account.signal_book import load_book, matched_closes

        book = load_book(root)
        rows = matched_closes(book) if book is not None else []
    except Exception:  # noqa: BLE001 - 账本读不出来就当没有样本
        return None
    return stats_from_rows(rows, "账本净平仓", window=window)


def stats_from_config(cfg: dict[str, Any] | None) -> TradeStats | None:
    """配置里手工填的凯利胜率/盈亏比（只在有值时用）。"""
    from src.risk.kelly import kelly_box, read_manual_factors

    rate, payoff = read_manual_factors(kelly_box(cfg))
    if rate is None or payoff is None or rate <= 0 or payoff <= 0:
        return None
    return TradeStats(
        win_rate=float(rate),
        payoff=float(payoff),
        sample_count=0,
        source="凯利手工参数",
    )


def resolve_trade_stats(
    cfg: dict[str, Any] | None,
    root: str | Path | None,
    *,
    backtest_payload: dict[str, Any] | None = None,
    closed_rows: list[dict[str, Any]] | None = None,
) -> TradeStats:
    """按可靠性挑交易统计：显式回测/账本 > 最近回测/账本较大样本 > 手工参数 > 假设。"""
    if backtest_payload is not None:
        stats = stats_from_backtest_payload(backtest_payload, source="本次回测校准")
        if stats is not None:
            return stats
    if closed_rows is not None:
        stats = stats_from_rows(closed_rows, "账本净平仓", window=max(50, len(closed_rows)))
        if stats is not None:
            return stats
    candidates: list[TradeStats] = []
    if root is not None:
        last_path = Path(root) / "data" / "backtest_last.json"
        if last_path.is_file():
            try:
                import json

                payload = json.loads(last_path.read_text(encoding="utf-8"))
                found = stats_from_backtest_payload(payload)
                if found is not None:
                    candidates.append(found)
            except Exception:  # noqa: BLE001 - 文件坏了就跳过
                pass
        ledger = stats_from_ledger(root)
        if ledger is not None:
            candidates.append(ledger)
    manual = stats_from_config(cfg)
    if manual is not None:
        candidates.append(manual)
    if candidates:
        # 样本多的优先；一样多时回测排前面（candidates 顺序）。
        return max(candidates, key=lambda item: item.sample_count)
    return TradeStats(
        win_rate=FALLBACK_WIN_RATE,
        payoff=FALLBACK_PAYOFF,
        sample_count=0,
        source=f"无样本，按假设胜率{FALLBACK_WIN_RATE:.0%}/盈亏比{FALLBACK_PAYOFF:g}估算",
        assumed=True,
    )


# ---------- 相关性 / 风险平价 ----------


def risk_weights(
    returns: dict[str, pd.Series],
) -> tuple[dict[str, float], str, list[str]]:
    """多腿日收益 → 风险平价权重与相关性说明；单腿/样本不足返回等权。"""
    notes: list[str] = []
    valid = {name: series for name, series in returns.items() if len(series) >= 10}
    if len(valid) < 2:
        weights = {name: 1.0 / max(1, len(returns)) for name in returns}
        return weights, "单腿或日收益样本不足，不做风险平价分配", notes
    try:
        from src.risk.correlation import calc_correlation_matrix, effective_n
        from src.risk.risk_parity import inverse_volatility_weights

        # 用逆波动而不是 ERC：两条腿相关性为负时 ERC 迭代会出现极端权重（如 9.6%/90.4%），
        # 逆波动只依赖各腿自身 σ，结果稳定且只降高波动腿。
        weights = inverse_volatility_weights(valid)
        corr = calc_correlation_matrix(valid)
        eff_n = effective_n(corr)
        max_corr = 0.0
        names = list(corr.columns)
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                value = corr.iloc[i, j]
                if pd.notna(value):
                    max_corr = max(max_corr, float(value))
        note = f"逆波动/风险平价（有效品种数 {eff_n:.2f}，最高相关 {max_corr:.2f}）"
        if eff_n < max(1.2, len(valid) * 0.6):
            notes.append(
                f"启用腿相关性偏高（有效品种数 {eff_n:.2f} / {len(valid)}），"
                "同时开仓的分散效果有限，别把总风险按腿数线性放大"
            )
        return weights, note, notes
    except Exception as exc:  # noqa: BLE001 - 权重算不出来退回等权
        weights = {name: 1.0 / len(valid) for name in valid}
        return weights, f"风险平价算不出来，退回等权：{exc}", notes


# ---------- 方案生成 ----------


def _round_money(value: float) -> float:
    return float(round(float(value), 2))


def build_plan(
    cfg: dict[str, Any] | None,
    root: str | Path | None = None,
    *,
    profile_key: str = "balanced",
    use_ledger: bool = True,
    bars_for: Callable[[str, str], tuple[Any | None, str]] | None = None,
    backtest_payload: dict[str, Any] | None = None,
    closed_rows: list[dict[str, Any]] | None = None,
    max_order_volume: int | None = None,
    n_paths: int = DEFAULT_PATHS,
    n_trades: int = DEFAULT_HORIZON,
    seed: int = DEFAULT_SEED,
    now: datetime | None = None,
) -> SmartRiskPlan:
    """按权益 + 启用腿 + 交易统计，算出完整智能风控方案。"""
    from src.risk import risk_cash

    cfg = cfg if isinstance(cfg, dict) else {}
    prof = get_profile(profile_key)
    warnings: list[str] = []
    rationale: list[str] = []

    raw_risk = cfg.get("risk")
    risk: dict[str, Any] = raw_risk if isinstance(raw_risk, dict) else {}
    try:
        cfg_equity = float((risk or {}).get("capital") or 0.0)
    except (TypeError, ValueError):
        cfg_equity = 0.0
    ledger = risk_cash.ledger_equity(root, cfg) if (use_ledger and root is not None) else 0.0
    if ledger > 0:
        equity = float(ledger)
        equity_source = "账本/柜台权益"
        if cfg_equity > 0 and abs(ledger - cfg_equity) > max(1.0, cfg_equity * 0.005):
            warnings.append(
                f"账本/柜台权益 {ledger:,.0f} 元与配置权益 {cfg_equity:,.0f} 元不一致；"
                "方案按账本权益算，保存时配置权益仍以风控页为准"
            )
    else:
        equity = cfg_equity
        equity_source = "配置 risk.capital"
    if equity <= 0:
        raise ValueError("账户权益为 0，无法计算智能风控方案")

    legs, returns, collect_notes = collect_legs(
        cfg, root, equity=equity, bars_for=bars_for
    )
    warnings.extend(collect_notes)

    stats = resolve_trade_stats(
        cfg,
        root,
        backtest_payload=backtest_payload,
        closed_rows=closed_rows,
    )
    if stats.assumed:
        warnings.append(
            f"{stats.source}；这只是占位，请先跑一次回测校准或积累账本样本"
        )
    if stats.payoff <= 0:
        warnings.append("盈亏比 ≤ 0（样本里没有盈利笔），凯利和增长评估都不成立")
    if full_kelly_f(stats.win_rate, stats.payoff) <= 1e-12:
        warnings.append(
            f"按当前胜率 {stats.win_rate:.1%}、盈亏比 {stats.payoff:.2f} 算没有正期望"
            "（全凯利 f* = 0），任何仓位长期都是负增长；先验证/改进策略，别靠加仓硬扛"
        )

    weights, correlation_note, weight_notes = risk_weights(returns)
    warnings.extend(weight_notes)
    legs = [
        LegInput(
            symbol=leg.symbol,
            engine=leg.engine,
            timeframe=leg.timeframe,
            price=leg.price,
            stop_distance=leg.stop_distance,
            risk_per_lot=leg.risk_per_lot,
            margin_per_lot=leg.margin_per_lot,
            risk_pct_1lot=leg.risk_pct_1lot,
            margin_pct_1lot=leg.margin_pct_1lot,
            ann_vol=leg.ann_vol,
            bars=leg.bars,
            weight=float(weights.get(leg.symbol, 0.0)),
            note=leg.note,
        )
        for leg in legs
    ]

    # 1) 先按生存约束选每笔风险%（不超过该档软上限）。
    survival = choose_survival_risk_pct(
        prof,
        stats.win_rate,
        stats.payoff,
        n_paths=n_paths,
        n_trades=n_trades,
        seed=seed,
    )
    r_final = survival.risk_pct
    if not survival.feasible:
        warnings.append(
            f"在 {survival.risk_pct:g}% 每笔风险下，目标回撤 {prof.target_dd_pct:g}% 的概率"
            f" {survival.max_dd_prob:.1%} 仍高于 {prof.max_dd_prob:.0%}，样本期望可能不健康"
        )

    known = [leg for leg in legs if leg.risk_per_lot > 0]
    unknown = [leg for leg in legs if leg.risk_per_lot <= 0]
    if unknown:
        names = "、".join(leg.symbol for leg in unknown)
        warnings.append(f"{names} 算不出 1 手止损风险（缺本地K线或保证金），未计入合计和热度")
    max_1lot_pct = max((leg.risk_pct_1lot for leg in known), default=0.0)
    max_leg = max(known, key=lambda leg: leg.risk_pct_1lot) if known else None

    # 2) 至少 1 手可开：风险% 不够 1 手就提到 1 手所需，但不超过硬上限。
    if max_leg is not None and max_1lot_pct > r_final + 1e-9:
        target = min(max_1lot_pct, prof.hard_risk_pct)
        target = math.ceil(target * 100.0 - 1e-9) / 100.0
        if target > r_final:
            previous = r_final
            survival = evaluate_survival(
                stats.win_rate,
                stats.payoff,
                target,
                prof,
                n_paths=n_paths,
                n_trades=n_trades,
                seed=seed,
            )
            r_final = target
            rationale.append(
                f"为让 {max_leg.symbol} 至少能开 1 手（每手止损风险 "
                f"{max_leg.risk_per_lot:,.0f} 元 ≈ 权益 {max_leg.risk_pct_1lot:.2f}%），"
                f"每笔风险从 {previous:g}% 提高到 {r_final:g}%"
                f"（仍不超过该档硬上限 {prof.hard_risk_pct:g}%）"
            )
            if not survival.feasible:
                warnings.append(
                    f"提到 {r_final:g}% 后，回撤≥{prof.target_dd_pct:g}% 的概率升到 "
                    f"{survival.max_dd_prob:.1%}，已超过该档 {prof.max_dd_prob:.0%} 约束；"
                    "小账户开 1 手本身就占较高风险，可考虑换小合约或增加资金"
                )
        if max_1lot_pct > prof.hard_risk_pct + 1e-9:
            over = "、".join(
                f"{leg.symbol}({leg.risk_pct_1lot:.2f}%)"
                for leg in known
                if leg.risk_pct_1lot > prof.hard_risk_pct + 1e-9
            )
            warnings.append(
                f"{over} 1 手止损风险超过该档硬上限 {prof.hard_risk_pct:g}%："
                f"按每笔风险 {r_final:g}% 算仓会得到 0 手（开不出来）。"
                "请换波动更小的合约、加资金，或在策略腿页单独降低该腿手数/止损距离"
            )
    if known and max_1lot_pct > r_final + 1e-9:
        skipped = "、".join(
            f"{leg.symbol}({leg.risk_pct_1lot:.2f}%)"
            for leg in known
            if r_final + 1e-9 < leg.risk_pct_1lot <= prof.hard_risk_pct + 1e-9
        )
        if skipped:
            warnings.append(
                f"{skipped} 的 1 手风险高于每笔风险 {r_final:g}%，按风险%算仓会开不出仓"
            )

    # 3) 保证金上限：至少能开出 1 手。
    margin_usage = float(prof.margin_usage_pct)
    max_margin_pct = max((leg.margin_pct_1lot for leg in legs), default=0.0)
    if max_margin_pct > margin_usage + 1e-9:
        margin_usage = float(min(100.0, math.ceil(max_margin_pct)))
        warnings.append(
            f"至少 1 手保证金需要权益 {max_margin_pct:.1f}%，仓位上限从 "
            f"{prof.margin_usage_pct:g}% 提到 {margin_usage:g}%"
        )

    # 4) 组合热度：至少容得下波动最大那条腿的 1 手。
    heat = float(prof.heat_pct)
    if max_1lot_pct > heat + 1e-9:
        heat = float(math.ceil(max_1lot_pct * 10.0) / 10.0)
        warnings.append(
            f"单腿 1 手风险 {max_1lot_pct:.2f}% 高于该档热度上限 {prof.heat_pct:g}%，"
            f"热度上限提到 {heat:g}%（否则热度闸门会把所有开仓都拦掉）"
        )

    # 5) 压力测试：所有启用腿各 1 手同时打到止损。
    total_risk = sum(leg.risk_per_lot for leg in known)
    total_risk_pct = total_risk / equity * 100.0 if equity > 0 else 0.0
    total_margin = sum(leg.margin_per_lot for leg in legs if leg.margin_per_lot > 0)
    total_margin_pct = total_margin / equity * 100.0 if equity > 0 else 0.0
    max_concurrent = int(math.floor(heat / max_1lot_pct)) if max_1lot_pct > 0 else len(legs)
    stress = {
        "enabled_legs": len(legs),
        "priced_legs": len(known),
        "one_lot_total_risk": _round_money(total_risk),
        "one_lot_total_pct": round(total_risk_pct, 2),
        "one_lot_total_margin": _round_money(total_margin),
        "one_lot_total_margin_pct": round(total_margin_pct, 2),
        "max_1lot_risk_pct": round(max_1lot_pct, 3),
        "max_leg_symbol": max_leg.symbol if max_leg is not None else "",
        "max_concurrent_legs": max_concurrent,
        "heat_pct": heat,
    }
    if total_risk_pct > prof.target_dd_pct + 1e-9:
        warnings.append(
            f"所有启用腿各 1 手同时止损会亏 {total_risk:,.0f} 元 ≈ 权益 "
            f"{total_risk_pct:.1f}%，超过目标回撤 {prof.target_dd_pct:g}%；"
            f"热度闸门最多允许同时 {max_concurrent} 条腿的 1 手风险"
        )
    if total_margin_pct > margin_usage + 1e-9:
        warnings.append(
            f"所有启用腿各 1 手保证金合计 {total_margin:,.0f} 元 ≈ 权益 "
            f"{total_margin_pct:.1f}%，超过仓位上限 {margin_usage:g}%；多腿同时持仓会被保证金上限挡住部分腿"
        )

    # 6) 写入配置的补丁（不碰 sizing_mode / contracts 等已有键）。
    daily_loss_cash = _round_money(equity * prof.daily_loss_pct / 100.0)
    # 板块集中度：保留已有 >0 的配置；否则按最大单腿名义价值留 15% 余量估算，
    # 避免智能方案把已经启用的 Layer 2 板块限额覆盖成 0（关闭）。
    raw_symbol = risk.get("symbol")
    existing_symbol: dict[str, Any] = raw_symbol if isinstance(raw_symbol, dict) else {}
    raw_portfolio = risk.get("portfolio")
    existing_port: dict[str, Any] = raw_portfolio if isinstance(raw_portfolio, dict) else {}
    try:
        existing_sector_limit = float(existing_symbol.get("max_sector_concentration_pct") or 0)
    except (TypeError, ValueError):
        existing_sector_limit = 0.0
    raw_contracts = (risk.get("contracts") or cfg.get("contracts") or {}) if isinstance(cfg, dict) else {}
    contracts_box: dict[str, Any] = raw_contracts if isinstance(raw_contracts, dict) else {}
    max_notional_pct = 0.0
    for leg in known:
        if leg.price <= 0 or equity <= 0:
            continue
        prod = product_key(leg.symbol)
        raw_box = contracts_box.get(prod) or contracts_box.get(leg.symbol.lower()) or {}
        try:
            mult = float(raw_box.get("multiplier") or 0) if isinstance(raw_box, dict) else 0.0
        except (TypeError, ValueError):
            mult = 0.0
        if mult > 0:
            max_notional_pct = max(max_notional_pct, leg.price * mult / equity * 100.0)
    if existing_sector_limit > 0:
        sector_limit = existing_sector_limit
    elif max_notional_pct > 0:
        sector_limit = float(math.ceil(max_notional_pct * 1.15))
    else:
        sector_limit = 0.0
    try:
        var_lookback = int(existing_port.get("var_lookback_days") or 60)
    except (TypeError, ValueError):
        var_lookback = 60
    try:
        var_min_samples = int(existing_port.get("var_min_samples") or 20)
    except (TypeError, ValueError):
        var_min_samples = 20
    risk_patch: dict[str, Any] = {
        "risk_per_trade_pct": round(r_final, 2),
        "max_trade_risk_pct": float(prof.hard_risk_pct),
        "margin_usage_pct": float(margin_usage),
        "kelly": {
            "enabled": True,
            "auto_from_ledger": True,
            "fraction": float(prof.kelly_fraction),
            "max_f_pct": round(r_final, 2),
            "min_risk_pct": 2.0,
            "min_samples": 30,
            "window": 50,
            "match": "product",
        },
        "leg": {
            "default": {
                "max_daily_loss": daily_loss_cash,
                "max_drawdown_pct": float(prof.target_dd_pct),
                "min_order_interval_sec": int(prof.min_order_interval_sec),
                "max_orders_per_day": int(prof.max_orders_per_day),
                "cool_down_after_consecutive_losses": int(prof.cool_down_losses),
                "cool_down_duration_sec": int(prof.cool_down_sec),
            }
        },
        "symbol": {
            "max_net_exposure_per_symbol": 1.0,
            "max_gross_exposure_per_symbol": 1.0,
            "max_sector_concentration_pct": round(sector_limit, 1),
        },
        "portfolio": {
            "mode": "enforce",
            "max_heat_pct": float(heat),
            "pending_ttl_sec": 60.0,
            "max_net_exposure_pct": 0.0,
            "max_gross_exposure_pct": 0.0,
            "max_var_95_pct": float(prof.var_95_pct),
            "max_cvar_95_pct": float(prof.cvar_95_pct),
            "var_lookback_days": var_lookback,
            "var_min_samples": var_min_samples,
            "hedge_ratio_min": 0.0,
            "hedge_ratio_max": 0.0,
            "hedge_ratio_min_gross_pct": 0.0,
        },
        "budget": {
            "enabled": True,
            "target_vol_pct": float(prof.target_vol_pct),
            "min_risk_pct": 1.0,
            "vol_scale_floor": 0.25,
            "review_dd_pct": float(prof.target_dd_pct),
            "corr_effective_n_min": 1.5,
        },
        "dynamic": {
            "enabled": True,
            "dd_half_pct": float(prof.dd_half_pct),
            "dd_pause_pct": float(prof.dd_pause_pct),
            "atr_half_mult": float(prof.atr_half_mult),
            "atr_period": ATR_PERIOD,
            "atr_lookback": 20,
            "reduce_held": True,
        },
    }
    order_cap = int(prof.max_order_volume if max_order_volume is None else max_order_volume)
    order_cap = max(1, min(1000, order_cap))

    # 7) 理由说明（全部基于上面实际算出的数）。
    rationale.insert(
        0,
        f"权益 {equity:,.0f} 元（{equity_source}），启用策略腿 {len(legs)} 条"
        f"（{len(known)} 条算出 1 手风险）；交易统计来自 {stats.source}"
        f"（{stats.sample_count} 笔，胜率 {stats.win_rate:.1%}，盈亏比 {stats.payoff:.2f}）。",
    )
    rationale.append(
        f"凯利：全凯利 {survival.kelly_full_pct:.2f}%，按 {prof.kelly_fraction:g} 取 "
        f"{survival.kelly_fraction_pct:.2f}%；蒙特卡洛 {survival.n_trades} 笔 × {survival.n_paths} 条路径："
        f"每笔风险 {survival.risk_pct:g}% 时回撤≥{prof.target_dd_pct:g}% 概率 {survival.max_dd_prob:.1%}"
        f"（约束 ≤{prof.max_dd_prob:.0%}）、回撤≥{prof.ruin_dd_pct:g}% 概率 {survival.ruin_prob:.2%}"
        f"（约束 ≤{prof.max_ruin_prob:.1%}），中位权益倍数 {survival.median_growth:.2f}，"
        f"5% 分位 {survival.p05_growth:.2f}。",
    )
    rationale.append(
        f"组合闸门：热度上限 {heat:g}%（enforce，最多同时 {max_concurrent} 条腿的 1 手风险），"
        f"日亏上限 {daily_loss_cash:,.0f} 元（{prof.daily_loss_pct:g}% 权益），"
        f"单笔硬上限 {prof.hard_risk_pct:g}%，仓位上限 {margin_usage:g}%，"
        f"单笔最大手数 {order_cap} 手。",
    )
    rationale.append(
        f"回撤降仓：回撤到 {prof.dd_half_pct:g}% 手数减半、到 {prof.dd_pause_pct:g}% 暂停开新仓；"
        f"ATR 超过近段中位 {prof.atr_half_mult:g} 倍时减半；单腿回撤 {prof.target_dd_pct:g}% 停该腿。"
    )
    if legs:
        rationale.append(
            f"全腿各 1 手同时止损：{total_risk:,.0f} 元 ≈ 权益 {total_risk_pct:.1f}%；"
            f"1 手保证金合计 {total_margin:,.0f} 元 ≈ {total_margin_pct:.1f}%。"
        )
    if correlation_note:
        rationale.append(f"多腿分配：{correlation_note}。")

    return SmartRiskPlan(
        profile_key=prof.key,
        profile_label=prof.label,
        equity=equity,
        equity_source=equity_source,
        risk_patch=risk_patch,
        legs=legs,
        stats=stats,
        survival=survival,
        weights=weights,
        correlation_note=correlation_note,
        stress=stress,
        warnings=warnings,
        rationale=rationale,
        profile=prof,
        max_order_volume=order_cap,
        generated_at=(now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S"),
    )


# ---------- 应用 / 展示 ----------


def apply_plan(cfg: dict[str, Any] | None, plan: SmartRiskPlan) -> dict[str, Any]:
    """返回把方案写进 risk 段后的 cfg 深拷贝（不写盘）。"""
    from src.risk.starter_presets import merge_risk_preset

    out = copy.deepcopy(cfg) if isinstance(cfg, dict) else {}
    risk = out.get("risk") if isinstance(out.get("risk"), dict) else {}
    out["risk"] = merge_risk_preset(risk, plan.risk_patch)
    trade = out.setdefault("trade", {})
    if not isinstance(trade, dict):
        trade = {}
        out["trade"] = trade
    ctp = trade.get("ctp")
    if not isinstance(ctp, dict):
        ctp = {}
        trade["ctp"] = ctp
    volume = max(1, min(1000, int(plan.max_order_volume)))
    ctp["max_order_volume"] = volume
    profiles = ctp.get("ctp_profiles")
    if isinstance(profiles, dict) and profiles:
        try:
            from src.trader.ctp_profile import profile_name_for_kind

            selected = str(ctp.get("ctp_profile") or "").strip()
            name = (
                selected
                if selected in profiles
                else profile_name_for_kind(ctp, ctp.get("account_kind"))
            )
            item = profiles.get(name)
            if isinstance(item, dict):
                item["max_order_volume"] = volume
        except Exception:  # noqa: BLE001 - 档案缺失时只写公共值
            pass
    return out


def plan_record(plan: SmartRiskPlan, *, applied: bool = False) -> dict[str, Any]:
    """把方案压成可落盘/审计的记录（三档方案版本化用）。"""
    return {
        "version": 1,
        "profile_key": plan.profile_key,
        "profile_label": plan.profile_label,
        "generated_at": plan.generated_at,
        "recorded_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "applied": bool(applied),
        "equity": float(plan.equity),
        "equity_source": plan.equity_source,
        "risk_patch": copy.deepcopy(plan.risk_patch),
        "max_order_volume": int(plan.max_order_volume),
        "stats": {
            "win_rate": float(plan.stats.win_rate),
            "payoff": float(plan.stats.payoff),
            "sample_count": int(plan.stats.sample_count),
            "source": plan.stats.source,
            "assumed": bool(plan.stats.assumed),
        },
        "survival": {
            "risk_pct": float(plan.survival.risk_pct),
            "target_dd_pct": float(plan.survival.target_dd_pct),
            "max_dd_prob": float(plan.survival.max_dd_prob),
            "ruin_prob": float(plan.survival.ruin_prob),
            "median_growth": float(plan.survival.median_growth),
            "p05_growth": float(plan.survival.p05_growth),
            "kelly_full_pct": float(plan.survival.kelly_full_pct),
            "kelly_fraction_pct": float(plan.survival.kelly_fraction_pct),
            "feasible": bool(plan.survival.feasible),
            "n_paths": int(plan.survival.n_paths),
            "n_trades": int(plan.survival.n_trades),
        },
        "stress": copy.deepcopy(plan.stress),
        "legs": [
            {
                "symbol": leg.symbol,
                "engine": leg.engine,
                "timeframe": leg.timeframe,
                "risk_per_lot": float(leg.risk_per_lot),
                "risk_pct_1lot": float(leg.risk_pct_1lot),
                "margin_per_lot": float(leg.margin_per_lot),
                "margin_pct_1lot": float(leg.margin_pct_1lot),
                "ann_vol": float(leg.ann_vol),
                "weight": float(leg.weight),
            }
            for leg in plan.legs
        ],
        "warnings": list(plan.warnings),
        "rationale": list(plan.rationale),
    }


def save_plan_record(
    root: str | Path,
    plan: SmartRiskPlan,
    *,
    applied: bool = False,
) -> Path:
    """写 data/smart_risk_plan.json（原子替换），记录最近一次生成/应用的方案。"""
    import json
    import os

    path = Path(root) / "data" / "smart_risk_plan.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = plan_record(plan, applied=applied)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return path


def load_plan_record(root: str | Path) -> dict[str, Any] | None:
    """读最近一次方案记录；没有或损坏返回 None。"""
    import json

    path = Path(root) / "data" / "smart_risk_plan.json"
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 文件损坏就当没有
        return None
    return payload if isinstance(payload, dict) else None


def summary_text(plan: SmartRiskPlan, *, include_warnings: bool = True) -> str:
    """给日志/结果框看的多行摘要。"""
    lines = [
        f"【智能风控·{plan.profile_label}】权益 {plan.equity:,.0f} 元（{plan.equity_source}）"
        f" 每笔风险 {plan.survival.risk_pct:g}% 单笔硬上限 {plan.profile.hard_risk_pct:g}% "
        f"热度 {plan.stress.get('heat_pct', 0):g}% 日亏 {plan.risk_patch['leg']['default']['max_daily_loss']:,.0f} 元",
        f"统计：{plan.stats.source}（{plan.stats.sample_count} 笔，胜率 {plan.stats.win_rate:.1%}，"
        f"盈亏比 {plan.stats.payoff:.2f}）；回撤≥{plan.survival.target_dd_pct:g}% 概率 "
        f"{plan.survival.max_dd_prob:.1%}，回撤≥{plan.profile.ruin_dd_pct:g}% 概率 {plan.survival.ruin_prob:.2%}，"
        f"中位增长 {plan.survival.median_growth:.2f}× / 5%分位 {plan.survival.p05_growth:.2f}×",
    ]
    for line in plan.rationale:
        lines.append(f"- {line}")
    if include_warnings and plan.warnings:
        lines.append("注意：")
        for item in plan.warnings:
            lines.append(f"  ! {item}")
    return "\n".join(lines)
