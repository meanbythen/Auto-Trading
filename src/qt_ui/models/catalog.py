"""下拉框数据源：策略引擎与周期。配置页、回测页共用。"""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtWidgets import QComboBox, QMenu

from src.data.periods import PERIOD_MENU, canonical_period, period_label


# 用户收藏的自定义周期存这里（全局，不依赖项目路径）
_FAVORITES_PATH = Path.home() / ".autotrading" / "period_favorites.json"


def _load_favorites() -> list[str]:
    """读用户收藏的自定义周期标签（中文）。"""
    try:
        if not _FAVORITES_PATH.exists():
            return []
        data = json.loads(_FAVORITES_PATH.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [str(x) for x in data if isinstance(x, str) and str(x).strip()]
    except Exception:
        pass
    return []


def _save_favorites(labels: list[str]) -> None:
    try:
        _FAVORITES_PATH.parent.mkdir(parents=True, exist_ok=True)
        _FAVORITES_PATH.write_text(
            json.dumps(labels, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass  # 写失败不影响主流程


class PeriodComboBox(QComboBox):
    """可编辑周期下拉 + 右键收藏自定义值。

    列表构成（从上到下）：
      PERIOD_MENU 官方项（1分钟 … 周线）→ 「自定义」 → 用户收藏的自定义项
    用户临时敲的值不会永久进列表（NoInsertPolicy），但可以右键收藏。
    """

    def __init__(self, code: str) -> None:
        super().__init__()
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.NoInsert)

        # 先加官方项
        self.addItems(PERIOD_MENU)

        # 清理旧版本（无 NoInsertPolicy）污染的残留项
        self._favorites: list[str] = _load_favorites()
        self._cleanup_stale_items()

        # 在"自定义"后面插收藏
        idx = self.findText("自定义")
        if idx < 0:
            idx = self.count() - 1
        for fav in self._favorites:
            if self.findText(fav) < 0:
                self.insertItem(idx + 1, fav)
                idx += 1

        # 默认选中
        label = period_label(code)
        if self.findText(label) < 0:
            self.addItem(label)
        self.setCurrentText(label)

    # ── 清理旧残留 ──

    def _cleanup_stale_items(self) -> None:
        """反向遍历：不是官方、也不在收藏里的 → 删。"""
        keeper = set(PERIOD_MENU) | set(self._favorites)
        for i in range(self.count() - 1, -1, -1):
            if self.itemText(i) not in keeper:
                self.removeItem(i)

    # ── 右键收藏 ──

    def contextMenuEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        menu = QMenu(self)

        current = self.currentText().strip()
        eff_code = canonical_period(current)
        eff_label = period_label(eff_code)
        is_official = eff_label in PERIOD_MENU
        is_fav = eff_label in self._favorites

        if is_fav:
            act = menu.addAction(f"★ 取消收藏「{eff_label}」")
            act.triggered.connect(lambda: self._unfavorite(eff_label))
        elif not is_official:
            act = menu.addAction(f"☆ 收藏当前值「{eff_label}」")
            act.triggered.connect(lambda: self._favorite(eff_label))
        else:
            # 官方项不提供收藏菜单
            menu.setEnabled(False)

        if self._favorites:
            menu.addSeparator()
            header = menu.addAction("已收藏的自定义周期：")
            header.setEnabled(False)
            for fav in list(self._favorites):
                sub = menu.addMenu(f"  {fav}")
                sub.addAction("选中").triggered.connect(
                    lambda _=False, f=fav: self.setCurrentText(f)
                )
                sub.addAction("✕ 取消收藏").triggered.connect(
                    lambda _=False, f=fav: self._unfavorite(f)
                )

        menu.exec(event.globalPos())

    def _favorite(self, label: str) -> None:
        if label in self._favorites or label in PERIOD_MENU:
            return
        self._favorites.append(label)
        _save_favorites(self._favorites)
        # UI 里"自定义"后面插进去
        idx = self.findText("自定义")
        self.insertItem(idx + 1 if idx >= 0 else self.count(), label)

    def _unfavorite(self, label: str) -> None:
        if label not in self._favorites:
            return
        self._favorites.remove(label)
        _save_favorites(self._favorites)
        i = self.findText(label)
        if i >= 0:
            self.removeItem(i)


def period_combo(code: str) -> PeriodComboBox:
    """周期下拉（可编辑 + 右键收藏自定义值）。"""
    return PeriodComboBox(code)


def engine_choices() -> list[tuple[str, str]]:
    """返回 [(中文名, 引擎代码)]；内置 + 插件 + 自定义规则统一一条数据源。

    和旧 Tk UI（配置页/回测 tab/优化 tab）、交叉测试页共用同一套 `app_common`
    注册表：`register_rule_engines()` 负责把 `config/rules/*.yaml` 和插件策略
    追加进 `ENGINE_CHOICES` / `ENGINE_LABELS`，所有界面只从这里取，不再各写一份。
    """
    from src.qt_ui.widgets.app_common import ENGINE_CHOICES, ENGINE_LABELS, register_rule_engines

    try:
        register_rule_engines()
    except Exception:  # noqa: BLE001 - 规则目录缺失不影响内置策略
        pass
    return [(ENGINE_LABELS.get(code, code), code) for code in ENGINE_CHOICES]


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
        root = cfg.get("_project_root")
        if not root:
            return []
        path = resolve_universe_path(cfg, root)
        symbols, _contracts = parse_universe_rows(read_universe_table(path))
        return [str(item) for item in symbols if str(item).strip()]
    except Exception:  # noqa: BLE001 - 表格缺失或损坏时退回配置里的合约
        return []


def universe_products(cfg: dict | None = None) -> list[str]:
    """品种主力代号列表：从「品种与合约.xlsx」所有行（不管启用与否）去重品种代码，
    转成字母+0 的主力连续格式（LH0, FU0, TA0, HC0, AU0...）。

    仅保留含月份数字的期货合约行（排除期权行，排除单字母品种如 c0/a0）。
    用于 ML 因子 Walk-forward Tab 等需要长历史 K 线的场景。
    表格读不到时退回 5 个常用品种。
    """
    try:
        import re
        from src.risk.universe_table import (
            product_key,
            read_universe_table,
            resolve_universe_path,
        )

        cfg = cfg or {}
        root = cfg.get("_project_root")
        if not root:
            return ["TA0", "HC0", "AU0", "FU0", "LH0"]
        path = resolve_universe_path(cfg, root)
        rows = read_universe_table(path)
        products: set[str] = set()
        for row in rows:
            sym = str(row.get("合约代码") or row.get("symbol") or "").strip()
            if not sym:
                continue
            # 必须含月份数字（是期货合约），跳过品种字母行和期权行
            if not any(ch.isdigit() for ch in sym):
                continue
            instype = str(row.get("instrument_type") or row.get("合约类型") or "").strip()
            if "期权" in instype:
                continue
            # 期权合约代码识别：行权价紧跟 C/P（如 rb2603C3500）
            if re.search(r'[CP]\d{4,}$', sym.upper()):
                continue
            key = product_key(sym)
            if key and key.isalpha() and len(key) >= 2:  # 排除单字母（如 c0, a0）
                products.add(key.lower())
        if not products:
            return ["TA0", "HC0", "AU0", "FU0", "LH0"]
        return sorted(f"{p}0" for p in products)
    except Exception:  # noqa: BLE001
        return ["TA0", "HC0", "AU0", "FU0", "LH0"]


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
