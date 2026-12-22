"""进程互斥：同一时间只允许一个任务实例，避免重复下单/登录冲突。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from filelock import FileLock, Timeout

from app.core.config import get_settings


class LockError(RuntimeError):
    """任务锁被其他实例占用。"""


@contextmanager
def run_lock(name: str) -> Iterator[None]:
    lock_file = get_settings().state_file.parent / f"{name}.lock"
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    lock = FileLock(str(lock_file))
    try:
        with lock.acquire(timeout=0):
            yield
    except Timeout as exc:
        raise LockError(f"已有 {name} 任务在运行，本次退出") from exc
