"""持久化状态仓库测试：运行、需求、事件、归档与断点模型。"""

from __future__ import annotations

import datetime
from pathlib import Path

from app.core.database import Database
from app.modules.standard.models import Demand
from app.modules.standard.services.state import RunStateStore, StoredArchive, now_iso


def _demand(record_id: str = "rec_1", std_no: str = "GB/T 1-2020") -> Demand:
    return Demand(
        record_id=record_id,
        std_no=std_no,
        std_name="标准名称",
        created=datetime.datetime(2026, 12, 21, 9, 0),
    )


def _store() -> tuple[Database, RunStateStore]:
    db = Database(Path(":memory:"))
    return db, RunStateStore(db)


def test_begin_run_复用时未完成运行_完成后新建():
    db, store = _store()
    try:
        run1 = store.begin_run(headless=True)
        assert store.begin_run() == run1
        store.finish_run(run1, "completed", total=1, ok=1)
        run2 = store.begin_run()
        assert run2 != run1
    finally:
        db.close()


def test_需求条目与通知查询():
    db, store = _store()
    try:
        run_id = store.begin_run()
        demand = _demand()
        item = store.ensure_item(run_id, demand, "GB/T1-2020")
        assert item.stage == "new" and not item.business_done
        store.update_item(
            run_id,
            demand.record_id,
            stage="written",
            business_done=True,
            notified=False,
            info_std_no="GB/T 1-2020",
            info_std_name="标准名称",
        )
        completed = store.get_completed_item(demand.record_id)
        assert completed is not None
        assert completed.business_done is True
        pending = store.pending_notifications()
        assert [p.record_id for p in pending] == [demand.record_id]
        store.mark_notified(demand.record_id)
        assert store.pending_notifications() == []
        assert store.is_notified(demand.record_id) is True
    finally:
        db.close()


def test_事件与断点记录():
    db, store = _store()
    try:
        run_id = store.begin_run()
        store.record_event(run_id, "rec_1", "ordering")
        store.record_event(run_id, None, "run_started")
        store.save_checkpoint(run_id, "rec_1", "ordering")
        events = store.list_events(run_id)
        assert [e["event_type"] for e in events] == ["ordering", "run_started"]
        checkpoint = store.get_checkpoint(run_id)
        assert checkpoint["last_record_id"] == "rec_1"
        assert checkpoint["last_stage"] == "ordering"
    finally:
        db.close()


def test_文件归档记录读写与清理字段():
    db, store = _store()
    try:
        archive = StoredArchive(
            identity="GB/T1-2020|2020",
            std_no_normalized="GB/T1-2020",
            version="2020",
            resolved_std_no="GB/T 1-2020",
            resolved_std_name="标准名称",
            file_name="GB/T 1-2020标准名称.pdf",
            local_path="/tmp/a.pdf",
            sha256="abc",
            file_size=10,
            status="archived",
            wiki_url="https://x/wiki/1",
            wiki_node_token="node_1",
            upload_folder_token="folder_1",
            archived_at="2026-01-01T00:00:00",
            updated_at=now_iso(),
        )
        store.save_archive(archive)
        loaded = store.get_archive(archive.identity)
        assert loaded == archive
        assert [
            a.identity for a in store.archived_archives_before("2026-02-01T00:00:00")
        ] == [archive.identity]
        store.clear_archive_local_path(archive.identity)
        store.clear_archive_folder_token(archive.identity)
        cleared = store.get_archive(archive.identity)
        assert cleared is not None
        assert cleared.local_path == "" and cleared.upload_folder_token == ""
    finally:
        db.close()
