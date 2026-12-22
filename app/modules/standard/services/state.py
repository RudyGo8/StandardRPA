"""标准查新持久化：任务运行、需求条目、执行事件、文件归档与断点状态。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.core.database import Database
from app.modules.standard.models import Demand


def now_iso() -> str:
    """当前本地时间 ISO 字符串（秒精度），用于时间戳字段。"""
    return datetime.now().isoformat(timespec="seconds")


@dataclass(frozen=True)
class StoredItem:
    """单条需求的持久化状态。"""

    run_id: int
    record_id: str
    std_no: str
    std_no_normalized: str
    std_name: str
    status: str
    stage: str
    business_done: bool
    notified: bool
    error: str
    info_std_no: str
    info_std_name: str
    wiki_url: str
    fingerprint: str = ""
    notify_state: str = ""
    updated_at: str = ""


@dataclass(frozen=True)
class StoredArchive:
    """标准文件的归档状态；identity 含规范化编号与版本。"""

    identity: str
    std_no_normalized: str
    version: str
    resolved_std_no: str
    resolved_std_name: str
    file_name: str
    local_path: str
    sha256: str
    file_size: int
    status: str
    wiki_url: str
    wiki_node_token: str
    upload_folder_token: str
    archived_at: str
    updated_at: str
    uploaded_file_token: str = ""
    wiki_task_id: str = ""


_ITEM_FIELDS = frozenset(
    {
        "std_no",
        "std_no_normalized",
        "std_name",
        "status",
        "stage",
        "business_done",
        "notified",
        "error",
        "info_std_no",
        "info_std_name",
        "wiki_url",
        "fingerprint",
        "notify_state",
    }
)


def _sql_value(value):
    return int(value) if isinstance(value, bool) else value


class RunStateStore:
    """SQLite 状态仓库：提供运行、需求条目、事件、文件归档与断点的读写。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    @property
    def conn(self):
        return self._db.conn

    # ---- runs ----

    def begin_run(
        self,
        *,
        task_name: str = "daily",
        headless: bool = False,
        trigger_source: str = "manual",
        schedule_id: str = "",
        params_snapshot: str = "",
        pid: int = 0,
    ) -> int:
        """创建新运行；若存在同任务上次未完成的运行则复用其 run_id 继续。"""
        row = self._db.conn.execute(
            "SELECT id FROM runs WHERE status = 'running' AND dry_run = 0 "
            "AND task_name = ? ORDER BY id DESC LIMIT 1",
            (task_name,),
        ).fetchone()
        if row is not None:
            with self._db.conn:
                self._db.conn.execute(
                    "UPDATE runs SET trigger_source = ?, schedule_id = ?, "
                    "params_snapshot = ?, pid = ? WHERE id = ?",
                    (
                        trigger_source,
                        schedule_id,
                        params_snapshot,
                        int(pid),
                        int(row["id"]),
                    ),
                )
            return int(row["id"])
        cur = self._db.conn.execute(
            "INSERT INTO runs (started_at, status, headless, task_name, "
            "trigger_source, schedule_id, params_snapshot, pid) "
            "VALUES (?, 'running', ?, ?, ?, ?, ?, ?)",
            (
                now_iso(),
                int(headless),
                task_name,
                trigger_source,
                schedule_id,
                params_snapshot,
                int(pid),
            ),
        )
        self._db.conn.commit()
        return int(cur.lastrowid)

    def finish_run(
        self,
        run_id: int,
        status: str,
        *,
        total: int = 0,
        ok: int = 0,
        fail: int = 0,
        skip: int = 0,
        review: int = 0,
    ) -> None:
        """结束运行并记录汇总计数。"""
        with self._db.conn:
            self._db.conn.execute(
                "UPDATE runs SET finished_at = ?, status = ?, total = ?, "
                "ok_count = ?, fail_count = ?, skip_count = ?, review_count = ? "
                "WHERE id = ?",
                (now_iso(), status, total, ok, fail, skip, review, run_id),
            )

    def get_run(self, run_id: int) -> dict | None:
        row = self._db.conn.execute(
            "SELECT * FROM runs WHERE id = ?", (run_id,)
        ).fetchone()
        return dict(row) if row is not None else None

    def recent_runs(self, limit: int = 20) -> list[dict]:
        rows = self._db.conn.execute(
            "SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(row) for row in rows]

    def running_runs(self) -> list[dict]:
        """所有标记为 running 且未 dry-run 的运行（供 GUI 识别定时任务/残留状态）。"""
        rows = self._db.conn.execute(
            "SELECT * FROM runs WHERE status = 'running' AND dry_run = 0 "
            "ORDER BY id DESC"
        ).fetchall()
        return [dict(row) for row in rows]

    # ---- demand_items ----

    @staticmethod
    def _row_to_item(row) -> StoredItem:
        return StoredItem(
            run_id=int(row["run_id"]),
            record_id=row["record_id"],
            std_no=row["std_no"],
            std_no_normalized=row["std_no_normalized"],
            std_name=row["std_name"],
            status=row["status"],
            stage=row["stage"],
            business_done=bool(row["business_done"]),
            notified=bool(row["notified"]),
            error=row["error"],
            info_std_no=row["info_std_no"],
            info_std_name=row["info_std_name"],
            wiki_url=row["wiki_url"],
            fingerprint=row["fingerprint"],
            notify_state=row["notify_state"],
            updated_at=row["updated_at"],
        )

    def ensure_record(
        self,
        run_id: int,
        record_id: str,
        std_no: str,
        std_no_normalized: str,
        std_name: str,
        fingerprint: str = "",
    ) -> StoredItem:
        """为本次运行建立条目；业务字段指纹变化时重置该条目的处理状态。"""
        self._db.conn.execute(
            """
            INSERT INTO demand_items
                (run_id, record_id, std_no, std_no_normalized, std_name,
                 fingerprint, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id, record_id) DO NOTHING
            """,
            (
                run_id,
                record_id,
                std_no,
                std_no_normalized,
                std_name,
                fingerprint,
                now_iso(),
            ),
        )
        self._db.conn.commit()
        item = self.get_item(run_id, record_id)
        assert item is not None
        if fingerprint and item.fingerprint == "":
            # 旧版本数据库升级：补写指纹但不重置既有进度
            self.update_item(run_id, record_id, fingerprint=fingerprint)
            item = self.get_item(run_id, record_id)
            assert item is not None
        elif fingerprint and item.fingerprint != fingerprint:
            # 同一 record_id 业务内容发生变化：重置处理状态，避免误跳过
            self.update_item(
                run_id,
                record_id,
                std_no=std_no,
                std_no_normalized=std_no_normalized,
                std_name=std_name,
                fingerprint=fingerprint,
                status="pending",
                stage="new",
                business_done=False,
                notified=False,
                notify_state="",
                error="",
                info_std_no="",
                info_std_name="",
                wiki_url="",
            )
            item = self.get_item(run_id, record_id)
            assert item is not None
        return item

    def ensure_item(
        self,
        run_id: int,
        demand: Demand,
        std_no_normalized: str,
        fingerprint: str = "",
    ) -> StoredItem:
        """为本次运行建立需求条目；业务字段指纹变化时重置该条目的处理状态。"""
        return self.ensure_record(
            run_id,
            demand.record_id,
            demand.std_no,
            std_no_normalized,
            demand.std_name,
            fingerprint,
        )

    def get_item(self, run_id: int, record_id: str) -> StoredItem | None:
        row = self._db.conn.execute(
            "SELECT * FROM demand_items WHERE run_id = ? AND record_id = ?",
            (run_id, record_id),
        ).fetchone()
        return self._row_to_item(row) if row is not None else None

    def items_for_run(self, run_id: int) -> list[StoredItem]:
        rows = self._db.conn.execute(
            "SELECT * FROM demand_items WHERE run_id = ? ORDER BY id", (run_id,)
        ).fetchall()
        return [self._row_to_item(row) for row in rows]

    def update_item(self, run_id: int, record_id: str, **fields) -> None:
        """更新需求条目字段（只接受白名单列）。"""
        updates = {k: v for k, v in fields.items() if k in _ITEM_FIELDS}
        if not updates:
            return
        updates["updated_at"] = now_iso()
        cols = ", ".join(f"{key} = ?" for key in updates)
        values = [_sql_value(value) for value in updates.values()]
        with self._db.conn:
            self._db.conn.execute(
                f"UPDATE demand_items SET {cols} WHERE run_id = ? AND record_id = ?",
                (*values, run_id, record_id),
            )

    def advance_item(
        self,
        run_id: int,
        record_id: str,
        stage: str,
        *,
        event_type: str | None = None,
        message: str = "",
        **fields,
    ) -> None:
        """单事务更新条目阶段、运行断点与执行事件，避免多次提交。"""
        updates = {k: v for k, v in fields.items() if k in _ITEM_FIELDS}
        updates["stage"] = stage
        now = now_iso()
        updates["updated_at"] = now
        cols = ", ".join(f"{key} = ?" for key in updates)
        values = [_sql_value(value) for value in updates.values()]
        with self._db.conn:
            self._db.conn.execute(
                f"UPDATE demand_items SET {cols} WHERE run_id = ? AND record_id = ?",
                (*values, run_id, record_id),
            )
            self._db.conn.execute(
                """
                INSERT INTO checkpoints (run_id, last_record_id, last_stage, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    last_record_id = excluded.last_record_id,
                    last_stage = excluded.last_stage,
                    updated_at = excluded.updated_at
                """,
                (run_id, record_id, stage, now),
            )
            if event_type:
                self._db.conn.execute(
                    "INSERT INTO events (run_id, record_id, event_type, message, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (run_id, record_id, event_type, message, now),
                )

    def get_completed_item(
        self,
        record_id: str,
        fingerprint: str | None = None,
        task_name: str | None = None,
    ) -> StoredItem | None:
        """按 record_id（可选匹配业务指纹/任务名）查找业务已完成的条目。"""
        if task_name is None:
            sql = "SELECT * FROM demand_items WHERE record_id = ? AND business_done = 1"
            params: list = [record_id]
        else:
            sql = (
                "SELECT d.* FROM demand_items d "
                "JOIN runs r ON r.id = d.run_id "
                "WHERE d.record_id = ? AND d.business_done = 1 "
                "AND r.task_name = ?"
            )
            params = [record_id, task_name]
        if fingerprint is not None:
            sql += (
                " AND fingerprint = ?"
                if task_name is None
                else " AND d.fingerprint = ?"
            )
            params.append(fingerprint)
        sql += (
            " ORDER BY id DESC LIMIT 1"
            if task_name is None
            else " ORDER BY d.id DESC LIMIT 1"
        )
        row = self._db.conn.execute(sql, params).fetchone()
        return self._row_to_item(row) if row is not None else None

    def pending_notifications(self, task_name: str | None = None) -> list[StoredItem]:
        """业务已完成、完成通知未送达且结果不是 unknown 的需求。"""
        sql = """
            SELECT d.* FROM demand_items d
            JOIN runs r ON r.id = d.run_id
            WHERE d.business_done = 1
              AND d.notified = 0
              AND d.notify_state != 'unknown'
              AND d.id = (
                  SELECT MAX(id) FROM demand_items d2
                  WHERE d2.record_id = d.record_id
                    AND d2.fingerprint = d.fingerprint
              )
        """
        params: list = []
        if task_name is not None:
            sql += " AND r.task_name = ?"
            params.append(task_name)
        sql += " ORDER BY d.id"
        rows = self._db.conn.execute(sql, params).fetchall()
        return [self._row_to_item(row) for row in rows]

    def pending_notification_items(
        self, task_name: str | None = None
    ) -> list[StoredItem]:
        """所有完成通知未送达的需求（含 unknown，用于状态查询）。"""
        sql = """
            SELECT d.* FROM demand_items d
            JOIN runs r ON r.id = d.run_id
            WHERE d.business_done = 1
              AND d.notified = 0
              AND d.id = (
                  SELECT MAX(id) FROM demand_items d2
                  WHERE d2.record_id = d.record_id
                    AND d2.fingerprint = d.fingerprint
              )
        """
        params: list = []
        if task_name is not None:
            sql += " AND r.task_name = ?"
            params.append(task_name)
        sql += " ORDER BY d.id"
        rows = self._db.conn.execute(sql, params).fetchall()
        return [self._row_to_item(row) for row in rows]

    def is_notified(self, record_id: str, fingerprint: str | None = None) -> bool:
        sql = (
            "SELECT 1 FROM demand_items WHERE record_id = ? AND business_done = 1 "
            "AND notified = 1"
        )
        params: list = [record_id]
        if fingerprint is not None:
            sql += " AND fingerprint = ?"
            params.append(fingerprint)
        sql += " LIMIT 1"
        row = self._db.conn.execute(sql, params).fetchone()
        return row is not None

    def mark_notified(self, record_id: str, fingerprint: str | None = None) -> None:
        sql = (
            "UPDATE demand_items SET notified = 1, notify_state = 'sent', "
            "updated_at = ? WHERE record_id = ? AND business_done = 1"
        )
        params: list = [now_iso(), record_id]
        if fingerprint is not None:
            sql += " AND fingerprint = ?"
            params.append(fingerprint)
        with self._db.conn:
            self._db.conn.execute(sql, params)

    def mark_notification_disabled(
        self, record_id: str, fingerprint: str | None = None
    ) -> None:
        """本次关闭飞书通知：标记为已处理但非已发送，避免以后突然补发。"""
        sql = (
            "UPDATE demand_items SET notified = 1, notify_state = 'disabled', "
            "updated_at = ? WHERE record_id = ? AND business_done = 1"
        )
        params: list = [now_iso(), record_id]
        if fingerprint is not None:
            sql += " AND fingerprint = ?"
            params.append(fingerprint)
        with self._db.conn:
            self._db.conn.execute(sql, params)

    def review_items(self, limit: int = 50) -> list[StoredItem]:
        """最新状态为失败或待人工核验的需求条目。"""
        rows = self._db.conn.execute(
            """
            SELECT * FROM demand_items
            WHERE id IN (
                SELECT MAX(id) FROM demand_items GROUP BY record_id
            )
              AND status IN ('failed', 'needs_review')
            ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [self._row_to_item(row) for row in rows]

    # ---- events ----

    def business_time(self, record_id: str) -> str:
        """返回条目业务完成事件时间（用于补发卡片恢复原始业务时间）。"""
        row = self._db.conn.execute(
            "SELECT created_at FROM events WHERE record_id = ? "
            "AND event_type IN ('written', 'hosted_deleted') "
            "ORDER BY id DESC LIMIT 1",
            (record_id,),
        ).fetchone()
        return str(row["created_at"]) if row is not None else ""

    def record_event(
        self,
        run_id: int,
        record_id: str | None,
        event_type: str,
        message: str = "",
    ) -> None:
        """记录一条执行事件，用于审计与问题排查。"""
        with self._db.conn:
            self._db.conn.execute(
                "INSERT INTO events (run_id, record_id, event_type, message, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (run_id, record_id, event_type, message, now_iso()),
            )

    def list_events(self, run_id: int | None = None) -> list[dict]:
        if run_id is None:
            rows = self._db.conn.execute("SELECT * FROM events ORDER BY id").fetchall()
        else:
            rows = self._db.conn.execute(
                "SELECT * FROM events WHERE run_id = ? ORDER BY id", (run_id,)
            ).fetchall()
        return [dict(row) for row in rows]

    def count_events(self, run_id: int, event_type: str) -> int:
        row = self._db.conn.execute(
            "SELECT COUNT(*) FROM events WHERE run_id = ? AND event_type = ?",
            (run_id, event_type),
        ).fetchone()
        return int(row[0]) if row else 0

    # ---- file_archives ----

    @staticmethod
    def _row_to_archive(row) -> StoredArchive:
        return StoredArchive(
            identity=row["identity"],
            std_no_normalized=row["std_no_normalized"],
            version=row["version"],
            resolved_std_no=row["resolved_std_no"],
            resolved_std_name=row["resolved_std_name"],
            file_name=row["file_name"],
            local_path=row["local_path"],
            sha256=row["sha256"],
            file_size=int(row["file_size"]),
            status=row["status"],
            wiki_url=row["wiki_url"],
            wiki_node_token=row["wiki_node_token"],
            upload_folder_token=row["upload_folder_token"],
            archived_at=row["archived_at"],
            updated_at=row["updated_at"],
            uploaded_file_token=row["uploaded_file_token"],
            wiki_task_id=row["wiki_task_id"],
        )

    def get_archive(self, identity: str) -> StoredArchive | None:
        row = self._db.conn.execute(
            "SELECT * FROM file_archives WHERE identity = ?", (identity,)
        ).fetchone()
        return self._row_to_archive(row) if row is not None else None

    def save_archive(self, archive: StoredArchive) -> None:
        """按 identity 插入或覆盖文件归档记录。"""
        with self._db.conn:
            self._db.conn.execute(
                """
                INSERT INTO file_archives (
                    identity, std_no_normalized, version, resolved_std_no,
                    resolved_std_name, file_name, local_path, sha256, file_size,
                    status, wiki_url, wiki_node_token, upload_folder_token,
                    archived_at, updated_at, uploaded_file_token, wiki_task_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(identity) DO UPDATE SET
                    std_no_normalized = excluded.std_no_normalized,
                    version = excluded.version,
                    resolved_std_no = excluded.resolved_std_no,
                    resolved_std_name = excluded.resolved_std_name,
                    file_name = excluded.file_name,
                    local_path = excluded.local_path,
                    sha256 = excluded.sha256,
                    file_size = excluded.file_size,
                    status = excluded.status,
                    wiki_url = excluded.wiki_url,
                    wiki_node_token = excluded.wiki_node_token,
                    upload_folder_token = excluded.upload_folder_token,
                    archived_at = excluded.archived_at,
                    updated_at = excluded.updated_at,
                    uploaded_file_token = excluded.uploaded_file_token,
                    wiki_task_id = excluded.wiki_task_id
                """,
                (
                    archive.identity,
                    archive.std_no_normalized,
                    archive.version,
                    archive.resolved_std_no,
                    archive.resolved_std_name,
                    archive.file_name,
                    archive.local_path,
                    archive.sha256,
                    archive.file_size,
                    archive.status,
                    archive.wiki_url,
                    archive.wiki_node_token,
                    archive.upload_folder_token,
                    archive.archived_at,
                    archive.updated_at,
                    archive.uploaded_file_token,
                    archive.wiki_task_id,
                ),
            )

    def archived_archives_before(self, cutoff_iso: str) -> list[StoredArchive]:
        """查询归档完成时间早于 cutoff 的归档记录。"""
        rows = self._db.conn.execute(
            "SELECT * FROM file_archives WHERE status = 'archived' "
            "AND archived_at != '' AND archived_at < ? ORDER BY archived_at",
            (cutoff_iso,),
        ).fetchall()
        return [self._row_to_archive(row) for row in rows]

    def clear_archive_local_path(self, identity: str) -> None:
        with self._db.conn:
            self._db.conn.execute(
                "UPDATE file_archives SET local_path = '', updated_at = ? "
                "WHERE identity = ?",
                (now_iso(), identity),
            )

    def clear_archive_folder_token(self, identity: str) -> None:
        with self._db.conn:
            self._db.conn.execute(
                "UPDATE file_archives SET upload_folder_token = '', "
                "uploaded_file_token = '', wiki_task_id = '', updated_at = ? "
                "WHERE identity = ?",
                (now_iso(), identity),
            )

    # ---- checkpoints ----

    def save_checkpoint(self, run_id: int, record_id: str, stage: str) -> None:
        """记录本次运行最近处理到的需求与阶段，用于断点追踪。"""
        with self._db.conn:
            self._db.conn.execute(
                """
                INSERT INTO checkpoints (run_id, last_record_id, last_stage, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    last_record_id = excluded.last_record_id,
                    last_stage = excluded.last_stage,
                    updated_at = excluded.updated_at
                """,
                (run_id, record_id, stage, now_iso()),
            )

    def get_checkpoint(self, run_id: int) -> dict | None:
        row = self._db.conn.execute(
            "SELECT * FROM checkpoints WHERE run_id = ?", (run_id,)
        ).fetchone()
        return dict(row) if row is not None else None
