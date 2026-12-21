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
    }
)


class RunStateStore:
    """SQLite 状态仓库：提供运行、需求条目、事件、文件归档与断点的读写。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    @property
    def conn(self):
        return self._db.conn

    # ---- runs ----

    def begin_run(self, *, headless: bool = False) -> int:
        """创建新运行；若存在上次未完成的运行则复用其 run_id 继续。"""
        row = self._db.conn.execute(
            "SELECT id FROM runs WHERE status = 'running' AND dry_run = 0 "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row is not None:
            return int(row["id"])
        cur = self._db.conn.execute(
            "INSERT INTO runs (started_at, status, headless) VALUES (?, 'running', ?)",
            (now_iso(), int(headless)),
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
    ) -> None:
        """结束运行并记录汇总计数。"""
        with self._db.conn:
            self._db.conn.execute(
                "UPDATE runs SET finished_at = ?, status = ?, total = ?, "
                "ok_count = ?, fail_count = ?, skip_count = ? WHERE id = ?",
                (now_iso(), status, total, ok, fail, skip, run_id),
            )

    def get_run(self, run_id: int) -> dict | None:
        row = self._db.conn.execute(
            "SELECT * FROM runs WHERE id = ?", (run_id,)
        ).fetchone()
        return dict(row) if row is not None else None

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
        )

    def ensure_item(
        self, run_id: int, demand: Demand, std_no_normalized: str
    ) -> StoredItem:
        """为本次运行建立需求条目（已存在则原样返回）。"""
        self._db.conn.execute(
            """
            INSERT INTO demand_items
                (run_id, record_id, std_no, std_no_normalized, std_name, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id, record_id) DO NOTHING
            """,
            (
                run_id,
                demand.record_id,
                demand.std_no,
                std_no_normalized,
                demand.std_name,
                now_iso(),
            ),
        )
        self._db.conn.commit()
        item = self.get_item(run_id, demand.record_id)
        assert item is not None
        return item

    def get_item(self, run_id: int, record_id: str) -> StoredItem | None:
        row = self._db.conn.execute(
            "SELECT * FROM demand_items WHERE run_id = ? AND record_id = ?",
            (run_id, record_id),
        ).fetchone()
        return self._row_to_item(row) if row is not None else None

    def update_item(self, run_id: int, record_id: str, **fields) -> None:
        """更新需求条目字段（只接受白名单列）。"""
        updates = {k: v for k, v in fields.items() if k in _ITEM_FIELDS}
        if not updates:
            return
        updates["updated_at"] = now_iso()
        cols = ", ".join(f"{key} = ?" for key in updates)
        values = [
            int(value) if isinstance(value, bool) else value
            for value in updates.values()
        ]
        with self._db.conn:
            self._db.conn.execute(
                f"UPDATE demand_items SET {cols} WHERE run_id = ? AND record_id = ?",
                (*values, run_id, record_id),
            )

    def get_completed_item(self, record_id: str) -> StoredItem | None:
        """按 record_id 查找任意一次运行中业务已完成的需求条目。"""
        row = self._db.conn.execute(
            "SELECT * FROM demand_items WHERE record_id = ? AND business_done = 1 "
            "ORDER BY id DESC LIMIT 1",
            (record_id,),
        ).fetchone()
        return self._row_to_item(row) if row is not None else None

    def pending_notifications(self) -> list[StoredItem]:
        """业务已完成但完成通知未送达的需求（每个 record_id 取最新一条）。"""
        rows = self._db.conn.execute(
            """
            SELECT * FROM demand_items
            WHERE id IN (
                SELECT MAX(id) FROM demand_items
                WHERE business_done = 1 AND notified = 0
                GROUP BY record_id
            )
            ORDER BY id
            """
        ).fetchall()
        return [self._row_to_item(row) for row in rows]

    def is_notified(self, record_id: str) -> bool:
        row = self._db.conn.execute(
            "SELECT 1 FROM demand_items WHERE record_id = ? AND business_done = 1 "
            "AND notified = 1 LIMIT 1",
            (record_id,),
        ).fetchone()
        return row is not None

    def mark_notified(self, record_id: str) -> None:
        with self._db.conn:
            self._db.conn.execute(
                "UPDATE demand_items SET notified = 1, updated_at = ? "
                "WHERE record_id = ? AND business_done = 1",
                (now_iso(), record_id),
            )

    # ---- events ----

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
                    archived_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    updated_at = excluded.updated_at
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
                "UPDATE file_archives SET upload_folder_token = '', updated_at = ? "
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
