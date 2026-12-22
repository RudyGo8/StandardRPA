"""计划任务一致性检查与修复命令（只操作 StandardRPA 自有任务名）。"""

from __future__ import annotations

import json
import sys

from app.core.config import get_settings
from app.core.database import Database
from app.core.exit_codes import EXIT_FAILURE, EXIT_OK
from app.scheduler.service import ScheduleService


def run_schedule_command(args) -> int:
    cfg = get_settings()
    repair = bool(getattr(args, "repair", False))
    with Database(cfg.database_path) as db:
        service = ScheduleService(db, settings=cfg)
        issues = service.check_consistency()
        errors = service.repair() if repair else []
        after = service.check_consistency() if repair else issues
        schedules = []
        for record in service.list():
            next_run = service.next_execution(record.schedule_id)
            schedules.append(
                {
                    "id": record.schedule_id,
                    "task_name": record.task_name,
                    "enabled": record.enabled,
                    "config": record.config.to_dict(),
                    "next_run": next_run.isoformat() if next_run else "",
                    "program_path": record.program_path,
                    "program_args": record.program_args,
                }
            )
    payload = {
        "schedules": schedules,
        "issues": [issue.__dict__ for issue in issues],
        "repaired": repair,
        "repair_errors": [error.__dict__ for error in errors],
        "remaining_issues": [issue.__dict__ for issue in after],
    }
    if getattr(args, "json", False):
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    else:
        for item in schedules:
            state = "已启用" if item["enabled"] else "已停用"
            next_text = item["next_run"] or "未计划"
            sys.stdout.write(
                f"{item['id']}: {state}, 下次执行={next_text}, "
                f"配置={json.dumps(item['config'], ensure_ascii=False)}\n"
            )
        for issue in issues:
            sys.stdout.write(f"[不一致] {issue.schedule_id}: {issue.message}\n")
        for error in errors:
            sys.stdout.write(f"[修复失败] {error.schedule_id}: {error.message}\n")
        if repair:
            sys.stdout.write(
                "调度修复完成"
                + (f"，剩余 {len(after)} 项不一致" if after else "，状态一致")
                + "\n"
            )
    if errors or after:
        return EXIT_FAILURE
    return EXIT_OK
