"""CTP 合约代码与交易所映射。纯函数，供生产链路和独立仿真柜台共用。

郑商所在柜台是「品种 + 3 位年月」（SH703），程序、品种表和回测用 4 位（SH2703）。
转换只发生在这里：出去用 ctp_instrument_id 改短，回来用 program_symbol 改长。
"""

from __future__ import annotations

from datetime import date

# 品种归属表和行情、期权解析共用一份，避免三处各写一份后对不上。
from src.domain.exchanges import EXCHANGE_BY_PRODUCT as _CTP_EXCHANGE_BY_PRODUCT


def product_code(symbol: str) -> str:
    """bu2612 -> bu，c2511 -> c，cu2601 -> cu。"""
    text = str(symbol or "").strip().lower()
    end = 0
    while end < len(text) and text[end].isalpha():
        end += 1
    return text[:end]


def program_symbol(symbol: str, *, as_of: date | None = None) -> str:
    """把柜台代码收成程序内部代码。郑商所 3 位年月补成 4 位，其它交易所只改大小写。

    SH703 → SH2703，SA2701 保持 SA2701，fu2703 保持小写。
    期权同样按当天年份补年月：2026 年 AP703C4400 → AP2703C4400，2030 年 AP003C4400 → AP3003C4400。
    上期所、大商所、中金所年月本来就是 4 位。
    年份按交割月规则补：已经过去超过 5 年的个位，算到下一个十年。
    """
    text = str(symbol or "").strip()
    if not text:
        return ""
    from src.domain.options import is_option, normalize_option_code, parse_option_symbol

    if is_option(text):
        parsed = parse_option_symbol(text, as_of=as_of)
        if parsed is None or parsed.exchange != "CZCE":
            return normalize_option_code(text)
        number = float(parsed.strike)
        strike = str(int(number)) if number == int(number) else f"{number:g}"
        # 解析时已经把 3 位年月补成 4 位，这里按程序的写法拼回去。
        return f"{parsed.product.upper()}{parsed.month}{parsed.kind}{strike}"

    exchange = ctp_exchange_id(text)
    if exchange == "CZCE":
        from src.risk.delivery import parse_contract_month

        month = parse_contract_month(text, as_of)
        if month is not None:
            letters, year, mon = month
            return f"{letters.upper()}{year % 100:02d}{mon:02d}"
        return text.upper()
    if exchange == "CFFEX":
        return text.upper()
    if exchange:
        return text.lower()
    return text


def symbol_key(symbol: str) -> str:
    """比对用的合约键。郑商所三位和四位收成同一个小写的四位代码。"""
    return program_symbol(symbol).strip().lower()


# 郑商所、中金所的合约代码必须大写。上期所、能源中心、大商所、广期所必须小写。


def ctp_exchange_id(symbol: str) -> str:
    """bu2612 -> SHFE，SA2701 -> CZCE。不认识的品种留空。"""
    return _CTP_EXCHANGE_BY_PRODUCT.get(product_code(symbol).upper(), "")


def ctp_instrument_id(symbol: str, *, as_of: date | None = None) -> str:
    """发给柜台的合约代码。郑商所四位年月改成三位，并按交易所改大小写。

    SH2703 → SH703，SH703 仍是 SH703。上期所、大商所保持小写四位。
    期权不能整串大写或小写：上期所/大商所的品种小写、C/P 大写，
    郑商所/中金所整串大写，大商所/广期所/中金所还带连字符。
    郑商所期权年月同样改成三位：SR2605C6000 → SR605C6000。
    """
    text = str(symbol or "").strip()
    if not text:
        return ""
    from src.domain.options import is_option, normalize_option_code

    if is_option(text):
        return normalize_option_code(text)
    exchange = ctp_exchange_id(text)
    if exchange == "CZCE":
        from src.risk.delivery import parse_contract_month

        month = parse_contract_month(text, as_of)
        if month is not None:
            letters, year, mon = month
            # 柜台只要年份的个位：2027 年 3 月写成 703。
            return f"{letters.upper()}{year % 10}{mon:02d}"
        return text.upper()
    if exchange == "CFFEX":
        return text.upper()
    if exchange:
        return text.lower()
    return text.lower()
