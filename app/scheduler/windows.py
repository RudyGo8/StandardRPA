"""Windows 任务计划程序适配器（pywin32 COM，延迟导入，仅 Windows 可用）。"""

from __future__ import annotations

import calendar
import getpass
import hashlib
import platform
import sys
from dataclasses import dataclass
from datetime import datetime

from app.scheduler.models import ScheduleConfig, ScheduleError, next_run

TASK_CREATE_OR_UPDATE = 6
TASK_LOGON_INTERACTIVE_TOKEN = 3
TASK_RUNLEVEL_LIMITED = 0
TASK_ACTION_EXEC = 0
TASK_TRIGGER_DAILY = 2
TASK_TRIGGER_WEEKLY = 3
TASK_TRIGGER_MONTHLY = 4
TASK_INSTANCES_IGNORE_NEW = 2


@dataclass(frozen=True)
class TaskRegistration:
    """注册 Windows 计划任务所需的全部信息（路径/参数稳定，不包含业务参数）。"""

    schedule_id: str
    config: ScheduleConfig
    program_path: str
    program_arguments: str
    working_directory: str
    missed_policy: str = "catch_up_once"


@dataclass(frozen=True)
class TaskInfo:
    """Windows 侧计划任务状态；不存在时 exists=False。"""

    exists: bool
    enabled: bool = False
    program_path: str = ""
    arguments: str = ""
    xml_hash: str = ""


class WindowsTaskScheduler:
    """通过 Task Scheduler 2.0 COM 接口管理原生计划任务。"""

    def task_name(self, schedule_id: str) -> str:
        return f"StandardRPA-Schedule-{schedule_id.capitalize()}"

    @staticmethod
    def available() -> bool:
        if sys.platform != "win32":
            return False
        try:
            import pythoncom  # noqa: F401
            import win32com.client  # noqa: F401
        except Exception:
            return False
        return True

    def _service(self):
        if not self.available():
            raise ScheduleError(
                "当前环境不支持 Windows 计划任务（需要 Windows 与 pywin32）"
            )
        import win32com.client

        service = win32com.client.Dispatch("Schedule.Service")
        try:
            service.Connect()
            return service
        except Exception as exc:
            raise ScheduleError(f"连接 Windows 计划任务服务失败: {exc}") from exc

    def _root_folder(self, service):
        try:
            return service.GetFolder("\\")
        except Exception as exc:
            raise ScheduleError(f"打开 Windows 计划任务根目录失败: {exc}") from exc

    @staticmethod
    def _is_not_found(exc: Exception) -> bool:
        args = getattr(exc, "args", None)
        if not args:
            return False
        codes: list[int] = []
        if isinstance(args[0], int):
            codes.append(args[0])
        excepinfo = args[2] if len(args) >= 3 else None
        if isinstance(excepinfo, tuple):
            codes.extend(value for value in excepinfo if isinstance(value, int))
        return any((code & 0xFFFFFFFF) == 0x80070002 for code in codes)

    @staticmethod
    def _raw(obj):
        return getattr(obj, "_oleobj_", obj)

    @classmethod
    def _get(cls, obj, name: str):
        import pythoncom

        raw = cls._raw(obj)
        dispid = raw.GetIDsOfNames(name)
        result = raw.Invoke(dispid, 0, pythoncom.DISPATCH_PROPERTYGET, True)
        if type(result).__name__ == "PyIDispatch":
            import win32com.client

            return win32com.client.Dispatch(result)
        return result

    @classmethod
    def _put(cls, obj, name: str, value) -> None:
        import pythoncom

        raw = cls._raw(obj)
        dispid = raw.GetIDsOfNames(name)
        raw.Invoke(dispid, 0, pythoncom.DISPATCH_PROPERTYPUT, True, value)

    @staticmethod
    def _weekday_mask(weekdays: tuple[int, ...]) -> int:
        # Task Scheduler: Sunday=1, Monday=2 ... Saturday=64
        mask = 0
        for day in weekdays:
            mask |= 1 << ((day + 1) % 7)
        return mask

    @staticmethod
    def _month_mask(months: list[int]) -> int:
        # Task Scheduler: January=1 ... December=4096
        return sum(1 << (month - 1) for month in months)

    def _monthly_triggers(self, triggers, cfg: ScheduleConfig, boundary: str) -> None:
        def add_month_trigger(months: list[int], day: int, last_day: bool) -> None:
            if not months:
                return
            trigger = triggers.Create(TASK_TRIGGER_MONTHLY)
            self._put(trigger, "MonthsOfYear", self._month_mask(months))
            self._put(trigger, "RunOnLastDayOfMonth", last_day)
            self._put(trigger, "DaysOfMonth", 0 if last_day else 1 << (day - 1))
            self._put(trigger, "StartBoundary", boundary)
            self._put(trigger, "Enabled", True)

        day = cfg.day_of_month
        if day == 0:
            add_month_trigger(list(range(1, 13)), 0, True)
            return
        if day >= 29 and cfg.missing_day_policy == "last_day":
            # 拆分「存在该日的月份」与「不存在该日的月份（月末触发）」，
            # 既能精确表达 29/30/31 日缺失时转月末，也不会在月末重复触发。
            months_with = [
                month
                for month in range(1, 13)
                if month != 2 and calendar.monthrange(2024, month)[1] >= day
            ]
            months_without = [
                month for month in range(1, 13) if month not in months_with
            ]
            add_month_trigger(months_with, day, False)
            add_month_trigger(months_without, 0, True)
            return
        add_month_trigger(list(range(1, 13)), day, False)

    def _fill_trigger(self, task, registration: TaskRegistration) -> None:
        cfg = registration.config.normalized()
        triggers = self._get(task, "Triggers")
        triggers.Clear()
        now = datetime.now().astimezone()
        start = next_run(cfg, now)
        start_boundary = (start.astimezone() if start else now).strftime(
            "%Y-%m-%dT%H:%M:%S"
        )
        if cfg.frequency in ("daily", "weekdays", "weekly"):
            if cfg.frequency == "daily":
                trigger = triggers.Create(TASK_TRIGGER_DAILY)
                self._put(trigger, "DaysInterval", 1)
            else:
                trigger = triggers.Create(TASK_TRIGGER_WEEKLY)
                self._put(trigger, "WeeksInterval", 1)
                days = (0, 1, 2, 3, 4) if cfg.frequency == "weekdays" else cfg.weekdays
                self._put(trigger, "DaysOfWeek", self._weekday_mask(days))
            self._put(trigger, "StartBoundary", start_boundary)
            self._put(trigger, "Enabled", True)
        else:
            self._monthly_triggers(triggers, cfg, start_boundary)

    def _build_task(self, service, registration: TaskRegistration):
        """在内存中构建任务定义（不注册），便于独立校验 COM 属性设置。"""
        task = service.NewTask(0)
        info = self._get(task, "RegistrationInfo")
        self._put(info, "Description", "StandardRPA 标准查新定时任务")
        self._put(info, "Author", "StandardRPA")
        principal = self._get(task, "Principal")
        self._put(principal, "LogonType", TASK_LOGON_INTERACTIVE_TOKEN)
        self._put(principal, "RunLevel", TASK_RUNLEVEL_LIMITED)
        settings = self._get(task, "Settings")
        self._put(
            settings,
            "StartWhenAvailable",
            registration.missed_policy == "catch_up_once",
        )
        self._put(settings, "MultipleInstances", TASK_INSTANCES_IGNORE_NEW)
        self._put(settings, "ExecutionTimeLimit", "PT2H")
        self._put(settings, "DisallowStartIfOnBatteries", False)
        self._put(settings, "StopIfGoingOnBatteries", False)
        self._put(settings, "Enabled", True)
        self._fill_trigger(task, registration)
        actions = self._get(task, "Actions")
        actions.Clear()
        action = actions.Create(TASK_ACTION_EXEC)
        self._put(action, "Path", registration.program_path)
        self._put(action, "Arguments", registration.program_arguments)
        self._put(action, "WorkingDirectory", registration.working_directory)
        return task

    def register(self, registration: TaskRegistration) -> str:
        """注册/覆盖计划任务并返回任务 XML 哈希，用于一致性校验。"""
        try:
            service = self._service()
            folder = self._root_folder(service)
            task = self._build_task(service, registration)
            user = self._current_user()
            folder.RegisterTaskDefinition(
                self.task_name(registration.schedule_id),
                task,
                TASK_CREATE_OR_UPDATE,
                user,
                None,
                TASK_LOGON_INTERACTIVE_TOKEN,
                None,
            )
            task_info = self.inspect(registration.schedule_id)
            return task_info.xml_hash
        except ScheduleError:
            raise
        except Exception as exc:
            detail = _com_error_text(exc)
            raise ScheduleError(f"注册 Windows 计划任务失败: {detail}") from exc

    @staticmethod
    def _current_user() -> str:
        try:
            import win32api

            name = win32api.GetUserNameEx(2)
            if name:
                return str(name)
        except Exception:
            pass
        return getpass.getuser()

    def unregister(self, schedule_id: str) -> bool:
        try:
            import pywintypes

            folder = self._root_folder(self._service())
            name = self.task_name(schedule_id)
            try:
                folder.GetTask(name)
            except pywintypes.com_error as exc:
                if self._is_not_found(exc):
                    return False
                raise
            folder.DeleteTask(name, 0)
            return True
        except ScheduleError:
            raise
        except Exception as exc:
            raise ScheduleError(
                f"删除 Windows 计划任务失败: {_com_error_text(exc)}"
            ) from exc

    def inspect(self, schedule_id: str) -> TaskInfo:
        try:
            import pywintypes

            folder = self._root_folder(self._service())
            name = self.task_name(schedule_id)
            try:
                task = folder.GetTask(name)
            except pywintypes.com_error as exc:
                if self._is_not_found(exc):
                    return TaskInfo(exists=False)
                raise
            enabled = bool(self._get(task, "Enabled"))
            definition = self._get(task, "Definition")
            actions = self._get(definition, "Actions")
            program_path = ""
            arguments = ""
            if int(self._get(actions, "Count") or 0) > 0:
                action = actions.Item(1)
                program_path = str(self._get(action, "Path") or "")
                arguments = str(self._get(action, "Arguments") or "")
            xml = str(self._get(task, "Xml") or "")
            return TaskInfo(
                exists=True,
                enabled=enabled,
                program_path=program_path,
                arguments=arguments,
                xml_hash=hashlib.sha256(xml.encode("utf-8")).hexdigest(),
            )
        except ScheduleError:
            raise
        except Exception as exc:
            raise ScheduleError(
                f"查询 Windows 计划任务失败: {_com_error_text(exc)}"
            ) from exc

    def platform_label(self) -> str:
        return f"Windows Task Scheduler ({platform.system() or 'Windows'})"


def _com_error_text(exc: Exception) -> str:
    """保留真实 COM 失败原因（如权限不足、访问被拒绝），不输出堆栈。"""
    args = getattr(exc, "args", None)
    if args and len(args) >= 3:
        # pywintypes.com_error: (hresult, text, excepinfo, argerror)
        text = str(args[1] or "").strip()
        excepinfo = args[2]
        detail = ""
        if isinstance(excepinfo, tuple) and len(excepinfo) >= 3:
            detail = str(excepinfo[2] or "").strip()
        message = detail or text or str(exc)
        hresult = args[0]
        if isinstance(hresult, int):
            return f"{message} (0x{hresult & 0xFFFFFFFF:08X})"
        return message
    return str(exc)


# 供 CLI 直接使用的方法别名
__all__ = [
    "TaskInfo",
    "TaskRegistration",
    "WindowsTaskScheduler",
]
