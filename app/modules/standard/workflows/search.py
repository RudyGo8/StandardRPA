"""只读标准检索流程：单条或批量检索，不触发下单、下载、上传、回写、通知。"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError

from app.adapters.browser import BrowserSession
from app.adapters.browser.healing import LocatorResolver
from app.core.config import get_settings
from app.core.errors import BusinessError
from app.core.exit_codes import EXIT_FAILURE, EXIT_OK
from app.core.logger import get_logger, log_context
from app.modules.standard.models import SearchOutcome, StandardSearchResult
from app.modules.standard.pages.search import SearchPage
from app.modules.standard.rules import (
    canonical_std_no,
    classify_search_count,
    normalize_std_no,
)
from app.modules.standard.services.login import LoginService
from app.modules.standard.services.search import SearchService

log = get_logger(__name__)

_OUTCOME_NAMES = {
    SearchOutcome.NONE: "none",
    SearchOutcome.UNIQUE: "found",
    SearchOutcome.MULTIPLE: "multiple",
}


def load_std_numbers(raw: str | None, file_path: str | None) -> list[str]:
    """读取并去重标准编号（保持输入顺序，忽略空行与 # 注释）。"""
    lines: list[str] = []
    if raw:
        lines.append(raw)
    if file_path:
        path = Path(file_path)
        if not path.is_file():
            raise BusinessError(f"标准编号文件不存在: {file_path}")
        lines.extend(path.read_text(encoding="utf-8").splitlines())
    if not lines:
        raise BusinessError("请提供标准编号或 --file 输入文件")
    result: list[str] = []
    seen: set[str] = set()
    for line in lines:
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        key = canonical_std_no(text)
        if key in seen:
            continue
        seen.add(key)
        result.append(text)
    if not result:
        raise BusinessError("未解析到有效标准编号")
    return result


def _search_with_service(
    std_nos: list[str], search: SearchService
) -> list[StandardSearchResult]:
    results: list[StandardSearchResult] = []
    for std_no in std_nos:
        normalized = normalize_std_no(std_no)
        try:
            with log_context(standard_no=normalized):
                items = search.search_items(normalized)
            outcome = classify_search_count(len(items))
            results.append(
                StandardSearchResult(
                    std_no=normalized,
                    outcome=_OUTCOME_NAMES[outcome],
                    matched=any(item.matched for item in items),
                    results=items,
                )
            )
        except (BusinessError, PlaywrightError) as exc:
            log.exception("检索标准 %s 失败", normalized)
            results.append(
                StandardSearchResult(
                    std_no=normalized,
                    outcome="error",
                    matched=False,
                    results=[],
                    error=str(exc),
                )
            )
    return results


def search_standards(
    std_nos: list[str], *, headless: bool | None = None
) -> list[StandardSearchResult]:
    """打开浏览器登录并逐个检索标准编号（只读）。"""
    resolver = LocatorResolver.from_settings(get_settings())
    with BrowserSession(headless) as session:
        LoginService(session).ensure_logged_in()
        search = SearchService(SearchPage(session.page, locator=resolver))
        search.prepare()
        return _search_with_service(std_nos, search)


def _format_item(marked: bool, status: str, raw: str) -> str:
    marker = "✓" if marked else "·"
    return f"  [{marker}] {status or '状态未知'} {raw}"


def format_search_text(results: list[StandardSearchResult]) -> str:
    lines: list[str] = []
    for result in results:
        if result.error:
            lines.append(f"{result.std_no}: 检索失败 - {result.error}")
            continue
        if result.outcome == "none":
            lines.append(f"{result.std_no}: 未找到结果")
            continue
        if result.outcome == "found":
            note = "精确匹配" if result.matched else "未精确匹配"
            lines.append(f"{result.std_no}: 唯一结果（{note}）")
        else:
            lines.append(f"{result.std_no}: 多个结果（{len(result.results)}）")
        for item in result.results:
            lines.append(_format_item(item.matched, item.status, item.raw))
    return "\n".join(lines) + ("\n" if lines else "")


def run_search_command(args) -> int:
    """search 子命令入口：默认只读，失败条目返回非 0。"""
    try:
        std_nos = load_std_numbers(
            getattr(args, "std_no", None), getattr(args, "input_file", None)
        )
    except BusinessError as exc:
        sys.stdout.write(f"参数错误: {exc}\n")
        return EXIT_FAILURE
    results = search_standards(
        std_nos, headless=not bool(getattr(args, "headful", False))
    )
    if getattr(args, "json", False):
        sys.stdout.write(
            json.dumps([asdict(r) for r in results], ensure_ascii=False, indent=2)
            + "\n"
        )
    else:
        sys.stdout.write(format_search_text(results))
    return EXIT_OK if all(not r.error for r in results) else EXIT_FAILURE
