"""
策略优化入口

单品种优化:
    python tools/run_optimize.py --symbol bu2612
多品种(首品种优化 + 其余验收):
    python tools/run_optimize.py --symbols fu2703,lh2703,au2706
都不指定 → 读 config.yaml 里 strategy.symbols，第一个做 symbol，其余做 cross_symbols

加 --apply 会把通过检验的参数写进 config.yaml。检验段或其它品种大面积大亏时不会写入。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.backtest.optimizer import (
    apply_params_to_config,
    format_perf_block,
    optimize_strategy,
    save_optimization_report,
)
from src.utils.config_assemble import load_runtime_config, save_runtime_config


def _parse_symbols(single: str, multi: str, cfg: dict[str, Any]) -> tuple[str | None, list[str]]:
    """返回 (主品种, cross_symbols 验收列表)。

    语义:
      - --symbol 与 --symbols 同时给 → 明确报错
      - 只给 --symbol a → (a, [])  单品种优化
      - 只给 --symbols a,b,c → (a, [b,c])  首品种优化 + 其余验收
      - 都没给 → 用 config 里 strategy.symbols
    """
    has_single = bool(str(single or "").strip())
    has_multi = bool(str(multi or "").strip())

    if has_single and has_multi:
        raise ValueError(
            "--symbol 与 --symbols 不能同时使用。"
            "单品种请用 --symbol xxx，多品种请用 --symbols a,b,c"
        )

    if has_single:
        primary = str(single).strip()
        return (primary, [])

    if has_multi:
        tokens = [t.strip() for t in multi.split(",") if t.strip()]
        if not tokens:
            raise ValueError("--symbols 解析为空，请至少提供一个合约")
        primary = tokens[0]
        return (primary, tokens[1:])

    # 都没指定 → 读配置
    watch = list((cfg.get("strategy") or {}).get("symbols") or [])
    if not watch:
        return (None, [])
    primary = watch[0]
    return (primary, watch[1:])


def main() -> int:
    parser = argparse.ArgumentParser(description="策略优化")
    parser.add_argument(
        "--symbol",
        default="",
        help="单合约（主优化品种），向后兼容",
    )
    parser.add_argument(
        "--symbols",
        default="",
        help="多合约逗号分隔，第一个做主优化，其余自动做多品种验收",
    )
    parser.add_argument("--apply", action="store_true", help="把最优参数写入 config.yaml")
    parser.add_argument("--max-trials", type=int, default=80)
    parser.add_argument("--holdout-pct", type=float, default=30, help="检验比例，默认 30")
    parser.add_argument("--mode", default="一次切断", help="一次切断 或 滚动前进")
    parser.add_argument("--walk-steps", type=int, default=3, help="滚动前进段数")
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
    parser.add_argument(
        "--dsr-gate",
        type=float,
        default=None,
        help="DSR 硬门阈值，默认 0.95。PBO 通过时自动降级 DSR 为警告（中低频策略 T 天然少）",
    )
    parser.add_argument(
        "--pbo-soft-passes-dsr",
        action="store_true",
        default=None,
        help="启用 PBO 通过时 DSR 自动降级（默认启用）",
    )
    parser.add_argument(
        "--no-pbo-soft-passes-dsr",
        action="store_true",
        default=None,
        help="禁用 PBO 通过时 DSR 自动降级（两个硬门独立生效）",
    )
    args = parser.parse_args()

    cfg = load_runtime_config()
    cfg["_project_root"] = str(ROOT)

    # —— 决定是否强制 rollover ——
    force_rollover: bool | None = None
    if args.rollover:
        force_rollover = True
    elif args.no_rollover:
        force_rollover = False
    if force_rollover is not None:
        cfg.setdefault("backtest", {})["rollover_main"] = force_rollover

    try:
        primary, cross = _parse_symbols(args.symbol, args.symbols, cfg)
    except ValueError as exc:
        print(f"参数错误: {exc}")
        return 1

    if not primary:
        print(
            "没有找到任何合约。请用 --symbol / --symbols 指定，"
            "或在 config.yaml 的 strategy.symbols 里配置。"
        )
        return 1

    print("=" * 52)
    print("策略优化开始（网格搜索，可能需要几分钟）")
    print(f"主优化品种: {primary}")
    if cross:
        print(f"多品种验收: {', '.join(cross)}")
    print("=" * 52)
    # —— PBO 软过 DSR 逻辑 ——
    # 默认启用：PBO 通过时 DSR 不再是硬门（适合中低频策略，成交数 T 天然少）
    # 显式 --no-pbo-soft-passes-dsr 禁用
    pbo_soft_passes_dsr = True
    if args.no_pbo_soft_passes_dsr:
        pbo_soft_passes_dsr = False

    dsr_gate_low = args.dsr_gate if args.dsr_gate is not None else 0.95

    result = optimize_strategy(
        cfg,
        symbol=primary,
        max_trials=args.max_trials,
        holdout_pct=args.holdout_pct,
        mode=args.mode,
        walk_steps=args.walk_steps,
        cross_symbols=cross or None,
        dsr_gate_low=dsr_gate_low,
        pbo_soft_passes_dsr=pbo_soft_passes_dsr,
    )
    print("\n===== 挑出的参数 =====")
    print(f"品种: {result.symbol}")
    print(f"检验方式: {result.mode}，检验比例 {result.holdout_pct:.0f}%")
    print(f"训练段: {result.train_bars} 根，到 {result.train_end}")
    print(f"检验段: {result.holdout_bars} 根，从 {result.holdout_start} 起")
    print(f"训练得分: {result.best_score:.3f}")
    print(f"参数: {result.best_params}")
    print("\n".join(format_perf_block("训练成绩", result.train_performance or result.best_performance)))
    print("\n".join(format_perf_block("检验成绩", result.holdout_performance)))
    if result.cross_symbol_rows:
        print("\n===== 多品种验收 =====")
        for row in result.cross_symbol_rows:
            print(row)
    print(result.accept_reason)

    out = ROOT / "data" / "optimize_last.json"
    save_optimization_report(result, out)
    print(f"报告: {out}")

    if args.apply and result.accepted and result.best_params:
        new_cfg = apply_params_to_config(cfg, result.best_params, engine=result.engine)
        save_runtime_config(new_cfg)
        print("已把通过验收的参数写入 config.yaml，请重新加载后再启动。")
    elif args.apply:
        print("没有写入。检验没过，或没有挑出参数。配置没有改。")
    elif result.best_params and result.accepted:
        print("未写入配置。若确认要用，请加参数 --apply 再跑一次，或在界面点「把最优参数写入配置」。")
    elif result.best_params:
        print("未写入配置。这组没有通过检验，加 --apply 也不会写入。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
