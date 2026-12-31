"""过滤器贡献度事后分析。

从 backtest JSON 里的 filter_blocks 出发，用实际 K 线往后扫：
如果这些被拦信号当时放行（按开仓价 + 固定止损），会赚还是亏？
最终输出每个过滤器的贡献度指标：拦了多少笔、好/坏信号各多少、净效应。

用法:
    from src.backtest.filter_contribution import analyze_filter_contributions
    result = analyze_filter_contributions(backtest_json_path="data/backtest_last.json")
    result  # dict，包含 summary 表格和每笔详情
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

from ..strategy.ema_swing import ema_series, parabolic_sar_series
from ..utils.config_assemble import load_runtime_config


STAGE_LABELS: dict[str, str] = {
    "dir_filter": "EMA方向(多空分界线)",
    "sig_filter": "EMA三线排列",
    "sar": "SAR红绿点",
    "bias_filter": "乖离率",
    "slope_filter": "均线倾角",
    "adx_filter": "ADX趋势强度",
    "spread_filter": "EMA缠绕度",
}


@dataclass
class BlockOutcome:
    """一条 filter_block 如果放行会怎么结束。"""

    stage: str
    side: str
    entry_price: float
    stop_price: float
    pnl_per_unit: float  # 每"点" pnl，已扣除 entry_price - exit_price
    exit_price: float
    bars_held: int  # 从开仓到平仓经过多少根 K 线
    exit_reason: str  # "止损触及" | "EMA反向" | "SAR翻向" | "三线破坏" | "数据用完"
    time_entry: str
    time_exit: str


@dataclass
class StageSummary:
    stage: str
    label: str
    total: int = 0  # 被拦的信号数
    profitable: int = 0  # 放行会赚钱（好信号被误杀）
    losing: int = 0  # 放行会亏钱（坏信号被正确拦）
    pnl_profitable: float = 0.0
    pnl_losing: float = 0.0
    # 净效应 = 被拦好信号的 pnl 损失（负值） + 被拦坏信号的 pnl 节约（正值）
    # 正 = 过滤器有用；负 = 过滤器拦太多好信号
    net_contribution: float = 0.0
    hit_rate_if_unblocked: float = 0.0  # 放行后会赚钱的比例


@dataclass
class FilterAnalysis:
    symbol: str
    timeframe: str
    bars_count: int
    trades_count: int
    blocks_count: int
    stages: list[StageSummary] = field(default_factory=list)
    outcomes: list[BlockOutcome] = field(default_factory=list)

    def summary_table(self) -> str:
        lines: list[str] = []
        lines.append(
            "─ {:<20} {:>6} {:>8} {:>8} {:>10} {:>10} {:>10} {:>9}".format(
                "过滤器", "拦数", "好信号", "坏信号",
                "好PnL/单位", "坏PnL/单位", "净效应/单位", "放行胜率",
            )
        )
        lines.append("─" * 96)
        for s in self.stages:
            net = round(s.net_contribution, 2)
            hit = f"{s.hit_rate_if_unblocked:.1%}" if s.total else "-"
            lines.append(
                "  {:<20} {:>6d} {:>8d} {:>8d} {:>10.0f} {:>10.0f} {:>10.0f} {:>9s}".format(
                    STAGE_LABELS.get(s.stage, s.stage),
                    s.total, s.profitable, s.losing,
                    s.pnl_profitable, s.pnl_losing,
                    net, hit,
                )
            )
        lines.append("─" * 96)
        return "\n".join(lines)


def analyze_filter_contributions(
    *,
    backtest_json_path: str | Path,
    cfg: dict[str, Any] | None = None,
) -> FilterAnalysis:
    """读 backtest JSON → 拉 K 线 → 逐笔估 pnl → 按 stage 汇总。"""
    path = Path(backtest_json_path)
    with path.open("r", encoding="utf-8") as fh:
        raw = json.load(fh)

    blocks: list[dict[str, Any]] = raw.get("filter_blocks") or []
    symbol = raw.get("symbol") or ""
    timeframe = str(raw.get("timeframe") or "15")
    bars_count = int(raw.get("bars") or 0)
    trades_count = len(raw.get("trades") or [])

    analysis = FilterAnalysis(
        symbol=symbol,
        timeframe=timeframe,
        bars_count=bars_count,
        trades_count=trades_count,
        blocks_count=len(blocks),
    )

    if not blocks or not symbol:
        return analysis

    # 加载 K 线
    cfg = cfg or load_runtime_config()
    from ..data.kline import KlineProvider  # 延迟导入避免循环

    provider = KlineProvider(cfg)
    bars = provider.fetch(symbol, period=timeframe, max_bars=max(bars_count + 200, 1000))
    if bars is None or len(bars) < 50:
        return analysis

    # 算 EMA fast/slow / SAR / 三线
    ema_cfg = _guess_ema_params(raw, cfg)
    close = pd.to_numeric(bars["close"], errors="coerce")
    high = pd.to_numeric(bars["high"], errors="coerce")
    low = pd.to_numeric(bars["low"], errors="coerce")

    fast_ema = ema_series(close, ema_cfg["fast"])
    slow_ema = ema_series(close, ema_cfg["slow"])
    sig_a_ema = ema_series(close, ema_cfg["sig_a"])
    sig_b_ema = ema_series(close, ema_cfg["sig_b"])
    sig_c_ema = ema_series(close, ema_cfg["sig_c"])
    side_ema = ema_series(close, ema_cfg["side_ema"])
    _, sar_bull_series = parabolic_sar_series(
        high, low,
        af_start=float(ema_cfg.get("sar_af_start", 0.02)),
        af_step=float(ema_cfg.get("sar_af_step", 0.02)),
        af_max=float(ema_cfg.get("sar_af_max", 0.2)),
    )
    n = len(bars)

    # 建 bar_id → index 映射
    bar_index: dict[str, int] = {}
    for i, ts in enumerate(bars.index):
        key = str(ts)
        bar_index[key] = i

    # 逐笔扫
    for block in blocks:
        idx = bar_index.get(str(block.get("bar_id") or ""))
        if idx is None:
            # 有些老 bar_id 格式可能对不上，跳过
            continue
        outcome = _simulate_open(
            block=block, idx=idx, n=n,
            close=close, high=high, low=low,
            fast_ema=fast_ema, slow_ema=slow_ema,
            sig_a_ema=sig_a_ema, sig_b_ema=sig_b_ema, sig_c_ema=sig_c_ema,
            side_ema=side_ema,
            sar_bull_series=sar_bull_series,
            single=bool(ema_cfg.get("single")),
        )
        if outcome is not None:
            analysis.outcomes.append(outcome)

    # 汇总
    _aggregate_stages(analysis)
    return analysis


def _guess_ema_params(raw: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    """从回测 params_snapshot 或 config 里拿 EMA 参数；拿不到就用出厂值。"""
    from ..strategy.ema_swing import parse_dir_selection
    snap = raw.get("params_snapshot") or {}
    box = dict(snap)
    ema_cfg = (cfg.get("strategy") or {}).get("ema_swing") or {}
    def _grab(*keys: str, default: float) -> float:
        for k in keys:
            val = snap.get(k) or ema_cfg.get(k) or box.get(k)
            if val is not None:
                try:
                    return float(val)
                except (TypeError, ValueError):
                    continue
        return default
    dir_label = snap.get("dir_ema_pair") or ema_cfg.get("dir_ema_pair") or "60/120"
    fast_len, slow_len, single = parse_dir_selection(
        dir_label,
        _grab("dir_ema_fast", "ema_fast", default=60),
        _grab("dir_ema_slow", "ema_slow", default=120),
    )
    sig_triple = str(_grab("sig_ema_triple", default="5/10/30"))
    sig_a, sig_b, sig_c = sig_triple.split("/")[0], sig_triple.split("/")[1], sig_triple.split("/")[2]
    side_ema_len = _grab("side_ema", default=120)
    stop_ema_len = _grab("stop_ema", default=120)
    return {
        "fast": float(fast_len), "slow": float(slow_len), "single": bool(single),
        "sig_a": float(sig_a), "sig_b": float(sig_b), "sig_c": float(sig_c),
        "side_ema": float(side_ema_len), "stop_ema": float(stop_ema_len),
        "sar_af_start": _grab("sar_af_start", default=0.02),
        "sar_af_step": _grab("sar_af_step", default=0.02),
        "sar_af_max": _grab("sar_af_max", default=0.2),
    }


def _simulate_open(
    *,
    block: dict[str, Any],
    idx: int,
    n: int,
    close: pd.Series, high: pd.Series, low: pd.Series,
    fast_ema: pd.Series, slow_ema: pd.Series,
    sig_a_ema: pd.Series, sig_b_ema: pd.Series, sig_c_ema: pd.Series,
    side_ema: pd.Series,
    sar_bull_series: pd.Series,
    single: bool = False,
) -> BlockOutcome | None:
    """假设在 idx 这根 K 线开仓，往后扫直到找到平仓条件。

    dir_filter 特殊处理：这个过滤器的逻辑是"等价格站对 side_ema 再开"，
    所以如果被 dir_filter 拦的信号，模拟时先往后找"第一次站对 side_ema"，
    找到才算真正进场；没找到说明行情没确认，放弃这笔。
    """
    side = str(block.get("side") or "")
    entry_price = float(block.get("entry_price") or 0)
    stop_price = float(block.get("stop_price") or 0)
    stage = str(block.get("stage") or "")
    if side not in {"long", "short"} or entry_price <= 0:
        return None
    if stop_price <= 0:
        return None

    # dir_filter 特殊处理：先等价格站对 side_ema
    start_j = idx
    if stage == "dir_filter":
        for k in range(idx + 1, min(idx + 200, n)):
            px = float(close.iloc[k])
            side_val = float(side_ema.iloc[k])
            if side == "long" and px >= side_val:
                start_j = k
                break
            if side == "short" and px <= side_val:
                start_j = k
                break
        else:
            # 等了 200 根还没站对 → 行情没确认，这笔就不算被拦了
            return None

    # 如果 start_j 延后了，用延后后的价格和新的止损价（但 stop_style=fixed 是开仓快照的 stop_price）
    if start_j != idx:
        # 进场价延后到站对 side_ema 的那根收盘价
        entry_price = float(close.iloc[start_j])
        # 止损保持原始 stop_price（因为 dir_filter 拦的是进场时机，不是参数）

    for j in range(start_j + 1, n):
        px = float(close.iloc[j])
        high_j = float(high.iloc[j])
        low_j = float(low.iloc[j])

        # 1) 止损触及（fixed 模式，开仓时已固定止损价）
        if side == "long" and low_j <= stop_price:
            exit_price = stop_price
            reason = "止损触及"
            break
        if side == "short" and high_j >= stop_price:
            exit_price = stop_price
            reason = "止损触及"
            break

        # 2) EMA 反向：双线金叉/死叉反转；单线收盘穿到线另一侧。
        fast_now = float(fast_ema.iloc[j])
        slow_now = float(slow_ema.iloc[j])
        if single:
            if side == "long" and px < slow_now:
                exit_price = px
                reason = "EMA反向"
                break
            if side == "short" and px > slow_now:
                exit_price = px
                reason = "EMA反向"
                break
        else:
            fast_prev = float(fast_ema.iloc[j - 1])
            slow_prev = float(slow_ema.iloc[j - 1])
            if side == "long":
                if fast_prev >= slow_prev and fast_now < slow_now:
                    exit_price = px
                    reason = "EMA反向"
                    break
            else:
                if fast_prev <= slow_prev and fast_now > slow_now:
                    exit_price = px
                    reason = "EMA反向"
                    break

        # 3) 三线排列反向
        a, b, c = float(sig_a_ema.iloc[j]), float(sig_b_ema.iloc[j]), float(sig_c_ema.iloc[j])
        if side == "long":
            if not (a >= b >= c):
                exit_price = px
                reason = "三线破坏"
                break
        else:
            if not (a <= b <= c):
                exit_price = px
                reason = "三线破坏"
                break

        # 4) SAR 翻向
        sar_now = sar_bull_series.iloc[j]
        sar_prev = sar_bull_series.iloc[j - 1]
        if pd.notna(sar_now) and pd.notna(sar_prev):
            if side == "long" and not bool(sar_now) and bool(sar_prev):
                exit_price = px
                reason = "SAR翻向"
                break
            if side == "short" and bool(sar_now) and not bool(sar_prev):
                exit_price = px
                reason = "SAR翻向"
                break
    else:
        exit_price = float(close.iloc[-1])
        reason = "数据用完"

    if side == "long":
        pnl = exit_price - entry_price
    else:
        pnl = entry_price - exit_price

    time_entry = str(block.get("bar_id") or block.get("time") or "")
    if start_j != idx:
        time_entry = str(close.index[start_j])

    return BlockOutcome(
        stage=stage,
        side=side,
        entry_price=entry_price,
        stop_price=stop_price,
        pnl_per_unit=pnl,
        exit_price=exit_price,
        bars_held=j - start_j,  # noqa: F821
        exit_reason=reason,
        time_entry=time_entry,
        time_exit=str(close.index[j]),  # noqa: F821
    )


def _aggregate_stages(analysis: FilterAnalysis) -> None:
    by_stage: dict[str, list[BlockOutcome]] = {}
    for o in analysis.outcomes:
        by_stage.setdefault(o.stage, []).append(o)
    for stage, items in sorted(by_stage.items(), key=lambda x: -len(x[1])):
        total = len(items)
        profitable = [o for o in items if o.pnl_per_unit > 0]
        losing = [o for o in items if o.pnl_per_unit <= 0]
        pnl_prof = sum(o.pnl_per_unit for o in profitable)
        pnl_lose = sum(o.pnl_per_unit for o in losing)
        # 净效应 = -(好信号总 pnl) + (坏信号总 pnl 的绝对值)
        # 因为：好信号被拦 = 损失了 +pnl；坏信号被拦 = 避免了 -pnl
        net = -pnl_prof + abs(pnl_lose)
        summary = StageSummary(
            stage=stage,
            label=STAGE_LABELS.get(stage, stage),
            total=total,
            profitable=len(profitable),
            losing=len(losing),
            pnl_profitable=pnl_prof,
            pnl_losing=pnl_lose,
            net_contribution=net,
            hit_rate_if_unblocked=(len(profitable) / total if total else 0.0),
        )
        analysis.stages.append(summary)


def print_analysis(analysis: FilterAnalysis) -> None:
    """控制台打印友好的分析结果。"""
    print("=" * 60)
    print("过滤器贡献度分析")
    print("=" * 60)
    print(f"品种: {analysis.symbol}  周期: {analysis.timeframe}m  K线: {analysis.bars_count} 根")
    print(f"实际成交: {analysis.trades_count} 笔")
    print(f"被过滤器拦住: {analysis.blocks_count} 条信号")
    print()
    if analysis.blocks_count == 0:
        print("这段行情里没有被任何过滤器拦过的信号。")
        print("可能原因：所有过滤器默认关闭，或信号本身就没出现过。")
        return
    if not analysis.stages:
        print("filter_blocks 没有可分析的条目。")
        return
    print(analysis.summary_table())
    print()
    print("好信号 = 如果放行会赚钱（过滤器可能过度保守）")
    print("坏信号 = 如果放行会亏钱（过滤器拦对了）")
    print("净效应 = -好PnL + |坏PnL|，正数说明过滤器有贡献")

    # 给出建议
    print()
    print("── 建议 ──")
    for s in analysis.stages:
        if s.total < 5:
            continue
        if s.hit_rate_if_unblocked >= 0.7 and s.profitable >= s.losing:
            print(f"  ⚠ {STAGE_LABELS.get(s.stage, s.stage)}: {s.hit_rate_if_unblocked:.0%} 放行会赚钱，考虑调松或关闭")
        elif s.hit_rate_if_unblocked <= 0.3:
            print(f"  ✅ {STAGE_LABELS.get(s.stage, s.stage)}: {s.hit_rate_if_unblocked:.0%} 放行会赚钱，拦得好，保持")
        else:
            print(f"  📊 {STAGE_LABELS.get(s.stage, s.stage)}: 放行胜率 {s.hit_rate_if_unblocked:.0%}，中性")
