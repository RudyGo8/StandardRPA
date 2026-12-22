"""运维命令测试：doctor / status / cleanup / backup / restore（不访问外部系统）。"""

from __future__ import annotations

import datetime
import json
from types import SimpleNamespace

from app.commands import backup as backup_cmd
from app.commands import cleanup as cleanup_cmd
from app.commands import doctor as doctor_cmd
from app.commands import status as status_cmd
from app.core.database import Database
from app.core.exit_codes import (
    EXIT_CONFIG_ERROR,
    EXIT_FAILURE,
    EXIT_OK,
)
from app.modules.standard.models import Demand
from app.modules.standard.services.state import (
    RunStateStore,
    StoredArchive,
    now_iso,
)


def make_cfg(tmp_path, **overrides) -> SimpleNamespace:
    values = {
        "downloads_dir": tmp_path / "downloads",
        "logs_dir": tmp_path / "logs",
        "artifacts_dir": tmp_path / "artifacts",
        "database_path": tmp_path / "state.db",
        "state_file": tmp_path / "state.json",
        "cleanup_retention_days": 7,
        "cleanup_remote_temp_folders": False,
        "cleanup_enabled": True,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_doctor_离线检查全部通过(tmp_path):
    cfg = make_cfg(tmp_path)
    browsers = tmp_path / "browsers"
    (browsers / "chromium-1234").mkdir(parents=True)
    results = doctor_cmd.check_environment(
        cfg,
        browsers_dir=browsers,
        lock_file=tmp_path / "daily.lock",
        project_root=tmp_path,
    )
    statuses = {result.name: result.status for result in results}
    assert statuses["python"] == "OK"
    assert statuses["dependencies"] == "OK"
    assert statuses["env"] == "OK"
    assert statuses["chromium"] == "OK"
    assert statuses["sqlite"] == "OK"
    assert statuses["lock"] == "OK"
    assert all(result.status in ("OK", "WARN") for result in results)


def test_doctor_缺少chromium报告FAIL(tmp_path):
    cfg = make_cfg(tmp_path)
    empty = tmp_path / "browsers"
    empty.mkdir()
    results = doctor_cmd.check_environment(
        cfg,
        browsers_dir=empty,
        lock_file=tmp_path / "daily.lock",
        project_root=tmp_path,
    )
    assert {result.name: result.status for result in results}["chromium"] == "FAIL"


def test_doctor_配置缺失返回配置错误(monkeypatch, capsys):
    def fail():
        raise RuntimeError("缺少环境变量 RPA_USERNAME，请检查 .env")

    monkeypatch.setattr(doctor_cmd, "get_settings", fail)
    assert doctor_cmd.run_doctor(SimpleNamespace(json=False)) == EXIT_CONFIG_ERROR
    output = capsys.readouterr().out
    assert "FAIL" in output and "RPA_USERNAME" in output


def test_doctor_存在FAIL返回1(monkeypatch, capsys):
    monkeypatch.setattr(doctor_cmd, "get_settings", lambda: SimpleNamespace())
    monkeypatch.setattr(
        doctor_cmd,
        "check_environment",
        lambda cfg: [doctor_cmd.CheckResult("x", "FAIL", "bad")],
    )
    assert doctor_cmd.run_doctor(SimpleNamespace(json=True)) == EXIT_FAILURE
    data = json.loads(capsys.readouterr().out)
    assert data[0]["status"] == "FAIL"


def _seed_db(path) -> int:
    with Database(path) as db:
        store = RunStateStore(db)
        run_id = store.begin_run()
        demand = Demand(
            "rec_1",
            "GB/T 1-2020",
            "名称",
            datetime.datetime(2026, 12, 21, 9, 0),
        )
        store.ensure_item(run_id, demand, "GB/T1-2020", "fp")
        store.update_item(
            run_id, "rec_1", status="failed", stage="writing", error="回写失败"
        )
        store.finish_run(run_id, "completed", total=1, fail=1)
        return run_id


def test_status_默认摘要(monkeypatch, tmp_path, capsys):
    db_path = tmp_path / "state.db"
    run_id = _seed_db(db_path)
    monkeypatch.setattr(
        status_cmd, "get_settings", lambda: SimpleNamespace(database_path=db_path)
    )
    assert (
        status_cmd.run_status(
            SimpleNamespace(run_id=None, failed=False, limit=10, json=False)
        )
        == EXIT_OK
    )
    output = capsys.readouterr().out
    assert "最近运行" in output
    assert f"#{run_id}" in output
    assert "失败/待人工核验记录: 1" in output
    assert "未送达完成通知:" in output


def test_status_按运行与失败查询和JSON(monkeypatch, tmp_path, capsys):
    db_path = tmp_path / "state.db"
    run_id = _seed_db(db_path)
    monkeypatch.setattr(
        status_cmd, "get_settings", lambda: SimpleNamespace(database_path=db_path)
    )
    assert (
        status_cmd.run_status(
            SimpleNamespace(run_id=run_id, failed=False, limit=10, json=True)
        )
        == EXIT_OK
    )
    data = json.loads(capsys.readouterr().out)
    assert data["run"]["id"] == run_id
    assert data["items"][0]["record_id"] == "rec_1"

    assert (
        status_cmd.run_status(
            SimpleNamespace(run_id=999, failed=False, limit=10, json=False)
        )
        == EXIT_FAILURE
    )
    capsys.readouterr()
    assert (
        status_cmd.run_status(
            SimpleNamespace(run_id=None, failed=True, limit=10, json=False)
        )
        == EXIT_OK
    )
    output = capsys.readouterr().out
    assert "rec_1" in output and "failed" in output


def test_status_数据库不存在(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(
        status_cmd,
        "get_settings",
        lambda: SimpleNamespace(database_path=tmp_path / "none.db"),
    )
    assert (
        status_cmd.run_status(
            SimpleNamespace(run_id=None, failed=False, limit=10, json=False)
        )
        == EXIT_OK
    )
    assert "尚无运行记录" in capsys.readouterr().out


def _seed_old_archive(path, downloads_dir, folder_token: str = "") -> object:
    downloads_dir.mkdir(parents=True, exist_ok=True)
    pdf = downloads_dir / "old.pdf"
    pdf.write_bytes(b"%PDF-1.4 old")
    old_at = (datetime.datetime.now() - datetime.timedelta(days=10)).isoformat(
        timespec="seconds"
    )
    with Database(path) as db:
        state = RunStateStore(db)
        state.save_archive(
            StoredArchive(
                identity="GB/T1-2020|2020",
                std_no_normalized="GB/T1-2020",
                version="2020",
                resolved_std_no="GB/T 1-2020",
                resolved_std_name="名称",
                file_name=pdf.name,
                local_path=str(pdf),
                sha256="",
                file_size=pdf.stat().st_size,
                status="archived",
                wiki_url="https://x/wiki/1",
                wiki_node_token="n1",
                upload_folder_token=folder_token,
                archived_at=old_at,
                updated_at=now_iso(),
            )
        )
    return pdf


def test_cleanup_命令预览不删除且不访问飞书(monkeypatch, tmp_path, capsys):
    cfg = make_cfg(tmp_path)
    pdf = _seed_old_archive(cfg.database_path, cfg.downloads_dir, "folder_1")
    monkeypatch.setattr(cleanup_cmd, "get_settings", lambda: cfg)
    monkeypatch.setattr(
        cleanup_cmd,
        "FeishuClient",
        lambda: (_ for _ in ()).throw(AssertionError("预览不应访问飞书")),
    )
    assert (
        cleanup_cmd.run_cleanup_command(SimpleNamespace(dry_run=True, json=False))
        == EXIT_OK
    )
    assert pdf.exists()
    output = capsys.readouterr().out
    assert "预览" in output and "本地候选=1" in output


def test_cleanup_命令默认只清理本地(monkeypatch, tmp_path, capsys):
    cfg = make_cfg(tmp_path)
    pdf = _seed_old_archive(cfg.database_path, cfg.downloads_dir, "folder_1")
    monkeypatch.setattr(cleanup_cmd, "get_settings", lambda: cfg)
    monkeypatch.setattr(
        cleanup_cmd,
        "FeishuClient",
        lambda: (_ for _ in ()).throw(AssertionError("未开启远端清理不应访问飞书")),
    )
    assert (
        cleanup_cmd.run_cleanup_command(SimpleNamespace(dry_run=False, json=True))
        == EXIT_OK
    )
    assert not pdf.exists()
    data = json.loads(capsys.readouterr().out)
    assert data["local_deleted"] == 1
    assert data["preview"] is False
    assert data["folders_deleted"] == 0


def test_backup_与restore_命令(monkeypatch, tmp_path, capsys):
    db_path = tmp_path / "state.db"
    _seed_db(db_path)
    cfg = make_cfg(tmp_path)
    monkeypatch.setattr(backup_cmd, "get_settings", lambda: cfg)
    monkeypatch.setattr(backup_cmd, "ROOT", tmp_path)
    backup_file = tmp_path / "backup.db"
    assert backup_cmd.run_backup(SimpleNamespace(output=str(backup_file))) == EXIT_OK
    assert backup_file.is_file()
    assert "备份完成" in capsys.readouterr().out

    with Database(db_path) as db:
        db.conn.execute(
            "INSERT INTO runs (started_at, status) VALUES ('2026-12-22T00:00:00', 'failed')"
        )
        db.conn.commit()
    assert (
        backup_cmd.run_restore(SimpleNamespace(source=str(backup_file), confirm=False))
        == EXIT_FAILURE
    )
    assert "确认" in capsys.readouterr().out
    assert (
        backup_cmd.run_restore(SimpleNamespace(source=str(backup_file), confirm=True))
        == EXIT_OK
    )
    output = capsys.readouterr().out
    assert "恢复完成" in output and "before-restore" in output
    with Database(db_path) as db:
        assert db.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1

    # 默认输出路径写到 backups/
    assert backup_cmd.run_backup(SimpleNamespace(output=None)) == EXIT_OK
    capsys.readouterr()
    assert list((tmp_path / "backups").glob("state-*.db"))


def test_backup_数据库不存在返回失败(monkeypatch, tmp_path, capsys):
    cfg = make_cfg(tmp_path)
    monkeypatch.setattr(backup_cmd, "get_settings", lambda: cfg)
    assert (
        backup_cmd.run_backup(SimpleNamespace(output=str(tmp_path / "x.db")))
        == EXIT_FAILURE
    )
    assert "不存在" in capsys.readouterr().out
