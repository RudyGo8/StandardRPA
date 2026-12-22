"""P10 AI 辅助元素定位测试：本地静态 HTML、确定性校验、降级与页面对象接入。"""

from __future__ import annotations

import json
import types

import httpx
import pytest

from app.adapters.browser.healing import (
    BLOCKED_ACTIONS,
    LocatorHistory,
    LocatorResolver,
    LocatorReviewRequired,
    LocatorSpec,
)
from app.adapters.llm.client import (
    CandidateChoice,
    LLMError,
    OpenAICompatibleClient,
    parse_choices,
)
from app.core.database import Database
from app.core.errors import BusinessError, OutcomeUnknownError
from app.modules.standard.pages.detail import (
    DETAIL_TABLE_SPEC,
    DetailPage,
)
from app.modules.standard.pages.search import (
    SEARCH_QUERY_SPEC,
    SEARCH_SUBMIT_SPEC,
    SearchPage,
)


class RuleMatcher:
    """按规则从脱敏候选中挑选候选 ID；记录调用以验证“正常时不调用 AI”。"""

    def __init__(self, chooser=None, *, confidence: float = 0.95, error=None):
        self.chooser = chooser
        self.confidence = confidence
        self.error = error
        self.calls: list[tuple[dict, list[dict]]] = []

    def propose(self, element, candidates):
        self.calls.append((element, candidates))
        if self.error is not None:
            raise self.error
        if self.chooser is not None:
            item = self.chooser(element, candidates)
            if isinstance(item, CandidateChoice):
                return [item]
            if isinstance(item, str):
                return [CandidateChoice(item, self.confidence, "match")]
            return item
        raise AssertionError("chooser 未配置")


def by_text(text_part: str):
    def choose(element, candidates):
        for candidate in candidates:
            if text_part in (candidate["text"] + candidate["aria_label"]):
                return candidate["candidate_id"]
        return "c-none"

    return choose


def by_tag(tag: str):
    def choose(element, candidates):
        for candidate in candidates:
            if candidate["tag"] == tag:
                return candidate["candidate_id"]
        return "c-none"

    return choose


def by_element_key(mapping):
    def choose(element, candidates):
        return mapping[element["key"]](element, candidates)

    return choose


# ---- LLM 客户端 ----


def test_OpenAI客户端_解析结构化候选并发送脱敏请求():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        content = (
            "```json\n"
            '{"candidates":[{"candidate_id":"c2","confidence":0.91,"reason":"语义匹配"},'
            '{"candidate_id":"c1","confidence":0.3,"reason":"较低"}]}\n```'
        )
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}}]}
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    llm = OpenAICompatibleClient(
        "https://llm.example/v1/", "sk-test-key", "test-model", client=client
    )
    choices = llm.propose(
        {"key": "search.query_input", "description": "关键词输入框"},
        [
            {"candidate_id": "c1", "tag": "input"},
            {"candidate_id": "c2", "tag": "input"},
        ],
    )
    assert captured["url"] == "https://llm.example/v1/chat/completions"
    assert captured["auth"] == "Bearer sk-test-key"
    assert captured["body"]["model"] == "test-model"
    assert captured["body"]["temperature"] == 0
    system_prompt = captured["body"]["messages"][0]["content"]
    assert "不可信" in system_prompt and "不得生成代码" in system_prompt
    assert [c.candidate_id for c in choices] == ["c2", "c1"]
    assert choices[0].confidence == 0.91
    client.close()


def test_OpenAI客户端_超时与HTTP错误降级为LLMError():
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=request)

    client = httpx.Client(transport=httpx.MockTransport(timeout_handler))
    llm = OpenAICompatibleClient("https://llm.example/v1", "k", "m", client=client)
    with pytest.raises(LLMError, match="超时"):
        llm.propose({}, [{"candidate_id": "c1"}])
    client.close()

    def error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    client = httpx.Client(transport=httpx.MockTransport(error_handler))
    llm = OpenAICompatibleClient("https://llm.example/v1", "k", "m", client=client)
    with pytest.raises(LLMError, match="HTTP 500"):
        llm.propose({}, [{"candidate_id": "c1"}])
    client.close()


def test_解析模型输出_拒绝代码与非JSON与越界置信度():
    with pytest.raises(LLMError):
        parse_choices("```python\nprint('x')\n```")
    with pytest.raises(LLMError):
        parse_choices('{"candidates":[{"candidate_id":"c1","confidence":1.7}]}')
    with pytest.raises(LLMError):
        parse_choices('{"candidates":[]}')
    with pytest.raises(LLMError):
        parse_choices('["c1"]')
    parsed = parse_choices(
        '{"candidates":[{"candidate_id":"c1","confidence":true},'
        '{"candidate_id":"c2","confidence":0.8}]}'
    )
    assert [c.candidate_id for c in parsed] == ["c2"]


# ---- 分级定位 ----


def test_L1主定位成功_不调用AI(page, fixture_uri):
    page.goto(fixture_uri("site/frameset_search_single.html"))
    page.wait_for_selector("frame[name='mainFrame']")
    frame = page.frame(name="mainFrame")
    assert frame is not None
    frame.wait_for_selector("#keyword")
    ai = RuleMatcher(error=AssertionError("正常定位不得调用 AI"))
    resolver = LocatorResolver(llm=ai)
    resolved = resolver.locate(frame, SEARCH_QUERY_SPEC, standard_no="GB/T 19994-2026")
    assert resolved.source == "primary"
    resolved.fill("GB/T 19994-2026")
    assert ai.calls == []


def test_L2备用定位成功_不调用AI(page):
    page.set_content('<input name="keyword" type="text">')
    ai = RuleMatcher(error=AssertionError("备用定位不应调用 AI"))
    resolved = LocatorResolver(llm=ai).locate(page.main_frame, SEARCH_QUERY_SPEC)
    assert resolved.source == "fallback"
    assert ai.calls == []


def test_AI定位_元素ID与语义属性变化_输入后置校验(page, tmp_path):
    page.set_content('<input type="text" aria-label="标准编号">')
    ai = RuleMatcher(by_tag("input"))
    db = Database(tmp_path / "state.db")
    resolver = LocatorResolver(llm=ai, history=LocatorHistory(db))
    resolved = resolver.locate(page.main_frame, SEARCH_QUERY_SPEC)
    assert resolved.source == "ai"
    resolved.fill("GB/T 19994-2026")
    assert resolved.locator.input_value() == "GB/T 19994-2026"
    assert len(ai.calls) == 1
    # 请求只包含脱敏候选，不包含选择器字段与完整 DOM
    element, candidates = ai.calls[0]
    assert element["key"] == SEARCH_QUERY_SPEC.key
    assert "selector" not in candidates[0]
    assert all("selector" not in item for item in candidates)
    db.close()


def test_AI定位_按钮文案变化_DOM层级变化(page):
    page.set_content(
        '<div><section><span><button type="button" '
        "onclick=\"document.getElementById('clicked').textContent='ok'\">查一下</button>"
        "</span></section></div><div id='clicked'></div>"
    )
    ai = RuleMatcher(by_text("查一下"))
    resolved = LocatorResolver(llm=ai).locate(page.main_frame, SEARCH_SUBMIT_SPEC)
    assert resolved.source == "ai"
    resolved.locator.click()
    resolved.confirm(page.locator("#clicked").inner_text() == "ok")
    assert page.locator("#clicked").inner_text() == "ok"


def test_L3已验证历史定位优先于AI且失败会撤销(page, tmp_path):
    html = '<input type="text" aria-label="标准编号">'
    page.set_content(html)
    db = Database(tmp_path / "state.db")
    history = LocatorHistory(db)
    ai = RuleMatcher(by_tag("input"))
    resolver = LocatorResolver(llm=ai, history=history)
    first = resolver.locate(page.main_frame, SEARCH_QUERY_SPEC)
    first.fill("GB/T 1-2020")
    assert len(ai.calls) == 1
    assert history.find(SEARCH_QUERY_SPEC.key, SEARCH_QUERY_SPEC.context)

    # 历史记录命中，不调用 AI
    page.set_content(html)
    no_ai = RuleMatcher(error=AssertionError("历史定位命中不应调用 AI"))
    resolver2 = LocatorResolver(llm=no_ai, history=history)
    second = resolver2.locate(page.main_frame, SEARCH_QUERY_SPEC)
    assert second.source == "history"
    assert no_ai.calls == []
    # 后置校验失败：撤销历史
    second.confirm(False)
    assert history.find(SEARCH_QUERY_SPEC.key, SEARCH_QUERY_SPEC.context) == []
    db.close()


def test_AI定位_后置校验失败不写入历史(page, tmp_path):
    page.set_content('<button type="button">查一下</button>')
    db = Database(tmp_path / "state.db")
    history = LocatorHistory(db)
    resolver = LocatorResolver(llm=RuleMatcher(by_text("查一下")), history=history)
    resolved = resolver.locate(page.main_frame, SEARCH_SUBMIT_SPEC)
    assert resolved.source == "ai"
    resolved.confirm(False)
    assert history.find(SEARCH_SUBMIT_SPEC.key, SEARCH_SUBMIT_SPEC.context) == []
    db.close()


def test_多个相似按钮_拒绝仅凭置信度执行(page):
    page.set_content(
        "<button type='button' onclick=\"this.dataset.clicked='1'\">查一下</button>"
        "<button type='button' onclick=\"this.dataset.clicked='2'\">查一下</button>"
    )
    ai = RuleMatcher(by_text("查一下"), confidence=0.99)
    with pytest.raises(BusinessError):
        LocatorResolver(llm=ai).locate(page.main_frame, SEARCH_SUBMIT_SPEC)
    assert page.locator("button[data-clicked]").count() == 0
    assert len(ai.calls) == 1


def test_AI返回错误候选被确定性校验拒绝(page):
    page.set_content(
        "<button type='button' onclick=\"this.dataset.clicked='1'\">取消</button>"
        "<a href='#'>帮助</a>"
    )
    ai = RuleMatcher(by_text("取消"), confidence=0.99)
    with pytest.raises(BusinessError):
        LocatorResolver(llm=ai).locate(page.main_frame, SEARCH_SUBMIT_SPEC)
    assert page.locator("button[data-clicked]").count() == 0


def test_AI置信度不足被拒绝(page):
    page.set_content('<button type="button">查一下</button>')
    ai = RuleMatcher(by_text("查一下"), confidence=0.5)
    with pytest.raises(BusinessError):
        LocatorResolver(llm=ai, min_confidence=0.85).locate(
            page.main_frame, SEARCH_SUBMIT_SPEC
        )


def test_AI超时或异常_正常降级不抛LLM异常(page):
    page.set_content('<button type="button">查一下</button>')
    ai = RuleMatcher(error=LLMError("AI 请求超时"))
    with pytest.raises(BusinessError):
        LocatorResolver(llm=ai).locate(page.main_frame, SEARCH_SUBMIT_SPEC)


def test_AI连续失败后暂停调用(page):
    page.set_content('<button type="button">查一下</button>')
    ai = RuleMatcher(error=LLMError("AI 请求超时"))
    resolver = LocatorResolver(llm=ai)
    for _ in range(3):
        with pytest.raises(BusinessError):
            resolver.locate(page.main_frame, SEARCH_SUBMIT_SPEC)
    assert len(ai.calls) == 3
    with pytest.raises(BusinessError):
        resolver.locate(page.main_frame, SEARCH_SUBMIT_SPEC)
    assert len(ai.calls) == 3  # 熔断后不再请求 AI


@pytest.mark.parametrize("action", sorted(BLOCKED_ACTIONS))
def test_高风险操作_AI不得自动替换执行(page, action):
    page.set_content(
        "<button type='button' onclick=\"this.dataset.clicked='1'\">立即提交订单</button>"
    )
    spec = LocatorSpec(
        key=f"risk.{action}",
        description="提交订单按钮",
        primary=("#missing-submit",),
        action=action,
        risk="high",
        keywords=("提交", "订单"),
        allowed_tags=("button",),
    )
    ai = RuleMatcher(by_text("提交订单"), confidence=0.99)
    with pytest.raises(LocatorReviewRequired) as exc:
        LocatorResolver(llm=ai).locate(page.main_frame, spec)
    assert isinstance(exc.value, OutcomeUnknownError)
    assert page.locator("button[data-clicked]").count() == 0
    assert "待人工核验" in str(exc.value)


def test_低风险动作白名单_非白名单动作不自动执行(page):
    page.set_content("<button type='button'>确认</button>")
    spec = LocatorSpec(
        key="custom.unknown",
        description="未知操作",
        primary=("#missing",),
        action="custom_unknown_action",
        risk="low",
        keywords=("确认",),
        allowed_tags=("button",),
    )
    ai = RuleMatcher(by_text("确认"))
    with pytest.raises(BusinessError):
        LocatorResolver(llm=ai).locate(page.main_frame, spec)
    assert ai.calls == []


def test_标准编号一致性校验_只接受目标标准行(page):
    page.set_content(
        "<table>"
        "<tr><td>GB/T 1-2020</td><td><button type='button'>服务</button></td></tr>"
        "<tr><td>GB/T 2-2020</td><td><button type='button'>服务</button></td></tr>"
        "</table>"
    )
    spec = LocatorSpec(
        key="test.row_service",
        description="目标标准行的服务按钮",
        primary=("#missing",),
        action="search",
        risk="low",
        keywords=("服务",),
        allowed_tags=("button",),
        check_standard_no=True,
    )

    def choose_for(target):
        def chooser(element, candidates):
            assert element["standard_no"] == target
            for candidate in candidates:
                if (
                    candidate["tag"] == "button"
                    and target in candidate["container_text"]
                ):
                    return candidate["candidate_id"]
            return "c-none"

        return chooser

    # AI 选到另一标准行 → 确定性校验拒绝
    wrong = LocatorResolver(
        llm=RuleMatcher(lambda element, candidates: candidates[0]["candidate_id"])
    )
    with pytest.raises(BusinessError):
        wrong.locate(page.main_frame, spec, standard_no="GB/T 2-2020")
    # AI 选到目标标准行 → 通过
    right = LocatorResolver(llm=RuleMatcher(choose_for("GB/T 2-2020")))
    resolved = right.locate(page.main_frame, spec, standard_no="GB/T 2-2020")
    assert resolved.source == "ai"


def test_候选脱敏_不发送URL与凭据样式内容也不发送选择器(page):
    page.set_content(
        "<a href='#'>https://secret.example/path?token=abc 联系 user@example.com</a>"
        "<input type='text' placeholder='sk-12345678'>"
    )
    captured = []
    ai = RuleMatcher(
        lambda element, candidates: captured.extend(candidates) or "c-none"
    )
    # 使用 query spec 触发候选提取；AI 返回无效候选，正常降级
    with pytest.raises(BusinessError):
        LocatorResolver(llm=ai).locate(page.main_frame, SEARCH_QUERY_SPEC)
    raw = json.dumps(captured, ensure_ascii=False)
    assert "https://" not in raw and "http://" not in raw
    assert "sk-12345678" not in raw
    assert "user@example.com" not in raw
    assert "selector" not in raw
    assert "[链接]" in raw and "[敏感内容]" in raw
    assert all("selector" not in item for item in captured)


def test_可选视觉匹配器接口_L4不可用时作为L5(page):
    page.set_content('<button type="button">查一下</button>')
    visual = RuleMatcher(by_text("查一下"))
    resolver = LocatorResolver(llm=None, visual_matcher=visual)
    resolved = resolver.locate(page.main_frame, SEARCH_SUBMIT_SPEC)
    assert resolved.source == "ai"
    assert len(visual.calls) == 1


def test_AI关闭或缺少配置_原流程兼容(page):
    settings = types.SimpleNamespace(ai_enabled=False)
    resolver = LocatorResolver.from_settings(settings)
    page.set_content('<input id="keyword" type="text">')
    resolved = resolver.locate(page.main_frame, SEARCH_QUERY_SPEC)
    assert resolved.source == "primary"
    # 缺少元素时返回普通业务错误，不发起网络请求
    page.set_content("<div>空页面</div>")
    with pytest.raises(BusinessError):
        resolver.locate(page.main_frame, SEARCH_QUERY_SPEC)


# ---- 页面对象真实接入 ----


def test_检索页_接入AI定位_在iframe内完成检索(page, fixture_uri):
    page.goto(fixture_uri("site/healing_frameset_search.html"))
    page.wait_for_selector("frame[name='mainFrame']")
    frame = page.frame(name="mainFrame")
    assert frame is not None
    frame.wait_for_selector("input")

    chooser = by_element_key(
        {
            SEARCH_QUERY_SPEC.key: by_tag("input"),
            SEARCH_SUBMIT_SPEC.key: by_text("查一下"),
        }
    )
    ai = RuleMatcher(chooser)
    resolver = LocatorResolver(llm=ai)
    search = SearchPage(page, locator=resolver)
    rows = search.search_rows("GB/T 19994-2026")
    assert len(rows) == 1
    assert "GB/T 19994-2026" in rows[0]
    # 查询输入框与检索按钮均通过 AI 候选恢复，并各调用一次
    assert len(ai.calls) == 2
    assert {call[0]["key"] for call in ai.calls} == {
        SEARCH_QUERY_SPEC.key,
        SEARCH_SUBMIT_SPEC.key,
    }


def test_检索页_接入AI定位_后置校验写入历史(page, fixture_uri, tmp_path):
    db = Database(tmp_path / "state.db")
    history = LocatorHistory(db)
    page.goto(fixture_uri("site/healing_frameset_search.html"))
    page.wait_for_selector("frame[name='mainFrame']")
    chooser = by_element_key(
        {
            SEARCH_QUERY_SPEC.key: by_tag("input"),
            SEARCH_SUBMIT_SPEC.key: by_text("查一下"),
        }
    )
    resolver = LocatorResolver(llm=RuleMatcher(chooser), history=history)
    search = SearchPage(page, locator=resolver)
    assert len(search.search_rows("GB/T 19994-2026")) == 1
    assert history.find(SEARCH_QUERY_SPEC.key, SEARCH_QUERY_SPEC.context)
    assert history.find(SEARCH_SUBMIT_SPEC.key, SEARCH_SUBMIT_SPEC.context)
    db.close()


def test_索取记录表格_接入AI定位并读取数据(page, fixture_uri, tmp_path):
    db = Database(tmp_path / "state.db")
    history = LocatorHistory(db)
    page.goto(fixture_uri("site/healing_frameset_detail.html"))
    page.wait_for_selector("frame[name='mainFrame']")
    frame = page.frame(name="mainFrame")
    assert frame is not None
    frame.wait_for_selector("table")
    ai = RuleMatcher(by_tag("table"))
    resolver = LocatorResolver(llm=ai, history=history)
    detail = DetailPage(page, locator=resolver)
    records = detail.read_records()
    assert [(item.std_no, item.std_name) for item in records] == [
        ("GB/T 3768-2017", "其他标准"),
        ("GB/T 19994-2026", "自行车通用技术要求"),
    ]
    assert len(ai.calls) == 1
    assert ai.calls[0][0]["key"] == DETAIL_TABLE_SPEC.key
    # 成功读取后写入已验证历史
    saved = history.find(DETAIL_TABLE_SPEC.key, DETAIL_TABLE_SPEC.context)
    assert saved
    # 新页面再次读取同一表格走 L3 历史，不再调用 AI
    page.goto(fixture_uri("site/healing_frameset_detail.html"))
    page.wait_for_selector("frame[name='mainFrame']")
    no_ai = RuleMatcher(error=AssertionError("历史命中不应调用 AI"))
    detail2 = DetailPage(page, locator=LocatorResolver(llm=no_ai, history=history))
    assert len(detail2.read_records()) == 2
    db.close()


def test_iframe上下文变化_在iframe内定位与填写(page):
    page.set_content(
        "<iframe name='mainFrame' width='800' height='300' "
        "srcdoc=\"<input type='text' aria-label='标准编号'><button>查一下</button>\">"
        "</iframe>"
    )
    page.wait_for_selector("iframe[name='mainFrame']")
    frame = page.frame(name="mainFrame")
    assert frame is not None
    frame.wait_for_selector("input")
    ai = RuleMatcher(by_tag("input"))
    resolved = LocatorResolver(llm=ai).locate(frame, SEARCH_QUERY_SPEC)
    assert resolved.source == "ai"
    resolved.fill("GB/T 19994-2026")
    assert resolved.locator.input_value() == "GB/T 19994-2026"
