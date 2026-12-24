"""三线发散过滤器 A/B：对 bollinger / sar_trend 等非均线波段引擎验证有效性。

每个引擎跑「不勾 + 四种判据」，其余配置完全一致，只改 strategy.entry_filters.divergence。
按时间折算样本内/样本外，验收线写死在 _VERDICT 说明里，只跑回测，不写配置、不下单。

用法:
    python tools/divergence_compare.py
    python tools/divergence_compare.py --engines bollinger
    python tools/divergence_compare.py --symbols fu2703,lh2703 --folds 3
    python tools/divergence_compare.py --out data/发散过滤器对照.json
"""

from __future__ import annotations

import argparse
import json
import sys
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.backtest.rollover import run_backtest_rollover  # noqa: E402
from src.backtest.slope_gate import ThresholdStat, threshold_stat  # noqa: E402
from src.risk.universe_table import product_key  # noqa: E402
from src.strategy.entry_filters import empty_filters  # noqa: E402
from src.utils.config_assemble import load_runtime_config  # noqa: E402

VARIANTS = ("off", "delta", "segments", "slope", "slope_segments")
LABELS = {
    "off": "不勾",
    "delta": "整体一阶差分",
    "segments": "两段都要扩张",
    "slope": "整体斜率+显著性",
    "slope_segments": "两段斜率+显著性",
}


@dataclass
class EngineResult:
    """一个引擎在全部品种、全部口径上的结果与判定。"""

    engine: str
    stats: dict[str, ThresholdStat] = field(default_factory=dict)
    trades: dict[str, int] = field(default_factory=dict)
    verdicts: dict[str, tuple[bool, str]] = field(default_factory=dict)


def _strs(text: str) -> list[str]:
    return [part.strip() for part in text.replace("，", ",").split(",") if part.strip()]


def _unique_products(symbols: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for symbol in symbols:
        product = product_key(symbol)
        if product in seen:
            continue
        seen.add(product)
        out.append(symbol)
    return out


def _one_product(cfg: dict[str, Any], symbol: str, engine: str, mode: str) -> dict[str, Any]:
    """只改引擎、品种和发散这一块，其余与实盘配置一致。"""
    local = deepcopy(cfg)
    local["_project_root"] = str(ROOT)
    strategy = local.setdefault("strategy", {})
    strategy["engine"] = engine
    strategy["symbols"] = [symbol]
    # 单引擎对照不走策略腿，否则腿里的过滤器会把这里的设置盖掉。
    strategy["legs"] = []
    local.setdefault("trade", {})["symbol"] = symbol

    filters = empty_filters()
    filters["divergence"].update(
        {
            "enabled": mode != "off",
            "mode": mode if mode != "off" else "slope_segments",
            # 5/10/20 是均线波段常用的信号口径，其它引擎没有自己的三线，就用这组。
            "a": 5,
            "b": 10,
            "c": 20,
            "atr_period": 20,
            "lookback": 5,
            "min_slope": 0.02,
            "min_t": 1.5,
            "min_r2": 0.3,
        }
    )
    strategy["entry_filters"] = filters
    return local


def _verdict(
    stat: ThresholdStat, base: ThresholdStat, *, min_trades: int
) -> tuple[bool, str]:
    """验收线：成交够、样本外更赚、样本外 Calmar 不掉、至少两折为正。"""
    if stat.trades < min_trades:
        return False, f"成交 {stat.trades} 笔，不够 {min_trades}"
    if stat.net <= base.net:
        return False, "全段净盈亏不如不勾"
    if stat.out_sample.net <= base.out_sample.net:
        return False, "样本外净盈亏不如不勾"
    if stat.out_sample.calmar < base.out_sample.calmar:
        return False, "样本外 Calmar 反而不如不勾"
    if stat.positive_folds < 2:
        return False, f"正收益折数 {stat.positive_folds}/{len(stat.folds)}"
    return True, "达标"


def _run_engine(
    cfg: dict[str, Any],
    engine: str,
    symbols: list[str],
    *,
    folds: int,
    min_trades: int,
) -> EngineResult:
    result = EngineResult(engine=engine)
    series: dict[str, list[tuple[list[str], list[float]]]] = {mode: [] for mode in VARIANTS}
    failures: list[str] = []
    for mode in VARIANTS:
        for symbol in symbols:
            local = _one_product(cfg, symbol, engine, mode)
            try:
                backtest = run_backtest_rollover(
                    local,
                    symbol=symbol,
                    volume=1,
                    engine=engine,
                    source="divergence",
                )
            except Exception as error:  # noqa: BLE001 - 单个组合失败不影响其它口径
                failures.append(f"{symbol} {LABELS[mode]}: {error}")
                continue
            if not backtest.equity or not backtest.equity_times:
                failures.append(f"{symbol} {LABELS[mode]}: 权益曲线为空")
                continue
            series[mode].append((list(backtest.equity_times), list(backtest.equity)))
            result.trades[mode] = result.trades.get(mode, 0) + int(backtest.performance.trades)
    if failures:
        print("\n未跑成功的组合：")
        for item in failures:
            print(f"  {item}")

    for mode in VARIANTS:
        if not series[mode]:
            continue
        result.stats[mode] = threshold_stat(
            series[mode], 0.0, result.trades.get(mode, 0), folds=folds
        )
    base = result.stats.get("off")
    if base is None:
        return result
    for mode in VARIANTS:
        stat = result.stats.get(mode)
        if stat is None:
            continue
        if mode == "off":
            result.verdicts[mode] = (True, "基线")
            continue
        result.verdicts[mode] = _verdict(stat, base, min_trades=min_trades)
    return result


def _print_engine(result: EngineResult) -> None:
    print("=" * 96)
    print(f"引擎：{result.engine}")
    print(
        f"{'口径':>16} {'成交':>4} {'全段净盈亏':>12} {'全段回撤':>10} "
        f"{'样本内净':>10} {'样本内Calmar':>12} {'样本外净':>10} {'样本外Calmar':>12} {'正收益折':>8}  判定"
    )
    for mode in VARIANTS:
        stat = result.stats.get(mode)
        if stat is None:
            print(f"{LABELS[mode]:>16} 没跑出结果")
            continue
        passes, why = result.verdicts.get(mode, (False, "未判定"))
        print(
            f"{LABELS[mode]:>16} {stat.trades:4d} {stat.net:+12.0f} {stat.max_drawdown:10.0f} "
            f"{stat.in_sample.net:+10.0f} {stat.in_sample.calmar:12.2f} "
            f"{stat.out_sample.net:+10.0f} {stat.out_sample.calmar:12.2f} "
            f"{stat.positive_folds:>4}/{len(stat.folds):<3}  {why if not passes or mode == 'off' else why}"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="三线发散过滤器 A/B：真实回测对照")
    parser.add_argument("--engines", default="bollinger,sar_trend", help="逗号分隔的引擎")
    parser.add_argument("--symbols", default="", help="逗号分隔的合约，留空=配置里的 symbols")
    parser.add_argument("--folds", type=int, default=3, help="时间折数，默认 3")
    parser.add_argument("--min-trades", type=int, default=30, help="验收最少成交笔数")
    parser.add_argument("--out", default="", help="输出 JSON；留空按引擎命名")
    args = parser.parse_args()

    cfg = load_runtime_config()
    engines = _strs(args.engines)
    raw_symbols = _strs(args.symbols) if args.symbols.strip() else list(
        (cfg.get("strategy") or {}).get("symbols") or []
    )
    symbols = _unique_products(raw_symbols)
    if not symbols:
        print("没有可对照的品种：配置 strategy.symbols 为空。")
        return 2

    print(f"品种：{', '.join(symbols)}（按品种去重）  折数：{args.folds}  最少成交：{args.min_trades}")
    results = [
        _run_engine(cfg, engine, symbols, folds=args.folds, min_trades=args.min_trades)
        for engine in engines
    ]
    for result in results:
        _print_engine(result)

    payload = {
        "symbols": symbols,
        "folds": args.folds,
        "min_trades": args.min_trades,
        "engines": {
            result.engine: {
                "trades": result.trades,
                "verdicts": {mode: {"passes": item[0], "reason": item[1]} for mode, item in result.verdicts.items()},
                "stats": {
                    mode: {
                        "trades": stat.trades,
                        "net": stat.net,
                        "max_drawdown": stat.max_drawdown,
                        "in_sample_net": stat.in_sample.net,
                        "in_sample_calmar": stat.in_sample.calmar,
                        "out_sample_net": stat.out_sample.net,
                        "out_sample_calmar": stat.out_sample.calmar,
                        "positive_folds": stat.positive_folds,
                        "folds": len(stat.folds),
                    }
                    for mode, stat in result.stats.items()
                },
            }
            for result in results
        },
    }
    out = Path(args.out) if args.out else ROOT / "data" / "发散过滤器对照.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out}")

    for result in results:
        passing = [mode for mode, item in result.verdicts.items() if item[0] and mode != "off"]
        if passing:
            best = max(passing, key=lambda mode: result.stats[mode].out_sample.calmar)
            print(f"{result.engine}：{LABELS[best]} 达标，样本外 Calmar 最高。")
        else:
            print(f"{result.engine}：没有口径达标，维持不勾。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
