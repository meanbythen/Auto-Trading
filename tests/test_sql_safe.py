"""测试 src/data/sql_safe.py 白名单校验。"""

from __future__ import annotations

import pytest

from src.data.sql_safe import (
    validate_column_name,
    validate_table_name,
)


# ---- 表名校验 ----

def test_validate_table_name_accepts_known() -> None:
    assert validate_table_name("fills") == "fills"
    assert validate_table_name("bars") == "bars"
    assert validate_table_name("accounts") == "accounts"
    assert validate_table_name("signals") == "signals"


def test_validate_table_name_accepts_tick_pattern() -> None:
    assert validate_table_name("tick_fu2703") == "tick_fu2703"
    assert validate_table_name("tick_lh2701") == "tick_lh2701"


def test_validate_table_name_accepts_vnpy_old() -> None:
    assert validate_table_name("dbtickdata") == "dbtickdata"


def test_validate_table_name_rejects_empty() -> None:
    with pytest.raises(ValueError, match="不能为空"):
        validate_table_name("")
    with pytest.raises(ValueError, match="不能为空"):
        validate_table_name(None)  # type: ignore[arg-type]


def test_validate_table_name_rejects_unknown() -> None:
    with pytest.raises(ValueError, match="不在白名单"):
        validate_table_name("users; DROP TABLE fills")
    with pytest.raises(ValueError, match="不在白名单"):
        validate_table_name("orders__1")  # orders 在白名单，orders__1 不在
    with pytest.raises(ValueError, match="不在白名单"):
        validate_table_name("tick_")  # 后面没内容，不匹配


# ---- 列名校验 ----

def test_validate_column_name_accepts_known() -> None:
    assert validate_column_name("symbol") == "symbol"
    assert validate_column_name("price") == "price"
    assert validate_column_name("last_price") == "last_price"
    assert validate_column_name("created_at") == "created_at"


def test_validate_column_name_rejects_empty() -> None:
    with pytest.raises(ValueError, match="不能为空"):
        validate_column_name("")
    with pytest.raises(ValueError, match="不能为空"):
        validate_column_name(None)  # type: ignore[arg-type]


def test_validate_column_name_rejects_unknown() -> None:
    with pytest.raises(ValueError, match="不在白名单"):
        validate_column_name("password; DROP")
    with pytest.raises(ValueError, match="不在白名单"):
        validate_column_name("123_bad_col")
