"""显式任务注册表：name -> 参数配置与执行函数。

任务处理函数内部延迟导入业务模块，避免 --help 时加载配置或依赖。
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass, field

from app.runtime.parameters import (
    DAILY_PARAMETERS,
    MONTHLY_PARAMETERS,
    ParameterDef,
    add_parameter_arguments,
    daily_start_end,
    parameters_from_namespace,
)


@dataclass(frozen=True)
class TaskSpec:
    """一个任务（CLI/GUI/调度共享）的声明。"""

    name: str
    help: str
    run: Callable[[argparse.Namespace], int]
    add_arguments: Callable[[argparse.ArgumentParser], None] | None = None
    use_lock: bool = True
    label: str = ""
    description: str = ""
    icon: str = ""
    schedule_kind: str = ""  # daily / monthly / ""
    parameters: tuple[ParameterDef, ...] = field(default_factory=tuple)


def _resolved_daily(args: argparse.Namespace) -> dict:
    from app.runtime.settings_store import mask_for_snapshot, resolve_task_parameters

    run_values = parameters_from_namespace(DAILY_PARAMETERS, args)
    if (
        "start_date" in run_values or "end_date" in run_values
    ) and "date_mode" not in run_values:
        run_values["date_mode"] = "custom"
    params = resolve_task_parameters("daily", run_values=run_values)
    params["_snapshot"] = mask_for_snapshot(
        {key: value for key, value in params.items() if not key.startswith("_")}
    )
    return params


def _resolved_monthly(args: argparse.Namespace) -> dict:
    from app.runtime.settings_store import mask_for_snapshot, resolve_task_parameters

    run_values = parameters_from_namespace(MONTHLY_PARAMETERS, args)
    params = resolve_task_parameters("monthly", run_values=run_values)
    params["_snapshot"] = mask_for_snapshot(params)
    return params


def _run_daily(args: argparse.Namespace) -> int:
    from app.modules.standard.workflows.daily import run_daily

    params = _resolved_daily(args)
    start_date, end_date = daily_start_end(params)
    return run_daily(
        dry_run=bool(params["dry_run"]),
        headless=bool(params["headless"]),
        start_date=start_date,
        end_date=end_date,
        limit=params.get("limit"),
        notify=bool(params["notify"]),
        params_snapshot=params["_snapshot"],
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

    params = _resolved_monthly(args)
    return run_monthly(
        dry_run=bool(params["dry_run"]),
        headless=bool(params["headless"]),
        limit=params.get("limit"),
        notify=bool(params["notify"]),
        params_snapshot=params["_snapshot"],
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
    add_parameter_arguments(parser, DAILY_PARAMETERS)


def _add_search(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("std_no", nargs="?", help="单个标准编号")
    parser.add_argument(
        "--file", dest="input_file", help="批量标准编号文件（每行一个）"
    )
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    _add_browser_flags(parser)


def _add_monthly(parser: argparse.ArgumentParser) -> None:
    add_parameter_arguments(parser, MONTHLY_PARAMETERS)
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


def _run_install_browser(args: argparse.Namespace) -> int:
    from app.commands.browser_install import run_install_browser

    return run_install_browser(args)


def _run_browser_check(args: argparse.Namespace) -> int:
    from app.commands.browser_check import run_browser_check

    return run_browser_check(args)


def _run_schedule(args: argparse.Namespace) -> int:
    from app.core.config import get_settings
    from app.core.database import Database
    from app.scheduler.service import execute_schedule

    cfg = get_settings()
    with Database(cfg.database_path) as db:
        return execute_schedule(args.schedule_id, db=db, settings=cfg)


def _run_schedule_command(args: argparse.Namespace) -> int:
    from app.commands.schedule import run_schedule_command

    return run_schedule_command(args)


def _add_status(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--run-id", type=int, help="查看单次运行详情")
    parser.add_argument("--failed", action="store_true", help="列出失败/待人工核验记录")
    parser.add_argument("--limit", type=int, default=20, help="返回条数上限")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出")


def _add_run_schedule(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--id",
        dest="schedule_id",
        required=True,
        choices=["daily", "monthly"],
        help="计划 ID（daily 或 monthly）",
    )


def _add_schedule_command(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--repair",
        action="store_true",
        help="按 SQLite 配置重新同步 Windows 计划任务（修复缺失/不一致）",
    )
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
            label="日常查新",
            description="飞书多维表格需求检索",
            icon="daily",
            schedule_kind="daily",
            parameters=DAILY_PARAMETERS,
        ),
        "monthly": TaskSpec(
            "monthly",
            "月度标准查新：托管清单作废标准代替检索、归档回写并删除旧托管记录",
            _run_monthly,
            _add_monthly,
            use_lock=True,
            label="月度查新",
            description="托管标准及替代标准检索",
            icon="monthly",
            schedule_kind="monthly",
            parameters=MONTHLY_PARAMETERS,
        ),
        "search": TaskSpec(
            "search",
            "单次/批量标准检索（只读，不下单不写飞书）",
            _run_search,
            _add_search,
            use_lock=True,
        ),
        "run-schedule": TaskSpec(
            "run-schedule",
            "Windows 计划任务触发入口：按计划 ID 动态解析参数并执行",
            _run_schedule,
            _add_run_schedule,
            use_lock=False,
        ),
        "schedule": TaskSpec(
            "schedule",
            "检查/修复 SQLite 与 Windows 计划任务一致性（默认仅检查）",
            _run_schedule_command,
            _add_schedule_command,
            use_lock=False,
        ),
        "install-browser": TaskSpec(
            "install-browser",
            "安装/更新 Playwright Chromium 运行资源（用于 EXE 初始化部署）",
            _run_install_browser,
            use_lock=False,
        ),
        "browser-check": TaskSpec(
            "browser-check",
            "启动无头 Chromium 自检（验证浏览器运行资源，供打包部署排障）",
            _run_browser_check,
            use_lock=False,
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
