"""索取记录页：查询信息网编号/名称、等待下载就绪、保存文件。"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Frame, Locator, Page
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from app.adapters.browser import save_download, wait_frame
from app.adapters.browser.healing import LocatorResolver, LocatorSpec
from app.core.errors import BusinessError, NoDownloadableFileError
from app.core.logger import get_logger
from app.modules.standard.models import StandardInfo
from app.modules.standard.rules import standard_numbers_match

log = get_logger(__name__)

SELECT_PROPERTY = 'select[name="pager.property"]'
INPUT_KEYWORD = 'label.searchText input[name="pager.keyword"]'
SEARCH_BUTTON = "#searchButton1"

DETAIL_PROPERTY_SPEC = LocatorSpec(
    key="detail.query_property",
    description="索取记录查询字段下拉框",
    primary=(SELECT_PROPERTY,),
    fallbacks=("select:has(option:has-text('标准编号'))",),
    action="fill_query",
    risk="low",
    context="detail",
    expected_result="查询字段选中标准编号",
    keywords=("标准编号", "pager.property", "property", "查询字段"),
    allowed_tags=("select",),
)

DETAIL_QUERY_SPEC = LocatorSpec(
    key="detail.query_input",
    description="索取记录查询关键词输入框",
    primary=(INPUT_KEYWORD,),
    fallbacks=(
        'input[name="pager.keyword"]',
        "input[placeholder*='标准编号']",
        "input[placeholder*='关键词']",
    ),
    action="fill_query",
    risk="low",
    context="detail",
    expected_result="输入框显示待查询标准编号",
    keywords=("标准编号", "关键词", "keyword", "pager.keyword", "检索", "查询"),
    allowed_tags=("input", "textarea"),
)

DETAIL_SEARCH_SPEC = LocatorSpec(
    key="detail.query_button",
    description="索取记录查询按钮",
    primary=(SEARCH_BUTTON,),
    fallbacks=(
        "button:has-text('查询')",
        "button:has-text('检索')",
        "button:has-text('搜索')",
        "input[type='submit']",
    ),
    action="search",
    risk="low",
    context="detail",
    expected_result="提交查询并刷新索取记录列表",
    keywords=("查询", "检索", "搜索", "查", "searchButton1", "submit"),
    allowed_tags=("button", "input", "a"),
)

DETAIL_TABLE_SPEC = LocatorSpec(
    key="detail.records_table",
    description="索取记录列表表格",
    primary=("table.listTable",),
    fallbacks=(
        "table:has(th:has-text('标准编号'))",
        "table:has(th:has-text('订单编号'))",
    ),
    action="read_table",
    risk="low",
    context="detail",
    expected_result="读取索取记录数据行",
    keywords=("标准编号", "订单编号", "标准名称", "索取", "listTable"),
    allowed_tags=("table",),
)


class DetailPage:
    def __init__(
        self,
        page: Page,
        cancel_check: Callable[[], None] | None = None,
        locator: LocatorResolver | None = None,
    ) -> None:
        self.page = page
        self._cancel_check = cancel_check
        self._locator = locator or LocatorResolver()

    def _main(self) -> Frame:
        return wait_frame(self.page, "mainFrame")

    def _first_data_row(self, main: Frame) -> Locator | None:
        """结果表第一条数据行：第一个带 8 个单元格的 tr（第 1 个 tr 是表头）。"""
        try:
            resolved = self._locator.locate(main, DETAIL_TABLE_SPEC)
            rows = resolved.locator.locator("tbody tr")
            for i in range(rows.count()):
                row = rows.nth(i)
                if row.locator("td").count() >= 8:
                    resolved.confirm(True)
                    return row
        except BusinessError:
            pass
        return None

    @staticmethod
    def _selected_property_is_std_no(locator: Locator) -> bool:
        try:
            return bool(
                locator.evaluate(
                    "(el) => { const o = el.options[el.selectedIndex]; "
                    "return !!o && o.textContent.trim() === '标准编号'; }"
                )
            )
        except PlaywrightError:
            return False

    def submit_query(self, std_no: str) -> None:
        """在索取记录页按标准编号提交查询（整帧刷新，URL 不变，等导航事件）。"""
        try:
            main = self._main()
            prop = self._locator.locate(main, DETAIL_PROPERTY_SPEC)
            try:
                prop.locator.select_option(label="标准编号")
                ok = self._selected_property_is_std_no(prop.locator)
                prop.confirm(ok)
                if not ok:
                    raise BusinessError("查询字段未选中「标准编号」")
            except (PlaywrightError, BusinessError):
                prop.confirm(False)
                raise
            query = self._locator.locate(main, DETAIL_QUERY_SPEC, standard_no=std_no)
            try:
                query.fill(std_no)
            except (PlaywrightError, BusinessError):
                query.confirm(False)
                raise
            button = self._locator.locate(main, DETAIL_SEARCH_SPEC)
            try:
                with self.page.expect_event(
                    "framenavigated",
                    predicate=lambda f: f.name == "mainFrame",
                    timeout=60000,
                ):
                    button.locator.click(timeout=60000)
            except PlaywrightError as exc:
                button.confirm(False)
                raise BusinessError(
                    f"索取记录中查询标准「{std_no}」失败：查询未提交"
                ) from exc
            button.confirm(True)
        except PlaywrightError as exc:
            raise BusinessError(
                f"索取记录中查询标准「{std_no}」失败：查询未提交"
            ) from exc

    def read_records(self) -> list[StandardInfo]:
        """读取结果表全部数据行的信息网编号与中文名称（名称取第一行）。"""
        main = self._main()
        infos: list[StandardInfo] = []
        try:
            resolved = self._locator.locate(main, DETAIL_TABLE_SPEC)
        except BusinessError:
            return []
        try:
            rows = resolved.locator.locator("tbody tr")
            for i in range(rows.count()):
                row = rows.nth(i)
                if row.locator("td").count() < 8:
                    continue
                info_no = row.locator("td:nth-child(3)").inner_text().strip()
                # 名称列是「中文名 + 换行 + 英文名」，只取第一行
                info_name = (
                    row.locator("td:nth-child(4)")
                    .inner_text()
                    .strip()
                    .splitlines()[0]
                    .strip()
                )
                if info_no and info_name:
                    infos.append(StandardInfo(std_no=info_no, std_name=info_name))
            resolved.confirm(True)
        except (PlaywrightError, IndexError):
            resolved.confirm(False)
        return infos

    def page_count_for(self, std_no: str) -> int | None:
        """查找匹配记录的第一条，返回第 6 列「标准页数」；无法解析返回 None。"""
        main = self._main()
        try:
            resolved = self._locator.locate(main, DETAIL_TABLE_SPEC)
        except BusinessError:
            return None
        try:
            rows = resolved.locator.locator("tbody tr")
            for i in range(rows.count()):
                row = rows.nth(i)
                if row.locator("td").count() < 8:
                    continue
                info_no = row.locator("td:nth-child(3)").inner_text().strip()
                info_name = (
                    row.locator("td:nth-child(4)")
                    .inner_text()
                    .strip()
                    .splitlines()[0]
                    .strip()
                )
                if not info_no or not info_name:
                    continue
                if not standard_numbers_match(std_no, info_no):
                    continue
                text = row.locator("td:nth-child(6)").inner_text().strip()
                match = re.search(r"\d+", text)
                resolved.confirm(True)
                return int(match.group()) if match else None
        except (PlaywrightError, IndexError):
            resolved.confirm(False)
            return None
        return None

    def wait_ms(self, ms: int) -> None:
        self.page.wait_for_timeout(ms)

    def _download_button(self) -> Locator:
        # 操作列：先是「已索取」图标，紧跟的 a 才是下载链接
        row = self._first_data_row(self._main())
        if row is None:
            raise BusinessError("索取记录中没有数据行，该标准可能尚未索取成功")
        return row.locator("td:nth-child(8) a").first

    def wait_download_ready(self, timeout_s: int = 180) -> None:
        """等「索取下载」出现；分段等待以便协作式取消及时生效。"""
        button = self._download_button()
        deadline = time.monotonic() + timeout_s
        while True:
            if self._cancel_check is not None:
                self._cancel_check()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise NoDownloadableFileError(
                    f"等待「索取下载」出现超时（{timeout_s} 秒）"
                )
            try:
                button.wait_for(
                    state="visible", timeout=max(1, int(min(1.0, remaining) * 1000))
                )
                break
            except PlaywrightTimeoutError:
                continue
            except PlaywrightError as exc:
                raise NoDownloadableFileError(
                    f"等待「索取下载」失败（{timeout_s} 秒）"
                ) from exc
        log.info("「索取下载」已出现")

    def download(self, folder: Path, filename: str) -> Path:
        """点击「索取下载」并保存到 folder/filename，返回保存路径。"""
        try:
            return save_download(self.page, self._download_button(), folder, filename)
        except PlaywrightError as exc:
            raise BusinessError(f"下载「{filename}」失败：未触发下载或超时") from exc
