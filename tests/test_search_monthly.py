"""只读检索与月度查新流程测试（不启动浏览器）。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.core.errors import BusinessError
from app.core.exit_codes import EXIT_FAILURE, EXIT_OK
from app.modules.standard.models import (
    SearchResultItem,
    StandardSearchResult,
)
from app.modules.standard.workflows import monthly as monthly_workflow
from app.modules.standard.workflows import search as search_workflow


def test_load_std_numbers_去重保序并忽略注释(tmp_path):
    file = tmp_path / "std.txt"
    file.write_text(
        "# 注释\nGB/T 1-2020\nGB/T 1-2020\n\n  gb/t 2-2020  \n", encoding="utf-8"
    )
    result = search_workflow.load_std_numbers(None, str(file))
    assert result == ["GB/T 1-2020", "gb/t 2-2020"]
    assert search_workflow.load_std_numbers(" GB/T 3-2020 ", None) == ["GB/T 3-2020"]
    with pytest.raises(BusinessError):
        search_workflow.load_std_numbers(None, None)
    with pytest.raises(BusinessError):
        search_workflow.load_std_numbers(None, str(tmp_path / "missing.txt"))


class FakeSearchService:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[str] = []

    def search_items(self, std_no):
        self.calls.append(std_no)
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


def test_search_with_service_单条失败隔离():
    item = SearchResultItem(
        raw="现行 GB/T 1-2020 名称",
        std_no="GB/T 1-2020",
        status="现行",
        matched=True,
    )
    service = FakeSearchService([[item], BusinessError("页面异常")])
    results = search_workflow._search_with_service(
        ["GB/T 1-2020", "GB/T 2-2020"], service
    )
    assert results[0].outcome == "found"
    assert results[0].matched is True
    assert results[0].error == ""
    assert results[1].outcome == "error"
    assert "页面异常" in results[1].error
    assert service.calls == ["GB/T 1-2020", "GB/T 2-2020"]


def test_format_search_text_包含结果信息():
    results = [
        StandardSearchResult(
            std_no="GB/T 1-2020",
            outcome="multiple",
            matched=True,
            results=[
                SearchResultItem("现行 GB/T 1-2020 名称", "GB/T 1-2020", "现行", True)
            ],
        )
    ]
    text = search_workflow.format_search_text(results)
    assert "多个结果" in text
    assert "现行" in text and "[✓]" in text


def test_run_search_command_json与失败退出码(monkeypatch, capsys):
    fake_results = [
        StandardSearchResult(
            std_no="GB/T 1-2020", outcome="none", matched=False, results=[]
        )
    ]
    monkeypatch.setattr(
        search_workflow, "load_std_numbers", lambda raw, file: ["GB/T 1-2020"]
    )
    monkeypatch.setattr(
        search_workflow,
        "search_standards",
        lambda stds, headless: fake_results,
    )
    code = search_workflow.run_search_command(
        SimpleNamespace(std_no="GB/T 1-2020", input_file=None, json=True, headful=False)
    )
    assert code == EXIT_OK
    data = json.loads(capsys.readouterr().out)
    assert data[0]["outcome"] == "none"

    bad = [
        StandardSearchResult(
            std_no="x", outcome="error", matched=False, results=[], error="失败"
        )
    ]
    monkeypatch.setattr(search_workflow, "search_standards", lambda stds, headless: bad)
    code = search_workflow.run_search_command(
        SimpleNamespace(std_no="x", input_file=None, json=False, headful=False)
    )
    assert code == EXIT_FAILURE
    assert "检索失败" in capsys.readouterr().out

    def fail_load(raw, file):
        raise BusinessError("bad")

    monkeypatch.setattr(search_workflow, "load_std_numbers", fail_load)
    assert (
        search_workflow.run_search_command(
            SimpleNamespace(std_no=None, input_file=None, json=False, headful=False)
        )
        == EXIT_FAILURE
    )


def test_monthly_load_snapshot_多格式(tmp_path):
    path = tmp_path / "snap.json"
    path.write_text(
        json.dumps([{"std_no": "GB/T 1-2020", "version": "2020", "status": "现行"}]),
        encoding="utf-8",
    )
    snapshot = monthly_workflow.load_snapshot(str(path))
    assert "GB/T1-2020" in snapshot

    path2 = tmp_path / "snap2.json"
    path2.write_text(
        json.dumps({"records": [{"std_no": "gb/t 2-2020"}]}), encoding="utf-8"
    )
    assert "GB/T2-2020" in monthly_workflow.load_snapshot(str(path2))
    assert monthly_workflow.load_snapshot(None) == {}

    bad = tmp_path / "bad.json"
    bad.write_text("not json", encoding="utf-8")
    with pytest.raises(BusinessError):
        monthly_workflow.load_snapshot(str(bad))
    with pytest.raises(BusinessError):
        monthly_workflow.load_snapshot(str(tmp_path / "missing.json"))


def test_monthly_build_report_与命令输出(tmp_path, monkeypatch, capsys):
    result = StandardSearchResult(
        std_no="GB/T 1-2020",
        outcome="found",
        matched=True,
        results=[
            SearchResultItem("现行 GB/T 1-2020 名称", "GB/T 1-2020", "现行", True)
        ],
    )
    snapshot = {
        "GB/T1-2020": {
            "std_no": "GB/T 1-2020",
            "version": "2019",
            "status": "现行",
        }
    }
    changes = monthly_workflow.build_monthly_report(["GB/T 1-2020"], [result], snapshot)
    assert changes[0].change == "version_changed"

    monkeypatch.setattr(
        monthly_workflow, "search_standards", lambda stds, headless: [result]
    )
    input_file = tmp_path / "std.txt"
    input_file.write_text("GB/T 1-2020\n", encoding="utf-8")
    snap_file = tmp_path / "snap.json"
    snap_file.write_text(json.dumps(list(snapshot.values())), encoding="utf-8")
    out_file = tmp_path / "report" / "monthly.json"
    args = SimpleNamespace(
        input_file=str(input_file),
        snapshot=str(snap_file),
        output=str(out_file),
        json=True,
        headful=False,
    )
    assert monthly_workflow.run_monthly_command(args) == EXIT_OK
    report = json.loads(capsys.readouterr().out)
    assert report["total"] == 1
    assert report["changes"][0]["change"] == "version_changed"
    assert out_file.is_file()
    assert json.loads(out_file.read_text(encoding="utf-8"))["total"] == 1

    args2 = SimpleNamespace(
        input_file=str(input_file),
        snapshot=None,
        output=None,
        json=False,
        headful=False,
    )
    assert monthly_workflow.run_monthly_command(args2) == EXIT_OK
    assert "new" in capsys.readouterr().out
