"""任务注册表与统一执行器测试。"""

from __future__ import annotations

from app.core import lock as lock_module
from app.core.errors import LoginError
from app.core.exit_codes import (
    EXIT_CONFIG_ERROR,
    EXIT_FAILURE,
    EXIT_INTERRUPTED,
    EXIT_LOCK_CONFLICT,
    EXIT_LOGIN_ERROR,
    EXIT_OK,
)
from app.core.logger import current_log_context
from app.runtime import executor
from app.runtime.executor import execute_task
from app.runtime.registry import get_tasks


def test_registry_包含全部任务():
    tasks = get_tasks()
    assert {
        "daily",
        "monthly",
        "search",
        "doctor",
        "status",
        "cleanup",
        "backup",
        "restore",
    } <= set(tasks)
    for name, spec in tasks.items():
        assert spec.name == name
        assert spec.help


def test_executor_正常执行并绑定任务日志上下文():
    seen: dict = {}

    def task() -> int:
        seen.update(current_log_context())
        return EXIT_OK

    assert execute_task("status", task, use_lock=False) == EXIT_OK
    assert seen["task_name"] == "status"


def test_executor_异常到退出码映射():
    def interrupted() -> int:
        raise KeyboardInterrupt

    def login_error() -> int:
        raise LoginError("登录失败")

    def config_error() -> int:
        raise RuntimeError("缺少环境变量 RPA_USERNAME，请检查 .env")

    def config_error2() -> int:
        raise RuntimeError("logging.format 配置仅支持 text 或 json")

    def failure() -> int:
        raise ValueError("boom")

    assert execute_task("status", interrupted, use_lock=False) == EXIT_INTERRUPTED
    assert execute_task("status", login_error, use_lock=False) == EXIT_LOGIN_ERROR
    assert execute_task("status", config_error, use_lock=False) == EXIT_CONFIG_ERROR
    assert execute_task("status", config_error2, use_lock=False) == EXIT_CONFIG_ERROR
    assert execute_task("status", failure, use_lock=False) == EXIT_FAILURE


def test_executor_锁冲突返回5(monkeypatch):
    class FakeLock:
        def __enter__(self):
            raise lock_module.LockError("已有 daily 任务在运行，本次退出")

        def __exit__(self, *exc):
            return None

    monkeypatch.setattr(executor, "run_lock", lambda name: FakeLock())
    assert execute_task("daily", lambda: EXIT_OK) == EXIT_LOCK_CONFLICT


def test_executor_正常加锁执行并释放(monkeypatch):
    events: list[str] = []

    class FakeLock:
        def __enter__(self):
            events.append("enter")

        def __exit__(self, *exc):
            events.append("exit")
            return None

    monkeypatch.setattr(executor, "run_lock", lambda name: FakeLock())
    assert execute_task("daily", lambda: EXIT_OK) == EXIT_OK
    assert events == ["enter", "exit"]
