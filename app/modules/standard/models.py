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
class StandardInfo:
    """索取记录中信息网口径的标准编号与中文名称。"""

    std_no: str
    std_name: str


class SearchOutcome(StrEnum):
    """检索结果判定。"""

    NONE = "none"
    MULTIPLE = "multiple"
    UNIQUE = "unique"


@dataclass(frozen=True)
class SearchCheck:
    """标准检索结果与判定。"""

    outcome: SearchOutcome
    count: int


class ServiceOutcome(StrEnum):
    """点击「服务」后的结果判定。"""

    ADDED = "added"
    REQUESTED = "requested"
    UNKNOWN = "unknown"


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
