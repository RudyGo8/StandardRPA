"""飞书多维表格通用 API。"""

from __future__ import annotations

from app.adapters.feishu.auth import FeishuAuth
from app.adapters.feishu.http import BASE_URL, FeishuHttp, RequestMode


class BitableClient:
    """多维表格记录查询与写入，只处理通用 API，不包含业务字段。"""

    def __init__(self, http: FeishuHttp, auth: FeishuAuth, app_token: str) -> None:
        self._http = http
        self._auth = auth
        self._app_token = app_token

    def _records_url(self, table_id: str) -> str:
        return f"{BASE_URL}/bitable/v1/apps/{self._app_token}/tables/{table_id}/records"

    def search_records(self, table_id: str, conditions: list[dict]) -> list[dict]:
        """按过滤条件分页查询数据表（只读请求，可安全重试）。"""
        url = f"{self._records_url(table_id)}/search"
        headers = self._auth.headers()
        items: list[dict] = []
        page_token: str | None = None
        while True:
            body: dict = {
                "filter": {"conjunction": "and", "conditions": conditions},
                "automatic_fields": True,
                "page_size": 100,
            }
            if page_token:
                body["page_token"] = page_token
            payload = self._http.request(
                "POST", url, body=body, headers=headers, mode=RequestMode.SAFE
            )
            data = payload.get("data") or {}
            items.extend(data.get("items") or [])
            page_token = data.get("page_token")
            if not data.get("has_more") or not page_token:
                return items

    def create_record(self, table_id: str, fields: dict) -> dict:
        """新增一条记录（非幂等写，结果未知时抛 OutcomeUnknownError）。"""
        url = self._records_url(table_id)
        return self._http.request(
            "POST",
            url,
            body={"fields": fields},
            headers=self._auth.headers(),
            mode=RequestMode.NON_IDEMPOTENT,
        )

    def update_record(self, table_id: str, record_id: str, fields: dict) -> dict:
        """按 record_id 更新记录字段（PUT 幂等，可安全重试）。"""
        url = f"{self._records_url(table_id)}/{record_id}"
        return self._http.request(
            "PUT",
            url,
            body={"fields": fields},
            headers=self._auth.headers(),
            mode=RequestMode.SAFE,
        )
