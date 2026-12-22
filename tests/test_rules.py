"""业务规则纯函数测试。"""

from __future__ import annotations

import pytest

from app.core.errors import BusinessError
from app.modules.standard.models import (
    SearchOutcome,
    SearchResultItem,
    ServiceOutcome,
    StandardInfo,
    StandardSearchResult,
)
from app.modules.standard.rules import (
    build_file_identity,
    build_pdf_filename,
    canonical_std_no,
    classify_search_count,
    classify_service_dialog,
    compare_monthly_record,
    demand_fingerprint,
    extract_status,
    extract_std_no,
    normalize_std_no,
    parse_search_row,
    standard_numbers_match,
    standard_version,
    validate_pdf_for_archive,
)


def test_canonical_std_no_规范化空白全角与连字符():
    assert canonical_std_no(" GB/T 19994-2026 \n") == "GB/T19994-2026"
    assert canonical_std_no("gb/t　19994—2026") == "GB/T19994-2026"
    assert canonical_std_no("ＧＢ／Ｔ 19994－2026") == "GB/T19994-2026"


def test_normalize_std_no_去除首尾空白():
    assert normalize_std_no("  GB/T 1-2020 ") == "GB/T 1-2020"


def test_standard_numbers_match_规范化后精确匹配():
    assert standard_numbers_match("GB/T 19994-2026", " GB/T 19994-2026 ")
    assert standard_numbers_match("gb/t 19994—2026", "GB/T 19994-2026")
    assert not standard_numbers_match("GB/T 3768-2017", "GB/T 19994-2026")
    # 禁止双向子串匹配：短编号不得命中更长编号
    assert not standard_numbers_match("GB/T 1", "GB/T 19994-2026")
    assert not standard_numbers_match("GB/T 19994-2026", "GB/T 1")
    assert not standard_numbers_match("", "GB/T 19994-2026")
    assert not standard_numbers_match("GB/T 19994-2026", "")


def test_standard_version_提取年份():
    assert standard_version("GB/T 19994-2026") == "2026"
    assert standard_version("ISO 20567-1-2017") == "2017"
    assert standard_version("GB/T 1") == ""


def test_build_file_identity_包含版本信息():
    same_a = build_file_identity("GB/T 3768-2017")
    same_b = build_file_identity("gb/t 3768—2017")
    different_version = build_file_identity("GB/T 3768-2024")
    assert same_a == same_b
    assert same_a != different_version
    assert "2017" in same_a and "2024" in different_version
    assert build_file_identity("GB/T 1") == "GB/T1|unversioned"


@pytest.mark.parametrize(
    ("count", "expected"),
    [
        (0, SearchOutcome.NONE),
        (1, SearchOutcome.UNIQUE),
        (2, SearchOutcome.MULTIPLE),
        (5, SearchOutcome.MULTIPLE),
    ],
)
def test_classify_search_count(count, expected):
    assert classify_search_count(count) is expected


@pytest.mark.parametrize(
    ("text", "visible", "expected"),
    [
        ("标准已在标准索取列表", False, ServiceOutcome.REQUESTED),
        ("已加入购物车", False, ServiceOutcome.ADDED),
        ("", True, ServiceOutcome.ADDED),
        ("", False, ServiceOutcome.UNKNOWN),
        ("其他提示", False, ServiceOutcome.UNKNOWN),
    ],
)
def test_classify_service_dialog(text, visible, expected):
    assert classify_service_dialog(text, visible) is expected


def test_build_pdf_filename():
    info = StandardInfo(std_no="GB/T 19994-2026", std_name="自行车通用技术要求")
    assert build_pdf_filename(info) == "GB/T 19994-2026自行车通用技术要求.pdf"


def test_validate_pdf_for_archive_不存在或为空(tmp_path):
    with pytest.raises(BusinessError, match="不存在或为空"):
        validate_pdf_for_archive(tmp_path / "missing.pdf")
    empty = tmp_path / "empty.pdf"
    empty.write_bytes(b"")
    with pytest.raises(BusinessError, match="不存在或为空"):
        validate_pdf_for_archive(empty)


def test_validate_pdf_for_archive_超过20MB(tmp_path):
    big = tmp_path / "big.pdf"
    with big.open("wb") as fh:
        fh.truncate(20 * 1024 * 1024 + 1)
    with pytest.raises(BusinessError, match="20MB"):
        validate_pdf_for_archive(big)


def test_validate_pdf_for_archive_合法文件通过(tmp_path):
    pdf = tmp_path / "ok.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    validate_pdf_for_archive(pdf)


def test_validate_pdf_for_archive_非法PDF格式被拒绝(tmp_path):
    fake = tmp_path / "fake.pdf"
    fake.write_bytes(b"not a pdf content")
    with pytest.raises(BusinessError, match="有效的 PDF"):
        validate_pdf_for_archive(fake)


def test_demand_fingerprint_业务字段变化产生不同指纹():
    created = __import__("datetime").datetime(2026, 12, 21, 9, 0)
    base = demand_fingerprint("GB/T 1-2020", "标准A", created)
    assert base == demand_fingerprint("gb/t 1-2020", " 标准A ", created)
    assert base != demand_fingerprint("GB/T 1-2020", "标准B", created)
    assert base != demand_fingerprint("GB/T 2-2020", "标准A", created)
    assert base != demand_fingerprint("GB/T 1-2020", "标准A", created.replace(hour=10))


def test_extract_std_no_与status():
    raw = "1 现行 GB/T 19994-2026 自行车通用技术要求 服务"
    assert extract_std_no(raw) == "GB/T 19994-2026"
    assert extract_status(raw) == "现行"
    assert extract_std_no("没有编号") == ""
    assert extract_status("未知状态") == ""


def test_parse_search_row_精确匹配():
    raw = "1   现行   GB/T 19994-2026  自行车通用技术要求  服务"
    item = parse_search_row("gb/t 19994—2026", raw)
    assert item.matched is True
    assert item.std_no == "GB/T 19994-2026"
    assert item.status == "现行"
    assert "  " not in item.raw

    other = parse_search_row("GB/T 1", raw)
    assert other.matched is False


def _search_result(outcome, items=None, error=""):
    items = items or []
    return StandardSearchResult(
        std_no="GB/T 3768-2017",
        outcome=outcome,
        matched=any(i.matched for i in items),
        results=items,
        error=error,
    )


def _item(std_no="GB/T 3768-2017", status="现行", matched=True, raw=None):
    return SearchResultItem(
        raw=raw or f"{status} {std_no} 标准名称",
        std_no=std_no,
        status=status,
        matched=matched,
    )


def test_compare_monthly_record_各类变化():
    query = "GB/T 3768-2017"
    same = _search_result("found", [_item()])
    assert compare_monthly_record(query, None, same).change == "new"
    prev_same = {"std_no": query, "version": "2017", "status": "现行"}
    assert compare_monthly_record(query, prev_same, same).change == "unchanged"

    newer = _search_result("found", [_item(std_no="GB/T 3768-2024")])
    assert compare_monthly_record(query, prev_same, newer).change == "version_changed"

    abolished = _search_result("found", [_item(status="废止")])
    assert compare_monthly_record(query, prev_same, abolished).change == "abolished"

    superseded = _search_result(
        "found",
        [_item(status="废止", raw="废止 GB/T 3768-2017 被代替 替代标准")],
    )
    assert compare_monthly_record(query, prev_same, superseded).change == "superseded"

    reinstated = _search_result("found", [_item(status="现行")])
    prev_abolished = {"std_no": query, "version": "2017", "status": "废止"}
    assert (
        compare_monthly_record(query, prev_abolished, reinstated).change == "reinstated"
    )

    missing = _search_result("none")
    assert compare_monthly_record(query, prev_same, missing).change == "not_found"

    multiple = _search_result("multiple", [_item(matched=False)])
    assert compare_monthly_record(query, prev_same, multiple).change == "multiple"

    not_matched = _search_result(
        "found", [_item(std_no="GB/T 9999-2017", matched=False)]
    )
    assert compare_monthly_record(query, prev_same, not_matched).change == "incomplete"

    incomplete = _search_result("found", [_item(status="")])
    assert compare_monthly_record(query, prev_same, incomplete).change == "incomplete"

    errored = _search_result("error", error="页面超时")
    change = compare_monthly_record(query, prev_same, errored)
    assert change.change == "error"
    assert change.detail == "页面超时"
