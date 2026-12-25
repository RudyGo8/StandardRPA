"""飞书通知卡片测试：统一卡片模板、业务状态映射、安全脱敏与补发恢复。"""

from __future__ import annotations

import datetime
import json

from app.adapters.feishu.card import (
    CardSpec,
    CardStatus,
    build_card,
    format_beijing_time,
)
from app.core.database import Database
from app.core.errors import (
    BusinessError,
    NoDownloadableFileError,
    OutcomeUnknownError,
    RecordNotFoundError,
)
from app.modules.standard.models import SendOutcome
from app.modules.standard.services.notify import (
    DailyCompletedItem,
    MonthlyCompletedItem,
    NotificationService,
)
from app.modules.standard.services.state import RunStateStore
from app.modules.standard.workflows import daily as daily_module
from app.modules.standard.workflows import monthly_live as monthly_module

WIKI_URL = "https://wiki.example.feishu.cn/wiki/wiki_token_1"
DEMAND_URL = "https://wiki.example.feishu.cn/wiki/app?table=tbl_demand"
LIBRARY_URL = "https://wiki.example.feishu.cn/wiki/app?table=tbl_library"
FIXED_TIME = datetime.datetime(2026, 12, 22, 10, 46, 32)


class FakeCardMessage:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.cards: list[dict] = []
        self.texts: list[str] = []

    def send_card(self, card: dict) -> None:
        if self.error is not None:
            raise self.error
        self.cards.append(card)

    def send_text(self, text: str) -> None:
        if self.error is not None:
            raise self.error
        self.texts.append(text)


def make_service(message=None, **kwargs) -> tuple[NotificationService, FakeCardMessage]:
    msg = message or FakeCardMessage()
    service = NotificationService(
        msg,
        demand_table_url=kwargs.pop("demand_table_url", DEMAND_URL),
        library_table_url=kwargs.pop("library_table_url", LIBRARY_URL),
        **kwargs,
    )
    return service, msg


def elements(card: dict) -> list[dict]:
    return card["body"]["elements"]


def markdown_content(card: dict) -> str:
    return "\n".join(
        str(el.get("content", ""))
        for el in elements(card)
        if el.get("tag") == "markdown"
    )


def card_buttons(card: dict) -> list[dict]:
    found: list[dict] = []
    for el in elements(card):
        if el.get("tag") == "button":
            found.append(el)
        elif el.get("tag") == "column_set":
            for column in el.get("columns") or []:
                for child in column.get("elements") or []:
                    if child.get("tag") == "button":
                        found.append(child)
    return found


def footer_text(card: dict) -> str:
    footer = elements(card)[-1]
    assert footer["tag"] == "div"
    return footer["text"]["content"]


def assert_button(button: dict, label: str, url: str, button_type: str) -> None:
    assert button["tag"] == "button"
    assert button["text"] == {"tag": "plain_text", "content": label}
    assert button["type"] == button_type
    assert button["behaviors"] == [
        {
            "type": "open_url",
            "default_url": url,
            "pc_url": url,
            "ios_url": url,
            "android_url": url,
        }
    ]


# ---- 日常查新 ----


def test_日常查新成功卡片():
    service, msg = make_service()
    outcome = service.completed(
        "GB/T 12742-2026",
        std_name="自行车检测设备和器具技术要求",
        wiki_url=WIKI_URL,
        timestamp=FIXED_TIME,
    )
    assert outcome is SendOutcome.SENT
    assert len(msg.cards) == 1 and msg.texts == []
    card = msg.cards[0]
    assert card["schema"] == "2.0"
    assert card["header"]["title"]["content"] == "日常标准检索｜查新成功"
    assert card["header"]["template"] == "green"
    content = markdown_content(card)
    assert "**标准编号**：GB/T 12742-2026" in content
    assert "**标准名称**：自行车检测设备和器具技术要求" in content
    assert "**处理结果**：检索完成，已上传知识库" in content
    buttons = card_buttons(card)
    assert len(buttons) == 2
    assert_button(buttons[0], "查看知识库", WIKI_URL, "primary")
    assert_button(buttons[1], "查看需求表", DEMAND_URL, "default")
    assert footer_text(card) == "北京时间 2026-12-22 10:46:32"


def test_日常查新处理失败卡片():
    service, msg = make_service()
    service.failed(
        "GB/T 19994-2026",
        BusinessError("等待「索取下载」出现超时（300 秒）"),
        stage="downloading",
        timestamp=FIXED_TIME,
    )
    card = msg.cards[0]
    assert card["header"]["title"]["content"] == "日常标准检索｜处理失败"
    assert card["header"]["template"] == "red"
    content = markdown_content(card)
    assert "**标准编号**：GB/T 19994-2026" in content
    assert "**失败原因**：标准无可下载文件" in content
    assert "Traceback" not in json.dumps(card, ensure_ascii=False)


def test_日常查新待人工处理卡片_多个结果():
    service, msg = make_service()
    service.multiple("GB/T 19994-2026")
    card = msg.cards[0]
    assert card["header"]["title"]["content"] == "日常标准检索｜待人工处理"
    assert card["header"]["template"] == "orange"
    content = markdown_content(card)
    assert "**标准编号**：GB/T 19994-2026" in content
    assert "**异常原因**：检索到多个匹配结果" in content
    assert_button(card_buttons(card)[0], "查看需求表", DEMAND_URL, "default")


def test_日常查新无新增需求卡片():
    service, msg = make_service()
    service.no_demands(FIXED_TIME)
    card = msg.cards[0]
    assert card["header"]["title"]["content"] == "日常标准检索｜无新增需求"
    assert card["header"]["template"] == "blue"
    assert "**检查结果**：当前暂无待处理的标准查新需求" in markdown_content(card)
    assert card_buttons(card) == []
    assert footer_text(card) == "北京时间 2026-12-22 10:46:32"


# ---- 月度查新 ----


def test_月度查新成功卡片():
    service, msg = make_service()
    outcome = service.monthly_completed(
        "JB/T 8828-2001",
        "JB/T 8828-2025",
        wiki_url=WIKI_URL,
        timestamp=FIXED_TIME,
    )
    assert outcome is SendOutcome.SENT
    card = msg.cards[0]
    assert card["header"]["title"]["content"] == "月度标准查新｜查新成功"
    assert card["header"]["template"] == "green"
    content = markdown_content(card)
    assert "**源标准号**：JB/T 8828-2001" in content
    assert "**代替标准号**：JB/T 8828-2025" in content
    assert "**处理结果**：检索完成，已上传知识库" in content
    buttons = card_buttons(card)
    assert len(buttons) == 2
    assert_button(buttons[0], "查看知识库", WIKI_URL, "primary")
    assert_button(buttons[1], "查看标准检索表", LIBRARY_URL, "default")
    column_sets = [el for el in elements(card) if el.get("tag") == "column_set"]
    assert len(column_sets) == 1
    row = column_sets[0]
    assert row["flex_mode"] == "flow"
    assert row["horizontal_spacing"] == "8px"
    assert [c["elements"][0]["text"]["content"] for c in row["columns"]] == [
        "查看知识库",
        "查看标准检索表",
    ]
    assert footer_text(card) == "北京时间 2026-12-22 10:46:32"


def test_月度查新处理失败卡片_已归档但删除失败展示部分结果():
    service, msg = make_service()
    service.monthly_failed(
        "GB/T 12742-1991",
        "GB/T 12742-2026",
        BusinessError("托管标准管理中未找到源标准「GB/T 12742-1991」"),
        stage="deleting",
        wiki_url=WIKI_URL,
        timestamp=FIXED_TIME,
    )
    card = msg.cards[0]
    assert card["header"]["title"]["content"] == "月度标准查新｜处理失败"
    assert card["header"]["template"] == "red"
    content = markdown_content(card)
    assert "**源标准号**：GB/T 12742-1991" in content
    assert "**代替标准号**：GB/T 12742-2026" in content
    assert "**失败原因**：托管标准管理中未找到源标准" in content
    assert "**处理结果**：已上传知识库" in content
    buttons = card_buttons(card)
    assert len(buttons) == 2
    assert_button(buttons[0], "查看知识库", WIKI_URL, "primary")
    assert_button(buttons[1], "查看标准检索表", LIBRARY_URL, "default")


def test_月度查新处理失败卡片_无归档隐藏知识库按钮():
    service, msg = make_service()
    service.monthly_failed(
        "JB/T 6100-2011",
        "JB/T 6100-2026",
        BusinessError("下载超时"),
        stage="downloading",
        timestamp=FIXED_TIME,
    )
    card = msg.cards[0]
    content = markdown_content(card)
    assert "**失败原因**：下载失败" in content
    assert "已上传知识库" not in content
    buttons = card_buttons(card)
    assert [b["text"]["content"] for b in buttons] == ["查看标准检索表"]
    assert_button(buttons[0], "查看标准检索表", LIBRARY_URL, "default")


def test_月度待人工处理_代替标准号为空():
    service, msg = make_service()
    service.monthly_empty_replacement("GB/T 1-2000", timestamp=FIXED_TIME)
    card = msg.cards[0]
    assert card["header"]["title"]["content"] == "月度标准查新｜待人工处理"
    assert card["header"]["template"] == "orange"
    content = markdown_content(card)
    assert "**源标准号**：GB/T 1-2000" in content
    assert "**异常原因**：代替标准号为空" in content
    assert "代替标准号**：" not in content


def test_月度待人工处理_多个检索结果():
    service, msg = make_service()
    service.monthly_multiple(
        "GB/T 1-2020", source_std_no="GB/T 1-2000", timestamp=FIXED_TIME
    )
    card = msg.cards[0]
    assert card["header"]["template"] == "orange"
    content = markdown_content(card)
    assert "**源标准号**：GB/T 1-2000" in content
    assert "**代替标准号**：GB/T 1-2020" in content
    assert "**异常原因**：检索到多个匹配结果" in content


def test_月度待人工处理_未检索到代替标准():
    service, msg = make_service()
    service.monthly_not_found("GB/T 36944-2018", "GB/T 36944-2026")
    card = msg.cards[0]
    assert card["header"]["title"]["content"] == "月度标准查新｜待人工处理"
    assert card["header"]["template"] == "orange"
    assert "**异常原因**：未检索到代替标准" in markdown_content(card)


def test_月度待人工处理_标准无可下载文件与编号不匹配():
    service, msg = make_service()
    service.monthly_not_found(
        "JB/T 6100-2011", "JB/T 6100-2026", reason="标准无可下载文件"
    )
    service.monthly_not_found("GB/T 2-2000", "GB/T 2-2020", reason="标准编号不匹配")
    assert "**异常原因**：标准无可下载文件" in markdown_content(msg.cards[0])
    assert "**异常原因**：标准编号不匹配" in markdown_content(msg.cards[1])


def test_月度待人工处理_结果未确认且展示部分归档():
    service, msg = make_service()
    service.monthly_needs_review(
        "GB/T 3-2000",
        "GB/T 3-2020",
        "上传响应丢失",
        stage="archiving",
        wiki_url=WIKI_URL,
    )
    card = msg.cards[0]
    assert card["header"]["template"] == "orange"
    content = markdown_content(card)
    assert "**异常原因**：知识库归档结果未确认" in content
    assert "**处理结果**：已上传知识库" in content


def test_登录失败卡片_日常与月度():
    service, msg = make_service()
    service.login_failed()
    service.monthly_login_failed()
    for card, title in zip(
        msg.cards,
        ["日常标准检索｜处理失败", "月度标准查新｜处理失败"],
        strict=True,
    ):
        assert card["header"]["title"]["content"] == title
        assert card["header"]["template"] == "red"
        assert "**失败原因**：登录失败" in markdown_content(card)


# ---- 按钮、dry-run 与安全 ----


def test_无有效链接时隐藏按钮且不渲染操作区域():
    service, msg = make_service(demand_table_url="", library_table_url="")
    service.completed("GB/T 1-2020")
    service.monthly_completed("GB/T 1-2000", "GB/T 1-2020")
    for card in msg.cards:
        assert card_buttons(card) == []
        assert 'tag": "button' not in json.dumps(card, ensure_ascii=False)
        assert "查看知识库" not in markdown_content(card)


def test_非法链接和Webhook链接隐藏按钮():
    service, msg = make_service(
        demand_table_url="javascript:alert(1)",
        library_table_url="https://open.feishu.cn/open-apis/bot/v2/hook/secret",
    )
    service.completed("GB/T 1-2020", wiki_url="not-a-url")
    service.monthly_completed("GB/T 1-2000", "GB/T 1-2020")
    assert card_buttons(msg.cards[0]) == []
    assert card_buttons(msg.cards[1]) == []
    assert "secret" not in json.dumps(msg.cards, ensure_ascii=False)


def test_dry_run不发送卡片():
    service, msg = make_service(dry_run=True)
    assert service.completed("GB/T 1-2020") is SendOutcome.SKIPPED
    assert (
        service.monthly_completed("GB/T 1-2000", "GB/T 1-2020") is SendOutcome.SKIPPED
    )
    assert msg.cards == [] and msg.texts == []


def test_通知失败与结果未知状态():
    failed_service, _ = make_service(
        message=FakeCardMessage(error=BusinessError("发送失败"))
    )
    assert failed_service.completed("GB/T 1-2020") is SendOutcome.FAILED
    unknown_service, _ = make_service(
        message=FakeCardMessage(error=OutcomeUnknownError("响应丢失"))
    )
    assert unknown_service.completed("GB/T 1-2020") is SendOutcome.UNKNOWN


def test_动态字段Markdown转义与特殊字符():
    service, msg = make_service()
    weird = "**加粗** <script>alert(1)</script> [链接](https://evil.example/x) | #tag ~_`code`"
    service.completed(weird, std_name="名称<script>", wiki_url=WIKI_URL)
    card = msg.cards[0]
    content = markdown_content(card)
    assert "<script>" not in content
    assert "**加粗**" not in content
    assert "&#42;&#42;加粗&#42;&#42;" in content
    assert "&lt;script&gt;" in content
    assert "https://evil.example" not in json.dumps(card, ensure_ascii=False)
    assert "&#91;链接已隐藏&#93;" in content
    assert "|" not in content.split("**处理结果**")[0]


def test_动态字段敏感信息脱敏():
    service, msg = make_service()
    secret_value = (
        "webhook https://open.feishu.cn/open-apis/bot/v2/hook/abc-123 "
        "key sk-verysecret123 Bearer tok_xyz token=abc123 access_token=acc456 "
        "Cookie: sid=xyz"
    )
    service.completed("GB/T 1-2020", std_name=secret_value)
    rendered = json.dumps(msg.cards, ensure_ascii=False)
    for secret in (
        "abc-123",
        "sk-verysecret123",
        "tok_xyz",
        "abc123",
        "acc456",
        "sid=xyz",
    ):
        assert secret not in rendered
    assert "https://open.feishu.cn/open-apis/bot/v2/hook/" not in rendered


def test_超长文本控制与标准编号完整保留():
    service, msg = make_service()
    long_reason = "异常原因" * 100
    service.monthly_not_found("GB/T 1-2000", "GB/T 1-2020", reason=long_reason)
    reason_line = markdown_content(msg.cards[0]).split("**异常原因**：")[1]
    assert len(reason_line) <= 160
    assert reason_line.endswith("…")

    long_std = "GB/T " + "1234567890" * 30
    service.completed(long_std)
    assert long_std in markdown_content(msg.cards[1])
    assert len(json.dumps(msg.cards[1], ensure_ascii=False).encode("utf-8")) < 20000


def test_北京时间格式化与卡片颜色映射():
    utc = datetime.datetime(2026, 12, 22, 2, 46, 32, tzinfo=datetime.UTC)
    assert format_beijing_time(utc) == "2026-12-22 10:46:32"
    naive = datetime.datetime(2026, 12, 22, 10, 46, 32)
    assert format_beijing_time(naive) == "2026-12-22 10:46:32"
    assert format_beijing_time("2026-12-22T10:46:32") == "2026-12-22 10:46:32"

    for status, color in (
        (CardStatus.SUCCESS, "green"),
        (CardStatus.FAILED, "red"),
        (CardStatus.REVIEW, "orange"),
        (CardStatus.INFO, "blue"),
    ):
        card = build_card(CardSpec("业务", "结果", status, timestamp=FIXED_TIME))
        assert card["header"]["template"] == color


def test_通知超时_非幂等写结果未知时不自动重复():
    service, msg = make_service(
        message=FakeCardMessage(error=OutcomeUnknownError("响应丢失"))
    )
    assert (
        service.monthly_completed("GB/T 1-2000", "GB/T 1-2020") is SendOutcome.UNKNOWN
    )
    assert msg.cards == []


# ---- 补发通知恢复原始信息与业务时间 ----


def test_日常补发完成通知卡片恢复名称链接与原始业务时间(tmp_path):
    db = Database(tmp_path / "state.db")
    try:
        state = RunStateStore(db)
        run1 = state.begin_run(task_name="daily", headless=True)
        state.ensure_record(
            run1, "rec_1", "GB/T 12742-2026", "GB/T12742-2026", "测试需求名", "fp1"
        )
        state.advance_item(
            run1,
            "rec_1",
            daily_module.STAGE_WRITTEN,
            event_type="written",
            status="success",
            business_done=True,
            notified=0,
            notify_state="failed",
            info_std_no="GB/T 12742-2026",
            info_std_name="自行车检测设备和器具技术要求",
            wiki_url=WIKI_URL,
        )
        state.finish_run(run1, "completed")
        # 模拟业务发生在较早时间，通知补发时应恢复该时间
        with db.conn:
            db.conn.execute(
                "UPDATE events SET created_at = ? WHERE event_type = 'written'",
                ("2026-12-22T09:30:00",),
            )
        run2 = state.begin_run(task_name="daily", headless=True)
        service, msg = make_service()
        assert daily_module.retry_pending_notifications(state, run2, service) == 1
        card = msg.cards[0]
        content = markdown_content(card)
        assert "**标准编号**：GB/T 12742-2026" in content
        assert "**标准名称**：自行车检测设备和器具技术要求" in content
        assert_button(card_buttons(card)[0], "查看知识库", WIKI_URL, "primary")
        assert footer_text(card) == "北京时间 2026-12-22 09:30:00"
        assert state.get_item(run1, "rec_1").notified is True
    finally:
        db.close()


def test_月度补发完成通知卡片恢复源编号链接与原始业务时间(tmp_path):
    db = Database(tmp_path / "state.db")
    try:
        state = RunStateStore(db)
        run1 = state.begin_run(task_name="monthly", headless=True)
        state.ensure_record(
            run1, "JB/T 8828-2001", "JB/T 8828-2025", "JB/T8828-2025", "源名称", "fp2"
        )
        state.advance_item(
            run1,
            "JB/T 8828-2001",
            monthly_module.STAGE_DONE,
            event_type="hosted_deleted",
            status="success",
            business_done=True,
            notified=0,
            notify_state="failed",
            info_std_no="JB/T 8828-2025",
            info_std_name="切削加工件 通用技术要求",
            wiki_url=WIKI_URL,
        )
        state.finish_run(run1, "completed")
        with db.conn:
            db.conn.execute(
                "UPDATE events SET created_at = ? WHERE event_type = 'hosted_deleted'",
                ("2026-12-22T10:00:00",),
            )
        run2 = state.begin_run(task_name="monthly", headless=True)
        service, msg = make_service()
        assert monthly_module.retry_pending_notifications(state, run2, service) == 1
        card = msg.cards[0]
        content = markdown_content(card)
        assert "**源标准号**：JB/T 8828-2001" in content
        assert "**代替标准号**：JB/T 8828-2025" in content
        assert_button(card_buttons(card)[0], "查看知识库", WIKI_URL, "primary")
        assert_button(card_buttons(card)[1], "查看标准检索表", LIBRARY_URL, "default")
        assert footer_text(card) == "北京时间 2026-12-22 10:00:00"
    finally:
        db.close()


def test_无可下载文件异常分类():
    exc = NoDownloadableFileError("标准页数为 0")
    service, msg = make_service()
    # 通过失败卡片验证异常分类（月度真实流程中由待人工处理卡片使用）
    service.failed("JB/T 6100-2026", exc, stage="downloading")
    assert "**失败原因**：标准无可下载文件" in markdown_content(msg.cards[0])


# ---- 批量成功合并卡片 ----


def test_日常批量成功卡片合并五条为一张():
    service, msg = make_service()
    items = [
        DailyCompletedItem(
            f"GB/T {index}-2026",
            f"标准名称{index}",
            f"https://wiki.example.feishu.cn/wiki/token_{index}",
        )
        for index in range(1, 6)
    ]
    outcome = service.completed_batch(items, timestamp=FIXED_TIME)
    assert outcome is SendOutcome.SENT
    assert len(msg.cards) == 1
    card = msg.cards[0]
    assert card["header"]["title"]["content"] == "日常标准检索｜查新成功"
    assert card["header"]["template"] == "green"
    content = markdown_content(card)
    assert "**处理结果**：本次完成 5 条标准，已上传知识库" in content
    for index in range(1, 6):
        assert (
            f"- [GB/T {index}-2026｜标准名称{index}]"
            f"(https://wiki.example.feishu.cn/wiki/token_{index})"
        ) in content
    assert content.count("\n- [") == 5
    buttons = card_buttons(card)
    assert [b["text"]["content"] for b in buttons] == ["查看需求表"]
    assert_button(buttons[0], "查看需求表", DEMAND_URL, "default")
    assert footer_text(card) == "北京时间 2026-12-22 10:46:32"
    assert len(json.dumps(card, ensure_ascii=False).encode("utf-8")) < 20000


def test_月度批量成功卡片合并五条为一张():
    service, msg = make_service()
    items = [
        MonthlyCompletedItem(
            f"JB/T {index}00-2001",
            f"JB/T {index}00-2025",
            f"https://wiki.example.feishu.cn/wiki/token_{index}",
        )
        for index in range(1, 6)
    ]
    outcome = service.monthly_completed_batch(items, timestamp=FIXED_TIME)
    assert outcome is SendOutcome.SENT
    assert len(msg.cards) == 1
    card = msg.cards[0]
    assert card["header"]["title"]["content"] == "月度标准查新｜查新成功"
    assert card["header"]["template"] == "green"
    content = markdown_content(card)
    assert "**处理结果**：本次完成 5 条标准，已上传知识库" in content
    for index in range(1, 6):
        assert (
            f"- [JB/T {index}00-2001 → JB/T {index}00-2025]"
            f"(https://wiki.example.feishu.cn/wiki/token_{index})"
        ) in content
    buttons = card_buttons(card)
    assert [b["text"]["content"] for b in buttons] == ["查看标准检索表"]
    assert_button(buttons[0], "查看标准检索表", LIBRARY_URL, "default")
    assert "查看知识库" not in [b["text"]["content"] for b in buttons]


def test_批量成功卡片_相同知识库链接保留主按钮():
    service, msg = make_service()
    items = [
        DailyCompletedItem("GB/T 1-2026", "同一标准", WIKI_URL),
        DailyCompletedItem("GB/T 1-2026", "同一标准", WIKI_URL),
    ]
    service.completed_batch(items, timestamp=FIXED_TIME)
    buttons = card_buttons(msg.cards[0])
    assert [b["text"]["content"] for b in buttons] == ["查看知识库", "查看需求表"]
    assert buttons[0]["type"] == "primary"
    assert buttons[1]["type"] == "default"


def test_批量成功卡片_无效链接与特殊字符处理():
    service, msg = make_service()
    items = [
        DailyCompletedItem(
            "GB/T 1-2026",
            "**名称** <script> [x](https://evil.example)",
            "https://wiki.example.feishu.cn/wiki/token_1",
        ),
        DailyCompletedItem(
            "GB/T 2-2026",
            "无链接标准",
            "javascript:alert(1)",
        ),
    ]
    service.completed_batch(items, timestamp=FIXED_TIME)
    card = msg.cards[0]
    content = markdown_content(card)
    assert "&lt;script&gt;" in content
    assert "<script>" not in content
    assert "&#42;&#42;名称&#42;&#42;" in content
    assert "https://evil.example" not in json.dumps(card, ensure_ascii=False)
    assert "- [GB/T 2-2026｜无链接标准](javascript" not in content
    assert "- GB/T 2-2026｜无链接标准" in content
    assert "javascript:" not in json.dumps(card, ensure_ascii=False)


def test_批量成功空列表不发送():
    service, msg = make_service()
    assert service.completed_batch([]) is SendOutcome.SKIPPED
    assert service.monthly_completed_batch([]) is SendOutcome.SKIPPED
    assert msg.cards == []


# ---- 同类告警合并卡片 ----


def test_日常待人工处理同类多条合并为一张卡片():
    service, msg = make_service()
    service.begin_alert_batch()
    service.not_found("IEC 61558", timestamp=FIXED_TIME)
    service.unexpected_service("ISO 20567-1-2017", timestamp=FIXED_TIME)
    service.needs_review("ISO 20567-2-2023", "上传响应丢失", timestamp=FIXED_TIME)
    assert msg.cards == []
    service.flush_alert_batch()
    assert len(msg.cards) == 1
    card = msg.cards[0]
    assert card["header"]["title"]["content"] == "日常标准检索｜待人工处理"
    assert card["header"]["template"] == "orange"
    content = markdown_content(card)
    assert "**处理结果**：本次共 3 条标准待人工处理" in content
    assert "- IEC 61558｜未检索到标准" in content
    assert "- ISO 20567-1-2017｜下单结果未确认，点击服务后未出现预期提示" in content
    assert "- ISO 20567-2-2023｜知识库归档结果未确认" in content
    buttons = card_buttons(card)
    assert [b["text"]["content"] for b in buttons] == ["查看需求表"]
    assert_button(buttons[0], "查看需求表", DEMAND_URL, "default")
    assert footer_text(card) == "北京时间 2026-12-22 10:46:32"


def test_日常处理失败同类多条合并为一张卡片():
    service, msg = make_service()
    service.begin_alert_batch()
    service.failed(
        "GB/T 19994-2026",
        BusinessError("等待「索取下载」出现超时（300 秒）"),
        stage="downloading",
        timestamp=FIXED_TIME,
    )
    service.failed_unexpected("GB/T 2-2026", RuntimeError("boom"), timestamp=FIXED_TIME)
    service.flush_alert_batch()
    assert len(msg.cards) == 1
    card = msg.cards[0]
    assert card["header"]["title"]["content"] == "日常标准检索｜处理失败"
    assert card["header"]["template"] == "red"
    content = markdown_content(card)
    assert "**处理结果**：本次共 2 条标准处理失败" in content
    assert "- GB/T 19994-2026｜标准无可下载文件" in content
    assert "- GB/T 2-2026｜处理异常" in content
    assert [b["text"]["content"] for b in card_buttons(card)] == ["查看需求表"]


def test_聚合单条告警保持原单条卡片():
    service, msg = make_service()
    service.begin_alert_batch()
    service.not_found("IEC 61558", timestamp=FIXED_TIME)
    assert msg.cards == []
    service.flush_alert_batch()
    assert len(msg.cards) == 1
    content = markdown_content(msg.cards[0])
    assert "**标准编号**：IEC 61558" in content
    assert "**异常原因**：未检索到标准" in content


def test_不同业务与结果类型分别合并为一张卡片():
    service, msg = make_service()
    service.begin_alert_batch()
    service.not_found("GB/T 1-2020", timestamp=FIXED_TIME)
    service.not_found("GB/T 2-2020", timestamp=FIXED_TIME)
    service.failed(
        "GB/T 3-2020",
        BusinessError("下载超时"),
        stage="downloading",
        timestamp=FIXED_TIME,
    )
    service.monthly_not_found("GB/T 9-2000", "GB/T 9-2020", timestamp=FIXED_TIME)
    service.monthly_not_found("GB/T 8-2000", "GB/T 8-2020", timestamp=FIXED_TIME)
    service.monthly_failed(
        "GB/T 7-2000",
        "GB/T 7-2020",
        BusinessError("下载超时"),
        stage="downloading",
        timestamp=FIXED_TIME,
    )
    service.flush_alert_batch()
    assert [card["header"]["title"]["content"] for card in msg.cards] == [
        "日常标准检索｜待人工处理",
        "日常标准检索｜处理失败",
        "月度标准查新｜待人工处理",
        "月度标准查新｜处理失败",
    ]
    monthly_review = msg.cards[2]
    content = markdown_content(monthly_review)
    assert "**处理结果**：本次共 2 条标准待人工处理" in content
    assert "- GB/T 9-2000 → GB/T 9-2020｜未检索到代替标准" in content
    assert [b["text"]["content"] for b in card_buttons(monthly_review)] == [
        "查看标准检索表"
    ]
    # 月度处理失败仅一条，保持原单条卡片字段
    assert "**源标准号**：GB/T 7-2000" in markdown_content(msg.cards[3])


def test_合并告警条目保留知识库链接与已上传标记():
    service, msg = make_service()
    service.begin_alert_batch()
    service.failed(
        "GB/T 1-2026",
        BusinessError("回写失败"),
        stage="writing",
        wiki_url=WIKI_URL,
        timestamp=FIXED_TIME,
    )
    service.failed(
        "GB/T 2-2026",
        BusinessError("回写失败"),
        stage="writing",
        wiki_url=WIKI_URL,
        timestamp=FIXED_TIME,
    )
    service.flush_alert_batch()
    content = markdown_content(msg.cards[0])
    assert f"- [GB/T 1-2026｜飞书检索表回写失败（已上传知识库）]({WIKI_URL})" in content


def test_聚合告警dry_run不发送():
    service, msg = make_service(dry_run=True)
    service.begin_alert_batch()
    service.not_found("GB/T 1-2020")
    service.flush_alert_batch()
    assert msg.cards == [] and msg.texts == []


def test_日常索取记录超时失败_与检索无结果区分文案():
    service, msg = make_service()
    service.failed(
        "ISO 20567-1-2017",
        RecordNotFoundError("索取记录中等待标准出现超时（60 秒）"),
        timestamp=FIXED_TIME,
    )
    assert len(msg.cards) == 1
    card = msg.cards[0]
    assert card["header"]["title"]["content"] == "日常标准检索｜处理失败"
    content = markdown_content(card)
    assert "**失败原因**：未找到对应索取记录" in content
    assert "未检索到标准" not in content
