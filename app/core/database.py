"""SQLite 持久化基础设施：连接、版本化迁移与备份恢复。"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Self

# 每个元素是一个版本的迁移语句列表；索引 0 对应 user_version 0 → 1。
DEFAULT_MIGRATIONS: tuple[tuple[str, ...], ...] = (
    (
        """
        CREATE TABLE runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            status TEXT NOT NULL,
            dry_run INTEGER NOT NULL DEFAULT 0,
            headless INTEGER NOT NULL DEFAULT 0,
            total INTEGER NOT NULL DEFAULT 0,
            ok_count INTEGER NOT NULL DEFAULT 0,
            fail_count INTEGER NOT NULL DEFAULT 0,
            skip_count INTEGER NOT NULL DEFAULT 0
        )
        """,
        """
        CREATE TABLE demand_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER NOT NULL REFERENCES runs(id),
            record_id TEXT NOT NULL,
            std_no TEXT NOT NULL DEFAULT '',
            std_no_normalized TEXT NOT NULL DEFAULT '',
            std_name TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            stage TEXT NOT NULL DEFAULT 'new',
            business_done INTEGER NOT NULL DEFAULT 0,
            notified INTEGER NOT NULL DEFAULT 0,
            error TEXT NOT NULL DEFAULT '',
            info_std_no TEXT NOT NULL DEFAULT '',
            info_std_name TEXT NOT NULL DEFAULT '',
            wiki_url TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL,
            UNIQUE (run_id, record_id)
        )
        """,
        """
        CREATE TABLE events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER NOT NULL REFERENCES runs(id),
            record_id TEXT,
            event_type TEXT NOT NULL,
            message TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE file_archives (
            identity TEXT PRIMARY KEY,
            std_no_normalized TEXT NOT NULL,
            version TEXT NOT NULL,
            resolved_std_no TEXT NOT NULL DEFAULT '',
            resolved_std_name TEXT NOT NULL DEFAULT '',
            file_name TEXT NOT NULL DEFAULT '',
            local_path TEXT NOT NULL DEFAULT '',
            sha256 TEXT NOT NULL DEFAULT '',
            file_size INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL,
            wiki_url TEXT NOT NULL DEFAULT '',
            wiki_node_token TEXT NOT NULL DEFAULT '',
            upload_folder_token TEXT NOT NULL DEFAULT '',
            archived_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE checkpoints (
            run_id INTEGER PRIMARY KEY REFERENCES runs(id),
            last_record_id TEXT NOT NULL DEFAULT '',
            last_stage TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        )
        """,
    ),
    (
        # v2：业务字段指纹、通知状态、归档唯一标识链、运行任务名与待核验计数、查询索引
        "ALTER TABLE runs ADD COLUMN task_name TEXT NOT NULL DEFAULT 'daily'",
        "ALTER TABLE runs ADD COLUMN review_count INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE demand_items ADD COLUMN fingerprint TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE demand_items ADD COLUMN notify_state TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE file_archives ADD COLUMN uploaded_file_token TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE file_archives ADD COLUMN wiki_task_id TEXT NOT NULL DEFAULT ''",
        "CREATE INDEX IF NOT EXISTS idx_demand_items_record ON demand_items(record_id)",
        "CREATE INDEX IF NOT EXISTS idx_demand_items_run ON demand_items(run_id)",
        "CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id)",
        "CREATE INDEX IF NOT EXISTS idx_events_record ON events(record_id)",
        "CREATE INDEX IF NOT EXISTS idx_file_archives_status ON file_archives(status)",
    ),
    (
        # v3：动态参数、系统设置、Windows 调度配置/执行实例、运行来源、定位历史
        """
        CREATE TABLE app_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE task_params (
            task_name TEXT PRIMARY KEY,
            params_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE schedules (
            id TEXT PRIMARY KEY,
            task_name TEXT NOT NULL,
            config_json TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 0,
            program_path TEXT NOT NULL DEFAULT '',
            program_args TEXT NOT NULL DEFAULT '',
            last_slot TEXT NOT NULL DEFAULT '',
            last_registered_at TEXT NOT NULL DEFAULT '',
            registration_hash TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE scheduled_executions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            schedule_id TEXT NOT NULL,
            slot_key TEXT NOT NULL,
            status TEXT NOT NULL,
            params_snapshot TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            started_at TEXT NOT NULL DEFAULT '',
            finished_at TEXT NOT NULL DEFAULT '',
            exit_code INTEGER,
            error TEXT NOT NULL DEFAULT '',
            UNIQUE (schedule_id, slot_key)
        )
        """,
        "ALTER TABLE runs ADD COLUMN trigger_source TEXT NOT NULL DEFAULT 'manual'",
        "ALTER TABLE runs ADD COLUMN schedule_id TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE runs ADD COLUMN params_snapshot TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE runs ADD COLUMN pid INTEGER NOT NULL DEFAULT 0",
        """
        CREATE TABLE locator_history (
            element_key TEXT NOT NULL,
            page_context TEXT NOT NULL,
            selector TEXT NOT NULL,
            success_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            last_verified_at TEXT NOT NULL,
            PRIMARY KEY (element_key, page_context, selector)
        )
        """,
    ),
)


class Database:
    """SQLite 连接与迁移管理；按 PRAGMA user_version 顺序应用迁移。"""

    def __init__(
        self,
        path: Path,
        migrations: tuple[tuple[str, ...], ...] = DEFAULT_MIGRATIONS,
    ) -> None:
        self.path = path
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA busy_timeout = 10000")
        self._migrate(migrations)

    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn

    @property
    def version(self) -> int:
        return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    def _migrate(self, migrations: tuple[tuple[str, ...], ...]) -> None:
        current = self.version
        if current > len(migrations):
            raise RuntimeError(
                f"数据库版本 {current} 高于已支持的迁移数 {len(migrations)}"
            )
        if 0 < current < len(migrations) and str(self.path) != ":memory:":
            # 迁移前先做一致性备份，失败时保留原始数据库文件
            backup = self.path.with_name(f"{self.path.name}.bak.v{current}")
            self.backup(backup)
        for version in range(current + 1, len(migrations) + 1):
            with self._conn:
                for statement in migrations[version - 1]:
                    self._conn.execute(statement)
                self._conn.execute(f"PRAGMA user_version = {version}")

    def backup(self, target: Path) -> Path:
        """使用 SQLite 在线备份 API 将当前数据库备份到 target。"""
        target.parent.mkdir(parents=True, exist_ok=True)
        dest = sqlite3.connect(str(target))
        try:
            with dest:
                self._conn.backup(dest)
        finally:
            dest.close()
        return target

    def integrity_check(self) -> bool:
        row = self._conn.execute("PRAGMA integrity_check").fetchone()
        return bool(row) and str(row[0]).lower() == "ok"

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def backup_database(source: Path, target: Path) -> Path:
    """备份 SQLite 数据库文件，并校验备份文件完整性。"""
    if not source.is_file():
        raise FileNotFoundError(f"数据库文件不存在: {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(str(source))
    dest = sqlite3.connect(str(target))
    try:
        try:
            with dest:
                src.backup(dest)
            check = dest.execute("PRAGMA integrity_check").fetchone()
        except sqlite3.DatabaseError as exc:
            raise RuntimeError(f"备份失败: {type(exc).__name__}") from exc
        if not check or str(check[0]).lower() != "ok":
            raise RuntimeError(f"备份文件完整性检查失败: {target}")
    finally:
        src.close()
        dest.close()
    return target


def restore_database(backup_path: Path, target: Path) -> Path | None:
    """从备份恢复 SQLite 数据库。

    恢复前校验备份完整性；若目标已存在，先将其另存为 `<target>.before-restore`。
    返回恢复前原数据库的备份路径（目标原本不存在时返回 None）。
    """
    if not backup_path.is_file():
        raise FileNotFoundError(f"备份文件不存在: {backup_path}")
    src = sqlite3.connect(str(backup_path))
    try:
        try:
            check = src.execute("PRAGMA integrity_check").fetchone()
        except sqlite3.DatabaseError as exc:
            raise RuntimeError(f"备份文件完整性检查失败: {backup_path}") from exc
        if not check or str(check[0]).lower() != "ok":
            raise RuntimeError(f"备份文件完整性检查失败: {backup_path}")
        previous: Path | None = None
        if target.exists():
            previous = target.with_name(f"{target.name}.before-restore")
            target.parent.mkdir(parents=True, exist_ok=True)
            prev_conn = sqlite3.connect(str(previous))
            target_conn = sqlite3.connect(str(target))
            try:
                with prev_conn:
                    target_conn.backup(prev_conn)
            finally:
                prev_conn.close()
                target_conn.close()
        target.parent.mkdir(parents=True, exist_ok=True)
        dest = sqlite3.connect(str(target))
        try:
            with dest:
                src.backup(dest)
            check = dest.execute("PRAGMA integrity_check").fetchone()
            if not check or str(check[0]).lower() != "ok":
                raise RuntimeError(f"恢复后数据库完整性检查失败: {target}")
        finally:
            dest.close()
        return previous
    finally:
        src.close()
