"""飞书客户端：多维表格读写、云盘/知识库归档、群机器人通知。"""

from __future__ import annotations

import datetime
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Self

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.core.config import settings
from app.core.errors import BusinessError
from app.core.logger import get_logger

log = get_logger(__name__)

_BASE = "https://open.feishu.cn/open-apis"
_TIMEOUT = 30.0
_UPLOAD_ALL_MAX_BYTES = 20 * 1024 * 1024  # 飞书 upload_all 单文件上限
_WIKI_MOVE_TIMEOUT_S = 60


class _RetryableError(Exception):
    """网络异常或服务端 5xx，可重试。不携带 URL，避免泄露 webhook token。"""


@dataclass
class Demand:
    record_id: str
    std_no: str
    std_name: str
    created: datetime.datetime


def _text_of(value: object) -> str:
    """解析飞书文本字段值。

    读取侧形状为 [{"text": "...", "type": "text"}, ...]；字段缺失时为 None。
    兼容纯字符串。空白结果返回空串。
    """
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "".join(
            item.get("text") or "" for item in value if isinstance(item, dict)
        ).strip()
    return ""


class FeishuClient:
    def __init__(self, http: httpx.Client | None = None) -> None:
        self._http = http or httpx.Client()
        self._owns_http = http is None
        self._token: str | None = None
        self._token_expires_at = 0.0

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @staticmethod
    def _payload(resp: httpx.Response) -> dict:
        """校验 HTTP 响应并解析飞书业务码，code != 0 抛 BusinessError。"""
        try:
            payload = resp.json()
        except ValueError:
            raise BusinessError(
                f"飞书接口返回非 JSON: HTTP {resp.status_code}"
            ) from None
        if payload.get("code") != 0:
            raise BusinessError(
                f"飞书接口错误: code={payload.get('code')} msg={payload.get('msg')}"
            )
        return payload

    @retry(
        retry=retry_if_exception_type(_RetryableError),
        stop=stop_after_attempt(4),  # 首次 + 3 次重试，退避 1/2/4 秒
        wait=wait_exponential(multiplier=1, min=1, max=4),
        reraise=True,
    )
    def _request(
        self,
        method: str,
        url: str,
        *,
        body: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict:
        try:
            resp = self._http.request(
                method, url, json=body, headers=headers, timeout=_TIMEOUT
            )
        except httpx.TransportError as exc:
            raise _RetryableError(f"网络异常: {type(exc).__name__}") from None
        if resp.status_code >= 500:
            raise _RetryableError(f"飞书服务端错误: HTTP {resp.status_code}")
        return self._payload(resp)

    def _access_token(self) -> str:
        now = time.monotonic()
        if self._token and now < self._token_expires_at:
            return self._token
        payload = self._request(
            "POST",
            f"{_BASE}/auth/v3/tenant_access_token/internal",
            body={
                "app_id": settings.feishu_app_id,
                "app_secret": settings.feishu_app_secret,
            },
        )
        token = payload.get("tenant_access_token")
        if not token:
            raise BusinessError("飞书接口未返回 tenant_access_token")
        self._token = token
        self._token_expires_at = now + int(payload.get("expire") or 0) - 60
        return token

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._access_token()}"}

    @staticmethod
    def _records_url(table_id: str) -> str:
        return (
            f"{_BASE}/bitable/v1/apps/{settings.feishu_app_token}"
            f"/tables/{table_id}/records"
        )

    def _search_records(self, table_id: str, conditions: list[dict]) -> list[dict]:
        """按过滤条件分页查询数据表，返回全部记录。"""
        url = f"{self._records_url(table_id)}/search"
        headers = self._auth_headers()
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
            payload = self._request("POST", url, body=body, headers=headers)
            data = payload.get("data") or {}
            items.extend(data.get("items") or [])
            page_token = data.get("page_token")
            if not data.get("has_more") or not page_token:
                return items

    def pending_demands(self) -> list[Demand]:
        """查询昨天 0 点至明天 0 点之间提交、未完成且未写入标准链接的需求。"""
        start = datetime.datetime.combine(
            datetime.date.today() - datetime.timedelta(days=1), datetime.time.min
        )
        end = datetime.datetime.combine(
            datetime.date.today() + datetime.timedelta(days=1), datetime.time.min
        )
        items = self._search_records(
            settings.table_demand,
            [
                {
                    "field_name": "提交时间",
                    "operator": "isGreater",
                    "value": ["ExactDate", str(int(start.timestamp() * 1000))],
                },
                {"field_name": "是否完成", "operator": "isNot", "value": ["是"]},
            ],
        )
        demands: list[Demand] = []
        for item in items:
            fields = item.get("fields") or {}
            link = fields.get("标准链接")
            # 标准链接是 Lookup 字段，非空说明已经归档过，跳过
            has_link = bool(link.get("value")) if isinstance(link, dict) else bool(link)
            if has_link:
                continue
            submitted = fields.get("提交时间")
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
                    std_no=_text_of(fields.get("标准编号")),
                    std_name=_text_of(fields.get("标准名称")),
                    created=created,
                )
            )
        demands.sort(key=lambda d: d.created)
        log.info("拉取到 %d 条待处理需求", len(demands))
        return demands

    def mark_done(self, record_id: str, std_no: str, std_name: str) -> None:
        """回写需求表：标准编号/名称用信息网口径，并标记是否完成。"""
        url = f"{self._records_url(settings.table_demand)}/{record_id}"
        body = {"fields": {"标准编号": std_no, "标准名称": std_name, "是否完成": "是"}}
        self._request("PUT", url, body=body, headers=self._auth_headers())
        log.info("需求已标记完成: record_id=%s", record_id)

    def _root_folder_token(self) -> str:
        payload = self._request(
            "GET",
            f"{_BASE}/drive/explorer/v2/root_folder/meta",
            headers=self._auth_headers(),
        )
        token = (payload.get("data") or {}).get("token") or ""
        if not token:
            raise BusinessError("获取飞书云空间根目录失败：未返回 token")
        return token

    def _create_upload_folder(self) -> str:
        """在应用云盘根目录新建临时上传文件夹（与原 RPA 行为一致，每次运行新建）。"""
        payload = self._request(
            "POST",
            f"{_BASE}/drive/v1/files/create_folder",
            body={
                "folder_token": self._root_folder_token(),
                "name": settings.upload_folder_name,
            },
            headers=self._auth_headers(),
        )
        token = (payload.get("data") or {}).get("token") or ""
        if not token:
            raise BusinessError("创建飞书云空间上传文件夹失败：未返回 token")
        return token

    @retry(
        retry=retry_if_exception_type(_RetryableError),
        stop=stop_after_attempt(4),
        wait=wait_exponential(multiplier=1, min=1, max=4),
        reraise=True,
    )
    def _upload_file(self, pdf_path: Path, folder_token: str) -> str:
        """上传单个小文件到云空间文件夹，返回 file_token。"""
        url = f"{_BASE}/drive/v1/files/upload_all"
        form = {
            "file_name": pdf_path.name,
            "parent_type": "explorer",
            "parent_node": folder_token,
            "size": str(pdf_path.stat().st_size),
        }
        try:
            # 每次重试重新打开文件，避免文件指针停在末尾
            with pdf_path.open("rb") as fh:
                resp = self._http.post(
                    url,
                    headers=self._auth_headers(),
                    data=form,
                    files={"file": (pdf_path.name, fh, "application/octet-stream")},
                    timeout=_TIMEOUT,
                )
        except httpx.TransportError as exc:
            raise _RetryableError(f"网络异常: {type(exc).__name__}") from None
        if resp.status_code >= 500:
            raise _RetryableError(f"飞书服务端错误: HTTP {resp.status_code}")
        payload = self._payload(resp)
        token = (payload.get("data") or {}).get("file_token") or ""
        if not token:
            raise BusinessError("飞书上传文件未返回 file_token")
        return token

    def _move_to_wiki(self, file_token: str) -> str:
        """发起「云空间文档移动到知识库」任务，返回 task_id。"""
        payload = self._request(
            "POST",
            f"{_BASE}/wiki/v2/spaces/{settings.wiki_space_id}/nodes/move_docs_to_wiki",
            body={
                "space_id": settings.wiki_space_id,
                "parent_wiki_token": settings.wiki_parent_token,
                "obj_type": "file",
                "obj_token": file_token,
            },
            headers=self._auth_headers(),
        )
        task_id = (payload.get("data") or {}).get("task_id") or ""
        if not task_id:
            raise BusinessError("移动文件到知识库未返回 task_id")
        return task_id

    def _wait_wiki_move(self, task_id: str, timeout_s: int = _WIKI_MOVE_TIMEOUT_S) -> str:
        """轮询知识库迁移任务直到成功，返回新知识库节点 token。"""
        url = f"{_BASE}/wiki/v2/tasks/{task_id}?task_type=move"
        deadline = time.monotonic() + timeout_s
        last = "尚未返回迁移结果"
        while time.monotonic() < deadline:
            payload = self._request("GET", url, headers=self._auth_headers())
            task = (payload.get("data") or {}).get("task") or {}
            results = task.get("move_result") or []
            if results:
                result = results[0] or {}
                status = result.get("status")
                node_token = (result.get("node") or {}).get("node_token") or ""
                if str(status) == "0" and node_token:
                    return node_token
                last = f"status={status}"
            time.sleep(2)
        raise BusinessError(f"等待知识库迁移结果超时（{timeout_s} 秒，{last}）")

    def upload_pdf_to_wiki(self, pdf_path: Path) -> str:
        """上传 PDF 到云盘临时文件夹并移动到知识库，返回知识库文档链接。"""
        if not pdf_path.is_file() or pdf_path.stat().st_size <= 0:
            raise BusinessError(f"待上传的 PDF 不存在或为空: {pdf_path}")
        if pdf_path.stat().st_size > _UPLOAD_ALL_MAX_BYTES:
            raise BusinessError(f"PDF 超过 20MB，暂不支持自动上传: {pdf_path.name}")
        folder_token = self._create_upload_folder()
        file_token = self._upload_file(pdf_path, folder_token)
        task_id = self._move_to_wiki(file_token)
        wiki_token = self._wait_wiki_move(task_id)
        log.info("PDF 已归档到知识库: %s", pdf_path.name)
        return f"{settings.wiki_base_url.rstrip('/')}/{wiki_token}"

    def upsert_library_record(
        self,
        lookup_std_no: str,
        std_no: str,
        std_name: str,
        link_text: str,
        link_url: str,
    ) -> None:
        """按原始标准编号更新或新增「国家行业外部标准检索表」记录。"""
        items = self._search_records(
            settings.table_library,
            [{"field_name": "标准编号", "operator": "is", "value": [lookup_std_no]}],
        )
        fields: dict = {
            "标准编号": std_no,
            "文本链接": {"text": link_text, "link": link_url},
        }
        headers = self._auth_headers()
        url = self._records_url(settings.table_library)
        if items:
            record_id = items[0]["record_id"]
            self._request(
                "PUT", f"{url}/{record_id}", body={"fields": fields}, headers=headers
            )
            log.info("标准检索表已更新: record_id=%s", record_id)
        else:
            fields["标准名称"] = std_name
            self._request("POST", url, body={"fields": fields}, headers=headers)
            log.info("标准检索表已新增: %s", std_no)

    def send_group_text(self, text: str) -> None:
        # _request 已校验响应 code == 0，非 0 会抛 BusinessError
        self._request(
            "POST",
            settings.feishu_webhook,
            body={"msg_type": "text", "content": {"text": text}},
        )
        log.info("已发送飞书群消息")
