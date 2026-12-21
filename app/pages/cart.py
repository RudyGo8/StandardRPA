"""购物车与索取：判定加购结果、托管下单、去结算、进入索取记录。"""

from __future__ import annotations

import time

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Frame, FrameLocator, Locator, Page

from app.core.config import settings
from app.core.errors import BusinessError
from app.core.logger import get_logger
from app.services.browser import wait_frame

log = get_logger(__name__)

# 点「服务」后站点先返回「系统正在处理，请稍等」，实测约 14 秒才出最终提示
SERVICE_TIMEOUT_S = 45
# 菜单「索取记录」跳转后，mainFrame 落到订单列表页的 URL 特征
REQUEST_RECORDS_URL = "order!shoppingOrderStandard.action"


class CartPage:
    def __init__(self, page: Page) -> None:
        self.page = page

    def _main(self) -> Frame:
        """每次重新取 mainFrame，导航后旧引用可能失效。"""
        return wait_frame(self.page, "mainFrame")

    def _menu(self) -> Frame:
        return wait_frame(self.page, "menuFrame")

    def _popup(self) -> FrameLocator:
        """mainFrame 里的弹窗 iframe；弹窗内容会换，用 frame_locator 每次重新定位。"""
        return self.page.frame_locator("frame[name='mainFrame']").frame_locator(
            "#windown-content iframe"
        )

    def wait_service_result(self, timeout_s: int = SERVICE_TIMEOUT_S) -> str:
        """等点击「服务」后的结果。

        实测站点先弹「系统正在处理，请稍等」，约 14 秒后才给最终提示。
        返回 "requested"（已在索取列表）/ "added"（已加入购物车）/ ""（超时未识别）。
        """
        end = time.monotonic() + timeout_s
        while time.monotonic() < end:
            text = self._dialog_text()
            if "已在标准索取列表" in text:
                return "requested"
            if "已加入购物车" in text or self._continue_search_visible():
                return "added"
            self.page.wait_for_timeout(500)
        return ""

    def _dialog_text(self) -> str:
        """mainFrame 里的消息弹窗文本；没有弹窗或仍是「稍等」提示返回空串。"""
        try:
            dialog = self._main().locator("div.dialogContent.dialogsuccessIcon")
            if dialog.count() and dialog.first.is_visible():
                text = dialog.first.inner_text().strip()
                return "" if "稍等" in text else text
        except PlaywrightError:
            pass
        return ""

    def _continue_search_button(self) -> Locator:
        """「已加入购物车」弹窗里的「继续检索」图标（位于弹窗 iframe 内）。"""
        return self._popup().locator("div.operateBar img").nth(1)

    def _continue_search_visible(self) -> bool:
        try:
            button = self._continue_search_button()
            return button.count() > 0 and button.first.is_visible()
        except PlaywrightError:
            return False

    def added_to_cart(self) -> bool:
        return self.wait_service_result() == "added"

    def already_requested(self) -> bool:
        return self.wait_service_result() == "requested"

    def order(self, std_no: str) -> None:
        """托管下单：继续检索 → 托管 → 托管时间 → 确定 → 查看购物车 → 勾选 → 去结算 → 立即索取 → 确定。"""
        log.info("开始托管下单: %s", std_no)
        self._continue_search()

        # 1. 结果表行内的「托管」图标，用图标 src 定位，不依赖操作列的顺序
        tuoguan = (
            self._main()
            .locator("xpath=//a[.//img[contains(@src,'btn_tuoguan.gif')]]")
            .first
        )
        try:
            tuoguan.wait_for(state="visible", timeout=15000)
            tuoguan.click()
        except PlaywrightError as exc:
            raise BusinessError(
                f"标准「{std_no}」：结果表中未找到「托管」按钮"
            ) from exc

        # 2-4. 托管时间 → 确定 → 查看购物车（弹窗 iframe）
        popup = self._popup()
        try:
            days = popup.locator("#depositeTime").first
            days.wait_for(state="visible", timeout=15000)
            days.click()
            days.fill(str(settings.hostel_days))
            popup.locator("div.buttonArea input:nth-child(1)").first.click(
                timeout=15000
            )
            view_cart = popup.locator("input[value='查看购物车']").first
            view_cart.wait_for(state="visible", timeout=30000)
            view_cart.click(timeout=30000)
        except PlaywrightError as exc:
            raise BusinessError(f"标准「{std_no}」：托管弹窗操作失败或超时") from exc

        # 5. 购物车页在 mainFrame，勾选该标准的「托管」和「索取」两行
        try:
            self._main().locator("table.listTable").first.wait_for(
                state="visible", timeout=30000
            )
        except PlaywrightError as exc:
            raise BusinessError(
                f"标准「{std_no}」：查看购物车后未进入购物车页"
            ) from exc
        for kind in ("托管", "索取"):
            self._check_cart_row(std_no, kind)

        # 6. 去结算 → 立即索取 → 确定
        try:
            self._main().locator("a#jiesuan img").first.click(timeout=30000)
            shuiyin = self._popup().locator("img#shuiyin").first
            shuiyin.wait_for(state="visible", timeout=30000)
            shuiyin.click(timeout=30000)
            confirm = (
                self._main().locator("input.formButton.messageButton.windowClose").first
            )
            confirm.wait_for(state="visible", timeout=30000)
            confirm.click(timeout=30000)
        except PlaywrightError as exc:
            raise BusinessError(
                f"标准「{std_no}」：去结算/立即索取流程失败或超时"
            ) from exc

        log.info("托管下单完成: %s", std_no)

    def _continue_search(self) -> None:
        """点弹窗里的「继续检索」按钮，回到检索结果页。"""
        try:
            button = self._continue_search_button()
            button.first.wait_for(state="visible", timeout=15000)
            button.first.click(timeout=10000)
        except PlaywrightError as exc:
            raise BusinessError("「已加入购物车」弹窗中未找到「继续检索」按钮") from exc

    def _check_cart_row(self, std_no: str, kind: str) -> None:
        """勾选购物车中该标准对应类型（托管/索取）的行。"""
        xpath = (
            "xpath=//table[contains(@class,'listTable')]//tr["
            f"td[3]/a[contains(normalize-space(.),'{std_no}')] and "
            f"td[5][normalize-space(.)='{kind}']]/td[1]/input[@type='checkbox']"
        )
        box = self._main().locator(xpath).first
        try:
            box.wait_for(state="visible", timeout=15000)
            box.check()
        except PlaywrightError as exc:
            raise BusinessError(f"购物车中未找到标准「{std_no}」的{kind}行") from exc
        log.info("已勾选购物车行: %s（%s）", std_no, kind)

    def goto_request_records(self) -> None:
        """关掉残留弹窗，从菜单进入「标准提供 → 索取记录」。"""
        try:
            # 有「已在索取列表」等弹窗时先关闭；没有则直接继续
            self._main().locator("div.dialogClose:visible").first.click(timeout=3000)
        except PlaywrightError:
            pass

        menu = self._menu()
        records = menu.locator("dd a", has_text="索取记录").first
        try:
            # 菜单可能已展开，此时再点 dt 反而会收起
            if not records.is_visible():
                menu.locator("dt span", has_text="标准提供").first.click()
            records.wait_for(state="visible", timeout=15000)
            records.click()
        except PlaywrightError as exc:
            raise BusinessError("菜单中未找到「标准提供 → 索取记录」") from exc

        # 等 mainFrame 真正落到订单列表页，避免在上一个页面继续操作
        end = time.monotonic() + 60
        while time.monotonic() < end:
            try:
                main = self.page.frame(name="mainFrame")
                if (
                    main is not None
                    and REQUEST_RECORDS_URL in main.url
                    and main.locator('select[name="pager.property"]').count() > 0
                ):
                    return
            except PlaywrightError:
                pass
            self.page.wait_for_timeout(300)
        raise BusinessError("打开「索取记录」页失败：订单列表未加载完成")
