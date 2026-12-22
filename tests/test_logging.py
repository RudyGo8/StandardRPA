"""结构化日志与日志清理测试。"""

from __future__ import annotations

import json
import logging
from datetime import date

from app.core.logger import (
    JsonFormatter,
    TextFormatter,
    cleanup_old_logs,
    current_log_context,
    log_context,
    log_event,
)


def _record(message: str = "hello", level: int = logging.INFO) -> logging.LogRecord:
    return logging.LogRecord("standard_rpa.demo", level, __file__, 1, message, (), None)


def test_log_context_绑定与恢复():
    with log_context(run_id=1, record_id="rec_1"):
        assert current_log_context() == {"run_id": 1, "record_id": "rec_1"}
        with log_context(standard_no="GB/T 1-2020"):
            assert current_log_context()["standard_no"] == "GB/T 1-2020"
    assert current_log_context() == {}


def test_text_formatter_输出上下文与事件字段():
    record = _record("done")
    record.run_id = 7
    record.task_name = "daily"
    record.event = "task_finished"
    record.duration_ms = 12
    output = TextFormatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S"
    ).format(record)
    assert "done" in output
    assert "run_id=7" in output
    assert "task_name=daily" in output
    assert "event=task_finished" in output
    assert "duration_ms=12" in output


def test_json_formatter_输出结构化字段():
    record = _record("done")
    record.run_id = 7
    record.task_name = "daily"
    record.record_id = "rec_1"
    record.event = "task_finished"
    record.status = 0
    record.duration_ms = 12
    data = json.loads(JsonFormatter().format(record))
    assert data["message"] == "done"
    assert data["run_id"] == 7
    assert data["task_name"] == "daily"
    assert data["record_id"] == "rec_1"
    assert data["event"] == "task_finished"
    assert data["status"] == 0
    assert data["duration_ms"] == 12


def test_log_event_附带结构化字段(caplog):
    logger = logging.getLogger("test_log_event")
    with caplog.at_level(logging.INFO, logger="test_log_event"):
        log_event(logger, "item_started", message="开始", standard_no="GB/T 1")
    record = caplog.records[-1]
    assert record.event == "item_started"
    assert record.standard_no == "GB/T 1"


def test_cleanup_old_logs_按日期保留(tmp_path):
    today = date(2026, 12, 21)
    old = tmp_path / "20261101.log"
    old.write_text("x", encoding="utf-8")
    recent = tmp_path / "20261215.log"
    recent.write_text("x", encoding="utf-8")
    current = tmp_path / "20261221.log"
    current.write_text("x", encoding="utf-8")
    other = tmp_path / "other.log"
    other.write_text("x", encoding="utf-8")
    removed = cleanup_old_logs(tmp_path, 30, today=today)
    assert removed == 1
    assert not old.exists()
    assert recent.exists() and current.exists() and other.exists()
    assert cleanup_old_logs(tmp_path, 0, today=today) == 0
