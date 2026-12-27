"""
资金管理 / 仓位计算

功能：按统一优先级算出「这一笔最多开几手」，避免几条规则各算各的、互相打架。

开仓手数最终取下面几项的最小值（算出来少于最小手数就不开）：

1) 意图手数（想开多少）
   - 凯利开关打开：按该腿最近净平仓算动态目标，样本不足或负期望都回退固定风险
   - risk_pct：floor(权益 × 每笔风险% ÷ 每手完整风险)
   - 每手完整风险 = 止损距离×乘数 + 开平手续费 + 开平各一次预计滑点
   - 固定风险%永远是硬上限，凯利不能把它调大
   - fixed：固定手数只作为策略上限，仍先按风险%算仓再取较小值，不能绕过止损

2) 仓位上限（保证金占用，公共设置）
   - 填了保证金比例：每手占用 = 开仓价 × 每手数量 × 比例%
     价格高了同一手要交的钱也变多
   - 有占用数时：floor( (权益 × 仓位上限% − 已占用) ÷ 这一手占用 )
   - 多品种同时挂机时，先按组合分配给每条腿留额度（每腿至少 1 手，剩余尽量用满）；
     单品种模式不分，仍是先到先得。分配结果只作为这条腿的上限，不绕过下面这些检查。
   - 没填保证金比例：直接拒绝开仓，提示去品种与合约表补比例。
     表里不再保留「每手保证金」固定金额，避免长期不更新导致占用失真。
   - 研究/交叉测试显式设 ignore_margin_cap 时本层不限制（不需要保证金数据）
   - 例：燃油 4000 点、每手 10 吨、比例 23% → 每手 9200 元

3) 单笔上限（柜台渠道）
   - 由调用方传入当前交易对象的 max_order_volume；回测不传，历史结果不变
   - 委托超过这个数会在发单前被本机拦住，所以算仓时直接压到上限

4) 波动预算（risk.vol_margin_budget，默认关）
   - 关掉时这一层不存在，手数与上面三项取小完全一样
   - 打开且只有一个品种：占比是 1，手数不变
   - 打开且两个以上品种：按逆波动分同一笔保证金预算，再和上面几项取更小
   - 波动算不出来：这一次预算作废，保持原来的手数，不当成全仓
   - 不替换组合回测里已经有的共享保证金池

开仓前另外还要过（不算进手数，只决定能不能下单）：
   - 日最大亏损熔断（只拦开新仓，不自动平仓）
   - 两笔开仓最小间隔、每天最多开仓次数

说明：已不再使用「最大持仓手数」；总仓位靠仓位上限%和日最大亏损管。
长线加减仓另用策略自己的「单元手数×加仓次数」封顶。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from loguru import logger

from src.domain.contracts import DEFAULT_CONTRACTS as DEFAULT_CONTRACTS
from src.domain.contracts import DEFAULT_MULTIPLIER, build_contracts

if TYPE_CHECKING:
    from src.risk.sizing_policy import SizingPolicy

# 仓位上限默认 80%：权益里最多拿出这么多交保证金，其余留作缓冲。
DEFAULT_MARGIN_USAGE_PCT = 80.0


def disable_margin_cap(cfg: dict[str, Any]) -> None:
    """
    这一次运行不做保证金上限判断（交叉测试 / 研究用）。

    只改内存里的 cfg，不写磁盘、不伪造金额：缺保证金数据的品种也能按固定手数跑。
    实盘和普通回测不要调用这里。
    """
    risk = cfg.setdefault("risk", {})
    risk["ignore_margin_cap"] = True


@dataclass
class SizeResult:
    """仓位计算结果。"""

    volume: int
    reason: str
    risk_cash: float = 0.0  # 本笔允许亏损（元）
    risk_per_lot: float = 0.0  # 每手若打止损亏多少（元）
    stop_distance: float = 0.0  # 止损距离（价格点）
    intent_lots: int = 0  # 意图手数（风险或固定）
    margin_lots: int | None = None  # 仓位上限允许的手数；None=本层未启用


class PositionSizer:
    """根据配置与止损距离计算开仓手数。"""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self._cfg = cfg
        # 经 SizingPolicy 统一合并全局 + 腿覆盖，避免各处手拆 risk 字典
        from src.risk.sizing_policy import SizingPolicy

        policy = SizingPolicy.from_cfg(cfg)
        self.mode = str(policy.sizing_mode or "risk_pct").lower()
        self.fixed_volume = int(policy.fixed_volume)
        self.capital = float(policy.capital)
        # 柜台「可用资金」。常驻 CTP 对账后写入；没写时仓位上限仍只看权益。
        # 有数时：保证金预算再和可用资金取较小值，避免按本地估的占用重复扣一遍。
        self.cash_available: float | None = None
        self.risk_pct = float(policy.risk_per_trade_pct)
        # 单笔止损金额占权益的硬上限%（含开平费与滑点）。0=不限。
        # 和 risk_pct 的区别：risk_pct 是算手数的预算，会缩手数；
        # 这一项只拦不缩，超过就把整笔拒掉。
        self.max_trade_risk_pct = float(getattr(policy, "max_trade_risk_pct", 0.0) or 0.0)
        self.min_volume = int(policy.min_volume)
        # 保证金上限是否跳过。只有交叉测试/研究显式打开；实盘默认必须按表算。
        self.ignore_margin_cap = bool(policy.ignore_margin_cap)
        # 仓位上限%：权益里最多拿出这么多交保证金。≤0 表示本层关闭（按全部权益估）。
        self.margin_usage_pct = float(policy.margin_usage_pct)

        self.contracts = build_contracts(cfg)
        # 波动预算默认关。关的时候 calc_open 不读波动，原因文字和手数都与原来一致。
        from src.risk.margin_budget import budget_cap, budget_enabled, window_bars

        self.vol_margin_budget = budget_enabled(cfg)
        self.vol_margin_cap = budget_cap(cfg)
        self.vol_margin_window = window_bars(cfg)
        # 多品种组合分配：品种 → 这条腿最多几手（含已持有）。None=不启用。
        # 由下单前按当前权益和价格现算，单品种模式保持原来的先到先得。
        self.leg_quota: dict[str, int] | None = None
        # 组合分配时各腿的每手保证金，用来给「已持有的其它腿」估占用。
        self.leg_lot_margin: dict[str, float] = {}

    @classmethod
    def from_policy(cls, cfg: dict[str, Any], policy: "SizingPolicy") -> "PositionSizer":
        """用已算好的 SizingPolicy 建 sizer（仍从 cfg 取合约表）。"""
        import copy

        local = copy.deepcopy(cfg)
        policy.apply_to_cfg(local)
        return cls(local)

    def set_leg_quota(
        self,
        quota: dict[str, int] | None,
        lot_margin: dict[str, float] | None = None,
    ) -> None:
        """写入组合分配手数上限（品种 → 总手数，含已持）。None/空表示不启用。"""
        if not quota:
            self.leg_quota = None
            self.leg_lot_margin = {}
            return
        clean: dict[str, int] = {}
        for symbol, lots in quota.items():
            try:
                clean[str(symbol)] = max(0, int(lots))
            except (TypeError, ValueError):
                continue
        self.leg_quota = clean or None
        margins: dict[str, float] = {}
        for symbol, value in (lot_margin or {}).items():
            try:
                margins[str(symbol)] = max(0.0, float(value))
            except (TypeError, ValueError):
                continue
        self.leg_lot_margin = margins

    def _product_key(self, symbol: str) -> str:
        """
        从合约名取出品种代码。

        bu2612 / BU0 → bu；期权取标的（rb2601C3500 → rb）。
        只认完整的字母段，不用「字符串里包含某个字母」。
        """
        from src.domain.options import is_option, option_product

        s = symbol.strip().lower()
        # 期权每个行权价都是独立合约，组合额度也按完整合约分开算。
        if is_option(s):
            return s
        alpha = option_product(s)
        if alpha in self.contracts:
            return alpha
        return alpha or s

    def _contract_box(self, symbol: str) -> dict[str, Any]:
        """先按完整合约找配置；期货再退回品种。期权不拿标的期货的比例顶替。"""
        from src.domain.options import is_option

        key = str(symbol or "").strip().lower()
        box = self.contracts.get(key)
        if isinstance(box, dict):
            return box
        if is_option(key):
            return {}
        box = self.contracts.get(self._product_key(symbol))
        return box if isinstance(box, dict) else {}

    def product_key(self, symbol: str) -> str:
        """品种代码（bu2612 → bu）。组合分配按品种对齐时用。"""
        return self._product_key(symbol)

    def multiplier_for(self, symbol: str) -> float:
        box = self._contract_box(symbol)
        return float(box.get("multiplier", DEFAULT_MULTIPLIER))

    def margin_for(
        self,
        symbol: str,
        price: float | None = None,
        side: str | None = None,
    ) -> float:
        """
        这个合约 1 手现在要占用多少资金。

        期货：开仓价 × 每手数量 × 保证金比例%。
        期权买方：权利金（价格 × 每手数量）。
        期权卖方：保证金（优先每手金额，其次标的/行权价 × 每手数量 × 比例%）。
        缺数据返回 0，由 calc_open 直接拒绝开仓。
        """
        from src.domain.options import is_option

        box = self._contract_box(symbol)
        if is_option(symbol) or str(box.get("instrument_type") or "") == "期权":
            from src.risk.option_margin import lot_margin as option_lot_margin

            value, _ = option_lot_margin(self._cfg, symbol, price, side)
            return value
        rate = float(box.get("margin_rate_pct", 0) or 0)
        qty = float(box.get("multiplier", DEFAULT_MULTIPLIER) or DEFAULT_MULTIPLIER)
        if rate > 0 and price is not None:
            try:
                px = float(price)
            except (TypeError, ValueError):
                px = 0.0
            if px > 0 and qty > 0:
                return px * qty * (rate / 100.0)
        return 0.0

    def calc_open(
        self,
        symbol: str,
        entry_price: float | None,
        stop_price: float | None,
        current_abs_position: int = 0,
        positions: dict[str, int] | None = None,
        max_per_order: int | None = None,
        kelly_rows: list[dict[str, Any]] | None = None,
        side: str | None = None,
        volatilities: dict[str, float] | None = None,
    ) -> SizeResult:
        """
        计算开仓手数。

        参数:
            symbol: 品种或期权合约代码
            entry_price: 计划入场价（可空）
            stop_price: 策略止损价（可空；按风险百分比算仓时必须有效，否则拒单）
            current_abs_position: 当前已持手数绝对值（用于已占用保证金）
            positions: 各品种净持仓。用来按各自的保证金扣掉已经占用的钱。
            max_per_order: 本机单笔上限（交易对象的 max_order_volume）。
            kelly_rows: 当前账本已平仓配对；传入空列表也表示这条腿确实没有样本。
            side: long/short。期权买方按权利金、卖方按保证金；缺省按卖方（更保守）。
            volatilities: 各品种波动。只有波动预算开关打开才用；缺省或无效时不改手数。
        """
        from src.domain.options import is_option

        intent, intent_note, risk_cash, risk_per_lot, stop_dist = self._intent_for_symbol(
            symbol, entry_price, stop_price, kelly_rows=kelly_rows
        )
        if intent <= 0:
            # 意图本来就是 0（缺止损、凯利负期望等），直接按意图原因返回，不再看保证金。
            margin_lots, lot_margin, margin_note = None, 0.0, ""
        elif self.ignore_margin_cap:
            # 研究/交叉测试显式关闭：只看风险手数与单笔上限，不需要保证金数据。
            margin_lots, lot_margin, margin_note = None, 0.0, ""
        else:
            data_note = ""
            if is_option(symbol):
                from src.risk.option_margin import lot_margin as option_lot_margin

                lot_margin, data_note = option_lot_margin(
                    self._cfg, symbol, entry_price, side
                )
            else:
                lot_margin = self.margin_for(symbol, entry_price)
            if lot_margin <= 0:
                # 没有保证金/权利金数据：宁可不开，也不用任何固定金额估算。
                return SizeResult(
                    0,
                    data_note
                    or (
                        f"品种与合约表没有 {symbol} 的保证金比例，"
                        "无法估算仓位上限，拒绝开仓。"
                        "请先在「品种与合约」表里补上保证金比例%。"
                    ),
                    risk_cash=risk_cash,
                    risk_per_lot=risk_per_lot,
                    stop_distance=stop_dist,
                    intent_lots=intent,
                    margin_lots=0,
                )
            margin_lots, lot_margin, margin_note = self._lots_by_margin_cap(
                symbol, current_abs_position, positions, entry_price, side
            )
            premium_lots = self._premium_budget_lots(
                symbol, entry_price, positions, current_abs_position, side
            )
            if premium_lots is not None:
                margin_lots = premium_lots if margin_lots is None else min(margin_lots, premium_lots)
                margin_note = f"{margin_note}，期权权利金预算上限{premium_lots}手"

        caps = [intent]
        if margin_lots is not None:
            caps.append(margin_lots)
        order_cap: int | None = None
        if max_per_order is not None and int(max_per_order) > 0:
            order_cap = int(max_per_order)
            caps.append(order_cap)
        # 开关关闭、或这次波动不可用时，vol_lots 保持空，后面的取小和原因文字都不提它。
        vol_lots: int | None = None
        vol_note = ""
        if intent > 0 and lot_margin > 0 and margin_lots is not None:
            vol_lots, vol_note = self._vol_budget_lots(symbol, lot_margin, volatilities)
            if vol_lots is not None:
                caps.append(vol_lots)
        vol = min(caps)

        if margin_lots is not None and margin_lots <= 0 and intent > 0:
            return SizeResult(
                0,
                (
                    f"仓位上限不够：{symbol}每手{lot_margin:.0f}元，"
                    f"{margin_note}，最多再开0手"
                ),
                risk_cash=risk_cash,
                risk_per_lot=risk_per_lot,
                stop_distance=stop_dist,
                intent_lots=intent,
                margin_lots=0,
            )

        min_lot_note = ""
        if (
            vol < self.min_volume
            and intent < self.min_volume
            and "凯利：" in intent_note
            and stop_dist > 0
            and risk_per_lot > 0
            and self.max_trade_risk_pct > 0
            and self.capital > 0
            and risk_per_lot * self.min_volume
            <= self.capital * (self.max_trade_risk_pct / 100.0) + 1e-6
            and (margin_lots is None or margin_lots >= self.min_volume)
            and (order_cap is None or order_cap >= self.min_volume)
            and (vol_lots is None or vol_lots >= self.min_volume)
        ):
            # 凯利把目标风险压到 1 手都开不起时，只要最小手数风险没超过
            # 「单笔风险上限」且保证金/单笔上限允许，就按最小 1 手开，避免小账户被锁死。
            total_risk = risk_per_lot * self.min_volume
            used_pct = total_risk / self.capital * 100.0
            min_lot_note = (
                f"凯利目标只够约{intent}手，但{self.min_volume}手风险≈{total_risk:.0f}元"
                f"（占权益{used_pct:.2f}%）未超单笔上限{self.max_trade_risk_pct:g}%，"
                f"按最小{self.min_volume}手开仓；"
            )
            vol = self.min_volume

        if vol < self.min_volume:
            if (
                vol_lots is not None
                and vol_lots < intent
                and (margin_lots is None or vol_lots < margin_lots)
            ):
                why = (
                    f"波动预算只允许{vol_lots}手（{vol_note}），"
                    f"低于最小{self.min_volume}手。波动大的品种少占保证金，不够就不做。"
                )
            elif intent < self.min_volume and stop_dist > 0:
                why = (
                    f"按风险{(risk_cash / self.capital * 100 if self.capital > 0 else 0):g}%只允许约{intent}手，低于最小{self.min_volume}手"
                    f"（止损距{stop_dist:.2f}点，每手亏≈{risk_per_lot:.0f}元，"
                    f"本笔预算{risk_cash:.0f}元）。止损过宽时宁可不做。"
                )
            elif margin_lots is not None and intent > (margin_lots or 0):
                why = (
                    f"按意图约{intent}手，但仓位上限只允许{margin_lots}手"
                    f"（{margin_note}，每手{lot_margin:.0f}元）"
                )
            else:
                why = intent_note or "手数不足最小开仓"
            return SizeResult(
                0,
                why,
                risk_cash=risk_cash,
                risk_per_lot=risk_per_lot,
                stop_distance=stop_dist,
                intent_lots=intent,
                margin_lots=margin_lots,
            )

        # 单笔止损金额占权益的硬上限：只拦不缩，含开平费与滑点。
        # 放在取小之后，按最终真正会下的手数算，fixed / 保证金 / 单笔上限都算完。
        if self.max_trade_risk_pct > 0:
            cap_cash = self.capital * (self.max_trade_risk_pct / 100.0)
            if stop_dist <= 0 or risk_per_lot <= 0:
                return SizeResult(
                    0,
                    "没有有效止损价，算不出这笔最多亏多少；"
                    "已设「单笔风险上限」时不开无止损仓。",
                    risk_cash=risk_cash,
                    risk_per_lot=risk_per_lot,
                    stop_distance=stop_dist,
                    intent_lots=intent,
                    margin_lots=margin_lots,
                )
            total_risk = risk_per_lot * vol
            if total_risk > cap_cash + 1e-6:
                used_pct = (total_risk / self.capital * 100) if self.capital > 0 else 0.0
                return SizeResult(
                    0,
                    (
                        f"单笔止损金额≈{total_risk:.0f}元"
                        f"（{vol}手×每手≈{risk_per_lot:.0f}元），"
                        f"占权益{self.capital:.0f}的{used_pct:.2f}%，"
                        f"超过上限{self.max_trade_risk_pct:g}%（{cap_cash:.0f}元），不开。"
                    ),
                    risk_cash=risk_cash,
                    risk_per_lot=risk_per_lot,
                    stop_distance=stop_dist,
                    intent_lots=intent,
                    margin_lots=margin_lots,
                )

        reason = f"{min_lot_note}{intent_note} → 取小后 {vol}手（意图{intent}"
        if margin_lots is not None:
            reason += f" / 仓位上限{margin_lots}"
        if order_cap is not None:
            reason += f" / 单笔上限{order_cap}"
        if vol_lots is not None:
            reason += f" / 波动预算{vol_lots}"
        if margin_lots is not None:
            reason += f"；{margin_note}，每手{lot_margin:.0f}元"
        reason += "）"
        logger.info(reason)
        return SizeResult(
            vol,
            reason,
            risk_cash=risk_cash,
            risk_per_lot=risk_per_lot,
            stop_distance=stop_dist,
            intent_lots=intent,
            margin_lots=margin_lots,
        )

    def _intent_for_symbol(
        self,
        symbol: str,
        entry_price: float | None,
        stop_price: float | None,
        *,
        kelly_rows: list[dict[str, Any]] | None = None,
    ) -> tuple[int, str, float, float, float]:
        """意图手数：风险百分比或固定手数。返回 (手数, 说明, 风险预算, 每手风险, 止损距)。"""
        from src.risk.kelly import kelly_enabled, plan_from_config

        risk_pct = self.risk_pct
        kelly_note = ""
        if kelly_enabled(self._cfg):
            plan = plan_from_config(self._cfg, symbol=symbol, closed_rows=kelly_rows)
            if not plan.ok:
                return 0, plan.reason, 0.0, 0.0, 0.0
            # 固定风险只读配置，不把某次凯利结果写回运行状态，避免污染下一品种。
            risk_pct = min(plan.risk_pct, self.risk_pct)
            kelly_note = plan.reason + "；"

        if entry_price is None or float(entry_price) <= 0:
            return 0, "缺少有效的入场价，无法算仓", 0.0, 0.0, 0.0

        # 无止损策略（如 multi_vote / multi_tf 原版）：按每笔风险%算不出手数。
        # 固定手数模式允许按上限开；风险%模式仍拒绝，避免无止损裸仓按「无限风险」误开。
        no_stop = stop_price is None or float(stop_price) == 0
        if no_stop:
            if self.mode == "fixed":
                cap = max(0, int(self.fixed_volume))
                if cap <= 0:
                    return 0, "无止损价且固定手数为0，跳过开仓", 0.0, 0.0, 0.0
                return (
                    cap,
                    f"无止损价，固定手数模式按上限{cap}手开仓（不按每笔风险%缩量）",
                    0.0,
                    0.0,
                    0.0,
                )
            return (
                0,
                "缺少有效的止损价，按风险%算仓不开无止损仓（可改固定手数，或给策略挂通用止损）",
                0.0,
                0.0,
                0.0,
            )

        # no_stop 已返回：这里 stop_price 必为有效正数
        stop_dist = abs(float(entry_price) - float(stop_price or 0))
        if stop_dist <= 0:
            return 0, "止损距离为0，无法按风险算仓，跳过开仓", 0.0, 0.0, 0.0

        from src.backtest.fill import FillModel
        from src.risk.commission import close_commission_per_lot, open_commission_per_lot

        mult = self.multiplier_for(symbol)
        # build_contracts 只保留乘数/保证金；手续费必须读同一份原始品种表，不能在这里被丢成 0。
        fee_contracts = (self._cfg.get("risk") or {}).get("contracts") or {}
        open_fee = open_commission_per_lot(fee_contracts, symbol)
        # 开仓时还不知道持有多久，按平今费率预估，和账本/回测手续费配置保持同源。
        close_fee = close_commission_per_lot(fee_contracts, symbol, close_today=True)
        fill = FillModel.from_cfg(self._cfg, symbol)
        slippage_cost = 2 * fill.slippage_ticks * fill.price_tick * mult
        fee_cost = open_fee + close_fee
        risk_per_lot = stop_dist * mult + fee_cost + slippage_cost
        risk_cash = self.capital * (risk_pct / 100.0)
        if risk_per_lot <= 0:
            return 0, "每手风险异常，跳过开仓", risk_cash, 0.0, stop_dist

        raw = int(risk_cash // risk_per_lot)
        note = (
            f"{kelly_note}风险仓位: 权益{self.capital:.0f}×{risk_pct:g}%={risk_cash:.0f}元 "
            f"/ 每手≈{risk_per_lot:.0f}元 → 意图{raw}手"
            f"（止损距{stop_dist:.2f}，乘数{mult}，开平费{fee_cost:.2f}，双边滑点{slippage_cost:.2f}）"
        )
        if self.mode == "fixed":
            # fixed 不再绕过风险算仓：固定手数只是策略上限，风险手数更小时按风险。
            cap = max(0, self.fixed_volume)
            raw = min(raw, cap)
            note = f"固定手数上限{cap}手；" + note
        return raw, note, risk_cash, risk_per_lot, stop_dist

    def _lots_by_margin_cap(
        self,
        symbol: str,
        current_abs_position: int,
        positions: dict[str, int] | None,
        entry_price: float | None = None,
        side: str | None = None,
    ) -> tuple[int, float, str]:
        """
        仓位上限层：还能再开几手。

        预算 = 权益 × 仓位上限%。已占用按各合约自己的保证金扣。
        有比例时按这笔开仓价现算每手占用。
        缺保证金数据由 calc_open 先拒绝，本函数只处理 need>0 的情况。
        仓位上限% ≤ 0 → 仍按全部权益估买得起几手（兼容旧「钱够就开」）。
        """
        from src.domain.options import is_option

        need = self.margin_for(symbol, entry_price, side)

        pct = float(self.margin_usage_pct or 0)
        if pct <= 0:
            budget = self.capital
            note = f"权益{self.capital:.0f}元（仓位上限已关，按全部权益）"
        else:
            pct = min(pct, 100.0)
            budget = self.capital * (pct / 100.0)
            note = f"权益{self.capital:.0f}×仓位上限{pct:g}%={budget:.0f}元"

        if positions:
            used = 0.0
            this_key = self._product_key(symbol)
            for held, vol in positions.items():
                held_text = str(held)
                same_contract = held_text.strip().lower() == str(symbol).strip().lower()
                same_product = (not is_option(str(symbol))) and self._product_key(held_text) == this_key
                held_price = entry_price if (same_contract or same_product) else None
                held_side = "long" if int(vol) > 0 else "short"
                held_margin = self.margin_for(held_text, held_price, held_side)
                if held_margin <= 0:
                    # 组合分配时存过各腿的每手保证金，按它估，别拿本品种的占用代替。
                    held_margin = float(
                        self.leg_lot_margin.get(held_text.strip().lower(), 0.0)
                        or self.leg_lot_margin.get(self._product_key(held_text), 0.0)
                    )
                if held_margin <= 0:
                    held_margin = need
                used += abs(int(vol)) * held_margin
        else:
            used = abs(current_abs_position) * need

        remain = budget - used
        # 期货公司回报的可用资金已经扣过真实保证金。再和本地估算取较小值，
        # 不会因为两边各扣一次而少开；可用更紧时按柜台为准。
        if self.cash_available is not None:
            avail: float | None
            try:
                avail = float(self.cash_available)
            except (TypeError, ValueError):
                avail = None
            if avail is not None:
                remain = min(remain, avail)
                note = note + f"，柜台可用{avail:.0f}元"
        quota_left = self._leg_quota_left(symbol, current_abs_position, positions)
        total_cap = int((self.leg_quota or {}).get(self._product_key(symbol), 0))
        if quota_left is not None and quota_left <= 0:
            return 0, need, note + f"，组合分配{total_cap}手已用完"
        if remain < need:
            return 0, need, note
        lots = int(remain // need)
        if quota_left is not None and quota_left < lots:
            note = note + f"，组合分配上限{total_cap}手"
            lots = quota_left
        return lots, need, note

    def _vol_budget_lots(
        self,
        symbol: str,
        lot_margin: float,
        volatilities: dict[str, float] | None,
    ) -> tuple[int | None, str]:
        """按波动占比还能占多少保证金。返回空表示这一层不参与，手数保持原样。"""
        if not self.vol_margin_budget or lot_margin <= 0:
            return None, ""
        from src.risk.margin_budget import budget_shares

        shares = budget_shares(volatilities, cap=self.vol_margin_cap)
        share = self._budget_share(symbol, shares)
        if share is None:
            return None, ""
        pct = float(self.margin_usage_pct or 0)
        if pct <= 0:
            budget = float(self.capital)
        else:
            budget = float(self.capital) * (min(pct, 100.0) / 100.0)
        money = budget * float(share)
        lots = int(money // float(lot_margin)) if money >= float(lot_margin) else 0
        note = f"占比{share:.0%}，预算{money:.0f}元"
        return lots, note

    def _budget_share(self, symbol: str, shares: dict[str, float]) -> float | None:
        """用合约或品种代码对上占比。表里没有当前品种时返回空，避免把它砍成 0 手。"""
        if not shares:
            return None
        names = {str(symbol).strip().lower(), self._product_key(symbol)}
        for key, share in shares.items():
            if str(key).strip().lower() in names:
                try:
                    value = float(share)
                except (TypeError, ValueError):
                    return None
                if value > 0:
                    return value
                return None
        return None

    def _premium_budget_lots(
        self,
        symbol: str,
        entry_price: float | None,
        positions: dict[str, int] | None,
        current_abs_position: int,
        side: str | None,
    ) -> int | None:
        """
        期权买方专用的权利金预算上限。

        权利金口径下「仓位上限%」会显得很便宜，必须再有一道总预算，
        否则可能把所有权益都买成期权。非期权或卖方返回 None（本层不启用）。
        """
        from src.domain.options import is_option
        from src.risk.option_margin import is_buy_side

        if not is_option(symbol) or not is_buy_side(side):
            return None
        risk = self._cfg.get("risk") or {}
        try:
            pct = float(risk.get("option_premium_budget_pct", 20.0))
        except (TypeError, ValueError):
            pct = 20.0
        if pct <= 0:
            return None
        budget = max(0.0, self.capital * pct / 100.0)
        need = self.margin_for(symbol, entry_price, "long")
        if need <= 0:
            return None
        used = 0.0
        if positions:
            for held, vol in positions.items():
                if int(vol) <= 0:
                    continue
                held_text = str(held)
                if not is_option(held_text):
                    continue
                same = held_text.strip().lower() == str(symbol).strip().lower()
                cost = self.margin_for(
                    held_text, entry_price if same else None, "long"
                )
                if cost <= 0:
                    cost = float(
                        self.leg_lot_margin.get(held_text.strip().lower(), 0.0)
                        or self.leg_lot_margin.get(self._product_key(held_text), 0.0)
                    )
                used += abs(int(vol)) * cost
        elif current_abs_position > 0:
            used = abs(current_abs_position) * need
        return max(0, int((budget - used) // need))

    def _leg_quota_left(
        self,
        symbol: str,
        current_abs_position: int,
        positions: dict[str, int] | None,
    ) -> int | None:
        """这条腿还能再开几手；没配组合分配（或不在分配表里）返回 None。"""
        if not self.leg_quota:
            return None
        key = self._product_key(symbol)
        if key not in self.leg_quota:
            return None
        held = 0
        if positions:
            for held_symbol, volume in positions.items():
                if self._product_key(str(held_symbol)) == key:
                    held += abs(int(volume))
        else:
            held = abs(int(current_abs_position))
        return max(0, int(self.leg_quota[key]) - held)
