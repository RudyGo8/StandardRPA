"""标准查新业务规则：纯函数集中管理判定与校验。"""

from __future__ import annotations

import datetime
import hashlib
import re
import unicodedata
from pathlib import Path

from app.core.errors import BusinessError
from app.modules.standard.models import (
    MonthlyChange,
    SearchOutcome,
    SearchResultItem,
    ServiceOutcome,
    StandardInfo,
    StandardSearchResult,
)

# 飞书 upload_all 单文件上限
MAX_PDF_BYTES = 20 * 1024 * 1024

_DASH_CHARS = "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\uff0d"
_YEAR_SUFFIX_RE = re.compile(r"-(\d{4})$")
_STD_NO_TOKEN_RE = re.compile(
    r"[A-Za-z]{1,10}(?:/[A-Za-z]{1,5})?\s*\d+(?:\.\d+)*(?:[\-—–]\d{2,4})?"
)
_STATUS_KEYWORDS = ("现行", "未生效", "废止")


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


def demand_fingerprint(std_no: str, std_name: str, created: datetime.datetime) -> str:
    """需求业务字段指纹：标准编号（规范化）+ 标准名称 + 提交时间。

    只包含人工填写的业务字段，排除 record_id、飞书内部字段（是否完成、标准链接、
    created_time 等）及机器人维护字段；同一 record_id 业务内容变化时指纹变化，
    避免被误判为重复需求而跳过。
    """
    raw = "|".join(
        (
            canonical_std_no(std_no),
            std_name.strip(),
            created.isoformat(timespec="seconds"),
        )
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def monthly_fingerprint(
    source_std_no: str, source_std_name: str, replacement_std_no: str
) -> str:
    """月度托管行业务指纹：排除 Excel 行号，业务字段变化时重新处理。"""
    raw = "|".join(
        (
            canonical_std_no(source_std_no),
            source_std_name.strip(),
            canonical_std_no(replacement_std_no),
        )
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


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
    """校验待归档 PDF 存在、非空、格式合法且不超过飞书 upload_all 上限。"""
    if not pdf_path.is_file() or pdf_path.stat().st_size <= 0:
        raise BusinessError(f"待上传的 PDF 不存在或为空: {pdf_path}")
    if pdf_path.stat().st_size > max_bytes:
        raise BusinessError(f"PDF 超过 20MB，暂不支持自动上传: {pdf_path.name}")
    with pdf_path.open("rb") as fh:
        head = fh.read(1024)
    if b"%PDF-" not in head:
        raise BusinessError(f"文件不是有效的 PDF: {pdf_path.name}")


def extract_std_no(text: str) -> str:
    """从结果行文本中提取首个标准编号样式的片段；无法识别返回空串。"""
    for match in _STD_NO_TOKEN_RE.finditer(text):
        token = match.group(0).strip()
        if any(ch.isdigit() for ch in token):
            return token
    return ""


def extract_status(text: str) -> str:
    """从结果行文本中提取标准状态（现行/未生效/废止）；无法识别返回空串。"""
    for status in _STATUS_KEYWORDS:
        if status in text:
            return status
    return ""


def parse_search_row(query: str, raw: str) -> SearchResultItem:
    """解析单条检索结果行：压缩空白、提取编号与状态、按精确匹配判定。"""
    compact = " ".join(raw.split())
    extracted = extract_std_no(compact)
    matched = bool(extracted) and standard_numbers_match(query, extracted)
    return SearchResultItem(
        raw=compact,
        std_no=extracted,
        status=extract_status(compact),
        matched=matched,
    )


def compare_monthly_record(
    query: str,
    previous: dict | None,
    result: StandardSearchResult,
) -> MonthlyChange:
    """比较单条标准的月度查新结果与历史快照。

    不依据年份大小判断有效性：检索失败不算废止；缺少状态/版本视为数据不完整。
    """
    prev = previous or {}
    prev_std = str(prev.get("std_no", query))
    prev_version = str(prev.get("version", "")) or standard_version(prev_std)
    prev_status = str(prev.get("status", ""))

    if result.error:
        return MonthlyChange(
            std_no=query,
            change="error",
            previous_version=prev_version,
            previous_status=prev_status,
            detail=result.error,
        )
    if result.outcome == "none":
        return MonthlyChange(
            std_no=query,
            change="not_found",
            previous_version=prev_version,
            previous_status=prev_status,
            detail="检索无结果",
        )

    matched_items = [item for item in result.results if item.matched]
    if result.outcome == "multiple" and not matched_items:
        return MonthlyChange(
            std_no=query,
            change="multiple",
            previous_version=prev_version,
            previous_status=prev_status,
            detail="存在多个检索结果且无精确匹配",
        )
    if result.outcome == "found" and not matched_items:
        raw = result.results[0].raw[:200] if result.results else ""
        return MonthlyChange(
            std_no=query,
            change="incomplete",
            previous_version=prev_version,
            previous_status=prev_status,
            detail=f"检索结果与标准编号不匹配: {raw}",
        )
    chosen = matched_items[0] if matched_items else None
    if chosen is None:
        return MonthlyChange(
            std_no=query,
            change="incomplete",
            previous_version=prev_version,
            previous_status=prev_status,
            detail="缺少可用结果数据",
        )
    current_std = canonical_std_no(chosen.std_no or query)
    current_version = standard_version(current_std) or standard_version(query)
    current_status = chosen.status
    if not current_status or not current_version:
        return MonthlyChange(
            std_no=query,
            change="incomplete",
            previous_version=prev_version,
            current_version=current_version,
            previous_status=prev_status,
            current_status=current_status,
            detail=f"结果数据不完整: {chosen.raw[:200]}",
        )
    if previous is None:
        return MonthlyChange(
            std_no=query,
            change="new",
            current_version=current_version,
            current_status=current_status,
            detail=chosen.raw[:200],
        )
    if current_version != prev_version:
        return MonthlyChange(
            std_no=query,
            change="version_changed",
            previous_version=prev_version,
            current_version=current_version,
            previous_status=prev_status,
            current_status=current_status,
            detail=f"{prev_version} -> {current_version}",
        )
    if current_status != prev_status:
        if current_status == "废止":
            if any(word in chosen.raw for word in ("代替", "替代", "被代替")):
                change = "superseded"
            elif prev_status == "现行":
                change = "abolished"
            else:
                change = "status_changed"
        elif prev_status == "废止" and current_status == "现行":
            change = "reinstated"
        else:
            change = "status_changed"
        return MonthlyChange(
            std_no=query,
            change=change,
            previous_version=prev_version,
            current_version=current_version,
            previous_status=prev_status,
            current_status=current_status,
            detail=f"{prev_status} -> {current_status}",
        )
    return MonthlyChange(
        std_no=query,
        change="unchanged",
        previous_version=prev_version,
        current_version=current_version,
        previous_status=prev_status,
        current_status=current_status,
    )
