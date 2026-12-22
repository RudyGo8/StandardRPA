"""任务运行上下文与结果模型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class ItemStatus(StrEnum):
    """单条需求处理状态。"""

    SUCCESS = "success"
    FAILED = "failed"
    SKIPPED = "skipped"
    NEEDS_REVIEW = "needs_review"


@dataclass(frozen=True)
class TaskContext:
    """一次任务运行的上下文选项。"""

    dry_run: bool = False
    headless: bool | None = None
    task_name: str = "daily"
    started_at: datetime = field(default_factory=datetime.now)


@dataclass
class ItemResult:
    """单条需求处理结果；业务完成状态与通知状态分开记录。"""

    record_id: str
    std_no: str
    status: ItemStatus
    business_done: bool = False
    notified: bool = False
    error: str = ""


@dataclass
class TaskResult:
    """整批任务结果汇总。"""

    items: list[ItemResult] = field(default_factory=list)

    def add(self, item: ItemResult) -> None:
        self.items.append(item)

    def _count(self, status: ItemStatus) -> int:
        return sum(1 for item in self.items if item.status is status)

    @property
    def ok_count(self) -> int:
        return self._count(ItemStatus.SUCCESS)

    @property
    def fail_count(self) -> int:
        return self._count(ItemStatus.FAILED)

    @property
    def skip_count(self) -> int:
        return self._count(ItemStatus.SKIPPED)

    @property
    def review_count(self) -> int:
        return self._count(ItemStatus.NEEDS_REVIEW)

    @property
    def exit_code(self) -> int:
        return 0 if self.fail_count == 0 and self.review_count == 0 else 1
