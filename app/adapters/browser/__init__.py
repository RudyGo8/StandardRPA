"""浏览器适配层：Playwright 生命周期与通用下载能力。"""

from app.adapters.browser.download import save_download, save_download_suggested
from app.adapters.browser.session import BrowserSession, wait_frame

__all__ = [
    "BrowserSession",
    "save_download",
    "save_download_suggested",
    "wait_frame",
]
