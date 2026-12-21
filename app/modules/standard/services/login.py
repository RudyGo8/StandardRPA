"""登录能力：复用登录态，失效时自动登录并支持运行期间有限次数恢复。"""

from __future__ import annotations

from app.adapters.browser import BrowserSession
from app.core.logger import get_logger
from app.modules.standard.pages.login import LoginPage

log = get_logger(__name__)

MAX_RECOVERIES = 2


class LoginService:
    """保证浏览器会话处于已登录状态。"""

    def __init__(
        self, session: BrowserSession, max_recoveries: int = MAX_RECOVERIES
    ) -> None:
        self._session = session
        self._max_recoveries = max_recoveries
        self._recoveries = 0

    def ensure_logged_in(self) -> None:
        """复用登录态，但必须验证有效性；失效则重新登录并落盘。"""
        login_page = LoginPage(self._session.page)
        if login_page.is_logged_in():
            log.info("复用已有登录态")
            return
        login_page.login()
        self._session.save_state()

    def recover_if_expired(self) -> bool:
        """运行中检测到登录态失效时重新登录；超过次数上限或未失效返回 False。"""
        if self._recoveries >= self._max_recoveries:
            log.warning("登录态恢复次数已达上限（%d 次）", self._max_recoveries)
            return False
        login_page = LoginPage(self._session.page)
        if not login_page.session_expired():
            return False
        self._recoveries += 1
        log.warning(
            "检测到登录态失效，尝试第 %d/%d 次重新登录",
            self._recoveries,
            self._max_recoveries,
        )
        login_page.login()
        self._session.save_state()
        return True
