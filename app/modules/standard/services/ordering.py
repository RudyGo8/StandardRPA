"""下单能力：等待服务结果、托管下单、进入索取记录。"""

from __future__ import annotations

import time

from app.modules.standard.models import ServiceOutcome
from app.modules.standard.pages.cart import CartPage
from app.modules.standard.rules import classify_service_dialog

# 点「服务」后站点先返回「系统正在处理，请稍等」，实测约 14 秒才出最终提示
SERVICE_TIMEOUT_S = 45


class OrderService:
    """负责点击「服务」后的结果等待与托管下单流程。"""

    def __init__(self, cart: CartPage, timeout_s: int = SERVICE_TIMEOUT_S) -> None:
        self._cart = cart
        self._timeout_s = timeout_s

    def wait_service_outcome(self) -> ServiceOutcome:
        """轮询等待点击「服务」后的最终提示，并按业务规则分类。"""
        end = time.monotonic() + self._timeout_s
        while time.monotonic() < end:
            outcome = classify_service_dialog(
                self._cart.dialog_text(), self._cart.continue_search_visible()
            )
            if outcome is not ServiceOutcome.UNKNOWN:
                return outcome
            self._cart.wait_ms(500)
        return ServiceOutcome.UNKNOWN

    def order(self, std_no: str, index: int | None = None) -> None:
        """执行托管下单全流程；index 为多结果中精确/名称匹配的行下标。"""
        self._cart.order(std_no, index)

    def goto_request_records(self) -> None:
        """从菜单进入「标准提供 → 索取记录」。"""
        self._cart.goto_request_records()
