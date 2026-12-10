"""策略研究在新界面上是左侧各自一页，不再套旧版二级页签。

旧的 CustomTkinter 外壳已经删掉。这里核对新窗口里这些页都在、
切走再切回来还是同一个页面（填写不会丢），点进交叉测试会刷新。
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# 和主窗口导航一致：键是页面 id，值是人看到的标题。
RESEARCH_PAGES = {
    "research_pipeline": "全流程优化",
    "research_backtest": "历史回测",
    "research_portfolio": "组合回测",
    "research_cross": "交叉测试",
    "research_optimize": "策略优化",
    "research_review": "复盘",
    "research_factor": "因子挖掘",
}

_CFG = {
    "data": {"source": "akshare"},
    "schedule": {"scan_interval_sec": 30, "trading_sessions": [["09:00", "15:00"]]},
    "trade": {"symbol": "fu2701", "volume": 1},
    "risk": {"capital": 100_000, "sizing_mode": "fixed"},
    "strategy": {"engine": "ema_swing", "timeframe": "15", "symbols": ["fu2701", "lh2703"]},
}


def _window(qapp, tmp_path):
    """建一个不连柜台的主窗口。qapp 用来保住 Qt 应用，避免窗口被提前收掉。"""
    del qapp
    from src.qt_ui.app import MainWindow
    from src.qt_ui.context import AppContext

    return MainWindow(AppContext(root=tmp_path, cfg=_CFG))


def test_each_research_page_is_its_own_screen(qapp, tmp_path) -> None:
    """每一项研究都是独立页面，标题跟着左侧点的那一项走。"""
    window = _window(qapp, tmp_path)
    for key, title in RESEARCH_PAGES.items():
        window.navigate(key)
        assert window.stack.currentWidget() is window._pages[key]
        assert window.page_title.text() == title


def test_research_page_keeps_what_you_typed(qapp, tmp_path) -> None:
    """切到运行再切回来，还是原来那一页，不会把填过的内容拆掉重建。"""
    window = _window(qapp, tmp_path)
    window.navigate("research_backtest")
    page = window._pages["research_backtest"]
    page._kept_for_test = "还在"
    window.navigate("run")
    window.navigate("research_backtest")
    assert window._pages["research_backtest"] is page
    assert page._kept_for_test == "还在"


def test_opening_cross_test_refreshes_and_other_pages_do_not(qapp, tmp_path) -> None:
    """只有点进交叉测试才刷新它的名单。点到策略优化不会把交叉测试再刷一遍。"""
    window = _window(qapp, tmp_path)
    calls: list[str] = []
    page = window._pages["research_cross"]
    original = page.on_show

    def _wrapped() -> None:
        calls.append("cross")
        original()

    page.on_show = _wrapped
    window.navigate("research_cross")
    assert calls == ["cross"]
    window.navigate("research_optimize")
    assert calls == ["cross"]


def _page_context(page):
    """有的研究页自己拿着上下文，有的包在 panel 里。两边都要是主窗口那一份。"""
    if hasattr(page, "context"):
        return page.context
    panel = getattr(page, "panel", None)
    if panel is not None and hasattr(panel, "context"):
        return panel.context
    raise AssertionError(f"{type(page).__name__} 没有上下文")


def test_research_pages_share_the_watch_list(qapp, tmp_path) -> None:
    """回测、优化、复盘、因子挖掘看的是同一份关注品种，不各记各的。"""
    window = _window(qapp, tmp_path)
    symbols = ["fu2701", "lh2703"]
    for key in ("research_backtest", "research_optimize", "research_review", "research_factor"):
        context = _page_context(window._pages[key])
        assert list(context.cfg["strategy"]["symbols"]) == symbols
        assert context is window.context
