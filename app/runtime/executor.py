"""轻量任务执行器：统一加锁、计时、日志上下文、异常映射与摘要。"""

from __future__ import annotations

import time
from collections.abc import Callable

from app.core.cancel import clear_cancel
from app.core.errors import AppError, LoginError
from app.core.exit_codes import (
    EXIT_ARGUMENT_ERROR,
    EXIT_CONFIG_ERROR,
    EXIT_FAILURE,
    EXIT_INTERRUPTED,
    EXIT_LOCK_CONFLICT,
    EXIT_LOGIN_ERROR,
)
from app.core.lock import LockError, run_lock
from app.core.logger import get_logger, log_context, log_event
from app.runtime.parameters import ParameterError

log = get_logger(__name__)


def execute_task(
    task_name: str,
    func: Callable[[], int],
    *,
    use_lock: bool = True,
) -> int:
    """执行任务并返回统一退出码；不感知具体业务规则。"""
    started = time.monotonic()
    code = EXIT_FAILURE
    with log_context(task_name=task_name):
        try:
            if use_lock:
                with run_lock(task_name):
                    # 拿到锁后再清理取消标记，避免第二个实例误清正在运行任务的停止请求
                    clear_cancel(task_name)
                    code = func()
            else:
                code = func()
        except KeyboardInterrupt:
            log.warning("任务被中断: %s", task_name)
            code = EXIT_INTERRUPTED
        except LockError as exc:
            log.error("%s", exc)
            code = EXIT_LOCK_CONFLICT
        except ParameterError as exc:
            log.error("参数错误: %s", exc)
            code = EXIT_ARGUMENT_ERROR
        except LoginError:
            log.exception("登录失败: %s", task_name)
            code = EXIT_LOGIN_ERROR
        except RuntimeError as exc:
            message = str(exc)
            if "缺少环境变量" in message or "配置" in message:
                log.error("配置错误: %s", exc)
                code = EXIT_CONFIG_ERROR
            else:
                log.exception("任务运行异常: %s", task_name)
                code = EXIT_FAILURE
        except AppError:
            log.exception("任务业务异常: %s", task_name)
            code = EXIT_FAILURE
        except Exception:
            log.exception("任务未预期异常: %s", task_name)
            code = EXIT_FAILURE
        duration_ms = int((time.monotonic() - started) * 1000)
        log_event(
            log,
            "task_finished",
            message=f"任务 {task_name} 结束 退出码={code} 耗时={duration_ms}ms",
            status=code,
            duration_ms=duration_ms,
        )
        return code
