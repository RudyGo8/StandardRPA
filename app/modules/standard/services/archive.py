"""归档能力：分步归档到飞书知识库，支持基于远端唯一标识的核验与续跑。"""

from __future__ import annotations

from pathlib import Path

from app.adapters.feishu.wiki import WikiClient
from app.modules.standard.models import ArchiveResult
from app.modules.standard.rules import validate_pdf_for_archive


class ArchiveService:
    """把 PDF 归档拆成可持久化的步骤：建目录 → 上传 → 移动 → 轮询结果。"""

    def __init__(self, wiki: WikiClient, wiki_base_url: str) -> None:
        self._wiki = wiki
        self._wiki_base_url = wiki_base_url

    def _build_result(self, node_token: str, folder_token: str = "") -> ArchiveResult:
        return ArchiveResult(
            wiki_url=f"{self._wiki_base_url.rstrip('/')}/{node_token}",
            node_token=node_token,
            folder_token=folder_token,
        )

    def create_folder(self) -> str:
        """创建本次归档的临时上传文件夹，返回 folder_token。"""
        return self._wiki.create_upload_folder()

    def find_uploaded_file(self, folder_token: str, file_name: str) -> str | None:
        """在已记录的临时文件夹内按文件名核验是否已上传，返回 file_token。"""
        return self._wiki.find_uploaded_file(folder_token, file_name)

    def upload(self, pdf_path: Path, folder_token: str) -> str:
        """校验并上传 PDF 到临时文件夹（非幂等），返回 file_token。"""
        validate_pdf_for_archive(pdf_path)
        return self._wiki.upload_file(pdf_path, folder_token)

    def move(self, file_token: str) -> str:
        """把已上传文件移动到知识库（非幂等），返回迁移 task_id。"""
        return self._wiki.move_to_wiki(file_token)

    def wait_move(self, task_id: str, folder_token: str = "") -> ArchiveResult:
        """等待迁移任务完成，返回知识库链接与节点 token。"""
        node_token = self._wiki.wait_wiki_move(task_id)
        return self._build_result(node_token, folder_token)

    def find_existing(self, file_name: str) -> ArchiveResult | None:
        """按文件名在知识库父节点下核验是否已存在归档节点。"""
        node_token = self._wiki.find_wiki_node(file_name)
        if not node_token:
            return None
        return self._build_result(node_token)
