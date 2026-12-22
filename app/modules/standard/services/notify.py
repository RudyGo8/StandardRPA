"""通知能力：飞书群消息；发送结果独立记录，失败/未知不影响业务状态。"""

from __future__ import annotations

import datetime

from app.adapters.feishu.message import MessageClient
from app.core.errors import OutcomeUnknownError
from app.core.logger import get_logger
from app.modules.standard.models import SendOutcome

log = get_logger(__name__)


class NotificationService:
    """统一封装业务通知文案，返回发送结果（sent/failed/unknown/skipped）。"""

    def __init__(self, message: MessageClient, *, dry_run: bool = False) -> None:
        self._message = message
        self._dry_run = dry_run

    def send(self, text: str) -> SendOutcome:
        if self._dry_run:
            log.info("[dry-run] 不发送飞书消息: %s", text)
            return SendOutcome.SKIPPED
        try:
            self._message.send_text(text)
            return SendOutcome.SENT
        except OutcomeUnknownError:
            log.warning("飞书通知发送结果未知: %s", text, exc_info=True)
            return SendOutcome.UNKNOWN
        except Exception:
            log.warning("飞书告警发送失败: %s", text, exc_info=True)
            return SendOutcome.FAILED

    def no_demands(self, now: datetime.datetime) -> SendOutcome:
        return self.send(
            f"日常外部国行标准{now:%Y-%m-%d %H:%M}已审查，无新标准需求出现！"
        )

    def empty_std_no(self, created: datetime.datetime) -> SendOutcome:
        return self.send(
            f"采集表提交时间为{created:%Y-%m-%d %H:%M}的标准编号为空，请注意排查！"
        )

    def not_found(self, std_no: str) -> SendOutcome:
        return self.send(f"日常标准号{std_no}标准检索不到，请及时处理！")

    def multiple(self, std_no: str) -> SendOutcome:
        return self.send(f"日常标准号为 {std_no} 标准检索到多个服务，请人工审查执行！")

    def unexpected_service(self, std_no: str) -> SendOutcome:
        return self.send(f"日常标准号{std_no}点击服务后未出现预期提示，请人工确认！")

    def failed(self, std_no: str, exc: Exception) -> SendOutcome:
        return self.send(f"日常标准号{std_no}处理失败：{exc}")

    def failed_unexpected(self, std_no: str, exc: Exception) -> SendOutcome:
        return self.send(f"日常标准号{std_no}处理异常：{type(exc).__name__}")

    def needs_review(self, std_no: str, reason: str) -> SendOutcome:
        return self.send(f"日常标准号{std_no}操作结果未确认，请人工核验：{reason}")

    def completed(self, std_no: str) -> SendOutcome:
        return self.send(
            f"日常标准检索-标准号为 {std_no} 的标准检索完成并上传知识库，请及时关注！"
        )

    def login_failed(self) -> SendOutcome:
        return self.send("日常国行标准登录验证码AI识别失败，请重人工执行验证！")

    # ---- 月度查新（文案与原月度 RPA 对齐） ----

    def monthly_login_failed(self) -> SendOutcome:
        return self.send("外部国行标准登录验证码AI识别失败，请重人工执行验证！")

    def monthly_empty_replacement(self, source_std_no: str) -> SendOutcome:
        return self.send(
            f"源标准编号{source_std_no}已作废，代替标准号为空，请注意排查！"
        )

    def monthly_multiple(self, replacement_std_no: str) -> SendOutcome:
        return self.send(
            f"月度标准号为 {replacement_std_no} 标准检索到多个服务，请人工审查执行！"
        )

    def monthly_not_found(
        self, source_std_no: str, replacement_std_no: str
    ) -> SendOutcome:
        return self.send(
            f"源标准号{source_std_no}的代替标准号为{replacement_std_no} 标准检索不到，请及时处理"
        )

    def monthly_unexpected_service(self, replacement_std_no: str) -> SendOutcome:
        return self.send(
            f"月度标准号为 {replacement_std_no} 点击服务后未出现预期提示，请人工确认！"
        )

    def monthly_failed(
        self, source_std_no: str, replacement_std_no: str, exc: Exception
    ) -> SendOutcome:
        return self.send(
            f"月度标准号{source_std_no}（代替标准号{replacement_std_no}）处理失败：{exc}"
        )

    def monthly_failed_unexpected(
        self, source_std_no: str, replacement_std_no: str, exc: Exception
    ) -> SendOutcome:
        return self.send(
            f"月度标准号{source_std_no}（代替标准号{replacement_std_no}）处理异常：{type(exc).__name__}"
        )

    def monthly_needs_review(
        self, source_std_no: str, replacement_std_no: str, reason: str
    ) -> SendOutcome:
        return self.send(
            f"月度标准号{source_std_no}（代替标准号{replacement_std_no}）操作结果未确认，请人工核验：{reason}"
        )

    def monthly_completed(
        self, source_std_no: str, replacement_std_no: str
    ) -> SendOutcome:
        return self.send(
            f"月度标准查新-源标准号为{source_std_no}的代替标准号{replacement_std_no}检索完成并上传知识库，请及时关注！"
        )
