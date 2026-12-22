"""SQLite 初始化与迁移测试。"""

from __future__ import annotations

import pytest

from app.core.database import (
    DEFAULT_MIGRATIONS,
    Database,
    backup_database,
    restore_database,
)

_EXPECTED_TABLES = {
    "runs",
    "demand_items",
    "events",
    "file_archives",
    "checkpoints",
}


def _tables(db: Database) -> set[str]:
    rows = db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
    return {row["name"] for row in rows}


def test_database_初始化建表并记录版本(tmp_path):
    path = tmp_path / "nested" / "state.db"
    with Database(path) as db:
        assert db.version == 3
        assert _EXPECTED_TABLES <= _tables(db)
        assert {
            "app_settings",
            "task_params",
            "schedules",
            "scheduled_executions",
            "locator_history",
        } <= _tables(db)
    assert path.exists()


def test_database_重复打开不重复迁移(tmp_path):
    path = tmp_path / "state.db"
    with Database(path) as db:
        db.conn.execute(
            "INSERT INTO runs (started_at, status) VALUES ('2026-12-21T00:00:00', 'completed')"
        )
        db.conn.commit()
    with Database(path) as db:
        assert db.version == 3
        count = db.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        assert count == 1


def test_database_按版本顺序迁移(tmp_path):
    path = tmp_path / "state.db"
    migrations_v1 = (("CREATE TABLE a (id INTEGER PRIMARY KEY)",),)
    with Database(path, migrations=migrations_v1) as db:
        assert db.version == 1
        assert "a" in _tables(db)

    migrations_v2 = (
        *migrations_v1,
        ("CREATE TABLE b (id INTEGER PRIMARY KEY)",),
    )
    with Database(path, migrations=migrations_v2) as db:
        assert db.version == 2
        assert {"a", "b"} <= _tables(db)


def test_database_版本高于迁移列表时报错(tmp_path):
    path = tmp_path / "state.db"
    migrations = (("CREATE TABLE a (id INTEGER PRIMARY KEY)",),)
    with Database(path, migrations=migrations):
        pass
    with pytest.raises(RuntimeError, match="高于"):
        Database(path, migrations=())


def test_database_从v1升级到v2前自动备份(tmp_path):
    path = tmp_path / "state.db"
    v1_migrations = (DEFAULT_MIGRATIONS[0],)
    with Database(path, migrations=v1_migrations) as db:
        db.conn.execute(
            "INSERT INTO runs (started_at, status) VALUES ('2026-12-21T00:00:00', 'completed')"
        )
        db.conn.commit()
    with Database(path) as db:
        assert db.version == 3
        columns = {
            row["name"]
            for row in db.conn.execute("PRAGMA table_info(demand_items)").fetchall()
        }
        assert {"fingerprint", "notify_state"} <= columns
        archive_columns = {
            row["name"]
            for row in db.conn.execute("PRAGMA table_info(file_archives)").fetchall()
        }
        assert {"uploaded_file_token", "wiki_task_id"} <= archive_columns
        run_columns = {
            row["name"] for row in db.conn.execute("PRAGMA table_info(runs)").fetchall()
        }
        assert {
            "task_name",
            "review_count",
            "trigger_source",
            "schedule_id",
            "params_snapshot",
            "pid",
        } <= run_columns
        count = db.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        assert count == 1
        indexes = {
            row["name"]
            for row in db.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            ).fetchall()
        }
        assert "idx_demand_items_record" in indexes
        assert "idx_events_run" in indexes
    assert (tmp_path / "state.db.bak.v1").is_file()


def test_backup_database_与restore_database(tmp_path):
    source = tmp_path / "state.db"
    with Database(source) as db:
        db.conn.execute(
            "INSERT INTO runs (started_at, status) VALUES ('2026-12-21T00:00:00', 'completed')"
        )
        db.conn.commit()
    backup = backup_database(source, tmp_path / "backups" / "state.db")
    assert backup.is_file()

    with Database(source) as db:
        db.conn.execute(
            "INSERT INTO runs (started_at, status) VALUES ('2026-12-22T00:00:00', 'failed')"
        )
        db.conn.commit()
        assert db.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 2

    previous = restore_database(backup, source)
    assert previous is not None and previous.is_file()
    with Database(source) as db:
        assert db.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1


def test_restore_database_校验备份完整性与存在性(tmp_path):
    corrupted = tmp_path / "broken.db"
    corrupted.write_bytes(b"not a sqlite database")
    with pytest.raises(RuntimeError, match="完整性检查失败"):
        restore_database(corrupted, tmp_path / "target.db")
    with pytest.raises(FileNotFoundError):
        restore_database(tmp_path / "missing.db", tmp_path / "target.db")
    with pytest.raises(FileNotFoundError):
        backup_database(tmp_path / "missing.db", tmp_path / "out.db")


def test_database_从v2升级到v3保留数据并新增调度表(tmp_path):
    path = tmp_path / "state.db"
    v2_migrations = (DEFAULT_MIGRATIONS[0], DEFAULT_MIGRATIONS[1])
    with Database(path, migrations=v2_migrations) as db:
        db.conn.execute(
            "INSERT INTO runs (started_at, status, task_name) VALUES "
            "('2026-12-21T00:00:00', 'completed', 'daily')"
        )
        db.conn.commit()
    with Database(path) as db:
        assert db.version == 3
        assert db.integrity_check()
        columns = {
            row["name"] for row in db.conn.execute("PRAGMA table_info(runs)").fetchall()
        }
        assert {"trigger_source", "schedule_id", "params_snapshot", "pid"} <= columns
        assert db.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        assert "schedules" in _tables(db)
        assert (tmp_path / "state.db.bak.v2").is_file()
