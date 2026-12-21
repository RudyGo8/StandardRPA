"""飞书云空间与知识库：上传文件、迁移到知识库节点与临时文件夹清理。"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

from app.adapters.feishu.auth import FeishuAuth
from app.adapters.feishu.http import BASE_URL, FeishuHttp
from app.core.errors import BusinessError
from app.core.logger import get_logger

log = get_logger(__name__)

WIKI_MOVE_TIMEOUT_S = 60


@dataclass(frozen=True)
class WikiUpload:
    """上传并移动到知识库的结果：知识库节点 token 与临时上传文件夹 token。"""

    node_token: str
    folder_token: str


class WikiClient:
    """云盘文件上传 + 移动到知识库父节点（通用飞书 API）。"""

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

    def upload_pdf(self, pdf_path: Path) -> WikiUpload:
        """上传 PDF 到云盘临时文件夹并移动到知识库，返回节点与文件夹 token。"""
        folder_token = self._create_upload_folder()
        file_token = self._upload_file(pdf_path, folder_token)
        task_id = self._move_to_wiki(file_token)
        node_token = self._wait_wiki_move(task_id)
        log.info("PDF 已归档到知识库: %s", pdf_path.name)
        return WikiUpload(node_token=node_token, folder_token=folder_token)

    def find_wiki_node(self, file_name: str) -> str | None:
        """在知识库父节点下按文件名查找已归档节点，返回 node_token；未找到返回 None。"""
        base = f"{BASE_URL}/wiki/v2/spaces/{self._space_id}/nodes"
        page_token: str | None = None
        while True:
            params = {"page_size": "50", "parent_node_token": self._parent_token}
            if page_token:
                params["page_token"] = page_token
            payload = self._http.request(
                "GET", f"{base}?{urlencode(params)}", headers=self._auth.headers()
            )
            data = payload.get("data") or {}
            for item in data.get("items") or []:
                if item.get("title") == file_name and item.get("node_token"):
                    return str(item["node_token"])
            page_token = data.get("page_token")
            if not data.get("has_more") or not page_token:
                return None

    def delete_folder(self, folder_token: str) -> None:
        """删除云盘文件夹（仅用于清理已记录在案的临时上传文件夹）。"""
        self._http.request(
            "DELETE",
            f"{BASE_URL}/drive/v1/files/{folder_token}?type=folder",
            headers=self._auth.headers(),
        )

    def _root_folder_token(self) -> str:
        payload = self._http.request(
            "GET",
            f"{BASE_URL}/drive/explorer/v2/root_folder/meta",
            headers=self._auth.headers(),
        )
        token = (payload.get("data") or {}).get("token") or ""
        if not token:
            raise BusinessError("获取飞书云空间根目录失败：未返回 token")
        return token

    def _create_upload_folder(self) -> str:
        """在应用云盘根目录新建临时上传文件夹（与原 RPA 行为一致，每次运行新建）。"""
        payload = self._http.request(
            "POST",
            f"{BASE_URL}/drive/v1/files/create_folder",
            body={
                "folder_token": self._root_folder_token(),
                "name": self._upload_folder_name,
            },
            headers=self._auth.headers(),
        )
        token = (payload.get("data") or {}).get("token") or ""
        if not token:
            raise BusinessError("创建飞书云空间上传文件夹失败：未返回 token")
        return token

    def _upload_file(self, pdf_path: Path, folder_token: str) -> str:
        """上传单个小文件到云空间文件夹，返回 file_token。"""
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
        )
        token = (payload.get("data") or {}).get("file_token") or ""
        if not token:
            raise BusinessError("飞书上传文件未返回 file_token")
        return token

    def _move_to_wiki(self, file_token: str) -> str:
        """发起「云空间文档移动到知识库」任务，返回 task_id。"""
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
        )
        task_id = (payload.get("data") or {}).get("task_id") or ""
        if not task_id:
            raise BusinessError("移动文件到知识库未返回 task_id")
        return task_id

    def _wait_wiki_move(self, task_id: str) -> str:
        """轮询知识库迁移任务直到成功，返回新知识库节点 token。"""
        url = f"{BASE_URL}/wiki/v2/tasks/{task_id}?task_type=move"
        deadline = time.monotonic() + self._move_timeout_s
        last = "尚未返回迁移结果"
        while time.monotonic() < deadline:
            payload = self._http.request("GET", url, headers=self._auth.headers())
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
        raise BusinessError(
            f"等待知识库迁移结果超时（{self._move_timeout_s} 秒，{last}）"
        )
