"""协作式取消：GUI 写入取消标记，任务在工作流安全边界检查并退出。"""

from __future__ import annotations

from pathlib import Path

from app.core.config import get_settings


class TaskCancelled(KeyboardInterrupt):
    """任务收到协作式取消请求；继承 KeyboardInterrupt 以跳过单条异常隔离。"""


def cancel_marker(task_name: str, directory: Path | None = None) -> Path:
    base = directory if directory is not None else get_settings().state_file.parent
    return base / f"{task_name}.cancel"


def request_cancel(task_name: str, directory: Path | None = None) -> Path:
    """写入取消标记（GUI 停止任务时调用）。"""
    path = cancel_marker(task_name, directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("cancel\n", encoding="utf-8")
    return path


def clear_cancel(task_name: str, directory: Path | None = None) -> None:
    try:
        cancel_marker(task_name, directory).unlink()
    except FileNotFoundError:
        pass


def is_cancel_requested(task_name: str, directory: Path | None = None) -> bool:
    return cancel_marker(task_name, directory).exists()


def check_cancelled(task_name: str) -> None:
    if is_cancel_requested(task_name):
        raise TaskCancelled(f"任务 {task_name} 收到停止请求")
