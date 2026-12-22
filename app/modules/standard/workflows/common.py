"""工作流共享能力：阶段常量、文件哈希、分步归档与清理辅助。"""

from __future__ import annotations

import datetime
import hashlib
from dataclasses import replace
from pathlib import Path

from app.core.config import Settings
from app.core.errors import BusinessError, OutcomeUnknownError
from app.core.logger import get_logger
from app.modules.standard.models import ArchiveResult
from app.modules.standard.rules import validate_pdf_for_archive
from app.modules.standard.services.archive import ArchiveService
from app.modules.standard.services.cleanup import CleanupReport, CleanupService
from app.modules.standard.services.state import RunStateStore, StoredArchive, now_iso

log = get_logger(__name__)

STAGE_NEW = "new"
STAGE_ORDERING = "ordering"
STAGE_ORDERED = "ordered"
STAGE_DOWNLOADING = "downloading"
STAGE_DOWNLOADED = "downloaded"
STAGE_ARCHIVING = "archiving"
STAGE_ARCHIVED = "archived"
STAGE_WRITING = "writing"
STAGE_WRITTEN = "written"
STAGE_DELETING = "deleting"
STAGE_DELETED = "deleted"
STAGE_DONE = "done"

ARCHIVE_STATUSES = ("downloaded", "archiving", "moving", "archived")


def sha256_file(path: Path) -> str:
    """计算文件 SHA-256。"""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def file_valid(path: Path, expected_sha: str) -> bool:
    """本地文件存在、非空且哈希匹配（无期望哈希时只校验存在非空）。"""
    if not path.is_file() or path.stat().st_size <= 0:
        return False
    return not expected_sha or sha256_file(path) == expected_sha


def archive_pdf_stepwise(
    archive_service: ArchiveService,
    state: RunStateStore,
    run_id: int,
    record_id: str,
    archive: StoredArchive,
    path: Path | None,
) -> ArchiveResult:
    """分步归档并持久化远端唯一标识；结果不确定时抛 OutcomeUnknownError。"""

    def persist(current: StoredArchive) -> StoredArchive:
        updated = replace(current, updated_at=now_iso())
        state.save_archive(updated)
        return updated

    current = archive
    if current.wiki_url:
        return ArchiveResult(
            current.wiki_url, current.wiki_node_token, current.upload_folder_token
        )

    # 旧版/缺少唯一标识的不确定状态：按文件名核验知识库，无法核验则待人工
    if current.status == "archiving" and not (
        current.upload_folder_token
        or current.uploaded_file_token
        or current.wiki_task_id
    ):
        state.record_event(run_id, record_id, "verify_archive_start")
        existing = archive_service.find_existing(current.file_name)
        if existing is None:
            raise OutcomeUnknownError("归档结果无法确认：缺少远端唯一标识")
        current = persist(
            replace(
                current,
                status="archived",
                wiki_url=existing.wiki_url,
                wiki_node_token=existing.node_token,
                archived_at=now_iso(),
            )
        )
        state.advance_item(
            run_id,
            record_id,
            STAGE_ARCHIVED,
            event_type="archive_verified",
            message=existing.node_token,
            wiki_url=existing.wiki_url,
        )
        return existing

    # 步骤 1：进入归档中状态；先按文件名检查知识库是否已有同名节点，避免重复上传
    if current.status == "downloaded":
        if path is not None:
            validate_pdf_for_archive(path)
        existing = archive_service.find_existing(current.file_name)
        if existing is not None:
            current = persist(
                replace(
                    current,
                    status="archived",
                    wiki_url=existing.wiki_url,
                    wiki_node_token=existing.node_token,
                    archived_at=now_iso(),
                )
            )
            state.advance_item(
                run_id,
                record_id,
                STAGE_ARCHIVED,
                event_type="archive_reused",
                message=existing.node_token,
                wiki_url=existing.wiki_url,
            )
            log.info("知识库已存在同名文件，复用已有归档: %s", current.file_name)
            return existing
        current = persist(replace(current, status="archiving"))
        state.advance_item(run_id, record_id, STAGE_ARCHIVING, event_type="archiving")

    # 步骤 2：确保临时上传文件夹 token 已持久化
    folder_created = False
    if not current.upload_folder_token:
        folder_token = archive_service.create_folder()
        folder_created = True
        current = persist(replace(current, upload_folder_token=folder_token))
        state.advance_item(
            run_id,
            record_id,
            STAGE_ARCHIVING,
            event_type="folder_created",
            message=folder_token,
        )

    # 步骤 3：确保文件已上传
    # 本次新建的空文件夹无需列目录（应用可能无 drive 读权限）；仅重跑历史文件夹时核验。
    if not current.uploaded_file_token:
        existing_file = None
        if not folder_created:
            try:
                existing_file = archive_service.find_uploaded_file(
                    current.upload_folder_token, current.file_name
                )
            except BusinessError as exc:
                # 无法确认历史文件夹里是否已有上次未知结果的上传，禁止盲目重传
                raise OutcomeUnknownError(
                    f"无法核验临时上传文件夹，禁止重传: {exc}"
                ) from exc
        if existing_file:
            current = persist(replace(current, uploaded_file_token=existing_file))
            state.advance_item(
                run_id,
                record_id,
                STAGE_ARCHIVING,
                event_type="upload_verified",
                message=existing_file,
            )
        else:
            if path is None:
                path = Path(current.local_path)
            if not path.is_file():
                raise BusinessError(f"缺少本地 PDF 文件: {current.file_name}")
            validate_pdf_for_archive(path)
            file_token = archive_service.upload(path, current.upload_folder_token)
            current = persist(replace(current, uploaded_file_token=file_token))
            state.advance_item(
                run_id,
                record_id,
                STAGE_ARCHIVING,
                event_type="uploaded",
                message=file_token,
            )

    # 步骤 4：发起移动任务；结果未知时先按文件名核验，禁止盲目重试
    if current.status != "moving":
        current = persist(replace(current, status="moving", wiki_task_id=""))
        state.advance_item(run_id, record_id, STAGE_ARCHIVING, event_type="moving")
        task_id = archive_service.move(current.uploaded_file_token)
        current = persist(replace(current, wiki_task_id=task_id))
        state.advance_item(
            run_id,
            record_id,
            STAGE_ARCHIVING,
            event_type="move_started",
            message=task_id,
        )
    elif not current.wiki_task_id:
        state.record_event(run_id, record_id, "verify_archive_start")
        existing = archive_service.find_existing(current.file_name)
        if existing is None:
            raise OutcomeUnknownError("知识库移动结果无法确认，请人工核验")
        current = persist(
            replace(
                current,
                status="archived",
                wiki_url=existing.wiki_url,
                wiki_node_token=existing.node_token,
                archived_at=now_iso(),
            )
        )
        state.advance_item(
            run_id,
            record_id,
            STAGE_ARCHIVED,
            event_type="archive_verified",
            message=existing.node_token,
            wiki_url=existing.wiki_url,
        )
        return existing

    # 步骤 5：等待迁移任务结果并落盘归档链接
    result = archive_service.wait_move(
        current.wiki_task_id, current.upload_folder_token
    )
    current = persist(
        replace(
            current,
            status="archived",
            wiki_url=result.wiki_url,
            wiki_node_token=result.node_token,
            archived_at=now_iso(),
        )
    )
    state.advance_item(
        run_id,
        record_id,
        STAGE_ARCHIVED,
        event_type="archived",
        message=result.node_token,
        wiki_url=result.wiki_url,
    )
    return result


def run_cleanup_task(
    cfg: Settings,
    state: RunStateStore,
    wiki,
    *,
    retention_days: int | None = None,
) -> CleanupReport:
    """执行安全清理（已归档且超期的本地文件/已确认空的临时文件夹），失败不影响任务。"""
    if not cfg.cleanup_enabled:
        return CleanupReport()
    service = CleanupService(
        state,
        wiki,
        downloads_dir=cfg.downloads_dir,
        retention_days=(
            cfg.cleanup_retention_days if retention_days is None else retention_days
        ),
        remote_temp_folders=cfg.cleanup_remote_temp_folders,
    )
    try:
        report = service.run()
        if (
            report.local_deleted
            or report.folders_deleted
            or report.folders_skipped_nonempty
        ):
            log.info(
                "清理完成: 本地文件 %d 个，飞书临时文件夹 %d 个（非空跳过 %d 个）",
                report.local_deleted,
                report.folders_deleted,
                report.folders_skipped_nonempty,
            )
        return report
    except Exception:
        log.warning("清理任务执行失败", exc_info=True)
        return CleanupReport()


def cleanup_directory_old_files(
    directory: Path,
    retention_days: int,
    *,
    now: datetime.datetime | None = None,
) -> int:
    """删除目录内超过保留天数的直属文件（仅用于本应用专属的月度导出目录）。"""
    if retention_days < 0 or not directory.is_dir():
        return 0
    current = now or datetime.datetime.now()
    cutoff = current.timestamp() - retention_days * 86400
    deleted = 0
    try:
        entries = list(directory.iterdir())
    except OSError:
        log.warning("读取月度导出目录失败: %s", directory, exc_info=True)
        return 0
    for path in entries:
        if not path.is_file():
            continue
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                deleted += 1
        except OSError:
            log.warning("清理旧导出文件失败: %s", path, exc_info=True)
    if deleted:
        log.info("已清理月度导出目录旧文件 %d 个", deleted)
    return deleted
