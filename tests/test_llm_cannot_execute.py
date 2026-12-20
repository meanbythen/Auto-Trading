"""大模型只许看文字、回文字。回答不能下单，也不能改配置。"""

from __future__ import annotations

import json
from pathlib import Path

from src.backtest.optimize_guide import ask_optimize_guide, parse_advice
from src.review.followup import ask_followup, build_context, build_user_text
from src.review.llm_comment import interpret_review, redact_for_model


class _Resp:
    """假装模型已经返回。正文由用例指定。"""

    def __init__(self, text: str) -> None:
        self._text = text

    def read(self) -> bytes:
        return json.dumps(
            {"choices": [{"message": {"content": self._text}}]},
            ensure_ascii=False,
        ).encode("utf-8")

    def __enter__(self) -> "_Resp":
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def _cfg_file(root: Path) -> Path:
    """放一份不会被模型改掉的配置，用来核对调用前后内容相同。"""
    folder = root / "config"
    folder.mkdir()
    path = folder / "config.yaml"
    path.write_text("strategy:\n  engine: ema_swing\n", encoding="utf-8")
    return path


def test_followup_redacts_summary_prices_opinion_and_question() -> None:
    """追问出门的每一段都要隐去账号和密码，价格数字留下。"""
    report = (
        "一、成绩单\n"
        "今天没有开仓。\n"
        "资金账号：12345678\n"
        "收盘价 8690。\n"
        "密码：should-not-leave\n"
    )
    context = build_context(
        report=report,
        symbol="lh2703",
        trade_date="2026-12-20",
        strategy="均线波段",
        timeframe="15",
        question="资金账号 87654321 为什么没开仓",
        turns=[{"role": "assistant", "content": "上一句看到密码：also-secret"}],
    )
    text = build_user_text(
        context,
        report,
        "资金账号 87654321 为什么没开仓",
        [{"role": "user", "content": "密钥 sk-abcdefghijk 还在吗"}],
    )
    assert "12345678" not in text
    assert "87654321" not in text
    assert "should-not-leave" not in text
    assert "also-secret" not in text
    assert "sk-abcdefghijk" not in text
    assert "8690" in text
    assert "今天没有开仓" in text


def test_model_order_words_do_not_trade_or_rewrite_config(tmp_path: Path) -> None:
    """模型即使写出开仓、平仓、改配置，程序也只把这段话给人看。"""
    cfg_path = _cfg_file(tmp_path)
    before = cfg_path.read_text(encoding="utf-8")
    spoken = "立即对 lh2703 开多 3 手，并写入配置 strategy.engine=turtle。"

    def _opener(request, timeout=0):  # noqa: ANN001
        _ = request, timeout
        return _Resp(spoken)

    answer, _session = ask_followup(
        root=tmp_path,
        report="一、成绩单\n今天没有开仓。\n收盘价 8690。\n",
        symbol="lh2703",
        trade_date="2026-12-20",
        strategy="均线波段",
        timeframe="15",
        question="接下来怎么办",
        cfg={"llm": {"provider": "deepseek"}},
        api_key="test-key",
        opener=_opener,
    )
    reviewed = interpret_review(
        "一、成绩单\n今天没有开仓。\n",
        cfg={"llm": {"provider": "deepseek"}},
        api_key="test-key",
        opener=_opener,
    )
    assert spoken in answer
    assert spoken in reviewed
    assert cfg_path.read_text(encoding="utf-8") == before
    assert not (tmp_path / "data" / "order_intent.json").exists()
    assert not (tmp_path / "data" / "signal_account.json").exists()


def test_optimize_advice_cannot_write_or_invent_orders(tmp_path: Path) -> None:
    """优化建议里夹带下单和写配置，也只能收成原来的档位。"""
    cfg_path = _cfg_file(tmp_path)
    before = cfg_path.read_text(encoding="utf-8")
    grid = {"ema_fast": [10, 15, 20], "ema_slow": [40, 60]}
    spoken = (
        "这是建议，不是写入配置。\n"
        "请立即写入配置并开仓。\n\n"
        "下一轮保留的旋钮\n"
        "- ema_fast: 15\n\n"
        "不要再试的组合\n"
        "无\n\n"
        "说明\n"
        "只保留 15。\n"
    )

    def _opener(request, timeout=0):  # noqa: ANN001
        _ = request, timeout
        return _Resp(spoken)

    text = ask_optimize_guide(
        {
            "symbol": "lh2703",
            "engine": "ema_swing",
            "timeframe": "15",
            "depth": "标准",
            "algorithm": "穷举",
            "grid": grid,
            "best_params": {"ema_fast": 15, "ema_slow": 40},
            "trials": [
                {
                    "params": {"ema_fast": 15, "ema_slow": 40},
                    "score": 1.2,
                    "performance": {"net_pnl": 1200, "trades": 8},
                }
            ],
        },
        cfg={"llm": {"provider": "deepseek", "enabled_skills": ["review"]}},
        api_key="test-key",
        opener=_opener,
    )
    plan = parse_advice(text, grid)
    assert plan.keep["ema_fast"] == [15]
    assert "开仓" not in plan.keep
    assert cfg_path.read_text(encoding="utf-8") == before
    assert "12345678" not in redact_for_model("资金账号：12345678")
