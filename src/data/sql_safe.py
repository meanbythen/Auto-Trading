"""SQL 标识符白名单。

项目里有几处动态拼表名/列名的 SQL（bandit B608 扫出来的 Medium 误报），
实际都是固定 schema + 参数 ? 占位符。加一层白名单校验，
确保不会有人把外部字符串直接塞进表名/列名位置。

账本行为不变——合法标识符直接放行；不合法的抛 ValueError。
"""

from __future__ import annotations

import re


# ---- 固定表名（全部来自 src/account/schema.sql） ----
_ALLOWED_TABLES: set[str] = {
    # 账号注册
    "accounts", "broker_profiles",
    # 账本
    "books", "orders", "fills", "cashflows", "positions", "equity_snapshots",
    # 风控
    "risk_state", "risk_decisions",
    # 发件箱
    "event_outbox",
    # 数据目录
    "instrument_snapshots", "instruments", "data_catalog",
    # 研究运行清单
    "research_runs",
    # 信号事实 / 审计流水
    "signals", "audit_log",
    # K 线存储（data/bar_store.py）
    "bars", "raw_bars",
}

# ---- 模式匹配表名 ----
# tick 数据：按合约动态建表，前缀固定是 tick_，后面是合约代码（如 tick_fu2703）
_TICK_TABLE_PATTERN = re.compile(r"^tick_[a-zA-Z0-9_]{4,32}$")
# vnpy 默认的 tick 表名（旧版本兼容性）
_VNPY_TICK_TABLES = {"dbtickdata"}


def validate_table_name(name: str) -> str:
    """校验表名在白名单里。合法就原样返回，不合法抛 ValueError。"""
    raw = str(name or "").strip()
    if not raw:
        raise ValueError("SQL 表名不能为空")
    if raw in _ALLOWED_TABLES or raw in _VNPY_TICK_TABLES:
        return raw
    if _TICK_TABLE_PATTERN.match(raw):
        return raw
    raise ValueError(
        f"SQL 表名不在白名单: {raw!r}（允许固定表 {sorted(_ALLOWED_TABLES)} 或 tick_*）"
    )


# ---- 允许的列名（全部来自 src/account/schema.sql + tick 动态列） ----
_ALLOWED_COLUMNS: set[str] = {
    # --- 账号注册 ---
    "profile_id", "label", "broker", "environment", "broker_id",
    "td_fronts", "md_fronts", "app_id", "flow_dir",
    "password_env", "auth_code_env", "password_ref", "auth_code_ref",
    "query_interval_sec", "login_timeout_sec", "order_wait_sec", "cancel_wait_sec",
    "order_count_warn", "cancel_count_warn", "close_split_products", "price_tick",
    "max_order_volume", "auto_cancel_on_timeout",
    "account_id", "display_name", "channel", "status",
    "investor_id", "book_id", "risk_policy_id", "captcha_mode", "skip_auto_login",
    "notes",
    # --- 账本 books ---
    "started_at", "period_started_at", "initial_capital", "funding",
    # --- 账本 orders ---
    "order_id", "stage", "allowed",
    # --- 账本 fills ---
    "fill_id", "time", "offset", "direction", "multiplier", "commission", "reason",
    "side", "price",
    # --- 账本 cashflows ---
    "seq", "kind", "note", "amount",
    # --- 账本 positions ---
    "opened_at", "entry_price", "stop_price",
    # --- 账本 equity_snapshots ---
    "source", "equity",
    # --- 风控 risk_state / risk_decisions ---
    "trading_day", "decision_id", "gate", "code", "trace_id",
    "state_json", "intent_json",
    # --- 发件箱 event_outbox ---
    "event_id", "type", "payload_json", "attempts", "last_error",
    # --- 数据目录 instrument_snapshots ---
    "snapshot_id", "source_path", "source_sha256", "row_count",
    # --- 合约目录 instruments ---
    "name", "multiplier", "margin_rate_pct", "margin",
    "commission", "commission_close", "commission_close_today",
    "trading_sessions", "flatten_times", "enabled",
    "product",
    # --- 数据目录 data_catalog ---
    "catalog_id", "digest", "rows", "ts_from", "ts_to",
    # --- 研究运行清单 research_runs ---
    "run_id", "duration_ms", "strategy_id", "strategy_version",
    "params_sha256", "data_sha256", "symbols_json", "commit_hash", "message",
    "finished_at",
    # --- 信号事实 signals ---
    "signal_id", "bar_time", "action", "score",
    # --- 审计流水 audit_log ---
    "audit_id", "event",
    # --- K 线 bars / raw_bars ---
    "open", "high", "low", "close", "volume", "oi", "ts", "period", "symbol",
    "bar_id",
    # --- tick 动态列（vnpy schema） ---
    "datetime", "last_price", "prev_close", "bid_price1", "ask_price1",
    "bid_volume1", "ask_volume1",
    "upper_limit", "lower_limit", "open_price", "high_price", "low_price", "close_price",
    "exchange_id", "symbol_id", "gateway",
    # --- 通用 ---
    "id", "created_at", "updated_at", "exchange",
}


def validate_column_name(name: str) -> str:
    """校验列名在白名单里。合法就原样返回，不合法抛 ValueError。"""
    raw = str(name or "").strip()
    if not raw:
        raise ValueError("SQL 列名不能为空")
    if raw in _ALLOWED_COLUMNS:
        return raw
    raise ValueError(f"SQL 列名不在白名单: {raw!r}")
