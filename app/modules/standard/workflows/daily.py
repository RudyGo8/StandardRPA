"""日常查新工作流：编排需求拉取、登录、逐条处理、持久化与断点续跑。"""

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
from app.core.errors import BusinessError, LoginError, OutcomeUnknownError
from app.core.exit_codes import (
    EXIT_FAILURE,
    EXIT_INTERRUPTED,
    EXIT_LOGIN_ERROR,
    EXIT_OK,
)
from app.core.logger import get_logger, log_context, log_event
from app.modules.standard.models import (
    ArchiveResult,
    Demand,
    SearchOutcome,
    SendOutcome,
    ServiceOutcome,
    StandardInfo,
)
from app.modules.standard.pages.cart import CartPage
from app.modules.standard.pages.detail import DetailPage
from app.modules.standard.pages.search import SearchPage
from app.modules.standard.rules import (
    build_file_identity,
    canonical_std_no,
    demand_fingerprint,
    normalize_std_no,
    standard_version,
)
from app.modules.standard.services.archive import ArchiveService
from app.modules.standard.services.cleanup import CleanupReport
from app.modules.standard.services.demands import DemandService
from app.modules.standard.services.download import DownloadService
from app.modules.standard.services.login import LoginService
from app.modules.standard.services.notify import (
    DailyCompletedItem,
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
    STAGE_DONE,
    STAGE_DOWNLOADED,
    STAGE_DOWNLOADING,
    STAGE_NEW,
    STAGE_ORDERED,
    STAGE_ORDERING,
    STAGE_WRITING,
    STAGE_WRITTEN,
    archive_pdf_stepwise,
    file_valid,
    run_cleanup_task,
    sha256_file,
)

log = get_logger(__name__)

# 核验不确定下单结果时，等待索取记录出现的超时（秒）
VERIFY_ORDER_TIMEOUT_S = 5


@dataclass(frozen=True)
class _PendingSuccess:
    """本次运行中待合并发送的成功通知。"""

    record_id: str
    fingerprint: str
    card_item: DailyCompletedItem
    result: ItemResult
    fallback_timestamp: str = ""


class DailyWorkflow:
    """逐条处理待处理需求；单条失败被隔离，支持持久化断点与幂等续跑。"""

    def __init__(
        self,
        context: TaskContext,
        notifier: NotificationService,
        search: SearchService,
        ordering: OrderService,
        downloads: DownloadService,
        archive: ArchiveService,
        writeback: WritebackService,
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
        self._state = state
        self._run_id = run_id
        self._recovery = recovery
        self._artifacts = artifacts
        self._batch_success = False
        self._pending_successes: list[_PendingSuccess] = []

    def run(self, demands: list[Demand]) -> TaskResult:
        """按顺序处理全部需求，结束后按类型合并发送本轮通知卡片。"""
        result = TaskResult()
        self._batch_success = True
        self._pending_successes = []
        self._notifier.begin_alert_batch()
        try:
            for demand in demands:
                check_cancelled(self._context.task_name)
                result.add(self.process(demand))
        finally:
            try:
                self._notifier.flush_alert_batch()
            except Exception:
                log.exception("告警通知合并发送失败")
            try:
                self._flush_success_batch()
            except Exception:
                log.exception("批量成功通知发送失败，保留待补发状态")
            finally:
                self._batch_success = False
                self._pending_successes = []
        return result

    def process(self, demand: Demand) -> ItemResult:
        """处理单条需求：dry-run 直接走只读链路，正式运行启用持久化与恢复。"""
        std_no = normalize_std_no(demand.std_no)
        if not std_no:
            return self._empty_std_no(demand)
        if not self._context.dry_run and (self._state is None or self._run_id is None):
            raise RuntimeError("非 dry-run 模式需要 RunStateStore 与 run_id")
        log_event(
            log,
            "item_started",
            message=f"处理标准 {std_no}（记录 {demand.record_id}）",
            record_id=demand.record_id,
            standard_no=std_no,
        )
        with log_context(record_id=demand.record_id, standard_no=std_no):
            while True:
                try:
                    if self._context.dry_run:
                        return self._process_dry_run(demand, std_no)
                    return self._process_live(demand, std_no)
                except LoginError:
                    raise
                except OutcomeUnknownError as exc:
                    return self._needs_review(demand, std_no, str(exc))
                except (BusinessError, PlaywrightError) as exc:
                    if (
                        self._recovery is not None
                        and self._recovery.recover_if_expired()
                    ):
                        log.warning("%s 处理中登录态失效，已重新登录并重试本条", std_no)
                        if self._state is not None and self._run_id is not None:
                            self._state.record_event(
                                self._run_id, demand.record_id, "session_recovered"
                            )
                        continue
                    return self._fail_item(demand, std_no, exc)
                except Exception as exc:  # 单条失败不能中断整批
                    return self._fail_unexpected(demand, std_no, exc)

    # ---- 失败、待核验与通知辅助 ----

    def _empty_std_no(self, demand: Demand) -> ItemResult:
        outcome = self._notifier.empty_std_no(demand.created)
        notified = outcome is SendOutcome.SENT
        if self._state is not None and self._run_id is not None:
            self._state.ensure_item(self._run_id, demand, "")
            self._state.advance_item(
                self._run_id,
                demand.record_id,
                STAGE_DONE,
                event_type="empty_std_no",
                status="failed",
                error="标准编号为空",
            )
        return ItemResult(
            record_id=demand.record_id,
            std_no="",
            status=ItemStatus.FAILED,
            notified=notified,
            error="标准编号为空",
        )

    def _item_context(self, record_id: str) -> tuple[str, str]:
        """读取当前条目的阶段与知识库链接，用于失败/核验卡片展示实际进度。"""
        if self._state is None or self._run_id is None:
            return "", ""
        item = self._state.get_item(self._run_id, record_id)
        if item is None:
            return "", ""
        return item.stage, item.wiki_url

    def _fail_item(self, demand: Demand, std_no: str, exc: Exception) -> ItemResult:
        log.exception("%s 处理失败", std_no)
        self._capture_artifacts(demand, std_no, exc)
        stage, wiki_url = self._item_context(demand.record_id)
        outcome = self._notifier.failed(std_no, exc, stage=stage, wiki_url=wiki_url)
        notified = outcome is SendOutcome.SENT
        self._mark_failed(demand, std_no, str(exc))
        return ItemResult(
            record_id=demand.record_id,
            std_no=std_no,
            status=ItemStatus.FAILED,
            notified=notified,
            error=str(exc),
        )

    def _fail_unexpected(
        self, demand: Demand, std_no: str, exc: Exception
    ) -> ItemResult:
        log.exception("%s 出现未预期异常", std_no)
        self._capture_artifacts(demand, std_no, exc)
        stage, wiki_url = self._item_context(demand.record_id)
        outcome = self._notifier.failed_unexpected(
            std_no, exc, stage=stage, wiki_url=wiki_url
        )
        notified = outcome is SendOutcome.SENT
        self._mark_failed(demand, std_no, type(exc).__name__)
        return ItemResult(
            record_id=demand.record_id,
            std_no=std_no,
            status=ItemStatus.FAILED,
            notified=notified,
            error=type(exc).__name__,
        )

    def _capture_artifacts(self, demand: Demand, std_no: str, exc: Exception) -> None:
        if self._artifacts is None or self._context.dry_run:
            return
        stage = ""
        if self._state is not None and self._run_id is not None:
            item = self._state.get_item(self._run_id, demand.record_id)
            if item is not None:
                stage = item.stage
        self._artifacts.capture(
            record_id=demand.record_id,
            std_no=std_no,
            error_type=type(exc).__name__,
            stage=stage,
        )

    def _needs_review(self, demand: Demand, std_no: str, reason: str) -> ItemResult:
        """远端副作用结果无法确认：进入待人工核验，不自动重复执行。"""
        log_event(
            log,
            "needs_review",
            level=30,
            message=f"{std_no} 进入待人工核验: {reason}",
            status=ItemStatus.NEEDS_REVIEW.value,
        )
        if self._state is not None and self._run_id is not None:
            self._ensure_item_row(demand, std_no)
        stage, wiki_url = self._item_context(demand.record_id)
        outcome = self._notifier.needs_review(
            std_no, reason, stage=stage, wiki_url=wiki_url
        )
        notified = outcome is SendOutcome.SENT
        if self._state is not None and self._run_id is not None:
            self._state.update_item(
                self._run_id, demand.record_id, status="needs_review", error=reason
            )
            self._state.record_event(
                self._run_id, demand.record_id, "needs_review", reason
            )
        return ItemResult(
            record_id=demand.record_id,
            std_no=std_no,
            status=ItemStatus.NEEDS_REVIEW,
            notified=notified,
            error=reason,
        )

    def _ensure_item_row(self, demand: Demand, std_no: str) -> None:
        if self._state is None or self._run_id is None:
            return
        if self._state.get_item(self._run_id, demand.record_id) is None:
            fingerprint = demand_fingerprint(std_no, demand.std_name, demand.created)
            self._state.ensure_item(
                self._run_id,
                demand,
                canonical_std_no(std_no),
                fingerprint,
            )

    def _mark_failed(self, demand: Demand, std_no: str, error: str) -> None:
        """记录失败结果；保留当前 stage 以便下次断点续跑与远端核验。"""
        if self._state is None or self._run_id is None:
            return
        self._ensure_item_row(demand, std_no)
        # notified/notify_state 仅表示完成通知状态；失败告警送达结果不影响它们
        self._state.update_item(
            self._run_id,
            demand.record_id,
            status="failed",
            error=error,
        )
        self._state.record_event(self._run_id, demand.record_id, "failed", error)

    # ---- dry-run：只读检索，不触碰下单/下载/归档/回写/通知 ----

    def _process_dry_run(self, demand: Demand, std_no: str) -> ItemResult:
        self._search.prepare()
        check = self._search.check(std_no, std_name=demand.std_name)
        log.info("%s 检索到服务按钮 %d 个", std_no, check.count)
        if check.outcome is SearchOutcome.NONE:
            outcome = self._notifier.not_found(std_no)
            return ItemResult(
                record_id=demand.record_id,
                std_no=std_no,
                status=ItemStatus.FAILED,
                notified=outcome is SendOutcome.SENT,
                error="检索不到",
            )
        if check.outcome is SearchOutcome.MULTIPLE:
            outcome = self._notifier.multiple(std_no)
            return ItemResult(
                record_id=demand.record_id,
                std_no=std_no,
                status=ItemStatus.FAILED,
                notified=outcome is SendOutcome.SENT,
                error="检索到多个服务",
            )
        log.info("[dry-run] %s 检索正常，跳过下单与回写", std_no)
        return ItemResult(
            record_id=demand.record_id,
            std_no=std_no,
            status=ItemStatus.SKIPPED,
        )

    # ---- 正式运行：持久化 + 幂等 + 断点续跑 ----

    def _process_live(self, demand: Demand, std_no: str) -> ItemResult:
        state = self._state
        run_id = self._run_id
        assert state is not None and run_id is not None
        record_id = demand.record_id
        normalized = canonical_std_no(std_no)
        identity = build_file_identity(std_no)
        fingerprint = demand_fingerprint(std_no, demand.std_name, demand.created)

        item = state.ensure_item(run_id, demand, normalized, fingerprint)

        # 需求级幂等：同一 record_id 且业务字段指纹一致才算已完成
        completed = state.get_completed_item(record_id, fingerprint)
        if completed is not None:
            return self._resume_completed(demand, std_no, completed, fingerprint)

        stage = item.stage
        lookup_std_no = std_no
        if item.info_std_no and canonical_std_no(item.info_std_no) != normalized:
            lookup_std_no = item.info_std_no
            normalized = canonical_std_no(lookup_std_no)
            identity = build_file_identity(lookup_std_no)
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
                "%s 复用已有文件状态: identity=%s status=%s",
                std_no,
                identity,
                archive.status,
            )

        on_records_page = False

        # ---- 检索 / 下单 ----
        if info is None:
            ordered = False
            if stage == STAGE_ORDERING:
                log.info("%s 上次下单结果不确定，先核验远端索取记录", std_no)
                state.record_event(run_id, record_id, "verify_order_start")
                self._ordering.goto_request_records()
                on_records_page = True
                found = self._downloads.find_record(
                    lookup_std_no, timeout_s=VERIFY_ORDER_TIMEOUT_S
                )
                if found is None:
                    return self._needs_review(
                        demand, std_no, "下单结果无法确认，未找到对应索取记录"
                    )
                log.info("%s 远端已有索取记录，跳过重复下单", std_no)
                info = found
                ordered = True
                stage = STAGE_ORDERED
                state.advance_item(
                    run_id,
                    record_id,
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
                # 上次已确认下单，直接进入索取记录继续下载
                self._ordering.goto_request_records()
                on_records_page = True
                ordered = True

            if not ordered:
                self._search.prepare()
                check = self._search.check(std_no, std_name=demand.std_name)
                log.info("%s 检索到服务按钮 %d 个", std_no, check.count)
                if check.outcome is SearchOutcome.NONE:
                    outcome = self._notifier.not_found(std_no)
                    state.advance_item(
                        run_id,
                        record_id,
                        STAGE_DONE,
                        event_type="search_none",
                        status="failed",
                        error="检索不到",
                    )
                    return ItemResult(
                        record_id=record_id,
                        std_no=std_no,
                        status=ItemStatus.FAILED,
                        notified=outcome is SendOutcome.SENT,
                        error="检索不到",
                    )
                if check.outcome is SearchOutcome.MULTIPLE:
                    outcome = self._notifier.multiple(std_no)
                    state.advance_item(
                        run_id,
                        record_id,
                        STAGE_DONE,
                        event_type="search_multiple",
                        status="failed",
                        error="检索到多个服务",
                    )
                    return ItemResult(
                        record_id=record_id,
                        std_no=std_no,
                        status=ItemStatus.FAILED,
                        notified=outcome is SendOutcome.SENT,
                        error="检索到多个服务",
                    )

                lookup_std_no = check.selected_std_no or std_no
                if lookup_std_no != std_no:
                    normalized = canonical_std_no(lookup_std_no)
                    identity = build_file_identity(lookup_std_no)
                    log.info(
                        "%s 命中结果标准号 %s，后续下单/下载按该编号执行",
                        std_no,
                        lookup_std_no,
                    )
                self._search.click_service(check.selected_index)
                outcome = self._ordering.wait_service_outcome()
                if outcome is ServiceOutcome.ADDED:
                    # 下单是副作用边界：先持久化 ordering，响应超时/中断后先核验远端
                    state.advance_item(
                        run_id,
                        record_id,
                        STAGE_ORDERING,
                        event_type="ordering",
                        info_std_no=lookup_std_no,
                    )
                    self._ordering.order(lookup_std_no, index=check.selected_index)
                    state.advance_item(
                        run_id,
                        record_id,
                        STAGE_ORDERED,
                        event_type="order_added",
                        info_std_no=lookup_std_no,
                    )
                elif outcome is ServiceOutcome.REQUESTED:
                    log.info("%s 已在索取列表，直接去索取记录", std_no)
                    state.advance_item(
                        run_id,
                        record_id,
                        STAGE_ORDERED,
                        event_type="already_requested",
                        info_std_no=lookup_std_no,
                    )
                else:
                    alert = self._notifier.unexpected_service(std_no)
                    state.advance_item(
                        run_id,
                        record_id,
                        STAGE_DONE,
                        event_type="unexpected_service",
                        status="failed",
                        error="点击服务后未出现预期提示",
                    )
                    return ItemResult(
                        record_id=record_id,
                        std_no=std_no,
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
                    run_id, record_id, STAGE_DOWNLOADING, event_type="downloading"
                )
                download = self._downloads.fetch(lookup_std_no)
                info = download.info
                path = download.path
                archive = StoredArchive(
                    identity=identity,
                    std_no_normalized=normalized,
                    version=standard_version(lookup_std_no) or "unversioned",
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
                    record_id,
                    STAGE_DOWNLOADED,
                    event_type="downloaded",
                    message=path.name,
                    info_std_no=info.std_no,
                    info_std_name=info.std_name,
                )
            elif stage in (STAGE_ORDERED, STAGE_DOWNLOADING, STAGE_NEW):
                state.update_item(run_id, record_id, stage=STAGE_DOWNLOADED)

        assert info is not None

        # ---- 归档 ----
        if wiki_url:
            if stage != STAGE_ARCHIVED:
                state.advance_item(run_id, record_id, STAGE_ARCHIVED, wiki_url=wiki_url)
        else:
            if archive is None:
                raise BusinessError(f"缺少标准「{std_no}」的文件归档记录")
            result = self._archive_pdf(run_id, record_id, archive, path)
            wiki_url = result.wiki_url

        # ---- 回写 ----
        state.advance_item(
            run_id,
            record_id,
            STAGE_WRITING,
            event_type="writing",
            wiki_url=wiki_url,
            info_std_no=info.std_no,
            info_std_name=info.std_name,
        )
        self._writeback.record_result(
            record_id=record_id,
            lookup_std_no=std_no,
            info=info,
            wiki_url=wiki_url,
        )
        state.advance_item(
            run_id,
            record_id,
            STAGE_WRITTEN,
            event_type="written",
            business_done=True,
            error="",
        )

        # ---- 完成通知（与业务完成状态独立；一次运行的成功卡片在结束时合并发送） ----
        if self._batch_success:
            state.advance_item(
                run_id,
                record_id,
                STAGE_DONE,
                status="success",
                notified=0,
                notify_state="",
                error="",
            )
            item_result = ItemResult(
                record_id=record_id,
                std_no=std_no,
                status=ItemStatus.SUCCESS,
                business_done=True,
                notified=False,
            )
            latest = state.get_item(run_id, record_id)
            self._pending_successes.append(
                _PendingSuccess(
                    record_id=record_id,
                    fingerprint=fingerprint,
                    card_item=DailyCompletedItem(
                        std_no=info.std_no,
                        std_name=info.std_name,
                        wiki_url=wiki_url,
                    ),
                    result=item_result,
                    fallback_timestamp=latest.updated_at if latest else "",
                )
            )
            return item_result
        notified, notify_state = self._send_completed(
            run_id,
            record_id,
            info.std_no,
            fingerprint,
            std_name=info.std_name,
            wiki_url=wiki_url,
        )
        state.advance_item(
            run_id,
            record_id,
            STAGE_DONE,
            status="success",
            notified=notified,
            notify_state=notify_state,
            error="",
        )
        return ItemResult(
            record_id=record_id,
            std_no=std_no,
            status=ItemStatus.SUCCESS,
            business_done=True,
            notified=notified,
        )

    def _archive_pdf(
        self,
        run_id: int,
        record_id: str,
        archive: StoredArchive,
        path: Path | None,
    ) -> ArchiveResult:
        """分步归档并持久化远端唯一标识；结果不确定时抛 OutcomeUnknownError。"""
        assert self._state is not None
        return archive_pdf_stepwise(
            self._archive, self._state, run_id, record_id, archive, path
        )

    def _send_completed(
        self,
        run_id: int,
        record_id: str,
        info_std_no: str,
        fingerprint: str,
        *,
        std_name: str = "",
        wiki_url: str = "",
        fallback_timestamp: str = "",
    ) -> tuple[bool, str]:
        """发送完成通知并返回 (是否已送达, notify_state)。"""
        state = self._state
        assert state is not None
        if state.is_notified(record_id, fingerprint):
            return True, "sent"
        if not getattr(self._notifier, "enabled", True):
            state.mark_notification_disabled(record_id, fingerprint)
            state.record_event(run_id, record_id, "notification_disabled")
            return True, "disabled"
        timestamp = state.business_time(record_id) or fallback_timestamp
        outcome = self._notifier.completed(
            info_std_no,
            std_name=std_name,
            wiki_url=wiki_url,
            timestamp=timestamp,
        )
        if outcome is SendOutcome.SENT:
            state.mark_notified(record_id, fingerprint)
            state.record_event(run_id, record_id, "notification_sent")
            return True, "sent"
        if outcome is SendOutcome.UNKNOWN:
            # 非幂等通知结果未知：不再自动重发，避免重复通知
            state.record_event(run_id, record_id, "notification_unknown")
            return False, "unknown"
        state.record_event(run_id, record_id, "notification_failed")
        return False, "failed"

    def _flush_success_batch(self) -> None:
        """把本轮成功结果合并为一张卡片发送并更新各条通知状态。"""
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
            outcome = self._notifier.completed(
                only.card_item.std_no,
                std_name=only.card_item.std_name,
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
            outcome = self._notifier.completed_batch(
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
        demand: Demand,
        std_no: str,
        completed: StoredItem,
        fingerprint: str,
    ) -> ItemResult:
        """同一需求（指纹一致）此前已完成：跳过业务与重复通知，必要时补发。"""
        state = self._state
        run_id = self._run_id
        assert state is not None and run_id is not None
        record_id = demand.record_id
        if self._batch_success and completed.run_id == run_id:
            state.update_item(
                run_id,
                record_id,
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
                record_id=record_id,
                std_no=std_no,
                status=ItemStatus.SUCCESS,
                business_done=True,
                notified=completed.notified,
            )
        notified = completed.notified
        notify_state = "sent" if notified else ""
        if self._batch_success and not notified and completed.notify_state != "unknown":
            state.update_item(
                run_id,
                record_id,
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
                record_id=record_id,
                std_no=std_no,
                status=ItemStatus.SUCCESS,
                business_done=True,
                notified=False,
            )
            self._pending_successes.append(
                _PendingSuccess(
                    record_id=record_id,
                    fingerprint=fingerprint,
                    card_item=DailyCompletedItem(
                        std_no=completed.info_std_no,
                        std_name=completed.info_std_name,
                        wiki_url=completed.wiki_url,
                    ),
                    result=item_result,
                    fallback_timestamp=completed.updated_at,
                )
            )
            state.record_event(run_id, record_id, "skipped_completed_demand")
            log.info("需求 %s 已完成，加入本轮成功通知合并发送", record_id)
            return item_result
        if not notified and completed.notify_state != "unknown":
            notified, notify_state = self._send_completed(
                run_id,
                record_id,
                completed.info_std_no,
                fingerprint,
                std_name=completed.info_std_name,
                wiki_url=completed.wiki_url,
                fallback_timestamp=completed.updated_at,
            )
        elif completed.notify_state == "unknown":
            notify_state = "unknown"
        state.update_item(
            run_id,
            record_id,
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
        state.record_event(run_id, record_id, "skipped_completed_demand")
        log.info("需求 %s 已完成，跳过重复执行", record_id)
        return ItemResult(
            record_id=record_id,
            std_no=std_no,
            status=ItemStatus.SUCCESS,
            business_done=True,
            notified=notified,
        )


def retry_pending_notifications(
    state: RunStateStore, run_id: int, notifier: NotificationService
) -> int:
    """补发历史未送达完成通知；多条待补发合并为一张成功卡片。"""
    if not getattr(notifier, "enabled", True):
        return 0
    items = state.pending_notifications()
    if not items:
        return 0
    if len(items) == 1:
        item = items[0]
        timestamp = state.business_time(item.record_id) or item.updated_at
        outcome = notifier.completed(
            item.info_std_no,
            std_name=item.info_std_name,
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
    outcome = notifier.completed_batch(
        [
            DailyCompletedItem(
                std_no=item.info_std_no,
                std_name=item.info_std_name,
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


def _run_cleanup(cfg: Settings, state: RunStateStore, wiki) -> CleanupReport:
    return run_cleanup_task(cfg, state, wiki)


def _finish_run_failed(state: RunStateStore | None, run_id: int | None) -> None:
    if state is None or run_id is None:
        return
    state.finish_run(run_id, "failed")
    state.record_event(run_id, None, "run_failed")


def run_daily(
    dry_run: bool = False,
    headless: bool | None = None,
    start_date: datetime.date | None = None,
    end_date: datetime.date | None = None,
    *,
    limit: int | None = None,
    notify: bool = True,
    trigger_source: str = "manual",
    schedule_id: str = "",
    params_snapshot: str = "",
) -> int:
    """日常查新入口：持久化、断点续跑、需求处理、清理与退出码。"""
    if limit is not None and limit <= 0:
        raise BusinessError("最大处理数量必须大于 0")
    context = TaskContext(dry_run=dry_run, headless=headless, task_name="daily")
    cfg = get_settings()
    log.info(
        "日常查新开始 dry_run=%s headless=%s start_date=%s end_date=%s limit=%s notify=%s",
        dry_run,
        context.headless,
        start_date,
        end_date,
        limit,
        notify,
    )
    db: Database | None = None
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
                    task_name="daily",
                    headless=bool(context.headless),
                    trigger_source=trigger_source,
                    schedule_id=schedule_id,
                    params_snapshot=params_snapshot,
                    pid=os.getpid(),
                )
                state.record_event(run_id, None, "run_started")
                retried = retry_pending_notifications(state, run_id, notifier)
                if retried:
                    log.info("补发历史完成通知 %d 条", retried)
            demand_service = DemandService(feishu.bitable, cfg.table_demand)
            pending = demand_service.pending_demands(
                start_date=start_date, end_date=end_date
            )
            if not pending:
                notifier.no_demands(datetime.now())
                log.info("无待处理需求，结束")
                if state is not None and run_id is not None:
                    state.finish_run(run_id, "completed")
                    state.record_event(run_id, None, "run_finished")
                    _run_cleanup(cfg, state, feishu.wiki)
                return EXIT_OK
            log.info("获取飞书待处理需求，共 %d 条", len(pending))
            if limit is not None and len(pending) > limit:
                log.info("按最大处理数量限制本次只处理前 %d 条", limit)
                pending = pending[:limit]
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
                workflow = DailyWorkflow(
                    context=context,
                    notifier=notifier,
                    search=SearchService(
                        SearchPage(session.page, locator=locator_resolver)
                    ),
                    ordering=OrderService(CartPage(session.page)),
                    downloads=DownloadService(
                        DetailPage(
                            session.page,
                            cancel_check=lambda: check_cancelled("daily"),
                            locator=locator_resolver,
                        ),
                        downloads_dir=cfg.downloads_dir,
                        record_wait_timeout_s=cfg.record_wait_timeout_s,
                        download_timeout_s=cfg.download_timeout_s,
                        cancel_check=lambda: check_cancelled("daily"),
                    ),
                    archive=ArchiveService(feishu.wiki, cfg.wiki_base_url),
                    writeback=WritebackService(
                        feishu.bitable,
                        demand_table_id=cfg.table_demand,
                        library_table_id=cfg.table_library,
                    ),
                    state=state,
                    run_id=run_id,
                    recovery=login_service,
                    artifacts=artifacts,
                )
                result = workflow.run(pending)
            cleanup = CleanupReport()
            if state is not None and run_id is not None:
                state.finish_run(
                    run_id,
                    "completed",
                    total=len(pending),
                    ok=result.ok_count,
                    fail=result.fail_count,
                    skip=result.skip_count,
                    review=result.review_count,
                )
                state.record_event(run_id, None, "run_finished")
                cleanup = _run_cleanup(cfg, state, feishu.wiki)
        except TaskCancelled:
            log.warning("任务收到停止请求，已协作式取消")
            if state is not None and run_id is not None:
                state.finish_run(run_id, "cancelled")
                state.record_event(run_id, None, "run_cancelled")
            return EXIT_INTERRUPTED
        except LoginError:
            log.exception("登录失败，任务中止")
            notifier.login_failed()
            _finish_run_failed(state, run_id)
            return EXIT_LOGIN_ERROR
        except Exception:
            log.exception("日常查新异常中止")
            _finish_run_failed(state, run_id)
            return EXIT_FAILURE
        finally:
            if db is not None:
                db.close()

    log.info(
        "日常查新结束 成功=%d 失败=%d 跳过=%d 待核验=%d 清理本地=%d 清理远端=%d",
        result.ok_count,
        result.fail_count,
        result.skip_count,
        result.review_count,
        cleanup.local_deleted,
        cleanup.folders_deleted,
    )
    return result.exit_code
