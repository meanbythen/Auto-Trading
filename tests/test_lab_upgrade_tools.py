"""64.8.0 研究工具的行为测试。

这些函数默认不参与开仓。波动预算只有开关打开才进手数计算。测试只确认：
噪声和样本不足不会被标成研究候选；单品种预算不削减；未知订单状态不算已结束。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.backtest.experiment import new_experiment, study_fields
from src.research.factor_scorecard import (
    build_scorecard_notes,
    factor_scorecard,
    format_scorecard_section,
    preserve_scan_verdict,
)
from src.risk.margin_budget import inverse_vol_budget
from src.trader.ctp_display import order_status_caption
from src.trader.ctp_logic import TrackedOrder, apply_order_report
from src.trader.order_status import is_closed, to_canonical


def test_noise_factor_is_not_a_candidate() -> None:
    """常数因子没有秩相关，不能标成研究候选，并且必须声明用了未来收益。"""
    index = pd.date_range("2024-01-01", periods=120, freq="D")
    price = pd.Series(np.linspace(100, 130, 120), index=index)
    factor = pd.Series(1.0, index=index)
    report = factor_scorecard(factor, price)
    assert report["uses_future_return"] is True
    assert report["zscore_filter"] is False
    assert report["places_orders"] is False
    assert report["tradable_candidate"] is False


def test_predictive_factor_can_be_marked_for_research_only() -> None:
    """因子如果就是下一根的涨跌，成绩单可以标研究候选，但仍然声明不下单。"""
    index = pd.date_range("2024-01-01", periods=120, freq="D")
    price = pd.Series(100 + np.arange(120) * 0.2, index=index)
    forward = price.pct_change().shift(-1)
    report = factor_scorecard(forward, price, min_obs=30, min_abs_ic=0.03)
    assert report["tradable_candidate"] is True
    assert report["places_orders"] is False
    assert report["periods"]["1"]["spearman_ic"] > 0.5


def test_single_symbol_budget_does_not_reduce() -> None:
    """只有一个品种时占比是 1，接入后也不会把现有手数乘小。"""
    assert inverse_vol_budget({"fu": 0.2}) == {"fu": 1.0}


def test_two_symbol_budget_sums_to_cap_and_favors_calmer_market() -> None:
    """两个品种时，波动小的占比更大，总和不超过上限。"""
    shares = inverse_vol_budget({"calm": 0.1, "wild": 0.4}, cap=0.8)
    assert shares["calm"] > shares["wild"]
    assert abs(sum(shares.values()) - 0.8) < 1e-9


def test_bad_volatility_returns_empty_budget() -> None:
    """波动不是正数时返回空表，调用方应保持原手数。"""
    assert inverse_vol_budget({"fu": 0, "lh": -1}) == {}


class _ScanItem:
    """测试用的扫描条目。只有成绩单会读到的那几个字段。"""

    def __init__(self, verdict: str, factor_id: str = "not_a_factor|h1") -> None:
        self.id = factor_id
        self.title = "测试因子"
        self.verdict = verdict
        self.symbols = ["fu"]
        self.details: dict = {}


def test_scorecard_candidate_does_not_change_scan_verdict() -> None:
    """成绩单把自己标成研究候选时，扫描结论仍是原来的观察。"""
    report = {"tradable_candidate": True, "places_orders": False, "uses_future_return": True}
    assert preserve_scan_verdict("observe", report) == "observe"
    assert preserve_scan_verdict("tradable", report) == "tradable"

    index = pd.date_range("2024-01-01", periods=80, freq="D")
    price = pd.Series(100 + np.arange(80) * 0.2, index=index)
    bars = pd.DataFrame(
        {
            "open": price,
            "high": price + 1,
            "low": price - 1,
            "close": price,
            "volume": np.full(80, 1000.0),
        },
        index=index,
    )
    item = _ScanItem("observe", "ret_1|h3")
    notes = build_scorecard_notes([item], {"fu": bars})
    assert item.verdict == "observe"
    assert notes[0]["scan_verdict"] == "observe"
    assert notes[0]["places_orders"] is False
    text = format_scorecard_section(notes)
    assert "用了未来涨跌" in text
    assert "不会下单" in text
    assert "也不改上面的可交易/观察" in text


def test_study_fields_are_copied_from_config() -> None:
    """实验四栏只抄配置，不因为归档而改成交开关的默认值。"""
    cfg = {
        "backtest": {
            "start_date": "2024-01-01",
            "end_date": "2024-06-01",
            "fill_on_next_open": True,
            "slippage_ticks": 2,
            "optimize_holdout_pct": 30,
            "freeze_final_days": 180,
        },
        "contracts": {"fu": {"commission": 4.0, "commission_close": 4.0}},
    }
    study = study_fields(cfg)
    assert study["data_start"] == "2024-01-01"
    assert study["data_end"] == "2024-06-01"
    assert study["fit_start"] == "2024-01-01"
    assert study["fit_end"] == "2024-06-01"
    assert study["fill_on_next_open"] is True
    assert study["slippage_ticks"] == 2
    assert study["commission_per_lot"][0]["open_per_lot"] == 4.0
    manifest = new_experiment("backtest", cfg, details={"hypothesis_id": "h1"})
    assert manifest["details"]["study"]["fill_on_next_open"] is True
    assert manifest["details"]["hypothesis_id"] == "h1"


def test_order_caption_keeps_chinese_and_short_status() -> None:
    """给人看的文字带对照名，柜台短名和「部分成交还没结束」不变。"""
    assert order_status_caption("submitted").startswith("已报")
    assert "Submitted" in order_status_caption("submitted")
    assert order_status_caption("partial").startswith("部分成交")
    assert "PartiallyFilled" in order_status_caption("partial")
    assert order_status_caption("cancelled").startswith("撤单")
    assert order_status_caption("rejected").startswith("拒单")
    assert is_closed("partial") is False

    order = TrackedOrder(
        order_ref="1",
        symbol="fu2701",
        direction="0",
        offset="0",
        volume=2,
        price=3000,
    )
    assert apply_order_report(order, status_code="1", filled=1) == "partial"
    assert order.status == "partial"


def test_existing_order_words_translate_without_closing_partial() -> None:
    """网关现有短名能翻译；部分成交和未知状态都还没结束。"""
    assert to_canonical("submitted") == "Submitted"
    assert to_canonical("partial") == "PartiallyFilled"
    assert to_canonical("filled") == "Filled"
    assert to_canonical("cancelled") == "Cancelled"
    assert to_canonical("rejected") == "Rejected"
    assert to_canonical("something-new") == "Submitted"
    assert is_closed("partial") is False
    assert is_closed("filled") is True
    assert is_closed("something-new") is False
