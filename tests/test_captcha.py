"""验证码适配层分类重试测试（不联网）。"""

from __future__ import annotations

import time

import httpx
import pytest

from app.adapters import captcha
from app.core.errors import BusinessError


class FakeResponse:
    def __init__(self, status_code: int = 200, payload: object = None) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)


def _ok_response():
    return FakeResponse(payload={"choices": [{"message": {"content": "Ab12"}}]})


def test_captcha_429重试后成功(monkeypatch, no_sleep):
    calls = []

    def fake_post(*args, **kwargs):
        calls.append(1)
        return FakeResponse(status_code=429) if len(calls) == 1 else _ok_response()

    monkeypatch.setattr(captcha.httpx, "post", fake_post)
    assert captcha.solve_captcha(b"png", "key") == "Ab12"
    assert len(calls) == 2


def test_captcha_网络异常重试后成功(monkeypatch, no_sleep):
    calls = []

    def fake_post(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError("network down")
        return _ok_response()

    monkeypatch.setattr(captcha.httpx, "post", fake_post)
    assert captcha.solve_captcha(b"png", "key") == "Ab12"
    assert len(calls) == 2


def test_captcha_401业务错误不重试(monkeypatch, no_sleep):
    calls = []

    def fake_post(*args, **kwargs):
        calls.append(1)
        return FakeResponse(status_code=401)

    monkeypatch.setattr(captcha.httpx, "post", fake_post)
    with pytest.raises(BusinessError, match="401"):
        captcha.solve_captcha(b"png", "key")
    assert len(calls) == 1
