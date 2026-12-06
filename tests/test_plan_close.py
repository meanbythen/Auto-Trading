"""plan_close 升级功能验证：prefer 优先级 + frozen 冻结量 + 交易所路由 + _close_plan 集成。"""
from __future__ import annotations

import sys
sys.path.insert(0, ".")

import pytest

from src.trader.ctp_logic import (
    OFFSET_CLOSE,
    OFFSET_CLOSE_TODAY,
    OFFSET_CLOSE_YESTERDAY,
    CloseSlice,
    plan_close,
)


def _label(offset: str) -> str:
    return {
        OFFSET_CLOSE: "平仓",
        OFFSET_CLOSE_TODAY: "平今",
        OFFSET_CLOSE_YESTERDAY: "平昨",
    }.get(offset, offset)


def _dump(slices: list, prefer: str) -> str:
    parts = [f"{_label(s.offset)}{s.volume}" for s in slices]
    return f"[{prefer}] " + " + ".join(parts)


class TestPlanClosePrefer:
    """优先级选择 prefer 参数。"""

    def test_default_is_yd(self):
        """默认先平昨（锁老盈利）。"""
        slices = plan_close("cu2401", 10, today=6, yesterday=4)
        assert slices[0].offset == OFFSET_CLOSE_YESTERDAY  # 昨仓先
        assert slices[0].volume == 4
        assert slices[1].offset == OFFSET_CLOSE_TODAY
        assert slices[1].volume == 6

    def test_prefer_td_first(self):
        """prefer='td' 先平今（省手续费）。"""
        slices = plan_close("cu2401", 10, today=6, yesterday=4, prefer="td")
        assert slices[0].offset == OFFSET_CLOSE_TODAY
        assert slices[0].volume == 6
        assert slices[1].offset == OFFSET_CLOSE_YESTERDAY
        assert slices[1].volume == 4

    def test_prefer_td_only_today(self):
        """只有今仓时优先平今——和默认行为一致。"""
        slices = plan_close("cu2401", 5, today=5, yesterday=0, prefer="td")
        assert len(slices) == 1
        assert slices[0].offset == OFFSET_CLOSE_TODAY
        assert slices[0].volume == 5

    def test_prefer_td_only_yesterday(self):
        """只有昨仓时先平昨——prefer='td' 也拿不到今仓。"""
        slices = plan_close("cu2401", 5, today=0, yesterday=5, prefer="td")
        assert len(slices) == 1
        assert slices[0].offset == OFFSET_CLOSE_YESTERDAY

    def test_prefer_td_overlap_small_today(self):
        """今仓少昨仓多——prefer='td' 先清空今仓再平昨。"""
        slices = plan_close("cu2401", 10, today=3, yesterday=10, prefer="td")
        assert slices[0].offset == OFFSET_CLOSE_TODAY and slices[0].volume == 3
        assert slices[1].offset == OFFSET_CLOSE_YESTERDAY and slices[1].volume == 7

    def test_excess_offset_follows_prefer(self):
        """超量时 leftover 的 offset 跟随 prefer。"""
        slices_yd = plan_close("cu2401", 15, today=0, yesterday=10, prefer="yd")
        # 超 5 手，prefer=yd → leftover 用 OFFSET_CLOSE_YESTERDAY
        assert slices_yd[-1].offset == OFFSET_CLOSE_YESTERDAY

        slices_td = plan_close("cu2401", 15, today=0, yesterday=10, prefer="td")
        # 超 5 手，prefer=td → leftover 用 OFFSET_CLOSE_TODAY
        assert slices_td[-1].offset == OFFSET_CLOSE_TODAY


class TestPlanCloseFrozen:
    """冻结量控制。"""

    def test_frozen_today_reduces_available(self):
        """今仓 6 但冻结 4——可用今仓只剩 2。"""
        slices = plan_close(
            "cu2401", 10, today=6, yesterday=4,
            prefer="td", frozen_today=4, frozen_yesterday=0,
        )
        # prefer=td：先用今仓（可用 2），再平昨（4），还欠 4（超量用 td）
        total = sum(s.volume for s in slices)
        assert total == 10, f"总量不变: {total}"
        # 检查冻结后今仓只用了 2
        td_used = sum(s.volume for s in slices if s.offset == OFFSET_CLOSE_TODAY)
        assert td_used == 6  # 2 真实 + 4 超量（因为昨仓只够 4）

    def test_frozen_yesterday_reduces_available(self):
        """昨仓 4 但冻结 3——可用昨仓只剩 1。5 手请求：用 1(yd)+3(td)+1(leftover yd)。"""
        slices = plan_close(
            "cu2401", 5, today=3, yesterday=4,
            prefer="yd", frozen_today=0, frozen_yesterday=3,
        )
        yd_slices = [s for s in slices if s.offset == OFFSET_CLOSE_YESTERDAY]
        td_slices = [s for s in slices if s.offset == OFFSET_CLOSE_TODAY]
        # 昨仓：1 真实可用 + 1 超量 leftover = 2 手
        assert sum(s.volume for s in yd_slices) == 2
        # 今仓：全部可用 3 手
        assert sum(s.volume for s in td_slices) == 3

    def test_both_frozen(self):
        """今昨都冻结一部分。"""
        slices = plan_close(
            "cu2401", 12, today=8, yesterday=6,
            prefer="td", frozen_today=5, frozen_yesterday=3,
        )
        # prefer=td：今仓可用 8-5=3，昨仓可用 6-3=3，超量 12-3-3=6
        td_real = [s for s in slices if s.offset == OFFSET_CLOSE_TODAY]
        yd_real = [s for s in slices if s.offset == OFFSET_CLOSE_YESTERDAY]
        assert td_real[0].volume == 3  # 真实可用今仓
        assert yd_real[0].volume == 3  # 真实可用昨仓

    def test_frozen_exceeds_available(self):
        """冻结量超过持仓量——avail 不能为负。"""
        slices = plan_close(
            "cu2401", 5, today=2, yesterday=2,
            prefer="td", frozen_today=10, frozen_yesterday=10,
        )
        # 今昨可用都为 0，全部是超量 leftover
        # 不崩就行，超量会让柜台拒单
        assert sum(s.volume for s in slices) == 5


class TestPlanCloseEdge:
    """边界情况。"""

    def test_zero_volume(self):
        """0 手返回空。"""
        assert plan_close("cu2401", 0, today=5, yesterday=5) == []

    def test_negatives_clamped(self):
        """负数持仓被 clamp 到 0。"""
        slices = plan_close("cu2401", 5, today=-3, yesterday=-10)
        # 全是超量 leftover
        assert len(slices) >= 1
        assert slices[-1].volume == 5

    def test_cffex_no_split(self):
        """中金所（IF）不拆平今/平昨。"""
        slices = plan_close("IF2401", 10, today=6, yesterday=4)
        assert len(slices) == 1
        assert slices[0].offset == OFFSET_CLOSE  # 交易所自己处理今昨

    def test_does_not_mutate_inputs(self):
        """参数不可变（原始代码没 mutate，确保新增 prefer/frozen 也不 mutate）。"""
        plan_close("cu2401", 10, today=6, yesterday=4, prefer="td", frozen_today=2, frozen_yesterday=1)


class TestPlanCloseExchangeRouting:
    """交易所路由：哪些拆、哪些不拆。"""

    # 上期所品种（SHFE）——必须拆
    _SHFE = ["cu2401", "fu2401", "au2406", "cu2501", "rb2410"]
    # 能源中心（INE）——必须拆
    _INE = ["sc2401", "nr2401", "bu2406"]
    # 大商所（DCE）——必须拆
    _DCE = ["c2401", "lh2401", "i2409"]
    # 郑商所（CZCE）——不拆，普通平仓
    _CZCE = ["SR501", "MA501", "TA501"]
    # 中金所（CFFEX）——不拆
    _CFFEX = ["IF2412", "IC2412", "T2412"]
    # 广期所（GFEX）——不拆
    _GFEX = ["SI2412", "LC2412"]
    # 北交所（BSE）——不拆（通常无期货，但以防万一）
    _BSE = []

    @pytest.mark.parametrize("symbol", _SHFE + _INE + _DCE)
    def test_force_split_exchanges(self, symbol: str):
        """上期所/能源中心/大商所——slices 里没有 OFFSET_CLOSE，只有 3/4。"""
        slices = plan_close(symbol, 10, today=6, yesterday=4)
        offsets = {s.offset for s in slices}
        assert OFFSET_CLOSE not in offsets, f"{symbol} 应该拆平今/平昨"
        assert offsets & {OFFSET_CLOSE_TODAY, OFFSET_CLOSE_YESTERDAY}

    @pytest.mark.parametrize("symbol", _CZCE + _CFFEX + _GFEX)
    def test_no_split_exchanges(self, symbol: str):
        """郑商所/中金所/广期所——直接 OFFSET_CLOSE 一笔。"""
        slices = plan_close(symbol, 10, today=6, yesterday=4)
        assert len(slices) == 1, f"{symbol} 应该只出 1 笔普通平仓"
        assert slices[0].offset == OFFSET_CLOSE

    def test_split_products_whitelist(self):
        """split_products 白名单覆盖：bu、c 单独也走拆分。"""
        # bu 在上期所 + 默认白名单 → 拆
        assert plan_close("bu2401", 5, today=3, yesterday=2)[0].offset != OFFSET_CLOSE
        # c 在大商所 + 默认白名单 → 拆
        assert plan_close("c2401", 5, today=3, yesterday=2)[0].offset != OFFSET_CLOSE

    def test_custom_split_products(self):
        """自定义 split_products 覆盖默认：cu 不在白名单但 needs_close_split 仍触发。"""
        # 只传 ('none',)，cu 仍因 needs_close_split('SHFE') 触发
        slices = plan_close("cu2401", 5, today=3, yesterday=2, split_products=("none",))
        assert slices[0].offset != OFFSET_CLOSE

    def test_cffex_split_products_bypass(self):
        """白名单里写 IF 也能触发拆分——split_products 优先级高于 needs_close_split。"""
        slices = plan_close("IF2412", 5, today=3, yesterday=2, split_products=("IF",))
        # product_code("IF2412") → "IF"，在白名单 → 走拆分
        assert slices[0].offset != OFFSET_CLOSE


class TestPlanCloseBoundaryCombos:
    """边界组合测试：slices 上限、整好够、刚好不够、prefer 切换。"""

    def test_exact_match_both(self):
        """今+昨刚好够：td=6, yd=4, close=10 → 2 slices，无 leftover。"""
        for prefer in ("yd", "td"):
            slices = plan_close("cu2401", 10, today=6, yesterday=4, prefer=prefer)
            offsets = [s.offset for s in slices]
            volumes = [s.volume for s in slices]
            assert volumes == [6, 4] or volumes == [4, 6], f"偏好 {prefer} 顺序: {volumes}"
            # 没有 leftover：slices 只有 2 个
            assert len(slices) == 2, f"prefer={prefer}: 应该刚好 2 slices"

    def test_max_three_slices(self):
        """任何情况下 slices 最多 3 个：真实可用 1 + 真实可用 2 + leftover 3。"""
        slices = plan_close("cu2401", 100, today=6, yesterday=4, prefer="td")
        assert len(slices) <= 3, f"slices 数量越界: {len(slices)}"

    def test_prefer_switch_total_invariant(self):
        """prefer 从 yd 切 td，总手数不变（只是顺序和 leftover 方向变）。"""
        for n in range(0, 21):
            slices_yd = plan_close("cu2401", n, today=6, yesterday=4, prefer="yd")
            slices_td = plan_close("cu2401", n, today=6, yesterday=4, prefer="td")
            assert sum(s.volume for s in slices_yd) == n
            assert sum(s.volume for s in slices_td) == n

    def test_close_slice_type(self):
        """返回的 slice 是 CloseSlice dataclass，两个字段都在。"""
        slices = plan_close("cu2401", 5, today=3, yesterday=2)
        for s in slices:
            assert isinstance(s, CloseSlice)
            assert hasattr(s, "offset")
            assert hasattr(s, "volume")
            assert s.offset in {OFFSET_CLOSE, OFFSET_CLOSE_TODAY, OFFSET_CLOSE_YESTERDAY}
            assert isinstance(s.volume, int)
            assert s.volume > 0

    def test_both_zero_any_prefer(self):
        """今昨全 0，无论 prefer 都返回 1 笔 leftover。"""
        for prefer in ("yd", "td"):
            slices = plan_close("cu2401", 5, today=0, yesterday=0, prefer=prefer)
            assert len(slices) == 1
            assert slices[0].volume == 5


class TestPlanCloseWithFrozenAndPrefer:
    """冻结量 + 优先级叠加组合——最常见的实盘场景。"""

    def test_simultaneous_cancels_not_block(self):
        """两笔平仓同时发：第一笔平 4 今，第二笔平 2 今（冻结后应该全从昨仓拿）。"""
        # 第一笔 plan_close：平 4 今（prefer=td），今仓 6 昨仓 4
        s1 = plan_close("cu2401", 4, today=6, yesterday=4, prefer="td", frozen_today=0, frozen_yesterday=0)
        # 第一笔占用 4 今 → frozen_td 增加 4
        frozen_td_after_first = 4
        frozen_yd_after_first = 0
        # 第二笔 plan_close：平 5 手，但今仓只有 6-4=2 可用
        s2 = plan_close("cu2401", 5, today=6, yesterday=4, prefer="td",
                        frozen_today=frozen_td_after_first, frozen_yesterday=frozen_yd_after_first)
        # 第二笔：td_avail=6-4=2, yd_avail=4 → 用 2 今 + 3 昨
        td_slice = [s for s in s2 if s.offset == OFFSET_CLOSE_TODAY]
        yd_slice = [s for s in s2 if s.offset == OFFSET_CLOSE_YESTERDAY]
        assert sum(s.volume for s in td_slice) == 2
        assert sum(s.volume for s in yd_slice) == 3

    def test_prefer_td_with_both_frozen(self):
        """prefer=td 但今昨都冻结了一部分——可用量各自扣减。
        td_avail=5-3=2, yd_avail=5-2=3, total_avail=5, 请求 8 → leftover=3 (td)。
        预期 slices: [td=2, yd=3, td=3]"""
        slices = plan_close(
            "cu2401", 8, today=5, yesterday=5,
            prefer="td", frozen_today=3, frozen_yesterday=2,
        )
        td_total = sum(s.volume for s in slices if s.offset == OFFSET_CLOSE_TODAY)
        yd_total = sum(s.volume for s in slices if s.offset == OFFSET_CLOSE_YESTERDAY)
        # td 2 真实 + td 3 leftover = 5
        assert td_total == 5, f"td 总量不对: {td_total}"
        # yd 3 真实
        assert yd_total == 3, f"yd 总量不对: {yd_total}"
        assert sum(s.volume for s in slices) == 8


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
