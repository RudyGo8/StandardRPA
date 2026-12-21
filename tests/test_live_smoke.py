"""真实站点冒烟测试：默认跳过，设置 RUN_LIVE=1 才执行。

覆盖只读链路：登录态 → 高级检索 → 服务按钮 → 索取记录查询 → 下载。
不覆盖下单（会创建真实订单），下单路径需用真实需求验证。
"""

from __future__ import annotations

import os

import pytest

from app.core.config import settings
from app.pages.detail import DetailPage
from app.pages.search import SearchPage
from app.services.browser import BrowserSession

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_LIVE") != "1", reason="需要真实站点，设置 RUN_LIVE=1"
)

STD_NO = "GB/T 19994-2026"


def test_search_flow():
    with BrowserSession(headless=True) as session:
        session.ensure_logged_in()
        search = SearchPage(session.page)
        search.open_advanced()
        search.ensure_filters()
        assert search.search(STD_NO) == 1


def test_records_and_download(tmp_path):
    with BrowserSession(headless=True) as session:
        session.ensure_logged_in()
        detail = DetailPage(session.page)

        from app.pages.cart import CartPage

        search = SearchPage(session.page)
        cart = CartPage(session.page)
        search.open_advanced()
        search.search(STD_NO)
        search.click_service()
        # 该标准已索取过，站点返回「已在标准索取列表」，不会产生新订单
        assert cart.already_requested() or cart.added_to_cart()
        cart.goto_request_records()

        info_no, info_name = detail.query(STD_NO)
        assert info_no and info_name
        detail.wait_download_ready(settings.download_timeout_s)
        path = detail.download(tmp_path, f"{info_no}{info_name}.pdf")
        assert path.is_file() and path.stat().st_size > 0
