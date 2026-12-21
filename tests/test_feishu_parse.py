"""飞书文本字段解析的纯函数测试（不联网）。"""

import sys
from pathlib import Path

# 让 pytest 直接运行时也能 import app（项目未配置 pythonpath）
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from app.services.feishu import _text_of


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
def test_text_of(value, expected):
    assert _text_of(value) == expected


def test_pending_demands_只保留标准链接为空的记录():
    from app.services.feishu import FeishuClient

    items = [
        {
            "record_id": "r_empty",
            "created_time": 1795000000000,
            "fields": {"标准编号": [{"text": "GB 1"}]},
        },
        {
            "record_id": "r_linked",
            "created_time": 1795000000000,
            "fields": {
                "标准编号": [{"text": "GB 2"}],
                "标准链接": {"type": 15, "value": [{"link": "https://x"}]},
            },
        },
    ]

    class FakeClient(FeishuClient):
        def _request(self, method, url, *, body=None, headers=None):
            if "tenant_access_token" in url:
                return {"code": 0, "tenant_access_token": "t", "expire": 7200}
            return {"code": 0, "data": {"items": items, "has_more": False}}

    client = FakeClient()
    try:
        demands = client.pending_demands()
    finally:
        client.close()

    assert [d.record_id for d in demands] == ["r_empty"]
