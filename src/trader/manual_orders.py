"""手工下单的价格解析与动作步骤。

不依赖 Qt 和柜台连接，交易台/K线图页共用同一套价格口径：
对手价买入用卖一、卖出用买一；最新价取最新价；手动模式按输入数字。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.domain import trading_account as ta
from src.trader.ctp_gateway import CtpSettings
from src.trader.ctp_logic import normalize_ctp_kind
from src.trader.ctp_orders import prepare_live_ctp_cfg, prepare_self_test_cfg
from src.utils.config_assemble import load_runtime_config


def _positive(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number <= 0:
        return None
    return number


def quote_price(row: dict[str, Any] | None, key: str) -> float | None:
    """从共享行情快照取指定价格：last / bid / ask / upper / lower。"""
    if not isinstance(row, dict) or not row:
        return None
    if key == "bid":
        levels = row.get("bids")
        if isinstance(levels, list) and levels and isinstance(levels[0], dict):
            return _positive(levels[0].get("price"))
        return _positive(row.get("bid") or row.get("bid_price"))
    if key == "ask":
        levels = row.get("asks")
        if isinstance(levels, list) and levels and isinstance(levels[0], dict):
            return _positive(levels[0].get("price"))
        return _positive(row.get("ask") or row.get("ask_price"))
    if key == "last":
        return _positive(row.get("last") or row.get("last_price"))
    return _positive(row.get(key))


def resolve_manual_price(
    mode: str,
    price_text: str,
    quote: dict[str, Any] | None,
    side: str,
    position_side: str | None,
    *,
    stale_seconds: float = 0.0,
    max_stale_seconds: float = 10.0,
) -> tuple[float | None, str]:
    """按价格方式和盘口快照算出报单价；返回 (价格, 说明/错误原因)。"""
    choice = str(mode or "").strip()
    if choice == "手动":
        text = str(price_text or "").strip().replace(",", "")
        price = _positive(text)
        if price is None:
            return None, "价格要填大于 0 的数字，或点盘口价格回填"
        return price, text

    if float(stale_seconds or 0.0) >= float(max_stale_seconds):
        return None, "行情已过期，请等新行情或改用手动价格"
    if not isinstance(quote, dict) or not quote:
        return None, "还没有报价，请先订阅共享行情，或改用手动价格"

    if choice == "最新价":
        key = "last"
    elif side == "buy_open" or (side == "close" and position_side == "short"):
        key = "ask"
    else:
        key = "bid"
    price = quote_price(quote, key)
    if price is None:
        name = {"last": "最新价", "ask": "卖一", "bid": "买一"}[key]
        return None, f"盘口没有{name}，请改用手动价格"
    return price, f"{price:g}"


def fresh_order_limit(trader: Any, root_dir: Any) -> int:
    """按当前磁盘配置重新读本机单笔手数上限；读不到或换账号就沿用登录时设置。"""
    fallback = int(getattr(getattr(trader, "settings", None), "max_order_volume", 0) or 0)
    try:
        cfg = load_runtime_config(apply_universe=False)
        settings = getattr(trader, "settings", None)
        if getattr(settings, "is_self_test", False):
            from src.account.session import resolve_session

            resolve_session(Path(root_dir or "."), cfg, account_id=ta.SELF_TEST_ACCOUNT_ID)
            cfg = prepare_self_test_cfg(cfg)
        else:
            kind = normalize_ctp_kind(getattr(settings, "account_kind", "sim"))
            cfg = prepare_live_ctp_cfg(cfg, kind)
        fresh = CtpSettings.from_cfg(cfg)
    except Exception:  # noqa: BLE001 - 读不到配置就沿用登录时的上限
        return fallback
    if fresh.account_id != getattr(settings, "account_id", ""):
        return fallback
    return int(fresh.max_order_volume)
