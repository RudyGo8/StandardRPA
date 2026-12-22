"""标准检索页：打开高级检索、校正状态条件、检索并进入服务页。"""

from __future__ import annotations

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Frame, Page

from app.adapters.browser import wait_frame
from app.adapters.browser.healing import LocatorResolver, LocatorSpec
from app.core.errors import BusinessError
from app.core.logger import get_logger

log = get_logger(__name__)

SEARCH_QUERY_SPEC = LocatorSpec(
    key="search.query_input",
    description="标准高级检索关键词输入框",
    primary=("#keyword",),
    fallbacks=(
        "input[name='keyword']",
        "input[placeholder*='关键词']",
        "input[placeholder*='标准编号']",
    ),
    action="fill_query",
    risk="low",
    context="search",
    expected_result="输入框显示待检索标准编号",
    keywords=("关键词", "标准编号", "keyword", "检索"),
    allowed_tags=("input", "textarea"),
)

SEARCH_SUBMIT_SPEC = LocatorSpec(
    key="search.submit_button",
    description="标准检索提交按钮",
    primary=("#searchButton1",),
    fallbacks=(
        "button:has-text('检索')",
        "button:has-text('搜索')",
        "input[type='submit']",
    ),
    action="search",
    risk="low",
    context="search",
    expected_result="提交检索并加载检索结果列表",
    keywords=("检索", "搜索", "查询", "查", "search", "submit"),
    allowed_tags=("button", "input", "a"),
)


class SearchPage:
    def __init__(self, page: Page, locator: LocatorResolver | None = None) -> None:
        self.page = page
        self._locator = locator or LocatorResolver()

    def _main(self) -> Frame:
        """每次重新取 mainFrame，检索导航后旧引用可能失效。"""
        return wait_frame(self.page, "mainFrame")

    def _menu(self) -> Frame:
        return wait_frame(self.page, "menuFrame")

    def open_advanced(self) -> None:
        """菜单「标准检索 → 标准高级检索」，等检索表单出现。"""
        menu = self._menu()
        advanced = menu.locator("dd a", has_text="标准高级检索").first
        main = self._main()
        try:
            # 菜单可能已展开，此时再点 dt 反而会收起
            if not advanced.is_visible():
                menu.locator("dt span", has_text="标准检索").first.click()
            advanced.wait_for(state="visible", timeout=15000)
            # 结果页里也有 #keyword/#searchButton1，必须等 mainFrame 真正刷新到检索页
            with self.page.expect_event(
                "framenavigated",
                predicate=lambda f: f.name == "mainFrame",
                timeout=60000,
            ):
                advanced.click()
        except PlaywrightError as exc:
            raise BusinessError("菜单中未找到「标准检索 → 标准高级检索」") from exc

        try:
            main.wait_for_load_state("domcontentloaded", timeout=30000)
            main.wait_for_url(
                lambda url: "standard!search.action" in url, timeout=30000
            )
            main.locator("#searchButton1").wait_for(state="visible", timeout=60000)
            main.locator("#keyword").wait_for(state="visible", timeout=10000)
        except PlaywrightError as exc:
            raise BusinessError("打开「标准高级检索」页失败：检索表单未出现") from exc

    def ensure_filters(self) -> None:
        """确保状态为 现行勾选、未生效勾选、废止不勾选。"""
        main = self._main()
        for value, wanted in (("现行", True), ("未生效", True), ("废止", False)):
            box = main.locator(f"input[type=checkbox][value='{value}']").first
            try:
                box.wait_for(state="visible", timeout=10000)
                if box.is_checked() != wanted:
                    box.set_checked(wanted)
            except PlaywrightError as exc:
                raise BusinessError(f"检索条件「{value}」复选框未找到") from exc
        log.info("检索条件已确认：现行=勾选，未生效=勾选，废止=不勾选")

    def _submit_search(self, std_no: str) -> Frame:
        """填写关键词并提交检索，等待结果页与结果表加载完成（支持低风险定位自愈）。"""
        main = self._main()
        query = self._locator.locate(main, SEARCH_QUERY_SPEC, standard_no=std_no)
        try:
            query.fill(std_no)
        except (BusinessError, PlaywrightError) as exc:
            query.confirm(False)
            raise BusinessError(
                f"检索标准「{std_no}」失败：无法填写检索关键词"
            ) from exc
        button = self._locator.locate(main, SEARCH_SUBMIT_SPEC, standard_no=std_no)
        try:
            # 提交表单会让 mainFrame 整帧导航到结果页；结果页 URL 与上一次相同，必须靠导航事件区分
            with self.page.expect_event(
                "framenavigated",
                predicate=lambda f: f.name == "mainFrame",
                timeout=60000,
            ):
                button.locator.click(timeout=60000)
            main.wait_for_load_state("domcontentloaded", timeout=30000)
            main.wait_for_load_state("load", timeout=30000)
            main.locator("table#mytable").first.wait_for(state="visible", timeout=30000)
            # 有结果时等待数据行与服务按钮完整渲染；无结果时等待「没有找到任何记录」
            main.wait_for_function(
                """() => {
                    const t = document.querySelector('table#mytable');
                    if (!t) return false;
                    if (document.body.innerText.includes('没有找到任何记录')) return true;
                    const btn = t.querySelector('tbody tr a#addCartButton');
                    if (!btn) return false;
                    const rect = btn.getBoundingClientRect();
                    return rect.width > 0 && rect.height > 0;
                }""",
                timeout=30000,
            )
        except PlaywrightError as exc:
            button.confirm(False)
            raise BusinessError(
                f"检索标准「{std_no}」失败：结果页未加载或结构不符"
            ) from exc
        button.confirm(True)
        return main

    def search_rows_with_names(self, std_no: str) -> list[tuple[str, str]]:
        """按标准编号检索，返回每行（原始文本, 标准名称列原始文本）；无结果返回空列表。"""
        main = self._submit_search(std_no)
        try:
            if "没有找到任何记录" in main.locator("body").inner_text():
                log.warning("标准「%s」检索结果为空", std_no)
                return []
            rows = main.locator("table#mytable tbody tr")
            result: list[tuple[str, str]] = []
            for index in range(rows.count()):
                row = rows.nth(index)
                if row.locator("a#addCartButton").count() == 0:
                    continue
                text = " ".join(row.inner_text().split())
                if not text:
                    continue
                name = ""
                if row.locator("td").count() >= 3:
                    name = row.locator("td:nth-child(3)").inner_text().strip()
                result.append((text, name))
        except PlaywrightError as exc:
            raise BusinessError(f"检索标准「{std_no}」失败：结果页结构不符") from exc
        log.info("标准「%s」检索到 %d 条结果", std_no, len(result))
        return result

    def search_rows(self, std_no: str) -> list[str]:
        """按标准编号检索，返回每个服务结果行的文本（无结果返回空列表）。"""
        return [raw for raw, _ in self.search_rows_with_names(std_no)]

    def search(self, std_no: str) -> int:
        """按标准编号检索，返回结果表中「服务」按钮数量（0 表示无结果）。"""
        return len(self.search_rows(std_no))

    def click_service(self, index: int | None = None) -> None:
        """点击结果行「服务」按钮；index 为行下标，省略时要求仅有一行结果。"""
        main = self._main()
        buttons = main.locator("table#mytable tbody tr a#addCartButton")
        try:
            buttons.first.wait_for(state="visible", timeout=15000)
        except PlaywrightError as exc:
            raise BusinessError("检索结果中没有「服务」按钮") from exc
        count = buttons.count()
        if index is None:
            if count != 1:
                raise BusinessError(
                    f"「服务」按钮数量为 {count} 个，预期 1 个，检索结果不唯一"
                )
            index = 0
        elif not 0 <= index < count:
            raise BusinessError(f"「服务」按钮下标 {index} 超出范围（共 {count} 个）")
        try:
            buttons.nth(index).click()
        except PlaywrightError as exc:
            raise BusinessError("点击「服务」按钮失败") from exc
