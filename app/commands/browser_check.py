"""Chromium 启动自检：验证当前运行环境（含打包后的 EXE）可实际启动浏览器。"""

from __future__ import annotations

import sys

from app.adapters.browser import BrowserSession
from app.core.exit_codes import EXIT_FAILURE, EXIT_OK
from app.core.logger import get_logger

log = get_logger(__name__)


def run_browser_check(args=None) -> int:
    try:
        with BrowserSession(headless=True) as session:
            page = session.page
            page.goto("about:blank")
            user_agent = page.evaluate("() => navigator.userAgent")
    except Exception as exc:
        log.exception("Chromium 启动自检失败")
        sys.stderr.write(f"Chromium 启动失败: {exc}\n")
        return EXIT_FAILURE
    sys.stdout.write(f"Chromium 启动成功: {user_agent}\n")
    return EXIT_OK
