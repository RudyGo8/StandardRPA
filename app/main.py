"""命令行入口：python -m app.main <task> [args]"""

from __future__ import annotations

import argparse
import os
import sys


def _configure_stdio_from_env() -> None:
    """打包后的冻结解释器可能忽略 PYTHONIOENCODING；按环境显式设置 UTF-8 输出。"""
    encoding = os.getenv("PYTHONIOENCODING", "").split(":")[0].strip()
    if not encoding and (
        os.getenv("STANDARD_RPA_GUI_CONSOLE") == "1" or os.getenv("PYTHONUTF8") == "1"
    ):
        encoding = "utf-8"
    if not encoding:
        return
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding=encoding, errors="replace")
            except (OSError, ValueError):
                pass


def main(argv: list[str] | None = None) -> int:
    _configure_stdio_from_env()
    from app.runtime.registry import get_tasks

    tasks = get_tasks()
    parser = argparse.ArgumentParser(prog="standard-rpa", description="标准查新自动化")
    from app import __version__

    parser.add_argument(
        "--version", action="version", version=f"StandardRPA {__version__}"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for spec in tasks.values():
        task_parser = sub.add_parser(spec.name, help=spec.help)
        if spec.add_arguments is not None:
            spec.add_arguments(task_parser)

    args = parser.parse_args(argv)
    spec = tasks[args.command]
    # 延迟导入执行器：保证 --help 与参数解析阶段不加载配置/日志
    from app.runtime.executor import execute_task

    return execute_task(spec.name, lambda: spec.run(args), use_lock=spec.use_lock)


if __name__ == "__main__":
    sys.exit(main())
