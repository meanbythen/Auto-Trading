"""
回测 AI 分析的素材整理。

功能：把一份历史回测归档整理成一段结构化文字，交给大模型解读。
原理：模型不看 K 线图，只读数字。所以先用归档里的报告和信号 K 线，
      算出「行情处在什么状态」「策略在每类行情里表现如何」「是不是拟合出来的」
      「同品种其他策略同期怎么样」，再交给模型。模型只负责解读这些事实。
      这里只做计算和排版，不调用模型，也不改任何配置或账本。
"""

from __future__ import annotations

import gzip
import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
from loguru import logger

from src.backtest import report_archive
from src.backtest.param_history import strategy_display_name

# 送给模型的正文字数上限。llm_comment 那边还有一层 24000 的裁剪，这里先控住。
MAX_DIGEST_CHARS = 20000
# 横向对比最多列几个策略，太多会让模型抓不住重点。
PEER_LIMIT = 6
# 分段统计里，单段少于这么多笔就不单独下结论，避免 2 笔样本误导模型。
MIN_SEGMENT_TRADES = 3

SEGMENT_TREND = "趋势段"
SEGMENT_RANGE = "震荡段"
SEGMENT_CHOP = "高波动段"


def _num(value: Any) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(out) or math.isinf(out):
        return None
    return out


def _pct(value: Any, digits: int = 2) -> str:
    """小数转百分比文本。0.5048 → 50.48%。拿不到就写「—」。"""
    num = _num(value)
    if num is None:
        return "—"
    return f"{num * 100:.{digits}f}%"


def _fmt(value: Any, digits: int = 2) -> str:
    num = _num(value)
    if num is None:
        return "—"
    return f"{num:.{digits}f}"


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("AI 摘要读取失败 {}: {}", path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def load_bars(folder: Path) -> pd.DataFrame:
    """读归档里的信号 K 线。

    归档把行情按段存成 data/segment_*_signal.csv.gz。可能有多段，按时间合并去重。
    读不到就返回空表，摘要里如实说明「没有 K 线」，不编行情。
    """
    frames: list[pd.DataFrame] = []
    for path in sorted(folder.glob("data/segment_*_signal.csv.gz")):
        try:
            with gzip.open(path, "rt", encoding="utf-8") as fh:
                frame = pd.read_csv(fh)
        except (OSError, ValueError, pd.errors.EmptyDataError) as exc:
            logger.warning("读取归档 K 线失败 {}: {}", path, exc)
            continue
        if frame.empty or "datetime" not in frame.columns:
            continue
        frames.append(frame)
    if not frames:
        return pd.DataFrame()
    bars = pd.concat(frames, ignore_index=True)
    bars["datetime"] = pd.to_datetime(bars["datetime"], errors="coerce")
    bars = bars.dropna(subset=["datetime"])
    for col in ("open", "high", "low", "close", "volume"):
        if col in bars.columns:
            bars[col] = pd.to_numeric(bars[col], errors="coerce")
    bars = bars.dropna(subset=["close"]).drop_duplicates(subset=["datetime"])
    return bars.sort_values("datetime").reset_index(drop=True)


def _atr(bars: pd.DataFrame, period: int = 14) -> pd.Series:
    high = bars["high"] if "high" in bars else bars["close"]
    low = bars["low"] if "low" in bars else bars["close"]
    prev_close = bars["close"].shift(1)
    true_range = pd.concat(
        [(high - low).abs(), (high - prev_close).abs(), (low - prev_close).abs()], axis=1
    ).max(axis=1)
    return true_range.rolling(period, min_periods=max(2, period // 2)).mean()


def _adx(bars: pd.DataFrame, period: int = 14) -> pd.Series:
    high = bars["high"] if "high" in bars else bars["close"]
    low = bars["low"] if "low" in bars else bars["close"]
    up = high.diff()
    down = -low.diff()
    plus_dm = up.where((up > down) & (up > 0), 0.0)
    minus_dm = down.where((down > up) & (down > 0), 0.0)
    atr = _atr(bars, period).replace(0, float("nan"))
    plus_di = 100 * plus_dm.rolling(period, min_periods=2).sum() / atr
    minus_di = 100 * minus_dm.rolling(period, min_periods=2).sum() / atr
    denom = (plus_di + minus_di).replace(0, float("nan"))
    dx = (100 * (plus_di - minus_di).abs() / denom).astype("float64")
    return dx.rolling(period, min_periods=2).mean()


def market_profile(bars: pd.DataFrame) -> dict[str, Any]:
    """行情画像：涨跌幅、波动水平、趋势强度、振幅、跳空。全部来自归档 K 线。"""
    if bars.empty:
        return {"ok": False}
    close = bars["close"].astype(float)
    first, last = float(close.iloc[0]), float(close.iloc[-1])
    atr = _atr(bars)
    adx = _adx(bars)
    atr_now = _num(atr.iloc[-1])
    atr_med = _num(atr.median())
    atr_pct_rank = None
    clean_atr = atr.dropna()
    if atr_now is not None and not clean_atr.empty:
        atr_pct_rank = float((clean_atr <= atr_now).mean())
    ema = close.ewm(span=60, adjust=False).mean()
    slope = None
    if len(ema) >= 21:
        base = _num(ema.iloc[-21])
        now = _num(ema.iloc[-1])
        if base and now is not None and abs(base) > 1e-9:
            slope = (now - base) / base
    amp = None
    if {"high", "low"}.issubset(bars.columns):
        amp = _num((((bars["high"] - bars["low"]) / close).abs()).mean())
    gap = None
    gap_max = None
    if len(bars) > 1:
        gaps = (bars["open"] / close.shift(1) - 1).dropna() if "open" in bars else pd.Series(dtype=float)
        if not gaps.empty:
            gap = _num(gaps.abs().mean())
            gap_max = _num(gaps.abs().max())
    return {
        "ok": True,
        "bars": int(len(bars)),
        "start": bars["datetime"].iloc[0].strftime("%Y-%m-%d %H:%M"),
        "end": bars["datetime"].iloc[-1].strftime("%Y-%m-%d %H:%M"),
        "first": first,
        "last": last,
        "change": (last - first) / first if abs(first) > 1e-9 else None,
        "high": _num(bars["high"].max()) if "high" in bars else _num(close.max()),
        "low": _num(bars["low"].min()) if "low" in bars else _num(close.min()),
        "atr_now": atr_now,
        "atr_median": atr_med,
        "atr_pct_rank": atr_pct_rank,
        "adx_now": _num(adx.iloc[-1]),
        "adx_median": _num(adx.median()),
        "ema60_slope": slope,
        "amplitude": amp,
        "gap_avg": gap,
        "gap_max": gap_max,
    }


def regime_labels(bars: pd.DataFrame) -> pd.DataFrame:
    """给每根 K 线打上「趋势 / 震荡 / 高波动」标签，供分段绩效使用。

    规则：ADX 高于自身中位数算趋势，否则算震荡；ATR 处于最高 25% 分位时改判高波动。
    阈值全部取这段行情自己的分位数，不写死绝对水平，避免不同品种之间不可比。
    """
    if bars.empty:
        return bars.assign(regime=pd.Series(dtype=str))
    out = bars.copy()
    atr = _atr(out)
    adx = _adx(out)
    adx_mid = _num(adx.median())
    atr_q75 = _num(atr.quantile(0.75))
    labels: list[str] = []
    for adx_v, atr_v in zip(adx.tolist(), atr.tolist(), strict=False):
        a = _num(adx_v)
        t = _num(atr_v)
        if a is None or t is None:
            labels.append(SEGMENT_RANGE)
            continue
        if atr_q75 is not None and t >= atr_q75:
            labels.append(SEGMENT_CHOP)
        elif adx_mid is not None and a >= adx_mid:
            labels.append(SEGMENT_TREND)
        else:
            labels.append(SEGMENT_RANGE)
    out["regime"] = labels
    return out


def segment_performance(bars: pd.DataFrame, trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把每笔交易按开仓时刻归入行情分段，统计各段绩效。"""
    if bars.empty or not trades:
        return []
    tagged = regime_labels(bars)[["datetime", "regime"]].copy()
    rows: list[dict[str, Any]] = []
    for trade in trades:
        if not isinstance(trade, dict):
            continue
        try:
            entry = pd.to_datetime(trade.get("entry_time"), errors="coerce")
        except (TypeError, ValueError):
            continue
        if pd.isna(entry):
            continue
        prior = tagged[tagged["datetime"] <= entry]
        regime = str(prior["regime"].iloc[-1]) if not prior.empty else SEGMENT_RANGE
        pnl = _num(trade.get("pnl")) or 0.0
        rows.append({"regime": regime, "pnl": pnl})
    if not rows:
        return []
    frame = pd.DataFrame(rows)
    stats: list[dict[str, Any]] = []
    for regime, group in frame.groupby("regime"):
        pnl = group["pnl"].astype(float)
        stats.append(
            {
                "regime": str(regime),
                "trades": int(len(pnl)),
                "net_pnl": float(pnl.sum()),
                "win_rate": float((pnl > 0).mean()),
                "avg_pnl": float(pnl.mean()),
            }
        )
    order = {SEGMENT_TREND: 0, SEGMENT_RANGE: 1, SEGMENT_CHOP: 2}
    return sorted(stats, key=lambda item: order.get(item["regime"], 9))


def _robustness_lines(report: dict[str, Any]) -> list[str]:
    """过拟合与稳健性：直接引用回测自己算好的指标，不重新推导。

    归档里 robustness 的每一项都是 dict（pbo/dsr/bootstrap 各自带样本与说明），
    所以先取块再取数，拿不到就照实说没有。
    """
    analysis = report.get("analysis") if isinstance(report.get("analysis"), dict) else {}
    robust = analysis.get("robustness") if isinstance(analysis.get("robustness"), dict) else {}
    lines: list[str] = []

    pbo_block = robust.get("pbo") if isinstance(robust.get("pbo"), dict) else {}
    pbo = _num(pbo_block.get("pbo"))
    if pbo is not None:
        lines.append(
            f"- 过拟合概率 PBO {_pct(pbo)}"
            f"（{pbo_block.get('n_strategies', '—')} 个候选、"
            f"{pbo_block.get('n_partitions', '—')} 个分区算出；越高越像拟合出来的）"
        )
    dsr_block = robust.get("dsr") if isinstance(robust.get("dsr"), dict) else {}
    dsr = _num(dsr_block.get("dsr"))
    if dsr is not None:
        lines.append(
            f"- 去偏夏普 DSR {_fmt(dsr, 3)}"
            f"（原始夏普 {_fmt(dsr_block.get('sharpe'), 3)}，"
            f"试验次数 {dsr_block.get('n_trials', '—')}；越低越可能只是运气）"
        )
    bs = robust.get("bootstrap") if isinstance(robust.get("bootstrap"), dict) else {}
    low = _num(bs.get("low"))
    high = _num(bs.get("high"))
    if low is not None and high is not None:
        lines.append(
            f"- 单笔收益自助重采样 {bs.get('n', '—')} 次：95% 区间 {_fmt(low)} ~ {_fmt(high)}"
            f"，均值 {_fmt(bs.get('mean'))}（区间跨 0 说明优势不稳）"
        )

    joint = report.get("joint_perturbation") if isinstance(report.get("joint_perturbation"), dict) else {}
    points = joint.get("points") if isinstance(joint.get("points"), list) else []
    pnls = [
        value
        for value in (_num(p.get("net_pnl")) for p in points if isinstance(p, dict))
        if value is not None
    ]
    if pnls:
        if len(pnls) > 1 and max(pnls) - min(pnls) < 1e-9:
            lines.append(
                f"- 参数同时扰动 {len(pnls)} 组，结果完全相同（{_fmt(pnls[0], 0)}）。"
                "这说明该策略可扰动的参数很少或扰动没生效，不能据此认为参数平台很稳。"
            )
        else:
            lines.append(
                f"- 参数同时扰动 {len(pnls)} 组：最好 {_fmt(max(pnls), 0)}"
                f"，最差 {_fmt(min(pnls), 0)}，是否出现悬崖："
                f"{'是' if joint.get('cliff') else '否'}"
            )
    sensitivity = analysis.get("sensitivity") if isinstance(analysis.get("sensitivity"), dict) else {}
    plateau = _num(sensitivity.get("plateau") or sensitivity.get("score"))
    if plateau is not None:
        lines.append(f"- 参数平台度 {_fmt(plateau, 3)}（越高说明邻近参数也好用）")

    evaluation = report.get("evaluation") if isinstance(report.get("evaluation"), dict) else {}
    conclusion = str(evaluation.get("conclusion_text") or "").strip()
    if conclusion:
        lines.append(f"- 程序自己的评估结论：{conclusion}")
    for item in (evaluation.get("failed_items") or [])[:5]:
        lines.append(f"- 未通过项：{item}")
    for item in (evaluation.get("watch_items") or [])[:5]:
        lines.append(f"- 需要盯住：{item}")
    return lines


def _peer_lines(
    root: Path | str, row: dict[str, Any], limit: int = PEER_LIMIT
) -> list[str]:
    """同品种、同信号周期的其他策略同期表现，用来回答「换策略会不会更好」。"""
    symbol = str(row.get("symbol") or "")
    timeframe = str(row.get("timeframe") or "")
    start = str(row.get("start_date") or "")
    end = str(row.get("end_date") or "")
    self_id = str(row.get("experiment_id") or "")
    if not symbol:
        return []
    try:
        peers = report_archive.list_backtest_reports(
            root, symbol=symbol, timeframe=timeframe or None, limit=limit * 6
        )
    except Exception as exc:  # noqa: BLE001 - 归档读不到不影响主分析
        logger.warning("横向对比读取归档失败 {}: {}", symbol, exc)
        return []
    lines: list[str] = []
    seen: set[str] = set()
    for peer in peers:
        engine = str(peer.get("engine") or "")
        # 自己那一份不重复列，否则模型会把当前策略当成「另一个候选」
        if not engine or engine in seen or str(peer.get("experiment_id") or "") == self_id:
            continue
        seen.add(engine)
        phase = ""
        if start and end:
            phase = f"{peer.get('start_date') or ''}~{peer.get('end_date') or ''}"
        lines.append(
            f"- {strategy_display_name(engine)}｜净盈亏 {_fmt(peer.get('net_pnl'), 0)}"
            f"｜胜率 {_pct(peer.get('win_rate'))}"
            f"｜盈亏比 {_fmt(peer.get('payoff'))}"
            f"｜最大回撤 {_fmt(peer.get('max_drawdown'), 0)}"
            f"｜{phase}"
        )
        if len(lines) >= limit:
            break
    return lines


def _section(title: str, lines: list[str]) -> list[str]:
    if not lines:
        return []
    return [f"\n【{title}】", *lines]


def build_digest(
    root: Path | str,
    experiment_id: str,
    *,
    peer_limit: int = PEER_LIMIT,
) -> str:
    """把一份回测归档整理成给模型看的完整摘要。

    只读归档文件，不联网、不重跑回测。归档缺什么就写「没有记录」，不让模型补。
    """
    exp_id = str(experiment_id or "").strip()
    bundle = report_archive.load_report_bundle(root, exp_id)
    folder = Path(bundle.get("folder") or (Path(root) / "data" / "experiments" / exp_id))
    report = _read_json(folder / "report.json")
    manifest = _read_json(folder / "manifest.json")

    perf = report.get("performance") or {}
    details = manifest.get("details") or {}
    symbol = str(details.get("symbol") or bundle.get("symbol") or report.get("symbol") or "—")
    engine = str(details.get("engine") or bundle.get("engine") or "")
    timeframe = str(details.get("timeframe") or bundle.get("timeframe") or report.get("timeframe") or "—")
    trail_tf = str(details.get("trail_timeframe") or report.get("trail_timeframe") or "—")
    params = report.get("params_snapshot") or {}

    head = [
        f"品种：{symbol}｜策略：{strategy_display_name(engine) if engine else '—'}"
        f"｜信号周期：{timeframe}｜止损周期：{trail_tf}",
        f"实验编号：{exp_id}｜归档时间：{manifest.get('created_at') or report.get('ran_at') or '—'}",
    ]
    if bundle.get("created_at"):
        head[1] = f"实验编号：{exp_id}｜归档时间：{bundle.get('created_at')}"
    if params:
        detail_params = {
            key: params[key]
            for key in list(params)[:12]
            if isinstance(params[key], (int, float, str, bool))
        }
        if detail_params:
            head.append("关键参数：" + "，".join(f"{k}={v}" for k, v in detail_params.items()))

    perf_lines = [
        f"- 成交笔数 {perf.get('trades', '—')}"
        f"（盈 {perf.get('wins', '—')} / 亏 {perf.get('losses', '—')}）",
        f"- 胜率 {_pct(perf.get('win_rate'))}｜盈亏比 {_fmt(perf.get('payoff'))}"
        f"｜期望 {_fmt(perf.get('expectancy'), 3)}",
        f"- 净盈亏 {_fmt(perf.get('net_pnl'), 0)}｜盈利因子 {_fmt(perf.get('profit_factor'), 3)}"
        f"｜收益率 {_pct(perf.get('return_rate'))}｜年化 {_pct(perf.get('annual_return'))}",
        f"- 最大回撤 {_fmt(perf.get('max_drawdown'), 0)}（{_pct(perf.get('max_drawdown_pct'))}）"
        f"｜回撤天数 {perf.get('drawdown_days', '—')}",
        f"- 夏普 {_fmt(perf.get('sharpe'), 2)}｜索提诺 {_fmt(perf.get('sortino'), 2)}"
        f"｜Ulcer {_fmt(perf.get('ulcer'), 4)}"
        f"｜暴露度 {_pct(perf.get('exposure'))}｜成本占比 {_pct(perf.get('cost_ratio'))}",
        f"- 最大单笔盈利 {_fmt(perf.get('max_win'), 0)}｜最大单笔亏损 {_fmt(perf.get('max_loss'), 0)}"
        f"｜单笔最大盈利占净利 {_pct(perf.get('max_win_share'))}",
    ]

    bars = load_bars(folder)
    profile = market_profile(bars)
    market_lines: list[str] = []
    if profile.get("ok"):
        market_lines = [
            f"- 覆盖 {profile['bars']} 根 K 线：{profile['start']} → {profile['end']}",
            f"- 区间 {profile['first']:.4g} → {profile['last']:.4g}"
            f"，涨跌 {_pct(profile.get('change'))}"
            f"，最高 {_fmt(profile.get('high'))} / 最低 {_fmt(profile.get('low'))}",
            f"- 波动：当前 ATR {_fmt(profile.get('atr_now'))}"
            f"，历史中位 {_fmt(profile.get('atr_median'))}"
            f"，处于历史 {_pct(profile.get('atr_pct_rank'), 0)} 分位",
            f"- 趋势：当前 ADX {_fmt(profile.get('adx_now'), 1)}"
            f"，历史中位 {_fmt(profile.get('adx_median'), 1)}"
            f"；EMA60 近 20 根斜率 {_pct(profile.get('ema60_slope'))}",
            f"- 单根平均振幅 {_pct(profile.get('amplitude'))}"
            f"｜平均跳空 {_pct(profile.get('gap_avg'))}"
            f"｜最大跳空 {_pct(profile.get('gap_max'))}",
            "- 说明：最高/最低取自归档 K 线的极值。主连拼接在换月处会有跳变，"
            "若极值与区间首末明显对不上，以区间首末和涨跌幅为准，不要把极值当成目标位。",
        ]
    else:
        market_lines = ["- 归档里没有可读的信号 K 线，行情画像缺失。不要凭空推测走势。"]

    segments = segment_performance(bars, report.get("trades") or [])
    segment_lines: list[str] = []
    for item in segments:
        if item["trades"] < MIN_SEGMENT_TRADES:
            segment_lines.append(
                f"- {item['regime']}：{item['trades']} 笔，样本太少，不单独下结论"
            )
            continue
        segment_lines.append(
            f"- {item['regime']}：{item['trades']} 笔"
            f"，净盈亏 {_fmt(item['net_pnl'], 0)}"
            f"，胜率 {_pct(item['win_rate'])}"
            f"，单笔均值 {_fmt(item['avg_pnl'])}"
        )
    if not segment_lines:
        segment_lines = ["- 没有可用的逐笔记录，无法按行情分段统计。"]

    robust_lines = _robustness_lines(report) or ["- 归档里没有稳健性/过拟合指标。"]
    peer_lines = _peer_lines(root, {**bundle, **details}, limit=peer_limit)

    text_lines: list[str] = ["期货程序历史回测摘要", *head]
    text_lines += _section("一、该次回测的绩效", perf_lines)
    text_lines += _section("二、这段行情长什么样", market_lines)
    text_lines += _section("三、策略在每类行情里的表现", segment_lines)
    text_lines += _section("四、稳健性与过拟合检验（程序已算好）", robust_lines)
    text_lines += _section("五、同品种同周期的其他策略", peer_lines or ["- 归档里没有可比的其他策略。"])
    text_lines += _section("六、程序记录的过滤与拒单", _filter_lines(report))

    text = "\n".join(text_lines).strip()
    if len(text) > MAX_DIGEST_CHARS:
        head_len = MAX_DIGEST_CHARS - 300
        text = text[:head_len] + "\n\n……摘要过长，后面省略……"
    return text


def _filter_lines(report: dict[str, Any]) -> list[str]:
    """策略在回测里被拦掉了多少次，说明规则有多紧。"""
    lines: list[str] = []
    blocks = report.get("filter_blocks")
    if isinstance(blocks, dict) and blocks:
        total = sum(int(v) for v in blocks.values() if _num(v) is not None)
        lines.append(f"- 过滤器累计拦下 {total} 次")
        for name, count in sorted(blocks.items(), key=lambda kv: -(_num(kv[1]) or 0))[:5]:
            lines.append(f"  - {name}：{count} 次")
    rejected = report.get("rejected")
    if isinstance(rejected, list) and rejected:
        lines.append(f"- 被拒绝的报单 {len(rejected)} 笔")
    ambiguities = report.get("ambiguities")
    if isinstance(ambiguities, list) and ambiguities:
        lines.append(f"- 存疑记录 {len(ambiguities)} 条")
    return lines


def digest_meta(root: Path | str, experiment_id: str) -> dict[str, Any]:
    """页面显示用的小信息：这份摘要对应哪只票、哪个策略、哪个周期。"""
    bundle = report_archive.load_report_bundle(root, experiment_id)
    details: dict[str, Any] = {}
    folder = Path(bundle.get("folder") or "")
    if folder and folder.is_dir():
        manifest = _read_json(folder / "manifest.json")
        details = manifest.get("details") or {}
    return {
        "experiment_id": str(experiment_id or ""),
        "symbol": str(details.get("symbol") or bundle.get("symbol") or ""),
        "engine": str(details.get("engine") or bundle.get("engine") or ""),
        "timeframe": str(details.get("timeframe") or bundle.get("timeframe") or ""),
        "created_at": str(bundle.get("created_at") or ""),
    }


def session_key_for(experiment_id: str) -> str:
    """追问会话的键：一份回测一份会话，避免不同回测的追问混在一起。"""
    exp = str(experiment_id or "").strip() or "unknown"
    return f"backtest-{exp}"


def digest_stamp(experiment_id: str) -> str:
    """给人看的会话时间戳占位，followup 会话需要一个日期字段。"""
    exp = str(experiment_id or "").strip()
    return exp[:8] if len(exp) >= 8 else datetime.now().strftime("%Y%m%d")
