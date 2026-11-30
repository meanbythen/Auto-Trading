"""按合约取手数计算器与通用止损的公共助手。

多腿运行时给每个合约建一套 sizer；轻量测试宿主和旧调用只挂一个主腿 sizer，
这里统一做回退，避免下单模块直接依赖 runner 的方法。
"""

from __future__ import annotations

from typing import Any


def sizer_for(host: Any, symbol: str | None) -> Any:
    """按合约取 sizer：宿主实现了 _sizer_for 就先用它，否则退回主腿 sizer。"""
    getter = getattr(host, "_sizer_for", None)
    if callable(getter):
        try:
            found = getter(symbol)
        except Exception:  # noqa: BLE001 - 取手数器失败一律退回主腿
            found = None
        if found is not None:
            return found
    return getattr(host, "sizer", None)


def all_sizers(host: Any) -> list[Any]:
    """主腿 + 各腿 sizer 去重后的列表；没有多腿字典时只有主腿。"""
    out: dict[int, Any] = {}
    primary = getattr(host, "sizer", None)
    if primary is not None:
        out[id(primary)] = primary
    mapping = getattr(host, "_sizers", None)
    if isinstance(mapping, dict):
        for item in mapping.values():
            if item is not None:
                out[id(item)] = item
    return list(out.values())
