"""清理策略测试：默认只清理归属明确且已完成处理的文件。"""

from __future__ import annotations

import datetime
from pathlib import Path

from app.core.database import Database
from app.modules.standard.services.cleanup import CleanupService
from app.modules.standard.services.state import RunStateStore, StoredArchive, now_iso


class FakeWiki:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.deleted: list[str] = []

    def delete_folder(self, folder_token: str) -> None:
        if self.error is not None:
            raise self.error
        self.deleted.append(folder_token)


def _archive(identity: str, **overrides) -> StoredArchive:
    values = {
        "identity": identity,
        "std_no_normalized": "GB/T1-2020",
        "version": "2020",
        "resolved_std_no": "GB/T 1-2020",
        "resolved_std_name": "标准名称",
        "file_name": "GB/T 1-2020标准名称.pdf",
        "local_path": "",
        "sha256": "",
        "file_size": 1,
        "status": "archived",
        "wiki_url": "https://x/wiki/1",
        "wiki_node_token": "node_1",
        "upload_folder_token": "",
        "archived_at": "",
        "updated_at": now_iso(),
    }
    values.update(overrides)
    return StoredArchive(**values)


def test_只清理已归档且归属明确的本地文件与记录在案的文件夹(tmp_path):
    db = Database(Path(":memory:"))
    try:
        state = RunStateStore(db)
        downloads = tmp_path / "downloads"
        downloads.mkdir()
        old_file = downloads / "old.pdf"
        recent_file = downloads / "recent.pdf"
        unknown_file = downloads / "unknown.pdf"
        outside_file = tmp_path / "outside.pdf"
        for path in (old_file, recent_file, unknown_file, outside_file):
            path.write_bytes(b"pdf")

        now = datetime.datetime(2026, 12, 21, 12, 0)
        old_at = (now - datetime.timedelta(days=10)).isoformat(timespec="seconds")
        recent_at = (now - datetime.timedelta(days=1)).isoformat(timespec="seconds")
        state.save_archive(
            _archive(
                "old",
                local_path=str(old_file),
                upload_folder_token="folder_old",
                archived_at=old_at,
            )
        )
        state.save_archive(
            _archive(
                "recent",
                local_path=str(recent_file),
                upload_folder_token="folder_recent",
                archived_at=recent_at,
            )
        )
        # 归属不明确（不在下载目录内）的旧文件不应被删除
        state.save_archive(
            _archive("outside", local_path=str(outside_file), archived_at=old_at)
        )
        wiki = FakeWiki()

        service = CleanupService(
            state,
            wiki,
            downloads_dir=downloads,
            retention_days=7,
            remote_temp_folders=True,
        )
        local_deleted, folders_deleted = service.run(now=now)

        assert local_deleted == 1
        assert folders_deleted == 1
        assert not old_file.exists()
        assert recent_file.exists()
        assert unknown_file.exists()
        assert outside_file.exists()
        assert wiki.deleted == ["folder_old"]
        old_record = state.get_archive("old")
        assert old_record is not None
        assert old_record.local_path == ""
        assert old_record.upload_folder_token == ""
        assert state.get_archive("recent").upload_folder_token == "folder_recent"
    finally:
        db.close()


def test_关闭远端清理时不删除飞书临时文件夹(tmp_path):
    db = Database(Path(":memory:"))
    try:
        state = RunStateStore(db)
        downloads = tmp_path / "downloads"
        downloads.mkdir()
        old_file = downloads / "old.pdf"
        old_file.write_bytes(b"pdf")
        old_at = (datetime.datetime.now() - datetime.timedelta(days=10)).isoformat(
            timespec="seconds"
        )
        state.save_archive(
            _archive(
                "old",
                local_path=str(old_file),
                upload_folder_token="folder_old",
                archived_at=old_at,
            )
        )
        wiki = FakeWiki()
        service = CleanupService(
            state,
            wiki,
            downloads_dir=downloads,
            retention_days=7,
            remote_temp_folders=False,
        )
        local_deleted, folders_deleted = service.run()
        assert local_deleted == 1
        assert folders_deleted == 0
        assert wiki.deleted == []
        assert state.get_archive("old").upload_folder_token == "folder_old"
    finally:
        db.close()


def test_远端删除失败保留记录不抛出(tmp_path):
    db = Database(Path(":memory:"))
    try:
        state = RunStateStore(db)
        old_at = (datetime.datetime.now() - datetime.timedelta(days=10)).isoformat(
            timespec="seconds"
        )
        state.save_archive(
            _archive("old", upload_folder_token="folder_old", archived_at=old_at)
        )
        wiki = FakeWiki(error=RuntimeError("删除失败"))
        service = CleanupService(
            state,
            wiki,
            downloads_dir=tmp_path / "downloads",
            retention_days=7,
            remote_temp_folders=True,
        )
        assert service.run() == (0, 0)
        assert state.get_archive("old").upload_folder_token == "folder_old"
    finally:
        db.close()
