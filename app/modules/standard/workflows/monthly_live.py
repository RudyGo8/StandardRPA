"""月度标准查新：导出托管清单 → 作废标准代替检索 → 下单下载归档 → 回写/删除/通知。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError

from app.adapters.browser import BrowserSession
from app.adapters.browser.artifacts import ArtifactService
from app.adapters.browser.healing import LocatorHistory, LocatorResolver
from app.adapters.feishu import FeishuClient
from app.core.cancel import TaskCancelled, check_cancelled
from app.core.config import Settings, get_settings
from app.core.context import ItemResult, ItemStatus, TaskContext, TaskResult
from app.core.database import Database
from app.core.errors import (
    BusinessError,
    LoginError,
    NoDownloadableFileError,
    OutcomeUnknownError,
    RecordNotFoundError,
)
from app.core.exit_codes import EXIT_FAILURE, EXIT_INTERRUPTED, EXIT_LOGIN_ERROR
from app.core.logger import get_logger, log_context, log_event
from app.modules.standard.models import (
    HostedStandardRow,
    SearchOutcome,
    SendOutcome,
    ServiceOutcome,
    StandardInfo,
)
from app.modules.standard.pages.cart import CartPage
from app.modules.standard.pages.detail import DetailPage
from app.modules.standard.pages.hosted import HostedPage
from app.modules.standard.pages.search import SearchPage
from app.modules.standard.rules import (
    build_file_identity,
    canonical_std_no,
    monthly_fingerprint,
    standard_version,
)
from app.modules.standard.services.archive import ArchiveService
from app.modules.standard.services.cleanup import CleanupReport
from app.modules.standard.services.download import DownloadService
from app.modules.standard.services.hosted_excel import load_abolished_rows
from app.modules.standard.services.login import LoginService
from app.modules.standard.services.notify import (
    MonthlyCompletedItem,
    NotificationService,
)
from app.modules.standard.services.ordering import OrderService
from app.modules.standard.services.search import SearchService
from app.modules.standard.services.state import (
    RunStateStore,
    StoredArchive,
    StoredItem,
    now_iso,
)
from app.modules.standard.services.writeback import WritebackService
from app.modules.standard.workflows.common import (
    ARCHIVE_STATUSES,
    STAGE_ARCHIVED,
    STAGE_DELETED,
    STAGE_DELETING,
    STAGE_DONE,
    STAGE_DOWNLOADED,
    STAGE_DOWNLOADING,
    STAGE_NEW,
    STAGE_ORDERED,
    STAGE_ORDERING,
    STAGE_WRITING,
    STAGE_WRITTEN,
    archive_pdf_stepwise,
    cleanup_directory_old_files,
    file_valid,
    run_cleanup_task,
    sha256_file,
)

__all__ = [
    "MonthlyWorkflow",
    "load_abolished_rows",
    "retry_pending_notifications",
    "run_monthly",
]

log = get_logger(__name__)

VERIFY_ORDER_TIMEOUT_S = 5


@dataclass(frozen=True)
class _PendingMonthlySuccess:
    """本次月度运行中待合并发送的成功通知。"""

    record_id: str
    fingerprint: str
    card_item: MonthlyCompletedItem
    result: ItemResult
    fallback_timestamp: str = ""


class MonthlyWorkflow:
    """逐条处理托管清单中的作废标准；单条失败隔离，支持持久化断点与幂等续跑。"""

    def __init__(
        self,
        context: TaskContext,
        notifier: NotificationService,
        search: SearchService,
        ordering: OrderService,
        downloads: DownloadService,
        archive: ArchiveService,
        writeback: WritebackService,
        hosted: HostedPage,
        state: RunStateStore | None = None,
        run_id: int | None = None,
        recovery: LoginService | None = None,
        artifacts=None,
    ) -> None:
        self._context = context
        self._notifier = notifier
        self._search = search
        self._ordering = ordering
        self._downloads = downloads
        self._archive = archive
        self._writeback = writeback
        self._hosted = hosted
        self._state = state
        self._run_id = run_id
        self._recovery = recovery
        self._artifacts = artifacts
        self._batch_success = False
        self._pending_successes: list[_PendingMonthlySuccess] = []

    def run(self, rows: list[HostedStandardRow]) -> TaskResult:
        """按导出顺序处理全部「作废」记录，结束后按类型合并发送本轮通知卡片。"""
        result = TaskResult()
        seen: set[str] = set()
        self._batch_success = True
        self._pending_successes = []
        self._notifier.begin_alert_batch()
        try:
            for row in rows:
                check_cancelled(self._context.task_name)
                source = row.source_std_no.strip()
                replacement = row.replacement_std_no.strip()
                key = canonical_std_no(source)
                if key and key in seen:
                    log.warning(
                        "托管清单第 %d 行源标准编号重复，跳过: %s",
                        row.row_number,
                        source,
                    )
                    result.add(
                        ItemResult(
                            record_id=source,
                            std_no=replacement,
                            status=ItemStatus.SKIPPED,
                            error="重复源标准编号",
                        )
                    )
                    continue
                if key:
                    seen.add(key)
                result.add(self.process(row))
        finally:
            try:
                self._notifier.flush_alert_batch()
            except Exception:
                log.exception("月度告警通知合并发送失败")
            try:
                self._flush_success_batch()
            except Exception:
                log.exception("批量月度成功通知发送失败，保留待补发状态")
            finally:
                self._batch_success = False
                self._pending_successes = []
        return result

    def process(self, row: HostedStandardRow) -> ItemResult:
        """处理单条作废记录：无代替标准号时告警跳过，其余按只读/正式链路隔离执行。"""
        source = row.source_std_no.strip()
        replacement = row.replacement_std_no.strip()
        if not source:
            outcome = self._notifier.monthly_failed(
                source or "<空>", replacement, BusinessError("源标准编号为空")
            )
            return ItemResult(
                record_id="",
                std_no=replacement,
                status=ItemStatus.FAILED,
                notified=outcome is SendOutcome.SENT,
                error="源标准编号为空",
            )
        if not replacement:
            outcome = self._notifier.monthly_empty_replacement(source)
            if not self._context.dry_run and self._state is not None and self._run_id:
                fingerprint = monthly_fingerprint(
                    source, row.source_std_name, replacement
                )
                self._state.ensure_record(
                    self._run_id,
                    source,
                    replacement,
                    "",
                    row.source_std_name,
                    fingerprint,
                )
                self._state.advance_item(
                    self._run_id,
                    source,
                    STAGE_DONE,
                    event_type="empty_replacement",
                    status="failed",
                    error="代替标准号为空",
                )
            return ItemResult(
                record_id=source,
                std_no=replacement,
                status=ItemStatus.FAILED,
                notified=outcome is SendOutcome.SENT,
                error="代替标准号为空",
            )
        if not self._context.dry_run and (self._state is None or self._run_id is None):
            raise RuntimeError("非 dry-run 模式需要 RunStateStore 与 run_id")
        log_event(
            log,
            "item_started",
            message=f"处理作废标准 {source}（代替标准号 {replacement}）",
            record_id=source,
            standard_no=replacement,
        )
        with log_context(record_id=source, standard_no=replacement):
            while True:
                try:
                    if self._context.dry_run:
                        return self._process_dry_run(row, source, replacement)
                    return self._process_live(row, source, replacement)
                except LoginError:
                    raise
                except OutcomeUnknownError as exc:
                    return self._needs_review(row, source, replacement, str(exc))
                except (BusinessError, PlaywrightError) as exc:
                    if (
                        self._recovery is not None
                        and self._recovery.recover_if_expired()
                    ):
                        log.warning("%s 处理中登录态失效，已重新登录并重试本条", source)
                        if self._state is not None and self._run_id is not None:
                            self._state.record_event(
                                self._run_id, source, "session_recovered"
                            )
                        continue
                    return self._fail_item(row, source, replacement, exc)
                except Exception as exc:  # 单条失败不能中断整批
                    return self._fail_unexpected(row, source, replacement, exc)

    # ---- dry-run：只读检索，不触碰下单/下载/归档/回写/删除/通知 ----

    def _process_dry_run(
        self, row: HostedStandardRow, source: str, replacement: str
    ) -> ItemResult:
        self._search.prepare()
        check = self._search.check(replacement)
        log.info(
            "%s 代替标准 %s 检索到服务按钮 %d 个",
            source,
            replacement,
            check.count,
        )
        if check.outcome is SearchOutcome.NONE:
            outcome = self._notifier.monthly_not_found(source, replacement)
            return ItemResult(
                record_id=source,
                std_no=replacement,
                status=ItemStatus.FAILED,
                notified=outcome is SendOutcome.SENT,
                error="标准检索不到",
            )
        if check.outcome is SearchOutcome.MULTIPLE:
            outcome = self._notifier.monthly_multiple(replacement, source_std_no=source)
            return ItemResult(
                record_id=source,
                std_no=replacement,
                status=ItemStatus.FAILED,
                notified=outcome is SendOutcome.SENT,
                error="检索到多个服务",
            )
        log.info("[dry-run] %s 代替标准检索正常，跳过下单/下载/归档/回写/删除", source)
        return ItemResult(
            record_id=source,
            std_no=replacement,
            status=ItemStatus.SKIPPED,
        )

    # ---- 正式运行：持久化 + 幂等 + 断点续跑 ----

    def _process_live(
        self, row: HostedStandardRow, source: str, replacement: str
    ) -> ItemResult:
        state = self._state
        run_id = self._run_id
        assert state is not None and run_id is not None
        normalized = canonical_std_no(replacement)
        identity = build_file_identity(replacement)
        fingerprint = monthly_fingerprint(source, row.source_std_name, replacement)
        item = state.ensure_record(
            run_id, source, replacement, normalized, row.source_std_name, fingerprint
        )

        completed = state.get_completed_item(source, fingerprint, task_name="monthly")
        if completed is not None:
            return self._resume_completed(
                row, source, replacement, completed, fingerprint
            )

        stage = item.stage
        archive = state.get_archive(identity)
        info: StandardInfo | None = None
        wiki_url = ""
        if (
            archive is not None
            and archive.status in ARCHIVE_STATUSES
            and archive.resolved_std_no
            and archive.resolved_std_name
        ):
            info = StandardInfo(
                std_no=archive.resolved_std_no,
                std_name=archive.resolved_std_name,
            )
            wiki_url = archive.wiki_url
            log.info(
                "%s 代替标准 %s 复用已有文件状态: identity=%s status=%s",
                source,
                replacement,
                identity,
                archive.status,
            )

        on_records_page = False

        # ---- 检索 / 下单 ----
        if info is None:
            ordered = False
            if stage == STAGE_ORDERING:
                log.info("%s 上次下单结果不确定，先核验远端索取记录", source)
                state.record_event(run_id, source, "verify_order_start")
                self._ordering.goto_request_records()
                on_records_page = True
                found = self._downloads.find_record(
                    replacement, timeout_s=VERIFY_ORDER_TIMEOUT_S
                )
                if found is None:
                    return self._needs_review(
                        row,
                        source,
                        replacement,
                        "下单结果无法确认，未找到对应索取记录",
                    )
                log.info("%s 远端已有索取记录，跳过重复下单", source)
                info = found
                ordered = True
                stage = STAGE_ORDERED
                state.advance_item(
                    run_id,
                    source,
                    STAGE_ORDERED,
                    event_type="order_verified",
                    info_std_no=found.std_no,
                    info_std_name=found.std_name,
                )

            if (
                not ordered
                and stage in (STAGE_ORDERED, STAGE_DOWNLOADING)
                and archive is None
            ):
                self._ordering.goto_request_records()
                on_records_page = True
                ordered = True

            if not ordered:
                self._search.prepare()
                check = self._search.check(replacement)
                log.info(
                    "%s 代替标准 %s 检索到服务按钮 %d 个",
                    source,
                    replacement,
                    check.count,
                )
                if check.outcome is SearchOutcome.NONE:
                    outcome = self._notifier.monthly_not_found(source, replacement)
                    state.advance_item(
                        run_id,
                        source,
                        STAGE_DONE,
                        event_type="search_none",
                        status="failed",
                        error="标准检索不到",
                    )
                    return ItemResult(
                        record_id=source,
                        std_no=replacement,
                        status=ItemStatus.FAILED,
                        notified=outcome is SendOutcome.SENT,
                        error="标准检索不到",
                    )
                if check.outcome is SearchOutcome.MULTIPLE:
                    outcome = self._notifier.monthly_multiple(
                        replacement, source_std_no=source
                    )
                    state.advance_item(
                        run_id,
                        source,
                        STAGE_DONE,
                        event_type="search_multiple",
                        status="failed",
                        error="检索到多个服务",
                    )
                    return ItemResult(
                        record_id=source,
                        std_no=replacement,
                        status=ItemStatus.FAILED,
                        notified=outcome is SendOutcome.SENT,
                        error="检索到多个服务",
                    )

                self._search.click_service(check.selected_index)
                outcome = self._ordering.wait_service_outcome()
                if outcome is ServiceOutcome.ADDED:
                    state.advance_item(
                        run_id, source, STAGE_ORDERING, event_type="ordering"
                    )
                    self._ordering.order(replacement, index=check.selected_index)
                    state.advance_item(
                        run_id,
                        source,
                        STAGE_ORDERED,
                        event_type="order_added",
                    )
                elif outcome is ServiceOutcome.REQUESTED:
                    log.info("%s 已在索取列表，直接去索取记录", source)
                    state.advance_item(
                        run_id,
                        source,
                        STAGE_ORDERED,
                        event_type="already_requested",
                    )
                else:
                    alert = self._notifier.monthly_unexpected_service(
                        replacement, source_std_no=source
                    )
                    state.advance_item(
                        run_id,
                        source,
                        STAGE_DONE,
                        event_type="unexpected_service",
                        status="failed",
                        error="点击服务后未出现预期提示",
                    )
                    return ItemResult(
                        record_id=source,
                        std_no=replacement,
                        status=ItemStatus.FAILED,
                        notified=alert is SendOutcome.SENT,
                        error="点击服务后未出现预期提示",
                    )
                self._ordering.goto_request_records()
                on_records_page = True

        # ---- 下载 ----
        archive_has_remote_file = archive is not None and bool(
            archive.uploaded_file_token
            or archive.wiki_task_id
            or archive.status in ("moving", "archived")
        )
        path: Path | None = None
        if not wiki_url and not archive_has_remote_file:
            if (
                archive is not None
                and archive.local_path
                and archive.resolved_std_no
                and archive.resolved_std_name
                and file_valid(Path(archive.local_path), archive.sha256)
            ):
                path = Path(archive.local_path)
                if info is None:
                    info = StandardInfo(
                        std_no=archive.resolved_std_no,
                        std_name=archive.resolved_std_name,
                    )
            if path is None:
                if not on_records_page:
                    self._ordering.goto_request_records()
                    on_records_page = True
                state.advance_item(
                    run_id, source, STAGE_DOWNLOADING, event_type="downloading"
                )
                try:
                    download = self._downloads.fetch(replacement)
                except RecordNotFoundError as exc:
                    reason = (
                        "标准无可下载文件"
                        if isinstance(exc, NoDownloadableFileError)
                        else "未检索到代替标准"
                    )
                    outcome = self._notifier.monthly_not_found(
                        source, replacement, reason=reason
                    )
                    state.advance_item(
                        run_id,
                        source,
                        STAGE_DONE,
                        event_type="request_not_found",
                        status="failed",
                        error="标准检索不到",
                    )
                    return ItemResult(
                        record_id=source,
                        std_no=replacement,
                        status=ItemStatus.FAILED,
                        notified=outcome is SendOutcome.SENT,
                        error="标准检索不到",
                    )
                info = download.info
                path = download.path
                archive = StoredArchive(
                    identity=identity,
                    std_no_normalized=normalized,
                    version=standard_version(replacement) or "unversioned",
                    resolved_std_no=info.std_no,
                    resolved_std_name=info.std_name,
                    file_name=path.name,
                    local_path=str(path),
                    sha256=sha256_file(path),
                    file_size=path.stat().st_size,
                    status="downloaded",
                    wiki_url="",
                    wiki_node_token="",
                    upload_folder_token="",
                    archived_at="",
                    updated_at=now_iso(),
                )
                state.save_archive(archive)
                state.advance_item(
                    run_id,
                    source,
                    STAGE_DOWNLOADED,
                    event_type="downloaded",
                    message=path.name,
                    info_std_no=info.std_no,
                    info_std_name=info.std_name,
                )
            elif stage in (STAGE_ORDERED, STAGE_DOWNLOADING, STAGE_NEW):
                state.update_item(run_id, source, stage=STAGE_DOWNLOADED)

        assert info is not None

        # ---- 归档 ----
        if wiki_url:
            if stage != STAGE_ARCHIVED:
                state.advance_item(run_id, source, STAGE_ARCHIVED, wiki_url=wiki_url)
        else:
            if archive is None:
                raise BusinessError(f"缺少标准「{replacement}」的文件归档记录")
            result = archive_pdf_stepwise(
                self._archive, state, run_id, source, archive, path
            )
            wiki_url = result.wiki_url

        # ---- 月度回写检索表 ----
        state.advance_item(
            run_id,
            source,
            STAGE_WRITING,
            event_type="writing",
            wiki_url=wiki_url,
            info_std_no=info.std_no,
            info_std_name=info.std_name,
        )
        self._writeback.record_monthly_result(
            source_std_no=source,
            source_std_name=row.source_std_name,
            replacement_std_no=replacement,
            wiki_url=wiki_url,
        )
        state.advance_item(
            run_id, source, STAGE_WRITTEN, event_type="written", error=""
        )

        # ---- 删除源标准托管记录 ----
        state.advance_item(run_id, source, STAGE_DELETING, event_type="deleting_hosted")
        self._hosted.delete_managed(source)
        state.advance_item(
            run_id,
            source,
            STAGE_DELETED,
            event_type="hosted_deleted",
            business_done=True,
            error="",
        )

        # ---- 完成通知（与业务完成状态独立；一次运行的成功卡片在结束时合并发送） ----
        if self._batch_success:
            state.advance_item(
                run_id,
                source,
                STAGE_DONE,
                status="success",
                notified=0,
                notify_state="",
                error="",
            )
            item_result = ItemResult(
                record_id=source,
                std_no=replacement,
                status=ItemStatus.SUCCESS,
                business_done=True,
                notified=False,
            )
            latest = state.get_item(run_id, source)
            self._pending_successes.append(
                _PendingMonthlySuccess(
                    record_id=source,
                    fingerprint=fingerprint,
                    card_item=MonthlyCompletedItem(
                        source_std_no=source,
                        replacement_std_no=replacement,
                        wiki_url=wiki_url,
                    ),
                    result=item_result,
                    fallback_timestamp=latest.updated_at if latest else "",
                )
            )
            return item_result
        notified, notify_state = self._send_completed(
            run_id,
            source,
            source,
            replacement,
            fingerprint,
            wiki_url=wiki_url,
        )
        state.advance_item(
            run_id,
            source,
            STAGE_DONE,
            status="success",
            notified=notified,
            notify_state=notify_state,
            error="",
        )
        return ItemResult(
            record_id=source,
            std_no=replacement,
            status=ItemStatus.SUCCESS,
            business_done=True,
            notified=notified,
        )

    # ---- 失败、待核验与通知辅助 ----

    def _ensure_item_row(
        self, row: HostedStandardRow, source: str, replacement: str
    ) -> None:
        if self._state is None or self._run_id is None:
            return
        if self._state.get_item(self._run_id, source) is None:
            fingerprint = monthly_fingerprint(source, row.source_std_name, replacement)
            self._state.ensure_record(
                self._run_id,
                source,
                replacement,
                canonical_std_no(replacement),
                row.source_std_name,
                fingerprint,
            )

    def _mark_failed(
        self, row: HostedStandardRow, source: str, replacement: str, error: str
    ) -> None:
        if self._state is None or self._run_id is None:
            return
        self._ensure_item_row(row, source, replacement)
        self._state.update_item(self._run_id, source, status="failed", error=error)
        self._state.record_event(self._run_id, source, "failed", error)

    def _capture_artifacts(
        self,
        row: HostedStandardRow,
        source: str,
        replacement: str,
        exc: Exception,
    ) -> None:
        if self._artifacts is None or self._context.dry_run:
            return
        stage = ""
        if self._state is not None and self._run_id is not None:
            item = self._state.get_item(self._run_id, source)
            if item is not None:
                stage = item.stage
        self._artifacts.capture(
            record_id=source,
            std_no=replacement,
            error_type=type(exc).__name__,
            stage=stage,
        )

    def _needs_review(
        self,
        row: HostedStandardRow,
        source: str,
        replacement: str,
        reason: str,
    ) -> ItemResult:
        """远端副作用结果无法确认：进入待人工核验，不自动重复执行。"""
        log_event(
            log,
            "needs_review",
            level=30,
            message=f"{source} 进入待人工核验: {reason}",
            status=ItemStatus.NEEDS_REVIEW.value,
        )
        if self._state is not None and self._run_id is not None:
            self._ensure_item_row(row, source, replacement)
        stage, wiki_url = self._item_context(source)
        outcome = self._notifier.monthly_needs_review(
            source, replacement, reason, stage=stage, wiki_url=wiki_url
        )
        notified = outcome is SendOutcome.SENT
        if self._state is not None and self._run_id is not None:
            self._state.update_item(
                self._run_id, source, status="needs_review", error=reason
            )
            self._state.record_event(self._run_id, source, "needs_review", reason)
        return ItemResult(
            record_id=source,
            std_no=replacement,
            status=ItemStatus.NEEDS_REVIEW,
            notified=notified,
            error=reason,
        )

    def _item_context(self, record_id: str) -> tuple[str, str]:
        """读取当前条目的阶段与知识库链接，用于失败/核验卡片展示实际进度。"""
        if self._state is None or self._run_id is None:
            return "", ""
        item = self._state.get_item(self._run_id, record_id)
        if item is None:
            return "", ""
        return item.stage, item.wiki_url

    def _fail_item(
        self,
        row: HostedStandardRow,
        source: str,
        replacement: str,
        exc: Exception,
    ) -> ItemResult:
        log.exception("%s 处理失败", source)
        self._capture_artifacts(row, source, replacement, exc)
        stage, wiki_url = self._item_context(source)
        outcome = self._notifier.monthly_failed(
            source, replacement, exc, stage=stage, wiki_url=wiki_url
        )
        notified = outcome is SendOutcome.SENT
        self._mark_failed(row, source, replacement, str(exc))
        return ItemResult(
            record_id=source,
            std_no=replacement,
            status=ItemStatus.FAILED,
            notified=notified,
            error=str(exc),
        )

    def _fail_unexpected(
        self,
        row: HostedStandardRow,
        source: str,
        replacement: str,
        exc: Exception,
    ) -> ItemResult:
        log.exception("%s 出现未预期异常", source)
        self._capture_artifacts(row, source, replacement, exc)
        stage, wiki_url = self._item_context(source)
        outcome = self._notifier.monthly_failed_unexpected(
            source, replacement, exc, stage=stage, wiki_url=wiki_url
        )
        notified = outcome is SendOutcome.SENT
        self._mark_failed(row, source, replacement, type(exc).__name__)
        return ItemResult(
            record_id=source,
            std_no=replacement,
            status=ItemStatus.FAILED,
            notified=notified,
            error=type(exc).__name__,
        )

    def _send_completed(
        self,
        run_id: int,
        record_id: str,
        source: str,
        replacement: str,
        fingerprint: str,
        *,
        wiki_url: str = "",
        fallback_timestamp: str = "",
    ) -> tuple[bool, str]:
        """发送月度完成通知并返回 (是否已送达, notify_state)。"""
        state = self._state
        assert state is not None
        if state.is_notified(record_id, fingerprint):
            return True, "sent"
        if not getattr(self._notifier, "enabled", True):
            state.mark_notification_disabled(record_id, fingerprint)
            state.record_event(run_id, record_id, "notification_disabled")
            return True, "disabled"
        timestamp = state.business_time(record_id) or fallback_timestamp
        outcome = self._notifier.monthly_completed(
            source,
            replacement,
            wiki_url=wiki_url,
            timestamp=timestamp,
        )
        if outcome is SendOutcome.SENT:
            state.mark_notified(record_id, fingerprint)
            state.record_event(run_id, record_id, "notification_sent")
            return True, "sent"
        if outcome is SendOutcome.UNKNOWN:
            state.record_event(run_id, record_id, "notification_unknown")
            return False, "unknown"
        state.record_event(run_id, record_id, "notification_failed")
        return False, "failed"

    def _flush_success_batch(self) -> None:
        """把本轮月度成功结果合并为一张卡片发送并更新各条通知状态。"""
        pending = list(self._pending_successes)
        self._pending_successes.clear()
        if not pending:
            return
        state = self._state
        run_id = self._run_id
        assert state is not None and run_id is not None
        if not getattr(self._notifier, "enabled", True):
            for entry in pending:
                state.mark_notification_disabled(entry.record_id, entry.fingerprint)
                state.record_event(run_id, entry.record_id, "notification_disabled")
            return
        if len(pending) == 1:
            only = pending[0]
            timestamp = state.business_time(only.record_id) or only.fallback_timestamp
            outcome = self._notifier.monthly_completed(
                only.card_item.source_std_no,
                only.card_item.replacement_std_no,
                wiki_url=only.card_item.wiki_url,
                timestamp=timestamp,
            )
        else:
            times = [
                state.business_time(entry.record_id) or entry.fallback_timestamp
                for entry in pending
            ]
            valid_times = [value for value in times if value]
            timestamp = max(valid_times) if valid_times else ""
            outcome = self._notifier.monthly_completed_batch(
                [entry.card_item for entry in pending],
                timestamp=timestamp,
            )
        for entry in pending:
            if outcome is SendOutcome.SENT:
                state.mark_notified(entry.record_id, entry.fingerprint)
                state.record_event(run_id, entry.record_id, "notification_sent")
                entry.result.notified = True
            elif outcome is SendOutcome.UNKNOWN:
                state.update_item(
                    run_id,
                    entry.record_id,
                    notified=0,
                    notify_state="unknown",
                )
                state.record_event(run_id, entry.record_id, "notification_unknown")
            elif outcome is SendOutcome.FAILED:
                state.update_item(
                    run_id,
                    entry.record_id,
                    notified=0,
                    notify_state="failed",
                )
                state.record_event(run_id, entry.record_id, "notification_failed")

    def _resume_completed(
        self,
        row: HostedStandardRow,
        source: str,
        replacement: str,
        completed: StoredItem,
        fingerprint: str,
    ) -> ItemResult:
        """同一源标准+代替关系此前已完成：跳过业务与重复通知，必要时补发。"""
        state = self._state
        run_id = self._run_id
        assert state is not None and run_id is not None
        if self._batch_success and completed.run_id == run_id:
            state.update_item(
                run_id,
                source,
                status="success",
                stage=STAGE_DONE,
                business_done=True,
                notified=int(completed.notified),
                notify_state=completed.notify_state,
                error="",
                info_std_no=completed.info_std_no,
                info_std_name=completed.info_std_name,
                wiki_url=completed.wiki_url,
            )
            return ItemResult(
                record_id=source,
                std_no=replacement,
                status=ItemStatus.SUCCESS,
                business_done=True,
                notified=completed.notified,
            )
        notified = completed.notified
        notify_state = "sent" if notified else ""
        if self._batch_success and not notified and completed.notify_state != "unknown":
            state.update_item(
                run_id,
                source,
                status="success",
                stage=STAGE_DONE,
                business_done=True,
                notified=0,
                notify_state="",
                error="",
                info_std_no=completed.info_std_no,
                info_std_name=completed.info_std_name,
                wiki_url=completed.wiki_url,
            )
            item_result = ItemResult(
                record_id=source,
                std_no=replacement,
                status=ItemStatus.SUCCESS,
                business_done=True,
                notified=False,
            )
            self._pending_successes.append(
                _PendingMonthlySuccess(
                    record_id=source,
                    fingerprint=fingerprint,
                    card_item=MonthlyCompletedItem(
                        source_std_no=source,
                        replacement_std_no=replacement,
                        wiki_url=completed.wiki_url,
                    ),
                    result=item_result,
                    fallback_timestamp=completed.updated_at,
                )
            )
            state.record_event(run_id, source, "skipped_completed_monthly")
            log.info(
                "月度记录 %s -> %s 已完成，加入本轮成功通知合并发送",
                source,
                replacement,
            )
            return item_result
        if not notified and completed.notify_state != "unknown":
            notified, notify_state = self._send_completed(
                run_id,
                source,
                source,
                replacement,
                fingerprint,
                wiki_url=completed.wiki_url,
                fallback_timestamp=completed.updated_at,
            )
        elif completed.notify_state == "unknown":
            notify_state = "unknown"
        state.update_item(
            run_id,
            source,
            status="success",
            stage=STAGE_DONE,
            business_done=True,
            notified=int(notified),
            notify_state=notify_state,
            error="",
            info_std_no=completed.info_std_no,
            info_std_name=completed.info_std_name,
            wiki_url=completed.wiki_url,
        )
        state.record_event(run_id, source, "skipped_completed_monthly")
        log.info("月度记录 %s -> %s 已完成，跳过重复执行", source, replacement)
        return ItemResult(
            record_id=source,
            std_no=replacement,
            status=ItemStatus.SUCCESS,
            business_done=True,
            notified=notified,
        )


def retry_pending_notifications(
    state: RunStateStore, run_id: int, notifier: NotificationService
) -> int:
    """补发历史月度未送达完成通知；多条待补发合并为一张成功卡片。"""
    if not getattr(notifier, "enabled", True):
        return 0
    items = state.pending_notifications("monthly")
    if not items:
        return 0
    if len(items) == 1:
        item = items[0]
        timestamp = state.business_time(item.record_id) or item.updated_at
        outcome = notifier.monthly_completed(
            item.record_id,
            item.std_no,
            wiki_url=item.wiki_url,
            timestamp=timestamp,
        )
        if outcome is SendOutcome.SENT:
            state.mark_notified(item.record_id, item.fingerprint)
            state.record_event(run_id, item.record_id, "notification_resent")
            return 1
        if outcome is SendOutcome.UNKNOWN:
            state.update_item(item.run_id, item.record_id, notify_state="unknown")
            state.record_event(run_id, item.record_id, "notification_unknown")
        else:
            state.record_event(run_id, item.record_id, "notification_retry_failed")
        return 0
    times = [state.business_time(item.record_id) or item.updated_at for item in items]
    valid_times = [value for value in times if value]
    timestamp = max(valid_times) if valid_times else ""
    outcome = notifier.monthly_completed_batch(
        [
            MonthlyCompletedItem(
                source_std_no=item.record_id,
                replacement_std_no=item.std_no,
                wiki_url=item.wiki_url,
            )
            for item in items
        ],
        timestamp=timestamp,
    )
    if outcome is SendOutcome.SENT:
        for item in items:
            state.mark_notified(item.record_id, item.fingerprint)
            state.record_event(run_id, item.record_id, "notification_resent")
        return len(items)
    if outcome is SendOutcome.UNKNOWN:
        for item in items:
            state.update_item(item.run_id, item.record_id, notify_state="unknown")
            state.record_event(run_id, item.record_id, "notification_unknown")
    else:
        for item in items:
            state.record_event(run_id, item.record_id, "notification_retry_failed")
    return 0


def _finish_run_failed(state: RunStateStore | None, run_id: int | None) -> None:
    if state is None or run_id is None:
        return
    state.finish_run(run_id, "failed")
    state.record_event(run_id, None, "run_failed")


def run_monthly(
    dry_run: bool = False,
    headless: bool | None = None,
    limit: int | None = None,
    *,
    notify: bool = True,
    trigger_source: str = "manual",
    schedule_id: str = "",
    params_snapshot: str = "",
) -> int:
    """月度查新入口：导出托管清单、处理作废标准、持久化、清理与退出码。"""
    if limit is not None and limit <= 0:
        raise BusinessError("--limit 必须大于 0")
    context = TaskContext(dry_run=dry_run, headless=headless, task_name="monthly")
    cfg: Settings = get_settings()
    log.info(
        "月度查新开始 dry_run=%s headless=%s limit=%s notify=%s",
        dry_run,
        context.headless,
        limit,
        notify,
    )
    db: Database | None = None
    result = TaskResult()
    cleanup = CleanupReport()
    with FeishuClient() as feishu:
        notifier = NotificationService(
            feishu.message,
            dry_run=dry_run,
            enabled=notify,
            demand_table_url=getattr(cfg, "table_demand_url", ""),
            library_table_url=getattr(cfg, "table_library_url", ""),
        )
        state: RunStateStore | None = None
        run_id: int | None = None
        try:
            if not dry_run:
                db = Database(cfg.database_path)
                state = RunStateStore(db)
                run_id = state.begin_run(
                    task_name="monthly",
                    headless=bool(context.headless),
                    trigger_source=trigger_source,
                    schedule_id=schedule_id,
                    params_snapshot=params_snapshot,
                    pid=os.getpid(),
                )
                state.record_event(run_id, None, "run_started")
                retried = retry_pending_notifications(state, run_id, notifier)
                if retried:
                    log.info("补发历史月度完成通知 %d 条", retried)
                cleanup = run_cleanup_task(
                    cfg,
                    state,
                    feishu.wiki,
                    retention_days=cfg.monthly_cleanup_retention_days,
                )
                cleanup_directory_old_files(
                    cfg.monthly_exports_dir,
                    cfg.monthly_cleanup_retention_days,
                )
            with BrowserSession(context.headless) as session:
                login_service = LoginService(session)
                login_service.ensure_logged_in()
                locator_resolver = LocatorResolver.from_settings(
                    cfg,
                    history=LocatorHistory(db)
                    if (db is not None and not dry_run)
                    else None,
                )
                artifacts = None
                if not dry_run:
                    artifacts = ArtifactService(
                        session.page,
                        enabled=cfg.artifacts_enabled,
                        directory=cfg.artifacts_dir,
                        retention_days=cfg.artifacts_retention_days,
                        save_html=cfg.artifacts_save_html,
                        login_url=cfg.login_url,
                    )
                hosted = HostedPage(session.page)
                hosted.open_managed()
                batch_no = datetime.now().strftime("%Y%m%d_%H_%M_%S")
                excel_path = hosted.download_export(
                    cfg.monthly_exports_dir,
                    f"托管信息{batch_no}",
                    timeout_ms=cfg.monthly_excel_download_timeout_s * 1000,
                )
                rows = load_abolished_rows(excel_path)
                log.info(
                    "托管清单导出成功: %s，作废待处理 %d 条",
                    excel_path.name,
                    len(rows),
                )
                if limit is not None:
                    if len(rows) > limit:
                        log.info(
                            "按 --limit 限制只处理前 %d/%d 条作废记录",
                            limit,
                            len(rows),
                        )
                        rows = rows[:limit]
                workflow = MonthlyWorkflow(
                    context=context,
                    notifier=notifier,
                    search=SearchService(
                        SearchPage(session.page, locator=locator_resolver)
                    ),
                    ordering=OrderService(CartPage(session.page)),
                    downloads=DownloadService(
                        DetailPage(
                            session.page,
                            cancel_check=lambda: check_cancelled("monthly"),
                            locator=locator_resolver,
                        ),
                        downloads_dir=cfg.downloads_dir,
                        record_wait_timeout_s=cfg.monthly_record_wait_timeout_s,
                        download_timeout_s=cfg.monthly_download_timeout_s,
                        cancel_check=lambda: check_cancelled("monthly"),
                    ),
                    archive=ArchiveService(feishu.wiki, cfg.wiki_base_url),
                    writeback=WritebackService(
                        feishu.bitable,
                        demand_table_id=cfg.table_demand,
                        library_table_id=cfg.table_library,
                    ),
                    hosted=hosted,
                    state=state,
                    run_id=run_id,
                    recovery=login_service,
                    artifacts=artifacts,
                )
                result = workflow.run(rows)
            if state is not None and run_id is not None:
                state.finish_run(
                    run_id,
                    "completed",
                    total=len(rows),
                    ok=result.ok_count,
                    fail=result.fail_count,
                    skip=result.skip_count,
                    review=result.review_count,
                )
                state.record_event(run_id, None, "run_finished")
        except TaskCancelled:
            log.warning("任务收到停止请求，已协作式取消")
            if state is not None and run_id is not None:
                state.finish_run(run_id, "cancelled")
                state.record_event(run_id, None, "run_cancelled")
            return EXIT_INTERRUPTED
        except LoginError:
            log.exception("登录失败，任务中止")
            notifier.monthly_login_failed()
            _finish_run_failed(state, run_id)
            return EXIT_LOGIN_ERROR
        except Exception:
            log.exception("月度查新异常中止")
            _finish_run_failed(state, run_id)
            return EXIT_FAILURE
        finally:
            if db is not None:
                db.close()

    log.info(
        "月度查新结束 成功=%d 失败=%d 跳过=%d 待核验=%d 清理本地=%d 清理远端=%d",
        result.ok_count,
        result.fail_count,
        result.skip_count,
        result.review_count,
        cleanup.local_deleted,
        cleanup.folders_deleted,
    )
    return result.exit_code
