"""飞书认证：tenant_access_token 获取与缓存。"""

from __future__ import annotations

import time

from app.adapters.feishu.http import BASE_URL, FeishuHttp
from app.core.errors import BusinessError


class FeishuAuth:
    """管理应用 tenant_access_token，并在过期前自动刷新。"""

    def __init__(self, http: FeishuHttp, app_id: str, app_secret: str) -> None:
        self._http = http
        self._app_id = app_id
        self._app_secret = app_secret
        self._token: str | None = None
        self._token_expires_at = 0.0

    def headers(self) -> dict[str, str]:
        """返回带 tenant_access_token 的请求头。"""
        return {"Authorization": f"Bearer {self._token_value()}"}

    def _token_value(self) -> str:
        now = time.monotonic()
        if self._token and now < self._token_expires_at:
            return self._token
        payload = self._http.request(
            "POST",
            f"{BASE_URL}/auth/v3/tenant_access_token/internal",
            body={"app_id": self._app_id, "app_secret": self._app_secret},
        )
        token = payload.get("tenant_access_token")
        if not token:
            raise BusinessError("飞书接口未返回 tenant_access_token")
        self._token = token
        self._token_expires_at = now + int(payload.get("expire") or 0) - 60
        return token
