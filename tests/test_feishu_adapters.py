"""飞书适配层测试（不联网）。"""

from __future__ import annotations

import time

import httpx
import pytest

from app.adapters.feishu.auth import FeishuAuth
from app.adapters.feishu.bitable import BitableClient
from app.adapters.feishu.http import FeishuHttp, RequestMode
from app.adapters.feishu.message import MessageClient
from app.adapters.feishu.wiki import WikiClient
from app.core.errors import BusinessError, OutcomeUnknownError
from app.modules.standard.models import ArchiveResult
from app.modules.standard.services.archive import ArchiveService


class FakeAuth:
    def headers(self) -> dict[str, str]:
        return {"Authorization": "Bearer test-token"}


class RecordingHttp:
    """模拟 FeishuHttp：记录调用并按队列返回响应。"""

    def __init__(self, responses: list[dict] | None = None) -> None:
        self.responses = list(responses or [])
        self.calls: list[tuple] = []
        self.modes: list[RequestMode] = []
        self.file_calls: list[tuple] = []
        self.file_modes: list[RequestMode] = []

    def request(self, method, url, *, body=None, headers=None, mode=RequestMode.SAFE):
        self.calls.append((method, url, body, headers))
        self.modes.append(mode)
        return self.responses.pop(0) if self.responses else {"code": 0, "data": {}}

    def post_file(
        self, url, *, headers, form, file_path, mode=RequestMode.NON_IDEMPOTENT
    ):
        self.file_calls.append((url, headers, form, file_path))
        self.file_modes.append(mode)
        return self.responses.pop(0) if self.responses else {"code": 0, "data": {}}


class FakeResponse:
    def __init__(self, status_code: int = 200, payload: object = None) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class FakeHttpxClient:
    def __init__(self, response: FakeResponse) -> None:
        self.response = response
        self.calls: list[tuple] = []

    def request(self, method, url, json=None, headers=None, timeout=None):
        self.calls.append((method, url, json, headers))
        return self.response


class SequentialHttpxClient:
    """按顺序返回响应或抛异常，用于验证重试分类。"""

    def __init__(self, outcomes: list[object]) -> None:
        self.outcomes = list(outcomes)
        self.calls = 0

    def request(self, method, url, json=None, headers=None, timeout=None):
        self.calls += 1
        outcome = self.outcomes[min(self.calls - 1, len(self.outcomes) - 1)]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)


def test_http_成功响应兼容_status_code():
    client = FakeHttpxClient(
        FakeResponse(payload={"StatusCode": 0, "StatusMessage": "success"})
    )
    http = FeishuHttp(client)
    assert http.request("POST", "https://example.invalid/hook", body={}) == {
        "StatusCode": 0,
        "StatusMessage": "success",
    }


def test_http_业务码非零抛BusinessError():
    client = FakeHttpxClient(FakeResponse(payload={"code": 19001, "msg": "bad"}))
    http = FeishuHttp(client)
    with pytest.raises(BusinessError, match="19001"):
        http.request("POST", "https://example.invalid/api", body={})


def test_http_非JSON响应抛BusinessError():
    client = FakeHttpxClient(FakeResponse(payload=ValueError("no json")))
    http = FeishuHttp(client)
    with pytest.raises(BusinessError, match="非 JSON"):
        http.request("GET", "https://example.invalid/api")


def test_http_网络异常重试后成功(no_sleep):
    client = SequentialHttpxClient(
        [
            httpx.ConnectError("network down"),
            FakeResponse(payload={"code": 0, "data": {"ok": True}}),
        ]
    )
    http = FeishuHttp(client)
    assert http.request("GET", "https://example.invalid/api")["code"] == 0
    assert client.calls == 2


def test_http_429限流重试后成功(no_sleep):
    client = SequentialHttpxClient(
        [
            FakeResponse(status_code=429, payload={"code": 429}),
            FakeResponse(payload={"code": 0}),
        ]
    )
    http = FeishuHttp(client)
    assert http.request("POST", "https://example.invalid/api", body={})["code"] == 0
    assert client.calls == 2


def test_http_飞书业务限流码重试后成功(no_sleep):
    client = SequentialHttpxClient(
        [
            FakeResponse(payload={"code": 99991400, "msg": "rate limit"}),
            FakeResponse(payload={"code": 0}),
        ]
    )
    http = FeishuHttp(client)
    assert http.request("POST", "https://example.invalid/api", body={})["code"] == 0
    assert client.calls == 2


def test_http_503可重试5xx重试后成功(no_sleep):
    client = SequentialHttpxClient(
        [
            FakeResponse(status_code=503),
            FakeResponse(payload={"code": 0}),
        ]
    )
    http = FeishuHttp(client)
    assert http.request("GET", "https://example.invalid/api")["code"] == 0
    assert client.calls == 2


def test_http_501不重试直接失败():
    client = SequentialHttpxClient([FakeResponse(status_code=501)])
    http = FeishuHttp(client)
    with pytest.raises(BusinessError, match="501"):
        http.request("GET", "https://example.invalid/api")
    assert client.calls == 1


def test_http_普通4xx业务错误不重试():
    client = SequentialHttpxClient(
        [FakeResponse(status_code=400, payload={"code": 123, "msg": "bad"})]
    )
    http = FeishuHttp(client)
    with pytest.raises(BusinessError, match="123"):
        http.request("POST", "https://example.invalid/api", body={})
    assert client.calls == 1


def test_http_非幂等请求网络异常不重试且结果未知():
    client = SequentialHttpxClient([httpx.ReadTimeout("timeout")])
    http = FeishuHttp(client)
    with pytest.raises(OutcomeUnknownError, match="结果未知"):
        http.request(
            "POST",
            "https://example.invalid/api",
            body={},
            mode=RequestMode.NON_IDEMPOTENT,
        )
    assert client.calls == 1


def test_http_非幂等请求503不重试且结果未知():
    client = SequentialHttpxClient([FakeResponse(status_code=503)])
    http = FeishuHttp(client)
    with pytest.raises(OutcomeUnknownError, match="503"):
        http.request(
            "POST",
            "https://example.invalid/api",
            body={},
            mode=RequestMode.NON_IDEMPOTENT,
        )
    assert client.calls == 1


def test_http_非幂等请求429仍可安全重试(no_sleep):
    client = SequentialHttpxClient(
        [
            FakeResponse(status_code=429),
            FakeResponse(payload={"code": 0}),
        ]
    )
    http = FeishuHttp(client)
    assert (
        http.request(
            "POST",
            "https://example.invalid/api",
            body={},
            mode=RequestMode.NON_IDEMPOTENT,
        )["code"]
        == 0
    )
    assert client.calls == 2


def test_http_非幂等请求限流码仍可安全重试(no_sleep):
    client = SequentialHttpxClient(
        [
            FakeResponse(payload={"code": 99991400}),
            FakeResponse(payload={"code": 0}),
        ]
    )
    http = FeishuHttp(client)
    assert (
        http.request(
            "POST",
            "https://example.invalid/api",
            body={},
            mode=RequestMode.NON_IDEMPOTENT,
        )["code"]
        == 0
    )
    assert client.calls == 2


def test_auth_获取并缓存_token():
    http = RecordingHttp([{"code": 0, "tenant_access_token": "t-1", "expire": 7200}])
    auth = FeishuAuth(http, "cli_test", "secret")
    assert auth.headers() == {"Authorization": "Bearer t-1"}
    assert auth.headers() == {"Authorization": "Bearer t-1"}
    assert len(http.calls) == 1
    method, url, body, _ = http.calls[0]
    assert method == "POST"
    assert url.endswith("/auth/v3/tenant_access_token/internal")
    assert body == {"app_id": "cli_test", "app_secret": "secret"}


def test_bitable_search_records_分页合并():
    http = RecordingHttp(
        [
            {
                "code": 0,
                "data": {
                    "items": [{"record_id": "r1"}],
                    "has_more": True,
                    "page_token": "p2",
                },
            },
            {
                "code": 0,
                "data": {"items": [{"record_id": "r2"}], "has_more": False},
            },
        ]
    )
    client = BitableClient(http, FakeAuth(), "app_token")
    items = client.search_records(
        "tbl1", [{"field_name": "标准编号", "operator": "is", "value": ["GB 1"]}]
    )
    assert [item["record_id"] for item in items] == ["r1", "r2"]
    assert len(http.calls) == 2
    method, url, body, headers = http.calls[0]
    assert method == "POST"
    assert url.endswith("/bitable/v1/apps/app_token/tables/tbl1/records/search")
    assert body["filter"]["conditions"][0]["field_name"] == "标准编号"
    assert "page_token" not in body
    assert http.calls[1][2]["page_token"] == "p2"
    assert headers == {"Authorization": "Bearer test-token"}
    assert http.modes[0] is RequestMode.SAFE


def test_bitable_create_record_非幂等_update_record_幂等():
    http = RecordingHttp([{"code": 0}, {"code": 0}])
    client = BitableClient(http, FakeAuth(), "app_token")
    client.create_record("tbl1", {"标准编号": "GB 1"})
    client.update_record("tbl1", "rec1", {"是否完成": "是"})
    assert http.calls[0][0] == "POST"
    assert http.calls[0][1].endswith("/tables/tbl1/records")
    assert http.calls[0][2] == {"fields": {"标准编号": "GB 1"}}
    assert http.modes[0] is RequestMode.NON_IDEMPOTENT
    assert http.calls[1][0] == "PUT"
    assert http.calls[1][1].endswith("/tables/tbl1/records/rec1")
    assert http.calls[1][2] == {"fields": {"是否完成": "是"}}
    assert http.modes[1] is RequestMode.SAFE


def test_wiki_分步上传并移动知识库(tmp_path):
    pdf = tmp_path / "标准.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    http = RecordingHttp(
        [
            {"code": 0, "data": {"token": "root_folder"}},
            {"code": 0, "data": {"token": "upload_folder"}},
            {"code": 0, "data": {"file_token": "file_token_1"}},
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
    wiki = WikiClient(
        http,
        FakeAuth(),
        space_id="space_1",
        parent_token="parent_1",
        upload_folder_name="RPA临时上传",
        move_timeout_s=5,
    )
    folder = wiki.create_upload_folder()
    assert folder == "upload_folder"
    assert http.calls[0][0] == "GET"
    assert http.calls[0][1].endswith("/drive/explorer/v2/root_folder/meta")
    assert http.calls[1][0] == "POST"
    assert http.calls[1][1].endswith("/drive/v1/files/create_folder")
    assert http.calls[1][2] == {"folder_token": "root_folder", "name": "RPA临时上传"}
    assert http.modes[1] is RequestMode.NON_IDEMPOTENT

    file_token = wiki.upload_file(pdf, folder)
    assert file_token == "file_token_1"
    upload_url, _, form, file_path = http.file_calls[0]
    assert upload_url.endswith("/drive/v1/files/upload_all")
    assert form["parent_node"] == "upload_folder"
    assert form["file_name"] == "标准.pdf"
    assert form["size"] == str(pdf.stat().st_size)
    assert file_path == pdf
    assert http.file_modes[0] is RequestMode.NON_IDEMPOTENT

    task_id = wiki.move_to_wiki(file_token)
    assert task_id == "task_1"
    method, url, body, _ = http.calls[2]
    assert method == "POST"
    assert "/wiki/v2/spaces/space_1/nodes/move_docs_to_wiki" in url
    assert body == {
        "space_id": "space_1",
        "parent_wiki_token": "parent_1",
        "obj_type": "file",
        "obj_token": "file_token_1",
    }
    assert http.modes[2] is RequestMode.NON_IDEMPOTENT
    assert wiki.wait_wiki_move(task_id) == "wiki_token_1"
    assert http.calls[3][0] == "GET"
    assert http.calls[3][1].endswith("/wiki/v2/tasks/task_1?task_type=move")


def test_wiki_列出文件夹并核验已上传文件():
    http = RecordingHttp(
        [
            {
                "code": 0,
                "data": {
                    "files": [{"name": "其他.pdf", "token": "other"}],
                    "has_more": True,
                    "page_token": "p2",
                },
            },
            {
                "code": 0,
                "data": {
                    "files": [{"name": "目标.pdf", "token": "file_2"}],
                    "has_more": False,
                },
            },
        ]
    )
    wiki = WikiClient(
        http,
        FakeAuth(),
        space_id="space_1",
        parent_token="parent_1",
        upload_folder_name="RPA临时上传",
    )
    assert wiki.find_uploaded_file("folder_1", "目标.pdf") == "file_2"
    assert len(http.calls) == 2
    assert "/drive/v1/files?" in http.calls[0][1]
    assert "folder_token=folder_1" in http.calls[0][1]
    assert "page_token=p2" in http.calls[1][1]


def test_wiki_find_wiki_node_按标题分页查找():
    http = RecordingHttp(
        [
            {
                "code": 0,
                "data": {
                    "items": [{"title": "其他.pdf", "node_token": "n1"}],
                    "has_more": True,
                    "page_token": "p2",
                },
            },
            {
                "code": 0,
                "data": {
                    "items": [{"title": "目标.pdf", "node_token": "n2"}],
                    "has_more": False,
                },
            },
        ]
    )
    wiki = WikiClient(
        http,
        FakeAuth(),
        space_id="space_1",
        parent_token="parent_1",
        upload_folder_name="RPA临时上传",
    )
    assert wiki.find_wiki_node("目标.pdf") == "n2"
    assert len(http.calls) == 2
    assert "/wiki/v2/spaces/space_1/nodes?" in http.calls[0][1]
    assert "parent_node_token=parent_1" in http.calls[0][1]
    assert "page_token=p2" in http.calls[1][1]
    assert wiki.find_wiki_node("不存在.pdf") is None


def test_wiki_delete_folder():
    http = RecordingHttp([{"code": 0}])
    wiki = WikiClient(
        http,
        FakeAuth(),
        space_id="space_1",
        parent_token="parent_1",
        upload_folder_name="RPA临时上传",
    )
    wiki.delete_folder("folder_1")
    method, url, body, _ = http.calls[0]
    assert method == "DELETE"
    assert url.endswith("/drive/v1/files/folder_1?type=folder")


def test_message_client_发送文本():
    http = RecordingHttp([{"code": 0, "msg": "success"}])
    client = MessageClient(http, "https://open.feishu.cn/open-apis/bot/v2/hook/test")
    client.send_text("测试消息")
    method, url, body, headers = http.calls[0]
    assert method == "POST"
    assert url.endswith("/bot/v2/hook/test")
    assert body == {"msg_type": "text", "content": {"text": "测试消息"}}
    assert headers is None
    assert http.modes[0] is RequestMode.NON_IDEMPOTENT


def test_message_client_发送卡片():
    http = RecordingHttp([{"code": 0, "msg": "success"}])
    client = MessageClient(http, "https://open.feishu.cn/open-apis/bot/v2/hook/test")
    card = {
        "schema": "2.0",
        "header": {"title": {"tag": "plain_text", "content": "日常标准查新｜查新成功"}},
        "body": {"elements": []},
    }
    client.send_card(card)
    method, url, body, headers = http.calls[0]
    assert method == "POST"
    assert url.endswith("/bot/v2/hook/test")
    assert body == {"msg_type": "interactive", "card": card}
    assert headers is None
    assert http.modes[0] is RequestMode.NON_IDEMPOTENT


def test_archive_service_分步归档返回链接(tmp_path):
    pdf = tmp_path / "标准.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")

    class FakeWiki:
        def __init__(self):
            self.uploaded = []
            self.moved = []

        def create_upload_folder(self):
            return "folder_1"

        def upload_file(self, path, folder_token):
            self.uploaded.append((path, folder_token))
            return "file_1"

        def move_to_wiki(self, file_token):
            self.moved.append(file_token)
            return "task_1"

        def wait_wiki_move(self, task_id):
            return "wiki_token_1"

    wiki = FakeWiki()
    service = ArchiveService(wiki, "https://aimagene.feishu.cn/wiki/")
    folder = service.create_folder()
    file_token = service.upload(pdf, folder)
    task_id = service.move(file_token)
    result = service.wait_move(task_id, folder)
    assert result == ArchiveResult(
        wiki_url="https://aimagene.feishu.cn/wiki/wiki_token_1",
        node_token="wiki_token_1",
        folder_token="folder_1",
    )
    assert wiki.uploaded == [(pdf, "folder_1")]
    assert wiki.moved == ["file_1"]


def test_archive_service_无效PDF不调用上传(tmp_path):
    pdf = tmp_path / "bad.pdf"
    pdf.write_bytes(b"not a pdf")

    class FakeWiki:
        def __init__(self):
            self.calls = 0

        def upload_file(self, path, folder_token):
            self.calls += 1
            return "file_1"

    wiki = FakeWiki()
    with pytest.raises(BusinessError, match="有效的 PDF"):
        ArchiveService(wiki, "https://x/").upload(pdf, "folder_1")
    assert wiki.calls == 0


def test_archive_service_核验已存在归档():
    class FakeWiki:
        def __init__(self, node_token):
            self.node_token = node_token
            self.file_names = []

        def find_wiki_node(self, file_name):
            self.file_names.append(file_name)
            return self.node_token

    found = ArchiveService(FakeWiki("wiki_token_9"), "https://x/wiki/")
    assert found.find_existing("标准.pdf") == ArchiveResult(
        wiki_url="https://x/wiki/wiki_token_9", node_token="wiki_token_9"
    )
    missing = ArchiveService(FakeWiki(None), "https://x/wiki/")
    assert missing.find_existing("标准.pdf") is None
