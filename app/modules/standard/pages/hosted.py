"""托管标准管理页：导出 Excel、按编号查询并删除旧托管标准。"""

from __future__ import annotations

import time
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Frame, Locator, Page

from app.adapters.browser import save_download_suggested, wait_frame
from app.core.errors import BusinessError, OutcomeUnknownError
from app.core.logger import get_logger

log = get_logger(__name__)

MANAGED_URL_MARKER = "hosting!list.action"
EXPORT_LINK = "div.listBar h1 a"
KEYWORD_INPUT = 'input[name="pager.keyword"]'
SEARCH_BUTTON = "#searchButton, #searchButton1"
DELETE_BUTTON = "input.deleteButton"


def _xpath_literal(value: str) -> str:
    """把任意字符串转成 XPath 字面量（兼容单/双引号）。"""
    if "'" not in value:
        return f"'{value}'"
    if '"' not in value:
        return f'"{value}"'
    parts = value.split("'")
    pieces = [f"'{part}'" for part in parts]
    joined = ', "\'", '.join(pieces)
    return f"concat({joined})"


class HostedPage:
    def __init__(self, page: Page) -> None:
        self.page = page

    def _main(self) -> Frame:
        return wait_frame(self.page, "mainFrame")

    def _menu(self) -> Frame:
        return wait_frame(self.page, "menuFrame")

    def open_managed(self) -> None:
        """菜单「标准托管 → 托管标准管理」，等导出按钮出现。"""
        menu = self._menu()
        link = menu.locator("dd a", has_text="托管标准管理").first
        self._main()
        try:
            if not link.is_visible():
                menu.locator("dt span", has_text="标准托管").first.click()
            link.wait_for(state="visible", timeout=15000)
            with self.page.expect_event(
                "framenavigated",
                predicate=lambda f: f.name == "mainFrame",
                timeout=60000,
            ):
                link.click()
        except PlaywrightError as exc:
            raise BusinessError("菜单中未找到「标准托管 → 托管标准管理」") from exc

        try:
            main = self._main()
            main.wait_for_load_state("domcontentloaded", timeout=30000)
            main.wait_for_url(lambda url: MANAGED_URL_MARKER in url, timeout=30000)
            main.locator(EXPORT_LINK).first.wait_for(state="visible", timeout=60000)
        except PlaywrightError as exc:
            raise BusinessError("打开「托管标准管理」页失败：导出按钮未出现") from exc

    def download_export(
        self,
        folder: Path,
        filename_stem: str,
        timeout_ms: int = 120_000,
    ) -> Path:
        """点击「导出Excel」下载托管标准清单，按服务端扩展名保存。"""
        link = self._main().locator(EXPORT_LINK).first
        try:
            link.wait_for(state="visible", timeout=20000)
            return save_download_suggested(
                self.page, link, folder, filename_stem, timeout_ms=timeout_ms
            )
        except PlaywrightError as exc:
            raise BusinessError("导出托管标准 Excel 失败：未触发下载或超时") from exc

    def _fill_and_search(self, std_no: str) -> None:
        main = self._main()
        keyword = main.locator(KEYWORD_INPUT).first
        try:
            keyword.wait_for(state="visible", timeout=20000)
            keyword.fill(std_no)
            main.locator(SEARCH_BUTTON).first.wait_for(state="visible", timeout=20000)
            main.locator(SEARCH_BUTTON).first.click(timeout=20000)
        except PlaywrightError as exc:
            raise BusinessError(
                "托管标准管理页查询失败：搜索框或搜索按钮不可用"
            ) from exc
        self.page.wait_for_timeout(1000)
        try:
            self._main().wait_for_load_state("domcontentloaded", timeout=15000)
        except PlaywrightError:
            pass

    def _row_checkbox(self, std_no: str, timeout_ms: int = 20000) -> Locator | None:
        literal = _xpath_literal(std_no)
        xpath = (
            f"xpath=//a[normalize-space(.)={literal}]"
            "/ancestor::tr[1]/td[1]//input[@type='checkbox']"
        )
        box = self._main().locator(xpath).first
        try:
            box.wait_for(state="visible", timeout=timeout_ms)
            return box
        except PlaywrightError:
            return None

    def delete_managed(self, std_no: str) -> None:
        """按源标准编号查询、勾选并删除托管记录，自动确认弹窗并核验结果。"""
        # 下载/归档后当前 mainFrame 可能停在索取记录等页面，先回到托管标准管理
        self.open_managed()
        self._fill_and_search(std_no)
        box = self._row_checkbox(std_no)
        if box is None:
            raise BusinessError(f"托管标准管理中未找到源标准「{std_no}」")
        try:
            box.check(timeout=10000)
        except PlaywrightError as exc:
            raise BusinessError(f"勾选托管标准「{std_no}」失败") from exc

        dialogs: list[str] = []

        def on_dialog(dialog) -> None:
            dialogs.append(dialog.message)
            dialog.accept()

        self.page.on("dialog", on_dialog)
        try:
            main = self._main()
            main.locator(DELETE_BUTTON).first.wait_for(state="visible", timeout=20000)
            main.locator(DELETE_BUTTON).first.click(timeout=20000)
            self.page.wait_for_timeout(800)
            if not dialogs:
                # 兼容非原生确认框：与原 RPA 一致，用两次 Enter 确认
                self.page.keyboard.press("Enter")
                self.page.wait_for_timeout(600)
                self.page.keyboard.press("Enter")
                self.page.wait_for_timeout(600)
            else:
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and len(dialogs) < 2:
                    self.page.wait_for_timeout(150)
        except PlaywrightError as exc:
            raise OutcomeUnknownError(
                f"删除托管标准「{std_no}」结果未知：{type(exc).__name__}"
            ) from exc
        finally:
            self.page.remove_listener("dialog", on_dialog)
        log.info("已提交删除托管标准: %s（弹窗数=%d）", std_no, len(dialogs))

        try:
            self._fill_and_search(std_no)
            deadline = time.monotonic() + 5
            still = self._row_checkbox(std_no, timeout_ms=2000)
            while still is not None and time.monotonic() < deadline:
                self.page.wait_for_timeout(500)
                still = self._row_checkbox(std_no, timeout_ms=1500)
        except (PlaywrightError, BusinessError) as exc:
            raise OutcomeUnknownError(
                f"删除托管标准「{std_no}」后核验失败：{type(exc).__name__}"
            ) from exc
        if still is not None:
            raise BusinessError(f"删除托管标准失败：源标准「{std_no}」仍在托管列表中")
        log.info("已确认托管标准删除成功: %s", std_no)
