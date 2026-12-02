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


def universe_symbols(cfg: dict | None = None) -> list[str]:
    """「品种与合约.xlsx」里启用=是的合约；表格读不到时返回空列表。"""
    try:
        from src.risk.universe_table import (
            parse_universe_rows,
            read_universe_table,
            resolve_universe_path,
        )

        cfg = cfg or {}
        # 只有配置带着项目根目录时才读总表；单元测试用临时 cfg 时不去碰真实工作区的表格。
        root = cfg.get("_project_root")
        if not root:
            return []
        path = resolve_universe_path(cfg, root)
        symbols, _contracts = parse_universe_rows(read_universe_table(path))
        return [str(item) for item in symbols if str(item).strip()]
    except Exception:  # noqa: BLE001 - 表格缺失或损坏时退回配置里的合约
        return []


def symbol_combo(
    current: str = "",
    cfg: dict | None = None,
    *,
    extra: list[str] | None = None,
    width: int | None = None,
    placeholder: str = "如 fu2701",
) -> QComboBox:
    """可选可填的合约框：下拉给启用合约，也允许手填表里没有的合约。"""
    combo = QComboBox()
    combo.setEditable(True)
    combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    text = str(current or "").strip()
    items: list[str] = [text] if text else []
    items += [str(item).strip() for item in (extra or []) if str(item).strip()]
    items += universe_symbols(cfg)
    for item in dict.fromkeys(items):
        combo.addItem(item)
    if text:
        combo.setCurrentText(text)
    line = combo.lineEdit()
    if line is not None:
        line.setPlaceholderText(placeholder)
    if width:
        combo.setFixedWidth(width)
    else:
        combo.setMinimumWidth(160)
        combo.setMaximumWidth(240)
    return combo
