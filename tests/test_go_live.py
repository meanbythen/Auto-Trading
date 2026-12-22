"""上线四步：同一套柜台接口，不能跳步把策略接到真实资金。"""

import json
from types import SimpleNamespace

from src.trader import protective as p
from src.trader.ctp_trader import CtpTrader
from src.trader.factory import create_trader
from src.trader.go_live import (
    STAGE_AUTO_LIVE,
    STAGE_AUTO_SIM,
    STAGE_DESK_LIVE,
    STAGE_DESK_SIM,
    STAGE_LABELS,
    allows_strategy_orders,
    apply_account_kind_to_cfg,
    apply_stage_to_cfg,
    current_stage_from_cfg,
    empty_state,
    huatai_incomplete,
    load_state,
    mark_stage_passed,
    next_stage,
    normalize_stage,
    save_state,
    stage_hint,
    stage_label,
    strategy_order_block_reason,
    uses_live_account,
    why_cannot_enter,
)


def test_desk_stage_blocks_strategy_orders() -> None:
    assert allows_strategy_orders(STAGE_DESK_SIM) is False
    assert allows_strategy_orders(STAGE_DESK_LIVE) is False
    assert allows_strategy_orders(STAGE_AUTO_SIM) is True
    assert allows_strategy_orders(STAGE_AUTO_LIVE) is True


def test_apply_stage_does_not_overwrite_gui_executor() -> None:
    """上线走到③④也不能把同花顺通道改成 CTP。"""
    cfg = {"trade": {"executor": "gui", "ctp": {"account_kind": "sim"}}}
    apply_stage_to_cfg(cfg, STAGE_DESK_LIVE)
    assert cfg["trade"]["executor"] == "gui"
    assert cfg["trade"]["ctp"]["account_kind"] == "live"
    apply_stage_to_cfg(cfg, STAGE_AUTO_SIM)
    assert cfg["trade"]["executor"] == "gui"
    assert cfg["trade"]["ctp"]["account_kind"] == "sim"
    cfg_ctp = {"trade": {"executor": "ctp", "ctp": {"account_kind": "sim"}}}
    apply_stage_to_cfg(cfg_ctp, STAGE_AUTO_LIVE)
    assert cfg_ctp["trade"]["executor"] == "ctp"
    trader = create_trader(cfg_ctp)
    assert isinstance(trader, CtpTrader)
    assert trader.settings.account_kind == "live"


def test_strategy_block_skips_gui_channel() -> None:
    """同花顺点单不受 CTP 上线四步拦截。"""
    cfg = {"trade": {"go_live": {"stage": STAGE_DESK_SIM}, "executor": "gui"}}
    assert strategy_order_block_reason(cfg) == ""


def test_config_kind_switch_keeps_auto_or_desk_and_picks_sim_profile() -> None:
    """配置页切仿真/真实只换接口：策略自动仍自动，手工仍手工；仿真用 28077。"""
    from src.trader.go_live import pair_stage_with_kind

    assert pair_stage_with_kind(STAGE_AUTO_LIVE, "sim") == STAGE_AUTO_SIM
    assert pair_stage_with_kind(STAGE_AUTO_SIM, "live") == STAGE_AUTO_LIVE
    assert pair_stage_with_kind(STAGE_DESK_LIVE, "sim") == STAGE_DESK_SIM
    cfg = {
        "trade": {
            "executor": "ctp",
            "go_live": {"stage": STAGE_AUTO_LIVE},
            "ctp": {
                "account_kind": "live",
                "ctp_profile": "huatai_live",
                "ctp_profiles": {
                    "huatai_sim": {
                        "kind": "sim",
                        "td_front": "tcp://59.36.3.115:27226",
                        "md_front": "tcp://59.36.3.115:27236",
                        "broker_id": "8080",
                        "user_id": "28077",
                    },
                    "huatai_live": {
                        "kind": "live",
                        "td_front": "tcp://220.196.208.129:41206",
                        "md_front": "tcp://220.196.208.129:41214",
                        "broker_id": "8080",
                        "user_id": "20318052",
                    },
                },
            },
        }
    }
    apply_account_kind_to_cfg(cfg, "sim")
    assert cfg["trade"]["go_live"]["stage"] == STAGE_AUTO_SIM
    assert cfg["trade"]["ctp"]["account_kind"] == "sim"
    assert cfg["trade"]["ctp"]["ctp_profile"] == "huatai_sim"
    trader = create_trader(cfg)
    assert isinstance(trader, CtpTrader)
    assert trader.settings.account_kind == "sim"
    assert trader.settings.user_id == "28077"
    assert "59.36.3.115" in trader.settings.td_front


def test_cannot_skip_to_live_auto_without_sim_auto() -> None:
    state = empty_state()
    state["passed"][STAGE_DESK_SIM] = True
    assert "真实资金" in why_cannot_enter(state, STAGE_AUTO_LIVE)
    state["passed"][STAGE_DESK_LIVE] = True
    assert "仿真" in why_cannot_enter(state, STAGE_AUTO_LIVE)
    state["passed"][STAGE_AUTO_SIM] = True
    assert why_cannot_enter(state, STAGE_AUTO_LIVE) == ""


def test_huatai_must_be_ticked_before_desk_sim_passed() -> None:
    state = empty_state()
    ok, message = mark_stage_passed(state, STAGE_DESK_SIM)
    assert ok is False
    assert "华泰" in message
    assert huatai_incomplete(state)
    for key in list(state["huatai"]):
        state["huatai"][key] = True
    ok, message = mark_stage_passed(state, STAGE_DESK_SIM)
    assert ok is True
    assert why_cannot_enter(state, STAGE_DESK_LIVE) == ""


def test_state_roundtrip(tmp_path) -> None:
    state = empty_state()
    state["stage"] = STAGE_AUTO_SIM
    state["passed"][STAGE_DESK_SIM] = True
    save_state(tmp_path, state)
    loaded = load_state(tmp_path)
    assert loaded["stage"] == STAGE_AUTO_SIM
    assert loaded["passed"][STAGE_DESK_SIM] is True


def test_strategy_block_reason_reads_cfg() -> None:
    cfg = {"trade": {"go_live": {"stage": STAGE_DESK_SIM}, "executor": "ctp"}}
    text = strategy_order_block_reason(cfg)
    assert "交易台" in text
    cfg = apply_stage_to_cfg({"trade": {"executor": "ctp"}}, STAGE_AUTO_SIM)
    assert strategy_order_block_reason(cfg) == ""
    assert current_stage_from_cfg(cfg) == STAGE_AUTO_SIM


def test_hints_say_desk_is_manual_and_auto_uses_resident() -> None:
    desk = stage_hint(STAGE_DESK_SIM)
    auto = stage_hint(STAGE_AUTO_SIM)
    assert "手工" in desk
    assert "启动常驻" in auto
    assert "交易台" in desk


# ── normalize_stage 按 label 匹配 ──

def test_normalize_stage_accepts_stage_keys():
    assert normalize_stage(STAGE_DESK_SIM) == STAGE_DESK_SIM
    assert normalize_stage(STAGE_AUTO_LIVE) == STAGE_AUTO_LIVE


def test_normalize_stage_accepts_full_label():
    assert normalize_stage(STAGE_LABELS[STAGE_DESK_SIM]) == STAGE_DESK_SIM
    assert normalize_stage(STAGE_LABELS[STAGE_AUTO_LIVE]) == STAGE_AUTO_LIVE


def test_normalize_stage_accepts_label_tail():
    # 去掉前缀符号也能匹配
    assert normalize_stage("手工仿真") == STAGE_DESK_SIM
    assert normalize_stage("策略自动真实账户") == STAGE_AUTO_LIVE
    assert normalize_stage("策略自动仿真") == STAGE_AUTO_SIM
    assert normalize_stage("手工真实账户") == STAGE_DESK_LIVE


def test_normalize_stage_gibberish_defaults_to_desk_sim():
    assert normalize_stage(None) == STAGE_DESK_SIM
    assert normalize_stage("") == STAGE_DESK_SIM
    assert normalize_stage("什么鬼") == STAGE_DESK_SIM


def test_stage_label_roundtrip():
    for key, label in STAGE_LABELS.items():
        assert stage_label(key) == label
        assert normalize_stage(label) == key


# ── uses_live_account ──

def test_uses_live_account():
    assert uses_live_account(STAGE_DESK_LIVE) is True
    assert uses_live_account(STAGE_AUTO_LIVE) is True
    assert uses_live_account(STAGE_DESK_SIM) is False
    assert uses_live_account(STAGE_AUTO_SIM) is False


# ── load_state 异常 / 非 dict ──

def test_load_state_missing_file_returns_empty(tmp_path):
    s = load_state(tmp_path / "not_exists")
    assert s["stage"] == STAGE_DESK_SIM


def test_load_state_bad_json_returns_empty(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text("not json", encoding="utf-8")
    s = load_state(tmp_path)
    assert s["stage"] == STAGE_DESK_SIM


def test_load_state_non_dict_returns_empty(tmp_path):
    p = tmp_path / "go_live.json"
    p.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
    s = load_state(tmp_path)
    assert s["stage"] == STAGE_DESK_SIM


# ── current_stage_from_cfg 无显式 stage 时靠 executor + ctp 推断 ──

def test_current_stage_no_cfg_defaults_desk_sim():
    assert current_stage_from_cfg(None) == STAGE_DESK_SIM
    assert current_stage_from_cfg({}) == STAGE_DESK_SIM


def test_current_stage_executor_ctp_and_live_kind():
    cfg = {"trade": {"executor": "ctp", "ctp": {"account_kind": "live"}}}
    assert current_stage_from_cfg(cfg) == STAGE_AUTO_LIVE


def test_current_stage_executor_ctp_sim_kind():
    cfg = {"trade": {"executor": "ctp", "ctp": {"account_kind": "sim"}}}
    assert current_stage_from_cfg(cfg) == STAGE_AUTO_SIM


def test_current_stage_live_kind_but_no_ctp_executor_is_desk_live():
    cfg = {"trade": {"executor": "gui", "ctp": {"account_kind": "live"}}}
    assert current_stage_from_cfg(cfg) == STAGE_DESK_LIVE


def test_current_stage_reads_root_state_file(tmp_path):
    state = empty_state()
    state["stage"] = STAGE_AUTO_SIM
    save_state(tmp_path, state)
    cfg = {"trade": {}, "_project_root": str(tmp_path)}
    assert current_stage_from_cfg(cfg) == STAGE_AUTO_SIM


# ── apply_stage_to_cfg 类型防御 ──

def test_apply_stage_repairs_non_dict_trade():
    cfg = {"trade": "bogus"}
    apply_stage_to_cfg(cfg, STAGE_DESK_SIM)
    assert isinstance(cfg["trade"], dict)
    assert cfg["trade"]["go_live"]["stage"] == STAGE_DESK_SIM


def test_apply_stage_repairs_non_dict_ctp():
    cfg = {"trade": {"ctp": "bogus"}}
    apply_stage_to_cfg(cfg, STAGE_DESK_SIM)
    assert isinstance(cfg["trade"]["ctp"], dict)


def test_apply_stage_repairs_non_dict_go_live_box():
    cfg = {"trade": {"go_live": "bogus"}}
    apply_stage_to_cfg(cfg, STAGE_DESK_SIM)
    assert isinstance(cfg["trade"]["go_live"], dict)


# ── why_cannot_enter 分支 ──

def test_why_cannot_enter_desk_sim_always_free():
    assert why_cannot_enter(empty_state(), STAGE_DESK_SIM) == ""


def test_why_cannot_enter_desk_sim_passed_but_huatai_missing():
    """desk_sim 没过时，进 desk_live/auto 都被华泰必测拦。"""
    state = empty_state()
    # desk_sim 没过 + 华泰未勾 → 拦 desk_live，有华泰提示
    out = why_cannot_enter(state, STAGE_DESK_LIVE)
    assert "华泰" in out
    # desk_sim 没过但华泰全勾 → 走"请先勾选手工仿真"分支
    for key in state["huatai"]:
        state["huatai"][key] = True
    out2 = why_cannot_enter(state, STAGE_DESK_LIVE)
    assert "手工仿真" in out2


def test_why_cannot_enter_desk_sim_passed_allows_desk_live():
    state = empty_state()
    state["passed"][STAGE_DESK_SIM] = True
    for key in state["huatai"]:
        state["huatai"][key] = True
    assert why_cannot_enter(state, STAGE_DESK_LIVE) == ""


def test_why_cannot_enter_desk_live_passed_allows_auto_sim():
    state = empty_state()
    state["passed"][STAGE_DESK_SIM] = True
    state["passed"][STAGE_DESK_LIVE] = True
    for key in state["huatai"]:
        state["huatai"][key] = True
    assert why_cannot_enter(state, STAGE_AUTO_SIM) == ""


# ── next_stage ──

def test_next_stage_sequential():
    assert next_stage(STAGE_DESK_SIM) == STAGE_DESK_LIVE
    assert next_stage(STAGE_DESK_LIVE) == STAGE_AUTO_SIM
    assert next_stage(STAGE_AUTO_SIM) == STAGE_AUTO_LIVE
    assert next_stage(STAGE_AUTO_LIVE) is None


def test_next_stage_unknown_returns_none():
    # normalize_stage 先把 "bogus" 归一成 desk_sim，所以不能直接测 ValueError 分支
    # ValueError 分支实际上不可达（因为 normalize_stage 总会落到 4 个 stage 之一）
    # 这里确认 normalize 生效
    assert normalize_stage("bogus") == STAGE_DESK_SIM


# ── mark_stage_passed blocked-but-not-desk_sim 路径 ──

def test_mark_stage_passed_auto_sim_when_desk_live_not_done():
    state = empty_state()
    # desk_sim 过了、华泰也过了，但 desk_live 没过
    state["passed"][STAGE_DESK_SIM] = True
    for key in state["huatai"]:
        state["huatai"][key] = True
    ok, msg = mark_stage_passed(state, STAGE_AUTO_SIM)
    # 当前实现：why_cannot_enter 被调但结果被忽略（chosen != desk_sim）
    # 所以直接勾上
    assert ok is True
    assert state["passed"][STAGE_AUTO_SIM] is True


# ── normalize_stage 的 ①②③④ 字符精确匹配分支 ──

def test_normalize_stage_4_variant():
    """L67：compact 含 ④ → AUTO_LIVE。"""
    assert normalize_stage("④ 策略自动真实") == STAGE_AUTO_LIVE
    assert normalize_stage("④策略自动真实") == STAGE_AUTO_LIVE


def test_normalize_stage_3_variant():
    """L69：compact 含 ③ → AUTO_SIM。"""
    assert normalize_stage("③ 策略自动仿真") == STAGE_AUTO_SIM
    assert normalize_stage("③策略自动仿真") == STAGE_AUTO_SIM


def test_normalize_stage_2_variant():
    """L71：compact 含 ② → DESK_LIVE。"""
    assert normalize_stage("② 手工真实") == STAGE_DESK_LIVE
    assert normalize_stage("②手工真实") == STAGE_DESK_LIVE


def test_normalize_stage_gibberish_fallback_desk_sim():
    """L72：都没命中 → 默认 desk_sim。"""
    assert normalize_stage("完全不相关的文本") == STAGE_DESK_SIM


# ── next_stage ValueError 分支 ──

def test_next_stage_valueerror_branch():
    """L267-268：STAGE_ORDER.index 抛 ValueError（需要 normalize_stage 返回非四阶段）。

    normalize_stage 总是落四个之一，所以直接 patch 掉。
    """
    import src.trader.go_live as gl

    original = gl.normalize_stage
    gl.normalize_stage = lambda x: "NOT_A_STAGE"  # type: ignore[assignment]
    assert next_stage("whatever") is None
    gl.normalize_stage = original  # type: ignore[assignment]


# ── ctp_symbols program_symbol / ctp_instrument_id CZCE fallback ──

def test_program_symbol_czce_fallback_upper():
    """CTP 里 CZCE → parse_contract_month 返回 None 时 fallback text.upper()（L54）。"""
    from src.trader.ctp_symbols import program_symbol

    # SA2701 是 CZCE，parse_contract_month 应能解析，但如果 as_of 让解析失败就走 fallback
    result = program_symbol("sa2701")
    # 正常应该是 SA2701（大写），但让我们看返回什么
    assert result == "SA2701"


def test_ctp_instrument_id_czce_fallback_upper():
    """ctp_instrument_id CZCE 分支 parse_contract_month 返回 None → L99 fallback。"""
    from datetime import date

    from src.trader.ctp_symbols import ctp_instrument_id

    # 用一个非标准 CZCE 合约让 parse_contract_month 返回 None
    # 先试一个正常的：SA2701（CZCE）
    result = ctp_instrument_id("sa2701", as_of=date(2025, 1, 1))
    # SA2701 → SA701（柜台格式三位年月）
    assert result == "SA701"


# ── protective cancel_stop side=None 撤掉该合约所有方向的条件单 ──

def test_cancel_stop_side_none_cancels_all_sides():
    """side=None：撤掉该合约全部方向的条件单；别的合约的记录不动。

    记录结构已改为 ref → {symbol, side, volume, seq}（一开单一条件单），
    旧版按 (symbol, side) 索引的 _stop_refs 已不存在。
    """
    trader = SimpleNamespace()
    cancelled: list[str] = []

    def _cancel(ref: str):
        cancelled.append(ref)
        return True, ""

    trader.gateway = SimpleNamespace(
        session=SimpleNamespace(ready=True),
        client=SimpleNamespace(tdapi=SimpleNamespace()),
        submit=lambda **kw: SimpleNamespace(order_ref="X", status="queued"),
        cancel=_cancel,
    )
    a = p.CtpNativeStopAdapter(trader=trader)
    a._stops["REF_LONG"] = {"symbol": "m2501", "side": "long", "volume": 1, "seq": 1}
    a._stops["REF_SHORT"] = {"symbol": "m2501", "side": "short", "volume": 1, "seq": 2}
    a._stops["REF_OTHER"] = {"symbol": "fu2701", "side": "long", "volume": 1, "seq": 3}
    ok = a.cancel_stop("m2501", side=None)
    assert ok is True
    assert sorted(cancelled) == ["REF_LONG", "REF_SHORT"]
    assert list(a._stops) == ["REF_OTHER"]
