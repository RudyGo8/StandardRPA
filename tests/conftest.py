"""测试公共配置：隔离外部依赖，禁止测试中发生真实下单、上传、回写和通知。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

# 在导入 app.core.config 之前提供测试用环境变量，避免依赖本地 .env
_TEST_ENV = {
    "RPA_USERNAME": "test-user",
    "RPA_PASSWORD": "test-password",
    "FEISHU_APP_ID": "cli_test",
    "FEISHU_APP_SECRET": "test-secret",
    "DASHSCOPE_API_KEY": "sk-test",
    "FEISHU_WEBHOOK": "https://example.invalid/open-apis/bot/v2/hook/test",
}
for _key, _value in _TEST_ENV.items():
    os.environ.setdefault(_key, _value)

# 测试只使用上面的测试环境变量，禁止读取仓库本地 .env 覆盖它们
import app.core.config as _config_module  # noqa: E402

_config_module.load_dotenv = lambda *args, **kwargs: False

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture
def fixture_uri():
    """返回本地测试页面的 file:// 地址。"""

    def _uri(name: str) -> str:
        return (FIXTURES_DIR / name).resolve().as_uri()

    return _uri


@pytest.fixture(scope="session")
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        yield browser
        browser.close()


@pytest.fixture
def page(browser):
    context = browser.new_context()
    page = context.new_page()
    yield page
    context.close()
