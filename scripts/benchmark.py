"""本地基准脚本：仅使用 Mock、内存/临时 SQLite 与本地静态页面，不代表生产性能。

用法：
    uv run --no-sync python scripts/benchmark.py
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _per_call_ms(func, repeat: int = 1) -> float:
    start = time.perf_counter()
    for _ in range(repeat):
        func()
    return (time.perf_counter() - start) / repeat * 1000


class _FakeHttp:
    def request(self, method, url, *, body=None, headers=None, mode=None):
        return {"code": 0, "data": {"items": [], "has_more": False}}

    def post_file(self, *args, **kwargs):
        return {"code": 0, "data": {}}


class _FakeAuth:
    def headers(self):
        return {"Authorization": "Bearer bench"}


def run_benchmarks() -> dict[str, object]:
    import datetime

    from app.adapters.feishu.bitable import BitableClient
    from app.core.config import Settings
    from app.core.database import Database
    from app.core.logger import log_context
    from app.modules.standard.models import Demand
    from app.modules.standard.pages.search import SearchPage
    from app.modules.standard.rules import parse_search_row, validate_pdf_for_archive
    from app.modules.standard.services.state import RunStateStore

    results: dict[str, object] = {}

    results["config_load_ms"] = _per_call_ms(Settings, repeat=3)
    results["log_context_ms"] = _per_call_ms(
        lambda: log_context(run_id=1, record_id="r").__enter__(), repeat=1000
    )
    results["rule_parse_row_ms"] = _per_call_ms(
        lambda: parse_search_row("GB/T 19994-2026", "现行 GB/T 19994-2026 名称"),
        repeat=2000,
    )

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        db_path = tmp_path / "state.db"
        results["db_init_ms"] = _per_call_ms(lambda: Database(db_path).close())
        with Database(db_path) as db:
            store = RunStateStore(db)
            run_id = store.begin_run()
            demand = Demand(
                "rec_1",
                "GB/T 19994-2026",
                "标准",
                datetime.datetime(2026, 12, 21, 9, 0),
            )
            store.ensure_item(run_id, demand, "GB/T19994-2026", "fp")

            def one_transaction():
                store.advance_item(run_id, "rec_1", "archived", event_type="bench")

            def three_commits():
                store.update_item(run_id, "rec_1", stage="archived")
                store.save_checkpoint(run_id, "rec_1", "archived")
                store.record_event(run_id, "rec_1", "bench")

            results["db_advance_item_ms"] = _per_call_ms(one_transaction, 200)
            results["db_three_commits_ms"] = _per_call_ms(three_commits, 200)

        pdf = tmp_path / "bench.pdf"
        pdf.write_bytes(b"%PDF-1.4\n" + b"0" * 1024)
        results["pdf_validate_ms"] = _per_call_ms(
            lambda: validate_pdf_for_archive(pdf), repeat=500
        )

        bitable = BitableClient(_FakeHttp(), _FakeAuth(), "app_token")
        results["feishu_mock_search_ms"] = _per_call_ms(
            lambda: bitable.search_records("tbl", []), repeat=500
        )

        # 本地静态页面 + 真实 Chromium（只访问 file:// 夹具）
        from playwright.sync_api import sync_playwright

        fixture = (
            (ROOT / "tests" / "fixtures" / "site" / "frameset_search_single.html")
            .resolve()
            .as_uri()
        )
        with sync_playwright() as pw:
            start = time.perf_counter()
            browser = pw.chromium.launch(headless=True)
            results["browser_launch_ms"] = (time.perf_counter() - start) * 1000
            page = browser.new_page()
            page.goto(fixture)
            frame = page.frame(name="mainFrame")
            assert frame is not None
            frame.wait_for_selector("#searchButton1")
            search = SearchPage(page)
            start = time.perf_counter()
            search.ensure_filters()
            count = search.search("GB/T 19994-2026")
            results["local_search_ms"] = (time.perf_counter() - start) * 1000
            assert count == 1
            page.close()
            browser.close()

        # Mock 工作流整批处理（无浏览器/网络），用于本地编排开销基线
        from tests.test_daily_workflow import (
            FakeArchive,
            FakeDownloads,
            FakeNotifier,
            FakeOrdering,
            FakeSearch,
            FakeWriteback,
            build_workflow,
        )

        workflow, parts = build_workflow(
            tmp_path / "wf",
            notifier=FakeNotifier(),
            search=FakeSearch(count=1),
            ordering=FakeOrdering(),
            downloads=FakeDownloads(tmp_path / "wf" / "downloads"),
            archive=FakeArchive(),
            writeback=FakeWriteback(),
        )
        demands = [
            Demand(
                f"rec_{i}",
                f"GB/T 1999{i}-2026",
                "标准",
                datetime.datetime(2026, 12, 21, 9, 0),
            )
            for i in range(10)
        ]
        start = time.perf_counter()
        result = workflow.run(demands)
        elapsed = (time.perf_counter() - start) * 1000
        assert result.ok_count == len(demands)
        results["mock_workflow_per_item_ms"] = elapsed / len(demands)
        if parts.get("db") is not None:
            parts["db"].close()

    results["note"] = (
        "本地 Mock/静态页面基准，仅用于回归对比，不代表真实站点或飞书生产性能；"
        "真实登录、站点检索与飞书请求未在本地基准中执行。"
    )
    return results


def main() -> int:
    results = run_benchmarks()
    sys.stdout.write(json.dumps(results, ensure_ascii=False, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
