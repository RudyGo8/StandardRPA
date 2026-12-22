"""飞书通用 HTTP 层：请求、按幂等性分类重试与响应校验。"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.core.errors import BusinessError, OutcomeUnknownError

BASE_URL = "https://open.feishu.cn/open-apis"
DEFAULT_TIMEOUT_S = 30.0

# 明确的限流/拒绝响应：请求未被处理，任何操作都可退避后重试
RATE_LIMIT_STATUS_CODES = frozenset({429})
# 瞬时故障状态：只读/幂等操作可重试；非幂等写操作结果未知，禁止盲目重试
TRANSIENT_STATUS_CODES = frozenset({408, 500, 502, 503, 504})
# 飞书业务限流码（请求被拒绝，未执行业务）
RATE_LIMIT_CODES = frozenset({99991400})


class RequestMode(StrEnum):
    """请求的幂等性分类。"""

    SAFE = "safe"  # 只读请求或幂等写请求，可自动重试
    NON_IDEMPOTENT = "non_idempotent"  # 非幂等写请求，仅限流等确定未执行时可重试


class RetryableError(Exception):
    """网络异常、限流或可重试的 5xx，可重试。不携带 URL，避免泄露 webhook token。"""


def _parse_payload(resp: httpx.Response) -> dict:
    """解析飞书响应并校验业务码。

    通用接口返回 code 字段；群机器人 Webhook 可能只返回 StatusCode 字段，两者都兼容。
    业务限流码抛 RetryableError（请求被拒绝未执行），其余业务码非 0 抛 BusinessError。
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


def _handle_response(resp: httpx.Response, mode: RequestMode) -> dict:
    """按状态码与请求幂等性分类处理响应。"""
    status = resp.status_code
    if status in RATE_LIMIT_STATUS_CODES:
        raise RetryableError(f"飞书接口限流: HTTP {status}")
    if status in TRANSIENT_STATUS_CODES:
        if mode is RequestMode.NON_IDEMPOTENT:
            # 非幂等写请求已可能到达服务端，结果不确定，禁止自动重试
            raise OutcomeUnknownError(f"飞书非幂等写请求结果未知: HTTP {status}")
        raise RetryableError(f"飞书接口暂时不可用: HTTP {status}")
    if status >= 500:
        raise BusinessError(f"飞书服务端错误: HTTP {status}")
    return _parse_payload(resp)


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
        mode: RequestMode = RequestMode.SAFE,
    ) -> dict:
        """发送 JSON 请求。

        SAFE（只读/幂等）遇网络异常、429、限流码、可重试 5xx 自动重试；
        NON_IDEMPOTENT 仅对 429/限流码重试，其余网络异常与 5xx 抛
        OutcomeUnknownError，由业务层核验远端结果或转人工。
        """
        try:
            resp = self._http.request(
                method, url, json=body, headers=headers, timeout=DEFAULT_TIMEOUT_S
            )
        except httpx.TransportError as exc:
            if mode is RequestMode.NON_IDEMPOTENT:
                raise OutcomeUnknownError(
                    f"飞书非幂等写请求结果未知: {type(exc).__name__}"
                ) from None
            raise RetryableError(f"网络异常: {type(exc).__name__}") from None
        return _handle_response(resp, mode)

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
        mode: RequestMode = RequestMode.NON_IDEMPOTENT,
    ) -> dict:
        """上传单个本地文件（multipart，默认非幂等分类）。"""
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
            if mode is RequestMode.NON_IDEMPOTENT:
                raise OutcomeUnknownError(
                    f"飞书文件上传结果未知: {type(exc).__name__}"
                ) from None
            raise RetryableError(f"网络异常: {type(exc).__name__}") from None
        return _handle_response(resp, mode)
