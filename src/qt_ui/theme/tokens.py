"""Qt 主题令牌：颜色、字体、圆角与外壳尺寸。

原则和 RetQuant 的 QSS 一致：表面不透明，层级只靠明度差和 1px 细线；
圆角只有卡片 12px、控件 6px、胶囊 10px 三档；数字统一 Consolas。
"""

from __future__ import annotations

from pathlib import Path

# 背景与表面
BG = "#0F1117"
SURFACE_1 = "#151821"
SURFACE_2 = "#1B1F2A"
SURFACE_3 = "#272D3A"
BORDER = "#2A3242"
BORDER_SOFT = "#202635"

# 文字
TEXT = "#EEF4F9"
TEXT_SECONDARY = "#8A94A6"
TEXT_MUTED = "#5F6B7C"

# 强调与状态
ACCENT = "#0A84FF"
ACCENT_HOVER = "#339BFF"
ACCENT_PRESSED = "#0069D9"
ACCENT_SOFT = "#123A66"
ACCENT_TEXT = "#FFFFFF"
OK = "#30D158"
WARN = "#FF9F0A"
DANGER = "#FF453A"
DANGER_BG = "#3A1417"

# 盈亏配色跟国内交易习惯：盈利红、亏损绿；通道正常/故障仍用 OK 绿 / DANGER 红。
PNL_PROFIT = DANGER
PNL_LOSS = OK

# 圆角
RADIUS_CARD = 12
RADIUS_CONTROL = 6
RADIUS_PILL = 10

# 外壳尺寸
SIDEBAR_WIDTH = 188
SIDEBAR_ITEM_HEIGHT = 34
MENUBAR_HEIGHT = 36
STATUSBAR_HEIGHT = 28
PAGE_PADDING = 22

FONT_FAMILY = '"Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Segoe UI", sans-serif'
FONT_MONO = '"Consolas", "Cascadia Mono", monospace'


def qss_vars() -> dict[str, str]:
    """QSS 模板占位符。"""
    return {
        "bg": BG,
        "surface_1": SURFACE_1,
        "surface_2": SURFACE_2,
        "surface_3": SURFACE_3,
        "edge": BORDER,
        "edge_soft": BORDER_SOFT,
        "text": TEXT,
        "text_secondary": TEXT_SECONDARY,
        "text_muted": TEXT_MUTED,
        "accent": ACCENT,
        "accent_hover": ACCENT_HOVER,
        "accent_pressed": ACCENT_PRESSED,
        "accent_soft": ACCENT_SOFT,
        "accent_text": ACCENT_TEXT,
        "ok": OK,
        "warn": WARN,
        "danger": DANGER,
        "danger_bg": DANGER_BG,
        "radius_card": str(RADIUS_CARD),
        "radius_control": str(RADIUS_CONTROL),
        "radius_pill": str(RADIUS_PILL),
        "font": FONT_FAMILY,
        "font_mono": FONT_MONO,
        "sidebar_width": str(SIDEBAR_WIDTH),
        "item_height": str(SIDEBAR_ITEM_HEIGHT),
        "menubar_height": str(MENUBAR_HEIGHT),
        "statusbar_height": str(STATUSBAR_HEIGHT),
        # 下拉框右侧的箭头图。QSS 里的相对路径按进程工作目录解析，不稳；这里直接给绝对路径。
        "icon_chevron_down": Path(__file__).with_name("chevron_down.svg").as_posix(),
    }
