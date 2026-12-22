"""Playwright 下载文件保存：安全文件名与原子落盘。"""

from __future__ import annotations

import re
from pathlib import Path

from playwright.sync_api import Locator, Page

from app.core.errors import BusinessError
from app.core.logger import get_logger

log = get_logger(__name__)

_WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def sanitize_filename(filename: str, max_length: int = 120) -> str:
    """生成安全的本地文件名：替换非法/控制字符、规避 Windows 保留名、限制长度。"""
    name = filename.strip()
    for ch in '\\/:*?"<>|':
        name = name.replace(ch, "_")
    name = re.sub(r"[\x00-\x1f]", "_", name).rstrip(" .")
    if not name:
        name = "download"
    stem = Path(name).stem
    suffix = Path(name).suffix
    if stem.upper() in _WINDOWS_RESERVED:
        stem = f"_{stem}"
    if len(stem) + len(suffix) > max_length:
        keep = max(1, max_length - len(suffix))
        stem = stem[:keep]
    result = f"{stem}{suffix}".rstrip(" .")
    return result or "download"


def _save_download_object(download, folder: Path, filename: str) -> Path:
    """把 Playwright Download 原子保存为 folder/filename，返回最终路径。"""
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / sanitize_filename(filename)
    try:
        target.resolve().relative_to(folder.resolve())
    except ValueError as exc:
        raise BusinessError(f"下载文件名越界: {filename}") from exc

    temp = target.with_name(f"{target.name}.part")
    try:
        download.save_as(temp)
        if not temp.is_file() or temp.stat().st_size == 0:
            raise BusinessError(f"下载文件不存在或为空: {target}")
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
    log.info("下载完成: %s", target)
    return target


def save_download(
    page: Page,
    locator: Locator,
    folder: Path,
    filename: str,
    timeout_ms: int = 300_000,
) -> Path:
    """点击 locator 触发下载，原子保存到 folder/filename，返回最终路径。"""
    with page.expect_download(timeout=timeout_ms) as info:
        locator.click()
    return _save_download_object(info.value, folder, filename)


def save_download_suggested(
    page: Page,
    locator: Locator,
    folder: Path,
    filename_stem: str,
    timeout_ms: int = 300_000,
) -> Path:
    """点击 locator 触发下载，沿用服务端建议扩展名，按 filename_stem 原子保存。"""
    with page.expect_download(timeout=timeout_ms) as info:
        locator.click()
    suffix = Path(info.value.suggested_filename or "").suffix or ".xlsx"
    return _save_download_object(info.value, folder, f"{filename_stem}{suffix}")
