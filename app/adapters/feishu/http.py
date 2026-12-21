"""飞书通用 HTTP 层：请求、分类重试与响应校验。"""

from __future__ import annotations

from pathlib import Path

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.core.errors import BusinessError

BASE_URL = "https://open.feishu.cn/open-apis"
DEFAULT_TIMEOUT_S = 30.0

# 可重试的 HTTP 状态：限流 429、请求超时 408 与常见瞬时 5xx
RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})
# 飞书业务限流码
RATE_LIMIT_CODES = frozenset({99991400})


class RetryableError(Exception):
    """网络异常、限流或可重试的 5xx，可重试。不携带 URL，避免泄露 webhook token。"""


def _raise_for_status(resp: httpx.Response) -> None:
    """按 HTTP 状态分类：可重试状态抛 RetryableError，其余 5xx 抛 BusinessError。"""
    if resp.status_code in RETRYABLE_STATUS_CODES:
        raise RetryableError(f"飞书接口暂时不可用: HTTP {resp.status_code}")
    if resp.status_code >= 500:
        raise BusinessError(f"飞书服务端错误: HTTP {resp.status_code}")


def _parse_payload(resp: httpx.Response) -> dict:
    """解析飞书响应并校验业务码。

    通用接口返回 code 字段；群机器人 Webhook 可能只返回 StatusCode 字段，两者都兼容。
    业务限流码抛 RetryableError，其余业务码非 0 抛 BusinessError。
    """
    try:
        payload = resp.json()
    except ValueError:
        raise BusinessError(f"飞书接口返回非 JSON: HTTP {resp.status_code}") from None
    if not isinstance(payload, dict):
        raise BusinessError(f"飞书接口返回格式异常: HTTP {resp.status_code}")
    code = payload.get("code")
    if code is None:
        code = payload.get("StatusCode")
    if code in RATE_LIMIT_CODES:
        raise RetryableError(f"飞书接口限流: code={code}")
    if code != 0:
        msg = payload.get("msg") or payload.get("StatusMessage")
        raise BusinessError(f"飞书接口错误: code={code} msg={msg}")
    return payload


class FeishuHttp:
    """底层 HTTP 客户端，只负责发送请求、分类重试与校验响应。"""

    def __init__(self, client: httpx.Client | None = None) -> None:
        self._http = client or httpx.Client()
        self._owns_http = client is None

    def close(self) -> None:
        """关闭内部创建的 httpx 客户端（外部注入的客户端由调用方管理）。"""
        if self._owns_http:
            self._http.close()

    @retry(
        retry=retry_if_exception_type(RetryableError),
        stop=stop_after_attempt(4),  # 首次 + 3 次重试，退避 1/2/4 秒
        wait=wait_exponential(multiplier=1, min=1, max=4),
        reraise=True,
    )
    def request(
        self,
        method: str,
        url: str,
        *,
        body: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict:
        """发送 JSON 请求；网络异常、429、限流码与可重试 5xx 自动重试。"""
        try:
            resp = self._http.request(
                method, url, json=body, headers=headers, timeout=DEFAULT_TIMEOUT_S
            )
        except httpx.TransportError as exc:
            raise RetryableError(f"网络异常: {type(exc).__name__}") from None
        _raise_for_status(resp)
        return _parse_payload(resp)

    @retry(
        retry=retry_if_exception_type(RetryableError),
        stop=stop_after_attempt(4),
        wait=wait_exponential(multiplier=1, min=1, max=4),
        reraise=True,
    )
    def post_file(
        self,
        url: str,
        *,
        headers: dict[str, str],
        form: dict[str, str],
        file_path: Path,
    ) -> dict:
        """上传单个本地文件（multipart）；网络异常、429、限流码与可重试 5xx 自动重试。"""
        try:
            # 每次重试重新打开文件，避免文件指针停在末尾
            with file_path.open("rb") as fh:
                resp = self._http.post(
                    url,
                    headers=headers,
                    data=form,
                    files={"file": (file_path.name, fh, "application/octet-stream")},
                    timeout=DEFAULT_TIMEOUT_S,
                )
        except httpx.TransportError as exc:
            raise RetryableError(f"网络异常: {type(exc).__name__}") from None
        _raise_for_status(resp)
        return _parse_payload(resp)
