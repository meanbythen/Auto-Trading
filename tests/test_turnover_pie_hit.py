"""品种结构环形图命中测试：与绘制同为「从正上顺时针」。"""

from __future__ import annotations

import math

from src.qt_ui.widgets.account_stats import pie_slice_at


def _point(cx: float, cy: float, radius: float, clockwise_from_top_deg: float) -> tuple[float, float]:
    """按「从正上顺时针」角度取环上一点（屏幕坐标）。"""
    # 标准极角（0° 在右、逆时针）= 90° - 顺时针角
    polar = math.radians(90.0 - clockwise_from_top_deg)
    return cx + radius * math.cos(polar), cy - radius * math.sin(polar)


def test_pie_slice_at_hits_middle_of_large_slice() -> None:
    """大块扇形中部应命中第一块，不能只靠外缘缝才能浮窗。"""
    cx, cy, radius, hole = 100.0, 100.0, 80.0, 24.8
    shares = [0.8142, 0.1858]  # lh / fu
    # 第一块约占 0~293°；取顺时针约 120°（偏右下，大块内部）
    px, py = _point(cx, cy, (radius + hole) / 2, 120.0)
    assert pie_slice_at(px, py, cx=cx, cy=cy, radius=radius, hole_r=hole, shares=shares) == 0


def test_pie_slice_at_hits_small_slice() -> None:
    """第二块（约 293°~360°）中部应命中下标 1。"""
    cx, cy, radius, hole = 100.0, 100.0, 80.0, 24.8
    shares = [0.8142, 0.1858]
    px, py = _point(cx, cy, (radius + hole) / 2, 330.0)
    assert pie_slice_at(px, py, cx=cx, cy=cy, radius=radius, hole_r=hole, shares=shares) == 1


def test_pie_slice_at_ignores_hole_and_outside() -> None:
    """中空与环外不应命中。"""
    cx, cy, radius, hole = 100.0, 100.0, 80.0, 24.8
    shares = [0.5, 0.5]
    assert pie_slice_at(cx, cy, cx=cx, cy=cy, radius=radius, hole_r=hole, shares=shares) is None
    assert (
        pie_slice_at(cx + radius + 5, cy, cx=cx, cy=cy, radius=radius, hole_r=hole, shares=shares)
        is None
    )


def test_pie_slice_at_top_boundary_belongs_to_first() -> None:
    """正上方起点归第一块（与 drawPie 从 90° 顺时针起笔一致）。"""
    cx, cy, radius, hole = 100.0, 100.0, 80.0, 24.8
    shares = [0.6, 0.4]
    px, py = _point(cx, cy, (radius + hole) / 2, 0.0)
    assert pie_slice_at(px, py, cx=cx, cy=cy, radius=radius, hole_r=hole, shares=shares) == 0
