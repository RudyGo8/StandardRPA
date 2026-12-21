"""SQLite 初始化与迁移测试。"""

from __future__ import annotations

import pytest

from app.core.database import Database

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
        assert db.version == 1
        assert _EXPECTED_TABLES <= _tables(db)
    assert path.exists()


def test_database_重复打开不重复迁移(tmp_path):
    path = tmp_path / "state.db"
    with Database(path) as db:
        db.conn.execute(
            "INSERT INTO runs (started_at, status) VALUES ('2026-12-21T00:00:00', 'completed')"
        )
        db.conn.commit()
    with Database(path) as db:
        assert db.version == 1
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
