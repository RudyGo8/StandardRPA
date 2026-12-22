"""SQLite 备份与恢复命令。"""

from __future__ import annotations

import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from app.core.config import ROOT, get_settings
from app.core.database import backup_database, restore_database
from app.core.exit_codes import EXIT_FAILURE, EXIT_OK


def _write(text: str) -> None:
    sys.stdout.write(text)


def run_backup(args) -> int:
    """使用 SQLite 在线备份 API 备份当前状态数据库并校验完整性。"""
    cfg = get_settings()
    source = cfg.database_path
    if not source.is_file():
        _write(f"数据库文件不存在，无需备份: {source}\n")
        return EXIT_FAILURE
    if getattr(args, "output", None):
        target = Path(args.output)
    else:
        target = ROOT / "backups" / f"state-{datetime.now():%Y%m%d-%H%M%S}.db"
    try:
        backup_database(source, target)
    except (OSError, RuntimeError, sqlite3.Error) as exc:
        _write(f"备份失败: {exc}\n")
        return EXIT_FAILURE
    _write(f"备份完成: {target}\n")
    return EXIT_OK


def run_restore(args) -> int:
    """从备份恢复数据库；必须显式 --confirm，恢复前校验备份并将原库另存。"""
    if not getattr(args, "confirm", False):
        _write("恢复会覆盖当前状态数据库，请加 --confirm 显式确认后重试\n")
        return EXIT_FAILURE
    cfg = get_settings()
    source = Path(args.source)
    try:
        previous = restore_database(source, cfg.database_path)
    except (OSError, RuntimeError, sqlite3.Error) as exc:
        _write(f"恢复失败: {exc}\n")
        return EXIT_FAILURE
    if previous is not None:
        _write(f"恢复完成: {cfg.database_path}（原数据库已另存: {previous}）\n")
    else:
        _write(f"恢复完成: {cfg.database_path}\n")
    return EXIT_OK
