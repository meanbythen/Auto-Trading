"""过滤器贡献度事后分析 CLI。

用法:
    python tools/analyze_filters.py                          # 分析 data/backtest_last.json
    python tools/analyze_filters.py --backtest data/xxx.json # 指定 JSON
    python tools/analyze_filters.py --save                   # 额外保存到 data/filter_contribution_last.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.backtest.filter_contribution import (
    analyze_filter_contributions,
    print_analysis,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="过滤器贡献度事后分析")
    parser.add_argument(
        "--backtest",
        default=str(ROOT / "data" / "backtest_last.json"),
        help="回测结果 JSON 路径（默认 data/backtest_last.json）",
    )
    parser.add_argument("--save", action="store_true", help="保存到 data/filter_contribution_last.json")
    args = parser.parse_args()

    path = Path(args.backtest)
    if not path.exists():
        print(f"找不到回测结果: {path}")
        return 1

    result = analyze_filter_contributions(backtest_json_path=path)
    print_analysis(result)

    if args.save:
        out = ROOT / "data" / "filter_contribution_last.json"
        payload: dict[str, Any] = {
            "symbol": result.symbol,
            "timeframe": result.timeframe,
            "bars_count": result.bars_count,
            "trades_count": result.trades_count,
            "blocks_count": result.blocks_count,
            "stages": [
                {
                    "stage": s.stage,
                    "label": s.label,
                    "total": s.total,
                    "profitable": s.profitable,
                    "losing": s.losing,
                    "pnl_profitable": s.pnl_profitable,
                    "pnl_losing": s.pnl_losing,
                    "net_contribution": s.net_contribution,
                    "hit_rate_if_unblocked": s.hit_rate_if_unblocked,
                }
                for s in result.stages
            ],
            "outcomes": [
                {
                    "stage": o.stage,
                    "side": o.side,
                    "entry_price": o.entry_price,
                    "stop_price": o.stop_price,
                    "exit_price": o.exit_price,
                    "pnl_per_unit": o.pnl_per_unit,
                    "bars_held": o.bars_held,
                    "exit_reason": o.exit_reason,
                    "time_entry": o.time_entry,
                    "time_exit": o.time_exit,
                }
                for o in result.outcomes
            ],
        }
        out.write_text(
            json.dumps(payload, ensure_ascii=False, default=str, indent=2),
            encoding="utf-8",
        )
        print(f"\n已保存: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
