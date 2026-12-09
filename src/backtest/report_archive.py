"""
历史回测报告归档查询

功能：在已有 experiments 归档上挂报告全文，并按日期/品种/策略/周期筛选查看。
原理：每次回测本来就会写入 data/experiments/<id>/（含脱敏后的详细配置）；
      界面生成完整文字后，再补写 report.txt，方便人读，不必再打开 Excel。
"""

from __future__ import annotations

import json
import re
import shutil
from datetime import date, datetime
from pathlib import Path
from typing import Any

from loguru import logger

from src.utils.jsonio import atomic_write_json

# 实验编号只允许时间戳+十六进制，防止路径穿越删错目录
_SAFE_EXPERIMENT_ID = re.compile(r"^[0-9T]{8,20}-[0-9a-fA-F]{6,32}$")


def experiments_dir(root: Path | str) -> Path:
    return Path(root) / "data" / "experiments"


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("读取归档失败 {}: {}", path, exc)
        return None
    return data if isinstance(data, dict) else None


def load_index(root: Path | str) -> list[dict[str, Any]]:
    """读 experiments/index.json；没有就返回空列表。"""
    path = experiments_dir(root) / "index.json"
    data = _read_json(path)
    if not data:
        return []
    rows = data.get("experiments") or []
    return [row for row in rows if isinstance(row, dict)]


def _parse_day(value: Any) -> date | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(text[:10], fmt).date()
        except ValueError:
            continue
    return None


def _is_backtest_kind(kind: str) -> bool:
    k = str(kind or "").lower()
    return "backtest" in k


def _apply_performance(
    out: dict[str, Any],
    perf: dict[str, Any],
    *,
    evaluation: dict[str, Any] | None = None,
    snapshot: dict[str, Any] | None = None,
) -> None:
    """
    把回测 performance / 评估 metrics 写进列表行。
    盈利覆盖=净盈亏-最大回撤；收益率优先 performance，旧档用净盈亏÷margin_used 补算。
    """
    if "net_pnl" in perf:
        out["net_pnl"] = perf.get("net_pnl")
    if "trades" in perf:
        out["trades"] = perf.get("trades")
    if "win_rate" in perf:
        out["win_rate"] = perf.get("win_rate")
    if "payoff" in perf:
        out["payoff"] = perf.get("payoff")
    if "expectancy" in perf:
        out["expectancy"] = perf.get("expectancy")
    if "max_drawdown" in perf:
        out["max_drawdown"] = perf.get("max_drawdown")
    if "max_drawdown_pct" in perf:
        out["max_drawdown_pct"] = perf.get("max_drawdown_pct")
    if perf.get("return_rate") is not None:
        out["return_rate"] = perf.get("return_rate")
    if perf.get("drawdown_days") is not None:
        out["drawdown_days"] = perf.get("drawdown_days")
    if perf.get("annual_return") is not None:
        out["annual_return"] = perf.get("annual_return")
    if perf.get("max_win") is not None:
        out["max_win"] = perf.get("max_win")
    if perf.get("max_loss") is not None:
        out["max_loss"] = perf.get("max_loss")
    if perf.get("max_win_share") is not None:
        out["max_win_share"] = perf.get("max_win_share")

    cover = perf.get("profit_cover")
    if cover is None:
        try:
            cover = float(perf.get("net_pnl") or 0) - float(perf.get("max_drawdown") or 0)
        except (TypeError, ValueError):
            cover = None
    if cover is not None:
        out["profit_cover"] = cover

    # 卡尔玛、最大连亏在评估 metrics 里（旧报告也有）
    ev_metrics = (evaluation or {}).get("metrics") or {}
    if isinstance(ev_metrics, dict):
        if ev_metrics.get("calmar") is not None and "calmar" not in out:
            out["calmar"] = ev_metrics.get("calmar")
        if ev_metrics.get("consecutive_losses") is not None and "consecutive_losses" not in out:
            out["consecutive_losses"] = ev_metrics.get("consecutive_losses")
        if out.get("expectancy") is None and ev_metrics.get("expectancy") is not None:
            out["expectancy"] = ev_metrics.get("expectancy")
        if out.get("return_rate") is None and ev_metrics.get("return_rate") is not None:
            out["return_rate"] = ev_metrics.get("return_rate")
        if out.get("profit_cover") is None and ev_metrics.get("profit_cover") is not None:
            out["profit_cover"] = ev_metrics.get("profit_cover")
        # 旧档：回撤天数 / 年化 / 单笔极值可能只在评估 metrics
        if out.get("drawdown_days") is None and ev_metrics.get("drawdown_days") is not None:
            out["drawdown_days"] = ev_metrics.get("drawdown_days")
        if out.get("annual_return") is None and ev_metrics.get("annual_return") is not None:
            out["annual_return"] = ev_metrics.get("annual_return")
        if out.get("max_win") is None and ev_metrics.get("max_win") is not None:
            out["max_win"] = ev_metrics.get("max_win")
        if out.get("max_loss") is None and ev_metrics.get("max_loss") is not None:
            out["max_loss"] = ev_metrics.get("max_loss")
        if out.get("max_win_share") is None and ev_metrics.get("max_win_share") is not None:
            out["max_win_share"] = ev_metrics.get("max_win_share")

    # 旧归档没有 return_rate：用快照里的峰值保证金补算
    if out.get("return_rate") is None:
        snap = snapshot or {}
        try:
            margin = float(snap.get("margin_used") or 0)
            pnl = float(out.get("net_pnl") if out.get("net_pnl") is not None else perf.get("net_pnl") or 0)
            if margin > 1e-9:
                out["return_rate"] = pnl / margin
        except (TypeError, ValueError):
            pass

    # 旧归档没有单笔盈利占比：有最大盈利和净利时现场补
    if out.get("max_win_share") is None:
        try:
            mw = float(out.get("max_win") if out.get("max_win") is not None else perf.get("max_win") or 0)
            pnl = float(out.get("net_pnl") if out.get("net_pnl") is not None else perf.get("net_pnl") or 0)
            if pnl > 1e-9 and mw > 1e-9:
                out["max_win_share"] = mw / pnl
        except (TypeError, ValueError):
            pass


def _apply_analysis(out: dict[str, Any], analysis: dict[str, Any] | None) -> None:
    """把 analysis.path_risk 里的日波动、VaR95 写进列表行（没有则不动）。"""
    path = (analysis or {}).get("path_risk") if isinstance(analysis, dict) else None
    if not isinstance(path, dict):
        return
    if out.get("vol_daily") is None and path.get("vol_daily") is not None:
        out["vol_daily"] = path.get("vol_daily")
    var = path.get("var") or {}
    if out.get("var95") is None and isinstance(var, dict) and var.get("95") is not None:
        out["var95"] = var.get("95")


def enrich_index_row(root: Path | str, row: dict[str, Any]) -> dict[str, Any]:
    """
    用 manifest / report.json 补全筛选与列表字段。
    旧索引缺 engine、周期、盈亏、胜率等时，按需读盘一次。
    """
    out = dict(row)
    exp_id = str(out.get("experiment_id") or "")
    if not exp_id:
        return out
    folder = experiments_dir(root) / exp_id
    need_meta = not out.get("engine") or not out.get("timeframe")
    need_metrics = any(
        key not in out
        for key in (
            "net_pnl",
            "trades",
            "win_rate",
            "payoff",
            "expectancy",
            "calmar",
            "consecutive_losses",
            "max_drawdown",
            "max_drawdown_pct",
            "profit_cover",
            "return_rate",
            "drawdown_days",
            "annual_return",
            "max_win_share",
            "vol_daily",
            "var95",
        )
    )
    if need_meta:
        manifest = _read_json(folder / "manifest.json") or {}
        details = manifest.get("details") or {}
        out.setdefault("engine", str(details.get("engine") or ""))
        out.setdefault("timeframe", str(details.get("timeframe") or ""))
        out.setdefault("trail_timeframe", str(details.get("trail_timeframe") or ""))
        out.setdefault("start_date", str(details.get("start_date") or ""))
        out.setdefault("end_date", str(details.get("end_date") or ""))
        # 合约：details.symbol 优先，否则沿用索引
        if details.get("symbol"):
            out["symbol"] = details.get("symbol")
    if need_metrics:
        report = _read_json(folder / "report.json") or {}
        perf = report.get("performance") or {}
        evaluation = report.get("evaluation") or {}
        snap = report.get("params_snapshot") or {}
        _apply_performance(out, perf, evaluation=evaluation, snapshot=snap)
        _apply_analysis(out, report.get("analysis") if isinstance(report.get("analysis"), dict) else {})
        # 很旧的报告没有 max_win：从成交列表现场补，方便看单笔极值占比
        if out.get("max_win") is None or out.get("max_loss") is None:
            pnls: list[float] = []
            for trade in report.get("trades") or []:
                if not isinstance(trade, dict):
                    continue
                try:
                    pnls.append(float(trade.get("pnl")))
                except (TypeError, ValueError):
                    continue
            if pnls:
                if out.get("max_win") is None:
                    out["max_win"] = max(pnls)
                if out.get("max_loss") is None:
                    out["max_loss"] = min(pnls)
                if out.get("max_win_share") is None:
                    try:
                        net = float(out.get("net_pnl") or 0)
                        mw = float(out.get("max_win") or 0)
                        if net > 1e-9 and mw > 1e-9:
                            out["max_win_share"] = mw / net
                    except (TypeError, ValueError):
                        pass
        if not out.get("timeframe") and report.get("timeframe"):
            out["timeframe"] = report.get("timeframe")
        if not out.get("symbol") and report.get("symbol"):
            out["symbol"] = report.get("symbol")
        if not out.get("engine") and snap.get("engine"):
            out["engine"] = snap.get("engine")
    out["has_report_text"] = (folder / "report.txt").exists()
    out["has_config"] = (folder / "manifest.json").exists()
    return out


def list_backtest_reports(
    root: Path | str,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    symbol: str | None = None,
    engine: str | None = None,
    timeframe: str | None = None,
    limit: int = 300,
) -> list[dict[str, Any]]:
    """
    按条件列出历史回测归档（新在前）。
    symbol/engine/timeframe 空字符串表示不限。
    """
    rows: list[dict[str, Any]] = []
    sym = str(symbol or "").strip()
    eng = str(engine or "").strip().lower()
    tf = str(timeframe or "").strip()
    for raw in load_index(root):
        if not _is_backtest_kind(str(raw.get("kind") or "")):
            continue
        # 先用索引廉价过滤，再补全字段，避免一次打开几百个 JSON
        day = _parse_day(raw.get("created_at"))
        if date_from and day and day < date_from:
            continue
        if date_to and day and day > date_to:
            continue
        if sym and raw.get("symbol") and sym not in str(raw.get("symbol") or ""):
            continue
        if eng and raw.get("engine") and str(raw.get("engine") or "").strip().lower() != eng:
            continue
        if tf and raw.get("timeframe") and str(raw.get("timeframe") or "").strip() != tf:
            continue
        row = enrich_index_row(root, raw)
        if sym and sym not in str(row.get("symbol") or ""):
            continue
        if eng and str(row.get("engine") or "").strip().lower() != eng:
            continue
        if tf and str(row.get("timeframe") or "").strip() != tf:
            continue
        rows.append(row)
    rows.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
    return rows[: max(1, int(limit))]


def attach_report_text(root: Path | str, report_text: str) -> Path | None:
    """
    把界面生成的完整报告挂到「最近一次」实验目录。
    同时把净盈亏等摘要写回 index，方便浏览器筛选。
    """
    last = _read_json(Path(root) / "data" / "backtest_last.json")
    if not last:
        return None
    exp = last.get("experiment") or {}
    exp_id = str(exp.get("experiment_id") or "").strip()
    if not exp_id:
        logger.warning("最近回测没有 experiment_id，跳过报告归档")
        return None
    folder = experiments_dir(root) / exp_id
    folder.mkdir(parents=True, exist_ok=True)
    text_path = folder / "report.txt"
    try:
        text_path.write_text(str(report_text or ""), encoding="utf-8")
    except OSError as exc:
        logger.warning("写入实验报告全文失败 {}: {}", text_path, exc)
        return None

    # 同步一份脱敏配置，单独文件方便打开
    manifest = _read_json(folder / "manifest.json") or {}
    snapshot = ((manifest.get("config") or {}).get("snapshot")) or {}
    if snapshot:
        try:
            atomic_write_json(folder / "config_snapshot.json", snapshot)
        except Exception as exc:  # noqa: BLE001
            logger.warning("写入配置快照失败: {}", exc)

    _patch_index_after_attach(root, exp_id, last, manifest)
    return text_path


def _patch_index_after_attach(
    root: Path | str,
    exp_id: str,
    last: dict[str, Any],
    manifest: dict[str, Any],
) -> None:
    """更新索引里这一条的筛选字段与盈亏摘要。"""
    index_path = experiments_dir(root) / "index.json"
    data = _read_json(index_path)
    if not data:
        return
    rows = list(data.get("experiments") or [])
    details = manifest.get("details") or {}
    perf = last.get("performance") or {}
    snap = last.get("params_snapshot") or {}
    patched = False
    for i, row in enumerate(rows):
        if not isinstance(row, dict) or str(row.get("experiment_id")) != exp_id:
            continue
        row = dict(row)
        row["has_report_text"] = True
        row["engine"] = str(details.get("engine") or snap.get("engine") or row.get("engine") or "")
        row["timeframe"] = str(
            details.get("timeframe") or last.get("timeframe") or row.get("timeframe") or ""
        )
        row["trail_timeframe"] = str(
            details.get("trail_timeframe")
            or last.get("trail_timeframe")
            or row.get("trail_timeframe")
            or ""
        )
        if details.get("symbol") or last.get("symbol"):
            row["symbol"] = details.get("symbol") or last.get("symbol")
        _apply_performance(
            row,
            perf,
            evaluation=last.get("evaluation") or {},
            snapshot=last.get("params_snapshot") or {},
        )
        rows[i] = row
        patched = True
        break
    if patched:
        data["experiments"] = rows
        try:
            atomic_write_json(index_path, data)
        except Exception as exc:  # noqa: BLE001
            logger.warning("更新实验索引失败: {}", exc)


def load_report_bundle(root: Path | str, experiment_id: str) -> dict[str, Any]:
    """
    取出一份归档：报告全文、详细配置、元信息。
    没有 report.txt 时，用 report.json 拼一段简要说明。
    """
    exp_id = str(experiment_id or "").strip()
    folder = experiments_dir(root) / exp_id
    manifest = _read_json(folder / "manifest.json") or {}
    report = _read_json(folder / "report.json") or {}
    text = ""
    text_path = folder / "report.txt"
    if text_path.exists():
        try:
            text = text_path.read_text(encoding="utf-8")
        except OSError:
            text = ""
    if not text:
        text = _fallback_report_text(exp_id, report, manifest)
    config = ((manifest.get("config") or {}).get("snapshot")) or {}
    if not config:
        cfg_path = folder / "config_snapshot.json"
        config = _read_json(cfg_path) or {}
    details = manifest.get("details") or {}
    return {
        "experiment_id": exp_id,
        "created_at": manifest.get("created_at") or "",
        "kind": manifest.get("kind") or "",
        "symbol": details.get("symbol") or report.get("symbol") or "",
        "engine": details.get("engine") or (report.get("params_snapshot") or {}).get("engine") or "",
        "timeframe": details.get("timeframe") or report.get("timeframe") or "",
        "report_text": text,
        "config_snapshot": config,
        "folder": str(folder),
        "has_report_text_file": text_path.exists(),
    }


def _fallback_report_text(
    exp_id: str, report: dict[str, Any], manifest: dict[str, Any]
) -> str:
    """旧归档没有全文时的简要可读摘要。"""
    perf = report.get("performance") or {}
    details = manifest.get("details") or {}
    lines = [
        f"实验 {exp_id}",
        f"归档时间  {manifest.get('created_at') or report.get('ran_at') or ''}",
        f"品种  {details.get('symbol') or report.get('symbol') or ''}",
        f"策略  {details.get('engine') or (report.get('params_snapshot') or {}).get('engine') or ''}",
        f"信号周期  {details.get('timeframe') or report.get('timeframe') or ''}",
        f"止损周期  {details.get('trail_timeframe') or report.get('trail_timeframe') or ''}",
        "",
        f"成交笔数  {perf.get('trades', '')}",
        f"胜率  {perf.get('win_rate', '')}",
        f"净盈亏  {perf.get('net_pnl', '')}",
        f"盈利因子  {perf.get('profit_factor', '')}",
        f"最大回撤  {perf.get('max_drawdown', '')}",
        "",
        "（这次归档时还没有保存界面完整报告。重新跑一次历史回测后会自动带上全文。）",
        f"原始数据目录：data/experiments/{exp_id}/",
    ]
    return "\n".join(lines)


def filter_choices(root: Path | str) -> dict[str, list[str]]:
    """浏览器下拉框选项：优先用索引字段，避免打开时扫全部磁盘。"""
    symbols: set[str] = set()
    engines: set[str] = set()
    timeframes: set[str] = set()
    for raw in load_index(root):
        if not _is_backtest_kind(str(raw.get("kind") or "")):
            continue
        if raw.get("symbol"):
            symbols.add(str(raw["symbol"]))
        if raw.get("engine"):
            engines.add(str(raw["engine"]))
        if raw.get("timeframe"):
            timeframes.add(str(raw["timeframe"]))
    return {
        "symbols": sorted(symbols),
        "engines": sorted(engines),
        "timeframes": sorted(timeframes, key=lambda x: (len(x), x)),
    }


def delete_experiment_archive(root: Path | str, experiment_id: str) -> None:
    """
    完整删除一条实验归档：目录（报告全文、配置快照、K 线等）+ 索引条目。
    若 data/backtest_last.json 正好指向这条，一并清掉 last 指针文件（含 txt）。
    """
    exp_id = str(experiment_id or "").strip()
    if not exp_id or not _SAFE_EXPERIMENT_ID.match(exp_id):
        raise ValueError("实验编号不合法，不能删除。")
    base = experiments_dir(root)
    folder = (base / exp_id).resolve()
    # 必须落在 experiments 目录内，防止 ../ 误删
    try:
        folder.relative_to(base.resolve())
    except ValueError as exc:
        raise ValueError("实验目录不在归档区内，拒绝删除。") from exc

    if folder.exists():
        shutil.rmtree(folder)
        logger.info("已删除实验归档目录 {}", folder)

    index_path = base / "index.json"
    data = _read_json(index_path)
    if data:
        before = list(data.get("experiments") or [])
        after = [
            row
            for row in before
            if not (isinstance(row, dict) and str(row.get("experiment_id")) == exp_id)
        ]
        if len(after) != len(before):
            data["experiments"] = after
            atomic_write_json(index_path, data)

    # 最近一次指针若指向已删实验，清掉，避免界面还以为还在
    last_json = Path(root) / "data" / "backtest_last.json"
    last = _read_json(last_json)
    if last and str((last.get("experiment") or {}).get("experiment_id") or "") == exp_id:
        for path in (
            last_json,
            Path(root) / "data" / "backtest_last.txt",
        ):
            try:
                if path.exists():
                    path.unlink()
            except OSError as exc:
                logger.warning("清理最近回测指针失败 {}: {}", path, exc)
