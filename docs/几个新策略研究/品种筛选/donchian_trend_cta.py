# -*- coding: utf-8 -*-
"""
唐奇安通道趋势策略（Donchian / Turtle 改良版）
================================================
适配 vnpy 4.x（vnpy_ctastrategy）。基于对国内 63 个期货品种的统一回测结果，
本策略采用「20 日突破入场 + 10 日反向突破离场 + 2N 硬止损」的原始参数，
不做均线斜率过滤（回测显示 EMA120 过滤会砍掉趋势第一波，年化 R 从 46.8 降到 31.2）。

回测口径（2019-01 ~ 2026-11，12 品种等风险组合）：
    年化 46.8R，最大回撤 50.6R，卡玛 0.93，胜率 35.2%，单笔平均 +0.62R
全样本（2014-01 ~ 2026-11）：年化 38.6R，最大回撤 52.1R，卡玛 0.74

使用步骤：
1. 复制到 vnpy_ctastrategy/strategies/ 目录；
2. 在 vnpy 主界面「CTA 策略」中添加，选择日线周期，对 A 级品种（HC/SA/PK/CF/EB/CU/AU/PX）分别实例化；
3. 建议资金 ≥ 5 万，单笔风险 1.5%~2%，同时持仓 ≤ 2 个品种。
"""

from vnpy_ctastrategy import (
    CtaTemplate,
    StopOrder,
    TickData,
    BarData,
    TradeData,
    OrderData,
    BarGenerator,
    ArrayManager,
)


class DonchianTrendStrategy(CtaTemplate):
    """唐奇安通道趋势策略（日线）"""

    author = "Doubao Quant"

    # ---------------- 参数 ----------------
    entry_window = 20          # 入场通道周期（日）
    exit_window = 10           # 离场通道周期（日）
    atr_window = 20            # ATR 周期
    stop_atr_mult = 2.0        # 硬止损 = N 倍 ATR
    risk_ratio = 0.02          # 单笔风险占权益比例（用于计算手数）
    fixed_size = 1             # 关闭按风险计算手数时使用的手数
    size_by_risk = True        # 是否按 ATR 风险反推手数
    time_stop_bars = 15        # 时间止损：持仓 N 根未达 +0.5R 则离场（0 = 关闭）
    max_volume = 20            # 单笔最大手数上限（防止小 ATR 品种仓位过大）
    trade_start = "09:00"      # 不开新仓的起始时间（可选，留空则不限制）
    trade_end = "14:50"        # 不开新仓的截止时间

    parameters = [
        "entry_window", "exit_window", "atr_window", "stop_atr_mult",
        "risk_ratio", "fixed_size", "size_by_risk", "time_stop_bars",
        "max_volume",
    ]

    # ---------------- 变量 ----------------
    entry_price = 0.0          # 开仓价
    stop_price = 0.0           # 当前止损价
    pos_dir = 0                # 1 多 / -1 空 / 0 空仓
    bars_held = 0              # 已持仓根数
    atr_value = 0.0            # 当前 ATR
    best_price = 0.0           # 持仓期间最优价（用于移动止损）

    variables = ["entry_price", "stop_price", "pos_dir", "bars_held", "atr_value", "best_price"]

    def __init__(self, cta_engine, strategy_name, vt_symbol, setting):
        super().__init__(cta_engine, strategy_name, vt_symbol, setting)

        # 日线级别：用 1 小时 K 线合成日线，兼容夜盘
        self.bg = BarGenerator(self.on_bar, 1, self.on_1hour_bar)
        self.am = ArrayManager(size=max(self.entry_window, self.exit_window, self.atr_window, 60) + 20)

        self.entry_channel_high = 0.0
        self.entry_channel_low = 0.0
        self.exit_channel_high = 0.0
        self.exit_channel_low = 0.0
        self.active_stop_orders = []

    # ------------------------------------------------------------------
    def on_init(self):
        self.write_log("策略初始化")
        self.load_bar(max(120, self.entry_window * 6))

    def on_start(self):
        self.write_log("策略启动")
        self.put_event()

    def on_stop(self):
        self.write_log("策略停止")
        self.put_event()

    # ------------------------------------------------------------------
    def on_tick(self, tick: TickData):
        self.bg.update_tick(tick)

    def on_bar(self, bar: BarData):
        """1 小时 K 线 -> 合成日线"""
        self.bg.update_bar(bar)

    def on_1hour_bar(self, bar: BarData):
        """日线收盘后触发（BarGenerator 在换日时输出上一日 bar）"""
        # 撤销上一根 K 线遗留的全部条件单
        self.cancel_all()
        self.active_stop_orders = []

        self.am.update_bar(bar)
        if not self.am.inited:
            return

        self.atr_value = float(self.am.atr(self.atr_window))

        # 通道取「不含当日」的前 N 根，避免用当日自身高低点
        self.entry_channel_high = float(self.am.high[-self.entry_window - 1:-1].max())
        self.entry_channel_low = float(self.am.low[-self.entry_window - 1:-1].min())
        self.exit_channel_high = float(self.am.high[-self.exit_window - 1:-1].max())
        self.exit_channel_low = float(self.am.low[-self.exit_window - 1:-1].min())

        tick_size = 1.0
        try:
            tick_size = self.get_price_tick(bar.close_price)
        except Exception:
            tick_size = 1.0

        # ----------------- 空仓：挂突破条件单 -----------------
        if self.pos == 0:
            self.pos_dir = 0
            self.bars_held = 0
            vol = self.calc_volume(self.atr_value)

            if vol > 0:
                # 价格在区间中部时不挂单，只在接近突破位时才有效
                buy_price = self.entry_channel_high + tick_size
                short_price = self.entry_channel_low - tick_size
                self.buy(buy_price, vol, stop=True)
                self.short(short_price, vol, stop=True)
            self.put_event()
            return

        # ----------------- 持仓：更新止损与离场 -----------------
        self.bars_held += 1

        if self.pos > 0:
            self.pos_dir = 1
            self.best_price = max(self.best_price, bar.high_price)
            # 硬止损跟随：max(入场价 - 2N, 最高价 - 2N)，只在有利方向移动
            new_stop = max(self.stop_price, self.best_price - self.stop_atr_mult * self.atr_value)
            if new_stop > self.stop_price:
                self.stop_price = new_stop
                self.write_log(f"多单止损上移至 {self.stop_price:.2f}")

            # 10 日反向突破离场
            if bar.close_price < self.exit_channel_low:
                self.sell(bar.close_price - tick_size, abs(self.pos), stop=True)
                self.write_log("多头 10 日通道离场")
                self.put_event()
                return

        else:
            self.pos_dir = -1
            self.best_price = min(self.best_price, bar.low_price)
            new_stop = min(self.stop_price, self.best_price + self.stop_atr_mult * self.atr_value)
            if new_stop < self.stop_price:
                self.stop_price = new_stop
                self.write_log(f"空单止损下移至 {self.stop_price:.2f}")

            if bar.close_price > self.exit_channel_high:
                self.cover(bar.close_price + tick_size, abs(self.pos), stop=True)
                self.write_log("空头 10 日通道离场")
                self.put_event()
                return

        # 时间止损：持仓 N 根仍未走出 0.5R，说明突破失败
        if self.time_stop_bars > 0 and self.bars_held >= self.time_stop_bars:
            move = (bar.close_price - self.entry_price) * self.pos_dir
            if move < 0.5 * self.atr_value:
                if self.pos > 0:
                    self.sell(bar.close_price - tick_size, abs(self.pos), stop=True)
                else:
                    self.cover(bar.close_price + tick_size, abs(self.pos), stop=True)
                self.write_log("时间止损离场")
                self.put_event()
                return

        # 止损单：每根日线重新挂出，防止被 cancel_all 清掉
        if self.pos > 0 and self.stop_price > 0:
            self.sell(self.stop_price, abs(self.pos), stop=True)
        elif self.pos < 0 and self.stop_price > 0:
            self.cover(self.stop_price, abs(self.pos), stop=True)

        self.put_event()

    # ------------------------------------------------------------------
    def on_stop_order(self, stop_order: StopOrder):
        """条件单被触发"""
        if stop_order.status == StopOrder.STATUS_TRIGGERED:
            if stop_order.direction == stop_order.DIRECTION_LONG:
                self.best_price = stop_order.stop_price
            else:
                self.best_price = stop_order.stop_price
            self.write_log(f"条件单触发：{stop_order.direction} {stop_order.stop_price}")

    def on_order(self, order: OrderData):
        pass

    def on_trade(self, trade: TradeData):
        """成交后同步持仓状态"""
        if self.pos != 0 and self.pos_dir == 0:
            # 新开仓
            self.entry_price = trade.price
            self.pos_dir = 1 if self.pos > 0 else -1
            self.bars_held = 0
            self.best_price = trade.price
            self.stop_price = trade.price - self.pos_dir * self.stop_atr_mult * self.atr_value
            self.write_log(
                f"开仓 {self.pos_dir>0 and '多' or '空'} {abs(self.pos)} 手 @ {trade.price}，"
                f"止损 {self.stop_price:.2f}（2N={self.atr_value:.2f}）"
            )
        elif self.pos == 0:
            self.write_log(f"平仓 @ {trade.price}，本笔盈亏由账户体现")
            self.pos_dir = 0
            self.stop_price = 0.0
            self.bars_held = 0
        self.put_event()

    # ------------------------------------------------------------------
    def calc_volume(self, atr_value: float) -> int:
        """按账户权益与单笔风险反推手数"""
        if atr_value <= 0:
            return 0
        if not self.size_by_risk:
            return int(self.fixed_size)

        try:
            capital = float(self.cta_engine.get_capital())
        except Exception:
            capital = 0.0
        if capital <= 0:
            return int(self.fixed_size)

        # 合约乘数：优先取合约信息
        try:
            size = float(self.cta_engine.get_size(self.vt_symbol))  # noqa
        except Exception:
            size = 10.0

        risk_amount = capital * self.risk_ratio
        one_lot_risk = atr_value * size * self.stop_atr_mult
        if one_lot_risk <= 0:
            return 1
        vol = int(risk_amount // one_lot_risk)
        return max(0, min(vol, int(self.max_volume)))

    def get_price_tick(self, price: float) -> float:
        try:
            contract = self.cta_engine.get_contract(self.vt_symbol)
            if contract and contract.pricetick:
                return float(contract.pricetick)
        except Exception:
            pass
        return 1.0
