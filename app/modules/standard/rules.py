"""标准查新业务规则：纯函数集中管理判定与校验。"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from app.core.errors import BusinessError
from app.modules.standard.models import SearchOutcome, ServiceOutcome, StandardInfo

# 飞书 upload_all 单文件上限
MAX_PDF_BYTES = 20 * 1024 * 1024

_DASH_CHARS = "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\uff0d"
_YEAR_SUFFIX_RE = re.compile(r"-(\d{4})$")


def normalize_std_no(std_no: str) -> str:
    """去掉标准编号首尾空白。"""
    return std_no.strip()


def canonical_std_no(text: str) -> str:
    """规范化标准编号：全角转半角、统一连字符、去空白、转大写。

    规范化结果保留年份版本（如 GB/T19994-2026），用于精确比较与文件身份。
    """
    normalized = unicodedata.normalize("NFKC", text)
    for dash in _DASH_CHARS:
        normalized = normalized.replace(dash, "-")
    normalized = re.sub(r"\s+", "", normalized)
    return normalized.upper()


def standard_numbers_match(query: str, candidate: str) -> bool:
    """标准编号规范化后精确匹配；禁止双向子串包含。"""
    target = canonical_std_no(query)
    current = canonical_std_no(candidate)
    return bool(target) and target == current


def standard_version(std_no: str) -> str:
    """提取标准编号末尾的年份版本；无法识别时返回空串。"""
    match = _YEAR_SUFFIX_RE.search(canonical_std_no(std_no))
    return match.group(1) if match else ""


def build_file_identity(std_no: str) -> str:
    """标准文件身份：规范化标准编号（含年份）+ 显式版本段。

    同编号不同年份版本得到不同身份；空白/全半角/连字符差异归为同一身份。
    """
    canonical = canonical_std_no(std_no)
    version = standard_version(canonical) or "unversioned"
    return f"{canonical}|{version}"


def classify_search_count(count: int) -> SearchOutcome:
    """根据「服务」按钮数量判定检索结果。"""
    if count == 0:
        return SearchOutcome.NONE
    if count == 1:
        return SearchOutcome.UNIQUE
    return SearchOutcome.MULTIPLE


def classify_service_dialog(text: str, continue_visible: bool) -> ServiceOutcome:
    """根据点击「服务」后的提示判定加购结果。"""
    if "已在标准索取列表" in text:
        return ServiceOutcome.REQUESTED
    if "已加入购物车" in text or continue_visible:
        return ServiceOutcome.ADDED
    return ServiceOutcome.UNKNOWN


def build_pdf_filename(info: StandardInfo) -> str:
    """生成下载文件名：信息网标准编号 + 信息网标准名称 + .pdf。"""
    return f"{info.std_no}{info.std_name}.pdf"


def validate_pdf_for_archive(pdf_path: Path, max_bytes: int = MAX_PDF_BYTES) -> None:
    """校验待归档 PDF 存在、非空且不超过飞书 upload_all 上限。"""
    if not pdf_path.is_file() or pdf_path.stat().st_size <= 0:
        raise BusinessError(f"待上传的 PDF 不存在或为空: {pdf_path}")
    if pdf_path.stat().st_size > max_bytes:
        raise BusinessError(f"PDF 超过 20MB，暂不支持自动上传: {pdf_path.name}")
