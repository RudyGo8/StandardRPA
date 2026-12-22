"""回写能力：更新标准检索表并标记需求表完成。"""

from __future__ import annotations

from app.adapters.feishu.bitable import BitableClient
from app.core.logger import get_logger
from app.modules.standard.models import StandardInfo
from app.modules.standard.services.mapping import (
    DEMAND_DONE,
    DEMAND_STD_NAME,
    DEMAND_STD_NO,
    DONE_VALUE,
    LIBRARY_LINK,
    LIBRARY_STD_NAME,
    LIBRARY_STD_NO,
    build_link_field,
)

log = get_logger(__name__)


class WritebackService:
    """按国标业务字段映射回写飞书多维表格。"""

    def __init__(
        self, bitable: BitableClient, demand_table_id: str, library_table_id: str
    ) -> None:
        self._bitable = bitable
        self._demand_table = demand_table_id
        self._library_table = library_table_id

    def record_result(
        self,
        record_id: str,
        lookup_std_no: str,
        info: StandardInfo,
        wiki_url: str,
    ) -> None:
        """归档完成后回写：先更新/新增标准检索表，再标记需求已完成。"""
        self.upsert_library_record(
            lookup_std_no=lookup_std_no,
            std_no=info.std_no,
            std_name=info.std_name,
            link_url=wiki_url,
        )
        self.mark_done(record_id, info.std_no, info.std_name)

    def _find_library_record_id(self, lookup_std_no: str, std_no: str) -> str | None:
        """依次按原始编号与信息网编号查找已有记录，保证重跑幂等。"""
        keys = [lookup_std_no]
        if std_no and std_no != lookup_std_no:
            keys.append(std_no)
        for key in keys:
            items = self._bitable.search_records(
                self._library_table,
                [{"field_name": LIBRARY_STD_NO, "operator": "is", "value": [key]}],
            )
            if items:
                return str(items[0]["record_id"])
        return None

    def upsert_library_record(
        self,
        lookup_std_no: str,
        std_no: str,
        std_name: str,
        link_url: str,
    ) -> None:
        """按原始标准编号更新或新增「国家行业外部标准检索表」记录。"""
        fields: dict = {
            LIBRARY_STD_NO: std_no,
            LIBRARY_LINK: build_link_field(std_no, std_name, link_url),
        }
        record_id = self._find_library_record_id(lookup_std_no, std_no)
        if record_id is not None:
            self._bitable.update_record(self._library_table, record_id, fields)
            log.info("标准检索表已更新: record_id=%s", record_id)
        else:
            fields[LIBRARY_STD_NAME] = std_name
            self._bitable.create_record(self._library_table, fields)
            log.info("标准检索表已新增: %s", std_no)

    def record_monthly_result(
        self,
        source_std_no: str,
        source_std_name: str,
        replacement_std_no: str,
        wiki_url: str,
    ) -> None:
        """月度查新回写检索表：按源编号查找，更新为新标准或新增记录。

        原月度 RPA 口径：文本链接文本仅为代替标准号；新增时标准名称填源标准中文名称。
        """
        fields: dict = {
            LIBRARY_STD_NO: replacement_std_no,
            LIBRARY_LINK: {"text": replacement_std_no, "link": wiki_url},
        }
        record_id = self._find_library_record_id(source_std_no, replacement_std_no)
        if record_id is not None:
            self._bitable.update_record(self._library_table, record_id, fields)
            log.info("月度标准检索表已更新: record_id=%s", record_id)
        else:
            fields[LIBRARY_STD_NAME] = source_std_name
            self._bitable.create_record(self._library_table, fields)
            log.info("月度标准检索表已新增: %s", replacement_std_no)

    def mark_done(self, record_id: str, std_no: str, std_name: str) -> None:
        """回写需求表：标准编号/名称用信息网口径，并标记是否完成。"""
        self._bitable.update_record(
            self._demand_table,
            record_id,
            {DEMAND_STD_NO: std_no, DEMAND_STD_NAME: std_name, DEMAND_DONE: DONE_VALUE},
        )
        log.info("需求已标记完成: record_id=%s", record_id)
