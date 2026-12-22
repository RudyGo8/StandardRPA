"""浏览器会话：启动、复用登录态文件、保证退出。"""

from __future__ import annotations

import time
from typing import Self

from playwright.sync_api import (
    Browser,
    BrowserContext,
    Frame,
    Page,
    Playwright,
    sync_playwright,
)

from app.core.config import configure_frozen_playwright_browsers_path, get_settings
from app.core.errors import BusinessError
from app.core.logger import get_logger

log = get_logger(__name__)


def wait_frame(page: Page, name: str, timeout_s: int = 30) -> Frame:
    """等命名 frame 出现。frameset 是异步加载的，刚导航完 page.frame() 可能返回 None。"""
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        frame = page.frame(name=name)
        if frame is not None:
            return frame
        page.wait_for_timeout(200)
    raise BusinessError(
        f"等待 frame「{name}」超时（{timeout_s} 秒），页面可能未登录或未加载完成"
    )


class BrowserSession:
    """with 结束后一定关闭浏览器，避免进程泄漏。"""

    def __init__(self, headless: bool | None = None) -> None:
        cfg = get_settings()
        self.headless = cfg.headless if headless is None else headless
        self._pw: Playwright | None = None
        self._browser: Browser | None = None
        self._ctx: BrowserContext | None = None
        self._page: Page | None = None

    @property
    def page(self) -> Page:
        if self._page is None:
            raise RuntimeError("浏览器尚未启动")
        return self._page

    def __enter__(self) -> Self:
        configure_frozen_playwright_browsers_path()
        self._pw = sync_playwright().start()
        try:
            cfg = get_settings()
            self._browser = self._pw.chromium.launch(
                headless=self.headless, slow_mo=cfg.slow_mo_ms
            )
            kwargs: dict = {
                "ignore_https_errors": cfg.ignore_https_errors,
                "viewport": {"width": 1440, "height": 900},
            }
            if cfg.state_file.exists():
                kwargs["storage_state"] = str(cfg.state_file)
            self._ctx = self._browser.new_context(**kwargs)
            self._page = self._ctx.new_page()
        except Exception:
            # 启动失败也要释放已创建的 Playwright 资源
            self._cleanup()
            raise
        log.info("浏览器已启动 headless=%s", self.headless)
        return self

    def save_state(self) -> None:
        """保存当前登录态到配置文件指定的状态文件。"""
        if self._ctx is None:
            return
        state_file = get_settings().state_file
        state_file.parent.mkdir(parents=True, exist_ok=True)
        self._ctx.storage_state(path=str(state_file))

    def __exit__(self, *exc) -> None:
        try:
            self.save_state()
        except Exception:  # 登录态保存失败不能影响退出
            log.warning("登录态保存失败", exc_info=True)
        self._cleanup()
        log.info("浏览器已关闭")

    def _cleanup(self) -> None:
        for closer in (self._ctx, self._browser):
            try:
                if closer is not None:
                    closer.close()
            except Exception:
                log.warning("浏览器资源关闭异常", exc_info=True)
        try:
            if self._pw is not None:
                self._pw.stop()
        except Exception:
            log.warning("Playwright 停止异常", exc_info=True)
        self._ctx = None
        self._browser = None
        self._page = None
        self._pw = None
