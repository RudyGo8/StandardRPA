"""飞书云空间与知识库：分步上传、迁移、节点核验与临时文件夹清理。"""

from __future__ import annotations

import time
from pathlib import Path
from urllib.parse import urlencode

from app.adapters.feishu.auth import FeishuAuth
from app.adapters.feishu.http import BASE_URL, FeishuHttp, RequestMode
from app.core.errors import BusinessError
from app.core.logger import get_logger

log = get_logger(__name__)

WIKI_MOVE_TIMEOUT_S = 60


class WikiClient:
    """云盘文件上传 + 移动到知识库父节点（通用飞书 API，不含业务字段判断）。"""

    def __init__(
        self,
        http: FeishuHttp,
        auth: FeishuAuth,
        space_id: str,
        parent_token: str,
        upload_folder_name: str,
        move_timeout_s: int = WIKI_MOVE_TIMEOUT_S,
    ) -> None:
        self._http = http
        self._auth = auth
        self._space_id = space_id
        self._parent_token = parent_token
        self._upload_folder_name = upload_folder_name
        self._move_timeout_s = move_timeout_s

    # ---- 云盘临时文件夹 ----

    def create_upload_folder(self) -> str:
        """在应用云盘根目录新建临时上传文件夹，返回 folder_token。"""
        root_token = self._root_folder_token()
        payload = self._http.request(
            "POST",
            f"{BASE_URL}/drive/v1/files/create_folder",
            body={"folder_token": root_token, "name": self._upload_folder_name},
            headers=self._auth.headers(),
            mode=RequestMode.NON_IDEMPOTENT,
        )
        token = (payload.get("data") or {}).get("token") or ""
        if not token:
            raise BusinessError("创建飞书云空间上传文件夹失败：未返回 token")
        return str(token)

    def list_folder_files(self, folder_token: str) -> list[dict]:
        """列出云盘文件夹内全部文件（分页）。"""
        url = f"{BASE_URL}/drive/v1/files"
        files: list[dict] = []
        page_token: str | None = None
        while True:
            params: dict[str, str] = {"page_size": "50", "folder_token": folder_token}
            if page_token:
                params["page_token"] = page_token
            payload = self._http.request(
                "GET",
                f"{url}?{urlencode(params)}",
                headers=self._auth.headers(),
                mode=RequestMode.SAFE,
            )
            data = payload.get("data") or {}
            files.extend(data.get("files") or [])
            page_token = data.get("page_token")
            if not data.get("has_more") or not page_token:
                return files

    def find_uploaded_file(self, folder_token: str, file_name: str) -> str | None:
        """在本应用创建的临时文件夹内按文件名查找已上传文件，返回 file_token。"""
        for item in self.list_folder_files(folder_token):
            if item.get("name") == file_name and item.get("token"):
                return str(item["token"])
        return None

    def upload_file(self, pdf_path: Path, folder_token: str) -> str:
        """上传单个文件到云盘文件夹（非幂等写），返回 file_token。"""
        payload = self._http.post_file(
            f"{BASE_URL}/drive/v1/files/upload_all",
            headers=self._auth.headers(),
            form={
                "file_name": pdf_path.name,
                "parent_type": "explorer",
                "parent_node": folder_token,
                "size": str(pdf_path.stat().st_size),
            },
            file_path=pdf_path,
            mode=RequestMode.NON_IDEMPOTENT,
        )
        token = (payload.get("data") or {}).get("file_token") or ""
        if not token:
            raise BusinessError("飞书上传文件未返回 file_token")
        return str(token)

    def delete_folder(self, folder_token: str) -> None:
        """删除云盘文件夹（DELETE 幂等；仅用于清理记录在案且确认为空的临时文件夹）。"""
        self._http.request(
            "DELETE",
            f"{BASE_URL}/drive/v1/files/{folder_token}?type=folder",
            headers=self._auth.headers(),
            mode=RequestMode.SAFE,
        )

    # ---- 知识库节点 ----

    def move_to_wiki(self, file_token: str) -> str:
        """发起「云空间文档移动到知识库」任务（非幂等写），返回 task_id。"""
        payload = self._http.request(
            "POST",
            f"{BASE_URL}/wiki/v2/spaces/{self._space_id}/nodes/move_docs_to_wiki",
            body={
                "space_id": self._space_id,
                "parent_wiki_token": self._parent_token,
                "obj_type": "file",
                "obj_token": file_token,
            },
            headers=self._auth.headers(),
            mode=RequestMode.NON_IDEMPOTENT,
        )
        task_id = (payload.get("data") or {}).get("task_id") or ""
        if not task_id:
            raise BusinessError("移动文件到知识库未返回 task_id")
        return str(task_id)

    def wait_wiki_move(self, task_id: str) -> str:
        """轮询已发起的知识库迁移任务，返回新知识库节点 token。"""
        url = f"{BASE_URL}/wiki/v2/tasks/{task_id}?task_type=move"
        deadline = time.monotonic() + self._move_timeout_s
        last = "尚未返回迁移结果"
        while time.monotonic() < deadline:
            payload = self._http.request(
                "GET", url, headers=self._auth.headers(), mode=RequestMode.SAFE
            )
            task = (payload.get("data") or {}).get("task") or {}
            results = task.get("move_result") or []
            if results:
                result = results[0] or {}
                status = result.get("status")
                node_token = (result.get("node") or {}).get("node_token") or ""
                if str(status) == "0" and node_token:
                    return str(node_token)
                last = f"status={status}"
            time.sleep(2)
        raise BusinessError(
            f"等待知识库迁移结果超时（{self._move_timeout_s} 秒，{last}）"
        )

    def find_wiki_node(self, file_name: str) -> str | None:
        """在知识库父节点下按文件名查找已归档节点，返回 node_token。"""
        base = f"{BASE_URL}/wiki/v2/spaces/{self._space_id}/nodes"
        page_token: str | None = None
        while True:
            params = {"page_size": "50", "parent_node_token": self._parent_token}
            if page_token:
                params["page_token"] = page_token
            payload = self._http.request(
                "GET",
                f"{base}?{urlencode(params)}",
                headers=self._auth.headers(),
                mode=RequestMode.SAFE,
            )
            data = payload.get("data") or {}
            for item in data.get("items") or []:
                if item.get("title") == file_name and item.get("node_token"):
                    return str(item["node_token"])
            page_token = data.get("page_token")
            if not data.get("has_more") or not page_token:
                return None

    def _root_folder_token(self) -> str:
        payload = self._http.request(
            "GET",
            f"{BASE_URL}/drive/explorer/v2/root_folder/meta",
            headers=self._auth.headers(),
            mode=RequestMode.SAFE,
        )
        token = (payload.get("data") or {}).get("token") or ""
        if not token:
            raise BusinessError("获取飞书云空间根目录失败：未返回 token")
        return str(token)
