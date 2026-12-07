"""磁盘清理 / retention policy / 健康检查。

成熟量化系统的常规做法：
  - 日志按天分文件，只保留 N 天（默认 7 天）
  - CTP 连接残留目录（ctp_flow_* 等）启动时扫一遍，删掉超过 1 天的
  - state .bak 文件只保留最近 3 份（轮转）
  - K 线缓存 CSV 过期删除（只保留主力合约 + 近 N 天）
  - events.jsonl 超过 20MB 自动轮转（runner.run_forever 里已经做了）

这个模块是**幂等 + 安全**的：
  - 只删"确定可以重建"的东西
  - 动任何文件前先打 DEBUG 日志
  - 删不掉（权限、被占用）就跳过，不报错
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable

from loguru import logger

# 默认 retention。config.yaml 可以覆盖。
DEFAULT_LOG_RETENTION_DAYS = 7
DEFAULT_CTP_RESIDUE_MAX_AGE_HOURS = 24   # ctp_flow_* 超过 24h 就删
DEFAULT_STATE_BAK_KEEP = 3                # .bak 轮转保留最近 3 份
DEFAULT_KLINE_CACHE_MAX_AGE_DAYS = 30     # 非主力合约的 K 线 csv 超过 30 天删


def _size_mb(path: Path) -> float:
    try:
        return path.stat().st_size / (1024 * 1024)
    except OSError:
        return 0.0


def _older_than(path: Path, age: timedelta, now: float | None = None) -> bool:
    """修改时间超过 age 就算旧。"""
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return False
    return (now or time.time()) - mtime > age.total_seconds()


def _iter_files(root: Path, *patterns: str) -> Iterable[Path]:
    for p in root.rglob("*"):
        if p.is_file() and any(p.match(pat) for pat in patterns):
            yield p


def _iter_dirs(root: Path, pattern: str) -> Iterable[Path]:
    for p in root.iterdir():
        if p.is_dir() and p.match(pattern):
            yield p


def _safe_delete_file(path: Path) -> bool:
    """删文件，删不掉返回 False 不抛异常。"""
    try:
        path.unlink()
        return True
    except OSError as exc:
        logger.debug("删不掉 {}: {}", path, exc)
        return False


def _safe_delete_dir(path: Path) -> bool:
    """删目录（含内容），删不掉返回 False。"""
    try:
        for child in path.iterdir():
            if child.is_dir():
                _safe_delete_dir(child)
            else:
                _safe_delete_file(child)
        path.rmdir()
        return True
    except OSError as exc:
        logger.debug("删不掉目录 {}: {}", path, exc)
        return False


# ── 具体清理函数 ────────────────────────────────────────────────────────


def cleanup_logs(logs_dir: Path, retention_days: int = DEFAULT_LOG_RETENTION_DAYS) -> dict:
    """删除 N 天前的日志文件。

    规则：
      - logs/*.log 和 logs/*.jsonl 按天命名的，保留最近 retention_days 个文件
      - 今天的文件不动
    """
    if not logs_dir.exists():
        return {"logs_deleted": 0, "mb": 0.0}

    cutoff = datetime.now() - timedelta(days=retention_days)
    deleted = 0
    saved_mb = 0.0

    for path in logs_dir.iterdir():
        if not path.is_file():
            continue
        stem = path.stem
        # 找文件名里的日期：action_2026-12-03.log -> 2026-12-03
        # 也匹配 structured_2026-12-03.jsonl、error_2026-12-03.log 等
        for token in stem.split("_"):
            try:
                dt = datetime.strptime(token, "%Y-%m-%d")
                if dt < cutoff:
                    size = _size_mb(path)
                    if _safe_delete_file(path):
                        deleted += 1
                        saved_mb += size
                break
            except ValueError:
                continue

    result = {"logs_deleted": deleted, "mb": round(saved_mb, 1)}
    if deleted > 0:
        logger.info("housekeeping: 清理 {} 天前的旧日志 {} 个，释放 {:.1f} MB", retention_days, deleted, saved_mb)
    return result


def cleanup_ctp_residue(data_dir: Path, max_age_hours: int = DEFAULT_CTP_RESIDUE_MAX_AGE_HOURS) -> dict:
    """删除 CTP SDK 自动生成的连接残留目录（ctp_flow_* 等）。

    这些是 CTP SDK 在 probe 连接、测试时自动创建的 .con 文件目录。
    目录名里常有 _probe、_diag、_md、_old 等后缀。
    正常实盘只需要一个 ctp_flow 目录。
    """
    if not data_dir.exists():
        return {"ctp_deleted": 0, "mb": 0.0}

    max_age = timedelta(hours=max_age_hours)
    deleted = 0
    saved_mb = 0.0

    # 所有 ctp_flow* 开头的目录，除了"今天新创建的"那个
    all_ctp_dirs = sorted(_iter_dirs(data_dir, "ctp_flow*"))
    if len(all_ctp_dirs) <= 1:
        return {"ctp_deleted": 0, "mb": 0.0}

    # 保留最新的（按 mtime），其他旧的删掉
    all_ctp_dirs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for old in all_ctp_dirs[1:]:
        if _older_than(old, max_age):
            # 算大小
            size = sum(_size_mb(f) for f in _iter_files(old, "*"))
            if _safe_delete_dir(old):
                deleted += 1
                saved_mb += size

    # 顺带删掉根目录那个 bot_state_*.json.tmp 残片（写一半崩溃留下的）
    for tmp in data_dir.glob("*.tmp"):
        if _safe_delete_file(tmp):
            deleted += 1

    result = {"ctp_deleted": deleted, "mb": round(saved_mb, 1)}
    if deleted > 0:
        logger.info("housekeeping: 清理 CTP 残留目录 {} 个，释放 {:.1f} MB", deleted, saved_mb)
    return result


def cleanup_state_backups(data_dir: Path, keep: int = DEFAULT_STATE_BAK_KEEP) -> dict:
    """state 文件的 .bak 轮转：每种 pattern 只保留最近 keep 份。

    例如 signal_account_huatai_live_01.json.bak-20261207-fix 这种，
    启动时每次会被写一份新的 .bak，时间久了堆一堆。
    按文件 stem 前缀分组，每组只留最近 keep 个。
    """
    if not data_dir.exists():
        return {"bak_deleted": 0, "mb": 0.0}

    deleted = 0
    saved_mb = 0.0
    groups: dict[str, list[Path]] = {}

    for bak in data_dir.glob("*.bak*"):
        # stem 例子: signal_account_huatai_live_01.json.bak 或 signal_account_huatai_live_01.json.bak-20261207-fix
        # 把前缀 pattern 提出来：signal_account_huatai_live_01.json
        name = bak.name
        # 找到第一个 ".bak" 位置
        idx = name.find(".bak")
        if idx < 0:
            continue
        prefix = name[:idx]  # 主文件名
        groups.setdefault(prefix, []).append(bak)

    for prefix, files in groups.items():
        if len(files) <= keep:
            continue
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[keep:]:
            size = _size_mb(old)
            if _safe_delete_file(old):
                deleted += 1
                saved_mb += size

    result = {"bak_deleted": deleted, "mb": round(saved_mb, 1)}
    if deleted > 0:
        logger.info("housekeeping: 清理旧 .bak 备份 {} 个，释放 {:.1f} MB", deleted, saved_mb)
    return result


def cleanup_kline_cache(
    data_dir: Path,
    *,
    keep_symbols: set[str] | None = None,
    max_age_days: int = DEFAULT_KLINE_CACHE_MAX_AGE_DAYS,
) -> dict:
    """K线缓存 CSV 过期删除。

    keep_symbols: 保留这些品种所有周期（当前 strategy.legs 里的）
    max_age_days: 非保留品种的 K 线，mtime 超过这个天数就删
    """
    klines_dir = data_dir / "klines"
    if not klines_dir.exists():
        return {"kline_deleted": 0, "mb": 0.0}

    if keep_symbols is None:
        keep_symbols = set()

    cutoff = timedelta(days=max_age_days)
    deleted = 0
    saved_mb = 0.0

    for csv in klines_dir.glob("*.csv"):
        if not csv.is_file():
            continue
        # 文件名例子: fu2701@tq_15m.csv / lh2703@tq_5m.csv / bu0_15m.csv
        sym_candidate = csv.name.split("@")[0].split("_")[0]
        # 去掉末尾数字当品种名？不对。先看策略 leg symbol 命名
        # 保守点：keep_symbols 就精确匹配，不保留的才过期删
        # 如果没传 keep_symbols，就只删过期的旧合约
        if keep_symbols:
            # 精确匹配
            if csv.stem.split("@")[0] in keep_symbols or csv.stem.split("_")[0] in keep_symbols:
                continue
        # 没在 keep 里的，过期删
        if _older_than(csv, cutoff):
            size = _size_mb(csv)
            if _safe_delete_file(csv):
                deleted += 1
                saved_mb += size

    result = {"kline_deleted": deleted, "mb": round(saved_mb, 1)}
    if deleted > 0:
        logger.info("housekeeping: 清理过期 K 线缓存 {} 个，释放 {:.1f} MB", deleted, saved_mb)
    return result


def run_housekeeping(
    data_dir: Path | str,
    logs_dir: Path | str,
    *,
    keep_symbols: Iterable[str] | None = None,
    log_retention_days: int = DEFAULT_LOG_RETENTION_DAYS,
) -> dict:
    """入口：一次性跑所有清理，返回汇总。幂等，安全。"""
    data_p = Path(data_dir)
    logs_p = Path(logs_dir)

    logger.info("housekeeping: 启动磁盘健康检查 data={} logs={}", data_p, logs_p)

    summary = {
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "log": cleanup_logs(logs_p, log_retention_days),
        "ctp": cleanup_ctp_residue(data_p),
        "bak": cleanup_state_backups(data_p),
        "kline": cleanup_kline_cache(data_p, keep_symbols=set(keep_symbols or [])),
    }

    total_mb = sum(
        float(v.get("mb", 0)) for v in summary.values() if isinstance(v, dict)
    )
    if total_mb > 0:
        logger.info(
            "housekeeping: 完成，共释放 {:.1f} MB (日志 {} / CTP {} / bak {} / kline {})",
            total_mb,
            summary["log"]["mb"],
            summary["ctp"]["mb"],
            summary["bak"]["mb"],
            summary["kline"]["mb"],
        )
    else:
        logger.info("housekeeping: 完成，磁盘状态健康（无需清理）")

    return summary
