"""异常现场采集测试。"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from app.adapters.browser.artifacts import (
    ArtifactService,
    _safe_url,
    cleanup_artifacts,
)


class FakePage:
    def __init__(self, url: str = "https://example.com/orders?token=secret#frag"):
        self.url = url
        self.frames: list = []
        self.content_text = "<html>page</html>"
        self.screenshots: list[str] = []

    def screenshot(self, path, full_page=False):
        self.screenshots.append(path)
        Path(path).write_bytes(b"png")

    def content(self):
        return self.content_text


def test_safe_url_去掉查询参数与片段():
    assert (
        _safe_url("https://example.com/a/b?token=1#frag") == "https://example.com/a/b"
    )


def test_capture_保存截图与脱敏元数据(tmp_path):
    page = FakePage()
    service = ArtifactService(
        page,
        enabled=True,
        directory=tmp_path / "artifacts",
        retention_days=7,
        save_html=True,
    )
    shot = service.capture(
        record_id="rec_1",
        std_no="GB/T 1-2020",
        error_type="BusinessError",
        stage="archived",
    )
    assert shot is not None and shot.is_file()
    meta = json.loads(shot.with_suffix(".json").read_text(encoding="utf-8"))
    assert meta["url"] == "https://example.com/orders"
    assert meta["error_type"] == "BusinessError"
    assert meta["std_no"] == "GB/T 1-2020"
    assert meta["stage"] == "archived"
    assert shot.with_suffix(".html").is_file()


def test_capture_登录页面跳过(tmp_path):
    page = FakePage(url="https://www.bz100.cn/membercms/login!index.action?token=abc")
    service = ArtifactService(
        page,
        enabled=True,
        directory=tmp_path / "artifacts",
        login_url="https://www.bz100.cn/membercms/login!index.action?ouidop=1",
    )
    assert service.capture(record_id="rec", std_no="std", error_type="E") is None
    assert not (tmp_path / "artifacts").exists()

    page2 = FakePage(url="https://example.com/passport?x=1")
    service2 = ArtifactService(page2, enabled=True, directory=tmp_path / "artifacts2")
    assert service2.capture(record_id="rec", std_no="std", error_type="E") is None


def test_capture_关闭或截图异常不抛出(tmp_path):
    page = FakePage()
    disabled = ArtifactService(page, enabled=False, directory=tmp_path / "artifacts")
    assert disabled.capture(record_id="r", std_no="s", error_type="E") is None

    class BrokenPage:
        url = "https://example.com/x"
        frames: list = []

        def screenshot(self, **kwargs):
            raise RuntimeError("screenshot failed")

    broken = ArtifactService(
        BrokenPage(), enabled=True, directory=tmp_path / "artifacts2"
    )
    assert broken.capture(record_id="r", std_no="s", error_type="E") is None


def test_cleanup_artifacts_按保留期删除(tmp_path):
    old = tmp_path / "20260101" / "a.png"
    old.parent.mkdir()
    old.write_bytes(b"x")
    recent = tmp_path / "b.png"
    recent.write_bytes(b"x")
    old_time = time.time() - 10 * 86400
    os.utime(old, (old_time, old_time))
    removed = cleanup_artifacts(tmp_path, 7, now_ts=time.time())
    assert removed == 1
    assert not old.exists() and recent.exists()
