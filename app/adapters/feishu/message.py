"""飞书群机器人消息通知：文本与 Interactive Card 发送。"""

from __future__ import annotations

from app.adapters.feishu.http import FeishuHttp, RequestMode
from app.core.logger import get_logger

log = get_logger(__name__)


class MessageClient:
    """通过群机器人 Webhook 发送消息（非幂等写，结果未知抛 OutcomeUnknownError）。"""

    def __init__(self, http: FeishuHttp, webhook_url: str) -> None:
        self._http = http
        self._webhook_url = webhook_url

    def send_text(self, text: str) -> None:
        """发送群文本消息；接口返回业务错误时抛 BusinessError，结果未知抛 OutcomeUnknownError。"""
        self._http.request(
            "POST",
            self._webhook_url,
            body={"msg_type": "text", "content": {"text": text}},
            mode=RequestMode.NON_IDEMPOTENT,
        )
        log.info("已发送飞书群消息")

    def send_card(self, card: dict) -> None:
        """发送群 Interactive Card 消息；异常分类与 send_text 一致。"""
        self._http.request(
            "POST",
            self._webhook_url,
            body={"msg_type": "interactive", "card": card},
            mode=RequestMode.NON_IDEMPOTENT,
        )
        log.info("已发送飞书群卡片消息")
