"""复盘追问：记住当前合约，沿用上一句意见，不改成别的合约。不访问外网。"""

from __future__ import annotations

import json

from src.llm.settings import settings_from_cfg, skill_enabled
from src.review.followup import (
    ask_followup,
    build_user_text,
    build_context,
    classify_question,
    is_continuation,
    load_session,
)


def _report() -> str:
    return (
        "一、成绩单\n"
        "今天没有开仓。风控拦截了一次做空。\n"
        "收盘价 8690。\n"
        "品种资讯：仔猪补栏放缓。\n"
    )


def test_followup_keeps_contract_strategy_and_period() -> None:
    context = build_context(
        report=_report(),
        symbol="lh2703",
        trade_date="2026-12-20",
        strategy="均线波段",
        timeframe="15",
        question="继续，再详细说说为什么没开仓",
        turns=[{"role": "assistant", "content": "上一句：没有开仓。"}],
    )
    assert context["session_id"] == "2026-12-20_lh2703_15"
    assert context["symbol"] == "lh2703"
    assert context["strategy"] == "均线波段"
    assert context["timeframe"] == "15"
    assert is_continuation("再详细说说")
    assert classify_question("这个拦截合理吗", "lh2703") == "followup"
    text = build_user_text(context, _report(), "这个拦截合理吗", [])
    assert "会话编号：2026-12-20_lh2703_15" in text
    assert "均线波段" in text
    assert "8690" in text
    assert "没有开仓" in text
    assert "仔猪补栏放缓" in text


def test_other_contract_does_not_call_model(tmp_path) -> None:
    called = {"n": 0}

    def _opener(request, timeout=0):  # noqa: ANN001
        called["n"] += 1
        raise AssertionError("点了别的合约，不应该调用模型")

    answer, session = ask_followup(
        root=tmp_path,
        report=_report(),
        symbol="lh2703",
        trade_date="2026-12-20",
        strategy="均线波段",
        timeframe="15",
        question="那 fu2701 今天为什么涨了",
        opener=_opener,
        api_key="unused",
    )
    assert called["n"] == 0
    assert "fu2701" in answer
    assert "只讨论 lh2703" in answer
    saved = load_session(tmp_path, "2026-12-20_lh2703_15")
    assert saved["symbol"] == "lh2703"
    assert saved["turns"][-1]["role"] == "assistant"


def test_followup_sends_session_and_saves_turns(tmp_path) -> None:
    seen: dict[str, str] = {}

    class _Resp:
        def read(self) -> bytes:
            return json.dumps(
                {"choices": [{"message": {"content": "这是模型意见，不是下单指令。报告写了没有开仓。"}}]},
                ensure_ascii=False,
            ).encode("utf-8")

        def __enter__(self) -> "_Resp":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    def _opener(request, timeout=0):  # noqa: ANN001
        body = json.loads(request.data.decode("utf-8"))
        seen["system"] = body["messages"][0]["content"]
        seen["user"] = body["messages"][1]["content"]
        return _Resp()

    answer, session = ask_followup(
        root=tmp_path,
        report=_report(),
        symbol="lh2703",
        trade_date="2026-12-20",
        strategy="均线波段",
        timeframe="15",
        question="今天为什么没开仓",
        cfg={"llm": {"provider": "deepseek"}},
        api_key="test-key",
        opener=_opener,
    )
    assert "会话编号：2026-12-20_lh2703_15" in seen["user"]
    assert "今天为什么没开仓" in seen["user"]
    assert "不是下单指令" in seen["system"]
    assert "没有开仓" in answer
    assert session["turns"][0]["content"] == "今天为什么没开仓"
    again = load_session(tmp_path, session["session_id"])
    assert again["strategy"] == "均线波段"
    assert again["timeframe"] == "15"


def test_review_followup_opens_with_review_skill() -> None:
    settings = settings_from_cfg({"llm": {"enabled_skills": ["review"]}})
    assert skill_enabled(settings, "review_followup")
