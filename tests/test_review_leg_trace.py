"""策略腿当日日志回溯：周期一致才归纳，同一根 K 线只留最后一次。"""

from __future__ import annotations

import json
from datetime import datetime

from src.review.leg_trace import build_leg_trace_lines
from src.review.session import SessionWindow


def _cfg() -> dict:
    return {
        "strategy": {
            "engine": "ema_swing",
            "timeframe": "15",
            "legs": [
                {
                    "symbol": "fu2703",
                    "engine": "ema_swing",
                    "timeframe": "15",
                    "trail_timeframe": "15",
                    "enabled": True,
                }
            ],
        }
    }


def _window() -> list[SessionWindow]:
    return [
        SessionWindow(
            name="日盘",
            start=datetime(2026, 12, 16, 9, 0),
            end=datetime(2026, 12, 16, 15, 0),
        )
    ]


def _write_logs(tmp_path) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "run_2026-12-16.log").write_text(
        "\n".join(
            [
                "2026-12-16 09:16:01.000 | INFO     | run | - | src.strategy.explain:_emit_scan_brief - "
                "fu2703 扫描解说 | 信号15m 最新已收盘 2026-12-16 09:15:00 | 阴线 开1 高2 低0 收1 | "
                "不符合开仓条件（观望）| 乖离率 4.00 倍ATR 超过上限 3.50",
                "2026-12-16 09:16:20.000 | INFO     | run | - | src.strategy.explain:_emit_scan_brief - "
                "fu2703 扫描解说 | 信号15m 最新已收盘 2026-12-16 09:15:00 | 阴线 开1 高2 低0 收1 | "
                "符合开仓条件 → 做空 | 空头排列",
                "2026-12-16 09:31:00.000 | INFO     | run | - | src.strategy.explain:_emit_scan_brief - "
                "fu2703 扫描解说 | 信号15m 最新已收盘 2026-12-16 09:30:00 | 阴线 开1 高2 低0 收1 | "
                "不符合开仓条件（观望）| 15分钟 ADX=10.0<25.0，市场无趋势",
                "2026-12-16 10:01:00.000 | INFO     | run | - | src.strategy.explain:_emit_scan_brief - "
                "fu2703 扫描解说 | 信号60m 最新已收盘 2026-12-16 10:00:00 | 阴线 开1 高2 低0 收1 | "
                "符合开仓条件 → 做多 | 不该算进 15 分钟",
            ]
        ),
        encoding="utf-8",
    )
    data = tmp_path / "data"
    data.mkdir()
    events = [
        {
            "ts": "2026-12-16T09:16:30",
            "event": "bias_block_open",
            "symbol": "fu2703",
            "reason": "开仓乖离过大",
        },
        {
            "ts": "2026-12-16T09:16:40",
            "event": "bias_block_open",
            "symbol": "fu2703",
            "reason": "开仓乖离过大",
        },
    ]
    (data / "events.jsonl").write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in events),
        encoding="utf-8",
    )
    (data / "slippage_log.csv").write_text(
        "ts,symbol,action,volume,theory_price,fill_price,slip_ticks,tick,executor,dry_run,account\n"
        "2026-12-16T09:20:00,fu2703,sell_open,1,3398,3390,,1,ctp,0,\n",
        encoding="utf-8",
    )


def test_same_bar_keeps_last_verdict_and_merges_blocks(tmp_path) -> None:
    _write_logs(tmp_path)
    text = "\n".join(
        build_leg_trace_lines(
            tmp_path,
            _cfg(),
            symbol="fu2703",
            engine="ema_swing",
            timeframe="15",
            windows=_window(),
            replay_opens=0,
        )
    )
    assert "十五、策略腿当日日志回溯" in text
    assert "记下 2 根已收盘 K 线" in text
    assert "开仓信号：1 根（做多 0，做空 1）" in text
    assert "ADX 不够 1 根" in text
    assert "下单前乖离过大，放弃开仓 1 根" in text
    assert "理论 3398  成交 3390" in text
    assert "不利 8 跳" in text
    assert "不该算进 15 分钟" not in text
    assert "当天日志 1 根符合开仓，重放是 0 笔" in text


def test_different_period_does_not_use_the_scan_log(tmp_path) -> None:
    _write_logs(tmp_path)
    text = "\n".join(
        build_leg_trace_lines(
            tmp_path,
            _cfg(),
            symbol="fu2703",
            engine="ema_swing",
            timeframe="60",
            windows=_window(),
        )
    )
    assert "周期不一致" in text
    assert "符合开仓" not in text


def test_unknown_symbol_skips_the_log(tmp_path) -> None:
    text = "\n".join(
        build_leg_trace_lines(
            tmp_path,
            _cfg(),
            symbol="ag2702",
            engine="keltner",
            timeframe="15",
            windows=_window(),
        )
    )
    assert "不在策略腿里" in text
