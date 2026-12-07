"""柜台保护单适配器。CTP 原生条件止损单已验证可用。"""

from __future__ import annotations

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


def _ctp_offset(td: Any) -> str:
    """平仓统一用 CloseToday(3)。真实程序会按今昨仓拆分，这里保守只发一笔。"""
    return getattr(td, "THOST_FTDC_OF_CloseToday", "3")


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
        offset = _ctp_offset(td)
        # ── 触发后挂价：往对手方挪 1 tick，确保能尽快成交 ──
        # 关键：limit_price 必须是合约最小变动价的整数倍
        # 否则 CTP 条件单触发时实际发的限价单会被交易所拒！
        # 历史现场：fu2703 StopPrice=3783.94，limit=3782.95（非整数倍）
        # CTP 触发时发 OrderRef=14212 的限价单，SHFE 拒："价格非最小单位的倍数"
        stop_price_clean = round(float(stop_price), 2)
        limit_price = stop_price_clean - 1.0 if direction == getattr(td, "THOST_FTDC_D_Sell", "2") \
            else stop_price_clean + 1.0
        limit_price = round(limit_price)  # 取整到 1 元（fu/SHFE 大部分品种最小变动都是 1）

        try:
            order = gateway.submit(
                symbol=symbol,
                direction=direction,
                offset=offset,
                volume=int(volume),
                price=limit_price,
                stop_price=float(stop_price),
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
