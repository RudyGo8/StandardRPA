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


def test_advance_item_单事务更新阶段断点与事件():
    db, store = _store()
    try:
        run_id = store.begin_run()
        demand = _demand()
        store.ensure_item(run_id, demand, "GB/T1-2020", "fp-1")
        store.advance_item(
            run_id,
            demand.record_id,
            "archived",
            event_type="archived",
            message="node_1",
            status="success",
            business_done=True,
        )
        item = store.get_item(run_id, demand.record_id)
        assert item is not None
        assert item.stage == "archived"
        assert item.business_done is True
        checkpoint = store.get_checkpoint(run_id)
        assert checkpoint["last_stage"] == "archived"
        events = store.list_events(run_id)
        assert events[-1]["event_type"] == "archived"
        assert events[-1]["message"] == "node_1"
        assert store.count_events(run_id, "archived") == 1
    finally:
        db.close()


def test_业务字段指纹变化重置需求处理状态():
    db, store = _store()
    try:
        run_id = store.begin_run()
        demand = _demand()
        item = store.ensure_item(run_id, demand, "GB/T1-2020", "fp-1")
        assert item.fingerprint == "fp-1"
        store.advance_item(
            run_id,
            demand.record_id,
            "done",
            status="success",
            business_done=True,
            notified=True,
            info_std_no="GB/T 1-2020",
        )
        assert store.get_completed_item(demand.record_id, "fp-1") is not None
        assert store.get_completed_item(demand.record_id, "fp-2") is None

        reset = store.ensure_item(run_id, demand, "GB/T1-2020", "fp-2")
        assert reset.fingerprint == "fp-2"
        assert reset.stage == "new"
        assert reset.status == "pending"
        assert reset.business_done is False
        assert reset.notified is False
        assert reset.info_std_no == ""
    finally:
        db.close()


def test_旧版本指纹为空时回填指纹不重置进度():
    db, store = _store()
    try:
        run_id = store.begin_run()
        demand = _demand()
        store.ensure_item(run_id, demand, "GB/T1-2020", "")
        store.update_item(
            run_id,
            demand.record_id,
            status="success",
            business_done=True,
            notified=True,
        )
        item = store.ensure_item(run_id, demand, "GB/T1-2020", "fp-new")
        assert item.fingerprint == "fp-new"
        assert item.business_done is True
        assert item.status == "success"
    finally:
        db.close()


def test_通知状态unknown不被自动补发():
    db, store = _store()
    try:
        run_id = store.begin_run()
        demand = _demand()
        store.ensure_item(run_id, demand, "GB/T1-2020", "fp")
        store.update_item(
            run_id,
            demand.record_id,
            status="success",
            business_done=True,
            notified=False,
            notify_state="unknown",
            info_std_no="GB/T 1-2020",
        )
        assert store.pending_notifications() == []
        pending_all = store.pending_notification_items()
        assert [i.record_id for i in pending_all] == [demand.record_id]
        assert pending_all[0].notify_state == "unknown"
    finally:
        db.close()


def test_begin_run_按任务名恢复未完成运行():
    db, store = _store()
    try:
        daily_run = store.begin_run(task_name="daily")
        search_run = store.begin_run(task_name="search")
        assert search_run != daily_run
        assert store.begin_run(task_name="daily") == daily_run
        store.finish_run(daily_run, "completed", review=2)
        run = store.get_run(daily_run)
        assert run["task_name"] == "daily"
        assert run["review_count"] == 2
    finally:
        db.close()
