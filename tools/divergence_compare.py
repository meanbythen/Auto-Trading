"""三线发散过滤器 A/B：对 bollinger / sar_trend / dual_ma / ema_swing 验证有效性。

每个引擎跑「不勾 + 四种判据」，其余配置完全一致，只改发散这一块：
  - ema_swing：写在 strategy.ema_swing 的 use_ema_divergence_filter / divergence_*，
    由引擎自己判；三线用它自己的信号三线（出厂 5/10/30）。
  - 其它引擎：写在 strategy.entry_filters.divergence，三线固定 5/10/20（没有自己的三线）。
按时间折算样本内/样本外，验收线写死在 _verdict 里，只跑回测，不写配置、不下单。

两个可选的稳健性检查：
  --rolling-starts 0,0.2,0.4,0.6  多起点：每个起点切一段 20% 长的样本外窗口，
                                  数「比不勾赚得多的窗口」有几个，避免只押中某一段。
  --grid                         门槛网格：回看 3/5/10 × 最小斜率 0/0.02/0.05 ×
                                  t 下限 × R² 下限，对 --grid-modes 指定的判据逐个回测。
                                  默认 t/R² 只有一档（1.5 / 0.3），用 --grid-min-ts /
                                  --grid-min-r2s 才扫这两维。

用法:
    python tools/divergence_compare.py
    python tools/divergence_compare.py --engines bollinger
    python tools/divergence_compare.py --engines ema_swing --out data/发散过滤器对照-ema_swing.json
    python tools/divergence_compare.py --engines dual_ma --rolling-starts 0,0.2,0.4,0.6
    python tools/divergence_compare.py --engines bollinger --grid
    python tools/divergence_compare.py --engines ema_swing --symbols lh2703 --leg-params
    python tools/divergence_compare.py --symbols fu2703,lh2703 --folds 3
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
from src.backtest.slope_gate import (  # noqa: E402
    ThresholdStat,
    _naive_ts,
    _segment,
    threshold_stat,
)
from src.risk.universe_table import product_key  # noqa: E402
from src.strategy.entry_filters import empty_filters  # noqa: E402
from src.strategy.params import ENGINE_SECTION_DEFAULTS  # noqa: E402
from src.utils.config_assemble import load_runtime_config  # noqa: E402

VARIANTS = ("off", "delta", "segments", "slope", "slope_segments")
# 这些引擎的三线发散由引擎自己判，写在 strategy.<引擎> 里，共享层会跳过。
EMA_ENGINES = ("ema_swing",)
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
    series: dict[str, list[tuple[list[str], list[float]]]] = field(default_factory=dict)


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


def _leg_box(cfg: dict[str, Any], symbol: str, engine: str) -> dict[str, Any] | None:
    """配置里这个品种这条腿的参数快照；没有就返回 None（退回出厂默认）。"""
    for leg in (cfg.get("strategy") or {}).get("legs") or []:
        if str(leg.get("engine") or "") != engine:
            continue
        if str(leg.get("symbol") or "") != symbol:
            continue
        box = (leg.get("params") or {}).get(engine)
        if isinstance(box, dict) and box:
            return dict(box)
    return None


def _one_product(
    cfg: dict[str, Any],
    symbol: str,
    engine: str,
    mode: str,
    *,
    lookback: int = 5,
    min_slope: float = 0.02,
    min_t: float = 1.5,
    min_r2: float = 0.3,
    use_leg_params: bool = False,
) -> dict[str, Any]:
    """只改引擎、品种和发散这一块，其余与实盘配置一致。"""
    local = deepcopy(cfg)
    local["_project_root"] = str(ROOT)
    strategy = local.setdefault("strategy", {})
    strategy["engine"] = engine
    strategy["symbols"] = [symbol]
    # 单引擎对照不走策略腿，否则腿里的过滤器会把这里的设置盖掉。
    strategy["legs"] = []
    local.setdefault("trade", {})["symbol"] = symbol

    if engine in EMA_ENGINES:
        # 均线波段的三线发散在引擎自己手里：三线就是它的信号三线，ATR 用乖离 ATR 根数。
        # 默认整节用出厂默认；--leg-params 时改用配置里这条腿的快照（ADX、慢跌放行等）。
        box = _leg_box(cfg, symbol, engine) if use_leg_params else None
        if box is None:
            box = dict(ENGINE_SECTION_DEFAULTS[engine])
        box.update(
            {
                "use_ema_divergence_filter": mode != "off",
                "divergence_mode": mode if mode != "off" else "slope_segments",
                "divergence_lookback": int(lookback),
                "divergence_min_slope": float(min_slope),
                "divergence_min_t": float(min_t),
                "divergence_min_r2": float(min_r2),
            }
        )
        strategy[engine] = box
        # 共享过滤器全关，只留下引擎自己的发散这一项，基线才干净。
        strategy["entry_filters"] = empty_filters()
        return local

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
            "lookback": int(lookback),
            "min_slope": float(min_slope),
            "min_t": float(min_t),
            "min_r2": float(min_r2),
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


def _span(series: list[tuple[list[str], list[float]]]) -> tuple[Any, Any] | None:
    stamps = [
        stamp
        for times, _ in series
        for stamp in (_naive_ts(item) for item in times)
        if stamp is not None
    ]
    if not stamps:
        return None
    return min(stamps), max(stamps)


def _rolling(
    series: dict[str, list[tuple[list[str], list[float]]]],
    starts: list[float],
    window: float,
) -> dict[str, dict[str, Any]]:
    """多起点：每个起点切一段固定长度的样本外窗口，和「不勾」在同一窗口比净盈亏。"""
    base_series = series.get("off") or []
    span = _span(base_series)
    if not span:
        return {}
    first, last = span
    total = last - first
    out: dict[str, dict[str, Any]] = {}
    for mode in VARIANTS:
        if mode == "off" or not series.get(mode):
            continue
        wins = 0
        net_diffs: list[float] = []
        calmar_diffs: list[float] = []
        for frac in starts:
            start = first + total * frac
            end = min(first + total * (frac + window), last)
            if end <= start:
                continue
            cand = _segment(series[mode], start, end, "窗口", include_end=True)
            base = _segment(base_series, start, end, "窗口", include_end=True)
            net_diffs.append(cand.net - base.net)
            calmar_diffs.append(cand.calmar - base.calmar)
            if cand.net > base.net:
                wins += 1
        if not net_diffs:
            continue
        out[mode] = {
            "windows": len(net_diffs),
            "wins": wins,
            "avg_net_diff": round(sum(net_diffs) / len(net_diffs), 2),
            "avg_calmar_diff": round(sum(calmar_diffs) / len(calmar_diffs), 4),
        }
    return out


def _print_rolling(
    engine: str,
    rolling: dict[str, dict[str, Any]],
    starts: list[float],
    window: float,
) -> None:
    if not rolling:
        return
    print(f"\n{engine} 多起点样本外（起点 {', '.join(f'{item:g}' for item in starts)}，窗口 {window:.0%}）：")
    print(f"{'口径':>16} {'窗口数':>6} {'胜出':>4} {'平均净差':>10} {'平均Calmar差':>12}")
    for mode in VARIANTS:
        row = rolling.get(mode)
        if not row:
            continue
        print(
            f"{LABELS[mode]:>16} {row['windows']:6d} {row['wins']:4d} "
            f"{row['avg_net_diff']:+10.0f} {row['avg_calmar_diff']:+12.2f}"
        )


def _run_grid(
    cfg: dict[str, Any],
    engine: str,
    symbols: list[str],
    *,
    folds: int,
    min_trades: int,
    lookbacks: list[int],
    slopes: list[float],
    min_ts: list[float],
    min_r2s: list[float],
    modes: list[str],
    baseline: ThresholdStat,
    use_leg_params: bool = False,
) -> list[dict[str, Any]]:
    """回看 × 最小斜率 × 斜率t下限 × 拟合R²下限 的网格，按同一验收线逐格判定。"""
    rows: list[dict[str, Any]] = []
    for mode in modes:
        for lookback in lookbacks:
            for slope in slopes:
                for min_t in min_ts:
                    for min_r2 in min_r2s:
                        series: list[tuple[list[str], list[float]]] = []
                        trades = 0
                        for symbol in symbols:
                            local = _one_product(
                                cfg,
                                symbol,
                                engine,
                                mode,
                                lookback=lookback,
                                min_slope=slope,
                                min_t=min_t,
                                min_r2=min_r2,
                                use_leg_params=use_leg_params,
                            )
                            try:
                                backtest = run_backtest_rollover(
                                    local,
                                    symbol=symbol,
                                    volume=1,
                                    engine=engine,
                                    source="divergence-grid",
                                )
                            except Exception:  # noqa: BLE001 - 单格失败不影响其它格
                                continue
                            if not backtest.equity or not backtest.equity_times:
                                continue
                            series.append((list(backtest.equity_times), list(backtest.equity)))
                            trades += int(backtest.performance.trades)
                        if not series:
                            continue
                        stat = threshold_stat(series, float(lookback), trades, folds=folds)
                        passes, why = _verdict(stat, baseline, min_trades=min_trades)
                        rows.append(
                            {
                                "mode": mode,
                                "lookback": lookback,
                                "min_slope": slope,
                                "min_t": min_t,
                                "min_r2": min_r2,
                                "trades": stat.trades,
                                "net": stat.net,
                                "max_drawdown": stat.max_drawdown,
                                "out_sample_net": stat.out_sample.net,
                                "out_sample_calmar": stat.out_sample.calmar,
                                "passes": passes,
                                "reason": why,
                            }
                        )
    return rows


def _print_grid(engine: str, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    print(f"\n{engine} 门槛网格：")
    print(
        f"{'口径':>16} {'回看':>4} {'最小斜率':>8} {'t下限':>6} {'R²下限':>7} {'成交':>4} "
        f"{'全段净':>10} {'回撤':>9} {'样本外净':>10} {'样本外Calmar':>12}  判定"
    )
    for row in rows:
        print(
            f"{LABELS[row['mode']]:>16} {row['lookback']:4d} {row['min_slope']:8.2f} "
            f"{row['min_t']:6.1f} {row['min_r2']:7.2f} "
            f"{row['trades']:4d} {row['net']:+10.0f} {row['max_drawdown']:9.0f} "
            f"{row['out_sample_net']:+10.0f} {row['out_sample_calmar']:12.2f}  {row['reason']}"
        )


def _run_engine(
    cfg: dict[str, Any],
    engine: str,
    symbols: list[str],
    *,
    folds: int,
    min_trades: int,
    use_leg_params: bool = False,
) -> EngineResult:
    result = EngineResult(engine=engine)
    series: dict[str, list[tuple[list[str], list[float]]]] = {mode: [] for mode in VARIANTS}
    failures: list[str] = []
    for mode in VARIANTS:
        for symbol in symbols:
            local = _one_product(cfg, symbol, engine, mode, use_leg_params=use_leg_params)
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
    result.series = series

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
    parser.add_argument(
        "--rolling-starts",
        default="",
        help="多起点检查：逗号分隔的起点比例，例如 0,0.2,0.4,0.6；留空=不做",
    )
    parser.add_argument("--rolling-window", type=float, default=0.2, help="多起点窗口占比，默认 0.2")
    parser.add_argument("--grid", action="store_true", help="跑门槛网格")
    parser.add_argument("--grid-lookbacks", default="3,5,10", help="网格的回看根数")
    parser.add_argument("--grid-min-slopes", default="0,0.02,0.05", help="网格的最小扩张斜率")
    parser.add_argument("--grid-min-ts", default="1.5", help="网格的斜率 t 下限（逗号分隔可多档）")
    parser.add_argument("--grid-min-r2s", default="0.3", help="网格的拟合 R² 下限（逗号分隔可多档）")
    parser.add_argument(
        "--grid-modes", default="slope,slope_segments", help="哪些判据进网格"
    )
    parser.add_argument(
        "--leg-params",
        action="store_true",
        help="均线波段用配置里这条腿的参数快照（ADX/慢跌放行等），不再用出厂默认",
    )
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
    if args.leg_params:
        print("参数：均线波段用配置里对应策略腿的快照，没有快照的品种退回出厂默认。")
    starts = [float(item) for item in _strs(args.rolling_starts)] if args.rolling_starts.strip() else []
    lookbacks = [int(item) for item in _strs(args.grid_lookbacks)]
    slopes = [float(item) for item in _strs(args.grid_min_slopes)]
    min_ts = [float(item) for item in _strs(args.grid_min_ts)]
    min_r2s = [float(item) for item in _strs(args.grid_min_r2s)]
    modes = [item for item in _strs(args.grid_modes) if item in VARIANTS and item != "off"]

    results = [
        _run_engine(
            cfg,
            engine,
            symbols,
            folds=args.folds,
            min_trades=args.min_trades,
            use_leg_params=args.leg_params,
        )
        for engine in engines
    ]
    rolling: dict[str, dict[str, dict[str, Any]]] = {}
    grids: dict[str, list[dict[str, Any]]] = {}
    for result in results:
        _print_engine(result)
        if starts:
            rolling[result.engine] = _rolling(result.series, starts, args.rolling_window)
            _print_rolling(result.engine, rolling[result.engine], starts, args.rolling_window)
        base = result.stats.get("off")
        if args.grid and base is not None and modes:
            grids[result.engine] = _run_grid(
                cfg,
                result.engine,
                symbols,
                folds=args.folds,
                min_trades=args.min_trades,
                lookbacks=lookbacks,
                slopes=slopes,
                min_ts=min_ts,
                min_r2s=min_r2s,
                modes=modes,
                baseline=base,
                use_leg_params=args.leg_params,
            )
            _print_grid(result.engine, grids[result.engine])

    payload = {
        "symbols": symbols,
        "folds": args.folds,
        "min_trades": args.min_trades,
        "rolling_starts": starts,
        "rolling_window": args.rolling_window,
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
                "rolling": rolling.get(result.engine, {}),
                "grid": grids.get(result.engine, []),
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
