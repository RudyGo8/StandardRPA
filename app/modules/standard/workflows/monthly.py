"""月度查新与月度过期只读比对。

默认命令走原月度 RPA 对齐流程（monthly_live.run_monthly）；
带 --file/--snapshot/--output/--json 时走只读清单快照比对。
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from app.core.errors import BusinessError
from app.core.exit_codes import EXIT_FAILURE, EXIT_OK
from app.core.logger import get_logger
from app.modules.standard.models import MonthlyChange, StandardSearchResult
from app.modules.standard.rules import canonical_std_no, compare_monthly_record
from app.modules.standard.workflows.search import load_std_numbers, search_standards

log = get_logger(__name__)


def load_snapshot(path: str | None) -> dict[str, dict]:
    """读取历史快照 JSON（list[dict] 或 {"records": [...]}），按规范化编号索引。"""
    if not path:
        return {}
    snapshot_path = Path(path)
    if not snapshot_path.is_file():
        raise BusinessError(f"快照文件不存在: {path}")
    try:
        data = json.loads(snapshot_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BusinessError(f"快照文件解析失败: {type(exc).__name__}") from exc
    records = data.get("records") if isinstance(data, dict) else data
    if not isinstance(records, list):
        raise BusinessError("快照格式无效：需要记录列表")
    snapshot: dict[str, dict] = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        std_no = str(record.get("std_no", "")).strip()
        if std_no:
            snapshot[canonical_std_no(std_no)] = record
    return snapshot


def build_monthly_report(
    std_nos: list[str],
    results: list[StandardSearchResult],
    snapshot: dict[str, dict],
) -> list[MonthlyChange]:
    """按输入顺序比对每个标准的历史快照与当前检索结果。"""
    by_key = {canonical_std_no(result.std_no): result for result in results}
    changes: list[MonthlyChange] = []
    for std_no in std_nos:
        key = canonical_std_no(std_no)
        result = by_key.get(key)
        if result is None:
            result = StandardSearchResult(
                std_no=std_no,
                outcome="error",
                matched=False,
                results=[],
                error="缺少检索结果",
            )
        changes.append(compare_monthly_record(std_no, snapshot.get(key), result))
    return changes


def format_monthly_text(changes: list[MonthlyChange]) -> str:
    lines = [f"月度标准查新: 共 {len(changes)} 条"]
    for change in changes:
        parts = [f"{change.std_no}: {change.change}"]
        if change.previous_version or change.current_version:
            parts.append(
                f"版本 {change.previous_version or '-'} -> {change.current_version or '-'}"
            )
        if change.previous_status or change.current_status:
            parts.append(
                f"状态 {change.previous_status or '-'} -> {change.current_status or '-'}"
            )
        if change.detail:
            parts.append(change.detail)
        lines.append(" ".join(parts))
    return "\n".join(lines) + "\n"


def run_monthly_command(args) -> int:
    """monthly 子命令入口：默认只读；仅在显式 --output 时写出报告文件。"""
    try:
        std_nos = load_std_numbers(None, getattr(args, "input_file", None))
        snapshot = load_snapshot(getattr(args, "snapshot", None))
    except BusinessError as exc:
        sys.stdout.write(f"参数错误: {exc}\n")
        return EXIT_FAILURE
    results = search_standards(
        std_nos, headless=not bool(getattr(args, "headful", False))
    )
    changes = build_monthly_report(std_nos, results, snapshot)
    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "total": len(changes),
        "changes": [asdict(change) for change in changes],
    }
    output_path = getattr(args, "output", None)
    if output_path:
        try:
            target = Path(output_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as exc:
            sys.stdout.write(f"写入报告失败: {type(exc).__name__}\n")
            return EXIT_FAILURE
    if getattr(args, "json", False):
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    else:
        sys.stdout.write(format_monthly_text(changes))
    return (
        EXIT_OK if all(change.change != "error" for change in changes) else EXIT_FAILURE
    )
