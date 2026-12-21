"""飞书适配层：认证、HTTP、多维表格、知识库、消息通知。"""

from app.adapters.feishu.auth import FeishuAuth
from app.adapters.feishu.bitable import BitableClient
from app.adapters.feishu.client import FeishuClient
from app.adapters.feishu.http import FeishuHttp
from app.adapters.feishu.message import MessageClient
from app.adapters.feishu.wiki import WikiClient

__all__ = [
    "BitableClient",
    "FeishuAuth",
    "FeishuClient",
    "FeishuHttp",
    "MessageClient",
    "WikiClient",
]
