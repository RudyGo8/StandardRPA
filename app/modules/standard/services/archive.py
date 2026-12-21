"""归档能力：校验 PDF、归档到飞书知识库并在重试前核验远端结果。"""

from __future__ import annotations

from pathlib import Path

from app.adapters.feishu.wiki import WikiClient
from app.modules.standard.models import ArchiveResult
from app.modules.standard.rules import validate_pdf_for_archive


class ArchiveService:
    """归档 PDF 到飞书知识库并生成知识库链接。"""

    def __init__(self, wiki: WikiClient, wiki_base_url: str) -> None:
        self._wiki = wiki
        self._wiki_base_url = wiki_base_url

    def _build_result(self, node_token: str, folder_token: str = "") -> ArchiveResult:
        return ArchiveResult(
            wiki_url=f"{self._wiki_base_url.rstrip('/')}/{node_token}",
            node_token=node_token,
            folder_token=folder_token,
        )

    def archive(self, pdf_path: Path) -> ArchiveResult:
        """校验 PDF 后上传并移动到知识库，返回知识库链接与节点信息。"""
        validate_pdf_for_archive(pdf_path)
        upload = self._wiki.upload_pdf(pdf_path)
        return self._build_result(upload.node_token, upload.folder_token)

    def find_existing(self, file_name: str) -> ArchiveResult | None:
        """按文件名在知识库父节点下核验是否已存在归档节点。"""
        node_token = self._wiki.find_wiki_node(file_name)
        if not node_token:
            return None
        return self._build_result(node_token)
