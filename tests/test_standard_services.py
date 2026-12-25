"""标准查新业务服务测试（使用假页面/假适配器，不触达外部系统）。"""

from __future__ import annotations

import datetime
import time

import pytest

from app.core.errors import BusinessError, OutcomeUnknownError, RecordNotFoundError
from app.modules.standard.models import (
    SearchOutcome,
    SendOutcome,
    ServiceOutcome,
    StandardInfo,
)
from app.modules.standard.services import login as login_module
from app.modules.standard.services.demands import DemandService
from app.modules.standard.services.download import DownloadService
from app.modules.standard.services.login import LoginService
from app.modules.standard.services.notify import NotificationService
from app.modules.standard.services.ordering import OrderService
from app.modules.standard.services.search import SearchService
from app.modules.standard.services.writeback import WritebackService


class FakeBitable:
    def __init__(self, search_results: list[list[dict]] | None = None) -> None:
        self.search_results = list(search_results or [])
        self.searched: list[tuple] = []
        self.created: list[tuple] = []
        self.updated: list[tuple] = []

    def search_records(self, table_id, conditions):
        self.searched.append((table_id, conditions))
        return self.search_results.pop(0) if self.search_results else []

    def create_record(self, table_id, fields):
        self.created.append((table_id, fields))
        return {"code": 0}

    def update_record(self, table_id, record_id, fields):
        self.updated.append((table_id, record_id, fields))
        return {"code": 0}


def test_pending_demands_跳过已归档和明天以后提交的记录():
    items = [
        {
            "record_id": "r_empty",
            "created_time": 1795000000000,
            "fields": {
                "标准编号": [{"text": "GB 1", "type": "text"}],
                "标准名称": [{"text": "名称1", "type": "text"}],
            },
        },
        {
            "record_id": "r_linked",
            "created_time": 1795000000000,
            "fields": {
                "标准编号": [{"text": "GB 2"}],
                "标准链接": {"type": 15, "value": [{"link": "https://x"}]},
            },
        },
        {
            "record_id": "r_future",
            "created_time": 4102444800000,  # 2100-01-01
            "fields": {"标准编号": [{"text": "GB 3"}]},
        },
    ]
    bitable = FakeBitable([items])
    demands = DemandService(bitable, "tbl_demand").pending_demands()
    assert [demand.record_id for demand in demands] == ["r_empty"]
    assert demands[0].std_no == "GB 1"
    assert demands[0].std_name == "名称1"
    table_id, conditions = bitable.searched[0]
    assert table_id == "tbl_demand"
    assert [condition["field_name"] for condition in conditions] == [
        "提交时间",
        "是否完成",
    ]


def test_pending_demands_按提交时间排序():
    items = [
        {
            "record_id": "r_late",
            "created_time": 1795000000000,
            "fields": {"提交时间": 1795000000000, "标准编号": [{"text": "GB 2"}]},
        },
        {
            "record_id": "r_early",
            "created_time": 1795000000000,
            "fields": {"提交时间": 1794900000000, "标准编号": [{"text": "GB 1"}]},
        },
    ]
    demands = DemandService(FakeBitable([items]), "tbl_demand").pending_demands()
    assert [demand.record_id for demand in demands] == ["r_early", "r_late"]


def test_pending_demands_指定日期范围含首尾():
    def ms(dt: datetime.datetime) -> int:
        return int(dt.timestamp() * 1000)

    items = [
        {
            "record_id": "r_before",
            "fields": {
                "提交时间": ms(datetime.datetime(2026, 12, 16, 23, 59, 59)),
                "标准编号": [{"text": "GB 0"}],
            },
        },
        {
            "record_id": "r_start",
            "fields": {
                "提交时间": ms(datetime.datetime(2026, 12, 17, 0, 0, 0)),
                "标准编号": [{"text": "GB 1"}],
            },
        },
        {
            "record_id": "r_end",
            "fields": {
                "提交时间": ms(datetime.datetime(2026, 12, 21, 23, 59, 59)),
                "标准编号": [{"text": "GB 2"}],
            },
        },
        {
            "record_id": "r_after",
            "fields": {
                "提交时间": ms(datetime.datetime(2026, 12, 22, 0, 0, 0)),
                "标准编号": [{"text": "GB 3"}],
            },
        },
    ]
    bitable = FakeBitable([items])
    demands = DemandService(bitable, "tbl_demand").pending_demands(
        start_date=datetime.date(2026, 12, 17),
        end_date=datetime.date(2026, 12, 21),
    )
    assert [demand.record_id for demand in demands] == ["r_start", "r_end"]
    # 自定义日期范围只按「是否完成」服务端过滤，日期边界在客户端精确判断
    assert [condition["field_name"] for condition in bitable.searched[0][1]] == [
        "是否完成"
    ]


def test_pending_demands_结束日期早于开始日期报错():
    service = DemandService(FakeBitable(), "tbl_demand")
    with pytest.raises(BusinessError, match="结束日期"):
        service.pending_demands(
            start_date=datetime.date(2026, 12, 21),
            end_date=datetime.date(2026, 12, 17),
        )


def test_upsert_library_record_按原始编号命中则更新():
    bitable = FakeBitable([[{"record_id": "rec_old"}]])
    service = WritebackService(
        bitable, demand_table_id="tbl_demand", library_table_id="tbl_library"
    )
    service.upsert_library_record(
        lookup_std_no="GB/T 1-2020",
        std_no="GB/T 1-2020",
        std_name="标准名称",
        link_url="https://aimagene.feishu.cn/wiki/wiki1",
    )
    assert bitable.searched == [
        (
            "tbl_library",
            [{"field_name": "标准编号", "operator": "is", "value": ["GB/T 1-2020"]}],
        )
    ]
    assert bitable.created == []
    assert bitable.updated == [
        (
            "tbl_library",
            "rec_old",
            {
                "标准编号": "GB/T 1-2020",
                "文本链接": {
                    "text": "GB/T 1-2020标准名称",
                    "link": "https://aimagene.feishu.cn/wiki/wiki1",
                },
            },
        )
    ]


def test_upsert_library_record_未命中则新增带标准名称():
    bitable = FakeBitable([[], []])
    service = WritebackService(
        bitable, demand_table_id="tbl_demand", library_table_id="tbl_library"
    )
    service.upsert_library_record(
        lookup_std_no="旧编号",
        std_no="GB/T 2-2020",
        std_name="新名称",
        link_url="https://aimagene.feishu.cn/wiki/wiki2",
    )
    # 先按原始编号查，再按信息网编号查，均未命中才新增
    assert len(bitable.searched) == 2
    assert bitable.updated == []
    assert bitable.created == [
        (
            "tbl_library",
            {
                "标准编号": "GB/T 2-2020",
                "文本链接": {
                    "text": "GB/T 2-2020新名称",
                    "link": "https://aimagene.feishu.cn/wiki/wiki2",
                },
                "标准名称": "新名称",
            },
        )
    ]


def test_upsert_library_record_按信息网编号命中也可更新():
    bitable = FakeBitable([[], [{"record_id": "rec_updated"}]])
    service = WritebackService(
        bitable, demand_table_id="tbl_demand", library_table_id="tbl_library"
    )
    service.upsert_library_record(
        lookup_std_no="旧编号",
        std_no="GB/T 2-2020",
        std_name="新名称",
        link_url="https://aimagene.feishu.cn/wiki/wiki2",
    )
    assert len(bitable.searched) == 2
    assert bitable.created == []
    assert bitable.updated[0][:2] == ("tbl_library", "rec_updated")


def test_record_result_回写检索表并标记需求完成():
    bitable = FakeBitable([[], []])
    service = WritebackService(
        bitable, demand_table_id="tbl_demand", library_table_id="tbl_library"
    )
    info = StandardInfo(std_no="GB/T 2-2020", std_name="新名称")
    service.record_result(
        record_id="rec_d",
        lookup_std_no="旧编号",
        info=info,
        wiki_url="https://aimagene.feishu.cn/wiki/wiki2",
    )
    assert len(bitable.created) == 1
    assert bitable.updated == [
        (
            "tbl_demand",
            "rec_d",
            {"标准编号": "GB/T 2-2020", "标准名称": "新名称", "是否完成": "是"},
        )
    ]


class FakeCart:
    def __init__(self, dialog_texts=None, continue_visible: bool = False) -> None:
        self.dialog_texts = list(dialog_texts or [])
        self.continue_visible = continue_visible
        self.waits = 0
        self.ordered: list[str] = []
        self.order_indexes: list[int | None] = []
        self.goto_count = 0

    def dialog_text(self):
        return self.dialog_texts.pop(0) if self.dialog_texts else ""

    def continue_search_visible(self):
        return self.continue_visible

    def wait_ms(self, ms):
        self.waits += 1

    def order(self, std_no, index=None):
        self.ordered.append(std_no)
        self.order_indexes.append(index)

    def goto_request_records(self):
        self.goto_count += 1


def test_wait_service_outcome_已加入购物车():
    cart = FakeCart(dialog_texts=["", "已加入购物车"])
    service = OrderService(cart, timeout_s=1)
    assert service.wait_service_outcome() is ServiceOutcome.ADDED
    assert cart.waits == 1


def test_wait_service_outcome_已在索取列表():
    cart = FakeCart(dialog_texts=["", "标准已在标准索取列表"])
    assert OrderService(cart, timeout_s=1).wait_service_outcome() is (
        ServiceOutcome.REQUESTED
    )


def test_wait_service_outcome_超时返回UNKNOWN():
    cart = FakeCart()
    assert OrderService(cart, timeout_s=0).wait_service_outcome() is (
        ServiceOutcome.UNKNOWN
    )


def test_order_service_委托页面操作():
    cart = FakeCart()
    service = OrderService(cart)
    service.order("GB 1", index=2)
    service.goto_request_records()
    assert cart.ordered == ["GB 1"]
    assert cart.order_indexes == [2]
    assert cart.goto_count == 1


class FakeSearchPage:
    def __init__(self, rows: list[str], names: list[str] | None = None) -> None:
        self.rows = list(rows)
        self.names = list(names or [])
        self.prepared = 0
        self.clicked: list[int | None] = []
        self.keywords: list[str] = []

    def open_advanced(self):
        self.prepared += 1

    def ensure_filters(self):
        self.prepared += 1

    def search_rows(self, std_no):
        self.keywords.append(std_no)
        return list(self.rows)

    def search_rows_with_names(self, std_no):
        self.keywords.append(std_no)
        return [
            (row, self.names[index] if index < len(self.names) else "")
            for index, row in enumerate(self.rows)
        ]

    def click_service(self, index=None):
        self.clicked.append(index)


def test_search_service_判定结果数量():
    page = FakeSearchPage(["现行 GB/T 19994-2026 自行车通用技术要求"])
    service = SearchService(page)
    service.prepare()
    check = service.check("GB/T 19994-2026")
    assert page.prepared == 2
    assert check.outcome is SearchOutcome.UNIQUE
    assert check.count == 1
    assert check.selected_index is None
    assert page.keywords == ["GB/T 19994-2026"]
    service.click_service()
    assert page.clicked == [None]


def test_search_service_多条结果精确匹配唯一选中该行():
    page = FakeSearchPage(
        [
            "1 BS EN ISO 20567-1-2017 Paints 现行 服务",
            "2 EN ISO 20567-1-2017 Paints 现行 服务",
            "3 DIN EN ISO 20567-1-2017 Paints 现行 服务",
            "4 ISO 20567-1-2017 Paints 现行 服务",
        ]
    )
    service = SearchService(page)
    check = service.check("ISO 20567-1-2017")
    assert check.outcome is SearchOutcome.MATCHED
    assert check.count == 4
    assert check.selected_index == 3
    service.click_service(check.selected_index)
    assert page.clicked == [3]


def test_search_service_多条结果按标准名称前缀辅助选中():
    page = FakeSearchPage(
        [
            "13 AS/NZS 61558.1-2008 Safety of Power Transformers 现行 服务",
            "14 BS EN IEC 61558-2-23-2025 变压器 现行 0 服务",
        ],
        names=[
            "Safety of Power Transformers",
            "变压器、电抗器、电源单元及其组合的安全性\n"
            "Safety of transformers, reactors, power supply units and "
            "combinations thereof - Particular requirements and tests",
        ],
    )
    service = SearchService(page)
    check = service.check(
        "IEC 61558",
        std_name="Safety of transformers, reactors, power supply units and combinations thereof",
    )
    assert check.outcome is SearchOutcome.MATCHED
    assert check.selected_index == 1
    assert check.matched_by == "standard_name"
    service.click_service(check.selected_index)
    assert page.clicked == [1]


def test_search_service_多条结果无唯一精确匹配判multiple():
    page = FakeSearchPage(
        [
            "1 BS EN ISO 20567-1-2017 Paints 现行 服务",
            "2 EN ISO 20567-1-2017 Paints 现行 服务",
        ]
    )
    check = SearchService(page).check("ISO 20567-1-2017")
    assert check.outcome is SearchOutcome.MULTIPLE
    assert check.count == 2
    assert check.selected_index is None


def test_search_page_读取标准名称辅助列(page, fixture_uri):
    from app.modules.standard.pages.search import SearchPage

    page.goto(fixture_uri("site/frameset_search_single.html"))
    frame = page.frame(name="mainFrame")
    assert frame is not None
    frame.wait_for_selector("#searchButton1")
    search_page = SearchPage(page)
    search_page.ensure_filters()
    rows = search_page.search_rows_with_names("GB/T 19994-2026")
    assert len(rows) == 1
    raw, name = rows[0]
    assert "GB/T 19994-2026" in raw
    assert name == "自行车通用技术要求"


class FakeDetail:
    def __init__(
        self,
        responses=None,
        persistent_records=None,
        download_error: Exception | None = None,
        page_count: int | None = None,
    ) -> None:
        self.responses = list(responses or [])
        self.persistent_records = list(persistent_records or [])
        self.page_count = page_count
        self.submitted: list[str] = []
        self.ready_timeouts: list[int] = []
        self.download_calls: list[tuple] = []
        self.download_error = download_error

    def submit_query(self, std_no):
        self.submitted.append(std_no)

    def read_records(self):
        if self.responses:
            return self.responses.pop(0)
        return self.persistent_records

    def wait_ms(self, ms):
        time.sleep(0.001)

    def page_count_for(self, std_no):
        return self.page_count

    def wait_download_ready(self, timeout_s):
        self.ready_timeouts.append(timeout_s)

    def download(self, folder, filename):
        self.download_calls.append((folder, filename))
        if self.download_error is not None:
            raise self.download_error
        return folder / filename


def test_download_service_查询并下载(tmp_path):
    info = StandardInfo("GB/T 19994-2026", "自行车通用技术要求")
    detail = FakeDetail(
        responses=[
            [],
            [StandardInfo("GB/T 3768-2017", "其他标准")],
            [StandardInfo("GB/T 3768-2017", "其他标准"), info],
        ]
    )
    service = DownloadService(
        detail, tmp_path, record_wait_timeout_s=1, download_timeout_s=180
    )
    result = service.fetch("GB/T 19994-2026")
    assert result.info == info
    assert result.path == tmp_path / "GB/T 19994-2026自行车通用技术要求.pdf"
    assert detail.submitted == ["GB/T 19994-2026"]
    assert detail.ready_timeouts == [180]
    assert detail.download_calls == [
        (tmp_path, "GB/T 19994-2026自行车通用技术要求.pdf")
    ]


def test_download_service_匹配非首行记录(tmp_path):
    info = StandardInfo("GB/T 19994-2026", "自行车通用技术要求")
    detail = FakeDetail(responses=[[StandardInfo("GB/T 3768-2017", "其他标准"), info]])
    service = DownloadService(
        detail, tmp_path, record_wait_timeout_s=1, download_timeout_s=180
    )
    result = service.fetch("GB/T 19994-2026")
    assert result.info == info


def test_download_service_标准编号不匹配超时报错(tmp_path):
    mismatched = StandardInfo("GB/T 3768-2017", "其他标准")
    detail = FakeDetail(persistent_records=[mismatched])
    service = DownloadService(
        detail, tmp_path, record_wait_timeout_s=0.02, download_timeout_s=180
    )
    with pytest.raises(BusinessError, match="等待标准「GB/T 19994-2026」出现超时"):
        service.fetch("GB/T 19994-2026")
    assert detail.ready_timeouts == []


def test_download_service_下载失败抛错(tmp_path):
    info = StandardInfo("GB/T 19994-2026", "自行车通用技术要求")
    detail = FakeDetail(responses=[[info]], download_error=BusinessError("下载失败"))
    service = DownloadService(
        detail, tmp_path, record_wait_timeout_s=1, download_timeout_s=180
    )
    with pytest.raises(BusinessError, match="下载失败"):
        service.fetch("GB/T 19994-2026")


def test_download_service_标准页数为0视为无文件(tmp_path):
    info = StandardInfo("JB/T 8828-2025", "切削加工件 通用技术要求")
    detail = FakeDetail(responses=[[info]], page_count=0)
    service = DownloadService(
        detail, tmp_path, record_wait_timeout_s=1, download_timeout_s=180
    )
    with pytest.raises(RecordNotFoundError, match="标准页数为 0"):
        service.fetch("JB/T 8828-2025")
    assert detail.ready_timeouts == []


def test_download_service_find_record_核验记录(tmp_path):
    info = StandardInfo("GB/T 19994-2026", "自行车通用技术要求")
    detail = FakeDetail(responses=[[], [info]])
    service = DownloadService(
        detail, tmp_path, record_wait_timeout_s=1, download_timeout_s=180
    )
    assert service.find_record("GB/T 19994-2026", timeout_s=1) == info
    assert detail.submitted == ["GB/T 19994-2026"]


class FakeMessage:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.texts: list[str] = []
        self.cards: list[dict] = []

    def send_text(self, text: str) -> None:
        if self.error is not None:
            raise self.error
        self.texts.append(text)

    def send_card(self, card: dict) -> None:
        if self.error is not None:
            raise self.error
        self.cards.append(card)


def _card_text(card: dict) -> str:
    return str(card)


def test_notification_发送成功():
    message = FakeMessage()
    service = NotificationService(message)
    fixed = datetime.datetime(2026, 12, 22, 10, 46, 32)
    assert (
        service.completed(
            "GB/T 1-2020",
            std_name="自行车通用技术要求",
            wiki_url="https://wiki.example/1",
            timestamp=fixed,
        )
        is SendOutcome.SENT
    )
    assert message.texts == []
    assert len(message.cards) == 1
    card = message.cards[0]
    assert card["header"]["title"]["content"] == "日常标准检索｜查新成功"
    assert card["header"]["template"] == "green"
    text = _card_text(card)
    assert "GB/T 1-2020" in text
    assert "自行车通用技术要求" in text
    assert "2026-12-22 10:46:32" in text


def test_notification_发送失败返回False不抛异常():
    message = FakeMessage(error=BusinessError("webhook 失败"))
    service = NotificationService(message)
    assert (
        service.failed("GB/T 1-2020", BusinessError("下载超时"), stage="downloading")
        is SendOutcome.FAILED
    )


def test_notification_发送结果未知返回UNKNOWN():
    message = FakeMessage(error=OutcomeUnknownError("响应丢失"))
    service = NotificationService(message)
    assert service.completed("GB/T 1-2020") is SendOutcome.UNKNOWN


def test_notification_dry_run不发送():
    message = FakeMessage()
    service = NotificationService(message, dry_run=True)
    assert service.completed("GB/T 1-2020") is SendOutcome.SKIPPED
    assert message.cards == []
    assert message.texts == []


def test_notification_卡片标题与状态映射():
    message = FakeMessage()
    service = NotificationService(message)
    created = datetime.datetime(2026, 12, 21, 16, 30)
    service.no_demands(created)
    service.empty_std_no(created)
    service.not_found("GB/T 1")
    service.multiple("GB/T 1")
    service.unexpected_service("GB/T 1")
    service.failed("GB/T 1", BusinessError("下载超时"), stage="downloading")
    service.failed_unexpected("GB/T 1", RuntimeError("boom"))
    service.login_failed()
    assert [card["header"]["title"]["content"] for card in message.cards] == [
        "日常标准检索｜无新增需求",
        "日常标准检索｜待人工处理",
        "日常标准检索｜待人工处理",
        "日常标准检索｜待人工处理",
        "日常标准检索｜待人工处理",
        "日常标准检索｜处理失败",
        "日常标准检索｜处理失败",
        "日常标准检索｜处理失败",
    ]
    assert [card["header"]["template"] for card in message.cards] == [
        "blue",
        "orange",
        "orange",
        "orange",
        "orange",
        "red",
        "red",
        "red",
    ]
    all_text = str(message.cards)
    assert "RuntimeError" not in all_text
    assert "boom" not in all_text


class FakeSession:
    def __init__(self) -> None:
        self.page = object()
        self.saved = 0

    def save_state(self) -> None:
        self.saved += 1


def test_login_service_复用登录态不重复登录(monkeypatch):
    events: list[str] = []

    class FakeLoginPage:
        def __init__(self, page):
            self.page = page

        def is_logged_in(self):
            return True

        def login(self):
            events.append("login")

    monkeypatch.setattr(login_module, "LoginPage", FakeLoginPage)
    session = FakeSession()
    LoginService(session).ensure_logged_in()
    assert events == []
    assert session.saved == 0


def test_login_service_登录成功后保存登录态(monkeypatch):
    events: list[str] = []

    class FakeLoginPage:
        def __init__(self, page):
            self.page = page

        def is_logged_in(self):
            return False

        def login(self):
            events.append("login")

    monkeypatch.setattr(login_module, "LoginPage", FakeLoginPage)
    session = FakeSession()
    LoginService(session).ensure_logged_in()
    assert events == ["login"]
    assert session.saved == 1


def test_login_service_登录态失效后有限次数恢复(monkeypatch):
    events: list[str] = []

    class FakeLoginPage:
        def __init__(self, page):
            self.page = page

        def session_expired(self):
            return True

        def login(self):
            events.append("login")

    monkeypatch.setattr(login_module, "LoginPage", FakeLoginPage)
    session = FakeSession()
    service = LoginService(session, max_recoveries=2)
    assert service.recover_if_expired() is True
    assert service.recover_if_expired() is True
    assert service.recover_if_expired() is False
    assert events == ["login", "login"]
    assert session.saved == 2


def test_login_service_未失效不触发恢复(monkeypatch):
    events: list[str] = []

    class FakeLoginPage:
        def __init__(self, page):
            self.page = page

        def session_expired(self):
            return False

        def login(self):
            events.append("login")

    monkeypatch.setattr(login_module, "LoginPage", FakeLoginPage)
    session = FakeSession()
    assert LoginService(session).recover_if_expired() is False
    assert events == []
    assert session.saved == 0


class FakeFramePage:
    def __init__(self, frame_names):
        self._frame_names = set(frame_names)
        self.url = ""

    def goto(self, url, **_kwargs):
        self.url = "https://example.com/member/admin!root.action"

    def wait_for_function(self, *_args, **_kwargs):
        return True

    def frame(self, name):
        return object() if name in self._frame_names else None

    def wait_for_timeout(self, _ms):
        pass


def test_login_page_登录态失效外壳不计为已登录(monkeypatch):
    from app.modules.standard.pages import login as login_page_module
    from app.modules.standard.pages.login import LoginPage

    ticks = iter([0.0, 100.0])
    monkeypatch.setattr(login_page_module.time, "monotonic", lambda: next(ticks))
    page = FakeFramePage(frame_names=[])
    assert LoginPage(page).is_logged_in() is False


def test_login_page_业务frame齐全才判定已登录():
    from app.modules.standard.pages.login import LoginPage

    page = FakeFramePage(frame_names={"menuFrame", "mainFrame"})
    assert LoginPage(page).is_logged_in() is True
