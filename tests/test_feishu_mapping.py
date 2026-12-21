"""飞书业务字段映射与解析测试。"""

from __future__ import annotations

import pytest

from app.modules.standard.services.mapping import (
    build_link_field,
    has_standard_link,
    parse_text_field,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ([{"text": "GB/T 1.1-2020", "type": "text"}], "GB/T 1.1-2020"),
        (
            [{"text": "GB/T ", "type": "text"}, {"text": "1.1-2020", "type": "text"}],
            "GB/T 1.1-2020",
        ),
        ([{"text": "   ", "type": "text"}], ""),
        ([], ""),
        (None, ""),
        ("GB/T 1.1-2020", "GB/T 1.1-2020"),
        ("  GB/T 1.1-2020  ", "GB/T 1.1-2020"),
    ],
)
def test_parse_text_field(value, expected):
    assert parse_text_field(value) == expected


def test_has_standard_link_识别Lookup字段():
    assert not has_standard_link({})
    assert not has_standard_link({"标准链接": ""})
    assert not has_standard_link({"标准链接": {"type": 15, "value": []}})
    assert has_standard_link(
        {"标准链接": {"type": 15, "value": [{"link": "https://example.com"}]}}
    )
    assert has_standard_link({"标准链接": "https://example.com"})


def test_build_link_field():
    assert build_link_field("GB/T 1-2020", "标准名称", "https://x") == {
        "text": "GB/T 1-2020标准名称",
        "link": "https://x",
    }
