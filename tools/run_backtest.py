"""
历史回测入口

单品种:
    python tools/run_backtest.py --symbol bu2612
多品种:
    python tools/run_backtest.py --symbols fu2703,lh2703,au2706
都不指定 → 读 config.yaml 里 strategy.symbols

多品种时自动调用组合回测合成组合权益和分散化指标。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.backtest.engine import run_backtest, save_backtest_report
from src.backtest.portfolio import run_portfolio_backtest
from src.backtest.rollover import run_backtest_rollover
from src.utils.config_assemble import load_runtime_config


def _parse_symbols(single: str, multi: str, cfg: dict[str, Any]) -> list[str]:
    """统一品种解析：CLI 参数优先，合并去重，都没有则读配置。"""
    symbols: list[str] = []
    seen: set[str] = set()

    def _add(name: str) -> None:
        n = str(name or "").strip()
        if n and n not in seen:
            seen.add(n)
            symbols.append(n)

    for token in (single or "").split(","):
        _add(token)
    for token in (multi or "").split(","):
        _add(token)

    if not symbols:
        watch = list((cfg.get("strategy") or {}).get("symbols") or [])
        for s in watch:
            _add(s)

    return symbols


def _print_single(result: Any, *, label: str = "") -> None:
    p = result.performance
    tag = f"  [{label}]" if label else ""
    print(f"品种: {result.symbol}{tag}  信号周期: {result.timeframe}m  止损周期: {result.trail_timeframe}m")
    print(f"K线根数: {result.bars}")
    print(
        f"成交笔数: {p.trades}  胜率: {p.win_rate:.1%}  净盈亏: {p.net_pnl:+.0f} 元"
    )
    print(
        f"平均盈利: {p.avg_win:+.0f} 元  平均亏损: {p.avg_loss:+.0f} 元"
    )
    print(
        f"盈亏比: {p.payoff:.2f}  收益期望: {p.expectancy:.2f}"
    )
    print(
        f"盈利因子: {p.profit_factor:.2f}  最大回撤: {p.max_drawdown:+.0f} 元 ({p.max_drawdown_pct:.1%})"
    )
    print(f"综合得分: {p.score:.3f}")


def main() -> int:
    parser = argparse.ArgumentParser(description="历史回测")
    parser.add_argument(
        "--symbol",
        default="",
        help="单合约，如 bu2612；默认读配置（向后兼容）",
    )
    parser.add_argument(
        "--symbols",
        default="",
        help="多合约逗号分隔，如 fu2703,lh2703,au2706",
    )
    parser.add_argument(
        "--start-date",
        default="",
        help="可选，回测起始日期 YYYY-MM-DD",
    )
    parser.add_argument(
        "--end-date",
        default="",
        help="可选，回测结束日期 YYYY-MM-DD",
    )
    rollover_group = parser.add_mutually_exclusive_group()
    rollover_group.add_argument(
        "--rollover",
        action="store_true",
        default=None,
        help="强制按主力合约换月连续回测（覆盖自动判断）",
    )
    rollover_group.add_argument(
        "--no-rollover",
        action="store_true",
        default=None,
        help="强制固定单合约，不换月（覆盖自动判断）",
    )
    args = parser.parse_args()

    cfg = load_runtime_config()
    cfg["_project_root"] = str(ROOT)

    selected = _parse_symbols(args.symbol, args.symbols, cfg)
    if not selected:
        print("没有找到任何合约。请用 --symbol / --symbols 指定，或在 config.yaml 的 strategy.symbols 里配置。")
        return 1

    # —— 决定是否强制 rollover（None=自动，True=强制，False=强制关） ——
    force_rollover: bool | None = None
    if args.rollover:
        force_rollover = True
    elif args.no_rollover:
        force_rollover = False
    # 传给 cfg，让 portfolio 内部也感知
    bt_cfg = cfg.setdefault("backtest", {})
    if force_rollover is not None:
        bt_cfg["rollover_main"] = force_rollover

    print("=" * 52)
    print("历史回测开始…（用与实盘相同的策略逻辑）")
    print(f"共 {len(selected)} 个品种: {', '.join(selected)}")
    if force_rollover is True:
        print("换月模式: 强制主力连续")
    elif force_rollover is False:
        print("换月模式: 强制固定合约")
    else:
        print("换月模式: 自动（具体合约固定 / 主力符号换月）")
    print("=" * 52)

    # —— 单品种回测 ——
    single_results: list[Any] = []
    for sym in selected:
        print(f"\n{'─' * 40}")
        print(f"▶ 回测: {sym}")
        try:
            # 自动判断或强制覆盖
            use_rollover = force_rollover
            if use_rollover is None:
                s = sym.strip()
                use_rollover = ("连续" in s) or (len(s) >= 3 and s[-1] == "0" and s[-2].isalpha())
            if use_rollover:
                r = run_backtest_rollover(
                    cfg,
                    symbol=sym,
                    start_date=args.start_date or None,
                    end_date=args.end_date or None,
                )
            else:
                r = run_backtest(
                    cfg,
                    symbol=sym,
                    start_date=args.start_date or None,
                    end_date=args.end_date or None,
                )
        except Exception as exc:  # noqa: BLE001
            print(f"  ✗ 失败: {exc}")
            continue
        single_results.append(r)
        _print_single(r)

    if not single_results:
        print("\n所有品种都回测失败，没有可汇总的结果。")
        return 2

    # —— 汇总输出 ——
    print(f"\n{'=' * 52}")
    print("多品种汇总")
    print(f"{'=' * 52}")
    print(
        f"{'品种':<12} {'笔数':>5}  {'胜率':>7}  {'PF':>6}  {'净盈亏':>12}  {'回撤%':>7}  {'Sharpe':>7}  {'得分':>7}"
    )
    total_pnl = 0.0
    total_trades = 0
    for r in single_results:
        p = r.performance
        total_pnl += p.net_pnl
        total_trades += p.trades
        print(
            f"{r.symbol:<12} {p.trades:>5d}  {p.win_rate:>6.1%}  {p.profit_factor:>6.2f}  "
            f"{p.net_pnl:>+11.0f}  {p.max_drawdown_pct:>6.1%}  {p.sharpe:>7.2f}  {p.score:>7.3f}"
        )
    print(f"{'合计':<12} {total_trades:>5d}  {'':>7}  {'':>6}  {total_pnl:>+11.0f}")

    # —— 多品种组合回测 ——
    if len(single_results) >= 2:
        print(f"\n{'─' * 40}")
        print("▶ 组合回测（等权重）")
        try:
            portfolio = run_portfolio_backtest(
                cfg,
                symbols=[r.symbol for r in single_results],
                mode="equal",
            )
        except Exception as exc:  # noqa: BLE001
            print(f"  ✗ 组合回测失败: {exc}")
            portfolio = None

        if portfolio is not None:
            perf = portfolio.get("performance")
            calmar = portfolio.get("calmar")
            # 兼容 Performance 对象（有属性）和 dict（有 .get）
            def _get(obj: Any, key: str) -> Any:
                if obj is None:
                    return None
                if isinstance(obj, dict):
                    return obj.get(key)
                return getattr(obj, key, None)

            print(f"  组合期末权益: {portfolio.get('equity_last', 0):+.0f}")
            for key, label in [
                ("sharpe", "Sharpe"),
                ("sortino", "Sortino"),
                ("ulcer", "Ulcer"),
                ("profit_factor", "PF"),
            ]:
                val = _get(perf, key)
                if val is not None:
                    print(f"  {label}: {val:.3f}")
            dd = _get(perf, "max_drawdown_pct")
            if dd is not None:
                print(f"  最大回撤: {dd:.1%}")
            ann = _get(perf, "annual_return")
            if ann is not None:
                print(f"  年化收益率: {ann:.1%}")
            if calmar is not None:
                print(f"  Calmar: {float(calmar):.3f}")
            dr = portfolio.get("diversification_ratio")
            if dr is not None:
                print(f"  分散化比率 DR: {float(dr):.3f}  (>1 表示品种间有分散效果)")
            corr = portfolio.get("correlation_pairs") or portfolio.get("correlation")
            if corr:
                print(f"  相关性矩阵:\n{corr}")

            out_portfolio = ROOT / "data" / "portfolio_last.json"
            out_portfolio.write_text(
                json.dumps(portfolio, ensure_ascii=False, default=str, indent=2),
                encoding="utf-8",
            )
            print(f"  组合报告: {out_portfolio}")

    # —— 保存报告 ——
    # 单品种报告保存最后一个（保持 run_backtest_last.json 兼容性）
    last = single_results[-1]
    out_single = ROOT / "data" / "backtest_last.json"
    save_backtest_report(last, out_single)
    print(f"\n单品种报告（最后一个）: {out_single}")

    # 批量结果另存一份
    batch_path = ROOT / "data" / "backtest_batch.json"
    batch: dict[str, Any] = {
        "symbols": [r.symbol for r in single_results],
        "count": len(single_results),
        "total_pnl": total_pnl,
        "total_trades": total_trades,
        "results": [
            {
                "symbol": r.symbol,
                "timeframe": r.timeframe,
                "bars": r.bars,
                "performance": {
                    k: getattr(r.performance, k)
                    for k in (
                        "trades",
                        "wins",
                        "losses",
                        "win_rate",
                        "net_pnl",
                        "gross_profit",
                        "gross_loss",
                        "profit_factor",
                        "payoff",
                        "expectancy",
                        "max_drawdown",
                        "max_drawdown_pct",
                        "sharpe",
                        "sortino",
                        "score",
                    )
                },
            }
            for r in single_results
        ],
    }
    batch_path.write_text(
        json.dumps(batch, ensure_ascii=False, default=str, indent=2), encoding="utf-8"
    )
    print(f"批量回测报告: {batch_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
