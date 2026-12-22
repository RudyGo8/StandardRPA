"""日常查新工作流测试：使用假服务与内存/临时 SQLite 覆盖关键业务场景。"""

from __future__ import annotations

import datetime
from pathlib import Path
from types import SimpleNamespace

from app.core.context import ItemResult, ItemStatus, TaskContext, TaskResult
from app.core.database import Database
from app.core.errors import BusinessError, LoginError, OutcomeUnknownError
from app.modules.standard.models import (
    ArchiveResult,
    Demand,
    DownloadResult,
    SearchCheck,
    SearchOutcome,
    SendOutcome,
    ServiceOutcome,
    StandardInfo,
)
from app.modules.standard.rules import build_file_identity, classify_search_count
from app.modules.standard.services.notify import NotificationService
from app.modules.standard.services.state import (
    RunStateStore,
    StoredArchive,
    now_iso,
)
from app.modules.standard.workflows import daily as daily_module
from app.modules.standard.workflows.daily import (
    DailyWorkflow,
    retry_pending_notifications,
    run_daily,
)


def make_demand(record_id: str = "rec_1", std_no: str = "GB/T 19994-2026") -> Demand:
    return Demand(
        record_id=record_id,
        std_no=std_no,
        std_name="标准名称",
        created=datetime.datetime(2026, 12, 21, 9, 0),
    )


class FakeNotifier:
    def __init__(self, ok: bool = True, unknown: bool = False) -> None:
        self.ok = ok
        self.unknown = unknown
        self.events: list[tuple[str, tuple]] = []

    def _record(self, name: str, *args):
        self.events.append((name, args))
        if self.unknown:
            return SendOutcome.UNKNOWN
        return SendOutcome.SENT if self.ok else SendOutcome.FAILED

    def begin_alert_batch(self):
        pass

    def flush_alert_batch(self):
        pass

    def no_demands(self, now):
        return self._record("no_demands", now)

    def empty_std_no(self, created):
        return self._record("empty_std_no", created)

    def not_found(self, std_no):
        return self._record("not_found", std_no)

    def multiple(self, std_no):
        return self._record("multiple", std_no)

    def unexpected_service(self, std_no):
        return self._record("unexpected_service", std_no)

    def failed(self, std_no, exc, **kwargs):
        return self._record("failed", std_no, exc)

    def failed_unexpected(self, std_no, exc, **kwargs):
        return self._record("failed_unexpected", std_no, exc)

    def needs_review(self, std_no, reason, **kwargs):
        return self._record("needs_review", std_no, reason)

    def completed(self, std_no, **kwargs):
        return self._record("completed", std_no)

    def completed_batch(self, items, **kwargs):
        return self._record("completed_batch", *(item.std_no for item in items))

    def login_failed(self):
        return self._record("login_failed")


class FakeSearch:
    def __init__(
        self,
        count: int = 1,
        error: Exception | None = None,
        matched_index: int | None = None,
        matched_std_no: str = "",
    ) -> None:
        self.count = count
        self.error = error
        self.matched_index = matched_index
        self.matched_std_no = matched_std_no
        self.prepared = 0
        self.clicked = 0
        self.clicked_indexes: list[int | None] = []
        self.checked_names: list[str] = []

    def prepare(self):
        if self.error is not None:
            raise self.error
        self.prepared += 1

    def check(self, std_no, std_name="", **kwargs):
        self.checked_names.append(std_name)
        outcome = classify_search_count(self.count)
        if outcome is SearchOutcome.MULTIPLE and self.matched_index is not None:
            outcome = SearchOutcome.MATCHED
        return SearchCheck(
            outcome=outcome,
            count=self.count,
            selected_index=self.matched_index,
            selected_std_no=self.matched_std_no,
        )

    def click_service(self, index=None):
        self.clicked += 1
        self.clicked_indexes.append(index)


class FakeOrdering:
    def __init__(self, outcome: ServiceOutcome = ServiceOutcome.ADDED) -> None:
        self.outcome = outcome
        self.waited = 0
        self.ordered: list[str] = []
        self.order_indexes: list[int | None] = []
        self.goto_count = 0

    def wait_service_outcome(self):
        self.waited += 1
        return self.outcome

    def order(self, std_no, index=None):
        self.ordered.append(std_no)
        self.order_indexes.append(index)

    def goto_request_records(self):
        self.goto_count += 1


class FakeDownloads:
    def __init__(
        self,
        downloads_dir: Path,
        error=None,
        fail_for: set[str] | None = None,
    ) -> None:
        self.downloads_dir = downloads_dir
        self.error = error
        self.fail_for = fail_for or set()
        self.calls: list[str] = []
        self.find_calls: list[str] = []
        self.find_result: StandardInfo | None = None
        self.last_path: Path | None = None

    def fetch(self, std_no):
        self.calls.append(std_no)
        if self.error is not None:
            raise self.error
        if std_no in self.fail_for:
            raise BusinessError("下载失败")
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        path = self.downloads_dir / f"{std_no.replace('/', '_')}.pdf"
        path.write_bytes(b"%PDF-1.4 " + std_no.encode("utf-8"))
        self.last_path = path
        return DownloadResult(
            info=StandardInfo(std_no=std_no, std_name="自行车通用技术要求"),
            path=path,
        )

    def find_record(self, std_no, timeout_s=5):
        self.find_calls.append(std_no)
        return self.find_result


class FakeArchive:
    def __init__(
        self,
        error=None,
        existing: ArchiveResult | None = None,
        existing_file: str | None = None,
        move_error=None,
        wait_error=None,
    ) -> None:
        self.error = error
        self.existing = existing
        self.existing_file = existing_file
        self.move_error = move_error
        self.wait_error = wait_error
        self.calls: list[Path] = []
        self.find_calls: list[str] = []
        self.uploaded_find_calls: list[tuple[str, str]] = []
        self.folder_count = 0
        self.move_calls: list[str] = []
        self.wait_calls: list[str] = []

    def create_folder(self) -> str:
        self.folder_count += 1
        return f"folder_{self.folder_count}"

    def find_uploaded_file(self, folder_token, file_name):
        self.uploaded_find_calls.append((folder_token, file_name))
        return self.existing_file

    def upload(self, pdf_path, folder_token):
        self.calls.append(pdf_path)
        if self.error is not None:
            raise self.error
        return f"file_{len(self.calls)}"

    def move(self, file_token):
        if self.move_error is not None:
            raise self.move_error
        self.move_calls.append(file_token)
        return f"task_{len(self.move_calls)}"

    def wait_move(self, task_id, folder_token=""):
        self.wait_calls.append(task_id)
        if self.wait_error is not None:
            raise self.wait_error
        count = len(self.wait_calls)
        node = "wiki_token" if count == 1 else f"wiki_token_{count}"
        return ArchiveResult(
            wiki_url=f"https://aimagene.feishu.cn/wiki/{node}",
            node_token=node,
            folder_token=folder_token,
        )

    def find_existing(self, file_name):
        self.find_calls.append(file_name)
        return self.existing


class FakeWriteback:
    def __init__(self, error=None) -> None:
        self.error = error
        self.calls: list[dict] = []

    def record_result(self, record_id, lookup_std_no, info, wiki_url):
        self.calls.append(
            {
                "record_id": record_id,
                "lookup_std_no": lookup_std_no,
                "info": info,
                "wiki_url": wiki_url,
            }
        )
        if self.error is not None:
            raise self.error


class FakeRecovery:
    def __init__(self, results: list[bool] | None = None) -> None:
        self.results = list(results or [])
        self.calls = 0

    def recover_if_expired(self) -> bool:
        self.calls += 1
        return self.results.pop(0) if self.results else False


def build_workflow(
    tmp_path: Path,
    *,
    dry_run: bool = False,
    notifier: FakeNotifier | None = None,
    search: FakeSearch | None = None,
    ordering: FakeOrdering | None = None,
    downloads: FakeDownloads | None = None,
    archive: FakeArchive | None = None,
    writeback: FakeWriteback | None = None,
    state: RunStateStore | None = None,
    run_id: int | None = None,
    recovery=None,
    artifacts=None,
) -> tuple[DailyWorkflow, dict]:
    downloads_dir = tmp_path / "downloads"
    parts = {
        "notifier": notifier or FakeNotifier(),
        "search": search or FakeSearch(),
        "ordering": ordering or FakeOrdering(),
        "downloads": downloads or FakeDownloads(downloads_dir),
        "archive": archive or FakeArchive(),
        "writeback": writeback or FakeWriteback(),
    }
    db = None
    if dry_run:
        state = None
        run_id = None
    elif state is None:
        db = Database(tmp_path / "state.db")
        state = RunStateStore(db)
        run_id = state.begin_run(headless=True)
    elif run_id is None:
        run_id = state.begin_run(headless=True)
    workflow = DailyWorkflow(
        context=TaskContext(dry_run=dry_run),
        notifier=parts["notifier"],
        search=parts["search"],
        ordering=parts["ordering"],
        downloads=parts["downloads"],
        archive=parts["archive"],
        writeback=parts["writeback"],
        state=state,
        run_id=run_id,
        recovery=recovery,
        artifacts=artifacts,
    )
    parts.update(
        {
            "state": state,
            "run_id": run_id,
            "db": db,
            "downloads_dir": downloads_dir,
        }
    )
    return workflow, parts


def test_标准编号为空(tmp_path):
    notifier = FakeNotifier()
    workflow, parts = build_workflow(tmp_path, notifier=notifier)
    result = workflow.process(make_demand(std_no="   "))
    assert result.status is ItemStatus.FAILED
    assert result.error == "标准编号为空"
    assert notifier.events[0][0] == "empty_std_no"
    assert parts["search"].prepared == 0


def test_检索结果为空(tmp_path):
    notifier = FakeNotifier()
    search = FakeSearch(count=0)
    workflow, _ = build_workflow(tmp_path, notifier=notifier, search=search)
    result = workflow.process(make_demand())
    assert result.status is ItemStatus.FAILED
    assert result.error == "检索不到"
    assert search.clicked == 0
    assert notifier.events == [("not_found", ("GB/T 19994-2026",))]


def test_多个检索结果(tmp_path):
    notifier = FakeNotifier()
    search = FakeSearch(count=3)
    workflow, _ = build_workflow(tmp_path, notifier=notifier, search=search)
    result = workflow.process(make_demand())
    assert result.status is ItemStatus.FAILED
    assert result.error == "检索到多个服务"
    assert search.clicked == 0
    assert notifier.events == [("multiple", ("GB/T 19994-2026",))]


def test_多个检索结果精确匹配唯一则点击对应服务继续下单(tmp_path):
    notifier = FakeNotifier()
    search = FakeSearch(count=4, matched_index=3)
    ordering = FakeOrdering(outcome=ServiceOutcome.ADDED)
    workflow, parts = build_workflow(
        tmp_path, notifier=notifier, search=search, ordering=ordering
    )
    result = workflow.process(make_demand(std_no="ISO 20567-1-2017"))
    assert result.status is ItemStatus.SUCCESS
    assert search.clicked == 1
    assert search.clicked_indexes == [3]
    assert ordering.ordered == ["ISO 20567-1-2017"]
    assert parts["downloads"].calls == ["ISO 20567-1-2017"]
    assert notifier.events == [("completed", ("ISO 20567-1-2017",))]


def test_日常检索传递标准名称辅助字段(tmp_path):
    search = FakeSearch(count=1)
    workflow, _ = build_workflow(tmp_path, dry_run=True, search=search)
    demand = make_demand()
    workflow.process(demand)
    assert search.checked_names == [demand.std_name]


def test_名称辅助匹配后按实际标准号下单与下载(tmp_path):
    search = FakeSearch(
        count=20,
        matched_index=12,
        matched_std_no="BS EN IEC 61558-2-23-2025",
    )
    ordering = FakeOrdering(outcome=ServiceOutcome.ADDED)
    workflow, parts = build_workflow(tmp_path, search=search, ordering=ordering)
    result = workflow.process(make_demand(std_no="IEC 61558"))
    assert result.status is ItemStatus.SUCCESS
    assert ordering.ordered == ["BS EN IEC 61558-2-23-2025"]
    assert ordering.order_indexes == [12]
    assert parts["downloads"].calls == ["BS EN IEC 61558-2-23-2025"]
    assert parts["writeback"].calls[0]["lookup_std_no"] == "IEC 61558"


def test_已经索取(tmp_path):
    ordering = FakeOrdering(outcome=ServiceOutcome.REQUESTED)
    workflow, parts = build_workflow(tmp_path, ordering=ordering)
    result = workflow.process(make_demand())
    assert result.status is ItemStatus.SUCCESS
    assert result.business_done is True
    assert result.notified is True
    assert ordering.ordered == []
    assert ordering.goto_count == 1
    assert parts["downloads"].calls == ["GB/T 19994-2026"]
    assert parts["writeback"].calls[0]["lookup_std_no"] == "GB/T 19994-2026"


def test_正常下单(tmp_path):
    notifier = FakeNotifier()
    ordering = FakeOrdering(outcome=ServiceOutcome.ADDED)
    workflow, parts = build_workflow(tmp_path, notifier=notifier, ordering=ordering)
    result = workflow.process(make_demand())
    assert result.status is ItemStatus.SUCCESS
    assert result.business_done is True
    assert result.notified is True
    assert ordering.ordered == ["GB/T 19994-2026"]
    assert ordering.goto_count == 1
    assert parts["downloads"].calls == ["GB/T 19994-2026"]
    assert parts["archive"].calls == [parts["downloads"].last_path]
    assert parts["writeback"].calls == [
        {
            "record_id": "rec_1",
            "lookup_std_no": "GB/T 19994-2026",
            "info": StandardInfo("GB/T 19994-2026", "自行车通用技术要求"),
            "wiki_url": "https://aimagene.feishu.cn/wiki/wiki_token",
        }
    ]
    assert notifier.events == [("completed", ("GB/T 19994-2026",))]


def test_点击服务后无预期提示(tmp_path):
    notifier = FakeNotifier()
    ordering = FakeOrdering(outcome=ServiceOutcome.UNKNOWN)
    workflow, _ = build_workflow(tmp_path, notifier=notifier, ordering=ordering)
    result = workflow.process(make_demand())
    assert result.status is ItemStatus.FAILED
    assert result.error == "点击服务后未出现预期提示"
    assert ordering.goto_count == 0
    assert notifier.events == [("unexpected_service", ("GB/T 19994-2026",))]


def test_dry_run模式只检索不产生副作用(tmp_path):
    notifier = FakeNotifier()
    search = FakeSearch(count=1)
    ordering = FakeOrdering()
    downloads = FakeDownloads(tmp_path / "downloads")
    archive = FakeArchive()
    writeback = FakeWriteback()
    workflow, _ = build_workflow(
        tmp_path,
        dry_run=True,
        notifier=notifier,
        search=search,
        ordering=ordering,
        downloads=downloads,
        archive=archive,
        writeback=writeback,
    )
    result = workflow.process(make_demand())
    assert result.status is ItemStatus.SKIPPED
    assert result.business_done is False
    assert result.notified is False
    assert search.prepared == 1
    assert search.clicked == 0
    assert ordering.waited == 0
    assert ordering.ordered == []
    assert ordering.goto_count == 0
    assert downloads.calls == []
    assert archive.calls == []
    assert writeback.calls == []
    assert notifier.events == []


def test_PDF下载失败(tmp_path):
    notifier = FakeNotifier()
    downloads = FakeDownloads(tmp_path / "downloads", error=BusinessError("下载失败"))
    archive = FakeArchive()
    writeback = FakeWriteback()
    workflow, _ = build_workflow(
        tmp_path,
        notifier=notifier,
        downloads=downloads,
        archive=archive,
        writeback=writeback,
    )
    result = workflow.process(make_demand())
    assert result.status is ItemStatus.FAILED
    assert "下载失败" in result.error
    assert result.business_done is False
    assert archive.calls == []
    assert writeback.calls == []
    assert notifier.events[0][0] == "failed"


def test_飞书上传失败(tmp_path):
    notifier = FakeNotifier()
    archive = FakeArchive(error=BusinessError("PDF 超过 20MB，暂不支持自动上传"))
    writeback = FakeWriteback()
    workflow, parts = build_workflow(
        tmp_path, notifier=notifier, archive=archive, writeback=writeback
    )
    result = workflow.process(make_demand())
    assert result.status is ItemStatus.FAILED
    assert "20MB" in result.error
    assert parts["downloads"].calls == ["GB/T 19994-2026"]
    assert writeback.calls == []
    assert notifier.events[0][0] == "failed"


def test_飞书回写失败(tmp_path):
    notifier = FakeNotifier()
    writeback = FakeWriteback(error=BusinessError("回写失败"))
    workflow, _ = build_workflow(tmp_path, notifier=notifier, writeback=writeback)
    result = workflow.process(make_demand())
    assert result.status is ItemStatus.FAILED
    assert "回写失败" in result.error
    assert result.business_done is False
    assert notifier.events[0][0] == "failed"


def test_消息发送失败不改变业务成功状态(tmp_path):
    notifier = FakeNotifier(ok=False)
    workflow, _ = build_workflow(tmp_path, notifier=notifier)
    result = workflow.process(make_demand())
    assert result.status is ItemStatus.SUCCESS
    assert result.business_done is True
    assert result.notified is False


def test_单条失败后继续处理其他记录(tmp_path):
    notifier = FakeNotifier()
    downloads = FakeDownloads(tmp_path / "downloads", fail_for={"GB/T 1-2020"})
    workflow, _ = build_workflow(tmp_path, notifier=notifier, downloads=downloads)
    result = workflow.run(
        [
            make_demand("rec_1", "GB/T 1-2020"),
            make_demand("rec_2", "GB/T 2-2020"),
        ]
    )
    assert [item.status for item in result.items] == [
        ItemStatus.FAILED,
        ItemStatus.SUCCESS,
    ]
    assert result.ok_count == 1
    assert result.fail_count == 1
    assert result.skip_count == 0
    assert result.exit_code == 1
    assert downloads.calls == ["GB/T 1-2020", "GB/T 2-2020"]
    assert [name for name, _ in notifier.events] == ["failed", "completed"]


def test_未预期异常隔离并继续(tmp_path):
    notifier = FakeNotifier()
    search = FakeSearch(error=RuntimeError("boom"))
    workflow, _ = build_workflow(tmp_path, notifier=notifier, search=search)
    result = workflow.process(make_demand())
    assert result.status is ItemStatus.FAILED
    assert result.error == "RuntimeError"
    assert notifier.events[0][0] == "failed_unexpected"
    assert isinstance(notifier.events[0][1][1], RuntimeError)


def test_task_result_汇总退出码():
    result = TaskResult()
    result.add(ItemResult("r1", "GB 1", ItemStatus.SUCCESS, business_done=True))
    result.add(ItemResult("r2", "GB 2", ItemStatus.SKIPPED))
    assert (result.ok_count, result.fail_count, result.skip_count) == (1, 0, 1)
    assert result.exit_code == 0
    result.add(ItemResult("r3", "GB 3", ItemStatus.FAILED))
    assert result.exit_code == 1


class FakeBitableForRun:
    def __init__(self, items: list[dict] | None = None) -> None:
        self.items = items or []

    def search_records(self, table_id, conditions):
        return self.items


class FakeMessageForRun:
    def __init__(self) -> None:
        self.texts: list[str] = []
        self.cards: list[dict] = []

    def send_text(self, text: str) -> None:
        self.texts.append(text)

    def send_card(self, card: dict) -> None:
        self.cards.append(card)


class FakeFeishuForRun:
    def __init__(self, items: list[dict] | None = None, wiki=None) -> None:
        self.bitable = FakeBitableForRun(items)
        self.message = FakeMessageForRun()
        self.wiki = wiki if wiki is not None else object()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None


class FailBrowserSession:
    def __init__(self, headless=None):
        raise AssertionError("无待处理需求时不应启动浏览器")


class FakeSessionForRun:
    def __init__(self, headless=None):
        self.page = object()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def save_state(self):
        pass


def make_cfg(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        table_demand="tbl_demand",
        table_library="tbl_library",
        downloads_dir=tmp_path / "downloads",
        record_wait_timeout_s=60,
        download_timeout_s=180,
        wiki_base_url="https://aimagene.feishu.cn/wiki/",
        database_path=tmp_path / "state.db",
        cleanup_enabled=False,
        cleanup_retention_days=7,
        cleanup_remote_temp_folders=False,
        artifacts_enabled=True,
        artifacts_dir=tmp_path / "artifacts",
        artifacts_retention_days=7,
        artifacts_save_html=False,
        login_url="https://example.invalid/login",
    )


def _patch_run(monkeypatch, tmp_path, feishu, session_cls=FailBrowserSession):
    cfg = make_cfg(tmp_path)
    monkeypatch.setattr(daily_module, "get_settings", lambda: cfg)
    monkeypatch.setattr(daily_module, "FeishuClient", lambda: feishu)
    monkeypatch.setattr(daily_module, "BrowserSession", session_cls)
    return cfg


def test_run_daily_无待处理需求发送通知(monkeypatch, tmp_path):
    feishu = FakeFeishuForRun([])
    _patch_run(monkeypatch, tmp_path, feishu)
    assert run_daily() == 0
    assert len(feishu.message.cards) == 1
    card = feishu.message.cards[0]
    assert card["header"]["title"]["content"] == "日常标准查新｜无新增需求"
    assert card["header"]["template"] == "blue"
    assert "当前暂无待处理的标准查新需求" in str(card)
    assert feishu.message.texts == []
    # 非 dry-run 初始化数据库并结束运行
    with Database(tmp_path / "state.db") as db:
        rows = db.conn.execute("SELECT status FROM runs").fetchall()
    assert [row["status"] for row in rows] == ["completed"]


def test_run_daily_无待处理需求_dry_run不发通知且不建库(monkeypatch, tmp_path):
    feishu = FakeFeishuForRun([])
    cfg = _patch_run(monkeypatch, tmp_path, feishu)
    assert run_daily(dry_run=True) == 0
    assert feishu.message.cards == []
    assert feishu.message.texts == []
    assert not cfg.database_path.exists()


def _today_item() -> dict:
    return {
        "record_id": "rec_1",
        "created_time": int(datetime.datetime.now().timestamp() * 1000),
        "fields": {"标准编号": [{"text": "GB/T 1-2020"}]},
    }


def test_run_daily_登录失败发送告警并返回1(monkeypatch, tmp_path):
    feishu = FakeFeishuForRun([_today_item()])
    _patch_run(monkeypatch, tmp_path, feishu, session_cls=FakeSessionForRun)

    class FailingLoginService:
        def __init__(self, session):
            pass

        def ensure_logged_in(self):
            raise LoginError("登录失败")

    monkeypatch.setattr(daily_module, "LoginService", FailingLoginService)
    assert run_daily() == 4
    assert len(feishu.message.cards) == 1
    card = feishu.message.cards[0]
    assert card["header"]["title"]["content"] == "日常标准查新｜处理失败"
    assert card["header"]["template"] == "red"
    assert "登录失败" in str(card)
    with Database(tmp_path / "state.db") as db:
        rows = db.conn.execute("SELECT status FROM runs").fetchall()
    assert [row["status"] for row in rows] == ["failed"]


def test_run_daily_登录失败_dry_run不发告警(monkeypatch, tmp_path):
    feishu = FakeFeishuForRun([_today_item()])
    _patch_run(monkeypatch, tmp_path, feishu, session_cls=FakeSessionForRun)

    class FailingLoginService:
        def __init__(self, session):
            pass

        def ensure_logged_in(self):
            raise LoginError("登录失败")

    monkeypatch.setattr(daily_module, "LoginService", FailingLoginService)
    assert run_daily(dry_run=True) == 4
    assert feishu.message.cards == []
    assert feishu.message.texts == []


class TimeoutAfterOrder(FakeOrdering):
    """模拟下单请求已发出且远端成功，但响应超时。"""

    def order(self, std_no, index=None):
        self.ordered.append(std_no)
        self.order_indexes.append(index)
        raise BusinessError("等待下单响应超时")


class ExpiredOnceSearch(FakeSearch):
    """模拟首次检索时会话失效，重登后恢复正常。"""

    def __init__(self) -> None:
        super().__init__(count=1)
        self.prepare_calls = 0

    def prepare(self):
        self.prepare_calls += 1
        if self.prepare_calls == 1:
            raise BusinessError("页面被重定向到登录页")
        super().prepare()


def test_同一需求重复执行不重复下单上传回写通知(tmp_path):
    notifier = FakeNotifier()
    search = FakeSearch(count=1)
    ordering = FakeOrdering()
    downloads = FakeDownloads(tmp_path / "downloads")
    archive = FakeArchive()
    writeback = FakeWriteback()
    db = Database(tmp_path / "state.db")
    try:
        state = RunStateStore(db)
        run1 = state.begin_run()
        wf1, _ = build_workflow(
            tmp_path,
            notifier=notifier,
            search=search,
            ordering=ordering,
            downloads=downloads,
            archive=archive,
            writeback=writeback,
            state=state,
            run_id=run1,
        )
        demand = make_demand()
        first = wf1.process(demand)
        assert first.status is ItemStatus.SUCCESS

        state.finish_run(run1, "completed", total=1, ok=1)
        run2 = state.begin_run()
        assert run2 != run1
        wf2, _ = build_workflow(
            tmp_path,
            notifier=notifier,
            search=search,
            ordering=ordering,
            downloads=downloads,
            archive=archive,
            writeback=writeback,
            state=state,
            run_id=run2,
        )
        second = wf2.process(demand)
        assert second.status is ItemStatus.SUCCESS
        assert second.business_done is True
        assert second.notified is True
        assert search.prepared == 1
        assert ordering.ordered == ["GB/T 19994-2026"]
        assert len(downloads.calls) == 1
        assert len(archive.calls) == 1
        assert len(writeback.calls) == 1
        assert notifier.events.count(("completed", ("GB/T 19994-2026",))) == 1
    finally:
        db.close()


def test_知识库已有同名文件时复用归档不重复上传(tmp_path):
    existing = ArchiveResult(
        wiki_url="https://aimagene.feishu.cn/wiki/existing_node",
        node_token="existing_node",
    )
    archive = FakeArchive(existing=existing)
    workflow, parts = build_workflow(tmp_path, archive=archive)
    result = workflow.process(make_demand())
    assert result.status is ItemStatus.SUCCESS
    assert archive.uploaded_find_calls == []
    assert archive.calls == []
    assert archive.move_calls == []
    assert archive.folder_count == 0
    assert len(archive.find_calls) == 1
    assert archive.find_calls[0].startswith("GB_T 19994-2026")
    assert parts["writeback"].calls[0]["wiki_url"] == existing.wiki_url
    saved = parts["state"].get_archive(build_file_identity("GB/T 19994-2026"))
    assert saved is not None
    assert saved.status == "archived"
    assert saved.wiki_node_token == "existing_node"


def test_同一标准多条需求只下单下载上传一次(tmp_path):
    notifier = FakeNotifier()
    search = FakeSearch(count=1)
    ordering = FakeOrdering()
    downloads = FakeDownloads(tmp_path / "downloads")
    archive = FakeArchive()
    writeback = FakeWriteback()
    workflow, parts = build_workflow(
        tmp_path,
        notifier=notifier,
        search=search,
        ordering=ordering,
        downloads=downloads,
        archive=archive,
        writeback=writeback,
    )
    result = workflow.run(
        [
            make_demand("rec_1", "GB/T 19994-2026"),
            make_demand("rec_2", "GB/T 19994-2026"),
        ]
    )
    assert [item.status for item in result.items] == [
        ItemStatus.SUCCESS,
        ItemStatus.SUCCESS,
    ]
    assert search.prepared == 1
    assert ordering.ordered == ["GB/T 19994-2026"]
    assert len(downloads.calls) == 1
    assert len(archive.calls) == 1
    assert [call["record_id"] for call in writeback.calls] == ["rec_1", "rec_2"]
    assert notifier.events == [
        ("completed_batch", ("GB/T 19994-2026", "GB/T 19994-2026"))
    ]
    assert (
        parts["state"].get_archive(build_file_identity("GB/T 19994-2026")) is not None
    )


def test_一次运行多条成功合并为一张通知(tmp_path):
    notifier = FakeNotifier()
    workflow, parts = build_workflow(tmp_path, notifier=notifier)
    demands = [
        make_demand(f"rec_{index}", f"GB/T {index}-2026") for index in range(1, 6)
    ]
    result = workflow.run(demands)
    assert result.ok_count == 5
    assert notifier.events == [
        (
            "completed_batch",
            tuple(f"GB/T {index}-2026" for index in range(1, 6)),
        )
    ]
    assert all(item.notified for item in result.items)
    for demand in demands:
        item = parts["state"].get_item(parts["run_id"], demand.record_id)
        assert item is not None and item.notified is True
        assert item.notify_state == "sent"


class FakeCardMessage:
    def __init__(self) -> None:
        self.cards: list[dict] = []

    def send_card(self, card: dict) -> None:
        self.cards.append(card)


def _card_markdown(card: dict) -> str:
    return "\n".join(
        str(element.get("content", ""))
        for element in card["body"]["elements"]
        if element.get("tag") == "markdown"
    )


def test_一次运行多条待人工处理合并为一张卡片(tmp_path):
    message = FakeCardMessage()
    notifier = NotificationService(message)
    search = FakeSearch(count=0)
    workflow, _ = build_workflow(tmp_path, notifier=notifier, search=search)
    result = workflow.run(
        [
            make_demand("rec_1", "GB/T 1-2020"),
            make_demand("rec_2", "GB/T 2-2020"),
            make_demand("rec_3", "GB/T 3-2020"),
        ]
    )
    assert result.fail_count == 3
    assert len(message.cards) == 1
    card = message.cards[0]
    assert card["header"]["title"]["content"] == "日常标准查新｜待人工处理"
    content = _card_markdown(card)
    assert "**处理结果**：本次共 3 条标准待人工处理" in content
    for index in range(1, 4):
        assert f"- GB/T {index}-2020｜未检索到标准" in content


def test_一次运行多条处理失败合并为一张卡片(tmp_path):
    message = FakeCardMessage()
    notifier = NotificationService(message)
    downloads = FakeDownloads(tmp_path / "downloads", error=BusinessError("下载失败"))
    workflow, _ = build_workflow(tmp_path, notifier=notifier, downloads=downloads)
    result = workflow.run(
        [make_demand("rec_1", "GB/T 1-2020"), make_demand("rec_2", "GB/T 2-2020")]
    )
    assert result.fail_count == 2
    assert len(message.cards) == 1
    card = message.cards[0]
    assert card["header"]["title"]["content"] == "日常标准查新｜处理失败"
    content = _card_markdown(card)
    assert "**处理结果**：本次共 2 条标准处理失败" in content
    assert "- GB/T 1-2020｜下载失败" in content
    assert "- GB/T 2-2020｜下载失败" in content


def test_批量成功通知失败后下次合并补发(tmp_path):
    db = Database(tmp_path / "state.db")
    try:
        state = RunStateStore(db)
        run1 = state.begin_run(headless=True)
        workflow, _ = build_workflow(
            tmp_path,
            notifier=FakeNotifier(ok=False),
            state=state,
            run_id=run1,
        )
        demands = [
            make_demand("rec_1", "GB/T 1-2026"),
            make_demand("rec_2", "GB/T 2-2026"),
        ]
        result = workflow.run(demands)
        assert result.ok_count == 2
        for demand in demands:
            item = state.get_item(run1, demand.record_id)
            assert item is not None
            assert item.notified is False
            assert item.notify_state == "failed"
        state.finish_run(run1, "completed", total=2, ok=2)

        run2 = state.begin_run(headless=True)
        notifier2 = FakeNotifier()
        assert retry_pending_notifications(state, run2, notifier2) == 2
        assert notifier2.events == [("completed_batch", ("GB/T 1-2026", "GB/T 2-2026"))]
        for demand in demands:
            item = state.get_item(run1, demand.record_id)
            assert item is not None and item.notified is True
    finally:
        db.close()


def test_同一标准不同版本分别下单归档(tmp_path):
    notifier = FakeNotifier()
    search = FakeSearch(count=1)
    ordering = FakeOrdering()
    downloads = FakeDownloads(tmp_path / "downloads")
    archive = FakeArchive()
    writeback = FakeWriteback()
    workflow, parts = build_workflow(
        tmp_path,
        notifier=notifier,
        search=search,
        ordering=ordering,
        downloads=downloads,
        archive=archive,
        writeback=writeback,
    )
    result = workflow.run(
        [
            make_demand("rec_1", "GB/T 3768-2017"),
            make_demand("rec_2", "GB/T 3768-2024"),
        ]
    )
    assert [item.status for item in result.items] == [
        ItemStatus.SUCCESS,
        ItemStatus.SUCCESS,
    ]
    assert search.prepared == 2
    assert ordering.ordered == ["GB/T 3768-2017", "GB/T 3768-2024"]
    assert len(downloads.calls) == 2
    assert len(archive.calls) == 2
    assert len(writeback.calls) == 2
    state = parts["state"]
    assert state.get_archive(build_file_identity("GB/T 3768-2017")) is not None
    assert state.get_archive(build_file_identity("GB/T 3768-2024")) is not None
    assert build_file_identity("GB/T 3768-2017") != build_file_identity(
        "GB/T 3768-2024"
    )


def test_下单成功后响应超时_重跑先核验远端不重复下单(tmp_path):
    notifier = FakeNotifier()
    db = Database(tmp_path / "state.db")
    try:
        state = RunStateStore(db)
        run_id = state.begin_run()
        ordering1 = TimeoutAfterOrder()
        search1 = FakeSearch(count=1)
        wf1, _ = build_workflow(
            tmp_path,
            notifier=notifier,
            search=search1,
            ordering=ordering1,
            downloads=FakeDownloads(tmp_path / "downloads"),
            archive=FakeArchive(),
            writeback=FakeWriteback(),
            state=state,
            run_id=run_id,
        )
        demand = make_demand()
        first = wf1.process(demand)
        assert first.status is ItemStatus.FAILED
        assert ordering1.ordered == ["GB/T 19994-2026"]
        item = state.get_item(run_id, demand.record_id)
        assert item is not None and item.stage == "ordering"

        # 模拟进程重启：恢复同一未完成运行，先核验远端索取记录
        assert state.begin_run() == run_id
        downloads2 = FakeDownloads(tmp_path / "downloads")
        downloads2.find_result = StandardInfo("GB/T 19994-2026", "自行车通用技术要求")
        ordering2 = FakeOrdering()
        search2 = FakeSearch(count=1)
        archive2 = FakeArchive()
        writeback2 = FakeWriteback()
        wf2, _ = build_workflow(
            tmp_path,
            notifier=notifier,
            search=search2,
            ordering=ordering2,
            downloads=downloads2,
            archive=archive2,
            writeback=writeback2,
            state=state,
            run_id=run_id,
        )
        second = wf2.process(demand)
        assert second.status is ItemStatus.SUCCESS
        assert second.business_done is True
        assert search2.prepared == 0
        assert ordering2.ordered == []
        assert downloads2.find_calls == ["GB/T 19994-2026"]
        assert downloads2.calls == ["GB/T 19994-2026"]
        assert len(archive2.calls) == 1
        assert len(writeback2.calls) == 1
        events = [event["event_type"] for event in state.list_events(run_id)]
        assert "verify_order_start" in events
        assert "order_verified" in events
    finally:
        db.close()


def test_下载完成后进程中断_重跑跳过下载继续归档(tmp_path):
    db = Database(tmp_path / "state.db")
    try:
        state = RunStateStore(db)
        run_id = state.begin_run()
        demand = make_demand()
        downloads_dir = tmp_path / "downloads"
        downloads_dir.mkdir()
        pdf = downloads_dir / "GB_T_19994-2026.pdf"
        pdf.write_bytes(b"%PDF-1.4 downloaded")
        identity = build_file_identity("GB/T 19994-2026")
        state.save_archive(
            StoredArchive(
                identity=identity,
                std_no_normalized="GB/T19994-2026",
                version="2026",
                resolved_std_no="GB/T 19994-2026",
                resolved_std_name="自行车通用技术要求",
                file_name=pdf.name,
                local_path=str(pdf),
                sha256="",
                file_size=pdf.stat().st_size,
                status="downloaded",
                wiki_url="",
                wiki_node_token="",
                upload_folder_token="",
                archived_at="",
                updated_at=now_iso(),
            )
        )
        state.ensure_item(run_id, demand, "GB/T19994-2026")
        state.update_item(
            run_id,
            demand.record_id,
            stage="downloaded",
            info_std_no="GB/T 19994-2026",
            info_std_name="自行车通用技术要求",
        )
        assert state.begin_run() == run_id
        downloads2 = FakeDownloads(downloads_dir)
        archive2 = FakeArchive()
        writeback2 = FakeWriteback()
        notifier2 = FakeNotifier()
        wf2, _ = build_workflow(
            tmp_path,
            notifier=notifier2,
            downloads=downloads2,
            archive=archive2,
            writeback=writeback2,
            state=state,
            run_id=run_id,
        )
        second = wf2.process(demand)
        assert second.status is ItemStatus.SUCCESS
        assert downloads2.calls == []
        assert len(archive2.calls) == 1
        assert len(writeback2.calls) == 1
        assert notifier2.events == [("completed", ("GB/T 19994-2026",))]
    finally:
        db.close()


def test_上传成功后数据库未更新_重跑先核验远端并复用(tmp_path):
    db = Database(tmp_path / "state.db")
    try:
        state = RunStateStore(db)
        run_id = state.begin_run()
        demand = make_demand()
        downloads_dir = tmp_path / "downloads"
        downloads_dir.mkdir()
        pdf = downloads_dir / "GB_T_19994-2026.pdf"
        pdf.write_bytes(b"%PDF-1.4 uploaded")
        identity = build_file_identity("GB/T 19994-2026")
        state.save_archive(
            StoredArchive(
                identity=identity,
                std_no_normalized="GB/T19994-2026",
                version="2026",
                resolved_std_no="GB/T 19994-2026",
                resolved_std_name="自行车通用技术要求",
                file_name=pdf.name,
                local_path=str(pdf),
                sha256="",
                file_size=pdf.stat().st_size,
                status="archiving",
                wiki_url="",
                wiki_node_token="",
                upload_folder_token="folder_tracked",
                archived_at="",
                updated_at=now_iso(),
            )
        )
        state.ensure_item(run_id, demand, "GB/T19994-2026")
        state.update_item(
            run_id,
            demand.record_id,
            stage="archiving",
            info_std_no="GB/T 19994-2026",
            info_std_name="自行车通用技术要求",
        )
        downloads2 = FakeDownloads(downloads_dir)
        archive2 = FakeArchive(existing_file="file_existing")
        writeback2 = FakeWriteback()
        notifier = FakeNotifier()
        wf2, _ = build_workflow(
            tmp_path,
            notifier=notifier,
            downloads=downloads2,
            archive=archive2,
            writeback=writeback2,
            state=state,
            run_id=run_id,
        )
        result = wf2.process(demand)
        assert result.status is ItemStatus.SUCCESS
        assert downloads2.calls == []
        assert archive2.uploaded_find_calls == [("folder_tracked", pdf.name)]
        assert archive2.calls == []
        assert archive2.move_calls == ["file_existing"]
        assert len(writeback2.calls) == 1
        updated = state.get_archive(identity)
        assert updated is not None
        assert updated.status == "archived"
        assert updated.uploaded_file_token == "file_existing"
        assert updated.wiki_url.endswith("/wiki_token")
    finally:
        db.close()


def test_归档成功后回写失败_重跑只重试回写(tmp_path):
    db = Database(tmp_path / "state.db")
    try:
        state = RunStateStore(db)
        run_id = state.begin_run()
        downloads1 = FakeDownloads(tmp_path / "downloads")
        archive1 = FakeArchive()
        writeback1 = FakeWriteback(error=BusinessError("回写失败"))
        notifier = FakeNotifier()
        wf1, _ = build_workflow(
            tmp_path,
            notifier=notifier,
            downloads=downloads1,
            archive=archive1,
            writeback=writeback1,
            state=state,
            run_id=run_id,
        )
        demand = make_demand()
        first = wf1.process(demand)
        assert first.status is ItemStatus.FAILED
        assert len(archive1.calls) == 1
        item = state.get_item(run_id, demand.record_id)
        assert item is not None and item.stage == "writing"

        downloads2 = FakeDownloads(tmp_path / "downloads")
        archive2 = FakeArchive()
        writeback2 = FakeWriteback()
        wf2, _ = build_workflow(
            tmp_path,
            notifier=notifier,
            downloads=downloads2,
            archive=archive2,
            writeback=writeback2,
            state=state,
            run_id=run_id,
        )
        second = wf2.process(demand)
        assert second.status is ItemStatus.SUCCESS
        assert second.business_done is True
        assert downloads2.calls == []
        assert archive2.calls == []
        assert archive2.find_calls == []
        assert len(writeback2.calls) == 1
        assert writeback2.calls[0]["wiki_url"].endswith("/wiki_token")
        # 历史失败告警不影响完成通知补发
        assert ("completed", ("GB/T 19994-2026",)) in notifier.events
    finally:
        db.close()


def test_通知失败后重新执行仅补发通知(tmp_path):
    db = Database(tmp_path / "state.db")
    try:
        state = RunStateStore(db)
        run1 = state.begin_run()
        notifier1 = FakeNotifier(ok=False)
        wf1, _ = build_workflow(tmp_path, notifier=notifier1, state=state, run_id=run1)
        demand = make_demand()
        first = wf1.process(demand)
        assert first.status is ItemStatus.SUCCESS
        assert first.business_done is True
        assert first.notified is False
        state.finish_run(run1, "completed", total=1, ok=1)
        assert [item.record_id for item in state.pending_notifications()] == [
            demand.record_id
        ]

        run2 = state.begin_run()
        assert run2 != run1
        notifier2 = FakeNotifier(ok=True)
        assert retry_pending_notifications(state, run2, notifier2) == 1
        assert state.pending_notifications() == []
        assert notifier2.events == [("completed", ("GB/T 19994-2026",))]
        assert retry_pending_notifications(state, run2, notifier2) == 0
        completed = state.get_completed_item(demand.record_id)
        assert completed is not None and completed.business_done is True
    finally:
        db.close()


def test_登录态中途失效_有限次数恢复后继续(tmp_path):
    search = ExpiredOnceSearch()
    recovery = FakeRecovery([True])
    notifier = FakeNotifier()
    workflow, parts = build_workflow(
        tmp_path,
        notifier=notifier,
        search=search,
        recovery=recovery,
    )
    result = workflow.process(make_demand())
    assert result.status is ItemStatus.SUCCESS
    assert recovery.calls == 1
    assert search.prepare_calls == 2
    assert search.prepared == 1
    events = [
        event["event_type"] for event in parts["state"].list_events(parts["run_id"])
    ]
    assert "session_recovered" in events


def test_登录态中途失效_恢复失败则本条失败(tmp_path):
    search = ExpiredOnceSearch()
    recovery = FakeRecovery([False])
    notifier = FakeNotifier()
    workflow, _ = build_workflow(
        tmp_path,
        notifier=notifier,
        search=search,
        recovery=recovery,
    )
    result = workflow.process(make_demand())
    assert result.status is ItemStatus.FAILED
    assert search.prepare_calls == 1
    assert notifier.events[0][0] == "failed"


class FakeCleanupWiki:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    def list_folder_files(self, folder_token: str) -> list[dict]:
        return []

    def delete_folder(self, folder_token: str) -> None:
        self.deleted.append(folder_token)


def test_run_daily_无需求时执行清理策略(monkeypatch, tmp_path):
    cfg = make_cfg(tmp_path)
    cfg.cleanup_enabled = True
    cfg.cleanup_remote_temp_folders = True
    cfg.cleanup_retention_days = 7
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    old_file = downloads / "old.pdf"
    old_file.write_bytes(b"pdf")
    old_at = (datetime.datetime.now() - datetime.timedelta(days=10)).isoformat(
        timespec="seconds"
    )
    with Database(cfg.database_path) as setup_db:
        setup_state = RunStateStore(setup_db)
        setup_state.save_archive(
            StoredArchive(
                identity="GB/T1-2020|2020",
                std_no_normalized="GB/T1-2020",
                version="2020",
                resolved_std_no="GB/T 1-2020",
                resolved_std_name="标准名称",
                file_name="old.pdf",
                local_path=str(old_file),
                sha256="",
                file_size=3,
                status="archived",
                wiki_url="https://x/wiki/1",
                wiki_node_token="node_1",
                upload_folder_token="folder_old",
                archived_at=old_at,
                updated_at=now_iso(),
            )
        )
    wiki = FakeCleanupWiki()
    feishu = FakeFeishuForRun([], wiki=wiki)
    monkeypatch.setattr(daily_module, "get_settings", lambda: cfg)
    monkeypatch.setattr(daily_module, "FeishuClient", lambda: feishu)
    monkeypatch.setattr(daily_module, "BrowserSession", FailBrowserSession)
    assert run_daily() == 0
    assert not old_file.exists()
    assert wiki.deleted == ["folder_old"]


class FakeArtifacts:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def capture(self, **kwargs):
        self.calls.append(kwargs)
        return None


def test_下单结果无法确认_进入待人工核验且不重复下单(tmp_path):
    db = Database(tmp_path / "state.db")
    try:
        state = RunStateStore(db)
        run_id = state.begin_run()
        demand = make_demand()
        notifier = FakeNotifier()
        ordering1 = TimeoutAfterOrder()
        wf1, _ = build_workflow(
            tmp_path,
            notifier=notifier,
            ordering=ordering1,
            downloads=FakeDownloads(tmp_path / "downloads"),
            archive=FakeArchive(),
            writeback=FakeWriteback(),
            state=state,
            run_id=run_id,
        )
        first = wf1.process(demand)
        assert first.status is ItemStatus.FAILED
        assert ordering1.ordered == ["GB/T 19994-2026"]

        downloads2 = FakeDownloads(tmp_path / "downloads")
        downloads2.find_result = None
        ordering2 = FakeOrdering()
        search2 = FakeSearch(count=1)
        wf2, _ = build_workflow(
            tmp_path,
            notifier=notifier,
            search=search2,
            ordering=ordering2,
            downloads=downloads2,
            archive=FakeArchive(),
            writeback=FakeWriteback(),
            state=state,
            run_id=run_id,
        )
        second = wf2.process(demand)
        assert second.status is ItemStatus.NEEDS_REVIEW
        assert search2.prepared == 0
        assert ordering2.ordered == []
        assert downloads2.find_calls == ["GB/T 19994-2026"]
        item = state.get_item(run_id, demand.record_id)
        assert item is not None
        assert item.status == "needs_review"
        assert item.stage == "ordering"
        events = [e["event_type"] for e in state.list_events(run_id)]
        assert "needs_review" in events
        assert notifier.events[-1][0] == "needs_review"

        # 再次运行仍只核验，不重复下单
        search3 = FakeSearch(count=1)
        ordering3 = FakeOrdering()
        wf3, _ = build_workflow(
            tmp_path,
            notifier=notifier,
            search=search3,
            ordering=ordering3,
            downloads=FakeDownloads(tmp_path / "downloads"),
            archive=FakeArchive(),
            writeback=FakeWriteback(),
            state=state,
            run_id=run_id,
        )
        third = wf3.process(demand)
        assert third.status is ItemStatus.NEEDS_REVIEW
        assert ordering3.ordered == []
        assert search3.prepared == 0
    finally:
        db.close()


def test_归档移动结果无法确认_进入待人工核验且不重复上传(tmp_path):
    db = Database(tmp_path / "state.db")
    try:
        state = RunStateStore(db)
        run_id = state.begin_run()
        demand = make_demand()
        downloads_dir = tmp_path / "downloads"
        downloads_dir.mkdir()
        pdf = downloads_dir / "GB_T_19994-2026.pdf"
        pdf.write_bytes(b"%PDF-1.4 uploaded")
        identity = build_file_identity("GB/T 19994-2026")
        state.save_archive(
            StoredArchive(
                identity=identity,
                std_no_normalized="GB/T19994-2026",
                version="2026",
                resolved_std_no="GB/T 19994-2026",
                resolved_std_name="自行车通用技术要求",
                file_name=pdf.name,
                local_path=str(pdf),
                sha256="",
                file_size=pdf.stat().st_size,
                status="moving",
                wiki_url="",
                wiki_node_token="",
                upload_folder_token="folder_1",
                archived_at="",
                updated_at=now_iso(),
                uploaded_file_token="file_1",
                wiki_task_id="",
            )
        )
        state.ensure_item(run_id, demand, "GB/T19994-2026")
        state.update_item(
            run_id,
            demand.record_id,
            stage="archiving",
            info_std_no="GB/T 19994-2026",
            info_std_name="自行车通用技术要求",
        )
        archive2 = FakeArchive(existing=None)
        notifier = FakeNotifier()
        wf2, _ = build_workflow(
            tmp_path,
            notifier=notifier,
            downloads=FakeDownloads(downloads_dir),
            archive=archive2,
            writeback=FakeWriteback(),
            state=state,
            run_id=run_id,
        )
        result = wf2.process(demand)
        assert result.status is ItemStatus.NEEDS_REVIEW
        assert archive2.calls == []
        assert archive2.move_calls == []
        assert archive2.find_calls == [pdf.name]
        assert notifier.events[-1][0] == "needs_review"
        updated = state.get_archive(identity)
        assert updated is not None and updated.status == "moving"
    finally:
        db.close()


def test_上传结果未知_下次核验已上传文件后恢复(tmp_path):
    db = Database(tmp_path / "state.db")
    try:
        state = RunStateStore(db)
        run_id = state.begin_run()
        demand = make_demand()
        archive1 = FakeArchive(error=OutcomeUnknownError("上传响应丢失"))
        notifier = FakeNotifier()
        wf1, _ = build_workflow(
            tmp_path,
            notifier=notifier,
            downloads=FakeDownloads(tmp_path / "downloads"),
            archive=archive1,
            writeback=FakeWriteback(),
            state=state,
            run_id=run_id,
        )
        first = wf1.process(demand)
        assert first.status is ItemStatus.NEEDS_REVIEW
        identity = build_file_identity("GB/T 19994-2026")
        row = state.get_archive(identity)
        assert row is not None
        assert row.status == "archiving"
        assert row.upload_folder_token == "folder_1"
        assert row.uploaded_file_token == ""

        downloads2 = FakeDownloads(tmp_path / "downloads")
        archive2 = FakeArchive(existing_file="file_existing")
        writeback2 = FakeWriteback()
        wf2, _ = build_workflow(
            tmp_path,
            notifier=notifier,
            downloads=downloads2,
            archive=archive2,
            writeback=writeback2,
            state=state,
            run_id=run_id,
        )
        second = wf2.process(demand)
        assert second.status is ItemStatus.SUCCESS
        assert downloads2.calls == []
        assert archive2.calls == []
        assert archive2.uploaded_find_calls == [("folder_1", row.file_name)]
        assert archive2.move_calls == ["file_existing"]
        assert len(writeback2.calls) == 1
    finally:
        db.close()


def test_同一record业务字段变化后重新处理(tmp_path):
    notifier = FakeNotifier()
    search = FakeSearch(count=1)
    ordering = FakeOrdering()
    downloads = FakeDownloads(tmp_path / "downloads")
    archive = FakeArchive()
    writeback = FakeWriteback()
    db = Database(tmp_path / "state.db")
    try:
        state = RunStateStore(db)
        run1 = state.begin_run()
        wf1, _ = build_workflow(
            tmp_path,
            notifier=notifier,
            search=search,
            ordering=ordering,
            downloads=downloads,
            archive=archive,
            writeback=writeback,
            state=state,
            run_id=run1,
        )
        first = wf1.process(make_demand(std_no="GB/T 19994-2026"))
        assert first.status is ItemStatus.SUCCESS
        state.finish_run(run1, "completed", total=1, ok=1)

        run2 = state.begin_run()
        assert run2 != run1
        changed = Demand(
            record_id="rec_1",
            std_no="GB/T 19994-2026",
            std_name="标准名称（变更）",
            created=datetime.datetime(2026, 12, 21, 9, 0),
        )
        wf2, _ = build_workflow(
            tmp_path,
            notifier=notifier,
            search=search,
            ordering=ordering,
            downloads=downloads,
            archive=archive,
            writeback=writeback,
            state=state,
            run_id=run2,
        )
        second = wf2.process(changed)
        assert second.status is ItemStatus.SUCCESS
        assert search.prepared == 1
        assert ordering.ordered == ["GB/T 19994-2026"]
        assert len(downloads.calls) == 1
        assert len(archive.calls) == 1
        assert len(writeback.calls) == 2
        assert notifier.events.count(("completed", ("GB/T 19994-2026",))) == 2
    finally:
        db.close()


def test_通知结果未知不再自动重发(tmp_path):
    db = Database(tmp_path / "state.db")
    try:
        state = RunStateStore(db)
        run1 = state.begin_run()
        notifier1 = FakeNotifier(unknown=True)
        wf1, _ = build_workflow(tmp_path, notifier=notifier1, state=state, run_id=run1)
        demand = make_demand()
        first = wf1.process(demand)
        assert first.status is ItemStatus.SUCCESS
        assert first.business_done is True
        assert first.notified is False
        item = state.get_item(run1, demand.record_id)
        assert item is not None and item.notify_state == "unknown"
        assert state.pending_notifications() == []
        assert len(state.pending_notification_items()) == 1
        state.finish_run(run1, "completed", total=1, ok=1)

        run2 = state.begin_run()
        notifier2 = FakeNotifier(unknown=True)
        assert retry_pending_notifications(state, run2, notifier2) == 0
        assert notifier2.events == []
        wf2, _ = build_workflow(tmp_path, notifier=notifier2, state=state, run_id=run2)
        duplicate = wf2.process(demand)
        assert duplicate.status is ItemStatus.SUCCESS
        assert duplicate.notified is False
        assert notifier2.events == []
        assert notifier1.events.count(("completed", ("GB/T 19994-2026",))) == 1
    finally:
        db.close()


def test_回写结果未知_下次重跑恢复且不重复上传(tmp_path):
    db = Database(tmp_path / "state.db")
    try:
        state = RunStateStore(db)
        run_id = state.begin_run()
        demand = make_demand()
        notifier = FakeNotifier()
        archive1 = FakeArchive()
        writeback1 = FakeWriteback(error=OutcomeUnknownError("回写响应丢失"))
        wf1, _ = build_workflow(
            tmp_path,
            notifier=notifier,
            downloads=FakeDownloads(tmp_path / "downloads"),
            archive=archive1,
            writeback=writeback1,
            state=state,
            run_id=run_id,
        )
        first = wf1.process(demand)
        assert first.status is ItemStatus.NEEDS_REVIEW

        downloads2 = FakeDownloads(tmp_path / "downloads")
        archive2 = FakeArchive()
        writeback2 = FakeWriteback()
        wf2, _ = build_workflow(
            tmp_path,
            notifier=notifier,
            downloads=downloads2,
            archive=archive2,
            writeback=writeback2,
            state=state,
            run_id=run_id,
        )
        second = wf2.process(demand)
        assert second.status is ItemStatus.SUCCESS
        assert downloads2.calls == []
        assert archive2.calls == []
        assert len(archive2.wait_calls) == 0
        assert len(writeback2.calls) == 1
    finally:
        db.close()


def test_同一标准不同编号格式复用文件身份(tmp_path):
    notifier = FakeNotifier()
    workflow, parts = build_workflow(tmp_path, notifier=notifier)
    result = workflow.run(
        [
            make_demand("rec_1", "GB/T 19994-2026"),
            make_demand("rec_2", "gb/t 19994—2026"),
        ]
    )
    assert [item.status for item in result.items] == [
        ItemStatus.SUCCESS,
        ItemStatus.SUCCESS,
    ]
    assert parts["search"].prepared == 1
    assert len(parts["archive"].calls) == 1
    assert len(parts["writeback"].calls) == 2


def test_失败时采集现场_dry_run不采集(tmp_path):
    artifacts = FakeArtifacts()
    notifier = FakeNotifier()
    downloads = FakeDownloads(tmp_path / "downloads", error=BusinessError("下载失败"))
    workflow, _ = build_workflow(
        tmp_path, notifier=notifier, downloads=downloads, artifacts=artifacts
    )
    result = workflow.process(make_demand())
    assert result.status is ItemStatus.FAILED
    assert len(artifacts.calls) == 1
    assert artifacts.calls[0]["error_type"] == "BusinessError"
    assert artifacts.calls[0]["std_no"] == "GB/T 19994-2026"

    dry_artifacts = FakeArtifacts()
    dry_workflow, _ = build_workflow(
        tmp_path,
        dry_run=True,
        search=FakeSearch(error=BusinessError("检索失败")),
        artifacts=dry_artifacts,
    )
    assert dry_workflow.process(make_demand()).status is ItemStatus.FAILED
    assert dry_artifacts.calls == []


def test_工作流_关闭飞书通知不改变业务成功且不补发(tmp_path):
    notifier = FakeNotifier()
    notifier.enabled = False
    workflow, parts = build_workflow(tmp_path, notifier=notifier)
    result = workflow.run([make_demand()])
    assert result.ok_count == 1
    assert notifier.events == []  # 不发送任何卡片
    item = parts["state"].get_item(parts["run_id"], "rec_1")
    assert item.status == "success" and item.business_done is True
    assert item.notified is True and item.notify_state == "disabled"
    assert parts["state"].pending_notifications() == []


def test_run_daily_按最大数量限制并关闭通知(monkeypatch, tmp_path):
    items = [
        {
            "record_id": f"rec_{index}",
            "created_time": int(datetime.datetime.now().timestamp() * 1000),
            "fields": {"标准编号": [{"text": f"GB/T {index}-2020"}]},
        }
        for index in range(3)
    ]
    feishu = FakeFeishuForRun(items)
    cfg = _patch_run(monkeypatch, tmp_path, feishu, session_cls=FakeSessionForRun)

    class FakeLoginService:
        def __init__(self, session):
            pass

        def ensure_logged_in(self):
            pass

    captured = {}

    class FakeDailyWorkflow:
        def __init__(self, **kwargs):
            captured["kwargs"] = kwargs

        def run(self, demands):
            captured["demands"] = list(demands)
            return TaskResult()

    monkeypatch.setattr(daily_module, "LoginService", FakeLoginService)
    monkeypatch.setattr(daily_module, "DailyWorkflow", FakeDailyWorkflow)
    code = run_daily(
        limit=2,
        notify=False,
        params_snapshot='{"limit": 2, "notify": false}',
        trigger_source="schedule",
        schedule_id="daily",
    )
    assert code == 0
    assert [d.record_id for d in captured["demands"]] == ["rec_0", "rec_1"]
    assert feishu.message.cards == []
    assert captured["kwargs"]["notifier"].enabled is False
    with Database(cfg.database_path) as db:
        row = db.conn.execute("SELECT * FROM runs ORDER BY id DESC").fetchone()
    assert row["trigger_source"] == "schedule"
    assert row["schedule_id"] == "daily"
    assert '"limit": 2' in row["params_snapshot"]


def test_非批量成功流程_关闭通知也标记已处理不补发(tmp_path):
    notifier = FakeNotifier()
    notifier.enabled = False
    workflow, parts = build_workflow(tmp_path, notifier=notifier)
    result = workflow.process(make_demand())
    assert result.status is ItemStatus.SUCCESS
    assert notifier.events == []
    item = parts["state"].get_item(parts["run_id"], "rec_1")
    assert item.status == "success"
    assert item.notified is True and item.notify_state == "disabled"
    assert parts["state"].pending_notifications() == []
