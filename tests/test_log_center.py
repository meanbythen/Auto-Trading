"""日志中心：分类规则、日志行解析与文件回读。"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from src.utils import log_center


def test_classify_by_module() -> None:
    assert log_center.classify("src.scheduler.order_executor", "报单成功") == log_center.CHANNEL_ACTION
    assert log_center.classify("src.scheduler.login_flow", "登录成功") == log_center.CHANNEL_ACTION
    assert log_center.classify("src.main", "程序启动") == log_center.CHANNEL_SYSTEM
    assert log_center.classify("src.utils.logger", "日志初始化") == log_center.CHANNEL_SYSTEM
    assert log_center.classify("src.data.kline", "拉取 K 线") == log_center.CHANNEL_RUN


def test_classify_runner_by_message() -> None:
    name = "src.scheduler.runner"
    assert log_center.classify(name, "开始扫描信号") == log_center.CHANNEL_RUN
    assert log_center.classify(name, "下单 fu2701 1 手") == log_center.CHANNEL_ACTION
    assert log_center.classify(name, "对账完成") == log_center.CHANNEL_ACTION


def test_classify_record_prefers_bound_channel() -> None:
    record = {"name": "src.scheduler.order_executor", "message": "x", "extra": {"channel": "run"}}
    assert log_center.classify_record(record) == log_center.CHANNEL_RUN
    record = {"name": "src.data.kline", "message": "x", "extra": {}}
    assert log_center.classify_record(record) == log_center.CHANNEL_RUN
    assert log_center.channel_of(record) == log_center.CHANNEL_RUN


def test_normalize_line_with_channel_column() -> None:
    parsed = log_center.normalize_line(
        "2026-12-03 09:31:02.123 | INFO     | action | abc123 | src.scheduler.runner:run - 下单 fu2701",
        "run",
    )
    assert parsed is not None
    key, channel, level, display = parsed
    assert key == "2026-12-03 09:31:02"
    assert channel == log_center.CHANNEL_ACTION
    assert level == "INFO"
    assert "操作日志" in display
    assert display.endswith("下单 fu2701")


def test_normalize_line_legacy_merged_log() -> None:
    parsed = log_center.normalize_line(
        "2026-12-03 09:31:02.123 | INFO     | - | src.main:main - 程序启动",
    )
    assert parsed is not None
    _key, channel, _level, display = parsed
    assert channel == log_center.CHANNEL_SYSTEM
    assert display.endswith("程序启动")


def test_normalize_line_rejects_continuation() -> None:
    assert log_center.normalize_line("Traceback (most recent call last):") is None


def test_read_recent_merges_channels_in_time_order(tmp_path: Path) -> None:
    (tmp_path / "system_2026-12-03.log").write_text(
        "2026-12-03 09:00:01.000 | INFO     | system | - | src.main:main - 启动\n",
        encoding="utf-8",
    )
    (tmp_path / "run_2026-12-03.log").write_text(
        "2026-12-03 09:00:03.000 | INFO     | run | - | src.data.kline:load - 拉取完成\n",
        encoding="utf-8",
    )
    (tmp_path / "action_2026-12-03.log").write_text(
        "2026-12-03 09:00:02.000 | SUCCESS  | action | - | src.scheduler.order_executor:x - 下单成功\n",
        encoding="utf-8",
    )

    rows = log_center.read_recent(tmp_path, limit=10)
    assert [channel for channel, _level, _line in rows] == [
        log_center.CHANNEL_SYSTEM,
        log_center.CHANNEL_ACTION,
        log_center.CHANNEL_RUN,
    ]
    assert log_center.read_recent(tmp_path, limit=1)[0][0] == log_center.CHANNEL_RUN
    assert log_center.read_recent(tmp_path, limit=10, channels=(log_center.CHANNEL_SYSTEM,)) == [
        (log_center.CHANNEL_SYSTEM, "INFO", rows[0][2])
    ]


def test_read_recent_falls_back_to_legacy_log(tmp_path: Path) -> None:
    (tmp_path / "auto_trading_2026-12-03.log").write_text(
        "2026-12-03 09:00:01.000 | INFO     | - | src.main:main - 旧格式启动\n",
        encoding="utf-8",
    )
    rows = log_center.read_recent(tmp_path, limit=10)
    assert len(rows) == 1
    assert rows[0][0] == log_center.CHANNEL_SYSTEM
    assert rows[0][2].endswith("旧格式启动")


def test_inject_trace_fills_channel_and_keeps_binding() -> None:
    from src.utils.logger import _inject_trace

    record: dict = {"name": "src.main", "message": "启动", "extra": {}}
    _inject_trace(record)
    assert record["extra"]["channel"] == log_center.CHANNEL_SYSTEM
    assert record["extra"]["trace_id"]

    bound: dict = {
        "name": "src.main",
        "message": "启动",
        "extra": {"channel": log_center.CHANNEL_ACTION, "trace_id": "OT-test"},
    }
    _inject_trace(bound)
    assert bound["extra"]["channel"] == log_center.CHANNEL_ACTION
    assert bound["extra"]["trace_id"] == "OT-test"


def test_setup_logger_routes_records_to_channel_files(tmp_path: Path) -> None:
    from loguru import logger

    from src.utils.logger import setup_logger

    setup_logger(str(tmp_path), level="INFO")
    try:
        logger.bind(channel=log_center.CHANNEL_SYSTEM).info("系统启动")
        logger.bind(channel=log_center.CHANNEL_RUN).info("行情刷新")
        logger.bind(channel=log_center.CHANNEL_ACTION).success("下单成功")
        logger.bind(channel=log_center.CHANNEL_RUN).warning("行情延迟")
        logger.bind(channel=log_center.CHANNEL_RUN).error("扫描失败")
        logger.info("未绑定类别")  # 测试模块不属于系统/交易，应落到运行日志
        logger.complete()
    finally:
        logger.remove()
        setup_logger("logs", level="INFO")

    day = datetime.now().strftime("%Y-%m-%d")

    def read(channel: str) -> str:
        path = tmp_path / f"{channel}_{day}.log"
        assert path.exists(), f"没有生成 {channel} 日志文件"
        return path.read_text(encoding="utf-8")

    system = read(log_center.CHANNEL_SYSTEM)
    run = read(log_center.CHANNEL_RUN)
    action = read(log_center.CHANNEL_ACTION)
    error = read(log_center.CHANNEL_ERROR)

    assert "系统启动" in system
    assert "下单成功" not in system and "扫描失败" not in system
    assert "行情刷新" in run and "行情延迟" in run and "扫描失败" in run and "未绑定类别" in run
    assert "下单成功" in action and "扫描失败" not in action
    assert "扫描失败" in error
    assert "行情延迟" not in error and "系统启动" not in error

    first = next(line for line in system.splitlines() if "系统启动" in line)
    assert re.match(
        r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3} \| INFO\s+\| system \| \S+ \| .+ - ",
        first,
    )
