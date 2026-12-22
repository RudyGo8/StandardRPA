"""索取记录页：查询信息网编号/名称、等待下载就绪、保存文件。"""

from __future__ import annotations

import re
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Frame, Locator, Page

from app.adapters.browser import save_download, wait_frame
from app.core.errors import BusinessError, NoDownloadableFileError
from app.core.logger import get_logger
from app.modules.standard.models import StandardInfo
from app.modules.standard.rules import standard_numbers_match

log = get_logger(__name__)

SELECT_PROPERTY = 'select[name="pager.property"]'
INPUT_KEYWORD = 'label.searchText input[name="pager.keyword"]'
SEARCH_BUTTON = "#searchButton1"


class DetailPage:
    def __init__(self, page: Page) -> None:
        self.page = page

    def _main(self) -> Frame:
        return wait_frame(self.page, "mainFrame")

    def _first_data_row(self, main: Frame) -> Locator | None:
        """结果表第一条数据行：第一个带 8 个单元格的 tr（第 1 个 tr 是表头）。"""
        try:
            rows = main.locator("table.listTable tbody tr")
            for i in range(rows.count()):
                row = rows.nth(i)
                if row.locator("td").count() >= 8:
                    return row
        except PlaywrightError:
            pass
        return None

    def submit_query(self, std_no: str) -> None:
        """在索取记录页按标准编号提交查询（整帧刷新，URL 不变，等导航事件）。"""
        try:
            main = self._main()
            main.locator(SELECT_PROPERTY).select_option(label="标准编号")
            main.locator(INPUT_KEYWORD).fill(std_no)
            with self.page.expect_event(
                "framenavigated",
                predicate=lambda f: f.name == "mainFrame",
                timeout=60000,
            ):
                main.locator(SEARCH_BUTTON).click(timeout=60000)
        except PlaywrightError as exc:
            raise BusinessError(
                f"索取记录中查询标准「{std_no}」失败：查询未提交"
            ) from exc

    def read_records(self) -> list[StandardInfo]:
        """读取结果表全部数据行的信息网编号与中文名称（名称取第一行）。"""
        main = self._main()
        infos: list[StandardInfo] = []
        try:
            rows = main.locator("table.listTable tbody tr")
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
        except (PlaywrightError, IndexError):
            pass
        return infos

    def page_count_for(self, std_no: str) -> int | None:
        """查找匹配记录的第一条，返回第 6 列「标准页数」；无法解析返回 None。"""
        main = self._main()
        try:
            rows = main.locator("table.listTable tbody tr")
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
                return int(match.group()) if match else None
        except (PlaywrightError, IndexError):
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
        """等「索取下载」出现；站点生成文件需要时间，用轮询等待代替固定 sleep。"""
        try:
            self._download_button().wait_for(state="visible", timeout=timeout_s * 1000)
        except PlaywrightError as exc:
            raise NoDownloadableFileError(
                f"等待「索取下载」出现超时（{timeout_s} 秒）"
            ) from exc
        log.info("「索取下载」已出现")

    def download(self, folder: Path, filename: str) -> Path:
        """点击「索取下载」并保存到 folder/filename，返回保存路径。"""
        try:
            return save_download(self.page, self._download_button(), folder, filename)
        except PlaywrightError as exc:
            raise BusinessError(f"下载「{filename}」失败：未触发下载或超时") from exc
