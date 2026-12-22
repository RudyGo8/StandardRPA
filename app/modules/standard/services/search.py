"""标准检索能力：准备检索页、检索并判定结果。"""

from __future__ import annotations

from app.modules.standard.models import SearchCheck, SearchResultItem
from app.modules.standard.pages.search import SearchPage
from app.modules.standard.rules import classify_search_count, parse_search_row


class SearchService:
    """封装检索页操作，按业务规则返回检索判定。"""

    def __init__(self, page: SearchPage) -> None:
        self._page = page

    def prepare(self) -> None:
        """打开高级检索并校正状态筛选条件。"""
        self._page.open_advanced()
        self._page.ensure_filters()

    def check(self, std_no: str) -> SearchCheck:
        """按标准编号检索并分类结果数量。"""
        count = self._page.search(std_no)
        return SearchCheck(outcome=classify_search_count(count), count=count)

    def search_items(self, std_no: str) -> list[SearchResultItem]:
        """只读检索并解析全部结果行（用于 search/monthly，不触发服务点击）。"""
        rows = self._page.search_rows(std_no)
        return [parse_search_row(std_no, row) for row in rows]

    def click_service(self) -> None:
        """点击结果行中唯一的「服务」按钮。"""
        self._page.click_service()
