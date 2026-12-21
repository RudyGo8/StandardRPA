"""国标业务在飞书多维表格中的字段映射与解析。"""

from __future__ import annotations

# 需求表（外部标准检索需求表）
DEMAND_SUBMIT_TIME = "提交时间"
DEMAND_DONE = "是否完成"
DEMAND_LINK = "标准链接"
DEMAND_STD_NO = "标准编号"
DEMAND_STD_NAME = "标准名称"
DONE_VALUE = "是"

# 检索表（国家行业外部标准检索表）
LIBRARY_STD_NO = "标准编号"
LIBRARY_STD_NAME = "标准名称"
LIBRARY_LINK = "文本链接"


def parse_text_field(value: object) -> str:
    """解析飞书文本字段值。

    读取侧形状为 [{"text": "...", "type": "text"}, ...]；字段缺失时为 None。
    兼容纯字符串。空白结果返回空串。
    """
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "".join(
            item.get("text") or "" for item in value if isinstance(item, dict)
        ).strip()
    return ""


def has_standard_link(fields: dict) -> bool:
    """需求记录是否已有「标准链接」（Lookup 字段非空说明已经归档过）。"""
    link = fields.get(DEMAND_LINK)
    return bool(link.get("value")) if isinstance(link, dict) else bool(link)


def build_link_field(std_no: str, std_name: str, url: str) -> dict:
    """构造「文本链接」字段：文本为 编号+名称，链接指向知识库。"""
    return {"text": f"{std_no}{std_name}", "link": url}
