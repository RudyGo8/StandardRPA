"""清理命令：支持预览；默认仅清理本地已归档文件，远端清理需配置显式开启。"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict

from app.adapters.feishu import FeishuClient
from app.core.config import get_settings
from app.core.database import Database
from app.core.exit_codes import EXIT_OK
from app.modules.standard.services.cleanup import CleanupReport, CleanupService
from app.modules.standard.services.state import RunStateStore


def _write(text: str) -> None:
    sys.stdout.write(text)


def _emit(report: CleanupReport, *, as_json: bool, preview: bool) -> None:
    if as_json:
        _write(
            json.dumps(
                {"preview": preview, **asdict(report)}, ensure_ascii=False, indent=2
            )
            + "\n"
        )
        return
    mode = "预览" if preview else "执行"
    _write(
        f"清理{mode}: 本地候选={report.local_candidates} 已删除={report.local_deleted} "
        f"文件夹候选={report.folder_candidates} 已删除={report.folders_deleted} "
        f"非空跳过={report.folders_skipped_nonempty}\n"
    )


def run_cleanup_command(args) -> int:
    """执行或预览清理（--dry-run 只统计不删除）。"""
    cfg = get_settings()
    preview = bool(getattr(args, "dry_run", False))
    as_json = bool(getattr(args, "json", False))
    with Database(cfg.database_path) as db:
        state = RunStateStore(db)
        if preview:
            service = CleanupService(
                state,
                None,
                downloads_dir=cfg.downloads_dir,
                retention_days=cfg.cleanup_retention_days,
                remote_temp_folders=cfg.cleanup_remote_temp_folders,
            )
            report = service.run(preview=True)
        elif cfg.cleanup_remote_temp_folders:
            with FeishuClient() as feishu:
                service = CleanupService(
                    state,
                    feishu.wiki,
                    downloads_dir=cfg.downloads_dir,
                    retention_days=cfg.cleanup_retention_days,
                    remote_temp_folders=True,
                )
                report = service.run()
        else:
            service = CleanupService(
                state,
                None,
                downloads_dir=cfg.downloads_dir,
                retention_days=cfg.cleanup_retention_days,
                remote_temp_folders=False,
            )
            report = service.run()
    _emit(report, as_json=as_json, preview=preview)
    return EXIT_OK
