"""柜台保护单适配器。CTP 原生条件止损单已验证可用。"""

from __future__ import annotations

import json
import time
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Protocol

from loguru import logger

# 柜台回这几句，说明这张单已经不在了（成交、已撤、或本地报单表里没有它），
# 都没法再撤，也不该继续占着「遗留单」反复重试、反复报红字。
# 「没有这一笔报单」是 gateway.cancel() 在本地报单表找不到 ref 时的原话：
# 重启后条件单不在委托表里，手动平仓后柜台也会把它撤掉，属于已经结束。
_GONE_HINTS = ("已全成交", "已撤销", "不存在", "找不到", "没有这一笔报单", "已经结束")


class ProtectiveOrderAdapter(Protocol):
    """柜台侧止损单。side 只取 "long" / "short"。"""

    def supported(self) -> bool: ...

    def place_stop(self, symbol: str, side: str, volume: int, stop_price: float) -> bool: ...

    def cancel_stop(self, symbol: str, side: str | None = None) -> bool: ...

    def release_stop(
        self, symbol: str, side: str | None = None, volume: int | None = None
    ) -> int: ...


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
        # ref → {symbol, side, volume, stop_price, limit_price, seq}
        # 一张开仓单对应一张条件止损单：加仓时各自挂各自的，互不覆盖。
        self._stops: dict[str, dict[str, Any]] = {}
        self._seq = 0
        # 跟随移动止损同步用的节流：上次重挂时间、当日重挂次数。
        self._sync_at: dict[str, float] = {}
        self._sync_count: dict[str, tuple[str, int]] = {}
        # 上一次进程留下、还没撤掉的条件单。柜台委托查询不返回条件单，
        # 只能靠这份落盘记录在重启后把它们撤掉，否则会一直占着可平仓位。
        self._orphans: list[dict[str, Any]] = self._load_state()

    # ── 条件单记录落盘 ──────────────────────────────

    def _state_path(self) -> Path | None:
        """条件单记录文件。没有 project_root（单测）时不做落盘。"""
        try:
            root = str(getattr(getattr(self.trader, "gateway", None), "settings", None).project_root or "")
        except Exception:  # noqa: BLE001
            root = ""
        if not root:
            return None
        return Path(root) / "data" / "protective_stops.json"

    def _load_state(self) -> list[dict[str, Any]]:
        path = self._state_path()
        if path is None or not path.exists():
            return []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            logger.warning("条件止损记录读失败，按空处理: {}", path)
            return []
        rows = raw.get("pending") if isinstance(raw, dict) else raw
        if not isinstance(rows, list):
            return []
        return [row for row in rows if isinstance(row, dict) and row.get("ref")]

    def _persist(self) -> None:
        """把「还挂着的条件单」写盘，进程被杀后还能撤得掉。"""
        path = self._state_path()
        if path is None:
            return
        rows = [{"ref": ref, **row} for ref, row in self._stops.items()] + self._orphans
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            # 先写临时文件再替换：进程正好在写盘时被杀，也不会留下半个 JSON
            # 导致重启后把遗留条件单当成「没有」。
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(
                json.dumps({"pending": rows}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            tmp.replace(path)
        except Exception as exc:  # noqa: BLE001
            logger.warning("条件止损记录写盘失败: {}", exc)

    def cancel_orphans(self) -> list[tuple[str, bool, str]]:
        """重启后撤掉上一次进程留下的条件单，返回 [(ref, 成功, 说明)]。

        柜台委托查询不返回条件单，所以只能按落盘记录的 ref 逐张撤。
        柜台回「已全成交 / 已撤销 / 没有这一笔报单」都视为已经结束，不算失败：
        手动平仓后柜台会撤掉对应条件单，重启后本地报单表里也可能根本没有它。
        """
        gateway = getattr(self.trader, "gateway", None)
        if gateway is None or not getattr(getattr(gateway, "session", None), "ready", False):
            return []
        results: list[tuple[str, bool, str]] = []
        remaining: list[dict[str, Any]] = []
        failed_symbols: set[str] = set()
        for row in list(self._orphans):
            ref = str(row.get("ref") or "").strip()
            if not ref:
                continue
            try:
                ok, message = gateway.cancel(ref)
            except Exception as exc:  # noqa: BLE001
                ok, message = False, str(exc)
            text = str(message or "")
            gone = any(hint in text for hint in _GONE_HINTS)
            done = ok or gone
            results.append((ref, done, text))
            if ok:
                logger.info("🧹 重启清理遗留 CTP 条件止损 ref={} {}：{}", ref, row.get("symbol"), text)
            elif gone:
                # 柜台查不到不等于撤单成功，但它已经不占仓位，记录可以放下了。
                logger.info(
                    "🧹 遗留 CTP 条件止损 ref={} {} 柜台已查不到（{}），按已结束处理，不再重试",
                    ref, row.get("symbol"), text,
                )
            else:
                remaining.append(row)
                failed_symbols.add(str(row.get("symbol") or ""))
                logger.warning(
                    "遗留 CTP 条件止损撤不掉 ref={} {}：{}。请到券商客户端手动撤，"
                    "它可能占着可平仓位。",
                    ref, row.get("symbol"), text,
                )
        self._orphans = remaining
        self._failed_orphan_symbols = failed_symbols
        self._persist()
        return results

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
        # 一张开仓单对应一张条件单：加仓时直接再挂一张，各自覆盖各自的手数，
        # 不撤旧单，这样动态加减仓时不会出现「撤旧失败就裸奔」的窗口。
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
            self._seq += 1
            self._stops[order.order_ref] = {
                "symbol": symbol,
                "side": side,
                "volume": int(volume),
                "stop_price": float(stop_price_clean),
                "limit_price": float(limit_price),
                "seq": self._seq,
            }
            self._persist()
            logger.info(
                "📌 CTP 条件止损单已提交 symbol={} side={} vol={} stop={} limit={} ref={} status={}",
                symbol, side, volume, stop_price, limit_price, order.order_ref, order.status,
            )
        return getattr(order, "status", "") != "rejected"

    def has_stop(self, symbol: str, side: str | None = None) -> bool:
        """该合约（可指定方向）是否已经挂着一张本进程下的条件止损。"""
        return any(
            row.get("symbol") == symbol and (side is None or row.get("side") == side)
            for row in self._stops.values()
        )

    def protected_volume(self, symbol: str, side: str | None = None) -> int:
        """该合约已经有多少手被条件止损覆盖。"""
        return sum(
            int(row.get("volume") or 0)
            for row in self._stops.values()
            if row.get("symbol") == symbol and (side is None or row.get("side") == side)
        )

    def stop_prices(self, symbol: str, side: str | None = None) -> list[float]:
        """本进程挂着的条件止损触发价，用于判断要不要跟随移动止损同步。"""
        return [
            float(row.get("stop_price") or 0)
            for row in self._stops.values()
            if row.get("symbol") == symbol and (side is None or row.get("side") == side)
        ]

    def sync_stop(
        self,
        symbol: str,
        side: str,
        volume: int,
        stop_price: float,
        *,
        min_ticks: float = 5.0,
        min_interval: float = 60.0,
        daily_cap: int = 20,
    ) -> bool:
        """移动止损改善到阈值后，撤旧挂新，让柜台条件单跟上本地止损。

        只在「保护方向」上收：long 往高挂、short 往低挂，且改善必须达到
        min_ticks 跳才动，避免每个扫描周期都撤挂一次把撤单次数打爆。
        """
        if not self.supported():
            return False
        prices = [price for price in self.stop_prices(symbol, side) if price > 0]
        if not prices:
            return False
        tick = _symbol_price_tick(self.trader, symbol)
        if tick <= 0:
            # 合约最小变动未知，算不出「几跳」，保守不动。
            return False
        desired = _round_to_tick(float(stop_price), tick)
        if desired <= 0:
            return False
        step = max(1.0, float(min_ticks)) * tick
        if side == "long":
            improvement = desired - max(prices)
        else:
            improvement = min(prices) - desired
        if improvement + 1e-9 < step:
            return False
        now = time.monotonic()
        last = float(self._sync_at.get(symbol, 0.0))
        if last > 0 and now - last < float(min_interval):
            return False
        day = time.strftime("%Y%m%d")
        rec_day, count = self._sync_count.get(symbol, (day, 0))
        if rec_day != day:
            count = 0
        if count >= int(daily_cap):
            logger.warning(
                "条件止损跟随移动止损已达当日上限 symbol={} cap={}", symbol, daily_cap
            )
            return False
        if not self.cancel_stop(symbol, side):
            return False
        self._sync_at[symbol] = now
        self._sync_count[symbol] = (day, count + 1)
        ok = self.place_stop(
            symbol=symbol, side=side, volume=int(volume), stop_price=float(stop_price)
        )
        if ok:
            logger.info(
                "🔁 条件止损跟随移动止损重挂 symbol={} side={} vol={} {} → {}",
                symbol, side, volume, prices, desired,
            )
        else:
            logger.error(
                "条件止损跟随重挂失败 symbol={} side={}，该仓位暂由本地止损保护",
                symbol, side,
            )
        return ok

    def release_stop(
        self, symbol: str, side: str | None = None, volume: int | None = None
    ) -> int:
        """柜台那张条件单已经不在了（自己触发成交或被外部撤掉）时，只删本地记录。

        和 cancel_stop 的区别：不发撤单请求。条件单成交后柜台给它换了一个
        新的 order_ref（现场 5 → 1422975），本地记录里的 ref 对不上任何委托，
        再拿它去撤只会被柜台拒绝，记录也就永远删不掉，
        于是 protected_volume 会一直把这部分算成「已保护」，同步也跟着失真。
        返回删掉的记录条数。
        """
        targets = [
            (ref, row)
            for ref, row in list(self._stops.items())
            if row.get("symbol") == symbol and (side is None or row.get("side") == side)
        ]
        if not targets:
            return 0
        targets.sort(key=lambda item: int(item[1].get("seq") or 0))
        if volume is not None:
            picked: list[tuple[str, dict[str, Any]]] = []
            acc = 0
            for item in targets:
                if acc >= int(volume):
                    break
                picked.append(item)
                acc += int(item[1].get("volume") or 0)
            targets = picked
        for ref, row in targets:
            self._stops.pop(ref, None)
            logger.info(
                "条件止损记录已了结（柜台侧已成交或已撤）{} {} ref={} stop={} vol={}",
                symbol, row.get("side"), ref, row.get("stop_price"), row.get("volume"),
            )
        if targets:
            self._persist()
        return len(targets)

    def cancel_stop(
        self, symbol: str, side: str | None = None, volume: int | None = None
    ) -> bool:
        """撤掉 symbol 对应的条件止损单。

        side=None 撤所有方向；volume=None 撤全部，给数字则按挂单先后（先进先出）
        只撤够这个手数，用于部分减仓后保留剩余仓位的保护。
        """
        gateway = getattr(self.trader, "gateway", None)
        if gateway is None:
            return False

        def _cancel_one(ref: str, row: dict[str, Any]) -> bool:
            """撤成功才把记录删掉。撤回失败还留在记录里，下一轮能再撤。"""
            ok, msg = gateway.cancel(ref)
            # 柜台说「已全成交或已撤销」也算结束，记录可以删。
            if ok or any(hint in str(msg or "") for hint in ("已全成交", "已撤销")):
                self._stops.pop(ref, None)
                self._persist()
                logger.info(
                    "已发送撤掉 CTP 条件止损单 {} {} ref={} vol={}",
                    row.get("symbol"), row.get("side"), ref, row.get("volume"),
                )
                return True
            logger.warning("撤 CTP 条件止损单 {} {} 失败: {}", row.get("symbol"), row.get("side"), msg)
            return False

        targets = [
            (ref, row)
            for ref, row in list(self._stops.items())
            if row.get("symbol") == symbol and (side is None or row.get("side") == side)
        ]
        if not targets:
            logger.debug("symbol={} 没有记录的条件止损单，跳过撤单", symbol)
            return True
        targets.sort(key=lambda item: int(item[1].get("seq") or 0))
        if volume is not None:
            picked: list[tuple[str, dict[str, Any]]] = []
            acc = 0
            for item in targets:
                if acc >= int(volume):
                    break
                picked.append(item)
                acc += int(item[1].get("volume") or 0)
            targets = picked
        all_ok = True
        for ref, row in targets:
            if not _cancel_one(ref, row):
                all_ok = False
        return all_ok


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
