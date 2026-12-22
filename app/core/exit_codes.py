"""CLI 退出码约定。

原有约定保持兼容：0 成功/无待处理，1 存在失败项或运行异常，2 子命令未实现/未知。
新增具体错误分类码，调用方（PowerShell / 计划任务）仍以 0 / 非 0 判定成功失败。
"""

from __future__ import annotations

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_UNIMPLEMENTED = 2
EXIT_ARGUMENT_ERROR = 2
EXIT_CONFIG_ERROR = 3
EXIT_LOGIN_ERROR = 4
EXIT_LOCK_CONFLICT = 5
EXIT_INTERRUPTED = 130
