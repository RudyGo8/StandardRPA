"""月度查新工作流测试：假服务 + 临时 SQLite + 本地页面夹具，不访问真实站点。"""

from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook

from app.core.context import ItemStatus, TaskContext
from app.core.database import Database
from app.core.errors import (
    BusinessError,
    OutcomeUnknownError,
    RecordNotFoundError,
)
from app.modules.standard.models import (
    ArchiveResult,
    DownloadResult,
    HostedStandardRow,
    SearchCheck,
    SendOutcome,
    ServiceOutcome,
    StandardInfo,
)
from app.modules.standard.pages.hosted import HostedPage
from app.modules.standard.rules import (
    build_file_identity,
    canonical_std_no,
    classify_search_count,
    monthly_fingerprint,
)
from app.modules.standard.services.hosted_excel import load_abolished_rows
from app.modules.standard.services.notify import NotificationService
from app.modules.standard.services.state import RunStateStore
from app.modules.standard.services.writeback import WritebackService
from app.modules.standard.workflows.common import STAGE_DONE
from app.modules.standard.workflows.monthly_live import (
    MonthlyWorkflow,
    retry_pending_notifications,
)

SOURCE = "GB/T 100-2000"
SOURCE_NAME = "旧标准名称"
REPLACEMENT = "GB/T 100-2020"


def make_row(
    source: str = SOURCE,
    name: str = SOURCE_NAME,
    replacement: str = REPLACEMENT,
    row_number: int = 2,
) -> HostedStandardRow:
    return HostedStandardRow(
        row_number=row_number,
        source_std_no=source,
        source_std_name=name,
        replacement_std_no=replacement,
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

    def monthly_empty_replacement(self, source):
        return self._record("monthly_empty_replacement", source)

    def monthly_multiple(self, replacement):
        return self._record("monthly_multiple", replacement)

    def monthly_not_found(self, source, replacement):
        return self._record("monthly_not_found", source, replacement)

    def monthly_unexpected_service(self, replacement):
        return self._record("monthly_unexpected_service", replacement)

    def monthly_failed(self, source, replacement, exc):
        return self._record("monthly_failed", source, replacement, exc)

    def monthly_failed_unexpected(self, source, replacement, exc):
        return self._record("monthly_failed_unexpected", source, replacement, exc)

    def monthly_needs_review(self, source, replacement, reason):
        return self._record("monthly_needs_review", source, replacement, reason)

    def monthly_completed(self, source, replacement):
        return self._record("monthly_completed", source, replacement)


class FakeSearch:
    def __init__(self, count: int = 1, error: Exception | None = None) -> None:
        self.count = count
        self.error = error
        self.prepared = 0
        self.clicked = 0

    def prepare(self):
        if self.error is not None:
            raise self.error
        self.prepared += 1

    def check(self, std_no):
        return SearchCheck(outcome=classify_search_count(self.count), count=self.count)

    def click_service(self):
        self.clicked += 1


class FakeOrdering:
    def __init__(self, outcome: ServiceOutcome = ServiceOutcome.ADDED) -> None:
        self.outcome = outcome
        self.ordered: list[str] = []
        self.goto_count = 0

    def wait_service_outcome(self):
        return self.outcome

    def order(self, std_no):
        self.ordered.append(std_no)

    def goto_request_records(self):
        self.goto_count += 1


class FakeDownloads:
    def __init__(
        self,
        downloads_dir: Path,
        error: Exception | None = None,
        info: StandardInfo | None = None,
    ) -> None:
        self.downloads_dir = downloads_dir
        self.error = error
        self.info = info or StandardInfo(
            std_no="GB/T 100-2020", std_name="新标准中文名称"
        )
        self.calls: list[str] = []
        self.find_calls: list[str] = []
        self.find_result: StandardInfo | None = None
        self.last_path: Path | None = None

    def fetch(self, std_no):
        self.calls.append(std_no)
        if self.error is not None:
            raise self.error
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        path = (
            self.downloads_dir
            / f"{self.info.std_no.replace('/', '_')}{self.info.std_name}.pdf"
        )
        path.write_bytes(b"%PDF-1.4 " + std_no.encode("utf-8"))
        self.last_path = path
        return DownloadResult(info=self.info, path=path)

    def find_record(self, std_no, timeout_s=5):
        self.find_calls.append(std_no)
        return self.find_result


class FakeArchive:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.upload_calls: list[Path] = []
        self.move_calls: list[str] = []
        self.wait_calls: list[str] = []

    def create_folder(self) -> str:
        return f"folder_{len(self.upload_calls) + 1}"

    def find_uploaded_file(self, folder_token, file_name):
        return None

    def upload(self, pdf_path, folder_token):
        self.upload_calls.append(pdf_path)
        if self.error is not None:
            raise self.error
        return f"file_{len(self.upload_calls)}"

    def move(self, file_token):
        self.move_calls.append(file_token)
        return f"task_{len(self.move_calls)}"

    def wait_move(self, task_id, folder_token=""):
        self.wait_calls.append(task_id)
        node = f"wiki_{len(self.wait_calls)}"
        return ArchiveResult(
            wiki_url=f"https://aimagene.feishu.cn/wiki/{node}",
            node_token=node,
            folder_token=folder_token,
        )

    def find_existing(self, file_name):
        return None


class FakeWriteback:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[dict] = []

    def record_monthly_result(
        self, source_std_no, source_std_name, replacement_std_no, wiki_url
    ):
        self.calls.append(
            {
                "source_std_no": source_std_no,
                "source_std_name": source_std_name,
                "replacement_std_no": replacement_std_no,
                "wiki_url": wiki_url,
            }
        )
        if self.error is not None:
            raise self.error


class FakeHosted:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.deleted: list[str] = []

    def delete_managed(self, std_no: str) -> None:
        self.deleted.append(std_no)
        if self.error is not None:
            raise self.error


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
    hosted: FakeHosted | None = None,
    state: RunStateStore | None = None,
    run_id: int | None = None,
    recovery=None,
) -> tuple[MonthlyWorkflow, dict]:
    downloads_dir = tmp_path / "downloads"
    parts = {
        "notifier": notifier or FakeNotifier(),
        "search": search or FakeSearch(),
        "ordering": ordering or FakeOrdering(),
        "downloads": downloads or FakeDownloads(downloads_dir),
        "archive": archive or FakeArchive(),
        "writeback": writeback or FakeWriteback(),
        "hosted": hosted or FakeHosted(),
    }
    db = None
    if dry_run:
        state = None
        run_id = None
    elif state is None:
        db = Database(tmp_path / "state.db")
        state = RunStateStore(db)
        run_id = state.begin_run(task_name="monthly", headless=True)
    elif run_id is None:
        run_id = state.begin_run(task_name="monthly", headless=True)
    workflow = MonthlyWorkflow(
        context=TaskContext(dry_run=dry_run, task_name="monthly"),
        notifier=parts["notifier"],
        search=parts["search"],
        ordering=parts["ordering"],
        downloads=parts["downloads"],
        archive=parts["archive"],
        writeback=parts["writeback"],
        hosted=parts["hosted"],
        state=state,
        run_id=run_id,
        recovery=recovery,
    )
    parts.update(
        {"state": state, "run_id": run_id, "db": db, "downloads_dir": downloads_dir}
    )
    return workflow, parts


def test_代替标准号为空告警并跳过(tmp_path):
    notifier = FakeNotifier()
    workflow, parts = build_workflow(tmp_path, notifier=notifier)
    result = workflow.process(make_row(replacement=""))
    assert result.status is ItemStatus.FAILED
    assert result.error == "代替标准号为空"
    assert notifier.events == [("monthly_empty_replacement", (SOURCE,))]
    assert parts["search"].prepared == 0
    assert parts["hosted"].deleted == []
    item = parts["state"].get_item(parts["run_id"], SOURCE)
    assert item is not None and item.status == "failed"


def test_检索无结果发送月度检索不到通知且不删除(tmp_path):
    notifier = FakeNotifier()
    search = FakeSearch(count=0)
    workflow, parts = build_workflow(tmp_path, notifier=notifier, search=search)
    result = workflow.process(make_row())
    assert result.status is ItemStatus.FAILED
    assert result.error == "标准检索不到"
    assert search.clicked == 0
    assert notifier.events == [("monthly_not_found", (SOURCE, REPLACEMENT))]
    assert parts["hosted"].deleted == []


def test_检索多个服务发送月度告警且不删除(tmp_path):
    notifier = FakeNotifier()
    search = FakeSearch(count=2)
    workflow, parts = build_workflow(tmp_path, notifier=notifier, search=search)
    result = workflow.process(make_row())
    assert result.status is ItemStatus.FAILED
    assert notifier.events == [("monthly_multiple", (REPLACEMENT,))]
    assert parts["ordering"].ordered == []
    assert parts["hosted"].deleted == []


def test_正常月度流程_下单下载归档回写删除并通知(tmp_path):
    notifier = FakeNotifier()
    workflow, parts = build_workflow(tmp_path, notifier=notifier)
    result = workflow.process(make_row())
    assert result.status is ItemStatus.SUCCESS
    assert result.business_done is True
    assert result.notified is True
    assert parts["ordering"].ordered == [REPLACEMENT]
    assert parts["downloads"].calls == [REPLACEMENT]
    assert parts["archive"].upload_calls == [parts["downloads"].last_path]
    assert parts["writeback"].calls == [
        {
            "source_std_no": SOURCE,
            "source_std_name": SOURCE_NAME,
            "replacement_std_no": REPLACEMENT,
            "wiki_url": "https://aimagene.feishu.cn/wiki/wiki_1",
        }
    ]
    assert parts["hosted"].deleted == [SOURCE]
    assert notifier.events == [("monthly_completed", (SOURCE, REPLACEMENT))]
    item = parts["state"].get_item(parts["run_id"], SOURCE)
    assert item is not None
    assert item.stage == STAGE_DONE
    assert item.business_done is True
    assert item.notified is True
    assert item.notify_state == "sent"
    archive = parts["state"].get_archive(build_file_identity(REPLACEMENT))
    assert archive is not None and archive.status == "archived"


def test_已在索取列表跳过下单但仍下载并删除(tmp_path):
    ordering = FakeOrdering(outcome=ServiceOutcome.REQUESTED)
    workflow, parts = build_workflow(tmp_path, ordering=ordering)
    result = workflow.process(make_row())
    assert result.status is ItemStatus.SUCCESS
    assert ordering.ordered == []
    assert parts["downloads"].calls == [REPLACEMENT]
    assert parts["hosted"].deleted == [SOURCE]


def test_点击服务提示未知告警并失败(tmp_path):
    notifier = FakeNotifier()
    ordering = FakeOrdering(outcome=ServiceOutcome.UNKNOWN)
    workflow, parts = build_workflow(tmp_path, notifier=notifier, ordering=ordering)
    result = workflow.process(make_row())
    assert result.status is ItemStatus.FAILED
    assert result.error == "点击服务后未出现预期提示"
    assert notifier.events == [("monthly_unexpected_service", (REPLACEMENT,))]
    assert parts["downloads"].calls == []
    assert parts["hosted"].deleted == []


def test_索取记录未找到发送月度检索不到通知(tmp_path):
    notifier = FakeNotifier()
    downloads = FakeDownloads(
        tmp_path / "downloads", error=RecordNotFoundError("等待超时")
    )
    workflow, parts = build_workflow(tmp_path, notifier=notifier, downloads=downloads)
    result = workflow.process(make_row())
    assert result.status is ItemStatus.FAILED
    assert result.error == "标准检索不到"
    assert notifier.events == [("monthly_not_found", (SOURCE, REPLACEMENT))]
    assert parts["hosted"].deleted == []
    assert parts["writeback"].calls == []


def test_dry_run只读检索不产生副作用(tmp_path):
    search = FakeSearch(count=1)
    workflow, parts = build_workflow(tmp_path, dry_run=True, search=search)
    result = workflow.run([make_row()])
    assert result.skip_count == 1
    assert search.prepared == 1
    assert search.clicked == 0
    assert parts["ordering"].ordered == []
    assert parts["downloads"].calls == []
    assert parts["archive"].upload_calls == []
    assert parts["writeback"].calls == []
    assert parts["hosted"].deleted == []
    assert parts["state"] is None


def test_dry_run检索异常告警且不调用通知服务(tmp_path):
    notifier = FakeNotifier()
    search = FakeSearch(count=0)
    workflow, parts = build_workflow(
        tmp_path, dry_run=True, notifier=notifier, search=search
    )
    result = workflow.run([make_row()])
    assert result.fail_count == 1
    assert notifier.events == [("monthly_not_found", (SOURCE, REPLACEMENT))]
    assert parts["state"] is None


def test_已完成记录幂等跳过且不重复删除(tmp_path):
    db = Database(tmp_path / "state.db")
    state = RunStateStore(db)
    run1 = state.begin_run(task_name="monthly", headless=True)
    fingerprint = monthly_fingerprint(SOURCE, SOURCE_NAME, REPLACEMENT)
    state.ensure_record(
        run1,
        SOURCE,
        REPLACEMENT,
        canonical_std_no(REPLACEMENT),
        SOURCE_NAME,
        fingerprint,
    )
    state.advance_item(
        run1,
        SOURCE,
        STAGE_DONE,
        status="success",
        business_done=True,
        notified=1,
        notify_state="sent",
        info_std_no=REPLACEMENT,
        info_std_name="新标准中文名称",
        wiki_url="https://aimagene.feishu.cn/wiki/old",
    )
    state.finish_run(run1, "completed")
    workflow, parts = build_workflow(tmp_path, state=state)
    result = workflow.process(make_row())
    assert result.status is ItemStatus.SUCCESS
    assert parts["downloads"].calls == []
    assert parts["writeback"].calls == []
    assert parts["hosted"].deleted == []
    current = state.get_item(parts["run_id"], SOURCE)
    assert current is not None and current.stage == STAGE_DONE


def test_历史月度待补发通知仅补发月度任务(tmp_path):
    db = Database(tmp_path / "state.db")
    state = RunStateStore(db)
    run_monthly = state.begin_run(task_name="monthly", headless=True)
    fp = monthly_fingerprint(SOURCE, SOURCE_NAME, REPLACEMENT)
    state.ensure_record(
        run_monthly,
        SOURCE,
        REPLACEMENT,
        canonical_std_no(REPLACEMENT),
        SOURCE_NAME,
        fp,
    )
    state.advance_item(
        run_monthly,
        SOURCE,
        STAGE_DONE,
        status="success",
        business_done=True,
        notified=0,
        notify_state="failed",
    )
    state.finish_run(run_monthly, "completed")
    run_daily = state.begin_run(task_name="daily", headless=True)
    daily_fp = "daily-fp"
    state.ensure_record(
        run_daily, "rec_daily", "GB/T 9-2020", "GB/T9-2020", "日常", daily_fp
    )
    state.advance_item(
        run_daily,
        "rec_daily",
        STAGE_DONE,
        status="success",
        business_done=True,
        notified=0,
        notify_state="failed",
    )
    state.finish_run(run_daily, "completed")
    notifier = FakeNotifier()
    run2 = state.begin_run(task_name="monthly", headless=True)
    assert retry_pending_notifications(state, run2, notifier) == 1
    assert notifier.events == [("monthly_completed", (SOURCE, REPLACEMENT))]
    assert state.get_item(run_monthly, SOURCE).notified is True
    assert state.get_item(run_daily, "rec_daily").notified is False


def test_删除托管失败进入失败状态不通知成功(tmp_path):
    notifier = FakeNotifier()
    hosted = FakeHosted(error=BusinessError("删除失败"))
    workflow, parts = build_workflow(tmp_path, notifier=notifier, hosted=hosted)
    result = workflow.process(make_row())
    assert result.status is ItemStatus.FAILED
    assert notifier.events == [] or notifier.events[0][0] != "monthly_completed"
    item = parts["state"].get_item(parts["run_id"], SOURCE)
    assert item is not None and item.business_done is False
    assert item.status == "failed"


def test_归档结果未知进入待人工核验不重复执行(tmp_path):
    notifier = FakeNotifier()
    archive = FakeArchive(error=OutcomeUnknownError("上传响应丢失"))
    workflow, parts = build_workflow(tmp_path, notifier=notifier, archive=archive)
    result = workflow.process(make_row())
    assert result.status is ItemStatus.NEEDS_REVIEW
    assert notifier.events[0][0] == "monthly_needs_review"
    assert parts["hosted"].deleted == []
    assert parts["writeback"].calls == []


def test_重复源标准编号只处理首条(tmp_path):
    workflow, parts = build_workflow(tmp_path)
    result = workflow.run([make_row(), make_row(row_number=3)])
    assert result.ok_count == 1
    assert result.skip_count == 1
    assert len(parts["downloads"].calls) == 1


def test_托管导出Excel仅返回作废行(tmp_path):
    path = tmp_path / "hosted.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(["序号", "标准名称", "C", "D", "E", "F", "状态", "代替标准号"])
    ws.append(["GB/T 1-2000", "旧标准一", "", "", "", "", "作废", REPLACEMENT])
    ws.append(["GB/T 2-2000", "现行标准", "", "", "", "", "现行", "GB/T 2-2020"])
    ws.append(["GB/T 3-2000", "无代替", "", "", "", "", "作废", None])
    wb.save(path)
    rows = load_abolished_rows(path)
    assert rows == [
        HostedStandardRow(2, "GB/T 1-2000", "旧标准一", REPLACEMENT),
        HostedStandardRow(4, "GB/T 3-2000", "无代替", ""),
    ]


def test_托管导出SpreadsheetML_XML仅返回作废行(tmp_path):
    path = tmp_path / "hosted.xml"
    path.write_text(
        """<?xml version="1.0"?>
<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet"
 xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet">
 <Worksheet ss:Name="标准托管1">
  <Table>
   <Row><Cell><Data ss:Type="String">标准编号</Data></Cell><Cell><Data ss:Type="String">中文名称</Data></Cell></Row>
   <Row>
    <Cell><Data ss:Type="String">GB/T 1-2000</Data></Cell>
    <Cell><Data ss:Type="String">旧标准一</Data></Cell>
    <Cell><Data ss:Type="String">Old One</Data></Cell>
    <Cell><Data ss:Type="String"> </Data></Cell>
    <Cell><Data ss:Type="String"> </Data></Cell>
    <Cell><Data ss:Type="String">1</Data></Cell>
    <Cell><Data ss:Type="String">作废</Data></Cell>
    <Cell><Data ss:Type="String">GB/T 1-2020</Data></Cell>
    <Cell><Data ss:Type="String"> </Data></Cell>
    <Cell><Data ss:Type="String">未托管</Data></Cell>
   </Row>
   <Row>
    <Cell><Data ss:Type="String">GB/T 2-2000</Data></Cell>
    <Cell><Data ss:Type="String">现行标准</Data></Cell>
    <Cell><Data ss:Type="String">Current</Data></Cell>
    <Cell><Data ss:Type="String"> </Data></Cell>
    <Cell><Data ss:Type="String"> </Data></Cell>
    <Cell><Data ss:Type="String">2</Data></Cell>
    <Cell><Data ss:Type="String">现行有效</Data></Cell>
    <Cell><Data ss:Type="String"> </Data></Cell>
    <Cell><Data ss:Type="String"> </Data></Cell>
    <Cell><Data ss:Type="String">已托管</Data></Cell>
   </Row>
   <Row>
    <Cell><Data ss:Type="String">GB/T 3-2000</Data></Cell>
    <Cell><Data ss:Type="String">无代替</Data></Cell>
    <Cell><Data ss:Type="String">No Replacement</Data></Cell>
    <Cell><Data ss:Type="String"> </Data></Cell>
    <Cell><Data ss:Type="String"> </Data></Cell>
    <Cell><Data ss:Type="String">3</Data></Cell>
    <Cell><Data ss:Type="String">作废</Data></Cell>
    <Cell><Data ss:Type="String"> </Data></Cell>
    <Cell><Data ss:Type="String"> </Data></Cell>
    <Cell><Data ss:Type="String">已托管</Data></Cell>
   </Row>
  </Table>
 </Worksheet>
</Workbook>""",
        encoding="utf-8",
    )
    rows = load_abolished_rows(path)
    assert rows == [
        HostedStandardRow(2, "GB/T 1-2000", "旧标准一", "GB/T 1-2020"),
        HostedStandardRow(4, "GB/T 3-2000", "无代替", ""),
    ]


def test_飞书回写更新与新增口径():
    class FakeBitable:
        def __init__(self, results):
            self.results = list(results)
            self.search_calls = []
            self.updates = []
            self.creates = []

        def search_records(self, table_id, conditions):
            self.search_calls.append((table_id, conditions))
            return self.results.pop(0)

        def update_record(self, table_id, record_id, fields):
            self.updates.append((table_id, record_id, fields))

        def create_record(self, table_id, fields):
            self.creates.append((table_id, fields))

    bitable = FakeBitable([[{"record_id": "rec_old"}]])
    service = WritebackService(bitable, "tbl_demand", "tbl_library")
    service.record_monthly_result(SOURCE, SOURCE_NAME, REPLACEMENT, "https://wiki/1")
    assert bitable.updates == [
        (
            "tbl_library",
            "rec_old",
            {
                "标准编号": REPLACEMENT,
                "文本链接": {"text": REPLACEMENT, "link": "https://wiki/1"},
            },
        )
    ]
    assert bitable.creates == []

    bitable2 = FakeBitable([[], []])
    service2 = WritebackService(bitable2, "tbl_demand", "tbl_library")
    service2.record_monthly_result(SOURCE, SOURCE_NAME, REPLACEMENT, "https://wiki/2")
    assert bitable2.creates == [
        (
            "tbl_library",
            {
                "标准编号": REPLACEMENT,
                "文本链接": {"text": REPLACEMENT, "link": "https://wiki/2"},
                "标准名称": SOURCE_NAME,
            },
        )
    ]

    bitable3 = FakeBitable([[], [{"record_id": "rec_new"}]])
    service3 = WritebackService(bitable3, "tbl_demand", "tbl_library")
    service3.record_monthly_result(SOURCE, SOURCE_NAME, REPLACEMENT, "https://wiki/3")
    assert bitable3.updates[0][1] == "rec_new"
    assert bitable3.creates == []


def test_月度通知文案与原RPA对齐():
    class FakeMessage:
        def __init__(self):
            self.texts = []

        def send_text(self, text):
            self.texts.append(text)

    message = FakeMessage()
    notifier = NotificationService(message)
    notifier.monthly_login_failed()
    notifier.monthly_empty_replacement("GB/T 1-2000")
    notifier.monthly_multiple("GB/T 1-2020")
    notifier.monthly_not_found("GB/T 1-2000", "GB/T 1-2020")
    notifier.monthly_completed("GB/T 1-2000", "GB/T 1-2020")
    assert message.texts == [
        "外部国行标准登录验证码AI识别失败，请重人工执行验证！",
        "源标准编号GB/T 1-2000已作废，代替标准号为空，请注意排查！",
        "月度标准号为 GB/T 1-2020 标准检索到多个服务，请人工审查执行！",
        "源标准号GB/T 1-2000的代替标准号为GB/T 1-2020 标准检索不到，请及时处理",
        "月度标准查新-源标准号为GB/T 1-2000的代替标准号GB/T 1-2020检索完成并上传知识库，请及时关注！",
    ]


def test_hosted_page本地夹具_导出并删除托管标准(page, fixture_uri, tmp_path):
    page.goto(fixture_uri("site/frameset_hosted.html"))
    hosted = HostedPage(page)
    hosted.open_managed()
    exported = hosted.download_export(
        tmp_path, "托管信息20261222_10_00_00", timeout_ms=5000
    )
    assert exported.name == "托管信息20261222_10_00_00.xlsx"
    assert exported.read_bytes() == b"dummy-xlsx"
    assert hosted._row_checkbox(SOURCE, timeout_ms=3000) is not None
    hosted.delete_managed(SOURCE)
    assert hosted._row_checkbox(SOURCE, timeout_ms=500) is None
    hosted._fill_and_search(REPLACEMENT)
    assert hosted._row_checkbox(REPLACEMENT, timeout_ms=2000) is not None
