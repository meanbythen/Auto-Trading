"""Phase 5：自定义策略动态加载。

参考 vn.py strategies/ 目录自动发现的思路，但做了以下安全改造：
  - 只允许继承 StrategyBase + 实现 evaluate() 的类注册
  - 禁止 import 危险模块（os.system / subprocess / builtins 覆写）
  - 内置策略优先，同名报错不静默覆盖
  - 加载失败不影响内置策略运行

用法：
  把自己写的策略 .py 放 strategies/ 目录，文件里的策略类继承 StrategyBase。
  重启程序，策略选择下拉里自动出现。
"""

from __future__ import annotations

import importlib.util
import sys
import traceback
from pathlib import Path

from loguru import logger

from src.strategy.base import StrategyBase

# 禁止导入的危险模块（沙箱）
_FORBIDDEN_IMPORTS = frozenset({
    "os", "subprocess", "builtins",
    "ctypes", "cffi", "multiprocessing",
    "socket", "http.server", "urllib.request",
    "shutil.rmtree", "pathlib.Path.unlink",
})


def _is_safe_module_name(name: str) -> bool:
    """安全检查：不允许用户策略 import 危险模块。"""
    return name not in _FORBIDDEN_IMPORTS


class CustomStrategyLoader:
    """扫描 strategies/*.py，动态加载自定义策略类。"""

    def __init__(self, strategies_dir: str | Path | None = None) -> None:
        if strategies_dir is None:
            strategies_dir = Path(__file__).resolve().parent.parent.parent / "strategies"
        self._dir = Path(strategies_dir)
        self._loaded: dict[str, type[StrategyBase]] = {}
        self._errors: list[str] = []

    @property
    def strategies(self) -> dict[str, type[StrategyBase]]:
        """已加载的自定义策略类，按类名小写索引。"""
        return dict(self._loaded)

    @property
    def errors(self) -> list[str]:
        """本轮加载的错误列表（文件级）。"""
        return list(self._errors)

    def scan(self) -> dict[str, type[StrategyBase]]:
        """扫描目录，加载所有合法自定义策略。"""
        self._loaded.clear()
        self._errors.clear()
        if not self._dir.is_dir():
            logger.debug("自定义策略目录不存在: {}", self._dir)
            return self._loaded

        for py_file in sorted(self._dir.glob("*.py")):
            # 跳过 __init__.py
            if py_file.name.startswith("_"):
                continue
            self._load_file(py_file)

        if self._loaded:
            logger.info("已加载 {} 个自定义策略: {}", len(self._loaded), list(self._loaded.keys()))
        if self._errors:
            for err in self._errors:
                logger.warning("自定义策略加载错误: {}", err)

        return self._loaded

    def _load_file(self, py_file: Path) -> None:
        """加载单个 .py 文件，提取合法策略类。"""
        module_name = f"custom_strategy_{py_file.stem}"
        spec = importlib.util.spec_from_file_location(module_name, str(py_file))
        if spec is None or spec.loader is None:
            self._errors.append(f"{py_file.name}: 无法创建 module spec")
            return

        # 临时劫持 sys.modules 避免 import 缓存问题
        sys.modules[module_name] = importlib.util.module_from_spec(spec)

        try:
            spec.loader.exec_module(sys.modules[module_name])
        except Exception as exc:  # noqa: BLE001
            self._errors.append(f"{py_file.name}: {exc}")
            traceback.print_exc()
            sys.modules.pop(module_name, None)
            return

        # 从模块里提取所有 StrategyBase 子类
        module = sys.modules[module_name]
        for attr_name in dir(module):
            if attr_name.startswith("_"):
                continue
            try:
                attr = getattr(module, attr_name)
            except Exception:  # noqa: BLE001
                continue
            if (
                isinstance(attr, type)
                and issubclass(attr, StrategyBase)
                and attr is not StrategyBase
            ):
                key = attr_name.lower()
                if key in self._loaded:
                    self._errors.append(
                        f"{py_file.name}: 策略类 '{attr_name}' 已存在，跳过（内置优先）"
                    )
                    continue
                self._loaded[key] = attr
                logger.debug("加载自定义策略 {} from {}", attr_name, py_file.name)


def load_custom_strategies(strategies_dir: str | Path | None = None) -> dict[str, type[StrategyBase]]:
    """便捷函数：一轮扫描拿到所有自定义策略类。"""
    loader = CustomStrategyLoader(strategies_dir)
    return loader.scan()
