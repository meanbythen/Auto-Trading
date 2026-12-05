"""BaseDatafeed / DatafeedRouter 契约测试。

断言 KlineProvider（BaseDatafeed 的完整实现）满足统一抽象层。
断言 DatafeedRouter 回退链路行为正确。
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pandas as pd
import pytest

from src.data.datafeed import BaseDatafeed, DatafeedResult, DatafeedRouter
from src.data.kline import KlineProvider


def _cfg(tmp_path, source: str = "demo") -> dict[str, Any]:
    return {
        "_project_root": tmp_path,
        "data": {"source": source, "fallback_source": "akshare"},
    }


# ── KlineProvider 必须是 BaseDatafeed 的具体实现 ──────────


def test_kline_provider_is_base_datafeed(tmp_path) -> None:
    """KlineProvider 必须继承 BaseDatafeed。"""
    p = KlineProvider(_cfg(tmp_path))
    assert isinstance(p, BaseDatafeed)
    # 能实例化说明抽象方法都已实现（BaseDatafeed 只有 fetch 是 abstractmethod）
    # 不检查 ABC——所有继承 ABC 的类 isinstance(..., ABC) 都是 True


def test_base_datafeed_fetch_signature_matches_kline_provider(tmp_path) -> None:
    """BaseDatafeed.fetch() 和 KlineProvider.fetch() 签名必须一致（参数名/关键字全匹配）。"""
    import inspect

    base_sig = inspect.signature(BaseDatafeed.fetch)
    kline_sig = inspect.signature(KlineProvider.fetch)

    # 参数名必须一致（self 不算）
    base_params = [p for p in base_sig.parameters if p != "self"]
    kline_params = [p for p in kline_sig.parameters if p != "self"]
    assert base_params == kline_params, f"BaseDatafeed.fetch 参数 {base_params} != KlineProvider.fetch 参数 {kline_params}"


# ── fetch() 必须返回合法 DataFrame ───────────────────────


def test_fetch_returns_dataframe_with_ohlcv(tmp_path) -> None:
    """fetch() 返回 DataFrame 必须有 open/high/low/close/volume 列，索引为 datetime。"""
    p = KlineProvider(_cfg(tmp_path, source="demo"))
    df = p.fetch("bu2612", "15", max_bars=50)

    assert isinstance(df, pd.DataFrame)
    assert len(df) > 0
    for col in ("open", "high", "low", "close", "volume"):
        assert col in df.columns, f"缺少列 {col}"
    assert isinstance(df.index, pd.DatetimeIndex)


def test_fetch_must_market_health_attrs(tmp_path) -> None:
    """fetch() 返回的 DataFrame 必须挂 market_health attrs。"""
    p = KlineProvider(_cfg(tmp_path, source="demo"))
    df = p.fetch("bu2612", "15", max_bars=50)
    health = df.attrs.get("market_health")
    assert isinstance(health, dict)
    assert "source" in health
    assert "status" in health
    assert health["source"] == "demo"


# ── DatafeedRouter 基础行为 ─────────────────────────────


def test_router_first_source_success_returns_plain_frame() -> None:
    """Router 主源成功时直接返回，不挂额外 attrs。"""
    good = MagicMock(spec=BaseDatafeed)
    good.fetch.return_value = pd.DataFrame(
        {"open": [100.0], "high": [101.0], "low": [99.0], "close": [100.5], "volume": [10]},
        index=pd.DatetimeIndex(["2026-01-01 15:00"]),
    )
    router = DatafeedRouter([(good, "primary", True)])

    df = router.fetch("bu", "5")
    assert df is not None
    assert "fallback_from" not in df.attrs  # 没有回退
    assert "fallback_reason" not in df.attrs


def test_router_fallback_when_first_raises() -> None:
    """Router 主源抛异常时自动跳备源，返回的表挂上 fallback attrs。"""
    bad = MagicMock(spec=BaseDatafeed)
    bad.fetch.side_effect = RuntimeError("主源挂了")
    good = MagicMock(spec=BaseDatafeed)
    good.fetch.return_value = pd.DataFrame(
        {"open": [100.0], "high": [101.0], "low": [99.0], "close": [100.5], "volume": [10]},
        index=pd.DatetimeIndex(["2026-01-01 15:00"]),
    )

    router = DatafeedRouter([
        (bad, "primary", True),
        (good, "backup", True),
    ])

    df = router.fetch("bu", "5")
    assert df is not None
    assert df.attrs["fallback_from"] == "primary"
    assert "主源挂了" in df.attrs["fallback_reason"]
    assert df.attrs["source"] == "backup"
    assert df.attrs["allow_entry"] is True


def test_router_all_sources_fail_returns_none() -> None:
    """Router 所有源都挂了，返回 None 不抛异常。"""
    bad1 = MagicMock(spec=BaseDatafeed)
    bad1.fetch.side_effect = RuntimeError("源1挂了")
    bad2 = MagicMock(spec=BaseDatafeed)
    bad2.fetch.side_effect = RuntimeError("源2挂了")

    router = DatafeedRouter([
        (bad1, "a", True),
        (bad2, "b", False),
    ])

    df = router.fetch("bu", "5")
    assert df is None


def test_router_with_fallback_from_explicit_attrs() -> None:
    """Router 被上层以 fallback_from 调用（即使只有一个候选源），返回表也挂完整 attrs。"""
    good = MagicMock(spec=BaseDatafeed)
    good.fetch.return_value = pd.DataFrame(
        {"open": [100.0], "high": [101.0], "low": [99.0], "close": [100.5], "volume": [10]},
        index=pd.DatetimeIndex(["2026-01-01 15:00"]),
    )
    router = DatafeedRouter([(good, "akshare", True)])

    df = router.fetch("bu", "5", fallback_from="tq", fallback_reason="天勤账号过期")
    assert df is not None
    assert df.attrs["fallback_from"] == "tq"
    assert df.attrs["fallback_reason"] == "天勤账号过期"
    assert df.attrs["source"] == "akshare"
    assert df.attrs["allow_entry"] is True


def test_router_allows_entry_respected() -> None:
    """备源 allow_entry=False 必须如实挂在返回 attrs 上。"""
    bad = MagicMock(spec=BaseDatafeed)
    bad.fetch.side_effect = RuntimeError("挂了")
    good = MagicMock(spec=BaseDatafeed)
    good.fetch.return_value = pd.DataFrame(
        {"open": [100.0], "high": [101.0], "low": [99.0], "close": [100.5], "volume": [10]},
        index=pd.DatetimeIndex(["2026-01-01 15:00"]),
    )

    router = DatafeedRouter([
        (bad, "tq", True),
        (good, "akshare", False),  # 备源禁止开仓
    ])

    df = router.fetch("bu", "5")
    assert df is not None
    assert df.attrs["allow_entry"] is False


# ── DatafeedResult 是纯内部结构体 ─────────────────────────


def test_datafeed_result_is_frozen_dataclass() -> None:
    """DatafeedResult 是 frozen dataclass，字段不可变。"""
    import pandas as pd

    df = pd.DataFrame({"c": [1.0]})
    r = DatafeedResult(frame=df, source="demo")
    assert r.frame is df
    assert r.source == "demo"
    assert r.allow_entry is True  # 默认值
    # frozen 检查
    with pytest.raises(Exception):
        r.source = "xxx"
