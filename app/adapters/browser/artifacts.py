"""失败现场采集：按配置保存截图与脱敏元数据，登录页面不采集。"""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Page

from app.adapters.browser.download import sanitize_filename
from app.core.logger import get_logger

log = get_logger(__name__)


def cleanup_artifacts(
    directory: Path, retention_days: int, now_ts: float | None = None
) -> int:
    """删除超过保留天数的现场文件，返回删除数量。"""
    if retention_days < 0 or not directory.is_dir():
        return 0
    cutoff = (now_ts if now_ts is not None else time.time()) - retention_days * 86400
    removed = 0
    for path in directory.rglob("*"):
        if not path.is_file():
            continue
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            pass
    return removed


def _safe_url(url: str) -> str:
    """仅保留 scheme/host/path，去掉可能含 token 的查询参数与片段。"""
    parts = urlsplit(url)
    return (
        f"{parts.scheme}://{parts.netloc}{parts.path}" if parts.scheme else parts.path
    )


class ArtifactService:
    """浏览器自动化异常时保存现场；任何失败都只记日志，不覆盖原始异常。"""

    def __init__(
        self,
        page: Page,
        *,
        enabled: bool = True,
        directory: Path,
        retention_days: int = 7,
        save_html: bool = False,
        login_url: str = "",
    ) -> None:
        self._page = page
        self._enabled = enabled
        self._directory = directory
        self._retention_days = retention_days
        self._save_html = save_html
        self._login_marker = login_url.split("?")[0] if login_url else ""

    def _is_sensitive_page(self) -> bool:
        urls = [self._page.url]
        urls.extend(frame.url for frame in getattr(self._page, "frames", []) or [])
        for url in urls:
            lowered = url.lower()
            if self._login_marker and self._login_marker in url:
                return True
            if "login" in lowered or "passport" in lowered:
                return True
        return False

    def capture(
        self,
        *,
        record_id: str,
        std_no: str,
        error_type: str,
        stage: str = "",
    ) -> Path | None:
        """保存截图与脱敏元数据；登录相关页面或失败时返回 None。"""
        if not self._enabled:
            return None
        try:
            if self._is_sensitive_page():
                log.warning("检测到登录/凭证页面，跳过异常现场采集")
                return None
            now = datetime.now()
            day_dir = self._directory / f"{now:%Y%m%d}"
            day_dir.mkdir(parents=True, exist_ok=True)
            safe_std = sanitize_filename(std_no or "unknown", 40)
            stem = f"{now:%H%M%S}_{safe_std}"
            screenshot = day_dir / f"{stem}.png"
            self._page.screenshot(path=str(screenshot), full_page=False)
            meta = {
                "captured_at": now.isoformat(timespec="seconds"),
                "record_id": record_id,
                "std_no": std_no,
                "error_type": error_type,
                "stage": stage,
                "url": _safe_url(self._page.url),
            }
            (day_dir / f"{stem}.json").write_text(
                json.dumps(meta, ensure_ascii=False), encoding="utf-8"
            )
            if self._save_html:
                html = self._page.content()
                (day_dir / f"{stem}.html").write_text(html[:200_000], encoding="utf-8")
            cleanup_artifacts(self._directory, self._retention_days, now.timestamp())
            return screenshot
        except Exception:
            log.warning("保存异常现场失败", exc_info=True)
            return None
