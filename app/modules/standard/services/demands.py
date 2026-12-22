"""需求表读取：拉取待处理的外部标准查新需求。"""

from __future__ import annotations

import datetime

from app.adapters.feishu.bitable import BitableClient
from app.core.errors import BusinessError
from app.core.logger import get_logger
from app.modules.standard.models import Demand
from app.modules.standard.services.mapping import (
    DEMAND_DONE,
    DEMAND_STD_NAME,
    DEMAND_STD_NO,
    DEMAND_SUBMIT_TIME,
    DONE_VALUE,
    has_standard_link,
    parse_text_field,
)

log = get_logger(__name__)


class DemandService:
    """从飞书需求表读取待处理需求。"""

    def __init__(self, bitable: BitableClient, table_id: str) -> None:
        self._bitable = bitable
        self._table_id = table_id

    def pending_demands(
        self,
        *,
        start_date: datetime.date | None = None,
        end_date: datetime.date | None = None,
    ) -> list[Demand]:
        """查询待处理需求；默认昨天至今天，也可指定提交日期范围（含首尾）。"""
        today = datetime.date.today()
        custom_range = start_date is not None or end_date is not None
        if custom_range and start_date and end_date and end_date < start_date:
            raise BusinessError("结束日期不能早于开始日期")
        if custom_range:
            start_day = start_date or (today - datetime.timedelta(days=1))
            end_day = end_date or today
            start = datetime.datetime.combine(start_day, datetime.time.min)
            end = datetime.datetime.combine(
                end_day + datetime.timedelta(days=1), datetime.time.min
            )
            conditions = [
                {
                    "field_name": DEMAND_DONE,
                    "operator": "isNot",
                    "value": [DONE_VALUE],
                }
            ]
            log.info("按提交日期范围查询需求: %s 至 %s", start_day, end_day)
        else:
            start = datetime.datetime.combine(
                today - datetime.timedelta(days=1), datetime.time.min
            )
            end = datetime.datetime.combine(
                today + datetime.timedelta(days=1), datetime.time.min
            )
            conditions = [
                {
                    "field_name": DEMAND_SUBMIT_TIME,
                    "operator": "isGreater",
                    "value": ["ExactDate", str(int(start.timestamp() * 1000))],
                },
                {
                    "field_name": DEMAND_DONE,
                    "operator": "isNot",
                    "value": [DONE_VALUE],
                },
            ]
        items = self._bitable.search_records(self._table_id, conditions)
        demands: list[Demand] = []
        for item in items:
            fields = item.get("fields") or {}
            if has_standard_link(fields):
                continue
            submitted = fields.get(DEMAND_SUBMIT_TIME)
            if isinstance(submitted, (int, float)):
                created = datetime.datetime.fromtimestamp(submitted / 1000)
            else:
                created = datetime.datetime.fromtimestamp(item["created_time"] / 1000)
            if custom_range and created < start:
                continue
            # 与原 RPA 筛选公式「提交时间 < TODAY()+1」保持一致
            if created >= end:
                continue
            demands.append(
                Demand(
                    record_id=item["record_id"],
                    std_no=parse_text_field(fields.get(DEMAND_STD_NO)),
                    std_name=parse_text_field(fields.get(DEMAND_STD_NAME)),
                    created=created,
                )
            )
        demands.sort(key=lambda d: d.created)
        log.info("拉取到 %d 条待处理需求", len(demands))
        return demands
