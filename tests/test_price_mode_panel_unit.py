"""price_mode 的界面识别部分：价格框读取、下拉菜单轮询、对手价设置。

uiautomation / pyautogui 全部用假模块替换，不真动鼠标、不真读窗口。
"""

from __future__ import annotations

import sys
import types
from types import SimpleNamespace

import pytest

from src.trader import price_mode
from src.trader.price_mode import (
    PriceBox,
    _UiaPricePanel,
    _wait_menu_item,
    ensure_opponent_price,
    price_mode_blocks_order,
    read_price_text,
)


def _box(text: str = "", *, left: int = 100, top: int = 200) -> PriceBox:
    return PriceBox(left, top, left + 120, top + 22, text, left + 10, top + 5)


class _FakePanel:
    """假同花顺面板：按脚本给出价格框和菜单项。"""

    def __init__(self, *, box=None, boxes=None, items=None, raise_on_read=None) -> None:
        self.box = box
        self.boxes = list(boxes or [])
        self.items = list(items or [])
        self.raise_on_read = raise_on_read
        self.calls: list[str] = []
        self.clicked: list[tuple[int, int, int, int]] = []

    def read_box(self, **_kwargs):
        self.calls.append("read_box")
        if self.raise_on_read is not None:
            raise self.raise_on_read
        if self.boxes:
            return self.boxes.pop(0)
        return self.box

    def open_dropdown(self, _box) -> None:
        self.calls.append("open_dropdown")

    def nudge_dropdown(self, _box) -> None:
        self.calls.append("nudge_dropdown")

    def list_menu_items(self, *_args):
        self.calls.append("list_menu_items")
        return list(self.items)

    def click_rect(self, rect) -> None:
        self.calls.append("click_rect")
        self.clicked.append(rect)

    def close_menu(self) -> None:
        self.calls.append("close_menu")


def _point(gui_point=(100, 200)) -> dict:
    return {"trade": {"gui": {"price_input": list(gui_point)}}}


# ── read_price_text ───────────────────────────────────────────


def test_read_price_text_without_point_returns_none() -> None:
    assert read_price_text({"trade": {"gui": {}}}) is None
    assert read_price_text({"trade": {"gui": {"price_input": [100]}}}) is None
    assert read_price_text({}) is None


def test_read_price_text_swallows_panel_error(monkeypatch) -> None:
    class _Boom:
        def __init__(self, *_args):
            raise RuntimeError("界面识别不可用")

    monkeypatch.setattr(price_mode, "_UiaPricePanel", _Boom)
    assert read_price_text(_point()) is None


def test_read_price_text_returns_box_text(monkeypatch) -> None:
    monkeypatch.setattr(
        price_mode, "_UiaPricePanel", lambda *_args: _FakePanel(box=_box("对手价"))
    )
    assert read_price_text(_point()) == "对手价"


def test_read_price_text_none_box_returns_none(monkeypatch) -> None:
    monkeypatch.setattr(price_mode, "_UiaPricePanel", lambda *_args: _FakePanel(box=None))
    assert read_price_text(_point()) is None


def test_read_price_text_passes_focus_flag(monkeypatch) -> None:
    seen: list[bool] = []

    class _Panel:
        def __init__(self, *_args):
            pass

        def read_box(self, *, focus: bool = True):
            seen.append(focus)
            return _box("对手价")

    monkeypatch.setattr(price_mode, "_UiaPricePanel", _Panel)
    read_price_text(_point(), focus=False)
    assert seen == [False]


# ── price_mode_blocks_order 的第三分支 ────────────────────────


def test_price_mode_blocks_order_ignores_unrecognised_text() -> None:
    """既不是价格词、也不像数字的字，不去拦下单。"""
    assert price_mode_blocks_order("请选择") == ""


# ── _wait_menu_item ───────────────────────────────────────────


def test_wait_menu_item_returns_first_hit() -> None:
    box = _box("排队价")
    rect = (box.left, box.bottom + 20, box.right, box.bottom + 60)
    panel = _FakePanel(items=[("对手价", rect)])
    assert _wait_menu_item(panel, box, own_panel=False, timeout=0.01) == rect
    assert "list_menu_items" in panel.calls


def test_wait_menu_item_times_out() -> None:
    box = _box("排队价")
    panel = _FakePanel(items=[])
    assert _wait_menu_item(panel, box, own_panel=True, timeout=0.01) is None


# ── ensure_opponent_price ─────────────────────────────────────


def test_ensure_opponent_price_without_coordinate() -> None:
    ok, message = ensure_opponent_price({})
    assert ok is False
    assert "价格框坐标" in message


def test_ensure_opponent_price_read_error_is_reported() -> None:
    panel = _FakePanel(raise_on_read=RuntimeError("窗口没打开"))
    ok, message = ensure_opponent_price(_point(), panel)
    assert ok is False
    assert "窗口没打开" in message


def test_ensure_opponent_price_missing_box() -> None:
    ok, message = ensure_opponent_price(_point(), _FakePanel(box=None))
    assert ok is False
    assert "找不到下单价格框" in message


def test_ensure_opponent_price_already_opponent() -> None:
    panel = _FakePanel(box=_box("对手价"))
    ok, message = ensure_opponent_price(_point(), panel)
    assert ok is True
    assert "已经是对手价" in message
    assert "open_dropdown" not in panel.calls


def test_ensure_opponent_price_clicks_menu_item() -> None:
    first = _box("排队价")
    rect = (first.left, first.bottom + 30, first.right, first.bottom + 70)
    panel = _FakePanel(boxes=[first, _box("对手价")], items=[("对手价", rect)])

    ok, message = ensure_opponent_price(_point(), panel)

    assert ok is True
    assert "已把同花顺价格设为对手价" in message
    assert panel.clicked == [rect]
    assert panel.calls.count("close_menu") >= 1


def test_ensure_opponent_price_retries_with_nudge(monkeypatch) -> None:
    first = _box("排队价")
    rect = (first.left, first.bottom + 30, first.right, first.bottom + 70)
    panel = _FakePanel(boxes=[first, _box("对手价")], items=[("对手价", rect)])

    # 第一次点右边缘没弹出菜单，nudge 之后才拿到菜单项
    answers = [None, rect]
    monkeypatch.setattr(price_mode, "_wait_menu_item", lambda *_a, **_k: answers.pop(0))

    ok, message = ensure_opponent_price(_point(), panel)

    assert ok is True
    assert "nudge_dropdown" in panel.calls
    assert panel.clicked == [rect]


def test_ensure_opponent_price_without_menu_item_closes_and_fails() -> None:
    panel = _FakePanel(boxes=[_box("排队价"), _box("排队价")], items=[])

    ok, message = ensure_opponent_price(_point(), panel)

    assert ok is False
    assert "没有点到「对手价」" in message
    assert "close_menu" in panel.calls


def test_ensure_opponent_price_exception_closes_menu() -> None:
    class _Boom(_FakePanel):
        def click_rect(self, rect) -> None:
            raise RuntimeError("鼠标被占用")

    first = _box("排队价")
    rect = (first.left, first.bottom + 30, first.right, first.bottom + 70)
    panel = _Boom(box=_box("排队价"), items=[("对手价", rect)])

    ok, message = ensure_opponent_price(_point(), panel)

    assert ok is False
    assert "鼠标被占用" in message
    assert "close_menu" in panel.calls


def test_ensure_opponent_price_unreadable_after_click_still_succeeds() -> None:
    first = _box("排队价")
    rect = (first.left, first.bottom + 30, first.right, first.bottom + 70)
    panel = _FakePanel(boxes=[first, None], items=[("对手价", rect)])

    ok, message = ensure_opponent_price(_point(), panel)

    assert ok is True
    assert "请看一眼价格框" in message


# ── _UiaPricePanel：假 uiautomation / pyautogui ───────────────


class _Rect:
    left = 100
    top = 200
    right = 220
    bottom = 222


class _Ctrl:
    def __init__(self, *, text: str = "", rect: _Rect | None = None, parent=None, children=()) -> None:
        self.Name = text
        self.BoundingRectangle = rect or _Rect()
        self._parent = parent
        self._children = list(children)

    def GetParentControl(self):
        if self._parent is False:
            raise RuntimeError("没有父控件")
        return self._parent

    def GetChildren(self):
        return list(self._children)


def _fake_uiautomation(ctrl_for_point=None, walk=None) -> types.SimpleNamespace:
    def _from_point(_x, _y):
        return ctrl_for_point

    def _walk(parent, maxDepth=2):  # noqa: N803
        for child in getattr(parent, "_children", []):
            yield child, 1

    return SimpleNamespace(
        SetGlobalSearchTimeout=lambda _t: None,
        ControlFromPoint=_from_point,
        WalkControl=walk or _walk,
    )


@pytest.fixture()
def fake_pyautogui(monkeypatch):
    clicks: list[tuple[int, int]] = []
    presses: list[str] = []

    module = types.SimpleNamespace(
        click=lambda x, y: clicks.append((x, y)),
        press=lambda key: presses.append(key),
    )
    monkeypatch.setitem(sys.modules, "pyautogui", module)
    return clicks, presses


def test_uia_panel_read_box_without_control(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "uiautomation", _fake_uiautomation(None))
    panel = _UiaPricePanel(100, 200, {})
    assert panel.read_box(focus=False) is None


def test_uia_panel_read_box_without_rect_uses_anchor(monkeypatch) -> None:
    ctrl = _Ctrl(text="对手价")

    class _NoRect:
        Name = "对手价"

        @property
        def BoundingRectangle(self):
            raise RuntimeError("没有边框")

    monkeypatch.setitem(sys.modules, "uiautomation", _fake_uiautomation(_NoRect()))
    panel = _UiaPricePanel(100, 200, {})
    box = panel.read_box(focus=False)
    assert box is not None
    assert (box.left, box.top, box.right, box.bottom) == (100, 200, 100, 200)
    assert box.anchor_x == 100

    monkeypatch.setitem(sys.modules, "uiautomation", _fake_uiautomation(ctrl))
    box = _UiaPricePanel(100, 200, {}).read_box(focus=False)
    assert box is not None
    assert (box.left, box.top) == (100, 200)
    assert box.text == "对手价"


def test_uia_panel_open_dropdown_and_nudge(monkeypatch, fake_pyautogui) -> None:
    clicks, _presses = fake_pyautogui
    monkeypatch.setitem(sys.modules, "uiautomation", _fake_uiautomation(_Ctrl()))
    panel = _UiaPricePanel(100, 200, {})
    box = _box("排队价")

    panel.open_dropdown(box)
    panel.nudge_dropdown(box)

    assert clicks[0][0] == box.right - 12
    assert clicks[1] == (box.anchor_x + 46, box.anchor_y)


def test_uia_panel_click_rect_and_close_menu(monkeypatch, fake_pyautogui) -> None:
    clicks, presses = fake_pyautogui
    monkeypatch.setitem(sys.modules, "uiautomation", _fake_uiautomation(_Ctrl()))
    panel = _UiaPricePanel(100, 200, {})

    panel.click_rect((100, 200, 200, 240))
    panel.close_menu()

    assert clicks == [(150, 220)]
    assert presses == ["esc"]


def test_uia_panel_list_menu_items_collects_and_stops(monkeypatch) -> None:
    child = _Ctrl(text="对手价", rect=_Rect())
    child._parent = False
    parent = _Ctrl(children=[child])
    top = _Ctrl(text="别的字")
    top._parent = parent

    monkeypatch.setitem(
        sys.modules, "uiautomation", _fake_uiautomation(top)
    )
    panel = _UiaPricePanel(100, 200, {})
    box = _box("排队价", left=90, top=200)

    items = panel.list_menu_items(box)

    assert ("对手价", (100, 200, 220, 222)) in items
    # 同一个边框只收一次
    assert len(items) == 1


def test_uia_panel_list_menu_items_without_box(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "uiautomation", _fake_uiautomation(None))
    assert _UiaPricePanel(100, 200, {}).list_menu_items() == []


def test_uia_panel_collect_opponent_skips_duplicates(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "uiautomation", _fake_uiautomation(_Ctrl()))
    panel = _UiaPricePanel(100, 200, {})
    found: list[tuple[str, tuple[int, int, int, int]]] = []
    seen: set[tuple[int, int, int, int]] = set()

    panel._collect_opponent(_Ctrl(text="排队价"), found, seen)
    panel._collect_opponent(_Ctrl(text="对手价"), found, seen)
    panel._collect_opponent(_Ctrl(text="对手价"), found, seen)

    assert found == [("对手价", (100, 200, 220, 222))]
    assert seen == {(100, 200, 220, 222)}


def test_uia_panel_focus_returns_without_trade_window(monkeypatch) -> None:
    import src.login.app_login as app_login
    import src.login.ths_login as ths_login

    class _Manager:
        def __init__(self, _cfg):
            pass

        def find_windows(self):
            return [SimpleNamespace(title="同花顺期货通")]

    monkeypatch.setattr(app_login, "AppLoginManager", _Manager)
    monkeypatch.setattr(ths_login, "looks_like_order_window", lambda _t: False)
    panel = _UiaPricePanel(100, 200, {})
    panel._focus()  # 找不到下单窗口就直接返回


def test_uia_panel_focus_without_hwnd(monkeypatch) -> None:
    import src.login.app_login as app_login
    import src.login.ths_login as ths_login

    class _Win:
        title = "下单"

    class _Manager:
        def __init__(self, _cfg):
            pass

        def find_windows(self):
            return [_Win()]

    forced: list[int] = []
    monkeypatch.setattr(app_login, "AppLoginManager", _Manager)
    monkeypatch.setattr(ths_login, "looks_like_order_window", lambda _t: True)
    monkeypatch.setattr(app_login, "force_foreground", forced.append)

    _UiaPricePanel(100, 200, {})._focus()

    assert forced == []


def test_uia_panel_focus_activates_other_window(monkeypatch) -> None:
    import src.login.app_login as app_login
    import src.login.ths_login as ths_login

    class _Win:
        title = "下单"
        _hWnd = 4321

    class _Manager:
        def __init__(self, _cfg):
            pass

        def find_windows(self):
            return [_Win()]

    forced: list[int] = []
    monkeypatch.setattr(app_login, "AppLoginManager", _Manager)
    monkeypatch.setattr(ths_login, "looks_like_order_window", lambda _t: True)
    monkeypatch.setattr(app_login, "force_foreground", forced.append)
    monkeypatch.setattr(price_mode.time, "sleep", lambda _s: None)

    class _User32:
        @staticmethod
        def GetForegroundWindow():
            return 1111

    monkeypatch.setitem(
        sys.modules,
        "ctypes",
        types.SimpleNamespace(windll=types.SimpleNamespace(user32=_User32())),
    )

    _UiaPricePanel(100, 200, {})._focus()

    assert forced == [4321]


def test_uia_panel_focus_skips_when_already_foreground(monkeypatch) -> None:
    import src.login.app_login as app_login
    import src.login.ths_login as ths_login

    class _Win:
        title = "下单"
        _hWnd = 4321

    class _Manager:
        def __init__(self, _cfg):
            pass

        def find_windows(self):
            return [_Win()]

    called: list[int] = []
    monkeypatch.setattr(app_login, "AppLoginManager", _Manager)
    monkeypatch.setattr(ths_login, "looks_like_order_window", lambda _t: True)
    monkeypatch.setattr(app_login, "force_foreground", called.append)

    class _User32:
        @staticmethod
        def GetForegroundWindow():
            return 4321

    fake_ctypes = types.SimpleNamespace(windll=types.SimpleNamespace(user32=_User32()))
    monkeypatch.setitem(sys.modules, "ctypes", fake_ctypes)

    _UiaPricePanel(100, 200, {})._focus()
    assert called == []
