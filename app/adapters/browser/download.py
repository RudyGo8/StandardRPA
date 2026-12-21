"""Playwright 下载文件保存。"""

from __future__ import annotations

from pathlib import Path

from playwright.sync_api import Locator, Page

from app.core.errors import BusinessError
from app.core.logger import get_logger

log = get_logger(__name__)


def save_download(
    page: Page,
    locator: Locator,
    folder: Path,
    filename: str,
    timeout_ms: int = 300_000,
) -> Path:
    """点击 locator 触发浏览器下载，并保存为 folder/filename，返回保存路径。"""
    folder.mkdir(parents=True, exist_ok=True)
    for ch in '\\/:*?"<>|':
        filename = filename.replace(ch, "_")
    target = folder / filename
    with page.expect_download(timeout=timeout_ms) as info:
        locator.click()
    info.value.save_as(target)
    if not target.is_file() or target.stat().st_size == 0:
        raise BusinessError(f"下载文件不存在或为空: {target}")
    log.info("下载完成: %s", target)
    return target
