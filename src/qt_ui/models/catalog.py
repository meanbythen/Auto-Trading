"""下拉框数据源：策略引擎与周期。配置页、回测页共用。"""

from __future__ import annotations

from PySide6.QtWidgets import QComboBox

from src.data.periods import PERIOD_MENU, canonical_period, period_label


def engine_choices() -> list[tuple[str, str]]:
    """返回 [(中文名, 引擎代码)]；规则策略目录缺失时只用内置引擎。"""
    try:
        from src.ui.app_common import register_rule_engines

        register_rule_engines()
    except Exception:  # noqa: BLE001 - 规则目录缺失不影响内置策略
        pass
    from src.strategy.factory import engine_label, list_engines

    return [(engine_label(code), code) for code in list_engines()]


def period_combo(code: str) -> QComboBox:
    """周期下拉：允许手填，选项沿用数据层的周期菜单。"""
    combo = QComboBox()
    combo.setEditable(True)
    combo.addItems(PERIOD_MENU)
    label = period_label(code)
    if combo.findText(label) < 0:
        combo.addItem(label)
    combo.setCurrentText(label)
    return combo


def read_period(combo: QComboBox) -> str:
    return canonical_period(combo.currentText())
