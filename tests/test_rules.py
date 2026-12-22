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
    evaluate_search_rows,
    extract_status,
    extract_std_no,
    normalize_standard_name,
    normalize_std_no,
    parse_search_row,
    standard_name_prefix_match,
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


def test_extract_std_no_支持多段编号与组织前缀():
    assert (
        extract_std_no("4 ISO 20567-1-2017 Paints and varnishes") == "ISO 20567-1-2017"
    )
    assert (
        extract_std_no("1 BS EN ISO 20567-1-2017 Paints and varnishes")
        == "BS EN ISO 20567-1-2017"
    )
    assert (
        extract_std_no("2 EN ISO 20567-1-2017 Paints and varnishes")
        == "EN ISO 20567-1-2017"
    )
    assert (
        extract_std_no("3 DIN EN ISO 20567-1-2017 Paints and varnishes")
        == "DIN EN ISO 20567-1-2017"
    )


ISO_ROWS = [
    "1 BS EN ISO 20567-1-2017 Paints and varnishes 现行 服务",
    "2 EN ISO 20567-1-2017 Paints and varnishes 现行 服务",
    "3 DIN EN ISO 20567-1-2017 Paints and varnishes 现行 服务",
    "4 ISO 20567-1-2017 Paints and varnishes 现行 服务",
]


def test_evaluate_search_rows_无结果():
    check = evaluate_search_rows("ISO 20567-1-2017", [])
    assert check.outcome is SearchOutcome.NONE
    assert check.count == 0
    assert check.selected_index is None


def test_evaluate_search_rows_单条结果直接选中不校验编号():
    check = evaluate_search_rows("ISO 20567-1-2017", ["1 BS EN ISO 20567-1-2017"])
    assert check.outcome is SearchOutcome.UNIQUE
    assert check.count == 1
    assert check.selected_index is None


def test_evaluate_search_rows_多条结果精确匹配唯一选中():
    check = evaluate_search_rows("ISO 20567-1-2017", ISO_ROWS)
    assert check.outcome is SearchOutcome.MATCHED
    assert check.count == 4
    assert check.selected_index == 3
    assert check.selected_std_no == "ISO 20567-1-2017"


def test_evaluate_search_rows_多条结果无唯一精确匹配判multiple():
    assert evaluate_search_rows("ISO 20567-1-2017", ISO_ROWS[:3]).outcome is (
        SearchOutcome.MULTIPLE
    )
    duplicated = [
        "1 ISO 20567-1-2017 现行 服务",
        "2 ISO 20567-1-2017 现行 服务",
    ]
    check = evaluate_search_rows("ISO 20567-1-2017", duplicated)
    assert check.outcome is SearchOutcome.MULTIPLE
    assert check.selected_index is None


def test_standard_name_prefix_match_忽略大小写空白与多行名称():
    assert (
        normalize_standard_name("  Safety  of\nTransformers ")
        == "safety of transformers"
    )
    assert standard_name_prefix_match(
        "Safety of transformers, reactors, power supply units and combinations thereof",
        "变压器、电抗器、电源单元及其组合的安全性\n"
        "Safety of transformers, reactors, power supply units and combinations "
        "thereof - Particular requirements and tests",
    )
    assert not standard_name_prefix_match(
        "Safety of transformers", "Safety of Power Transformers"
    )
    assert not standard_name_prefix_match("", "Safety of transformers")
    assert not standard_name_prefix_match("a", "a")


IEC_61558_ROWS = [
    (
        "1 AS/NZS 61558.1-2008 Safety of Power Transformers 现行 165",
        "Safety of Power Transformers, Power Supplies, Reactors and Similar Products",
    ),
    (
        "13 BS EN IEC 61558-2-23-2025 变压器 现行 0",
        "变压器、电抗器、电源单元及其组合的安全性\n"
        "Safety of transformers, reactors, power supply units and combinations "
        "thereof - Particular requirements and tests",
    ),
]


def test_evaluate_search_rows_多条结果按标准名称前缀辅助匹配():
    check = evaluate_search_rows(
        "IEC 61558",
        IEC_61558_ROWS,
        std_name="Safety of transformers, reactors, power supply units and combinations thereof",
    )
    assert check.outcome is SearchOutcome.MATCHED
    assert check.selected_index == 1
    assert check.matched_by == "standard_name"
    assert check.selected_std_no == "BS EN IEC 61558-2-23-2025"


def test_evaluate_search_rows_名称前缀多个匹配仍判multiple():
    duplicated = [
        ("1 IEC 61558-x 名称A Safety of transformers", "Safety of transformers A"),
        ("2 IEC 61558-y 名称B Safety of transformers", "Safety of transformers B"),
    ]
    check = evaluate_search_rows(
        "IEC 61558", duplicated, std_name="Safety of transformers"
    )
    assert check.outcome is SearchOutcome.MULTIPLE


def test_evaluate_search_rows_重复编号时名称辅助区分():
    rows = [
        (
            "1 ISO 20567-1-2017 Name A",
            "Safety of transformers, reactors, power supply units and combinations thereof",
        ),
        ("2 ISO 20567-1-2017 Name B", "Different name"),
    ]
    check = evaluate_search_rows(
        "ISO 20567-1-2017",
        rows,
        std_name="Safety of transformers",
    )
    assert check.outcome is SearchOutcome.MATCHED
    assert check.selected_index == 0
    assert check.matched_by == "standard_name"


def test_evaluate_search_rows_唯一精确编号优先于名称():
    rows = [
        (
            "1 ISO 20567-1-2017 Wrong Name",
            "Safety of transformers, reactors, power supply units and combinations thereof",
        ),
        ("2 OTHER-2020 Other", "Other name"),
    ]
    rows_one = [rows[0], ("2 OTHER-2020 Other", "Other name")]
    exact = evaluate_search_rows("ISO 20567-1-2017", rows_one, std_name="Other name")
    assert exact.outcome is SearchOutcome.MATCHED
    assert exact.selected_index == 0
    assert exact.matched_by == "standard_no"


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
