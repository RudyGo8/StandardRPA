"""标准查新领域模型。"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


@dataclass(frozen=True)
class Demand:
    """飞书需求表中的一条待处理需求。"""

    record_id: str
    std_no: str
    std_name: str
    created: datetime.datetime


@dataclass(frozen=True)
class HostedStandardRow:
    """月度查新：托管标准管理导出 Excel 中一条「作废」记录。"""

    row_number: int
    source_std_no: str
    source_std_name: str
    replacement_std_no: str


@dataclass(frozen=True)
class StandardInfo:
    """索取记录中信息网口径的标准编号与中文名称。"""

    std_no: str
    std_name: str


class SearchOutcome(StrEnum):
    """检索结果判定。"""

    NONE = "none"
    MULTIPLE = "multiple"
    UNIQUE = "unique"
    MATCHED = "matched"  # 多条结果中精确匹配唯一一条


@dataclass(frozen=True)
class SearchCheck:
    """标准检索结果与判定；selected_index 为多条结果中唯一匹配的行下标。"""

    outcome: SearchOutcome
    count: int
    selected_index: int | None = None
    matched_by: str = ""  # standard_no | standard_name
    selected_std_no: str = ""  # 选中结果行的实际标准编号


class ServiceOutcome(StrEnum):
    """点击「服务」后的结果判定。"""

    ADDED = "added"
    REQUESTED = "requested"
    UNKNOWN = "unknown"


class SendOutcome(StrEnum):
    """通知发送结果；unknown 表示非幂等发送结果未知，不自动重发。"""

    SENT = "sent"
    FAILED = "failed"
    UNKNOWN = "unknown"
    SKIPPED = "skipped"


@dataclass(frozen=True)
class DownloadResult:
    """PDF 下载结果：信息网编号/名称与保存路径。"""

    info: StandardInfo
    path: Path


@dataclass(frozen=True)
class ArchiveResult:
    """PDF 归档结果：知识库链接、节点 token 与临时上传文件夹 token。"""

    wiki_url: str
    node_token: str
    folder_token: str = ""


@dataclass(frozen=True)
class SearchResultItem:
    """检索结果单行解析：原始文本、标准名称辅助字段、编号/状态与匹配标记。"""

    raw: str
    std_no: str
    status: str
    matched: bool
    name: str = ""


@dataclass(frozen=True)
class StandardSearchResult:
    """单个标准编号的只读检索结果。"""

    std_no: str
    outcome: str  # found / none / multiple / error
    matched: bool
    results: list[SearchResultItem]
    error: str = ""


@dataclass(frozen=True)
class MonthlyChange:
    """月度标准查新比对结果。"""

    std_no: str
    change: str
    previous_version: str = ""
    current_version: str = ""
    previous_status: str = ""
    current_status: str = ""
    detail: str = ""
