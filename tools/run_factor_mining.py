"""因子挖掘 CLI — 扫一轮候选池。

用法:
    python tools/run_factor_mining.py                    # 扫 universe_symbols 全部合约
    python tools/run_factor_mining.py --symbols lh2703    # 只扫 lh2703
    python tools/run_factor_mining.py --symbols lh2703,fu2703 --period 15m
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.data.kline import KlineProvider
from src.research.pool import load_pool, save_pool
from src.research.scan import scan_regularities, format_scan_report
from src.utils.config_assemble import load_runtime_config
from src.data.periods import drop_forming_bar


def _is_loaded(symbol: str) -> bool:
    """主力连续（如 1H）不算具体合约，KlineProvider 会自动换成具体合约。"""
    return not (symbol.endswith("0") or symbol.upper().endswith("H"))


def main() -> int:
    parser = argparse.ArgumentParser(description="因子挖掘 CLI — 扫一轮候选池")
    parser.add_argument("--symbols", default="", help="逗号分隔品种，默认 universe_symbols")
    parser.add_argument("--period", default="15", help="K线周期（分钟），默认 15")
    parser.add_argument("--start", default="", help="起始日期 YYYY-MM-DD（可选）")
    parser.add_argument("--end", default="", help="结束日期 YYYY-MM-DD（可选）")
    parser.add_argument("--max-bars", type=int, default=10_000, help="单品种最大 K 线数")
    parser.add_argument("--min-symbols-cross", type=int, default=2, help="跨品种门槛：至少 N 个品种同时过关（1=关闭跨品种）")
    rollover_group = parser.add_mutually_exclusive_group()
    rollover_group.add_argument(
        "--rollover",
        action="store_true",
        default=None,
        help="把具体合约转成主力连续（lh2703→lh0）再拉 K 线扫因子",
    )
    rollover_group.add_argument(
        "--no-rollover",
        action="store_true",
        default=None,
        help="强制用具体合约，不转主力连续",
    )
    args = parser.parse_args()

    cfg = load_runtime_config()
    if not args.symbols:
        # 复用 history_cross_page.py 的逻辑
        from src.qt_ui.models.catalog import universe_symbols as _us

        symbols = _us({"_project_root": str(ROOT)})
    else:
        symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]

    if not symbols:
        print("✗ 没有合约可扫。--symbols 传了空，universe_symbols 也返回空。")
        return 1

    # —— 主力连续转换 ——
    force_roll = args.rollover
    # rollover 模式下 symbols 直接用主力代号/具体合约都可以，
    # 真正的多合约拼接在下面 _fetch_rollover_bars 里做。
    # 这里只做日志输出，不再偷偷把名字换成 lh0 导致天勤找不到。
    if force_roll:
        # 提取 product key（lh0→lh, lh2703→lh）
        import re as _re
        shown = []
        for s in symbols:
            letters = _re.match(r"^[A-Za-z]+", s.strip())
            shown.append((s, letters.group().lower() if letters else s))
        print(f"主力换月模式: {shown}（从主力合约表逐段拉具体合约 K 线）")

    period = args.period
    start = args.start or None
    end = args.end or None
    require_cross = args.min_symbols_cross >= 2

    print("=" * 60)
    print("因子挖掘 CLI")
    print("=" * 60)
    print(f"品种: {symbols}")
    print(f"周期: {period}m   起始: {start or '全量'}   结束: {end or '全量'}")
    print(f"跨品种门槛: {'至少 ' + str(args.min_symbols_cross) + ' 个品种同时过关' if require_cross else '关闭'}")
    print()

    # ── 拉 K 线 ──
    provider = KlineProvider(cfg)
    bars_by_symbol: dict[str, Any] = {}
    counts: dict[str, int] = {}
    skipped: list[str] = []

    if force_roll:
        # —— 主力换月路径：从主力合约表逐段拉具体合约 → 拼接成连续 K 线 ——
        from src.backtest.rollover import (
            load_main_periods, keep_old_contract_on_rollover_day, clip_periods,
            resolve_main_table,
        )
        import re as _re

        table_path = resolve_main_table(cfg, None)
        if table_path is None:
            print("⚠️ 没找到主力合约表（*主力合约表*.xlsx），退回到直接拉 symbol K 线")
            force_roll = False
        else:
            try:
                all_periods = load_main_periods(table_path)
                print(f"主力合约表已载入: {table_path}（{len(all_periods)} 个品种）")
            except Exception as exc:  # noqa: BLE001
                print(f"⚠️ 主力合约表读不出来（{exc}），退回直接拉 symbol K 线")
                force_roll = False

    for sym in symbols:
        t0 = time.time()
        print(f"[{sym}] 拉 {period}m 数据...", end=" ", flush=True)
        try:
            if force_roll:
                # —— rollover 模式：逐段拉具体合约 → 拼接 ——
                letters = _re.match(r"^[A-Za-z]+", sym.strip())
                product = (letters.group().lower() if letters else sym).strip()
                periods = all_periods.get(product, [])
                if not periods:
                    print(f"✗ 主力合约表里没有 {product} 的时段，跳过")
                    skipped.append(f"{sym}：主力合约表无时段")
                    continue
                periods = keep_old_contract_on_rollover_day(periods)
                segments = clip_periods(periods, start, end)
                if not segments:
                    print(f"✗ 所选区间与 {product} 主力时段不重叠")
                    skipped.append(f"{sym}：区间不重叠")
                    continue

                merged = []
                for period, seg_start, seg_end in segments:
                    seg_bars = provider.fetch(
                        period.symbol, period=period, max_bars=args.max_bars
                    )
                    if seg_bars is None or len(seg_bars) == 0:
                        continue
                    # 按时段截取
                    mask = (seg_bars.index >= pd.Timestamp(seg_start)) & (
                        seg_bars.index < pd.Timestamp(seg_end) + pd.Timedelta(days=1)
                    )
                    seg_bars = seg_bars.loc[mask]
                    seg_bars["_contract"] = period.symbol
                    if len(seg_bars) > 0:
                        merged.append(seg_bars)

                if not merged:
                    print("✗ 所有时段都没拉到 K 线")
                    skipped.append(f"{sym}：多段拉取全空")
                    continue

                frame = pd.concat(merged).sort_index()
                frame = frame[~frame.index.duplicated(keep="first")]
                frame = drop_forming_bar(frame)
                # 存时用原 symbol（用户给的或主力代号），保留 _contract 列标注来源
                bars_by_symbol[sym] = frame
                counts[sym] = len(frame)
                contracts_in_frame = sorted(frame["_contract"].unique())
                print(
                    f"✓ {len(frame)} bars ({len(contracts_in_frame)} 段 {contracts_in_frame}) "
                    f"[{time.time()-t0:.1f}s]  {frame.index[0]} ~ {frame.index[-1]}"
                )
            else:
                # —— 非 rollover 模式：直接拉 symbol ——
                frame = provider.fetch(sym, period=period, max_bars=args.max_bars)
                if frame is None or len(frame) == 0:
                    skipped.append(f"{sym}：没有 K 线")
                    print("✗ 空")
                    continue
                frame = drop_forming_bar(frame)
                if start:
                    frame = frame[frame.index >= pd.Timestamp(start)]
                if end:
                    frame = frame[frame.index < pd.Timestamp(end) + pd.Timedelta(days=1)]
                if frame is None or len(frame) < 100:
                    skipped.append(f"{sym}：日期过滤后只剩 {0 if frame is None else len(frame)} 根")
                    print("✗ 过滤后太少")
                    continue
                bars_by_symbol[sym] = frame
                counts[sym] = len(frame)
                print(f"✓ {len(frame)} bars [{time.time()-t0:.1f}s]  {frame.index[0]} ~ {frame.index[-1]}")
        except Exception as exc:  # noqa: BLE001
            skipped.append(f"{sym}：拉取失败 {exc}")
            print(f"✗ {exc}")

    if not bars_by_symbol:
        print("\n✗ 全部品种拉取失败，没法挖。")
        return 1

    # ── 扫描 ──
    print()
    print("[扫描] 跑目录因子 + 双因子组合 + IC/ICIR/Q5-Q1/WFA/Lock-IC/FDR...")
    t0 = time.time()
    items = scan_regularities(
        bars_by_symbol,
        require_cross_symbol=require_cross,
        previous=(load_pool(ROOT).get("items") if require_cross else None),
        cfg=cfg,
        period=period,
        record=False,
    )
    print(f"[{time.time()-t0:.1f}s] 扫完，产出 {len(items)} 条候选")

    if not items:
        print("\n⚠️ 没找到候选因子。可能原因：")
        print("  • 跨品种门槛太高（试试 --min-symbols-cross 1 关闭）")
        print("  • 数据量太少（拉长时间范围）")
        print("  • 这段行情里目录因子确实没有显著的（先跑一轮看结果再说）")

    # ── 存候选池 ──
    from src.research.styles import advise_styles

    advice = advise_styles(items)
    pool_path = save_pool(ROOT, items, extra={"style_advice": advice.to_dict()})

    # ── 打印报告 ──
    text = format_scan_report(
        items,
        symbols=list(bars_by_symbol.keys()),
        bars=counts,
        skipped=skipped,
        style_text="",
        diagnostics={},
    )
    text += f"\n候选池  {pool_path}"
    print()
    print(text)
    print()

    # ── 核心发现 Top ──
    _print_top_findings(items)

    return 0


def _print_top_findings(items: list[Any]) -> None:
    """打印 IC / ICIR 前几名。"""

    if not items:
        return

    # items 是 Regularity 或 dict
    rows = []
    for item in items:
        if isinstance(item, dict):
            ic_mean = float(item.get("ic_mean") or 0)
            icir = float(item.get("icir") or 0)
            verdict = str(item.get("verdict") or "")
            selected = bool(item.get("selected"))
            id_str = str(item.get("id") or "")
            title = str(item.get("title") or "")
            cross = str(item.get("cross_symbols") or item.get("symbols") or "")
        else:
            ic_mean = getattr(item, "ic_mean", 0) or 0
            icir = getattr(item, "icir", 0) or 0
            verdict = getattr(item, "verdict", "")
            selected = getattr(item, "selected", False)
            id_str = str(getattr(item, "id", "") or "")
            title = str(getattr(item, "title", "") or "")
            cross = str(getattr(item, "cross_symbols", "") or "")
        rows.append({
            "id": id_str, "title": title,
            "ic": abs(ic_mean), "icir": abs(icir),
            "verdict": verdict, "selected": selected, "cross": cross,
        })

    if not rows:
        return

    print("=" * 80)
    print("Top 候选因子（按 |IC| 降序）")
    print("=" * 80)
    rows.sort(key=lambda r: -r["ic"])
    print(f"  {'ID':<24} {'IC':>7} {'ICIR':>7} {'跨品种':>10} {'verdict':>12}")
    for r in rows[:15]:
        print(f"  {r['id']:<24} {r['ic']:>7.4f} {r['icir']:>7.2f} {r['cross']:>10} {r['verdict']:>12}")

    print()
    print("提示:")
    print("  • IC > 0.03 且 ICIR > 0.5 才值得你勾选候选池去 ML 组合 Tab 继续看")
    print("  • 候选池会自动存到 data/因子挖掘候选池.json")
    print("  • 用 GUI 里「因子挖掘」页的候选池勾选，或手动改 json 的 selected 字段")
    print("  • 然后开「组合回测 → Tab 2 ML 因子组合」→ 点「📥 从候选池加载已勾选因子」")


if __name__ == "__main__":
    raise SystemExit(main())
