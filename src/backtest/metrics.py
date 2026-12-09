"""
回测绩效指标
功能：胜率、盈亏比、最大回撤、收益等，方便对比参数好坏。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from src.domain.contracts import MARGIN_RATE
from src.domain.pnl_stats import summarize_pnl
from src.domain.trade import TradeRecord


# 兜底保证金比例统一从 src.domain.contracts.MARGIN_RATE 取（0.10 = 10%）。
# 收益率只用这个比例估算每笔要交的保证金。不改变开仓手数，也不参与优选排名。


def peak_margin(
    trades: list[TradeRecord],
    multiplier: float,
    margin_rate: float = MARGIN_RATE,
) -> float:
    """
    这次测试里，拿住一笔仓实际要交的保证金，取占用最多的那一笔。

    保证金 = 开仓价 × 合约乘数 × 手数 × 保证金比例。
    前后两笔不会同时拿着，所以不把每一笔保证金加在一起。
    """
    mult = float(multiplier or 0)
    rate = float(margin_rate or 0)
    if mult <= 0 or rate <= 0:
        return 0.0
    peak = 0.0
    for trade in trades:
        price = float(getattr(trade, "entry_price", 0) or 0)
        volume = int(getattr(trade, "volume", 0) or 0)
        if price <= 0 or volume <= 0:
            continue
        peak = max(peak, price * mult * volume * rate)
    return peak


def resolve_margin_rate(
    cfg: dict[str, Any] | None, symbol: str, backtest_cfg: dict[str, Any] | None
) -> float:
    """收益率分母的保证金比例（小数，0.10 = 10%）。

    优先用品种与合约表里该品种的真实保证金比例（margin_rate_pct 是百分数，除以 100）；
    表里没填再退回 backtest.margin_rate 全局估算；都没有或非法时用 MARGIN_RATE 兜底。
    仅用于收益率展示估算，不影响开仓手数。
    """
    from src.account.slippage_log import product_of

    contracts = ((cfg or {}).get("risk") or {}).get("contracts") or {}
    row = contracts.get(product_of(symbol)) or {}
    try:
        table_pct = float(row.get("margin_rate_pct") or 0)
    except (TypeError, ValueError):
        table_pct = 0.0
    if table_pct > 0:
        return table_pct / 100.0
    raw = (backtest_cfg or {}).get("margin_rate", MARGIN_RATE)
    try:
        rate = float(raw)
    except (TypeError, ValueError):
        return MARGIN_RATE
    return rate if 0 < rate <= 1 else MARGIN_RATE


@dataclass
class Performance:
    trades: int = 0
    wins: int = 0
    losses: int = 0
    win_rate: float = 0.0
    net_pnl: float = 0.0
    gross_profit: float = 0.0
    gross_loss: float = 0.0
    profit_factor: float = 0.0
    avg_win: float = 0.0
    avg_loss: float = 0.0
    # 平均盈利 ÷ 平均亏损。没有亏损笔时为 0，界面会写成「算不出」。
    payoff: float = 0.0
    # 无单位：胜率×净盈亏比 − (1−胜率)。每亏 1 元风险期望换回多少。没有亏损笔时为 0。
    expectancy: float = 0.0
    max_drawdown: float = 0.0
    max_drawdown_pct: float = 0.0
    # 批次1可信度底座新增：每笔盈亏口径的风险指标。样本不足时为 0，展示处标注「算不出」。
    sharpe: float = 0.0  # 每笔盈亏均值÷标准差；有时间跨度时已按 sqrt(年成交笔数) 年化
    sortino: float = 0.0  # 均值÷下行标准差（min(pnl,0) 的均方根）
    sharpe_annualized: bool = False  # True 表示 sharpe/sortino 已年化；False 为未年化原始值
    ulcer: float = 0.0  # Ulcer Index：权益回撤百分比的平方均值开方
    exposure: float = 0.0  # 持仓暴露：持仓时长之和÷数据总跨度（0~1）
    turnover: float = 0.0  # 换手率：年成交笔数；无时间跨度时为 0
    cost_ratio: float = 0.0  # 成本占比：总手续费÷毛盈利
    score: float = 0.0
    # 收益率 = 净盈亏 ÷ 这次峰值占用保证金；没有保证金可除时为 None（展示成 —）
    return_rate: float | None = None
    # 回撤持续天数：权益峰值到谷底隔了多少自然日；没有时间轴时为 0
    drawdown_days: int = 0
    # 年化收益：净盈亏/本金 再按自然日折年；算不出时为 None
    annual_return: float | None = None
    # 单笔极值：最大盈利、最大亏损（通常为负）、最大盈利占净利润比例
    max_win: float = 0.0
    max_loss: float = 0.0
    max_win_share: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "trades": self.trades,
            "wins": self.wins,
            "losses": self.losses,
            "win_rate": round(self.win_rate, 4),
            "net_pnl": round(self.net_pnl, 2),
            "gross_profit": round(self.gross_profit, 2),
            "gross_loss": round(self.gross_loss, 2),
            "profit_factor": round(self.profit_factor, 4),
            "avg_win": round(self.avg_win, 2),
            "avg_loss": round(self.avg_loss, 2),
            "payoff": round(self.payoff, 4),
            "expectancy": round(self.expectancy, 4),
            "max_drawdown": round(self.max_drawdown, 2),
            "max_drawdown_pct": round(self.max_drawdown_pct, 4),
            "sharpe": round(self.sharpe, 4),
            "sortino": round(self.sortino, 4),
            "sharpe_annualized": self.sharpe_annualized,
            "ulcer": round(self.ulcer, 4),
            "exposure": round(self.exposure, 4),
            "turnover": round(self.turnover, 4),
            "cost_ratio": round(self.cost_ratio, 4),
            "score": round(self.score, 4),
            "return_rate": (
                None if self.return_rate is None else round(float(self.return_rate), 6)
            ),
            "drawdown_days": int(self.drawdown_days or 0),
            "annual_return": (
                None
                if self.annual_return is None
                else round(float(self.annual_return), 6)
            ),
            "max_win": round(self.max_win, 2),
            "max_loss": round(self.max_loss, 2),
            "max_win_share": (
                None
                if self.max_win_share is None
                else round(float(self.max_win_share), 4)
            ),
        }


def compute_return_rate(net_pnl: float, margin_used: float) -> float | None:
    """
    收益率 = 净盈亏 ÷ 峰值占用保证金（与交叉测试同一口径）。
    分母≤0 时算不出，返回 None，避免界面误显示成 0%。
    """
    try:
        margin = float(margin_used or 0)
        if margin <= 1e-9:
            return None
        return float(net_pnl or 0) / margin
    except (TypeError, ValueError):
        return None


def format_return_rate_line(
    return_rate: float | None,
    *,
    margin_used: float | None = None,
    margin_rate: float | None = None,
) -> str:
    """历史回测报告里的收益率一行。"""
    if return_rate is None:
        return "收益率    —（没有保证金可除，算不出）"
    rate_txt = f"{float(return_rate) * 100:.1f}%"
    extra = "净盈亏÷峰值占用保证金"
    try:
        if margin_used is not None and float(margin_used) > 0:
            extra += f"；峰值保证金约 {float(margin_used):.0f} 元"
        if margin_rate is not None and float(margin_rate) > 0:
            extra += f"；比例按 {float(margin_rate):.0%}"
    except (TypeError, ValueError):
        pass
    return f"收益率    {rate_txt}（{extra}）"


def format_simple_extra_lines(perf: Any) -> list[str]:
    """
    历史回测补充三行：回撤持续天数、年化收益、单笔极值占比。
    只展示，不改评估门槛。
    """

    def pick(key: str, default: Any = None) -> Any:
        if isinstance(perf, dict):
            return perf.get(key, default)
        return getattr(perf, key, default)

    lines: list[str] = []
    dd_days = int(pick("drawdown_days", 0) or 0)
    if dd_days > 0:
        lines.append(f"回撤持续  {dd_days} 天（权益从峰值掉到谷底隔了多久）")
    else:
        lines.append("回撤持续  —（没有时间轴或未发生回撤，算不出天数）")

    annual = pick("annual_return", None)
    if annual is None:
        lines.append("年化收益  —（缺本金或起止日期，算不出）")
    else:
        lines.append(
            f"年化收益  {float(annual) * 100:.1f}%"
            "（净盈亏÷配置本金×252/自然日；与「收益率=净盈亏÷峰值保证金」分母不同）"
        )

    max_win = float(pick("max_win", 0) or 0)
    max_loss = float(pick("max_loss", 0) or 0)
    share = pick("max_win_share", None)
    if share is None:
        share_txt = "—"
    else:
        share_txt = f"{float(share) * 100:.0f}%"
    lines.append(
        f"单笔极值  最大盈利 {max_win:.0f} 元（占净利 {share_txt}）；"
        f"最大亏损 {max_loss:.0f} 元"
    )
    return lines


def attach_span_metrics(
    perf: Performance,
    *,
    capital: float,
    equity: list[float] | None,
    times: list[str] | None,
    start: Any = None,
    end: Any = None,
) -> Performance:
    """
    给绩效补上「回撤持续天数」「年化收益」。
    原理：天数看权益峰值→谷底；年化用评估同一套 annual_return（本金口径）。
    """
    from src.backtest.evaluation import annual_return, drawdown_duration

    perf.drawdown_days = int(drawdown_duration(list(equity or []), times))
    first = start
    last = end
    if (not first or not last) and times and len(times) >= 2:
        first = first or times[0]
        last = last or times[-1]
    if capital and first and last:
        perf.annual_return = float(annual_return(perf.net_pnl, float(capital), first, last))
    else:
        perf.annual_return = None
    return perf


def payoff_ratio(avg_win: float, avg_loss: float) -> float:
    """盈亏比 = 平均盈利 ÷ 平均亏损。没有亏损笔时算不出，返回 0。"""
    loss = float(avg_loss or 0)
    if loss <= 1e-9:
        return 0.0
    return float(avg_win or 0) / loss


def format_payoff_lines(
    avg_win: float,
    avg_loss: float,
    payoff: float | None = None,
) -> list[str]:
    """
    历史回测摘要里单独三行：平均盈利、平均亏损、盈亏比。

    盈亏比给凯利公式手填用，不要和「总盈利÷总亏损」的盈利因子混在一起。
    """
    win = float(avg_win or 0)
    loss = float(avg_loss or 0)
    ratio = payoff_ratio(win, loss) if payoff is None else float(payoff or 0)
    lines = [
        f"平均盈利  {win:.0f} 元",
        f"平均亏损  {loss:.0f} 元",
    ]
    if loss > 1e-9:
        lines.append(
            f"盈亏比    {ratio:.2f}（平均盈利÷平均亏损，可填凯利；不是盈利因子）"
        )
    else:
        lines.append("盈亏比    —（没有亏损笔，算不出；不能填凯利）")
    return lines


def format_risk_metrics_lines(perf: Any) -> list[str]:
    """渲染批次1新增风险指标：Sharpe / Sortino / Ulcer / 持仓暴露 / 换手率 / 成本占比。

    perf 可以是 Performance 或带这些键的 dict（旧数据缺键时安全降级）。
    值为 0/None 时写明「算不出/样本不足」，避免把缺失误读成真实 0。
    只展示，不参与排名或评估结论。
    """

    def pick(key: str, default: float = 0.0) -> float:
        if isinstance(perf, dict):
            v = perf.get(key, default)
        else:
            v = getattr(perf, key, default)
        try:
            return float(v)
        except (TypeError, ValueError):
            return default

    sharpe = pick("sharpe")
    sortino = pick("sortino")
    ulcer = pick("ulcer")
    exposure = pick("exposure")
    turnover = pick("turnover")
    cost_ratio = pick("cost_ratio")
    if isinstance(perf, dict):
        annualized = bool(perf.get("sharpe_annualized", False))
    else:
        annualized = bool(getattr(perf, "sharpe_annualized", False))

    trade_count = 0
    try:
        trade_count = int(
            perf.get("trades", 0) if isinstance(perf, dict) else getattr(perf, "trades", 0) or 0
        )
    except (TypeError, ValueError):
        trade_count = 0
    # 无成交却有 Sharpe 时，说明走了权益路径（共享资金等）
    path_mode = trade_count <= 0 and abs(sharpe) > 1e-9
    if path_mode:
        lines = ["—— 风险指标（权益曲线口径；与每笔盈亏口径不可混读）——"]
        sharpe_note = "相邻权益差分均值÷标准差"
    else:
        lines = ["—— 风险指标（每笔盈亏口径）——"]
        sharpe_note = "每笔盈亏均值÷标准差"
    ann = "（年化）" if annualized else "（未年化）"
    if abs(sharpe) > 1e-9:
        lines.append(f"Sharpe   {sharpe:.3f}{ann}（{sharpe_note}；越大越稳）")
    else:
        lines.append("Sharpe   —（样本不足或无波动，算不出）")
    if abs(sortino) > 1e-9:
        lines.append(f"Sortino  {sortino:.3f}{ann}（只惩罚下行波动；>=1 较好）")
    else:
        lines.append("Sortino  —（没有下行波动或样本不足，算不出）")
    if ulcer > 1e-9:
        lines.append(f"Ulcer    {ulcer:.4f}（权益回撤深度的均方根；越低越平缓）")
    else:
        lines.append("Ulcer    —（无回撤数据，算不出）")
    if exposure > 1e-9:
        lines.append(f"持仓暴露 {exposure * 100:.1f}%（持仓时长÷数据总跨度）")
    else:
        lines.append("持仓暴露 —（无持仓时长/时间轴，算不出）")
    if turnover > 1e-9:
        lines.append(f"换手率   {turnover:.1f} 笔/年（年成交笔数）")
    else:
        lines.append("换手率   —（无时间跨度，算不出）")
    if cost_ratio > 1e-9:
        lines.append(f"成本占比 {cost_ratio * 100:.1f}%（总手续费÷毛盈利；越低越好）")
    else:
        lines.append("成本占比 —（毛盈利为 0 或无手续费，算不出）")
    return lines


def unit_expectancy(
    win_rate: float,
    avg_win: float,
    avg_loss: float,
    cost: float = 0.0,
) -> float:
    """
    无单位收益期望：每亏 1 元风险，平均能换回多少。

    先按你给的参考算法扣成本：
    净盈利 = 平均盈利 − 成本，净亏损 = 平均亏损 + 成本，净盈亏比 R = 净盈利 ÷ 净亏损。
    再写成无单位：E = 胜率 × R − (1 − 胜率)。

    参考函数里带单位的 e（元/笔）等于 E × 净亏损。这里界面只展示 E。
    回测成交已经扣过手续费和滑点，调用时 cost 默认 0，不要再减一次。
    没有亏损（净亏损为 0）时算不出，返回 0，界面写成横杠。
    """
    p_win = float(win_rate or 0)
    net_win = float(avg_win or 0) - float(cost or 0)
    net_loss = float(avg_loss or 0) + float(cost or 0)
    if net_loss <= 1e-9:
        return 0.0
    ratio = net_win / net_loss
    return p_win * ratio - (1.0 - p_win)


def format_expectancy_line(
    win_rate: float,
    avg_win: float,
    avg_loss: float,
    expectancy: float | None = None,
    cost: float = 0.0,
) -> str:
    """历史回测摘要里单独一行收益期望（无单位）。"""
    net_loss = float(avg_loss or 0) + float(cost or 0)
    if net_loss <= 1e-9:
        return "收益期望  —（没有亏损笔，算不出）"
    value = (
        float(expectancy)
        if expectancy is not None
        else unit_expectancy(win_rate, avg_win, avg_loss, cost)
    )
    return (
        f"收益期望  {value:.2f}"
        "（每亏1元期望赚多少：胜率×盈亏比 − 败率；大于0才有正期望）"
    )


def _parse_ts(value: Any) -> datetime | None:
    """解析成交/权益时间戳；失败返回 None，不抛异常。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[:19], fmt)
        except ValueError:
            continue
    return None


def _trade_risk_stats(pnls: list[float]) -> tuple[float, float, float]:
    """返回 (均值, 总体标准差, 下行偏差)。下行偏差 = sqrt(mean(min(pnl,0)^2))。"""
    n = len(pnls)
    if n == 0:
        return 0.0, 0.0, 0.0
    mean = sum(pnls) / n
    var = sum((x - mean) ** 2 for x in pnls) / n
    std = math.sqrt(var)
    dd_var = sum(min(x, 0.0) ** 2 for x in pnls) / n
    downside = math.sqrt(dd_var)
    return mean, std, downside


def _span_years(times: list[str] | None) -> float | None:
    """从权益时间轴首尾估算跨度（年）；不足返回 None。"""
    if not times or len(times) < 2:
        return None
    first = _parse_ts(times[0])
    last = _parse_ts(times[-1])
    if first is None or last is None or last <= first:
        return None
    days = (last - first).total_seconds() / 86400.0
    if days <= 0:
        return None
    return days / 365.0


def _apply_equity_curve_metrics(
    p: Performance,
    equity: list[float],
    times: list[str] | None,
) -> None:
    """无成交或共享资金场景：只从权益曲线填回撤 / Ulcer / 路径 Sharpe。

    路径 Sharpe 用相邻权益差分当「日收益」，有时间轴时按 sqrt(年点数) 年化。
    与「每笔盈亏口径」的 Sharpe 不是同一套，报告旁注会写明分母。
    """
    if not equity:
        return
    peak = equity[0]
    max_dd = 0.0
    max_dd_pct = 0.0
    dd_sq_sum = 0.0
    dd_count = 0
    for e in equity:
        peak = max(peak, e)
        dd = peak - e
        dd_pct = dd / peak if peak > 1e-9 else 0.0
        dd_sq_sum += dd_pct * dd_pct
        dd_count += 1
        if dd > max_dd:
            max_dd = dd
            max_dd_pct = dd_pct
    p.max_drawdown = float(max_dd)
    p.max_drawdown_pct = float(max_dd_pct)
    if dd_count:
        p.ulcer = math.sqrt(dd_sq_sum / dd_count)

    rets: list[float] = []
    for i in range(1, len(equity)):
        prev = float(equity[i - 1])
        cur = float(equity[i])
        if abs(prev) > 1e-12:
            rets.append((cur - prev) / abs(prev))
        else:
            rets.append(0.0)
    if len(rets) < 2:
        return
    mean_r, std_r, down_r = _trade_risk_stats(rets)
    p.sharpe = (mean_r / std_r) if std_r > 1e-12 else 0.0
    p.sortino = (mean_r / down_r) if down_r > 1e-12 else 0.0
    years = _span_years(times)
    if years is not None and years > 0 and std_r > 1e-12:
        annual_factor = math.sqrt(len(rets) / years)
        p.sharpe = p.sharpe * annual_factor
        if down_r > 1e-12:
            p.sortino = p.sortino * annual_factor
        p.sharpe_annualized = True


def calc_performance(
    trades: list[TradeRecord],
    equity: list[float],
    *,
    min_trades: int = 5,
    times: list[str] | None = None,
) -> Performance:
    """根据成交列表与权益曲线算绩效，并给出综合得分。

    times：可选，与 equity 平行的时间戳列表。提供后 sharpe/sortino 会按
    sqrt(年成交笔数) 年化，并计算 turnover（年成交笔数）与 exposure（持仓暴露）。
    不提供时这些指标退化为未年化值或 0，不抛异常。

    成交列表为空但权益曲线足够长时（组合共享资金等），仍从曲线算回撤与路径 Sharpe，
    避免把真实回撤误显示成 0。
    """
    p = Performance(trades=len(trades))
    if not trades:
        if equity and len(equity) >= 2:
            p.net_pnl = float(equity[-1]) - float(equity[0])
            _apply_equity_curve_metrics(p, equity, times)
        p.score = -999.0
        return p

    pnls = [t.pnl for t in trades]
    summary = summarize_pnl(pnls, zero_as_loss=True)
    p.wins = summary.wins
    p.losses = summary.losses
    p.win_rate = summary.win_rate
    p.net_pnl = float(sum(pnls))
    p.gross_profit = summary.gross_profit
    p.gross_loss = summary.gross_loss
    if summary.profit_factor is None:
        p.profit_factor = 0.0
    elif math.isinf(summary.profit_factor):
        p.profit_factor = 99.0
    else:
        p.profit_factor = summary.profit_factor
    p.avg_win = p.gross_profit / p.wins if p.wins else 0.0
    p.avg_loss = p.gross_loss / p.losses if p.losses else 0.0
    p.payoff = payoff_ratio(p.avg_win, p.avg_loss)
    p.expectancy = unit_expectancy(p.win_rate, p.avg_win, p.avg_loss)
    # 单笔极值：看是不是少数暴赚/暴亏撑起来的
    try:
        p.max_win = float(max(pnls))
        p.max_loss = float(min(pnls))
    except ValueError:
        p.max_win = 0.0
        p.max_loss = 0.0
    if p.net_pnl > 1e-9 and p.max_win > 1e-9:
        p.max_win_share = float(p.max_win) / float(p.net_pnl)
    else:
        p.max_win_share = None

    # 最大回撤（按权益曲线），同时累计 Ulcer Index 需要的回撤平方均值。
    if equity:
        peak = equity[0]
        max_dd = 0.0
        max_dd_pct = 0.0
        dd_sq_sum = 0.0
        dd_count = 0
        for e in equity:
            peak = max(peak, e)
            dd = peak - e
            dd_pct = dd / peak if peak > 1e-9 else 0.0
            dd_sq_sum += dd_pct * dd_pct
            dd_count += 1
            if dd > max_dd:
                max_dd = dd
                max_dd_pct = dd_pct
        p.max_drawdown = float(max_dd)
        p.max_drawdown_pct = float(max_dd_pct)
        if dd_count:
            p.ulcer = math.sqrt(dd_sq_sum / dd_count)

    # 批次1可信度底座：每笔盈亏口径的风险指标 + 持仓暴露 + 换手率 + 成本占比。
    mean_pnl, std_pnl, downside_dev = _trade_risk_stats(pnls)
    p.sharpe = (mean_pnl / std_pnl) if std_pnl > 1e-12 else 0.0
    p.sortino = (mean_pnl / downside_dev) if downside_dev > 1e-12 else 0.0
    years = _span_years(times)
    if years is not None and years > 0 and std_pnl > 1e-12:
        annual_factor = math.sqrt(p.trades / years)
        p.sharpe = p.sharpe * annual_factor
        if downside_dev > 1e-12:
            p.sortino = p.sortino * annual_factor
        p.sharpe_annualized = True
        p.turnover = p.trades / years

    # 持仓暴露：持仓时长之和 ÷ 数据总跨度。
    holding_seconds = 0.0
    for t in trades:
        en = _parse_ts(getattr(t, "entry_time", None))
        ex = _parse_ts(getattr(t, "exit_time", None))
        if en is not None and ex is not None and ex > en:
            holding_seconds += (ex - en).total_seconds()
    if holding_seconds > 0:
        first = _parse_ts(times[0]) if times and len(times) >= 2 else None
        last = _parse_ts(times[-1]) if times and len(times) >= 2 else None
        if first is not None and last is not None and last > first:
            total_span = (last - first).total_seconds()
            p.exposure = min(max(holding_seconds / total_span, 0.0), 1.0)
        else:
            entry_times = [_parse_ts(getattr(t, "entry_time", None)) for t in trades]
            exit_times = [_parse_ts(getattr(t, "exit_time", None)) for t in trades]
            starts = [x for x in entry_times if x is not None]
            ends = [x for x in exit_times if x is not None]
            if starts and ends and max(ends) > min(starts):
                span = (max(ends) - min(starts)).total_seconds()
                p.exposure = min(max(holding_seconds / span, 0.0), 1.0)

    # 成本占比：总手续费 ÷ 毛盈利。毛盈利为 0 时记 0，展示处标注。
    total_commission = sum(float(getattr(t, "commission", 0) or 0) for t in trades)
    p.cost_ratio = (total_commission / p.gross_profit) if p.gross_profit > 1e-9 else 0.0

    # 综合得分不看胜率。胜率高只说明赚的笔数多，不说明实盘更能赚钱。
    # 看两件好事：盈利因子到 2 为止，再高也不加分；净赚能不能盖住最大回撤。
    # 回撤占本金越大，扣得越多。不满 30 笔的正分再打个折，避免三四笔全胜排到前面。
    if p.trades < min_trades:
        p.score = -999.0 + p.trades  # 样本太少直接垫底
    else:
        p.score = _money_score(p)

    return p


def _money_score(p: Performance) -> float:
    """
    把绩效收成一个用来排名的分数。胜率不参加。

    盈利因子：0 到 2 之间越高越好，2 和 99 一样，不再奖励特别好看的数字。
    净盈亏对回撤：亏钱是 0；净赚刚好等于回撤是一半；净赚达到回撤的两倍就满分。
    回撤比例：最多按权益的 50% 来扣。
    笔数：30 笔才给满正分，更少就按比例少给一点。
    """
    # 盈利因子到 2 就封顶。四笔全胜那种 99，不会比稳在 2 附近的更高。
    profit_factor_score = min(max(p.profit_factor, 0.0), 2.0) / 2.0
    if p.net_pnl <= 0:
        cover_score = 0.0
    elif p.max_drawdown <= 1e-9:
        cover_score = 1.0
    else:
        cover_score = min(p.net_pnl / p.max_drawdown, 2.0) / 2.0
    drawdown_penalty = min(max(p.max_drawdown_pct, 0.0), 0.5)
    raw = 0.40 * profit_factor_score + 0.45 * cover_score - 0.30 * drawdown_penalty
    if raw > 0 and p.trades < 30:
        # 5 笔大约打七五折，30 笔才是满分。亏钱的分数不再乘这个折扣，免得少亏的反而更吃亏。
        trust = 0.7 + 0.3 * (p.trades / 30.0)
        raw *= trust
    return raw
