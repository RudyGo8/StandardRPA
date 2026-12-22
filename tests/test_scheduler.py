"""P8 调度测试：周期计算、启停、月末闰年、补执行、去重、冲突排队与一致性修复。"""

from __future__ import annotations

import datetime
import hashlib
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from app.core.database import Database
from app.core.exit_codes import EXIT_LOCK_CONFLICT, EXIT_OK
from app.runtime.settings_store import SettingsStore
from app.scheduler import service as service_module
from app.scheduler.models import (
    ScheduleConfig,
    ScheduleError,
    latest_slot,
    next_run,
)
from app.scheduler.service import (
    ScheduleService,
    build_program_command,
    execute_schedule,
)
from app.scheduler.windows import TaskInfo, TaskRegistration, WindowsTaskScheduler

BJ = datetime.timezone(datetime.timedelta(hours=8))


def dt(year: int, month: int, day: int, hour: int = 0, minute: int = 0):
    return datetime.datetime(year, month, day, hour, minute, tzinfo=BJ)


@dataclass
class FakeWindows:
    tasks: dict | None = None
    fail_register: str | None = None
    fail_inspect: str | None = None
    calls: list | None = None

    def __post_init__(self):
        self.tasks = self.tasks or {}
        self.calls = self.calls or []

    @staticmethod
    def _hash(registration: TaskRegistration) -> str:
        raw = repr(
            (
                registration.config.to_dict(),
                registration.program_path,
                registration.program_arguments,
                registration.missed_policy,
            )
        )
        return hashlib.sha256(raw.encode()).hexdigest()

    def register(self, registration: TaskRegistration) -> str:
        self.calls.append(("register", registration.schedule_id))
        if self.fail_register:
            raise ScheduleError(self.fail_register)
        digest = self._hash(registration)
        self.tasks[registration.schedule_id] = TaskInfo(
            exists=True,
            enabled=True,
            program_path=registration.program_path,
            arguments=registration.program_arguments,
            xml_hash=digest,
        )
        return digest

    def unregister(self, schedule_id: str) -> bool:
        self.calls.append(("unregister", schedule_id))
        return self.tasks.pop(schedule_id, None) is not None

    def inspect(self, schedule_id: str) -> TaskInfo:
        self.calls.append(("inspect", schedule_id))
        if self.fail_inspect:
            raise ScheduleError(self.fail_inspect)
        return self.tasks.get(schedule_id, TaskInfo(exists=False))


def make_service(tmp_path, windows=None):
    db = Database(tmp_path / "state.db")
    settings = SimpleNamespace(
        scheduler_missed_policy="catch_up_once",
        headless=True,
        notify_enabled=True,
        database_path=tmp_path / "state.db",
    )
    return ScheduleService(db, windows=windows or FakeWindows(), settings=settings), db


# ---- 时间计算 ----


def test_每天执行_下次时间与时段():
    cfg = ScheduleConfig(frequency="daily", time="09:00")
    assert next_run(cfg, dt(2026, 12, 22, 8, 59)) == dt(2026, 12, 22, 9, 0)
    assert next_run(cfg, dt(2026, 12, 22, 9, 0)) == dt(2026, 12, 23, 9, 0)
    assert next_run(cfg, dt(2026, 12, 31, 10, 0)) == dt(2027, 1, 1, 9, 0)
    assert latest_slot(cfg, dt(2026, 12, 22, 10, 0)) == dt(2026, 12, 22, 9, 0)


def test_周一至周五与每周指定日期():
    weekdays = ScheduleConfig(frequency="weekdays", time="09:00")
    # 2026-12-25 是周五
    assert next_run(weekdays, dt(2026, 12, 25, 9, 0)) == dt(2026, 12, 28, 9, 0)
    weekly = ScheduleConfig(frequency="weekly", time="08:30", weekdays=(1, 3))
    # 2026-12-22 周二 08:30 之后 → 周四
    assert next_run(weekly, dt(2026, 12, 22, 8, 30)) == dt(2026, 12, 24, 8, 30)
    # 周三 → 周四
    assert next_run(weekly, dt(2026, 12, 23, 12, 0)) == dt(2026, 12, 24, 8, 30)


def test_每月指定日期_缺失日期跳过或月末():
    skip = ScheduleConfig(frequency="monthly", time="07:00", day_of_month=31)
    # 2026 年 2 月没有 31 日 → 跳过
    assert next_run(skip, dt(2026, 1, 31, 7, 0)) == dt(2026, 3, 31, 7, 0)
    last = ScheduleConfig(
        frequency="monthly",
        time="07:00",
        day_of_month=31,
        missing_day_policy="last_day",
    )
    # 2027 非闰年 2 月 28 日
    assert next_run(last, dt(2027, 1, 31, 7, 0)) == dt(2027, 2, 28, 7, 0)
    # 2028 闰年 2 月 29 日
    assert next_run(last, dt(2028, 1, 31, 7, 0)) == dt(2028, 2, 29, 7, 0)


def test_每月29日_闰年边界():
    skip = ScheduleConfig(
        frequency="monthly", time="07:00", day_of_month=29, missing_day_policy="skip"
    )
    last = ScheduleConfig(
        frequency="monthly",
        time="07:00",
        day_of_month=29,
        missing_day_policy="last_day",
    )
    assert next_run(skip, dt(2027, 1, 29, 7, 0)) == dt(2027, 3, 29, 7, 0)
    assert next_run(last, dt(2027, 1, 29, 7, 0)) == dt(2027, 2, 28, 7, 0)
    assert next_run(skip, dt(2028, 1, 29, 7, 0)) == dt(2028, 2, 29, 7, 0)


def test_每月最后一天():
    cfg = ScheduleConfig(frequency="monthly", time="07:00", day_of_month=0)
    assert next_run(cfg, dt(2026, 1, 31, 7, 0)) == dt(2026, 2, 28, 7, 0)
    assert next_run(cfg, dt(2026, 2, 28, 7, 0)) == dt(2026, 3, 31, 7, 0)
    assert next_run(cfg, dt(2028, 2, 29, 7, 0)) == dt(2028, 3, 31, 7, 0)


def test_错过计划_最近时段补执行一次():
    cfg = ScheduleConfig(frequency="daily", time="09:00")
    woke = dt(2026, 12, 22, 15, 30)
    slot = latest_slot(cfg, woke)
    assert slot == dt(2026, 12, 22, 9, 0)
    # 同一天稍后再次触发仍是同一时段，用于实例去重
    assert latest_slot(cfg, dt(2026, 12, 22, 23, 0)) == slot


def test_调度配置校验():
    with pytest.raises(ScheduleError):
        ScheduleConfig(frequency="daily", time="25:00").validate()
    with pytest.raises(ScheduleError):
        ScheduleConfig(frequency="weekly", weekdays=()).validate()
    with pytest.raises(ScheduleError):
        ScheduleConfig(frequency="monthly", day_of_month=32).validate()
    with pytest.raises(ScheduleError):
        ScheduleConfig(frequency="monthly", missing_day_policy="bad").validate()
    normalized = ScheduleConfig(frequency="weekly", weekdays=(4, 1, 1)).normalized()
    assert normalized.weekdays == (1, 4)


# ---- 计划启停、参数修改、调度注册失败、一致性 ----


def test_默认计划关闭_用户主动启用后才注册(tmp_path):
    windows = FakeWindows()
    service, db = make_service(tmp_path, windows)
    records = {item.schedule_id: item for item in service.list()}
    assert set(records) == {"daily", "monthly"}
    assert records["daily"].enabled is False
    assert records["monthly"].enabled is False
    assert records["daily"].config.time == "09:00"
    assert records["monthly"].config.time == "07:00"
    assert records["monthly"].config.day_of_month == 1
    assert windows.calls == []  # 初次安装不注册任何真实任务

    # 停用状态下修改配置不需要访问 Windows
    updated = service.update(
        "daily", ScheduleConfig(frequency="weekdays", time="08:00")
    )
    assert updated.enabled is False
    assert updated.config.frequency == "weekdays"
    assert windows.calls == []

    enabled = service.update("daily", updated.config, enabled=True)
    assert enabled.enabled is True
    assert enabled.registration_hash
    assert windows.calls == [("register", "daily")]
    assert service.next_execution("daily") is not None
    db.close()


def test_计划启停_启用后停用并取消排队(tmp_path):
    windows = FakeWindows()
    service, db = make_service(tmp_path, windows)
    record = service.get("daily")
    assert record is not None
    service.update("daily", record.config, enabled=True)
    service.update("monthly", service.get("monthly").config, enabled=True)
    assert set(windows.tasks) == {"daily", "monthly"}

    service.update("daily", service.get("daily").config, enabled=False)
    assert "daily" not in windows.tasks
    assert service.get("daily").enabled is False
    assert service.next_execution("daily") is None
    db.close()


def test_调度注册失败_反馈真实原因且状态不虚假启用(tmp_path):
    windows = FakeWindows(fail_register="访问被拒绝 (0x80070005)")
    service, db = make_service(tmp_path, windows)
    record = service.get("daily")
    with pytest.raises(ScheduleError, match="访问被拒绝"):
        service.update("daily", record.config, enabled=True)
    stored = service.get("daily")
    assert stored.enabled is False
    assert stored.registration_hash == ""
    assert service.next_execution("daily") is None
    db.close()


def test_修改配置失败时保留旧已启用状态(tmp_path):
    windows = FakeWindows()
    service, db = make_service(tmp_path, windows)
    service.update("daily", service.get("daily").config, enabled=True)
    old_config = service.get("daily").config
    old_hash = service.get("daily").registration_hash
    windows.fail_register = "权限不足"
    with pytest.raises(ScheduleError):
        service.update("daily", ScheduleConfig(frequency="daily", time="10:30"))
    stored = service.get("daily")
    assert stored.enabled is True
    assert stored.config == old_config
    assert stored.registration_hash == old_hash
    # 修改成功后同步更新
    windows.fail_register = None
    changed = service.update("daily", ScheduleConfig(frequency="daily", time="10:30"))
    assert changed.config.time == "10:30"
    assert changed.registration_hash != old_hash
    db.close()


def test_SQLite与Windows状态一致性检查与修复(tmp_path):
    windows = FakeWindows()
    service, db = make_service(tmp_path, windows)
    service.update("daily", service.get("daily").config, enabled=True)
    service.update("monthly", service.get("monthly").config, enabled=False)

    # 1) 外部删除任务
    windows.tasks.pop("daily")
    # 2) 外部残留停用任务
    windows.tasks["monthly"] = TaskInfo(
        exists=True, enabled=True, program_path="old.exe", arguments="old"
    )
    issues = {issue.schedule_id: issue.code for issue in service.check_consistency()}
    assert issues["daily"] == "missing_task"
    assert issues["monthly"] == "orphan_task"

    errors = service.repair()
    assert errors == []
    assert service.check_consistency() == []
    assert windows.tasks["daily"].program_path
    assert "monthly" not in windows.tasks

    # 3) 程序路径/配置哈希不一致
    info = windows.tasks["daily"]
    windows.tasks["daily"] = TaskInfo(
        exists=True,
        enabled=True,
        program_path=info.program_path,
        arguments=info.arguments,
        xml_hash="stale",
    )
    assert service.check_consistency()[0].code == "config_mismatch"

    # 4) Windows 外部禁用任务
    windows.tasks["daily"] = TaskInfo(
        exists=True,
        enabled=False,
        program_path=info.program_path,
        arguments=info.arguments,
        xml_hash=info.xml_hash,
    )
    assert service.check_consistency()[0].code == "task_disabled"

    # 5) 修复失败反馈真实原因
    windows.fail_inspect = "计划任务服务不可用"
    issues = service.check_consistency()
    assert {issue.code for issue in issues} == {"unavailable"}
    windows.fail_inspect = None
    windows.fail_register = "拒绝访问"
    errors = service.repair()
    assert errors and errors[0].code == "repair_failed"
    db.close()


def test_计划不存在的任务卸载与排队的原子占用(tmp_path):
    windows = FakeWindows()
    service, db = make_service(tmp_path, windows)
    assert windows.unregister("daily") is False
    claimed, first_id = service.claim_slot("daily", "2026-12-22T09:00+08:00", "{}")
    assert claimed is True and first_id is not None
    claimed2, second_id = service.claim_slot("daily", "2026-12-22T09:00+08:00", "{}")
    assert claimed2 is False and second_id == first_id
    db.close()


# ---- 触发执行、去重、排队 ----


def _prepare_enabled(tmp_path, *, enabled=True):
    db = Database(tmp_path / "state.db")
    settings = SimpleNamespace(
        scheduler_missed_policy="catch_up_once",
        headless=True,
        notify_enabled=True,
        database_path=tmp_path / "state.db",
    )
    windows = FakeWindows()
    service = ScheduleService(db, windows=windows, settings=settings)
    if enabled:
        service.update("daily", service.get("daily").config, enabled=True)
    return db, settings, windows, service


def test_计划未启用不执行且不创建实例(tmp_path):
    db, settings, windows, service = _prepare_enabled(tmp_path, enabled=False)
    calls = []
    code = execute_schedule(
        "daily",
        db=db,
        now=dt(2026, 12, 22, 9, 5),
        windows=windows,
        settings=settings,
        runner=lambda *args: calls.append(args) or EXIT_OK,
    )
    assert code == EXIT_OK
    assert calls == []
    assert (
        db.conn.execute("SELECT COUNT(*) FROM scheduled_executions").fetchone()[0] == 0
    )
    db.close()


def test_计划触发_动态参数与重复触发去重(tmp_path):
    db, settings, windows, service = _prepare_enabled(tmp_path)
    SettingsStore(db).save_task_params(
        "daily", {"date_mode": "yesterday", "limit": 2, "dry_run": True}
    )
    calls = []

    def runner(record, payload, snapshot):
        calls.append((record.schedule_id, payload, snapshot))
        return EXIT_OK

    now = dt(2026, 12, 22, 9, 5)
    assert (
        execute_schedule(
            "daily", db=db, now=now, windows=windows, settings=settings, runner=runner
        )
        == EXIT_OK
    )
    assert len(calls) == 1
    record, payload, snapshot = calls[0]
    assert record == "daily"
    assert payload["params"]["limit"] == 2
    assert payload["params"]["dry_run"] is True
    assert payload["params"]["headless"] is True  # 系统配置提供默认
    assert payload["start_date"] == "2026-12-21"
    assert payload["end_date"] == "2026-12-21"
    assert "2026-12-21" in snapshot
    row = db.conn.execute("SELECT * FROM scheduled_executions").fetchone()
    assert row["status"] == "succeeded"
    assert row["exit_code"] == 0

    # 同一时段重复触发不会重复执行
    assert (
        execute_schedule(
            "daily",
            db=db,
            now=dt(2026, 12, 22, 10, 0),
            windows=windows,
            settings=settings,
            runner=runner,
        )
        == EXIT_OK
    )
    assert len(calls) == 1

    # 第二天新时段正常执行（相对日期重新计算）
    assert (
        execute_schedule(
            "daily",
            db=db,
            now=dt(2026, 12, 23, 9, 2),
            windows=windows,
            settings=settings,
            runner=runner,
        )
        == EXIT_OK
    )
    assert len(calls) == 2
    assert calls[1][1]["start_date"] == "2026-12-22"
    assert calls[1][1]["end_date"] == "2026-12-22"
    db.close()


def test_计划触发_任务锁冲突持久化排队并补执行(tmp_path):
    db, settings, windows, service = _prepare_enabled(tmp_path)
    SettingsStore(db).save_task_params("daily", {"date_mode": "today"})
    observed = []
    codes = [EXIT_LOCK_CONFLICT, EXIT_LOCK_CONFLICT, EXIT_OK]

    def runner(record, payload, snapshot):
        observed.append(payload)
        return codes.pop(0) if codes else EXIT_OK

    now = dt(2026, 12, 22, 9, 5)
    code = execute_schedule(
        "daily", db=db, now=now, windows=windows, settings=settings, runner=runner
    )
    assert code == EXIT_LOCK_CONFLICT
    rows = service.recent_executions("daily")
    assert rows[0]["status"] == "queued"
    saved_payload = rows[0]["params_snapshot"]
    assert "2026-12-22" in saved_payload

    # 下一次触发先补执行排队实例；仍冲突则继续保留排队，不静默丢弃
    next_day = dt(2026, 12, 23, 9, 2)
    code = execute_schedule(
        "daily", db=db, now=next_day, windows=windows, settings=settings, runner=runner
    )
    assert code == EXIT_LOCK_CONFLICT
    assert len(observed) == 2
    assert observed[1]["start_date"] == "2026-12-22"  # 排队实例保留原执行日期参数
    assert service.recent_executions("daily")[0]["status"] == "queued"

    # 锁释放后补执行成功，随后同次触发继续执行当天时段
    code = execute_schedule(
        "daily", db=db, now=next_day, windows=windows, settings=settings, runner=runner
    )
    assert code == EXIT_OK
    assert len(observed) == 4  # 排队实例 + 新时段
    assert observed[2]["start_date"] == "2026-12-22"
    assert observed[3]["start_date"] == "2026-12-23"
    statuses = [row["status"] for row in service.recent_executions("daily")]
    assert statuses.count("succeeded") == 2
    assert "queued" not in statuses
    db.close()


def test_计划触发_运行异常记录失败实例(tmp_path):
    db, settings, windows, service = _prepare_enabled(tmp_path)

    def runner(*args):
        raise RuntimeError("boom")

    code = execute_schedule(
        "daily",
        db=db,
        now=dt(2026, 12, 22, 9, 1),
        windows=windows,
        settings=settings,
        runner=runner,
    )
    assert code == 1
    row = service.recent_executions("daily")[0]
    assert row["status"] == "failed"
    assert "RuntimeError" in row["error"]
    db.close()


def test_计划触发_月度计划与失败退出码(tmp_path):
    db, settings, windows, service = _prepare_enabled(tmp_path)
    service.update(
        "monthly",
        ScheduleConfig(frequency="monthly", time="07:00", day_of_month=1),
        enabled=True,
    )
    calls = []
    code = execute_schedule(
        "monthly",
        db=db,
        now=dt(2026, 12, 1, 7, 3),
        windows=windows,
        settings=settings,
        runner=lambda r, p, s: calls.append((r.schedule_id, p)) or 1,
    )
    assert code == 1
    assert calls and calls[0][0] == "monthly"
    assert "start_date" not in calls[0][1]
    row = service.recent_executions("monthly")[0]
    assert row["status"] == "failed" and row["exit_code"] == 1
    db.close()


def test_程序路径与参数_开发环境稳定并包含计划ID(monkeypatch):
    program, args, workdir = build_program_command("daily")
    assert program.endswith(("python.exe", "python"))
    assert args == "-m app.main run-schedule --id daily"
    assert workdir

    monkeypatch.setattr(service_module.sys, "frozen", True, raising=False)
    monkeypatch.setattr(
        service_module.sys, "executable", r"C:\Apps\StandardRPA\StandardRPA.exe"
    )
    program, args, workdir = build_program_command("monthly")
    assert program == r"C:\Apps\StandardRPA\StandardRPA.exe"
    assert args == "run-schedule --id monthly"


def test_Windows计划任务掩码与周期转换():
    assert WindowsTaskScheduler._weekday_mask((0, 1, 2, 3, 4)) == 0b0111110
    assert WindowsTaskScheduler._weekday_mask((6,)) == 0b0000001
    assert WindowsTaskScheduler._month_mask([1, 2, 12]) == 0b100000000011


class _FakeCom:
    def __init__(self, attrs=None) -> None:
        self.attrs = dict(attrs or {})

    def __getattr__(self, name):
        if name in self.attrs:
            return self.attrs[name]
        raise AttributeError(name)


class _FakeCollection:
    def __init__(self, child_factory) -> None:
        self.items = []
        self.child_factory = child_factory
        self.cleared = 0

    def Clear(self):  # noqa: N802
        self.cleared += 1

    def Create(self, kind):  # noqa: N802
        item = self.child_factory(kind)
        self.items.append(item)
        return item

    @property
    def Count(self):  # noqa: N802
        return len(self.items)

    def Item(self, index):  # noqa: N802
        return self.items[index - 1]


def test_Windows注册_在服务对象上创建任务并注册动作(tmp_path, monkeypatch):
    from app.scheduler.windows import TaskRegistration, WindowsTaskScheduler

    events = []
    triggers = _FakeCollection(lambda kind: _FakeCom())
    actions = _FakeCollection(lambda kind: _FakeCom())
    task = _FakeCom(
        {
            "RegistrationInfo": _FakeCom(),
            "Principal": _FakeCom(),
            "Settings": _FakeCom(),
            "Triggers": triggers,
            "Actions": actions,
        }
    )

    class FakeFolder:
        def RegisterTaskDefinition(self, *args):
            events.append(("register", args[0]))

    folder = FakeFolder()

    class FakeService:
        def NewTask(self, flags):
            events.append(("new_task", flags))
            return task

        def GetFolder(self, path):
            events.append(("get_folder", path))
            return folder

    scheduler = WindowsTaskScheduler()
    monkeypatch.setattr(scheduler, "_service", lambda: FakeService())
    monkeypatch.setattr(scheduler, "_current_user", lambda: "DOMAIN\\user")
    monkeypatch.setattr(
        scheduler, "inspect", lambda sid: TaskInfo(True, True, xml_hash="hash")
    )

    def fake_get(obj, name):
        return obj.attrs[name]

    def fake_put(obj, name, value):
        obj.attrs[name] = value

    monkeypatch.setattr(
        WindowsTaskScheduler,
        "_get",
        classmethod(lambda cls, obj, name: fake_get(obj, name)),
    )
    monkeypatch.setattr(
        WindowsTaskScheduler,
        "_put",
        classmethod(lambda cls, obj, name, value: fake_put(obj, name, value)),
    )

    registration = TaskRegistration(
        "daily",
        ScheduleConfig(frequency="daily", time="09:00"),
        r"C:\Apps\StandardRPA.exe",
        "run-schedule --id daily",
        r"C:\Apps",
    )
    digest = scheduler.register(registration)
    assert digest == "hash"
    assert ("new_task", 0) in events
    assert ("register", "StandardRPA-Schedule-Daily") in events
    assert task.attrs["Settings"].attrs["StartWhenAvailable"] is True
    assert triggers.items and triggers.items[0].attrs["DaysInterval"] == 1
    assert triggers.items[0].attrs["StartBoundary"]
    action = actions.items[0]
    assert action.attrs["Path"] == r"C:\Apps\StandardRPA.exe"
    assert action.attrs["Arguments"] == "run-schedule --id daily"
    assert action.attrs["WorkingDirectory"] == r"C:\Apps"


def test_Windows计划任务_未找到错误识别():
    from app.scheduler.windows import WindowsTaskScheduler

    assert WindowsTaskScheduler._is_not_found(
        Exception(
            -2147352567, "发生意外。", (0, None, None, None, 0, -2147024894), None
        )
    )
    assert WindowsTaskScheduler._is_not_found(Exception(-2147024894, "not found"))
    assert not WindowsTaskScheduler._is_not_found(
        Exception(-2147352567, "拒绝访问", (0, None, None, None, 0, -2147024891), None)
    )
    assert not WindowsTaskScheduler._is_not_found(Exception("plain"))
