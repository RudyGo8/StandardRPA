"""飞书客户端门面：按职责组合认证、HTTP、多维表格、知识库、消息模块。"""

from __future__ import annotations

from typing import Self

import httpx

from app.adapters.feishu.auth import FeishuAuth
from app.adapters.feishu.bitable import BitableClient
from app.adapters.feishu.http import FeishuHttp
from app.adapters.feishu.message import MessageClient
from app.adapters.feishu.wiki import WikiClient
from app.core.config import Settings, get_settings


class FeishuClient:
    """持有飞书各职责客户端并管理底层 HTTP 生命周期。"""

    def __init__(
        self,
        config: Settings | None = None,
        http: httpx.Client | None = None,
    ) -> None:
        cfg = config or get_settings()
        self.http = FeishuHttp(http)
        self.auth = FeishuAuth(self.http, cfg.feishu_app_id, cfg.feishu_app_secret)
        self.bitable = BitableClient(self.http, self.auth, cfg.feishu_app_token)
        self.wiki = WikiClient(
            self.http,
            self.auth,
            space_id=cfg.wiki_space_id,
            parent_token=cfg.wiki_parent_token,
            upload_folder_name=cfg.upload_folder_name,
        )
        self.message = MessageClient(self.http, cfg.feishu_webhook)

    def close(self) -> None:
        self.http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc) -> None:
        self.close()
