"""柜台保护单适配器。CTP 原生条件止损单已验证可用。"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Protocol

from loguru import logger


class ProtectiveOrderAdapter(Protocol):
    """柜台侧止损单。side 只取 "long" / "short"。"""

    def supported(self) -> bool: ...

    def place_stop(self, symbol: str, side: str, volume: int, stop_price: float) -> bool: ...

    def cancel_stop(self, symbol: str, side: str | None = None) -> bool: ...


# ── CTP 方向/开平常量（避免在这里硬编码字符串） ──
def _ctp_direction(td: Any, side: str) -> str:
    """side="long"→Sell(卖平), side="short"→Buy(买平)。"""
    if side == "long":
        return getattr(td, "THOST_FTDC_D_Sell", "2")
    return getattr(td, "THOST_FTDC_D_Buy", "1")


def _ctp_offset(td: Any, trader: Any = None, symbol: str = "") -> str:
    """
    保护单开平标志：有今昨仓信息时拆分；否则用 Close，避免写死平今导致昨仓被拒。

    上期所等对平今/平昨分开收费时，Close 通常由柜台按持仓自动拆；
    能查到今仓/昨仓手数时优先发对应的 CloseToday / CloseYesterday。
    """
    close = getattr(td, "THOST_FTDC_OF_Close", "1")
    close_today = getattr(td, "THOST_FTDC_OF_CloseToday", "3")
    close_yd = getattr(td, "THOST_FTDC_OF_CloseYesterday", "4")
    if trader is None or not symbol:
        return close
    try:
        pos = None
        getter = getattr(trader, "position_for", None) or getattr(trader, "get_position", None)
        if callable(getter):
            pos = getter(symbol)
        if pos is None:
            positions = getattr(trader, "positions", None)
            if isinstance(positions, dict):
                pos = positions.get(symbol) or positions.get(str(symbol).lower())
        if pos is None:
            return close
        yd = int(getattr(pos, "yd_volume", None) or getattr(pos, "yesterday", 0) or 0)
        td_vol = int(getattr(pos, "td_volume", None) or getattr(pos, "today", 0) or 0)
        if yd > 0 and td_vol <= 0:
            return close_yd
        if td_vol > 0 and yd <= 0:
            return close_today
    except Exception:  # noqa: BLE001 — 查仓失败时退回 Close，不因保护单拦开仓
        logger.debug("保护单查今昨仓失败，改用 Close", exc_info=True)
    return close


def _round_to_tick(price: float, tick: float) -> float:
    """把价格收到合约最小变动价位的整数倍（四舍五入）。"""
    step = float(tick or 0)
    if step <= 0:
        return float(price)
    quant = Decimal(str(step))
    raw = Decimal(str(price))
    return float((raw / quant).to_integral_value(rounding=ROUND_HALF_UP) * quant)


def _clamp_to_price_limit(gateway: Any, symbol: str, price: float) -> float:
    """把价格夹在当日涨跌停之间。

    从 gateway.md.latest_for 或 gateway._instrument 读涨跌停（与 order_pricing 同源）。
    读不到时不做限制（保持现状），但记 debug 日志。
    """
    upper = lower = 0.0
    # 来源 1：行情缓存（md.latest_for）
    md = getattr(gateway, "md", None)
    if md is not None:
        latest_for = getattr(md, "latest_for", None)
        if callable(latest_for):
            try:
                row = latest_for(symbol)
                if isinstance(row, dict):
                    upper = float(row.get("upper") or 0)
                    lower = float(row.get("lower") or 0)
            except Exception:  # noqa: BLE001
                pass
    # 来源 2：柜台合约资料缓存（_instrument）
    if upper <= 0 or lower <= 0:
        band = getattr(gateway, "_instrument", None)
        if isinstance(band, dict):
            upper = upper or float(band.get("upper") or band.get("UpperLimitPrice") or 0)
            lower = lower or float(band.get("lower") or band.get("LowerLimitPrice") or 0)
    if upper > 0 and price > upper:
        logger.warning("条件止损限价 {} 超过涨停 {}，夹到涨停", price, upper)
        return upper
    if lower > 0 and price < lower:
        logger.warning("条件止损限价 {} 低于跌停 {}，夹到跌停", price, lower)
        return lower
    return price


def _symbol_price_tick(trader: Any, symbol: str) -> float:
    """优先用交易员记住的合约最小变动。

    障碍 4 修复：
    - `_instruction_tick` 返回 0 表示「让柜台自己校验」（ctp_trader 的语义），
      此时直接返回 0，让 _round_to_tick 跳过，不再 fallback 到 1.0。
    - 只有当 `_instruction_tick` 不存在或抛异常时，才 fallback 到 gateway.settings.price_tick。
    - 最后 fallback 1.0 时记 warning（可能是合约表没配，价格可能不合法）。
    """
    try:
        fn = getattr(trader, "_instruction_tick", None)
        if callable(fn):
            tick = float(fn(symbol) or 0)
            # 0 表示「让柜台自己校验」，直接返回，不再 fallback
            if tick >= 0:
                return tick
    except Exception:  # noqa: BLE001
        pass
    try:
        gateway = getattr(trader, "gateway", None)
        settings = getattr(gateway, "settings", None)
        tick = float(getattr(settings, "price_tick", 0) or 0)
        if tick > 0:
            return tick
    except Exception:  # noqa: BLE001
        pass
    logger.warning("合约 {} 查不到最小变动价位，退回 1.0（可能不合法）", symbol)
    return 1.0


class CtpNativeStopAdapter:
    """CTP 原生条件止损单。已验证华泰仿真柜台支持。

    2026-12-07 验证：
      合约 m2701 @ DCE 下，stop_price=3280 的条件止损单被柜台成功受理
      （OnRtnOrder status=b→c，条件单已报入柜台）。
      之前保护性.py里 supported=False 是因为测试脚本把 DCE 合约写成 M2701 大写，
      柜台回「找不到合约」。合约小写化后条件单正常工作。
    """

    def __init__(self, trader: Any = None) -> None:
        self.trader = trader
        # (symbol, side) → 条件单 order_ref。side="long"/"short"，
        # 同一品种允许多空各挂一张（双向保护性测试场景）。
        self._stop_refs: dict[tuple[str, str], str] = {}

    # ── 核心接口 ──

    def supported(self) -> bool:
        """CTP 原生条件止损单可用，前提是 trader 已注入且 gateway 存在。"""
        if self.trader is None:
            return False
        gateway = getattr(self.trader, "gateway", None)
        if gateway is None:
            return False
        # 必须已登录柜台，session 要 ready
        session = getattr(gateway, "session", None)
        if session is None or not getattr(session, "ready", False):
            return False
        return True

    def place_stop(self, symbol: str, side: str, volume: int, stop_price: float) -> bool:
        """在柜台挂一张条件止损单。

        side="long"  → LastPrice ≤ stop_price → 触发卖平
        side="short" → LastPrice ≥ stop_price → 触发买平
        触发后按对手价（stop_price - 一个 tick）挂限价，确保能尽快成交。
        """
        if not self.supported():
            logger.warning("CTP 条件止损单不可用（gateway 未就绪）")
            return False

        gateway = self.trader.gateway
        td = getattr(gateway.client, "tdapi", None)
        if td is None:
            logger.warning("gateway 里没有 tdapi，无法构造条件止损单")
            return False

        direction = _ctp_direction(td, side)
        offset = _ctp_offset(td, self.trader, symbol)
        # 部分成交后再完全成交会挂第二次：先撤掉同方向旧单，再按最新手数重挂。
        old_ref = self._stop_refs.pop((symbol, side), "")
        if old_ref:
            ok_cancel, msg = gateway.cancel(old_ref)
            if not ok_cancel:
                logger.warning(
                    "重挂条件止损前撤旧单失败 symbol={} side={} ref={}：{}",
                    symbol, side, old_ref, msg,
                )
        # ── 触发后挂价：往对手方挪 N 个最小变动，确保能尽快成交 ──
        # 关键：limit_price 必须是合约最小变动价的整数倍
        # 否则 CTP 条件单触发时实际发的限价单会被交易所拒！
        # 历史现场：fu2703 StopPrice=3783.94，limit=3782.95（非整数倍）
        # CTP 触发时发 OrderRef=14212 的限价单，SHFE 拒："价格非最小单位的倍数"
        #
        # 障碍 2 修复：只让 1 跳在快速行情里成交不了——条件单触发时价格可能
        # 已经跳过 stop_price ± 1 tick，限价单挂在那里不成交。
        # 止损是保命单，默认让 3 跳（比 order_pricing 的 2 跳更激进）。
        # 可用 cfg["protective_stop_extra_ticks"] 调整。
        tick = _symbol_price_tick(self.trader, symbol)
        stop_price_clean = _round_to_tick(float(stop_price), tick)
        cfg = getattr(self.trader, "cfg", None) or {}
        try:
            extra_ticks = max(1, int(cfg.get("protective_stop_extra_ticks", 3)))
        except (TypeError, ValueError):
            extra_ticks = 3
        if direction == getattr(td, "THOST_FTDC_D_Sell", "2"):
            limit_price = stop_price_clean - tick * extra_ticks
        else:
            limit_price = stop_price_clean + tick * extra_ticks
        limit_price = _round_to_tick(limit_price, tick)
        # 障碍 3 修复：把限价夹在当日涨跌停之间，避免 CTP 拒单。
        # 从 gateway.md.latest_for 或 gateway._instrument 读涨跌停（与 order_pricing 同源）。
        limit_price = _clamp_to_price_limit(gateway, symbol, limit_price)

        try:
            order = gateway.submit(
                symbol=symbol,
                direction=direction,
                offset=offset,
                volume=int(volume),
                price=limit_price,
                stop_price=float(stop_price_clean),
                trace_id=f"STP_{symbol}_{side}",
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("CTP 条件止损单发送失败 {}: {}", symbol, exc)
            return False

        if getattr(order, "order_ref", ""):
            self._stop_refs[(symbol, side)] = order.order_ref
            logger.info(
                "📌 CTP 条件止损单已提交 symbol={} side={} stop={} limit={} ref={} status={}",
                symbol, side, stop_price, limit_price, order.order_ref, order.status,
            )
        return getattr(order, "status", "") != "rejected"

    def cancel_stop(self, symbol: str, side: str | None = None) -> bool:
        """撤掉 symbol 对应的条件止损单。

        side=None 时撤掉该品种所有方向的条件单（平仓时调用，多空都清）；
        side="long"/"short" 时只撤指定方向。
        """
        gateway = getattr(self.trader, "gateway", None)
        if gateway is None:
            return False

        if side is None:
            # 撤出所有 key 里 symbol 匹配的
            targets = [k for k in list(self._stop_refs.keys()) if k[0] == symbol]
            if not targets:
                logger.debug("symbol={} 没有记录的条件止损单，跳过撤单", symbol)
                return True
            all_ok = True
            for key in targets:
                ref = self._stop_refs.pop(key, "")
                if not ref:
                    continue
                ok, msg = gateway.cancel(ref)
                if ok:
                    logger.info(
                        "已发送撤掉 CTP 条件止损单 {} {} ref={}", key[0], key[1], ref,
                    )
                else:
                    all_ok = False
                    logger.warning(
                        "撤 CTP 条件止损单 {} {} 失败: {}", key[0], key[1], msg,
                    )
            return all_ok

        ref = self._stop_refs.pop((symbol, side), "")
        if not ref:
            logger.debug("symbol={} side={} 没有记录的条件止损单，跳过撤单", symbol, side)
            return True
        ok, msg = gateway.cancel(ref)
        if ok:
            logger.info("已发送撤掉 CTP 条件止损单 {} {} ref={}", symbol, side, ref)
        else:
            logger.warning("撤 CTP 条件止损单 {} {} 失败: {}", symbol, side, msg)
        return ok


def create_protective_adapter(trader: Any) -> ProtectiveOrderAdapter:
    """按当前通道挑保护单实现。"""
    return CtpNativeStopAdapter(trader)


def overnight_unprotected_notice(*, live: bool, dry_run: bool = False) -> str:
    """
    进真实资金时提醒：仓上的 CTP 条件单是柜台侧的，但依然不能完全替代本地守护。

    条件单已经报进柜台，程序被杀/电脑断网时柜台仍会按止损价触发——
    这比之前「暂不可用」的状态安全得多。但如果华泰柜台自己挂了、
    或者交易所直接熔断，条件单也发不出去。

    所以这条提醒保留，但语气从「必须」改成「建议」。
    """
    if not live:
        return ""
    core = (
        "CTP 原生条件止损单已报进华泰柜台，程序被杀或断网时柜台仍会按止损价自动平仓。"
        "但柜台自己故障或交易所直接熔断时条件单也发不出去，不建议无人值守过夜。"
    )
    dry_bit = "现在模拟还开着，策略不会发单；关掉模拟后条件止损单会随开仓自动挂入柜台。" if dry_run else ""
    return core + (" " + dry_bit if dry_bit else "")
