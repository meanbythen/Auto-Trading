"""关注列表输入：期权代码不能被「字母+数字」的期货校验挡住。"""

from __future__ import annotations

import pytest

from src.ui.config_support import parse_watch_symbol_input


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("rb2703C3000", "rb2703C3000"),
        ("SHFE.rb2703C3000", "rb2703C3000"),
        ("m2701-C-3000", "m2701-C-3000"),
        ("SR605C6000", "SR605C6000"),
        ("bu2612", "bu2612"),
    ],
)
def test_option_and_futures_symbols_are_accepted(raw: str, expected: str) -> None:
    symbol, error = parse_watch_symbol_input(raw)
    assert error == ""
    assert symbol == expected


@pytest.mark.parametrize("raw", ["", "   ", "bu", "螺纹钢"])
def test_incomplete_symbols_are_rejected(raw: str) -> None:
    symbol, error = parse_watch_symbol_input(raw)
    assert symbol == ""
    assert error
