"""调度服务：SQLite 配置、Windows 计划任务同步、实例去重与持久化排队。"""

from __future__ import annotations

import datetime
import json
import sqlite3
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from app.core.config import ROOT, Settings, get_settings
from app.core.database import Database
from app.core.exit_codes import EXIT_LOCK_CONFLICT, EXIT_OK
from app.core.logger import get_logger
from app.runtime.parameters import (
    beijing_now,
    daily_start_end,
    masked_parameters,
    parameters_to_argv,
)
from app.runtime.settings_store import resolve_task_parameters
from app.scheduler.models import (
    DEFAULT_SCHEDULES,
    ScheduleConfig,
    ScheduleError,
    latest_slot,
    next_run,
    slot_key,
)
from app.scheduler.windows import TaskInfo, TaskRegistration, WindowsTaskScheduler

log = get_logger(__name__)


def _now_iso() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


@dataclass(frozen=True)
class ScheduleRecord:
    schedule_id: str
    task_name: str
    config: ScheduleConfig
    enabled: bool
    program_path: str = ""
    program_args: str = ""
    last_slot: str = ""
    last_registered_at: str = ""
    registration_hash: str = ""
    updated_at: str = ""


@dataclass(frozen=True)
class ScheduleIssue:
    schedule_id: str
    code: str
    message: str


def build_program_command(schedule_id: str) -> tuple[str, str, str]:
    """返回稳定计划任务动作 (program_path, arguments, working_directory)。"""
    if getattr(sys, "frozen", False):
        return (
            sys.executable,
            f"run-schedule --id {schedule_id}",
            str(ROOT),
        )
    return (
        sys.executable,
        f"-m app.main run-schedule --id {schedule_id}",
        str(ROOT),
    )


def build_task_argv(
    task_name: str, params: Mapping[str, Any] | None = None
) -> list[str]:
    """GUI 手动执行：复用 CLI 入口与统一参数定义生成参数列表。"""
    from app.runtime.registry import get_tasks

    spec = get_tasks()[task_name]
    base = [sys.executable]
    if not getattr(sys, "frozen", False):
        base += ["-m", "app.main"]
    return base + [task_name] + parameters_to_argv(spec.parameters, params or {})


class ScheduleService:
    """计划任务的配置持久化与 Windows 侧状态同步。"""

    def __init__(
        self,
        db: Database,
        *,
        windows: Any | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.db = db
        self.windows = windows or WindowsTaskScheduler()
        self.settings = settings or get_settings()
        self.ensure_defaults()

    # ---- 持久化与默认配置 ----

    def ensure_defaults(self) -> None:
        now = _now_iso()
        with self.db.conn:
            for schedule_id, (task_name, config) in DEFAULT_SCHEDULES.items():
                program_path, program_args, _ = build_program_command(schedule_id)
                self.db.conn.execute(
                    "INSERT OR IGNORE INTO schedules "
                    "(id, task_name, config_json, enabled, program_path, "
                    "program_args, updated_at) VALUES (?, ?, ?, 0, ?, ?, ?)",
                    (
                        schedule_id,
                        task_name,
                        json.dumps(config.to_dict(), ensure_ascii=False),
                        program_path,
                        program_args,
                        now,
                    ),
                )

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> ScheduleRecord:
        try:
            config = ScheduleConfig.from_dict(json.loads(row["config_json"]))
        except (TypeError, ValueError):
            config = ScheduleConfig()
        return ScheduleRecord(
            schedule_id=str(row["id"]),
            task_name=str(row["task_name"]),
            config=config,
            enabled=bool(row["enabled"]),
            program_path=str(row["program_path"]),
            program_args=str(row["program_args"]),
            last_slot=str(row["last_slot"]),
            last_registered_at=str(row["last_registered_at"]),
            registration_hash=str(row["registration_hash"]),
            updated_at=str(row["updated_at"]),
        )

    def get(self, schedule_id: str) -> ScheduleRecord | None:
        row = self.db.conn.execute(
            "SELECT * FROM schedules WHERE id = ?", (schedule_id,)
        ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def list(self) -> list[ScheduleRecord]:
        rows = self.db.conn.execute("SELECT * FROM schedules ORDER BY id").fetchall()
        return [self._row_to_record(row) for row in rows]

    # ---- 配置修改 + Windows 注册（失败不改 SQLite 状态） ----

    def update(
        self,
        schedule_id: str,
        config: ScheduleConfig,
        *,
        enabled: bool | None = None,
    ) -> ScheduleRecord:
        existing = self.get(schedule_id)
        if existing is None:
            raise ScheduleError(f"未知计划: {schedule_id}")
        normalized = config.normalized()
        desired_enabled = existing.enabled if enabled is None else bool(enabled)
        program_path, program_args, working_dir = build_program_command(schedule_id)
        now = _now_iso()
        if desired_enabled:
            registration = TaskRegistration(
                schedule_id=schedule_id,
                config=normalized,
                program_path=program_path,
                program_arguments=program_args,
                working_directory=working_dir,
                missed_policy=self.settings.scheduler_missed_policy,
            )
            # 注册失败会抛 ScheduleError（含真实权限/COM 原因），此时不写数据库
            registration_hash = self.windows.register(registration)
            with self.db.conn:
                self.db.conn.execute(
                    "UPDATE schedules SET config_json = ?, enabled = 1, "
                    "program_path = ?, program_args = ?, registration_hash = ?, "
                    "last_registered_at = ?, updated_at = ? WHERE id = ?",
                    (
                        json.dumps(normalized.to_dict(), ensure_ascii=False),
                        program_path,
                        program_args,
                        registration_hash,
                        now,
                        now,
                        schedule_id,
                    ),
                )
        else:
            if existing.enabled:
                self.windows.unregister(schedule_id)
                with self.db.conn:
                    self.db.conn.execute(
                        "UPDATE scheduled_executions SET status = 'cancelled', "
                        "finished_at = ?, error = ? WHERE schedule_id = ? "
                        "AND status = 'queued'",
                        (now, "计划已停用，排队实例已取消", schedule_id),
                    )
            with self.db.conn:
                self.db.conn.execute(
                    "UPDATE schedules SET config_json = ?, enabled = 0, "
                    "program_path = ?, program_args = ?, registration_hash = '', "
                    "updated_at = ? WHERE id = ?",
                    (
                        json.dumps(normalized.to_dict(), ensure_ascii=False),
                        program_path,
                        program_args,
                        now,
                        schedule_id,
                    ),
                )
        record = self.get(schedule_id)
        assert record is not None
        return record

    def next_execution(self, schedule_id: str) -> datetime.datetime | None:
        record = self.get(schedule_id)
        if record is None or not record.enabled:
            return None
        return next_run(record.config, beijing_now())

    # ---- 一致性检查与修复 ----

    def check_consistency(self) -> list[ScheduleIssue]:
        issues: list[ScheduleIssue] = []
        for record in self.list():
            try:
                info: TaskInfo = self.windows.inspect(record.schedule_id)
            except ScheduleError as exc:
                issues.append(
                    ScheduleIssue(record.schedule_id, "unavailable", str(exc))
                )
                continue
            program_path, program_args, _ = build_program_command(record.schedule_id)
            if record.enabled:
                if not info.exists:
                    issues.append(
                        ScheduleIssue(
                            record.schedule_id,
                            "missing_task",
                            "SQLite 显示已启用，但 Windows 计划任务不存在",
                        )
                    )
                elif not info.enabled:
                    issues.append(
                        ScheduleIssue(
                            record.schedule_id,
                            "task_disabled",
                            "Windows 计划任务被外部禁用",
                        )
                    )
                elif (
                    info.program_path != program_path
                    or info.arguments != program_args
                    or (
                        record.registration_hash
                        and info.xml_hash != record.registration_hash
                    )
                ):
                    issues.append(
                        ScheduleIssue(
                            record.schedule_id,
                            "config_mismatch",
                            "Windows 计划任务与 SQLite 配置或程序路径不一致",
                        )
                    )
            elif info.exists:
                issues.append(
                    ScheduleIssue(
                        record.schedule_id,
                        "orphan_task",
                        "SQLite 显示已停用，但 Windows 仍存在计划任务",
                    )
                )
        return issues

    def repair(self) -> list[ScheduleIssue]:
        """按 SQLite 为准修复 Windows 计划任务；返回无法修复的错误。"""
        errors: list[ScheduleIssue] = []
        for record in self.list():
            try:
                if record.enabled:
                    program_path, program_args, working_dir = build_program_command(
                        record.schedule_id
                    )
                    registration = TaskRegistration(
                        schedule_id=record.schedule_id,
                        config=record.config,
                        program_path=program_path,
                        program_arguments=program_args,
                        working_directory=working_dir,
                        missed_policy=self.settings.scheduler_missed_policy,
                    )
                    registration_hash = self.windows.register(registration)
                    now = _now_iso()
                    with self.db.conn:
                        self.db.conn.execute(
                            "UPDATE schedules SET program_path = ?, program_args = ?, "
                            "registration_hash = ?, last_registered_at = ?, "
                            "updated_at = ? WHERE id = ?",
                            (
                                program_path,
                                program_args,
                                registration_hash,
                                now,
                                now,
                                record.schedule_id,
                            ),
                        )
                else:
                    self.windows.unregister(record.schedule_id)
            except ScheduleError as exc:
                errors.append(
                    ScheduleIssue(record.schedule_id, "repair_failed", str(exc))
                )
        return errors

    # ---- 计划实例与持久化排队 ----

    def get_execution(self, schedule_id: str, slot: str) -> sqlite3.Row | None:
        return self.db.conn.execute(
            "SELECT * FROM scheduled_executions WHERE schedule_id = ? AND slot_key = ?",
            (schedule_id, slot),
        ).fetchone()

    def claim_slot(
        self, schedule_id: str, slot: str, payload_json: str
    ) -> tuple[bool, int | None]:
        """原子占用计划实例；已存在返回 (False, 旧 id)，防止重复执行。"""
        now = _now_iso()
        try:
            with self.db.conn:
                cur = self.db.conn.execute(
                    "INSERT INTO scheduled_executions "
                    "(schedule_id, slot_key, status, params_snapshot, created_at, "
                    "started_at) VALUES (?, ?, 'running', ?, ?, ?)",
                    (schedule_id, slot, payload_json, now, now),
                )
                return True, int(cur.lastrowid)
        except sqlite3.IntegrityError:
            row = self.get_execution(schedule_id, slot)
            return False, int(row["id"]) if row is not None else None

    def queued_executions(self, schedule_id: str) -> list[sqlite3.Row]:
        return self.db.conn.execute(
            "SELECT * FROM scheduled_executions WHERE schedule_id = ? "
            "AND status = 'queued' ORDER BY id",
            (schedule_id,),
        ).fetchall()

    def claim_queued(self, execution_id: int) -> bool:
        with self.db.conn:
            cur = self.db.conn.execute(
                "UPDATE scheduled_executions SET status = 'running', "
                "started_at = ?, error = '' WHERE id = ? AND status = 'queued'",
                (_now_iso(), execution_id),
            )
        return cur.rowcount > 0

    def update_execution(self, execution_id: int, **fields: Any) -> None:
        allowed = {"status", "finished_at", "exit_code", "error", "params_snapshot"}
        updates = {key: value for key, value in fields.items() if key in allowed}
        if not updates:
            return
        cols = ", ".join(f"{key} = ?" for key in updates)
        with self.db.conn:
            self.db.conn.execute(
                f"UPDATE scheduled_executions SET {cols} WHERE id = ?",
                (*updates.values(), execution_id),
            )

    def recent_executions(self, schedule_id: str, limit: int = 10) -> list[dict]:
        rows = self.db.conn.execute(
            "SELECT * FROM scheduled_executions WHERE schedule_id = ? "
            "ORDER BY id DESC LIMIT ?",
            (schedule_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]


# ---- 定时执行入口 ----


def _json_payload(params: Mapping[str, Any], now: datetime.datetime) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "params": {
            key: value.isoformat() if isinstance(value, datetime.date) else value
            for key, value in params.items()
        }
    }
    if "date_mode" in params:
        start, end = daily_start_end(params, today=now.date())
        payload["start_date"] = start.isoformat() if start else None
        payload["end_date"] = end.isoformat() if end else None
    return payload


def _snapshot_text(payload: Mapping[str, Any]) -> str:
    snapshot = dict(payload.get("params") or {})
    if payload.get("start_date"):
        snapshot["resolved_start_date"] = payload["start_date"]
    if payload.get("end_date"):
        snapshot["resolved_end_date"] = payload["end_date"]
    return json.dumps(masked_parameters(snapshot), ensure_ascii=False, sort_keys=True)


def default_runner(
    record: ScheduleRecord, payload: Mapping[str, Any], snapshot: str
) -> int:
    """调用现有统一任务入口执行已解析参数（由 execute_task 负责加锁）。"""
    from app.runtime.executor import execute_task

    params = dict(payload.get("params") or {})
    task_name = record.task_name
    if task_name == "daily":
        from app.modules.standard.workflows.daily import run_daily

        start = (
            datetime.date.fromisoformat(payload["start_date"])
            if payload.get("start_date")
            else None
        )
        end = (
            datetime.date.fromisoformat(payload["end_date"])
            if payload.get("end_date")
            else None
        )

        def _daily() -> int:
            return run_daily(
                dry_run=bool(params.get("dry_run", False)),
                headless=bool(params.get("headless", True)),
                start_date=start,
                end_date=end,
                limit=params.get("limit"),
                notify=bool(params.get("notify", True)),
                trigger_source="schedule",
                schedule_id=record.schedule_id,
                params_snapshot=snapshot,
            )

        return execute_task(task_name, _daily, use_lock=True)

    if task_name == "monthly":
        from app.modules.standard.workflows.monthly_live import run_monthly

        def _monthly() -> int:
            return run_monthly(
                dry_run=bool(params.get("dry_run", False)),
                headless=bool(params.get("headless", True)),
                limit=params.get("limit"),
                notify=bool(params.get("notify", True)),
                trigger_source="schedule",
                schedule_id=record.schedule_id,
                params_snapshot=snapshot,
            )

        return execute_task(task_name, _monthly, use_lock=True)

    raise ScheduleError(f"计划任务不支持: {task_name}")


Runner = Callable[[ScheduleRecord, Mapping[str, Any], str], int]


def _execute_payload(
    service: ScheduleService,
    record: ScheduleRecord,
    execution_id: int,
    payload: Mapping[str, Any],
    runner: Runner,
) -> int:
    snapshot = _snapshot_text(payload)
    try:
        code = runner(record, payload, snapshot)
    except Exception as exc:  # 计划实例必须落失败状态，供后续核验
        log.exception("计划 %s 执行异常", record.schedule_id)
        service.update_execution(
            execution_id,
            status="failed",
            finished_at=_now_iso(),
            error=f"执行异常: {type(exc).__name__}",
        )
        return 1
    if code == EXIT_LOCK_CONFLICT:
        service.update_execution(
            execution_id,
            status="queued",
            error="任务锁冲突，已持久化排队等待下次调度补执行",
        )
        log.warning("计划 %s 遇到任务锁冲突，已持久化排队", record.schedule_id)
        return code
    service.update_execution(
        execution_id,
        status="succeeded" if code == EXIT_OK else "failed",
        finished_at=_now_iso(),
        exit_code=int(code),
        error="" if code == EXIT_OK else f"任务退出码 {code}",
    )
    return code


def execute_schedule(
    schedule_id: str,
    *,
    db: Database,
    now: datetime.datetime | None = None,
    windows: Any | None = None,
    settings: Settings | None = None,
    runner: Runner | None = None,
) -> int:
    """计划触发入口：启用检查 → 补排队/去重 → 动态参数 → 统一执行器。"""
    cfg = settings or get_settings()
    service = ScheduleService(db, windows=windows, settings=cfg)
    record = service.get(schedule_id)
    if record is None:
        log.error("未知计划: %s", schedule_id)
        return 2
    if not record.enabled:
        log.info("计划 %s 未启用，本次不执行", schedule_id)
        return EXIT_OK
    execute_runner = runner or default_runner
    current = now or beijing_now()
    if current.tzinfo is None:
        current = current.replace(tzinfo=beijing_now().tzinfo)

    # 1) 先补执行持久化排队的实例（锁冲突时保留排队状态，不丢弃）
    for queued in service.queued_executions(schedule_id):
        if not service.claim_queued(int(queued["id"])):
            continue
        try:
            payload = json.loads(queued["params_snapshot"])
        except (TypeError, ValueError):
            service.update_execution(
                int(queued["id"]),
                status="failed",
                finished_at=_now_iso(),
                error="排队参数损坏",
            )
            continue
        log.info("补执行计划 %s 的排队实例 #%s", schedule_id, queued["id"])
        code = _execute_payload(
            service, record, int(queued["id"]), payload, execute_runner
        )
        if code == EXIT_LOCK_CONFLICT:
            return code

    # 2) 计算最近一个应执行时段；唯一键防止同一计划实例重复执行
    slot = latest_slot(record.config, current)
    if slot is None:
        log.info("计划 %s 暂无匹配执行时段，跳过", schedule_id)
        return EXIT_OK
    key = slot_key(slot)
    existing = service.get_execution(schedule_id, key)
    if existing is not None:
        log.info(
            "计划 %s 时段 %s 已处理（状态=%s），跳过重复触发",
            schedule_id,
            key,
            existing["status"],
        )
        return EXIT_OK

    params = resolve_task_parameters(
        record.task_name,
        saved_values=_task_saved_params(db, record.task_name),
        settings=cfg,
    )
    payload = _json_payload(params, current)
    claimed, execution_id = service.claim_slot(
        schedule_id, key, json.dumps(payload, ensure_ascii=False)
    )
    if not claimed or execution_id is None:
        log.info("计划 %s 时段 %s 已被其他实例占用，跳过", schedule_id, key)
        return EXIT_OK
    with service.db.conn:
        service.db.conn.execute(
            "UPDATE schedules SET last_slot = ?, updated_at = ? WHERE id = ?",
            (key, _now_iso(), schedule_id),
        )
    log.info(
        "计划 %s 开始执行 时段=%s 参数=%s",
        schedule_id,
        key,
        _snapshot_text(payload),
    )
    return _execute_payload(service, record, execution_id, payload, execute_runner)


def _task_saved_params(db: Database, task_name: str) -> dict[str, Any]:
    row = db.conn.execute(
        "SELECT params_json FROM task_params WHERE task_name = ?", (task_name,)
    ).fetchone()
    if row is None:
        return {}
    try:
        value = json.loads(row[0])
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


__all__ = [
    "ScheduleIssue",
    "ScheduleRecord",
    "ScheduleService",
    "build_program_command",
    "build_task_argv",
    "default_runner",
    "execute_schedule",
]
