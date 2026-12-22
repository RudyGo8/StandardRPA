"""标准检索能力：准备检索页、检索并判定结果。"""

from __future__ import annotations

from app.core.logger import get_logger
from app.modules.standard.models import SearchCheck, SearchOutcome, SearchResultItem
from app.modules.standard.pages.search import SearchPage
from app.modules.standard.rules import evaluate_search_rows, parse_search_row

log = get_logger(__name__)


class SearchService:
    """封装检索页操作，按业务规则返回检索判定。"""

    def __init__(self, page: SearchPage) -> None:
        self._page = page

    def prepare(self) -> None:
        """打开高级检索并校正状态筛选条件。"""
        self._page.open_advanced()
        self._page.ensure_filters()

    def _rows_with_names(self, std_no: str) -> list[tuple[str, str]]:
        getter = getattr(self._page, "search_rows_with_names", None)
        if callable(getter):
            return getter(std_no)
        return [(row, "") for row in self._page.search_rows(std_no)]

    def check(self, std_no: str, std_name: str = "") -> SearchCheck:
        """检索并判定：0 条无结果；1 条直接选中；多条先编号精确匹配，再用标准名称前缀辅助。"""
        rows = self._rows_with_names(std_no)
        check = evaluate_search_rows(std_no, rows, std_name=std_name)
        if check.outcome is SearchOutcome.MATCHED:
            reason = (
                "标准名称前缀匹配"
                if check.matched_by == "standard_name"
                else "标准编号精确匹配"
            )
            log.info(
                "标准「%s」检索到 %d 条结果，%s第 %d 条",
                std_no,
                check.count,
                reason,
                (check.selected_index or 0) + 1,
            )
        return check

    def search_items(self, std_no: str) -> list[SearchResultItem]:
        """只读检索并解析全部结果行（用于 search/monthly，不触发服务点击）。"""
        rows = self._rows_with_names(std_no)
        return [parse_search_row(std_no, raw, name) for raw, name in rows]

    def click_service(self, index: int | None = None) -> None:
        """点击结果行的「服务」按钮；index 为精确匹配行下标，省略时要求仅有一行。"""
        self._page.click_service(index)
