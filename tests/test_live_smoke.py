"""真实站点冒烟测试：默认跳过，设置 RUN_LIVE=1 才执行。

覆盖只读链路：登录态 → 高级检索 → 服务按钮 → 索取记录查询 → 下载。
不覆盖下单（会创建真实订单），下单路径需用真实需求验证。
"""

from __future__ import annotations

import os

import pytest

from app.adapters.browser import BrowserSession
from app.core.config import get_settings
from app.modules.standard.models import ServiceOutcome
from app.modules.standard.pages.cart import CartPage
from app.modules.standard.pages.detail import DetailPage
from app.modules.standard.pages.search import SearchPage
from app.modules.standard.services.download import DownloadService
from app.modules.standard.services.login import LoginService
from app.modules.standard.services.ordering import OrderService

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_LIVE") != "1", reason="需要真实站点，设置 RUN_LIVE=1"
)

STD_NO = "GB/T 19994-2026"


def test_search_flow():
    with BrowserSession(headless=True) as session:
        LoginService(session).ensure_logged_in()
        search = SearchPage(session.page)
        search.open_advanced()
        search.ensure_filters()
        assert search.search(STD_NO) == 1


def test_records_and_download(tmp_path):
    with BrowserSession(headless=True) as session:
        LoginService(session).ensure_logged_in()
        search = SearchPage(session.page)
        cart = CartPage(session.page)
        detail = DetailPage(session.page)
        ordering = OrderService(cart)

        search.open_advanced()
        search.search(STD_NO)
        search.click_service()
        # 该标准已索取过，站点返回「已在标准索取列表」，不会产生新订单
        assert ordering.wait_service_outcome() in (
            ServiceOutcome.REQUESTED,
            ServiceOutcome.ADDED,
        )
        ordering.goto_request_records()
        downloads = DownloadService(
            detail,
            tmp_path,
            record_wait_timeout_s=get_settings().record_wait_timeout_s,
            download_timeout_s=get_settings().download_timeout_s,
        )
        result = downloads.fetch(STD_NO)
        assert result.info.std_no and result.info.std_name
        assert result.path.is_file() and result.path.stat().st_size > 0
