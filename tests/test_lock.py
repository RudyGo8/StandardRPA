"""任务锁并发互斥测试。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.core import lock as lock_module
from app.core.lock import run_lock


def test_run_lock_并发启动时后到实例退出(monkeypatch, tmp_path):
    cfg = SimpleNamespace(state_file=tmp_path / "state.json")
    monkeypatch.setattr(lock_module, "get_settings", lambda: cfg)

    with run_lock("daily"):
        with pytest.raises(RuntimeError, match="已有 daily 任务在运行"):
            with run_lock("daily"):
                pass

    # 前一个实例释放后可重新获取
    with run_lock("daily"):
        pass


def test_executor_任务锁冲突返回5(monkeypatch, tmp_path):
    from app.core.exit_codes import EXIT_LOCK_CONFLICT, EXIT_OK
    from app.runtime.executor import execute_task

    cfg = SimpleNamespace(state_file=tmp_path / "state.json")
    monkeypatch.setattr(lock_module, "get_settings", lambda: cfg)

    with run_lock("daily"):
        assert (
            execute_task("daily", lambda: EXIT_OK, use_lock=True) == EXIT_LOCK_CONFLICT
        )
    assert execute_task("daily", lambda: EXIT_OK, use_lock=True) == EXIT_OK
