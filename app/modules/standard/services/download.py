"""下载能力：查询索取记录、等待下载就绪并保存 PDF。"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError

from app.core.errors import NoDownloadableFileError, RecordNotFoundError
from app.core.logger import get_logger
from app.modules.standard.models import DownloadResult, StandardInfo
from app.modules.standard.pages.detail import DetailPage
from app.modules.standard.rules import build_pdf_filename, standard_numbers_match

log = get_logger(__name__)


class DownloadService:
    """查询索取记录并下载对应标准 PDF。"""

    def __init__(
        self,
        detail: DetailPage,
        downloads_dir: Path,
        record_wait_timeout_s: int,
        download_timeout_s: int,
        cancel_check: Callable[[], None] | None = None,
    ) -> None:
        self._detail = detail
        self._downloads_dir = downloads_dir
        self._record_wait_timeout_s = record_wait_timeout_s
        self._download_timeout_s = download_timeout_s
        self._cancel_check = cancel_check

    def _check_cancel(self) -> None:
        if self._cancel_check is not None:
            self._cancel_check()

    def fetch(self, std_no: str) -> DownloadResult:
        """按标准编号查询索取记录并下载 PDF，返回信息网编号/名称与保存路径。"""
        self._check_cancel()
        self._detail.submit_query(std_no)
        info = self._wait_record(std_no)
        page_count_for = getattr(self._detail, "page_count_for", None)
        if page_count_for is not None and page_count_for(std_no) == 0:
            log.warning("标准「%s」标准页数为 0，暂无可用文件，跳过下载", info.std_no)
            raise NoDownloadableFileError(
                f"标准「{info.std_no}」标准页数为 0，暂无文件"
            )
        self._check_cancel()
        self._detail.wait_download_ready(self._download_timeout_s)
        self._check_cancel()
        filename = build_pdf_filename(info)
        path = self._detail.download(self._downloads_dir, filename)
        log.info("%s 下载完成 %s", std_no, path)
        return DownloadResult(info=info, path=path)

    def find_record(self, std_no: str, timeout_s: float = 5) -> StandardInfo | None:
        """提交查询并在限定时间内查找匹配记录（用于核验不确定的下单结果）。"""
        self._detail.submit_query(std_no)
        deadline = time.monotonic() + timeout_s
        while True:
            info = self._match_records(std_no)
            if info is not None:
                return info
            if time.monotonic() >= deadline:
                return None
            self._detail.wait_ms(500)

    def _match_records(self, std_no: str) -> StandardInfo | None:
        """在结果表全部数据行中查找编号精确匹配的一条。"""
        try:
            records = self._detail.read_records()
        except PlaywrightError:
            return None
        for info in records:
            if (
                info.std_no
                and info.std_name
                and standard_numbers_match(std_no, info.std_no)
            ):
                return info
        return None

    def _wait_record(self, std_no: str) -> StandardInfo:
        """下单成功后记录不是立刻可查，轮询等待匹配的记录行出现。"""
        deadline = time.monotonic() + self._record_wait_timeout_s
        while time.monotonic() < deadline:
            self._check_cancel()
            info = self._match_records(std_no)
            if info is not None:
                log.info(
                    "索取记录查询成功: %s -> %s / %s",
                    std_no,
                    info.std_no,
                    info.std_name,
                )
                return info
            self._detail.wait_ms(500)
        raise RecordNotFoundError(
            f"索取记录中等待标准「{std_no}」出现超时（{self._record_wait_timeout_s} 秒）"
        )
