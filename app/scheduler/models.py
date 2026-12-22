"""调度配置模型与纯函数时间计算（北京时间，支持月末/闰年/补执行）。"""

from __future__ import annotations

import calendar
import datetime
import re
from dataclasses import dataclass
from typing import Any

from app.runtime.parameters import BEIJING_TZ

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_FREQUENCIES = ("daily", "weekdays", "weekly", "monthly")


class ScheduleError(ValueError):
    """调度配置或 Windows 计划任务操作失败。"""


def _localize(value: datetime.datetime) -> datetime.datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=BEIJING_TZ)
    return value.astimezone(BEIJING_TZ)


@dataclass(frozen=True)
class ScheduleConfig:
    """一个任务的执行周期配置；daily 用 frequency/weekdays，monthly 用 day_of_month。"""

    frequency: str = "daily"
    time: str = "09:00"
    weekdays: tuple[int, ...] = ()  # 0=周一 ... 6=周日（仅 weekly 使用）
    day_of_month: int = 1  # 0 表示每月最后一天；monthly 使用
    missing_day_policy: str = "skip"  # skip / last_day

    def validate(self) -> None:
        if self.frequency not in _FREQUENCIES:
            raise ScheduleError(f"不支持的执行周期: {self.frequency}")
        if not _TIME_RE.match(self.time):
            raise ScheduleError("执行时间格式应为 HH:mm")
        if self.frequency == "monthly":
            if not 0 <= self.day_of_month <= 31:
                raise ScheduleError("每月执行日期必须在 1-31 或最后一天")
            if self.missing_day_policy not in ("skip", "last_day"):
                raise ScheduleError("缺失日期策略仅支持 skip 或 last_day")
        if self.frequency == "weekly":
            cleaned = tuple(sorted(set(self.weekdays)))
            if not cleaned or any(not 0 <= day <= 6 for day in cleaned):
                raise ScheduleError("每周执行至少选择一个有效星期")
        if self.weekdays and any(not 0 <= day <= 6 for day in self.weekdays):
            raise ScheduleError("星期配置必须在 0-6 之间")

    def normalized(self) -> ScheduleConfig:
        self.validate()
        weekdays = (
            tuple(sorted(set(self.weekdays))) if self.frequency == "weekly" else ()
        )
        day = 1 if self.frequency != "monthly" else self.day_of_month
        policy = "skip" if self.frequency != "monthly" else self.missing_day_policy
        return ScheduleConfig(
            frequency=self.frequency,
            time=self.time,
            weekdays=weekdays,
            day_of_month=day,
            missing_day_policy=policy,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "frequency": self.frequency,
            "time": self.time,
            "weekdays": list(self.weekdays),
            "day_of_month": self.day_of_month,
            "missing_day_policy": self.missing_day_policy,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> ScheduleConfig:
        raw = data or {}
        weekdays = raw.get("weekdays") or []
        return cls(
            frequency=str(raw.get("frequency", "daily")),
            time=str(raw.get("time", "09:00")),
            weekdays=tuple(int(day) for day in weekdays),
            day_of_month=int(raw.get("day_of_month", 1)),
            missing_day_policy=str(raw.get("missing_day_policy", "skip")),
        )


# 首次安装默认值：关闭由用户主动启用
DEFAULT_SCHEDULES: dict[str, tuple[str, ScheduleConfig]] = {
    "daily": ("daily", ScheduleConfig(frequency="daily", time="09:00")),
    "monthly": (
        "monthly",
        ScheduleConfig(frequency="monthly", time="07:00", day_of_month=1),
    ),
}
TASK_FOR_SCHEDULE = {"daily": "daily", "monthly": "monthly"}


def parse_time(value: str) -> datetime.time:
    if not _TIME_RE.match(value):
        raise ScheduleError("执行时间格式应为 HH:mm")
    hour, minute = value.split(":")
    return datetime.time(int(hour), int(minute))


def monthly_candidate(
    config: ScheduleConfig, year: int, month: int
) -> datetime.datetime | None:
    """返回某月触发时间；指定日期不存在且策略为 skip 时返回 None。"""
    days_in_month = calendar.monthrange(year, month)[1]
    if config.day_of_month == 0:
        day = days_in_month
    elif config.day_of_month <= days_in_month:
        day = config.day_of_month
    elif config.missing_day_policy == "last_day":
        day = days_in_month
    else:
        return None
    clock = parse_time(config.time)
    return datetime.datetime(
        year, month, day, clock.hour, clock.minute, tzinfo=BEIJING_TZ
    )


def _occurs_on(config: ScheduleConfig, day: datetime.date) -> bool:
    if config.frequency == "daily":
        return True
    if config.frequency == "weekdays":
        return day.weekday() < 5
    if config.frequency == "weekly":
        return day.weekday() in config.weekdays
    return False


def next_run(
    config: ScheduleConfig, after: datetime.datetime
) -> datetime.datetime | None:
    """严格晚于 after 的下一次触发时间。"""
    config = config.normalized()
    base = _localize(after)
    clock = parse_time(config.time)
    if config.frequency == "monthly":
        year, month = base.year, base.month
        for _ in range(48):
            candidate = monthly_candidate(config, year, month)
            if candidate is not None and candidate > base:
                return candidate
            month += 1
            if month > 12:
                month = 1
                year += 1
        return None
    day = base.date()
    for _ in range(400):
        if _occurs_on(config, day):
            candidate = datetime.datetime.combine(day, clock, tzinfo=BEIJING_TZ)
            if candidate > base:
                return candidate
        day += datetime.timedelta(days=1)
    return None


def latest_slot(
    config: ScheduleConfig, at: datetime.datetime
) -> datetime.datetime | None:
    """不晚于 at 的最近一次触发时间（用于计划实例去重与错过补执行）。"""
    config = config.normalized()
    base = _localize(at)
    clock = parse_time(config.time)
    if config.frequency == "monthly":
        year, month = base.year, base.month
        for _ in range(48):
            candidate = monthly_candidate(config, year, month)
            if candidate is not None and candidate <= base:
                return candidate
            month -= 1
            if month < 1:
                month = 12
                year -= 1
        return None
    day = base.date()
    for _ in range(400):
        if _occurs_on(config, day):
            candidate = datetime.datetime.combine(day, clock, tzinfo=BEIJING_TZ)
            if candidate <= base:
                return candidate
        day -= datetime.timedelta(days=1)
    return None


def slot_key(value: datetime.datetime) -> str:
    """计划实例唯一键：北京时间分钟精度 ISO 字符串。"""
    return _localize(value).replace(second=0, microsecond=0).isoformat()
