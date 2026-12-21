"""收盘后自动复盘：到期才做、同一天只推一次、不覆盖已有报告。不访问外网。"""

from __future__ import annotations

from datetime import date, datetime, time
from pathlib import Path

from src.ops import notify
from src.review.archive import review_stem, reviews_dir
from src.review.auto_push import (
    build_digest,
    due_jobs,
    latest_closed_day,
    run_due,
    settings_from_cfg,
)


def _cfg(*, enabled: bool = True, external: str = "webhook") -> dict:
    return {
        "review": {"auto_push": enabled, "auto_push_grace_minutes": 15},
        "strategy": {
            "legs": [
                {
                    "symbol": "lh2703",
                    "engine": "ema_swing",
                    "timeframe": "15",
                    "enabled": True,
                },
                {
                    "symbol": "fu2701",
                    "engine": "ema_swing",
                    "timeframe": "15",
                    "enabled": False,
                },
            ]
        },
        "runtime": {
            "alerts": {
                "external": external,
                "webhook": {"kind": "feishu", "url": "https://example.test/hook", "timeout_sec": 5},
            }
        },
    }


def test_default_switch_is_off() -> None:
    assert settings_from_cfg({})["enabled"] is False
    assert due_jobs({"strategy": {"legs": [{"symbol": "lh2703", "enabled": True}]}}) == []


def test_day_close_waits_for_grace() -> None:
    close = time(15, 0)
    before = latest_closed_day(datetime(2026, 12, 18, 15, 10), day_close=close, grace_minutes=15)
    after = latest_closed_day(datetime(2026, 12, 18, 15, 16), day_close=close, grace_minutes=15)
    morning = latest_closed_day(datetime(2026, 12, 21, 10, 0), day_close=close, grace_minutes=15)
    assert before == date(2026, 12, 17)
    assert after == date(2026, 12, 18)
    # 周一上午还没收盘，补的是上周五。
    assert morning == date(2026, 12, 18)


def test_only_enabled_leg_is_due_after_close() -> None:
    jobs = due_jobs(_cfg(), now=datetime(2026, 12, 18, 15, 20), root=".")
    assert [job["symbol"] for job in jobs] == ["lh2703"]
    assert jobs[0]["trade_date"] == date(2026, 12, 18)
    assert jobs[0]["timeframe"] == "15"


def test_existing_report_is_pushed_once(tmp_path: Path) -> None:
    cfg = _cfg()
    stem = review_stem(date(2026, 12, 18), "lh2703", "15")
    folder = reviews_dir(tmp_path)
    folder.mkdir(parents=True)
    report = "【收盘复盘】lh2703\n今天没有开仓。\n十四、综合\n继续观望。\n"
    (folder / f"{stem}.txt").write_text(report, encoding="utf-8")
    (folder / f"{stem}.json").write_text(
        '{"effectiveness": 70, "stability": 80, "credibility": 90, "summary": "今天观望。", "opens": 0}',
        encoding="utf-8",
    )
    sent: list[str] = []

    def _build(*_args, **_kwargs):
        raise AssertionError("已有报告时不应重新生成")

    def _send(text: str, _cfg: dict) -> bool:
        sent.append(text)
        return True

    first = run_due(
        cfg,
        root=tmp_path,
        now=datetime(2026, 12, 18, 15, 20),
        build=_build,
        send=_send,
    )
    second = run_due(
        cfg,
        root=tmp_path,
        now=datetime(2026, 12, 18, 16, 0),
        build=_build,
        send=_send,
    )
    assert first == ["2026-12-18|lh2703|15"]
    assert second == []
    assert len(sent) == 1
    assert "lh2703" in sent[0]
    assert "不是下单指令" in sent[0]
    assert "今天没有开仓" in sent[0]
    assert (folder / f"{stem}.txt").read_text(encoding="utf-8") == report


def test_failed_push_retries_without_marking_done(tmp_path: Path) -> None:
    cfg = _cfg()
    calls = {"n": 0}

    def _build(_cfg, root, job):
        stem = review_stem(job["trade_date"], job["symbol"], job["timeframe"])
        folder = reviews_dir(root)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{stem}.txt").write_text("复盘正文\n今天没有开仓。\n", encoding="utf-8")
        return "复盘正文\n今天没有开仓。\n"

    def _send(_text: str, _cfg: dict) -> bool:
        calls["n"] += 1
        return calls["n"] > 1

    first = run_due(cfg, root=tmp_path, now=datetime(2026, 12, 18, 15, 20), build=_build, send=_send)
    second = run_due(cfg, root=tmp_path, now=datetime(2026, 12, 18, 15, 21), build=_build, send=_send)
    assert first == []
    assert second == ["2026-12-18|lh2703|15"]


def test_digest_hides_account_line() -> None:
    text = build_digest(
        symbol="lh2703",
        trade_date=date(2026, 12, 18),
        engine="ema_swing",
        timeframe="15",
        report="资金账号：12345678\n今天没有开仓。\n",
        summary={"summary": "观望"},
        archive_name="2026-12-18_lh2703_15.txt",
    )
    assert "12345678" not in text


def test_send_text_uses_open_channel(monkeypatch) -> None:
    notify.reset()
    seen: list[str] = []

    def _fake(url, payload, timeout):  # noqa: ANN001
        seen.append(payload["content"]["text"])
        return True

    monkeypatch.setattr(notify, "_post_json", _fake)
    ok = notify.send_text("收盘复盘 lh2703", _cfg())
    assert ok is True
    assert seen and seen[0].startswith("[Auto-Trading]")
    notify.reset()
    assert notify.send_text("收盘复盘", _cfg(external="off")) is False
