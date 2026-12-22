"""托管标准管理导出解析：兼容 Excel 2003 XML（.xml）与 .xlsx，筛选「作废」行。"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path

from openpyxl import load_workbook

from app.core.errors import BusinessError
from app.modules.standard.models import HostedStandardRow

# 导出表列位置（与原月度 RPA 一致，按 1 开始）：A 源标准编号，B 源中文名称，
# G 标准状态，H 代替标准号
_COL_SOURCE_NO = 1
_COL_SOURCE_NAME = 2
_COL_STATUS = 7
_COL_REPLACEMENT_NO = 8
_ABOLISHED_STATUS = "作废"

_SS_NS = "urn:schemas-microsoft-com:office:spreadsheet"
_NS = {"ss": _SS_NS}


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _iter_xlsx_rows(path: Path) -> Iterator[list[object]]:
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - 文件损坏/格式不符统一转业务错误
        raise BusinessError(f"托管标准导出文件解析失败: {type(exc).__name__}") from exc
    try:
        sheet = workbook.active
        for values in sheet.iter_rows(min_row=2, values_only=True):
            yield list(values)
    finally:
        workbook.close()


def _iter_spreadsheetml_rows(path: Path) -> Iterator[list[object]]:
    """解析 Excel 2003 XML（SpreadsheetML）首个工作表，从第 2 行起返回单元格文本。"""
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError) as exc:
        raise BusinessError(f"托管标准导出文件解析失败: {type(exc).__name__}") from exc
    worksheet = root.find(".//ss:Worksheet", _NS)
    if worksheet is None:
        raise BusinessError("托管标准导出文件解析失败: 未找到工作表")
    table = worksheet.find("ss:Table", _NS)
    if table is None:
        return
    row_index = 0
    for row in table.findall("ss:Row", _NS):
        row_index += 1
        if row_index < 2:
            continue
        cells = row.findall("ss:Cell", _NS)
        values: dict[int, str] = {}
        col = 1
        for cell in cells:
            index_attr = cell.attrib.get(f"{{{_SS_NS}}}Index")
            if index_attr and index_attr.isdigit():
                col = int(index_attr)
            data = cell.find("ss:Data", _NS)
            values[col] = "".join(data.itertext()) if data is not None else ""
            merge = cell.attrib.get(f"{{{_SS_NS}}}MergeAcross")
            col += 1 + (int(merge) if merge and merge.isdigit() else 0)
        max_col = max(values) if values else 0
        yield [values.get(idx, "") for idx in range(1, max_col + 1)]


def _iter_rows(path: Path) -> Iterator[list[object]]:
    if path.suffix.lower() == ".xml":
        yield from _iter_spreadsheetml_rows(path)
    else:
        yield from _iter_xlsx_rows(path)


def load_abolished_rows(path: Path) -> list[HostedStandardRow]:
    """读取托管标准导出文件，返回列 G 为「作废」的数据行（从第 2 行起）。"""
    if not path.is_file():
        raise BusinessError(f"托管标准导出文件不存在: {path}")
    rows: list[HostedStandardRow] = []
    for row_number, values in enumerate(_iter_rows(path), start=2):
        cells = list(values)
        if len(cells) < _COL_REPLACEMENT_NO:
            cells.extend([None] * (_COL_REPLACEMENT_NO - len(cells)))
        if _cell_text(cells[_COL_STATUS - 1]) != _ABOLISHED_STATUS:
            continue
        rows.append(
            HostedStandardRow(
                row_number=row_number,
                source_std_no=_cell_text(cells[_COL_SOURCE_NO - 1]),
                source_std_name=_cell_text(cells[_COL_SOURCE_NAME - 1]),
                replacement_std_no=_cell_text(cells[_COL_REPLACEMENT_NO - 1]),
            )
        )
    return rows
