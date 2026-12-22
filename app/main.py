"""命令行入口：python -m app.main <task> [args]"""

from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    from app.runtime.registry import get_tasks

    tasks = get_tasks()
    parser = argparse.ArgumentParser(prog="standard-rpa", description="标准查新自动化")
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
