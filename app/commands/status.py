"""状态查询命令：只读，不启动浏览器、不访问外部系统。"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict

from app.core.config import get_settings
from app.core.database import Database
from app.core.exit_codes import EXIT_FAILURE, EXIT_OK
from app.modules.standard.services.state import RunStateStore, StoredItem


def _write(text: str) -> None:
    sys.stdout.write(text)


def _item_line(item: StoredItem) -> str:
    return (
        f"record_id={item.record_id} std_no={item.std_no} status={item.status} "
        f"stage={item.stage} business_done={item.business_done} "
        f"notified={item.notified} notify_state={item.notify_state} "
        f"error={item.error}"
    )


def _run_line(run: dict) -> str:
    return (
        f"#{run['id']} {run.get('status')} task={run.get('task_name', 'daily')} "
        f"{run.get('started_at')} ~ {run.get('finished_at') or '-'} "
        f"总={run.get('total', 0)} 成功={run.get('ok_count', 0)} "
        f"失败={run.get('fail_count', 0)} 跳过={run.get('skip_count', 0)} "
        f"待核验={run.get('review_count', 0)}"
    )


def run_status(args) -> int:
    """查询最近运行、单次运行、失败/待核验记录与未送达通知。"""
    cfg = get_settings()
    as_json = bool(getattr(args, "json", False))
    if not cfg.database_path.exists():
        message = "尚无运行记录（数据库不存在）"
        if as_json:
            _write(json.dumps({"message": message}, ensure_ascii=False) + "\n")
        else:
            _write(message + "\n")
        return EXIT_OK

    limit = max(1, int(getattr(args, "limit", 20) or 20))
    with Database(cfg.database_path) as db:
        store = RunStateStore(db)
        if getattr(args, "run_id", None):
            run = store.get_run(args.run_id)
            if run is None:
                _write(f"未找到运行记录: {args.run_id}\n")
                return EXIT_FAILURE
            items = store.items_for_run(run["id"])
            if as_json:
                _write(
                    json.dumps(
                        {"run": run, "items": [asdict(i) for i in items]},
                        ensure_ascii=False,
                        indent=2,
                    )
                    + "\n"
                )
            else:
                _write(_run_line(run) + "\n")
                for item in items:
                    _write("  " + _item_line(item) + "\n")
            return EXIT_OK

        if getattr(args, "failed", False):
            items = store.review_items(limit)
            if as_json:
                _write(
                    json.dumps(
                        {"items": [asdict(i) for i in items]},
                        ensure_ascii=False,
                        indent=2,
                    )
                    + "\n"
                )
            else:
                _write(f"失败/待人工核验记录（最多 {limit} 条）:\n")
                for item in items:
                    _write("  " + _item_line(item) + "\n")
            return EXIT_OK

        runs = store.recent_runs(limit)
        review = store.review_items(limit)
        pending = store.pending_notification_items()
        unknown = [i for i in pending if i.notify_state == "unknown"]
        if as_json:
            _write(
                json.dumps(
                    {
                        "runs": runs,
                        "review_items": [asdict(i) for i in review],
                        "pending_notifications": [asdict(i) for i in pending],
                        "unknown_notifications": [asdict(i) for i in unknown],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n"
            )
            return EXIT_OK
        _write(f"最近运行（最多 {limit} 条）:\n")
        if not runs:
            _write("  无\n")
        for run in runs:
            _write("  " + _run_line(run) + "\n")
        _write(f"失败/待人工核验记录: {len(review)}\n")
        _write(f"未送达完成通知: {len(pending)}（其中结果未知: {len(unknown)}）\n")
    return EXIT_OK
