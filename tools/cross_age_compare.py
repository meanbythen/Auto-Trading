"""「离交叉最远根数」A/B：ema_swing 追行情末尾的代价。

`ema_swing` 的 `max_bars_from_cross` 只挡新开仓：信号三线交叉那根算 0，之后每根 +1，
超过上限就放弃本次信号、等下一次交叉。0=不限（出厂默认）。
本脚本把 0 / 3 / 5 / 9 / 13 各跑一遍，其余参数一律出厂默认，只改这一个数。
按时间折算样本内/样本外，验收线同 divergence_compare：成交够、全段更赚、
样本外更赚、样本外 Calmar 不掉、至少两折为正。只跑回测，不写配置、不下单。

用法:
    python tools/cross_age_compare.py
    python tools/cross_age_compare.py --bars 0,3,5,9,13 --folds 5
    python tools/cross_age_compare.py --symbols lh2703,fu2703 --out data/_cross_age.json
"""

from __future__ import annotations

import argparse
import json
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.backtest.rollover import run_backtest_rollover  # noqa: E402
from src.backtest.slope_gate import ThresholdStat, threshold_stat  # noqa: E402
from src.risk.universe_table import product_key  # noqa: E402
from src.strategy.entry_filters import empty_filters  # noqa: E402
from src.strategy.params import ENGINE_SECTION_DEFAULTS  # noqa: E402
from src.utils.config_assemble import load_runtime_config  # noqa: E402

ENGINE = "ema_swing"


def _ints(text: str) -> list[int]:
    return sorted({int(part) for part in text.replace("，", ",").split(",") if part.strip()})


def _strs(text: str) -> list[str]:
    return [part.strip() for part in text.replace("，", ",").split(",") if part.strip()]


def _label(bars: int) -> str:
    return "不限" if bars <= 0 else f"{bars} 根"


def _one_product(cfg: dict[str, Any], symbol: str, bars: int) -> dict[str, Any]:
    """只改品种和「离交叉最远根数」，其余一律用 ema_swing 出厂默认。"""
    local = deepcopy(cfg)
    local["_project_root"] = str(ROOT)
    strategy = local.setdefault("strategy", {})
    strategy["engine"] = ENGINE
    strategy["symbols"] = [symbol]
    # 单引擎对照不走策略腿，否则腿里的参数快照会把这里的设置盖掉。
    strategy["legs"] = []
    local.setdefault("trade", {})["symbol"] = symbol
    box = dict(ENGINE_SECTION_DEFAULTS[ENGINE])
    box["max_bars_from_cross"] = int(bars)
    strategy[ENGINE] = box
    # 共享过滤器全关，基线才干净。
    strategy["entry_filters"] = empty_filters()
    return local


def _verdict(stat: ThresholdStat, base: ThresholdStat, *, min_trades: int) -> tuple[bool, str]:
    """验收线：成交够、全段更赚、样本外更赚、样本外 Calmar 不掉、至少两折为正。"""
    if stat.trades < min_trades:
        return False, f"成交 {stat.trades} 笔，不够 {min_trades}"
    if stat.net <= base.net:
        return False, "全段净盈亏不如不限"
    if stat.out_sample.net <= base.out_sample.net:
        return False, "样本外净盈亏不如不限"
    if stat.out_sample.calmar < base.out_sample.calmar:
        return False, "样本外 Calmar 反而不如不限"
    if stat.positive_folds < 2:
        return False, f"正收益折数 {stat.positive_folds}/{len(stat.folds)}"
    return True, "达标"


def main() -> int:
    parser = argparse.ArgumentParser(description="「离交叉最远根数」A/B：真实回测对照")
    parser.add_argument("--bars", default="0,3,5,9,13", help="逗号分隔的根数上限，0=不限（基线）")
    parser.add_argument("--symbols", default="", help="逗号分隔的合约，留空=配置里的 symbols")
    parser.add_argument("--folds", type=int, default=3, help="时间折数，默认 3")
    parser.add_argument("--min-trades", type=int, default=30, help="验收最少成交笔数")
    parser.add_argument("--out", default="", help="输出 JSON；留空写 data/离交叉最远根数对照.json")
    args = parser.parse_args()

    cfg = load_runtime_config()
    raw_symbols = _strs(args.symbols) if args.symbols.strip() else list(
        (cfg.get("strategy") or {}).get("symbols") or []
    )
    symbols: list[str] = []
    seen: set[str] = set()
    for symbol in raw_symbols:
        product = product_key(symbol)
        if product in seen:
            continue
        seen.add(product)
        symbols.append(symbol)
    if not symbols:
        print("没有可对照的品种：配置 strategy.symbols 为空。")
        return 2

    bars_list = sorted(set(_ints(args.bars)) | {0})
    print(f"引擎：{ENGINE}  品种：{', '.join(symbols)}（按品种去重）")
    print(f"档位：{', '.join(_label(item) for item in bars_list)}  折数：{args.folds}")
    print("=" * 96)

    series: dict[int, list[tuple[list[str], list[float]]]] = {bars: [] for bars in bars_list}
    trades: dict[int, int] = {bars: 0 for bars in bars_list}
    failures: list[str] = []
    for bars in bars_list:
        for symbol in symbols:
            local = _one_product(cfg, symbol, bars)
            try:
                result = run_backtest_rollover(
                    local, symbol=symbol, volume=1, engine=ENGINE, source="cross_age"
                )
            except Exception as error:  # noqa: BLE001 - 单个组合失败不影响其它档位
                failures.append(f"{symbol} {_label(bars)}: {error}")
                continue
            if not result.equity or not result.equity_times:
                failures.append(f"{symbol} {_label(bars)}: 权益曲线为空")
                continue
            series[bars].append((list(result.equity_times), list(result.equity)))
            trades[bars] += int(result.performance.trades)
    if failures:
        print("\n未跑成功的组合：")
        for item in failures:
            print(f"  {item}")

    stats: dict[int, ThresholdStat] = {}
    for bars in bars_list:
        if not series[bars]:
            continue
        stats[bars] = threshold_stat(series[bars], float(bars), trades.get(bars, 0), folds=args.folds)
    base = stats.get(0)
    if base is None:
        print("没有基线（0=不限）回测结果，无法对照。")
        return 2

    print("\n" + "=" * 96)
    print(
        f"{'档位':>10} {'成交':>4} {'全段净盈亏':>12} {'全段回撤':>10} "
        f"{'样本内净':>10} {'样本内Calmar':>12} {'样本外净':>10} {'样本外Calmar':>12} {'正收益折':>8}  判定"
    )
    verdicts: dict[int, tuple[bool, str]] = {}
    for bars in bars_list:
        stat = stats.get(bars)
        if stat is None:
            print(f"{_label(bars):>10} 没跑出结果")
            continue
        if bars == 0:
            verdicts[bars] = (True, "基线")
        else:
            verdicts[bars] = _verdict(stat, base, min_trades=args.min_trades)
        passes, why = verdicts[bars]
        print(
            f"{_label(bars):>10} {stat.trades:4d} {stat.net:+12.0f} {stat.max_drawdown:10.0f} "
            f"{stat.in_sample.net:+10.0f} {stat.in_sample.calmar:12.2f} "
            f"{stat.out_sample.net:+10.0f} {stat.out_sample.calmar:12.2f} "
            f"{stat.positive_folds:>4}/{len(stat.folds):<3}  {why}"
        )

    payload = {
        "engine": ENGINE,
        "symbols": symbols,
        "folds": args.folds,
        "min_trades": args.min_trades,
        "bars": bars_list,
        "stats": {
            str(bars): {
                "trades": stat.trades,
                "net": stat.net,
                "max_drawdown": stat.max_drawdown,
                "in_sample_net": stat.in_sample.net,
                "in_sample_calmar": stat.in_sample.calmar,
                "out_sample_net": stat.out_sample.net,
                "out_sample_calmar": stat.out_sample.calmar,
                "positive_folds": stat.positive_folds,
                "folds": len(stat.folds),
                "passes": verdicts.get(bars, (False, ""))[0],
                "reason": verdicts.get(bars, (False, ""))[1],
            }
            for bars, stat in stats.items()
        },
        "failures": failures,
    }
    out = Path(args.out) if args.out.strip() else ROOT / "data" / "离交叉最远根数对照.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out}")

    passing = [bars for bars in bars_list if bars and verdicts.get(bars, (False, ""))[0]]
    if passing:
        best = max(passing, key=lambda bars: stats[bars].out_sample.calmar)
        print(f"{ENGINE}：{_label(best)} 达标，样本外 Calmar 最高。")
    else:
        print(f"{ENGINE}：没有档位达标，维持不限（0）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
