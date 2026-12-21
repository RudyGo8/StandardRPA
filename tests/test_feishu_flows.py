"""飞书云盘归档与标准检索表回写的纯逻辑测试（不联网）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.config import settings
from app.core.errors import BusinessError
from app.pages.detail import _compact
from app.services.feishu import FeishuClient


class RecordingClient(FeishuClient):
    """拦截 _request / _upload_file，记录调用并按队列返回响应。"""

    def __init__(self, responses: list[dict] | None = None) -> None:
        super().__init__()
        self.responses = list(responses or [])
        self.calls: list[tuple] = []
        self.uploaded: list[tuple[Path, str]] = []

    def _auth_headers(self) -> dict[str, str]:
        return {}

    def _request(self, method, url, *, body=None, headers=None):
        self.calls.append((method, url, body))
        return self.responses.pop(0) if self.responses else {"code": 0, "data": {}}

    def _upload_file(self, pdf_path: Path, folder_token: str) -> str:
        self.uploaded.append((pdf_path, folder_token))
        return "file_token_1"


def test_upsert_library_record_按原始编号命中则更新():
    client = RecordingClient(
        [{"code": 0, "data": {"items": [{"record_id": "rec_old"}], "has_more": False}}]
    )
    client.upsert_library_record(
        lookup_std_no="GB/T 1-2020",
        std_no="GB/T 1-2020",
        std_name="标准名称",
        link_text="GB/T 1-2020标准名称",
        link_url="https://aimagene.feishu.cn/wiki/wiki1",
    )
    assert len(client.calls) == 2
    method, url, body = client.calls[0]
    assert method == "POST" and url.endswith(f"/tables/{settings.table_library}/records/search")
    assert body["filter"]["conditions"] == [
        {"field_name": "标准编号", "operator": "is", "value": ["GB/T 1-2020"]}
    ]
    method, url, body = client.calls[1]
    assert method == "PUT" and url.endswith("/records/rec_old")
    assert body == {
        "fields": {
            "标准编号": "GB/T 1-2020",
            "文本链接": {
                "text": "GB/T 1-2020标准名称",
                "link": "https://aimagene.feishu.cn/wiki/wiki1",
            },
        }
    }


def test_upsert_library_record_未命中则新增带标准名称():
    client = RecordingClient([{"code": 0, "data": {"items": [], "has_more": False}}])
    client.upsert_library_record(
        lookup_std_no="旧编号",
        std_no="GB/T 2-2020",
        std_name="新名称",
        link_text="GB/T 2-2020新名称",
        link_url="https://aimagene.feishu.cn/wiki/wiki2",
    )
    assert len(client.calls) == 2
    method, url, body = client.calls[1]
    assert method == "POST" and url.endswith(f"/tables/{settings.table_library}/records")
    assert body["fields"]["标准名称"] == "新名称"
    assert body["fields"]["标准编号"] == "GB/T 2-2020"


def test_upload_pdf_to_wiki_依次上传并移动到知识库(tmp_path):
    pdf = tmp_path / "标准.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    client = RecordingClient(
        [
            {"code": 0, "data": {"token": "root_folder"}},
            {"code": 0, "data": {"token": "upload_folder"}},
            {"code": 0, "data": {"task_id": "task_1"}},
            {
                "code": 0,
                "data": {
                    "task": {
                        "move_result": [
                            {"status": 0, "node": {"node_token": "wiki_token_1"}}
                        ]
                    }
                },
            },
        ]
    )
    url = client.upload_pdf_to_wiki(pdf)
    assert url == f"{settings.wiki_base_url.rstrip('/')}/wiki_token_1"
    assert client.uploaded == [(pdf, "upload_folder")]
    assert client.calls[0][0] == "GET" and client.calls[0][1].endswith("/root_folder/meta")
    method, url_, body = client.calls[1]
    assert method == "POST" and url_.endswith("/drive/v1/files/create_folder")
    assert body == {"folder_token": "root_folder", "name": settings.upload_folder_name}
    method, url_, body = client.calls[2]
    assert method == "POST" and "/nodes/move_docs_to_wiki" in url_
    assert body == {
        "space_id": settings.wiki_space_id,
        "parent_wiki_token": settings.wiki_parent_token,
        "obj_type": "file",
        "obj_token": "file_token_1",
    }
    assert client.calls[3][0] == "GET"
    assert client.calls[3][1].endswith("/wiki/v2/tasks/task_1?task_type=move")


def test_upload_pdf_to_wiki_超过20MB直接报错(tmp_path):
    pdf = tmp_path / "big.pdf"
    with pdf.open("wb") as fh:
        fh.truncate(20 * 1024 * 1024 + 1)
    client = RecordingClient()
    with pytest.raises(BusinessError, match="20MB"):
        client.upload_pdf_to_wiki(pdf)
    assert client.calls == []


def test_pending_demands_跳过明天以后提交的记录():
    items = [
        {
            "record_id": "r_old",
            "created_time": 1000,
            "fields": {"标准编号": [{"text": "GB 1"}]},
        },
        {
            "record_id": "r_future",
            "created_time": 4102444800000,  # 2100-01-01
            "fields": {"标准编号": [{"text": "GB 2"}]},
        },
    ]
    client = RecordingClient(
        [{"code": 0, "data": {"items": items, "has_more": False}}]
    )
    try:
        demands = client.pending_demands()
    finally:
        client.close()
    assert [d.record_id for d in demands] == ["r_old"]


def test_compact_忽略编号中的空白():
    assert _compact(" GB/T 19994-2026 \n") == "GB/T19994-2026"
