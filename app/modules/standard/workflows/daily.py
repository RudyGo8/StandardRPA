"""日常查新工作流：编排需求拉取、登录、逐条处理、持久化与断点续跑。"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError

from app.adapters.browser import BrowserSession
from app.adapters.feishu import FeishuClient
from app.core.config import Settings, get_settings
from app.core.context import ItemResult, ItemStatus, TaskContext, TaskResult
from app.core.database import Database
from app.core.errors import BusinessError, LoginError
from app.core.lock import run_lock
from app.core.logger import get_logger
from app.modules.standard.models import (
    Demand,
    SearchOutcome,
    ServiceOutcome,
    StandardInfo,
)
from app.modules.standard.pages.cart import CartPage
from app.modules.standard.pages.detail import DetailPage
from app.modules.standard.pages.search import SearchPage
from app.modules.standard.rules import (
    build_file_identity,
    canonical_std_no,
    normalize_std_no,
    standard_version,
)
from app.modules.standard.services.archive import ArchiveService
from app.modules.standard.services.cleanup import CleanupService
from app.modules.standard.services.demands import DemandService
from app.modules.standard.services.download import DownloadService
from app.modules.standard.services.login import LoginService
from app.modules.standard.services.notify import NotificationService
from app.modules.standard.services.ordering import OrderService
from app.modules.standard.services.search import SearchService
from app.modules.standard.services.state import (
    RunStateStore,
    StoredArchive,
    now_iso,
)
from app.modules.standard.services.writeback import WritebackService

log = get_logger(__name__)

# 核验不确定下单结果时，等待索取记录出现的超时（秒）
VERIFY_ORDER_TIMEOUT_S = 5

STAGE_NEW = "new"
STAGE_ORDERING = "ordering"
STAGE_ORDERED = "ordered"
STAGE_DOWNLOADING = "downloading"
STAGE_DOWNLOADED = "downloaded"
STAGE_ARCHIVING = "archiving"
STAGE_ARCHIVED = "archived"
STAGE_WRITING = "writing"
STAGE_WRITTEN = "written"
STAGE_DONE = "done"

_ARCHIVE_STATUSES = ("downloaded", "archiving", "archived")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _file_valid(path: Path, expected_sha: str) -> bool:
    if not path.is_file() or path.stat().st_size <= 0:
        return False
    return not expected_sha or _sha256(path) == expected_sha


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

    def run(self, demands: list[Demand]) -> TaskResult:
        """按顺序处理全部需求并汇总结果。"""
        result = TaskResult()
        for demand in demands:
            result.add(self.process(demand))
        return result

    def process(self, demand: Demand) -> ItemResult:
        """处理单条需求：dry-run 直接走只读链路，正式运行启用持久化与恢复。"""
        std_no = normalize_std_no(demand.std_no)
        if not std_no:
            return self._empty_std_no(demand)
        if not self._context.dry_run and (self._state is None or self._run_id is None):
            raise RuntimeError("非 dry-run 模式需要 RunStateStore 与 run_id")
        log.info("处理标准 %s（记录 %s）", std_no, demand.record_id)
        while True:
            try:
                if self._context.dry_run:
                    return self._process_dry_run(demand, std_no)
                return self._process_live(demand, std_no)
            except LoginError:
                raise
            except (BusinessError, PlaywrightError) as exc:
                if self._recovery is not None and self._recovery.recover_if_expired():
                    log.warning("%s 处理中登录态失效，已重新登录并重试本条", std_no)
                    if self._state is not None and self._run_id is not None:
                        self._state.record_event(
                            self._run_id, demand.record_id, "session_recovered"
                        )
                    continue
                return self._fail_item(demand, std_no, exc)
            except Exception as exc:  # 单条失败不能中断整批
                return self._fail_unexpected(demand, std_no, exc)

    # ---- 失败与通知辅助 ----

    def _empty_std_no(self, demand: Demand) -> ItemResult:
        notified = self._notifier.empty_std_no(demand.created)
        if self._state is not None and self._run_id is not None:
            self._state.ensure_item(self._run_id, demand, "")
            self._state.update_item(
                self._run_id,
                demand.record_id,
                status="failed",
                stage=STAGE_DONE,
                error="标准编号为空",
            )
            self._state.record_event(self._run_id, demand.record_id, "empty_std_no")
        return ItemResult(
            record_id=demand.record_id,
            std_no="",
            status=ItemStatus.FAILED,
            notified=notified,
            error="标准编号为空",
        )

    def _fail_item(self, demand: Demand, std_no: str, exc: Exception) -> ItemResult:
        log.exception("%s 处理失败", std_no)
        notified = self._notifier.failed(std_no, exc)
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
        notified = self._notifier.failed_unexpected(std_no, exc)
        self._mark_failed(demand, std_no, type(exc).__name__)
        return ItemResult(
            record_id=demand.record_id,
            std_no=std_no,
            status=ItemStatus.FAILED,
            notified=notified,
            error=type(exc).__name__,
        )

    def _mark_failed(self, demand: Demand, std_no: str, error: str) -> None:
        """记录失败结果；保留当前 stage 以便下次断点续跑与远端核验。"""
        if self._state is None or self._run_id is None:
            return
        if self._state.get_item(self._run_id, demand.record_id) is None:
            self._state.ensure_item(self._run_id, demand, canonical_std_no(std_no))
        # notified 仅表示完成通知；失败告警的送达结果记入事件，不影响业务/通知状态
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
        check = self._search.check(std_no)
        log.info("%s 检索到服务按钮 %d 个", std_no, check.count)
        if check.outcome is SearchOutcome.NONE:
            notified = self._notifier.not_found(std_no)
            return ItemResult(
                record_id=demand.record_id,
                std_no=std_no,
                status=ItemStatus.FAILED,
                notified=notified,
                error="检索不到",
            )
        if check.outcome is SearchOutcome.MULTIPLE:
            notified = self._notifier.multiple(std_no)
            return ItemResult(
                record_id=demand.record_id,
                std_no=std_no,
                status=ItemStatus.FAILED,
                notified=notified,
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

        item = state.ensure_item(run_id, demand, normalized)

        # 需求级幂等：同一 record_id 已完成过业务处理（可能来自历史运行）
        completed = state.get_completed_item(record_id)
        if completed is not None:
            return self._resume_completed(demand, std_no, completed)

        stage = item.stage
        archive = state.get_archive(identity)
        info: StandardInfo | None = None
        wiki_url = ""
        if (
            archive is not None
            and archive.status in _ARCHIVE_STATUSES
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
                    std_no, timeout_s=VERIFY_ORDER_TIMEOUT_S
                )
                if found is not None:
                    log.info("%s 远端已有索取记录，跳过重复下单", std_no)
                    info = found
                    ordered = True
                    stage = STAGE_ORDERED
                    state.update_item(
                        run_id,
                        record_id,
                        stage=STAGE_ORDERED,
                        info_std_no=found.std_no,
                        info_std_name=found.std_name,
                    )
                    state.save_checkpoint(run_id, record_id, STAGE_ORDERED)
                    state.record_event(run_id, record_id, "order_verified")
                else:
                    state.record_event(run_id, record_id, "order_not_found")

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
                check = self._search.check(std_no)
                log.info("%s 检索到服务按钮 %d 个", std_no, check.count)
                if check.outcome is SearchOutcome.NONE:
                    notified = self._notifier.not_found(std_no)
                    state.update_item(
                        run_id,
                        record_id,
                        status="failed",
                        stage=STAGE_DONE,
                        error="检索不到",
                    )
                    state.record_event(run_id, record_id, "search_none")
                    return ItemResult(
                        record_id=record_id,
                        std_no=std_no,
                        status=ItemStatus.FAILED,
                        notified=notified,
                        error="检索不到",
                    )
                if check.outcome is SearchOutcome.MULTIPLE:
                    notified = self._notifier.multiple(std_no)
                    state.update_item(
                        run_id,
                        record_id,
                        status="failed",
                        stage=STAGE_DONE,
                        error="检索到多个服务",
                    )
                    state.record_event(run_id, record_id, "search_multiple")
                    return ItemResult(
                        record_id=record_id,
                        std_no=std_no,
                        status=ItemStatus.FAILED,
                        notified=notified,
                        error="检索到多个服务",
                    )

                # 副作用边界：先落盘 ordering，超时/中断后下次先核验远端结果
                state.update_item(run_id, record_id, stage=STAGE_ORDERING)
                state.save_checkpoint(run_id, record_id, STAGE_ORDERING)
                state.record_event(run_id, record_id, "ordering")
                self._search.click_service()
                outcome = self._ordering.wait_service_outcome()
                if outcome is ServiceOutcome.ADDED:
                    self._ordering.order(std_no)
                    state.record_event(run_id, record_id, "order_added")
                elif outcome is ServiceOutcome.REQUESTED:
                    log.info("%s 已在索取列表，直接去索取记录", std_no)
                    state.record_event(run_id, record_id, "already_requested")
                else:
                    notified = self._notifier.unexpected_service(std_no)
                    state.update_item(
                        run_id,
                        record_id,
                        status="failed",
                        stage=STAGE_DONE,
                        error="点击服务后未出现预期提示",
                    )
                    state.record_event(run_id, record_id, "unexpected_service")
                    return ItemResult(
                        record_id=record_id,
                        std_no=std_no,
                        status=ItemStatus.FAILED,
                        notified=notified,
                        error="点击服务后未出现预期提示",
                    )
                state.update_item(run_id, record_id, stage=STAGE_ORDERED)
                state.save_checkpoint(run_id, record_id, STAGE_ORDERED)
                self._ordering.goto_request_records()
                on_records_page = True

        # ---- 下载 ----
        path: Path | None = None
        if not wiki_url:
            if (
                archive is not None
                and archive.local_path
                and archive.resolved_std_no
                and archive.resolved_std_name
                and _file_valid(Path(archive.local_path), archive.sha256)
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
                state.update_item(run_id, record_id, stage=STAGE_DOWNLOADING)
                state.save_checkpoint(run_id, record_id, STAGE_DOWNLOADING)
                state.record_event(run_id, record_id, "downloading")
                download = self._downloads.fetch(std_no)
                info = download.info
                path = download.path
                state.update_item(
                    run_id,
                    record_id,
                    stage=STAGE_DOWNLOADED,
                    info_std_no=info.std_no,
                    info_std_name=info.std_name,
                )
                state.save_checkpoint(run_id, record_id, STAGE_DOWNLOADED)
                state.record_event(run_id, record_id, "downloaded", path.name)
                archive = StoredArchive(
                    identity=identity,
                    std_no_normalized=normalized,
                    version=standard_version(std_no) or "unversioned",
                    resolved_std_no=info.std_no,
                    resolved_std_name=info.std_name,
                    file_name=path.name,
                    local_path=str(path),
                    sha256=_sha256(path),
                    file_size=path.stat().st_size,
                    status="downloaded",
                    wiki_url="",
                    wiki_node_token="",
                    upload_folder_token="",
                    archived_at="",
                    updated_at=now_iso(),
                )
                state.save_archive(archive)
            elif stage in (STAGE_ORDERED, STAGE_DOWNLOADING, STAGE_NEW):
                state.update_item(run_id, record_id, stage=STAGE_DOWNLOADED)
                state.save_checkpoint(run_id, record_id, STAGE_DOWNLOADED)

        assert info is not None

        # ---- 归档 ----
        if wiki_url:
            state.update_item(
                run_id, record_id, stage=STAGE_ARCHIVED, wiki_url=wiki_url
            )
        else:
            if archive is None:
                raise BusinessError(f"缺少标准「{std_no}」的文件归档记录")
            if archive.status == "archiving":
                state.record_event(run_id, record_id, "verify_archive_start")
                existing = self._archive.find_existing(archive.file_name)
                if existing is not None:
                    log.info("%s 远端知识库已存在同名文件，复用归档结果", std_no)
                    wiki_url = existing.wiki_url
                    archive = replace(
                        archive,
                        status="archived",
                        wiki_url=existing.wiki_url,
                        wiki_node_token=existing.node_token,
                        upload_folder_token=(
                            existing.folder_token or archive.upload_folder_token
                        ),
                        archived_at=now_iso(),
                        updated_at=now_iso(),
                    )
                    state.save_archive(archive)
                    state.update_item(
                        run_id,
                        record_id,
                        stage=STAGE_ARCHIVED,
                        wiki_url=wiki_url,
                    )
                    state.save_checkpoint(run_id, record_id, STAGE_ARCHIVED)
                    state.record_event(run_id, record_id, "archive_verified")
                else:
                    state.record_event(run_id, record_id, "archive_not_found")
            if not wiki_url:
                if path is None:
                    path = Path(archive.local_path)
                archive = replace(archive, status="archiving", updated_at=now_iso())
                state.save_archive(archive)
                state.update_item(run_id, record_id, stage=STAGE_ARCHIVING)
                state.save_checkpoint(run_id, record_id, STAGE_ARCHIVING)
                state.record_event(run_id, record_id, "archiving")
                result = self._archive.archive(path)
                wiki_url = result.wiki_url
                archive = replace(
                    archive,
                    status="archived",
                    wiki_url=result.wiki_url,
                    wiki_node_token=result.node_token,
                    upload_folder_token=result.folder_token,
                    archived_at=now_iso(),
                    updated_at=now_iso(),
                )
                state.save_archive(archive)
                state.update_item(
                    run_id, record_id, stage=STAGE_ARCHIVED, wiki_url=wiki_url
                )
                state.save_checkpoint(run_id, record_id, STAGE_ARCHIVED)
                state.record_event(run_id, record_id, "archived")

        # ---- 回写 ----
        state.update_item(
            run_id,
            record_id,
            stage=STAGE_WRITING,
            wiki_url=wiki_url,
            info_std_no=info.std_no,
            info_std_name=info.std_name,
        )
        state.save_checkpoint(run_id, record_id, STAGE_WRITING)
        state.record_event(run_id, record_id, "writing")
        self._writeback.record_result(
            record_id=record_id,
            lookup_std_no=std_no,
            info=info,
            wiki_url=wiki_url,
        )
        state.update_item(
            run_id, record_id, stage=STAGE_WRITTEN, business_done=1, error=""
        )
        state.save_checkpoint(run_id, record_id, STAGE_WRITTEN)
        state.record_event(run_id, record_id, "written")

        # ---- 完成通知（失败不影响业务完成状态） ----
        notified = False
        if state.is_notified(record_id):
            notified = True
        else:
            notified = self._notifier.completed(info.std_no)
            if notified:
                state.mark_notified(record_id)
                state.record_event(run_id, record_id, "notification_sent")
            else:
                state.record_event(run_id, record_id, "notification_failed")
        state.update_item(
            run_id,
            record_id,
            status="success",
            stage=STAGE_DONE,
            notified=int(notified),
            error="",
        )
        state.save_checkpoint(run_id, record_id, STAGE_DONE)
        return ItemResult(
            record_id=record_id,
            std_no=std_no,
            status=ItemStatus.SUCCESS,
            business_done=True,
            notified=notified,
        )

    def _resume_completed(self, demand: Demand, std_no: str, completed) -> ItemResult:
        """同一需求此前已完成：跳过业务与重复通知，必要时补发未送达通知。"""
        state = self._state
        run_id = self._run_id
        assert state is not None and run_id is not None
        record_id = demand.record_id
        notified = completed.notified
        if not notified:
            notified = self._notifier.completed(completed.info_std_no)
            if notified:
                state.mark_notified(record_id)
                state.record_event(run_id, record_id, "notification_resent")
        state.update_item(
            run_id,
            record_id,
            status="success",
            stage=STAGE_DONE,
            business_done=1,
            notified=int(notified),
            error="",
            info_std_no=completed.info_std_no,
            info_std_name=completed.info_std_name,
            wiki_url=completed.wiki_url,
        )
        state.save_checkpoint(run_id, record_id, STAGE_DONE)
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
    """为历史上业务已完成但完成通知未送达的需求补发通知，返回补发成功数。"""
    sent = 0
    for item in state.pending_notifications():
        if notifier.completed(item.info_std_no):
            state.mark_notified(item.record_id)
            state.record_event(run_id, item.record_id, "notification_resent")
            sent += 1
        else:
            state.record_event(run_id, item.record_id, "notification_retry_failed")
    return sent


def _run_cleanup(cfg: Settings, state: RunStateStore, wiki) -> None:
    if not cfg.cleanup_enabled:
        return
    service = CleanupService(
        state,
        wiki,
        downloads_dir=cfg.downloads_dir,
        retention_days=cfg.cleanup_retention_days,
        remote_temp_folders=cfg.cleanup_remote_temp_folders,
    )
    try:
        local_deleted, folders_deleted = service.run()
        if local_deleted or folders_deleted:
            log.info(
                "清理完成: 本地文件 %d 个，飞书临时文件夹 %d 个",
                local_deleted,
                folders_deleted,
            )
    except Exception:
        log.warning("清理任务执行失败", exc_info=True)


def _finish_run_failed(state: RunStateStore | None, run_id: int | None) -> None:
    if state is None or run_id is None:
        return
    state.finish_run(run_id, "failed")
    state.record_event(run_id, None, "run_failed")


def run_daily(dry_run: bool = False, headless: bool | None = None) -> int:
    """日常查新入口：持久化、断点续跑、需求处理、清理与退出码。"""
    context = TaskContext(dry_run=dry_run, headless=headless)
    cfg = get_settings()
    log.info("日常查新开始 dry_run=%s", dry_run)
    db: Database | None = None
    with run_lock("daily"), FeishuClient() as feishu:
        notifier = NotificationService(feishu.message, dry_run=dry_run)
        state: RunStateStore | None = None
        run_id: int | None = None
        try:
            if not dry_run:
                db = Database(cfg.database_path)
                state = RunStateStore(db)
                run_id = state.begin_run(headless=bool(context.headless))
                state.record_event(run_id, None, "run_started")
                retried = retry_pending_notifications(state, run_id, notifier)
                if retried:
                    log.info("补发历史完成通知 %d 条", retried)
            demand_service = DemandService(feishu.bitable, cfg.table_demand)
            pending = demand_service.pending_demands()
            if not pending:
                notifier.no_demands(datetime.now())
                log.info("无待处理需求，结束")
                if state is not None and run_id is not None:
                    state.finish_run(run_id, "completed")
                    state.record_event(run_id, None, "run_finished")
                    _run_cleanup(cfg, state, feishu.wiki)
                return 0
            log.info("待处理需求 %d 条", len(pending))
            with BrowserSession(context.headless) as session:
                login_service = LoginService(session)
                login_service.ensure_logged_in()
                workflow = DailyWorkflow(
                    context=context,
                    notifier=notifier,
                    search=SearchService(SearchPage(session.page)),
                    ordering=OrderService(CartPage(session.page)),
                    downloads=DownloadService(
                        DetailPage(session.page),
                        downloads_dir=cfg.downloads_dir,
                        record_wait_timeout_s=cfg.record_wait_timeout_s,
                        download_timeout_s=cfg.download_timeout_s,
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
                )
                result = workflow.run(pending)
            if state is not None and run_id is not None:
                state.finish_run(
                    run_id,
                    "completed",
                    total=len(pending),
                    ok=result.ok_count,
                    fail=result.fail_count,
                    skip=result.skip_count,
                )
                state.record_event(run_id, None, "run_finished")
                _run_cleanup(cfg, state, feishu.wiki)
        except LoginError:
            log.exception("登录失败，任务中止")
            notifier.login_failed()
            _finish_run_failed(state, run_id)
            return 1
        except Exception:
            log.exception("日常查新异常中止")
            _finish_run_failed(state, run_id)
            return 1
        finally:
            if db is not None:
                db.close()

    log.info(
        "日常查新结束 成功=%d 失败=%d 跳过=%d",
        result.ok_count,
        result.fail_count,
        result.skip_count,
    )
    return result.exit_code
