"""飞书群机器人消息通知。"""

from __future__ import annotations

from app.adapters.feishu.http import FeishuHttp
from app.core.logger import get_logger

log = get_logger(__name__)


class MessageClient:
    """通过群机器人 Webhook 发送纯文本消息。"""

    def __init__(self, http: FeishuHttp, webhook_url: str) -> None:
        self._http = http
        self._webhook_url = webhook_url

    def send_text(self, text: str) -> None:
        """发送群文本消息；接口返回业务错误时抛 BusinessError。"""
        # 响应成功码由 FeishuHttp 校验，失败会抛 BusinessError
        self._http.request(
            "POST",
            self._webhook_url,
            body={"msg_type": "text", "content": {"text": text}},
        )
        log.info("已发送飞书群消息")
