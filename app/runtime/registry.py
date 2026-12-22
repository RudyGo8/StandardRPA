"""显式任务注册表：name -> 参数配置与执行函数。

任务处理函数内部延迟导入业务模块，避免 --help 时加载配置或依赖。
"""

from __future__ import annotations

import argparse
import datetime
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class TaskSpec:
    """一个 CLI 任务的声明。"""

    name: str
    help: str
    run: Callable[[argparse.Namespace], int]
    add_arguments: Callable[[argparse.ArgumentParser], None] | None = None
    use_lock: bool = True


def _iso_date(value: str) -> datetime.date:
    try:
        return datetime.date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("日期格式应为 YYYY-MM-DD") from exc


def _run_daily(args: argparse.Namespace) -> int:
    from app.modules.standard.workflows.daily import run_daily

    return run_daily(
        dry_run=args.dry_run,
        headless=not args.headful,
        start_date=getattr(args, "start_date", None),
        end_date=getattr(args, "end_date", None),
    )


def _run_search(args: argparse.Namespace) -> int:
    from app.modules.standard.workflows.search import run_search_command

    return run_search_command(args)


def _run_monthly(args: argparse.Namespace) -> int:
    if (
        getattr(args, "input_file", None)
        or getattr(args, "snapshot", None)
        or getattr(args, "output", None)
        or getattr(args, "json", False)
    ):
        from app.modules.standard.workflows.monthly import run_monthly_command

        return run_monthly_command(args)
    from app.modules.standard.workflows.monthly_live import run_monthly

    return run_monthly(
        dry_run=args.dry_run,
        headless=not args.headful,
        limit=getattr(args, "limit", None),
    )


def _run_doctor(args: argparse.Namespace) -> int:
    from app.commands.doctor import run_doctor

    return run_doctor(args)


def _run_status(args: argparse.Namespace) -> int:
    from app.commands.status import run_status

    return run_status(args)


def _run_cleanup(args: argparse.Namespace) -> int:
    from app.commands.cleanup import run_cleanup_command

    return run_cleanup_command(args)


def _run_backup(args: argparse.Namespace) -> int:
    from app.commands.backup import run_backup

    return run_backup(args)


def _run_restore(args: argparse.Namespace) -> int:
    from app.commands.backup import run_restore

    return run_restore(args)


def _add_browser_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--headful", action="store_true", help="有头模式，便于调试")


def _add_daily(parser: argparse.ArgumentParser) -> None:
    _add_browser_flags(parser)
    parser.add_argument(
        "--dry-run", action="store_true", help="只检索不下单，不写飞书、不发通知"
    )
    parser.add_argument(
        "--start-date",
        type=_iso_date,
        help="可选：仅处理该日期起提交的需求（YYYY-MM-DD，含当天）",
    )
    parser.add_argument(
        "--end-date",
        type=_iso_date,
        help="可选：仅处理截至该日期提交的需求（YYYY-MM-DD，含当天）",
    )


def _add_search(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("std_no", nargs="?", help="单个标准编号")
    parser.add_argument(
        "--file", dest="input_file", help="批量标准编号文件（每行一个）"
    )
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    _add_browser_flags(parser)


def _add_monthly(parser: argparse.ArgumentParser) -> None:
    _add_browser_flags(parser)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只读：导出清单并检索代替标准，不下单/回写/删除/通知",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="仅处理前 N 条作废记录（用于试跑，正式/dry-run 均生效）",
    )
    parser.add_argument(
        "--file",
        dest="input_file",
        help="只读比对模式：标准清单文件（每行一个编号）",
    )
    parser.add_argument(
        "--snapshot", help="只读比对模式：历史查新快照 JSON（用于识别变化）"
    )
    parser.add_argument(
        "--output", help="只读比对模式：显式指定时写出 JSON 报告到该路径"
    )
    parser.add_argument(
        "--json", action="store_true", help="只读比对模式：以 JSON 输出报告"
    )


def _add_status(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--run-id", type=int, help="查看单次运行详情")
    parser.add_argument("--failed", action="store_true", help="列出失败/待人工核验记录")
    parser.add_argument("--limit", type=int, default=20, help="返回条数上限")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出")


def _add_doctor(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true", help="以 JSON 输出检查结果")


def _add_cleanup(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dry-run", action="store_true", help="仅预览，不删除任何文件")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出清理统计")


def _add_backup(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--output", help="备份文件路径（默认 backups/state-时间戳.db）")


def _add_restore(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--from", dest="source", required=True, help="备份文件路径")
    parser.add_argument(
        "--confirm", action="store_true", help="确认覆盖当前数据库（必须显式提供）"
    )


def get_tasks() -> dict[str, TaskSpec]:
    """返回全部已注册任务；新增任务只需在此登记并在 main 中复用。"""
    return {
        "daily": TaskSpec(
            "daily",
            "日常查新：拉取需求 → 检索 → 下单 → 下载 → 回写",
            _run_daily,
            _add_daily,
            use_lock=True,
        ),
        "monthly": TaskSpec(
            "monthly",
            "月度标准查新：托管清单作废标准代替检索、归档回写并删除旧托管记录",
            _run_monthly,
            _add_monthly,
            use_lock=True,
        ),
        "search": TaskSpec(
            "search",
            "单次/批量标准检索（只读，不下单不写飞书）",
            _run_search,
            _add_search,
            use_lock=True,
        ),
        "doctor": TaskSpec(
            "doctor",
            "离线环境自检",
            _run_doctor,
            _add_doctor,
            use_lock=False,
        ),
        "status": TaskSpec(
            "status",
            "查询运行状态与失败/待核验记录（只读）",
            _run_status,
            _add_status,
            use_lock=False,
        ),
        "cleanup": TaskSpec(
            "cleanup",
            "清理已归档文件与临时文件夹（默认仅本地）",
            _run_cleanup,
            _add_cleanup,
            use_lock=True,
        ),
        "backup": TaskSpec(
            "backup",
            "备份 SQLite 状态数据库",
            _run_backup,
            _add_backup,
            use_lock=False,
        ),
        "restore": TaskSpec(
            "restore",
            "从备份恢复 SQLite 状态数据库（需 --confirm）",
            _run_restore,
            _add_restore,
            use_lock=False,
        ),
    }
