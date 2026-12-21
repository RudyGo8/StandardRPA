"""需求表读取：拉取待处理的外部标准查新需求。"""

from __future__ import annotations

import datetime

from app.adapters.feishu.bitable import BitableClient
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

    def pending_demands(self) -> list[Demand]:
        """查询昨天 0 点至明天 0 点之间提交、未完成且未写入标准链接的需求。"""
        start = datetime.datetime.combine(
            datetime.date.today() - datetime.timedelta(days=1), datetime.time.min
        )
        end = datetime.datetime.combine(
            datetime.date.today() + datetime.timedelta(days=1), datetime.time.min
        )
        items = self._bitable.search_records(
            self._table_id,
            [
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
            ],
        )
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
