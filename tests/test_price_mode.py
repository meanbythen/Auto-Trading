"""测试 src/trader/price_mode.py 里的纯逻辑函数。

不依赖 pyautogui / uiautomation / AppLoginManager——只测能直接调用的那几段。
GUI 部分（_UiaPricePanel、ensure_opponent_price）需要同花顺窗口，不在这里补。
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src.trader.price_mode import (
    PriceBox,
    _rect_of,
    confirm_opponent_before_click,
    format_limit_price,
    pick_price_menu_item,
    price_mode_blocks_order,
    price_text_matches,
    price_was_overwritten,
    text_is_opponent,
)


# ---- text_is_opponent ----

def test_text_is_opponent_variants() -> None:
    assert text_is_opponent("对手价")
    assert text_is_opponent(" 对手价 ")  # 前后空格
    assert text_is_opponent("对手")  # 界面简写
    assert not text_is_opponent("排队价")
    assert not text_is_opponent("")
    assert not text_is_opponent(None)  # type: ignore[arg-type]


# ---- format_limit_price ----

@pytest.mark.parametrize("price,expected", [
    (100, "100"),
    (100.0, "100"),
    (123.456, "123.456"),
    (123.400, "123.4"),  # 尾部 0 被截
    (123.0001, "123.0001"),  # 接近整数但不算
])
def test_format_limit_price(price: float, expected: str) -> None:
    assert format_limit_price(price) == expected


# ---- price_text_matches ----

def test_price_text_matches() -> None:
    assert price_text_matches("123.5", "123.5")
    assert price_text_matches("123.5", "123.50")
    assert price_text_matches("1,234.50", "1234.50")  # 英文逗号千分位
    assert price_text_matches("1234.50", "1234.50")  # 正常匹配
    assert price_text_matches("1,234.50", "1234.500")  # 千分位 + 精度差
    assert not price_text_matches("", "123")
    assert not price_text_matches("123", "")
    assert not price_text_matches("abc", "123")
    assert not price_text_matches("123.0", "456.0")


# ---- price_mode_blocks_order ----

def test_price_mode_blocks_order() -> None:
    # 对手价 → 放行（唯一放行的菜单字）
    assert price_mode_blocks_order("对手价") == ""
    assert price_mode_blocks_order("对手") == ""
    # 排队价/最新价/市价/超价 → 返回这个字（拦下单）
    assert price_mode_blocks_order("排队价") == "排队价"
    assert price_mode_blocks_order("最新价") == "最新价"
    assert price_mode_blocks_order("市价") == "市价"
    assert price_mode_blocks_order("超价") == "超价"
    # 读不到 → 放行
    assert price_mode_blocks_order(None) == ""
    # 被写进了数字 → 返回这个数字
    assert price_mode_blocks_order("1") == "1"
    assert price_mode_blocks_order("1234.50") == "1234.50"


# ---- price_was_overwritten ----

def test_price_was_overwritten() -> None:
    # after 读不到 → 不拦
    assert not price_was_overwritten("对手价", None, "1")
    # after 还是对手价 → 没被盖
    assert not price_was_overwritten("对手价", "对手价", "1")
    # after 是打进去的手数 → 被盖了
    assert price_was_overwritten("对手价", "1", "1")
    # after 是数字 → 被盖
    assert price_was_overwritten("对手价", "1000.0", "1000")
    # 原来不是对手价，after 是数字 → 也是盖了
    assert price_was_overwritten("排队价", "1", "1")
    # before 空，但 after 是数字 → L60 isdigit 命中 → 被盖
    assert price_was_overwritten("", "1", "999")
    # after 不是数字也不是对手价 → 不拦
    assert not price_was_overwritten("", "排队价", "999")
    # after 带小数点但 typed 不同 → 被盖
    assert price_was_overwritten("排队价", "100.50", "999")


# ---- confirm_opponent_before_click ----

def test_confirm_opponent_already_ok() -> None:
    """reader 直接读到对手价 → setter 不会被调用。"""
    setter = MagicMock(return_value=(True, "已选中"))
    ok, msg = confirm_opponent_before_click(lambda: "对手价", setter)
    assert ok
    assert "已经是对手价" in msg
    setter.assert_not_called()


def test_confirm_opponent_setter_ok() -> None:
    """第一次 reader 读不到 → setter 选成功 → 直接返回 setter 的 message。"""
    readings = ["排队价"]  # 第二次 setter 返回 True，不会再 reader

    def reader():
        return readings.pop(0)

    setter = MagicMock(return_value=(True, "已选中"))
    ok, msg = confirm_opponent_before_click(reader, setter)
    assert ok
    assert msg == "已选中"  # setter 返回 True 时直接用 setter 的 message


def test_confirm_opponent_setter_bad_then_reader_finds() -> None:
    """setter 返回 False → 再 reader → 读到对手价 → 放行。"""
    readings = ["排队价", "对手价"]

    def reader():
        return readings.pop(0)

    setter = MagicMock(return_value=(False, "菜单没完全出来"))
    ok, msg = confirm_opponent_before_click(reader, setter)
    assert ok
    assert "已经是对手价" in msg


def test_confirm_opponent_setter_still_bad() -> None:
    """setter 返回 False → reader 还不是对手价 → 不放行。"""
    readings = ["排队价", "排队价"]

    def reader():
        return readings.pop(0)

    setter = MagicMock(return_value=(False, "菜单没出来"))
    ok, msg = confirm_opponent_before_click(reader, setter)
    assert not ok
    assert msg == "菜单没出来"


# ---- pick_price_menu_item ----

def test_pick_price_menu_item_picks_below_box() -> None:
    """价格框下方、横向不远的同名控件被选中。"""
    box = PriceBox(left=100, top=200, right=300, bottom=220, text="排队价", anchor_x=200, anchor_y=210)
    # 屏幕上有 3 份「对手价」：上面一份（太靠上）、下面左边、下面右边
    items = [
        ("对手价", (100, 80, 200, 100)),  # 太靠上
        ("对手价", (110, 230, 200, 250)),  # 价格框下方
        ("对手价", (100, 235, 200, 255)),  # 价格框下方、更靠下（同一区域只留最靠上的）
        ("排队价", (110, 260, 200, 280)),  # 不是对手价
    ]
    chosen = pick_price_menu_item(items, box)
    assert chosen == (110, 230, 200, 250)  # 最靠上的那一份


def test_pick_price_menu_item_none_when_no_match() -> None:
    box = PriceBox(left=100, top=200, right=300, bottom=220, text="排队价", anchor_x=200, anchor_y=210)
    # 所有「对手价」都离得太远
    items = [
        ("对手价", (100, 10, 200, 30)),  # 太靠上
        ("对手价", (500, 230, 600, 250)),  # 横向太远
        ("排队价", (110, 230, 200, 250)),  # 名字不对
    ]
    assert pick_price_menu_item(items, box) is None


# ---- _rect_of ----

class _FakeCtrl:
    def __init__(self, left=0, top=0, right=10, bottom=20):
        class _Rect:
            pass
        r = _Rect()
        r.left = left
        r.top = top
        r.right = right
        r.bottom = bottom
        self.BoundingRectangle = r


def test_rect_of_normal() -> None:
    rect = _rect_of(_FakeCtrl(10, 20, 100, 200))
    assert rect == (10, 20, 100, 200)


def test_rect_of_zero_height() -> None:
    rect = _rect_of(_FakeCtrl(10, 20, 100, 20))  # top == bottom
    assert rect is None


def test_rect_of_exception() -> None:
    class _BadCtrl:
        @property
        def BoundingRectangle(self):
            raise RuntimeError("no rect")
    assert _rect_of(_BadCtrl()) is None
