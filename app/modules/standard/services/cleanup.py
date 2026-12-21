"""清理能力：只清理归属明确且已完成处理的本地文件与飞书临时文件夹。"""

from __future__ import annotations

import datetime
from pathlib import Path

from app.adapters.feishu.wiki import WikiClient
from app.core.logger import get_logger
from app.modules.standard.services.state import RunStateStore

log = get_logger(__name__)


class CleanupService:
    """按保留天数清理已归档记录对应的下载文件与飞书临时上传文件夹。"""

    def __init__(
        self,
        state: RunStateStore,
        wiki: WikiClient,
        downloads_dir: Path,
        retention_days: int,
        remote_temp_folders: bool = True,
    ) -> None:
        self._state = state
        self._wiki = wiki
        self._downloads_dir = downloads_dir
        self._retention_days = retention_days
        self._remote_temp_folders = remote_temp_folders

    def run(self, now: datetime.datetime | None = None) -> tuple[int, int]:
        """执行清理，返回（删除本地文件数，删除远端临时文件夹数）。"""
        current = now or datetime.datetime.now()
        cutoff = (current - datetime.timedelta(days=self._retention_days)).isoformat(
            timespec="seconds"
        )
        local_deleted = 0
        folders_deleted = 0
        for archive in self._state.archived_archives_before(cutoff):
            if archive.local_path:
                path = Path(archive.local_path)
                if self._is_owned(path) and path.is_file():
                    try:
                        path.unlink()
                        local_deleted += 1
                        self._state.clear_archive_local_path(archive.identity)
                        log.info("已清理已归档下载文件: %s", path)
                    except OSError:
                        log.warning("清理下载文件失败: %s", path, exc_info=True)
            if self._remote_temp_folders and archive.upload_folder_token:
                try:
                    self._wiki.delete_folder(archive.upload_folder_token)
                    folders_deleted += 1
                    self._state.clear_archive_folder_token(archive.identity)
                    log.info("已清理飞书临时文件夹: %s", archive.upload_folder_token)
                except Exception:
                    log.warning(
                        "清理飞书临时文件夹失败: %s",
                        archive.upload_folder_token,
                        exc_info=True,
                    )
        return local_deleted, folders_deleted

    def _is_owned(self, path: Path) -> bool:
        """仅当文件位于配置的下载目录内时才认为归属明确，可被清理。"""
        try:
            path.resolve().relative_to(self._downloads_dir.resolve())
            return True
        except ValueError:
            return False
