"""清理能力：仅清理归属明确且已完成处理的本地文件与已确认空的飞书临时文件夹。"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from pathlib import Path

from app.adapters.feishu.wiki import WikiClient
from app.core.logger import get_logger
from app.modules.standard.services.state import RunStateStore

log = get_logger(__name__)


@dataclass
class CleanupReport:
    """清理结果统计。"""

    local_candidates: int = 0
    local_deleted: int = 0
    folder_candidates: int = 0
    folders_deleted: int = 0
    folders_skipped_nonempty: int = 0


class CleanupService:
    """按保留天数清理已归档记录对应的下载文件与飞书临时上传文件夹。"""

    def __init__(
        self,
        state: RunStateStore,
        wiki: WikiClient | None,
        downloads_dir: Path,
        retention_days: int,
        remote_temp_folders: bool = False,
    ) -> None:
        self._state = state
        self._wiki = wiki
        self._downloads_dir = downloads_dir
        self._retention_days = retention_days
        self._remote_temp_folders = remote_temp_folders

    def run(
        self,
        now: datetime.datetime | None = None,
        *,
        preview: bool = False,
    ) -> CleanupReport:
        """执行或预览清理；preview=True 时只统计候选，不删除任何文件/文件夹。"""
        current = now or datetime.datetime.now()
        cutoff = (current - datetime.timedelta(days=self._retention_days)).isoformat(
            timespec="seconds"
        )
        report = CleanupReport()
        for archive in self._state.archived_archives_before(cutoff):
            if archive.local_path:
                path = Path(archive.local_path)
                if self._is_owned(path) and path.is_file():
                    report.local_candidates += 1
                    if not preview:
                        try:
                            path.unlink()
                            report.local_deleted += 1
                            self._state.clear_archive_local_path(archive.identity)
                            log.info("已清理已归档下载文件: %s", path)
                        except OSError:
                            log.warning("清理下载文件失败: %s", path, exc_info=True)
            if self._remote_temp_folders and archive.upload_folder_token:
                report.folder_candidates += 1
                if not preview:
                    self._cleanup_folder(
                        archive.identity, archive.upload_folder_token, report
                    )
        return report

    def _cleanup_folder(
        self, identity: str, folder_token: str, report: CleanupReport
    ) -> None:
        if self._wiki is None:
            return
        try:
            files = self._wiki.list_folder_files(folder_token)
            if files:
                # 存在未知文件或人工新增内容时跳过，禁止直接删除
                report.folders_skipped_nonempty += 1
                log.warning(
                    "飞书临时文件夹非空，跳过清理: %s（%d 项）",
                    folder_token,
                    len(files),
                )
                return
            self._wiki.delete_folder(folder_token)
            report.folders_deleted += 1
            self._state.clear_archive_folder_token(identity)
            log.info("已清理飞书临时文件夹: %s", folder_token)
        except Exception:
            log.warning("清理飞书临时文件夹失败: %s", folder_token, exc_info=True)

    def _is_owned(self, path: Path) -> bool:
        """仅当文件真实路径位于配置的下载目录内时才认为归属明确，可被清理。"""
        try:
            path.resolve().relative_to(self._downloads_dir.resolve())
            return True
        except ValueError:
            return False
