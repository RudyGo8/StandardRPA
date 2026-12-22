"""协作式取消测试：取消标记、工作流边界检查与执行器在拿锁后清理标记。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.core import cancel
from app.core.exit_codes import EXIT_OK
from app.runtime import executor
from app.runtime.executor import execute_task


def test_取消标记_请求检查与清理(tmp_path, monkeypatch):
    monkeypatch.setattr(
        cancel,
        "get_settings",
        lambda: SimpleNamespace(state_file=tmp_path / "state.json"),
    )
    assert cancel.is_cancel_requested("daily") is False
    cancel.check_cancelled("daily")
    marker = cancel.request_cancel("daily")
    assert marker.exists()
    assert cancel.is_cancel_requested("daily") is True
    with pytest.raises(cancel.TaskCancelled):
        cancel.check_cancelled("daily")
    cancel.clear_cancel("daily")
    assert cancel.is_cancel_requested("daily") is False
    cancel.check_cancelled("daily")


def test_执行器拿到锁后清理旧取消标记(tmp_path, monkeypatch):
    monkeypatch.setattr(
        cancel,
        "get_settings",
        lambda: SimpleNamespace(state_file=tmp_path / "state.json"),
    )
    cancel.request_cancel("daily")

    class FakeLock:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

    monkeypatch.setattr(executor, "run_lock", lambda name: FakeLock())
    seen = {}

    def task() -> int:
        seen["marker"] = cancel.is_cancel_requested("daily")
        return EXIT_OK

    assert execute_task("daily", task, use_lock=True) == EXIT_OK
    assert seen["marker"] is False
