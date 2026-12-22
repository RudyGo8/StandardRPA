"""登录页：带验证码登录，失败最多重试 3 次。"""

from __future__ import annotations

import time

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page

from app.adapters.captcha import solve_captcha
from app.core.config import get_settings
from app.core.errors import LoginError
from app.core.logger import get_logger

log = get_logger(__name__)

MAX_ATTEMPTS = 3


class LoginPage:
    def __init__(self, page: Page) -> None:
        self.page = page

    def is_logged_in(self) -> bool:
        """访问后台入口并等待真实业务 frame 出现，避免把失效外壳误判为已登录。"""
        cfg = get_settings()
        self.page.goto(cfg.root_url, wait_until="domcontentloaded", timeout=60000)
        if "admin!root.action" not in self.page.url:
            return False
        try:
            # 后台是 iframe + frameset，未加载完就操作会拿不到 menuFrame/mainFrame
            self.page.wait_for_function(
                "() => !!document.querySelector('iframe#main_div_warp')",
                timeout=30000,
            )
        except PlaywrightError:
            return False
        # 登录态失效时外壳仍可能存在，但内层 main.action 会返回 404/登录页，
        # 因此必须等 menuFrame 与 mainFrame 真正出现才判定为已登录。
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if (
                self.page.frame(name="menuFrame") is not None
                and self.page.frame(name="mainFrame") is not None
            ):
                return True
            self.page.wait_for_timeout(500)
        return False

    def session_expired(self) -> bool:
        """页面或任意 frame 被重定向到登录页时，视为运行期间登录态失效。"""
        marker = get_settings().login_url.split("?")[0]
        urls = [self.page.url, *(frame.url for frame in self.page.frames)]
        return any(marker in url for url in urls)

    def login(self) -> None:
        """登录；每次重试都重新打开登录页并重新取验证码。"""
        last_url = ""
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                cfg = get_settings()
                self.page.goto(
                    cfg.login_url, wait_until="domcontentloaded", timeout=60000
                )
                # 验证码图片异步加载，必须等 naturalWidth>0，否则截图会是空白
                self.page.wait_for_function(
                    "() => { const i = document.querySelector('#captchaImage');"
                    " return i && i.complete && i.naturalWidth > 0; }",
                    timeout=30000,
                )
                self.page.fill("#username", cfg.rpa_username)
                self.page.fill("#password", cfg.rpa_password)
                png = self.page.locator("#captchaImage").screenshot()
                code = solve_captcha(png, cfg.dashscope_api_key)
                self.page.fill("#captcha", code)
                # 按钮 JS 会把值拷进隐藏表单 #form1 再提交，密码在页面侧做 md5
                with self.page.expect_navigation(
                    timeout=60000, wait_until="domcontentloaded"
                ):
                    self.page.locator('form#forr input[onclick="sub()"]').click()
            except Exception as exc:  # noqa: BLE001 - 验证码识别/页面异常都算一次失败
                # 识别失败、接口异常、页面超时都算一次失败；只记异常类型，避免密码/验证码进日志
                log.warning(
                    "第 %d/%d 次登录失败（%s）",
                    attempt,
                    MAX_ATTEMPTS,
                    type(exc).__name__,
                )
                last_url = self.page.url
                continue

            if "admin!root.action" in self.page.url:
                log.info("登录成功（第 %d 次尝试）", attempt)
                return
            log.warning("第 %d/%d 次登录失败", attempt, MAX_ATTEMPTS)
            last_url = self.page.url

        raise LoginError(f"登录失败：已重试 {MAX_ATTEMPTS} 次，最后页面 {last_url}")
