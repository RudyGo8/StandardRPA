"""验证码识别：调用通义千问多模态接口。"""

from __future__ import annotations

import base64
import re

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.core.errors import BusinessError

ENDPOINT = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
MODEL = "qwen3.8-max"
PROMPT = "识别验证码中的所有字符，只有四位，只输出结果，区分大小写"

# 与飞书适配层一致：网络异常、限流 429 与常见瞬时 5xx 才重试
RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})


class _RetryableError(Exception):
    """网络异常、限流或可重试的 5xx。"""


@retry(
    retry=retry_if_exception_type(_RetryableError),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=4),
    reraise=True,
)
def _call(png: bytes, api_key: str) -> str:
    payload = {
        "model": MODEL,
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": "data:image/png;base64,"
                            + base64.b64encode(png).decode()
                        },
                    },
                    {"type": "text", "text": PROMPT},
                ],
            }
        ],
    }
    try:
        resp = httpx.post(
            ENDPOINT,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=60,
        )
    except httpx.TransportError as exc:
        raise _RetryableError(f"验证码接口网络异常: {type(exc).__name__}") from None
    if resp.status_code in RETRYABLE_STATUS_CODES:
        raise _RetryableError(f"验证码接口暂时不可用: HTTP {resp.status_code}")
    if resp.status_code >= 400:
        raise BusinessError(f"验证码接口错误: HTTP {resp.status_code}")
    data = resp.json()
    try:
        return data["choices"][0]["message"]["content"]
    except (KeyError, IndexError) as exc:
        raise BusinessError(
            f"验证码接口返回异常: {data.get('code')} {data.get('message')}"
        ) from exc


def solve_captcha(png: bytes, api_key: str) -> str:
    """返回 4 位验证码；识别结果不合法直接抛错，由上层重试整次登录。"""
    text = _call(png, api_key).strip()
    match = re.search(r"[A-Za-z0-9]{4}", text)
    if not match:
        raise BusinessError(f"验证码识别结果不合法: {text!r}")
    return match.group(0)
