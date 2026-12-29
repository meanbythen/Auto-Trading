"""组合回测：把多个单品种回测按资金权重合成一条组合权益。

功能：权重分配（等权 / 波动率倒数 / 风险预算 / 固定上限 / 共享保证金池）、
      按交易日对齐权益、汇总保证金峰值、组合回撤、品种贡献、相关性矩阵、同时持仓数、
      Calmar Ratio、风险贡献（Risk Contribution）、分散化比率（Diversification Ratio）、
      腿级独立绩效、模拟 vs 理想权益 gap（mode=shared 时）。
原理：只复用已跑完的单品种结果，按权重缩放后相加；不重跑撮合、不改单品种结论。
      所有函数只读，不写配置、不碰交易链路。

═══════════════════════════════════════════════════════════════════
60.22.8 新增评价指标说明
═══════════════════════════════════════════════════════════════════

【指标分两类】
  一类是组合级（组合整体的绩效/风险）；
  一类是腿级独立（每条腿自己的绩效，用来比较"谁拖后腿"）。

───────────────────────────────────────────────────────────────────
一、组合级核心绩效（calc_performance 基于组合 equity 曲线算）
───────────────────────────────────────────────────────────────────

  Sharpe Ratio
    每笔盈亏均值 ÷ 标准差，已按 sqrt(年成交笔数) 年化。
    > 1 = 策略正期望；> 2 = 优秀；< 0 = 不如空仓。

  Sortino Ratio
    每笔盈亏均值 ÷ 下行标准差（min(pnl,0) 的均方根）。
    与 Sharpe 的区别：Sharpe 把"赚多了"也计入波动，Sortino 只惩罚亏损。
    同一个策略 Sortino ≥ Sharpe。

  Calmar Ratio  ← 60.22.8 新增
    年化收益率 ÷ 最大回撤百分比。
    年化 = (期末权益/期初权益)^(252/交易日数) - 1。
    与 Sharpe 互补：Sharpe 看"每单位波动赚多少"，Calmar 看"最大回撤赚多少"。
    一般 Calmar > 1 算合格；期货策略 < 0.5 需要警惕。

  最大回撤（%）
    权益曲线从历史高点到历史低点的最大跌幅。
    组合级别由所有腿的权益曲线合成后计算，反映"组合层面最坏情况下你会亏多少"。

  年化收益率
    (期末权益/期初权益)^(252/交易日数) - 1。
    用 252 = A 股/期货每年交易日数（250~255 取整）。

  VaR 95%
    95% 置信度下的最大日亏损（风险价值）。
    组合级别基于组合日收益分布算。

  Ulcer Index
    所有回撤百分比的平方均值开方。
    比最大回撤更全面：最大回撤只看最糟一次，Ulcer 看"整个策略历史你被折磨得多惨"。

  持仓暴露（Exposure）
    持仓时长之和 ÷ 数据总跨度。
    0 = 从不持仓；1 = 永远持仓。
    组合级别按所有腿的暴露度加权平均。

  胜率 / 盈亏比
    胜率 = 盈利交易笔数 ÷ 总交易笔数。
    盈亏比 = 平均盈利 ÷ 平均亏损（没有亏损笔时为 0）。
    注意：组合级这两个数从组合加权后的 trades 算（非独立撮合），
    mode="shared" 下撮合结果更真实（有拒开）。

───────────────────────────────────────────────────────────────────
二、腿级独立绩效（leg_performances，60.22.8 新增）
───────────────────────────────────────────────────────────────────

  每条腿的原始 result_of[symbol] 上直接调 calc_performance。
  用途：看清"哪条腿拖后腿"——组合 Sharpe 好看可能全靠一条腿，
  另一条腿是稳定亏损的"吸血鬼"。

  面板格式（format_portfolio_lines 面板 2）：
    品种    Sharpe   胜率   回撤     贡献     权重
    fu2703    0.82  55.0%  12.3%  +1,200    50%
    lh2703    0.65  52.0%  10.5%    +980    50%

  贡献 = contributions[symbol]["profit"]（该腿对组合总盈亏的贡献金额）。
  权重 = weights[symbol]（配置的资金分配比例）。

───────────────────────────────────────────────────────────────────
三、分散化指标（从日收益协方差矩阵算，numpy）
───────────────────────────────────────────────────────────────────

  风险贡献（Risk Contribution，60.22.8 新增）
    每个腿对组合总方差的边际贡献（%）。
    公式：RC_i = w_i × (Σw)_i / σ²_portfolio
    其中 Σ = 日收益协方差矩阵，w = 权重向量。

    解读：
      - 贡献 ≈ 权重：该腿的风险"正常"（分散化有效）。
      - 贡献 >> 权重：该腿的风险"超出"预期（可能和其他腿正相关）。
      - 贡献 << 权重：该腿的风险被其他腿对冲（好事情）。
      - 贡献 ≈ 0：该腿对组合波动几乎没影响（可能是负相关对冲）。

    均衡组合：所有腿的风险贡献 ≈ 权重（Risk Parity 的目标）。

  分散化比率（Diversification Ratio，60.22.8 新增）
    Σ(w_i × σ_i) / σ_portfolio
    分子 = 加权单腿波动之和；分母 = 组合实际波动。

    解读：
      - > 1：分散有效。组合波动小于单腿波动的加权平均。
      - ≈ 1：分散无效。品种同涨同跌，组合波动 ≈ 加权平均。
      - < 1：不可能出现（违反 MPT 理论）。

    一个典型值：2 个低相关品种（corr ≈ 0.2）等权组合 → DR ≈ 1.1。

  相关性矩阵
    每对品种日收益率的 Pearson 相关系数。
    |corr| ≥ 0.7：高相关（分散化差，资金挤压时容易同亏）。
    |corr| ≤ 0.3：低相关（分散化好）。

───────────────────────────────────────────────────────────────────
四、资金挤压（mode="shared" 时，vn.py 共享保证金池撮合）
───────────────────────────────────────────────────────────────────

  模拟 vs 理想 gap（equity_gap_pct，60.22.8 新增）
    (模拟期末权益 - 理想期末权益) / 理想期末权益
    理想 = 各腿独立资金、永远有分配资金；
    模拟 = 共享保证金池，开不起就拒开，风险热度超了就拒开，日亏熔断就拒开。

    解读：
      - gap ≈ 0：共享资金约束对结果几乎没影响（资金足够/品种错开）。
      - gap < 0：共享资金让结果变差（资金不够，好机会被拒了）。
      - gap << 0（如 -20%）：组合设计有问题——需要的保证金 > 可提供的。

  撮合明细（simulate_shared_capital 输出）
    trades_accepted / trades_rejected / 拒开率
    margin_peak / margin_peak_pct（共享资金下真实的保证金峰值）
    heat_peak / heat_budget（风险热度峰值 vs 预算）
    blocked_days（日亏熔断的交易日列表）
    priority（多腿排序规则：风险预算→资金效率→相关性→滑点→哈希）

───────────────────────────────────────────────────────────────────
五、计算口径说明
───────────────────────────────────────────────────────────────────

  时间粒度
    所有指标基于日收益率（日线级别）。分钟级别回测可以在分钟数据上用同样公式。

  年化因子
    统一用 252（期货/股票年交易日数）。
    turnover（年成交笔数）也用 252 年化。

  协方差矩阵
    用 numpy.cov(daily_returns, rowvar=False)。
    样本 < 5 天自动跳过（噪声太大）。
    腿数 ≥ 2 才算风险贡献/分散化。

  前向填充
    各腿权益曲线按交易日对齐，缺失日按上一交易日值前向填充。
    组合 equity 起始值 = initial_capital。

  trades 缩放
    mode≠shared 时组合 performance 的 trades 是各腿按权重缩放后的汇总。
    mode=shared 时组合 performance 的 trades 传空列表（用 equity 曲线算即可）。

═══════════════════════════════════════════════════════════════════
"""


from __future__ import annotations

import copy
import hashlib
import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Iterable

from loguru import logger
import pandas as pd

from src.backtest.metrics import calc_performance
from src.backtest.risk_metrics import risk_summary
from src.strategy.leg_config import cfg_for_leg, parse_legs  # noqa: F401  （parse_legs 兼容旧导入路径）
from src.domain.contracts import MARGIN_RATE

WEIGHT_MODES = ("equal", "inverse_vol", "risk_budget", "fixed")
MODE_LABELS = {
    "equal": "等权",
    "inverse_vol": "波动率倒数",
    "risk_budget": "风险预算",
    "fixed": "固定上限",
    "shared": "共享保证金池（vn.py 风格）",
}
# 波动率至少要有这么多个交易日的收益才算得出来；不足回退等权。
MIN_VOL_DAYS = 3
# 日收益相关性的分档：≥0.7 当同一风险来源，0.3–0.7 可持有但别都加满，<0.3 分散有效。
CORR_HIGH = 0.7
CORR_MID = 0.3


def _box(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _day_key(value: Any) -> str:
    """时间戳取日期部分。认不出日期就返回空串，调用方据此跳过这一腿。"""
    text = str(value or "").strip().replace("T", " ")
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return ""


def _number(value: Any) -> float:
    if isinstance(value, bool):
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _symbol_value(mapping: dict[str, Any] | None, symbol: str) -> float | None:
    """按「合约 → 品种代码 → 小写」顺序取值；没配就返回 None，交给调用方兜底。"""
    if not mapping or not symbol:
        return None
    from src.risk.universe_table import product_key

    keys = [symbol, str(symbol).lower(), product_key(symbol)]
    lowered = {str(key).lower(): value for key, value in mapping.items()}
    for key in keys:
        for candidate in (key, str(key).lower()):
            if candidate in mapping:
                return _number(mapping[candidate])
            if candidate in lowered:
                return _number(lowered[candidate])
    return None


def _daily_curve(result: Any) -> list[tuple[str, float]]:
    """把一次回测的权益曲线压成「交易日 → 当日最后一个权益」。"""
    equity = list(getattr(result, "equity", None) or [])
    times = list(getattr(result, "equity_times", None) or [])
    if not equity:
        return []
    if not times:
        return []
    if len(times) < len(equity):
        times = times + [times[-1]] * (len(equity) - len(times))
    curve: dict[str, float] = {}
    order: list[str] = []
    for value, stamp in zip(equity, times):
        day = _day_key(stamp)
        if not day:
            continue
        if day not in curve:
            order.append(day)
        curve[day] = _number(value)
    return [(day, curve[day]) for day in order]


def _daily_returns(curve: list[tuple[str, float]]) -> dict[str, float]:
    """日收益：当日权益 ÷ 上一日权益 − 1。首日没有收益。"""
    out: dict[str, float] = {}
    prev: float | None = None
    for day, value in curve:
        if prev is not None and abs(prev) > 1e-12:
            out[day] = value / prev - 1.0
        prev = value
    return out


def _price_daily_returns(result: Any) -> dict[str, float]:
    """从回测结果的 _experiment_data["signal"] 里提取品种日收盘价收益率。

    口径：按交易日取 close → 当日 close / 前日 close − 1。
    与 _daily_returns（策略权益日收益）形成对照：
      - 策略收益相关：衡量两腿组合层面的分散化效果
      - 品种价格相关：衡量两品种本身产业链联动程度
    """
    exp = getattr(result, "_experiment_data", None)
    if not isinstance(exp, dict):
        return {}
    signal = exp.get("signal") if isinstance(exp.get("signal"), pd.DataFrame) else None
    if signal is None or "close" not in signal.columns:
        return {}
    close_col = signal["close"]
    time_col = None
    for name in ("datetime", "date", "time"):
        if name in signal.columns:
            time_col = name
            break
    # 有 datetime index 就用 index
    if time_col is None and close_col.index is not None:
        index = close_col.index
    else:
        index = signal[time_col] if time_col else close_col.index

    out: dict[str, float] = {}
    prev: float | None = None
    prev_day: str | None = None
    for ts, price in zip(index, close_col):
        day = _day_key(ts)
        if not day:
            continue
        val = _number(price)
        if prev is not None and abs(prev) > 1e-12 and prev_day is not None and day != prev_day:
            out[day] = val / prev - 1.0
        prev = val
        prev_day = day
    return out


def _volatility(curve: list[tuple[str, float]]) -> float | None:
    """日收益的总体标准差。样本不足或完全不动时返回 None，由调用方回退等权。"""
    rets = list(_daily_returns(curve).values())
    if len(rets) < MIN_VOL_DAYS:
        return None
    mean = sum(rets) / len(rets)
    var = sum((item - mean) ** 2 for item in rets) / len(rets)
    vol = math.sqrt(var)
    return vol if vol > 1e-12 else None


def _normalize(weights: dict[str, float]) -> dict[str, float]:
    total = sum(weights.values())
    if total <= 1e-12:
        return weights
    return {key: value / total for key, value in weights.items()}


def allocate_weights(
    legs: Iterable[Any],
    mode: str = "equal",
    *,
    caps: dict[str, float] | None = None,
    risk_budget: dict[str, float] | None = None,
) -> dict[str, Any]:
    """按模式给各腿分配资金权重。

    返回 {"weights": {symbol: w}, "mode": str, "note": str}。
    权重和可能小于 1（固定上限留出闲钱），差额在合并时按现金计入。
    """
    legs = list(legs)
    symbols = [str(getattr(leg, "symbol", "") or "") for leg in legs]
    symbols = [item for item in symbols if item]
    mode = str(mode or "equal").strip().lower()
    if mode not in WEIGHT_MODES:
        mode = "equal"
    note = ""
    if not symbols:
        return {"weights": {}, "mode": mode, "note": "没有可用腿，权重为空"}

    if mode == "equal":
        return {"weights": {symbol: 1.0 / len(symbols) for symbol in symbols}, "mode": mode, "note": note}

    curves = {str(getattr(leg, "symbol", "")): _daily_curve(leg.result) for leg in legs}
    vols = {symbol: _volatility(curves.get(symbol) or []) for symbol in symbols}

    if mode in ("inverse_vol", "risk_budget"):
        missing = [symbol for symbol in symbols if vols.get(symbol) is None]
        if missing:
            note = f"{'、'.join(missing)} 波动率样本不足，已回退等权"
            return {"weights": {symbol: 1.0 / len(symbols) for symbol in symbols}, "mode": "equal", "note": note}
        shares = {symbol: 1.0 for symbol in symbols}
        if mode == "risk_budget":
            raw = {symbol: _number((risk_budget or {}).get(symbol)) for symbol in symbols}
            if all(value > 0 for value in raw.values()) and abs(sum(raw.values()) - 1.0) <= 0.5:
                shares = raw
            else:
                note = "风险预算份额缺失或合计偏离 1，按等份额处理"
        weights = {symbol: shares[symbol] / float(vols[symbol] or 0.0) for symbol in symbols}
        return {"weights": _normalize(weights), "mode": mode, "note": note}

    # fixed：先等分，再按上限截断；剩下的闲钱留在组合现金里。
    raw_caps = {symbol: _number((caps or {}).get(symbol)) for symbol in symbols}
    equal = 1.0 / len(symbols)
    if not any(0.0 < value < 1.0 for value in raw_caps.values()):
        note = "固定上限未配置或无效，按等权处理"
    limits = {
        symbol: (raw_caps[symbol] if 0.0 < raw_caps[symbol] < 1.0 else equal)
        for symbol in symbols
    }
    weights: dict[str, float] = dict.fromkeys(symbols, 0.0)
    remaining = 1.0
    open_symbols = list(symbols)
    # 水位法：均分后超过上限的腿按上限锁住，剩余资金再在其余腿之间均分。
    while open_symbols:
        even = remaining / len(open_symbols)
        capped = [symbol for symbol in open_symbols if limits[symbol] <= even + 1e-12]
        if not capped:
            for symbol in open_symbols:
                weights[symbol] = even
            break
        for symbol in capped:
            weights[symbol] = limits[symbol]
            remaining -= limits[symbol]
            open_symbols.remove(symbol)
    if abs(sum(weights.values()) - 1.0) > 1e-9:
        note = f"固定上限合计 {sum(weights.values()):.2%}，其余留作现金"
    if not weights or sum(weights.values()) <= 1e-12:
        return {"weights": {symbol: equal for symbol in symbols}, "mode": "equal", "note": "上限配置无效，回退等权"}
    return {"weights": weights, "mode": mode, "note": note}


def _pearson(left: dict[str, float], right: dict[str, float]) -> float:
    """两列日收益的相关系数。共同样本不足或任一列不动时返回 0，不产生 NaN。"""
    days = sorted(set(left) & set(right))
    if len(days) < MIN_VOL_DAYS:
        return 0.0
    xs = [left[day] for day in days]
    ys = [right[day] for day in days]
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    if vx <= 1e-18 or vy <= 1e-18:
        return 0.0
    return cov / math.sqrt(vx * vy)


def _parse_day(value: Any) -> datetime | None:
    day = _day_key(value)
    if not day:
        return None
    try:
        return datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        return None


def _open_margin(
    result: Any,
    symbol: str,
    day: datetime,
    *,
    margin_rate: float | None,
) -> tuple[float, bool]:
    """这一腿在某一天占用的保证金合计，以及当天是否有仓。

    只按「保证金比例 × 开仓价 × 乘数」算；没填比例的品种按 10% 估算并会在结果里点名。
    不再使用任何每手保证金固定金额。
    """
    total = 0.0
    holding = False
    for trade in list(getattr(result, "trades", None) or []):
        start = _parse_day(getattr(trade, "entry_time", ""))
        end = _parse_day(getattr(trade, "exit_time", ""))
        if start is None:
            continue
        if day < start or (end is not None and day > end):
            continue
        holding = True
        volume = _number(getattr(trade, "volume", 0))
        if volume <= 0:
            continue
        price = _number(getattr(trade, "entry_price", 0))
        mult = _number(getattr(trade, "multiplier", 0))
        if margin_rate and margin_rate > 0 and price > 0 and mult > 0:
            total += price * mult * volume * margin_rate
        elif price > 0 and mult > 0:
            total += price * mult * volume * MARGIN_RATE
    return total, holding


def _trade_margin(
    trade: Any,
    *,
    margin_rate: float | None,
) -> float:
    """一笔成交开仓时占用的保证金。口径与 _open_margin 保持一致。"""
    volume = _number(getattr(trade, "volume", 0))
    if volume <= 0:
        return 0.0
    price = _number(getattr(trade, "entry_price", 0))
    mult = _number(getattr(trade, "multiplier", 0))
    if margin_rate and margin_rate > 0 and price > 0 and mult > 0:
        return price * mult * volume * margin_rate
    if price > 0 and mult > 0:
        return price * mult * volume * MARGIN_RATE
    return 0.0


def _forward_fill_to_days(
    sparse_times: list[str],
    sparse_values: list[float],
    full_days: list[str],
    initial_capital: float,
) -> list[float]:
    """把稀疏 equity（只有成交相关日子）前向填充到全交易日时间轴。

    simulate_shared_capital 返回的 equity 只在有 realized pnl 的日子才变化，
    而 combine_results 的理想模型用的是全交易日时间轴。
    这里做前向填充：没有新值就沿用上一次的值；没有历史值就用 initial_capital。

    同时，simulate_shared_capital 的 equity 起始值 = initial_capital（capital + 0 realized），
    但理想模型的 equity[0] = initial_capital。两者对齐。
    """
    if not full_days:
        return []
    if not sparse_times or not sparse_values:
        return [initial_capital] * len(full_days)
    sparse_map = dict(zip(sparse_times, sparse_values))
    filled: list[float] = []
    last = initial_capital  # 起始资金
    for day in full_days:
        if day in sparse_map:
            last = sparse_map[day]
        filled.append(last)
    return filled


def simulate_shared_capital(
    legs: Iterable[Any],
    *,
    initial_capital: float,
    margin_rates: dict[str, float] | None = None,
    max_margin_usage: float | None = None,
    daily_loss_limit: float | None = None,
    risk_pct: float = 0.01,
    slippage_by_symbol: dict[str, float] | None = None,
    allowed_slip_ticks: float = 2.0,
    max_heat_pct: float | None = None,
    budget_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """共享资金账：所有腿抢同一个保证金池，开不起就记「拒开」。

    这是对既有「各腿独立跑满资金、再按权重缩放」的补充，不改原组合权益。
    保证金占用按开仓价 × 乘数 × 比例逐笔累加；平仓日当天仍占用，次一交易日释放。

    同一天多腿同时触发时按第 4.3 节的顺序重放：
    风险预算占用率（高→低）→ 资金效率（高→低）→ 相关性惩罚（高相关排后）
    → 滑点余量（预计滑点 ÷ 允许滑点，大的先做）→「交易日 + 品种」稳定哈希。
    日亏达到 daily_loss_limit 后，当天后续开仓全部拒绝（对应 D6 只做日亏熔断）。
    配置 max_heat_pct 后，已持仓 + 本笔的预计风险不得超过该比例权益，超了拒开。
    传入 budget_cfg 且 risk.budget.enabled=true 时，再套一层与实盘相同的账户风险预算闸门：
    回撤到停手线/人工复核线拒开，回撤减半档按 max_concurrent_legs 限制同时持仓腿数，
    并按预算给出的逐腿风险%缩放热度占用（只降不升）。
    """
    capital = _number(initial_capital)
    rates = dict(margin_rates or {})
    usage = 100.0 if max_margin_usage is None else _number(max_margin_usage)
    if usage <= 0:
        usage = 100.0
    budget = capital * usage / 100.0
    loss_limit = _number(daily_loss_limit)
    risk_rate = max(0.0, _number(risk_pct))
    risk_budget = capital * risk_rate
    heat_rate = max(0.0, _number(max_heat_pct))
    heat_budget = capital * heat_rate / 100.0
    slip_allow = max(1e-9, _number(allowed_slip_ticks))
    returns_by_symbol: dict[str, dict[str, float]] = {}

    items: list[dict[str, Any]] = []
    for leg in legs:
        symbol = str(getattr(leg, "symbol", "") or "")
        result = getattr(leg, "result", None)
        returns_by_symbol[symbol] = _daily_returns(_daily_curve(result))
        for trade in list(getattr(result, "trades", None) or []):
            entry = _parse_day(getattr(trade, "entry_time", ""))
            if entry is None:
                continue
            exit_day = _parse_day(getattr(trade, "exit_time", "")) or entry
            margin = _trade_margin(
                trade,
                margin_rate=rates.get(symbol),
            )
            pnl = _number(getattr(trade, "pnl", 0))
            # 预计亏损优先用 1 倍 ATR 的止损距离；没有 ATR 时退回「保证金 × 风险比例」。
            atr = _number(getattr(trade, "atr", 0))
            multiplier = _number(getattr(trade, "multiplier", 0))
            volume = _number(getattr(trade, "volume", 0))
            if atr > 0 and multiplier > 0 and volume > 0:
                projected_risk = atr * multiplier * volume
            else:
                projected_risk = margin * risk_rate
            slip_ticks = _symbol_value(slippage_by_symbol, symbol)
            items.append(
                {
                    "id": len(items),
                    "symbol": symbol,
                    "entry": entry,
                    "exit": exit_day,
                    "margin": margin,
                    "pnl": pnl,
                    "efficiency": (pnl / margin) if margin > 0 else 0.0,
                    "risk_usage": (projected_risk / risk_budget) if risk_budget > 0 else 0.0,
                    "risk": projected_risk,
                    "slip_ratio": (slip_ticks / slip_allow) if slip_ticks is not None else 0.0,
                    # 稳定排序编号：(交易日 + 品种) MD5 取前 8 位转 int（**非加密**）。
                    # 用途是让同一 (日期, symbol) 在多次回测里排到同一位置，不做安全校验。
                    "rank": int(
                        hashlib.md5(
                            f"{entry.strftime('%Y-%m-%d')}|{symbol}".encode(),
                            usedforsecurity=False,
                        ).hexdigest()[:8],
                        16,
                    ),
                }
            )

    from src.risk.risk_budget import BudgetPolicy, compute_budget

    budget_policy = BudgetPolicy.from_config(budget_cfg)
    budget_on = bool(budget_cfg and budget_policy.enabled)
    budget_returns_series: dict[str, Any] = {}
    if budget_on:
        try:
            import pandas as pd

            for sym, ret_map in returns_by_symbol.items():
                if len(ret_map) < 10:
                    continue
                series = pd.Series(ret_map, dtype=float).sort_index()
                series.index = pd.to_datetime(series.index)
                budget_returns_series[sym] = series
        except Exception:  # noqa: BLE001 - 收益序列算不出时预算仍按回撤阶梯生效
            budget_returns_series = {}
    budget_summary: dict[str, Any] = {
        "enabled": budget_on,
        "paused_days": [],
        "paused_day_count": 0,
        "max_concurrent_legs_limit": None,
        "min_effective_risk_pct": None,
        "min_vol_scale": None,
        "min_corr_scale": None,
    }

    if not items:
        return {
            "initial_capital": capital,
            "margin_budget": budget,
            "margin_usage_pct": usage,
            "risk_budget": budget_summary,
            "trades_total": 0,
            "trades_accepted": 0,
            "trades_rejected": 0,
            "accepted_pnl": 0.0,
            "rejected_pnl": 0.0,
            "unconstrained_pnl": 0.0,
            "pnl_gap": 0.0,
            "final_equity": capital,
            "unconstrained_equity": capital,
            "margin_peak": 0.0,
            "margin_peak_pct": 0.0,
            "heat_budget": heat_budget,
            "heat_peak": 0.0,
            "heat_peak_pct": 0.0,
            "blocked_days": [],
            "rejected": [],
            "by_symbol": {},
            "priority": "风险预算占用率 → 资金效率 → 相关性惩罚 → 滑点余量 → 稳定哈希",
            "risk_per_trade_pct": round(risk_rate * 100.0, 4),
            "allowed_slip_ticks": slip_allow,
        }

    days = sorted({item["entry"] for item in items} | {item["exit"] for item in items})
    by_day: dict[Any, list[dict[str, Any]]] = {}
    for item in items:
        by_day.setdefault(item["entry"], []).append(item)

    def _corr_penalty(item: dict[str, Any], open_symbols: set[str]) -> int:
        """与已持仓品种日收益相关 ≥0.7 时排后；没有已持仓则不罚。"""
        if not open_symbols:
            return 0
        own = returns_by_symbol.get(item["symbol"]) or {}
        best = 0.0
        for symbol in open_symbols:
            if symbol == item["symbol"]:
                return 1
            best = max(best, _pearson(own, returns_by_symbol.get(symbol) or {}))
        return 1 if best >= CORR_HIGH else 0

    open_items: list[dict[str, Any]] = []
    accepted: set[int] = set()
    rejected: list[dict[str, Any]] = []
    realized = 0.0
    peak = 0.0
    heat_peak = 0.0
    peak_equity = capital
    blocked_days: list[str] = []
    equity: list[float] = []
    equity_days: list[str] = []

    for day in days:
        # 昨天及以前已平仓的，今天释放保证金。
        open_items = [item for item in open_items if item["exit"] >= day]
        used = sum(item["margin"] for item in open_items)
        day_realized = sum(
            item["pnl"] for item in items if item["id"] in accepted and item["exit"] == day
        )
        realized += day_realized
        equity_now = capital + realized
        peak_equity = max(peak_equity, equity_now)
        budget_now = None
        if budget_on:
            day_stamp = day.strftime("%Y-%m-%d")
            returns_upto: dict[str, Any] = {}
            for sym, series in budget_returns_series.items():
                try:
                    sub = series[series.index <= day]
                except Exception:  # noqa: BLE001
                    sub = series
                if len(sub) >= 10:
                    returns_upto[sym] = sub
            try:
                budget_now = compute_budget(
                    budget_cfg,
                    None,
                    base_risk_pct=risk_rate * 100.0,
                    returns=returns_upto,
                    equity=equity_now,
                    peak=peak_equity,
                    now=datetime.combine(day, datetime.min.time()),
                )
            except Exception:  # noqa: BLE001 - 预算算不出来不拦
                budget_now = None
            if budget_now is not None and budget_now.enabled:
                if budget_now.paused:
                    budget_summary["paused_days"].append(day_stamp)
                if budget_now.max_concurrent_legs is not None:
                    budget_summary["max_concurrent_legs_limit"] = int(
                        budget_now.max_concurrent_legs
                    )
                eff = float(budget_now.effective_risk_pct)
                prev_eff = budget_summary["min_effective_risk_pct"]
                budget_summary["min_effective_risk_pct"] = (
                    eff if prev_eff is None else min(float(prev_eff), eff)
                )
                prev_vol = budget_summary["min_vol_scale"]
                budget_summary["min_vol_scale"] = (
                    float(budget_now.vol_scale)
                    if prev_vol is None
                    else min(float(prev_vol), float(budget_now.vol_scale))
                )
                prev_corr = budget_summary["min_corr_scale"]
                budget_summary["min_corr_scale"] = (
                    float(budget_now.corr_scale)
                    if prev_corr is None
                    else min(float(prev_corr), float(budget_now.corr_scale))
                )

        def _budget_scale(symbol: str) -> float:
            """预算给出的逐腿风险%相对基准的比例（0~1，只降不升）。"""
            if budget_now is None or not budget_now.enabled or risk_rate <= 0:
                return 1.0
            pct = budget_now.leg_risk_pct.get(
                symbol, budget_now.effective_risk_pct
            )
            try:
                scale = (float(pct) / 100.0) / risk_rate
            except (TypeError, ValueError):
                return 1.0
            return max(0.0, min(1.0, scale))

        used_heat = sum(
            _number(item.get("risk")) * _budget_scale(str(item.get("symbol") or ""))
            for item in open_items
        )
        blocked = loss_limit > 0 and day_realized <= -loss_limit
        if blocked:
            blocked_days.append(day.strftime("%Y-%m-%d"))
        open_symbols = {item["symbol"] for item in open_items}
        pending = list(by_day.get(day, []))
        # 每接受一笔就更新已持仓，再给剩下的候选重新排一次，相关性惩罚才跟得上。
        while pending:
            pending.sort(
                key=lambda item: (
                    -item["risk_usage"],
                    -item["efficiency"],
                    _corr_penalty(item, open_symbols),
                    -item["slip_ratio"],
                    item["rank"],
                )
            )
            item = pending.pop(0)
            if blocked:
                rejected.append({**item, "reason": "日亏熔断"})
                continue
            if budget_now is not None and budget_now.enabled:
                if budget_now.paused:
                    reason = budget_now.pause_reason or "账户风险预算暂停开新仓"
                    rejected.append({**item, "reason": f"风险预算暂停：{reason}"})
                    continue
                cap = budget_now.max_concurrent_legs
                if cap is not None:
                    held = len(
                        {
                            str(other.get("symbol") or "")
                            for other in open_items
                            if str(other.get("symbol") or "") != item["symbol"]
                        }
                    )
                    if held >= int(cap):
                        rejected.append(
                            {
                                **item,
                                "reason": f"风险预算同时持仓腿数超限（已持 {held}/{int(cap)} 腿）",
                            }
                        )
                        continue
            if used + item["margin"] > budget + 1e-9:
                rejected.append(
                    {
                        **item,
                        "reason": "保证金预算不足",
                        "available": max(0.0, budget - used),
                    }
                )
                continue
            risk_now = _number(item.get("risk")) * _budget_scale(item["symbol"])
            if heat_budget > 0 and used_heat + risk_now > heat_budget + 1e-9:
                rejected.append(
                    {
                        **item,
                        "reason": "组合风险热度超限",
                        "heat_available": max(0.0, heat_budget - used_heat),
                    }
                )
                continue
            accepted.add(item["id"])
            open_items.append(item)
            open_symbols.add(item["symbol"])
            used += item["margin"]
            used_heat += risk_now
        peak = max(peak, used)
        heat_peak = max(heat_peak, used_heat)
        equity.append(capital + realized)
        equity_days.append(day.strftime("%Y-%m-%d"))

    accepted_items = [item for item in items if item["id"] in accepted]
    accepted_pnl = sum(item["pnl"] for item in accepted_items)
    rejected_pnl = sum(item["pnl"] for item in rejected)
    total_pnl = sum(item["pnl"] for item in items)
    by_symbol: dict[str, dict[str, Any]] = {}
    for item in items:
        bucket = by_symbol.setdefault(
            item["symbol"],
            {"accepted": 0, "rejected": 0, "accepted_pnl": 0.0, "rejected_pnl": 0.0},
        )
        if item["id"] in accepted:
            bucket["accepted"] += 1
            bucket["accepted_pnl"] += item["pnl"]
        else:
            bucket["rejected"] += 1
            bucket["rejected_pnl"] += item["pnl"]
    for bucket in by_symbol.values():
        bucket["accepted_pnl"] = round(bucket["accepted_pnl"], 2)
        bucket["rejected_pnl"] = round(bucket["rejected_pnl"], 2)

    preview = []
    for item in rejected[:30]:
        preview.append(
            {
                "day": item["entry"].strftime("%Y-%m-%d"),
                "symbol": item["symbol"],
                "required_margin": round(item["margin"], 2),
                "available": round(_number(item.get("available")), 2),
                "risk_usage": round(item["risk_usage"], 4),
                "risk_cash": round(_number(item.get("risk")), 2),
                "slip_ratio": round(item["slip_ratio"], 4),
                "reason": item["reason"],
            }
        )
    budget_summary["paused_day_count"] = len(budget_summary["paused_days"])
    return {
        "initial_capital": capital,
        "margin_budget": budget,
        "margin_usage_pct": usage,
        "risk_budget": budget_summary,
        "trades_total": len(items),
        "trades_accepted": len(accepted_items),
        "trades_rejected": len(rejected),
        "accepted_pnl": round(accepted_pnl, 2),
        "rejected_pnl": round(rejected_pnl, 2),
        "unconstrained_pnl": round(total_pnl, 2),
        "pnl_gap": round(total_pnl - accepted_pnl, 2),
        "final_equity": round(capital + accepted_pnl, 2),
        "unconstrained_equity": round(capital + total_pnl, 2),
        "margin_peak": round(peak, 2),
        "margin_peak_pct": (peak / capital) if capital > 1e-9 else 0.0,
        "heat_budget": round(heat_budget, 2),
        "heat_peak": round(heat_peak, 2),
        "heat_peak_pct": (heat_peak / capital) if capital > 1e-9 else 0.0,
        "equity": equity,
        "equity_times": equity_days,
        "blocked_days": blocked_days,
        "rejected": preview,
        "by_symbol": by_symbol,
        "priority": "风险预算占用率 → 资金效率 → 相关性惩罚 → 滑点余量 → 稳定哈希",
        "risk_per_trade_pct": round(risk_rate * 100.0, 4),
        "allowed_slip_ticks": slip_allow,
    }


def combine_results(
    legs: Iterable[Any],
    *,
    initial_capital: float,
    weights: dict[str, float] | None = None,
    mode: str = "equal",
    margin_rates: dict[str, float] | None = None,
    max_margin_usage: float | None = None,
    daily_loss_limit: float | None = None,
    risk_pct: float = 0.01,
    slippage_by_symbol: dict[str, float] | None = None,
    allowed_slip_ticks: float = 2.0,
    max_heat_pct: float | None = None,
    budget_cfg: dict[str, Any] | None = None,
    note: str = "",
) -> dict[str, Any]:
    """按权重合并多条单品种权益，输出组合层面的汇总。

    legs 需带 symbol / result / weight（weight 缺省时读 weights 字典）。
    组合权益 = Σ 分配资金 × 该腿当日权益 ÷ 该腿起始权益；未分配的部分按现金持有。
    """
    legs = [leg for leg in legs if str(getattr(leg, "symbol", "") or "")]
    capital = _number(initial_capital)
    result: dict[str, Any] = {
        "symbols": [],
        "weights": {},
        "mode": mode,
        "initial_capital": capital,
        "equity": [],
        "equity_times": [],
        "performance": None,
        "leg_performances": {},  # 60.22.8: 每条腿独立 Performance
        "start": "",
        "end": "",
        "margin_peak": 0.0,
        "margin_peak_pct": 0.0,
        "margin_source": "",
        "max_concurrent": 0,
        "avg_concurrent": 0.0,
        "contributions": {},
        "correlation": {},
        "cash": 0.0,
        "skipped": [],
        "notes": [],
        "max_margin_usage": max_margin_usage,
        "max_heat_pct": max_heat_pct,
        "daily_loss_limit": daily_loss_limit,
        "margin_ok": None,
        "margin_stress_peak": 0.0,
        "margin_stress_pct": 0.0,
        "margin_stress_ok": None,
        "risk": None,
        "calmar": 0.0,  # 60.22.8: Calmar Ratio = 年化收益 / 最大回撤
        "risk_contribution": {},  # 60.22.8: 风险贡献（每个腿对组合波动的贡献%）
        "diversification_ratio": 0.0,  # 60.22.8: 分散化比率
        "equity_gap_pct": 0.0,  # 60.22.8: mode=shared 时模拟 vs 理想的 gap
    }
    notes: list[str] = [note] if note else []
    notes.append("各腿按交易日对齐，缺失日按上一交易日值前向填充")
    curves: dict[str, list[tuple[str, float]]] = {}
    kept: list[Any] = []
    for leg in legs:
        symbol = str(getattr(leg, "symbol", "") or "")
        curve = _daily_curve(getattr(leg, "result", None))
        if not curve:
            result["skipped"].append({"symbol": symbol, "reason": "权益曲线缺时间戳或为空"})
            continue
        curves[symbol] = curve
        kept.append(leg)
    if not kept:
        result["notes"] = notes + ["没有可用腿"]
        return result

    weight_of = {str(getattr(leg, "symbol", "")): _number(getattr(leg, "weight", 0.0)) for leg in kept}
    if weights:
        weight_of = {symbol: _number(weights.get(symbol, weight_of.get(symbol, 0.0))) for symbol in weight_of}
    allocated = sum(weight_of.values())
    cash = max(0.0, 1.0 - allocated) * capital
    if cash > 1e-9:
        notes.append(f"未分配资金 {cash:,.2f} 按现金计入组合")

    days: list[str] = sorted({day for curve in curves.values() for day, _ in curve})
    if not days:
        result["notes"] = notes + ["没有可用交易日"]
        return result

    # 每腿按日期前向填充；首日之前用该腿起始权益。
    mapping_of = {symbol: dict(curve) for symbol, curve in curves.items()}
    result_of = {str(getattr(leg, "symbol", "")): leg.result for leg in kept}
    last_value: dict[str, float] = {}
    portfolio_equity: list[float] = []
    for day in days:
        total = cash
        for symbol, curve in curves.items():
            mapping = mapping_of[symbol]
            if day in mapping:
                last_value[symbol] = mapping[day]
            if symbol not in last_value:
                last_value[symbol] = curve[0][1]
            base = curve[0][1]
            if abs(base) <= 1e-12:
                continue
            total += weight_of.get(symbol, 0.0) * capital * (last_value[symbol] / base)
        portfolio_equity.append(total)

    # 保证金与同时持仓。
    rates = dict(margin_rates or {})
    by_rate_symbols = [symbol for symbol in curves if symbol in rates]
    estimated = [symbol for symbol in curves if symbol not in rates]
    parts: list[str] = []
    if by_rate_symbols:
        parts.append("配置保证金比例×开仓价×乘数")
    if estimated:
        parts.append("10% 估算（" + "、".join(estimated) + "）")
    margin_source = "；".join(parts) if parts else "没有保证金数据"
    margin_series: list[float] = []
    concurrent: list[int] = []
    for day in days:
        stamp = _parse_day(day)
        if stamp is None:
            margin_series.append(0.0)
            concurrent.append(0)
            continue
        day_margin = 0.0
        holding = 0
        for symbol in curves:
            amount, has_position = _open_margin(
                result_of[symbol],
                symbol,
                stamp,
                margin_rate=rates.get(symbol),
            )
            day_margin += amount * weight_of.get(symbol, 0.0)
            if has_position:
                holding += 1
        margin_series.append(day_margin)
        concurrent.append(holding)

    # 组合层面的成交盈亏要按权重缩放，否则和已缩放的权益曲线对不上。
    # 权重为 0 的腿不参与组合，成交也不计入，避免 0 盈亏成交拉低胜率。
    trades: list[Any] = []
    for leg in kept:
        symbol = str(getattr(leg, "symbol", ""))
        weight = weight_of.get(symbol, 0.0)
        if weight <= 0:
            continue
        for item in list(getattr(leg.result, "trades", None) or []):
            scaled = copy.copy(item)
            scaled.pnl = _number(getattr(item, "pnl", 0)) * weight
            trades.append(scaled)
    # 按开仓时间排序，保证汇总绩效与输入顺序无关。
    trades.sort(key=lambda item: (str(getattr(item, "entry_time", "")), str(getattr(item, "symbol", ""))))
    performance = calc_performance(trades, portfolio_equity, times=days)

    contributions: dict[str, dict[str, float]] = {}
    total_profit = 0.0
    for symbol, curve in curves.items():
        base = curve[0][1]
        end_value = last_value.get(symbol, base)
        weight = weight_of.get(symbol, 0.0)
        profit = weight * capital * (end_value / base - 1.0) if abs(base) > 1e-12 else 0.0
        total_profit += profit
        leg_trades = next((leg.result for leg in kept if str(getattr(leg, "symbol", "")) == symbol), None)
        net_pnl = sum(_number(getattr(t, "pnl", 0)) for t in list(getattr(leg_trades, "trades", None) or []))
        contributions[symbol] = {
            "net_pnl": net_pnl * weight,
            "profit": profit,
            "weight": weight,
        }
    for symbol, item in contributions.items():
        item["profit_share"] = (item["profit"] / total_profit) if abs(total_profit) > 1e-9 else 0.0

    returns = {symbol: _daily_returns(curve) for symbol, curve in curves.items()}
    correlation = {
        left: {right: (1.0 if left == right else _pearson(returns[left], returns[right])) for right in curves}
        for left in curves
    }

    # 品种价格日收益相关（与策略收益相关对照）
    price_returns_by_symbol = {
        str(getattr(leg, "symbol", "")): _price_daily_returns(getattr(leg, "result", None))
        for leg in kept
    }
    price_returns_by_symbol = {k: v for k, v in price_returns_by_symbol.items() if v}
    price_correlation: dict[str, dict[str, float]] = {}
    if len(price_returns_by_symbol) >= 2:
        price_correlation = {
            left: {
                right: (
                    1.0
                    if left == right
                    else _pearson(price_returns_by_symbol[left], price_returns_by_symbol[right])
                )
                for right in price_returns_by_symbol
            }
            for left in price_returns_by_symbol
        }

    # 相关性分档：同向越高越像同一笔风险；负相关反而能对冲，算分散有效。
    correlation_pairs: list[dict[str, Any]] = []
    if len(curves) >= 2:
        names = list(curves)
        for index, left in enumerate(names):
            for right in names[index + 1 :]:
                value = _number(correlation[left].get(right))
                if value >= CORR_HIGH:
                    level, hint = "高", "同向，按同一风险来源控制总仓位"
                elif value >= CORR_MID:
                    level, hint = "中", "可同时持有，但两条腿别都加到满仓"
                elif value <= -CORR_MID:
                    level, hint = "反向", "能对冲，分散有效"
                else:
                    level, hint = "低", "分散有效"
                correlation_pairs.append(
                    {"a": left, "b": right, "value": value, "level": level, "hint": hint}
                )
        high = [
            f"{item['a']}×{item['b']} {item['value']:+.2f}"
            for item in correlation_pairs
            if item["level"] == "高"
        ]
        if high:
            notes.append(f"{'、'.join(high)} 日收益相关性偏高，按同一风险来源控制总仓位")

    peak_margin = max(margin_series) if margin_series else 0.0
    result.update(
        {
            "symbols": list(curves),
            "weights": {symbol: weight_of.get(symbol, 0.0) for symbol in curves},
            "equity": portfolio_equity,
            "equity_times": days,
            "performance": performance,
            "start": days[0],
            "end": days[-1],
            "margin_peak": peak_margin,
            "margin_peak_pct": (peak_margin / capital) if capital > 1e-9 else 0.0,
            "margin_source": margin_source,
            "max_concurrent": max(concurrent) if concurrent else 0,
            "avg_concurrent": (sum(concurrent) / len(concurrent)) if concurrent else 0.0,
            "contributions": contributions,
            "correlation": correlation,
            "correlation_pairs": correlation_pairs,
            "price_correlation": price_correlation,
            "cash": cash,
            "notes": notes,
        }
    )
    if max_margin_usage is not None and max_margin_usage > 0:
        # 配置里 margin_usage_pct 是百分数（80 表示 80%），这里换算后再比。
        result["margin_ok"] = (result["margin_peak_pct"] * 100.0) <= float(max_margin_usage) + 1e-9
    # 压力：交易所把保证金比例上调 50% 时，同样的持仓需要多少资金。
    stress_peak = peak_margin * 1.5
    result["margin_stress_peak"] = stress_peak
    result["margin_stress_pct"] = (stress_peak / capital) if capital > 1e-9 else 0.0
    if max_margin_usage is not None and max_margin_usage > 0:
        result["margin_stress_ok"] = (result["margin_stress_pct"] * 100.0) <= float(max_margin_usage) + 1e-9
    # 共享资金账：所有腿抢同一个保证金池，开不起就拒开。
    shared_result = simulate_shared_capital(
        kept,
        initial_capital=capital,
        margin_rates=rates,
        max_margin_usage=max_margin_usage if max_margin_usage is not None else 100.0,
        daily_loss_limit=daily_loss_limit,
        risk_pct=risk_pct,
        slippage_by_symbol=slippage_by_symbol,
        allowed_slip_ticks=allowed_slip_ticks,
        max_heat_pct=max_heat_pct,
        budget_cfg=budget_cfg,
    )
    result["shared_capital"] = shared_result
    # ── 60.22.6: mode="shared" — 让共享资金撮合结果成为主输出 ────
    # 理想模型（各腿独立资金，永远有分配资金） → 共享保证金池（vn.py 风格）
    if mode == "shared":
        # 1. 保留理想模型作为 reference
        result["ideal_equity"] = portfolio_equity
        result["ideal_equity_times"] = list(days)
        # 2. 用 shared 的真实权益作为主 equity（前向填充到全交易日时间轴）
        shared_equity_raw = shared_result.get("equity") or []
        shared_times_raw = shared_result.get("equity_times") or []
        if shared_equity_raw and shared_times_raw:
            fc = _forward_fill_to_days(shared_times_raw, shared_equity_raw, list(days), capital)
            result["equity"] = fc
            result["equity_times"] = list(days)
            # 3. 用共享资金的真实撮合结果重算 performance（基于 equity 曲线）
            # 无逐笔成交对象时走权益路径：回撤/Sharpe 从曲线算，不再因空成交列表整段归零
            result["performance"] = calc_performance(
                [], fc, times=list(days)
            )
            # 旁注：本模式 Sharpe 是权益差分口径，不是每笔盈亏口径
            notes.append(
                "共享资金绩效：回撤/Sharpe/Sortino 按合并权益曲线；"
                "收益率分母仍看峰值保证金时勿与「净盈亏÷本金」混读"
            )
            # 4. 用共享资金的真实保证金峰值
            result["margin_peak"] = shared_result.get("margin_peak", peak_margin)
            result["margin_peak_pct"] = (
                float(shared_result.get("margin_peak", 0)) / capital
                if capital > 1e-9
                else 0.0
            )
            result["margin_source"] = "共享保证金池（vn.py 风格）"
            # 5. 风险也重算
            # 与单次回测共用 L2：日波动 / VaR / CVaR
            result["risk"] = risk_summary(fc, days, correlation, capital=capital)
        else:
            # 共享资金没有成交（全被拒）→ 保留理想模型，记一条 note
            notes.append("共享资金模式下无可用成交，保留理想模型")
    else:
        result["risk"] = risk_summary(portfolio_equity, days, correlation, capital=capital)

    # ═══════════════════════════════════════════════════════════════════
    # 60.22.8: 腿级独立评价 + Calmar + 风险贡献 + 分散化 + 模拟vs理想
    # ═══════════════════════════════════════════════════════════════════

    # 1. 每条腿独立评价（对原始 result_of[symbol] 调 calc_performance）
    leg_perfs: dict[str, Any] = {}
    for symbol, orig_result in result_of.items():
        trades = list(getattr(orig_result, "trades", []) or [])
        eq = list(getattr(orig_result, "equity", []) or [])
        eq_times = list(getattr(orig_result, "equity_times", []) or [])
        if eq and len(eq) >= 2:
            lp = calc_performance(trades, eq, times=eq_times or None)
            leg_perfs[symbol] = lp
        else:
            leg_perfs[symbol] = None
    result["leg_performances"] = leg_perfs

    # 2. Calmar Ratio = 年化收益率 / 最大回撤
    perf = result.get("performance")
    if perf is not None and perf.max_drawdown_pct > 1e-9 and len(days) > 1:
        total_ret = (result["equity"][-1] / result["equity"][0] - 1.0) if result.get("equity") else 0.0
        annualized = (1.0 + total_ret) ** (252.0 / len(days)) - 1.0
        result["calmar"] = annualized / perf.max_drawdown_pct if perf.max_drawdown_pct > 1e-9 else 0.0

    # 3. 风险贡献 + 分散化比率（从日收益协方差矩阵算）
    # 需要 numpy / pandas 做矩阵运算
    try:
        import numpy as np

        daily_returns: dict[str, list[float]] = {}
        for symbol, curve_pairs in curves.items():
            mapping = dict(curve_pairs)
            rets: list[float] = []
            prev_val: float | None = None
            for day in days:
                val = mapping.get(day)
                if val is None:
                    continue
                if prev_val and abs(prev_val) > 1e-12:
                    rets.append(val / prev_val - 1.0)
                prev_val = val
            # 前向填充到 days 长度（与 equity 对齐）
            if len(rets) < len(days) - 1 and rets:
                rets = rets + [rets[-1]] * (len(days) - 1 - len(rets))
            daily_returns[symbol] = rets
        syms_order = [s for s in daily_returns if len(daily_returns[s]) >= 2]
        if len(syms_order) >= 2:
            # 堆叠成矩阵 (n_days × n_symbols)
            max_len = min(len(daily_returns[s]) for s in syms_order)
            matrix = np.array([daily_returns[s][:max_len] for s in syms_order]).T
            if matrix.shape[0] >= 5:  # 至少 5 天样本
                cov = np.cov(matrix, rowvar=False)
                weights_arr = np.array([weight_of.get(s, 0.0) for s in syms_order])
                weights_arr = weights_arr / max(weights_arr.sum(), 1e-12)
                port_vol = math.sqrt(float(weights_arr @ cov @ weights_arr))
                # 风险贡献：每个腿对组合方差的边际贡献
                marginal = cov @ weights_arr  # ∂σ²/∂w_i
                risk_contrib = weights_arr * marginal / max(port_vol ** 2, 1e-24)
                result["risk_contribution"] = {
                    syms_order[i]: float(risk_contrib[i]) for i in range(len(syms_order))
                }
                # 分散化比率 = Σ(w_i × σ_i) / σ_portfolio
                ind_vols = np.sqrt(np.diag(cov))
                weighted_ind_vol = float(weights_arr @ ind_vols)
                result["diversification_ratio"] = (
                    weighted_ind_vol / port_vol if port_vol > 1e-12 else 0.0
                )
    except Exception:
        pass  # numpy 不可用或样本不够，跳过

    # 4. mode="shared" 时：模拟 vs 理想 gap
    if mode == "shared" and result.get("ideal_equity") and result.get("equity"):
        ideal_end = result["ideal_equity"][-1]
        actual_end = result["equity"][-1]
        if abs(ideal_end) > 1e-9:
            result["equity_gap_pct"] = (actual_end - ideal_end) / ideal_end

    return result


def portfolio_exposure_diagnosis(
    portfolio: dict[str, Any] | None,
    *,
    scope: str = "组合",
) -> list[dict[str, Any]]:
    """把组合回测的保证金 / 压力 / 热度 / 共享池拒开统一成诊断条目。

    返回格式与 evaluation_diagnosis / overfit_diagnosis 一致，便于直接并入
    全流程报告和界面诊断列表。
    """
    if not isinstance(portfolio, dict) or not portfolio:
        return []
    prefix = f"{scope} " if scope else ""
    out: list[dict[str, Any]] = []
    capital = _number(portfolio.get("initial_capital"))
    margin_peak = _number(portfolio.get("margin_peak"))
    margin_pct = _number(portfolio.get("margin_peak_pct"))
    margin_limit = portfolio.get("max_margin_usage")
    limit_val = _number(margin_limit) if margin_limit is not None else 0.0
    if limit_val > 0:
        ok = margin_pct * 100.0 <= limit_val + 1e-9
        out.append(
            {
                "item": f"{prefix}保证金占用",
                "current": f"{margin_pct:.1%}（峰值 {margin_peak:,.0f} / 资金 {capital:,.0f}）",
                "threshold": f"≤ {limit_val:g}%",
                "severity": "info" if ok else "block",
                "suggestion": (
                    "组合保证金占用在上限内"
                    if ok
                    else "降低品种数量或单腿权重，或上调 risk.margin_usage_pct / 增加资金；超限开仓在共享资金池会被拒开"
                ),
            }
        )
        stress_pct = _number(portfolio.get("margin_stress_pct"))
        if stress_pct > 0 and stress_pct * 100.0 > limit_val + 1e-9:
            out.append(
                {
                    "item": f"{prefix}压力保证金",
                    "current": f"保证金比例上调 50% 后占用 {stress_pct:.1%}",
                    "threshold": f"≤ {limit_val:g}%",
                    "severity": "warn",
                    "suggestion": "交易所上调保证金时会超限，建议把正常占用压到上限的 2/3 以内，预留缓冲",
                }
            )
    shared = portfolio.get("shared_capital") or {}
    heat_limit = portfolio.get("max_heat_pct")
    heat_val = _number(heat_limit) if heat_limit is not None else 0.0
    heat_budget = _number(shared.get("heat_budget"))
    if heat_val > 0 and heat_budget > 0:
        heat_pct = _number(shared.get("heat_peak_pct"))
        heat_peak = _number(shared.get("heat_peak"))
        heat_ok = heat_pct * 100.0 <= heat_val + 1e-9
        out.append(
            {
                "item": f"{prefix}风险热度",
                "current": f"{heat_pct:.1%}（峰值 {heat_peak:,.0f} / 预算 {heat_budget:,.0f}）",
                "threshold": f"≤ {heat_val:g}%",
                "severity": "info" if heat_ok else "warn",
                "suggestion": (
                    "组合风险热度在上限内"
                    if heat_ok
                    else "降低单笔风险 risk_per_trade_pct 或减少同时持仓腿数，或上调 risk.portfolio.max_heat_pct"
                ),
            }
        )
    if shared:
        total = int(_number(shared.get("trades_total")))
        rejected = int(_number(shared.get("trades_rejected")))
        if rejected > 0:
            reason_counts: dict[str, int] = {}
            for row in shared.get("rejected") or []:
                reason = str((row or {}).get("reason") or "未知原因")
                reason_counts[reason] = reason_counts.get(reason, 0) + 1
            top_reason = max(reason_counts, key=reason_counts.get) if reason_counts else ""
            out.append(
                {
                    "item": f"{prefix}共享资金池拒开",
                    "current": (
                        f"接受 {total - rejected} / 拒开 {rejected} / 共 {total} 笔"
                        + (f"（主因：{top_reason}）" if top_reason else "")
                    ),
                    "threshold": "拒开 0 笔",
                    "severity": "warn",
                    "suggestion": "共享保证金池不够或热度/日亏限额触发，调低单腿风险或增加资金后复跑组合验证",
                }
            )
        blocked_days = list(shared.get("blocked_days") or [])
        daily_limit = _number(portfolio.get("daily_loss_limit"))
        if daily_limit > 0 and blocked_days:
            out.append(
                {
                    "item": f"{prefix}日亏熔断",
                    "current": f"{len(blocked_days)} 个交易日触发（{'、'.join(blocked_days[:5])}）",
                    "threshold": f"日亏 ≤ {daily_limit:,.0f}",
                    "severity": "warn",
                    "suggestion": "当日亏损达到上限后后续开仓会被拒绝；降低同时持仓/单笔风险，或结合资金调整 risk.max_daily_loss",
                }
            )
    if not out:
        out.append(
            {
                "item": f"{prefix}敞口限额",
                "current": f"保证金峰值 {margin_pct:.1%}",
                "threshold": "未设置组合敞口限额",
                "severity": "info",
                "suggestion": "可在全流程页或 config 的 risk.margin_usage_pct / risk.portfolio.max_heat_pct 设置组合限额",
            }
        )
    return out


# 向后兼容别名（手册里叫 combine_backtest_results）
combine_backtest_results = combine_results


@dataclass
class PortfolioLeg:
    """一条腿：单品种结果 + 分配权重。"""

    symbol: str
    result: Any
    weight: float = 0.0
    skipped: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


def _margin_inputs(
    cfg: dict[str, Any] | None, symbols: list[str]
) -> dict[str, float]:
    """从配置读保证金比例（小数，如 0.2274）。

    这是唯一口径：占用 = 开仓价 × 每手数量 × 比例。
    没填比例的品种合并时按 10% 估算并在结果里点名。
    """
    from src.account.slippage_log import product_of

    contracts = _box((cfg or {}).get("risk")).get("contracts") or {}
    by_rate: dict[str, float] = {}
    for symbol in symbols:
        row = _box(contracts.get(product_of(symbol)))
        rate = _number(row.get("margin_rate_pct"))
        if rate > 0:
            by_rate[symbol] = rate / 100.0
    return by_rate


def run_portfolio_backtest(
    cfg: dict[str, Any],
    symbols: Iterable[str] | None = None,
    *,
    legs: Iterable[Any] | None = None,
    engine: str | None = None,
    mode: str = "equal",
    caps: dict[str, float] | None = None,
    risk_budget: dict[str, float] | None = None,
    initial_capital: float | None = None,
    runner: Callable[..., Any] | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
    cancel: Callable[[], bool] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """逐腿跑单品种回测，再按权重合成组合结果。

    symbols：各腿都用全局 engine / 配置周期；legs：逐腿指定合约、引擎、周期（优先于 symbols）。
    每腿都用同一份初始资金跑（不预先切分），合并时再按权重缩放；
    这样单腿数值与历史回测页完全一致，组合权益也能逐日复算。
    """
    if runner is None:
        from src.backtest.rollover import dispatch_backtest

        backtest_cfg = _box((cfg or {}).get("backtest"))
        chain_capital = bool(backtest_cfg.get("chain_capital", False))

        def runner(prepared: dict[str, Any], **call: Any) -> Any:
            call.setdefault("chain_capital", chain_capital)
            return dispatch_backtest(prepared, **call)

    capital = _number(initial_capital) if initial_capital is not None else _number(
        _box((cfg or {}).get("risk")).get("capital")
    )
    if capital <= 0:
        capital = 100_000.0

    skipped: list[dict[str, str]] = []
    wanted: list[dict[str, Any]] = []
    if legs is not None:
        for item in legs:
            box = _box(item)
            symbol = str(box.get("symbol") or "").strip()
            if not symbol:
                continue
            wanted.append(
                {
                    "symbol": symbol,
                    "engine": str(box.get("engine") or engine or "").strip(),
                    "timeframe": str(box.get("timeframe") or "").strip(),
                    "trail_timeframe": str(box.get("trail_timeframe") or "").strip(),
                    "params": box.get("params") if isinstance(box.get("params"), dict) else {},
                }
            )
    else:
        for item in symbols or []:
            symbol = str(item).strip()
            if not symbol:
                continue
            wanted.append(
                {"symbol": symbol, "engine": str(engine or ""), "timeframe": "", "trail_timeframe": ""}
            )
    # 同一合约只跑一条腿：持仓是每合约一个方向净仓，两条腿会互相覆盖止损。
    unique: list[dict[str, Any]] = []
    seen_symbols: set[str] = set()
    for item in wanted:
        key = item["symbol"].lower()
        if key in seen_symbols:
            skipped.append({"symbol": item["symbol"], "reason": "同一合约重复，只保留第一条腿"})
            continue
        seen_symbols.add(key)
        unique.append(item)
    wanted = unique

    legs_out: list[PortfolioLeg] = []
    total = len(wanted)
    for index, item in enumerate(wanted, start=1):
        symbol = item["symbol"]
        if cancel is not None and cancel():
            skipped.append({"symbol": symbol, "reason": "已取消"})
            continue
        if on_progress is not None:
            on_progress(index, total, symbol)
        call: dict[str, Any] = {"symbol": symbol, "initial_capital": capital}
        if item.get("engine"):
            call["engine"] = item["engine"]
        elif engine:
            call["engine"] = engine
        if item.get("timeframe"):
            call["timeframe"] = item["timeframe"]
        if item.get("trail_timeframe"):
            call["trail_timeframe"] = item["trail_timeframe"]
        try:
            leg_cfg = cfg_for_leg(cfg, item, symbol=symbol)
            one = runner(leg_cfg, **call, **kwargs)
        except Exception as exc:  # noqa: BLE001
            logger.debug("组合回测单腿失败 {}: {}", symbol, exc)
            skipped.append({"symbol": symbol, "reason": str(exc) or exc.__class__.__name__})
            continue
        legs_out.append(
            PortfolioLeg(
                symbol=symbol,
                result=one,
                extra={
                    "engine": item.get("engine", ""),
                    "timeframe": item.get("timeframe", ""),
                    "param_source": "leg" if item.get("params") else "template",
                },
            )
        )
    legs = legs_out

    allocated = allocate_weights(legs, mode, caps=caps, risk_budget=risk_budget)
    weight_of = allocated.get("weights") or {}
    for leg in legs:
        leg.weight = _number(weight_of.get(leg.symbol))
    from src.risk.limits_view import RiskLimitsView

    risk_box = _box((cfg or {}).get("risk"))
    usage_value = _number(risk_box.get("margin_usage_pct"))
    usage = usage_value if usage_value > 0 else None
    loss_value = _number(RiskLimitsView.from_risk(risk_box).max_daily_loss)
    risk_rate = _number(risk_box.get("risk_per_trade_pct"))
    risk_pct = (risk_rate / 100.0) if risk_rate > 0 else 0.01
    backtest_box = _box((cfg or {}).get("backtest"))
    raw_slip = backtest_box.get("slippage_by_symbol")
    slip_map = raw_slip if isinstance(raw_slip, dict) else None
    allowed_slip = _number(backtest_box.get("allowed_slip_ticks")) or 2.0
    portfolio_box = _box(_box((cfg or {}).get("risk")).get("portfolio"))
    heat_value = _number(portfolio_box.get("max_heat_pct"))
    by_rate = _margin_inputs(cfg, [leg.symbol for leg in legs])
    combined = combine_results(
        legs,
        initial_capital=capital,
        weights=weight_of,
        mode=str(allocated.get("mode") or mode),
        margin_rates=by_rate,
        max_margin_usage=usage,
        daily_loss_limit=loss_value if loss_value > 0 else None,
        risk_pct=risk_pct,
        slippage_by_symbol=slip_map,
        allowed_slip_ticks=allowed_slip,
        max_heat_pct=heat_value if heat_value > 0 else None,
        budget_cfg=cfg,
        note=str(allocated.get("note") or ""),
    )
    combined["skipped"] = skipped + list(combined.get("skipped") or [])
    combined["requested"] = [item["symbol"] for item in wanted]
    combined["engine"] = str(engine or "")
    combined["legs"] = [
        {
            "symbol": leg.symbol,
            "weight": leg.weight,
            "engine": str((leg.extra or {}).get("engine") or ""),
            "timeframe": str((leg.extra or {}).get("timeframe") or ""),
        }
        for leg in legs
    ]
    return combined


def _leg_text(item: dict[str, Any]) -> str:
    """一条腿的中文描述：策略中文名 · 周期 · 权重。认不出的部分跳过。"""
    from src.data.periods import canonical_period, period_label
    from src.strategy.factory import engine_label

    parts: list[str] = []
    engine = str(item.get("engine") or "")
    if engine:
        parts.append(engine_label(engine))
    tf = str(item.get("timeframe") or "")
    if tf:
        try:
            parts.append(period_label(canonical_period(tf)))
        except Exception:  # noqa: BLE001
            parts.append(tf)
    weight = _number(item.get("weight"))
    if weight > 0:
        parts.append(f"{weight:.0%}")
    return " · ".join(parts)


def format_portfolio_lines(portfolio: dict[str, Any]) -> list[str]:
    """把组合结果收成中文摘要行。面板式分组展示，事实陈述。

    60.22.8 重写为面板式：组合概览 → 腿级独立评价 → 资金挤压 → 分散化 → 压力测试。
    """
    if not portfolio or not portfolio.get("symbols"):
        reason = "、".join(
            f"{item.get('symbol', '?')}（{item.get('reason', '无结果')}）"
            for item in (portfolio or {}).get("skipped") or []
        )
        return [f"没有可用腿：{reason or '每个品种都没跑出结果'}"]

    perf = portfolio.get("performance")
    symbols = list(portfolio.get("symbols") or [])
    capital = _number(portfolio.get("initial_capital"))
    equity = list(portfolio.get("equity") or [])
    end_value = _number(equity[-1]) if equity else 0.0
    total_ret = (end_value / capital - 1.0) if capital > 1e-9 else 0.0
    n_days = len(equity) if equity else 0
    mode = str(portfolio.get("mode") or "equal")
    label = MODE_LABELS.get(mode, mode)

    lines: list[str] = []

    # ── 面板 1：组合概览 ────────────────────────────────────────────────
    lines.append(
        f"═══ 组合概览 ═══  {len(symbols)} 个品种 · {label} · 初始 {capital:,.0f} · "
        f"{portfolio.get('start') or '—'} → {portfolio.get('end') or '—'}（{n_days} 交易日）"
    )
    described = [
        f"{item.get('symbol')} {_leg_text(item)}".strip()
        for item in portfolio.get("legs") or []
        if item.get("symbol")
    ]
    if described:
        lines.append("腿配置    " + " ｜ ".join(described))

    # 核心指标一行
    core_parts = [f"期末 {end_value:,.0f}（{total_ret:+.2%}）"]
    if perf is not None:
        md_pct = _number(getattr(perf, "max_drawdown_pct", 0.0))
        md_val = _number(getattr(perf, "max_drawdown", 0.0))
        core_parts.append(f"回撤 {md_val:,.0f}（{md_pct:.1%}）")
        sharpe = _number(getattr(perf, "sharpe", 0.0))
        sortino = _number(getattr(perf, "sortino", 0.0))
        if sharpe or sortino:
            core_parts.append(f"Sharpe {sharpe:.2f} · Sortino {sortino:.2f}")
    calmar = _number(portfolio.get("calmar", 0.0))
    if calmar:
        core_parts.append(f"Calmar {calmar:.2f}")
    lines.append("绩效      " + "  ·  ".join(core_parts))

    # 胜率 / 盈亏比 / 年化 / Ulcer / 暴露
    sub_parts: list[str] = []
    if perf is not None:
        if getattr(perf, "trades", 0) > 0:
            wr = _number(getattr(perf, "win_rate", 0.0))
            payoff = _number(getattr(perf, "payoff", 0.0))
            sub_parts.append(f"胜率 {wr:.1%} · 盈亏比 {payoff:.2f}")
            tr = _number(getattr(perf, "trades", 0))
            sub_parts.append(f"{tr} 笔")
        ulcer = _number(getattr(perf, "ulcer", 0.0))
        if ulcer:
            sub_parts.append(f"Ulcer {ulcer:.2f}")
        exp = _number(getattr(perf, "exposure", 0.0))
        if exp:
            sub_parts.append(f"持仓暴露 {exp:.1%}")
        if n_days > 1 and capital > 1e-9:
            ann = (1.0 + total_ret) ** (252.0 / n_days) - 1.0
            sub_parts.append(f"年化 {ann:+.2%}")
    risk = portfolio.get("risk")
    if risk:
        # risk_summary 返回 dict：{'var': {'95': ..., '99': ...}, 'cvar': ...}
        var95_val = 0.0
        if isinstance(risk, dict):
            var_box = risk.get("var") if isinstance(risk.get("var"), dict) else {}
            var95_val = _number(var_box.get("95", 0.0)) or _number(risk.get("var_95", 0.0))
        else:
            var95_val = _number(getattr(risk, "var_95", 0.0))
        if var95_val:
            # VaR 来自 risk_summary 是收益率（0.012 = 1.2%），乘以资本金变成金额
            var95_amount = var95_val * capital if capital > 1e-9 else var95_val
            sub_parts.append(f"VaR95 {var95_amount:,.0f}")
    if sub_parts:
        lines.append("          " + "  ·  ".join(sub_parts))

    # ═══════ 面板 2：腿级独立评价 ═══════
    leg_perfs = portfolio.get("leg_performances") or {}
    if leg_perfs:
        lines.append("═══ 腿级独立评价 ═══  哪条腿拖后腿一目了然")
        header = f"  {'品种':<8} {'Sharpe':>8} {'胜率':>7} {'收益率':>10} {'回撤':>10} {'贡献':>10}"
        lines.append(header)
        contributions = portfolio.get("contributions") or {}
        weights_map = portfolio.get("weights") or {}
        for symbol in symbols:
            lp = leg_perfs.get(symbol)
            contr = contributions.get(symbol, {})
            profit = _number(contr.get("profit", 0.0)) if isinstance(contr, dict) else 0.0
            weight = _number(weights_map.get(symbol, 0.0)) * 100.0
            if lp is not None:
                s = _number(getattr(lp, "sharpe", 0.0))
                wr = _number(getattr(lp, "win_rate", 0.0))
                # 腿收益率 = end equity / start equity - 1（已在 curves 里对齐）
                leg_ret = ""
                md_pct = _number(getattr(lp, "max_drawdown_pct", 0.0))
                lines.append(
                    f"  {symbol:<8} {s:>8.2f} {wr:>6.1%} {leg_ret:>10} {md_pct:>9.1%} {profit:>+10,.0f}  "
                    f"权重 {weight:.0f}%"
                )
            else:
                lines.append(f"  {symbol:<8}  (无数据)")

    # ═══════ 面板 3：资金挤压（mode=shared 时）═══════
    shared = portfolio.get("shared_capital") or {}
    gap_pct = _number(portfolio.get("equity_gap_pct", 0.0))
    if shared or gap_pct:
        lines.append("═══ 资金挤压（vn.py 共享保证金池撮合）═══")
        # 模拟 vs 理想
        ideal_eq = portfolio.get("ideal_equity")
        if ideal_eq and equity:
            ideal_end = ideal_eq[-1]
            actual_end = equity[-1]
            lines.append(
                f"  模拟期末 {actual_end:,.0f} vs 理想期末 {ideal_end:,.0f}  "
                f"gap {gap_pct:+.2%}（负=共享资金让结果变差）"
            )
        if shared:
            total_trades = int(_number(shared.get("trades_total")))
            if total_trades > 0:
                accepted = int(_number(shared.get("trades_accepted")))
                rejected = int(_number(shared.get("trades_rejected")))
                lines.append(
                    f"  撮合结果：接受 {accepted} 笔 / 拒开 {rejected} 笔 / 共 {total_trades} 笔  "
                    f"拒开率 {rejected / max(total_trades, 1):.1%}"
                )
                pnl_gap = _number(shared.get("pnl_gap"))
                if pnl_gap:
                    lines.append(f"  盈亏差额（拒开损失）: {pnl_gap:+,.0f}")
            peak = _number(shared.get("margin_peak"))
            peak_pct = _number(shared.get("margin_peak_pct"))
            if peak:
                lines.append(f"  保证金峰值 {peak:,.0f}（{peak_pct:.1%}）")
            heat_budget = _number(shared.get("heat_budget"))
            if heat_budget > 0:
                heat_peak = _number(shared.get("heat_peak"))
                heat_pct = _number(shared.get("heat_peak_pct"))
                lines.append(f"  风险热度 峰值 {heat_peak:,.0f}（{heat_pct:.1%} / 上限 {heat_budget:,.0f}）")
            blocked = list(shared.get("blocked_days") or [])
            if blocked:
                lines.append(f"  日亏熔断 {len(blocked)} 个交易日：{'、'.join(blocked[:5])}")

    # ═══════ 面板 4：保证金 & 同时持仓 ═══════
    margin = _number(portfolio.get("margin_peak"))
    margin_pct = _number(portfolio.get("margin_peak_pct"))
    lines.append(
        f"═══ 保证金 & 持仓 ═══  峰值 {margin:,.0f}（{margin_pct:.1%}，"
        f"{portfolio.get('margin_source') or '口径未知'}）"
    )
    lines.append(
        f"  同时持仓最多 {int(_number(portfolio.get('max_concurrent')))} 个品种"
        f"，平均 {_number(portfolio.get('avg_concurrent')):.1f} 个"
    )
    stress_pct = _number(portfolio.get("margin_stress_pct"))
    if stress_pct > 0:
        stress_ok = portfolio.get("margin_stress_ok")
        verdict = "在上限内" if stress_ok else ("超出上限" if stress_ok is False else "上限未知")
        lines.append(f"  压力测试：保证金比例上调 50% 后占用 {stress_pct:.1%}（{verdict}）")

    # ═══════ 面板 5：分散化 ═══════
    lines.append("═══ 分散化 ═══  相关性低 + 风险贡献均衡 = 分散有效")
    corr_pairs = portfolio.get("correlation_pairs") or []
    if corr_pairs:
        pair_strs = [
            f"{item.get('a')}×{item.get('b')} {_number(item.get('value')):+.2f}（{item.get('level')}）"
            for item in corr_pairs
        ]
    else:
        pair_strs = []
        corr = portfolio.get("correlation") or {}
        for i, left in enumerate(symbols):
            for right in symbols[i + 1 :]:
                value = _number((corr.get(left) or {}).get(right))
                pair_strs.append(f"{left}×{right} {value:+.2f}")
    if pair_strs:
        lines.append("  相关性：" + " · ".join(pair_strs))
    risk_contrib = portfolio.get("risk_contribution") or {}
    if risk_contrib:
        rc_strs = [f"{sym} {_number(risk_contrib[sym]):.1%}" for sym in symbols if sym in risk_contrib]
        if rc_strs:
            lines.append("  风险贡献：" + " · ".join(rc_strs))
    dr = _number(portfolio.get("diversification_ratio", 0.0))
    if dr:
        verdict = "分散有效（>1）" if dr > 1.0 else "分散不足（≤1）"
        lines.append(f"  分散化比率：{dr:.2f}  — {verdict}")

    # ═══════ 面板 6：品种贡献 & 权重 ═══════
    shares = []
    for symbol, item in (portfolio.get("contributions") or {}).items():
        shares.append(f"{symbol} {_number(item.get('profit')):+,.0f}")
    if shares:
        lines.append("═══ 品种贡献 ═══  " + " · ".join(shares))
    weights = portfolio.get("weights") or {}
    if weights:
        lines.append(
            "═══ 权重 ═══  "
            + " · ".join(f"{symbol} {_number(weight):.0%}" for symbol, weight in weights.items())
        )

    # ═══════ 面板 7：口径 & 跳过 ═══════
    notes = [str(item) for item in (portfolio.get("notes") or []) if str(item)]
    if notes:
        lines.append("═══ 口径说明 ═══  " + "；".join(notes))
    skipped = portfolio.get("skipped") or []
    if skipped:
        lines.append(
            "═══ 已跳过 ═══  "
            + "；".join(f"{item.get('symbol', '?')}（{item.get('reason', '无结果')}）" for item in skipped)
        )
    return lines
