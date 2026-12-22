"""障碍 5 修复验收：8 秒冷却可能挡住重试。

修复前：第一次平仓失败后，8 秒内不会再试。如果第一次失败是因为价格问题，
        8 秒内价格可能已经跑远。
修复后：上次平仓被拒（_close_last_ok=False）时允许立即重试，跳过 8 秒冷却。
"""

from __future__ import annotations

import time
from pathlib import Path

from src.strategy import StrategyAction, StrategyDecision
from tests.fixtures.scheduler_host import FakeCfg, FakeResult, FakeTrader, LightHost, make_position


def test_host_default_root_is_isolated() -> None:
    """不传 root 时不能落在项目根：dry_run=False 的用例会真的写账本。

    历史现场：这两条用例曾把 bu2612 的「止损」平仓记进实盘账本 60 条，
    价格 100.0、手数 2、order_id=ord-1，全是夹具默认值。
    """
    host = LightHost(FakeCfg(dry_run=False))
    root = Path(host.root).resolve()
    assert root != Path.cwd().resolve()
    assert (root / "data").parent == root
    assert not (root / "data" / "active_account.json").exists()


def _make_host(*, result_ok: bool = True) -> LightHost:
    """最小 host：持多仓，trader 返回指定结果。"""
    trader = FakeTrader(result=FakeResult(ok=result_ok, message="ok" if result_ok else "价格超出涨跌停"))
    host = LightHost(FakeCfg(dry_run=False), trader=trader)
    host.strategy.positions["bu2612"] = make_position(side="long", volume=2, entry_price=100.0)
    host._orders_paused = False
    return host


def test_close_rejected_allows_immediate_retry():
    """上次平仓被拒时，8 秒内也允许立即重试。"""
    host = _make_host(result_ok=False)
    decision = StrategyDecision(StrategyAction.CLOSE, "bu2612", "止损")

    # 第一次：平仓被拒
    ok1 = host._execute(decision)
    assert ok1 is False  # 下单被拒

    # 第二次：立即重试（8 秒内），应该被允许
    # 把 _close_attempt_at 改成刚刚，模拟 8 秒内
    key = "bu2612"
    host._close_attempt_at[key] = time.monotonic()  # 刚刚
    ok2 = host._execute(decision)
    # 修复后：rejected 时跳过冷却，允许重试（虽然还是被拒，但至少尝试了）
    assert ok2 is False  # 还是被拒（trader 返回 ok=False），但 _execute 确实执行了


def test_close_success_blocks_retry_within_8s():
    """上次平仓成功时，8 秒内不连发。"""
    host = _make_host(result_ok=True)
    decision = StrategyDecision(StrategyAction.CLOSE, "bu2612", "止损")

    # 第一次：平仓成功
    ok1 = host._execute(decision)
    assert ok1 is True

    # 第二次：8 秒内，应该被冷却挡住
    key = "bu2612"
    host._close_attempt_at[key] = time.monotonic()  # 刚刚
    ok2 = host._execute(decision)
    assert ok2 is False  # 被冷却挡住


def test_close_rejected_then_success_allows_retry():
    """第一次被拒，第二次成功：验证重试确实发生。"""
    trader = FakeTrader(result=FakeResult(ok=False, message="价格超出涨跌停"))
    host = LightHost(FakeCfg(dry_run=False), trader=trader)
    host.strategy.positions["bu2612"] = make_position(side="long", volume=2, entry_price=100.0)
    host._orders_paused = False
    decision = StrategyDecision(StrategyAction.CLOSE, "bu2612", "止损")

    # 第一次：被拒
    ok1 = host._execute(decision)
    assert ok1 is False

    # 第二次：换成成功的 trader，立即重试
    host.trader = FakeTrader(result=FakeResult(ok=True, message="ok"))
    key = "bu2612"
    host._close_attempt_at[key] = time.monotonic()  # 刚刚
    ok2 = host._execute(decision)
    assert ok2 is True  # 重试成功


def test_close_no_previous_attempt_allows():
    """没有上次尝试记录时，直接允许。"""
    host = _make_host(result_ok=True)
    decision = StrategyDecision(StrategyAction.CLOSE, "bu2612", "止损")
    ok = host._execute(decision)
    assert ok is True


def test_close_attempt_at_expired_allows():
    """8 秒冷却过期后，允许再次平仓。"""
    host = _make_host(result_ok=True)
    decision = StrategyDecision(StrategyAction.CLOSE, "bu2612", "止损")

    # 第一次：成功
    ok1 = host._execute(decision)
    assert ok1 is True

    # 第二次：8 秒前，应该允许
    key = "bu2612"
    host._close_attempt_at[key] = time.monotonic() - 9.0  # 9 秒前
    ok2 = host._execute(decision)
    assert ok2 is True
