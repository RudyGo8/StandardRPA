"""通知能力：飞书群消息；发送失败不影响业务状态。"""

from __future__ import annotations

import datetime

from app.adapters.feishu.message import MessageClient
from app.core.logger import get_logger

log = get_logger(__name__)


class NotificationService:
    """统一封装业务通知文案；发送失败只记日志并返回 False，dry-run 不实际发送。"""

    def __init__(self, message: MessageClient, *, dry_run: bool = False) -> None:
        self._message = message
        self._dry_run = dry_run

    def send(self, text: str) -> bool:
        """发送群文本消息，返回是否发送成功；任何发送异常都被吞掉并记录日志。"""
        if self._dry_run:
            log.info("[dry-run] 不发送飞书消息: %s", text)
            return False
        try:
            self._message.send_text(text)
            return True
        except Exception:
            log.warning("飞书告警发送失败: %s", text, exc_info=True)
            return False

    def no_demands(self, now: datetime.datetime) -> bool:
        return self.send(
            f"日常外部国行标准{now:%Y-%m-%d %H:%M}已审查，无新标准需求出现！"
        )

    def empty_std_no(self, created: datetime.datetime) -> bool:
        return self.send(
            f"采集表提交时间为{created:%Y-%m-%d %H:%M}的标准编号为空，请注意排查！"
        )

    def not_found(self, std_no: str) -> bool:
        return self.send(f"日常标准号{std_no}标准检索不到，请及时处理！")

    def multiple(self, std_no: str) -> bool:
        return self.send(f"日常标准号为 {std_no} 标准检索到多个服务，请人工审查执行！")

    def unexpected_service(self, std_no: str) -> bool:
        return self.send(f"日常标准号{std_no}点击服务后未出现预期提示，请人工确认！")

    def failed(self, std_no: str, exc: Exception) -> bool:
        return self.send(f"日常标准号{std_no}处理失败：{exc}")

    def failed_unexpected(self, std_no: str, exc: Exception) -> bool:
        return self.send(f"日常标准号{std_no}处理异常：{type(exc).__name__}")

    def completed(self, std_no: str) -> bool:
        return self.send(
            f"日常标准检索-标准号为 {std_no} 的标准检索完成并上传知识库，请及时关注！"
        )

    def login_failed(self) -> bool:
        return self.send("日常国行标准登录验证码AI识别失败，请重人工执行验证！")
