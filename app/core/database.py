"""SQLite 持久化基础设施：连接与版本化迁移。"""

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
)


class Database:
    """SQLite 连接与迁移管理；按 PRAGMA user_version 顺序应用迁移。"""

    def __init__(
        self,
        path: Path,
        migrations: tuple[tuple[str, ...], ...] = DEFAULT_MIGRATIONS,
    ) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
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
        for version in range(current + 1, len(migrations) + 1):
            with self._conn:
                for statement in migrations[version - 1]:
                    self._conn.execute(statement)
                self._conn.execute(f"PRAGMA user_version = {version}")

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc) -> None:
        self.close()
