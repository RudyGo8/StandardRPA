"""页面对象测试：使用本地静态页面验证选择器与页面数据提取。"""

from __future__ import annotations

from app.modules.standard.models import StandardInfo
from app.modules.standard.pages.detail import DetailPage
from app.modules.standard.pages.search import SearchPage
from app.modules.standard.rules import parse_search_row, standard_numbers_match


def _main_frame(page):
    frame = page.frame(name="mainFrame")
    assert frame is not None
    return frame


def test_search_page_校正筛选条件并统计单条结果(page, fixture_uri):
    page.goto(fixture_uri("site/frameset_search_single.html"))
    frame = _main_frame(page)
    frame.wait_for_selector("#searchButton1")
    search = SearchPage(page)
    search.ensure_filters()
    assert frame.locator("input[value='现行']").is_checked()
    assert frame.locator("input[value='未生效']").is_checked()
    assert not frame.locator("input[value='废止']").is_checked()
    rows = search.search_rows("GB/T 19994-2026")
    assert len(rows) == 1
    parsed = parse_search_row("GB/T 19994-2026", rows[0])
    assert parsed.matched is True
    assert parsed.status == "现行"
    search.click_service()


def test_search_page_无结果返回0(page, fixture_uri):
    page.goto(fixture_uri("site/frameset_search_none.html"))
    frame = _main_frame(page)
    frame.wait_for_selector("#searchButton1")
    assert SearchPage(page).search("GB/T 19994-2026") == 0


def test_detail_page_读取全部数据行而非仅首行(page, fixture_uri):
    page.goto(fixture_uri("site/frameset_detail.html"))
    frame = _main_frame(page)
    frame.wait_for_selector("table.listTable")
    records = DetailPage(page).read_records()
    assert records == [
        StandardInfo(std_no="GB/T 3768-2017", std_name="其他标准"),
        StandardInfo(std_no="GB/T 19994-2026", std_name="自行车通用技术要求"),
    ]
    # 首行编号不匹配目标，第二行精确匹配；禁止子串误匹配
    assert not standard_numbers_match("GB/T 19994-2026", records[0].std_no)
    assert standard_numbers_match("GB/T 19994-2026", records[1].std_no)
